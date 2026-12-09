# Web Benchmark business API v1 behavioural rules

[OpenAPI 3.1.2](openapi.yaml) defines the 50 business operations. These rules
define their semantics for every implementation, entry and profile. Two
platform readiness routes are specified by the runtime contract. The
[coverage map](coverage.yaml) gives the compliance categories by operation ID.

Contract 1.2.0 uses the IANA **2026f** release in
the [toolchain lock](../platform/toolchain.lock.toml). `wb contract pin` emits
the OpenAPI `info.version` and SHA-256 of the normative contract files. A breaking
observable change increments the major version, a compatible addition
increments the minor version, and an editorial change increments the patch
version. Bind compliance and workload evidence to the chosen version and digest.

## Requests and responses

- JSON uses UTF-8, lowerCamelCase fields and lower snake-case enum values.
  Accept `application/json` with an optional UTF-8 charset, compared
  case-insensitively. Require a JSON object on requests with a JSON body.
  Reject a UTF-8 BOM, malformed encoding, invalid Unicode scalars, unknown
  fields, wrong JSON types and disallowed nulls. For duplicate JSON member
  names at any depth, either return a 400 `malformed_request` or apply the
  parser's documented last-wins rule and validate the resulting object normally.
  JSON key order, insignificant whitespace and equivalent escapes may vary.
  Emit the defined nullable properties as null and empty collections as arrays.
  Omit withheld fields entirely. A bodyless response has no Content-Type.
- Query parameters declared by the operation are single valued. Reject
  unknown or repeated parameters. Parse canonical unsigned base-ten query
  integers and lowercase `true` or `false` booleans. Use UTF-8 percent decoding
  once, with `+` as a space in query values. Path ID syntax and signed bigint
  bounds apply to the decoded path segment. An encoded slash in a path ID
  may return a 404 or 400 contract problem. IDs are opaque to clients and may
  have gaps. A work order number is separately allocated and is numeric.
- Apply wire type checks before normalisation. Count text in Unicode scalars
  after normalisation unless a limit is in bytes. Trim ASCII spaces at both
  ends of names, titles, search text and emails. Lowercase ASCII emails.
  Normalise CRLF and CR to LF in multiline fields. Text rejects Unicode
  control characters (C0, DEL and C1) except LF and tab in multiline fields.
  Required text contains a non-whitespace scalar, using the Unicode White_Space
  property. Passwords are taken as supplied and reject NUL. The OpenAPI
  text length, pattern and byte constraints apply to these normalised values.
- Dates are real Gregorian dates from year 0001. Output instants use UTC with
  uppercase `T` and `Z` and exactly three fractional digits, truncating
  sub-millisecond precision. Input instants accept `Z` or a numeric offset,
  optional 1–3 fractional digits, and no leap seconds or `-00:00`. Use the
  actual instant for comparisons. The normative [time-zone inventory](time-zones.txt)
  contains the case-sensitive Zone and Link names from IANA 2026f, including
  `UTC` and excluding `Factory`. Validate against this file in every
  implementation, along with the shape and length checks in OpenAPI.
- `version` starts at 1 and is required in versioned patches and transitions,
  and in the query on deletion of a role, task or comment. Omitted patch
  fields retain their values. Null clears a nullable field. Patches require at
  least one mutable field. Creation defaults omitted optional nullable fields
  to null and work order priority to `normal`. Server-generated fields are
  absent from write bodies.
- For a visible synchronous create, `Location` is the canonical item path
  with the new ID, without query or fragment. This includes mutation-only item
  paths for memberships, roles and comments and the file path for attachments.
  The membership item URI supports PATCH, and the role and comment item URIs
  support PATCH and DELETE. GET on these three item URIs is outside the API.
  Registration returns `{user}` with no `Location`. A create which leaves the
  caller unable to see the result is a bodyless 201 with no `Location`.
  An authorised edit that removes access to the result returns 204. Use the
  committed command state to check response visibility, including current
  permission for protected fields.
- 204 responses include no representation. Range and conditional requests
  are outside the business API. Download errors before headers use the same
  problems as other routes. A transfer that fails after headers is incomplete.
  Serve the complete binary or CSV stream through the implementation.

## Authentication and isolation

