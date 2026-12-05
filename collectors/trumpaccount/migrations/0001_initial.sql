-- ============================================================
-- trumpaccount silver schema, migration 0001 — initial schema.
--
-- 530A account silver for trumpaccount.com, the app Robinhood runs over
-- its own API hosts: the accounts each run read, their positions and the
-- account's value as each run read it, the value series, the orders and
-- their executions, the dividends, the transfers with their contribution
-- detail, the instruments, the trade-confirmation listing and PDFs, and
-- the gift feeds as served. ../DESIGN.md §C–§F describe the answers these
-- columns are parsed from.
--
-- Migration discipline: every schema change lands as a new numbered file
-- here. The loader applies any migration newer than MAX(silver_schema_version)
-- in schema_meta, in order. Silver always conforms to the latest schema.
--
-- Storage conventions:
--   * Unix-seconds-UTC integers for every instant. A calendar date the
--     API states as a date (a trade date, a record date) stays ISO TEXT.
--   * Money, quantities and prices as the decimal strings the API serves,
--     in TEXT columns, so no figure passes through a float. Every amount
--     is in US dollars, the one currency the app serves.
--   * Stable filter columns promoted; the answer itself in `payload`.
--   * Snapshot tables monotemporal on snapshot_at (the PK starts with it).
--   * Event tables keyed by the API's own id. A reading of a row replaces
--     the one silver holds only when its run is as new or newer, whatever
--     order the runs load in, and `snapshot_at` names that run.
--
-- ------------------------------------------------------------
-- SIGN CONVENTION
--
-- A transfer's `amount` and `net_amount` are signed by `flow`: money into
-- the account is POSITIVE, money out of it NEGATIVE, whatever sign the API
-- serves. The API states the direction apart (DESIGN.md §D). A transfer
-- whose direction cannot be told keeps the figures as served, and its
-- `flow` is NULL. A fee (`service_fee`, an order's `fees`) is the positive
-- figure the API states.
--
-- An order's figures are as served: `side` says whether it bought or
-- sold. A dividend's `amount` is the positive figure paid.
--
-- ------------------------------------------------------------
-- Identifier conventions:
--   account_external_id
--     The account number, as the account list states it.
--   instrument_external_id
--     Robinhood's instrument uuid.
--   order_external_id, execution_external_id, dividend_external_id,
--   transfer_external_id, edoc_id
--     The API's own ids (uuids).
--   sha256 (documents)
--     Content hash of the PDF.
-- ============================================================

PRAGMA foreign_keys = ON;

-- One row per applied migration. current schema version =
-- MAX(silver_schema_version).
CREATE TABLE schema_meta (
    silver_schema_version INTEGER NOT NULL PRIMARY KEY,
    applied_at            INTEGER NOT NULL                -- Unix seconds UTC
);

-- One row per bronze run loaded. snapshot_at is parsed from the run dir's
-- name (YYYYMMDDTHHMMSSZ → Unix seconds UTC).
CREATE TABLE dump_runs (
    snapshot_at           INTEGER NOT NULL PRIMARY KEY,
    silver_schema_version INTEGER NOT NULL,
    run_dir               TEXT    NOT NULL,               -- as given at load time
    payload               TEXT                            -- run.json as written
);

-- The 530A accounts, one row per account per run. The run's list is the
-- whole roster (download.py), so an account a run read and this table
-- lacks was not there.
CREATE TABLE accounts (
    snapshot_at            INTEGER NOT NULL,
    account_external_id    TEXT    NOT NULL,
    brokerage_account_type TEXT,                          -- 'plan_530a_trump'
    account_type           TEXT,                          -- `type`: 'cash'
    state                  TEXT,                          -- 'active', …
    management_type        TEXT,
    nickname               TEXT,                          -- may hold the child's name
    opened_at              INTEGER,                       -- `created_at`
    deactivated            INTEGER,                       -- 0 | 1
    portfolio_cash         TEXT,
    cash                   TEXT,
    buying_power           TEXT,
    positions_read         INTEGER NOT NULL,              -- 1 when the run read its positions
    payload                TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_external_id)
);

