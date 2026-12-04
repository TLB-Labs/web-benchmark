export const views = {
  php: "PHP comparison", capacity: "Capacity audit", rates: "Reference rates",
  entries: "Entries", records: "Records & downloads", methodology: "Methodology",
};
export const phpEntries = ["laravel/php-fpm", "laravel/octane-frankenphp", "symfony/php-fpm", "symfony/frankenphp-worker"];
const rosterOrder = [...phpEntries, "laravel-rust/tokio", "axum/tokio", "loco/tokio", "go/net-http",
  "gin/net-http", "django/gunicorn", "fastapi/uvicorn", "laravel-go/net-http"];
export const allocations = {baseline: "Baseline", "core-scaling": "Core scaling", "memory-scaling": "Memory scaling"};
export const providers = {ec2: "Amazon EC2", digitalocean: "DigitalOcean"};
export const metrics = {
  correctCompletionsPerSecond: ["Correct completions/s", 1],
  p95NS: ["Pooled p95 latency (ms)", 1e6],
  cpuMicrosecondsPerCorrectCompletion: ["Application CPU (µs/completion)", 1],
  peakBytes: ["Application peak memory (MiB)", 2 ** 20],
  recoverySeconds: ["Recovery (s)", 1],
};
const requests = new Map();
export const esc = value => String(value ?? "").replace(/[&<>"']/g, char =>
  ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"})[char]);
export const word = value => String(value ?? "").replaceAll("-", " ");
export const num = (value, divisor = 1) => value == null ? "—" :
  (value / divisor).toLocaleString("en-GB", {maximumFractionDigits: 3});
export const rateLabel = rate => rate == null ? "Unavailable" : `${num(rate)} arrivals/s`;
export const ordered = ids => [...new Set(ids)].sort((a, b) => {
  const order = id => rosterOrder.includes(id) ? rosterOrder.indexOf(id) : rosterOrder.length;
  return order(a) - order(b) || a.localeCompare(b);
});
export const range = (summary, divisor) => summary?.median == null ? "—" :
  `${num(summary.median, divisor)} · ${num(summary.min, divisor)}–${num(summary.max, divisor)}`;
export const badge = (value, tone = "") => `<span class="badge ${tone}">${esc(value)}</span>`;
export const localAsset = asset => `assets/${asset.release}/${asset.name}`;
export const downloadUrl = asset => asset.locator.startsWith("https://github.com/") ? asset.locator : localAsset(asset);
export const assetLink = (asset, label = asset?.name) => asset ?
  `<a href="${esc(downloadUrl(asset))}" download>${esc(label)}</a>` : "";
export const sourceLink = (site, commit, path, label) => site?.sourceUrl?.startsWith("https://") && commit && path ?
  `<a href="${esc(`${site.sourceUrl}/blob/${commit}/${path.split("/").map(encodeURIComponent).join("/")}`)}">${esc(label)}</a>` : "";

export function options(values, selected) {
  return values.map(([value, label]) =>
    `<option value="${esc(value)}"${value === selected ? " selected" : ""}>${esc(label)}</option>`).join("");
}

export function url(state, changes = {}, hash = "") {
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries({...state, ...changes})) {
    if (value != null && value !== "") params.set(key, value);
  }
  return `?${params}${hash ? `#${encodeURIComponent(hash)}` : ""}`;
}

export const link = (state, changes, label, hash) => `<a href="${esc(url(state, changes, hash))}">${esc(label)}</a>`;
export const entryLink = (ctx, id) => link(ctx.state, {view: "entries", entry: id}, name(ctx, id));
export const seriesLink = (ctx, id, label = "Evidence") =>
  link(ctx.state, {view: "records", series: id, condition: null, attempt: null}, label, "evidence");

export function name(ctx, id) {
  const pins = (ctx.campaign?.entries[id] ?? ctx.site?.inventory?.[id])?.pins;
  if (!pins) return id;
  if (id === "laravel/octane-frankenphp") return "Laravel · Octane / FrankenPHP";
  return [pins.framework.name, pins.runtime.name].filter(Boolean).join(" · ") || id;
}

export function scopeStatus(ctx, id, allocation = ctx.state.allocation, inventory = false) {
  const scope = ctx.edition?.entries.find(row => row.entry === id && row.allocation === allocation);
  const current = ctx.site?.inventory?.[id];
  const published = ctx.campaign?.entries[id];
  if (scope?.holds.length) return ["Held", "caution"];
  if (scope && (!inventory || current?.manifestSha256 === published?.manifestSha256)) {
    if (ctx.edition.status !== "current") return ["Historical", "muted"];
    if (ctx.edition.kind === "synthetic") return ["Synthetic", "muted"];
    return scope.eligibleForCurrentComparisons ? ["Qualifying", "success"] : ["Ineligible", "caution"];
  }
  const review = (current ?? published)?.review;
  if (["failed", "changes-requested"].includes(review?.status) &&
      (!review.scope?.allocations || Object.hasOwn(review.scope.allocations, allocation))) return ["Non-qualifying", "caution"];
  return ["Qualification pending", "muted"];
}

export function comparable(ctx, id, allocation = ctx.state.allocation) {
  const scope = ctx.edition.entries.find(row => row.entry === id && row.allocation === allocation);
  return ctx.edition.status === "current" && Boolean(scope) && !scope.holds.length &&
    (scope.eligibleForCurrentComparisons || ctx.edition.kind === "synthetic");
}

export const statusBadge = (ctx, id, allocation, inventory) => badge(...scopeStatus(ctx, id, allocation, inventory));
export const channel = (ctx, id) => (ctx.campaign?.entries[id] ?? ctx.site?.inventory?.[id])?.pins.framework.channel;
export const matchesChannel = (ctx, id) => ctx.state.channel === "all" || channel(ctx, id) === ctx.state.channel;
export const seriesAt = (ctx, entry, group, rate, allocation = ctx.state.allocation) =>
  ctx.summary.series.find(row => row.entry === entry && row.executionGroup === group &&
    row.allocation === allocation && row.offeredRate === rate);
export const bracketAt = (ctx, entry) => ctx.summary.capacityBrackets.find(row =>
  row.entry === entry && row.allocation === ctx.state.allocation);
export const seriesById = (ctx, id) => ctx.series.get(id);
export const attemptsFor = (ctx, row) => row.selectedAttemptIds.map(id => ctx.attempts.get(id)).filter(Boolean);
export const holdFor = (ctx, id) => ctx.phases.get(id)?.find(phase => phase.id === "hold");

export async function readJson(path) {
  if (!requests.has(path)) {
    requests.set(path, (async () => {
      const response = await fetch(path);
      if (!response.ok) throw new Error(`Could not load ${path} (HTTP ${response.status}).`);
      const data = await response.json();
      if ((Array.isArray(data) ? data.some(row => row.formatVersion !== 1) : data.formatVersion !== 1)) {
        throw new Error(`Unsupported record format in ${path}.`);
      }
      return data;
    })().catch(error => {
      requests.delete(path);
      throw error;
    }));
  }
  return requests.get(path);
}

export function loadAsset(manifest, role) {
  const asset = manifest.assets.find(row => row.role === role);
  return asset ? readJson(localAsset(asset)) : Promise.resolve(null);
}

export async function loadPublication(edition) {
  const manifest = await readJson(edition.manifest);
  const [summary, campaigns] = await Promise.all(["summary", "campaign"].map(role => loadAsset(manifest, role)));
  if (manifest.id !== edition.id || summary.campaignId !== edition.campaignId ||
      campaigns[0]?.campaignId !== edition.campaignId || ![1, 2].includes(summary.analysisVersion)) {
    throw new Error("The selected result publication has inconsistent or unsupported records.");
  }
  return {manifest, summary, campaign: campaigns[0], series: new Map(summary.series.map(row => [row.id, row]))};
}

export async function loadEvidence(manifest) {
  const [conditions, attempts, phases, index] = await Promise.all(
    ["condition", "attempt", "phase", "attempt-index"].map(role => loadAsset(manifest, role)));
  const byAttempt = new Map();
  for (const row of phases) {
    if (!byAttempt.has(row.attemptId)) byAttempt.set(row.attemptId, []);
    byAttempt.get(row.attemptId).push(row);
  }
  return {
    conditions: new Map(conditions.map(row => [row.id, row])),
    attempts: new Map(attempts.map(row => [row.id, row])),
    phases: byAttempt,
    shards: index.attempts,
    assets: new Map(manifest.assets.map(asset => [asset.name, asset])),
  };
}
