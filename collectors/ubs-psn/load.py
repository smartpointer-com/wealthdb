#!/usr/bin/env python3
"""
ubs-psn silver loader.

Reads bronze dump directories (produced by download.py) and inserts them
into a SQLite silver database. Applies any pending schema migrations on
startup. Each dump is loaded atomically: a failure mid-load rolls back
to the prior state.

Each immediate subdirectory of <bronze-dir> whose name matches the
ubs-psn timestamp format (YYYYMMDDTHHMMSSZ) is considered a dump.
Already-loaded dumps (recorded in dump_runs) are skipped. Inside a dump,
both <ORDERTYPE>.zip (a queue-file pull) and <ORDERTYPE>_<YYYYMMDD>.zip
(a dated archive copy landed by `download --recover`) route to the same
per-order-type loaders; re-delivered batch content converges instead of
duplicating, because every table either upserts on its natural key or
dedups on payload.

Loaded:
  - SDCL / SDCA / SDSA / SDPO / SDFI from ZMD.zip
  - TDFXR / TDFWD / TDOPT / TDMM / TDOTC from ZME.zip (empty <Data>
    sections are skipped)
  - TDCAPI cash-account pricing/interest bookings from ZME.zip
  - TDPOPF monthly portfolio performance from ZME.zip
  - MT535 holdings, with the cost each states, from ZAH.zip
  - MT537 pending securities from ZM5.zip
  - MT940 cash balances + cash_movement events from Z40.zip
  - MT515 trade_confirmation events from ZAG.zip
  - MT566 corporate_action_confirmation events from ZAN.zip

Before loading, a pass fills the cost fields of rows loaded before
migration 0005 from the SWIFT text silver already stores (see
backfill_cost_fields).

ZAY.zip (MT950) is intentionally not loaded — see migration 0001's
header. ZMH (MT536) and the other MT types are not loaded.

Account identifiers are canonicalized at load time (migration 0002):
cash side uses IBAN everywhere (MT940 :25: is translated via
cash_accounts.payload.AcctId), safekeeping side uses the MT535
:97A::SAFE// / UBS AcctId form everywhere (load_sdsa picks AcctId
rather than the dashed ExtAcctId).
"""

from __future__ import annotations

import argparse
import json
import logging
import re
import sqlite3
import sys
import time
import xml.etree.ElementTree as ET
import zipfile
from datetime import datetime, timezone
from pathlib import Path

from collectorkit import bronze, cli, loader, silver
from collectorkit.prune import entry_stats

log = logging.getLogger("ubs-psn.load")

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


# --------------------------------------------------------------------------
# Small helpers
# --------------------------------------------------------------------------

def parse_yymmdd(s: str) -> int:
    """'YYMMDD' (e.g. '260511') -> Unix seconds UTC at 00:00:00.

    UBS PSN consistently uses 2-digit years; YY 00-69 maps to 2000-2069
    and 70-99 to 1970-1999. PSN doesn't ship data older than the contract,
    so this is safe.
    """
    yy, mm, dd = int(s[0:2]), int(s[2:4]), int(s[4:6])
    yyyy = 2000 + yy if yy < 70 else 1900 + yy
    return int(datetime(yyyy, mm, dd, tzinfo=timezone.utc).timestamp())


def canonical_json(obj) -> str:
    """Compact JSON, sorted keys. Used both for storage and for dedup compare.

    Delegates to the shared serializer with ``ascii=True``
    (``ensure_ascii``): the encoding is part of the dedup key, so it stays
    stable."""
    return silver.canonical_json(obj, ascii=True)


_FILENAME_DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})_")


def file_snapshot_at(fname: str) -> int | None:
    """Extract the 'YYYY-MM-DD_' prefix from a PSN filename and return
    Unix seconds at 00:00 UTC of that date. Returns None if absent.

    Every PSN-emitted file inside a dump zip is named
    '<YYYY-MM-DD>_<ZTYPE>_<...>.{xml,txt}' where the date is the as-of
    date of the data, NOT the dump-retrieval date. This is the natural
    `snapshot_at` value for the silver rows derived from that file —
    using it (rather than the dump-directory timestamp) lets a single
    dump correctly land multiple as-of dates when download.py was
    skipped for a day and the next dump arrives with a catch-up batch.
    """
    m = _FILENAME_DATE_RE.match(fname)
    if not m:
        return None
    return int(datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                        tzinfo=timezone.utc).timestamp())


# --------------------------------------------------------------------------
# Database / migrations
# --------------------------------------------------------------------------

# open_db + schema versioning + the migration runner live in
# collectorkit.silver. The load frame wraps each dump in one transaction
# on a connection from silver's default-isolation opener (mkdir + connect +
# foreign keys + WAL, no row_factory): the loaders read rows by position.
open_db = silver.open_db_default_isolation


# --------------------------------------------------------------------------
# UBS XML helpers
# --------------------------------------------------------------------------

# Per-batch noise fields that change every nightly run even when content is
# semantically identical. Stripped for content-based dedup of slow-changing
# master data. Bronze keeps the originals on disk.
PSN_HEADER_NOISE = ("DWHMsgId", "MsqSeqNo", "CrtnDtTm")


def _strip_ns(tag: str) -> str:
    """Drop the {namespace} prefix from an etree element tag."""
    return re.sub(r"^\{[^}]+\}", "", tag)


def elem_to_dict(elem: ET.Element) -> dict:
    """Recursively convert an XML element into a nested dict/list/str.

    Each element becomes {tag: text_or_children}. Repeated child tags
    collapse into a list. Leaf text is stored as a string.
    """
    tag = _strip_ns(elem.tag)
    children = list(elem)
    if not children:
        return {tag: (elem.text or "").strip()}
    out: dict = {}
    for c in children:
        ctag = _strip_ns(c.tag)
        sub = elem_to_dict(c)[ctag]
        if ctag in out:
            if isinstance(out[ctag], list):
                out[ctag].append(sub)
            else:
                out[ctag] = [out[ctag], sub]
        else:
            out[ctag] = sub
    return {tag: out}


_WRAPPER_RE = re.compile(r"^(Clnt\w+Data|\w+RateData)$")


def parse_psn_xml(xml_bytes: bytes) -> tuple[str, list[ET.Element]]:
    """Return (type_code, entities) at the natural-entity level.

    `type_code` is the value of <TypeCd> in the header (e.g. 'SDCL', 'TDFXR').
    `entities` is the list of immediate children of <Data>, with one
    transparent auto-descent applied: when every child of <Data> has a
    tag that matches `Clnt<X>Data` or `<X>RateData` (a per-client or
    per-feed wrapper), the children of each wrapper take its place, in
    document order. This makes SDCA (<ClntCshAcctData>), SDSA
    (<ClntSfkData>), SDPO (<ClntPrtflCompData>), TDFWD
    (<ClntFwdCtrctData>), TDFXR (<ForeignExchangeRateData>), etc. look
    the same to loaders as SDFI/SDCL (no wrapper), whether the file
    holds one client's wrapper or several.

    A wrapper that stands beside other elements is not descended into.
    No loader reads its rows, so a warning names it.

    Empty <Data> -> empty list.
    """
    root = ET.fromstring(xml_bytes)
    type_code = None
    data_elem = None
    for e in root.iter():
        t = _strip_ns(e.tag)
        if t == "TypeCd" and type_code is None:
            type_code = (e.text or "").strip()
        elif t == "Data":
            data_elem = e
            break
    if type_code is None:
        raise ValueError("PSN XML missing <TypeCd>")
    if data_elem is None:
        return type_code, []
    entities = list(data_elem)
    # One-level transparent descent into the per-client wrappers.
    wrappers = [e for e in entities if _WRAPPER_RE.match(_strip_ns(e.tag))]
    if wrappers and len(wrappers) == len(entities):
        entities = [child for w in wrappers for child in w]
    elif wrappers:
        log.warning(
            "PSN XML of type %s: <%s> stands beside other elements under "
            "<Data>; its rows are not read",
            type_code, _strip_ns(wrappers[0].tag))
    return type_code, entities


