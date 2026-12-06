/* pgmigrate-encoding: utf-8 */
BEGIN;

ALTER TYPE distance.indicator_type ADD VALUE IF NOT EXISTS 'redshift';

COMMENT ON TYPE distance.indicator_type IS '{
"description": "Classification of distance indicators",
"values": {
  "direct": "Direct distance measurements without assumptions about object nature",
  "quasi-geometric": "Geometric distance measurements requiring additional physical model assumptions, such as atmosphere or radiative transfer models",
  "standard ruler": "Distance indicators based on physical size",
  "standard candle": "Distance indicators based on intrinsic luminosity",
  "standard siren": "Distance indicators based on gravitational-wave observations",
  "luminosity scaling": "Secondary distance indicators based on luminosity scaling relations",
  "size scaling": "Secondary distance indicators based on size scaling relations",
  "redshift": "Distance inferred from redshift and a velocity-field model"
  }
}';

CREATE TABLE layer2.distance (
  pgc integer NOT NULL REFERENCES common.pgc(id) ON DELETE RESTRICT ON UPDATE CASCADE,
  method text NOT NULL REFERENCES distance.methods(id) ON DELETE RESTRICT ON UPDATE CASCADE,
  d real NOT NULL CHECK (d > 0),
  e_d real NOT NULL CHECK (e_d > 0),
  PRIMARY KEY (pgc, method)
);

SELECT meta.setparams('layer2', 'distance', '{"description": "Compiled distances from redshift-independent indicators and the CF4++ peculiar-velocity reconstruction", "ucd": "meta.table"}'::json);
SELECT meta.setparams('layer2', 'distance', 'pgc', '{"description": "PGC identifier", "ucd": "meta.id;meta.main"}'::json);
SELECT meta.setparams('layer2', 'distance', 'method', '{"description": "Distance method", "ucd": "meta.code.class"}'::json);
SELECT meta.setparams('layer2', 'distance', 'd', '{"description": "Distance", "unit": "Mpc", "ucd": "pos.distance"}'::json);
SELECT meta.setparams('layer2', 'distance', 'e_d', '{"description": "Uncertainty of the distance", "unit": "Mpc", "ucd": "stat.error;pos.distance"}'::json);

CREATE INDEX IF NOT EXISTS layer2_distance_pgc_cover_idx ON layer2.distance (pgc) INCLUDE (method, d, e_d);

INSERT INTO layer2.last_update (dt, catalog) VALUES (to_timestamp(0), 'distance');

INSERT INTO common.pgc_changes (pgc)
SELECT id FROM common.pgc;

COMMIT;
