-- Minimal ecb silver schema for adapter tests (mirrors
-- collectors/ecb/migrations/0001_initial.sql without the migration
-- wrapper). The ECB's reference rates, each currency against the euro;
-- `mid` is a decimal STRING, dates are Unix seconds @ 00:00 UTC.

CREATE TABLE dump_runs (
    snapshot_at           INTEGER NOT NULL PRIMARY KEY,
    silver_schema_version INTEGER NOT NULL,
    run_dir               TEXT    NOT NULL
);

CREATE TABLE fx_rates (
    snapshot_at          INTEGER NOT NULL,
    base_currency_iso    TEXT    NOT NULL,
    quote_currency_iso   TEXT    NOT NULL,
    mid                  TEXT    NOT NULL,
    payload              TEXT    NOT NULL,
    loaded_at            INTEGER NOT NULL,
    PRIMARY KEY (snapshot_at, base_currency_iso, quote_currency_iso)
);
