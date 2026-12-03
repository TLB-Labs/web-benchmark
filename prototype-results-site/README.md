# Web Benchmark results site prototype

**PLACEHOLDER DATA — NOT RESULTS.** A throwaway design prototype for issue #25. The current fixture has 11 entries, four PHP baselines, three allocations and three reference rates.

## Open it

Open [index.html](index.html) in a browser, or serve this directory with Python:

```sh
cd prototype-results-site
python3 -m http.server
```

Open http://localhost:8000/. The site uses plain HTML, CSS and JavaScript with no build or external dependencies. The floating layout selector and left/right arrow keys switch layouts. The URL captures the selected layout and filters. Use the system appearance setting to switch between light and dark.

## Design decisions

- **Three layouts.** `?variant=php` starts with the selected non-PHP entry against the four PHP baselines. `?variant=capacity` opens with capacity and overload recovery side by side on wide screens. `?variant=rates` opens with a p99 spread chart, per-operation evidence and the three-rate pricing matrix.
- **One comparable slice.** Default to Idiomatic production, baseline allocation, 50 offered arrivals/s and all channels. Show the profile filter when more than one profile has data. The small Controlled-SQL fixture exercises the filter, and Optimised stays absent until it has results. The channel filter narrows the roster and candidate selection. In the PHP panel, the PHP entries stay visible as references with an explanation when outside the selected channel. Reference-rate latency, cost and overload recovery use the baseline allocation.
- **Capacity brackets and coverage.** Solid markers connect confirmed passing and failing rates. Label open ends as generator-, database-, storage-, Redis-limited or unresolved. Show the five runs, median, min–max, pass count, incomplete candidate coverage and under-5% ties. Recovery shows all five attempts including clipped spikes and unrecovered attempts.
- **PHP baseline ratios.** Show a separate capacity ratio against each Laravel and Symfony entry on PHP. Round capacity intervals outward and show only the evidenced side when a capacity bound is open. Show the common-rate p95 ratio and the range obtained from the observed extremes. Show application compute at that same rate and provider. Entry order stays fixed throughout.
- **Common rates and application compute.** Show p95 and p99 per operation, total and per-hold sample counts, and sparse p99 labels. Show all three rates together for one dated provider table at a time. Each estimate includes one VM and N+1, pass counts, required vCPU and memory, observed inputs and individual-hold plan-boundary sensitivity.
- **Entry identity, context and corrections.** Show the pin used for the result publication alongside the current pin. Link the source record, review record, tuning sweep and qualifying evidence, with known limitations alongside the review. Present the five context metrics without ranking. An open challenge holds Loco from current comparisons while preserving its result publication and entry page. A superseded result publication illustrates historical pins.
- **Traceable static data.** Load a versioned catalog and separate publication JSON by ID. Figure links carry stable series and evidence IDs to the condition and the five attempts. Dated annotations in the catalog add context without editing the summaries. The methodology gives workload shares, machine and supporting-service assumptions, review policy and pricing scope. The download view gives a checksum manifest and bulk fixture bundle for each result publication.

## Questions for the reviewer

1. Which layout should open by default for a technical director, PHP comparison, capacity audit or reference rates?
2. Should the PHP panel keep all four baselines visible when a channel filter hides them elsewhere, or should the reader enable those references explicitly?
3. Which latency and cost assumptions deserve first-screen space with the ratios, particularly a sparse tail or a plan-boundary change?
4. Should held entries appear in the comparison roster with an explicit hold, as in the prototype, or should their entry pages be discovered through a publication index?
5. Should readers see all five attempts by default in the capacity audit, or is a collapsed audit trail sufficient across layouts?

## Fixtures and reproduction

The fixture interface follows the shape agreed in #20. The official schemas, replay commands and raw Parquet shards remain implementation work. The ZIP downloads contain local synthetic summaries, manifests and compact attempt evidence. From this directory:

```sh
python3 audit.py data/pub-demo-02-bundle.zip
python3 audit.py data/pub-demo-02-bundle.zip pub-demo-02.latency.laravel-rust.50.op-01
```

`audit.py` verifies the payload lengths and SHA-256 values and can recompute a throughput, p95 or recovery summary. `fixtures.py` regenerates the checked-in fixture files. It is only needed when editing fixture inputs. The generated JavaScript mirrors let browsers read the same data when opening the HTML directly from disk.