def deep_find(d, key: str) -> str | None:
    """Depth-first search for the first leaf string under `key` anywhere
    in a nested dict/list parsed-XML structure. Returns None if missing.
    """
    if isinstance(d, dict):
        if key in d and isinstance(d[key], str):
            return d[key]
        for v in d.values():
            r = deep_find(v, key)
            if r is not None:
                return r
    elif isinstance(d, list):
        for v in d:
            r = deep_find(v, key)
            if r is not None:
                return r
    return None


def strip_header_noise(payload_obj):
    """Drop per-batch noise from the parsed PSN payload so dedup works."""
    if isinstance(payload_obj, dict):
        return {
            k: strip_header_noise(v)
            for k, v in payload_obj.items()
            if k not in PSN_HEADER_NOISE
        }
    if isinstance(payload_obj, list):
        return [strip_header_noise(v) for v in payload_obj]
    return payload_obj


# --------------------------------------------------------------------------
# SWIFT MT helpers (block-tag format)
# --------------------------------------------------------------------------

_MT_BLOCK4_RE = re.compile(r"\{4:\s*(.*?)\s*-\}", re.S)
_BAL_RE = re.compile(r"^([CD])R?(\d{6})([A-Z]{3})([0-9,]+)$")
_TAG_LINE_RE = re.compile(r"^:([0-9A-Z]+):(.*)$")
# ISIN inside a :35B: value: the literal token followed by a 12-char code.
_ISIN_RE = re.compile(r"ISIN\s+([A-Z0-9]{12})")


def parse_mt_block4(text: str) -> list[tuple[str, str]]:
    """Yield (tag, value) for each :tag: in block 4.

    Values may span multiple lines; continuation lines (lines that do not
    start with ':TAG:') are joined with '\n'. Tag is the part between the
    first two colons (e.g. '97A', '60F'). Qualifier sub-tags like
    '::SAFE//xxx' stay in the value.
    """
    m = _MT_BLOCK4_RE.search(text)
    if not m:
        return []
    body = m.group(1)
    out: list[tuple[str, str]] = []
    current_tag: str | None = None
    current_val: list[str] = []
    for line in body.splitlines():
        mm = _TAG_LINE_RE.match(line)
        if mm:
            if current_tag is not None:
                out.append((current_tag, "\n".join(current_val).rstrip()))
            current_tag = mm.group(1)
            current_val = [mm.group(2)]
        else:
            if current_tag is not None:
                current_val.append(line)
    if current_tag is not None:
        out.append((current_tag, "\n".join(current_val).rstrip()))
    return out


def parse_mt_balance(s: str) -> dict | None:
    """Parse :60F: / :62F: / :64: UBS balance line, form <C|D>YYMMDD<CCY><amount>."""
    m = _BAL_RE.match(s)
    if not m:
        return None
    cd, yymmdd, ccy, amt = m.groups()
    return {
        "credit_debit": cd,
        "date_unix": parse_yymmdd(yymmdd),
        "currency_iso": ccy,
        "amount": amt.replace(",", "."),
    }


def _swift_decimal(s: str) -> float | None:
    """'1234,56' (SWIFT comma decimal, trailing comma allowed) -> 1234.56."""
    try:
        return float(s.rstrip(",").replace(",", "."))
    except ValueError:
        return None


def _parse_amount_ccy(s: str | None) -> tuple[str | None, float | None]:
    """Parse '[N]<CCY><amount-with-comma>' (e.g. 'XXX1234,56') into
    ('XXX', 1234.56). The optional leading `N` is ISO 15022's sign for a
    negative amount."""
    if not s:
        return None, None
    m = re.match(r"^(N?)([A-Z]{3})([0-9.,]+)", s)
    if not m:
        return None, None
    amount = _swift_decimal(m.group(3))
    if amount is not None and m.group(1):
        amount = -amount
    return m.group(2), amount


def _extract_safe_id(fields: list[tuple[str, str]]) -> str | None:
    """Return the safekeeping account ID from a `:97A::SAFE//<id>` field
    in a parsed MT block 4, or None if absent. Used by every MT loader
    whose subject is a single safekeeping account.
    """
    for tag, val in fields:
        if tag == "97A":
            m = re.match(r"^:SAFE//(.+)$", val, re.S)
            if m:
                return m.group(1).strip()
    return None


# --------------------------------------------------------------------------
# Zip helpers
# --------------------------------------------------------------------------

def readable_zips(dump_dir: Path) -> list[Path]:
    """The dump's ``Z*.zip`` files that read whole, in name order.

    A file that is no zip, or that holds an entry whose checksum fails,
    is left out with a warning, so one bad file stops neither its dump
    nor a later one. The file stays where it is.
    """
    out: list[Path] = []
    for zip_path in sorted(dump_dir.glob("Z*.zip")):
        try:
            with zipfile.ZipFile(zip_path) as zf:
                bad = zf.testzip()
        except zipfile.BadZipFile:
            bad = zip_path.name
        if bad is not None:
            log.warning("%s/%s: not a valid zip, left out; fetch the batch "
                        "with download --recover",
                        dump_dir.name, zip_path.name)
            continue
        out.append(zip_path)
    return out


def iter_zip_entries(zip_path: Path, suffix: str | None = None):
    """Yield (filename, bytes) for each entry of a zip, optionally filtered."""
    with zipfile.ZipFile(zip_path) as zf:
        for info in zf.infolist():
            if info.is_dir():
                continue
            if suffix and not info.filename.endswith(suffix):
                continue
            yield info.filename, zf.read(info.filename)


# --------------------------------------------------------------------------
# PSN XML loaders (slow-changing master data — content-dedup)
# --------------------------------------------------------------------------

def _insert_if_changed_master(
    conn, table: str, pk_cols: tuple[str, ...], pk_vals: tuple,
    payload_canon: str, snapshot_at: int,
    extra_cols: tuple[tuple[str, object], ...] = (),
) -> int:
    """Insert a row into `table` only if the most recent row *at or
    before* `snapshot_at` for the same PK suffix (everything after
    snapshot_at) has a different payload.

    Returns 1 if inserted, 0 if deduped.

    Bounding the compare at the file's as-of date (rather than the
    globally most recent row) is what makes a recovered dated archive
    copy converge: a replayed batch whose content has since changed
    dedups against the change-point row it originally landed as (or
    deduped against), instead of diffing against later data and
    colliding with an already-occupied key. INSERT OR REPLACE covers
    the remaining exact-key case — a redelivery carrying a *different*
    payload for the same as-of date replaces that date's row.

    The bound has one limit. A batch that equals the row before it adds
    no row, so nothing records its as-of date. When a batch that was
    never loaded is recovered between two equal ones, its row stays the
    latest until the later batch is loaded again. A recovery of the
    whole archive (``download --recover`` without ``--lookback``) brings
    that later batch in the same run.

    `extra_cols` are non-PK columns whose values come from the row being
    inserted (e.g. promoted-from-payload fields like portfolio_external_id).
    They are not part of the dedup compare — payload is the canonical
    source — but they will reflect the most recent value on every insert.
    """
    where = " AND ".join(f"{c} = ?" for c in pk_cols)
    row = conn.execute(
        f"SELECT payload FROM {table} WHERE {where} "
        f"AND snapshot_at <= ? ORDER BY snapshot_at DESC LIMIT 1",
        pk_vals + (snapshot_at,),
    ).fetchone()
    if row is not None and row[0] == payload_canon:
        return 0
    cols = ("snapshot_at",) + pk_cols \
           + tuple(c for c, _ in extra_cols) + ("payload",)
    vals = (snapshot_at,) + pk_vals \
           + tuple(v for _, v in extra_cols) + (payload_canon,)
    return silver.upsert_rows(conn, table, cols, [vals])


def _find_text(parsed: dict, *path: str) -> str | None:
    """Walk a parsed-XML dict by tag-name path; return leaf string or None."""
    cur = parsed
    for p in path:
        if not isinstance(cur, dict) or p not in cur:
            return None
        cur = cur[p]
    return cur if isinstance(cur, str) else None


