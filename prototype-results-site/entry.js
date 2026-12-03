"use strict";

const main = document.getElementById("main");
const stack = {
  "laravel-fpm": "Eloquent, Form Requests and policies · Sanctum · Horizon on Redis · Flysystem S3",
  "laravel-octane": "Eloquent, Form Requests and policies · Sanctum · Horizon on Redis · Flysystem S3",
  "symfony-fpm": "Plain controllers, Validator DTOs, voters and Doctrine ORM · Messenger Doctrine on PostgreSQL · Flysystem S3",
  "symfony-worker": "Plain controllers, Validator DTOs, voters and Doctrine ORM · Messenger Doctrine on PostgreSQL · Flysystem S3",
  "laravel-rust": "First-party ORM, validation, PostgreSQL queue and S3 driver · RequestGuard with an application token repository",
  "axum": "SQLx and validator · Tower middleware · Apalis on PostgreSQL · object_store for S3",
  "loco": "SeaORM · Loco request integration · Loco PostgreSQL queue with reaper · OpenDAL S3",
  "go-http": "ServeMux and http.Server · sqlc and pgx · River on PostgreSQL · AWS SDK for Go v2",
  "gin": "Gin on http.Server · sqlc and pgx · River on PostgreSQL · AWS SDK for Go v2",
  "django": "Django REST Framework, synchronous ORM and Gunicorn gthread · Celery on Redis · boto3",
  "fastapi": "SQLModel on SQLAlchemy, synchronous endpoints and Uvicorn · Celery on Redis · boto3",
};

function recordPanel(id, title, content) {
  return `<section class="panel" id="${id}"><h2>${title}</h2>${content}</section>`;
}

function definition(rows) {
  return `<dl>${rows.map(([label, value]) => `<dt>${h(label)}</dt><dd>${value}</dd>`).join("")}</dl>`;
}

function openEntry(publication, entry) {
  const params = new URLSearchParams(query);
  params.delete("evidence");
  params.delete("series");
  params.set("publication", publication);
  return url("entry.html", params);
}

function annotationCard(note, entry) {
  return `<article class="subpanel"><h3>${h(note.reason)}</h3>
    <p class="small muted"><time datetime="${h(note.date)}">${h(note.date)}</time> · ${h(note.author)} · <code>${h(note.publication_id)}</code></p>
    <p>${h(note.disposition)}</p>
    <p class="small">Affected IDs <code>${note.affected_ids.map(h).join(", ")}</code> · <a href="${h(note.evidence_href)}">Annotation evidence</a>
    ${note.superseded_by ? `· <a href="${h(openEntry(note.superseded_by, entry))}">Superseding entry page</a>` : ""}</p>
  </article>`;
}

function contextMetrics(entry, full = false) {
  const context = entry.context;
  return definition([
    ["Lines of code", `${fmt(context.shared_source_lines)} maintained source · ${fmt(context.migration_lines)} migration · ${fmt(context.config_lines)} config/deployment
      <span class="meta">cloc 2.10. PHP runtime entries share implementation source and migration counts.</span>`],
    ["Dependencies", `${fmt(context.direct_dependencies)} direct · ${fmt(context.transitive_dependencies)} transitive-only · ${fmt(context.direct_dependencies + context.transitive_dependencies)} total`],
    ["Image size", `${fmt(context.image_mib)} MiB compressed, deduplicated application layers`],
    ["Build time", `${spread(context.build_seconds, "s")}<span class="meta">3/3 cold builds · ${context.build_seconds.runs.map(fmt).join(" · ")} s</span>`],
    ["Cold start", `${spread(context.cold_seconds, "s")}<span class="meta">10/10 starts to first correct response${full ? ` · ${context.cold_seconds.runs.map(fmt).join(" · ")} s` : ""}</span>`],
  ]);
}

