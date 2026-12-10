/* pgmigrate-encoding: utf-8 */

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'hyperleda_reader')
       AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'leda_reader') THEN
        ALTER ROLE hyperleda_reader RENAME TO leda_reader;
    ELSIF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'leda_reader') THEN
        CREATE ROLE leda_reader LOGIN PASSWORD 'password';
    END IF;
END
$$;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'hyperleda_writer')
       AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'leda_writer') THEN
        ALTER ROLE hyperleda_writer RENAME TO leda_writer;
    ELSIF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'leda_writer') THEN
        CREATE ROLE leda_writer LOGIN PASSWORD 'password';
    END IF;
END
$$;

GRANT db_reader TO leda_reader;
GRANT db_writer TO leda_writer;
