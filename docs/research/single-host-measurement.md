# Load generation and measurement on a single host

Research for [#4](https://github.com/TLB-Labs/web-benchmark/issues/4), 2026-12-02. Nothing was installed or changed, and **no load test was run**. Labels: **[host]** = read-only observation of the benchmark machine on this date; **[inference]** = conclusion drawn from cited sources; **[proposal]** = a judgement for the decision tickets. Kernel citations are tag `v7.0`; the host runs Ubuntu's `7.0.0-44-generic`, whose patches were not compared.

## Summary

1. **Use k6 v2.4.0 as the main generator, with constant-arrival-rate scenarios.** Cross-check simple endpoints with oha v1.17.0.
2. **k6's open model is not complete protection.** It times a request from when it is sent, not when it was due. A run is valid only if `dropped_iterations` is zero, lateness is small and the generator has CPU to spare.
3. **k6 is expensive, and its cost here is unknown.** Grafana's published figures work out at about 370–740 µs of vCPU per request on old hardware. It may saturate before the fastest entries do, so calibrate first.
4. **The two L3 groups are not equal.** Group 0 is logical CPUs 0–5,12–17; group 1 is 6–11,18–23. Group 0 read about 5.63 GHz and group 1 about 5.39 GHz. Never swap groups between entries.
5. **A cpuset keeps the application in; it does not keep others out.** Timers, interrupts and the desktop need moving or stopping.
6. **Cap cores with cpusets of whole physical cores, not CPU quota.**
7. **Take CPU time from cgroup `cpu.stat` deltas.** On this kernel interrupt time is not split out, so the figure includes some loopback network work.
8. **Use cgroup totals for PostgreSQL CPU, `pg_stat_statements` for query counts and times.**
9. **Make the unit of repetition a fresh, independent run.** Proposed: 10 per cell, randomised blocks, medians with intervals.

## 1. Load models and coordinated omission

- In a closed model a new iteration starts only when the last finishes, so a slow target reduces its own load; k6's docs call this coordinated omission. In an open model arrivals are independent of completions. <https://grafana.com/docs/k6/v2.3.x/using-k6/scenarios/concepts/open-vs-closed/>
- Schroeder et al. (NSDI 2006) report "a vast difference in behavior between open and closed models", with "partly open" models in between. <https://www.usenix.org/legacy/event/nsdi06/tech/full_papers/schroeder/schroeder_html/index.html>
- wrk2's author describes the fix: measure from when a request should have been sent. <https://github.com/giltene/wrk2/blob/master/README.md>

**What k6 v2.4.0 does (read from source).** The constant-arrival-rate executor computes each start from a fixed schedule. If no virtual user (VU) is free it records a dropped iteration and says it will not "try to recover it". <https://github.com/grafana/k6/blob/v2.4.0/lib/executor/constant_arrival_rate.go>
`http_req_duration` is sending + waiting + receiving, excluding DNS and connection time. <https://grafana.com/docs/k6/v2.3.x/using-k6/metrics/reference/> Its `Trail` struct keeps `Blocked` ("waiting to acquire a connection") separate. <https://github.com/grafana/k6/blob/v2.4.0/lib/netext/httpext/tracer.go>

Therefore **[inference]**: a delay inside k6 between the due time and the send is not in `http_req_duration`. Nor are requests that were never sent. Two mitigations:

- Report `http_req_blocked + http_req_duration`, and treat any dropped iteration as invalidating the run.
- Record lateness. `exec.scenario.startTime` (milliseconds) and the zero-based `iterationInTest` are available to scripts. <https://grafana.com/docs/k6/v2.4.x/javascript-api/k6-execution/> Due time is `startTime + iterationInTest × period`. This is valid only with no drops, in a single k6 process and at one-iteration-per-arrival; it has about 1 ms resolution and assumes indices follow start order. Prototype it.

`maxVUs` is discouraged because allocating VUs mid-test "can overload the load generator and skew results"; preallocate instead. <https://grafana.com/docs/k6/v2.3.x/using-k6/scenarios/concepts/arrival-rate-vu-allocation/>

**[proposal]** Use three load types:

1. **Fixed arrival rates**, identical for every entry: the main latency result.
2. **A step search** for the highest rate that meets the latency and error limits: the capacity result.
3. **Optional closed-model saturation**, for throughput only, never for latency claims.

A multi-step user flow is one open arrival but a closed chain inside, so it is "partly open".

## 2. Load generators

Versions and dates are from each project's GitHub releases or commits API on 2026-12-02.

| Tool | Version, date | Model and correction | Raw data | Fit |
|---|---|---|---|---|
| k6 | [v2.4.0](https://github.com/grafana/k6/releases/tag/v2.4.0), 2026-11-12 | Open and closed; no correction for late sends (§1) | Every sample, JSON or CSV | Main |
| oha | [v1.17.0](https://github.com/hatoo/oha/blob/v1.17.0/README.md), 2026-11-14 | Closed with a rate limit; `--latency-correction` with `-q` | Per-request CSV or SQLite | Cross-check |
| vegeta | [v12.13.0](https://github.com/tsenart/vegeta/blob/v12.13.0/lib/attack.go), 2025-10-31 | Constant rate; latency starts in `hit()`, after scheduling | Per-request gob, JSON, CSV | Alternative cross-check |
| wrk2 | [last commit 2019-09-24](https://github.com/giltene/wrk2) | Constant throughput, corrected | Histogram | Unmaintained |
| wrk | [4.2.0; last commit 2021-02-07](https://github.com/wg/wrk) | Closed | Summary | Saturation only |

Also seen, not studied further: [Goose 0.19.2](https://github.com/tag1consulting/goose/blob/0.19.2/src/docs/goose-book/src/coordinated-omission/overview.md) (user loops; its off-by-default mitigation adds synthetic samples), [Gatling 3.16.1](https://docs.gatling.io/concepts/injection/) (open injection profiles) and [Locust 2.48.0](https://github.com/locustio/locust/blob/2.48.0/docs/increasing-request-rate.rst) (docs advise distributing to use several cores).

oha's CSV holds only *successful* requests, so count failures elsewhere. <https://github.com/hatoo/oha/blob/v1.17.0/src/printer.rs> Its SQLite table stores both the actual start and `start_latency_correction`. <https://github.com/hatoo/oha/blob/v1.17.0/src/db.rs> With `-z`, use `-w` so requests in flight at the deadline are not aborted.

**Not found:** independent, current CPU-per-request comparisons.

### k6 CPU cost

Grafana publishes v0.42.0 results only (repository last pushed 2023-10-13). <https://github.com/grafana/k6-benchmarks/tree/master/results/v0.42.0> Dividing its average CPU by its *maximum* RPS gives a rough cost:

| Script, machine | CPU avg / RPS max | µs vCPU per request |
|---|---|---|
| website.js, m5.large | 1.20 / 3,230 | 372 |
| website.js, m5.4xlarge | 7.10 / 19,160 | 371 |
| website.js, m5.24xlarge | 44.43 / 59,707 | 744 |
| RPS-optimized.js, m5.24xlarge | 72.03 / 161,652 | 446 |

These are old-version, cloud-vCPU figures; mixing an average with a maximum biases them low. At 372–744 µs, two physical cores (four logical CPUs at 80%, 3.2 CPU-seconds per second) would carry about **4,300–8,600 requests/s**. Zen 5 cost is unmeasured.

Grafana's guidance: keep k6 at or below 80% CPU; disable swap; limit checks, groups and custom metrics; use `discardResponseBodies`; expect 1–5 MB per VU for simple tests. <https://grafana.com/docs/k6/v2.3.x/testing-guides/running-large-tests/> (The host has 8 GB of swap enabled [host].) Discarding bodies conflicts with "incorrect responses never count": **[proposal]** check status and a sampled body in timed runs, and prove full correctness in a separate conformance pass.

### k6 raw data

- JSON and CSV outputs emit each sample with its time, value and tags; both gzip. CSV defaults to whole-second timestamps, so set `K6_CSV_TIME_FORMAT=unix_nano`. <https://grafana.com/docs/k6/v2.3.x/results-output/real-time/json/> <https://grafana.com/docs/k6/v2.3.x/results-output/real-time/csv/>
- A Trend keeps every value in a slice and interpolates percentiles, so summary percentiles are exact but memory grows with the run. <https://github.com/grafana/k6/blob/v2.4.0/metrics/sink.go>
- Each request produces several samples, so raw files are large and cost generator CPU **[inference]**. Calibrate that cost; trim tags rather than dropping raw data.

## 3. CPU layout

**[host]** `lscpu -e`: L3 instance 0 = CPUs 0–5 and SMT siblings 12–17; instance 1 = 6–11 and 18–23. One NUMA node, 64 MiB L3 in two instances.

**Docker's role.** `--cpuset-cpus` limits which CPUs a container may use. <https://docs.docker.com/engine/containers/resource_constraints/> The kernel documents `cpuset.cpus` as the CPUs requested for tasks *in that cgroup*. Only a cpuset *partition* excludes others: "Other cgroups outside of that partition cannot use any CPUs in that set." An `isolated` partition turns off scheduler load balancing, which is wrong for a multi-threaded server unless each thread is pinned; `root` is the candidate. <https://github.com/torvalds/linux/blob/v7.0/Documentation/admin-guide/cgroup-v2.rst>

**[host]** Docker and Podman are not installed (apt candidates: docker.io 29.1.3, podman 5.7.0). systemd is 259. `AllowedCPUs=` exists since v244, but `CPUSetPartition=` only since v261. <https://www.freedesktop.org/software/systemd/man/latest/systemd.resource-control.html> So on this host either write `cpuset.cpus.partition` directly or restrict `system.slice`, `user.slice` and `init.scope` with `AllowedCPUs=` (simpler; kernel threads and interrupts are unaffected **[inference]**). Kernel docs mark `isolcpus=` deprecated in favour of cpusets. <https://github.com/torvalds/linux/blob/v7.0/Documentation/admin-guide/kernel-parameters.txt>

**Suggested support-group split [proposal]** (group 1 as an example): PostgreSQL 6–8,18–20; k6 9–10,21–22; Redis, storage, probes and OS housekeeping 11,23. Separate pinning shows which one saturated.

**Core scaling.** Cap with cpusets of whole cores plus both siblings (for example 1, 2, 4 and 6 cores). `cpu.max` allots quota per 100 ms period by default and throttled threads stop until the next period. <https://github.com/torvalds/linux/blob/v7.0/Documentation/scheduler/sched-bwc.rst> Runtimes also read the two differently: Go 1.25 sets GOMAXPROCS from cgroup quota as well as CPU count. <https://go.dev/doc/go1.25#container-aware-gomaxprocs> Check each stack's worker default against the cap.

**SMT.** On **[host]**. Keep it on, and give each entry both siblings. Sharing a core between application and support would let one slow the other **[inference]**. The effect on this CPU is unsourced.

**L3.** Separate groups stop the support load from competing for the application's L3 **[inference]**, but not for DRAM bandwidth, the I/O die, package power or PCIe.

## 4. Frequency, boost and thermals

- AMD lists base 4.4 GHz, boost up to 5.6 GHz, TDP 120 W. <https://www.amd.com/en/products/processors/desktops/ryzen/9000-series/amd-ryzen-9-9900x.html>
- **[host]** `amd-pstate-epp` driver, status `active`, governor and EPP `performance`, boost on. In active mode the firmware, guided by an energy hint, sets frequency from workload, power and thermals; software does not set it. <https://github.com/torvalds/linux/blob/v7.0/Documentation/admin-guide/pm/amd-pstate.rst>
- **[host]** Near-idle readings: group 0 about 5.61–5.65 GHz, group 1 about 5.29–5.40 GHz. Preferred-core ranks: 196–216 versus 166–191. That is about a 4% difference, and firmware ranking "can dynamically change based on the workload, platform conditions, thermals and ageing" (same source). Load frequencies were not measured.
- Both groups share package power **[inference]**, so a busy PostgreSQL can slow the application.

**[proposal]** Fix boost on or off for the whole project. Boost off caps cores at base frequency, per the same amd-pstate page, and probably reduces variation. Prefer boost **on** for headline results, subject to a pilot comparing between-run spread. Record `scaling_cur_freq`, Tctl, Tccd1/2 (exposed by k10temp **[host]**) and the preferred-core ranks for each run; warm the package to a steady temperature; randomise entry order.

## 5. Desktop and interrupt noise

**[host]** A graphical session, desktop applications, power-profiles-daemon and unattended-upgrades are active, plus apt, snap, man-db and fstrim timers. The "otherwise idle machine" must be created.

**[proposal]** Before an official run: boot to `multi-user.target`, pause update and maintenance timers, quit user sessions, pin the rest to housekeeping CPUs, and record the process and unit list.

Interrupts: irqbalance is not installed **[host]**; if added, it honours `IRQBALANCE_BANNED_CPULIST`. <https://github.com/Irqbalance/irqbalance/blob/master/irqbalance.1> **[host]** NVMe queue interrupts are spread over all CPUs, and busy ones include CPUs in group 0. Keep storage and PostgreSQL on group 1.

Linux pressure stall files (`cpu.pressure`, `memory.pressure`, `io.pressure`) exist per cgroup (cgroup-v2 docs) and PSI is enabled **[host]**. Use them as starvation evidence.

## 6. Loopback networking

- `loopback_xmit` hands the packet to `__netif_rx`. <https://github.com/torvalds/linux/blob/v7.0/drivers/net/loopback.c> Without RPS, `netif_rx_internal` queues it to the *sending* CPU's backlog. <https://github.com/torvalds/linux/blob/v7.0/net/core/dev.c> So receive-side protocol work begins on the sender's CPU **[inference]**: the application pays some of the cost of delivering its responses, and k6 pays some for requests.
- No NIC or wire is involved, so latency is a lower bound **[inference]**.
- Docker host networking avoids NAT and the userland proxy. <https://docs.docker.com/engine/network/drivers/host/> **[proposal]** Use one mode for every entry.
- Default ephemeral ports are 32768–60999 (28,232 ports); `tcp_tw_reuse` defaults to 2, loopback only. <https://github.com/torvalds/linux/blob/v7.0/Documentation/networking/ip-sysctl.rst> Both are at default **[host]**, so k6's advice to set `tcp_tw_reuse=1` is unnecessary on loopback. Use keep-alive.

## 7. Per-container CPU and memory

- `cpu.stat` gives `usage_usec`, `user_usec`, `system_usec`, and throttling counts when the controller is on (cgroup-v2 docs). The efficiency metric is its delta over the window divided by successful requests.
- **[host]** `CONFIG_IRQ_TIME_ACCOUNTING` is not set. The kernel removes interrupt time from task clocks only under that option. <https://github.com/torvalds/linux/blob/v7.0/kernel/sched/core.c> So interrupt work, including loopback softirq, stays in the running task's total, except work deferred to ksoftirqd **[inference]**. `usage_usec` is the reliable figure; the user/system split is a scaled estimate (`cputime_adjust`). <https://github.com/torvalds/linux/blob/v7.0/kernel/cgroup/rstat.c>
- Memory: `memory.current` is all charged memory, `memory.peak` is the high-water mark, and `memory.stat` splits `anon` (process memory) from `file` (cache). A write to `memory.peak` resets it only for later reads through the same file descriptor, so a fresh container per run is simpler (cgroup-v2 docs). The Docker CLI subtracts `inactive_file` from its figure. <https://docs.docker.com/reference/cli/docker/container/stats/> **[proposal]** Sample the cgroup files once a second, not `docker stats`; report idle, median and peak.
- Include *every* container an entry needs (nginx, workers, schedulers) in its total. Shared page cache is charged to the cgroup that first touches it, so start from a fixed cache state.

## 8. PostgreSQL accounting

Ubuntu's candidate is PostgreSQL 18.6 **[host]**; the docs read were the 18 branch.

| Need | Source | Limit |
|---|---|---|
| Total database CPU | Container `cpu.stat` | Includes checkpoint, WAL and autovacuum work |
| Calls, rows, blocks, WAL bytes, time per statement | [`pg_stat_statements`](https://www.postgresql.org/docs/18/pgstatstatements.html) | Elapsed, not CPU; needs preload and restart |
| CPU per statement | [`pg_stat_kcache`](https://github.com/powa-team/pg_stat_kcache) 2.3.2 (Ubuntu candidate 2.3.1-1 [host]) | Third-party; `getrusage` based |
| I/O time | [`track_io_timing`](https://www.postgresql.org/docs/18/runtime-config-statistics.html), `pg_stat_io` | Off by default; clock overhead; test with `pg_test_timing` |

- `track_planning` "may incur a noticeable performance penalty" under concurrent identical queries; leave it off. Watch `dealloc` in `pg_stat_statements_info`: many distinct statements evict entries.
- Cumulative statistics are flushed by each backend no more than once a second, and views are cached within a transaction. <https://www.postgresql.org/docs/18/monitoring-stats.html> Wait, then read in a new transaction.
- **[proposal]** Official timed runs: `pg_stat_statements` on for every entry, identically; kcache and planning off. Use a separate diagnostic run for kcache, and measure the overhead of each once.
- Reset statistics at the window start. Restore the same data directory and run `VACUUM ANALYZE` and a checkpoint before each run; fix checkpoint settings in the spec.
- **Database-limited rule:** flag if the database container exceeds a set share of its cpuset or its CPU pressure stays high while the application has idle CPU. Pick thresholds from calibration.

## 9. Repetition and variance

- Changing an innocuous part of the setup can produce wrong conclusions (Mytkowicz et al.). <https://users.cs.northwestern.edu/~robby/courses/322-2013-spring/mytkowicz-wrong-data.pdf>
- Kalibera and Jones: repeat most where uncertainty arises (builds, executions or iterations), and report effect sizes with confidence intervals. <https://kar.kent.ac.uk/33611/>
- Barrett et al.: at most 43.5% of VM/benchmark pairs consistently reached a steady state of peak performance. Do not assume warm-up ends; check it. <https://arxiv.org/abs/1602.00602>

**[proposal]**

- One *run* = fresh containers, restored database, warm-up, steady window, teardown.
- Blocks: each block runs every entry once in random order, with a recorded seed. Compare entries within blocks.
- Size: **10 runs per cell** to start. For n = 10 independent runs, the 2nd and 9th ordered values bound the population median with 97.9% coverage; for n = 5 the full range gives only 93.75% (binomial arithmetic). Use a pilot to raise or lower n by required precision.
- Steady state: discard a fixed warm-up, then reject runs with a trend in latency or throughput across thirds of the window.
- Report median, minimum, maximum, the interval and every run. Show paired ratios with bootstrap intervals; call a difference only when its interval excludes 1 *and* exceeds a preset practical margin (decide it with the first reader).
- Report p50, p95, p99 and maximum; p99.9 only with enough requests. Never average percentiles across runs.
- Rules for discarding runs are written before the first official run; discarded runs are published with the reason.
- Run a repeated **A/A test** (same image under two labels). Its spread is the smallest claim the project can make.

## 10. Calibrate before locking rates

A prototype should measure, on this host: k6 CPU per request and its ceiling on two cores; the cost of raw output and checks; the lateness method; k6 versus oha at one rate; A/A spread with boost on and off; both groups' frequencies under load; bridge versus host networking; and `pg_stat_statements` overhead.

## Not verified

- Any throughput, latency or overhead on this machine; all host facts are idle-state readings.
- Whether a Docker container can be placed in a hand-made `root` partition while using the systemd cgroup driver.
- Per-tool CPU cost other than k6's old results.
- The full Mytkowicz, Barrett and Kalibera papers: only the abstract, or the opening pages, were read.
- k6 documentation was read in its v2.3.x edition (the execution API page in v2.4.x); k6 source was read at v2.4.0. Documented behaviour may differ between them.
