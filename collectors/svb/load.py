#!/usr/bin/env python3
"""Build the svb silver DBs — one per statement family — from the archive.

Brokerage, deposit and mortgage accounts that predate the live collectors —
STATIC historical data, so this is a one-shot builder rather than a recurring
docker collector. It parses the statement PDFs with :mod:`pdf_parsers_svbwa`
and :mod:`pdf_parsers_svbdep` into silver SQLites that use the **fidelity-web**
schema, so the existing fidelity gold adapter projects them — but under
SEPARATE source ids (``svb``, ``svb-deposit``, ``svb-mortgage``), one per
statement family. Keeping them apart from fidelity is load-bearing: the gold
history macros carry positions forward per *source*, so folding these
staggered-date accounts into ``fidelity-web`` would let unrelated fidelity
snapshots supersede and drop them. Keeping the families apart from each other
is load-bearing for a second reason — see :data:`_SILVER_BY_FAMILY`. See
DESIGN.md.

The archive is hand-filed, so discovery is recursive and the folder layout
carries no meaning. Three document families share this layout, and all three are
loaded, each into its own silver DB: the brokerage statements have a text layer
and are read directly; the deposit and mortgage statements have none, so they
are rastered and OCRed by :mod:`pdf_parsers_svbdep` first. Every PDF is
classified from its own text before parsing, and the build summary prints a
per-family census — an uncounted skip is how a statement goes missing unnoticed.

Zero policy: a $0 month is recorded only where the statement STATES $0 (its
``TOTAL VALUE OF YOUR PORTFOLIO`` / ``ENDING VALUE`` line). An empty holdings
table on its own carries the account forward instead, because a future parse
failure would otherwise read as a real zero. Closure is never inferred: an
account can state $0 one month and a residual the next (a late dividend
landing), so the series ends where the statements end.

A trade reaches silver carrying the key of the holding its statements' own
arithmetic proves it moved, and a row that names a security without moving
it the key of the one holding its statements leave its name to
(:mod:`instrument_links`); a row neither can settle keeps none and states
what it was looked up by instead. A canceled trade does not reach silver at
all (:func:`pair_cancellations`), nor does a reversed dividend, withholding
or charge (:func:`pair_reversals`).

Runs on the host, not in docker: stdlib sqlite3 plus the extraction stacks and
workbook reader pinned in requirements.txt. Idempotent and
reproducible-from-bronze: re-running against the same bronze dir converges.

Parsing the statement PDFs dominates the run and is CPU-bound, so it is fanned
out across a process pool and memoized in collectorkit's parse cache; DESIGN.md
gives its key and what invalidates it. Since the bronze is a static
archive, a warm run replays every parse from the cache and re-emits
the same rows. See :func:`parse_statements`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import NamedTuple

from collectorkit import bronze, cli, extract, rebuild, series, silver, srcfp
from collectorkit.parsecache import ParseCache, ParsePool

import derived_marks
import instrument_links
import pdf_parsers_svbdep
import pdf_parsers_svbwa

log = logging.getLogger("svb")

_SYNTHETIC_PORTFOLIO = "SVB-Sleeves"
_SYNTHETIC_KIND = "other"  # gold default → taxable_personal; config sets the real wrapper

# Description of the row that records a statement's STATED $0 total. It is a
# real observation carrying the statement's own sha, not a marker: the account
# held nothing that month, which a later statement may reverse.
_ZERO_DESC = "NO POSITIONS"
_SIGNATURE_SIDECAR = "signature.txt"
_DERIVED_MARKS_FILE = "derived-marks.xlsx"
# The parse cache's directory under --parse-cache-dir, as
# collectorkit.parsecache.default_dir lays it out.
_PARSE_CACHE_DIR = "parse-cache"
# A parse cache in the single-file layout, beside that directory: one JSON
# object {"schema": 1, "entries": {key: parsed}}, keyed as _legacy_entry
# reads it. A load moves its entries into the parse cache
# (_import_legacy_cache).
_LEGACY_CACHE_FILE = "parse-cache.json"
_LEGACY_CACHE_SCHEMA = 1


def read_signatures(bronze_dir: Path,
                    override: list[str] | None) -> tuple[str, ...]:
    """The page-1 substrings a statement may be signed with.

    A statement is titled by the registration its account is held under, and one
    archive can span several of them, so the guard accepts a SET: one
    blank-and-comment-stripped line of ``signature.txt`` per registration, or
    one ``--statement-signature`` per registration. A statement matching none of
    them is refused, which is the point: a misfiled PDF must not load. Empty
    means no guard is configured.
    """
    if override:
        return tuple(override)
    sidecar = bronze_dir / _SIGNATURE_SIDECAR
    if not sidecar.is_file():
        return ()
    return tuple(
        s for s in (line.strip()
                    for line in sidecar.read_text(encoding="utf-8").splitlines())
        if s and not s.startswith("#")
    )


def holdings_known(parsed: dict, acct: dict) -> bool:
    """Whether the statement says what the account held: it prints a
    holdings table, or states a $0 total in place of one. Otherwise the
    table was lost and the holdings are unknown, which is not the same
    as empty."""
    return bool(acct.get("holdings")) or parsed.get("stated_total") == 0


_INSERT_SNAPSHOT = (
    "INSERT OR REPLACE INTO historical_position_snapshots ("
    "as_of_date, account_external_id, description, instrument_key, "
    "quantity, price, market_value, percent_of_total, currency, "
    "source_sha256, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?)")


# A loan statement states the balance at the END of its statement date,
# after that day's payments have posted. Gold's mortgage split reads a
# mortgage snapshot as the balance BEFORE the day's installments post — it
# splits each payment into interest and principal against the balance the
# next observation retired (wealthdb docs/CASHFLOW.md) — so a loan's row is
# dated the day after its statement date, the first morning that balance
# holds. Without it, a payoff made on a statement date falls into the
# interval after the balance it retired and draws as interest.
_LOAN_ROW_DELAY = 86_400


def insert_statement(conn: sqlite3.Connection, parsed: dict, sha: str) -> int:
    """Insert one historical row per holding, or a single $0 row for a
    statement that STATES a zero portfolio total.

    Accounts with holdings overwrite any prior row at the same (as_of,
    account, description). An account with no holdings and no stated zero is
    skipped, so it carries its last real value forward — a parse that lost the
    table must not read as a real unwind. A loan's row is dated the day after
    its statement date (:data:`_LOAN_ROW_DELAY`).
    """
    period_end = parsed.get("period_end")
    if not period_end:
        return 0
    as_of = series.date_to_epoch(period_end)
    if parsed.get("family") == pdf_parsers_svbdep.FAMILY_MORTGAGE:
        as_of += _LOAN_ROW_DELAY
    inserted = 0
    for acct in parsed.get("accounts", []):
        aid = acct.get("account_external_id")
        holdings = acct.get("holdings", [])
        if not aid:
            continue
        if not holdings:
            if holdings_known(parsed, acct):
                conn.execute(
                    _INSERT_SNAPSHOT,
                    (
                        as_of, aid, _ZERO_DESC, None, None, None, 0.0, None, "USD",
                        sha, json.dumps({"description": _ZERO_DESC,
                                         "market_value": 0.0,
                                         "source": "stated-portfolio-total"},
                                        separators=(",", ":")),
                    ),
                )
                inserted += 1
            continue
        # The PK is (as_of, account, description), but option legs share a
        # description (the strike lives on a separate line), so a naive insert
        # collapses them and drops the short legs. Disambiguate a colliding
        # description with its unique instrument key (the OCC symbol), falling
        # back to an index, so every leg survives.
        seen: set[str] = set()
        for h in holdings:
            desc = (h.get("description") or "").strip()
            if not desc:
                continue
            key = h.get("instrument_key")
            uniq = desc
            if uniq in seen:
                uniq = f"{desc} [{key}]" if key else desc
                i = 2
                while uniq in seen:
                    uniq = f"{desc} [{key or ''}#{i}]"
                    i += 1
            seen.add(uniq)
            conn.execute(
                _INSERT_SNAPSHOT,
                (
                    as_of, aid, uniq, key,
                    h.get("quantity"), h.get("price"), h.get("market_value"),
                    None, "USD", sha, json.dumps(h, separators=(",", ":")),
                ),
            )
            inserted += 1
    return inserted


# ============================================================
# Activity → transactions
# ============================================================
#
# The silver is read by the Fidelity gold adapter, so `transactions.kind` has
# to be a verb that adapter's kindFor() understands. These are the SVB
# Transaction-column verbs translated into it.
#
# The reversals are deliberately NOT the obvious kind: each prints in the
# reverse of that kind's direction, so it is a correction, not a booking.
#   * ADJ NON-RESIDENT TAX / ADJ FOREIGN TAX PAID are withholding REVERSALS
#     and always a credit.
#   * DIVIDEND ADJUSTMENT is a dividend CLAWBACK and is always a debit.
# These map to ADJUSTMENT, and so do the two trade cancellations below. The
# adapter keeps every amount source-signed and books an ADJUSTMENT as the
# kind its Action says it corrects — a withholding, a fee, a dividend — so it
# nets there; one that names no such kind stays `other`. A reversal that
# finds the booking it undoes leaves silver together with it
# (pair_reversals), so ADJUSTMENT is what an unpaired one reaches gold as.
_KIND_BY_VERB = {
    "DIVIDEND RECEIVED": "DIVIDEND",
    "DIVIDEND ADJUSTMENT": "ADJUSTMENT",
    "INTEREST": "INTEREST",
    "MARGIN INTEREST": "INTEREST",
    "RETURN OF CAPITAL": "RETURN_OF_CAPITAL",
    "DISTRIBUTION": "DISTRIBUTION",
    # A pooled fund's capital-gain payout is a pure-cash distribution; the
    # adapter reads a DISTRIBUTION without a quantity as dividend income.
    "LONG CAP GAIN": "DISTRIBUTION",
    "SHORT CAP GAIN": "DISTRIBUTION",
    # A municipal bond's coupon, tax-exempt but interest all the same.
    "MUNI EXEMPT INT": "INTEREST",
    "NON-RESIDENT TAX": "TAX",
    "FOREIGN TAX PAID": "TAX",
    "ADJ NON-RESIDENT TAX": "ADJUSTMENT",
    "ADJ FOREIGN TAX PAID": "ADJUSTMENT",
    # A dividend charged back to the account, and that charge undone, signed
    # as printed.
    "DIVIDEND CHARGED": "ADJUSTMENT",
    "REVERSE DIV CHARGE": "ADJUSTMENT",
    # Small corrections of an option exercise and of a money-fund
    # reinvestment, signed as printed.
    "ADJUST EXERCISE": "ADJUSTMENT",
    "ADJ REINVESTMENT": "ADJUSTMENT",
    "FEE PAID": "FEE",
    "ADVISOR FEE DEDUCTED": "ADVISOR",
    "ADJUSTMENT": "ADJUSTMENT",
    "TRANSFERRED TO": "TRANSFER",
    "TRANSFERRED FROM": "TRANSFER",
    "INTER BROKER DELIVER": "TRANSFER",
    "INTER BROKER RECEIVE": "TRANSFER",
    "INTER BROKER DEBIT": "TRANSFER",
    "INTER BROKER CREDIT": "TRANSFER",
    # An in-kind deposit of securities. Source-signed like the other position
    # transfers: whether it is external capital or the far leg of a move
    # between tracked accounts is gold's to decide, not the collector's.
    "RECEIVED FROM YOU": "TRANSFER",
    "JOURNALED": "JOURNAL",
    # Direction lives in the sign alone — the verb pairs carry it too, but the
    # adapter reads the sign, so an inverted parse would reverse the flow
    # rather than fail.
    "WIRE TRANS TO BANK": "WIRE",
    "WIRE TRANS FROM BANK": "WIRE",
    "DIRECT DEBIT": "DIRECT_DEBIT",
    "DIRECT DEPOSIT": "DIRECT_DEPOSIT",
    "MERGER": "MERGER",
    # A security renamed, converted into another share class, or
    # consolidated: the old line delivered and the new one received, each
    # at the value the statement prints. A reverse split can also pay
    # cash — a capital returned alongside the consolidation — which books
    # under the same verb from the cash section.
    "NAME CHANGED": "NAME_CHANGE",
    "CONVERSION": "CONVERSION",
    "REVERSE SPLIT": "REVERSE_SPLIT",
    "TENDERED": "TENDER",
    "EXPIRED": "EXPIRATION",
    "IN LIEU OF FRX SHARE": "CASH_IN_LIEU",
    "REINVESTMENT": "REINVESTMENT",
    "YOU BOUGHT": "BUY",
    "BOUGHT": "BUY",
    "YOU SOLD": "SELL",
    "SOLD": "SELL",
    "REDEEMED": "REDEMPTION",
    # Trade cancellations print in the reversed direction — a canceled buy is
    # a credit — and are corrections like the reversals above. Only one whose
    # booking the archive does not hold is booked at all; see
    # pair_cancellations.
    "CANCELLED BUY": "ADJUSTMENT",
    "CANCELLED SELL": "ADJUSTMENT",
    # A brokerage statement's checking sub-section. The number stays in the
    # description, as the deposit ledger's cleared checks do — no svb path
    # fills gold's `check_number` column.
    "CHECK PAID": "WITHDRAWAL",
    # The deposit ledger has no Transaction column. A row's direction is the
    # column its figure lands in, and its KIND is what the statement's own
    # wording says it is — a credit the summary counts as interest, a debit it
    # counts as a service charge — which the parser resolves into the verb and
    # only when all four buckets reconcile against that summary. The two below
    # are what is left once those are taken out, so there is no sign to read.
    "DEPOSIT": "DEPOSIT",
    "WITHDRAWAL": "WITHDRAWAL",
}

# Core-fund rows are the account's cash ↔ money-market sweep, which the
# adapter has its own source-signed pair of kinds for. They are the same
# YOU BOUGHT / YOU SOLD / REINVESTMENT verbs the blotter uses, so the section
# is what tells them apart, not the verb.
_CORE_FUND_KINDS = {"BUY": "CASH_SWEEP_IN", "REINVESTMENT": "CASH_SWEEP_IN",
                    "SELL": "CASH_SWEEP_OUT"}

# A row whose Transaction column was blank or held no known verb. It is not
# booked: without the verb neither the movement's kind nor the boundary
# between it and the description is known, and a row booked under a guessed
# kind is worse than one the build reports by name. The reconciliation still
# counts it, so the section it sits in continues to add up.
_UNKNOWN_KIND = "UNKNOWN"

# Activity sections that reach `transactions` — the deposit ledger, the
# brokerage statements' cash-movement sections, and the trade blotter. The
# blotter books for the reason every other broker adapter books its trades:
# a sale here and the purchase it funded at another custodian are one round
# trip, and omitting this half leaves the other reading as capital from
# nowhere. Neither kind is a capital kind to the returns engine
# (canonical.CapitalKind), so booking them moves no net flow.
#
# The two PENDING sections stay out: they are projections that settle into a
# later statement, which books them again.
_BOOKED_SECTIONS = frozenset({
    pdf_parsers_svbdep.SECTION_LEDGER,
    pdf_parsers_svbwa.SECTION_ADDITIONS,
    pdf_parsers_svbwa.SECTION_INCOME,
    pdf_parsers_svbwa.SECTION_TAXES_FEES,
    pdf_parsers_svbwa.SECTION_MISC,
    pdf_parsers_svbwa.SECTION_CORE_FUND,
    pdf_parsers_svbwa.SECTION_OTHER,
    pdf_parsers_svbwa.SECTION_TRADES,
})


def unreadable_sections(parsed: dict) -> list[str]:
    """Return one message per account section the parser refused.

    A section is refused when the statement's own arithmetic did not close —
    which on the OCRed families is the only thing that can tell a misread digit
    from a real one. It reaches silver as nothing at all rather than as a
    plausible wrong number, so the account carries its last real value forward
    and the build says which statement to look at.
    """
    return [f"{_log_id(acct.get('account_external_id'))}: {acct['_error']}"
            for acct in parsed.get("accounts", []) if acct.get("_error")]


def _log_id(account) -> str:
    """An account id as the log names it (`bronze.log_id`): terminal
    output gets pasted."""
    return bronze.log_id(account) if account else "?"


def activity_kind(row: dict) -> str:
    """Translate one activity row's Transaction verb into the silver `kind`
    the Fidelity gold adapter reads."""
    kind = _KIND_BY_VERB.get(row.get("verb") or "", _UNKNOWN_KIND)
    if row.get("section") == pdf_parsers_svbwa.SECTION_CORE_FUND:
        kind = _CORE_FUND_KINDS.get(kind, kind)
    return kind


def activity_id(sha: str, account: str, row: dict) -> str:
    """Deterministic primary key for one activity row.

    Keyed on the statement's sha, the account the row was printed under, and
    the row's own date, verb, amount and ordinal. The account and the ordinal
    are both required, not belt-and-braces: a statement can print two same-day
    transfers of the same shape from the same counterparty, which only the
    ordinal separates, and one document can carry several account sections,
    each numbering its rows from zero, which only the account separates. Every
    part is a parsed value rather than a rendered one, so a warm parse-cache
    replay reproduces the id byte for byte.
    """
    amount = row.get("amount")
    parts = (
        sha, account, row.get("date") or "", row.get("verb") or "",
        "" if amount is None else f"{amount:.6f}", str(row.get("ordinal")),
    )
    h = hashlib.sha256("\x00".join(parts).encode("utf-8"))
    return "svb-" + h.hexdigest()[:28]


def booked_activity(parsed: dict):
    """Yield ``(account, row, kind)`` for every settled activity row the
    statement books — the one filter both the inserts and the instrument
    links read, so the rows linked are exactly the rows written. ``kind`` is
    :data:`_UNKNOWN_KIND` for a row whose verb is not recognized, which is
    reported rather than booked."""
    for acct in parsed.get("accounts", []):
        aid = acct.get("account_external_id")
        if not aid:
            continue
        for row in acct.get("activity", []):
            if row.get("section") not in _BOOKED_SECTIONS:
                continue
            if row.get("amount") is None or not row.get("date"):
                continue
            yield aid, row, activity_kind(row)


def _moves_a_position(row: dict, kind: str) -> bool:
    """Whether the row is one the instrument links' proof tries: a booked
    row that moves a quantity of a security — a trade, a corporate action,
    an in-kind transfer. The core-fund sweeps are the exception. They move
    the account's cash in and out of its money fund, name no investment,
    and would put the one large equation in the proof for nothing a report
    reads."""
    return (kind != _UNKNOWN_KIND and row.get("quantity") is not None
            and row.get("section") != pdf_parsers_svbwa.SECTION_CORE_FUND)


# The brokerage verbs whose row names the security an amount came from or
# was withheld from, and moves none of it. Every other row without a
# quantity names a counterparty (a transfer, a wire, a journal), a rate
# (margin interest) or the account itself (its advisory fee, a fee
# reversal), and is never looked up. `FEE PAID` names a security for an ADR
# pass-through fee and the account for its own charges, so it is left out
# rather than looked up and failed on for every account-level charge.
_NAMED_VERBS = frozenset({
    "DIVIDEND RECEIVED", "DIVIDEND ADJUSTMENT", "INTEREST", "MUNI EXEMPT INT",
    "RETURN OF CAPITAL", "DISTRIBUTION", "LONG CAP GAIN", "SHORT CAP GAIN",
    "NON-RESIDENT TAX", "FOREIGN TAX PAID", "ADJ NON-RESIDENT TAX",
    "ADJ FOREIGN TAX PAID", "IN LIEU OF FRX SHARE",
})
# Where they print. The deposit ledger's credits resolve to INTEREST as well,
# and name no security.
_NAMED_SECTIONS = frozenset({
    pdf_parsers_svbwa.SECTION_INCOME,
    pdf_parsers_svbwa.SECTION_TAXES_FEES,
    pdf_parsers_svbwa.SECTION_MISC,
})


def _names_a_security(row: dict) -> bool:
    """Whether the row is one the instrument links' name pass tries: a
    booked brokerage row that names a security and moves no quantity of it
    (`_NAMED_VERBS`, `_NAMED_SECTIONS`). A row whose name came through
    empty names nothing to look up."""
    return (row.get("quantity") is None
            and row.get("verb") in _NAMED_VERBS
            and row.get("section") in _NAMED_SECTIONS
            and bool((row.get("description") or "").strip()))


def _activity_ref(sha: str, account: str, row: dict) -> tuple:
    return sha, account, row.get("ordinal")


# The trade kind each cancellation verb reverses.
_CANCELS = {"CANCELLED BUY": "BUY", "CANCELLED SELL": "SELL"}


def pair_cancellations(results: list[tuple[str, dict]]) -> dict[tuple, tuple]:
    """Map each cancellation's ref to the ref of the booking it cancels.

    The broker corrects a booking by canceling it and booking the fill again,
    so the pair is no trade and neither reaches silver: the cash flow reads as
    if the canceled booking had never been made. Positions come from the
    holdings tables and are unaffected, and :func:`reconcile_activity` still
    counts both rows, as the statement's section totals do.

    The booking canceled is the latest earlier one of the same trade in the
    same account under the same name, for exactly the opposite quantity and
    amount — possibly on an earlier statement. A cancellation that finds none
    is booked as printed and reported, rather than dropped unexplained."""
    open_bookings = defaultdict(list)
    pairs, seen = {}, set()
    for sha, parsed in sorted(results, key=lambda r: r[1].get("period_end") or ""):
        for aid, row, kind in booked_activity(parsed):
            ref = _activity_ref(sha, aid, row)
            # A byte-identical statement filed twice repeats its refs.
            if row.get("quantity") is None or ref in seen:
                continue
            seen.add(ref)
            name = instrument_links.squash(row.get("description"))
            quantity, amount = row["quantity"], row["amount"]
            reverses = _CANCELS.get(row.get("verb") or "")
            if reverses is None:
                open_bookings[aid].append(((kind, name, quantity, amount), ref))
                continue
            wanted = (reverses, name, -quantity, -amount)
            candidates = open_bookings[aid]
            for pos in range(len(candidates) - 1, -1, -1):
                if candidates[pos][0] == wanted:
                    pairs[ref] = candidates.pop(pos)[1]
                    break
            else:
                log.warning("%s %s %s %s cancels no booking the archive holds",
                            _log_id(aid), row["date"], row["verb"], name)
    return pairs


class _Reversal(NamedTuple):
    """What a reversal row can undo: a booking under one of ``verbs`` (any
    verb when None), naming the same security when ``same_name``, dated the
    same day when ``same_day`` and otherwise on or before the reversal."""
    verbs: frozenset[str] | None
    same_name: bool
    same_day: bool


# The cash booking each reversal verb undoes. A fee refund is printed as an
# ADJUSTMENT in its own wording, naming neither the security nor the charge,
# so only its amount can find the fee it refunds.
_REVERSES = {
    "DIVIDEND ADJUSTMENT": _Reversal(frozenset({"DIVIDEND RECEIVED"}), True, False),
    "ADJ NON-RESIDENT TAX": _Reversal(frozenset({"NON-RESIDENT TAX"}), True, False),
    "ADJ FOREIGN TAX PAID": _Reversal(frozenset({"FOREIGN TAX PAID"}), True, False),
    "REVERSE DIV CHARGE": _Reversal(frozenset({"DIVIDEND CHARGED"}), True, False),
}
_FEE_REFUND = _Reversal(frozenset({"FEE PAID", "ADVISOR FEE DEDUCTED"}), False, False)
_FEE_REFUND_RE = re.compile(r"^FEE REVERSAL\b")
_VERBLESS_OTHER = _Reversal(None, False, True)


def _reversal(row: dict, kind: str) -> _Reversal | None:
    """What the row reverses, or None for a row that reverses nothing."""
    verb = row.get("verb") or ""
    if verb in _REVERSES:
        return _REVERSES[verb]
    if verb == "ADJUSTMENT" and _FEE_REFUND_RE.match(row.get("description") or ""):
        return _FEE_REFUND
    if kind == _UNKNOWN_KIND and row.get("section") == pdf_parsers_svbwa.SECTION_OTHER:
        return _VERBLESS_OTHER
    return None


def pair_reversals(results: list[tuple[str, dict]]) -> dict[tuple, tuple]:
    """Map each reversal's ref to the ref of the cash booking it undoes.

    The broker corrects a dividend, a withholding, a charge or a fee by
    reversing it and, for all but the fee, usually booking it again — often
    on a later statement, dated as the original. Both the booking and its
    reversal stand in the ledger, and the reversal's kind is one the cash
    flow statement never draws, so left in, the corrected row counts twice. A
    reversal and the booking it undoes therefore leave silver together,
    exactly as a canceled trade and its booking do
    (:func:`pair_cancellations`).

    The booking undone is the latest one in the same account for exactly the
    opposite amount that the reversal can undo (:func:`_reversal`): under
    the verb it names and the same security, on or before its date; for a
    fee refund, any fee on or before it; for a verbless Other Activity row —
    how the statements credit back a withholding they reclassify — any
    booking of the same printed date. A reversal that finds nothing is
    booked as printed and counted: most are partial refunds of a withholding
    or a fee, which undo no single booking."""
    open_bookings = defaultdict(list)
    pairs, seen = {}, set()
    unpaired = 0
    for sha, parsed in sorted(results, key=lambda r: r[1].get("period_end") or ""):
        for aid, row, kind in booked_activity(parsed):
            ref = _activity_ref(sha, aid, row)
            # A byte-identical statement filed twice repeats its refs.
            if row.get("quantity") is not None or ref in seen:
                continue
            seen.add(ref)
            verb, day, amount = row.get("verb") or "", row["date"], row["amount"]
            name = instrument_links.squash(row.get("description"))
            rev = _reversal(row, kind)
            if rev is None:
                if kind != _UNKNOWN_KIND:
                    open_bookings[aid].append((verb, name, day, amount, ref))
                continue
            candidates = open_bookings[aid]
            for pos in range(len(candidates) - 1, -1, -1):
                b_verb, b_name, b_day, b_amount, _ = candidates[pos]
                if (abs(b_amount + amount) >= 0.005
                        or (rev.verbs is not None and b_verb not in rev.verbs)
                        or (rev.same_name and b_name != name)
                        or (b_day != day if rev.same_day else b_day > day)):
                    continue
                pairs[ref] = candidates.pop(pos)[4]
                break
            else:
                if rev.verbs is not None:
                    unpaired += 1
                    log.debug("%s %s %s %s reverses no booking the archive holds",
                              _log_id(aid), day, verb, name)
    log.info("reversals booked as printed, undoing no single booking: %d",
             unpaired)
    return pairs


def link_statements(results: list[tuple[str, dict]],
                    canceled: dict[tuple, tuple]) -> instrument_links.Links:
    """Link each position-moving row to the holding its statements prove it
    moved, and each row that names a security without moving it to the one
    holding its statements leave the name to (see :mod:`instrument_links`),
    over every parsed statement. ``canceled`` is
    :func:`pair_cancellations`'s result: a cancellation moved its booking's
    instrument, which can prove the booking made again.

    A statement opens empty only where it STATES a $0.00 beginning value, the
    real-zero rule applied at the other end of the period."""
    statements = []
    for sha, parsed in results:
        # A statement whose period could not be read has no window, so
        # neither pass tries its rows: they carry neither key nor hint.
        if not parsed.get("period_end"):
            continue
        start = parsed.get("period_start")
        moves, named = defaultdict(list), defaultdict(list)
        for aid, row, kind in booked_activity(parsed):
            ref = _activity_ref(sha, aid, row)
            day = date.fromisoformat(row["date"])
            if _moves_a_position(row, kind):
                moves[aid].append(instrument_links.Movement(
                    ref=ref,
                    name=row.get("description") or "",
                    quantity=row["quantity"],
                    stated_key=row.get("stated_key"),
                    reverses=canceled.get(ref),
                    day=day))
            elif _names_a_security(row):
                named[aid].append(instrument_links.Named(
                    ref=ref, name=row.get("description") or "", day=day))
        for acct in parsed.get("accounts", []):
            aid = acct.get("account_external_id")
            if not aid:
                continue
            holdings = None
            if holdings_known(parsed, acct):
                holdings = tuple(
                    instrument_links.Holding(h["instrument_key"],
                                             h.get("description") or "",
                                             h["quantity"])
                    for h in acct.get("holdings", [])
                    if h.get("instrument_key") and h.get("quantity") is not None)
            statements.append(instrument_links.Statement(
                account=aid,
                start=date.fromisoformat(start) if start else None,
                end=date.fromisoformat(parsed["period_end"]),
                holdings=holdings,
                opens_empty=parsed.get("stated_opening") == 0,
                movements=tuple(moves.get(aid, ())),
                named=tuple(named.get(aid, ()))))
    return instrument_links.link(statements)


# The deposit ledger names a loan by its number, masked to the last four
# digits and prefixed ML ("… TO ML XXXXXX1234", "… ML*1234 …"), on payments
# to it and credits from it alike. The mask is required, and an amount's
# decimals never pass for the four digits.
_LOAN_REFERENCE_RE = re.compile(r"\bML\s*[*X][\s*X]*(\d{4})\b(?![.,]\d)")


def loans_by_suffix(results: list[tuple[str, dict]]) -> dict[str, str]:
    """The loan numbers of the statements the parser accepted, by the last
    four digits a ledger row names them by, where those four digits name one
    loan and no other."""
    by_suffix = defaultdict(set)
    for _sha, parsed in results:
        if parsed.get("family") != pdf_parsers_svbdep.FAMILY_MORTGAGE:
            continue
        for acct in parsed.get("accounts", []):
            if acct.get("_error"):
                continue  # refused: never reaches silver, so names no loan
            loan = acct.get("account_external_id") or ""
            if len(loan) >= 4:
                by_suffix[loan[-4:]].add(loan)
    for suffix, loans in sorted(by_suffix.items()):
        if len(loans) > 1:
            log.warning("loan suffix %s names %d loans; no ledger row states "
                        "any of them", suffix, len(loans))
    return {suffix: next(iter(loans)) for suffix, loans in by_suffix.items()
            if len(loans) == 1}


def insert_transactions(conn: sqlite3.Connection, parsed: dict, sha: str,
                        links: instrument_links.Links,
                        left_out: set[tuple],
                        loans: dict[str, str]) -> tuple[int, int]:
    """Insert the statement's settled activity rows, except the refs in
    ``left_out`` — the cancellations and reversals and the bookings they
    undo. Returns ``(inserted, unknown-verb count)``.

    `instrument_key` is the holding key ``links`` settled for the row
    (:func:`link_statements`). A row looked up and not settled keeps none
    and states what it was looked up by as `InstrumentHint`, the token a
    `transaction_instruments` config entry closes it by; a row never
    looked up — a transfer, a fee, a sweep — carries neither.

    `Action` is the row's narrative, which gold describes and categorizes
    the row by. The name is also kept unprefixed under `Description`, and
    `Section` says whether that name is a security at all (income / taxes /
    corporate actions) or a counterparty account (additions and withdrawals).

    A deposit-ledger row naming one of the archive's loans (``loans``, from
    :func:`loans_by_suffix`) states it as `counter_account`, which gold
    resolves to the loan's account. It says where the money went, not what
    the row was: the split against the loan's balance applies once a rule or
    a pin calls the row an own-account move.

    `price` and `settlement_date` stay NULL — the layout prints neither
    column, and its single date column is the settlement date in some sections
    and the effective date in others, so there is no second date to record.
    """
    inserted = unknown = 0
    for aid, row, kind in booked_activity(parsed):
        ref = _activity_ref(sha, aid, row)
        if ref in left_out:
            continue
        if kind == _UNKNOWN_KIND:
            unknown += 1
            continue
        verb = row.get("verb") or ""
        description = row.get("description") or ""
        payload = {
            # `Action` is the narrative the gold adapter categorizes a row
            # by; it reads the verb and the counterparty together, exactly
            # as the live Fidelity feed's own Action column does.
            "Action": f"{verb} {description}".strip(),
            "Description": description,
            "Transaction": verb,
            "Section": row.get("section"),
            "AccountType": row.get("account_type"),
        }
        if row.get("section") == pdf_parsers_svbdep.SECTION_LEDGER:
            m = _LOAN_REFERENCE_RE.search(description)
            if m and m[1] in loans:
                payload["counter_account"] = loans[m[1]]
        unlinked = links.unlinked.get(ref)
        if unlinked is not None:
            reason, payload["InstrumentHint"] = unlinked
            log.debug("instrument not linked: %s %s %s %s — %s",
                      _log_id(aid), row["date"], verb,
                      payload["InstrumentHint"], reason)
        conn.execute(
            "INSERT OR REPLACE INTO transactions ("
            "activity_id, timestamp, account_external_id, kind, "
            "instrument_key, quantity, price, amount, settlement_date, "
            "currency, source_sha256, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                activity_id(sha, aid, row),
                series.date_to_epoch(row["date"]), aid,
                kind, links.keys.get(ref), row.get("quantity"), None,
                row.get("amount"), None, "USD", sha,
                json.dumps(payload, separators=(",", ":")),
            ),
        )
        inserted += 1
    return inserted, unknown


def reconcile_activity(parsed: dict) -> list[str]:
    """Return one message per Activity section whose parsed rows do not sum to
    the total the statement states for it.

    Each section strikes its own total, so this is the statement checking the
    parse against itself — the only independent arithmetic these documents
    offer. Reported, not fatal: a stale total on a re-issued statement must not
    stop the rest of the archive loading.
    """
    out = []
    for acct in parsed.get("accounts", []):
        sums: dict[str, float] = {}
        for row in acct.get("activity", []):
            if row.get("amount") is not None:
                section = row.get("section")
                sums[section] = sums.get(section, 0.0) + row["amount"]
        for section, stated in (acct.get("activity_totals") or {}).items():
            got = round(sums.get(section, 0.0), 2)
            if abs(got - stated) >= 0.01:
                out.append(f"account {_log_id(acct.get('account_external_id'))}"
                           f" {section}: the parsed rows do not sum to the "
                           f"stated total")
    return out


def reconcile_holdings(parsed: dict) -> list[str]:
    """Return a message when a brokerage statement's holdings do not sum to
    the portfolio total it states.

    The holdings table states no total of its own, so a row the parser
    cannot read leaves no trace in it: the portfolio total is what tells.
    A brokerage statement carries one account. Reported, not fatal, as
    :func:`reconcile_activity` is, and with no amount in it."""
    stated = parsed.get("stated_total")
    if (parsed.get("family") != pdf_parsers_svbwa.FAMILY_BROKERAGE
            or stated is None):
        return []
    values = [h["market_value"] for acct in parsed.get("accounts", [])
              for h in acct.get("holdings", [])
              if h.get("market_value") is not None]
    if not values or abs(round(sum(values), 2) - stated) < 0.01:
        return []
    return ["the holdings do not sum to the portfolio total the statement "
            "states"]


def insert_derived_marks(conn: sqlite3.Connection,
                         marks: list[derived_marks.DerivedMark]) -> int:
    """Fill the archive's interior gaps with the `marks` of a performance
    workbook of month-end account values, and return how many were written.

    Runs after every statement is in, so "where the archive has nothing" means
    the finished archive, not whatever had been read so far. A statement that
    later joins the archive takes its month back with no other change.

    The workbook names each sheet after a brokerage account serial
    (``derived_marks._SHEET_RE``), so it can only yield ``SV[MRT]-NNNNNN``
    ids; the deposit and mortgage families number their accounts as bare
    10-digit ids. The brokerage DB is therefore the only one with gaps this
    can fill — running it against the other two would match nothing.
    """
    if not marks:
        return 0
    covered: dict[str, set[tuple[int, int]]] = {}
    for ts, account in conn.execute(
            "SELECT DISTINCT as_of_date, account_external_id "
            "FROM historical_position_snapshots"):
        when = datetime.fromtimestamp(ts, timezone.utc).date()
        covered.setdefault(account, set()).add((when.year, when.month))
    fill = derived_marks.gaps_to_fill(marks, covered)
    for mark in fill:
        conn.execute(
            _INSERT_SNAPSHOT,
            (
                series.date_to_epoch(mark.as_of), mark.account_external_id,
                derived_marks.DERIVED_DESC, None, None, None,
                mark.market_value, None, "USD", derived_marks.DERIVED_SHA,
                json.dumps({"description": derived_marks.DERIVED_DESC,
                            "market_value": mark.market_value,
                            "source": derived_marks.DERIVED_SHA},
                           separators=(",", ":")),
            ),
        )
        log.debug("derived mark: %s", mark.as_of)
    return len(fill)


def insert_stated_periods(conn: sqlite3.Connection,
                          periods: list[derived_marks.StatedPeriod],
                          workbook: Path | None) -> int:
    """Write every month `periods` holds (the workbook's rows, all seven
    values), and return how many rows were written.

    Every row goes in, not only the gaps: these rows record what the
    workbook says beside the ledger, and create no transaction and no
    position. Each carries the workbook's sha256. Brokerage only, for the
    reason :func:`insert_derived_marks` gives.
    """
    if not periods:
        return 0
    sha = hashlib.sha256(workbook.read_bytes()).hexdigest()
    seen: set[tuple[str, str]] = set()
    for p in periods:
        key = (p.period_end, p.account_external_id)
        if key in seen:
            log.warning("stated period %s %s appears twice; the later row "
                        "stands", _log_id(p.account_external_id), p.period_end)
        seen.add(key)
        conn.execute(
            "INSERT OR REPLACE INTO stated_periods (period_start, period_end, "
            "account_external_id, beginning_value, ending_value, accrual, "
            "net_additions, net_gain, income, fees, currency, source_sha256, "
            "payload) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                series.date_to_epoch(p.period_start),
                series.date_to_epoch(p.period_end),
                p.account_external_id, p.beginning_value, p.ending_value,
                p.accrual, p.net_additions, p.net_gain, p.income, p.fees,
                "USD", sha, json.dumps(p.cells, separators=(",", ":")),
            ),
        )
    log.info("stated periods: %d row(s) from %s", len(seen), workbook.name)
    return len(seen)


def synthesize_masters(conn: sqlite3.Connection) -> int:
    """One synthetic accounts + portfolios master per account (neutral kind, so
    the gold adapter defaults to taxable_personal and config overrides set the
    precise wrapper/management). Mirrors fidelity-web's
    _synthesize_missing_account_masters but with SVB-neutral classifiers."""
    rows = conn.execute(
        "SELECT account_external_id, MAX(as_of_date) FROM historical_position_snapshots "
        "GROUP BY account_external_id"
    ).fetchall()
    payload = json.dumps({"source": "svb-sleeve-synthetic"})
    n = 0
    for aid, latest in rows:
        conn.execute(
            "INSERT OR IGNORE INTO portfolios (snapshot_at, portfolio_external_id, "
            "kind, payload) VALUES (?,?,?,?)",
            (latest, _SYNTHETIC_PORTFOLIO, _SYNTHETIC_KIND, payload),
        )
        cur = conn.execute(
            "INSERT OR IGNORE INTO accounts (snapshot_at, account_external_id, "
            "portfolio_external_id, nickname, payload, management_style) "
            "VALUES (?,?,?,?,?,?)",
            (latest, aid, _SYNTHETIC_PORTFOLIO, None, payload, None),
        )
        n += cur.rowcount
    return n


def mark_dump_run(conn: sqlite3.Connection) -> None:
    """Record one synthetic dump_runs row at the latest as_of. The fidelity
    gold adapter keys its change-trigger on dump_runs/transactions, so a build
    whose positions are all historical needs this marker for `wealthdb load` to
    pick it up."""
    row = conn.execute(
        "SELECT MAX(as_of_date) FROM historical_position_snapshots").fetchone()
    if row is None or row[0] is None:
        return
    # Only the NOT-NULL columns; the *_present flags describe what a download's
    # dump dir held, and this build has no dump dir, so they stay 0.
    conn.execute(
        "INSERT OR REPLACE INTO dump_runs (snapshot_at, silver_schema_version, "
        "run_dir, mode) VALUES (?,?,?,?)",
        (row[0], silver.current_schema_version(conn), "svb-sleeves-build",
         "historical"),
    )


# ============================================================
# Statement parsing: process pool + persistent parse cache
# ============================================================
#
# The cached value is exactly the dict the parser returns and insert_statement
# consumes it identically, so cached and freshly-parsed silver hold the same
# rows. Statement sha256 is computed in the parent (statements are tens of
# KB, so hashing is negligible) so a cache HIT can skip the parse entirely — a
# warm run therefore never spawns a pool.


def _parse_statement(job: tuple[str, tuple[str, ...]]) -> dict:
    """Parse one statement PDF, ``job = (path, signatures)``, into the
    parser's structured dict.

    The text layer decides which parser reads it: a brokerage statement has
    one, and the deposit and mortgage families have none at all, so a document
    the first pass reports as image-only goes round again through OCR. Probing
    for a text layer costs a cheap open and saves a whole OCR pass on every
    document that has one.

    Module-level (not a closure) and of one argument, so it pickles for the
    process pool under the ``spawn`` start method used on macOS. A parser
    that raises is re-raised as a RuntimeError that names the file.
    """
    path, signatures = job
    try:
        parsed = pdf_parsers_svbwa.parse_svbwa_statement_pdf(
            path, expected_signatures=signatures)
        if parsed.get("family") == pdf_parsers_svbwa.FAMILY_IMAGE_ONLY:
            return pdf_parsers_svbdep.parse_svbdep_statement_pdf(
                path, expected_signatures=signatures)
        return parsed
    except Exception as e:
        # The build stops before any silver is touched; in an archive of
        # hundreds of files, the message is what names the one to look at.
        raise RuntimeError(f"{path}: {type(e).__name__}: {e}") from e


# Both extraction stacks: pdfplumber reads the brokerage statements' text
# layer, pypdfium2 plus a recognizer rasters and OCRs the families that have
# none. A version change in any of them can shift what a parse produces for
# identical input bytes, so all of them belong in the cache key.
#
# Both recognizers are listed although only one is installed on a given
# platform — which is the point. srcfp records an absent one as unavailable,
# so a macOS key and a Linux key differ, and moving a cache between them
# re-parses instead of replaying text the other engine produced.
_EXTRACTOR_DISTS = ("pdfplumber", "pdfminer.six", "pypdfium2",
                    "ocrmac", "rapidocr")


def _parser_logic_fingerprint() -> str:
    """Fingerprint of the parsing logic, folded into every cache key so a code
    edit to either parser (or anything in their import closure) or an upgrade
    to either extraction stack auto-invalidates cached parses, while a comment
    / formatting / docstring edit — which can't change a parse — does not. See
    :func:`collectorkit.srcfp.parser_fingerprint`."""
    return srcfp.parser_fingerprint(
        [pdf_parsers_svbwa, pdf_parsers_svbdep], _EXTRACTOR_DISTS)


def _cache_namespace(logic_fp: str, signatures) -> str:
    """The parse cache's namespace for a run: the parsers' fingerprint and a
    digest of the signature set, which changes what a parse returns. The set
    is sorted, so reordering signature.txt keeps the cache. The signatures
    themselves (registrations) never name a file, only their digest."""
    joined = "\x00".join(sorted(signatures))
    digest = hashlib.sha256(joined.encode("utf-8")).hexdigest()[:16]
    return f"svb.{logic_fp}.{digest}"


def _legacy_entry(key: str) -> tuple[str, str]:
    """``(sha, namespace)`` of a key of the single-file cache,
    ``<sha>:<fingerprint>:<the sorted signatures joined by NUL>``. The sha
    and the fingerprint are hex, so the first two colons split it."""
    sha, logic_fp, joined = key.split(":", 2)
    return sha, _cache_namespace(logic_fp, joined.split("\x00"))


def _remove_legacy_cache(legacy: Path) -> bool:
    """Remove the single-file cache. False, with a warning, when it cannot
    go: the cache never stops a load, and the next load tries again."""
    try:
        legacy.unlink(missing_ok=True)
    except OSError as e:
        log.warning("parse cache: could not remove %s (%s); the next load "
                    "tries again", legacy, e)
        return False
    return True


def _import_legacy_cache(cache_dir: Path, cache: ParseCache) -> None:
    """Move the entries of the single-file cache under ``cache_dir`` into
    ``cache``, each under the namespace its key names, so no statement it
    holds is parsed again. The file is removed once every entry is in the
    cache's own files. While one is not (a directory that cannot be written,
    a key that does not read), the file stays, and the next load moves it
    again. A file this load cannot read, or in another layout, is removed,
    and its statements are parsed."""
    legacy = cache_dir / _LEGACY_CACHE_FILE
    try:
        blob = json.loads(legacy.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError) as e:
        if _remove_legacy_cache(legacy):
            log.info("parse cache: removed %s, which this load cannot "
                     "read (%s)", legacy, e)
        return
    if not (isinstance(blob, dict)
            and blob.get("schema") == _LEGACY_CACHE_SCHEMA
            and isinstance(blob.get("entries"), dict)):
        if _remove_legacy_cache(legacy):
            log.info("parse cache: removed %s, which is in a layout this "
                     "load does not read", legacy)
        return
    entries = blob["entries"]
    stored = 0
    for key, parsed in entries.items():
        try:
            sha, namespace = _legacy_entry(key)
            if cache.put(sha, namespace, parsed):
                stored += 1
        except ValueError as e:
            log.debug("parse cache: an entry of %s did not move: %s",
                      legacy, e)
    if stored < len(entries):
        log.warning("parse cache: %d of %d entries of %s moved; it stays "
                    "for the next load", stored, len(entries), legacy)
        return
    if _remove_legacy_cache(legacy):
        log.info("parse cache: moved %d entries of %s", stored, legacy)


def _parse_cache(cache_dir: Path | None) -> ParseCache:
    """The parse cache under ``cache_dir``, with the single-file cache's
    entries moved in; memory-only for the run when caching is off
    (``cache_dir is None``)."""
    if cache_dir is None:
        return ParseCache()
    cache = ParseCache(cache_dir / _PARSE_CACHE_DIR)
    _import_legacy_cache(cache_dir, cache)
    return cache


def parse_statements(pdfs: list[Path], shas: list[str], *,
                     signatures: tuple[str, ...], cache_dir: Path | None,
                     max_workers: int | None) -> list[dict]:
    """Return the parsed dict for each PDF in ``pdfs`` order.

    Each statement is looked up in the parse cache by its sha256, under the
    run's namespace (:func:`_cache_namespace`). A hit is replayed. The misses
    are parsed once per distinct statement: in a process pool when more than
    one needs parsing and ``max_workers`` allows it, else in process
    (collectorkit.parsecache.ParsePool, which also parses in process when the
    pool loses a worker). An error result is returned and never cached. After
    the run the entries of every other namespace are swept, so an older
    fingerprint's do not accumulate.
    """
    namespace = _cache_namespace(_parser_logic_fingerprint(), signatures)
    cache = _parse_cache(cache_dir)
    jobs = [(str(pdf), signatures) for pdf in pdfs]
    workers = max_workers if max_workers is not None else os.cpu_count() or 1
    with ParsePool(cache, workers) as pool:
        for sha, job in zip(shas, jobs, strict=True):
            pool.enqueue(sha, namespace, _parse_statement, job)
        pool.dispatch()
        parsed = [pool.resolve(sha, namespace, _parse_statement, job)
                  for sha, job in zip(shas, jobs, strict=True)]
    cache.sweep({namespace})
    return parsed


def discover_statements(bronze_dir: Path) -> list[Path]:
    """Every PDF under the bronze archive, in a deterministic order.

    The archive is hand-filed and the folder layout carries no meaning, so
    discovery is recursive. The order is the POSIX relative path, and it is
    load-bearing rather than cosmetic: inserts replay it serially and
    `INSERT OR REPLACE` is last-writer-wins, so two statements that touch the
    same key must resolve the same way on every run.

    A name that starts with ``._`` is the resource-fork sidecar macOS
    leaves beside a file copied off it, and is no PDF.
    """
    if not bronze_dir.is_dir():
        return []
    pdfs = [p for p in bronze_dir.rglob("*")
            if p.is_file() and p.suffix.lower() == ".pdf"
            and not p.name.startswith("._")]
    return sorted(pdfs, key=lambda p: p.relative_to(bronze_dir).as_posix())


# One silver DB per statement calendar, each registered in gold under its own
# source id. That separation is load-bearing, not tidiness: gold ends an
# account's series at the first later snapshot of its SOURCE that re-covers
# every account seen alongside it, once the source runs one and a half of the
# account's cadences past it. A month-end brokerage statement and a
# month-end deposit statement share a snapshot date, so in one source each
# family's next statement repeatedly reads as the others' closure and their
# values flicker in and out. Separate ids give each family its own clock.
#
# The file for each sits beside the one `--silver-db` names, which stays the
# brokerage DB so the original id keeps its path. A family the archive does not
# hold gets no file at all — see `build`.
_SILVER_BY_FAMILY = {
    pdf_parsers_svbwa.FAMILY_BROKERAGE: "",
    pdf_parsers_svbdep.FAMILY_DEPOSIT: "-deposit",
    pdf_parsers_svbdep.FAMILY_MORTGAGE: "-mortgage",
}


def silver_paths(silver_db: Path) -> dict[str, Path]:
    """The output path per statement family, keyed as the parsers report it."""
    return {family: silver_db.with_name(f"{silver_db.stem}{suffix}{silver_db.suffix}")
            for family, suffix in _SILVER_BY_FAMILY.items()}


def _refuse_refused(results: list[dict], pdfs: list[Path],
                    bronze_dir: Path, outputs: dict[str, Path]) -> None:
    """Stop before any silver is touched when the archive's documents were
    refused rather than gone.

    No document accepted as a statement of any family is a mis-pointed
    archive or a mistyped signature, never an empty history. A family
    whose silver exists and whose every document came back refused would
    be emptied the same way. A family with no document in the archive at
    all is emptied, as `build` says: its statements were withdrawn."""
    accepted = {res.get("family") for res in results
                if not res.get("_error")} & set(_SILVER_BY_FAMILY)
    refused = Counter(res["_error"] for res in results if res.get("_error"))
    reasons = ", ".join(f"{k}={v}" for k, v in sorted(refused.items()))
    if not accepted:
        raise SystemExit(
            f"svb load: none of the {len(pdfs)} PDF(s) in {bronze_dir} reads "
            f"as a statement ({reasons or 'no family recognized'}) — "
            f"refusing to rebuild the silver from them. Check signature.txt "
            f"or --statement-signature, and --bronze-dir.")
    for family, path in sorted(outputs.items()):
        if family in accepted or not path.exists():
            continue
        lost = Counter(res["_error"] for res in results
                       if res.get("_error") and res.get("family") == family)
        if lost:
            raise SystemExit(
                f"svb load: every {family} statement was refused "
                f"({', '.join(f'{k}={v}' for k, v in sorted(lost.items()))})"
                f" — refusing to empty {path}. Check signature.txt or "
                f"--statement-signature.")


def _content(parsed: dict) -> dict:
    """What a parse says, without the path of the file it read."""
    return {k: v for k, v in parsed.items() if k != "path"}


def statement_copies(pdfs: list[Path], shas: list[str],
                     results: list[dict]) -> set[int]:
    """The indexes of the files to leave out as copies of an earlier one,
    with a warning for every account and period two files state.

    The archive is hand-filed, so one statement can sit in it twice. A
    transaction's id carries its file's sha (:func:`activity_id`), so a
    second file of other bytes books every row again; positions converge
    on their key either way. A file whose parse equals an earlier one's
    is that statement again, and is left out. Two files that state an
    account's period differently are both loaded, since nothing says which
    one stands. A byte-identical copy shares its sha and its ids, and is
    neither."""
    stating: dict[tuple, list[int]] = defaultdict(list)
    copies: set[int] = set()
    for i, (pdf, res) in enumerate(zip(pdfs, results, strict=True)):
        family = res.get("family")
        if (res.get("_error") or family not in _SILVER_BY_FAMILY
                or not res.get("period_end")):
            continue
        keys = [(family, acct.get("account_external_id"),
                 res.get("period_start"), res["period_end"])
                for acct in res.get("accounts", [])]
        others = {key: [j for j in stating[key] if shas[j] != shas[i]]
                  for key in keys}
        same = sorted(j for js in others.values() for j in js
                      if _content(results[j]) == _content(res))
        if same:
            log.warning("%s repeats %s, the same statement in other bytes; "
                        "the copy is left out", pdf.name, pdfs[same[0]].name)
            copies.add(i)
            continue
        for (_, account, _, period_end), js in others.items():
            for j in js:
                log.warning("%s and %s both state account %s for the period "
                            "ending %s; both are loaded", pdfs[j].name,
                            pdf.name, _log_id(account), period_end)
        for key in keys:
            stating[key].append(i)
    return copies


def _stop_newer_silver(silver_db: Path, migrations_dir: Path) -> None:
    """Stop (`rebuild.LoadStop`) when a family silver that exists is at a
    schema version newer than `migrations_dir` reaches. Code that old would
    replace it with a silver of its own, older schema. Reads only."""
    for path in silver_paths(silver_db).values():
        if not path.exists():
            continue
        conn = sqlite3.connect(str(path))
        try:
            rebuild.migration_path_stop(conn, migrations_dir, path)
        finally:
            conn.close()


def _open_silver(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(path))
    silver.own_only(path)
    return conn


def _rebuilt(outputs: list[tuple[str, Path]], migrations_dir: Path,
             fill, conns: dict[str, sqlite3.Connection] | None = None) -> None:
    """Build each silver of `outputs` afresh, beside the old one, and put it
    in place once `fill(conns)` has returned (`collectorkit.rebuild`). Until
    then the old files stand, and anything that raises leaves them as they
    were. `fill` commits what it writes."""
    conns = conns or {}
    if not outputs:
        fill(conns)
        return
    (family, path), rest = outputs[0], outputs[1:]
    rebuild.rebuild(
        path, migrations_dir,
        lambda conn, _version: _rebuilt(rest, migrations_dir, fill,
                                        {**conns, family: conn}),
        open_db=_open_silver)


def build(silver_db: Path, bronze_dir: Path, *, signatures: tuple[str, ...],
          migrations_dir: Path, cache_dir: Path | None = None,
          max_workers: int | None = None, workbook: Path | None = None) -> None:
    # Validate the bronze BEFORE touching the existing silver: a mis-pointed
    # --bronze-dir must fail loudly, not silently replace good silver DBs with
    # an empty rebuild (which then zeroes the sources out of gold).
    pdfs = discover_statements(bronze_dir)
    if not pdfs:
        raise SystemExit(
            f"svb load: no statement PDFs in {bronze_dir} — refusing to "
            f"rebuild {silver_db} from an empty bronze. Point --data-dir / "
            f"--bronze-dir at the archive (PDFs live in <data-dir>/bronze/).")
    _stop_newer_silver(silver_db, migrations_dir)
    # Hash then parse every statement (cache replay + process pool) before the
    # existing silver is touched, so a parse crash also leaves the good DBs in
    # place. Inserts still run serially below in sorted-PDF order, preserving the
    # INSERT OR REPLACE last-writer semantics and the per-statement log order.
    shas = [hashlib.sha256(pdf.read_bytes()).hexdigest() for pdf in pdfs]
    results = parse_statements(pdfs, shas, signatures=signatures,
                               cache_dir=cache_dir, max_workers=max_workers)
    # Build a silver only for a family the archive actually holds. An archive
    # holding one family alone would otherwise get an empty DB per absent
    # family sitting beside its own, each indistinguishable from a source whose
    # statements had all been withdrawn.
    # A file that ALREADY exists is still rebuilt even when its family drops
    # out of bronze, so withdrawing a family's statements empties its source in
    # gold rather than leaving the previous load's values standing, and a path
    # some config already names never goes missing.
    present = {res.get("family") for res in results if not res.get("_error")}
    outputs = {family: path for family, path in silver_paths(silver_db).items()
               if family in present or path.exists()}
    _refuse_refused(results, pdfs, bronze_dir, outputs)
    copies = statement_copies(pdfs, shas, results)
    # Brokerage only: the workbook keys its sheets on brokerage serials.
    # An archive with no brokerage statements has no DB to fill and no
    # sheet that could match one. Read before anything is built, so a
    # workbook that does not open stops the load with the old silver whole.
    periods = (derived_marks.read_stated_periods(workbook)
               if pdf_parsers_svbwa.FAMILY_BROKERAGE in outputs else [])

    def fill(conns: dict[str, sqlite3.Connection]) -> None:
        # Paired and linked across the whole archive before anything is
        # written: a cancellation, like a window, reaches back to the
        # account's earlier statements.
        loaded = [(sha, res) for i, (sha, res)
                  in enumerate(zip(shas, results, strict=True))
                  if not res.get("_error") and res.get("family") in conns
                  and i not in copies]
        canceled = pair_cancellations(loaded)
        reversed_ = pair_reversals(loaded)
        left_out = (set(canceled) | set(canceled.values())
                    | set(reversed_) | set(reversed_.values()))
        links = link_statements(loaded, canceled)
        loans = loans_by_suffix(loaded)
        for ref in left_out:  # not written, so not counted
            links.keys.pop(ref, None)
            links.unlinked.pop(ref, None)
        log.info("canceled trades: %d booking(s) left out with their "
                 "cancellation", len(canceled))
        log.info("reversed bookings: %d left out with their reversal",
                 len(reversed_))
        for named, how in ((False, "by quantity"), (True, "by name")):
            reasons = links.census(named=named)
            log.info("instrument links %s: %d row(s) linked, %d not [%s]",
                     how, links.linked(named=named), sum(reasons.values()),
                     ", ".join(f"{k}={v}" for k, v in sorted(reasons.items())))
        holdings = txns = unknown_verbs = 0
        census: Counter[str] = Counter()
        for i, (pdf, sha, res) in enumerate(
                zip(pdfs, shas, results, strict=True)):
            if res.get("_error"):
                log.warning("skip %s: %s", pdf.name, res["_error"])
                census[res["_error"]] += 1
                continue
            if i in copies:
                census["copy"] += 1
                continue
            family = res.get("family") or pdf_parsers_svbwa.FAMILY_UNKNOWN
            census[family] += 1
            if family not in conns:
                log.info("not parsed (%s): %s", family, pdf.name)
                continue
            conn = conns[family]
            for msg in unreadable_sections(res):
                log.warning("refusing %s — %s", pdf.name, msg)
                census["unreadable-section"] += 1
            n = insert_statement(conn, res, sha)
            holdings += n
            t, u = insert_transactions(conn, res, sha, links, left_out, loans)
            txns += t
            unknown_verbs += u
            if n == 0:
                log.info("carry-forward (no holdings, no stated zero): %s",
                         pdf.name)
            if u:
                log.warning("%d activity row(s) in %s carry no recognized "
                            "transaction verb and were not booked", u, pdf.name)
            for msg in reconcile_activity(res):
                log.warning("activity does not reconcile in %s — %s",
                            pdf.name, msg)
            for msg in reconcile_holdings(res):
                log.warning("holdings do not reconcile in %s — %s",
                            pdf.name, msg)
        brokerage = conns.get(pdf_parsers_svbwa.FAMILY_BROKERAGE)
        derived = (insert_derived_marks(brokerage,
                                        derived_marks.marks_of(periods))
                   if brokerage else 0)
        stated = (insert_stated_periods(brokerage, periods, workbook)
                  if brokerage else 0)
        synth = 0
        for conn in conns.values():
            synth += synthesize_masters(conn)
            mark_dump_run(conn)
            conn.commit()
        log.info(
            "svb silver built: %d holdings rows + %d transactions from %d "
            "document(s) [%s], %d derived mark(s), %d stated period(s), "
            "%d unbooked activity row(s), "
            "%d master(s) synthesized across %d silver DB(s)",
            holdings, txns, len(pdfs),
            ", ".join(f"{k}={v}" for k, v in sorted(census.items())),
            derived, stated, unknown_verbs, synth, len(conns),
        )

    # Each family is built beside its old silver and replaces it only once
    # every family is committed, so a crash anywhere in the build leaves the
    # good DBs in place.
    _rebuilt(list(outputs.items()), migrations_dir, fill)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    p.add_argument("--silver-db", type=Path, required=True,
                   help="brokerage silver SQLite path; a deposit and a "
                        "mortgage DB sit beside it when the archive holds "
                        "those families")
    p.add_argument("--bronze-dir", type=Path, required=True,
                   help="root of the statement archive (searched recursively) "
                        "+ signature.txt")
    p.add_argument("--statement-signature", action="append", default=None,
                   help="page-1 signature substring; repeat to accept any one "
                        "of several registrations (else read the lines of "
                        "signature.txt)")
    p.add_argument("--derived-marks", type=Path, default=None,
                   help="performance workbook of month-end account values, used "
                        "to fill the brokerage months no statement covers "
                        "and to record each month's stated flows (default "
                        "<bronze>/derived-marks.xlsx; without it the archive "
                        "stands on its statements alone). A file this flag "
                        "names must exist.")
    p.add_argument("--migrations-dir", type=Path,
                   default=Path(__file__).parent / "migrations")
    p.add_argument("--parse-cache-dir", type=Path,
                   default=extract.cache_root("svb"),
                   help="directory the persistent parse cache lives under, "
                        "in parse-cache/ (default: the collector's cache "
                        "root, $WEALTHDB_CACHE_DIR when set, else "
                        "${XDG_CACHE_HOME:-~/.cache}/wealthdb/svb). A parser "
                        "edit or an extraction-stack upgrade invalidates its "
                        "entries. It holds parsed statement data, so a "
                        "directory inside a secrets directory is refused and "
                        "the build runs without a cache.")
    # svb has no incremental path — build() always rebuilds every DB —
    # so --force parses but cannot change the outcome.
    cli.add_standard_args(p, verb="load", always_rebuilds=True)
    args = p.parse_args(argv)
    cli.configure_logging(args.verbose)
    sigs = read_signatures(args.bronze_dir, args.statement_signature)
    if not sigs:
        log.warning("no signature configured (--statement-signature or "
                    "signature.txt); ingesting every PDF unverified")
    # The default workbook may be absent; one the flag names may not, or a
    # typo would rebuild without the marks and periods the last load had.
    if args.derived_marks is not None and not args.derived_marks.is_file():
        raise SystemExit(
            f"--derived-marks names no file: {args.derived_marks}")
    workbook = args.derived_marks or (args.bronze_dir / _DERIVED_MARKS_FILE)
    try:
        build(args.silver_db, args.bronze_dir, signatures=sigs,
              migrations_dir=args.migrations_dir,
              cache_dir=extract.usable_cache_dir(args.parse_cache_dir),
              workbook=workbook)
    except rebuild.LoadStop as e:
        log.error("%s", e)
        return cli.EXIT_FAILED
    return 0


if __name__ == "__main__":
    sys.exit(main())
