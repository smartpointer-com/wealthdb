-- ============================================================
-- trumpaccount silver schema, migration 0002 — the monthly statements.
--
-- The statements screen lists every monthly statement, and each run
-- downloads them (../DESIGN.md §E). Their listing rows go to
-- `document_listing` beside the trade confirmations (edoc_category
-- 'statement'), and their PDFs to `documents` (doc_kind 'statement').
--
-- The statement parser (../statement_parser.py) reads each PDF into the
-- tables below. They are derived from the document: every row carries
-- its PDF's sha256, and `document_derivations` records which parser
-- generation read which document (collectorkit.derivations), so a parser
-- change reads every statement again. A statement whose own arithmetic
-- does not hold leaves no row.
--
-- Figures are the decimal strings the statement prints, read into plain
-- notation: a figure printed negative carries a minus sign. Dates are ISO
-- TEXT, as the statement states calendar days.
-- ============================================================

CREATE TABLE document_derivations (
    content_sha256 TEXT    NOT NULL,
    scope          TEXT    NOT NULL,
    generation     TEXT    NOT NULL,
    derived_at     INTEGER NOT NULL,
    row_count      INTEGER NOT NULL,
    PRIMARY KEY (content_sha256, scope)
);

-- One row per account and statement period. A second document of the
-- same period (a re-rendered PDF) is kept out with a warning when its
-- figures differ.
CREATE TABLE statements (
    account_external_id    TEXT    NOT NULL,
    period_end             TEXT    NOT NULL,
    period_start           TEXT    NOT NULL,
    total_securities       TEXT    NOT NULL,              -- the holdings' total
    cash_balance           TEXT    NOT NULL,              -- Brokerage Cash Balance
    total_priced_portfolio TEXT    NOT NULL,              -- securities + cash
    source_sha256          TEXT    NOT NULL,              -- documents.sha256
    PRIMARY KEY (account_external_id, period_end)
);

-- The summary blocks of a statement, one row per printed label:
-- `account` (first = opening, second = closing balance), `income` and
-- `contributions` (first = this period, second = the year to date). A
-- figure printed "N/A" is NULL.
CREATE TABLE statement_summary (
    source_sha256 TEXT    NOT NULL,
    section       TEXT    NOT NULL,                       -- 'account' | 'income' | 'contributions'
    label         TEXT    NOT NULL,                       -- as printed
    first         TEXT,
    second        TEXT,
    PRIMARY KEY (source_sha256, section, label)
);

-- The securities a statement holds at its period's end.
CREATE TABLE statement_holdings (
    source_sha256 TEXT    NOT NULL,
    line_no       INTEGER NOT NULL,                       -- 1-based, in print order
    description   TEXT,
    symbol        TEXT,                                   -- Sym/Cusip
    acct_type     TEXT,
    quantity      TEXT,
    price         TEXT,
    market_value  TEXT,
    portfolio_pct TEXT,
    PRIMARY KEY (source_sha256, line_no)
);

-- The statement's tables of money moved: `activity` (funds paid and
-- received in the period), `pending_trades` (executed, not settled) and
-- `pending_cash` (cash pending settlement, a declared dividend among
-- them). The statement says the pending rows may not be reflected in its
-- other figures.
CREATE TABLE statement_activity (
    source_sha256    TEXT    NOT NULL,
    section          TEXT    NOT NULL,                    -- 'activity' | 'pending_trades' | 'pending_cash'
    line_no          INTEGER NOT NULL,                    -- 1-based within the section
    description      TEXT,
    symbol           TEXT,
    acct_type        TEXT,
    transaction_code TEXT,                                -- 'OCON', …
    date             TEXT,                                -- Date, Trade Date or Record Date
    settle_date      TEXT,
    quantity         TEXT,
    price            TEXT,
    debit            TEXT,
    credit           TEXT,
    PRIMARY KEY (source_sha256, section, line_no)
);

INSERT INTO schema_meta (silver_schema_version, applied_at)
    VALUES (2, CAST(strftime('%s','now') AS INTEGER));
