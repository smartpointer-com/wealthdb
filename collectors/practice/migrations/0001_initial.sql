-- practice silver schema v1.
--
-- The practice bank's statements: two invented accounts, their cash at
-- each day's close, the funds the investment account holds, and every
-- transaction. The schema runner (collectorkit.silver) records the
-- applied silver_schema_version in schema_meta; current version =
-- MAX(silver_schema_version). Each NNNN_*.sql migration ends by
-- inserting its own version.
--
-- Amounts, units and prices are decimal strings as the bank writes
-- them, in the account's currency. An amount is signed from the
-- account's side: money in is positive. A day is its 00:00 UTC, in Unix
-- seconds. A payload is the statement's row as the bank wrote it.

CREATE TABLE schema_meta (
    silver_schema_version INTEGER NOT NULL PRIMARY KEY,
    applied_at            INTEGER NOT NULL                -- Unix seconds UTC
);

-- One row per loaded download run, keyed by the bronze run-dir
-- timestamp, so an already-loaded bronze dir is skipped. Every content
-- row is upserted on its key: a later run overwrites the days it shows
-- again, with the same figures, and adds the days after.
CREATE TABLE dump_runs (
    snapshot_at           INTEGER NOT NULL PRIMARY KEY,   -- bronze run ts, Unix s UTC
    silver_schema_version INTEGER NOT NULL,
    run_dir               TEXT    NOT NULL                -- absolute dump-dir path
);

CREATE TABLE accounts (
    account_id TEXT NOT NULL PRIMARY KEY,
    name       TEXT NOT NULL,
    type       TEXT NOT NULL,     -- the bank's word: Checking, Investment
    currency   TEXT NOT NULL,     -- ISO 4217
    payload    TEXT NOT NULL
);

-- The funds the positions and the transactions name.
CREATE TABLE securities (
    security_id TEXT NOT NULL PRIMARY KEY,   -- the bank's symbol
    name        TEXT NOT NULL,
    type        TEXT NOT NULL,    -- the bank's word, such as "Equity fund"
    payload     TEXT NOT NULL
);

-- An account's cash at a day's close.
CREATE TABLE balances (
    snapshot_at INTEGER NOT NULL,            -- the day
    account_id  TEXT    NOT NULL,
    balance     TEXT    NOT NULL,
    payload     TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_id)
);

-- One fund in an account at a day's close. cost_basis is what the units
-- held cost: their average cost, as the bank states it.
CREATE TABLE positions (
    snapshot_at  INTEGER NOT NULL,           -- the day
    account_id   TEXT    NOT NULL,
    security_id  TEXT    NOT NULL,
    quantity     TEXT    NOT NULL,
    price        TEXT    NOT NULL,
    market_value TEXT    NOT NULL,
    cost_basis   TEXT    NOT NULL,
    payload      TEXT    NOT NULL,
    PRIMARY KEY (snapshot_at, account_id, security_id)
);

-- One row of an account's history. sequence orders an account's rows of
-- one day. type is the bank's word: Deposit, Payment, Transfer, Interest,
-- Buy, Dividend. payee and category are set on the checking account's
-- rows; security_id on a purchase and a dividend; quantity and price on
-- a purchase.
CREATE TABLE transactions (
    transaction_id TEXT    NOT NULL PRIMARY KEY,
    account_id     TEXT    NOT NULL,
    booked_at      INTEGER NOT NULL,         -- the day
    sequence       INTEGER NOT NULL,
    type           TEXT    NOT NULL,
    description    TEXT    NOT NULL,
    payee          TEXT,
    category       TEXT,
    amount         TEXT    NOT NULL,
    security_id    TEXT,
    quantity       TEXT,
    price          TEXT,
    payload        TEXT    NOT NULL
);

CREATE INDEX idx_balances_account ON balances (account_id, snapshot_at);
CREATE INDEX idx_positions_account ON positions (account_id, snapshot_at);
CREATE INDEX idx_transactions_booked ON transactions (booked_at);

INSERT INTO schema_meta (silver_schema_version, applied_at)
VALUES (1, CAST(strftime('%s', 'now') AS INTEGER));
