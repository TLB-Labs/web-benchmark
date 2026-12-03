"use strict";

const filterForm = document.getElementById("filters");
const filters = Object.fromEntries([...filterForm.querySelectorAll("select")].map(select => [select.name, select]));
const panels = document.getElementById("panels");
const layoutPicker = document.getElementById("layout");

const variants = {
  php: [["php", "PHP comparison"], ["capacity", "Capacity"], ["latency", "Latency"], ["cost", "Compute"]],
  capacity: [["capacity", "Capacity"], ["recovery", "Recovery"], ["php", "PHP comparison"], ["latency", "Latency"], ["cost", "Compute"]],
  rates: [["latency", "Latency"], ["cost", "Compute"], ["capacity", "Capacity"], ["php", "PHP comparison"]],
};
const limitStyle = {
  entry: ["closed", "Confirmed entry failure at upper bound"],
  generator: ["gen", "Generator-limited result"],
  database: ["db", "Database-limited result"],
  storage: ["service", "Storage-limited result"],
  redis: ["service", "Redis-limited result"],
  unresolved: ["unresolved", "Unresolved upper end"],
};

let catalog, summary, descriptor, visibleEntries, comparable;
let requestNumber = 0;
const state = {
  publication: query.get("publication"), profile: query.get("profile"),
  allocation: query.get("allocation") || "baseline", rate: query.get("rate") || "50",
  channel: query.get("channel") || "all", candidate: query.get("candidate") || "laravel-rust",
  operation: query.get("operation") || "op-01", provider: query.get("provider") || "ec2",
  variant: Object.hasOwn(variants, query.get("variant")) ? query.get("variant") : "php",
};

function syncURL() {
  history.replaceState(null, "", url("index.html", state, location.hash));
}

function entryLink(entry) {
  return `<a href="${h(url("entry.html", { ...state, entry: entry.id }))}">${h(entryName(entry))}</a>`;
}

function setSelect(select, items, value) {
  select.innerHTML = options(items, value);
  return select.value;
}

function eligible(entry) {
  return !annotationsFor(catalog, descriptor.id, entry.id).some(note => note.hold) &&
    entry.review.status === "passed" && entry.qualification.status === "qualifying";
}

function capFor(entry) {
  return entry.capacity[state.allocation];
}

function atRate(entry, rate = state.rate) {
  return state.allocation === "baseline" ? entry.reference[rate] : null;
}

