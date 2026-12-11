/* pgmigrate-encoding: utf-8 */
BEGIN;

CREATE TABLE layer0.crossmatch_candidates (
    record_id text NOT NULL REFERENCES layer0.records(id) ON UPDATE CASCADE ON DELETE RESTRICT,
    pgc integer NULL
);

CREATE UNIQUE INDEX crossmatch_candidates_record_pgc_uidx
    ON layer0.crossmatch_candidates (record_id, pgc)
    WHERE pgc IS NOT NULL;

CREATE UNIQUE INDEX crossmatch_candidates_record_null_uidx
    ON layer0.crossmatch_candidates (record_id)
    WHERE pgc IS NULL;

CREATE INDEX crossmatch_candidates_pgc_idx
    ON layer0.crossmatch_candidates (pgc)
    WHERE pgc IS NOT NULL;

CREATE TABLE layer0.crossmatch_choices (
    record_id text NOT NULL REFERENCES layer0.records(id) ON UPDATE CASCADE ON DELETE RESTRICT,
    pgc integer NULL
);

CREATE UNIQUE INDEX crossmatch_choices_record_pgc_uidx
    ON layer0.crossmatch_choices (record_id, pgc)
    WHERE pgc IS NOT NULL;

CREATE UNIQUE INDEX crossmatch_choices_record_null_uidx
    ON layer0.crossmatch_choices (record_id)
    WHERE pgc IS NULL;

CREATE INDEX crossmatch_choices_pgc_idx
    ON layer0.crossmatch_choices (pgc)
    WHERE pgc IS NOT NULL;

COMMIT;
