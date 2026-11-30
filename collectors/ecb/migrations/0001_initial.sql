-- ecb silver schema v1.
--
-- The ECB's euro foreign exchange reference rates: one rate a business
-- day per currency against the euro (dataflow EXR). The schema runner
-- (collectorkit.silver) records the applied silver_schema_version in
-- schema_meta; current version = MAX(silver_schema_version). Each
-- NNNN_*.sql migration ends by inserting its own version.

CREATE TABLE schema_meta (
    silver_schema_version INTEGER NOT NULL PRIMARY KEY,
    applied_at            INTEGER NOT NULL                -- Unix seconds UTC
);

-- One row per loaded download (fetch) run, keyed by the bronze run-dir
-- timestamp, so an already-loaded bronze dir is skipped. (Rates are
-- upserted by date, so a fresh fetch overwrites a revised day and
-- appends new ones — see load.py.)
CREATE TABLE dump_runs (
    snapshot_at           INTEGER NOT NULL PRIMARY KEY,   -- bronze run ts, Unix s UTC
    silver_schema_version INTEGER NOT NULL,
    run_dir               TEXT    NOT NULL                -- absolute dump-dir path
);

-- One row per (observation date, currency): the fred collector's fx_rates
-- with one more column, so the engine reads both alike. (base, quote, mid)
-- means "1 quote = mid base": the ECB states each currency per euro, so
-- quote is always EUR. mid is the rate as the ECB states it. loaded_at is
-- the run that last wrote the row: the engine reloads the days of the
-- runs past its watermark, not the whole history.
CREATE TABLE fx_rates (
    snapshot_at          INTEGER NOT NULL,   -- observation date @ 00:00 UTC, Unix s
    base_currency_iso    TEXT    NOT NULL,
    quote_currency_iso   TEXT    NOT NULL,
    mid                  TEXT    NOT NULL,    -- decimal string; 1 quote = mid base
    payload              TEXT    NOT NULL,    -- {"series_id":..,"value":..}
    loaded_at            INTEGER NOT NULL,   -- dump_runs.snapshot_at of the run that wrote it
    PRIMARY KEY (snapshot_at, base_currency_iso, quote_currency_iso)
);

CREATE INDEX idx_fx_rates_date ON fx_rates (snapshot_at);
CREATE INDEX idx_fx_rates_loaded ON fx_rates (loaded_at);

INSERT INTO schema_meta (silver_schema_version, applied_at)
VALUES (1, CAST(strftime('%s', 'now') AS INTEGER));