- Registration and sign-in are public. Every protected operation authenticates
  `Authorization: Bearer <token>`. Issue 32 cryptographically random bytes as
  canonical unpadded base64url and persist only the lowercase SHA-256 hex digest
  of that encoded token in PostgreSQL, its user, issue time and expiry. Re-read
  it on every authenticated request with no last-used write. Expiry is 24 hours
  from issue, with multiple independent tokens per user. Logout revokes the
  current token immediately. Invalid or absent credentials on protected routes
  return 401 with `WWW-Authenticate: Bearer`. A well-formed sign-in with the
  wrong password or an unknown email has the same 400 `invalid_credentials`.
- Use bcrypt cost 12 and portable `$2b$12$` seed hashes as shipped. Newly
  generated hashes use `$2b$` or `$2y$`. Offload hashing and verification off
  asynchronous event loops. There are no password composition rules, breached
  password checks, login throttling, invitation emails or email ownership checks.
- The organisation path segment is the sole source of organisation scope.
  Every operation under it requires an active membership of that user in the
  addressed organisation. Policies use its current role grants. Re-read
  membership and permissions on every request. Release or rebind request
  state before a reused worker serves another request. Apply organisation
  scope to all lookups, writes, embedded data, aggregates and jobs.
- A membership with `see_all_work` can read all work in its organisation.
  Otherwise, a work order is visible if the caller is its owner or currently
  assigned to any of its tasks. A visible work order exposes all its tasks
  and their own comments and attachments, as well as that work order's direct
  comments and attachments. Its project and customer become visible and the
  project exposes its direct attachments. Each sibling work order requires
  its own visibility check. Archived records remain directly readable with
  the same visibility rules.
- Memberships and roles are readable to active memberships. Only callers
  with `manage_memberships` get the email field from an organisation
  membership representation or an activity record about a membership.
  `/me/memberships` lists only the signed-in user's linked memberships,
  including suspended memberships. It shows role grants for selecting an
  organisation. A suspended membership grants no organisation access.
- Check permissions by grant. Approval and sign-off may be performed by the
  owner if visible and granted the corresponding permission. Owner, assignee,
  author and uploader exceptions in OpenAPI still require visibility.
- Notifications are visible to their active recipient only, independently of
  current visibility of the referenced record. Report lists and creation
  require `see_reports`. Direct report routes require the current eligible
  requester and return 404 for all other callers with a valid bearer. Activity
  records require `see_activity_log` and current visibility of their record.

## Validation and error precedence

For requests which reach the implementation, use this order.

1. Authenticate a protected request. For an organisation operation, validate
   the organisation path ID and establish active membership there. Validate
   remaining path IDs as needed to resolve the target and its visibility. For
   the two explicit parent lists, validate and resolve the required
   `parentType` and `parentId` query before validating unrelated queries.
2. Check permissions on the visible path target or collection. A 400 or 422
   validation response from step 3 may precede a 403 for a visible target or
   collection. An invisible path target or collection still returns 404.
   For a transition,
   skip action permission selection if the body cannot be decoded as JSON, the
   decoded value is not an object, or `action` is missing, is not a string, or
   is not a declared value. Proceed to step 3 for media-type, syntax and body
   validation. Otherwise, check the permission for the selected action and
   return 403 if denied, subject to the same validation exception.
   For commands that refer to a parent in the
   body, check the collection-level permission before resolving that parent.
   Check proposed grants after decoding and resolving the proposed role.
3. Validate the media type and the remaining syntax, encoding, parameters
   and body schema. Resolve well-formed body references in the same organisation with
   the same visibility checks. A missing or invisible reference returns the
   generic 404. If a refused sign-off names a visible task from a different
   work order, the reference is visible and fails the transition's guard.
4. Compare the current version, then check lifecycle and other state-dependent
   guards. Use this order when several guards fail: lifecycle, last
   Administrator, uniqueness, assignment eligibility, budget, schedule
   overlap. Within a valid report request, resolve the supplied project
   before inspecting the idempotency key's stored criteria. On successful
   mutation, commit effects and activity records together.

At each stage return the applicable error before proceeding. nginx can
reject HTTP syntax or the whole body before the application sees it.
An unsupported media type has status 415. Correct media with malformed
encoding or syntax (including broken multipart framing) has status 400.
A structurally decoded body that fails field or
combination rules has status 422, including an empty file, null in a
non-nullable field, a missing version or a valid JSON value of the wrong
top-level type. Missing JSON bytes with the correct media type are malformed.
Missing, repeated or malformed `Idempotency-Key` is a 400 header error.
Authorisation, visibility and state conflicts are separate from validation.

