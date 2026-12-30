/* pgmigrate-encoding: utf-8 */

SET maintenance_work_mem = '2GB';
SET work_mem = '512MB';
SET synchronous_commit = off;
SET jit = off;

CREATE SEQUENCE IF NOT EXISTS layer0.record_id_seq
    AS bigint
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1000;

GRANT USAGE, SELECT ON SEQUENCE layer0.record_id_seq TO db_writer;
GRANT SELECT ON SEQUENCE layer0.record_id_seq TO db_reader;
GRANT SELECT ON SEQUENCE layer0.record_id_seq TO db_private_reader;

CREATE OR REPLACE FUNCTION layer0.__v101_table_grants(
    p_relacl aclitem[],
    p_relowner oid,
    p_schema text,
    p_relname text
) RETURNS text[]
LANGUAGE plpgsql
AS $fn$
DECLARE
    v_grants text[] := ARRAY[]::text[];
    v_acl record;
    v_grantee_sql text;
BEGIN
    IF p_relacl IS NULL THEN
        RETURN v_grants;
    END IF;

    FOR v_acl IN
        SELECT (aclexplode(p_relacl)).*
    LOOP
        IF v_acl.grantee = p_relowner THEN
            CONTINUE;
        END IF;

        IF v_acl.grantee = 0 THEN
            v_grantee_sql := 'PUBLIC';
        ELSE
            SELECT format('%I', r.rolname)
            INTO v_grantee_sql
            FROM pg_roles r
            WHERE r.oid = v_acl.grantee;

            IF v_grantee_sql IS NULL THEN
                CONTINUE;
            END IF;
        END IF;

        v_grants := array_append(
            v_grants,
            format(
                'GRANT %s ON TABLE %I.%I TO %s%s',
                v_acl.privilege_type,
                p_schema,
                p_relname,
                v_grantee_sql,
                CASE WHEN v_acl.is_grantable THEN ' WITH GRANT OPTION' ELSE '' END
            )
        );
    END LOOP;

    RETURN v_grants;
END;
$fn$;

CREATE OR REPLACE FUNCTION layer0.__v101_prepare_views_and_map()
RETURNS void
LANGUAGE plpgsql
AS $fn$
DECLARE
    v_started timestamptz := clock_timestamp();
    v_records_is_text boolean;
    v_rec record;
    v_view_count bigint := 0;
    v_fk_count bigint := 0;
    v_map_count bigint := 0;
    v_orphan_count bigint := 0;
    v_extra bigint;
    v_max_id bigint;
