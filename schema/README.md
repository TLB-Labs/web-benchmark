# Canonical PostgreSQL schema

Apply [the versioned migrations](migrations/) to a fresh, isolated database before an entry runs its bookkeeping command. The database uses the [pinned PostgreSQL image](../platform/services.lock.toml), UTF-8 and the `C.UTF-8` locale. PostgreSQL connections default to UTC. See [the platform commands](../platform/README.md#canonical-schema) for preparation and drift checks.

## Persisted records

- Every table has a `bigint` identity primary key that accepts explicit seed IDs. References between organisation-owned records use the organisation ID and the parent ID. The ORM maps a single-column primary key and explicitly supplies the organisation ID on writes.
- The migration inserts the fixed permission catalogue in contract order. Its IDs are 1–14. When a dataset carries a `permissions` COPY stream, replace the preloaded rows before loading role permissions. Advance identity sequences past all explicit seed IDs.
- The implementation uses `roles.is_administrator` as the immutable Administrator marker and sets `ever_held` alongside the first membership assignment. It manages role grants through `role_permissions` and serialises invitation and registration on the same trimmed, ASCII-lowercase email. Activating an invitation sets `user_id` and clears `invited_email`.
- Registration inserts a `work_order_counters` row with `last_number = 0`. Work order creation increments it with `UPDATE … RETURNING last_number` in the same transaction as the insert. Seed `last_number` to the highest issued number. PostgreSQL rolls back the increment if creation fails.
- Activity records keep the typed record and parent references, and the enclosing work order ID for deleted work whose visibility depends on a work order. These references and notification event references survive deletion. Activity records store filtered changed values in `before_values` and `after_values` JSONB. Terminal report notifications carry `report_id` and use a worker actor.
- Reports capture the request time zone and local date bounds. Only the current `attempt_number` may publish a fresh object key and commit a terminal state. An entry that needs a job-attempt guard for other kinds declares its guard table as queue bookkeeping.
- Implementations own transaction guards for parent immutability, role history, lifecycle, versions, budget, schedule overlap and the last Administrator. Update timestamps are written with each effective change. Roll-ups and overdue status are calculated on read.

## Query mappings

The canonical indexes include the required B-tree access paths. For literal substring search, use `translate(value, 'ABCDEFGHIJKLMNOPQRSTUVWXYZ', 'abcdefghijklmnopqrstuvwxyz') COLLATE "C"` over customer names or work order titles and escape literal pattern metacharacters in the search value. These expressions have shared `pg_trgm` indexes. The unique work order number index also serves exact number matches and number ordering.

Pagination compares public IDs as `id::text COLLATE "C"` for ties. The list indexes cover this expression for memberships, roles, customers and projects. The relative list indexes on other tables provide their parent or recipient and time prefixes for ordering. Use the approved [ORM mapping workarounds](https://github.com/TLB-Labs/web-benchmark/issues/28) for the canonical identity, timestamps and foreign keys.