def load_sdcl(conn, snapshot_at, relationship_id, entities):
    """One row per client per snapshot. SDCL typically has 1 <ClntInfo>."""
    n = 0
    for elem in entities:
        if _strip_ns(elem.tag) != "ClntInfo":
            continue
        parsed = elem_to_dict(elem)["ClntInfo"]
        client_id = _find_text(parsed, "ClntId")
        if not client_id:
            log.warning("SDCL entity missing ClntId — skipping")
            continue
        payload = canonical_json(strip_header_noise(parsed))
        n += _insert_if_changed_master(
            conn, "account_holders",
            ("relationship_id", "client_external_id"),
            (relationship_id, client_id),
            payload, snapshot_at,
        )
    return n


def load_sdca(conn, snapshot_at, relationship_id, entities):
    """One row per cash account per snapshot. IBAN as account_external_id.

    `portfolio_external_id` is promoted from payload.PrtflId (nullable —
    standalone bank accounts have no portfolio assignment).
    """
    n = 0
    for elem in entities:
        if _strip_ns(elem.tag) != "CshAcctInfo":
            continue
        parsed = elem_to_dict(elem)["CshAcctInfo"]
        iban = parsed.get("Iban")
        if not iban:
            log.warning("SDCA entity missing Iban — skipping")
            continue
        prtfl_id = parsed.get("PrtflId") or deep_find(parsed, "PrtflId")
        payload = canonical_json(strip_header_noise(parsed))
        n += _insert_if_changed_master(
            conn, "cash_accounts",
            ("relationship_id", "account_external_id"),
            (relationship_id, iban),
            payload, snapshot_at,
            extra_cols=(("portfolio_external_id", prtfl_id),),
        )
    return n


def load_sdsa(conn, snapshot_at, relationship_id, entities):
    """One row per safekeeping account per snapshot.

    Account ID is `AcctId` (the MT535/`:97A::SAFE//` form) — the same
    form used in `holdings` and the safekeeping-side
    `events.account_external_id`. UBS also emits `ExtAcctId` as a
    dashed display form, kept in payload for trace.

    `portfolio_external_id` is promoted from payload.PrtflId (nullable).
    """
    n = 0
    for elem in entities:
        if _strip_ns(elem.tag) != "SfkInfo":
            continue
        parsed = elem_to_dict(elem)["SfkInfo"]
        acct = parsed.get("AcctId") or parsed.get("ExtAcctId")
        if not acct:
            log.warning("SDSA entity missing AcctId — skipping")
            continue
        prtfl_id = parsed.get("PrtflId") or deep_find(parsed, "PrtflId")
        payload = canonical_json(strip_header_noise(parsed))
        n += _insert_if_changed_master(
            conn, "safekeeping_accounts",
            ("relationship_id", "account_external_id"),
            (relationship_id, acct),
            payload, snapshot_at,
            extra_cols=(("portfolio_external_id", prtfl_id),),
        )
    return n


def load_sdpo(conn, snapshot_at, relationship_id, entities):
    """SDPO is a flat sequence (after parse_psn_xml's descent into
    <ClntPrtflCompData>) of <ClntKey>, then alternating <PrtflKey> and
    <PrtflElmntData> sibling groups. PrtflKey acts as a "section header";
    each <PrtflKey> opens a new portfolio and the following <PrtflElmntData>
    elements belong to it until the next <PrtflKey>. One row per portfolio.
    """
    current: dict | None = None
    n = 0
    for child in entities:
        tag = _strip_ns(child.tag)
        if tag == "ClntKey":
            continue                                  # client-level metadata, drop
        if tag == "PrtflKey":
            if current is not None:
                n += _flush_portfolio(conn, snapshot_at, relationship_id, current)
            current = {
                "PrtflKey": elem_to_dict(child)["PrtflKey"],
                "PrtflElmntData": [],
            }
        elif tag == "PrtflElmntData" and current is not None:
            current["PrtflElmntData"].append(
                elem_to_dict(child)["PrtflElmntData"]
            )
    if current is not None:
        n += _flush_portfolio(conn, snapshot_at, relationship_id, current)
    return n


def _flush_portfolio(conn, snapshot_at, relationship_id, portfolio) -> int:
    key = portfolio["PrtflKey"] if isinstance(portfolio["PrtflKey"], dict) else {}
    pid = key.get("PrtflId")
    if not pid:
        log.warning("SDPO portfolio missing PrtflId — skipping")
        return 0
    base_ccy = key.get("PrtflCcyIsoCd")        # promoted as base_currency
    payload = canonical_json(strip_header_noise(portfolio))
    return _insert_if_changed_master(
        conn, "portfolios",
        ("relationship_id", "portfolio_external_id"),
        (relationship_id, pid),
        payload, snapshot_at,
        extra_cols=(("base_currency", base_ccy),),
    )


def load_sdfi(conn, snapshot_at, relationship_id, entities):
    """One row per instrument per snapshot. ISIN is located anywhere
    inside <FiInfo> via a depth-first search (UBS nests it differently
    depending on instrument class)."""
    n = 0
    for elem in entities:
        if _strip_ns(elem.tag) != "FiInfo":
            continue
        parsed = elem_to_dict(elem)["FiInfo"]
        isin = deep_find(parsed, "ISIN")
        if not isin:
            log.debug("SDFI entity missing ISIN — skipping")
            continue
        payload = canonical_json(strip_header_noise(parsed))
        n += _insert_if_changed_master(
            conn, "instruments",
            ("relationship_id", "isin"),
            (relationship_id, isin),
            payload, snapshot_at,
        )
    return n


# --------------------------------------------------------------------------
# PSN XML loaders (daily state / open contracts)
# --------------------------------------------------------------------------

def load_tdfxr(conn, snapshot_at, entities):
    """One row per (snapshot, base, quote) currency from
    <ForeignExchangeRateInfo>.

    Snapshot table — no content-dedup, rates change every batch. The
    base currency lives in the <ForeignExchangeRateBase> sibling block
    (singleton) and is hoisted onto each quote row's payload. Upsert on
    the (snapshot, base, quote) key so a re-delivered batch (the same
    file content arriving again via a recovered dated archive copy)
    converges on identical rows instead of colliding.
    """
    base_ccy = None
    base_meta = None
    for elem in entities:
        if _strip_ns(elem.tag) == "ForeignExchangeRateBase":
            base_meta = elem_to_dict(elem)["ForeignExchangeRateBase"]
            base_ccy = base_meta.get("BaseCcyIsoCd")
            break
    if not base_ccy:
        log.warning("TDFXR missing base currency — skipping")
        return 0

    rows = []
    for elem in entities:
        if _strip_ns(elem.tag) != "ForeignExchangeRateInfo":
            continue
        parsed = elem_to_dict(elem)["ForeignExchangeRateInfo"]
        quote_ccy = parsed.get("CcyIsoCd")
        if not quote_ccy:
            continue
        full = {"_base": base_meta, **parsed}
        rows.append((snapshot_at, base_ccy, quote_ccy,
                     canonical_json(strip_header_noise(full))))
    if rows:
        conn.executemany(
            "INSERT OR REPLACE INTO fx_rates"
            "(snapshot_at, base_currency_iso, quote_currency_iso, payload) "
            "VALUES (?, ?, ?, ?)",
            rows,
        )
    return len(rows)


def _load_contract_table(conn, snapshot_at, relationship_id, entities,
                         child_tag, table) -> int:
    """Generic per-contract loader: iterate sibling <child_tag> entities
    (after parse_psn_xml's wrapper descent) and insert one snapshot row
    each. Upsert on the (snapshot, relationship, contract) key so a
    re-delivered batch (a recovered dated archive copy carrying content
    already loaded from the queue file) converges instead of colliding.
    """
    n = 0
    for child in entities:
        if _strip_ns(child.tag) != child_tag:
            continue
        parsed = elem_to_dict(child)[child_tag]
        cid = deep_find(parsed, "CtrctId") or deep_find(parsed, "ExtCtrctId")
        if not cid:
            log.warning("%s contract missing contract ID — skipping", table)
            continue
        payload = canonical_json(strip_header_noise(parsed))
        conn.execute(
            f"INSERT OR REPLACE INTO {table}"
            "(snapshot_at, relationship_id, contract_external_id, payload) "
            "VALUES (?, ?, ?, ?)",
            (snapshot_at, relationship_id, str(cid), payload),
        )
        n += 1
    return n


