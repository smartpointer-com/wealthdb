-- ============================================================
-- amex silver schema, migration 0002 — parser generations.
--
-- Which generation of `statement_parser` produced the statement era silver
-- is holding.
--
-- `rebuild_statements` parses every PDF, then deletes every
-- `source='statement'` row from `transactions` and `statement_balances` and
-- re-imports, all inside one BEGIN IMMEDIATE. A parser edit lands no bronze
-- run, so the stamp is what gives the rebuild a reason to run after one: a
-- generation that does not match opens the same gate a new run does.
--
-- Not a duplication guard, unlike the other collectors': a statement row's
-- id is `stmt:<account>:<period_end>:<index>`, which holds no free text, so
-- a re-keying parser edit here mints the same ids and replaces in place.
-- The stamp keeps rows from staying as an older parser read them.
--
-- Seeded EMPTY. The first load after this migration therefore rebuilds the
-- statement era once, which is what `rebuild_statements` does on any load
-- that ingests a run anyway.
-- ============================================================
CREATE TABLE parser_generations (
    scope      TEXT    NOT NULL PRIMARY KEY,  -- the pass, e.g. 'statement'
    generation TEXT    NOT NULL,              -- collectorkit.srcfp fingerprint
    stamped_at INTEGER NOT NULL               -- Unix seconds UTC
);

INSERT INTO schema_meta (silver_schema_version, applied_at)
    VALUES (2, CAST(strftime('%s','now') AS INTEGER));
