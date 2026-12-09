import {allocations, attemptsFor, badge, bracketAt, channel, comparable, entryLink, esc, holdFor, link,
  matchesChannel, metrics, name, num, options, ordered, phpEntries, providers, range, rateLabel,
  seriesAt, seriesById, seriesLink, sourceLink, statusBadge, word} from "./data.mjs";
import {annotations, attemptLink, attemptOutcome, jsonDetails, recordLink, table} from "./evidence.mjs";
import {capacityRatio, latencyRatio, tied} from "./ratios.mjs";

const interval = ({lower, upper}) => lower !== null && upper !== null ? `${lower}–${upper}×` :
  lower !== null ? `≥ ${lower}×` : upper !== null ? `≤ ${upper}×` : "Open at both ends";

const seriesLinks = (ctx, ids, label) => ids.map(id =>
  seriesLink(ctx, id, label ? label(seriesById(ctx, id)) : "Evidence")).join(" · ");

function bracketText(bracket) {
  if (!bracket) return "No capacity bracket";
  return `Confirmed good ${rateLabel(bracket.lower)} · confirmed fail ${rateLabel(bracket.upper)}`;
}

function openReasons(bracket) {
  const labels = {
    "generator-limited": "Generator-limited result",
    "database-limited": "Database-limited result",
    "stock-limited": "Dataset stock ceiling",
    "redis-limited": "Redis-limited result",
    "storage-limited": "Storage-limited result",
    unresolved: "Unresolved attribution",
    "no-confirmed-passing-rate": "No confirmed passing rate",
    "no-confirmed-higher-failure": "No confirmed higher failure",
  };
  return [...(bracket.lowerOpenReasons ?? []), ...(bracket.upperOpenReasons ?? [])].map(reason =>
    labels[reason] ?? word(reason)).join(" · ");
}

function referenceEstimate(ctx, row) {
  const compute = row?.applicationCompute;
  const plan = compute?.estimates.find(value => value.provider === ctx.state.provider);
  return {compute, plan, problem: compute?.unavailable ?? plan?.unavailable ?? (!plan && "reference evidence unavailable")};
}

function computeShort(ctx, row) {
  const {plan, problem} = referenceEstimate(ctx, row);
  return problem ? `<span class="muted">${esc(word(problem))}</span>` :
    `<strong>$${esc(plan.displayMonthlyUSD)}</strong>/mo · ${esc(plan.sku)}`;
}

function counts(row) {
  return row ? `${row.passes} passes · ${row.determinate}/5 determinate` : "No series";
}

function scopedSeries(ctx, id) {
  return seriesAt(ctx, id, "reference", ctx.state.rate);
}

function compatible(ctx, leftIds, rightIds) {
  const rules = ids => new Set(ids.flatMap(id => seriesById(ctx, id).conditionIds).map(id => {
    const row = ctx.conditions.get(id);
    return JSON.stringify([row.profile, row.protocolVersion, row.workloadRevision, row.allocation, row.dataset]);
  }));
  const left = rules(leftIds);
  const right = rules(rightIds);
  return left.size === 1 && right.size === 1 && right.has(left.values().next().value);
}

function capacityComparison(ctx, candidate, reference, eligible) {
  if (!candidate || !reference) return "<div><span class='measure'>—</span><span>Capacity ratio unavailable</span></div>";
  const ids = bracket => [...bracket.seriesIds, ...bracket.searchSeriesIds];
  const valid = eligible && compatible(ctx, ids(candidate), ids(reference));
  return `<div>
    <span class="measure">${valid ? interval(capacityRatio(candidate, reference)) : "—"}</span>
    <span>Sustainable throughput ratio</span>
    ${valid ? `<span class="muted">${esc(openReasons(candidate) || openReasons(reference) ||
      "From both confirmed capacity brackets")}</span>` : ""}
  </div>`;
}

function sparseP99(ctx, row) {
  if (!row) return null;
  for (const attempt of attemptsFor(ctx, row)) {
    if (!attempt.classification.foreground_medians) continue;
    const operations = holdFor(ctx, attempt.id)?.foreground?.operations ?? {};
    const sparse = Object.keys(operations).find(id => operations[id].scheduled < 100);
    if (sparse) return sparse;
  }
  return null;
}

