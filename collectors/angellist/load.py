#!/usr/bin/env python3
"""angellist silver loader.

Parses the venture GraphQL captured by download.py (bronze `captures.jsonl`)
plus the downloaded Schedule K-1 CSVs and fund financial reports into the
source-shaped SQLite silver DB — the input contract to the gold engine.

Model (see migrations/0005 + DESIGN.md): immutable per-investment identity
lives in `offerings` (one row per position / SPV stake); the per-position
valuation TIME SERIES lives in `position_snapshots` — one row per capital
event, stamped at the EVENT date with a collector-computed mark. The
collector replays each position's timeline; the gold adapter only
forward-fills. Holdings as of day D = each position's latest snapshot with
as_of_date <= D, dropping the is_open=0 (exited) ones.

Tables:
  offerings           immutable per-position identity (company, SPV legal
                      name + EIN, investment date)
  position_snapshots  per-position valuation events: 'investment' (cost, at
                      the investment date), 'statement' (a K-1's tax-basis
                      capital at year-end, or a fund report's fair-value
                      capital at its period end), 'valuation' (current
                      portal FMV, at the portfolio data date)
  vehicles            one row per company (investableGuid)
  k1_capital_accounts per (tax_year, SPV) capital-account analysis plus the
                      property-distribution and gain lines (K-1 CSV)
  tax_documents       downloaded-document provenance + completeness
  portfolio_summary   per-snapshot dashboard totals + IRR/TVPI/DPI
  portfolio_timeseries  ~monthly NAV history, latest-snapshot-wins
  commitments         per-snapshot open (unfunded) commitments
  funding_accounts / funding_transactions
                      the funding account's balance and its dated, signed
                      cash ledger
  dump_runs           per-snapshot bookkeeping

Money: GraphQL returns `{currency, fractional}` where `fractional` is the
amount in minor units (cents); K-1 CSV money cells are dollars. Both are
stored as minor-unit integers; the gold adapter scales.
"""
from __future__ import annotations

import argparse
import csv
import datetime
import hashlib
import json
import logging
import re
import sys
from pathlib import Path

from collectorkit import loader, silver
from collectorkit.money import parse_money_cents

import statements
from graphql_ops import op_name

log = logging.getLogger("angellist.load")

HERE = Path(__file__).resolve().parent
MIGRATIONS = HERE / "migrations"

DEFAULT_BRONZE_DIR = Path("/data")

_YEAR_RE = re.compile(r"\b(20\d{2})\b")


# --------------------------------------------------------------------------
# money helpers
# --------------------------------------------------------------------------

def money(m):
    """(minor_units, currency) from a GraphQL `{fractional, currency}`."""
    if not isinstance(m, dict):
        return None, None
    return m.get("fractional"), m.get("currency")


def _year_end(year) -> int:
    """Unix seconds for Dec-31 (UTC midnight) of `year`."""
    return int(datetime.datetime(int(year), 12, 31, tzinfo=datetime.timezone.utc).timestamp())


def _year_of(unix_seconds):
    if not unix_seconds:
        return None
    return datetime.datetime.fromtimestamp(unix_seconds, datetime.timezone.utc).year


# --------------------------------------------------------------------------
# position_snapshots writer
# --------------------------------------------------------------------------

# A restated event keeps each amount an earlier dump stated where the later
# dump states none: the portal can stop sending a field, and its absence
# says nothing about the amount. A later stated amount still wins.
_KEEP_STATED = ", ".join(
    f"{c} = CASE WHEN excluded.event_type = position_snapshots.event_type "
    f"THEN COALESCE(excluded.{c}, position_snapshots.{c}) ELSE excluded.{c} END"
    for c in ("market_value_minor", "contributed_minor", "distributions_minor"))


def put_snapshot(conn, pid, as_of, event_type, currency, *, market, basis,
                 contributed, distributions, is_open, status, snapshot_at):
    """Upsert one per-position event into position_snapshots, keyed by
    (position, as_of_date). A same-dated reload restates the event, and an
    amount the new dump does not state keeps the one stated before."""
    if not as_of:
        return
    conn.execute(
        "INSERT INTO position_snapshots "
        "(position_external_id, as_of_date, event_type, status, is_open, currency, "
        " market_value_minor, valuation_basis, contributed_minor, distributions_minor, "
        " snapshot_at, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?,?) "
        "ON CONFLICT(position_external_id, as_of_date) DO UPDATE SET "
        "valuation_basis = CASE WHEN excluded.event_type = position_snapshots.event_type "
        " AND excluded.market_value_minor IS NULL "
        " AND position_snapshots.market_value_minor IS NOT NULL "
        " THEN position_snapshots.valuation_basis ELSE excluded.valuation_basis END, "
        + _KEEP_STATED + ", "
        "event_type = excluded.event_type, status = excluded.status, "
        "is_open = excluded.is_open, currency = excluded.currency, "
        "snapshot_at = excluded.snapshot_at, payload = excluded.payload",
        (pid, int(as_of), event_type, status, 1 if is_open else 0, currency,
         market, basis, contributed, distributions, int(snapshot_at), None))


# --------------------------------------------------------------------------
# GraphQL captures -> offerings + current valuation/investment events
# --------------------------------------------------------------------------

def _by_op(captures: list[dict]) -> dict[str, list[dict]]:
    """Captures grouped by operation, keyed without the portal's optional
    ``Query`` suffix (graphql_ops.op_name)."""
    out: dict[str, list[dict]] = {}
    for c in captures:
        out.setdefault(op_name(c.get("op")), []).append(c)
    return out


def _invest(data) -> dict:
    return ((data or {}).get("invest") or {}) if isinstance(data, dict) else {}


