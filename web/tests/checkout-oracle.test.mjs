// SPDX-License-Identifier: MPL-2.0
import assert from "node:assert/strict";
import { test } from "node:test";
import { maximumSubtotal, verifyOutputs } from "./checkout-oracle.mjs";

test("the private grader rejects a candidate tailored to all three public assertions", () => {
  const fees = Array.from({ length: maximumSubtotal + 1 }, (_, n) =>
    [5000, 5001].includes(n) ? 0 : 500,
  );
  const invalid = Array(7).fill("RangeError");
  assert.deepEqual(fees.slice(4999, 5002), [500, 0, 0]);
  assert.throws(() => verifyOutputs({ fees, invalid }), /5002 cents/);
  fees.fill(0, 5000);
  verifyOutputs({ fees, invalid });
  assert.throws(() => verifyOutputs({ fees: fees.slice(1), invalid }));
  assert.throws(() => verifyOutputs({ fees, invalid: [] }));
});