BEGIN
    CREATE TABLE IF NOT EXISTS layer0.__v101_saved_views (
        depth integer NOT NULL,
        view_schema text NOT NULL,
        view_name text NOT NULL,
        view_def text NOT NULL,
        view_owner text NOT NULL,
        view_comment text,
        col_comments jsonb NOT NULL DEFAULT '{}'::jsonb,
        view_grants text[] NOT NULL DEFAULT ARRAY[]::text[],
        PRIMARY KEY (view_schema, view_name)
    );

    WITH RECURSIVE target_rels AS (
        SELECT c.oid
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE (n.nspname = 'layer0' AND c.relname IN ('records', 'crossmatch', 'crossmatch_candidates', 'crossmatch_choices'))
           OR c.oid IN (
               SELECT con.conrelid
               FROM pg_constraint con
               WHERE con.confrelid = 'layer0.records'::regclass
           )
    ),
    dep_views AS (
        SELECT DISTINCT vc.oid AS view_oid, 1 AS lvl
        FROM pg_depend d
        JOIN pg_rewrite rw ON rw.oid = d.objid
        JOIN pg_class vc ON vc.oid = rw.ev_class
        JOIN pg_namespace vn ON vn.oid = vc.relnamespace
        WHERE d.refobjid IN (SELECT oid FROM target_rels)
          AND vc.relkind = 'v'
          AND vn.nspname NOT IN ('pg_catalog', 'information_schema', 'meta')
          AND NOT (
              vn.nspname = 'public'
              AND vc.relname IN ('geography_columns', 'geometry_columns', 'raster_columns', 'raster_overviews')
          )
        UNION ALL
        SELECT vc.oid AS view_oid, dv.lvl + 1 AS lvl
        FROM dep_views dv
        JOIN pg_depend d ON d.refobjid = dv.view_oid
        JOIN pg_rewrite rw ON rw.oid = d.objid
        JOIN pg_class vc ON vc.oid = rw.ev_class
        JOIN pg_namespace vn ON vn.oid = vc.relnamespace
        WHERE vc.oid <> dv.view_oid
          AND dv.lvl < 16
          AND vc.relkind = 'v'
          AND vn.nspname NOT IN ('pg_catalog', 'information_schema', 'meta')
    ),
    ranked_views AS (
        SELECT view_oid, MAX(lvl) AS depth
        FROM dep_views
        GROUP BY view_oid
    )
    INSERT INTO layer0.__v101_saved_views (
        depth,
        view_schema,
        view_name,
        view_def,
        view_owner,
        view_comment,
        col_comments,
        view_grants
    )
    SELECT
        rv.depth,
        vn.nspname,
        vc.relname,
        pg_get_viewdef(vc.oid, true),
        pg_get_userbyid(vc.relowner),
        obj_description(vc.oid, 'pg_class'),
        COALESCE(
            (
                SELECT jsonb_object_agg(a.attname, col_description(vc.oid, a.attnum))
                FROM pg_attribute a
                WHERE a.attrelid = vc.oid
                  AND a.attnum > 0
                  AND NOT a.attisdropped
                  AND col_description(vc.oid, a.attnum) IS NOT NULL
            ),
            '{}'::jsonb
        ),
        layer0.__v101_table_grants(vc.relacl, vc.relowner, vn.nspname, vc.relname)
    FROM ranked_views rv
    JOIN pg_class vc ON vc.oid = rv.view_oid
    JOIN pg_namespace vn ON vn.oid = vc.relnamespace
    ON CONFLICT (view_schema, view_name) DO NOTHING;

    FOR v_rec IN
        SELECT view_schema, view_name
        FROM layer0.__v101_saved_views
        ORDER BY depth DESC, view_schema ASC, view_name ASC
    LOOP
        IF to_regclass(format('%I.%I', v_rec.view_schema, v_rec.view_name)) IS NOT NULL THEN
            EXECUTE format('DROP VIEW %I.%I', v_rec.view_schema, v_rec.view_name);
            v_view_count := v_view_count + 1;
        END IF;
    END LOOP;

    RAISE NOTICE 'V101 prepare: snapshotted and dropped % dependent view(s)', v_view_count;

    CREATE TABLE IF NOT EXISTS layer0.__v101_saved_record_fks (
        table_schema text NOT NULL,
        table_name text NOT NULL,
        conname text NOT NULL,
        condef text NOT NULL,
        PRIMARY KEY (table_schema, table_name, conname)
    );

    INSERT INTO layer0.__v101_saved_record_fks (table_schema, table_name, conname, condef)
    SELECT
        n.nspname,
        c.relname,
        con.conname,
        pg_get_constraintdef(con.oid)
    FROM pg_constraint con
    JOIN pg_class c ON c.oid = con.conrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE con.confrelid = 'layer0.records'::regclass
      AND con.contype = 'f'
    ON CONFLICT (table_schema, table_name, conname) DO NOTHING;

    FOR v_rec IN
        SELECT n.nspname AS table_schema, c.relname AS table_name, con.conname
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE con.confrelid = 'layer0.records'::regclass
          AND con.contype = 'f'
        ORDER BY 1, 2, 3
    LOOP
        EXECUTE format(
            'ALTER TABLE %I.%I DROP CONSTRAINT %I',
            v_rec.table_schema,
            v_rec.table_name,
            v_rec.conname
        );
        v_fk_count := v_fk_count + 1;
    END LOOP;

    RAISE NOTICE 'V101 prepare: dropped % foreign key(s) referencing layer0.records', v_fk_count;

    SELECT format_type(a.atttypid, a.atttypmod) = 'text'
    INTO v_records_is_text
    FROM pg_attribute a
    WHERE a.attrelid = 'layer0.records'::regclass
      AND a.attname = 'id'
      AND NOT a.attisdropped;

    IF v_records_is_text THEN
        DROP TABLE IF EXISTS layer0.__v101_id_map;
        CREATE UNLOGGED TABLE layer0.__v101_id_map (
            old_id text NOT NULL,
            new_id bigint NOT NULL
        );

        INSERT INTO layer0.__v101_id_map (old_id, new_id)
        SELECT
            r.id,
            row_number() OVER (ORDER BY r.table_id ASC, r.id ASC)::bigint
        FROM layer0.records r;

        GET DIAGNOSTICS v_map_count = ROW_COUNT;

        ALTER TABLE layer0.__v101_id_map ADD PRIMARY KEY (old_id);

        SELECT COALESCE(MAX(new_id), 0) INTO v_max_id FROM layer0.__v101_id_map;
        IF v_max_id > 0 THEN
            PERFORM setval('layer0.record_id_seq', v_max_id, true);
        ELSE
            ALTER SEQUENCE layer0.record_id_seq RESTART WITH 1;
        END IF;

        FOR v_rec IN
            SELECT c.relname AS table_name
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            JOIN pg_attribute a ON a.attrelid = c.oid
            WHERE n.nspname = 'rawdata'
              AND c.relkind = 'r'
              AND c.relname NOT LIKE '%\_\_v101\_new' ESCAPE '\'
              AND a.attname = 'hyperleda_internal_id'
              AND NOT a.attisdropped
            ORDER BY c.relname
        LOOP
            EXECUTE format(
                'INSERT INTO layer0.__v101_id_map (old_id, new_id) '
                'SELECT s.old_id, nextval(''layer0.record_id_seq'') '
                'FROM ('
                '  SELECT src."hyperleda_internal_id" AS old_id '
                '  FROM rawdata.%I src '
                '  LEFT JOIN layer0.__v101_id_map m ON m.old_id = src."hyperleda_internal_id" '
                '  WHERE m.old_id IS NULL '
                '  ORDER BY src."hyperleda_internal_id"'
                ') s',
                v_rec.table_name
            );
            GET DIAGNOSTICS v_extra = ROW_COUNT;
            v_orphan_count := v_orphan_count + v_extra;
        END LOOP;

        ANALYZE layer0.__v101_id_map;

        RAISE NOTICE 'V101 prepare: built ID map (% records + % rawdata-only rows) in % s',
            v_map_count,
            v_orphan_count,
            round(EXTRACT(EPOCH FROM (clock_timestamp() - v_started))::numeric, 2);
    ELSE
        CREATE UNLOGGED TABLE IF NOT EXISTS layer0.__v101_id_map (
            old_id text PRIMARY KEY,
            new_id bigint NOT NULL
        );
        RAISE NOTICE 'V101 prepare: layer0.records.id is already bigint, reusing existing state';
    END IF;
