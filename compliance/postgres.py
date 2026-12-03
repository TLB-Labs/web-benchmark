from hashlib import sha256
import json
import secrets

from wb.postgresql import PostgreSQLError, PostgreSQLObserverUnavailable

from compliance.http import ComplianceFailure, require


def variables(values):
    return tuple(f"--set={name}={value}" for name, value in values.items())


class Observer:
    """Observe committed state in a fresh, read-only PostgreSQL transaction."""

    def __init__(self, database):
        self.database = database

    def rows(self, statement, **bindings):
        sql = f"""
            BEGIN READ ONLY;
            SET LOCAL ROLE wb_entry;
            SELECT coalesce(jsonb_agg(witness), '[]'::jsonb) FROM ({statement}) AS witness;
            COMMIT;
        """
        try:
            output = self.database.query(sql, "--quiet", *variables(bindings))
            return json.loads(output)
        except PostgreSQLObserverUnavailable:
            raise
        except (PostgreSQLError, ValueError):
            raise ComplianceFailure("The read-only PostgreSQL witness failed") from None

    def token_rows(self, user_id):
        return self.rows("""
            SELECT id::text, xmin::text, ctid::text, to_jsonb(tokens) AS row
            FROM tokens WHERE user_id = :'user_id'::bigint ORDER BY id
        """, user_id=user_id)


class FixtureControl:
    """Create disposable inputs through PostgreSQL using the runtime schema."""

    def __init__(self, database):
        self.database = database

    def execute(self, sql, **bindings):
        try:
            return self.database.execute(sql, "--tuples-only", "--no-align", *variables(bindings)).strip()
        except PostgreSQLError:
            raise ComplianceFailure("Could not arrange the PostgreSQL fixture") from None

    def token(self, user_id, *, expired=False):
        token = secrets.token_urlsafe(32)
        age = "25 hours" if expired else "1 minute"
        self.execute("""
            INSERT INTO tokens (user_id, digest, issued_at, expires_at)
            SELECT :'user_id'::bigint, :'digest', issued, issued + interval '24 hours'
            FROM (SELECT statement_timestamp() - :'age'::interval AS issued) AS fixture
        """, user_id=user_id, digest=sha256(token.encode("ascii")).hexdigest(), age=age)
        return token

    def invitations(self, email, organisations):
        ids = []
        for organisation in organisations:
            ids.append(self.execute("""
                INSERT INTO memberships (organisation_id, invited_email, role_id, state)
                SELECT organisation_id, :'email', id, 'invited'
                FROM roles WHERE organisation_id = :'org'::bigint AND name = 'Viewer'
                RETURNING id::text;
            """, email=email, org=organisation))
        require(all(item.isdecimal() for item in ids), "The invitation fixture must retain its IDs")
        return ids