function phpCard(ctx, id, candidate) {
  const bracket = bracketAt(ctx, id);
  const selectedBracket = bracketAt(ctx, candidate);
  const ref = scopedSeries(ctx, id);
  const selected = scopedSeries(ctx, candidate);
  const canCompare = comparable(ctx, id) && comparable(ctx, candidate);
  const a = selected?.metrics.p95NS;
  const b = ref?.metrics.p95NS;
  const latency = canCompare && selected?.determinate === 5 && ref?.determinate === 5 && a && b &&
    compatible(ctx, [selected.id], [ref.id]) ? latencyRatio(a, b) : null;
  const tie = latency && ctx.summary.referenceTies.some(row => row.metric === "p95NS" &&
    row.seriesIds.includes(selected.id) && row.seriesIds.includes(ref.id));
  const sparse = sparseP99(ctx, selected) ?? sparseP99(ctx, ref);
  const sensitivity = [selected, ref].some(row => referenceEstimate(ctx, row).plan?.planVariesByPassingHold);
  return `<article class="panel comparison">
    <header><h3>${entryLink(ctx, id)}</h3>
      <div class="badges">${statusBadge(ctx, id)} ${badge(channel(ctx, id) ?? "PHP reference")}
        ${matchesChannel(ctx, id) ? "" : badge("PHP reference outside channel")}</div></header>
    ${capacityComparison(ctx, selectedBracket, bracket, canCompare)}
    <div><span class="measure">${latency?.median != null ? `${latency.median}×` : "—"}</span>
      <span>Pooled p95 latency ratio ${tie ? badge("Tie under 5%", "success") : ""}</span>
      <span class="muted">${latency?.median != null ? `Observed range ${interval(latency)}` :
        ctx.state.allocation === "baseline" ? "Comparable five-hold evidence unavailable" : "Reference holds use Baseline"}</span></div>
    <div><strong>Application compute estimate</strong>
      <span>${computeShort(ctx, selected)} vs ${computeShort(ctx, ref)}</span>
      <span class="muted">${esc(providers[ctx.state.provider])} · one VM each</span>
      <span>${sparse ? link(ctx.state, {view: "rates", allocation: "baseline", channel: "all", operation: sparse},
        "Sparse p99", "operation-tails") : ""}
        ${sparse && sensitivity ? " · " : ""}
        ${sensitivity ? link(ctx.state, {view: "rates", allocation: "baseline", channel: "all"},
          "Plan boundary crossed", "compute") : ""}</span></div>
    <details><summary>Ratio evidence</summary>
      ${[[candidate, selectedBracket, selected], [id, bracket, ref]].map(([entry, cap, row]) => `<p>
        <strong>${esc(name(ctx, entry))}</strong><br>${bracketText(cap)}
        ${cap ? `<br>${seriesLinks(ctx, [...cap.seriesIds, ...cap.searchSeriesIds],
          item => `${word(item.executionGroup)} · ${rateLabel(item.offeredRate)}`)}` : ""}
        ${row ? `<br>${seriesLink(ctx, row.id, "Reference holds and sizing inputs")} · ${counts(row)}` : ""}
        </p>`).join("")}
    </details>
  </article>`;
}

export function phpView(ctx) {
  const {candidate} = ctx.state;
  const references = ordered([...phpEntries.filter(id => ctx.ids.includes(id))]);
  return `<section>
    <div class="section-heading"><h2>${candidate ? esc(name(ctx, candidate)) : "PHP references"}</h2>
      ${candidate ? statusBadge(ctx, candidate) : ""}</div>
    <p class="section-note">Each ratio divides the selected entry’s measurement by one PHP reference.</p>
    ${candidate && references.length ? `<div class="comparison-grid">
      ${references.map(id => phpCard(ctx, id, candidate)).join("")}</div>` :
      '<p class="notice">No PHP comparison is available for this selection.</p>'}
  </section>${roster(ctx)}`;
}

function roster(ctx) {
  const ids = ctx.ids.filter(id => matchesChannel(ctx, id));
  return `<section class="panel"><h2>Entry roster</h2>
    ${ids.length ? `<ul class="roster">${ids.map(id => `<li>${entryLink(ctx, id)}
      <span>${badge(channel(ctx, id) ?? "Channel unavailable")} ${statusBadge(ctx, id)}</span></li>`).join("")}</ul>` :
      "<p>No entries in this channel.</p>"}</section>`;
}