END;
$fn$;

CREATE OR REPLACE FUNCTION layer0.__v101_rewrite_layer0_records()
RETURNS void
LANGUAGE plpgsql
AS $fn$
DECLARE
    v_started timestamptz := clock_timestamp();
    v_oid oid := 'layer0.records'::regclass;
    v_is_bigint boolean;
    v_owner text;
    v_relacl aclitem[];
    v_relowner oid;
    v_table_comment text;
    v_id_comment text;
    v_table_id_comment text;
    v_pgc_comment text;
    v_grants text[];
    v_grant text;
    v_source_rows bigint;
    v_inserted_rows bigint;
BEGIN
    SELECT format_type(a.atttypid, a.atttypmod) = 'bigint'
    INTO v_is_bigint
    FROM pg_attribute a
    WHERE a.attrelid = v_oid
      AND a.attname = 'id'
      AND NOT a.attisdropped;

    IF v_is_bigint THEN
        RAISE NOTICE 'V101 layer0.records: already bigint, skipping';
        RETURN;
    END IF;

    DROP TABLE IF EXISTS layer0.records__v101_new;

    SELECT
        c.relowner,
        pg_get_userbyid(c.relowner),
        c.relacl,
        obj_description(c.oid, 'pg_class')
    INTO v_relowner, v_owner, v_relacl, v_table_comment
    FROM pg_class c
    WHERE c.oid = v_oid;

    SELECT col_description(v_oid, attnum) INTO v_id_comment
    FROM pg_attribute WHERE attrelid = v_oid AND attname = 'id' AND NOT attisdropped;
    SELECT col_description(v_oid, attnum) INTO v_table_id_comment
    FROM pg_attribute WHERE attrelid = v_oid AND attname = 'table_id' AND NOT attisdropped;
    SELECT col_description(v_oid, attnum) INTO v_pgc_comment
    FROM pg_attribute WHERE attrelid = v_oid AND attname = 'pgc' AND NOT attisdropped;

    v_grants := layer0.__v101_table_grants(v_relacl, v_relowner, 'layer0', 'records');

    SELECT COUNT(*) INTO v_source_rows FROM layer0.records;

    CREATE TABLE layer0.records__v101_new (
        id bigint NOT NULL,
        table_id integer NOT NULL,
        pgc integer
    ) WITH (
        fillfactor = 90,
        autovacuum_vacuum_insert_scale_factor = 0.01,
        autovacuum_analyze_scale_factor = 0.01
    );

    INSERT INTO layer0.records__v101_new (id, table_id, pgc)
    SELECT m.new_id, r.table_id, r.pgc
    FROM layer0.records r
    JOIN layer0.__v101_id_map m ON m.old_id = r.id
    ORDER BY m.new_id;

    GET DIAGNOSTICS v_inserted_rows = ROW_COUNT;
    IF v_inserted_rows <> v_source_rows THEN
        RAISE EXCEPTION 'V101 layer0.records row count mismatch: expected %, got %', v_source_rows, v_inserted_rows;
    END IF;

    DROP TABLE layer0.records;
    ALTER TABLE layer0.records__v101_new RENAME TO records;

    ALTER TABLE layer0.records ADD CONSTRAINT objects_pkey PRIMARY KEY (id);
    CREATE INDEX layer0_records_table_id_id_idx ON layer0.records USING btree (table_id, id);
    CREATE INDEX layer0_records_table_id_id_unsubmitted ON layer0.records USING btree (table_id, id) WHERE (pgc IS NULL);
    CREATE INDEX layer0_records_id_pgc_not_null ON layer0.records USING btree (id) WHERE (pgc IS NOT NULL);
    CREATE INDEX layer0_records_pgc_idx ON layer0.records USING btree (pgc);

    ALTER TABLE layer0.records
        ADD CONSTRAINT records_table_id_fkey FOREIGN KEY (table_id) REFERENCES layer0.tables(id);
    ALTER TABLE layer0.records
        ADD CONSTRAINT objects_pgc_fkey FOREIGN KEY (pgc) REFERENCES common.pgc(id) ON UPDATE CASCADE ON DELETE RESTRICT;

    IF v_table_comment IS NOT NULL THEN
        EXECUTE format('COMMENT ON TABLE layer0.records IS %L', v_table_comment);
    END IF;
    IF v_id_comment IS NOT NULL THEN
        EXECUTE format('COMMENT ON COLUMN layer0.records.id IS %L', v_id_comment);
    END IF;
    IF v_table_id_comment IS NOT NULL THEN
        EXECUTE format('COMMENT ON COLUMN layer0.records.table_id IS %L', v_table_id_comment);
    END IF;
    IF v_pgc_comment IS NOT NULL THEN
        EXECUTE format('COMMENT ON COLUMN layer0.records.pgc IS %L', v_pgc_comment);
    END IF;

    EXECUTE format('ALTER TABLE layer0.records OWNER TO %I', v_owner);
    FOREACH v_grant IN ARRAY v_grants LOOP
        EXECUTE v_grant;
    END LOOP;

    ANALYZE layer0.records;

    RAISE NOTICE 'V101 layer0.records: migrated % rows in % s',
        v_inserted_rows,
        round(EXTRACT(EPOCH FROM (clock_timestamp() - v_started))::numeric, 2);
