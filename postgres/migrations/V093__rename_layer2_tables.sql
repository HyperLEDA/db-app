/* pgmigrate-encoding: utf-8 */
BEGIN;

ALTER TABLE layer2.velocity RENAME TO corrected_cz;

ALTER TABLE layer2.photometry_total RENAME TO photometry;
ALTER INDEX layer2.layer2_photometry_total_pgc_cover_idx RENAME TO layer2_photometry_pgc_cover_idx;
UPDATE layer2.last_update SET catalog = 'photometry' WHERE catalog = 'photometry_total';

COMMIT;
