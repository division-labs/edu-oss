-- PostgreSQL Operational Data Store (ODS) Joint-Custody, Audit & Role Separation DDL
-- Implements INGESTION_TARGET=postgres_ods role boundaries (Central IT infra vs. IR/Analytics purview)
-- and server-side ods_audit.change_history tracking with zero transaction overhead on source ERPs.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'central_it_dba') THEN
        CREATE ROLE central_it_dba NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_ir_ods_owner') THEN
        CREATE ROLE role_ir_ods_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'role_ods_reader') THEN
        CREATE ROLE role_ods_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
    END IF;
END
$$;

CREATE SCHEMA IF NOT EXISTS ods_audit AUTHORIZATION role_ir_ods_owner;
CREATE SCHEMA IF NOT EXISTS ods_conformed AUTHORIZATION role_ir_ods_owner;

REVOKE ALL ON SCHEMA ods_audit FROM PUBLIC;
REVOKE ALL ON SCHEMA ods_conformed FROM PUBLIC;
GRANT USAGE ON SCHEMA ods_conformed TO role_ods_reader;

-- Server-side row mutation log capturing pre-census inserts, updates, and soft-deletes
-- without adding triggers or read pressure to source campus ERP systems.
CREATE TABLE IF NOT EXISTS ods_audit.change_history (
    audit_id        BIGSERIAL PRIMARY KEY,
    schema_name     TEXT        NOT NULL,
    table_name      TEXT        NOT NULL,
    op              CHAR(1)     NOT NULL CHECK (op IN ('I', 'U', 'D')),
    changed_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    changed_by      TEXT        NOT NULL DEFAULT SESSION_USER,
    dlt_load_id     TEXT,
    old_row_jsonb   JSONB,
    new_row_jsonb   JSONB
);

CREATE INDEX IF NOT EXISTS ix_ods_change_history_tbl_ts
    ON ods_audit.change_history (schema_name, table_name, changed_at DESC);

CREATE INDEX IF NOT EXISTS ix_ods_change_history_dlt_load
    ON ods_audit.change_history (dlt_load_id)
    WHERE dlt_load_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS ods_audit.sync_watermarks (
    ods_schema              TEXT        NOT NULL,
    table_name              TEXT        NOT NULL,
    last_dlt_load_id        TEXT,
    last_synced_at          TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    last_pk_reconciled_at   TIMESTAMPTZ,
    rows_synced             BIGINT      NOT NULL DEFAULT 0,
    PRIMARY KEY (ods_schema, table_name)
);

CREATE OR REPLACE FUNCTION ods_audit.record_row_change()
RETURNS TRIGGER
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = ods_audit, pg_temp
AS $$
DECLARE
    v_load_id TEXT;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_load_id := OLD._dlt_load_id;
        INSERT INTO ods_audit.change_history (
            schema_name, table_name, op, dlt_load_id, old_row_jsonb, new_row_jsonb
        ) VALUES (
            TG_TABLE_SCHEMA, TG_TABLE_NAME, 'D', v_load_id, TO_JSONB(OLD), NULL
        );
        RETURN OLD;
    ELSIF TG_OP = 'UPDATE' THEN
        v_load_id := NEW._dlt_load_id;
        IF TO_JSONB(NEW) IS DISTINCT FROM TO_JSONB(OLD) THEN
            INSERT INTO ods_audit.change_history (
                schema_name, table_name, op, dlt_load_id, old_row_jsonb, new_row_jsonb
            ) VALUES (
                TG_TABLE_SCHEMA, TG_TABLE_NAME, 'U', v_load_id, TO_JSONB(OLD), TO_JSONB(NEW)
            );
        END IF;
        RETURN NEW;
    ELSE
        v_load_id := NEW._dlt_load_id;
        INSERT INTO ods_audit.change_history (
            schema_name, table_name, op, dlt_load_id, old_row_jsonb, new_row_jsonb
        ) VALUES (
            TG_TABLE_SCHEMA, TG_TABLE_NAME, 'I', v_load_id, NULL, TO_JSONB(NEW)
        );
        RETURN NEW;
    END IF;
END;
$$;

CREATE OR REPLACE FUNCTION ods_audit.attach_audit_trigger(
    p_target_schema TEXT,
    p_target_table  TEXT
)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    v_trigger_name TEXT := 'trg_ods_audit_' || p_target_table;
BEGIN
    EXECUTE FORMAT(
        'DROP TRIGGER IF EXISTS %I ON %I.%I;',
        v_trigger_name, p_target_schema, p_target_table
    );
    EXECUTE FORMAT(
        'CREATE TRIGGER %I AFTER INSERT OR UPDATE OR DELETE ON %I.%I '
        || 'FOR EACH ROW EXECUTE FUNCTION ods_audit.record_row_change();',
        v_trigger_name, p_target_schema, p_target_table
    );
END;
$$;

CREATE OR REPLACE FUNCTION ods_audit.ensure_load_id_index(
    p_target_schema TEXT,
    p_target_table  TEXT
)
RETURNS VOID
LANGUAGE plpgsql
AS $$
DECLARE
    v_index_name TEXT := 'ix_' || p_target_table || '_dlt_load_id';
BEGIN
    EXECUTE FORMAT(
        'CREATE INDEX IF NOT EXISTS %I ON %I.%I ("_dlt_load_id");',
        v_index_name, p_target_schema, p_target_table
    );
END;
$$;

REVOKE ALL ON FUNCTION ods_audit.record_row_change() FROM PUBLIC;
REVOKE ALL ON FUNCTION ods_audit.attach_audit_trigger(TEXT, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION ods_audit.ensure_load_id_index(TEXT, TEXT) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ods_audit.attach_audit_trigger(TEXT, TEXT) TO role_ir_ods_owner;
GRANT EXECUTE ON FUNCTION ods_audit.ensure_load_id_index(TEXT, TEXT) TO role_ir_ods_owner;

GRANT USAGE ON SCHEMA ods_audit TO role_ir_ods_owner;
GRANT ALL PRIVILEGES ON ALL TABLES IN SCHEMA ods_audit TO role_ir_ods_owner;
GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA ods_audit TO role_ir_ods_owner;
GRANT SELECT ON ALL TABLES IN SCHEMA ods_conformed TO role_ods_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE role_ir_ods_owner IN SCHEMA ods_conformed
    GRANT SELECT ON TABLES TO role_ods_reader;