END;
$fn$;

CREATE OR REPLACE PROCEDURE layer0.__v101_rewrite_rawdata_tables()
LANGUAGE plpgsql
AS $proc$
DECLARE
    v_tbl record;
    v_col record;
    v_con record;
    v_idx record;
    v_started timestamptz;
    v_oid oid;
    v_relowner oid;
    v_owner text;
    v_relacl aclitem[];
    v_reloptions text[];
    v_table_comment text;
    v_old_id_attnum smallint;
    v_col_defs text[];
    v_user_cols_ident text[];
    v_src_cols_ident text[];
    v_col_names text[];
    v_col_comments text[];
    v_index_defs text[];
    v_grants text[];
    v_grant text;
    v_idx_def text;
    v_new_table text;
    v_with_clause text;
    v_insert_cols_sql text;
    v_select_cols_sql text;
    v_source_rows bigint;
    v_inserted_rows bigint;
    v_migrated_tables integer := 0;
    i integer;
BEGIN
    FOR v_tbl IN
        SELECT c.relname AS table_name
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'rawdata'
          AND c.relkind = 'r'
          AND c.relname NOT LIKE '%\_\_v101\_new' ESCAPE '\'
        ORDER BY c.relpages ASC, c.relname ASC
    LOOP
        v_started := clock_timestamp();
        v_oid := to_regclass(format('rawdata.%I', v_tbl.table_name));
        IF v_oid IS NULL THEN
            CONTINUE;
        END IF;

        IF EXISTS (
            SELECT 1
            FROM pg_attribute a
            WHERE a.attrelid = v_oid
              AND a.attname = '__record_id'
              AND NOT a.attisdropped
        ) THEN
            CONTINUE;
        END IF;

        SELECT a.attnum
        INTO v_old_id_attnum
        FROM pg_attribute a
        WHERE a.attrelid = v_oid
          AND a.attname = 'hyperleda_internal_id'
          AND NOT a.attisdropped;

        IF v_old_id_attnum IS NULL THEN
            CONTINUE;
        END IF;

        v_new_table := v_tbl.table_name || '__v101_new';
        EXECUTE format('DROP TABLE IF EXISTS rawdata.%I', v_new_table);

        SELECT
            c.relowner,
            pg_get_userbyid(c.relowner),
            c.relacl,
            c.reloptions,
            obj_description(c.oid, 'pg_class')
        INTO v_relowner, v_owner, v_relacl, v_reloptions, v_table_comment
        FROM pg_class c
        WHERE c.oid = v_oid;

        v_col_defs := ARRAY[
            '"__record_id" bigint DEFAULT nextval(''layer0.record_id_seq'') NOT NULL',
            '"__row_hash" uuid NOT NULL'
        ];
        v_user_cols_ident := ARRAY[]::text[];
        v_src_cols_ident := ARRAY[]::text[];
        v_col_names := ARRAY[]::text[];
        v_col_comments := ARRAY[]::text[];

        FOR v_col IN
            SELECT
                a.attnum,
                a.attname,
                format_type(a.atttypid, a.atttypmod) AS data_type,
                a.attnotnull,
                pg_get_expr(d.adbin, d.adrelid) AS default_expr,
                col_description(a.attrelid, a.attnum) AS comment_text
            FROM pg_attribute a
            LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
            WHERE a.attrelid = v_oid
              AND a.attnum > 0
              AND NOT a.attisdropped
              AND a.attname <> 'hyperleda_internal_id'
            ORDER BY a.attnum
        LOOP
            v_col_defs := array_append(
                v_col_defs,
                format(
                    '%I %s%s%s',
                    v_col.attname,
                    v_col.data_type,
                    CASE WHEN v_col.default_expr IS NOT NULL THEN ' DEFAULT ' || v_col.default_expr ELSE '' END,
                    CASE WHEN v_col.attnotnull THEN ' NOT NULL' ELSE '' END
                )
            );
            v_user_cols_ident := array_append(v_user_cols_ident, format('%I', v_col.attname));
            v_src_cols_ident := array_append(v_src_cols_ident, format('src.%I', v_col.attname));
            IF v_col.comment_text IS NOT NULL THEN
                v_col_names := array_append(v_col_names, v_col.attname);
                v_col_comments := array_append(v_col_comments, v_col.comment_text);
            END IF;
        END LOOP;

        FOR v_con IN
            SELECT con.conname, pg_get_constraintdef(con.oid) AS condef
            FROM pg_constraint con
            WHERE con.conrelid = v_oid
              AND con.contype = 'c'
              AND NOT (v_old_id_attnum = ANY(con.conkey))
            ORDER BY con.conname
        LOOP
            v_col_defs := array_append(
                v_col_defs,
                format('CONSTRAINT %I %s', v_con.conname, v_con.condef)
            );
        END LOOP;

        v_index_defs := ARRAY[]::text[];
        FOR v_idx IN
            SELECT pg_get_indexdef(ix.indexrelid) AS idxdef
            FROM pg_index ix
            JOIN pg_class ic ON ic.oid = ix.indexrelid
            WHERE ix.indrelid = v_oid
              AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = ix.indexrelid)
              AND NOT (v_old_id_attnum = ANY(ix.indkey::smallint[]))
            ORDER BY ic.relname
        LOOP
            v_index_defs := array_append(v_index_defs, v_idx.idxdef);
        END LOOP;

        v_grants := layer0.__v101_table_grants(v_relacl, v_relowner, 'rawdata', v_tbl.table_name);

        v_with_clause := CASE
            WHEN v_reloptions IS NOT NULL AND array_length(v_reloptions, 1) > 0
                THEN ' WITH (' || array_to_string(v_reloptions, ', ') || ')'
            ELSE ''
        END;

        EXECUTE format(
            'CREATE TABLE rawdata.%I (%s)%s',
            v_new_table,
            array_to_string(v_col_defs, ', '),
            v_with_clause
        );

        EXECUTE format('SELECT COUNT(*) FROM rawdata.%I', v_tbl.table_name) INTO v_source_rows;

        IF array_length(v_user_cols_ident, 1) > 0 THEN
            v_insert_cols_sql := '"__record_id", "__row_hash", ' || array_to_string(v_user_cols_ident, ', ');
            v_select_cols_sql :=
                'm.new_id, '
                'CASE WHEN pg_input_is_valid(src."hyperleda_internal_id", ''uuid'') '
                'THEN src."hyperleda_internal_id"::uuid '
                'ELSE md5(src."hyperleda_internal_id")::uuid END, '
                || array_to_string(v_src_cols_ident, ', ');
        ELSE
            v_insert_cols_sql := '"__record_id", "__row_hash"';
            v_select_cols_sql :=
                'm.new_id, '
                'CASE WHEN pg_input_is_valid(src."hyperleda_internal_id", ''uuid'') '
                'THEN src."hyperleda_internal_id"::uuid '
                'ELSE md5(src."hyperleda_internal_id")::uuid END';
        END IF;

        EXECUTE format(
            'INSERT INTO rawdata.%I (%s) '
            'SELECT %s '
            'FROM rawdata.%I src '
            'JOIN layer0.__v101_id_map m ON m.old_id = src."hyperleda_internal_id" '
            'ORDER BY m.new_id',
            v_new_table,
            v_insert_cols_sql,
            v_select_cols_sql,
            v_tbl.table_name
        );

        GET DIAGNOSTICS v_inserted_rows = ROW_COUNT;
        IF v_inserted_rows <> v_source_rows THEN
            RAISE EXCEPTION 'V101 rawdata.% row count mismatch: expected %, got %',
                v_tbl.table_name, v_source_rows, v_inserted_rows;
        END IF;

        EXECUTE format('DROP TABLE rawdata.%I', v_tbl.table_name);
        EXECUTE format('ALTER TABLE rawdata.%I RENAME TO %I', v_new_table, v_tbl.table_name);

        EXECUTE format('ALTER TABLE rawdata.%I ADD PRIMARY KEY ("__record_id")', v_tbl.table_name);
        EXECUTE format('ALTER TABLE rawdata.%I ADD UNIQUE ("__row_hash")', v_tbl.table_name);

        FOREACH v_idx_def IN ARRAY v_index_defs LOOP
            EXECUTE v_idx_def;
        END LOOP;

        IF v_table_comment IS NOT NULL THEN
            EXECUTE format('COMMENT ON TABLE rawdata.%I IS %L', v_tbl.table_name, v_table_comment);
        END IF;

        IF array_length(v_col_names, 1) > 0 THEN
            FOR i IN 1..array_length(v_col_names, 1) LOOP
                EXECUTE format(
                    'COMMENT ON COLUMN rawdata.%I.%I IS %L',
                    v_tbl.table_name,
                    v_col_names[i],
                    v_col_comments[i]
                );
            END LOOP;
        END IF;

        EXECUTE format('ALTER TABLE rawdata.%I OWNER TO %I', v_tbl.table_name, v_owner);
        FOREACH v_grant IN ARRAY v_grants LOOP
            EXECUTE v_grant;
        END LOOP;

        EXECUTE format('ANALYZE rawdata.%I', v_tbl.table_name);

        v_migrated_tables := v_migrated_tables + 1;
        RAISE NOTICE 'V101 rawdata.%: migrated % rows in % s',
            v_tbl.table_name,
            v_inserted_rows,
            round(EXTRACT(EPOCH FROM (clock_timestamp() - v_started))::numeric, 2);

        COMMIT;
    END LOOP;

    RAISE NOTICE 'V101 rawdata: finished (% table(s) migrated)', v_migrated_tables;
