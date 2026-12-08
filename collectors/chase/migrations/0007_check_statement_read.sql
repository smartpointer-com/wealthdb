-- ============================================================
-- chase silver schema, migration 0007 — the payload key that marks an
-- export-era check whose statement was read takes its American
-- spelling: `check_statement_read`.
--
--   * The loader writes the key as true once the check's statement has
--     been read (load.annotate_export_checks), and skips a row that
--     carries it. A row that carried the old key carries the new one, so
--     no statement is opened for it again.
-- ============================================================

UPDATE transactions
   SET payload = json_set(json_remove(payload, '$.cheque_statement_read'),
                          '$.check_statement_read', json('true'))
 WHERE json_valid(payload)
   AND json_type(payload, '$.cheque_statement_read') = 'true';

UPDATE transactions
   SET payload = json_remove(payload, '$.cheque_statement_read')
 WHERE json_valid(payload)
   AND json_type(payload, '$.cheque_statement_read') IS NOT NULL;

INSERT INTO schema_meta (silver_schema_version, applied_at)
    VALUES (7, CAST(strftime('%s','now') AS INTEGER));