def load_tdfwd(conn, snapshot_at, relationship_id, entities):
    return _load_contract_table(conn, snapshot_at, relationship_id, entities,
                                "FwdCtrctInf", "forward_contracts")


def load_tdcapi(conn, snapshot_at, relationship_id, entities):
    """One row per (snapshot, account, settlement) from TDCAPI.

    Each <CshAcctPricingAndInterestInfo> is a single service-charge or
    interest booking line; UBS emits multiple per account per day.
    Uniqueness within a snapshot is (AcctId, SttlmId, SttlmBkngNum);
    the last two combine into settlement_external_id.

    AcctId is canonicalized to IBAN via cash_accounts.payload.AcctId
    (same convention as MT940). If the lookup misses (SDCA not yet
    loaded for this account), the raw AcctId is stored with a warning;
    the row keeps that form, since no later load revisits it.
    """
    n = 0
    for elem in entities:
        if _strip_ns(elem.tag) != "CshAcctPricingAndInterestInfo":
            continue
        parsed = elem_to_dict(elem)["CshAcctPricingAndInterestInfo"]
        acct_mt = parsed.get("AcctId")
        sttlm_id = parsed.get("SttlmId")
        bkng_num = parsed.get("SttlmBkngNum")
        if not acct_mt or not sttlm_id or not bkng_num:
            log.warning("TDCAPI info missing AcctId/SttlmId/SttlmBkngNum — skipping")
            continue
        iban = _resolve_iban(conn, relationship_id, acct_mt)
        if iban is None:
            log.warning(
                "TDCAPI: no IBAN mapping for %s (no cash_accounts row found); "
                "falling back to raw AcctId for this dump", bronze.log_id(acct_mt))
            iban = acct_mt
        settlement_id = f"{sttlm_id}:{bkng_num}"
        payload = canonical_json(strip_header_noise(parsed))
        conn.execute(
            "INSERT OR REPLACE INTO cash_account_pricing"
            "(snapshot_at, relationship_id, account_external_id, "
            " settlement_external_id, payload) VALUES (?, ?, ?, ?, ?)",
            (snapshot_at, relationship_id, iban, settlement_id, payload),
        )
        n += 1
    return n


def load_tdpopf(conn, snapshot_at, relationship_id, entities):
    """One row per (snapshot, portfolio) from TDPOPF.

    UBS emits TDPOPF monthly. Each <PrtflKey> carries a PrtflId and one
    or more <PrtflPerfData> blocks (MONTHLY, YTD, ...); the payload
    keeps them nested together so consumers can pick the period they
    care about without a separate table.
    """
    n = 0
    for elem in entities:
        if _strip_ns(elem.tag) != "PrtflKey":
            continue
        parsed = elem_to_dict(elem)["PrtflKey"]
        pid = parsed.get("PrtflId")
        if not pid:
            log.warning("TDPOPF PrtflKey missing PrtflId — skipping")
            continue
        payload = canonical_json(strip_header_noise(parsed))
        conn.execute(
            "INSERT OR REPLACE INTO portfolio_performance"
            "(snapshot_at, relationship_id, portfolio_external_id, payload) "
            "VALUES (?, ?, ?, ?)",
            (snapshot_at, relationship_id, pid, payload),
        )
        n += 1
    return n


# --------------------------------------------------------------------------
# SWIFT MT loaders
# --------------------------------------------------------------------------

# The cost a holding states, as promoted onto `holdings` (migration 0005).
HOLDING_COST_COLUMNS = (
    "cost_basis", "cost_currency", "average_cost",
    "acquisition_fx_rate", "acquisition_fx_from", "acquisition_fx_to",
)

# UBS appends the average cost and the average acquisition FX rate to a
# holding as `:70C::SUBB//` narrative lines, each wrapping an ISO 15022
# field: `?AQPR:90A::AVER//INDC/<CCY><amount>` and
# `?AFXH:92B::AEXR//<from>/<to>/<rate>`. An average cost quoted other
# than as a currency amount (a percent of nominal, say) does not match
# and stays unpromoted.
_AVER_RE = re.compile(r"::AVER//[A-Z]{4}/(N?[A-Z]{3}[0-9.,]+)")
_AEXR_RE = re.compile(r"::AEXR//([A-Z]{3})/([A-Z]{3})/([0-9.,]+)")


def _holding_cost(entries: dict[str, list[str]]) -> tuple:
    """The cost one MT535 holding states, in HOLDING_COST_COLUMNS order.

    `entries` is the FIN block as `holdings.payload.fields` stores it
    (tag -> values). Read, as printed:

      - `:19A::BOOK//<CCY><amount>`: the holding's total book cost.
      - `AVER` in the `:70C::SUBB//` narrative: the average unit cost.
      - `AEXR` in the same narrative: the average acquisition FX rate,
        where one unit of `from` is `rate` units of `to`.

    `AHOD`, also in the narrative, is not promoted: it restates BOOK.
    BOOK and AVER share one currency, `cost_currency`. Should they ever
    differ, the average cost stays NULL rather than carry the wrong
    label. Every value a holding does not state is NULL.
    """
    book_ccy, book = None, None
    for v in entries.get("19A", []):
        if v.startswith(":BOOK//"):
            book_ccy, book = _parse_amount_ccy(v[len(":BOOK//"):])
            break

    narrative = "\n".join(entries.get("70C", []))
    aver_ccy, aver = None, None
    m = _AVER_RE.search(narrative)
    if m:
        aver_ccy, aver = _parse_amount_ccy(m.group(1))
    if book is not None and aver is not None and aver_ccy != book_ccy:
        log.warning("MT535 holding states AVER in %s but BOOK in %s; "
                    "average cost left NULL", aver_ccy, book_ccy)
        aver = None
    cost_ccy = (book_ccy if book is not None
                else aver_ccy if aver is not None else None)

    fx_rate, fx_from, fx_to = None, None, None
    m = _AEXR_RE.search(narrative)
    if m:
        fx_from, fx_to = m.group(1), m.group(2)
        fx_rate = _swift_decimal(m.group(3))
    return book, cost_ccy, aver, fx_rate, fx_from, fx_to


def load_mt535(conn, snapshot_at, relationship_id, mt_text):
    """MT535 Statement of Holdings.

    One MT535 message per safekeeping account. Body has
        :97A::SAFE//<safekeeping_id>
        :16R:FIN ... :16S:FIN     (repeated, one per holding)
    From each FIN block the loader extracts the ISIN from :35B:, promotes
    the cost the holding states (see _holding_cost) and stores the whole
    block content as the holdings.payload.
    """
    fields = parse_mt_block4(mt_text)
    safe = _extract_safe_id(fields)
    if not safe:
        log.debug("MT535 missing :97A::SAFE//, skipping")
        return 0

    n = 0
    # Re-parse block 4 in sequence to find FIN sub-sequences.
    sequence: list[tuple[str, str]] = []
    in_fin = False
    for tag, val in fields:
        if tag == "16R" and val == "FIN":
            in_fin = True
            sequence = []
            continue
        if tag == "16S" and val == "FIN":
            in_fin = False
            # extract ISIN from :35B:
            isin = None
            entries = {}
            for t, v in sequence:
                if t == "35B" and not isin:
                    m = _ISIN_RE.search(v)
                    if m:
                        isin = m.group(1)
                entries.setdefault(t, []).append(v)
            if not isin:
                continue
            payload = canonical_json({"safekeeping": safe, "fields": entries})
            conn.execute(
                "INSERT OR REPLACE INTO holdings"
                "(snapshot_at, relationship_id, safekeeping_external_id, isin, "
                f"{', '.join(HOLDING_COST_COLUMNS)}, payload) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (snapshot_at, relationship_id, safe, isin,
                 *_holding_cost(entries), payload),
            )
            n += 1
            continue
        if in_fin:
            sequence.append((tag, val))
    return n


