-- ============================================================
-- gold schema, migration 0229 — two stored values take their American
-- spelling.
--
--   * transactions.action: a corporate action that pairs the day's legs
--     reads 'reorganization'.
--   * The bond sector of mortgage- and asset-backed paper reads
--     'securitized', in every table that holds a canonical sector or a
--     yield market's segment. A source's own label (security_facts,
--     fund_line_labels.raw, exposure_labels.label) stays as stated.
--
-- Each UPDATE matches the old value alone, so the file runs again
-- without a change.
-- ============================================================

UPDATE transactions SET action = 'reorganization' WHERE action = 'reorganisation';

UPDATE fund_lines SET sector = 'securitized' WHERE sector = 'securitised';
UPDATE exposure_declaration_leaves SET sector = 'securitized' WHERE sector = 'securitised';
UPDATE exposure_sic SET sector = 'securitized' WHERE sector = 'securitised';
UPDATE securities SET sector = 'securitized' WHERE sector = 'securitised';
UPDATE report_exposure SET sector = 'securitized' WHERE sector = 'securitised';
UPDATE report_exposure_security_slices SET sector = 'securitized' WHERE sector = 'securitised';
UPDATE exposure_labels SET value = 'securitized' WHERE value = 'securitised';
UPDATE fund_line_labels SET value = 'securitized' WHERE value = 'securitised';
UPDATE yield_conventions SET market = replace(market, ':securitised', ':securitized')
 WHERE ends_with(market, ':securitised');
UPDATE yield_settlement_cycles SET market = replace(market, ':securitised', ':securitized')
 WHERE ends_with(market, ':securitised');

INSERT INTO schema_meta (gold_schema_version, applied_at)
    VALUES (229, CAST(epoch(now()) AS BIGINT));