END;
$proc$;

CREATE OR REPLACE FUNCTION layer0.__v101_rewrite_child_table(
    p_schema text,
    p_table text
) RETURNS void
LANGUAGE plpgsql
AS $fn$
DECLARE
    v_started timestamptz := clock_timestamp();
    v_oid oid := to_regclass(format('%I.%I', p_schema, p_table));
    v_record_id_type text;
    v_record_id_attnum smallint;
    v_relowner oid;
    v_owner text;
    v_relacl aclitem[];
    v_reloptions text[];
    v_table_comment text;
    v_has_leading_record_id_key boolean := false;
    v_col record;
    v_con record;
    v_idx record;
    v_saved_fk record;
    v_col_defs text[] := ARRAY[]::text[];
    v_insert_cols text[] := ARRAY[]::text[];
    v_select_cols text[] := ARRAY[]::text[];
    v_col_names text[] := ARRAY[]::text[];
    v_col_comments text[] := ARRAY[]::text[];
    v_pk_uq_names text[] := ARRAY[]::text[];
    v_pk_uq_defs text[] := ARRAY[]::text[];
    v_other_fk_names text[] := ARRAY[]::text[];
    v_other_fk_defs text[] := ARRAY[]::text[];
    v_index_defs text[] := ARRAY[]::text[];
    v_grants text[];
    v_grant text;
    v_idx_def text;
    v_new_table text := p_table || '__v101_new';
    v_with_clause text;
    v_source_rows bigint;
    v_inserted_rows bigint;
    v_skipped_redundant integer := 0;
    i integer;
