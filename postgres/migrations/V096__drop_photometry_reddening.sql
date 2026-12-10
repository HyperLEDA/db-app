/* pgmigrate-encoding: utf-8 */
BEGIN;

DROP TABLE IF EXISTS photometry.reddening;
DROP TYPE IF EXISTS photometry.r_v_type;

COMMIT;
