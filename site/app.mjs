import {allocations, badge, channel, esc, link, loadAsset, loadEvidence, loadPublication, name,
  options, ordered, phpEntries, providers, rateLabel, readJson, url, views} from "./data.mjs";
import {records} from "./evidence.mjs";
import {capacityView, entriesView, methodology, phpView, ratesView} from "./views.mjs";

const main = document.getElementById("main");
const nav = document.getElementById("navigation");
const theme = document.getElementById("theme");
const renderers = {php: phpView, capacity: capacityView, rates: ratesView, entries: entriesView, records, methodology};
const themes = ["system", "light", "dark"];
const filter = (id, label, values, value) =>
  `<label>${label}<select data-filter="${id}">${options(values, value)}</select></label>`;
const choice = (value, values, fallback) => values.includes(value) ? value : fallback;
let activeRender = 0;

function stateFromUrl() {
  const query = new URLSearchParams(location.search);
  return {
    publication: query.get("publication"),
    view: choice(query.get("view"), Object.keys(views), "php"),
    allocation: choice(query.get("allocation"), Object.keys(allocations), "baseline"),
    rate: query.get("rate") ?? "50",
    channel: choice(query.get("channel"), ["all", "stable", "beta", "dev"], "all"),
    candidate: query.get("candidate") ?? "laravel-rust/tokio",
    provider: choice(query.get("provider"), Object.keys(providers), "ec2"),
    capacityMetric: choice(query.get("capacityMetric"), ["correctCompletionsPerSecond", "p95NS"], "correctCompletionsPerSecond"),
    operation: query.get("operation"),
    entry: query.get("entry"),
    series: query.get("series"),
    condition: query.get("condition"),
    attempt: query.get("attempt"),
    theme: choice(query.get("theme"), themes, "system"),
  };
}

function applyTheme(state) {
  document.documentElement.dataset.theme = state.theme;
  theme.value = state.theme;
}

function filters(ctx) {
  const {state, edition} = ctx;
  const controls = [];
  if (ctx.catalog.publications.length) controls.push(filter("publication", "Result publication",
    ctx.catalog.publications.map(item => [item.id, `${item.id} · ${item.status}`]), edition?.id));
  if (ctx.summary && ["php", "capacity", "rates"].includes(state.view)) {
    const channels = [["all", "All channels"], ["stable", "Stable"], ["beta", "Beta"], ["dev", "Dev"]];
    if (state.view !== "rates") controls.push(filter("allocation", "Allocation",
      [...new Set(["baseline", ...ctx.campaign.allocations])].map(id => [id, allocations[id]]), state.allocation));
    controls.push(filter("channel", "Channel", channels, state.channel));
    if (state.view !== "capacity") controls.push(filter("rate", "Reference rate", ctx.rates.map(rate =>
      [rate, rateLabel(rate)]), state.rate), filter("provider", "Price provider", Object.entries(providers), state.provider));
    if (state.view === "php" && ctx.candidates.length) controls.push(filter("candidate", "Selected entry",
      ctx.candidates.map(id => [id, name(ctx, id)]), state.candidate));
  }
  if (state.view === "entries") controls.push(filter("entry", "Entry", [["", "Entry inventory"], ...ctx.ids.map(id =>
    [id, name(ctx, id)])], state.entry ?? ""));
  if (state.view === "records" && ctx.summary) controls.push(filter("series", "Series evidence",
    [["", "Choose a series"], ...ctx.summary.series.map(row => [row.id,
      `${name(ctx, row.entry)} · ${row.executionGroup} · ${allocations[row.allocation]} · ${rateLabel(row.offeredRate)}`])],
    state.series ?? ""));
  return controls.length ? `<div class="filters" role="group" aria-label="View filters">${controls.join("")}</div>` : "";
}

function title(ctx) {
  const {state, edition, campaign} = ctx;
  const heading = state.view === "entries" && state.entry ? name(ctx, state.entry) : views[state.view];
  document.title = `${heading} · Web Benchmark`;
  const status = edition ? [
    badge(edition.kind === "synthetic" ? "Synthetic publication" : edition.status === "current" ? "Official result publication" : "Official publication"),
    edition.status === "current" ? "" : badge(edition.status, "caution"),
  ].join(" ") : "";
  return `<header class="page-heading">
    <div class="edition-line">${status}
      ${edition ? `<span>${esc(edition.id)} · <time datetime="${esc(edition.publishedAt)}">${esc(edition.publishedAt.slice(0, 10))}</time></span>` : ""}
      ${edition?.kind === "synthetic" ? "<span>Site verification evidence</span>" : ""}
    </div>
    <h1>${esc(heading)}</h1>
    ${campaign ? `<p>Idiomatic production · ${esc(campaign.dataset.scale)} dataset revision ${campaign.dataset.revision} ·
      protocol v${campaign.protocolVersion}</p>` : ""}
  </header>`;
}

function banner(ctx) {
  const {edition, state} = ctx;
  if (!edition) return "<p class='notice'>No result publications are available yet.</p>";
  if (edition.status === "withdrawn") return "<p class='notice'>This result publication was withdrawn. Its annotations remain available in Records &amp; downloads.</p>";
  if (edition.status !== "current") return `<p class="notice">This result publication is ${esc(edition.status)}.
    ${link(state, {view: "records", series: null, condition: null, attempt: null}, "Publication annotations")}</p>`;
  return "";
}

