import argparse
from collections import defaultdict
from collections.abc import Sequence
from difflib import unified_diff
from functools import lru_cache
import json
from pathlib import Path
import re
import sys

from wb import manifest
from wb.postgresql import PostgreSQL, docker, fresh_postgresql, postgresql_image


INDEX_OVERLAY = Path("schema/index-overlays/v2.json")


def add_commands(commands: argparse._SubParsersAction) -> None:
    schema = commands.add_parser("schema", help="Apply and verify the canonical PostgreSQL schema")
    actions = schema.add_subparsers(dest="action", required=True)
    apply = actions.add_parser("apply", help="Apply canonical migrations to a fresh database")
    check = actions.add_parser("check", help="Compare a prepared database with the canonical schema")
    for action in (apply, check):
        action.add_argument("--root", type=Path, default=Path.cwd(), help="Repository root")
        action.add_argument("--container", required=True, help="Running container using the pinned PostgreSQL image")
        action.add_argument("--database", default="postgres", help="Isolated database name (default: postgres)")
        action.add_argument("--user", default="postgres", help="Preparation role (default: postgres)")
        action.add_argument("--runtime-role", default="wb_runtime", help="Runtime role (default: wb_runtime)")
        action.set_defaults(run=run_schema)
    check.add_argument("--entry", required=True, type=Path, help="Entry manifest path, relative to the root")


def run_schema(args: argparse.Namespace) -> int:
    root = args.root.resolve()
    target = PostgreSQL(args.container, args.database, args.user)
    try:
        for name in (args.database, args.user, args.runtime_role):
            if not re.fullmatch(r"[a-z_][a-z0-9_]{0,62}", name):
                raise ValueError("use lowercase PostgreSQL identifiers for the database and roles")
        if args.user == args.runtime_role:
            raise ValueError("the preparation role and runtime role must be distinct")

        target.verify_image(root)
        if args.action == "apply":
            apply_migrations(root, target, args.runtime_role)
            print(f"Applied canonical migrations to {target.database}.")
            return 0

        entry = load_entry(root, args.entry)
        errors = check_schema(root, target, entry, args.runtime_role)
        if errors:
            print("\n".join(errors), file=sys.stderr)
            return 1
        print(f"Schema matches for {entry['implementation']}/{entry['id']}.")
        return 0
    except (OSError, ValueError) as error:
        print(f"Schema {args.action} failed: {error}", file=sys.stderr)
        return 1


def load_entry(root: Path, path: Path) -> dict:
    path = root / path
    if not path.resolve().is_relative_to(root) or not manifest.canonical_entry_path(path.relative_to(root)):
        raise ValueError("expected implementations/<implementation-id>/entries/<entry-id>/entry.yaml")
    entry = manifest.load_entry(path)
    errors = list(manifest.entry_errors(entry, path.relative_to(root), manifest.entry_validator()))
    if errors:
        raise ValueError(f"{path.relative_to(root)}:\n" + "\n".join(errors))

    return entry


def check_schema(root: Path, target: PostgreSQL, entry: dict, runtime_role: str) -> list[str]:
    overlay = read_index_overlay(root)
    selector = {"version": overlay["version"]}
    if entry["profiles"]["idiomatic-production"].get("indexOverlay", selector) != selector:
        raise ValueError("the entry's index overlay must match the canonical version")
    overlays = []
    for spec in entry["bookkeeping"]["rowLevelSecurity"]:
        path = (root / spec["file"]).resolve()
        if not path.is_relative_to(root):
            raise ValueError(f"{spec['file']}: RLS overlay must be inside the repository")
        overlays.append((spec["file"], tuple(sorted(spec["objects"])), path.read_text(encoding="utf-8")))
    expected = reference_dump(root, postgresql_image(root), target.database, target.user, runtime_role,
                              canonical_sql(root, overlay), tuple(overlays))
    exclusions, missing_identity_sequences = bookkeeping_exclusions(target, entry["bookkeeping"])
    schemas = entry["bookkeeping"].get("excludedSchemas", {})
    check_bookkeeping_schemas(target, schemas)
    actual = schema_dump(target, exclusions, schemas=schemas)
    differences = "".join(unified_diff(
        expected.splitlines(keepends=True), actual.splitlines(keepends=True),
        fromfile="canonical schema", tofile=f"{entry['implementation']}/{entry['id']}",
    ))
    errors = [
        f"Undeclared identity sequence on an excluded table: {sequence}"
        for sequence in sorted(missing_identity_sequences)
    ]
    if differences:
        errors.append(f"Schema drift detected:\n{differences.rstrip()}")
    if not errors:
        check_runtime_role(target, runtime_role)
    return errors


