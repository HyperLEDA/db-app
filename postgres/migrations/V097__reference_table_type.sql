/* pgmigrate-encoding: utf-8 */
BEGIN;

SELECT meta.setparams('common', 'bib', '{"description": "Bibliography catalog", "type": "reference"}'::json);
SELECT meta.setparams('common', 'lines', '{"description": "Dictionary of spectral line identifiers", "type": "reference"}'::json);

SELECT meta.setparams('distance', 'methods', '{"description": "Distance determination methods", "ucd": "meta.table", "type": "reference"}'::json);
SELECT meta.setparams('distance', 'calibrations', '{"description": "Calibrations of the distance method", "ucd": "meta.table", "type": "reference"}'::json);

SELECT meta.setparams('photometry', 'systems', '{"description": "Photometric systems", "type": "reference"}'::json);
SELECT meta.setparams('photometry', 'bands', '{"description": "List of filters", "type": "reference"}'::json);
SELECT meta.setparams('photometry', 'calib_bands', '{"description": "List of calibrated bands", "type": "reference"}'::json);

SELECT meta.setparams('nature', 'object_type', '{"description": "Object nature types", "type": "reference"}'::json);

SELECT meta.setparams('morphology', 'attributes', '{"description": "Dictionary of attributes", "ucd": "meta.table", "type": "reference"}'::json);
SELECT meta.setparams('morphology', 'hubble_sequence', '{"description": "Extended Hubble-de Vaucouleurs morphological sequence", "ucd": "meta.table", "type": "reference"}'::json);

COMMIT;