def load_snapshot(conn, snapshot_at: int, run_dir: Path
                  ) -> tuple[str | None, tuple[int, int, int]]:
    """Load one run's captures inside the frame's transaction. Returns the
    invest account slug they name and the run's counts (RUN_COUNTS). A run
    without captures.jsonl is passed over (loader.Skip)."""
    cap_path = run_dir / "captures.jsonl"
    if not cap_path.is_file():
        log.warning("%s: no captures.jsonl, skipping", run_dir.name)
        raise loader.Skip
    captures = [json.loads(line) for line in cap_path.read_text().splitlines()
                if line.strip()]
    ops = _by_op(captures)

    acct_slug = None
    for c in captures:
        v = c.get("variables") or {}
        acct_slug = acct_slug or v.get("investAccountSlug")

    # Portfolio summary first — its dataDate is AngelList's "as of" for
    # the current marks, and dates the current valuation event.
    pdq = ops.get("PortfolioDashboard")
    summary = (((_invest(pdq[0].get("data")).get("portfolio", {}) or {})
                .get("summary")) or {}) if pdq else {}
    data_date = summary.get("dataDate") or snapshot_at

    n_positions = _load_positions(conn, ops, snapshot_at, data_date)
    if pdq:
        _load_summary(conn, summary, acct_slug, snapshot_at)
    n_commit = _load_commitments(conn, ops, snapshot_at)
    n_fund = load_funding(conn, captures, snapshot_at)
    return acct_slug, (n_positions, n_commit, n_fund)


def _load_positions(conn, ops, snapshot_at: int, data_date) -> int:
    """Positions: the union of edges across all PositionsTable pages, as
    vehicles, offerings and their investment and valuation events.
    Returns the positions read."""
    nodes: dict[str, dict] = {}
    for c in ops.get("PositionsTable", []):
        conn_pos = (_invest(c.get("data")).get("portfolio", {}) or {}).get("positions") or {}
        for e in conn_pos.get("edges", []):
            n = e.get("node") or {}
            if n.get("id"):
                nodes[n["id"]] = n

    for nid, n in nodes.items():
        guid = n.get("investableGuid")
        contrib_m, cur = money(n.get("contributedAmount"))
        real_m, _ = money(n.get("realizedValue"))
        total_m, curt = money(n.get("totalValue"))
        currency = cur or curt or "USD"
        inv_date = n.get("investmentDate")
        status = n.get("status")
        kind = None
        if guid:
            # investableGuid suffix discriminates the vehicle type:
            # '-f' = multi-company fund, else single-company SPV / RUV.
            kind = "fund" if guid.endswith("-f") else "spv"
            conn.execute(
                "INSERT INTO vehicles "
                "(vehicle_external_id, name, avatar_url, kind, first_seen_at, last_seen_at, payload) "
                "VALUES (?,?,?,?,?,?,?) "
                "ON CONFLICT(vehicle_external_id) DO UPDATE SET "
                "name=excluded.name, avatar_url=excluded.avatar_url, kind=excluded.kind, "
                "first_seen_at=min(vehicles.first_seen_at, excluded.first_seen_at), "
                "last_seen_at=max(vehicles.last_seen_at, excluded.last_seen_at)",
                (guid, n.get("investableName"), n.get("investableAvatarUrl"), kind,
                 snapshot_at, snapshot_at, None),
            )
        # offering: immutable per-position identity (fund_name / fund_tax_id
        # are filled later from the linked K-1).
        conn.execute(
            "INSERT INTO offerings "
            "(position_external_id, vehicle_external_id, kind, company_name, "
            " investment_date, currency, first_seen_at, last_seen_at, payload) "
            "VALUES (?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(position_external_id) DO UPDATE SET "
            " vehicle_external_id=excluded.vehicle_external_id, kind=excluded.kind, "
            " company_name=excluded.company_name, investment_date=excluded.investment_date, "
            " currency=excluded.currency, "
            " first_seen_at=min(offerings.first_seen_at, excluded.first_seen_at), "
            " last_seen_at=max(offerings.last_seen_at, excluded.last_seen_at), "
            " payload=excluded.payload",
            (nid, guid, kind, n.get("investableName"), inv_date, currency,
             snapshot_at, snapshot_at, json.dumps(n, separators=(",", ":"))),
        )

        # Investment event (original capital, at the investment date) — a
        # cost data point before the first K-1 statement. Nothing is
        # distributed at inception.
        if inv_date:
            put_snapshot(conn, nid, inv_date, "investment", currency,
                         market=contrib_m, basis="cost", contributed=contrib_m,
                         distributions=None, is_open=True, status=status,
                         snapshot_at=snapshot_at)
        # Current valuation event, at the portfolio data date. The portal
        # states a value only where it has one: `totalValue` is None for
        # a position it has not marked, and for a Realized position it is
        # the realized value — what came OUT, not what is held. So a
        # Realized position marks 0 and closes; a stated value marks at
        # FMV; no stated value emits no event, and the latest dated mark
        # (a statement, else the investment's cost) carries, rather than
        # a re-mark to cost above a later statement. Only a position with
        # no dated mark at all takes cost at the data date.
        if status == "closed":
            put_snapshot(conn, nid, data_date, "valuation", currency,
                         market=0, basis="fmv", contributed=contrib_m,
                         distributions=real_m, is_open=False, status=status,
                         snapshot_at=snapshot_at)
        elif total_m is not None:
            put_snapshot(conn, nid, data_date, "valuation", currency,
                         market=total_m, basis="fmv", contributed=contrib_m,
                         distributions=real_m, is_open=True, status=status,
                         snapshot_at=snapshot_at)
        elif not inv_date:
            put_snapshot(conn, nid, data_date, "valuation", currency,
                         market=contrib_m, basis="cost", contributed=contrib_m,
                         distributions=real_m, is_open=True, status=status,
                         snapshot_at=snapshot_at)
    return len(nodes)


