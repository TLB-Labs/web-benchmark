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
those bindings for official evidence. Use the file SHA-256 of the committed
`wb freeze` receipt for `entries[].freeze.sha256`. The campaign and attempt
records carry the receipt digest, frozen configuration digest, selected
configuration ID, sweep ID and canonical sweep digest. Retain the matching
sweep directory with the tuning evidence. The Git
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

## Application compute estimates

Use a reviewed UTC price snapshot with `wb report --prices PATH`. The
[initial snapshot](prices/2026-12-03.json) records the 2026-12-03 verification
date at day precision, encoded as midnight UTC. It uses EC2 M7i Linux
On-Demand shared tenancy in Ohio and DigitalOcean Regular General Purpose
Droplets in NYC3, including the Droplet's bundled base SSD. Recheck both
provider sources for each official result publication and retain the
reviewed snapshot as an input to that edition. Repricing the same execution
creates another result publication. Reporting and verification read local
snapshot bytes.

The campaign plan records `--pilot-lowest`, the lowest qualifying baseline
sustainable throughput observed in the pilot. The executor fixes the high
reference rate to 80% of that value rounded down to a multiple of 10
arrivals/s. The summary identifies low, medium and high at 10, 50 and the
fixed high rate. If high coincides with another reference, both point to the
same conditions. A high rate below 10 arrivals/s after rounding is
unavailable. Baseline reference series need five determinate outcomes and at
least three passes.

The compute estimate uses only passing holds with eligible CPU and phase
memory evidence. The rolling window starts at each cgroup sample between
hold start and drain end and ends at the first sample at least 30 seconds
later within that interval. Divide the `cpu.stat usage_usec` delta by the
actual elapsed monotonic time. For equal maxima retain the earliest window.
The two window ordinals refer to the attempt's cgroup telemetry. A
`memory.peak` value is established during the phase if it exceeds the last
pre-hold peak or equals a `memory.current` sample during the phase. It
includes charged file cache. Missing evidence in any passing hold makes the
estimate unavailable.

Size one provider vCPU per busy benchmark logical CPU at 70% and memory at
80% utilisation. Take the independent maxima across passing holds, round
each requirement up and choose the cheapest fitting whole plan. Verify
rebuilds these inputs and the exact estimates from Parquet telemetry and the
price snapshot. Busy logical CPUs are numerator/denominator pairs. The
summary carries the input ranges, passing attempt IDs, measured allocation
and plans sized for individual passing holds. Costs are decimal USD strings
with half-up whole-dollar display values. Multiply the hourly rate by 730
hours and apply the DigitalOcean cap per VM before doubling for N+1. Each VM
in N+1 is sized for the full arrival rate. Cloud performance and failover
are unmeasured. Supporting-service resource use remains in the attempt
records.

For example, passing holds with a maximum of 1.5 busy logical CPUs and
4 GiB peak memory require 3 vCPUs and 5 GiB. The snapshot selects
`m7i.xlarge` and `g-4vcpu-16gb`. EC2 is $147.168 for one VM and $294.336
for N+1. DigitalOcean's hourly product is $136.875 and the $126 cap applies,
giving $126 and $252.

## Unranked deployment context

On the idle benchmark machine, use a clean checkout of the benchmark
commit, a private `WB_STATE_DIR` and the entry's staged artifacts. Run the
entry's `stage.py` first. The collector stages digest-pinned cloc, BuildKit
and local OCI bases before timing. If the state already holds a build for the
same inputs, the collector uses those exact deployed images for size and
cold starts. Otherwise it installs the last successful cold build's images
and prepares the Small snapshot through the normal runtime lifecycle. For
an official campaign, retain and use the same build receipt and archives.

```sh
uv run --locked --project platform wb collect deployment \
  implementations/go/entries/net-http/entry.yaml \
  --output "$deployment/go-net-http.json"
uv run --locked --project platform wb report \
  --campaign "$campaign" --output "$report" --prices "$prices" \
  --deployment "$deployment/go-net-http.json"
```

Repeat `--deployment` for each entry. Official result publications require
the prescribed counts for the roster and OCI
digests matching the measured baseline. `--builds` and `--starts` permit
reduced diagnostics. The
[deployment evidence schema](src/wb/schemas/results/deployment-v1.schema.json)
covers the inventory and attempt records in `deployment.json`. Verification
recomputes unranked summaries from the retained records.

