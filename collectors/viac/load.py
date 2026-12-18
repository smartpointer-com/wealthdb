#!/usr/bin/env python3
"""
VIAC bronze -> silver loader.

Walks a bronze directory tree (as produced by download.py), applies
any pending schema migrations, then loads each not-yet-ingested
dump into a SQLite silver database through the shared load frame
(collectorkit.loader): one dump = one transaction, the `dump_runs`
row last, so a failure mid-load rolls the whole dump back and a re-run
retries it.

Usage:
    load.py [--silver-db PATH] [--bronze-dir PATH] [-v]

By default, walks /data (= $XDG_DATA_HOME/wealthdb/viac on the host) and
loads into /data/viac.db.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from collectorkit import (
    bronze, derivations, documents, loader, parse, silver, srcfp,
)
from collectorkit.silver import canonical_json

import pdf_parsers

logger = logging.getLogger("load")

# A report row's identity is (snapshot_at, account, ISIN) — no free text,
# but every component is a regex capture off the page, so moving the as-of
# date, the portfolio anchor or the ISIN token re-lands a whole quarter
# under a different key while the old rows stay. What stops that is the
# per-document delete in `derive_report`: re-parsing a report replaces its
# own rows, whatever keys they land under.
#
# `document_derivations` (migration 0006) records which generation read
# each report. Each dump's pass reads the reports it carries; after the
# dumps, `load_underived_reports` reads every indexed report this
# generation has not, from its stored PDF. The generation is the
# fingerprint of `pdf_parsers`, pypdfium2 and the Python version, so a
# change to any of them re-derives the whole archive at the next load.
REPORT_GENERATION_SCOPE = "reports"
REPORT_GENERATION = srcfp.parser_fingerprint([pdf_parsers], ("pypdfium2",))

# Path to migrations dir relative to this script.
MIGRATIONS_DIR = Path(__file__).parent / "migrations"

# Default mount points inside the container.
DEFAULT_BRONZE_DIR = Path("/data")
DEFAULT_SILVER_DB = Path("/data/viac.db")


# ============================================================
# Taxonomy mappings
# ============================================================

# VIAC's top-level assetsByClasses key → wealthdb canonical
# asset_class. Anything VIAC adds that is not cataloged here
# falls through to 'other'; the original VIAC label is preserved
# on positions.viac_asset_class for downstream review.
VIAC_ASSET_CLASS_MAP: dict[str, str] = {
    "EQUITIES": "equity",
    "BONDS": "bond",
    "REAL_ESTATE": "fund",          # property funds / REITs
    "ALTERNATIVES": "other",
    "COMMODITIES": "metal",
    "LIQUIDITY": "money_market",
}

# VIAC's transactions[].type → wealthdb canonical kind. The full
# list of known values is in the silver schema header comment;
# anything new falls through to 'other'.
VIAC_TX_KIND_MAP: dict[str, str] = {
    "INTEREST":              "interest",
    "FEE_CHARGE":            "fee",
    "CONTRIBUTION":          "deposit",
    "TRADE_BUY":             "buy",
    "TRADE_SELL":            "sell",
    "DIVIDEND":              "dividend",
    "DIVIDEND_CANCELLATION": "corporate_action",
    "FUSION_NEW_FONDS":      "corporate_action",
    "FUSION_FONDS_RESET":    "corporate_action",
}


# ============================================================
# Helpers
# ============================================================

# VIAC wraps a decimal in a tagged envelope — `{"__type":
# "VIAC_DECIMAL", "__value": "12.30"}` — and can also send a bare JSON
# number. Both shapes must load: bronze is immutable, so a re-parse of an
# older run must still produce the rows it produced the first time.
VIAC_DECIMAL_TYPE = "VIAC_DECIMAL"


def viac_decimal(value: Any) -> float | None:
    """One VIAC decimal field as a float, from either wire shape.

    Absent stays absent. An unrecognized shape raises rather than
    returning None, so a new wire shape stops the load instead of
    writing a run of silent nulls. The message names the shape only;
    the value is a real balance. The column is REAL, so the envelope's
    extra precision is dropped.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        # bool is an int in Python, and never a decimal here.
        raise ValueError("VIAC decimal was a bool")
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            raise ValueError(
                "VIAC decimal was a string that is not a number") from None
    if isinstance(value, dict):
        kind = value.get("__type")
        if kind != VIAC_DECIMAL_TYPE:
            raise ValueError(f"unknown tagged value: __type={kind!r}")
        try:
            return float(value["__value"])
        except (KeyError, TypeError, ValueError):
            raise ValueError(
                f"{VIAC_DECIMAL_TYPE} envelope carried a "
                f"{type(value.get('__value')).__name__}, "
                f"not a decimal string") from None
    raise ValueError(
        f"unsupported shape for a VIAC decimal: {type(value).__name__}")


