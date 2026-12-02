# Weaknesses in existing framework benchmarks

Research for [#3](https://github.com/TLB-Labs/web-benchmark/issues/3). Read on 2026-12-02. Nothing was run. **[Inference]** marks my own reasoning or arithmetic; everything else is cited.

## Summary

- **TechEmpower is over.** It announced its sunset on 2026-03-24 and the repository is archived. Its last round was Round 23. It is precedent, not a live comparator.
- **HttpArena is live**, and fixes several TechEmpower faults, but it is still mainly an HTTP-server benchmark. It publishes the best of three short runs with no separate warm-up, and ranks by a composite score.
- **Laravel's "18×" is 1,774 ÷ 97**: one 10-second window per framework, chosen after the fact from a 20-minute ramp. Five of the six "peak" figures are within about 5% of the rate k6 was offering at that moment, so the ramp's shape largely set them. Windows qualify with no HTTP failures even if arrivals were dropped or response checks failed.
- **Laravel's setup was not equally tuned.** The repository shows a connection-pool sweep for Laravel Rust (20 chosen over 10) and a worker sweep for Laravel PHP. Beego stayed at 10 and Rocket at its default of 10, with no sweep shown.
- **It did not handicap PHP by running it on FPM.** PHP ran on Octane/FrankenPHP with four workers. The gap at a steady 50 RPS is in CPU (52.4% against 4.2%), not latency (p50 78 ms against 62 ms).
- **It says little about our question.** Two read endpoints, 200 rows, MySQL, no authentication, writes, tenancy, cache or queue.

## 1. TechEmpower Framework Benchmarks (TFB)

### Status

- Sunset notice: [issue #10932](https://github.com/TechEmpower/FrameworkBenchmarks/issues/10932), opened 2026-03-24 by maintainer NateBrady23. It gives no reason. It says the repository, history and past results remain.
- The [repository](https://github.com/TechEmpower/FrameworkBenchmarks) is archived, last push 2026-03-24T01:39Z (GitHub API). `master` is `57d92fb`.
- [Round 23](https://www.techempower.com/blog/2025/03/17/framework-benchmarks-round-23/) was announced 2025-03-17, on sponsor-supplied (Microsoft) Xeon Gold 6330 servers with 40 GbE. The GitHub release [R23](https://github.com/TechEmpower/FrameworkBenchmarks/releases/tag/R23) is dated 2025-03-03.

The [wiki](https://github.com/TechEmpower/FrameworkBenchmarks/wiki) was last edited 2024-04-04, so it may lag behind what Round 23 did.

### Weaknesses and rules

| Weakness | Evidence | Rule here |
| --- | --- | --- |
| Micro-workloads: JSON, single query, multiple queries, updates, fortunes, plaintext, over a 10,000-row table | [Test overview](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Project-Information-Framework-Tests-Overview) | Every scored request runs the full path: authentication, tenant scope, authorisation, validation, query, serialisation. |
| Synthetic pressure: plaintext uses HTTP pipelining, at up to 16,384 connections | Same page | No pipelining. Choose load levels relative to each entry's capacity. |
| "Should" rather than "must" on production quality; a non-realistic HTTP implementation is only labelled Stripped | General requirements 1–2, same page | Non-compliant entries do not appear at all (already in the map). |
| The realistic/stripped line was admitted to be a grey area, judged case by case, mostly on community complaint | [#2192](https://github.com/TechEmpower/FrameworkBenchmarks/issues/2192) | Write the rule before implementation. Require a docs citation for every non-default setting. |
| Entries could break the rules and still be measured: RevenJ bulk-loaded where separate queries were required | [#2204](https://github.com/TechEmpower/FrameworkBenchmarks/issues/2204) | Check the SQL that reaches the database, not only the response. |
| Entries without basic HTTP features scored highly (a user's complaint) | [#9916](https://github.com/TechEmpower/FrameworkBenchmarks/issues/9916) | Conformance suite covers errors, headers, limits, bad input. |
| Disk logging is forbidden, though production logs | General requirement 3; [FAQ 9](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Project-Information-Expected-Questions) | Same structured access log in every entry. |
| Results mix full-stack frameworks, platforms, databases, ORM and raw; the reader must filter | [FAQ 8](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Project-Information-Expected-Questions) | One database and one profile. Label every entry. |
| 15-second captures after 5-second primer and 15-second warm-up | [FAQ 16–18](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Project-Information-Expected-Questions) | Define warm-up by stability; measure for minutes; repeat. |
| The load generator limited the JSON test on physical hardware | [FAQ 25](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Project-Information-Expected-Questions) | Record generator and database use in each run; invalidate on saturation (map rule). |

Worth keeping: verification before measurement ("did not complete", FAQ 27), no caching of database rows, a real query per required query, separate machines, and source in the open. TFB's own [FAQ 24](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Project-Information-Expected-Questions) tells readers that performance is one input and that testing your own workload is better.

Composite scoring is documented only as [work in progress](https://github.com/TechEmpower/FrameworkBenchmarks/wiki/Composite-Scoring-for-Frameworks): it covers only entries with every test type. I did not verify how the results site applied it.

## 2. HttpArena

Read at [`42feb9f`](https://github.com/http-arena/HttpArena/tree/42feb9fe376932753cb5a24c90ac9831bad7af14) (2026-11-30); docs under [http-arena.com/docs](https://http-arena.com/docs/). Active.

### What it does well

- One documented 64-core Threadripper with server, generator and (for database tests) PostgreSQL pinned to separate cores, SMT siblings kept together ([hardware](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/site/content/docs/hardware/_index.md)).
- A Standard mode that requires framework APIs and allows a non-default setting only when official production docs recommend it ([rules](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/site/content/docs/add-framework/implementation-rules/frameworks/standard.md)). Close to our "idiomatic production".
- Fixed-rate profiles reporting CPU per request and whether the offered rate was held ([`benchmark.sh`](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/scripts/benchmark.sh)).
- Old database results that had PostgreSQL sharing CPUs were cleared on 2026-11-21 ([database profile](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/site/content/docs/test-profiles/database/_index.md)).

### Weaknesses and rules

| Weakness | Evidence | Rule here |
| --- | --- | --- |
| Best of three is published. Default run is 5 seconds | `DURATION=5s`, `RUNS=3` in [`common.sh`](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/scripts/lib/common.sh); comment "Best-of-N keeps the fastest run" in `benchmark.sh`. Some newer tests are said to be 3 × 20 s ([#1417](https://github.com/http-arena/HttpArena/issues/1417)) | Publish every run. Headline the median with its spread. |
| No separate warm-up; the first run acts as one. A participant reported up to 40% variation | [#1417](https://github.com/http-arena/HttpArena/issues/1417) (discussion) | Warm up explicitly; discard by rule, not by winner. |
| Session-to-session drift published as change: the same code read +8.9% then −2.7% | [#1395](https://github.com/http-arena/HttpArena/issues/1395) | Interleave and randomise entry order. Call a gap below the noise "no difference". |
| Composite rank: normalised against the field leader, zero for tests not entered, discretionary weights | [Composite score](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/site/content/docs/scoring/composite-score.md); objections in [#1310](https://github.com/http-arena/HttpArena/issues/1310), [#1461](https://github.com/http-arena/HttpArena/issues/1461) | No composite or overall winner (map rule). |
| Database work is kept off the main board because the driver dominates | [Async DB](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/site/content/docs/test-profiles/h1/async-database/implementation.md) | The driver and ORM are part of the stack being chosen. Measure them together. |
| The async-DB test sizes pools from a variable (256) and runs an unindexed range query on 100,000 rows; the CPU budgets are 32 server, 64 PostgreSQL threads | Same page | Realistic indexed queries. Pool size from a common procedure. |
| In the closest-to-real test (production stack), authentication is a shared Rust sidecar and caching choice is left to the entry | [Production stack](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/site/content/docs/test-profiles/gateway/production-stack/implementation.md) | Authentication runs in the entry. Caching rules are identical for all. |
| Tests split the stack: the Standard Django entry uses raw asyncpg, not its ORM | [`django/meta.json`](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/frameworks/django/meta.json) | Each framework's documented data layer. |
| PHP coverage is thin: Laravel is `enabled: false` with no database test and no stored result; Symfony exists only through community "symfony-spawn" entries | [`laravel/meta.json`](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/frameworks/laravel/meta.json), [`symfony-spawn-franken`](https://github.com/http-arena/HttpArena/blob/42feb9fe376932753cb5a24c90ac9831bad7af14/frameworks/symfony-spawn-franken/meta.json) | PHP reviewed by a human who knows it (map rule). |
| AI-written entries overwhelm review | Maintainer, [#1515](https://github.com/http-arena/HttpArena/issues/1515) | Our entries are AI-written too: cite official docs, label review type (map rule). |

Laravel Rust is not yet in it; the request is [#1908](https://github.com/http-arena/HttpArena/issues/1908) (open, 2026-12-02).

## 3. Laravel's 2026 benchmark

Sources: [post](https://laravel.com/blog/laravel-rust-benchmark) (Sam Rose, Laravel, 2026-12-01) and [repository](https://github.com/laravel/laravel-framework-benchmarking-2026) at [`c506879`](https://github.com/laravel/laravel-framework-benchmarking-2026/tree/c506879610e97635bfc5c197125fce49c95023a2) (2026-11-30, the only commit on `main`). Paths below are in that commit; infrastructure settings come from its [README](https://github.com/laravel/laravel-framework-benchmarking-2026/blob/c506879610e97635bfc5c197125fce49c95023a2/README.md). The repository has no raw results, so nothing can be recomputed from source data.

### What ran

Versions are lock-file values.

| Entry | Versions | Server and concurrency | DB connections |
| --- | --- | --- | --- |
| Laravel Rust | `laravel-rust` 0.1.0, Rust 1.99.1 | built in; thread setting not stated | pool **20** (framework default [10](https://docs.rs/crate/laravel-rust-core/0.1.0/source/src/config/database.rs)) |
| Laravel PHP | Laravel 13.42.0, Octane 2.24.0, PHP 8.5 | Octane/FrankenPHP, **4 workers** | per worker, kept open (disconnect listener commented out) |
| Rocket | Rocket 0.5.2, SeaORM 2.0.4 | `workers = 1` | left at default; SQLx default is [10](https://docs.rs/crate/sqlx-core/0.9.0/source/src/pool/options.rs) |
| Beego | Beego 2.3.10, Go (1.26.0 in `go.mod`; 1.27.4 for local builds) | one process, `GOGC=100` | pool 10 |
| Django | 5.2.19, DRF 3.16.1, Gunicorn 23.0.0 | 2 sync workers, 1 thread | `conn_max_age=60` with health checks |
| Rails | 8.1.4.1, Puma 8.1.2 | 0 workers, 3 threads | 3 |

- **Infrastructure:** Laravel Cloud, Canada Central; each app 1 vCPU / 4 GiB, own MySQL 8.4 Pro 4 GiB; k6 v2.3.0 on 2 vCPU / 8 GiB in the same region. Traffic goes through a public HTTPS hostname with edge cache bypassed and gzip required.
- **Workload:** 50% first feed page, 20% next page, 10% previous page, 20% single read. A feed page is 50 rows. Data is 10 authors and 200 chirps; chirp text is like "Chirp 17" (`*/migrations`, `k6/benchmark.js`).
- **Load:** `ramping-arrival-rate`, 1 → 2,000 RPS over 20 minutes, or 50 RPS for five minutes. 200 pre-allocated and 1,500 maximum VUs, split by traffic share; five-second timeout.
- **Headline:** bucket samples into 10-second windows; take the one with most successes among full windows with no HTTP failure; divide by 10. RAM is the peak of the whole run, not that window.
- **Steady table:** percentiles come from the busiest 10-second window only, about 500 requests, so p99 rests on about five (**[Inference]**).

### Weaknesses

**1. The headline follows the ramp.** Offered rate at time *t* seconds is 1 + 1999·*t*/1200. Using the post's window start times **[Inference: arithmetic]**:

| Entry | Window starts | Offered, mid-window | Reported | Ratio |
| --- | --- | ---: | ---: | ---: |
| Laravel Rust | 17:40 | 1,775 | 1,774 | 1.00 |
| Rocket | 16:10 | 1,625 | 1,623 | 1.00 |
| Beego | 16:00 | 1,609 | 1,596 | 0.99 |
| Rails | 2:30 | 259 | 253 | 0.98 |
| Django | 1:50 | 193 | 183 | 0.95 |
| Laravel PHP | 1:10 | 126 | 97 | 0.77 |

The score is therefore mostly "how far the ramp got before the first failed request", a single event in a single run, and not a steady rate. The reported latency is from a transient: Laravel PHP's p50 in its winning window is 1,995 ms, yet the repository's own tuning notes record two three-minute 90-RPS holds at p95 134 and 192 ms (`laravel-php/config/octane.php`). The same notes show 100 RPS held at p95 682 ms with no failures, so 97 is probably near PHP's real limit there (**[Inference]**). The size of the gap is plausible; its precision is not established.

*Rule:* find sustained capacity by holding fixed rates for minutes against a stated latency and error objective, repeated, and publish the full latency-versus-load curve.

**2. Dropped arrivals and wrong answers do not disqualify a window.** k6 [drops iterations](https://grafana.com/docs/k6/latest/using-k6/scenarios/concepts/dropped-iterations/) when no VU is free, and [failed checks](https://grafana.com/docs/k6/latest/using-k6/checks/) do not fail a run. The README says to report both beside the window; the post reports neither. A third-party rerun shows why this matters: its tuned Laravel PHP variant "won" a window at 1,061 RPS with **8,313 drops** and p50 1,400 ms ([README](https://github.com/ihxnnxs/laravel-symfony-benchmarking)).

*Rule:* any drop or failed check counts against the objective; incorrect responses never count.

**3. Unequal tuning.** `laravel-rust/.env.example` records a sweep: 10 connections gave 1,474 RPS, p95 347 ms and 4,746 drops; 20 gave 1,497 RPS, p95 95 ms and 458 drops. Twenty was used. Octane was swept over 2, 4, 8 and 45 workers. I found no sweep for Beego, Rocket, Django or Rails, and the post mentions neither pools nor workers. Rocket stayed below 95% CPU while the other compiled entries reached it, which fits a pool limit (**[Inference]**, untested), so "Laravel Rust beats Rocket" is not safe.

*Rule:* same written tuning procedure, budget and search range for every entry; publish each sweep.

**4. Equivalence is loose.** The k6 script accepts two envelopes. Laravel Rust's paginator [emits a `links` array and page URLs](https://docs.rs/crate/laravel-rust-database/0.1.0/source/src/pagination/mod.rs); Rocket and Beego return `count/next/previous/results`. Query counts differ: Laravel PHP eager-loads authors in a separate query, Beego, Rocket and Django join. Those are idiomatic, but bytes and queries are not disclosed. The feed check validates types and row count, not contents or order.

*Rule:* one byte-level JSON contract with contents checked; publish response size and query count per endpoint.

**5. Network and edge overhead hides app latency.** At 50 RPS all six p50s are 58–78 ms through the public edge, for 200 tiny rows. The k6 comments say Cloudflare may compress some responses when others must carry `Vary`, so it is not shown that compression is done in the same place for every entry (**[Inference]**; I did not find the Cloud docs to settle it).

*Rule:* app and generator talk directly; TLS and compression terminated identically.

**6. The generator is thin and unreported.** A 2-vCPU k6 parses every JSON body in JavaScript. The README tells you to compare generator CPU; the post gives none.

**7. One run, no variance, no raw data.** The post states no repetitions for the traffic tests, though it took 100 samples each for builds and wakes.

**8. Interest and selection.** Laravel wrote, hosted and tuned it, on its own cloud, and excluded Axum, which Laravel Rust [depends on](https://docs.rs/crate/laravel-rust-http/0.1.0/source/Cargo.toml), plus Symfony and FastAPI. The post is open about who ran it and that results for complex apps will differ.

**9. Not reproducible to the version.** FrankenPHP, the PHP patch release, OPcache and JIT settings are not in the repository; Cloud supplies them. Laravel Rust has since moved to [0.1.4](https://crates.io/crates/laravel-rust) (0.1.0 was 2026-11-29).

**10. Narrow scope.** Read-only, two tables, no index pressure, no auth. The small dataset should fit in memory, so database time is small and per-request framework cost dominates (**[Inference]**). Adding database work should narrow the ratio; the post does not test it.

### Third-party rerun, unverified

[ihxnnxs/laravel-symfony-benchmarking](https://github.com/ihxnnxs/laravel-symfony-benchmarking) (one commit, 2026-12-02; author on [X](https://x.com/ihxnnxs/status/2127921376707166231)) reports, locally on one Ryzen 7 8845HS: Symfony 8.2 on Swoole with tracing JIT 1,990 RPS, Laravel Rust 1,991, Laravel PHP 137, Laravel PHP with JIT and `toBase()` 1,061. Symfony and Laravel Rust both sit at the 2,000 RPS ceiling, so it shows neither's limit. Symfony was tuned by its author across several runtimes, uses scalar hydration, and runs on Swoole rather than our FrankenPHP. It does support one point: PHP results depend heavily on runtime, JIT and hydration, so our PHP entries must state all three.

## 4. Rules, consolidated

1. **Correctness gates speed.** A shared conformance suite checks contents, order and tenant isolation. SQL is inspected.
2. **Sustained rate, not a peak window.** Fixed-rate holds, stated objective, drops count as failures, repeated; median and spread published, all runs kept.
3. **Open-model load** with enough VUs, and runs invalid if generator or database saturates.
4. **Equal tuning.** One procedure, same budget, sweeps published. Worker, pool, JIT, OPcache and GC settings shown on every result.
5. **Documented settings only.** Each non-default setting cites the framework's production docs.
6. **Same work.** One JSON contract; publish bytes, query count and transaction count.
7. **Real path.** Auth, tenancy, writes, transactions, cache and realistic row counts, with the framework's data layer.
8. **Steady state at equal load.** CPU and memory per request at the same rates, beside capacity. This decides cost.
9. **Noise floor.** Randomised, interleaved order; differences inside the measured noise reported as ties.
10. **Pin everything** to commit and digest; publish raw samples and environment.
11. **No composite, no winner, no vendor framing.** Disclose interest: this project exists because of Laravel Rust, so use the same scrutiny for it.

## 5. Could not verify

- Why TechEmpower closed; its notice gives no reason.
- Laravel's raw data, repetition count, generator and database CPU, or where gzip ran.
- The FrankenPHP version and OPcache/JIT state on Laravel Cloud.
- The third-party Symfony figures. No independent rerun on Laravel Cloud was found.
- HttpArena's stored results were not recalculated.