Use `application/problem+json` and the RFC 9457 fields in OpenAPI. All type
suffixes below are appended to
`https://tlb-labs.github.io/web-benchmark/problems/`. Titles are fixed. Field
detail text may vary, without input secrets or internal details. Use the
problem type and field codes to classify errors. Keep each validation
`errors` array sorted in ascending ASCII byte order by location, code, then
pointer. Use RFC 6901 JSON Pointers for body fields, the empty pointer for
the entire body and parameter or part names elsewhere. Use the header
spelling `Idempotency-Key`. Use `required` for missing fields, `unknown_field`
for unrecognised fields, `duplicate` for duplicates in decoded arrays or
parameters, `invalid_type` for a wrong JSON type, `invalid_format` for
malformed scalar strings, `out_of_range` for bounds, `invalid_value` for an
unrecognised enum or unsupported field value and `invalid_combination` for
cross-field requirements.

| Status | Type suffix | Title |
| --- | --- | --- |
| 400 | `malformed_request` | Malformed request |
| 400 | `invalid_parameters` | Invalid parameters |
| 400 | `invalid_credentials` | Invalid credentials |
| 400 | `nginx_bad_request` | Bad request |
| 401 | `unauthenticated` | Unauthenticated |
| 403 | `forbidden` | Forbidden |
| 404 | `not_found` | Not found |
| 409 | `stale_version` | Stale version |
| 409 | `lifecycle_conflict` | Lifecycle conflict |
| 409 | `budget_exceeded` | Budget exceeded |
| 409 | `schedule_overlap` | Schedule overlap |
| 409 | `duplicate_email` | Duplicate email |
| 409 | `duplicate_name` | Duplicate name |
| 409 | `duplicate_membership` | Duplicate membership |
| 409 | `assignment_ineligible` | Assignment ineligible |
| 409 | `last_administrator` | Last Administrator |
| 409 | `idempotency_key_conflict` | Idempotency key conflict |
| 409 | `report_not_ready` | Report not ready |
| 413 | `attachment_too_large` | Attachment too large |
| 413 | `nginx_payload_too_large` | Payload too large |
| 415 | `unsupported_media_type` | Unsupported media type |
| 422 | `validation_failed` | Validation failed |
| 500 | `internal_error` | Internal error |
| 502 | `nginx_bad_gateway` | Bad gateway |
| 503 | `service_unavailable` | Service unavailable |
| 504 | `nginx_gateway_timeout` | Gateway timeout |

Use 403 for insufficient grants on a visible target or collection. A hidden
target, missing target or missing active membership all use the same 404
object, including its fixed detail. Use the fixed generic details for 400
`invalid_credentials`, 401, 403, 500 and 503. The ingress serves the exact
static [400](nginx-problems/400.json), [413](nginx-problems/413.json),
[502](nginx-problems/502.json) and [504](nginx-problems/504.json) problems with
the original status and `application/problem+json`. Ingress 413 covers the
complete multipart envelope. Configure its limit to allow a conforming
10,000,000-byte file plus its multipart overhead and to admit the
application-level 413 boundary test.

## Registration, memberships and roles

- Serialise invitation creation and registration on the normalised email.
  An already registered email returns `duplicate_email` after input
  validation. Without invitations, require organisation settings and
  atomically create the user, organisation, four starting roles and active
  Administrator membership. With invitations, reject supplied organisation
  settings and atomically create the user and activate every invitation for
  that address, retaining their IDs and roles.
- Adding an already registered user makes their membership active immediately.
  Otherwise create an invitation. An email already represented by an
  invitation or a linked membership in the organisation gives
  `duplicate_membership`, including a suspended membership. An invited
  membership may change role. Patching `state` on an invited membership
  returns 409 `lifecycle_conflict`. Registration activates the invitation.
  An active or suspended membership may change role, and may change state
  between active and suspended. Suspend only if the membership has no assigned
  `to_do`, `in_progress` or `blocked` tasks and no owned work order outside
  `closed` and `cancelled`.
