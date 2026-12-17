// SPDX-License-Identifier: MPL-2.0
// Exercise a deployed, authenticated portal from a fresh anonymous browser.
// Run locally with node web/tests/portal-probe.mjs http://127.0.0.1:8787
import assert from "node:assert/strict";
import { chromium } from "playwright-core";

const args = process.argv.slice(2);
assert.equal(args.length, 1, "Provide exactly one portal origin");
const target = new URL(args[0]);
const { origin } = target;
const local = ["localhost", "127.0.0.1", "[::1]"].includes(target.hostname);
const staging =
  target.protocol === "https:" && process.env.BUGSNITCH_PROBE_ORIGIN === origin;
assert.ok(
  (args[0] === origin || args[0] === origin + "/") &&
    (origin === "https://bugsnitch.com" ||
      staging ||
      (local && ["http:", "https:"].includes(target.protocol))),
  "Expected loopback, https://bugsnitch.com or a pinned HTTPS probe origin without credentials or paths",
);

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

async function get(path, status) {
  const response = await fetch(origin + path, {
    credentials: "omit",
    redirect: "error",
    signal: AbortSignal.timeout(10000),
  });
  assert.equal(response.status, status, `Unexpected status from ${path}`);
  return response;
}

async function journey(browser, width) {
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
  await context.route("**/*", async (route, request) => {
    const url = new URL(request.url());
    if (
      url.origin !== origin ||
      url.username ||
      url.password ||
      request.method() !== "GET"
    ) {
      errors.push("Unexpected outbound request");
      return route.abort();
    }
    try {
      const headers = request.headers();
      delete headers.authorization;
      delete headers.cookie;
      const response = await route.fetch({
        headers,
        maxRedirects: 0,
        timeout: 10000,
      });
      const expected = url.pathname === "/api/v1/state" ? 401 : 200;
      if (response.status() !== expected) {
        errors.push(`${url.pathname} returned ${response.status()}`);
        return route.abort();
      }
      await route.fulfill({ response });
    } catch {
      errors.push(`Failed to load ${url.pathname}`);
      await route.abort();
    }
  });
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

const ready = await (await get("/readyz", 200)).json();
assert.equal(ready.status, "ready");
assert.equal(ready.protocol, 1);
await get("/api/v1/state", 401);
const browser = await chromium.launch({ channel: "chrome", headless: true });
try {
  for (const width of widths) await journey(browser, width);
  console.log(
    JSON.stringify({
      probePassed: true,
      origin,
      widths,
      guides: guides.map((guide) => guide.path),
    }),
  );
} finally {
  await browser.close();
}