def load_mt537(conn, snapshot_at, relationship_id, mt_text):
    """MT537 Pending Transactions. One message per safekeeping account.

    Header-only "no activity" messages are stored as such — payload
    carries ACTI//N so consumers can tell.
    """
    fields = parse_mt_block4(mt_text)
    safe = _extract_safe_id(fields)
    if not safe:
        return 0

    payload = canonical_json({"fields": [(t, v) for t, v in fields]})
    conn.execute(
        "INSERT OR REPLACE INTO pending_securities"
        "(snapshot_at, relationship_id, safekeeping_external_id, payload) "
        "VALUES (?, ?, ?, ?)",
        (snapshot_at, relationship_id, safe, payload),
    )
    return 1


def _resolve_iban(conn, relationship_id: str,
                  acct_mt_form: str) -> str | None:
    """Look up the IBAN for an MT940 ':25:'-style account number.

    Uses the most-recent `cash_accounts` row (across all snapshots,
    within the same relationship) whose payload `AcctId` matches.
    Returns the IBAN, or None if no mapping is known yet (e.g. a dump
    that contains MT940 but no SDCA, before any earlier dump has
    loaded SDCA for this relationship).
    """
    row = conn.execute(
        "SELECT account_external_id FROM cash_accounts "
        "WHERE relationship_id = ? "
        "  AND json_extract(payload, '$.AcctId') = ? "
        "ORDER BY snapshot_at DESC LIMIT 1",
        (relationship_id, acct_mt_form),
    ).fetchone()
    return row[0] if row else None


def load_mt940(conn, snapshot_at, relationship_id, mt_text):
    """MT940 Customer Statement.

    Produces:
      - cash_balances rows  (opening :60F:, closing :62F:, optional
        available :64:)
      - N events rows of kind='cash_movement'  (one per :61: line)

    A statement that runs over several messages closes every page but
    the last with an intermediate balance (:62M:) and opens the next
    with one (:60M:). A page's intermediate balances bound its period
    for the statement mark and give its currency; no balance row is
    written from them.

    DELETE-then-INSERT for the events, scoped to the statement that owns
    them: every row records the statement it was booked from (payload
    `statement`), and re-loading a statement deletes exactly the rows
    carrying that mark before writing the ones it now carries. So a
    re-delivered statement still converges, and an entry the bank has
    since amended away still disappears.

    Scoping the delete to a *value-date range* instead deletes by a
    date that does not say which statement a row belongs to. A :61:
    line carries both a booking date and a value date, and the row is
    timestamped with the value date; nothing keeps that value date
    inside the :60F:/:62F: window the entry was booked in. UBS does
    book forward: an entry booked on the 7th for value on the 9th
    arrives in the statement that closes on the 7th, lands outside that
    statement's own window, and is then deleted — and never
    re-inserted — by the next statement, whose window does cover the
    9th. The loss is silent, permanent, and bounded only by how often
    the bank value-dates forward.
    """
    fields = parse_mt_block4(mt_text)
    if not fields:
        return (0, 0)

    account: str | None = None
    statement_no: str | None = None
    opening: dict | None = None
    closing: dict | None = None
    # The intermediate balances of one page of a longer statement.
    page_opening: dict | None = None
    page_closing: dict | None = None
    available: dict | None = None
    # (parsed_61, [86 lines following]); parsed_61 is None when the :61:
    # line did not match the SWIFT shape — see filter below.
    movements: list[tuple[dict | None, list[str]]] = []

    for tag, val in fields:
        if tag == "25":
            account = val.strip()
        elif tag == "28C":
            statement_no = val.strip()
        elif tag == "60F":
            opening = parse_mt_balance(val)
        elif tag == "62F":
            closing = parse_mt_balance(val)
        elif tag == "60M":
            page_opening = parse_mt_balance(val)
        elif tag == "62M":
            page_closing = parse_mt_balance(val)
        elif tag == "64":
            available = parse_mt_balance(val)
        elif tag == "61":
            parsed = _parse_mt940_61(val)
            if parsed is None:
                # Digits masked: the line carries dates, an amount and the
                # bank's reference.
                log.warning(
                    "MT940 :61: did not match expected shape; "
                    "dropping this movement and any following :86: narrative: %r",
                    re.sub(r"\d", "#", val.split("\n", 1)[0]),
                )
            movements.append((parsed, []))
        elif tag == "86" and movements:
            # Narrative attaches to the most recent :61:; if that :61: was
            # unparseable, the whole pair (with this narrative) is filtered
            # out below.
            movements[-1][1].append(val)

    # Drop unparseable movements before the insert loop so the eid-synthesis
    # path below can rely on every parsed_61 having the expected keys.
    movements = [(p, n) for p, n in movements if p is not None]

    period_open = opening or page_opening
    period_close = closing or page_closing
    if not account or not period_close:
        log.warning("MT940 missing :25: or its closing balance (:62F: or "
                    ":62M:) — skipping")
        return (0, 0)

    # Canonicalize :25: → IBAN via cash_accounts.payload.AcctId lookup.
    # SDCA loads earlier in the same dump transaction, so within a normal
    # daily dump the lookup hits the row inserted seconds ago; cross-dump
    # lookups also work because cash_accounts is append-only.
    raw_acct = account
    iban = _resolve_iban(conn, relationship_id, raw_acct)
    if iban is None:
        log.warning(
            "MT940: no IBAN mapping for %s (no cash_accounts row found); "
            "falling back to raw MT940 form for this dump",
            bronze.log_id(raw_acct),
        )
    else:
        account = iban

    currency = period_close["currency_iso"]
    balances_inserted = 0
    for kind_value, bal in (("opening", opening), ("closing", closing),
                             ("available", available)):
        if bal is None:
            continue
        conn.execute(
            "INSERT OR REPLACE INTO cash_balances"
            "(snapshot_at, relationship_id, account_external_id, balance_kind, "
            " currency_iso, payload) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (snapshot_at, relationship_id, account, kind_value, bal["currency_iso"],
             canonical_json(bal)),
        )
        balances_inserted += 1

    # Which statement this is, in the bank's own terms: the :28C:
    # statement number over the period the statement covers. The number
    # alone climbs and then restarts on the bank's own cycle, and the
    # period alone is only as trustworthy as the two balance lines, so
    # the mark carries both — it has to identify one statement for as
    # long as silver keeps its rows, not merely until the number comes
    # round again. It is derived from the statement's own content, so every
    # delivery of the same statement (queue pull and dated archive copy
    # alike) computes the same mark and deletes the same rows.
    period_end = period_close["date_unix"]
    period_start = period_open["date_unix"] if period_open else period_end
    if not statement_no:
        # The tag is the only half of the mark the bank chooses; the other
        # half is the period, and UBS closes a Z40 statement every day, so
        # without :28C: two statements it issued for the same account and
        # day are indistinguishable and the second would delete the first's
        # rows and re-insert only its own. A Z40 statement carries the
        # tag, so this is a shout rather than a fallback: the merge would
        # otherwise be silent, and a loud line in the load log is what makes
        # it findable if UBS ever stops sending it.
        log.warning(
            "MT940 for %s covering %d has no :28C: statement number; its "
            "rows are identified by the period alone",
            bronze.log_id(raw_acct), period_end,
        )
    statement = f"{period_start}:{period_end}:{statement_no or ''}"
    conn.execute(
        "DELETE FROM events WHERE account_external_id = ? AND kind = 'cash_movement' "
        "AND json_extract(payload, '$.statement') = ?",
        (account, statement),
    )
    events_inserted = 0
    # How many rows this statement has already minted under each id base.
    # UBS does not give every entry its own :61: bank reference: when it
    # charges for a transfer it books the charge (NCHG) under the same
    # reference as the transfer (NTRF) it belongs to. Keyed on the
    # reference alone, the second entry would REPLACE the first. So the
    # reference names the *pair*, and an entry's position within the
    # pair tells it apart from its sibling. A re-delivered statement
    # prints the same lines in the same order, so the position is as
    # stable across re-loads as the reference is. The first occurrence
    # keeps the bare id, so a single-entry reference keeps the plain
    # reference-based id.
    #
    # An id that a row of another statement holds is passed over the same
    # way: the entry takes the next free position, so it does not replace
    # that row. This statement's own rows are deleted above, so a row
    # found under an id belongs to another statement or carries no mark;
    # a row without a mark is replaced.
    occurrence: dict[str, int] = {}
    for parsed_61, narrative in movements:
        # event_external_id: prefer the bank reference; fall back to a deterministic
        # synthesis from (account, value_date, sign, amount, customer_ref).
        bank_ref = parsed_61.get("bank_ref")
        if bank_ref:
            base = f"mt940:{account}:{bank_ref}"
        else:
            base = (f"mt940:{account}:{parsed_61['value_date']}:"
                    f"{parsed_61['credit_debit']}:{parsed_61['amount']}:"
                    f"{parsed_61.get('customer_ref','')}")
        n = occurrence.get(base, 0)
        while True:
            eid = base if n == 0 else f"{base}#{n}"
            held = conn.execute(
                "SELECT json_extract(payload, '$.statement') FROM events "
                "WHERE event_external_id = ?", (eid,)).fetchone()
            if held is None or held[0] is None:
                break
            n += 1
        occurrence[base] = n + 1
        payload = canonical_json({
            **parsed_61,
            "narrative": "\n".join(narrative),
            "account": account,
            "statement": statement,
        })
        conn.execute(
            "INSERT OR REPLACE INTO events"
            "(event_external_id, timestamp, relationship_id, account_external_id, "
            " kind, currency_iso, payload) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (eid, parse_yymmdd(parsed_61["value_date"]), relationship_id,
             account, "cash_movement", currency, payload),
        )
        events_inserted += 1
    return (balances_inserted, events_inserted)


