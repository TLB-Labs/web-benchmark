import {assetLink, badge, entryLink, esc, link, num, rateLabel, seriesById, word} from "./data.mjs";

const list = items => `<ul class="plain-list">${items.map(item => `<li>${item}</li>`).join("")}</ul>`;
export const jsonDetails = (title, object) =>
  `<details><summary>${esc(title)}</summary><pre>${esc(JSON.stringify(object, null, 2))}</pre></details>`;
export const recordLink = (ctx, name, label) => assetLink(ctx.manifest?.assets.find(row => row.name === name), label);

export function table(caption, headings, rows) {
  return `<div class="table-scroll" tabindex="0" role="region" aria-label="${esc(caption)}">
    <table><caption>${esc(caption)}</caption><thead><tr>${headings.map(heading =>
      `<th scope="col">${esc(heading)}</th>`).join("")}</tr></thead><tbody>${rows.map(([first, ...cells]) =>
      `<tr><th scope="row">${first}</th>${cells.map(cell => `<td>${cell}</td>`).join("")}</tr>`).join("")}
    </tbody></table></div>`;
}

export function attemptLink(ctx, id, label, series = null) {
  const attempt = ctx.attempts.get(id);
  return link(ctx.state, {view: "records", series, condition: attempt?.conditionId, attempt: id}, label,
    `attempt-${id}`);
}

function shards(ctx, id) {
  const records = Object.values(ctx.shards[id] ?? {}).flat().map(name => ctx.assets.get(name)).filter(Boolean);
  return records.length ? list(records.map(asset => {
    const c = asset.coverage;
    return `${assetLink(asset)} <span class="muted">${num(asset.bytes)} bytes · ${num(c.rows)} rows · ordinals
      ${num(c.first)}–${num(c.last)}${c.phase ? ` · ${esc(word(c.phase))}` : ""}</span>
      <details><summary>Shard descriptor</summary><pre>${esc(JSON.stringify(asset, null, 2))}</pre></details>`;
  })) : "<p>No raw shards were recorded for this attempt.</p>";
}

function phaseRows(ctx, attempt) {
  return (ctx.phases.get(attempt.id) ?? []).map(phase => {
    const pooled = phase.foreground?.pooled;
    return [esc(word(phase.id)), rateLabel(phase.rate), esc(phase.coverage),
      num(phase.durationSeconds), num(phase.counts.scheduled), num(phase.counts.correct),
      pooled?.p95Infinite ? "∞" : num(pooled?.p95NS, 1e6), pooled?.p99Infinite ? "∞" : num(pooled?.p99NS, 1e6)];
  });
}

export function attemptOutcome(attempt) {
  return attempt ? `${word(attempt.classification.observed)} · ${word(attempt.classification.attribution)}` : "No attempt";
}

export function attemptDetail(ctx, id) {
  const attempt = ctx.attempts.get(id);
  const condition = ctx.conditions.get(attempt.conditionId);
  const classification = attempt.classification;
  return `<details class="record" id="attempt-${esc(id)}"${ctx.state.attempt === id ? " open" : ""}>
    <summary>${attempt.replaces ? "Replacement attempt" : "Attempt"} <code>${esc(id)}</code>
      ${badge(attemptOutcome(attempt), classification.observed === "incomplete" ? "caution" : "")}</summary>
    <p>Block ${condition.blockId} · ${rateLabel(condition.offeredRate)} · ${esc(attempt.startedAt)}</p>
    ${attempt.replaces ? `<p>Replaces ${attemptLink(ctx, attempt.replaces, attempt.replaces, ctx.state.series)}.</p>` : ""}
    ${classification.reasons.length ? `<p>${esc(classification.reasons.map(word).join(" · "))}</p>` : ""}
    ${table("Attempt phases", ["Phase", "Offered rate", "Coverage", "Seconds", "Scheduled", "Correct", "p95 (ms)", "p99 (ms)"],
      phaseRows(ctx, attempt))}
    ${jsonDetails("Classification, eligibility and resource evidence", {
      classification, resources: attempt.resources, reconciliation: attempt.reconciliation, queue: attempt.queue,
      overload: attempt.overload, environment: attempt.environment, configuration: attempt.configuration,
      qualification: attempt.qualification, calibration: attempt.calibration,
    })}
    <h4>Raw Parquet shards</h4>${shards(ctx, id)}
  </details>`;
}

function conditionDetail(ctx, condition) {
  const focused = Number(ctx.state.condition) === condition.id || condition.attempts.includes(ctx.state.attempt);
  return `<details class="record" id="condition-${condition.id}"${focused ? " open" : ""}>
    <summary>Block ${condition.blockId} · Condition ${condition.id} · ${rateLabel(condition.offeredRate)}
      ${condition.skipReason ? badge(word(condition.skipReason), "caution") : ""}</summary>
    ${jsonDetails("Condition record", condition)}
    ${condition.attempts.length ? condition.attempts.map(id => attemptDetail(ctx, id)).join("") : "<p>No attempt was recorded.</p>"}
  </details>`;
}