function tabular(caption, headers, rows, classes = "data-table") {
  return `<div class="scroll" tabindex="0" role="region" aria-label="${h(caption)}"><table class="${classes}">
    <caption>${h(caption)}</caption>
    <thead><tr>${headers.map(([label, active]) => `<th scope="col"${active ? ' class="active-cell"' : ""}>${h(label)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(([label, ...cells]) => `<tr><th scope="row" class="row-label">${label}</th>${cells.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}</tbody>
  </table></div>`;
}

function entryIdentity(entry) {
  const pin = entry.published_pin;
  const status = eligible(entry) ? entry.qualification.status : "Held from current comparison";
  const challenge = annotationsFor(catalog, descriptor.id, entry.id).find(note => note.hold);
  return `${entryLink(entry)}
    <span class="meta">${chip(pin.channel)} ${h(pin.ref.length > 16 ? pin.ref.slice(0, 12) + "…" : pin.ref)}</span>
    <span class="meta">${h(entry.review.kind)} · ${h(entry.review.status)} · ${h(status)}</span>
    ${challenge ? `<a class="small" href="${h(challenge.evidence_href)}">Open challenge</a>` : ""}
    <details><summary>Known limitations &amp; records</summary>
      <p class="small">${h(entry.known_limitations.join(" "))}</p>
      <p class="small">${pinText(pin)}</p>
      <a class="small" href="${h(entry.review.href)}">Review record</a> · <a class="small" href="${h(entry.source_record)}">Source record</a>
    </details>`;
}

function panel(id, title, body, feature = false, short = "") {
  return `<section id="${id}" class="panel${feature ? " feature" : ""}">
    ${short ? `<p class="eyebrow">${short}</p>` : ""}<h2>${title}</h2>${body}</section>`;
}

function bracketText(cap) {
  const bound = cap.upper === null ? `≥ ${fmt(cap.lower)}` : range(cap.lower, cap.upper);
  return `<strong>${bound}</strong><span class="meta">${h(limitStyle[cap.reason][1])}</span>`;
}

function capStatus(entry, cap) {
  let text;
  if (cap.upper !== null) text = `Width ${fmt(cap.upper - cap.lower)} arrivals/s · higher candidate failed`;
  else if (cap.reason === "generator") text = `Ceiling at ${fmt(summary.generator_ceiling)} arrivals/s · next lower candidate tested at ${fmt(cap.tested_other)}`;
  else text = `Other candidate at ${fmt(cap.tested_other)} arrivals/s`;
  return `${bracketText(cap)}<span class="meta">${text}</span>
    <span class="meta">${cap.lower_passes}/5 passes at lower bound · ${cap.other_determinate}/5 determinate at other candidate</span>
    ${cap.reason === "unresolved" ? `${chip("Incomplete", "warn")} <span class="meta">${cap.other_attempts}/5 attempts observed at the other candidate</span>` : ""}
    <span class="meta">${evidenceLink(descriptor, entry, cap, "Lower evidence")} · ${evidenceLink(descriptor, entry, cap.candidate, "Other candidate evidence")}</span>`;
}

function spark(points) {
  const width = points.max - points.min;
  return `<span class="spark" aria-hidden="true">${points.runs.map(value => {
    const at = width ? (value - points.min) / width * 100 : 50;
    return `<i style="--at:${at}%"></i>`;
  }).join("")}</span>`;
}

function tied(a, b) {
  return (Math.max(a, b) - Math.min(a, b)) / Math.min(a, b) < .05;
}

function tiesFor(entry, point, valueOf) {
  const ties = comparable.filter(other => other.id !== entry.id && valueOf(other) != null && tied(point, valueOf(other)));
  return ties.length ? `<span class="meta">${chip("Tie <5%", "tie")} with ${ties.map(other => h(entryName(other))).join(", ")}</span>` : "";
}

function bracketChart(entries) {
  const endpoint = Math.max(...entries.map(entry => Number(capFor(entry).upper ?? capFor(entry).lower)));
  const scale = Math.ceil(endpoint * 1.13 / 200) * 200;
  const ticks = [0, 1, 2, 3, 4].map(tick => `<span>${fmt(tick * scale / 4)}</span>`).join("");
  return `<figure class="capacity-chart" aria-label="Capacity brackets in arrivals per second">
    <figcaption class="legend">
      <span class="key closed">Closed bracket</span>
      <span class="key gen open">Generator limit</span>
      <span class="key db open">Database limit</span>
      <span class="key service open">Other supporting-service limit</span>
      <span class="key unresolved open">Unresolved</span>
    </figcaption>
    <div class="bracket-row axis-row" aria-hidden="true"><span></span><div class="axis">${ticks}</div><span></span></div>
    ${entries.map(entry => {
      const cap = capFor(entry);
      const open = cap.upper === null;
      const lo = Number(cap.lower) / scale * 100;
      const hi = open ? Math.min(lo + 9, 98) : Number(cap.upper) / scale * 100;
      return `<div class="bracket-row"><div>${entryLink(entry)} <span class="meta">${h(entry.published_pin.channel)}</span></div>
        <div class="plot" aria-hidden="true"><span class="bracket ${limitStyle[cap.reason][0]} ${open ? "open" : ""}" style="--lo:${lo}%;--hi:${hi}%"></span></div>
        <div class="bracket-value">${bracketText(cap)}</div></div>`;
    }).join("")}</figure>`;
}

function capacityPanel(variant) {
  const measured = comparable.filter(entry => capFor(entry));
  const rows = measured.map(entry => {
    const cap = capFor(entry);
    const capped = cap.upper === null;
    return [entryIdentity(entry), capStatus(entry, cap),
      `${spark(cap.throughput)}${spread(cap.throughput, "/s")}
      <span class="meta">Five runs · ${cap.throughput.runs.map(fmt).join(" · ")}</span>
      ${capped ? "" : tiesFor(entry, cap.throughput.median, other => {
        const bracket = capFor(other);
        return bracket?.upper != null ? bracket.throughput.median : null;
      })}`];
  });
  const chart = measured.length ? bracketChart(measured) : '<p class="callout">No eligible capacity measurements for these filters.</p>';
  const table = rows.length ? tabular("Capacity and evidence at the confirmed lower bound", [["Entry"], ["Bracket · offered arrivals/s"], ["Median and min–max · correct completions/s"]], rows) : "";
  return panel("capacity", "Sustainable throughput",
    `<p class="lede">A capacity bracket starts at the highest confirmed passing offered rate. A closed bracket ends at the first higher confirmed failure. Dashed arrows show an open end, and their length has no quantitative meaning.</p>
    ${chart}
    ${variant === "capacity" ? table : `<details><summary>Five runs, bracket details and ties</summary>${table || '<p>No measurements for these filters.</p>'}</details>`}
    ${variant !== "capacity" ? `<details><summary>Overload and recovery</summary>${recoveryBody()}</details>` : ""}`,
    variant === "capacity", variant === "capacity" ? "Capacity audit" : "");
}

function recoveryBody() {
  if (state.allocation !== "baseline") return "<p>Overload and recovery was scheduled only at the baseline allocation.</p>";
  const rows = comparable.filter(entry => entry.recovery).map(entry => {
    const recovery = entry.recovery;
    const n = recovery.seconds.runs.filter(Number.isFinite).length;
    return [entryLink(entry), `${fmt(recovery.base)} → ${fmt(recovery.spike)} → ${fmt(recovery.base)} /s
      <span class="meta">${recovery.clipped ? "Clipped at the generator ceiling. " : ""}${recovery.confirmed ? "Confirmed overload" : "Unconfirmed overload"}</span>`,
      `${n ? spread(recovery.seconds, "s") : "Unrecovered"}
      <span class="meta">${n}/5 recovered · ${recovery.seconds.runs.map(value => value ?? "unrecovered").join(" · ")}</span>
      ${evidenceLink(descriptor, entry, recovery)}`];
  });
  return `<p class="lede">60 s at 70%, 60 s at up to 125%, then three minutes back at 70%. Recovery ends after the first full minute meeting the foreground and queue objectives. The time summary uses recovered attempts.</p>
    ${rows.length ? tabular("Baseline overload sequence", [["Entry"], ["Offered schedule"], ["Time after return to base"]], rows) : "<p>No eligible recovery data for these filters.</p>"}`;
}

function latencyNoData() {
  return state.allocation !== "baseline"
    ? "Common-rate measurements were scheduled only at the baseline allocation. Select 6 cores / 4 GiB to see them."
    : "This result publication has no common-rate measurements for these filters.";
}

function latencyChart(entries, op) {
  const scale = Math.ceil(Math.max(...entries.map(entry => atRate(entry).tails[op.id].p99.max)) / 40) * 40;
  const ticks = [0, 1, 2, 3, 4].map(tick => `<span>${fmt(tick * scale / 4)}</span>`).join("");
  return `<figure class="capacity-chart" aria-label="Observed p99 spreads in milliseconds">
    <figcaption class="legend">Per-hold p99 min–max and median · ${state.rate} arrivals/s · milliseconds</figcaption>
    <div class="bracket-row axis-row" aria-hidden="true"><span></span><div class="axis">${ticks}</div><span></span></div>
    ${entries.map(entry => {
      const tail = atRate(entry).tails[op.id];
      const { min, median, max } = tail.p99;
      return `<div class="bracket-row"><div>${entryLink(entry)}</div>
        <div class="plot" aria-hidden="true">
          <span class="bracket closed" style="--lo:${min / scale * 100}%;--hi:${max / scale * 100}%"></span>
          <span class="marker" style="--at:${median / scale * 100}%"></span>
        </div>
        <div class="bracket-value">${spread(tail.p99, "ms")}
          ${Math.min(...tail.samples_per_run) < 100 ? chip("Sparse p99", "warn") : ""}</div></div>`;
    }).join("")}</figure>`;
}

function latencyPanel(variant) {
  const op = summary.operations.find(item => item.id === state.operation);
  const entries = comparable.filter(atRateExists);
  const rows = entries.map(entry => {
    const ref = atRate(entry);
    const tail = ref.tails[op.id];
    const sparse = Math.min(...tail.samples_per_run) < 100;
    return [entryLink(entry),
      `${spread(tail.p95, "ms")}${tiesFor(entry, tail.p95.median, other => atRate(other)?.tails[op.id].p95.median)}`,
      `${spread(tail.p99, "ms")}${tiesFor(entry, tail.p99.median, other => atRate(other)?.tails[op.id].p99.median)}`,
      `${fmt(tail.samples)} total <span class="meta">${tail.samples_per_run.map(fmt).join(" · ")} by block</span>${sparse ? chip("Sparse p99", "warn") : ""}`,
      evidenceLink(descriptor, entry, tail)];
  });
  const rates = summary.reference_rates.join(", ").replace(/, ([^,]*)$/, " and $1");
  const picker = `<div class="pickers"><label>Operation
    <select id="operation">${options(summary.operations.map(item => [item.id, item.label]), state.operation)}</select>
    </label></div>`;
  const matrix = summary.reference_rates.length
    ? `<p class="lede">Common rates are ${h(rates)} offered arrivals/s. Each tail is the median of per-hold percentiles with observed min–max. HTTP latency runs from scheduled arrival to complete response.</p>` : "";
  let body = `<p class="callout">${latencyNoData()}</p>`;
  if (rows.length) {
    const table = tabular(`${state.rate} offered arrivals/s · per-operation tails`,
      [["Entry"], ["p95 · median and min–max"], ["p99 · median and min–max"], ["Samples"], ["Audit"]], rows);
    body = `${matrix}${picker}
      <p class="small muted">${op.share === null ? "Background work · from report request to readiness." : `${op.share}% of planned arrivals · ${h(op.actors)}.`}
      Fewer than 100 samples in any hold flags a sparse p99. O stands for <code>/organisations/{organisationId}</code>.</p>
      ${variant === "rates" ? `${latencyChart(entries, op)}<details><summary>Per-operation tails, samples and evidence</summary>${table}</details>` : table}
      <details><summary>All operations and application resources</summary>${resources()}</details>`;
  }
  return panel("latency", "Latency at common rates", body, variant === "rates", variant === "rates" ? "Reference-rate measurements" : "");
}

function resources() {
  const rows = comparable.filter(atRateExists).map(entry => {
    const ref = atRate(entry);
    const values = ref.services;
    const service = key => values[key] == null ? "Unused" : fmt(values[key]);
    return [entryLink(entry), `${spread(ref.latency, "ms")} ${spread(ref.latency_p99, "ms")}`,
      `${spread(ref.throughput, "/s")} ${spread(ref.cpu_per_completion, "ms")} ${spread(ref.peak_memory, "GiB")}`,
      `${ref.passes}/${ref.holds} passes<span class="meta">${fmt(ref.samples)} samples</span>${evidenceLink(descriptor, entry, ref)}`,
      `Application ${service("busy_logical_cpus")} · PostgreSQL ${service("postgres_busy_logical_cpus")} · Redis ${service("redis_busy_logical_cpus")} · storage ${service("storage_busy_logical_cpus")}<br>
      All services ${service("all_services_busy_logical_cpus")} · generator (separate) ${service("generator_busy_logical_cpus")}`];
  });
  return tabular("All-operation measurements · median and min–max across five holds", [
    ["Entry"], ["p95 then p99"], ["Correct completions/s · CPU/completion · peak memory"], ["Coverage"],
    ["Peak busy logical CPUs by service"],
  ], rows);
}

function atRateExists(entry) {
  return Boolean(atRate(entry));
}

function costFor(entry, rate, provider) {
  const ref = atRate(entry, rate);
  if (!ref || ref.holds !== 5 || ref.passes < 3) return null;
  const points = ref.compute.measurements;
  const cpu = Math.max(...points.map(point => point.cpu));
  const gib = Math.max(...points.map(point => point.gib));
  const size = point => [Math.max(1, Math.ceil(point.cpu / .7)), Math.ceil(point.gib / .8)];
  const monthly = plan => Math.min(Number(plan.hourly_usd) * 730, Number(plan.monthly_cap_usd ?? Infinity));
  const plans = [...provider.plans].sort((a, b) => monthly(a) - monthly(b));
  const selectPlan = ([c, g]) => plans.find(plan => plan.vcpu >= c && plan.gib >= g);
  const minima = size({ cpu, gib });
  const plan = selectPlan(minima);
  if (!plan) return null;
  const passingPlans = [...new Set(points.map(point => selectPlan(size(point))?.id || "No matching plan"))];
  return { ref, plan, minima, passingPlans, month: monthly(plan),
    cpu: [Math.min(...points.map(point => point.cpu)), cpu], gib: [Math.min(...points.map(point => point.gib)), gib] };
}

function costCell(entry, rate, provider) {
  const cost = costFor(entry, rate, provider);
  if (!cost) {
    const ref = atRate(entry, rate);
    return ref ? `Unavailable · ${ref.passes}/${ref.holds} passes
      <span class="meta">${ref.holds !== 5 || ref.passes < 3 ? "Needs five determinate holds and at least three passes." : "No plan meets both sizing minima."}</span>`
      : "Unavailable · no reference hold";
  }
  return `<strong>${dollars(cost.month)}</strong> VM · <strong>${dollars(cost.month * 2)}</strong> N+1
    <span class="meta">${h(cost.plan.id)} · ${cost.ref.passes}/5 passes</span>
    ${cost.passingPlans.length > 1 ? chip("Plan boundary crossed", "warn") : ""}
    <details><summary>Sizing &amp; evidence</summary>
      <p class="small">Passing holds: ${range(...cost.cpu)} busy logical CPUs and ${range(...cost.gib, "GiB")}.
      Needs ${cost.minima[0]} vCPU / ${cost.minima[1]} GiB. Individual holds select ${cost.passingPlans.map(h).join(" or ")}.</p>
      ${evidenceLink(descriptor, entry, cost.ref.compute)}
    </details>`;
}

function costPanel() {
  const provider = summary.price_tables.find(item => item.id === state.provider);
  const rates = summary.reference_rates;
  const measured = comparable.filter(entry => rates.some(rate => atRate(entry, rate)));
  if (!measured.length) return panel("cost", "Application compute estimate", `<p class="callout">${latencyNoData()}</p>`);
  const rows = measured.map(entry => [entryLink(entry), ...rates.map(rate => costCell(entry, rate, provider))]);
  return panel("cost", "Application compute estimate",
    `<p class="lede">Dated USD list prices for 730 hours. One VM is sized to carry the rate on its own. N+1 adds one identical always-on spare. Cloud throughput and failover are unmeasured.</p>
    <div class="pickers"><label>Price table<select id="provider">
      ${options(summary.price_tables.map(p => [p.id, `${p.label} · ${p.region}`]), state.provider)}
    </select></label></div>
    <p class="small muted">Price snapshot ${h(provider.price_date)} · ${h(provider.label)}, ${h(provider.region)}</p>
    ${tabular("USD per 730 hours · one VM and N+1", [["Entry"], ...rates.map(rate => [`${rate} arrivals/s`, rate === state.rate])], rows, "cost-table")}
    <details><summary>Price and sizing assumptions</summary>
      <p>Size for 70% CPU and 80% memory, using the maximum of each input across passing holds from that exact rate.
      Choose the cheapest whole plan that meets both minima. DigitalOcean uses its monthly cap when lower than 730 hourly charges.
      The high reference rate is 80% of the lowest qualifying baseline sustainable throughput from the pilot, rounded down to a multiple of 10.</p>
      <p>Estimates cover the application VM line item. The scope excludes supporting services, load balancing, separately billed disks, backups, traffic, tax and operations.</p>
      ${tabular(`${provider.label} · ${provider.region} · ${provider.price_date}`,
        [["Plan"], ["vCPU"], ["Memory"], ["USD/hour"], ["Monthly cap"]],
        provider.plans.map(plan => [h(plan.id), fmt(plan.vcpu), `${fmt(plan.gib)} GiB`,
          `$${h(plan.hourly_usd)}`, plan.monthly_cap_usd ? dollars(plan.monthly_cap_usd) : "—"]),
        "")}
    </details>`);
}

function capacityRatio(candidate, base) {
  const a = capFor(candidate), b = capFor(base);
  if (!a || !b) return ["Unavailable", "No shared allocation measurement."];
  const low = b.upper !== null ? Number(a.lower) / Number(b.upper) : null;
  const high = a.upper !== null ? Number(a.upper) / Number(b.lower) : null;
  const lower = low === null ? null : (Math.floor(low * 100) / 100).toFixed(2);
  const upper = high === null ? null : (Math.ceil(high * 100) / 100).toFixed(2);
  if (lower !== null && upper !== null) return [`${lower}–${upper}×`, "From both capacity brackets."];
  if (lower !== null) return [`≥ ${lower}×`, `${limitStyle[a.reason][1]}. Upper ratio open.`];
  if (upper !== null) return [`≤ ${upper}×`, `PHP baseline has a ${limitStyle[b.reason][1].toLowerCase()}. Lower ratio open.`];
  return ["Open at both ends", "Neither upper capacity bound was established."];
}

function baselineCard(candidate, base, provider) {
  const [ratio, bound] = capacityRatio(candidate, base);
  const a = atRate(candidate), b = atRate(base);
  const compared = a && b;
  const median = compared ? a.latency.median / b.latency.median : null;
  const low = compared ? a.latency.min / b.latency.max : null;
  const high = compared ? a.latency.max / b.latency.min : null;
  const cost = costFor(candidate, state.rate, provider);
  const baselineCost = costFor(base, state.rate, provider);
  return `<article>
    <h3>${entryLink(base)}</h3>
    <p><span class="ratio">${ratio}</span><strong class="small">Sustainable throughput ratio</strong><span class="meta">${bound}</span></p>
    ${compared ? `<p><strong>${median.toFixed(2)}×</strong> p95 latency
      ${tied(a.latency.median, b.latency.median) ? chip("Tie <5%", "tie") : ""}
      <span class="meta">Observed spread implies ${low.toFixed(2)}–${high.toFixed(2)}×</span></p>` : ""}
    ${cost && baselineCost ? `<p><strong>${(cost.month / baselineCost.month).toFixed(2)}×</strong> application compute estimate
      <span class="meta">${dollars(cost.month)} vs ${dollars(baselineCost.month)} · one VM${cost.passingPlans.length > 1 || baselineCost.passingPlans.length > 1 ? " · plan boundary crossed" : ""}</span></p>` : ""}
    <details><summary>Ratio inputs</summary>
      ${[candidate, base].map(entry => {
        const cap = capFor(entry), ref = atRate(entry);
        const links = [
          cap ? evidenceLink(descriptor, entry, cap, "Capacity lower bound") : "",
          cap ? evidenceLink(descriptor, entry, cap.candidate, "Other capacity candidate") : "",
          ref ? evidenceLink(descriptor, entry, ref, "Common-rate holds") : "",
        ].filter(Boolean);
        return `<p class="small"><strong>${h(entryName(entry))}</strong><br>${links.join(" · ") || "No measurements"}</p>`;
      }).join("")}
    </details>
  </article>`;
}

function phpPanel(variant) {
  const php = comparable.filter(entry => entry.language === "PHP");
  // The PHP references stay available when the channel filter selects a prerelease.
  const baselines = summary.entries.filter(entry => entry.language === "PHP" && eligible(entry));
  const candidates = comparable.filter(entry => entry.language !== "PHP");
  const candidate = candidates.find(entry => entry.id === state.candidate) || candidates[0];
  const provider = summary.price_tables.find(item => item.id === state.provider);
  const picker = candidate ? `<div class="pickers"><label>Non-PHP entry<select id="candidate">
    ${options(candidates.map(entry => [entry.id, entryName(entry)]), candidate.id)}
    </select></label></div>` : "";
  return `<section id="php" class="panel${variant === "php" ? " feature" : ""}">
    <div class="pick-head"><div><h2>PHP against the rest</h2>
      <p class="lede">Each ratio divides the selected entry’s measurement by one PHP baseline. Higher capacity and lower latency buy headroom in different ways.</p></div>${picker}</div>
    ${candidate && baselines.length ? `<p class="callout">${entryLink(candidate)} · ${chip(candidate.published_pin.channel)} · ${h(candidate.review.kind)} · ${h(candidate.review.status)}
        ${atRate(candidate) ? `· ${state.rate} arrivals/s · ${h(provider.label)}` : ""}</p>
      ${php.length < baselines.length ? '<p class="small muted">PHP baselines remain as references in this panel while the channel filter narrows the other views.</p>' : ""}
      <div class="tiles">${baselines.map(base => baselineCard(candidate, base, provider)).join("")}</div>
      <p class="small muted" style="margin-top:.75rem">Capacity ratios use observed bracket endpoints. Latency ranges use the smallest numerator over the largest denominator, and vice versa, across the five holds. These ranges describe observed variation.</p>`
     : '<p class="callout">Select a channel and result publication with an eligible non-PHP entry and a PHP baseline.</p>'}
  </section>`;
}

function heldPanel() {
  const entries = visibleEntries.filter(entry => !eligible(entry));
  return entries.length ? panel("held", "Entries held from this comparison",
    tabular("Original evidence remains accessible from the entry page", [["Entry and reviewed pin"], ["Reason"]],
      entries.map(entry => [entryIdentity(entry), annotationsFor(catalog, descriptor.id, entry.id)
        .filter(note => note.hold).map(note => h(note.disposition)).join("<br>") || "Publication gate unmet"]))) : "";
}

function methodology() {
  const ops = summary.operations.filter(op => op.share !== null).map(op => [`<code>${h(op.label)}</code>`, `${op.share}%`, h(op.actors)]);
  return `<div class="panel"><h2>Methodology and disclosures</h2>
    <p class="lede">${h(summary.workload)} · ${h(summary.dataset_scale)} · dataset revision <code>${h(summary.dataset_revision)}</code>. A condition fixes the workload, dataset revision, allocation and offered arrival schedule. The capacity search confirms entry-specific rates. Common-rate comparisons use the same offered schedule for every entry.</p>
    <h3>Capacity workload</h3>
    <p>One arrival schedules one HTTP operation through nginx. The mix models field and office activity together with 72% reads and 28% writes, including one bcrypt cost-12 sign-in per 200 arrivals. Report acknowledgement and readiness are timed separately. The harness mints fixture tokens per block and publishes no bearer values.</p>
    <p>Organisations are weighted 55% local contractor, 30% established contractor and 15% national operator. Targets are 70% popularity-weighted and 30% uniform after visibility checks. The plan preserves exact list totals and ordinary empty results, uses sized file transfers, and checks committed effects for seeded conflict pairs. The Enterprise dataset gives way to Growth only if the pilot establishes a database limit for most qualifying entries at baseline.</p>
    <details><summary>24 operation shares and actor assumptions</summary>
      <p>O stands for <code>/organisations/{organisationId}</code>. Mixed means 55% Technician, 30% Manager, 10% Viewer and 5% Administrator.</p>
      ${tabular("Planned shares of the capacity workload", [["HTTP operation"], ["Share"], ["Actor role"]], ops)}
      <p>Lists target 75% first pages, 20% second or third pages and 5% deeper offsets where available. Attachment uploads range from 24 KiB to 2 MiB. Reports mix project and organisation windows over seeded closed work. The named user journeys test compliance.</p>
    </details>
    <h3>Measurement and limits</h3>
    <p>Five Blocks use seeded plans and execution order. A capacity rate needs five determinate outcomes and three passes in five-minute holds. The foreground objective is p95 ≤ 250 ms, errors ≤ 0.1% and zero drops, with separate queue latency, reconciliation and drain gates. A dropped hold cannot contribute to scored medians. The under-5% tie uses the smaller comparable median as denominator.</p>
    <p>The planned benchmark machine is an otherwise idle, bare-metal Ryzen 9 9900X with 60 GB usable RAM and Ubuntu 26.04. The application, including nginx and workers, uses one of two unequal core groups. PostgreSQL, Redis when used, RustFS and k6 share the other group and an NVMe drive. Loopback networking and warm-cache holds limit what transfers to a multi-host deployment.</p>
    <p>Calibrated generator ceiling in this fixture: ${fmt(summary.generator_ceiling)} arrivals/s. Database, Redis and storage limits require corroborating evidence of service saturation. An unresolved or incomplete upper end stays open. The supporting allocations stay fixed and separate from the application allocation.</p>
    <details><summary>Supporting-process allocations</summary>
      ${tabular("Fixed across application allocations", [["Process"], ["Logical CPUs"], ["Memory cap"]], [
        ["PostgreSQL 18.7", "6", "16 GiB"], ["k6 2.4.0", "4", "8 GiB"],
        ["Redis 8.10.3, where used", "2 shared with RustFS", "2 GiB cgroup · 1 GiB Redis maxmemory"],
        ["RustFS 1.0.7", "2 shared with Redis", "4 GiB"],
      ], "")}
    </details>
    <h3>Review and scope</h3>
    <p>Publication requires a passed review, a qualifying entry and an Official run. The Idiomatic production profile uses shared nginx, direct PostgreSQL and up to 12 tuning configurations per entry. Laravel Rust motivated Web Benchmark and uses the same protocol. The profile filter confines comparisons to a single profile and rules revision.</p>
    <ul class="linklist">
      <li><a href="https://github.com/TLB-Labs/web-benchmark/issues/19">Measurement protocol</a></li>
      <li><a href="https://github.com/TLB-Labs/web-benchmark/issues/21">Capacity workload</a></li>
      <li><a href="https://github.com/TLB-Labs/web-benchmark/issues/24">Cost and context metrics</a></li>
      <li><a href="https://github.com/TLB-Labs/web-benchmark/issues/20">Records and corrections</a></li>
    </ul>
  </div>`;
}

function downloads() {
  return `<div class="panel"><h2>Downloads and reproduction</h2>
    <p class="lede"><a href="data/catalog.json" download>Static catalog · JSON</a> · format v${catalog.format_version}. Result publications keep separate IDs and summaries. These bundles contain compact synthetic attempt evidence. Official sample shards would use Parquet with Zstandard compression.</p>
    ${catalog.publications.map(pub => `<div class="download-card"><h3><code>${h(pub.id)}</code></h3>
      <p class="small muted">${h(pub.date)} · ${h(pub.state)}</p>
      <ul class="linklist">${pub.downloads.map(file => `<li><a href="${h(file.href)}" download>${h(file.label)}</a> <small class="muted">${fmt(file.bytes / 1024)} KiB</small></li>`).join("")}</ul>
    </div>`).join("")}
    <h3>Reproduce a displayed figure</h3>
    <ol>
      <li>Open the figure’s Evidence link to find the result publication, figure, series, Condition and contributing Attempt IDs.</li>
      <li>Download that publication’s bulk bundle. From the prototype directory, run <code>python3 audit.py data/${h(descriptor.id)}-bundle.zip</code> to verify the SHA-256 values and recompute a fixture figure. Add the evidence ID from the records page to select a specific series.</li>
      <li>For an official replay, use the pinned benchmark, harness, analysis code, entry and dataset revision from the manifest. Regenerate portable fixtures, verify inputs and hardware caps, then replay the recorded Block plan and compare the output with the recorded eligibility rules. The prototype demonstrates the audit path with synthetic rows.</li>
    </ol>
    <p class="small muted">Publication policy: MIT-0 for code and CC0 for published results. The correction register retains old summaries and states which result publication supersedes them.</p>
  </div>`;
}

function render() {
  document.body.className = `mode-${state.variant}`;
  layoutPicker.value = state.variant;
  visibleEntries = summary.entries.filter(entry => state.channel === "all" || entry.published_pin.channel === state.channel);
  comparable = visibleEntries.filter(eligible);
  const profile = catalog.profiles.find(item => item.id === summary.profile);
  const allocation = summary.allocations.find(item => item.id === state.allocation);
  document.getElementById("condition").textContent = `${summary.workload} · ${summary.dataset_scale} · ${summary.dataset_revision} · ${profile.label} · ${allocation.label} · ${comparable.length} of ${visibleEntries.length} entries shown in comparisons`;
  const recovery = () => panel("recovery", "Overload and recovery", recoveryBody());
  const order = variants[state.variant];
  document.getElementById("jump").innerHTML = order.map(([id, label]) => `<a href="#${id}">${label}</a>`).join("");
  if (state.variant === "capacity") {
    panels.innerHTML = `<div class="split">${capacityPanel("capacity")}${recovery()}</div>
      ${phpPanel("capacity")}${latencyPanel("capacity")}${costPanel()}${heldPanel()}`;
  } else if (state.variant === "rates") {
    panels.innerHTML = `${latencyPanel("rates")}${costPanel()}${capacityPanel("rates")}${phpPanel("rates")}${heldPanel()}`;
  } else {
    panels.innerHTML = `${phpPanel("php")}${capacityPanel("php")}${latencyPanel("php")}${costPanel()}${heldPanel()}`;
  }
  const affected = catalog.annotations.find(note => note.publication_id === descriptor.id && note.superseded_by);
  if (affected) {
    panels.insertAdjacentHTML("afterbegin", `<p class="callout">${h(affected.disposition)}
      <a href="${h(url("index.html", { ...state, publication: affected.superseded_by }, "#comparison"))}">View superseding result publication</a></p>`);
  }
  document.getElementById("methodology").innerHTML = methodology();
  document.getElementById("downloads").innerHTML = downloads();
}

function setFilters() {
  filters.profile.value = summary.profile;
  filters.publication.value = summary.id;
  state.allocation = setSelect(filters.allocation, summary.allocations.map(item => [item.id, item.label]), state.allocation);
  if (summary.reference_rates.length && state.allocation === "baseline") {
    filters.rate.disabled = false;
    state.rate = setSelect(filters.rate, summary.reference_rates.map(rate => [rate, `${rate} arrivals/s${Number(rate) > 50 ? " · high" : ""}`]),
      summary.reference_rates.includes(state.rate) ? state.rate : "50");
  } else {
    filters.rate.disabled = true;
    setSelect(filters.rate, [["", "Unavailable"]], "");
  }
  state.channel = setSelect(filters.channel, [["all", "All channels"], ...["stable", "beta", "dev"].map(c => [c, c])], state.channel);
  if (!summary.operations.some(operation => operation.id === state.operation)) state.operation = summary.operations[0].id;
  if (!summary.price_tables.some(provider => provider.id === state.provider)) state.provider = summary.price_tables[0].id;
}

async function selectPublication(publication, updateUrl = true) {
  const request = ++requestNumber;
  const newSummary = await publicationData(publication);
  if (request !== requestNumber) return;
  descriptor = publication;
  summary = newSummary;
  state.publication = descriptor.id;
  state.profile = summary.profile;
  setFilters();
  if (updateUrl) syncURL();
  render();
}

function shiftVariant(offset) {
  const keys = Object.keys(variants);
  state.variant = keys[(keys.indexOf(state.variant) + offset + keys.length) % keys.length];
  syncURL();
  render();
}

async function start() {
  catalog = await catalogData();
  const available = catalog.profiles.filter(profile => catalog.publications.some(pub => pub.profile === profile.id));
  document.getElementById("profile-filter").hidden = available.length <= 1;
  filters.profile.innerHTML = options(available.map(profile => [profile.id, profile.label]), state.profile || catalog.default_profile);
  filters.publication.innerHTML = options(catalog.publications.map(pub => [pub.id, `${pub.id} · ${pub.state}`]), state.publication);
  const publication = catalog.publications.find(pub => pub.id === state.publication) ||
    catalog.publications.find(pub => pub.profile === filters.profile.value);
  await selectPublication(publication, false);
  if (location.hash.length > 1) document.getElementById(location.hash.slice(1))?.scrollIntoView();
}

filterForm.addEventListener("change", event => {
  if (!summary) return;
  const { name, value } = event.target;
  if (name === "publication" || name === "profile") {
    const selected = catalog.publications.find(pub => pub[name === "profile" ? "profile" : "id"] === value);
    selectPublication(selected).catch(loadError);
  } else {
    state[name] = value;
    setFilters();
    syncURL();
    render();
  }
});
panels.addEventListener("change", event => {
  if (!["candidate", "operation", "provider"].includes(event.target.id)) return;
  const { id, value } = event.target;
  state[id] = value;
  syncURL();
  render();
  document.getElementById(id)?.focus({ preventScroll: true });
});
layoutPicker.addEventListener("change", () => {
  if (!summary) return;
  state.variant = layoutPicker.value;
  syncURL();
  render();
});
document.getElementById("prev-layout").addEventListener("click", () => { if (summary) shiftVariant(-1); });
document.getElementById("next-layout").addEventListener("click", () => { if (summary) shiftVariant(1); });
document.addEventListener("keydown", event => {
  if (!summary || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey ||
      event.target.closest("input, select, textarea, [contenteditable], .scroll")) return;
  if (["ArrowLeft", "ArrowRight"].includes(event.key)) {
    event.preventDefault();
    shiftVariant(event.key === "ArrowLeft" ? -1 : 1);
  }
});

start().catch(loadError);