ROLE_ATTRIBUTES = """
    SELECT rolname FROM pg_roles
    WHERE rolname = :'runtime_role'
      AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls
           OR EXISTS (SELECT FROM pg_auth_members WHERE member = pg_roles.oid));
"""


def migration_paths(root: Path) -> list[Path]:
    migrations = sorted((root / "schema/migrations").glob("[0-9][0-9][0-9][0-9]_*.sql"))
    if not migrations:
        raise ValueError("no canonical migrations found")
    return [*migrations, root / "schema/runtime.sql"]


def apply_migrations(root: Path, target: PostgreSQL, runtime_role: str) -> None:
    apply_migration_sql(target, runtime_role, canonical_sql(root, read_index_overlay(root)))


def read_index_overlay(root: Path) -> dict:
    return json.loads((root / INDEX_OVERLAY).read_text(encoding="utf-8"))


def canonical_paths(root: Path) -> list[Path]:
    return [*migration_paths(root), root / INDEX_OVERLAY]


def canonical_sql(root: Path, overlay: dict) -> str:
    return "\n".join([*(path.read_text(encoding="utf-8") for path in migration_paths(root)), *overlay["indexes"]])


def apply_migration_sql(target: PostgreSQL, runtime_role: str, sql: str) -> None:
    if target.query(ROLE_ATTRIBUTES, "--set", f"runtime_role={runtime_role}").strip():
        raise ValueError(f"{runtime_role}: expected an unprivileged role with no role memberships")
    target.execute(sql, "--set", f"runtime_role={runtime_role}", "--set", f"database={target.database}")
    check_runtime_role(target, runtime_role)


def check_runtime_role(target: PostgreSQL, runtime_role: str) -> None:
    if target.query(ROLE_ATTRIBUTES, "--set", f"runtime_role={runtime_role}").strip():
        raise ValueError(f"{runtime_role}: expected an unprivileged role with no role memberships")
    status = target.query("""
        SELECT CASE WHEN EXISTS (
            SELECT FROM pg_roles AS r
            WHERE r.rolname = :'runtime_role'
              AND has_database_privilege(r.oid, current_database(), 'CONNECT')
              AND NOT has_database_privilege(r.oid, current_database(), 'CREATE, TEMPORARY')
              AND NOT EXISTS (
                  SELECT FROM pg_namespace AS n
                  WHERE has_schema_privilege(r.oid, n.oid, 'CREATE') OR n.nspowner = r.oid
              )
              AND NOT EXISTS (
                  SELECT FROM pg_class AS c
                  WHERE c.relowner = r.oid
                     OR (c.relkind IN ('r', 'p') AND has_table_privilege(r.oid, c.oid, 'TRIGGER'))
              )
        ) THEN 'ok' END;
    """, "--set", f"runtime_role={runtime_role}").strip()
    if status != "ok":
        raise ValueError(f"{runtime_role}: expected CONNECT and no DDL privileges or object ownership")


RELATIONS = """
    SELECT coalesce(json_agg(json_build_array(
        n.nspname || '.' || c.relname, c.relkind, owner_ns.nspname || '.' || owner.relname
    )), '[]')
    FROM pg_class AS c
    JOIN pg_namespace AS n ON n.oid = c.relnamespace
    LEFT JOIN pg_depend AS dependency ON dependency.classid = 'pg_class'::regclass
        AND dependency.objid = c.oid AND c.relkind = 'S'
        AND dependency.refclassid = 'pg_class'::regclass AND dependency.deptype = 'i'
    LEFT JOIN pg_class AS owner ON owner.oid = dependency.refobjid
    LEFT JOIN pg_namespace AS owner_ns ON owner_ns.oid = owner.relnamespace
    WHERE n.nspname NOT IN ('pg_catalog', 'information_schema') AND n.nspname NOT LIKE 'pg_toast%';
"""


def bookkeeping_exclusions(target: PostgreSQL, bookkeeping: dict) -> tuple[list[str], set[str]]:
    tables = bookkeeping["excludedTables"]
    sequences = set(bookkeeping["excludedSequences"])
    relations = {
        name: (kind, owner) for name, kind, owner in json.loads(target.query(RELATIONS))
    }
    for name in sorted(tables.keys() | sequences):
        kind, _ = relations.get(name, (None, None))
        if name in tables and kind not in ("r", "p"):
            raise ValueError(f"{name}: declared bookkeeping table is missing or has the wrong object type")
        if name in sequences and kind != "S":
            raise ValueError(f"{name}: declared bookkeeping sequence is missing or has the wrong object type")

    # pg_dump automatically omits an identity sequence of an excluded table.
    # The manifest must still name that sequence independently.
    omitted_identities = {name for name, (_, owner) in relations.items() if owner in tables} - sequences
    return sorted(tables.keys() | sequences), omitted_identities