def _load_summary(conn, summary: dict, acct_slug, snapshot_at: int) -> None:
    """The portfolio summary and its NAV time series."""
    s = summary
    ci, cur = money(s.get("totalCommittedAmount"))
    co, _ = money(s.get("totalContributedAmount"))
    iv, cur2 = money(s.get("totalInvestedAmount"))
    rv, _ = money(s.get("totalRealizedValue"))
    un, _ = money(s.get("totalUnrealizedValue"))
    tv, _ = money(s.get("totalValue"))
    conn.execute(
        "INSERT OR REPLACE INTO portfolio_summary "
        "(snapshot_at, invest_account_slug, currency, data_date, total_committed_minor, "
        " total_contributed_minor, total_invested_minor, total_realized_minor, "
        " total_unrealized_minor, total_value_minor, irr, tvpi, dpi, total_funds_count, "
        " total_investments_count, total_startups_count, payload) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (snapshot_at, acct_slug, cur or cur2, s.get("dataDate"), ci, co, iv, rv, un, tv,
         s.get("irr"), s.get("tvpi"), s.get("dpi"), s.get("totalFundsCount"),
         s.get("totalInvestmentsCount"), s.get("totalStartupsCount"),
         json.dumps(s, separators=(",", ":"))),
    )
    for p in s.get("timeSeries") or []:
        y, mo, d = p.get("year"), p.get("month"), p.get("day")
        if not (y and mo and d):
            continue
        as_of = f"{int(y):04d}-{int(mo):02d}-{int(d):02d}"
        tsv, tcur = money(p.get("totalValue"))
        ti, _ = money(p.get("totalInvestedAmount"))
        rz, _ = money(p.get("realizedValue"))
        uz, _ = money(p.get("unrealizedValue"))
        oc, _ = money(p.get("offlineValueChange"))
        conn.execute(
            "INSERT INTO portfolio_timeseries "
            "(invest_account_slug, as_of_date, currency, total_value_minor, "
            " total_invested_minor, realized_minor, unrealized_minor, "
            " offline_change_minor, is_approximate, snapshot_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(invest_account_slug, as_of_date) DO UPDATE SET "
            "currency=excluded.currency, "
            "total_value_minor=COALESCE(excluded.total_value_minor, portfolio_timeseries.total_value_minor), "
            "total_invested_minor=COALESCE(excluded.total_invested_minor, portfolio_timeseries.total_invested_minor), "
            "realized_minor=COALESCE(excluded.realized_minor, portfolio_timeseries.realized_minor), "
            "unrealized_minor=COALESCE(excluded.unrealized_minor, portfolio_timeseries.unrealized_minor), "
            "offline_change_minor=COALESCE(excluded.offline_change_minor, portfolio_timeseries.offline_change_minor), "
            "is_approximate=excluded.is_approximate, snapshot_at=excluded.snapshot_at "
            "WHERE excluded.snapshot_at >= portfolio_timeseries.snapshot_at",
            (acct_slug, as_of, tcur, tsv, ti, rz, uz, oc,
             1 if p.get("isApproximate") else 0, snapshot_at),
        )


def _load_commitments(conn, ops, snapshot_at: int) -> int:
    """Open commitments. Returns the commitments read."""
    oiq = ops.get("OpenInvestments")
    n_commit = 0
    if oiq:
        for o in _invest(oiq[0].get("data")).get("openInvestments", []) or []:
            opp = o.get("opportunity") or {}
            synd = opp.get("syndicate") or {}
            cm, cur = money(o.get("commitmentAmount"))
            pm, _ = money(o.get("paymentAmount"))
            rm, _ = money(o.get("remainingAmountNeededToFund"))
            conn.execute(
                "INSERT OR REPLACE INTO commitments "
                "(snapshot_at, commitment_external_id, name, investable_slug, syndicate_name, "
                " syndicate_slug, opportunity_type, state, currency, commitment_minor, "
                " payment_minor, remaining_to_fund_minor, close_date, funding_deadline, "
                " needs_to_wire, needs_to_sign, payload) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (snapshot_at, o.get("id"), opp.get("investableName"), opp.get("investableSlug"),
                 synd.get("name"), synd.get("slug"), opp.get("type"), o.get("state"), cur,
                 cm, pm, rm, opp.get("closeDate"), opp.get("fundingDeadlineDate"),
                 1 if o.get("needsToWire") else 0, 1 if o.get("needsToSign") else 0,
                 json.dumps(o, separators=(",", ":"))),
            )
            n_commit += 1
    return n_commit


def load_funding(conn, captures, snapshot_at: int) -> int:
    """Parse the InvestmentEntity query into the funding-account cash ledger:
    `funding_accounts` (current cash balance) + `funding_transactions` (the
    dated, SIGNED deposits / withdrawals / investments / disbursements /
    refunds). This is the real dated cash-flow source; it reconciles exactly
    to the balance. Idempotent by transaction id."""
    entity = None
    for c in captures:
        if op_name(c.get("op")) == "InvestmentEntity":
            entity = _invest(c.get("data")).get("investmentEntity") or entity
    if not entity:
        return 0
    eid = entity.get("entityId") or entity.get("id")
    bal_m, bal_cur = money(entity.get("balance"))
    conn.execute(
        "INSERT OR REPLACE INTO funding_accounts "
        "(funding_account_external_id, slug_name, legal_name, currency, balance_minor, "
        " snapshot_at, payload) VALUES (?,?,?,?,?,?,?)",
        (eid, entity.get("slugName"), entity.get("legalName"), bal_cur, bal_m, snapshot_at, None))
    n = 0
    for t in entity.get("transactions") or []:
        if not t.get("id") or t.get("date") is None:
            continue
        amt_m, cur = money(t.get("amount"))
        rb_m, _ = money(t.get("balance"))
        conn.execute(
            "INSERT OR REPLACE INTO funding_transactions "
            "(transaction_external_id, funding_account_external_id, occurred_at, type, "
            " amount_minor, currency, running_balance_minor, syndicate_name, description, "
            " snapshot_at, payload) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (t.get("id"), eid, t.get("date"), t.get("type"), amt_m, cur, rb_m,
             t.get("syndicateName"), t.get("description"), snapshot_at,
             json.dumps(t, separators=(",", ":"))))
        n += 1
    return n