function evidenceDetail(ctx) {
  const attempt = ctx.attempts.get(ctx.state.attempt);
  const requestedCondition = ctx.conditions.get(attempt?.conditionId ?? Number(ctx.state.condition));
  const row = seriesById(ctx, ctx.state.series) ?? (requestedCondition && ctx.summary.series.find(item =>
    item.conditionIds.includes(requestedCondition.id)));
  if (!row) {
    return ctx.state.series || ctx.state.condition || ctx.state.attempt ?
      '<p class="notice">This evidence ID is unavailable in the selected result publication.</p>' : "";
  }
  return `<section class="panel" id="evidence">
    <h2>Series evidence</h2>
    <p>${entryLink(ctx, row.entry)} · ${esc(word(row.executionGroup))} · ${rateLabel(row.offeredRate)}</p>
    <p class="muted">Series ID <code>${esc(row.id)}</code> · ${row.passes} passes · ${row.determinate} determinate · ${row.scheduled} conditions</p>
    ${row.conditionIds.map(id => conditionDetail(ctx, ctx.conditions.get(id))).join("")}
  </section>`;
}

export function annotations(ctx, corrections = ctx.edition?.corrections ?? []) {
  if (!corrections.length) return "";
  return `<section class="panel">
    <h2>Publication annotations</h2>
    ${list(corrections.map(row => `<time datetime="${esc(row.date)}">${esc(row.date)}</time>
      ${badge(word(row.disposition), "caution")} ${row.entry ? entryLink(ctx, row.entry) : ""}
      ${row.allocation ? ` · ${esc(word(row.allocation))}` : ""} · ${esc(row.author)}
      <p>${esc(row.reason)}</p><p><a href="${esc(row.issue)}">Issue and evidence</a>
      ${row.replacementPublicationId ? ` · ${link(ctx.state, {publication: row.replacementPublicationId,
        series: null, condition: null, attempt: null}, "Replacement result publication")}` : ""}
      ${row.replacesCorrection ? ` · Lifts ${esc(row.replacesCorrection)}` : ""}</p>
      <p class="muted">Evidence SHA-256 <code>${esc(row.evidenceSha256)}</code></p>`))}
  </section>`;
}

export function records(ctx) {
  const publicationList = `<section class="panel"><h2>Publication history</h2>${list(ctx.catalog.publications.map(edition =>
    `${link(ctx.state, {publication: edition.id, series: null, condition: null, attempt: null}, edition.id)}
    · <time datetime="${esc(edition.publishedAt)}">${esc(edition.publishedAt.slice(0, 10))}</time>
    ${badge(edition.status)} ${edition.kind === "synthetic" ? badge("Synthetic") : ""}`))}</section>`;
  if (!ctx.manifest) return publicationList + annotations(ctx);
  const assets = ctx.manifest.assets;
  const groups = Object.groupBy(assets, asset => asset.release);
  const downloadList = list(Object.entries(groups).map(([release, items]) => {
    const locator = items[0].locator;
    const releaseUrl = locator.startsWith("https://github.com/") ?
      locator.slice(0, locator.lastIndexOf("/")).replace("/releases/download/", "/releases/tag/") : null;
    return `<details><summary>${esc(release)} · ${items.length} files</summary>
      ${releaseUrl ? `<p><a href="${esc(releaseUrl)}">Immutable release assets</a></p>` : ""}
      ${list(items.map(asset => `${assetLink(asset)} <span class="muted">${num(asset.bytes)} bytes</span>`))}
    </details>`;
  }));
  const checksum = ctx.edition.manifest.replace(/\.json$/, ".sha256");
  return `${evidenceDetail(ctx)}
    <section class="panel">
      <h2>Downloads</h2>
      <div class="inline-links"><a href="${esc(ctx.edition.manifest)}" download>Publication manifest</a>
        <a href="${esc(checksum)}" download>SHA-256 checksum manifest</a>
        <a href="verify.sh" download>Verification script</a></div>
      <p>Download the release assets into one directory, keeping their filenames. Run the verification script from that directory.</p>
      <pre>sh verify.sh ${esc(ctx.edition.id)}.sha256</pre>
      <p>To recompute the result summary and check record links, run <code>wb verify</code> with the locked platform toolchain.</p>
      <pre>uv run --locked --project platform wb verify --manifest ${esc(ctx.edition.id)}.json --assets .</pre>
      ${downloadList}
    </section>${annotations(ctx)}${publicationList}`;
}