function marks(ctx, row, metric, attemptValue) {
  const [label, divisor] = metrics[metric];
  const summary = row.metrics[metric];
  const conditions = row.conditionIds.map(id => ctx.conditions.get(id));
  const blocks = new Map(conditions.map(condition => [condition.blockId, condition]));
  return `<figure class="marks">
    <figcaption><strong>${label}</strong> · ${seriesLink(ctx, row.id, "Series evidence")}</figcaption>
    <ol class="mark-row" aria-label="Attempt measurements by block">
    ${[1, 2, 3, 4, 5].map(block => {
      const condition = blocks.get(block);
      const id = condition?.attempts.at(-1);
      const attempt = ctx.attempts.get(id);
      const value = summary?.attemptIds.includes(id) ? attemptValue(attempt) : null;
      const position = value == null ? 0 : summary.min === summary.max ? 50 :
        (value - summary.min) / (summary.max - summary.min) * 100;
      const detail = value == null ? (condition?.skipReason ? word(condition.skipReason) : attemptOutcome(attempt)) :
        `${num(value, divisor)} ${metric === "p95NS" ? "ms" : metric === "recoverySeconds" ? "s" : "completions/s"}`;
      return `<li><span class="muted">Block ${block}</span>
        <span class="mark-track" aria-hidden="true">${value == null ? "" :
          `<span style="--position:${Math.max(0, Math.min(100, position))}%"></span>`}</span>
        ${attempt ? attemptLink(ctx, id, detail, row.id) : condition ?
          link(ctx.state, {view: "records", series: row.id, condition: condition.id, attempt: null}, detail, `condition-${condition.id}`) :
          esc(detail)}</li>`;
    }).join("")}</ol>
    <p>${summary ? `Median ${num(summary.median, divisor)} · range ${num(summary.min, divisor)}–${num(summary.max, divisor)} ·
      ${summary.samples}/5 eligible` : "No eligible measurements"}</p>
  </figure>`;
}

function throughput(ctx, attempt) {
  const phase = holdFor(ctx, attempt.id);
  return phase ? phase.counts.correct / phase.durationSeconds : null;
}

function auditAttempts(ctx, row) {
  return `<details><summary>Per-attempt detail</summary>
    ${table("Scheduled conditions and attempts", ["Block", "Condition", "Attempt", "Outcome"], row.conditionIds.flatMap(id => {
      const condition = ctx.conditions.get(id);
      const conditionLink = link(ctx.state, {view: "records", series: row.id, condition: id, attempt: null},
        `Condition ${id}`, `condition-${id}`);
      return condition.attempts.length ? condition.attempts.map(attemptId => {
        const attempt = ctx.attempts.get(attemptId);
        return [String(condition.blockId), conditionLink, attemptLink(ctx, attemptId, attempt.replaces ? "Replacement" : "Original", row.id),
          esc(attemptOutcome(attempt))];
      }) : [[String(condition.blockId), conditionLink, "—", esc(word(condition.skipReason ?? "No attempt"))]];
    }))}
  </details>`;
}

function capacityCard(ctx, id) {
  const bracket = bracketAt(ctx, id);
  const rows = bracket?.seriesIds.map(id => seriesById(ctx, id)) ?? [];
  const confirmation = rows.find(row => row.offeredRate === bracket.lower);
  const center = bracket?.medianCorrectCompletionsPerSecond;
  const ties = bracket?.upper != null && comparable(ctx, id) && center != null ? ctx.ids.filter(other => {
    const alternate = bracketAt(ctx, other);
    return other !== id && matchesChannel(ctx, other) && comparable(ctx, other) &&
      alternate?.upper != null && compatible(ctx, bracket.seriesIds, alternate.seriesIds) &&
      tied(center, alternate.medianCorrectCompletionsPerSecond);
  }) : [];
  const displayMetric = ctx.state.capacityMetric;
  return `<article class="panel audit">
    <header class="section-heading"><h3>${entryLink(ctx, id)}</h3>${statusBadge(ctx, id)}</header>
    <p>${bracketText(bracket)}${bracket?.width == null ? "" : ` · Width ${num(bracket.width)} arrivals/s`}</p>
    ${bracket && openReasons(bracket) ? `<p class="notice">${esc(openReasons(bracket))}</p>` : ""}
    ${ties.length ? `<p>${badge("Tie under 5%", "success")} with ${ties.map(other => entryLink(ctx, other)).join(", ")}</p>` : ""}
    ${rows.length ? table("Capacity confirmation", ["Offered rate", "Bound evidence", "Counts", "Records"], rows.map(row => {
      const finding = bracket.rates[row.offeredRate];
      return [rateLabel(row.offeredRate), badge(finding?.status ?? "incomplete", finding?.status === "incomplete" ? "caution" : ""),
        `${finding?.passes ?? 0} passes · ${finding?.determinate ?? 0}/5 bound-eligible`, seriesLink(ctx, row.id)];
    })) : ""}
    ${(confirmation ? [confirmation] : rows.slice(0, 1)).map(row => marks(ctx, row, displayMetric,
      attempt => displayMetric === "p95NS" ? holdFor(ctx, attempt.id)?.foreground?.pooled?.p95NS : throughput(ctx, attempt))).join("")}
    ${rows.map(row => `<div class="attempt-disclosure"><strong>${rateLabel(row.offeredRate)}</strong>${auditAttempts(ctx, row)}</div>`).join("")}
    ${bracket?.searchSeriesIds.length ? `<p>Search probes · ${seriesLinks(ctx, bracket.searchSeriesIds, row => rateLabel(row.offeredRate))}</p>` : ""}
  </article>`;
}

