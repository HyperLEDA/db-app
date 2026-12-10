/* pgmigrate-encoding: utf-8 */
BEGIN;

TRUNCATE layer2.distance;

ALTER TABLE layer2.distance DROP CONSTRAINT distance_pkey;
ALTER TABLE layer2.distance ADD PRIMARY KEY (pgc);

DROP INDEX IF EXISTS layer2.layer2_distance_pgc_cover_idx;

COMMIT;
