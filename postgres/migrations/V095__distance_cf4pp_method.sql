/* pgmigrate-encoding: utf-8 */
BEGIN;

INSERT INTO distance.methods (id, indicator, title, description)
VALUES (
  'CF4++',
  'redshift',
  'CF4++ peculiar velocity reconstruction',
  'Distance derived from redshift and the CF4++ HMC peculiar velocity field reconstruction (Courtois et al. 2025)'
)
ON CONFLICT (id) DO NOTHING;

COMMIT;