function overloadCard(ctx, row) {
  const lower = bracketAt(ctx, row.entry)?.lower;
  return `<article class="panel audit">
    <header class="section-heading"><h3>${entryLink(ctx, row.entry)}</h3>${seriesLink(ctx, row.id)}</header>
    ${row.skips.length ? `<p>${esc(row.skips.map(word).join(" · "))}</p>` : ""}
    ${marks(ctx, row, "recoverySeconds", attempt => attempt.overload.recoverySeconds)}
    ${attemptsFor(ctx, row).map(attempt => {
      const condition = ctx.conditions.get(attempt.conditionId);
      const phases = ctx.phases.get(attempt.id) ?? [];
      const spike = phases.find(phase => phase.id === "overload_spike");
      const clipped = spike && lower != null && Math.round(Number(spike.rate) * 10) < Math.floor(Math.round(Number(lower) * 10) * 125 / 100);
      const result = attempt.overload.recoverySeconds != null ? `${num(attempt.overload.recoverySeconds)} s` :
        attempt.classification.recovery ? "Unrecovered" : attemptOutcome(attempt);
      return `<p>${attemptLink(ctx, attempt.id, `Block ${condition.blockId}`, row.id)} · ${esc(result)}
        ${clipped ? badge("Clipped spike", "caution") : ""}
        ${attempt.overload.spikeConfirmed === false ? badge("Unconfirmed spike", "caution") : ""}
        ${spike ? ` · ${rateLabel(spike.rate)} spike` : ""}</p>`;
    }).join("")}${auditAttempts(ctx, row)}
  </article>`;
}

export function capacityView(ctx) {
  const entries = ctx.ids.filter(id => matchesChannel(ctx, id));
  const overload = ctx.summary.series.filter(row => row.executionGroup === "overload" &&
    row.allocation === ctx.state.allocation && entries.includes(row.entry))
    .sort((a, b) => entries.indexOf(a.entry) - entries.indexOf(b.entry));
  const measured = entries.filter(id => bracketAt(ctx, id));
  return `<section><div class="section-heading"><h2>Capacity brackets</h2>
    <label>Attempt metric <select data-filter="capacityMetric">${options(
      ["correctCompletionsPerSecond", "p95NS"].map(id => [id, metrics[id][0]]), ctx.state.capacityMetric)}</select></label></div>
    <p class="section-note">The five blocks show the observed median and range. Bound eligibility and foreground measurements are reported separately.</p>
    ${measured.length ? `<div class="audit-grid">${measured.map(id => capacityCard(ctx, id)).join("")}</div>` :
      "<p class='notice'>No capacity brackets for these filters.</p>"}
  </section>
  <section><h2>Overload recovery</h2>
    ${overload.length ? `<div class="audit-grid">${overload.map(row => overloadCard(ctx, row)).join("")}</div>` :
      "<p class='notice'>No overload attempts for these filters.</p>"}
  </section>${roster(ctx)}`;
}

function orderedReference(ctx, rate) {
  return ctx.ids.filter(id => matchesChannel(ctx, id)).map(id => seriesAt(ctx, id, "reference", rate, "baseline")).filter(Boolean);
}

function referenceTieLinks(ctx, peers) {
  return peers.length ? `<details class="ties"><summary>Tie under 5% · ${peers.length}</summary>
    ${peers.map(row => seriesLink(ctx, row.id, name(ctx, row.entry))).join(", ")}</details>` : "";
}