# --------------------------------------------------------------------------
# K-1 CSV / tax documents -> k1_capital_accounts + tax_documents
# --------------------------------------------------------------------------

def _hdr_index(header, *needles, exact=None):
    """Column index by exact (case-insensitive) header, or by all `needles`
    being substrings of the header. None if not found."""
    for i, h in enumerate(header):
        hl = h.strip().lower()
        if exact is not None and hl == exact.lower():
            return i
        if needles and all(n.lower() in hl for n in needles):
            return i
    return None


def _vehicle_name_map(conn):
    """investableName(lower) -> vehicle_external_id, only for names held by
    exactly one vehicle (so the K-1 company match is unambiguous)."""
    counts, last = {}, {}
    for vid, name in conn.execute(
            "SELECT vehicle_external_id, name FROM vehicles WHERE name IS NOT NULL"):
        k = name.strip().lower()
        counts[k] = counts.get(k, 0) + 1
        last[k] = vid
    return {k: v for k, v in last.items() if counts[k] == 1}


def _parse_k1_csv(conn, path, year, doc_id) -> int:
    with path.open(newline="", encoding="utf-8-sig") as fp:
        rows = list(csv.reader(fp))
    if not rows:
        return 0
    h = rows[0]
    ix = {
        "company": _hdr_index(h, exact="portfolio company"),
        "fund": _hdr_index(h, exact="fund"),
        "status": _hdr_index(h, "k-1 status"),
        "final": _hdr_index(h, "final k-1"),
        "ein": _hdr_index(h, "fund tax id"),
        "beg": _hdr_index(h, exact="beginning capital"),
        "contrib": _hdr_index(h, exact="contributions"),
        "ni": _hdr_index(h, "current year net income"),
        "other": _hdr_index(h, "other increase"),
        "dist": _hdr_index(h, "withdrawals & distributions"),
        "cashdist": _hdr_index(h, "cash distributions"),
        "propdist": _hdr_index(h, "property distributions"),
        "stgain": _hdr_index(h, "net short-term capital gain"),
        "ltgain": _hdr_index(h, "net long-term capital gain"),
        "end": _hdr_index(h, exact="ending capital"),
        "endpct": _hdr_index(h, "ending capital %"),
    }

    def cell(r, key):
        i = ix.get(key)
        return r[i].strip() if i is not None and i < len(r) else ""

    n = 0
    for r in rows[1:]:
        fund = cell(r, "fund") or cell(r, "company")
        company = cell(r, "company")
        if not fund:
            continue
        endpct_raw = cell(r, "endpct").replace("%", "").replace(",", "")
        try:
            endpct = float(endpct_raw) if endpct_raw else None
        except ValueError:
            endpct = None
        conn.execute(
            "INSERT OR REPLACE INTO k1_capital_accounts "
            "(tax_year, fund_name, fund_tax_id, portfolio_company, k1_status, final_k1, "
            " beginning_capital_minor, contributions_minor, net_income_minor, other_change_minor, "
            " distributions_minor, cash_distributions_minor, property_distributions_minor, "
            " short_term_gain_minor, long_term_gain_minor, ending_capital_minor, ending_capital_pct, "
            " vehicle_external_id, source_document_id, payload) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (year, fund, cell(r, "ein") or None, company or None, cell(r, "status") or None,
             1 if cell(r, "final").lower() in ("yes", "true", "1") else 0,
             parse_money_cents(cell(r, "beg")), parse_money_cents(cell(r, "contrib")),
             parse_money_cents(cell(r, "ni")), parse_money_cents(cell(r, "other")),
             parse_money_cents(cell(r, "dist")), parse_money_cents(cell(r, "cashdist")),
             parse_money_cents(cell(r, "propdist")), parse_money_cents(cell(r, "stgain")),
             parse_money_cents(cell(r, "ltgain")), parse_money_cents(cell(r, "end")), endpct,
             None, doc_id, json.dumps(dict(zip(h, r, strict=False)), separators=(",", ":"))))
        n += 1
    return n