def check_bookkeeping_schemas(target: PostgreSQL, schemas: dict[str, list[str]]) -> None:
    if not schemas:
        return
    installed = dict(json.loads(target.query("""
        SELECT json_agg(json_build_array(nspname,
            ARRAY(SELECT extname FROM pg_extension WHERE extnamespace = n.oid ORDER BY extname)
        )) FROM pg_namespace n;
    """)))
    for name, extensions in schemas.items():
        if name not in installed:
            raise ValueError(f"{name}: declared bookkeeping schema is missing")
        if sorted(extensions) != installed[name]:
            raise ValueError(f"{name}: installed extensions differ from the declared bookkeeping extensions")


def schema_dump(
    target: PostgreSQL,
    exclusions: Sequence[str] = (),
    *,
    schemas: dict[str, list[str]] | None = None,
) -> str:
    def pg_pattern(name: str) -> str:
        return '"' + name.replace('"', '""') + '"'

    schemas = schemas or {}
    # Double quotes make each pg_dump pattern component a literal identifier.
    patterns = [
        f"--exclude-table={pg_pattern(schema)}.{pg_pattern(relation)}"
        for schema, relation in (qualified.split(".") for qualified in exclusions)
    ]
    for name, extensions in sorted(schemas.items()):
        patterns.append(f"--exclude-schema={pg_pattern(name)}")
        patterns.extend(f"--exclude-extension={pg_pattern(extension)}" for extension in sorted(extensions))
    dump = docker(
        "exec", target.container, "pg_dump", "--schema-only", "--create", "--no-password", "--strict-names",
        "--username", target.user, "--dbname", target.database, *patterns,
    )
    # The key is random for each dump and reappears at every reconnect.
    # Keep SQL, ACLs, ownership and whitespace inside object definitions intact.
    header = re.match(
        r"\A--\n-- PostgreSQL database dump\n--\n\n\\restrict ([a-zA-Z0-9]+)\n\n"
        r"-- Dumped from database version [^\n]*\n-- Dumped by pg_dump version [^\n]*\n\n", dump,
    )
    if header is None:
        raise ValueError("unexpected wrapper in the pinned PostgreSQL schema dump")
    dump = dump[header.end():]
    key = header[1]
    dump = re.sub(rf"(?m)^\\(?:un)?restrict {key}\n", "", dump)
    return dump.removesuffix("\n--\n-- PostgreSQL database dump complete\n--\n\n\n")


DUMP_HEADING = re.compile(r"(?m)^--\n-- Name: (.*); Type: (.*); Schema: (.*); Owner: [^\n]*\n--\n")


def rls_parts(dump: str, tables: set[str]) -> tuple[str, dict[str, list[str]]]:
    """Split out the scoped PostgreSQL RLS and table ACL statements."""
    headings = list(DUMP_HEADING.finditer(dump))
    boundaries = [heading.start() for heading in headings] + [len(dump)]
    remaining = [dump[:boundaries[0]]]
    overlays = defaultdict(list)
    for heading, end in zip(headings, boundaries[1:], strict=True):
        section = dump[heading.start():end]
        name, kind, schema = heading.groups()
        if kind == "POLICY":
            relation = name.split(" ", 1)[0]
        elif kind == "ACL":
            relation = name.removeprefix("TABLE ") if name.startswith("TABLE ") else ""
            if name.startswith("COLUMN "):
                relation = name.removeprefix("COLUMN ").split(".", 1)[0]
        else:
            relation = name

        qualified = f"{schema}.{relation}"
        if qualified in tables:
            if kind in ("POLICY", "ROW SECURITY", "ACL"):
                overlays[qualified].append(section)
                continue
            if kind == "TABLE":
                force = f"\nALTER TABLE ONLY {qualified} FORCE ROW LEVEL SECURITY;\n"
                if force in section:
                    overlays[qualified].append(force)
                    section = section.replace(force, "", 1)
        remaining.append(section)
    return "".join(remaining), overlays


@lru_cache(maxsize=32)
def reference_dump(root, image, database, user, runtime_role, canonical, rls_overlays):
    with fresh_postgresql(root, database=database, user=user, image=image) as baseline:
        apply_migration_sql(baseline, runtime_role, canonical)
        expected = schema_dump(baseline)
        for name, objects, sql in rls_overlays:
            tables = set(objects)
            before, old_rls = rls_parts(expected, tables)
            baseline.execute(sql)
            expected = schema_dump(baseline)
            after, new_rls = rls_parts(expected, tables)
            if before != after:
                raise ValueError(f"{name}: RLS overlay changes objects outside its declared policies and table grants")
            unchanged = {table for table in tables if old_rls[table] == new_rls[table]}
            if unchanged:
                raise ValueError(f"{name}: no RLS or table grant changes for {', '.join(sorted(unchanged))}")
    return expected
