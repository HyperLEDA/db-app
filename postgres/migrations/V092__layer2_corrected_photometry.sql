/* pgmigrate-encoding: utf-8 */
BEGIN;

CREATE TABLE layer2.corrected_photometry (
  pgc integer NOT NULL REFERENCES common.pgc(id) ON DELETE RESTRICT ON UPDATE CASCADE,
  band text NOT NULL REFERENCES photometry.calib_bands(id) ON DELETE RESTRICT ON UPDATE CASCADE,
  mag real NOT NULL CHECK (mag > -5 AND mag < 40),
  e_mag real NOT NULL CHECK (e_mag > 0 AND e_mag < 20),
  PRIMARY KEY (pgc, band)
);

SELECT meta.setparams('layer2', 'corrected_photometry', '{"description": "Total magnitudes corrected for Galactic extinction and Bottinelli internal extinction. Internal extinction is computed in the B band and scaled to the filter with F99 A/E(B-V) ratios.", "ucd": "meta.table"}'::json);
SELECT meta.setparams('layer2', 'corrected_photometry', 'pgc', '{"description": "PGC identifier", "ucd": "meta.id;meta.main"}'::json);
SELECT meta.setparams('layer2', 'corrected_photometry', 'band', '{"description": "Calibrated passband ID", "ucd": "instr.filter"}'::json);
SELECT meta.setparams('layer2', 'corrected_photometry', 'mag', '{"description": "Total magnitude corrected for Galactic and internal extinction", "unit": "mag", "ucd": "phot.mag.reddFree"}'::json);
SELECT meta.setparams('layer2', 'corrected_photometry', 'e_mag', '{"description": "Uncertainty of the averaged total magnitude", "unit": "mag", "ucd": "stat.error;phot.mag"}'::json);

CREATE INDEX IF NOT EXISTS layer2_corrected_photometry_pgc_cover_idx ON layer2.corrected_photometry (pgc) INCLUDE (band, mag, e_mag);

INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'corrected_photometry');

COMMIT;
