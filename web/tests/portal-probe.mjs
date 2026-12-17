// SPDX-License-Identifier: MPL-2.0
// Exercise a deployed, authenticated portal from a fresh anonymous browser.
// Run locally with node web/tests/portal-probe.mjs http://127.0.0.1:8787
import assert from "node:assert/strict";
import { pathToFileURL } from "node:url";

const canonical = "https://bugsnitch.com";
// Both forms of the Bugsnitch service URL are fixed. A tag is one DNS label
// prefix, never a user-selected service, project, region or parent domain.
const serviceTag =
  /^[a-z](?:[a-z0-9-]*[a-z0-9])?---bugsnitch-(?:4fbdxy3khq-uc\.a|39273601091\.us-central1)\.run\.app$/;

export function probeTarget(input, pin) {
  const target = new URL(input);
  const { hostname, origin: backend } = target;
  const local = ["localhost", "127.0.0.1", "[::1]"].includes(hostname);
  const pinned = target.protocol === "https:" && pin === backend;
  const cloud = /(?:^|\.)run\.app\.?$/.test(hostname);
  const tagged =
    pinned &&
    !target.port &&
    hostname.split(".")[0].length <= 63 &&
    serviceTag.test(hostname);
  assert.ok(
    (input === backend || input === backend + "/") &&
      (backend === canonical ||
        tagged ||
        (pinned && !cloud) ||
        (local && ["http:", "https:"].includes(target.protocol))),
    "Expected loopback, https://bugsnitch.com or a pinned HTTPS probe origin without credentials or paths",
  );
  return { backend, origin: tagged ? canonical : backend };
}

const guides = [
  {
    name: "GitHub issue automation",
    path: "/github-issue-automation/",
    heading: "Automate GitHub issues with local AI coding agents",
  },
  {
    name: "Deployment verification",
    path: "/deployment-verification/",
    heading: "How to verify a bug fix after deployment",
  },
];
const widths = [1440, 360];

async function get(backend, path, status, headers = {}) {
  const response = await fetch(backend + path, {
    headers,
    credentials: "omit",
    redirect: "error",
    signal: AbortSignal.timeout(10000),
  });
  assert.equal(response.status, status, "Unexpected probe response status");
  return response;
}

// Keep the canonical Origin visible to the browser and the service. Only the
// network destination changes. Concatenation keeps paths starting with //
// on the pinned backend. Use stateless fetch so no browser cookies can be
// reattached by Playwright's shared request context.
export async function routeJourney(
  { backend, origin },
  route,
  request,
  errors,
) {
  try {
    const url = new URL(request.url());
    assert.ok(
      ["http:", "https:"].includes(url.protocol) &&
        url.origin === origin &&
        !url.username &&
        !url.password &&
        request.method() === "GET",
    );
    const incoming = request.headers();
    const headers = {};
    for (const name of ["accept", "accept-language", "user-agent"]) {
      if (incoming[name]) headers[name] = incoming[name];
    }
    if (incoming.origin !== undefined) {
      assert.equal(incoming.origin, origin);
      headers.origin = origin;
    }
    const response = await get(
      backend,
      url.pathname + url.search,
      url.pathname === "/api/v1/state" ? 401 : 200,
      headers,
    );
    // Fetch has already decompressed the body. Omit transport headers and
    // cookies when sending these anonymous bytes to the browser.
    const outgoing = new Headers(response.headers);
    for (const name of [
      "set-cookie",
      "content-length",
      "content-encoding",
      "transfer-encoding",
      "connection",
    ])
      outgoing.delete(name);
    await route.fulfill({
      status: response.status,
      headers: Object.fromEntries(outgoing),
      body: Buffer.from(await response.arrayBuffer()),
    });
  } catch {
    errors.push("Blocked or failed anonymous portal request");
    await route.abort();
  }
}

async function journey(browser, width, target) {
  const { origin } = target;
  const context = await browser.newContext({
    viewport: { width, height: 850 },
    hasTouch: width === 360,
    isMobile: width === 360,
    serviceWorkers: "block",
    reducedMotion: "reduce",
  });
  context.setDefaultTimeout(12000);
  const errors = [];
  // Intercept redirects as well as initial requests. Never follow Location to
  // another origin, send credentials, submit a form, or contact a third party.
  await context.routeWebSocket(/.*/, (socket) => socket.close());
  await context.route("**/*", (route, request) =>
    routeJourney(target, route, request, errors),
  );
  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  const heading = (name) =>
    page.getByRole("heading", { level: 1, name, exact: true }).waitFor();
  async function fits() {
    assert.ok(
      await page.evaluate(async () => {
        await document.fonts.ready;
        return document.documentElement.scrollWidth <= innerWidth;
      }),
      `Horizontal overflow at ${width}px on ${page.url()}`,
    );
  }

  for (const guide of guides) {
    await page.goto(origin + "/");
    await heading("From issue to verified release.");
    await page
      .locator(".hero-machine img")
      .first()
      .evaluate((image) => image.decode());
    await fits();
    if (width === 360)
      await page.getByRole("button", { name: "Main menu" }).click();
    const nav = page.getByRole("navigation", { name: "Main navigation" });
    await nav.getByText("Guides", { exact: true }).click();
    await nav.getByRole("link", { name: guide.name, exact: true }).click();
    await page.waitForURL(origin + guide.path);
    await heading(guide.heading);
    const contents = page.getByRole("navigation", { name: "On this page" });
    await contents.locator("img").evaluate((image) => image.decode());
    const section = contents.getByRole("link").first();
    const anchor = await section.getAttribute("href");
    assert.match(anchor, /^#[a-z0-9-]+$/);
    await section.click();
    await page.waitForURL(origin + guide.path + anchor);
    await page.locator(anchor).waitFor();
    await fits();
  }

  const state = page.waitForResponse(origin + "/api/v1/state");
  await page
    .getByRole("banner")
    .getByRole("link", { name: "Workspace" })
    .click();
  await page.waitForURL(origin + "/app/");
  assert.equal((await state).status(), 401);
  await heading("Sign in to your workspace");
  assert.equal(
    await page.locator('meta[name="robots"]').getAttribute("content"),
    "noindex",
  );
  await fits();
  await context.close();
  assert.deepEqual(
    errors,
    [],
    `Portal errors at ${width}px: ${errors.join(", ")}`,
  );
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  const args = process.argv.slice(2);
  assert.equal(args.length, 1, "Provide exactly one portal origin");
  const target = probeTarget(args[0], process.env.BUGSNITCH_PROBE_ORIGIN);
  const ready = await (await get(target.backend, "/readyz", 200)).json();
  assert.equal(ready.status, "ready");
  assert.equal(ready.protocol, 1);
  await get(target.backend, "/api/v1/state", 401);
  const { chromium } = await import("playwright-core");
  const browser = await chromium.launch({ channel: "chrome", headless: true });
  try {
    for (const width of widths) await journey(browser, width, target);
    console.log(
      JSON.stringify({
        probePassed: true,
        origin: target.backend,
        widths,
        guides: guides.map((guide) => guide.path),
      }),
    );
  } finally {
    await browser.close();
  }
}
