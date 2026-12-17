// SPDX-License-Identifier: MPL-2.0
// No browser, production access or credentials needed. Each route test mocks fetch.
import assert from "node:assert/strict";
import test from "node:test";
import { probeTarget, routeJourney } from "./portal-probe.mjs";

const canonical = "https://bugsnitch.com";
const tag = "https://factory-abc123---bugsnitch-4fbdxy3khq-uc.a.run.app";
const alternate = "https://control---bugsnitch-39273601091.us-central1.run.app";

test("only pinned tags on the exact Bugsnitch service use the canonical origin", () => {
  for (const backend of [tag, alternate]) {
    assert.deepEqual(probeTarget(backend + "/", backend), {
      backend,
      origin: canonical,
    });
    assert.throws(() => probeTarget(backend));
    assert.throws(() => probeTarget(backend, canonical));
  }
  for (const input of [
    tag.replace("factory-abc123---", ""),
    tag.replace("4fbdxy3khq", "4fbdxy3khx"),
    tag.replace("bugsnitch-", "another-"),
    tag.replace("-uc.", "-ue."),
    alternate.replace("39273601091", "39273601092"),
    alternate.replace("us-central1", "us-east1"),
    tag.replace("https:", "http:"),
    tag.replace("factory", "user:pass@factory"),
    tag + ":8080",
    tag + "/admin",
    tag + "?v=1",
    tag + "#foo",
    tag + ".",
  ])
    assert.throws(() => probeTarget(input, new URL(input).origin), input);
});

test("direct production, loopback and trusted generic HTTPS pins stay direct", () => {
  const preview = "https://preview.example.org";
  for (const origin of [
    canonical,
    "http://localhost:4567",
    "http://[::1]:8080",
    "https://127.0.0.1:8787",
    preview,
  ]) {
    assert.deepEqual(probeTarget(origin, preview), { backend: origin, origin });
  }
  assert.throws(() => probeTarget(preview));
  assert.throws(() => probeTarget("http://example.com", "http://example.com"));
  const unrelated = tag + ".example.org";
  assert.equal(probeTarget(unrelated, unrelated).origin, unrelated);
});

function fakeRoute(url, method = "GET", headers = {}) {
  const errors = [];
  const route = {
    abort() {
      this.blocked = true;
    },
    fulfill(data) {
      this.reply = data;
    },
  };
  const request = {
    url: () => url,
    method: () => method,
    headers: () => headers,
  };
  return {
    route,
    errors,
    run: (target = probeTarget(tag, tag)) =>
      routeJourney(target, route, request, errors),
  };
}

test("browser keeps production origin while stateless reads target the tag with identical paths and queries", async (t) => {
  const fetchMock = t.mock.method(
    globalThis,
    "fetch",
    async () =>
      new Response("body", {
        status: 200,
        headers: {
          "content-type": "text/css",
          "set-cookie": "unsafe",
          "content-encoding": "gzip",
          "content-length": "500",
        },
      }),
  );
  for (const path of [
    "/assets/home.css?asset=a%2Fb&asset=2",
    "//foo.invalid/app/?foo=some+value",
  ]) {
    const req = fakeRoute(canonical + path, "GET", {
      origin: canonical,
      accept: "text/css",
      authorization: "secret",
      cookie: "unsafe",
      "proxy-authorization": "sensitive",
      host: "wrong.example",
      "x-api-key": "secret",
    });
    await req.run();
    const [actual, options] = fetchMock.mock.calls.at(-1).arguments;
    assert.equal(actual, tag + path);
    assert.equal(new URL(actual).origin, tag);
    assert.equal(options.credentials, "omit");
    assert.equal(options.redirect, "error");
    assert.deepEqual(options.headers, {
      origin: canonical,
      accept: "text/css",
    });
    assert.equal(req.route.reply.status, 200);
    assert.deepEqual(req.route.reply.headers, { "content-type": "text/css" });
    assert.equal(req.route.reply.body.toString(), "body");
    assert.deepEqual(req.errors, []);
  }
});

test("cross-origin, credentialed and mutating requests never leave the browser", async (t) => {
  const fetchMock = t.mock.method(
    globalThis,
    "fetch",
    async () => new Response("unexpected"),
  );
  for (const params of [
    ["https://other.invalid/"],
    [tag + "/"],
    ["blob:https://bugsnitch.com/abc"],
    ["https://u:p@bugsnitch.com/"],
    [canonical + "/", "POST"],
    [canonical + "/", "PUT"],
    [canonical + "/", "GET", { origin: "https://other.invalid" }],
  ]) {
    const req = fakeRoute(...params);
    await req.run();
    assert.equal(req.route.blocked, true);
    assert.equal(req.errors.length, 1);
  }
  assert.equal(fetchMock.mock.callCount(), 0);
});

test("anonymous workspace access must be denied and redirects are rejected", async (t) => {
  let status = 401;
  const fetchMock = t.mock.method(
    globalThis,
    "fetch",
    async () => new Response("", { status }),
  );
  for (const backend of [canonical, tag, "http://127.0.0.1:8787"]) {
    const target = probeTarget(backend, tag);
    for (status of [401, 200, 302]) {
      const req = fakeRoute(target.origin + "/api/v1/state");
      await req.run(target);
      assert.equal(
        fetchMock.mock.calls.at(-1).arguments[0],
        backend + "/api/v1/state",
      );
      if (status === 401) assert.equal(req.route.reply.status, 401);
      else assert.equal(req.route.blocked, true);
    }
  }
});
