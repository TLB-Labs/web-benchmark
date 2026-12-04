import {deepStrictEqual, strictEqual} from "node:assert";
import {test} from "node:test";
import {comparable, scopeStatus, url} from "./data.mjs";

const entry = "laravel-rust/tokio";
const eligible = {entry, allocation: "baseline", holds: [], eligibleForCurrentComparisons: true};
const held = {...eligible, holds: ["challenge"], eligibleForCurrentComparisons: false};
const edition = (scope, kind = "official", status = "current") => ({
  state: {allocation: "baseline"},
  edition: {kind, status, entries: [scope]},
});

test("comparison eligibility belongs to the exact entry and allocation", () => {
  strictEqual(comparable(edition(eligible), entry), true);
  strictEqual(Boolean(comparable(edition(eligible), entry, "core-scaling")), false);
  strictEqual(Boolean(comparable(edition(eligible), "go/net-http")), false);
  strictEqual(comparable(edition({...eligible, eligibleForCurrentComparisons: false}), entry), false);
  strictEqual(comparable(edition(eligible, "official", "superseded"), entry), false);
  strictEqual(comparable(edition(held), entry), false);
  strictEqual(comparable(edition(held, "synthetic"), entry), false);
  strictEqual(comparable(edition({...eligible, eligibleForCurrentComparisons: false}, "synthetic"), entry), true);
});

test("held, non-qualifying and pending configurations keep a roster label", () => {
  const ctx = edition(held);
  ctx.site = {inventory: {
    "laravel/php-fpm": {review: {status: "changes-requested"}},
    "go/net-http": {review: {status: "pending"}},
  }};
  deepStrictEqual(scopeStatus(ctx, entry), ["Held", "caution"]);
  deepStrictEqual(scopeStatus(ctx, "laravel/php-fpm"), ["Non-qualifying", "caution"]);
  deepStrictEqual(scopeStatus(ctx, "go/net-http"), ["Qualification pending", "muted"]);
});

test("record links retain publication and filters and round-trip stable IDs", () => {
  const query = url({publication: "example", view: "capacity", allocation: "core-scaling", theme: "dark"},
    {view: "records", series: "confirmation/laravel/php-fpm/core-scaling/50", attempt: "24abcd"}, "attempt-24abcd");
  const parsed = new URL(query, "https://example.org/nested/");
  strictEqual(parsed.pathname, "/nested/");
  strictEqual(parsed.searchParams.get("series"), "confirmation/laravel/php-fpm/core-scaling/50");
  strictEqual(parsed.searchParams.get("allocation"), "core-scaling");
  strictEqual(parsed.searchParams.get("publication"), "example");
  strictEqual(parsed.searchParams.get("theme"), "dark");
  strictEqual(parsed.hash, "#attempt-24abcd");
});