def parse_account_id(account_external_id: str) -> tuple[str, str]:
    """Split a VIAC portfolio number into (product_code, portfolio_index).

    Examples:
      '3.NNN.NNN.NNN.NN' -> ('3', 'NN')   (Pillar-3a)
      '2.NNN.NNN.NNN.O'  -> ('2', 'O')    (PVB mandatory)
      '2.NNN.NNN.NNN.U'  -> ('2', 'U')    (PVB extra-mandatory)
    """
    parts = account_external_id.split(".")
    if len(parts) < 2:
        return ("", "")
    return (parts[0], parts[-1])


def synthesize_transaction_id(
    account_external_id: str,
    tx_type: str,
    value_date_epoch: int,
    amount_chf: float | None,
    document_number: str | None,
) -> str:
    """Deterministic synthetic id over the row's promoted columns.

    VIAC doesn't surface a stable per-event id on the wire — the
    `documentNumber` is shared across the two legs of corporate-
    action pairs and is occasionally absent. A SHA-256 prefix gives
    replay convergence: re-loading the same bronze produces the
    same id.
    """
    blob = f"{account_external_id}|{tx_type}|{value_date_epoch}|" \
           f"{amount_chf if amount_chf is not None else ''}|" \
           f"{document_number or ''}"
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def asset_class_for(viac_class: str | None) -> str:
    """Map VIAC's top-level assetsByClasses key to canonical."""
    if not viac_class:
        return "other"
    return VIAC_ASSET_CLASS_MAP.get(viac_class.upper(), "other")


def tx_kind_for(viac_type: str | None) -> str:
    if not viac_type:
        return "other"
    return VIAC_TX_KIND_MAP.get(viac_type, "other")


def etf_link_en(position_payload: dict[str, Any]) -> str | None:
    """Pull the English factsheet URL from VIAC's etfLinkByLanguages
    map when present. Convenience promote — gold can re-derive from
    payload if it wants other languages."""
    links = position_payload.get("etfLinkByLanguages")
    if isinstance(links, dict):
        return links.get("en") or links.get("EN")
    return None


# ============================================================
# Per-bronze-dump load
# ============================================================