function operationTails(ctx, rows) {
  const operation = ctx.state.operation;
  const tail = (stat, sample) => sample?.[`${stat}Infinite`] ? "∞" : num(sample?.[`${stat}NS`], 1e6);
  const spread = (values, stat) => {
    const sorted = values.map(value => value[`${stat}Infinite`] ? Infinity : value[`${stat}NS`])
      .filter(value => value != null).sort((a, b) => a - b);
    if (!sorted.length) return null;
    const middle = (sorted.length - 1) / 2;
    return {median: (sorted[Math.floor(middle)] + sorted[Math.ceil(middle)]) / 2,
      min: sorted[0], max: sorted.at(-1)};
  };
  const series = rows.map(row => {
    const holds = attemptsFor(ctx, row).map(attempt => ({
      attempt, sample: holdFor(ctx, attempt.id)?.foreground?.operations?.[operation],
    }));
    const eligible = holds.filter(row => row.sample && row.attempt.classification.foreground_medians).map(row => row.sample);
    return {row, holds, eligible, p95: spread(eligible, "p95"), p99: spread(eligible, "p99")};
  });
  const withTies = (item, metric) => {
    const eligible = row => row.determinate === 5 && comparable(ctx, row.entry, "baseline");
    const median = item[metric]?.median;
    const peers = eligible(item.row) && Number.isFinite(median) ? series.filter(peer => peer !== item &&
      eligible(peer.row) && Number.isFinite(peer[metric]?.median) &&
      compatible(ctx, [item.row.id], [peer.row.id]) && tied(median, peer[metric].median)) : [];
    return range(item[metric], 1e6) + referenceTieLinks(ctx, peers.map(({row}) => row));
  };
  return `<section class="panel" id="operation-tails">
    <div class="section-heading"><h2>Per-operation latency</h2><label>Operation
      <select data-filter="operation">${options(ctx.operations.map(id => [id, id]), operation)}</select>
    </label></div>
    ${rows.length && operation ? table(`${operation} · ${rateLabel(ctx.state.rate)}`,
      ["Entry", "p95 (ms)", "p99 (ms)", "Scheduled samples", "Records"], series.map(item => {
        const {row, holds, eligible} = item;
        const total = eligible.reduce((sum, sample) => sum + sample.scheduled, 0);
        return [entryLink(ctx, row.entry), withTies(item, "p95"), withTies(item, "p99"),
          `${num(total)} · ${eligible.length}/5 scored holds
          ${eligible.some(sample => sample.scheduled < 100) ? badge("Sparse p99", "caution") : ""}`,
          `<details><summary>Attempts</summary>${holds.map(({attempt, sample}) => `<p>
            ${attemptLink(ctx, attempt.id, `Block ${ctx.conditions.get(attempt.conditionId).blockId}`, row.id)} ·
            ${sample ? `${sample.scheduled} samples · p95 ${tail("p95", sample)} ms · p99 ${tail("p99", sample)} ms` : "No samples"}
            ${!attempt.classification.foreground_medians ? badge("Excluded", "caution") : ""}</p>`).join("")}</details>
            ${seriesLink(ctx, row.id)}`];
      })) : "<p>No operation evidence for this selection.</p>"}
  </section>`;
}

function computeDetail(ctx, row) {
  const {plan, compute, problem} = referenceEstimate(ctx, row);
  if (problem) return esc(word(problem));
  const price = ctx.prices?.rows.find(item => item.sku === plan.sku && item.provider === plan.provider);
  const busy = value => num(value.numerator / value.denominator);
  return `<strong>${esc(plan.sku)}</strong> · ${compute.required.vcpus} required vCPU · ${compute.required.gib} required GiB
    ${plan.planVariesByPassingHold ? badge("Plan boundary crossed", "caution") : ""}
    <details><summary>Sizing and price evidence</summary>
      <p>${esc(allocations[compute.measuredAllocation])} · ${busy(compute.ranges.busyCPUs.min)}–${busy(compute.ranges.busyCPUs.max)}
        busy logical CPUs · ${num(compute.ranges.peakBytes.min, 2 ** 20)}–${num(compute.ranges.peakBytes.max, 2 ** 20)} MiB peak</p>
      <p>Exact monthly USD $${esc(plan.monthlyUSD)} for one VM and $${esc(plan.monthlyUSDNPlus1)} for N+1.</p>
      ${price ? `<p>${esc(price.region)} · ${price.vcpus} vCPU · ${price.gib} GiB ·
        $${esc(price.usdPerHour)}/h × ${compute.monthHours} h
        ${price.monthlyCapUSD == null ? "" : ` · monthly cap $${esc(price.monthlyCapUSD)}`}</p>` : ""}
      ${plan.plansByPassingHold.map(item => `<p>${attemptLink(ctx, item.attemptId,
        `Block ${ctx.conditions.get(ctx.attempts.get(item.attemptId).conditionId).blockId}`, row.id)} · ${esc(item.sku ?? "No fitting plan")}</p>`).join("")}
      ${recordLink(ctx, "prices.json", "Dated price snapshot")}
    </details>`;
}