def load_documents(conn, docs_dir: Path) -> None:
    """Parse downloaded tax documents in docs_dir into tax_documents +
    k1_capital_accounts. Idempotent by content sha: a re-downloaded, updated
    K-1 CSV (e.g. an incomplete year that gained more K-1s) re-parses and
    replaces the rows the year's earlier package wrote; an unchanged file is
    skipped. PDFs are recorded for provenance only."""
    docs_dir = Path(docs_dir)
    if not docs_dir.is_dir():
        return
    n_docs = 0
    for path in sorted(docs_dir.iterdir()):
        if not path.is_file() or path.suffix.lower() not in (".csv", ".pdf"):
            continue
        low = path.name.lower()
        is_k1 = "schedule k-1" in low
        ym = _YEAR_RE.search(path.name)
        year = int(ym.group(1)) if ym else None
        status = "estimate_provided" if "estimate provided" in low else "complete"
        # period: 'Q1'..'Q4' from an explicit Qn or a quarter-end date.
        pm = re.search(r"\bQ([1-4])\b", path.name)
        if pm:
            period = f"Q{pm.group(1)}"
        else:
            dm = re.search(r"\b20\d{2}-(\d{2})-\d{2}\b", path.name)
            period = ({"03": "Q1", "06": "Q2", "09": "Q3", "12": "Q4"}
                      .get(dm.group(1)) if dm else None)
        doc_type = "k1_packet" if is_k1 else "financial_report"
        suffix = path.suffix.lower().lstrip(".")
        if is_k1:
            # stable per (year, suffix) so an estimate->complete update of the
            # same year reuses (and re-parses into) the same row.
            doc_id = f"k1_packet_{year}_{suffix}"
        else:
            # financials: one row per file (year+period can still collide, e.g.
            # regular vs audited Q4) -> disambiguate by filename.
            disc = hashlib.sha256(path.name.encode()).hexdigest()[:8]
            doc_id = f"financial_report_{year}_{period or 'NA'}_{disc}"
        sha = hashlib.sha256(path.read_bytes()).hexdigest()
        prior = conn.execute(
            "SELECT content_sha256 FROM tax_documents WHERE document_id=?",
            (doc_id,)).fetchone()

        with silver.transaction(conn):
            conn.execute(
                "INSERT OR REPLACE INTO tax_documents "
                "(document_id, doc_type, tax_year, period, document_status, "
                " filename, content_sha256, retrieved_at, payload) "
                "VALUES (?,?,?,?,?,?,?,strftime('%s','now'),?)",
                (doc_id, doc_type, year, period, status, path.name, sha, None))
            if is_k1 and suffix == "csv" and (prior is None or prior[0] != sha):
                # A K-1 package issued again replaces the year's rows
                # whole: a fund it no longer lists leaves with it.
                conn.execute("DELETE FROM k1_capital_accounts "
                             "WHERE source_document_id = ?", (doc_id,))
                _parse_k1_csv(conn, path, year, doc_id)
        n_docs += 1
    if n_docs:
        log.info("documents: %d file(s); k1_capital_accounts rows now %d",
                 n_docs, conn.execute("SELECT COUNT(*) FROM k1_capital_accounts").fetchone()[0])


def link_k1_vehicles(conn) -> None:
    """Point each K-1 row at the vehicle its portfolio company names, from
    the vehicles loaded so far (_vehicle_name_map). Every row is set on
    every load, so a vehicle seen after its K-1 CSV was parsed, or a name
    another vehicle has since made ambiguous, reads the same as in a
    rebuild."""
    name_to_vehicle = _vehicle_name_map(conn)
    with silver.transaction(conn):
        for (company,) in conn.execute(
                "SELECT DISTINCT portfolio_company FROM k1_capital_accounts "
                "WHERE portfolio_company IS NOT NULL").fetchall():
            conn.execute(
                "UPDATE k1_capital_accounts SET vehicle_external_id = ? "
                "WHERE portfolio_company = ?",
                (name_to_vehicle.get(company.strip().lower()), company))


# --------------------------------------------------------------------------
# K-1 statements -> position_snapshots (dated tax-basis valuation events)
# --------------------------------------------------------------------------

def _pair_k1_to_positions(conn):
    """Pair each K-1 SPV (fund_name) to a position. The fund — not the
    company label — is the stable identity: a renamed portfolio company
    keeps its old label on old tax years, so a fund is matched through
    EVERY label its K-1 rows ever carried. Real offerings always beat the
    thin funding-ledger-derived ones (a `funding:` offering only pairs when
    no real offering matches any label — a genuinely exited holding), and
    multi-SPV companies disambiguate by investment year + cumulative
    contribution amount (each SPV's is distinct).

    Returns (fund_to_pid, alias_to_pid): the per-fund pairing, plus every
    company label of a real-paired fund mapped to its position — the alias
    map link_funding_transactions uses to resolve pre-rename descriptions.
    A label claimed by two funds paired to different positions is dropped
    from the alias map as ambiguous."""
    # Positions per company, with their latest contributed + investment
    # year. The contribution is the portal's: the statement events are the
    # last load's pairing (rebuilt after this), so a run-by-run load would
    # read its own earlier pairing back where a rebuild reads none.
    pos_by_company = {}
    for pid, company, inv_date, contributed in conn.execute(
            "SELECT o.position_external_id, o.company_name, o.investment_date, "
            "       (SELECT contributed_minor FROM position_snapshots s "
            "          WHERE s.position_external_id = o.position_external_id "
            "            AND s.event_type <> 'statement' "
            "          ORDER BY as_of_date DESC LIMIT 1) "
            "  FROM offerings o").fetchall():
        pos_by_company.setdefault((company or "").strip().lower(), []).append(
            {"pid": pid, "year": _year_of(inv_date), "contrib": contributed or 0})

    # K-1 SPVs aggregated per fund across all labels (first contribution
    # year + lifetime contributions).
    funds = {}
    for company, fund, year, contrib in conn.execute(
            "SELECT portfolio_company, fund_name, tax_year, contributions_minor "
            "FROM k1_capital_accounts").fetchall():
        d = funds.setdefault(fund, {"labels": set(), "first_year": None, "total": 0})
        ck = (company or "").strip().lower()
        if ck:
            d["labels"].add(ck)
        if contrib:
            d["total"] += contrib
            d["first_year"] = year if d["first_year"] is None else min(d["first_year"], year)

    # Score every (fund, candidate) pair, assign best-first, one position
    # per fund and vice versa. Year mismatch dominates the contribution
    # delta; the funding: penalty dominates both.
    scored = []
    for fund, d in funds.items():
        seen = set()
        for ck in d["labels"]:
            for p in pos_by_company.get(ck, []):
                if p["pid"] in seen:
                    continue
                seen.add(p["pid"])
                s = (0 if d["first_year"] == p["year"]
                     else abs((d["first_year"] or 0) - (p["year"] or 0)) * 10**15)
                s += abs((d["total"] or 0) - (p["contrib"] or 0))
                if p["pid"].startswith("funding:"):
                    s += 10**18
                scored.append((s, fund, p["pid"]))
    fund_to_pid, taken = {}, set()
    for _score, fund, pid in sorted(scored, key=lambda t: (t[0], t[1], t[2])):
        if fund in fund_to_pid or pid in taken:
            continue
        fund_to_pid[fund] = pid
        taken.add(pid)

    alias_to_pid = {}
    for fund, d in funds.items():
        pid = fund_to_pid.get(fund)
        if pid is None or pid.startswith("funding:"):
            continue
        for ck in d["labels"]:
            alias_to_pid[ck] = None if alias_to_pid.get(ck, pid) != pid else pid
    return fund_to_pid, {k: v for k, v in alias_to_pid.items() if v}