function entryPage(catalog, descriptor, summary, entry) {
  const published = entry.published_pin;
  const current = catalog.current_pins[entry.id];
  const profile = catalog.profiles.find(item => item.id === summary.profile);
  const notes = catalog.annotations.filter(note => note.affected_ids.includes(entry.id));
  const hold = annotationsFor(catalog, descriptor.id, entry.id).find(note => note.hold);
  const history = catalog.publications.filter(pub => pub.id !== descriptor.id && pub.profile === descriptor.profile && pub.state === "Superseded");
  const inSuperseded = descriptor.state === "Superseded";
  const updated = published.ref !== current.ref || published.channel !== current.channel || published.runtime !== current.runtime;
  const intro = `<header class="intro">
    <p class="eyebrow">Entry · ${h(profile.label)}</p>
    <h1>${h(entryName(entry))}</h1>
    <p>${h(entry.language)} · <code>${h(descriptor.id)}</code> · ${h(descriptor.state)}</p>
  </header>`;
  return intro + recordPanel("pin", "Pins and review", `<div class="entry-pins">
    <div><h3>Current pin ${chip(current.channel)}</h3>${pinText(current)}</div>
    <div><h3>${inSuperseded ? "Historical pin" : "Pin used for this result publication"} ${chip(published.channel)}</h3>${pinText(published)}</div>
  </div>
  ${updated ? '<p class="callout">The current pin differs from the recorded pin. Review and measurement are tied to the pin recorded here.</p>' : ""}
  ${definition([
    ["Review kind", h(entry.review.kind)], ["Review status", h(entry.review.status)],
    ["Qualifying status", h(entry.qualification.status)],
    ["Open challenges", hold ? `<a href="${h(hold.evidence_href)}">Report readiness classification</a>
      <span class="meta">${h(hold.disposition)}</span>` : "None recorded for this result publication"],
    ["Known limitations", `<ul>${entry.known_limitations.map(note => `<li>${h(note)}</li>`).join("")}</ul>`],
  ])}
  <ul class="linklist">
    <li><a href="${h(entry.source_record)}">Source record</a></li>
    <li><a href="${h(entry.review.href)}">Review record</a></li>
    <li><a href="${h(entry.review.tuning_href)}">Tuning sweep</a></li>
    <li><a href="${h(entry.qualification.href)}">Qualifying evidence</a></li>
  </ul>
  ${history.filter(pub => notes.some(note => note.publication_id === pub.id)).map(pub =>
    `<p><a href="${h(openEntry(pub.id, entry))}">Historical result publication · ${h(pub.id)}</a></p>`).join("")}`) +
  recordPanel("context", "Implementation and deployment context",
    `<p class="lede">These five measurements describe the implementation and its deployed artifacts. They carry no rank or score.</p>
     ${contextMetrics(entry)}
     <p><a href="${h(entry.context.evidence_href)}">Context measurement record</a></p>`) +
  recordPanel("annotations", "Correction annotations", notes.length
    ? `<p class="lede">Dated additions to the correction register preserve the original publication and review.</p>${notes.map(note => annotationCard(note, entry)).join("")}`
    : "<p>No corrections recorded for this entry.</p>");
}

function auditValue(value) {
  if (value === null) return "Unobserved or unused";
  if (typeof value === "number") return fmt(value);
  if (typeof value === "boolean") return value ? "Yes" : "No";
  return h(value);
}

async function figureRecord(descriptor, summary) {
  const id = query.get("evidence");
  if (!id) return "";
  const file = descriptor.downloads.find(file => file.role === "evidence");
  const evidence = (await readJSON(file.href)).series[id];
  if (!evidence) return recordPanel("figure", "Figure evidence", "<p>Evidence ID unavailable in this result publication.</p>");
  const series = query.get("series") || evidence.series_id;
  const figure = summary.figures.find(item => item.id === (series.startsWith("cost.") ? "cost" : evidence.figure_id));
  return recordPanel("figure", "Figure evidence", `${definition([
    ["Figure", `${h(figure.label)} · <code>${h(figure.id)}</code> · ${h(figure.units)}`],
    ["Series ID", `<code>${h(series)}</code>`], ["Evidence ID", `<code>${h(id)}</code>`],
    ["Result publication", `<code>${h(evidence.publication_id)}</code>`],
    ["Campaign", `<code>${h(evidence.campaign_id)}</code>`], ["Condition", `<code>${h(evidence.condition_id)}</code>`],
  ])}
  <h3>Five Blocks</h3>
  ${evidence.blocks.map(block => `<details>
    <summary>Block ${h(block.block_id.split("-").at(-1))} · ${h(block.outcome)}</summary>
    ${definition(Object.entries(block).map(([key, value]) => [key.replaceAll("_", " "), auditValue(value)]))}
  </details>`).join("")}
  <p><a href="${h(file.href)}" download>Download all attempt and figure evidence for this result publication</a></p>`);
}

