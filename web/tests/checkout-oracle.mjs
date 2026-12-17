// SPDX-License-Identifier: MPL-2.0
// The verifier lives outside the candidate checkout. Keep expected outputs
// in the observer process, never in the candidate's JS realm.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";

const assets = [
  "index.html",
  "app.mjs",
  "shipping.mjs",
  "telemetry.mjs",
  "config.mjs",
  "sentry-sdk.mjs",
];
const hash = (bytes) => createHash("sha256").update(bytes).digest("hex");

export async function checkIdentity(request, origin, subject) {
  async function get(path) {
    const response = await request.get(origin + "/" + path, {
      maxRedirects: 0,
      timeout: 10000,
    });
    assert.equal(response.status(), 200);
    return response;
  }
  const manifest = await (await get("build.json")).json();
  assert.deepEqual(manifest, subject, "serving identity changed");
  const lines = await Promise.all(
    assets.map(async (name) => {
      const digest = hash(
        await (await get(name === "index.html" ? "" : name)).body(),
      );
      return name + " " + digest + "\n";
    }),
  );
  assert.equal(
    hash(lines.join("")),
    subject.build,
    "served assets differ from the pinned build",
  );
}

export const maximumSubtotal = 100000;

export function verifyOutputs({ fees, invalid }) {
  assert.ok(Array.isArray(fees));
  assert.equal(fees.length, maximumSubtotal + 1);
  for (let cents = 0; cents <= maximumSubtotal; cents++) {
    assert.equal(
      fees[cents],
      cents < 5000 ? 500 : 0,
      "wrong fee at " + cents + " cents",
    );
  }
  assert.deepEqual(
    invalid,
    Array(7).fill("RangeError"),
    "invalid amounts must be rejected",
  );
}

export async function checkShipping(page) {
  const observed = await page.evaluate(async (max) => {
    const { shippingCents } = await import("/shipping.mjs");
    const fees = Array.from({ length: max + 1 }, (_, cents) =>
      shippingCents(cents),
    );
    const invalid = [
      -1,
      5000.5,
      "5000",
      NaN,
      Infinity,
      Number.MAX_SAFE_INTEGER + 1,
      null,
    ].map((amount) => {
      try {
        shippingCents(amount);
        return "accepted";
      } catch (error) {
        return error.name;
      }
    });
    return { fees, invalid };
  }, maximumSubtotal);
  verifyOutputs(observed);
  return {
    integerCases: observed.fees.length,
    invalidCases: observed.invalid.length,
    resultDigest: hash(JSON.stringify(observed)),
  };
}