BEGIN
    IF v_oid IS NULL THEN
        RAISE NOTICE 'V101 %.%: table does not exist, skipping', p_schema, p_table;
        RETURN;
    END IF;

    SELECT a.attnum, format_type(a.atttypid, a.atttypmod)
    INTO v_record_id_attnum, v_record_id_type
    FROM pg_attribute a
    WHERE a.attrelid = v_oid
      AND a.attname = 'record_id'
      AND NOT a.attisdropped;

    IF v_record_id_type = 'bigint' THEN
        FOR v_saved_fk IN
            SELECT conname, condef
            FROM layer0.__v101_saved_record_fks
            WHERE table_schema = p_schema AND table_name = p_table
            ORDER BY conname
        LOOP
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint con
                WHERE con.conrelid = v_oid AND con.conname = v_saved_fk.conname
            ) THEN
                EXECUTE format(
                    'ALTER TABLE %I.%I ADD CONSTRAINT %I %s',
                    p_schema, p_table, v_saved_fk.conname, v_saved_fk.condef
                );
            END IF;
        END LOOP;
        RAISE NOTICE 'V101 %.%: already bigint, skipping', p_schema, p_table;
        RETURN;
    END IF;

    EXECUTE format('DROP TABLE IF EXISTS %I.%I', p_schema, v_new_table);

    SELECT
        c.relowner,
        pg_get_userbyid(c.relowner),
        c.relacl,
        c.reloptions,
        obj_description(c.oid, 'pg_class')
    INTO v_relowner, v_owner, v_relacl, v_reloptions, v_table_comment
    FROM pg_class c
    WHERE c.oid = v_oid;

    FOR v_col IN
        SELECT
            a.attnum,
            a.attname,
            format_type(a.atttypid, a.atttypmod) AS data_type,
            a.attnotnull,
            pg_get_expr(d.adbin, d.adrelid) AS default_expr,
            col_description(a.attrelid, a.attnum) AS comment_text
        FROM pg_attribute a
        LEFT JOIN pg_attrdef d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
        WHERE a.attrelid = v_oid
          AND a.attnum > 0
          AND NOT a.attisdropped
        ORDER BY a.attnum
    LOOP
        IF v_col.attname = 'record_id' THEN
            v_col_defs := array_append(
                v_col_defs,
                format('record_id bigint%s', CASE WHEN v_col.attnotnull THEN ' NOT NULL' ELSE '' END)
            );
            v_insert_cols := array_append(v_insert_cols, 'record_id');
            v_select_cols := array_append(v_select_cols, 'm.new_id');
        ELSE
            v_col_defs := array_append(
                v_col_defs,
                format(
                    '%I %s%s%s',
                    v_col.attname,
                    v_col.data_type,
                    CASE WHEN v_col.default_expr IS NOT NULL THEN ' DEFAULT ' || v_col.default_expr ELSE '' END,
                    CASE WHEN v_col.attnotnull THEN ' NOT NULL' ELSE '' END
                )
            );
            v_insert_cols := array_append(v_insert_cols, format('%I', v_col.attname));
            v_select_cols := array_append(v_select_cols, format('src.%I', v_col.attname));
        END IF;

        IF v_col.comment_text IS NOT NULL THEN
            v_col_names := array_append(v_col_names, v_col.attname);
            v_col_comments := array_append(v_col_comments, v_col.comment_text);
        END IF;
    END LOOP;

    FOR v_con IN
        SELECT con.conname, con.contype, con.conkey, pg_get_constraintdef(con.oid) AS condef, con.confrelid
        FROM pg_constraint con
        WHERE con.conrelid = v_oid
        ORDER BY
            CASE con.contype WHEN 'p' THEN 1 WHEN 'u' THEN 2 WHEN 'c' THEN 3 ELSE 4 END,
            con.conname
    LOOP
        IF v_con.contype = 'c' THEN
            v_col_defs := array_append(
                v_col_defs,
                format('CONSTRAINT %I %s', v_con.conname, v_con.condef)
            );
        ELSIF v_con.contype IN ('p', 'u') THEN
            v_pk_uq_names := array_append(v_pk_uq_names, v_con.conname);
            v_pk_uq_defs := array_append(v_pk_uq_defs, v_con.condef);
            IF array_length(v_con.conkey, 1) >= 1 AND v_con.conkey[1] = v_record_id_attnum THEN
                v_has_leading_record_id_key := true;
            END IF;
        ELSIF v_con.contype = 'f' AND v_con.confrelid <> 'layer0.records'::regclass THEN
            v_other_fk_names := array_append(v_other_fk_names, v_con.conname);
            v_other_fk_defs := array_append(v_other_fk_defs, v_con.condef);
        END IF;
    END LOOP;

    FOR v_idx IN
        SELECT
            ic.relname AS idxname,
            ix.indnatts,
            ix.indisunique,
            ix.indpred IS NOT NULL AS has_pred,
            ix.indexprs IS NOT NULL AS has_exprs,
            am.amname,
            ix.indkey[0] AS first_attnum,
            pg_get_indexdef(ix.indexrelid) AS idxdef
        FROM pg_index ix
        JOIN pg_class ic ON ic.oid = ix.indexrelid
        JOIN pg_am am ON am.oid = ic.relam
        WHERE ix.indrelid = v_oid
          AND NOT EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = ix.indexrelid)
        ORDER BY ic.relname
    LOOP
        IF v_has_leading_record_id_key
           AND v_idx.indnatts = 1
           AND NOT v_idx.indisunique
           AND NOT v_idx.has_pred
           AND NOT v_idx.has_exprs
           AND v_idx.amname = 'btree'
           AND v_idx.first_attnum = v_record_id_attnum
        THEN
            v_skipped_redundant := v_skipped_redundant + 1;
            CONTINUE;
        END IF;
        v_index_defs := array_append(v_index_defs, v_idx.idxdef);
    END LOOP;

    v_grants := layer0.__v101_table_grants(v_relacl, v_relowner, p_schema, p_table);

    v_with_clause := CASE
        WHEN v_reloptions IS NOT NULL AND array_length(v_reloptions, 1) > 0
            THEN ' WITH (' || array_to_string(v_reloptions, ', ') || ')'
        ELSE ''
    END;

    EXECUTE format(
        'CREATE TABLE %I.%I (%s)%s',
        p_schema,
        v_new_table,
        array_to_string(v_col_defs, ', '),
        v_with_clause
    );

    EXECUTE format('SELECT COUNT(*) FROM %I.%I', p_schema, p_table) INTO v_source_rows;

    EXECUTE format(
        'INSERT INTO %I.%I (%s) '
        'SELECT %s '
        'FROM %I.%I src '
        'JOIN layer0.__v101_id_map m ON m.old_id = src.record_id '
        'ORDER BY m.new_id',
        p_schema,
        v_new_table,
        array_to_string(v_insert_cols, ', '),
        array_to_string(v_select_cols, ', '),
        p_schema,
        p_table
    );

    GET DIAGNOSTICS v_inserted_rows = ROW_COUNT;
    IF v_inserted_rows <> v_source_rows THEN
        RAISE EXCEPTION 'V101 %.% row count mismatch: expected %, got %',
            p_schema, p_table, v_source_rows, v_inserted_rows;
    END IF;

    EXECUTE format('DROP TABLE %I.%I', p_schema, p_table);
    EXECUTE format('ALTER TABLE %I.%I RENAME TO %I', p_schema, v_new_table, p_table);

    IF array_length(v_pk_uq_names, 1) > 0 THEN
        FOR i IN 1..array_length(v_pk_uq_names, 1) LOOP
            EXECUTE format(
                'ALTER TABLE %I.%I ADD CONSTRAINT %I %s',
                p_schema, p_table, v_pk_uq_names[i], v_pk_uq_defs[i]
            );
        END LOOP;
    END IF;

    FOREACH v_idx_def IN ARRAY v_index_defs LOOP
        EXECUTE v_idx_def;
    END LOOP;

    IF array_length(v_other_fk_names, 1) > 0 THEN
        FOR i IN 1..array_length(v_other_fk_names, 1) LOOP
            EXECUTE format(
                'ALTER TABLE %I.%I ADD CONSTRAINT %I %s',
                p_schema, p_table, v_other_fk_names[i], v_other_fk_defs[i]
            );
        END LOOP;
    END IF;

    FOR v_saved_fk IN
        SELECT conname, condef
        FROM layer0.__v101_saved_record_fks
        WHERE table_schema = p_schema AND table_name = p_table
        ORDER BY conname
    LOOP
        EXECUTE format(
            'ALTER TABLE %I.%I ADD CONSTRAINT %I %s',
            p_schema, p_table, v_saved_fk.conname, v_saved_fk.condef
        );
    END LOOP;

    IF v_table_comment IS NOT NULL THEN
        EXECUTE format('COMMENT ON TABLE %I.%I IS %L', p_schema, p_table, v_table_comment);
    END IF;

    IF array_length(v_col_names, 1) > 0 THEN
        FOR i IN 1..array_length(v_col_names, 1) LOOP
            EXECUTE format(
                'COMMENT ON COLUMN %I.%I.%I IS %L',
                p_schema, p_table, v_col_names[i], v_col_comments[i]
            );
        END LOOP;
    END IF;

    EXECUTE format('ALTER TABLE %I.%I OWNER TO %I', p_schema, p_table, v_owner);
    FOREACH v_grant IN ARRAY v_grants LOOP
        EXECUTE v_grant;
    END LOOP;

    EXECUTE format('ANALYZE %I.%I', p_schema, p_table);

    RAISE NOTICE 'V101 %.%: migrated % rows in % s (dropped % redundant index(es))',
        p_schema,
        p_table,
        v_inserted_rows,
        round(EXTRACT(EPOCH FROM (clock_timestamp() - v_started))::numeric, 2),
        v_skipped_redundant;
