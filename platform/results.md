# Result publications v1

Run reporting and publication off the benchmark machine from a clean
checkout of the analysis commit. Copy the private
campaign directory after the executor stops, retaining its SQLite ledger,
sealed plans, native traces and session directories. Put bulk assets and
scratch space on the evidence disk. The result publication uses CC0-1.0.

## Report and publish

```sh
uv run --locked --project platform wb report \
  --campaign "$campaign" --output "$report" --prices "$prices"
uv run --locked --project platform wb publish \
  --report "$report" --gates "$gates" --id "$edition" \
  --registry publications --local-release "$release_assets"
```

`report` accepts incomplete campaigns for inspection and records skips,
interrupted and replaced attempts, and missing phase coverage. A publication
requires a completed campaign. The report receipt, `report.json`, gives the
execution SHA-256 for the official run receipt. The execution digest binds the
campaign, block and condition records and the finalized attempt evidence
digests. It excludes the analysis commit so that separate editions can cite
the same execution. The prices input follows the
[prices schema](src/wb/schemas/results/prices-v1.schema.json).
It is required for an official result publication.

Use the [gates schema](src/wb/schemas/results/gates-v1.schema.json) for the v1
operator receipt. It carries four bindings.

| Field | Evidence to supply |
|---|---|
| `campaignId`, `campaignCommit`, `datasetManifestSha256` | The execution and exact official dataset selection from `campaign.json` |
| `officialRun` | The official run verdict, checksum of its retained attestation, and the `executionSha256` from `report.json` |
| `entries[].review`, `entries[].freeze` | The SHA-256 of the passed review and frozen configuration receipts, with their Git commits where available |
| `entries[].qualification` | The exact retained qualifying Small attempt and checksums from the campaign record, including the official dataset selection checksum when present |

Each entry and allocation must have a receipt. Copy the exact entry revision,
reviewed input and configuration digests from its qualification. The Git
entry review scope and the attempt's measured configuration must agree with
those bindings for official evidence. These are operator attestations covering
the evidence produced by reviews, tuning freeze and official run. The Git
history of the registry establishes who accepted them. Verification checks
their agreement with the publication and its retained inputs. For synthetic
evidence both verdicts use `synthetic` and the target is local.

Git tracks `publications/manifests/<edition>.json`, `publications/catalog.json`
and `publications/corrections.jsonl`. Commit the manifest and regenerated
catalog after publication succeeds. Bulk evidence lives in release assets.
Each asset descriptor names its immutable locator, role, format version,
length and SHA-256. The maximum asset size is 1 GiB. Assets are assigned in
filename order to numbered releases at 999 assets per release.

For an official GitHub upload, enable repository immutable releases and
prepare tagged drafts named `wb-results-<edition>-001`,
`wb-results-<edition>-002` and so on, pointing at the analysis commit.
Replace `--local-release "$release_assets"` with
`--github-release OWNER/REPO --backup "$backup"`.
The operator needs permission to read the immutable-releases setting and
publish the drafts. The command saves and verifies a separate backup, then
checks draft assets by downloading their bytes before making the releases
public. It checks the immutable state and remote bytes before updating the
Git registry. A matching draft resumes without clobbering assets and a
completed edition with the same manifest can be verified again. Keep the
backup on separate storage. [GitHub immutable releases](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository?tool=cli)

Append a correction with
`wb publish --registry publications --append-correction "$correction"`.
The [correction schema](src/wb/schemas/results/correction-v1.schema.json)
covers holds, lift-hold, supersession, invalidation and withdrawal. A hold
takes effect in the current catalog and prevents new publications for
matching entry and allocation scopes. Lifting a hold references its
correction ID. Supersession points to another published edition. Keep
earlier manifests and assets and use a new edition ID for changed evidence,
reanalysis or repricing. Withdrawal removes the summary from the current
catalog. For secret-related withdrawal, coordinate removal of the affected
release with the host and publish a safe replacement under a new ID.

## Field dictionary

The [JSON schemas](src/wb/schemas/results/) use JSON Schema Draft 2020-12.
Each record file holds a UTF-8 JSON array.