- The original Administrator role is immutable. Keep at least one active
  membership holding it, including under concurrent suspension and demotion.
  Other roles are organisation-owned and their names are unique after
  trimming and ASCII case folding, including against Administrator. A role
  can be deleted only if it has never been held, including by invitations.
  Delegation checks the current and proposed grants. A caller cannot assign,
  alter or remove a role with permissions they lack or change a membership
  holding such a role.
- Every membership has one role. Administrator starts with all fourteen
  permissions. The other starting grants are shown in catalogue order, which
  is also the order of every returned permission array.

| Permission | Manager | Technician | Viewer |
| --- | --- | --- | --- |
| `update_organisation` | | | |
| `manage_memberships` | | | |
| `manage_roles` | | | |
| `manage_customers` | ✓ | | |
| `manage_projects` | ✓ | | |
| `see_all_work` | ✓ | | ✓ |
| `manage_work_orders` | ✓ | | |
| `approve_work_orders` | ✓ | | |
| `sign_off_work_orders` | ✓ | | |
| `own_work_orders` | ✓ | | |
| `be_assigned_tasks` | ✓ | ✓ | |
| `contribute` | ✓ | ✓ | |
| `see_activity_log` | ✓ | | |
| `see_reports` | ✓ | | ✓ |

## Work lifecycle and concurrent writes

- Customer → Project → Work order → Task has mandatory, immutable parent
  links. Comment and attachment parent links are also immutable. A project
  archives only if all work orders are closed or cancelled. A customer
  archives only if all its projects are archived. Project restoration needs
  an active customer. Any write to or beneath an archived record fails its
  lifecycle guard, except restoration of the addressed record. A state-only
  patch to the current state is an authorised no-op with the current version.
- Draft work orders allow work order detail edits, task creation, eligible
  task edits and deletion of `to_do` tasks. Approved and in-progress work
  orders allow work order detail edits and task additions. Edit `to_do` tasks
  fully, and only reassign or reschedule `in_progress` and `blocked` tasks.
  Those tasks must stay assigned. Done and cancelled tasks cannot be edited.
  Completed work orders allow comments, attachments and sign-off commands.
  Closed and cancelled work orders are final and read-only. These work order
  guards apply to comments and attachments on the work order and its tasks.
  A project attachment follows the project's own archived state.
- A task deletion also deletes its comments and attachment metadata
  atomically and records every deletion. Queue object deletion after commit.
  Hard deletions are limited to eligible roles, draft to-do tasks, comments
  and attachments. Removing a comment requires its author or
  `manage_work_orders`. Removing an attachment requires its uploader or
  `manage_work_orders`. Editing a comment requires its author and
  `contribute`. Adding either requires `contribute` on a visible parent.

| Work order action | From and to | Guards and effects |
| --- | --- | --- |
| `approve` | `draft → approved` | `approve_work_orders`, active project, at least one task, positive estimated value and full project budget headroom. Preserve first approval time. |
| first task start | `approved → in_progress` | Automatic in the same transaction as task start. |
| `complete` | `in_progress → completed` | Owner or `manage_work_orders`. Every task is done or cancelled and at least one is done. |
| `sign_off` | `completed → closed` | `sign_off_work_orders`. Set immutable closed time in the transaction. |
| `refuse_sign_off` | `completed → in_progress` | `sign_off_work_orders`, a reason and distinct done task IDs from this work order. Reopen exactly those tasks into `in_progress`, retain their assignees, clear schedules and actual minutes and copy the reason to each reopened task. |
| `cancel` | `draft\|approved\|in_progress → cancelled` | `manage_work_orders` and a reason. Cancel every unfinished task atomically and copy the reason to those tasks. Done tasks remain done. |

| Task action | From and to | Guards and effects |
| --- | --- | --- |
| `start` | `to_do → in_progress` | Assigned task in an approved or in-progress work order. |
| `block` | `in_progress → blocked` | Requires a reason. |
| `unblock` | `blocked → in_progress` | Preserve the prior reason. |
| `finish` | `in_progress → done` | Requires actual minutes. |
| `cancel` | `to_do\|in_progress\|blocked → cancelled` | Requires a reason. A to-do task can be cancelled in a draft. |

The owner or a membership with `manage_work_orders` can perform all task
actions. The assignee can perform start, block, unblock and finish on their
task. All require a visible work order and an applicable work order lifecycle.
Reason-bearing commands replace `lastReason`. Other commands preserve it.