-- The positions a run read, one per instrument an order names (DESIGN.md
-- §F). A run that could not read the orders read no position, and its
-- account row says so (`positions_read` 0).
CREATE TABLE positions (
    snapshot_at            INTEGER NOT NULL,
    account_external_id    TEXT    NOT NULL,
    instrument_external_id TEXT    NOT NULL,
    symbol                 TEXT,
    quantity               TEXT,
    average_buy_price      TEXT,
    clearing_cost_basis    TEXT,
    clearing_average_cost  TEXT,
    clearing_running_quantity TEXT,                       -- the quantity the cost basis is for
    opened_at              INTEGER,                       -- `created_at`
    updated_at             INTEGER,
    payload                TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_external_id, instrument_external_id)
);

-- The account's whole value as a run read it: the value series' headline
-- (`default_display`), at the series' last point, the instant of the read.
-- Beside it, the series' latest point before the run opened: the series
-- leaves out the extended hours, so that point is a regular-session value
-- (DESIGN.md §F). The positions carry no value of their own; the gold
-- adapter reads it from here.
CREATE TABLE account_values (
    snapshot_at              INTEGER NOT NULL,
    account_external_id      TEXT    NOT NULL,
    valued_at                INTEGER NOT NULL,            -- the series' last point
    value                    TEXT    NOT NULL,            -- price_chart_data.dollar_value
    value_for_return         TEXT,
    value_for_rate_of_return TEXT,
    currency                 TEXT,
    display_span             TEXT,                        -- 'all'
    last_bar_at              INTEGER,                     -- NULL when no point precedes the run
    last_bar_value           TEXT,
    PRIMARY KEY (snapshot_at, account_external_id)
);

-- Every point of the value series, once, the read instant each run
-- appends included. A newer run's reading of a point replaces an older
-- one. The spacing follows the span and the account's age (DESIGN.md §F).
CREATE TABLE value_points (
    account_external_id      TEXT    NOT NULL,
    at                       INTEGER NOT NULL,            -- the point's timestamp
    value                    TEXT    NOT NULL,
    value_for_return         TEXT,
    value_for_rate_of_return TEXT,
    currency                 TEXT,
    snapshot_at              INTEGER NOT NULL,            -- the run that read it last
    PRIMARY KEY (account_external_id, at)
);

-- Every order, with its figures as served.
CREATE TABLE orders (
    order_external_id      TEXT    NOT NULL PRIMARY KEY,
    account_external_id    TEXT    NOT NULL,
    instrument_external_id TEXT,
    side                   TEXT,                          -- 'buy' | 'sell'
    order_type             TEXT,                          -- `type`: 'market', …
    trigger                TEXT,
    time_in_force          TEXT,
    state                  TEXT,                          -- 'filled', …
    placed_agent           TEXT,                          -- who placed it
    quantity               TEXT,
    cumulative_quantity    TEXT,                          -- the quantity filled
    average_price          TEXT,
    requested_amount       TEXT,                          -- dollar_based_amount
    executed_notional      TEXT,                          -- the dollars filled
    total_notional         TEXT,
    fees                   TEXT,
    currency               TEXT,
    created_at             INTEGER,
    last_transaction_at    INTEGER,
    updated_at             INTEGER,
    snapshot_at            INTEGER NOT NULL,
    payload                TEXT    NOT NULL
);
CREATE INDEX ix_orders_account ON orders(account_external_id, last_transaction_at);

-- Every fill of an order.
CREATE TABLE executions (
    execution_external_id TEXT    NOT NULL PRIMARY KEY,
    order_external_id     TEXT    NOT NULL,
    account_external_id   TEXT    NOT NULL,
    quantity              TEXT,
    price                 TEXT,
    notional              TEXT,                           -- rounded_notional
    fees                  TEXT,
    executed_at           INTEGER,                        -- `timestamp`
    trade_date            TEXT,                           -- trade_execution_date
    settlement_date       TEXT,
    snapshot_at           INTEGER NOT NULL,
    payload               TEXT    NOT NULL
);
CREATE INDEX ix_executions_order ON executions(order_external_id);