function computeMatrix(ctx) {
  return `<section class="panel" id="compute"><h2>Application compute estimates</h2>
    <p>${esc(providers[ctx.state.provider])}${ctx.prices ? ` · prices verified ${esc(ctx.prices.verifiedAt.slice(0, 10))} ·
      model revision ${ctx.prices.modelRevision}` : ""} · USD/month · Baseline</p>
    ${["low", "medium", "high"].map(tier => {
      const rate = ctx.summary.referenceRates[tier];
      const matches = orderedReference(ctx, rate);
      return `<h3>${tier[0].toUpperCase() + tier.slice(1)} · ${rateLabel(rate)}</h3>
        ${rate != null && matches.length ? table(`${tier} reference estimates`,
          ["Entry", "One VM", "N+1", "Sizing", "Pass counts", "Records"], matches.map(row => {
            const {plan, problem} = referenceEstimate(ctx, row);
            return [entryLink(ctx, row.entry), problem ? "—" : `$${esc(plan.displayMonthlyUSD)}`,
              problem ? "—" : `$${esc(plan.displayMonthlyUSDNPlus1)}`, computeDetail(ctx, row), counts(row), seriesLink(ctx, row.id)];
          })) : `<p>${rate == null ? "The pilot did not establish a high reference rate." : "No reference holds for these filters."}
          ${matches.length ? seriesLinks(ctx, matches.map(row => row.id)) : ""}</p>`}`;
    }).join("")}
  </section>`;
}

export function ratesView(ctx) {
  const rows = orderedReference(ctx, ctx.state.rate);
  const useful = Object.entries(metrics).filter(([id]) => id !== "recoverySeconds");
  return `<section class="panel"><h2>Reference holds · ${rateLabel(ctx.state.rate)}</h2>
    <p class="section-note">Baseline · median and min–max over eligible attempts. Reference ties use a strict 5% threshold.</p>
    ${rows.length ? table("Pooled foreground and application resources", ["Entry", ...useful.map(([, [label]]) => label),
      "Pass counts", "Records"], rows.map(row => [`${entryLink(ctx, row.entry)}<br>${statusBadge(ctx, row.entry, "baseline")}`,
      ...useful.map(([id, [, divisor]]) => {
        const peers = ctx.summary.referenceTies.filter(tie => tie.metric === id && tie.seriesIds.includes(row.id) &&
          comparable(ctx, row.entry, "baseline")).flatMap(tie => tie.seriesIds.filter(value => value !== row.id))
          .map(id => seriesById(ctx, id)).filter(peer => rows.includes(peer) && comparable(ctx, peer.entry, "baseline"));
        return range(row.metrics[id], divisor) + referenceTieLinks(ctx, peers);
      }), counts(row), seriesLink(ctx, row.id)])) : "<p>No reference holds for these filters.</p>"}
  </section>${operationTails(ctx, rows)}${computeMatrix(ctx)}`;
}

function pins(ctx, label, record, commit) {
  if (!record) return `<article class="panel"><h3>${label}</h3><p>No pin is recorded.</p></article>`;
  const {framework, runtime, contract} = record.pins;
  return `<article class="panel"><h3>${label}</h3>
    <dl class="facts"><dt>Framework</dt><dd>${esc(framework.name)} ${esc(framework.pin?.version ?? framework.pin?.commit ?? "")}</dd>
      <dt>Runtime</dt><dd>${esc(runtime.name)}</dd><dt>Channel</dt><dd>${esc(framework.channel)}</dd>
      <dt>Contract</dt><dd>${esc(contract.version)}</dd>
      <dt>Review kind</dt><dd>${esc(word(record.review.kind ?? "unavailable"))}</dd>
      <dt>Review status</dt><dd>${esc(word(record.review.status ?? "unavailable"))}</dd></dl>
    <div class="inline-links">${sourceLink(ctx.site, commit, record.sourceRecord, "Source record and limitations")}
      ${sourceLink(ctx.site, commit, record.manifest, "Entry manifest and tuning")}
      ${sourceLink(ctx.site, commit, record.review.record, "Review record")}</div>
    ${record.review.findings?.length ? `<ul>${record.review.findings.map(item => `<li>${esc(item)}</li>`).join("")}</ul>` : ""}
    ${jsonDetails("Exact pins and checksums", {manifestSha256: record.manifestSha256, ...record.pins})}
  </article>`;
}