| Record | Identity and fields |
|---|---|
| Campaign | Stable executor ID, profile and protocol, benchmark, harness and analysis commits, dataset lineage, entry manifests and pins, qualifying references and ordered block IDs |
| Block | Campaign and block ID, workload seed, seeded entry order, condition IDs and applicable generator, legal-stock and effective ceilings. Block 0 covers search and uses the first scored block's seed |
| Condition | Campaign and schedule ID, block, entry, allocation, workload and dataset revisions, exact offered rate in arrivals/s, planned order, skip reason and attempt IDs |
| Attempt | Campaign and attempt ID, condition and optional replacement link, actual order, session, UTC times, evidence digest, classification and metric eligibility, plan, projected configuration, queue, runtime and sizing evidence |
| Phase | Attempt and phase ID, ordinal, arrival schedule, wall-clock anchors, counts, coverage, per-operation and early/late foreground evidence. Restore, drain and teardown have separate phase records |

Each Parquet shard is independently readable and uses Zstandard page
compression and Parquet page checksums. Filenames include the execution group
and table. The attempt index maps each attempt to its plan, outcome,
telemetry and queue shards. Descriptors give row counts and first and last
ordinals, which need not be contiguous for slot outcomes. If several
execution groups share a sealed plan, the plan is written once under the
first referencing group.

| Table | Keys and units |
|---|---|
| `slot-plans` | Sealed plan SHA-256, phase and zero-based slot ordinal. The schedule in `plans.json` determines the due time. Operation, actor, target and guarded parameters are typed synthetic references. The versioned `inputs` JSON object holds projected parameters and checks. The sealed plan hash pins the payload templates and fixture input deltas, including inputs omitted by redaction |
| `slot-outcomes` | Attempt ID, phase and slot ordinal. Due, dispatch, send, full response and iteration completion are integer microseconds (`*US`) with the integer nanosecond remainder (`*NSRemainder`). Missing timestamp fields are null. There are explicit VU and deadline drop rows. Every planned ordinal with no outcome row is unobserved. `observed` records whether the check ran and `flags` records its result |
| `telemetry` | Attempt and ordinal, cgroup or service kind, Unix UTC nanoseconds and cgroup microseconds relative to the first cgroup sample. Versioned `values` JSON holds named counters with their native units. No device names or boot IDs are exported |
| `queue-events` | Attempt and ordinal, depth by job kind, committed effects, observed job latency in nanoseconds, or first observed file absence. Slot-specific rows include their originating phase and slot ordinal. Queue depth samples carry Unix UTC nanoseconds |

Raw bodies, credentials, fixtures' bearer values and digests, signed URLs,
private host identifiers, application data rows and server logs stay in the
private campaign and runtime state. The projected public evidence is
sufficient to reconstruct the plan from the pinned dataset and planner.
Physical snapshot and image digests identify the originals. Rebuilt
snapshots have their own identity. If pinned artifacts are unavailable,
execution replay stops with a missing or mismatched input.

The summary uses nearest-rank percentiles. An incorrect or missing response
counts as infinite scheduled-to-completion latency for the hold objective.
References carry sample counts, attempted and included IDs, medians and
min–max. A capacity rate needs five determinate outcomes with at least three
passes. An open bound carries its reason. For reference ties v1 measures
relative difference from the smaller positive median. Pricing uses a
730-hour month and yields the exact monthly estimate plus a whole-dollar
display value. It uses eligible passing holds only and exposes any missing
coverage.

## Verify and replay

From a separate checkout, install the locked platform toolchain. Verify
with a Git manifest and the downloaded assets, or omit `--assets` for a
GitHub-backed manifest. `--scratch` can select an evidence disk for
downloaded shards.

```sh
uv run --locked --project platform wb verify \
  --manifest "$manifest" --assets "$release_assets" --scratch "$scratch"
uv run --locked --project platform wb replay \
  --manifest "$manifest" --assets "$release_assets" --attempt "$attempt" \
  --dataset "$dataset_bundle" --output "$replay_directory" --prepare-only
```

Verification checks digests, schemas, identity links, coverage and
classifier eligibility. It recomputes the foreground and report summaries.
Replay requires a clean checkout of the manifest's harness commit and a
portable dataset bundle with the pinned digest. `--prepare-only` rebuilds
the sealed workload and matches every projected plan slot without starting
an entry.

For execution, use a private `WB_STATE_DIR` with the pinned OCI images and a
prepared snapshot for the entry, allocation and dataset revision. Replace
`--prepare-only` with `--k6-tools "$k6_tools"`. The command starts a fresh
runtime, issues new harness tokens, runs one sealed workload through nginx,
reconciles effects and tears down its own runtime. It keeps the resulting
evidence under a new attempt ID linked to the original. The replay record
labels this as an execution replay. An execution replay with official run
status requires separate official run evidence and the measurement protocol.