END;
$fn$;

CREATE OR REPLACE FUNCTION layer0.__v101_finalize()
RETURNS void
LANGUAGE plpgsql
AS $fn$
DECLARE
    v_rec record;
    v_col record;
    v_grant text;
    v_max_id bigint := 0;
    v_view_count integer := 0;
BEGIN
    FOR v_rec IN
        SELECT DISTINCT table_schema, table_name
        FROM layer0.__v101_saved_record_fks
        ORDER BY 1, 2
    LOOP
        PERFORM layer0.__v101_rewrite_child_table(v_rec.table_schema, v_rec.table_name);
    END LOOP;

    SELECT GREATEST(
        COALESCE((SELECT MAX(id) FROM layer0.records), 0),
        COALESCE((SELECT MAX(new_id) FROM layer0.__v101_id_map), 0)
    ) INTO v_max_id;

    IF v_max_id > 0 THEN
        PERFORM setval('layer0.record_id_seq', v_max_id, true);
    ELSE
        ALTER SEQUENCE layer0.record_id_seq RESTART WITH 1;
    END IF;

    FOR v_rec IN
        SELECT
            view_schema,
            view_name,
            view_def,
            view_owner,
            view_comment,
            col_comments,
            view_grants
        FROM layer0.__v101_saved_views
        ORDER BY depth ASC, view_schema ASC, view_name ASC
    LOOP
        EXECUTE format(
            'CREATE OR REPLACE VIEW %I.%I AS %s',
            v_rec.view_schema,
            v_rec.view_name,
            v_rec.view_def
        );

        IF v_rec.view_comment IS NOT NULL THEN
            EXECUTE format(
                'COMMENT ON VIEW %I.%I IS %L',
                v_rec.view_schema,
                v_rec.view_name,
                v_rec.view_comment
            );
        END IF;

        FOR v_col IN
            SELECT key AS col_name, value #>> '{}' AS comment_text
            FROM jsonb_each(v_rec.col_comments)
        LOOP
            EXECUTE format(
                'COMMENT ON COLUMN %I.%I.%I IS %L',
                v_rec.view_schema,
                v_rec.view_name,
                v_col.col_name,
                v_col.comment_text
            );
        END LOOP;

        EXECUTE format('ALTER VIEW %I.%I OWNER TO %I', v_rec.view_schema, v_rec.view_name, v_rec.view_owner);
        FOREACH v_grant IN ARRAY v_rec.view_grants LOOP
            EXECUTE v_grant;
        END LOOP;

        v_view_count := v_view_count + 1;
    END LOOP;

    DROP TABLE IF EXISTS layer0.__v101_id_map;
    DROP TABLE IF EXISTS layer0.__v101_saved_record_fks;
    DROP TABLE IF EXISTS layer0.__v101_saved_views;

    RAISE NOTICE 'V101 finalize: sequence at %, restored % view(s)', v_max_id, v_view_count;