def build_k1_statement_snapshots(conn, fund_to_pid) -> None:
    """For each K-1 SPV paired to a position, stamp the SPV's legal name + EIN
    onto the immutable offering, and emit one 'statement' position_snapshot
    per tax year at its Dec-31 — the tax-basis ending capital is the mark,
    cumulative contributions / distributions ride alongside. A final K-1
    marks the position exited (is_open=0).

    Statement events derive wholly from k1_capital_accounts, so they are
    rebuilt from scratch each load: existing 'statement' rows are deleted
    first, and so is an SPV identity the pairing no longer makes. A pairing
    that shifts between loads (e.g. a company rename healed by the alias
    matching) therefore leaves no stale marks on the previously-paired
    position, and no second offering carrying the fund's name."""
    if not fund_to_pid:
        return
    latest_run = conn.execute("SELECT MAX(snapshot_at) FROM dump_runs").fetchone()[0] or 0

    # Cumulative contributions / cash distributions per (fund, year).
    fund_years = {}
    for fund, year, contrib, cashdist, ending, final, ein in conn.execute(
            "SELECT fund_name, tax_year, contributions_minor, cash_distributions_minor, "
            "       ending_capital_minor, final_k1, fund_tax_id "
            "FROM k1_capital_accounts ORDER BY fund_name, tax_year").fetchall():
        fund_years.setdefault(fund, []).append(
            dict(year=year, contrib=contrib or 0, cashdist=cashdist or 0,
                 ending=ending, final=final, ein=ein))

    n = 0
    with silver.transaction(conn):
        conn.execute("DELETE FROM position_snapshots WHERE event_type = 'statement'")
        paired = {pid: fund for fund, pid in fund_to_pid.items()}
        for pid, fund in conn.execute(
                "SELECT position_external_id, fund_name FROM offerings "
                "WHERE fund_name IS NOT NULL").fetchall():
            if paired.get(pid) != fund:
                conn.execute(
                    "UPDATE offerings SET fund_name = NULL, fund_tax_id = NULL "
                    "WHERE position_external_id = ?", (pid,))
        for fund, pid in fund_to_pid.items():
            cum_c = cum_d = 0
            ein = next((y["ein"] for y in fund_years.get(fund, []) if y["ein"]), None)
            # Stamp the SPV identity onto the immutable offering.
            conn.execute(
                "UPDATE offerings SET fund_name = ?, fund_tax_id = COALESCE(fund_tax_id, ?) "
                "WHERE position_external_id = ?", (fund, ein, pid))
            for y in fund_years.get(fund, []):
                cum_c += y["contrib"]
                cum_d += y["cashdist"]
                if y["ending"] is None or not y["year"]:
                    continue
                put_snapshot(conn, pid, _year_end(y["year"]), "statement", "USD",
                             market=y["ending"], basis="tax_basis",
                             contributed=cum_c or None, distributions=cum_d or None,
                             is_open=not y["final"],
                             status="exited" if y["final"] else None,
                             snapshot_at=latest_run)
                n += 1
    if n:
        log.info("k1 statement events: %d (paired SPVs: %d)", n, len(fund_to_pid))


# --------------------------------------------------------------------------
# Fund financial reports -> position_snapshots (fair-value statement events)
# --------------------------------------------------------------------------

_FIN_DATE_RE = re.compile(r"-(\d{4})-(\d{2})-(\d{2})")