- Owner and assignee eligibility is checked when assigning or reassigning.
  The owner must be an active membership with `own_work_orders`, and a
  non-null assignee must be an active membership with `be_assigned_tasks`.
  The effective schedule may be empty or may have both endpoints. A
  nonempty effective schedule requires an assignee. Clearing an assignee
  from a scheduled task requires clearing both endpoints in that patch.
  The end is strictly after the start and both endpoints must be sent
  together or omitted together.
- For each assignee, unfinished scheduled tasks in an organisation never
  overlap, including in drafts. Treat intervals as half-open `[start, end)`.
  Adjacent intervals and schedules in another organisation are independent.
  Reassigning or rescheduling checks the effective interval against the
  proposed assignee. Lock affected assignee memberships in ID order before
  checking and writing schedules. A conflicting write returns
  `schedule_overlap`.
- Increment each changed record's version once per command. A work order's
  version also advances once when any of its tasks or task membership changes
  in that command, including an automatic work order transition. Update
  `updatedAt` when its version changes. Compare versions atomically before
  applying guards. An identical authorised patch returns the current
  representation without changing versions or recording activity. Derived
  roll-ups on other records and time passing leave versions unchanged.
- Allocate work order numbers per organisation from 1, using the counter in
  the same transaction as creation. Rollback restores the number and
  committed numbers are never reused. Serialise competing
  last-Administrator changes. Lock the project before reading committed
  value and through writes that affect its budget. Two concurrent approvals
  which cannot both fit cause one success and one `budget_exceeded`.
  Commit changes, cascades and activity records together. A rolled-back
  command leaves no job effect.

## Lists, roll-ups and the dashboard

- Every list uses `offset` 0–2,147,483,647 (default 0) and `limit` 1–100
  (default 25). Return `items`, `offset`, `limit` and `total` from one
  committed snapshot. Apply visibility before matching, sorting, counting
  and paging. Past-end offsets return no items and the same matching total.
- Sort by creation time descending and ID ascending. Work orders sort by
  numeric number descending. Tasks sort by position then ID ascending.
  Activity records sort by occurrence time descending then ID ascending.
  Compare ID strings in ASCII byte order, so `"10"` sorts before `"2"`.
  Use full stored time precision for timestamp sorting.
- Combine declared filters and search with AND. Both membership lists
  support the state filter. The current user has no linked invitations,
  so `state=invited` on `/me/memberships` returns an empty page. Customer and project lists
  default to active records. Work orders under archived ancestors require
  `includeArchived=true`. Their assignee filter matches any assigned task.
  An ordinary invisible or missing filter ID matches no records. For
  `ownerId` and `assigneeId`, the membership may be in any state and must
  belong to the organisation. Activity's optional `recordId` requires
  `recordType`. Comment and attachment list parents are required lookups,
  with 404 for invisible or missing parents.
- Trim `q` then match a literal substring, folding ASCII A–Z only, with no
  wildcard or Unicode normalisation. Search customer names or work order
  titles. A canonical positive decimal query can also match a work order
  number exactly.
- Use the named summary schemas on customer, project and work order lists.
  Include shallow references and no caller-selected expansions. Work order
  detail embeds the project's customer and the first ten tasks in task
  order, with shallow assignees. Read the tasks collection for the rest.
- At the task level calculate value as `floor((minutes × hourly rate + 30)
  / 60)` with exact integer arithmetic. Compute estimated value for every
  task and actual value only for done tasks, using actual minutes. Sum at
  work order level over non-cancelled tasks for estimated value and done
  tasks for actual value. Progress is the floor of 100 times the done
  fraction of non-cancelled tasks, or zero with no non-cancelled tasks.
- A project's committed value is the estimated value of all ever-approved
  work orders, excluding cancelled tasks and retaining done tasks in
  cancelled work orders. Enforce the full sum on approval, task addition
  and re-estimation after approval, and budget reduction. Actual value
  may exceed the budget. Calculate detail from the visible work orders in
  a committed snapshot. Report the visible committed value, actual value,
  budget minus visible committed value, work order counts by state and
  progress across non-cancelled tasks in ever-approved visible work orders.
  `workScope` is `all` with `see_all_work`, or `visible` otherwise.