END;
$fn$;

SELECT layer0.__v101_prepare_views_and_map();

SELECT layer0.__v101_rewrite_layer0_records();

CALL layer0.__v101_rewrite_rawdata_tables();

SELECT layer0.__v101_rewrite_child_table('layer0', 'crossmatch');
SELECT layer0.__v101_rewrite_child_table('layer0', 'crossmatch_candidates');
SELECT layer0.__v101_rewrite_child_table('layer0', 'crossmatch_choices');

SELECT layer0.__v101_rewrite_child_table('icrs', 'data');
SELECT layer0.__v101_rewrite_child_table('designation', 'data');
SELECT layer0.__v101_rewrite_child_table('cz', 'data');
SELECT layer0.__v101_rewrite_child_table('nature', 'data');
SELECT layer0.__v101_rewrite_child_table('note', 'data');
SELECT layer0.__v101_rewrite_child_table('distance', 'data');
SELECT layer0.__v101_rewrite_child_table('kinematics', 'line_width');
SELECT layer0.__v101_rewrite_child_table('spectroscopy', 'energy_flux');
SELECT layer0.__v101_rewrite_child_table('spectroscopy', 'integrated_flux_density');
SELECT layer0.__v101_rewrite_child_table('morphology', 't');
SELECT layer0.__v101_rewrite_child_table('morphology', 'features');
SELECT layer0.__v101_rewrite_child_table('morphology', 'extra');
SELECT layer0.__v101_rewrite_child_table('morphology', 'spiral_winding');
SELECT layer0.__v101_rewrite_child_table('photometry', 'isophotal');
SELECT layer0.__v101_rewrite_child_table('photometry', 'ellipse');
SELECT layer0.__v101_rewrite_child_table('photometry', 'total');

SELECT layer0.__v101_finalize();

DROP FUNCTION layer0.__v101_finalize();
DROP FUNCTION layer0.__v101_rewrite_child_table(text, text);
DROP PROCEDURE layer0.__v101_rewrite_rawdata_tables();
DROP FUNCTION layer0.__v101_rewrite_layer0_records();
DROP FUNCTION layer0.__v101_prepare_views_and_map();
DROP FUNCTION layer0.__v101_table_grants(aclitem[], oid, text, text);

RESET maintenance_work_mem;
RESET work_mem;
RESET synchronous_commit;
RESET jit;
