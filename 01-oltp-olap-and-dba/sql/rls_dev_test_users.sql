-- =============================================================================
-- edu-oss — Dev / Demo / CI Test Role Logins (DO NOT APPLY IN PRODUCTION)
-- Provisions disposable test login accounts bound to the non-login RLS/RBAC
-- group roles created by `rls_policies.sql`. Production deployments should
-- provision named campus accounts via `analyst_rbac_roles.sql` and strong
-- secret-managed passwords instead.
-- =============================================================================

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ir_admin_user') THEN
        CREATE USER ir_admin_user WITH PASSWORD 'test_ir_pw' IN ROLE role_ir_admin;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'ir_analyst_user') THEN
        CREATE USER ir_analyst_user WITH PASSWORD 'test_analyst_pw' IN ROLE role_ir_analyst;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'dean_eng_user') THEN
        CREATE USER dean_eng_user WITH PASSWORD 'test_eng_pw' IN ROLE role_dean_engineering;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'finaid_user') THEN
        CREATE USER finaid_user WITH PASSWORD 'test_finaid_pw' IN ROLE role_finaid_analyst;
    END IF;
END
$$;

ALTER ROLE ir_analyst_user SET statement_timeout = '30s';
ALTER ROLE dean_eng_user SET statement_timeout = '30s';
ALTER ROLE finaid_user SET statement_timeout = '30s';
