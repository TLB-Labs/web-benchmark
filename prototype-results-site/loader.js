"use strict";

const query = new URLSearchParams(location.search);
const catalogHref = "data/catalog.json";
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
const usd = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const fmt = value => number.format(value);
const dollars = value => usd.format(value);

function h(value) {
  return String(value ?? "").replace(/[&<>"']/g, character =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[character]);
}

function url(path, params, hash = "") {
  return `${path}?${new URLSearchParams(params)}${hash}`;
}

let fileFixtures;
function loadLocalScript(src, key) {
  return new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = src;
    script.onload = () => resolve(window[key]);
    script.onerror = reject;
    document.head.append(script);
  });
}

async function readJSON(href) {
  if (location.protocol === "file:") {
    if (href.endsWith("-evidence.json")) return loadLocalScript(href.replace(/\.json$/, ".js"), "FILE_EVIDENCE");
    fileFixtures ??= loadLocalScript("data/file-fallback.js", "FILE_FIXTURES");
    const data = (await fileFixtures)[href];
    if (!data) throw new Error("Fixture unavailable");
    return data;
  }
  const response = await fetch(href);
  if (!response.ok) throw new Error(`${response.status} ${href}`);
  return response.json();
}

async function publicationData(descriptor) {
  const summary = await readJSON(descriptor.summary_href);
  if (summary.format_version !== 1 || summary.id !== descriptor.id) throw new Error("Invalid publication summary");
  return summary;
}

async function catalogData() {
  const catalog = await readJSON(catalogHref);
  if (catalog.format_version !== 1) throw new Error("Unsupported catalog format");
  return catalog;
}

const shortRuntime = {
  "laravel-fpm": "PHP-FPM", "laravel-octane": "Octane / FrankenPHP",
  "symfony-fpm": "PHP-FPM", "symfony-worker": "FrankenPHP worker",
};

function entryName(entry) {
  return shortRuntime[entry.id] ? `${entry.name} · ${shortRuntime[entry.id]}` : entry.name;
}

function pinText(pin) {
  return `<code>${h(pin.ref)}</code><span class="meta">${h(pin.runtime)}</span>`;
}

function chip(text, kind = "") {
  return `<span class="chip ${h(kind)}">${h(text)}</span>`;
}

function options(items, selected) {
  return items.map(([key, label]) => `<option value="${h(key)}"${key === selected ? " selected" : ""}>${h(label)}</option>`).join("");
}

function range(min, max, unit = "") {
  return `${fmt(min)}–${fmt(max)}${unit ? " " + unit : ""}`;
}

function spread(points, unit = "") {
  return `${fmt(points.median)}${unit ? " " + unit : ""}<span class="meta">${range(points.min, points.max, unit)}</span>`;
}

function annotationsFor(catalog, pub, entry) {
  return catalog.annotations.filter(note => note.publication_id === pub && note.affected_ids.includes(entry));
}

function evidenceLink(descriptor, entry, ref, label = "Evidence") {
  return `<a href="${h(url("records.html", { entry: entry.id, publication: descriptor.id, evidence: ref.evidence_id, series: ref.series_id }, "#figure"))}">${h(label)}</a>`;
}

function loadError(error) {
  console.error(error);
  document.getElementById("main").insertAdjacentHTML("afterbegin",
    '<p class="callout" role="alert">Could not load the fixture. <a href="data/catalog.json">Open the catalog directly</a>.</p>');
}