-- Every dividend. This app's dividend row is not mapped: the promoted
-- columns are the fields of Robinhood's dividend answer, and `payload`
-- keeps whatever this app serves (DESIGN.md §D).
CREATE TABLE dividends (
    dividend_external_id   TEXT    NOT NULL PRIMARY KEY,
    account_external_id    TEXT    NOT NULL,
    instrument_external_id TEXT,
    state                  TEXT,                          -- 'paid', 'reinvested', …
    amount                 TEXT,
    rate                   TEXT,
    position               TEXT,                          -- the shares it was paid on
    withholding            TEXT,
    record_date            TEXT,
    payable_date           TEXT,
    paid_at                INTEGER,
    snapshot_at            INTEGER NOT NULL,
    payload                TEXT    NOT NULL
);

-- The 530A accounts' transfers, each with its contribution detail. A
-- transfer between two of the login's accounts has a row for each, signed
-- from that account's side.
CREATE TABLE transfers (
    transfer_external_id   TEXT    NOT NULL,
    account_external_id    TEXT    NOT NULL,
    transfer_type          TEXT,                          -- 'originated_ach', …
    direction              TEXT,                          -- 'pull' | 'push'
    flow                   TEXT,                          -- 'in' | 'out' | NULL
    state                  TEXT,                          -- 'completed', …
    amount                 TEXT,                          -- signed by flow
    net_amount             TEXT,                          -- signed by flow
    service_fee            TEXT,
    currency               TEXT,
    created_at             INTEGER,
    completed_at           INTEGER,
    updated_at             INTEGER,
    expected_landing_date  TEXT,
    description            TEXT,                          -- may hold the child's name
    contribution_direction TEXT,                          -- 'CONTRIBUTION', …
    tax_year               INTEGER,                       -- the year it counts towards
    contribution_state     TEXT,
    snapshot_at            INTEGER NOT NULL,
    payload                TEXT    NOT NULL,              -- the transfer as served
    contribution           TEXT,                          -- its detail as served, or NULL
    PRIMARY KEY (transfer_external_id, account_external_id)
);
CREATE INDEX ix_transfers_account ON transfers(account_external_id, completed_at);

-- The instruments the orders name. first_seen_at and last_seen_at span
-- the runs that read each one.
CREATE TABLE instruments (
    instrument_external_id TEXT    NOT NULL PRIMARY KEY,
    symbol                 TEXT,
    name                   TEXT,
    simple_name            TEXT,
    instrument_type        TEXT,                          -- `type`: 'etp', 'stock', …
    country                TEXT,
    state                  TEXT,
    list_date              TEXT,
    first_seen_at          INTEGER NOT NULL,
    last_seen_at           INTEGER NOT NULL,
    payload                TEXT    NOT NULL
);

-- The trade confirmations each run listed, one per document (DESIGN.md
-- §E), whether or not the run downloaded its PDF.
CREATE TABLE document_listing (
    edoc_id             TEXT    NOT NULL PRIMARY KEY,
    account_external_id TEXT    NOT NULL,
    edoc_type           TEXT,
    edoc_category       TEXT,                             -- 'trade_confirm'
    file_type           TEXT,
    doc_date            TEXT,
    updated_at          INTEGER,
    snapshot_at         INTEGER NOT NULL,
    payload             TEXT    NOT NULL
);

-- The PDFs, content-deduped (collectorkit.silver.record_document).
CREATE TABLE documents (
    sha256              TEXT    NOT NULL PRIMARY KEY,
    snapshot_at         INTEGER NOT NULL,
    account_external_id TEXT    NOT NULL,
    doc_date            INTEGER,                          -- Unix seconds UTC at midnight
    doc_kind            TEXT    NOT NULL,                 -- 'trade_confirm'
    file_format         TEXT    NOT NULL,                 -- 'pdf'
    filename            TEXT    NOT NULL,
    size_bytes          INTEGER NOT NULL,
    payload             TEXT    NOT NULL
);
CREATE INDEX ix_documents_account_date ON documents(account_external_id, doc_date);

-- The gift feeds as served, one row per feed per run: `history` per
-- account, `gifting` for the login. The gift row is not mapped, so no
-- shape is assumed, an object or a list alike (DESIGN.md §D).
CREATE TABLE gift_feeds (
    snapshot_at         INTEGER NOT NULL,
    feed                TEXT    NOT NULL,                 -- 'history' | 'gifting'
    account_external_id TEXT    NOT NULL,                 -- '' for the login's feed
    payload             TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, feed, account_external_id)
);

INSERT INTO schema_meta (silver_schema_version, applied_at)
    VALUES (1, CAST(strftime('%s','now') AS INTEGER));
