-- The isolated database's owner applies migrations and runs bookkeeping.
SELECT format('CREATE ROLE %I NOLOGIN', :'runtime_role')
WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'runtime_role')
\gexec

REVOKE CREATE, TEMPORARY ON DATABASE :"database" FROM PUBLIC, :"runtime_role";
REVOKE CREATE ON SCHEMA public FROM PUBLIC, :"runtime_role";
ALTER DATABASE :"database" SET timezone TO 'UTC';

GRANT CONNECT ON DATABASE :"database" TO :"runtime_role";
GRANT USAGE ON SCHEMA public TO :"runtime_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"runtime_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"runtime_role";
REVOKE INSERT, UPDATE, DELETE ON permissions FROM :"runtime_role";
REVOKE UPDATE, DELETE ON activity_records FROM :"runtime_role";

-- Bookkeeping follows the canonical migration under the same preparation
-- role. Its public tables and sequences inherit runtime data access only.
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"runtime_role";
ALTER DEFAULT PRIVILEGES IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO :"runtime_role";