async function recordsPage(catalog, descriptor, summary, entry) {
  const notes = annotationsFor(catalog, descriptor.id, entry.id);
  const hold = notes.find(note => note.hold);
  return `<header class="intro"><p class="eyebrow">Records · ${h(descriptor.id)}</p><h1>${h(entryName(entry))}</h1>
    <p><a href="${h(openEntry(descriptor.id, entry))}">Open entry page</a></p></header>` +
    await figureRecord(descriptor, summary) +
    recordPanel("source", "Source record", `${definition([
      ["Framework pin and runtime", pinText(entry.published_pin)],
      ["Channel", h(entry.published_pin.channel)],
      ["Production choices", h(stack[entry.id])],
      ["Known limitations", h(entry.known_limitations.join(" "))],
      ["Profile rules", `<code>${h(summary.profile_rules_revision)}</code>`],
      ["Dataset and workload", `<code>${h(summary.dataset_revision)}</code> · <code>${h(summary.workload_revision)}</code>`],
    ])}
    <p>This source record illustrates how a publication ties production choices to a pin. The linked decisions describe the planned stack and version policy.</p>
    <p><a href="https://github.com/TLB-Labs/web-benchmark/issues/16">Production stack choices</a> ·
      <a href="https://github.com/TLB-Labs/web-benchmark/issues/17">Channels and pinning policy</a></p>`) +
    recordPanel("review", "Review record", `${definition([
      ["Review kind", h(entry.review.kind)], ["Review status", h(entry.review.status)],
      ["Scope", "Published pin, frozen production configuration, allocations, queue and data-access choices"],
      ["Reviewed", `<time datetime="${h(descriptor.date)}">${h(descriptor.date)}</time> · synthetic review`],
      ["Challenge", hold ? '<a href="#challenge">Open challenge</a>' : "None for this result publication"],
    ])}`) +
    recordPanel("tuning", "Tuning sweep", "<p>The official source record would link each of up to 12 configurations, the finalist attempts, and the reason for choosing the frozen configuration. This fixture has no tuning trials.</p>") +
    recordPanel("qualification", "Qualifying evidence", `<p>The fixture entry is marked <strong>${h(entry.qualification.status)}</strong>. The official record would cite the compliance suite commit and evidence for the exact frozen configuration.</p>`) +
    recordPanel("context", "Context measurement record", contextMetrics(entry, true)) +
    (hold ? recordPanel("challenge", "Open challenge", `<p>${h(hold.reason)}</p><p>${h(hold.disposition)}</p>
      <p><a href="https://github.com/TLB-Labs/web-benchmark/issues/16">Challenge and review policy</a></p>`) : "");
}

async function start() {
  const catalog = await catalogData();
  const descriptor = catalog.publications.find(item => item.id === query.get("publication")) || catalog.publications[0];
  const summary = await publicationData(descriptor);
  const entry = summary.entries.find(item => item.id === (query.get("entry") || "laravel-rust"));
  const back = new URLSearchParams(query);
  back.delete("entry");
  back.delete("evidence");
  back.delete("series");
  document.getElementById("back").href = url("index.html", back, "#comparison");
  if (!entry) {
    main.innerHTML = '<p class="callout">This entry is absent from the selected result publication. <a href="index.html">Browse comparisons</a>.</p>';
    return;
  }
  document.title = `${entryName(entry)} · ${main.hasAttribute("data-records") ? "Evidence" : "Entry"} · Web Benchmark`;
  main.innerHTML = main.hasAttribute("data-records")
    ? await recordsPage(catalog, descriptor, summary, entry) : entryPage(catalog, descriptor, summary, entry);
  if (location.hash.length > 1) document.getElementById(location.hash.slice(1))?.scrollIntoView();
}

start().catch(loadError);