_MT940_61_RE = re.compile(
    r"^(?P<value_date>\d{6})(?P<entry_date>\d{4})?"
    # SWIFT debit/credit-mark grammar is `C | D | RC | RD`: an optional
    # `R` (reversal) prefix followed by `C` or `D`. The prefix must come
    # *before* the C/D character, not after — getting this order wrong
    # silently drops reversal entries.
    r"(?P<credit_debit>R?[CD])(?P<funds>[A-Z])?"
    r"(?P<amount>[0-9,]+)"
    r"(?P<txn_type>[NSFCT][A-Z0-9]{3})?"
    r"(?P<customer_ref>[^/\n]*)"
    r"(?://(?P<bank_ref>[^\n]+))?"
)


def _parse_mt940_61(line: str) -> dict | None:
    """Parse a :61: statement line into a field dict, or return None if
    the line does not match the expected SWIFT MT940 :61: shape.

    Returning None (rather than a sentinel dict) makes the caller's
    contract explicit: a non-matching line cannot yield a usable event,
    so it must be skipped at the call site rather than silently turned
    into a row with missing keys.
    """
    m = _MT940_61_RE.match(line.split("\n", 1)[0])
    if not m:
        return None
    d = m.groupdict()
    d["amount"] = d["amount"].replace(",", ".")
    return {k: (v.strip() if isinstance(v, str) else v) for k, v in d.items()}


def load_mt566(conn, snapshot_at, relationship_id, mt_text):
    """MT566 Corporate Action Confirmation.

    Event id = SEME (sender's reference) from :20C::SEME//.
    timestamp = the first of :98A::POST//, :98A::PAYD//, :98A::VALU//;
    else the file's snapshot_at.
    account = safekeeping ID from :97A::SAFE//, when present.
    Row-level upsert (INSERT OR REPLACE) on event_external_id; UBS issues
    a fresh MT566 with status CANC for retractions, not a silent delete.
    """
    fields = parse_mt_block4(mt_text)
    by_q = _by_qualifier(fields)
    def g(tag: str, qual: str) -> str | None:
        v = by_q.get(tag, {}).get(qual)
        return v.strip() if isinstance(v, str) else None

    seme = g("20C", "SEME")
    if not seme:
        log.debug("MT566 missing :20C::SEME// — skipping")
        return 0

    corp = g("20C", "CORP")
    caev = g("22F", "CAEV")
    safe = _extract_safe_id(fields)
    isin = None
    for tag, val in fields:
        if tag == "35B":
            m = _ISIN_RE.search(val)
            if m:
                isin = m.group(1)
            break

    timestamp = None
    for qual in ("POST", "PAYD", "VALU"):
        v = g("98A", qual)
        if v:
            timestamp = _parse_unix_dt(v, "%Y%m%d")
            if timestamp is not None:
                break
    if timestamp is None:
        timestamp = snapshot_at  # fall back to snapshot time

    eid = f"mt566:{seme}"
    payload = canonical_json({
        "seme": seme, "corp": corp, "caev": caev, "isin": isin,
        "safekeeping": safe,
        "fields": fields,
    })
    conn.execute(
        "INSERT OR REPLACE INTO events"
        "(event_external_id, timestamp, relationship_id, account_external_id, "
        " kind, currency_iso, payload) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (eid, timestamp, relationship_id, safe or "(unknown)",
         "corporate_action_confirmation", None, payload),
    )
    return 1


# --------------------------------------------------------------------------
# MT515 — trade confirmations
# --------------------------------------------------------------------------

# :22H::BUSE// — the order's business function, which carries two
# vocabularies in the one tag: a market trade names the party the holder was, a fund
# order names the operation (SUBS subscribes, REDM redeems). Only the
# market pair is folded to a common spelling; a fund order keeps its own
# word, because which vocabulary the bank used is part of what the
# confirmation says. The gold adapter reads both.
_MT515_SIDE = {"BUYI": "BUY", "SELL": "SELL"}


def _by_qualifier(fields: list[tuple[str, str]]) -> dict[str, dict[str, str]]:
    """Build {tag: {qualifier: value-after-//}} for ':<QUAL>//value' entries.

    Tags that appear multiple times with different qualifiers (e.g.
    :19A::DEAL//, :19A::SETT//, :19A::TRAX//) become a sub-dict.
    """
    out: dict[str, dict[str, str]] = {}
    for tag, val in fields:
        m = re.match(r"^:([A-Z]+)//(.*)$", val, re.S)
        if m:
            out.setdefault(tag, {})[m.group(1)] = m.group(2)
    return out


def _parse_unix_dt(s: str | None, fmt: str) -> int | None:
    """Parse a date/datetime string in the given strptime format; return Unix
    seconds UTC. Returns None on any failure (missing field, bad format)."""
    if not s:
        return None
    try:
        return int(datetime.strptime(s, fmt)
                   .replace(tzinfo=timezone.utc).timestamp())
    except (ValueError, TypeError):
        return None


def _parse_unit_amount(s: str | None) -> float | None:
    """Parse 'UNIT/5087,' (or any single-prefix code) into 5087.0."""
    if not s:
        return None
    m = re.match(r"\w+/([0-9.,]+)", s)
    return _swift_decimal(m.group(1)) if m else None


def _parse_35b(val: str) -> tuple[str | None, str | None]:
    """Extract (ISIN, security-name) from a :35B: multi-line value.

    UBS emits either:
        ISIN <code>
        <NAME>
    or:
        ISIN <code>
        /CH/<local-id>
        <NAME>
    """
    if not val:
        return None, None
    lines = [ln.strip() for ln in val.splitlines() if ln.strip()]
    isin = None
    for ln in lines:
        m = _ISIN_RE.match(ln)
        if m:
            isin = m.group(1)
            break
    name_lines = [ln for ln in lines
                  if not ln.startswith("ISIN") and not ln.startswith("/")]
    name = " ".join(name_lines) if name_lines else None
    return isin, name


def _mt515_charges(by_q: dict[str, dict[str, str]]) -> dict:
    """The confirmation's charges and fees (`:19A::CHAR//`), as the payload
    keys that sit beside the transaction tax and stamp duty. Both null
    when the confirmation states none."""
    ccy, amount = _parse_amount_ccy(by_q.get("19A", {}).get("CHAR"))
    return {"charges_amount": amount, "charges_currency": ccy}