def _norm_alnum(s: str) -> str:
    """Lowercased alphanumerics only — the loosest name form, for matching
    fund legal names across punctuation/hyphenation variants."""
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def build_financial_statement_snapshots(conn, docs_dir: Path) -> None:
    """Parse each fund financial report's per-LP capital statement and emit
    a 'statement' snapshot with basis='fmv' at the report's period end —
    the partner's fair-value capital account balance, the closest on-source
    FMV mark a fund position has (the K-1 gives only tax basis).

    Runs after the K-1 pass, so a year-end fair-value statement replaces
    the same-dated tax-basis mark; the replaced row's cumulative
    contributed / distributions and is_open carry over when the statement
    page lacks its own. Reports match a fund offering (kind='fund' only —
    financial reports are not issued for SPVs) by the longest normalized
    offering name, company or fund-legal, contained in the filename."""
    docs_dir = Path(docs_dir)
    if not docs_dir.is_dir():
        return
    fund_names = []
    for pid, company, fund in conn.execute(
            "SELECT position_external_id, company_name, fund_name FROM offerings "
            "WHERE kind = 'fund'"):
        for name in (company, fund):
            nn = _norm_alnum(name)
            if len(nn) >= 8:
                fund_names.append((nn, pid))
    if not fund_names:
        return
    latest_run = conn.execute("SELECT MAX(snapshot_at) FROM dump_runs").fetchone()[0] or 0

    n = 0
    with silver.transaction(conn):
        for path in sorted(docs_dir.iterdir()):
            if (not path.is_file() or path.suffix.lower() != ".pdf"
                    or "schedule k-1" in path.name.lower()):
                continue
            dm = _FIN_DATE_RE.search(path.name)
            if not dm:
                continue
            fn = _norm_alnum(path.name)
            matches = [(nn, pid) for nn, pid in fund_names if nn in fn]
            if not matches:
                continue
            pid = max(matches, key=lambda t: len(t[0]))[1]
            parsed = statements.parse_partner_capital_statement(
                statements.pdf_text(path))
            if not parsed:
                continue
            as_of = int(datetime.datetime(
                int(dm.group(1)), int(dm.group(2)), int(dm.group(3)),
                tzinfo=datetime.timezone.utc).timestamp())
            prior = conn.execute(
                "SELECT contributed_minor, distributions_minor, is_open "
                "FROM position_snapshots "
                "WHERE position_external_id = ? AND as_of_date = ?",
                (pid, as_of)).fetchone()
            put_snapshot(conn, pid, as_of, "statement", "USD",
                         market=parsed["ending_capital_cents"], basis="fmv",
                         contributed=parsed["contributed_cents"]
                         if parsed["contributed_cents"] is not None
                         else (prior[0] if prior else None),
                         distributions=parsed["distributions_cents"]
                         if parsed["distributions_cents"] is not None
                         else (prior[1] if prior else None),
                         is_open=prior[2] if prior else 1,
                         status=None, snapshot_at=latest_run)
            n += 1
    if n:
        log.info("fund fair-value statement events: %d", n)


_PAREN_RE = re.compile(r"\s*\([^)]*\)")
_FUND_CO_PATTERNS = {
    "investment": re.compile(r"(?i)^\s*investment in (.+)$"),
    "refund": re.compile(r"(?i)^\s*refund (?:for|of) (.+?)(?:\s*\([^)]*\))?\s*$"),
    "disbursement": re.compile(r"(?i)^\s*disbursement\s*[-–]\s*(.+?)(?:\s+[-–]\s+|$)"),
}


def _norm_company(s: str) -> str:
    """Normalize a company name for matching: lowercase, drop parentheticals
    (e.g. a "(Series A)" suffix the funding ledger omits), drop dots/commas,
    collapse whitespace."""
    s = _PAREN_RE.sub("", (s or "").lower())
    s = re.sub(r"[.,]", "", s)
    return re.sub(r"\s+", " ", s).strip()


def _funding_company(ty: str, desc: str):
    """The company a funding transaction concerns, parsed from its description
    ("Investment in <company>", "Refund for <company> (…)", "Disbursement -
    <company> - …"). None for deposits / withdrawals / transfers."""
    pat = _FUND_CO_PATTERNS.get(ty)
    if not pat:
        return None
    m = pat.match(desc or "")
    return m.group(1).strip() if m else None


def link_funding_transactions(conn, k1_aliases=None) -> None:
    """Link each funding transaction to the SPV/fund instrument it concerns.
    The company is parsed from the description and matched (normalized) to the
    current offerings, extended by the K-1 alias map (old labels of renamed
    companies -> their real position):

      * exactly one current position -> link to it;
      * several current positions    -> a multi-SPV company (the description
        names only the company, not which SPV) -> pick the SPV whose
        investment date is closest to the transaction date (heuristic); if no
        invest dates are available, left account-level (NULL);
      * a K-1 alias                  -> a pre-rename description of a held
        position -> link to that position;
      * no match at all              -> an EXITED investment: a thin offering
        is DERIVED FROM THE FUNDING LEDGER here (so the instrument exists for
        the transaction to link to), and the transaction links to it.

    After linking, `funding:` offerings no transaction references any more
    are dropped along with their snapshots — the residue of descriptions
    that minted a phantom before the alias resolved them (a company rename
    heals in place).

    External-bank deposits / withdrawals name no company and stay
    account-level. Returns nothing; logs the link / exited / multi-SPV tallies."""
    norm_to_pids: dict[str, set] = {}
    inv_date: dict[str, int] = {}
    for pid, name, idate in conn.execute(
            "SELECT position_external_id, company_name, investment_date FROM offerings "
            "WHERE company_name IS NOT NULL AND company_name <> '' "
            "AND position_external_id NOT LIKE 'funding:%'"):
        norm_to_pids.setdefault(_norm_company(name), set()).add(pid)
        if idate is not None:
            inv_date[pid] = idate
    # Old labels of renamed companies resolve to the real position; a label
    # already covered by a current offering keeps its current-company
    # semantics (the alias only fills gaps).
    for alias, pid in (k1_aliases or {}).items():
        a = _norm_company(alias)
        if a and a not in norm_to_pids:
            norm_to_pids[a] = {pid}
    # bounded-substring patterns over the current companies, longest first so
    # the most specific name wins (a company name appears verbatim in every
    # description type, wherever it sits — so substring beats positional
    # parsing for matching KNOWN companies). Bounded on both sides, so a
    # name never matches the start or end of a longer word.
    pats = [(co, re.compile(r"(?<![a-z0-9])" + re.escape(co) + r"(?![a-z0-9])"))
            for co in sorted((c for c in norm_to_pids if c), key=len, reverse=True)]

    rows = conn.execute(
        "SELECT transaction_external_id, type, COALESCE(description, ''), occurred_at "
        "FROM funding_transactions "
        "WHERE type IN ('investment', 'disbursement', 'refund')").fetchall()
    n_link = n_exit = n_date = 0
    multi: dict[str, int] = {}
    exited: dict[str, str] = {}  # normalized company -> synthetic offering id
    with silver.transaction(conn):
        for txid, ty, desc, occurred in rows:
            d = _norm_company(desc)  # normalize both sides (dots/parens) before matching
            hit = next((co for co, pat in pats if pat.search(d)), None)
            if hit is not None:
                pids = norm_to_pids[hit]
                if len(pids) == 1:
                    pid = next(iter(pids))
                else:
                    # multi-SPV company: the description names only the company,
                    # so pick the SPV whose investment date is closest to the
                    # transaction date (a contribution/refund settles around its
                    # deal's close). A heuristic: it holds while deal dates are
                    # well apart.
                    cand = [(p, inv_date[p]) for p in pids if p in inv_date]
                    if cand and occurred is not None:
                        pid = min(cand, key=lambda pi: abs(occurred - pi[1]))[0]
                        n_date += 1
                    else:
                        multi[hit] = multi.get(hit, 0) + 1
                        continue
            else:  # no current position — an EXITED investment; parse its name
                company = _funding_company(ty, desc)
                co = _norm_company(company) if company else ""
                if not co:
                    continue
                pid = exited.get(co)
                if pid is None:
                    pid = "funding:" + (re.sub(r"[^a-z0-9]+", "-", co).strip("-") or "unknown")
                    # kind defaults to 'spv': individual AngelList syndicate
                    # deals are single-company SPVs (no fund/spv signal here).
                    conn.execute(
                        "INSERT OR IGNORE INTO offerings "
                        "(position_external_id, kind, company_name, currency) "
                        "VALUES (?, 'spv', ?, 'USD')", (pid, company.strip()))
                    exited[co] = pid
                    n_exit += 1
            conn.execute(
                "UPDATE funding_transactions SET position_external_id = ? "
                "WHERE transaction_external_id = ?", (pid, txid))
            n_link += 1
        # Drop phantoms nothing references: a description that once minted a
        # thin offering now resolves through the K-1 aliases, so the phantom
        # (and any snapshots stamped onto it while the pairing was unstable)
        # is dead weight that would double-count the position in gold.
        orphaned = ("SELECT position_external_id FROM offerings "
                    "WHERE position_external_id LIKE 'funding:%' "
                    "AND position_external_id NOT IN "
                    "(SELECT position_external_id FROM funding_transactions "
                    " WHERE position_external_id IS NOT NULL)")
        n_drop = conn.execute(
            "DELETE FROM position_snapshots WHERE position_external_id IN "
            f"({orphaned})").rowcount
        conn.execute(f"DELETE FROM offerings WHERE position_external_id IN ({orphaned})")
    log.info("funding tx linked: %d (exited instruments derived: %d, orphaned snapshots dropped: %d; "
             "multi-SPV disambiguated by date: %d; still unlinked: %d tx across %d companies)",
             n_link, n_exit, n_drop, n_date, sum(multi.values()), len(multi))


