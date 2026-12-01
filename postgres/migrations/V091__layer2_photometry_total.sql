/* pgmigrate-encoding: utf-8 */
BEGIN;

DROP VIEW layer2.photometry_total;

CREATE TABLE layer2.photometry_total (
  pgc integer NOT NULL REFERENCES common.pgc(id) ON DELETE RESTRICT ON UPDATE CASCADE,
  band text NOT NULL REFERENCES photometry.calib_bands(id) ON DELETE RESTRICT ON UPDATE CASCADE,
  mag real NOT NULL CHECK (mag > -5 AND mag < 40),
  e_mag real NOT NULL CHECK (e_mag > 0 AND e_mag < 20),
  PRIMARY KEY (pgc, band)
);

SELECT meta.setparams('layer2', 'photometry_total', '{"description": "Inverse-variance average of total magnitudes per band, excluding compilations when a primary measurement exists", "ucd": "meta.table"}'::json);
SELECT meta.setparams('layer2', 'photometry_total', 'pgc', '{"description": "PGC identifier", "ucd": "meta.id;meta.main"}'::json);
SELECT meta.setparams('layer2', 'photometry_total', 'band', '{"description": "Calibrated passband ID", "ucd": "instr.filter"}'::json);
SELECT meta.setparams('layer2', 'photometry_total', 'mag', '{"description": "Averaged total magnitude", "unit": "mag", "ucd": "phot.mag"}'::json);
SELECT meta.setparams('layer2', 'photometry_total', 'e_mag', '{"description": "Uncertainty of the averaged total magnitude", "unit": "mag", "ucd": "stat.error;phot.mag"}'::json);

CREATE INDEX IF NOT EXISTS layer2_photometry_total_pgc_cover_idx ON layer2.photometry_total (pgc) INCLUDE (band, mag, e_mag);

INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'photometry_total');

COMMIT;