def load_accounts_phase(
    conn: sqlite3.Connection,
    snapshot_at: int,
    run_dir: Path,
) -> list[dict[str, Any]]:
    """Read portfolio-inventory.json + per-portfolio strategy.json,
    insert into `accounts`. Returns the inventory's flat portfolio
    list (p3a + pvb + inv) so the positions phase can iterate."""
    inventory_path = run_dir / "wealth" / "portfolio-inventory.json"
    if not inventory_path.is_file():
        logger.warning(
            "no wealth/portfolio-inventory.json in %s — skipping accounts phase",
            run_dir,
        )
        return []
    inventory = json.loads(inventory_path.read_text(encoding="utf-8"))
    flat: list[dict[str, Any]] = []
    for product_key in ("p3a", "pvb", "inv"):
        for entry in (inventory.get(product_key) or []):
            entry["_product_key"] = product_key
            flat.append(entry)

    for entry in flat:
        number = entry.get("number")
        if not number:
            logger.warning("portfolio entry missing 'number' (keys %s)",
                           sorted(entry))
            continue
        product_code, portfolio_index = parse_account_id(number)

        # p3a portfolios get a strategy.json with current/target
        # strategy, custody bank, investment type, etc. PVB / INV
        # entries don't (download.py doesn't fetch them); the
        # corresponding columns stay NULL.
        strategy_payload: dict[str, Any] = {}
        strategy_path = run_dir / "positions" / number / "strategy.json"
        if strategy_path.is_file():
            try:
                strategy_payload = json.loads(strategy_path.read_text(encoding="utf-8"))
            except json.JSONDecodeError as e:
                logger.warning("strategy.json for %s parse failed: %s",
                               bronze.log_id(number), e)

        current_strategy = strategy_payload.get("currentStrategy") or {}
        strategy_obj = entry.get("strategy") or {}

        merged_payload = {
            "inventory": entry,
            "strategy": strategy_payload or None,
        }

        # management_style: VIAC products are robo-managed (see
        # DESIGN.md §7). The column is set
        # explicitly here so the loader documents the contract; if
        # VIAC ever ships a non-robo product, this branches on
        # product_code or strategy.
        conn.execute(
            """
            INSERT INTO accounts (
                snapshot_at, account_external_id,
                product_code, portfolio_index,
                name, state,
                inventory_index, inventory_sort_index,
                investment_focus, risk_level,
                strategy_id, strategy_is_custom,
                custody_bank, remainder_allocation,
                investment_type, interest_rate,
                foundation, portfolio_type,
                management_style,
                currency_code, payload
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                snapshot_at, number,
                product_code, portfolio_index,
                entry.get("name"), entry.get("state"),
                entry.get("index"), entry.get("sortIndex"),
                strategy_obj.get("investmentFocus"),
                strategy_obj.get("riskLevel"),
                current_strategy.get("id"),
                1 if current_strategy.get("custom") else (0 if "custom" in current_strategy else None),
                current_strategy.get("custodyBank"),
                current_strategy.get("remainderAllocation"),
                strategy_payload.get("investmentType"),
                strategy_payload.get("interestRate"),
                entry.get("foundation"),
                entry.get("portfolioType"),
                "automated",
                "CHF",
                canonical_json(merged_payload),
            ),
        )
    logger.info("  accounts phase: %d portfolio(s)", len(flat))
    return flat


def load_positions_phase(
    conn: sqlite3.Connection,
    snapshot_at: int,
    run_dir: Path,
    portfolios: list[dict[str, Any]],
) -> None:
    """For each portfolio with an assets.json (Pillar-3a in the
    current download.py), insert positions + cash_balances and
    upsert instruments."""
    n_positions = 0
    n_cash = 0
    for entry in portfolios:
        number = entry.get("number")
        if not number:
            continue
        assets_path = run_dir / "positions" / number / "assets.json"
        if not assets_path.is_file():
            continue
        assets = json.loads(assets_path.read_text(encoding="utf-8"))

        # cash_balances: assets.cashAmount → balance_kind='cash'
        cash_amount = assets.get("cashAmount")
        if cash_amount is not None:
            conn.execute(
                """
                INSERT INTO cash_balances (
                    snapshot_at, account_external_id, currency,
                    balance_kind, amount, payload
                ) VALUES (?,?,?,?,?,?)
                """,
                (
                    snapshot_at, number, "CHF", "cash",
                    float(cash_amount),
                    canonical_json({
                        "source_field": "cashAmount",
                        "interestRate": assets.get("interestRate"),
                    }),
                ),
            )
            n_cash += 1

        # positions + instruments
        classes = assets.get("assetsByClasses") or {}
        for viac_class, items in classes.items():
            canonical = asset_class_for(viac_class)
            for pos in (items or []):
                isin = pos.get("isin")
                if not isin:
                    # ISIN-less positions shouldn't happen for VIAC's
                    # ETF/fund universe — logged, so a new shape is
                    # seen and a key for it can be chosen.
                    logger.warning(
                        "position without ISIN in %s (%s): %s",
                        bronze.log_id(number), viac_class, pos.get("name"),
                    )
                    continue
                # VIAC's JSON key `amount` carries units (NOT CHF —
                # that's `ratioInChf`); the silver columns are
                # named `quantity` / `market_value_chf` to match
                # canonical / gold semantics.
                conn.execute(
                    """
                    INSERT INTO positions (
                        snapshot_at, account_external_id, instrument_external_id,
                        asset_class, viac_asset_class, sub_asset_class,
                        currency_code, name,
                        quantity, ratio, market_value_chf,
                        acquisition_price, asset_price, rate_of_return,
                        payload
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                    """,
                    (
                        snapshot_at, number, isin,
                        canonical, viac_class, pos.get("subAssetClassType"),
                        pos.get("currencyCode"), pos.get("name"),
                        pos.get("amount"),         # → quantity
                        pos.get("ratio"),
                        pos.get("ratioInChf"),     # → market_value_chf
                        pos.get("acquisitionPrice"),
                        pos.get("assetPrice"),
                        pos.get("rateOfReturn"),
                        canonical_json(pos),
                    ),
                )
                n_positions += 1
                conn.execute(
                    """
                    INSERT INTO instruments (
                        instrument_external_id, isin, name,
                        currency_code, asset_class,
                        viac_asset_class, sub_asset_class,
                        etf_link_en,
                        first_seen_at, last_seen_at, payload
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
                    ON CONFLICT(instrument_external_id) DO UPDATE SET
                        name = excluded.name,
                        currency_code = excluded.currency_code,
                        asset_class = excluded.asset_class,
                        viac_asset_class = excluded.viac_asset_class,
                        sub_asset_class = excluded.sub_asset_class,
                        etf_link_en = excluded.etf_link_en,
                        first_seen_at = MIN(instruments.first_seen_at, excluded.first_seen_at),
                        last_seen_at = MAX(instruments.last_seen_at, excluded.last_seen_at),
                        payload = excluded.payload
                    """,
                    (
                        isin, isin, pos.get("name"),
                        pos.get("currencyCode"), canonical,
                        viac_class, pos.get("subAssetClassType"),
                        etf_link_en(pos),
                        snapshot_at, snapshot_at,
                        canonical_json(pos),
                    ),
                )
    logger.info(
        "  positions phase: %d position(s), %d cash_balance(s)",
        n_positions, n_cash,
    )


def _instrument_for_description(conn, description: str | None) -> str | None:
    """The instrument a transaction's description names, or None.

    VIAC states the fund in free text and nowhere else, but that text IS
    the `name` this silver already stores against the ISIN, so the
    resolution is a lookup rather than a parse.

    A name matching more than one instrument resolves to None — the
    shape being a fund reissued under a second ISIN with both rows
    keeping the name. A trade put on the wrong line of a portfolio
    holding both would be invisible from the outside, where an
    unresolved row is not.
    """
    if not description:
        return None
    rows = conn.execute(
        "SELECT instrument_external_id FROM instruments WHERE name = ?",
        (description,),
    ).fetchall()
    return rows[0]["instrument_external_id"] if len(rows) == 1 else None


def load_transactions_phase(
    conn: sqlite3.Connection,
    snapshot_at: int,
    run_dir: Path,
    *,
    since: date | None = None,
    until: date | None = None,
) -> None:
    """Parse transactions/all.json — keyed by portfolio number,
    each value a list of {type, amountInChf, valueDate,
    balanceAfterBooking, documentNumber}.

    ``since`` / ``until`` come from the bronze run's `windows` block
    (populated by download.py). Items whose ``valueDate`` falls
    outside [since, until] are dropped client-side — the REST
    endpoint has no date filter, so bronze always holds the full
    history. Either bound can be None ("no bound", load
    every transaction)."""
    tx_path = run_dir / "transactions" / "all.json"
    if not tx_path.is_file():
        logger.info("  transactions phase: no transactions/all.json — skipping")
        return
    tx_root = json.loads(tx_path.read_text(encoding="utf-8"))
    per_portfolio = tx_root.get("transactions") or {}
    n_total = 0
    n_skipped = 0
    n_outside = 0
    for number, items in per_portfolio.items():
        for t in (items or []):
            tx_type = t.get("type")
            vd_str = t.get("valueDate")
            value_date = parse.iso_date_to_epoch(vd_str)
            if not tx_type or value_date is None:
                n_skipped += 1
                continue
            # Date-window filter (download-time windows from run.json).
            # Apply on the raw YYYY-MM-DD slice rather than re-deriving
            # from the epoch computed above — keeps the window check
            # in calendar-date terms and avoids a timezone round-trip.
            if since is not None or until is not None:
                vd = parse.iso_date(vd_str)
                if vd is not None:
                    if since is not None and vd < since:
                        n_outside += 1
                        continue
                    if until is not None and vd > until:
                        n_outside += 1
                        continue
            amount_chf = t.get("amountInChf")
            doc_num = t.get("documentNumber")
            tx_id = synthesize_transaction_id(
                number, tx_type, value_date, amount_chf, doc_num,
            )
            # INSERT OR REPLACE on the synthetic id → re-loading
            # converges. snapshot_at records the dump that first
            # observed the event; a guard keeps the original first-
            # observation timestamp on conflict.
            existing = conn.execute(
                "SELECT snapshot_at FROM transactions WHERE transaction_external_id = ?",
                (tx_id,),
            ).fetchone()
            first_observation = (
                existing["snapshot_at"] if existing else snapshot_at
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO transactions (
                    transaction_external_id, snapshot_at,
                    occurred_at, account_external_id,
                    type, kind,
                    amount_chf, balance_after_chf,
                    document_number, currency, payload,
                    instrument_external_id
                ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    tx_id, first_observation,
                    value_date, number,
                    tx_type, tx_kind_for(tx_type),
                    amount_chf, t.get("balanceAfterBooking"),
                    doc_num, "CHF", canonical_json(t),
                    _instrument_for_description(conn, t.get("description")),
                ),
            )
            n_total += 1
    msg = "  transactions phase: %d loaded, %d skipped (missing fields)"
    args: tuple = (n_total, n_skipped)
    if n_outside:
        msg += ", %d outside window"
        args += (n_outside,)
    logger.info(msg, *args)


def load_wealth_history_phase(
    conn: sqlite3.Connection,
    snapshot_at: int,
    run_dir: Path,
) -> None:
    """Zip dailyWealth + dailyPerformance + dailyInvestedAmounts by
    date into one row per (snapshot, value_date)."""
    path = run_dir / "wealth" / "summary.json"
    if not path.is_file():
        logger.info("  wealth_history phase: no summary.json — skipping")
        return
    summary = json.loads(path.read_text(encoding="utf-8"))

    def by_date(series_name: str) -> dict[int, dict[str, Any]]:
        out: dict[int, dict[str, Any]] = {}
        for row in (summary.get(series_name) or []):
            d = parse.iso_date_to_epoch(row.get("date"))
            if d is not None:
                out[d] = row
        return out

    wealth   = by_date("dailyWealth")
    perf     = by_date("dailyPerformance")
    invested = by_date("dailyInvestedAmounts")

    all_dates = sorted(set(wealth) | set(perf) | set(invested))
    for d in all_dates:
        w = wealth.get(d, {})
        p = perf.get(d, {})
        i = invested.get(d, {})
        conn.execute(
            """
            INSERT INTO wealth_history (
                snapshot_at, value_date,
                wealth_value, performance_value, invested_amount,
                payload
            ) VALUES (?,?,?,?,?,?)
            """,
            (
                snapshot_at, d,
                viac_decimal(w.get("value")),
                viac_decimal(p.get("value")),
                viac_decimal(i.get("value")),
                canonical_json({"wealth": w, "performance": p, "invested": i}),
            ),
        )
    logger.info("  wealth_history phase: %d daily row(s)", len(all_dates))


# Document subtypes whose PDFs carry a full historical holdings
# table. The periodic auto-generated report and the on-demand manual
# one share the same "Securities overview" layout.
REPORT_SUBTYPES = ("INVESTMENT_REPORTING", "MANUAL_INVESTMENT_REPORTING")

# The indexed reports, one row per report: its content sha256 (the
# derivation key), its document number and its path under the bronze root.
# A document number with more than one content stands for its newest, the
# one the latest dump carried, so its rows come from that content alone.
# Oldest first, the order the dumps carried them in.
_SUBTYPES_SQL = ", ".join(f"'{t}'" for t in REPORT_SUBTYPES)
REPORT_DOCUMENTS = f"""
SELECT d.content_sha256, d.viac_doc_id, d.bronze_path
  FROM documents d
 WHERE d.doc_subtype IN ({_SUBTYPES_SQL})
   AND NOT EXISTS (
       SELECT 1 FROM documents n
        WHERE n.viac_doc_id = d.viac_doc_id
          AND n.doc_subtype IN ({_SUBTYPES_SQL})
          AND (n.last_seen_at, n.first_seen_at, n.content_sha256)
            > (d.last_seen_at, d.first_seen_at, d.content_sha256))
 ORDER BY d.last_seen_at, d.first_seen_at, d.content_sha256
"""


def _upsert_report_instrument(
    conn: sqlite3.Connection, pos: pdf_parsers.ReportPosition, seen_at: int,
) -> None:
    """Upsert an instrument observed in a historical report. Prefers
    existing (live-load) metadata — only fills nulls, lowers
    first_seen_at, raises last_seen_at — and leaves etf_link_en /
    payload untouched, so a richer live row is never clobbered by an
    older report row. This is how an ISIN held only in the past (sold
    before the first live scrape) enters the catalog, while a
    still-held instrument keeps its live metadata and gains an earlier
    first_seen_at.

    A report row's asset_class is its section as printed (an empty one
    when the row has none); the gold adapter maps it. An empty class
    counts as filled, so a later report does not replace it."""
    conn.execute(
        """
        INSERT INTO instruments (
            instrument_external_id, isin, name, currency_code,
            asset_class, viac_asset_class, sub_asset_class, etf_link_en,
            first_seen_at, last_seen_at, payload
        ) VALUES (?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(instrument_external_id) DO UPDATE SET
            name             = COALESCE(instruments.name, excluded.name),
            currency_code    = COALESCE(instruments.currency_code, excluded.currency_code),
            asset_class      = COALESCE(instruments.asset_class, excluded.asset_class),
            viac_asset_class = COALESCE(instruments.viac_asset_class, excluded.viac_asset_class),
            sub_asset_class  = COALESCE(instruments.sub_asset_class, excluded.sub_asset_class),
            first_seen_at    = MIN(instruments.first_seen_at, excluded.first_seen_at),
            last_seen_at     = MAX(instruments.last_seen_at, excluded.last_seen_at)
        """,
        (
            pos.isin, pos.isin, pos.name, pos.currency_code,
            pos.viac_section, pos.viac_section, pos.sub_asset_class, None,
            seen_at, seen_at,
            canonical_json({
                "isin": pos.isin, "name": pos.name,
                "source": "report", "asset_class": pos.viac_section,
            }),
        ),
    )


def derive_report(conn: sqlite3.Connection, doc_id: str,
                  pdf_path: Path) -> tuple[int, int] | None:
    """Parse one Reporting PDF and replace its rows: its positions and
    cash balances, tagged source='report:<docid>' and keyed on the
    report's as-of date, and the instruments it names. Returns the
    (position, cash) row counts, or None for a report that yields
    nothing (logged; its earlier rows stay).

    snapshot_at is the report as-of date, NOT the dump time — the rows
    are independent of the per-dump snapshot_at the live phases use, so
    historical and live snapshots coexist in the same tables. INSERT OR
    REPLACE makes re-parsing the same stable report converge. A row's
    asset_class is its section as printed; the gold adapter maps it."""
    try:
        parsed = pdf_parsers.parse_investment_report(pdf_path)
    except Exception as e:  # noqa: BLE001 — one bad PDF mustn't fail the dump
        logger.warning("report %s parse failed: %s", doc_id, e)
        return None
    as_of = parse.iso_date_to_epoch(parsed.as_of_date)
    if as_of is None:
        logger.warning("report %s: no parseable as-of date — skipping", doc_id)
        return None
    # Its cash alone does not load either: the parser reads no securities
    # total, so a portfolio of cash only looks the same as a holdings
    # table the row grammar did not match.
    if not parsed.positions:
        logger.warning("report %s: no positions parsed — skipping", doc_id)
        return None
    source = f"report:{doc_id}"
    # Drop what this report wrote last time before writing it again.
    # Per DOCUMENT, because a document is the unit a pass re-derives: a
    # dump's pass walks that dump's own index, so a scope-wide purge there
    # would delete every other dump's reports and refill none of them. The
    # `source` tag (migration 0003) names a document's rows exactly; the
    # live REST rows carry their own tag and are untouched.
    for table in ("positions", "cash_balances"):
        conn.execute(f"DELETE FROM {table} WHERE source = ?", (source,))
    for p in parsed.positions:
        conn.execute(
            """
            INSERT OR REPLACE INTO positions (
                snapshot_at, account_external_id, instrument_external_id,
                asset_class, viac_asset_class, sub_asset_class,
                currency_code, name,
                quantity, ratio, market_value_chf,
                acquisition_price, asset_price, rate_of_return,
                source, payload
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                as_of, p.account_external_id, p.isin,
                p.viac_section, p.viac_section, p.sub_asset_class,
                p.currency_code, p.name,
                p.quantity, p.ratio, p.market_value_chf,
                p.acquisition_price, p.asset_price, p.rate_of_return,
                source,
                canonical_json({
                    "doc_id": doc_id, "as_of": parsed.as_of_date,
                    "name": p.name, "fx": p.currency_code,
                    "quantity": p.quantity,
                    "market_value_chf": p.market_value_chf,
                    "initial_price": p.acquisition_price,
                    "price": p.asset_price,
                    "return_pct": p.rate_of_return,
                    "section": p.viac_section,
                    "sub_asset_class": p.sub_asset_class,
                }),
            ),
        )
        _upsert_report_instrument(conn, p, as_of)
    for cb in parsed.cash:
        conn.execute(
            """
            INSERT OR REPLACE INTO cash_balances (
                snapshot_at, account_external_id, currency,
                balance_kind, amount, source, payload
            ) VALUES (?,?,?,?,?,?,?)
            """,
            (
                as_of, cb.account_external_id, cb.currency,
                "cash", cb.amount, source,
                canonical_json({
                    "doc_id": doc_id, "as_of": parsed.as_of_date,
                    "source_field": "3a_account_liquidity",
                }),
            ),
        )
    return len(parsed.positions), len(parsed.cash)


def _record_report(conn: sqlite3.Connection, content_sha256: str,
                   counts: tuple[int, int] | None) -> None:
    """Record a report as read by this generation. One that yields
    nothing is recorded with no rows: the same parser reads the same
    bytes the same way, so only a new generation reads it again."""
    derivations.record_derivation(
        conn, content_sha256, REPORT_GENERATION_SCOPE, REPORT_GENERATION,
        sum(counts) if counts else 0)


def load_historical_reports_phase(
    conn: sqlite3.Connection,
    run_dir: Path,
) -> None:
    """Parse INVESTMENT_REPORTING PDFs in this dump into historical
    position + cash snapshots.

    VIAC's REST API only exposes current holdings; these periodic
    "Reporting" statement PDFs are the only source of holdings
    history. Each one is a period-end statement covering every
    portfolio under the contract, so parsing it yields one positions
    snapshot — plus one cash balance per portfolio — as of the report
    date, going back to the contract's first year. Each report is
    replaced by `derive_report` and recorded under this generation."""
    index_path = run_dir / "documents" / "index.json"
    if not index_path.is_file():
        return
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(index, list):
        return
    n_reports = n_positions = n_cash = 0
    for d in index:
        if d.get("subType") not in REPORT_SUBTYPES:
            continue
        doc_id = d.get("documentNumber")
        if not doc_id:
            continue
        pdf_path = run_dir / "documents" / f"{doc_id}.pdf"
        if not pdf_path.is_file():
            # Not in this dump's documents/: outside the run's
            # --lookback window, or its fetch failed. A dump whose
            # window covers it carries it; skip here.
            continue
        counts = derive_report(conn, doc_id, pdf_path)
        _record_report(conn, bronze.sha256_file(pdf_path)[0], counts)
        if counts is None:
            continue
        n_reports += 1
        n_positions += counts[0]
        n_cash += counts[1]
    if n_reports:
        logger.info(
            "  historical reports phase: %d report(s), %d position(s), %d cash row(s)",
            n_reports, n_positions, n_cash,
        )


def load_underived_reports(conn: sqlite3.Connection,
                           load: loader.Load) -> None:
    """After the dumps: derive every indexed report this generation has
    not read, from its stored PDF (`documents.bronze_path`), in one
    transaction. A routine load finds none; the first load under a new
    parser generation reads them all."""
    pending = derivations.pending_derivations(
        conn, REPORT_GENERATION_SCOPE, REPORT_GENERATION, REPORT_DOCUMENTS)
    if not pending:
        return
    n_reports = 0
    with silver.transaction(conn):
        for content_sha256, doc_id, bronze_path in pending:
            pdf_path = load.bronze_dir / bronze_path
            if not pdf_path.is_file():
                logger.warning("report %s: PDF missing on disk — skipping",
                               doc_id)
                continue
            counts = derive_report(conn, doc_id, pdf_path)
            _record_report(conn, content_sha256, counts)
            n_reports += counts is not None
    logger.info("  stored reports: %d of %d derived", n_reports, len(pending))


# Names the fund of each trade that names none: the one instrument whose
# name its description is, as _instrument_for_description does at insert.
# A fund can enter `instruments` after its trade loaded, from a later dump
# or from a report, and a trade older than a dump's window is not written
# again; so this runs after every load.
_RESOLVE_TRADE_INSTRUMENTS = """
UPDATE transactions
   SET instrument_external_id = (
       SELECT i.instrument_external_id FROM instruments i
        WHERE i.name = json_extract(transactions.payload, '$.description'))
 WHERE instrument_external_id IS NULL
   AND (SELECT COUNT(*) FROM instruments i
         WHERE i.name = json_extract(transactions.payload, '$.description')) = 1
"""


def resolve_trade_instruments(conn: sqlite3.Connection) -> None:
    """Name the fund of each trade that names none yet, where its
    description now names exactly one instrument."""
    with silver.transaction(conn):
        n = conn.execute(_RESOLVE_TRADE_INSTRUMENTS).rowcount
    if n:
        logger.info("  %d transaction(s) now name their instrument", n)


def after_runs(conn: sqlite3.Connection, load: loader.Load) -> None:
    """After the dumps: the reports not derived yet, then the trades whose
    fund only they or a later dump named."""
    load_underived_reports(conn, load)
    resolve_trade_instruments(conn)


def load_documents_phase(
    conn: sqlite3.Connection,
    snapshot_at: int,
    run_dir: Path,
) -> None:
    """Read documents/index.json + the PDFs on disk, content-dedup,
    upsert `documents`. PDFs themselves stay on disk; this is just
    the index. A document indexed but not on disk was outside the run's
    --lookback window, skipped by `--no-transaction-documents`, or failed
    to fetch. A later dump that downloads it catches up."""
    index_path = run_dir / "documents" / "index.json"
    if not index_path.is_file():
        logger.info("  documents phase: no index.json — skipping")
        return
    index = json.loads(index_path.read_text(encoding="utf-8"))
    if not isinstance(index, list):
        logger.warning(
            "documents/index.json is %s (expected list) — skipping",
            type(index).__name__,
        )
        return

    def columns(d: dict, doc_id, file_size: int) -> dict:
        return {
            "viac_doc_id": doc_id,
            "doc_type": d.get("type") or "UNKNOWN",
            "doc_subtype": d.get("subType"),
            "mime_type": d.get("mimeType"),
            "language": d.get("language"),
            "product": d.get("product"),
            "timestamp": parse.iso_timestamp_to_epoch(d.get("timestamp")),
            "file_size": file_size,
        }

    n = documents.index_documents(
        conn, snapshot_at, run_dir, index,
        id_of=lambda d: d.get("documentNumber") or None, columns_of=columns)
    logger.info(
        "  documents phase: %d new, %d existing refreshed, %d indexed-but-not-on-disk",
        n.inserted, n.refreshed, n.missing,
    )


def load_run(conn: sqlite3.Connection, run: loader.Run) -> None:
    """Load one bronze run dir into silver, inside the frame's
    transaction for the run."""
    logger.info("loading dump %s (snapshot_at=%d)", run.dir.name,
                run.snapshot_at)
    # Transactions window comes from the bronze run's windows block
    # (set by download.py's resolve_lookback). A missing or unparseable
    # bound is no bound; a dump without the block loads everything.
    windows = run.manifest.get("windows") or {}
    tx_since = parse.iso_date(windows.get("since"))
    tx_until = parse.iso_date(windows.get("until"))

    portfolios = load_accounts_phase(conn, run.snapshot_at, run.dir)
    load_positions_phase(conn, run.snapshot_at, run.dir, portfolios)
    load_transactions_phase(conn, run.snapshot_at, run.dir,
                            since=tx_since, until=tx_until)
    load_wealth_history_phase(conn, run.snapshot_at, run.dir)
    load_documents_phase(conn, run.snapshot_at, run.dir)
    # Historical holdings reconstructed from the Reporting PDFs.
    # snapshot_at-independent (keyed on each report's as-of date),
    # so it runs after the live phases and outside their per-dump
    # snapshot grain.
    load_historical_reports_phase(conn, run.dir)


def run_columns(run: loader.Run) -> dict:
    """The run's `dump_runs` row."""
    manifest = run.manifest
    docs_counts = manifest.get("documents") or {}
    return {
        "snapshot_at": run.snapshot_at,
        "silver_schema_version": run.version,
        "run_dir": str(run.dir),
        "dry_run": 1 if manifest.get("dry_run") else 0,
        "with_transaction_documents":
            1 if manifest.get("with_transaction_documents") else 0,
        "bronze_docs_total": int(docs_counts.get("total", 0)),
        # "fetched" column = every doc that hit the network: a plain
        # fetch plus both fetch-verify outcomes (verified/changed also
        # download, then dedup or keep). Only "linked" avoids the fetch.
        # A manifest without verified/changed counts plain fetches
        # only. The full per-outcome breakdown lives in `payload`.
        "bronze_docs_fetched": int(docs_counts.get("fetched", 0))
        + int(docs_counts.get("verified", 0))
        + int(docs_counts.get("changed", 0)),
        "bronze_docs_linked": int(docs_counts.get("linked", 0)),
        "bronze_docs_skipped": int(docs_counts.get("skipped", 0)),
        "bronze_docs_errors": int(docs_counts.get("errors", 0)),
        "payload": canonical_json(manifest),
    }


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        description="VIAC bronze -> silver loader.",
    )
    p.add_argument(
        "--silver-db", type=Path, default=DEFAULT_SILVER_DB,
        help="Silver SQLite path (default: %(default)s).",
    )
    p.add_argument(
        "--bronze-dir", type=Path, default=DEFAULT_BRONZE_DIR,
        help=(
            "Parent dir holding YYYYMMDDTHHMMSSZ bronze run dirs "
            "(default: %(default)s)."
        ),
    )
    return p


# A run dir without a run.json, or one whose walk never completed, is not
# pending (bronze.pending_run_dirs); a run.json that cannot be read ends
# the load.
SPEC = loader.LoaderSpec(
    name="viac", schema=MIGRATIONS_DIR, load_run=load_run, parser=_parser,
    run_columns=run_columns, after_runs=after_runs,
    manifest=loader.MANIFEST_REQUIRED)


def main(argv: list[str] | None = None) -> int:
    return loader.main(SPEC, argv)


if __name__ == "__main__":
    raise SystemExit(main())