function context(ctx, id) {
  const data = ctx.summary?.deploymentContext?.[id];
  if (!data || data.unavailable) return `<section class="panel"><h2>Deployment context</h2>
    <p>${esc(word(data?.unavailable ?? "Deployment context unavailable"))}</p></section>`;
  const duration = item => `${range({median: item.medianNS, min: item.minNS, max: item.maxNS}, 1e9)} s ·
    ${item.successes}/${item.attempts} successful`;
  const source = ctx.summary.implementationLinesOfCode?.[id.split("/")[0]];
  return `<section class="panel"><h2>Deployment context</h2>
    <dl class="facts">
      <dt>Maintained lines</dt><dd>${num(data.linesOfCode.source)} source · ${num(data.linesOfCode.configuration)} configuration
        ${source ? ` · ${num(source.source)} source and ${num(source.configuration)} configuration across the implementation` : ""}</dd>
      <dt>Production dependencies</dt><dd>${data.dependencies.total} total · ${data.dependencies.direct} direct ·
        ${data.dependencies.transitiveOnly} transitive only</dd>
      <dt>Compressed OCI layers</dt><dd>${num(data.compressedImageBytes?.deduplicatedTotal, 2 ** 20)} MiB deduplicated
        ${Object.entries(data.compressedImageBytes?.perImage ?? {}).map(([name, bytes]) =>
          ` · ${esc(name)} ${num(bytes, 2 ** 20)} MiB`).join("")}</dd>
      <dt>Cold build</dt><dd>${duration(data.coldBuild)} · ${data.coldBuild.failures} failed</dd>
      <dt>Cold start</dt><dd>${duration(data.coldStart)} · ${data.coldStart.crashes} crashes · ${data.coldStart.timeouts} timeouts</dd>
    </dl>${recordLink(ctx, "deployment.json", "Inventories and individual builds and starts")}
  </section>`;
}

export function entriesView(ctx) {
  const id = ctx.state.entry;
  if (!id) return roster(ctx);
  const current = ctx.site?.inventory?.[id];
  const published = ctx.campaign?.entries[id];
  const allocationsForEntry = [...new Set([...(current?.allocations ?? []), ...(published ? ctx.campaign.allocations : [])])];
  const rows = allocationsForEntry.map(allocation => {
    const qualification = ctx.campaign?.qualification?.[`${id}/${allocation}`];
    const receipt = ctx.gates?.entries.find(row => row.entry === id && row.allocation === allocation);
    const frozen = ctx.campaign?.frozen?.[`${id}/${allocation}`];
    const evidence = receipt ? jsonDetails("Review and freeze checksums", {review: receipt.review, freeze: receipt.freeze}) : "";
    return [esc(allocations[allocation]), statusBadge(ctx, id, allocation, true), statusBadge(ctx, id, allocation),
      qualification ? jsonDetails(`Qualification attempt ${qualification.attempt}`, qualification) : "—",
      frozen?.source === "baseline" ? `baseline (untuned)${evidence}` : evidence || "—"];
  });
  const history = ctx.catalog.publications.filter(edition => edition.entries.some(row => row.entry === id));
  return `<div class="entry-grid">
      ${pins(ctx, "Current pin", current, ctx.site?.sourceCommit)}
      ${pins(ctx, "Published pin", published, ctx.campaign?.benchmarkCommit)}
    </div>
    <section class="panel"><h2>Qualification and frozen configuration</h2>
      ${table("Qualification by allocation", ["Allocation", "Current inventory", "Selected publication", "Qualifying evidence", "Evidence receipts"], rows)}
      ${recordLink(ctx, "gates.json", "Publication gates")}
    </section>
    ${context(ctx, id)}
    ${annotations(ctx, ctx.edition?.corrections.filter(row => !row.entry || row.entry === id))}
    <section class="panel"><h2>Result publications for this entry</h2>
      ${history.length ? `<ul>${history.map(edition => `<li>${link(ctx.state, {publication: edition.id}, edition.id)} ·
        ${esc(edition.publishedAt.slice(0, 10))} ${badge(edition.status)}</li>`).join("")}</ul>` :
        "<p>This entry has no result publications.</p>"}
    </section>`;
}