def load_mt515(conn, snapshot_at, relationship_id, mt_text):
    """MT515 Client Confirmation of Purchase or Sale.

    One MT515 message per executed trade leg. Emits one row in `events`
    with kind='trade_confirmation' and a structured payload so common
    queries (side, ISIN, qty, price, fees, settlement) work without
    re-parsing MT lines.

    Promoted `account_external_id` = safekeeping account, matching the
    convention used for `corporate_action_confirmation`. The cash
    settlement account is preserved in payload for cash-side joins.
    """
    fields = parse_mt_block4(mt_text)
    if not fields:
        return 0
    by_q = _by_qualifier(fields)

    def g(tag, qual):
        return by_q.get(tag, {}).get(qual)

    seme = g("20C", "SEME")
    if not seme:
        log.debug("MT515 missing :20C::SEME// — skipping")
        return 0

    action = next((v for t, v in fields if t == "23G"), None)
    related = g("20C", "RELA")
    buse = g("22H", "BUSE")
    side = _MT515_SIDE.get(buse, buse)

    # The trade date comes in either of ISO 15022's two date tags, and a
    # confirmation carries whichever the instrument's market reports. An
    # exchange fill is timed to the second (:98C::TRAD//); a fund order
    # is priced at a valuation point and dated to the day alone
    # (:98A::TRAD//). Both are read.
    trade_time_unix = _parse_unix_dt(g("98C", "TRAD"), "%Y%m%d%H%M%S")
    trade_date_unix = _parse_unix_dt(g("98A", "TRAD"), "%Y%m%d")
    prep_time_unix = _parse_unix_dt(g("98C", "PREP"), "%Y%m%d%H%M%S")
    settlement_date_unix = _parse_unix_dt(g("98A", "SETT"), "%Y%m%d")

    # :35B: comes through fields list (no qualifier syntax there)
    isin = None
    security_name = None
    for tag, val in fields:
        if tag == "35B":
            isin, security_name = _parse_35b(val)
            break

    quantity = _parse_unit_amount(g("36B", "CONF"))
    raw_deal_price = g("90B", "DEAL")             # 'ACTU/<CCY><price>'
    price_currency, price = (None, None)
    if raw_deal_price and "/" in raw_deal_price:
        price_currency, price = _parse_amount_ccy(raw_deal_price.split("/", 1)[1])

    raw_venue = g("94B", "TRAD")                  # 'EXCH/XMAD'
    venue_mic = raw_venue.split("/", 1)[1].strip() if raw_venue and "/" in raw_venue else None

    settlement_currency = g("11A", "FXIB")
    gross_ccy, gross_amt = _parse_amount_ccy(g("19A", "DEAL"))
    net_ccy, net_amt = _parse_amount_ccy(g("19A", "SETT"))
    trax_ccy, trax_amt = _parse_amount_ccy(g("19A", "TRAX"))
    stam_ccy, stam_amt = _parse_amount_ccy(g("19A", "STAM"))

    safe_acct = g("97A", "SAFE")
    cash_acct = g("97A", "CASH")
    buyer_bic = g("95P", "BUYR")
    seller_bic = g("95P", "SELL")

    payload_obj = {
        "action": action,
        "seme": seme,
        "related_order_id": related,
        "trade_time_unix": trade_time_unix,
        "trade_date_unix": trade_date_unix,
        "prep_time_unix": prep_time_unix,
        "settlement_date_unix": settlement_date_unix,
        "side": side,
        "isin": isin,
        "security_name": security_name,
        "venue_mic": venue_mic,
        "quantity": quantity,
        "price": price,
        "price_currency": price_currency,
        "settlement_currency": settlement_currency,
        "gross_amount": gross_amt,
        "gross_currency": gross_ccy,
        "net_amount": net_amt,
        "net_currency": net_ccy,
        "transaction_tax_amount": trax_amt,
        "transaction_tax_currency": trax_ccy,
        "stamp_duty_amount": stam_amt,
        "stamp_duty_currency": stam_ccy,
        **_mt515_charges(by_q),
        "safekeeping_external_id": safe_acct,
        "cash_account_external_id": cash_acct,
        "buyer_bic": buyer_bic,
        "seller_bic": seller_bic,
        "raw_fields": fields,
    }

    # Timestamp = when the trade was struck (the natural "when"), timed
    # to the second where the market reports it and to the day where it
    # does not; else settlement, else prep, else the dump's snapshot_at.
    timestamp = (trade_time_unix or trade_date_unix or settlement_date_unix
                 or prep_time_unix or snapshot_at)

    conn.execute(
        "INSERT OR REPLACE INTO events"
        "(event_external_id, timestamp, relationship_id, account_external_id, "
        " kind, currency_iso, payload) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (f"mt515:{seme}", timestamp, relationship_id,
         safe_acct or "(unknown)",
         "trade_confirmation", settlement_currency,
         canonical_json(payload_obj)),
    )
    return 1


# --------------------------------------------------------------------------
# Cost fields on rows loaded before migration 0005
# --------------------------------------------------------------------------

_HOLDING_COST_SET = ", ".join(f"{c} = ?" for c in HOLDING_COST_COLUMNS)


def backfill_cost_fields(conn: sqlite3.Connection) -> tuple[int, int]:
    """Fill the cost fields on rows that predate them; return how many
    (holdings, trade confirmations) it filled.

    The figures are already in silver: a holding keeps its FIN block in
    `payload.fields`, a confirmation its block 4 in `payload.raw_fields`.
    Each row goes through the same parse a fresh load uses, so the pass
    reads no bronze and a filled row equals a freshly loaded one.

    The pass selects only rows that still need it: a holding whose
    payload names a cost field but whose cost columns are all NULL, and a
    confirmation whose payload has no `charges_amount` key. A filled
    confirmation always gains the key. A holding whose cost field the
    parse cannot read, such as an AVER quoted as a percent with no BOOK,
    stays NULL and is selected again on the next run, to the same
    result. Running the pass on every load costs a scan of each table.
    """
    holdings = [
        (*_holding_cost(json.loads(payload)["fields"]), rowid)
        for rowid, payload in conn.execute(
            "SELECT rowid, payload FROM holdings "
            "WHERE cost_basis IS NULL AND average_cost IS NULL "
            "  AND acquisition_fx_rate IS NULL "
            "  AND (payload LIKE '%:BOOK//%' OR payload LIKE '%::AVER//%' "
            "       OR payload LIKE '%::AEXR//%')")
    ]
    conn.executemany(
        f"UPDATE holdings SET {_HOLDING_COST_SET} WHERE rowid = ?", holdings)

    trades = []
    for eid, payload in conn.execute(
            "SELECT event_external_id, payload FROM events "
            "WHERE kind = 'trade_confirmation' "
            "  AND json_type(payload, '$.charges_amount') IS NULL"):
        obj = json.loads(payload)
        fields = [tuple(f) for f in obj.get("raw_fields", [])]
        obj.update(_mt515_charges(_by_qualifier(fields)))
        trades.append((canonical_json(obj), eid))
    conn.executemany(
        "UPDATE events SET payload = ? WHERE event_external_id = ?", trades)
    return len(holdings), len(trades)


# --------------------------------------------------------------------------
# Dispatch tables — which zip contains which type, and which loader to call
# --------------------------------------------------------------------------

# XML loaders keyed by TypeCd. Each takes (conn, snapshot_at, relationship_id,
# entities) and returns rows-inserted count.
XML_LOADERS = {
    "SDCL":  load_sdcl,
    "SDCA":  load_sdca,
    "SDSA":  load_sdsa,
    "SDPO":  load_sdpo,
    "SDFI":  load_sdfi,
    "TDFXR": lambda c, s, r, e: load_tdfxr(c, s, e),       # base rates: relationship-agnostic
    "TDFWD": load_tdfwd,
    "TDOPT": lambda c, s, r, e: _load_contract_table(
        c, s, r, e, "OptCtrctInf", "option_contracts"),
    "TDMM":  lambda c, s, r, e: _load_contract_table(
        c, s, r, e, "MMCtrctInf", "money_market_contracts"),
    "TDOTC": lambda c, s, r, e: _load_contract_table(
        c, s, r, e, "OtcCtrctInf", "otc_contracts"),
    "TDCAPI": load_tdcapi,
    "TDPOPF": load_tdpopf,
}