- With a non-null due date, a work order in `draft`, `approved` or
  `in_progress` is overdue when the date precedes today's date in the
  organisation's current time zone. Use `WB_BUSINESS_NOW` as the observation
  time for overdue calculations when configured. It does not set the clock
  for authentication, command timestamps, job deadlines or report generation.
  Dashboard counts visible active customers and projects and all visible
  work orders and tasks under that active hierarchy, with zeroes for every
  state. Use one snapshot and one observation time, returned as `asOf`.
  List and detail calculations also use a single observation time per response.

## Activity records

An activity record is append-only and represents one changed
organisation-owned business record. Use the command time for `occurredAt`,
`createdAt` and `updatedAt`, and the acting membership for `actor`. During
registration use the new or newly activated membership of each affected
organisation. Write one record per created or deleted record or change to a
public business field in the table below. Cascaded and automatic state
changes count. A work order whose only change is the version advance from a
task command produces no activity record.

Use `created`, `updated` and `deleted` for ordinary changes. Use
`archived` or `restored` for archive state changes, `activated` for
invitation activation, and `suspended` or `resumed` for other membership
state changes, even if the role also changes. Map work order transitions
to `approved`, `started`, `completed`, `signed_off`,
`refused_sign_off` and `cancelled`, and task transitions to `started`,
`blocked`, `unblocked`, `finished`, `cancelled` and `reopened`, as
applicable. Use `requested` for a report request.

Before and after contain these public business fields, with relationship
IDs rather than nested objects. For a create or delete, include all of the
applicable values on the existing side and use null on the absent side.
For an update, include only fields which changed in both objects. A
comment edit still produces an `updated` record, with empty before and after
objects because comment text is withheld. Do not store passwords,
tokens or comment text in activity. Omit membership email on reads without
`manage_memberships`. Withholding fields can leave an empty values object.

| Record type | Fields eligible for before and after |
| --- | --- |
| `organisation` | `name`, `currency`, `timeZone` |
| `membership` | `userId`, `name`, `email`, `roleId`, `state` |
| `role` | `name`, `permissions` |
| `customer` | `name`, `contactName`, `email`, `phone`, `postalAddress`, `notes`, `state` |
| `project` | `name`, `description`, `customerId`, `budgetMinor`, `state` |
| `work_order` | `number`, `projectId`, `title`, `description`, `priority`, `dueDate`, `ownerId`, `state`, `lastReason`, `closedAt` |
| `task` | `workOrderId`, `title`, `description`, `position`, `estimatedMinutes`, `hourlyRateMinor`, `actualMinutes`, `assigneeId`, `scheduledStart`, `scheduledEnd`, `lastReason`, `state` |
| `comment` | `parent`, `authorId` |
| `attachment` | `parent`, `uploaderId`, `fileName`, `mediaType`, `sizeBytes` |
| `report` | `requesterId`, `fromDate`, `toDate`, `projectId`, `timeZone`, `state` |

Apply current visibility, including requester-only report activity with
`see_reports`. Retain ancestry internally for hard-deleted work, following
it to the nearest surviving parent for visibility. An activity filter for
a deleted record can find that visible history. A deleted role's activity
remains organisation-visible. Sign-in, logout, reads, refused commands,
report replays, marking notifications read and worker changes produce no
activity records.

## Background jobs and notifications

- Run notifications, report generation and object deletion in separate
  worker processes on the entry's chosen PostgreSQL or Redis queue.
  Enqueue after commit at minimum. Disclose a possible crash gap between
  commit and enqueue or the stronger guarantee used. Delivery is at least
  once without ordering. Retry with a delay and allow at most three
  **started attempts**, including killed attempts. Retain durable terminal
  failure. Where a queue does not count starts, use an atomic PostgreSQL
  attempt guard, such as an attempt number on the report or a job-attempt row.
  A killed job whose attempt budget remains runs again within 180 seconds
  of a replacement worker being ready. SIGTERM stops new job acceptance and
  the platform kills any remaining worker process group at 30 seconds.
  Map terminal Apalis `Killed` to a failed report.
- Determine notification recipients in the command's committed state.
  Exclude the actor and inactive memberships. Enqueue one job per command
  with any recipients, and write all recipients' notifications atomically.
  Uniqueness by organisation, command and recipient prevents duplicate
  effects. Copy work order number and title and task title where applicable.
  Store one notification per recipient, with one or more events.
  An unloaded notification is visible within 5 seconds.