function configure(ctx) {
  const {state, summary, campaign} = ctx;
  ctx.ids = ordered([...Object.keys(ctx.site?.inventory ?? {}), ...Object.keys(campaign?.entries ?? {})]);
  ctx.candidates = ctx.ids.filter(id => !phpEntries.includes(id) &&
    (state.channel === "all" || channel(ctx, id) === state.channel));
  state.candidate = choice(state.candidate, ctx.candidates, ctx.candidates[0]);
  state.entry = choice(state.entry, ctx.ids, null);
  if (!summary) return;
  ctx.rates = [...new Set(["10", "50", summary.referenceRates.high].filter(Boolean))];
  state.rate = choice(state.rate, ctx.rates, "50");
  state.allocation = choice(state.allocation, campaign.allocations, campaign.allocations[0]);
  if (state.view !== "rates") return;
  const operations = scopedOperations(ctx);
  ctx.operations = [...operations].sort();
  state.operation = choice(state.operation, ctx.operations, operations.has("getWorkOrder") ? "getWorkOrder" : ctx.operations[0]);
}

function scopedOperations(ctx) {
  const operations = new Set();
  for (const row of ctx.summary.series) {
    if (row.executionGroup !== "reference" || row.offeredRate !== ctx.state.rate ||
        (ctx.state.channel !== "all" && ctx.state.channel !== channel(ctx, row.entry))) continue;
    for (const id of row.selectedAttemptIds) {
      const hold = ctx.phases.get(id)?.find(phase => phase.id === "hold");
      for (const operation of Object.keys(hold?.foreground?.operations ?? {})) operations.add(operation);
    }
  }
  return operations;
}

function viewLinks(state) {
  nav.innerHTML = Object.entries(views).map(([id, label]) => `<a href="${esc(url(state,
    {view: id, entry: null, series: null, condition: null, attempt: null}))}"${id === state.view ? ' aria-current="page"' : ""}>
    ${esc(label)}</a>`).join("");
}

function revealHash() {
  const target = [...document.querySelectorAll("[id]")].find(node => encodeURIComponent(node.id) === location.hash.slice(1));
  if (!target) return;
  for (let element = target; element && element !== main; element = element.parentElement) {
    if (element instanceof HTMLDetailsElement) element.open = true;
  }
  target.scrollIntoView();
}

async function render(focus) {
  const token = ++activeRender;
  const state = stateFromUrl();
  applyTheme(state);
  viewLinks(state);
  main.setAttribute("aria-busy", "true");
  try {
    const catalog = await readJson("catalog.json");
    catalog.publications.sort((a, b) => b.publishedAt.localeCompare(a.publishedAt) || a.id.localeCompare(b.id));
    const edition = catalog.publications.find(row => row.id === state.publication) ??
      catalog.publications.find(row => row.status === "current" && row.kind === "official") ??
      catalog.publications.find(row => row.status === "current") ?? catalog.publications[0];
    const ctx = {catalog, edition, state, site: catalog.site};
    if (edition) state.publication = edition.id;
    if (edition?.summary) {
      Object.assign(ctx, await loadPublication(edition));
      const needsEvidence = ["php", "capacity", "rates", "records"].includes(state.view);
      const [evidence, prices, gates] = await Promise.all([
        needsEvidence ? loadEvidence(ctx.manifest) : null,
        state.view === "rates" ? loadAsset(ctx.manifest, "prices") : null,
        state.view === "entries" && state.entry ? loadAsset(ctx.manifest, "gates") : null,
      ]);
      Object.assign(ctx, evidence, {prices, gates});
    }
    if (token !== activeRender) return;
    configure(ctx);
    const canonical = url(state) + location.hash;
    if (canonical !== location.search + location.hash) history.replaceState(null, "", canonical);
    viewLinks(state);
    const view = ctx.summary || ["entries", "records", "methodology"].includes(state.view) ? renderers[state.view](ctx) :
      link(state, {view: "entries"}, "Browse the entry inventory");
    main.innerHTML = title(ctx) + filters(ctx) + banner(ctx) + view;
    if (focus) main.querySelector(`[data-filter="${focus}"]`)?.focus({preventScroll: true});
    if (location.hash) revealHash();
  } catch (error) {
    if (token !== activeRender) return;
    main.innerHTML = `<h1>Results unavailable</h1><p role="alert">${esc(error.message)}</p>`;
  } finally {
    if (token === activeRender) main.removeAttribute("aria-busy");
  }
}

main.addEventListener("change", event => {
  const id = event.target.dataset.filter;
  if (!id) return;
  const state = stateFromUrl();
  const changes = {[id]: event.target.value};
  if (id === "publication" || id === "series") Object.assign(changes, {condition: null, attempt: null});
  if (id === "publication") changes.series = null;
  history.pushState(null, "", url(state, changes));
  render(id);
});

theme.addEventListener("change", () => {
  const state = stateFromUrl();
  state.theme = theme.value;
  history.replaceState(null, "", url(state) + location.hash);
  applyTheme(state);
  viewLinks(state);
  // Navigation links inside the active view also carry the theme.
  for (const anchor of main.querySelectorAll('a[href^="?"]')) {
    const next = new URL(anchor.href);
    next.searchParams.set("theme", state.theme);
    anchor.href = next.search + next.hash;
  }
});
addEventListener("popstate", () => render());
render();