# The element each XML loader takes its rows from. A file whose <Data>
# holds none of it loads nothing and dedups nothing, so `load_dump`
# names it.
XML_ROW_TAGS = {
    "SDCL": "ClntInfo",
    "SDCA": "CshAcctInfo",
    "SDSA": "SfkInfo",
    "SDPO": "PrtflKey",
    "SDFI": "FiInfo",
    "TDFXR": "ForeignExchangeRateInfo",
    "TDFWD": "FwdCtrctInf",
    "TDOPT": "OptCtrctInf",
    "TDMM": "MMCtrctInf",
    "TDOTC": "OtcCtrctInf",
    "TDCAPI": "CshAcctPricingAndInterestInfo",
    "TDPOPF": "PrtflKey",
}

# Zip basenames that route to per-order-type handling: the queue file
# (<ORDERTYPE>.zip) and the dated archive copies `download --recover`
# lands beside it (<ORDERTYPE>_<YYYYMMDD>.zip). Same batch content,
# same loaders; only the name differs.
_ZIP_STEM_RE = re.compile(r"^(Z[A-Z0-9]{2})(?:_\d{8})?$")

# MT loaders keyed by order type. Each takes (conn, snapshot_at,
# relationship_id, message_text) and returns either int (rows) or
# tuple (balances, events).
MT_LOADERS = {
    "ZAH": load_mt535,
    "ZM5": load_mt537,
    "Z40": load_mt940,
    "ZAG": load_mt515,
    "ZAN": load_mt566,
    # ZAY (MT950) is intentionally not loaded; see migration header.
}


# --------------------------------------------------------------------------
# Per-dump driver
# --------------------------------------------------------------------------

def load_dump(conn: sqlite3.Connection, dump_dir: Path, snapshot_at: int,
              relationship_id: str) -> tuple[int, int, int, int]:
    """Load one dump's zips inside the caller's transaction and return
    its counts: (xml rows, MT balances, MT events, other MT rows)."""
    log.info("Loading dump %s (snapshot_at=%d)", dump_dir.name, snapshot_at)

    # Per-file snapshot_at: the file's as-of date from its 'YYYY-MM-DD_'
    # filename prefix (see file_snapshot_at). Falls back to the dump
    # directory's timestamp if the prefix is missing.
    #
    zips = readable_zips(dump_dir)
    # 1. PSN XML containers (ZMD, ZME) — iterate every .xml entry
    xml_rows = 0
    for zip_path in zips:
        for fname, blob in iter_zip_entries(zip_path, suffix=".xml"):
            try:
                type_code, entities = parse_psn_xml(blob)
            except ET.ParseError as e:
                log.warning("XML parse failed for %s: %s", fname, e)
                continue
            if not entities:
                log.debug("Empty <Data> in %s (type %s) — skipping",
                          fname, type_code)
                continue
            loader_fn = XML_LOADERS.get(type_code)
            if loader_fn is None:
                log.debug("No XML loader for type %s (%s) — skipping",
                          type_code, fname)
                continue
            file_at = file_snapshot_at(fname) or snapshot_at
            rows = loader_fn(conn, file_at, relationship_id, entities)
            row_tag = XML_ROW_TAGS[type_code]
            if not rows and not any(_strip_ns(e.tag) == row_tag
                                    for e in entities):
                log.warning("%s (type %s): no <%s> under <Data>, so nothing "
                            "loads from it", fname, type_code, row_tag)
            xml_rows += rows

    # 2. MT containers — iterate every .txt entry per zip's order type
    #    (from the stem: 'ZAH' or a dated 'ZAH_20260601' both route to
    #    the ZAH loader)
    mt_balances = 0
    mt_events = 0
    mt_other = 0
    for zip_path in zips:
        m = _ZIP_STEM_RE.match(zip_path.stem.upper())
        loader_fn = MT_LOADERS.get(m.group(1)) if m else None
        if loader_fn is None:
            continue
        for fname, blob in iter_zip_entries(zip_path, suffix=".txt"):
            text = blob.decode("utf-8", errors="replace")
            file_at = file_snapshot_at(fname) or snapshot_at
            result = loader_fn(conn, file_at, relationship_id, text)
            if isinstance(result, tuple):
                mt_balances += result[0]
                mt_events += result[1]
            else:
                mt_other += result
    return xml_rows, mt_balances, mt_events, mt_other


# How long after its last write an in-progress run still counts as being
# written: the default age guard of `prune` (--min-age-hours).
IN_FLIGHT_S = 3600


def pending_dumps(conn: sqlite3.Connection, bronze_dir: Path, *,
                  log: logging.Logger) -> list[Path]:
    """The dumps under `bronze_dir` silver has not loaded, oldest first.

    Every timestamped run dir is a dump, whatever its run.json status:
    a fetched queue zip exists nowhere else, so a dump whose walk did not
    finish still loads what it holds. The one exception is a run that a
    download may still be filling: an in-progress run whose newest file
    is younger than `IN_FLIGHT_S` is left for a later load, since a dump
    is read once and a zip that lands after the read would stay unread.
    A slug that names no real instant (a 30 February) is skipped with a
    warning."""
    dumps = list(bronze.iter_run_dirs(bronze_dir))
    log.info("Found %d dump directory(s) under %s", len(dumps), bronze_dir)
    loaded = silver.loaded_snapshots(conn)
    pending: list[Path] = []
    for d in dumps:
        try:
            ts = bronze.parse_run_ts(d.name)
        except ValueError:
            log.warning("  %s: skipped (not a valid run timestamp)", d.name)
            continue
        if ts in loaded:
            log.info("  %s: skipped (already loaded)", d.name)
            continue
        if _in_flight(d):
            log.info("  %s: left for a later load (a download may still "
                     "be writing it)", d.name)
            continue
        pending.append(d)
    return pending


def _in_flight(run_dir: Path) -> bool:
    """Whether `run_dir` is an in-progress run written to within
    `IN_FLIGHT_S`. A run without a readable run.json is not."""
    if bronze.run_status(run_dir / "run.json") != bronze.IN_PROGRESS:
        return False
    newest_mtime = entry_stats(run_dir)[2]
    return time.time() - newest_mtime < IN_FLIGHT_S


def _backfill_cost_fields(conn: sqlite3.Connection,
                          load: loader.Load) -> None:
    """The cost fields of rows loaded before migration 0005, before the
    runs (`backfill_cost_fields`)."""
    with silver.transaction(conn):
        filled = backfill_cost_fields(conn)
    if any(filled):
        log.info("Filled cost fields on %d holding(s) and %d trade "
                 "confirmation(s) loaded before migration 0005", *filled)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.strip())
    p.add_argument("--silver-db", type=Path,
                   default=cli.default_data_root() / "ubs-psn" / "ubs-psn.db",
                   help="Path to the silver SQLite database "
                        "(default: %(default)s). Created if missing.")
    p.add_argument("--bronze-dir", type=Path,
                   default=cli.default_data_root() / "ubs-psn",
                   help="Directory containing snapshot subdirectories "
                        "(default: %(default)s).")
    p.add_argument("--relationship-id", default="SFTPCH01",
                   help="UBS Server ID for the banking relationship the "
                        "bronze dumps belong to (e.g. SFTPCH01, SFTPCH02). "
                        "Default: SFTPCH01.")
    return p


def _check_bronze_dir(args: argparse.Namespace) -> None:
    """Refuse a --bronze-dir that is not a directory."""
    if not args.bronze_dir.is_dir():
        raise SystemExit(f"Bronze directory not found: {args.bronze_dir}")


def load_run(conn: sqlite3.Connection,
             run: loader.Run) -> tuple[int, int, int, int]:
    return load_dump(conn, run.dir, run.snapshot_at,
                     run.args.relationship_id)


COUNTS = ("xml rows", "mt balances", "mt events", "other mt rows")

SPEC = loader.LoaderSpec(
    name="ubs-psn", schema=MIGRATIONS_DIR, load_run=load_run,
    parser=_parser, counts=COUNTS, preflight=_check_bronze_dir,
    before_runs=_backfill_cost_fields, pending=pending_dumps,
    open_db=open_db)


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