- Event order is the row order below, then ASCII record ID order for
  repeated events of the same type. Deduplicate an event for a recipient
  who qualifies in more than one way. The record type is the one named by
  the event, including `comment` for comment events. A task comment
  includes both work order and task snapshots. Fields for inapplicable
  snapshots are null. The actor is a shallow membership reference, or
  `{type: "worker"}` for a terminal report. `occurredAt` is the triggering
  command or terminal report time. Notification content excludes reasons
  and comment text.

| Event type | Recipients |
| --- | --- |
| `task_unassigned` | Prior assignee, including on reassignment. |
| `task_assigned` | New assignee, including on reassignment or creation. |
| `task_blocked` | Owner. |
| `task_reopened` | Assignee of the reopened task. |
| `work_order_approved` | Owner. |
| `work_order_signed_off` | Owner. |
| `work_order_sign_off_refused` | Owner. |
| `work_order_owner_changed` | New owner on an owner change. |
| `work_order_completed` | Memberships with both `see_all_work` and `sign_off_work_orders`. |
| `work_order_cancelled` | Owner and assignees of tasks cancelled by the command. |
| `comment_added` | Owner, and either the parent task's assignee or the assignees of unfinished tasks of the parent work order. |
| `report_ready` | Requester if still active. |
| `report_failed` | Requester if still active. |

Both mark-read routes accept `{"read":true}` and return 204. The first mark
sets `readAt` and changes `updatedAt`; repeats preserve both timestamps.
Mark-all affects unread notifications present in the command's snapshot,
using the same read time for them. Notifications are retained even after
the referenced record becomes invisible.

## Attachments

- Parse `multipart/form-data` with the framework's standard parser and upload
  API. Use a documented extension point if that API hides data the contract
  requires, and record the gap filler in the entry's source record.
  Require `parentType`, `parentId` and `file`. For repeated or unexpected
  parts, return a 400 or 422 contract problem or apply the parser's documented
  behaviour. Record the choice in the entry's source record. Neither outcome
  may return a 5xx or leave a stored object without committed metadata.
  Text parts contain UTF-8 and may omit their Content-Type. Handling of a
  text part's declared media type or charset is implementation-defined.
  The file part has an explicit filename and one of
  `application/pdf`, `image/jpeg`, `image/png`, `text/plain` or
  `text/csv`. Compare type and subtype case-insensitively. When the parser
  delivers file media type parameters, allow only an optional UTF-8 charset
  for `text/plain` and `text/csv`, and return 415 for other parameters.
  When it strips the parameters, validate the delivered type and subtype.
  Record the parser's parameter handling in the entry's source record.
  Store only the canonical lowercase media type without parameters. File
  bytes must be 1–10,000,000 inclusive.
- Detect PDF by the initial ASCII bytes `%PDF-`, JPEG by `FF D8 FF`,
  and PNG by `89 50 4E 47 0D 0A 1A 0A` (hex). A binary signature must
  match the declared type, and a binary declaration must have its
  signature. Otherwise distinguish plain text and CSV by the declaration.
  This is a signature check, not whole-file validation. Preserve the bytes.
- Validate, store and return the filename as delivered by the standard parser
  after its sanitisation. A supplied path may be reduced by the parser or
  rejected with 422. The accepted filename is a UTF-8 basename of 1–255
  bytes without slash, backslash, control characters, `.` or `..` as complete
  names. Stream or spool to disk with a bound. Store using a generated,
  unique object key before committing metadata. Recheck authorisation and
  lifecycle at commit. Deletion commits removal of metadata and access
  immediately. The worker deletes the original object key and treats a
  missing object as success. Disclose unused objects left by failed
  commands or attempts. They have no automated cleanup.
- Serve the entire file with stored Content-Type and a Content-Disposition
  of `attachment`. Provide both `filename` and RFC 8187 `filename*`. In
  the quoted fallback, replace each scalar outside ASCII letters, digits,
  space, dot, hyphen and underscore with an underscore. For a fallback that
  is empty, whitespace-only, `.` or `..` after trimming ASCII spaces, use
  `attachment`. For `filename*`, use `UTF-8''` and UTF-8 bytes, retaining
  RFC 8187 attr-chars and percent-encoding the rest with uppercase hex.
  Attachment delivery has no redirect, nginx offload, malware scan,
  thumbnails or partial-content response.

