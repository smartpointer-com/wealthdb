-- erstebank_at silver schema v2.
--
-- A row's free-text lines (additionalTexts.lineItems, joined) are its
-- purpose, so the column that holds them is named so, and `reference`
-- holds George's own `reference` field of the row. The rows loaded
-- before get theirs from their stored payload.

ALTER TABLE transactions RENAME COLUMN reference TO purpose;
ALTER TABLE transactions ADD COLUMN reference TEXT;   -- George's reference field
UPDATE transactions
   SET reference = json_extract(payload, '$.reference')
 WHERE json_type(payload, '$.reference') = 'text';

INSERT INTO schema_meta (silver_schema_version, applied_at)
    VALUES (2, CAST(strftime('%s','now') AS INTEGER));