export function methodology(ctx) {
  const revision = ctx.campaign?.benchmarkCommit ?? ctx.site?.sourceCommit;
  return `<div class="methodology">
    <section class="panel"><h2>Comparable conditions</h2>
      <p>Web Benchmark compares entries implementing one field-service application through a shared API contract and PostgreSQL schema.
        Idiomatic production follows each stack’s production guidance under an equal tuning budget. Laravel Rust motivated Web Benchmark
        and uses the common measurement protocol.</p>
      <p>The capacity workload mixes 72% reads and 28% writes through nginx. Each scheduled arrival is one HTTP operation.
        Each block shares a workload seed and has a seeded execution order. The comparison stays within a result publication, profile,
        protocol revision, workload revision, dataset revision and allocation.</p>
      <p>${sourceLink(ctx.site, revision, "platform/README.md", "Platform and measurement procedure")} ·
        ${sourceLink(ctx.site, revision, "GLOSSARY.md", "Glossary")}</p>
    </section>
    <section class="panel"><h2>Sustainable throughput and common rates</h2>
      <p>Each capacity confirmation holds a fixed arrival rate for five minutes. A hold must meet a 250 ms p95,
        at most 0.1% unexpected errors, zero drops and the queue objectives. A rate needs five determinate outcomes
        and at least three passes to confirm the lower bound. A higher confirmed failure establishes the upper bound.</p>
      <p>Generator, dataset stock, database, Redis and storage limits can leave a bound open. A failed or dropped hold
        only contributes where its recorded eligibility allows it. A replacement keeps the original attempt in the evidence.</p>
      <p>Reference holds last three minutes at 10, 50 and the high common rate, fixed at 80% of the lowest qualifying
        Baseline sustainable throughput in the pilot, rounded down to 10 arrivals/s. Coincident rates share the same evidence.
        Foreground latency uses nearest-rank percentiles from scheduled arrival through full response. Fewer than 100 scheduled
        observations for an operation in any scored hold flags a sparse p99.</p>
      <p>Capacity ratios divide candidate lower by reference upper and candidate upper by reference lower. Observed p95
        ranges divide the smallest candidate hold value by the largest reference value, and vice versa. Endpoints round outward
        to two decimal places. Comparable medians under 5% apart relative to the smaller positive value are ties.</p>
      <details><summary>Host, queue objectives and overload recovery</summary>
        <p>The measurement protocol uses a Ryzen 9 9900X with two unequal six-core groups and SMT enabled, on one shared
          NVMe drive. Baseline uses six physical cores and 4 GiB, core scaling uses two cores and 4 GiB, and memory
          scaling uses six cores and 1 GiB. PostgreSQL, the load generator, Redis and RustFS use separate resource
          allocations. Application counters cover nginx, web and workers.</p>
        <p>Notification and file deletion p95 must be at most 10 seconds, and report p95 at most 60 seconds.
          Queue drift and committed effects are checked, with at most 120 seconds to drain.</p>
        <p>Overload uses 60 seconds at 70% of sustainable throughput, 60 seconds at up to 125% and three minutes
          back at 70%. Recovery ends after the first full minute meeting the foreground and queue objectives.
          The attempt evidence records a clipped or unconfirmed spike and whether the entry recovered.</p>
      </details>
    </section>
    <section class="panel"><h2>Application compute and deployment context</h2>
      <p>Application compute estimates use five determinate Baseline holds with at least three passes. Sizing uses independent
        maxima of 30-second busy logical CPUs and peak application memory through drain, targeting 70% vCPU and 80% memory.
        The estimate selects the cheapest fitting whole plan for a 730-hour month, applying the DigitalOcean cap per VM.
        N+1 prices two VMs, each sized for the full arrival rate.</p>
      <p>Prices cover application VMs. Supporting services, traffic, separately billed storage and operations are outside
        the estimate. The benchmark uses one host and does not measure cloud throughput or failover.</p>
      <p>Deployment context shows maintained lines, production dependencies, compressed OCI layers, cold builds and cold starts.
        These measurements carry no ranks.</p>
    </section>
    <section class="panel"><h2>Publication and verification</h2>
      <p>Official result publications bind reviewed, qualifying frozen configurations to an official run. Holds and dated corrections
        appear in the catalog. Superseded or invalidated editions retain their available records and withdrawn editions retain annotations.
        The publication manifest pins the JSON and Parquet assets by size and SHA-256.</p>
      <p>${link(ctx.state, {view: "records"}, "Records and downloads")} ·
        ${sourceLink(ctx.site, revision, "platform/results.md", "Result formats, verification and replay")}</p>
    </section>
  </div>`;
}