## Reports and CSV

- Request inclusive dates in the captured organisation time zone, ordered
  and spanning at most 366 local calendar days. Omitted and null
  `projectId` have the same meaning. Validate the project under current work
  visibility when supplied. Require a lowercase UUIDv4 `Idempotency-Key`.
  Store it with the report, unique per organisation and requester
  membership. Compare normalised dates and project ID. Capture the current
  organisation time zone only on first acceptance. The same key and criteria
  return the current representation with status 200 and the same
  `Location`. Different criteria return 409 `idempotency_key_conflict`.
  A fresh key creates a new report. Serialise simultaneous uses of a key.
- Initial acceptance commits a `queued` report and one request activity
  record, then returns 202 and the report's polling URI in `Location`.
  The worker starts `running` and publishes `ready` or `failed`. Recheck
  current requester eligibility and apply current work visibility from
  the same generation snapshot. An inactive requester or a requester
  without `see_reports` fails with `requester_ineligible` without retry.
  A project that has become invisible contributes no rows. Other terminal
  generation failures use `generation_failed`. Keep `finishedAt` null
  until terminal, then set it once. Reports have no edit, cancel, retry,
  deletion or expiry operation.
- Each attempt has a 120-second limit. A stale or timed-out attempt cannot
  publish. Use a fresh object key per attempt and allow only the current
  attempt to publish it and commit the terminal state. A terminal
  notification, if eligible, commits in the same transaction and is
  unique per report. A lost enqueue may leave the report queued. The
  unloaded designated nonempty Small report is ready within 30 seconds.
- A visible report in any state except `ready` returns 409
  `report_not_ready` from the download route. Stream a ready report with
  Content-Type `text/csv; charset=utf-8` and Content-Disposition
  `attachment; filename="report-<reportId>.csv"`.

Generate one row per done task of a visible closed work order. The
closed time belongs to the interval from the beginning of the first
captured local day (inclusive) to the beginning of the local day after
the last (exclusive). Equivalently, the closed time converted to its
calendar date in the captured time zone falls in the inclusive date
range. Use current snapshot names and the local closed date as
`YYYY-MM-DD`. Use the empty cell for an absent assignee name. Include
matching archived work. Sort by numeric work order number ascending,
then numeric task position ascending, then task ID in ascending ASCII
byte order. All values and rows come from the same committed snapshot.
Whole-report generation by `COPY` is forbidden.

The exact header is

```csv
customer_name,project_name,work_order_number,work_order_title,work_order_closed_date,task_title,task_position,assignee_name,estimated_minutes,actual_minutes,estimated_value_minor,actual_value_minor,currency
```

Encode in UTF-8 without a BOM. Separate fields by comma and end **every**
row, including the header and final row, with the two bytes `0D 0A`
(CRLF). An empty report is exactly the header plus CRLF. Write numbers
as plain decimal integers and currency as the organisation's fixed code.
Prefix a text cell beginning with `=`, `+`, `-`, `@`, tab or CR with
one ASCII apostrophe before quoting. Quote exactly the cells containing
comma, double quote, CR or LF. Use double quotes and double every embedded
double quote. Preserve embedded CR and LF bytes in the source cell.
The result must match byte for byte for the same dataset and snapshot.

## Decision sources

- [Release spec](https://github.com/TLB-Labs/web-benchmark/issues/31)
- [Domain and permissions](https://github.com/TLB-Labs/web-benchmark/issues/11)
- [Authentication and isolation](https://github.com/TLB-Labs/web-benchmark/issues/12)
- [Canonical schema](https://github.com/TLB-Labs/web-benchmark/issues/13)
- [Jobs, files and reports](https://github.com/TLB-Labs/web-benchmark/issues/14)
- [Business API](https://github.com/TLB-Labs/web-benchmark/issues/15)
- [Runtime contract](https://github.com/TLB-Labs/web-benchmark/issues/17)
- [Compliance](https://github.com/TLB-Labs/web-benchmark/issues/22)
- [Worker recovery amendment](https://github.com/TLB-Labs/web-benchmark/issues/29)