# --------------------------------------------------------------------------

def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description=__doc__.strip(),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--bronze-dir", type=Path, default=DEFAULT_BRONZE_DIR,
                   help="Bronze root to ingest from. Default: %(default)s.")
    p.add_argument("--silver-db", type=Path, default=None,
                   help="Silver SQLite DB path. DEFAULT: <bronze-dir>/angellist.db "
                        "— the bronze-root sibling of the run dirs (DESIGN.md).")
    p.add_argument("--documents-dir", type=Path, default=None,
                   help="Dir of downloaded tax documents (K-1 CSV/PDF, financial "
                        "statements) to parse. DEFAULT: "
                        "<bronze-dir>/angellist-documents — the bronze-root "
                        "sibling `download` saves into, so silver stays "
                        "reproducible from bronze alone. No-op when missing.")
    return p


# The silver DB and the documents dir are bronze-ROOT siblings of the
# timestamped run dirs (DESIGN.md), so their defaults derive from
# --bronze-dir: scoping it to another tree scopes them too, and the
# in-container default still lands on the /data paths the wrapper mounts.
def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    return (args.silver_db if args.silver_db is not None
            else args.bronze_dir / "angellist.db"), args.bronze_dir


def _documents_dir(load: loader.Load) -> Path:
    return (load.args.documents_dir if load.args.documents_dir is not None
            else load.bronze_dir / "angellist-documents")


def _run_columns(run: loader.Run) -> dict:
    """The run's `dump_runs` row: its instant and its run.json as stored.
    `load_run` adds the invest account slug."""
    manifest = run.dir / "run.json"
    return {"snapshot_at": run.snapshot_at,
            "payload": manifest.read_text() if manifest.is_file() else None}


# What load_run counts in a run, in its order.
RUN_COUNTS = ("positions", "commitments", "funding tx")


def load_run(conn, run: loader.Run) -> tuple[int, int, int]:
    run.row["invest_account_slug"], counts = load_snapshot(
        conn, run.snapshot_at, run.dir)
    return counts


def _document_passes(conn, load: loader.Load) -> None:
    """The passes over every loaded run and the documents dir."""
    docs_dir = _documents_dir(load)
    load_documents(conn, docs_dir)
    link_k1_vehicles(conn)
    fund_to_pid, k1_aliases = _pair_k1_to_positions(conn)
    build_k1_statement_snapshots(conn, fund_to_pid)
    build_financial_statement_snapshots(conn, docs_dir)
    link_funding_transactions(conn, k1_aliases)


# A dump whose walk never finished (no run.json, or a status other than
# complete) may hold a truncated captures.jsonl; pending_run_dirs skips it,
# and prune reclaims it instead.
SPEC = loader.LoaderSpec(
    name="angellist", schema=MIGRATIONS, load_run=load_run, parser=_parser,
    counts=RUN_COUNTS, defaults=_paths, after_runs=_document_passes,
    run_columns=_run_columns)


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    sys.exit(main())
