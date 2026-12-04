import {deepStrictEqual, strictEqual} from "node:assert";
import {readFileSync} from "node:fs";
import {test} from "node:test";
import {capacityRatio, latencyRatio, tied} from "./ratios.mjs";

const vectors = JSON.parse(readFileSync(new URL("../platform/tests/fixtures/comparison-vectors.json", import.meta.url)));
for (const [name, compare] of [["capacity", capacityRatio], ["latency", latencyRatio]]) {
  test(`${name} comparison vectors`, () => {
    for (const {candidate, reference, expected} of vectors[name]) {
      deepStrictEqual(compare(candidate, reference), expected);
    }
  });
}
test("strict under-five-percent ties", () => {
  for (const {candidate, reference, expected} of vectors.ties) {
    strictEqual(tied(candidate, reference), expected);
  }
});
