/* pgmigrate-encoding: utf-8 */

CREATE INDEX CONCURRENTLY IF NOT EXISTS layer0_records_table_id_id_idx
ON layer0.records (table_id, id);