| Metric | Collection rule |
|---|---|
| Maintained source and authored configuration lines | cloc 2.10 counts physical code lines per tracked file with uniqueness suppression disabled. Use the entry manifest's maintained, migration, configuration and shared lists. Count listed scaffold and mixed production/test files in full. Keep shared paths once per entry and use their retained path and SHA-256 to count them once in the implementation total. Exclude shared platform files, test-only and generated files outside the reviewed lists, dependency manifests, locks and the entry manifest. Use cloc's shell comment rules for Caddyfile and `.dockerignore` and INI rules for FPM `.conf`. |
| Composer dependencies | Count the production `packages` in `composer.lock` once by package, version and source reference. The direct set is root `require` plus the selected locked provider for any virtual requirement. |
| Cargo dependencies | Use the pinned Cargo against the staged crate sources and locked Linux amd64 graph. Start from the production root with the Dockerfile's default feature selection and traverse normal edges, including normal-edge proc macros. Exclude separate build and development edges. |
| Go dependencies | Use read-only `go list -deps` from the shipping command with its build tags, CGO disabled and the staged module proxy. Count distinct reachable external modules by path, version and source, retaining replacements. Imports from the entry's own module identify direct dependencies. |
| Python dependencies | Count distributions in the hashed Linux amd64 production lock. The corresponding production requirements file identifies direct distributions, including roots selected with extras. Keep wheel SHA-256 in the inventory. |
| Compressed OCI image sizes | Sum compressed layer descriptors in the deployed linux/amd64 manifests, including nginx and bases. Deduplicate equal layer digests across images for the entry total. Exclude OCI metadata, builder-only layers, volumes and services. |
| Cold builds | Three serial repetitions on group 0 with SMT and no builder memory cap. Each uses a fresh private BuildKit instance and empty build, package and compiler caches. Digest-verified staged OCI bases resolve locally. The timer includes local base import and excludes builder bootstrap, image loading and snapshot preparation. When an entry has multiple production targets, the serial exports share only that repetition's builder. |
| Cold starts | Ten fresh baseline starts with services and the restored Small fixture ready and the entry containers pre-created. Preserve the host page cache and use the same restore procedure for every repetition. Start the clock before the first start request. Probe the authenticated visible work order GET through nginx with a 100 ms minimum interval, one outstanding request, five-second timeout and 60-second deadline. Count the first full correct 200. Record crashes and timeouts and retain per-probe monotonic offsets. |

Report exact nanosecond durations and the median and min–max of successful
attempts alongside failures. Published context metrics carry no ranks.

## Static results site

Assemble the site from the repository root and serve the output directory over
HTTP. The browser uses ordinary static files, including on a host that serves
the site from a subdirectory.

```sh
uv run --locked --project platform python platform/scripts/assemble-site.py \
  --registry publications --output "$site_output"
python3 -m http.server --bind 127.0.0.1 --directory "$site_output" 8000
```

Use a new output directory. Pass `--assets "$release_assets"` for local
publications. The assembler checks staged asset sizes and SHA-256 against the
publication manifest. For GitHub-backed editions it stages browser-readable
records with the site and leaves bulk evidence at the immutable release
locators. For local editions it copies all release assets. For withdrawn
editions the assembler retains only the catalog entry and annotations.

The assembled catalog adds a `site` object with the current inventory and the
Git commit used for its source links. Inventory pins come from tracked entry
manifests at that commit. Publication manifests, summaries and evidence retain
their original bytes. Use `--source-url` for commit-pinned links to a GitHub
fork. Upload the assembled directory as-is when preparing a static host.

To preview synthetic evidence generated through the real publication pipeline
from a clean checkout:

```sh
uv run --locked --project platform python platform/tests/test_results_site.py "$preview_output"
python3 -m http.server --bind 127.0.0.1 --directory "$preview_output/web" 8000
```

The [comparison vectors](tests/fixtures/comparison-vectors.json) cover closed
and one-sided capacity brackets, observed p95 range division, decimal
rounding and the strict tie threshold. The Python tests check the endpoints
with decimal arithmetic and the ties with the v1 analysis function. The
platform CI job also runs `node --test site/*.test.mjs` using Node’s
built-in runner. `wb verify` recomputes the published inputs to these
comparisons from the retained evidence.
