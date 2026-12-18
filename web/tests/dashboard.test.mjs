// SPDX-License-Identifier: MPL-2.0
// Browser protocol fixtures. All records in this suite are synthetic.
import test from "node:test";
import assert from "node:assert/strict";
import { createServer } from "node:http";
import { readFile, mkdir } from "node:fs/promises";
import { resolve, extname } from "node:path";
import { chromium } from "playwright-core";
import { createServer as createViteServer } from "vite";

const staticRoot = resolve("dist");
const types = {
  ".html": "text/html",
  ".js": "text/javascript",
  ".css": "text/css",
  ".svg": "image/svg+xml",
  ".jpg": "image/jpeg",
  ".png": "image/png",
  ".woff2": "font/woff2",
};
async function staticHost() {
  const server = createServer(async (req, res) => {
    const path = new URL(req.url, "http://local").pathname;
    const entry = path.endsWith("/")
      ? path + "index.html"
      : path === "/app"
        ? "/app/index.html"
        : path;
    const file = resolve(staticRoot, "." + entry);
    if (!file.startsWith(staticRoot + "/")) {
      res.writeHead(404).end();
      return;
    }
    try {
      const body = await readFile(file);
      res
        .writeHead(200, {
          "content-type": types[extname(file)] || "application/octet-stream",
        })
        .end(body);
    } catch {
      res.writeHead(404).end();
    }
  });
  await new Promise((ok, fail) =>
    server.once("error", fail).listen(0, "127.0.0.1", ok),
  );
  return { server, url: "http://127.0.0.1:" + server.address().port };
}

const brandFamily = '"IBM Plex Mono", ui-monospace, monospace';
const bodyFamily = '"IBM Plex Sans", system-ui, sans-serif';

async function expectFontFamily(elements, family) {
  const families = await elements.evaluateAll((nodes) => [
    ...new Set(nodes.map((node) => getComputedStyle(node).fontFamily)),
  ]);
  assert.deepEqual(families, [family], elements.toString());
}

async function expectHomepageLogos(page) {
  const logos = page.locator(".wordmark img");
  assert.equal(await logos.count(), 2);
  for (const logo of await logos.all()) {
    await logo.evaluate((image) => image.decode());
    assert.ok(await logo.isVisible());
  }
}

const project = {
  id: "p1",
  name: "Storefront",
  repository: "example/storefront",
  paused: true,
  version: 4,
  preset: "Supervised",
  policyVersion: 1,
  retentionDays: 30,
  requirePlan: false,
  allowPublication: true,
  allowPromotion: true,
  allowDraftPR: true,
  autoTriage: false,
};
const decision = {
  id: "d1",
  projectId: "p1",
  subjectVersion: 4,
  version: 1,
  status: "pending",
  question: "Allow this project to accept new work again?",
  options: ["Resume dispatch", "Keep paused"],
  expiresAt: "2026-12-01T18:00:00Z",
  answer: null,
  requestId: null,
};
function fixture() {
  return {
    workspace: {
      id: "w1",
      name: "Test workspace",
      stopped: false,
      dispatchVersion: 1,
    },
    projects: [{ ...project }],
    devices: [],
    incidents: [],
    publications: [],
    limits: { version: 1, tickets: 2, turns: 2 },
    decisions: [{ ...decision }],
    attempts: [],
    tickets: [],
    plans: [],
    pullRequests: [],
    messages: [],
    events: [
      {
        seq: 1,
        projectId: "p1",
        kind: "project.created",
        subjectId: "p1",
        createdAt: "2026-11-21T14:03:00Z",
      },
    ],
    capabilities: {
      hostedInference: false,
      reason: "Hosted inference requires deployment authorization.",
    },
    updatedAt: "2026-11-21T15:06:00Z",
  };
}

test("API keys verify the paired runner before sending credentials to loopback", async (t) => {
  const { server, url: origin } = await staticHost();
  t.after(() => server.close());
  const browser = await chromium.launch(
    process.env.BUGSNITCH_TEST_CHROME
      ? { executablePath: process.env.BUGSNITCH_TEST_CHROME, headless: true }
      : { channel: "chrome", headless: true },
  );
  t.after(() => browser.close());
  const context = await browser.newContext();
  const bridge = await readFile(
    new URL("../../internal/runner/model_settings_bridge.js", import.meta.url),
  );
  const local = "http://127.0.0.1:43182";
  const token = "a".repeat(64);
  const claim = {
    deviceId: "b".repeat(32),
    expiry: 1800000000,
    proof: "c".repeat(64),
  };
  const permit = { ...claim, proof: "d".repeat(64) };
  const syntheticKey = "sk-synthetic-browser-test-key";
  const localCalls = [];
  const ownerRequests = [];
  let authorizeRunner = false;
  await context.route(local + "/**", (route) => {
    const path = new URL(route.request().url()).pathname;
    switch (path) {
      case "/":
        return route.fulfill({
          contentType: "text/html",
          body: `<body data-dashboard="${origin}" data-paired="true"><p id="status"></p><script src="/bridge.js"></script></body>`,
        });
      case "/bridge.js":
        return route.fulfill({ contentType: "text/javascript", body: bridge });
      case "/connect":
        return route.fulfill({ json: { token, claim } });
      case "/settings":
        localCalls.push(route.request().postDataJSON());
        return route.fulfill({
          json:
            localCalls.at(-1).action === "save" ? { model: "gpt-fixture" } : {},
        });
      default:
        return route.fulfill({ status: 404 });
    }
  });
  const page = await context.newPage();
  await page.route(origin + "/api/v1/**", (route) => {
    const url = new URL(route.request().url());
    if (url.pathname === "/api/v1/state")
      return route.fulfill({ json: fixture() });
    if (url.pathname === "/api/v1/model-settings/authorize") {
      ownerRequests.push(route.request().postDataJSON());
      return authorizeRunner
        ? route.fulfill({ json: { permit } })
        : route.fulfill({
            status: 403,
            json: { error: "Different workspace" },
          });
    }
    return route.fulfill({ status: 404 });
  });

  await page.goto(origin + "/app/#/settings");
  await page.getByRole("heading", { name: "API keys", exact: true }).waitFor();
  await page.getByLabel("OpenAI API key", { exact: true }).fill(syntheticKey);
  await page.getByLabel("OpenAI model", { exact: true }).fill("gpt-fixture");
  await page
    .getByRole("button", { name: "Connect runner", exact: true })
    .click();
  await page
    .getByText("Could not verify this runner", { exact: false })
    .waitFor();
  assert.deepEqual(localCalls, []);

  authorizeRunner = true;
  await page.getByLabel("OpenAI API key", { exact: true }).fill(syntheticKey);
  await page
    .getByRole("button", { name: "Connect runner", exact: true })
    .click();
  await page.getByRole("button", { name: "Save API key", exact: true }).click();
  await page
    .getByText("OpenAI API key saved on this runner.", { exact: true })
    .waitFor();
  assert.deepEqual(localCalls, [
    { action: "status", apiKey: "", model: "", permit },
    { action: "save", apiKey: syntheticKey, model: "gpt-fixture", permit },
  ]);
  assert.equal(ownerRequests.length, 2);
  for (const request of ownerRequests) {
    assert.deepEqual(Object.keys(request).sort(), ["claim", "digest"]);
    assert.deepEqual(request.claim, claim);
    assert.match(request.digest, /^[a-f0-9]{64}$/);
    assert.notEqual(request.digest, token);
    assert.ok(!JSON.stringify(request).includes(syntheticKey));
  }
  assert.equal(
    await page.getByLabel("OpenAI API key", { exact: true }).inputValue(),
    "",
  );
});

test("desktop and mobile approval, stale state, replay and owner navigation", async (t) => {
  const { server, url: origin } = await staticHost();
  const url = origin + "/app";
  t.after(() => server.close());
  const browser = await chromium.launch(
    process.env.BUGSNITCH_TEST_CHROME
      ? { executablePath: process.env.BUGSNITCH_TEST_CHROME, headless: true }
      : { channel: "chrome", headless: true },
  );
  t.after(() => browser.close());
  await t.test("invited operators sign in with an emailed code", async (t) => {
    const page = await browser.newPage();
    t.after(() => page.close());
    let signedIn = false;
    await page.route(
      "https://www.google.com/recaptcha/enterprise.js?render=fixture",
      (route) =>
        route.fulfill({
          contentType: "text/javascript",
          body: `window.grecaptcha = { enterprise: {
          ready: (callback) => callback(),
          execute: async (key, options) => {
            if (key !== "fixture" || options.action !== "email_sign_in") throw Error("Unexpected CAPTCHA request");
            return "fixture-captcha-token";
          },
        }};`,
        }),
    );
    await page.route("**/api/v1/**", (route) => {
      const request = route.request();
      switch (new URL(request.url()).pathname) {
        case "/api/v1/login/email":
          return route.fulfill({ json: { siteKey: "fixture" } });
        case "/api/v1/login/email/start":
          assert.deepEqual(request.postDataJSON(), {
            email: "operator@example.test",
            captchaToken: "fixture-captcha-token",
          });
          return route.fulfill({ json: { challenge: "fixture-challenge" } });
        case "/api/v1/login/email/verify": {
          const body = request.postDataJSON();
          assert.equal(body.challenge, "fixture-challenge");
          if (body.code !== "123456")
            return route.fulfill({
              status: 401,
              json: { error: "Invalid or expired sign-in code" },
            });
          signedIn = true;
          return route.fulfill({ json: { authenticated: true } });
        }
        case "/api/v1/state":
          return signedIn
            ? route.fulfill({
                json: {
                  ...fixture(),
                  viewer: { id: "op", role: "operator", name: "Operator" },
                },
              })
            : route.fulfill({
                status: 401,
                json: { error: "Sign in to Bugsnitch" },
              });
        default:
          return route.fulfill({ status: 404, json: {} });
      }
    });
    await page.goto(url);
    await page.getByLabel("Email address").fill("operator@example.test");
    await page.getByRole("button", { name: "Email a code" }).click();
    await page.getByLabel("Sign-in code").fill("000000");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await page
      .getByRole("alert")
      .filter({ hasText: "Invalid or expired sign-in code" })
      .waitFor();
    await page.getByLabel("Sign-in code").fill("123456");
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await page
      .getByRole("heading", { name: "Overview", exact: true })
      .waitFor();
  });
  await t.test(
    "a stale draft approval can be withdrawn and renewed on the exact candidate",
    async (t) => {
      const page = await browser.newPage();
      t.after(() => page.close());
      const state = fixture(),
        id = "c".repeat(32),
        base = "a".repeat(40),
        head = "b".repeat(40);
      state.projects[0].paused = false;
      state.attempts = [
        {
          id,
          projectId: "p1",
          repository: project.repository,
          machine: "Builder",
          issueNumber: 7,
          phase: "wrap_up",
          state: "completed",
          baseSha: base,
          candidateSha: head,
          version: 8,
          connection: "connected",
          updatedAt: state.updatedAt,
        },
      ];
      const intent = {
        attemptId: id,
        projectId: "p1",
        candidateSha: head,
        baseSha: base,
        target: "staging",
        status: "awaiting_publication",
        reportVersion: 7,
        policyVersion: 1,
        approvalVersion: 1,
        updatedAt: state.updatedAt,
      };
      state.draftPRs = [intent];
      const writes = [];
      await page.route("**/api/v1/state", (r) => r.fulfill({ json: state }));
      await page.route("**/draft-plan", (r) =>
        r.fulfill({ json: { plan: null } }),
      );
      await page.route("**/draft-pr", (r) => {
        const req = r.request().postDataJSON();
        writes.push(req);
        intent.status =
          req.delivery === "withdraw" ? "withdrawn" : "awaiting_publication";
        intent.approvalVersion++;
        intent.reportVersion = req.version;
        intent.target = req.target;
        return r.fulfill({ json: intent });
      });
      await page.goto(url + "/#/work?project=p1&id=" + id);
      await page.getByText(/The attempt version changed/).waitFor();
      await page
        .getByRole("button", { name: "Withdraw publication approval" })
        .click();
      await page.getByLabel("Target branch").fill("staging");
      await expectFontFamily(
        page.locator("p code").filter({ hasText: `bugsnitch/${id}` }),
        brandFamily,
      );
      await page
        .getByRole("button", { name: /Review.*(draft|approval)/i })
        .click();
      await page
        .getByRole("dialog")
        .getByRole("button", { name: "Request draft PR" })
        .click();
      await page
        .getByText(
          "bugsnitch local-ship --id " +
            id +
            " --version 8 --candidate " +
            head +
            " --target staging",
          { exact: true },
        )
        .waitFor();
      assert.deepEqual(
        writes.map((x) => [
          x.delivery,
          x.version,
          x.approvalVersion,
          x.candidateSha,
        ]),
        [
          ["withdraw", 7, 1, head],
          ["local_ship", 8, 2, head],
        ],
      );
    },
  );
  await t.test(
    "owner connects a repository, scopes access, budgets turns and orders releases",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 390, height: 844 },
      });
      t.after(() => page.close());
      const state = fixture();
      state.viewer = { id: "owner", role: "owner", name: "Owner" };
      state.budget = { usedTurns: 2, monthlyTurns: null };
      state.projects.push({
        ...project,
        id: "p2",
        name: "Payments",
        repository: "example/payments",
      });
      state.pullRequests = state.projects.map((p, i) => ({
        projectId: p.id,
        number: i + 10,
        state: "OPEN",
        head: String(i + 1).repeat(40),
        target: "main",
      }));
      const members = [],
        writes = [];
      await page.route("**/api/v1/**", (r) => {
        const path = new URL(r.request().url()).pathname.slice(
          "/api/v1/".length,
        );
        if (path === "state") return r.fulfill({ json: state });
        if (path === "login/email")
          return r.fulfill({ json: { siteKey: null } });
        if (path === "members" && r.request().method() === "GET")
          return r.fulfill({ json: members });
        if (path.endsWith("/review-subjects")) return r.fulfill({ json: [] });
        const budget = {
          projectId: "p2",
          version: 0,
          mode: "off",
          thresholdUSD: null,
          month: "2026-11-01",
          estimatedUSD: 2,
          admittedTurns: 2,
          meteredTurns: 1,
          pricedTurns: 1,
          reached: false,
        };
        if (path === "projects/p2/usage")
          return r.fulfill({
            json: {
              monthlyThreshold: budget,
              admittedTurns: 2,
              unmeteredTurns: 1,
              unpricedMeteredTurns: 0,
              turnsOnFailedOrCancelledAttempts: 0,
              models: [
                {
                  model: "test",
                  turns: 1,
                  pricedTurns: 1,
                  inputTokens: 10,
                  outputTokens: 4,
                  estimatedUSD: 2,
                },
              ],
            },
          });
        const data = r.request().postDataJSON();
        writes.push([path, data]);
        if (path === "projects/p2/usage/threshold")
          return r.fulfill({
            json: { ...budget, ...data, version: 1, reached: true },
          });
        if (path === "projects/p1/github")
          state.projects[0].githubConnected = true;
        if (path === "members") {
          members.push({ id: "approver", ...data, revokedAt: null });
          return r.fulfill({ json: { credential: "test-access-key" } });
        }
        if (path === "budget") state.budget.monthlyTurns = data.monthlyTurns;
        if (path === "releases")
          state.releases = [
            {
              id: data.requestId,
              name: data.name,
              environment: data.environment,
              stages: data.stages.map((s) => ({
                projectId: s.projectId,
                number: s.pullNumber,
                status: s.projectId === "p2" ? "awaiting_handover" : "pending_merge",
                monitored: s.projectId === "p2",
                hasHandover: s.projectId === "p2",
              })),
            },
          ];
        return r.fulfill({ json: { ok: true } });
      });
      await page.goto(url + "/#/settings");
      await page
        .getByRole("button", { name: "Connect repository" })
        .first()
        .click();
      await page.getByText("Installation connected.").waitFor();
      await page.getByLabel("Name", { exact: true }).fill("Release lead");
      await page
        .getByRole("combobox", { name: /^Role/ })
        .selectOption("approver");
      await page.getByLabel("Project access").selectOption("p2");
      await page.getByRole("button", { name: "Create access key" }).click();
      await page
        .getByRole("dialog")
        .getByRole("button", { name: "Done" })
        .click();
      await page.getByLabel(/Monthly turns/).fill("20");
      await page.getByRole("button", { name: "Save turn budget" }).click();
      await page.getByText("Monthly turn budget saved.").waitFor();
      await page.getByLabel("Release name").fill("Payments then storefront");
      await page.getByLabel("Environment", { exact: true }).fill("staging");
      for (const ref of ["p2/11", "p1/10"]) {
        await page
          .getByLabel("Next pull request in release order")
          .selectOption(ref);
        await page.getByRole("button", { name: "Add stage" }).click();
      }
      await page.getByRole("button", { name: "Create release plan" }).click();
      await page
        .getByRole("heading", { name: "Payments then storefront · staging" })
        .waitFor();
      await page.getByText(/Previous handover retained/).waitFor();
      assert.deepEqual(writes.slice(0, 3), [
        ["projects/p1/github", { version: 4 }],
        [
          "members",
          { name: "Release lead", role: "approver", projectId: "p2" },
        ],
        ["budget", { monthlyTurns: 20, version: 1 }],
      ]);
      assert.equal(writes[3][0], "releases");
      assert.deepEqual(writes[3][1].stages, [
        {
          projectId: "p2",
          pullNumber: 11,
          head: "2".repeat(40),
          target: "main",
        },
        {
          projectId: "p1",
          pullNumber: 10,
          head: "1".repeat(40),
          target: "main",
        },
      ]);
      await page.getByLabel("Usage scope").selectOption("p2");
      await page.getByRole("button", { name: "Read usage" }).click();
      await page
        .getByLabel("When the threshold is reached")
        .selectOption("stop");
      await page.getByLabel("Estimated USD per UTC month").fill("1");
      await page.getByRole("button", { name: "Save cost threshold" }).click();
      await page
        .getByText("New paired turns are paused for this scope.")
        .waitFor();
      assert.deepEqual(writes[4], [
        "projects/p2/usage/threshold",
        { mode: "stop", thresholdUSD: 1, version: 0 },
      ]);
    },
  );
  await t.test("the local preview loads the illustrated hero", async (t) => {
    const dev = await createViteServer({
      server: { host: "127.0.0.1", port: 5174, strictPort: false, hmr: false },
    });
    t.after(() => dev.close());
    await dev.listen();
    for (const width of [1440, 768, 360, 320]) {
      const page = await browser.newPage({
        viewport: { width, height: 900 },
        deviceScaleFactor: width === 1440 ? 2 : 1,
      });
      t.after(() => page.close());
      await page.goto(dev.resolvedUrls.local[0]);
      await expectHomepageLogos(page);
      const copy = page.locator(".hero-copy");
      const illustration = page.locator(".hero-illustration");
      const source = await illustration.evaluate(async (image) => {
        await image.decode();
        return new URL(image.currentSrc).pathname;
      });
      assert.equal(source, "/src/home/illustrations/architecture.svg");
      await page.evaluate(() => document.fonts.ready);
      const textBounds = await copy.boundingBox();
      const artBounds = await illustration.boundingBox();
      assert.ok(artBounds.y >= textBounds.y + textBounds.height);
      assert.ok(Math.abs(artBounds.x + artBounds.width / 2 - width / 2) < 1);
      const key = page.getByRole("list", {
        name: "Bugsnitch architecture",
      });
      assert.deepEqual(await key.locator("strong").allTextContents(), [
        "React dashboard",
        "Rust service",
        "Go runner",
      ]);
      const labels = await key.getByRole("listitem").all();
      assert.equal(labels.length, 3);
      let bottom = artBounds.y + artBounds.height;
      for (const [index, label] of labels.entries()) {
        const bounds = await label.boundingBox();
        assert.ok(bounds.y >= bottom);
        if (width >= 768) {
          const center = artBounds.x + ((index + 0.5) * artBounds.width) / 3;
          assert.ok(Math.abs(bounds.x + bounds.width / 2 - center) < 1);
        } else {
          bottom = bounds.y + bounds.height;
        }
      }
      assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth),
        width,
      );
    }
  });
  const guides = [
    ["GitHub issue automation", "/github-issue-automation/", 3],
    ["Deployment verification", "/deployment-verification/", 3],
    ["Self-hosted coding agents", "/self-hosted-coding-agents/", 4],
    ["Checkout demo", "/checkout-demo/", 3],
  ];
  await t.test(
    "public pages are discoverable without JavaScript",
    async (t) => {
      const page = await browser.newPage({ javaScriptEnabled: false });
      t.after(() => page.close());
      const titles = new Set();
      const descriptions = new Set();
      const images = new Set();
      for (const path of ["/", ...guides.map(([, path]) => path)]) {
        const url = "https://bugsnitch.com" + path;
        assert.equal((await page.goto(origin + path)).status(), 200);
        const meta = (selector) =>
          page.locator(selector).getAttribute("content");
        const title = await page.title();
        const description = await meta('meta[name="description"]');
        assert.match(title, /Bugsnitch/);
        assert.ok(description);
        assert.equal(await page.locator("main h1").count(), 1);
        assert.equal(
          await page.locator('link[rel="canonical"]').getAttribute("href"),
          url,
        );
        assert.equal(
          await page.locator('link[rel="describedby"]').getAttribute("href"),
          "/llms.txt",
        );
        assert.doesNotMatch(
          await meta('meta[name="robots"]'),
          /noindex|nosnippet/i,
        );
        const schema = JSON.parse(
          await page
            .locator('script[type="application/ld+json"]')
            .textContent(),
        );
        assert.equal(schema["@type"], path === "/" ? "WebSite" : "TechArticle");
        assert.equal(
          schema.about.codeRepository,
          "https://github.com/lucasmkrx/bugsnitch",
        );
        assert.equal(schema.url, url);
        assert.equal(schema.description, description);
        assert.equal(await meta('meta[property="og:url"]'), url);
        assert.equal(await meta('meta[property="og:title"]'), title);
        assert.equal(
          await meta('meta[property="og:description"]'),
          description,
        );
        assert.equal(await meta('meta[property="og:image"]'), schema.image);
        assert.equal(await meta('meta[name="twitter:image"]'), schema.image);
        const card = new URL(schema.image);
        assert.equal(card.origin, "https://bugsnitch.com");
        const png = await page.request.get(origin + card.pathname);
        assert.equal(png.headers()["content-type"], "image/png");
        const bytes = await png.body();
        assert.deepEqual(
          [bytes.readUInt32BE(16), bytes.readUInt32BE(20)],
          [1200, 630],
        );
        titles.add(title);
        descriptions.add(description);
        images.add(schema.image);
      }
      for (const values of [titles, descriptions, images]) {
        assert.equal(values.size, guides.length + 1);
      }
      await page.goto(origin + "/app/");
      assert.equal(
        await page.locator('meta[name="robots"]').getAttribute("content"),
        "noindex",
      );
      assert.equal(
        await page
          .locator('link[rel="canonical"], meta[property="og:url"]')
          .count(),
        0,
      );
    },
  );
  await t.test(
    "public navigation opens the guides and their section links",
    async (t) => {
      for (const width of [1440, 360]) {
        const page = await browser.newPage({
          viewport: { width, height: 800 },
        });
        t.after(() => page.close());
        const menu = page.getByRole("button", { name: "Main menu" });
        const navigation = page.getByRole("navigation", {
          name: "Main navigation",
        });
        for (const [name, path, sections] of guides) {
          await page.goto(origin);
          if (width === 360) {
            assert.equal(await navigation.isVisible(), false);
            await menu.click();
          }
          const toggle = navigation.getByText("Guides", { exact: true });
          await toggle.click();
          const guide = navigation.getByRole("link", { name });
          await guide.waitFor();
          await page.keyboard.press("Escape");
          assert.equal(await guide.isVisible(), false);
          await toggle.press("Enter");
          await guide.click();
          assert.equal(new URL(page.url()).pathname, path);
          await page
            .locator(".guide-contents img")
            .evaluate((img) => img.decode());
          const contents = page.getByRole("navigation", {
            name: "On this page",
          });
          const links = contents.getByRole("link");
          assert.equal(await links.count(), sections);
          for (const link of await links.all()) {
            const id = await link.getAttribute("href");
            await link.click();
            assert.equal(new URL(page.url()).hash, id);
            assert.ok(await page.locator(id).isVisible());
          }
          assert.ok(
            await page.evaluate(
              () => document.documentElement.scrollWidth <= innerWidth,
            ),
          );
        }
      }
    },
  );
  await t.test(
    "homepage works on desktop and mobile and opens the workspace",
    async (t) => {
      for (const width of [1440, 360]) {
        const page = await browser.newPage({
          viewport: { width, height: 900 },
          hasTouch: width === 360,
          colorScheme: "dark",
          permissions: ["clipboard-read", "clipboard-write"],
        });
        t.after(() => page.close());
        await page.emulateMedia({
          reducedMotion: "no-preference",
        });
        await page.route("**/api/v1/state", (route) =>
          route.fulfill({ json: fixture() }),
        );
        await page.goto(origin);
        await expectHomepageLogos(page);
        await page
          .getByRole("heading", {
            name: "From issue to verified release.",
            level: 1,
          })
          .waitFor();
        await page.evaluate(() => document.fonts.ready);
        assert.deepEqual(
          await page.locator(".site-header .wordmark").evaluate((wordmark) => {
            const style = getComputedStyle(wordmark);
            return [
              style.fontFamily,
              style.fontWeight,
              style.colorScheme,
              style.getPropertyValue("--brand-accent").trim(),
              document.fonts.check('700 24px "IBM Plex Mono"'),
            ];
          }),
          [brandFamily, "700", "light", "#d40000", true],
        );
        assert.ok(
          await page.evaluate(async () => {
            const faces = await document.fonts.load('400 16px "IBM Plex Sans"');
            return (
              faces.length > 0 &&
              faces.every((face) => face.status === "loaded")
            );
          }),
        );
        await expectFontFamily(
          page.locator(
            "h1, h2, h3, button, .button, .hero-description, .run-narrative > p, .invite-result div span, .factory-grid p, .start-layout p, .footer-identity p",
          ),
          bodyFamily,
        );
        await expectFontFamily(
          page.locator(
            ".wordmark, .eyebrow, .stage-number, pre, code, .issue-ref, .evidence-caption, .approval-note, .footer-meta",
          ),
          brandFamily,
        );
        const favicon = await page
          .locator('link[rel="icon"][type="image/svg+xml"]')
          .getAttribute("href");
        const headerIcon = page.locator(".site-header .wordmark img");
        const icon = await headerIcon.getAttribute("src");
        assert.equal(
          (await headerIcon.boundingBox()).width,
          width === 1440 ? 48 : 38,
        );
        assert.equal(favicon, "/brand/favicon.svg");
        if (width === 1440) {
          const [faviconArt, canonicalArt] = await page.evaluate(
            (urls) =>
              Promise.all(
                urls.map(async (url) => {
                  const svg = new DOMParser().parseFromString(
                    await (await fetch(url)).text(),
                    "image/svg+xml",
                  );
                  return [...svg.querySelectorAll("path")].map((path) =>
                    path.getAttribute("d"),
                  );
                }),
              ),
            [favicon, icon],
          );
          assert.equal(canonicalArt.length, 2);
          assert.deepEqual(faviconArt, canonicalArt);
          const cardURL = await page
            .locator('meta[property="og:image"]')
            .getAttribute("content");
          assert.equal(cardURL, "https://bugsnitch.com/brand/social-share.png");
          assert.deepEqual(
            await page.evaluate(async (path) => {
              const response = await fetch(path);
              const bitmap = await createImageBitmap(await response.blob());
              return [
                response.headers.get("content-type"),
                bitmap.width,
                bitmap.height,
              ];
            }, new URL(cardURL).pathname),
            ["image/png", 1200, 630],
          );
        }
        const hero = page.getByRole("region", {
          name: "From issue to verified release.",
        });
        assert.deepEqual(
          await hero.locator("h1").evaluate((heading) => {
            const accent = heading.querySelector("em");
            return [
              accent.textContent,
              getComputedStyle(accent).color,
              getComputedStyle(accent.parentElement).color ===
                getComputedStyle(heading).color,
            ];
          }),
          ["verified", "rgb(212, 0, 0)", true],
        );
        const footer = page.getByRole("contentinfo");
        assert.equal(
          await footer
            .getByRole("navigation", { name: "Product links" })
            .getByRole("link", { name: "Workspace" })
            .getAttribute("href"),
          "/app/",
        );
        await footer.getByRole("link", { name: "Documentation" }).waitFor();
        await hero.getByRole("link", { name: "See a factory run" }).click();
        assert.equal(new URL(page.url()).hash, "#showcase");
        const showcase = page.getByRole("region", {
          name: "Inside a factory run",
        });
        const progress = showcase.locator(".run-progress");
        const stage = (name) =>
          progress.getByRole("button", { name, exact: true });
        const expectStep = async (name, id) => {
          const current = stage(name).and(
            progress.locator('[aria-current="step"]'),
          );
          await current.waitFor();
          assert.equal(await current.getAttribute("aria-controls"), id);
          const article = showcase.getByRole("article");
          assert.equal(await article.count(), 1);
          assert.equal(await article.getAttribute("id"), id);
          const art = article.locator('img[alt=""]');
          await art.evaluate((image) => image.decode());
          const [image, heading] = await Promise.all([
            art.boundingBox(),
            article.getByRole("heading").boundingBox(),
          ]);
          if (width === 360) {
            assert.ok(image.y + image.height <= heading.y);
          } else {
            assert.ok(image.x >= heading.x + heading.width);
          }
        };

        await expectStep("Plan", "invite-failure");
        await showcase.locator(".walkthrough[data-playing]").waitFor();
        const controls = progress.getByRole("button");
        assert.equal(await controls.count(), 4);
        assert.equal(await showcase.getByRole("button").count(), 4);
        for (const control of await controls.all()) {
          const target = await control.boundingBox();
          assert.ok(target.width >= 44 && target.height >= 44);
        }
        await showcase.getByText("Invite expired", { exact: true }).waitFor();

        const spacing = await page.evaluate(() => {
          const bounds = (selector) =>
            document.querySelector(selector).getBoundingClientRect();
          const slides = document.querySelector(".walkthrough-scenes");
          const timeline = document.querySelector(".run-progress");
          return {
            before: bounds("#showcase-title").top - bounds(".hero").bottom,
            after: bounds("#workflow-title").top - bounds(".run-record").bottom,
            timelineFollowsSlides: Boolean(
              slides.compareDocumentPosition(timeline) &
              Node.DOCUMENT_POSITION_FOLLOWING,
            ),
            timelineGap:
              timeline.getBoundingClientRect().top -
              slides.getBoundingClientRect().bottom,
          };
        });
        assert.ok(spacing.timelineFollowsSlides && spacing.timelineGap >= -1);
        assert.ok(
          spacing.before >= 0 && spacing.before <= 64,
          `Tour entry gap: ${spacing.before}px`,
        );
        assert.ok(
          spacing.after >= 0 && spacing.after <= 100,
          `Tour exit gap: ${spacing.after}px`,
        );

        const pageY = await page.evaluate(() => scrollY);
        if (width === 360) {
          await stage("Build").tap();
          const autoplay = showcase.getByRole("switch", { name: "Autoplay" });
          assert.equal(await autoplay.isChecked(), false);
          await autoplay.tap();
          await showcase.locator(".walkthrough[data-playing]").waitFor();
          assert.equal(await autoplay.isChecked(), true);
        } else {
          await stage("Build").click();
        }
        await expectStep("Build", "invite-runner");
        await stage("Approve").click();
        await expectStep("Approve", "invite-review");
        await page.keyboard.press("ArrowRight");
        await expectStep("Verify", "invite-verify");
        await showcase.getByText("Invite accepted", { exact: true }).waitFor();
        for (const [key, name, id] of [
          ["ArrowRight", "Plan", "invite-failure"],
          ["ArrowLeft", "Verify", "invite-verify"],
          ["Home", "Plan", "invite-failure"],
          ["End", "Verify", "invite-verify"],
        ]) {
          await page.keyboard.press(key);
          await expectStep(name, id);
          assert.ok(
            await stage(name).evaluate((button) => button.matches(":focus")),
          );
        }

        await stage("Verify").click();
        await expectStep("Verify", "invite-verify");
        assert.equal(await page.evaluate(() => scrollY), pageY);
        await stage("Plan").click();
        await expectStep("Plan", "invite-failure");
        await showcase.getByRole("article").hover();
        const beforeScroll = await page.evaluate(() => scrollY);
        await page.mouse.wheel(0, 350);
        await page.waitForFunction(
          (previousY) => scrollY > previousY + 100,
          beforeScroll,
        );
        await expectStep("Plan", "invite-failure");
        const workflowHeading = await page
          .locator("#workflow-title")
          .boundingBox();
        assert.ok(
          workflowHeading.y + workflowHeading.height > 0 &&
            workflowHeading.y < page.viewportSize().height,
        );

        await hero.getByRole("link", { name: "See a factory run" }).click();
        const skip = showcase.getByRole("link", {
          name: "Skip the factory run",
        });
        await skip.focus();
        for (const control of await controls.all()) {
          await page.keyboard.press("Tab");
          assert.ok(
            await control.evaluate((button) => button.matches(":focus")),
          );
        }
        await skip.focus();
        await page.keyboard.press("Enter");
        assert.equal(new URL(page.url()).hash, "#workflow");
        assert.equal(
          await page.locator(":focus").getAttribute("id"),
          "workflow",
        );

        const workflow = page.getByRole("region", {
          name: "How the factory runs",
        });
        assert.equal(await workflow.getByRole("article").count(), 3);
        await workflow
          .getByRole("link", { name: "Deployment verification guide" })
          .waitFor();
        await page.locator("#evidence > summary").click();
        assert.ok(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
        );
        await page
          .getByRole("heading", { name: "Start with one issue" })
          .waitFor();
        assert.equal(
          await page.locator("main > section").last().getAttribute("id"),
          "quickstart",
        );
        await page.getByRole("button", { name: "Copy command" }).click();
        assert.equal(
          await page.evaluate(() => navigator.clipboard.readText()),
          "make checkout-acceptance",
        );
        await page
          .getByRole("banner")
          .getByRole("link", { name: "Workspace", exact: true })
          .click();
        await page
          .getByRole("heading", { name: "Overview", exact: true })
          .waitFor();
        assert.equal(new URL(page.url()).pathname, "/app/");
        await expectFontFamily(page.locator(".page-head p"), bodyFamily);
        await expectFontFamily(
          page.locator("h1, h2, h3, button, input, select, textarea"),
          brandFamily,
        );
        assert.equal(
          await page.locator("html").getAttribute("data-theme"),
          "light",
        );
        assert.equal(
          await page
            .locator('link[rel="icon"][type="image/svg+xml"]')
            .getAttribute("href"),
          favicon,
        );
        await page.goto(origin + "/#/plans?project=p1");
        await page
          .getByRole("heading", { name: "Plans", exact: true })
          .first()
          .waitFor();
        assert.equal(new URL(page.url()).hash, "#/plans?project=p1");
      }
    },
  );
  await t.test(
    "the factory run loops and holds its place for pointer and keyboard users",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 1440, height: 900 },
        reducedMotion: "no-preference",
      });
      t.after(() => page.close());
      await page.clock.install({ time: "2026-01-01T00:00:00Z" });
      await page.goto(origin + "/#quickstart");
      const tour = page.getByRole("region", { name: "Inside a factory run" });
      const button = (name) => tour.getByRole("button", { name, exact: true });
      const connectorScales = () =>
        tour.locator(".run-progress li:not(:last-child)").evaluateAll((items) =>
          items.map((item) => {
            const fill = getComputedStyle(item, "::after");
            return new DOMMatrixReadOnly(fill.transform).a;
          }),
        );
      const expectCurrent = async (name) => {
        const selected = button(name);
        assert.equal(await selected.getAttribute("aria-current"), "step");
        assert.equal(
          await tour.getByRole("article").getAttribute("id"),
          await selected.getAttribute("aria-controls"),
        );
      };

      await expectCurrent("Plan");
      await page.clock.pauseAt("2026-01-01T00:01:00Z");
      await expectCurrent("Plan");
      const record = tour.locator(".run-record");
      const playing = tour.locator(".walkthrough[data-playing]");
      await record.evaluate((card) => card.scrollIntoView({ block: "center" }));
      await playing.waitFor();
      const autoplay = tour.getByRole("switch", { name: "Autoplay" });
      await autoplay.click();
      assert.equal(await autoplay.isChecked(), false);
      await page.clock.runFor(8500);
      await expectCurrent("Plan");
      await autoplay.click();
      assert.equal(await autoplay.isChecked(), true);
      await playing.waitFor();
      const numbers = tour.locator(
        '.run-progress button .stage-number[aria-hidden="true"]:visible',
      );
      assert.deepEqual(await numbers.allInnerTexts(), ["1", "2", "3", "4"]);
      await page.clock.runFor(3000);
      await record.hover();
      const held = await connectorScales();
      assert.ok(held[0] > 0 && held[0] < 1);
      assert.deepEqual(held.slice(1), [0, 0]);
      await page.clock.runFor(8500);
      assert.deepEqual(await connectorScales(), held);
      await expectCurrent("Plan");
      await page.mouse.move(1, 1);
      await playing.waitFor();
      await page.clock.runFor(3000);
      const [resumed] = await connectorScales();
      assert.ok(resumed > held[0] && resumed < 1);
      await expectCurrent("Plan");
      await page.clock.runFor(1250);
      await expectCurrent("Build");

      await record.hover();
      const animations = await tour.getByRole("article").evaluate((stage) =>
        stage
          .getAnimations({ subtree: true })
          .filter((animation) => animation instanceof CSSAnimation)
          .map((animation) => animation.playState),
      );
      assert.ok(
        animations.includes("paused") && !animations.includes("running"),
      );
      await button("Verify").click();
      assert.deepEqual(await connectorScales(), [1, 1, 1]);
      const selectedArt = tour
        .getByRole("article")
        .locator(".run-illustration img");
      assert.equal(
        await selectedArt.evaluate((image) => getComputedStyle(image).opacity),
        "1",
      );
      await page.clock.runFor(8500);
      await expectCurrent("Verify");
      await page.mouse.move(1, 1);
      assert.ok(
        await button("Verify").evaluate((step) => step.matches(":focus")),
      );
      await playing.waitFor();
      await page.clock.runFor(7250);
      await expectCurrent("Plan");

      const skip = tour.getByRole("link", { name: "Skip the factory run" });
      await skip.focus();
      await page.keyboard.press("Tab");
      assert.ok(
        await button("Plan").evaluate((step) => step.matches(":focus")),
      );
      await page.clock.runFor(8500);
      await expectCurrent("Plan");
      await page.keyboard.press("Shift+Tab");
      assert.ok(await skip.evaluate((link) => link.matches(":focus")));
      await playing.waitFor();
      for (const name of ["Build", "Approve", "Verify", "Plan"]) {
        await page.clock.runFor(7050);
        await expectCurrent(name);
      }
    },
  );
  await t.test(
    "only deliberate horizontal swipes navigate the factory run and pause autoplay",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 390, height: 844 },
        hasTouch: true,
        isMobile: true,
        reducedMotion: "no-preference",
      });
      t.after(() => page.close());
      await page.goto(origin + "/#showcase");
      const tour = page.getByRole("region", { name: "Inside a factory run" });
      const autoplay = tour.getByRole("switch", { name: "Autoplay" });
      await tour.locator(".walkthrough[data-playing]").waitFor();
      const session = await page.context().newCDPSession(page);
      const swipe = async (dx, dy) => {
        const box = await tour.locator(".walkthrough-scenes").boundingBox();
        const x = box.x + box.width / 2;
        const y = box.y + box.height / 2;
        for (const fraction of [0, 0.5, 1]) {
          await session.send("Input.dispatchTouchEvent", {
            type: fraction === 0 ? "touchStart" : "touchMove",
            touchPoints: [{ x: x + dx * fraction, y: y + dy * fraction }],
          });
        }
        await session.send("Input.dispatchTouchEvent", {
          type: "touchEnd",
          touchPoints: [],
        });
      };
      const expectStage = async (name, playing) => {
        const stage = tour.getByRole("button", { name, exact: true });
        assert.equal(await stage.getAttribute("aria-current"), "step");
        assert.equal(
          await tour.getByRole("article").getAttribute("id"),
          await stage.getAttribute("aria-controls"),
        );
        assert.equal(await autoplay.isChecked(), playing);
      };

      await expectStage("Plan", true);
      await swipe(-24, 2);
      await expectStage("Plan", true);
      await swipe(-130, 6);
      await expectStage("Build", false);
      await swipe(130, -6);
      await expectStage("Plan", false);

      // Chromium can suppress a tap immediately after a synthetic swipe.
      // Resume by keyboard and confirm playback before testing vertical scroll.
      await autoplay.press("Space");
      await expectStage("Plan", true);
      await tour.locator(".walkthrough[data-playing]").waitFor();
      await swipe(-72, 160);
      await expectStage("Plan", true);
    },
  );
  await t.test(
    "all four factory stages are readable in the static layout",
    async (t) => {
      for (const options of [
        { javaScriptEnabled: false },
        { viewport: { width: 700, height: 400 } },
        { reducedMotion: "reduce" },
      ]) {
        const page = await browser.newPage({
          viewport: { width: 360, height: 800 },
          ...options,
        });
        t.after(() => page.close());
        await page.goto(origin + "/#showcase");
        const showcase = page.getByRole("region", {
          name: "Inside a factory run",
        });
        const scenes = showcase.getByRole("article");
        assert.deepEqual(
          await scenes.evaluateAll((articles) => articles.map(({ id }) => id)),
          ["invite-failure", "invite-runner", "invite-review", "invite-verify"],
        );
        let previousBottom = 0;
        for (const scene of await scenes.all()) {
          const box = await scene.boundingBox();
          assert.ok(box.height > 0 && box.y >= previousBottom - 1);
          previousBottom = box.y + box.height;
        }
        assert.equal(await showcase.locator("article[inert]").count(), 0);
        assert.equal(await showcase.getByRole("button").count(), 0);
        assert.equal(await showcase.getByRole("switch").count(), 0);
        assert.ok(
          await page.evaluate(
            () => document.documentElement.scrollWidth <= innerWidth,
          ),
        );
      }
    },
  );
  await t.test(
    "slow workspace reads survive the next polling interval",
    async (t) => {
      const page = await browser.newPage();
      t.after(() => page.close());
      await page.clock.install();
      let reads = 0;
      const started = Promise.withResolvers();
      const release = Promise.withResolvers();
      await page.route("**/api/v1/state", async (route) => {
        const state = fixture();
        const read = ++reads;
        if (read === 1) {
          started.resolve();
          await release.promise;
        }
        state.projects[0].name = "Workspace read " + read;
        await route.fulfill({ json: state });
      });
      await page.goto(url);
      await started.promise;
      await page.clock.fastForward(13000);
      release.resolve();
      await page.getByRole("link", { name: /^Workspace read 1 / }).waitFor();
      assert.equal(reads, 1);
      await page.clock.fastForward(13000);
      await page.getByRole("link", { name: /^Workspace read 2 / }).waitFor();
    },
  );
  await t.test(
    "legacy plans render and an acknowledged plan save is not retried",
    async (t) => {
      const page = await browser.newPage();
      t.after(() => page.close());
      const state = fixture();
      const legacy = {
        id: "legacy",
        projectId: "p1",
        title: "Legacy plan",
        version: 1,
        status: "approved",
        executionOrder: [1],
        document: {
          milestone: "First release",
          tickets: [{ number: 1, title: "Legacy ticket", criteria: null }],
        },
      };
      state.plans = [
        legacy,
        {
          ...legacy,
          id: "empty",
          title: "Plan without tickets",
          document: { tickets: null },
        },
      ];
      let rejectWrite = true,
        failRead = false,
        writes = 0;
      await page.route("**/api/v1/state", (route) =>
        failRead
          ? route.fulfill({
              status: 503,
              json: { error: "Snapshot unavailable" },
            })
          : route.fulfill({ json: state }),
      );
      await page.route("**/api/v1/plans", (route) => {
        writes++;
        if (rejectWrite)
          return route.fulfill({
            status: 409,
            json: { error: "Project changed" },
          });
        const { plan } = route.request().postDataJSON();
        state.projects[0].version++;
        state.plans.push({
          ...legacy,
          id: "new",
          title: plan.title,
          document: plan,
          status: "proposed",
        });
        failRead = true;
        return route.fulfill({ status: 201, json: { id: "new" } });
      });
      await page.goto(url + "/#/plans?project=p1");
      await page
        .getByRole("heading", { name: "Plan without tickets" })
        .waitFor();
      await page.getByText("#1 · Legacy ticket").click();
      await page.getByText("No criteria recorded").waitFor();
      await page.getByRole("button", { name: "Draft plan" }).click();
      const editor = page.getByRole("dialog");
      await editor
        .getByLabel("Deliverable", { exact: true })
        .fill("Saved version");
      await editor.getByLabel("Milestone", { exact: true }).fill("Release");
      await editor.getByLabel("GitHub issue number").fill("7");
      await editor.getByLabel("Ticket title").fill("Show acceptance criteria");
      await editor
        .getByLabel(/Acceptance criteria/)
        .fill("Criteria are readable.");
      await editor.getByLabel("Verification method").fill("Browser test");
      await editor.getByRole("button", { name: "Save draft" }).click();
      await editor
        .getByRole("alert")
        .filter({ hasText: "Project changed" })
        .waitFor();
      assert.equal(writes, 1);
      rejectWrite = false;
      await editor.getByRole("button", { name: "Save draft" }).click();
      await editor.waitFor({ state: "hidden" });
      await page
        .getByText(
          /Your request succeeded, but the workspace could not be refreshed/,
        )
        .waitFor();
      assert.equal(
        await page.getByRole("button", { name: "Draft plan" }).isDisabled(),
        true,
      );
      failRead = false;
      await page.getByRole("button", { name: "Refresh", exact: true }).click();
      await page.getByRole("heading", { name: "Saved version" }).waitFor();
      assert.equal(writes, 2);
    },
  );
  await t.test(
    "correction history keeps validation and reviews on their own revisions",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 360, height: 800 },
      });
      t.after(() => page.close());
      const state = fixture();
      const first = "a".repeat(40),
        second = "b".repeat(40),
        third = "c".repeat(40);
      function stage(phase, candidateSha, values = {}) {
        return {
          phase,
          candidateSha,
          changedFiles: phase === "implement" ? 1 : 0,
          importantFindings: 0,
          minorFindings: 0,
          ...values,
        };
      }
      const evidence = [
        stage("implement", first),
        stage("validate", first, { exitCode: 0 }),
        stage("review", first, { importantFindings: 2 }),
      ];
      const attempt = {
        id: "d".repeat(32),
        projectId: project.id,
        machine: "Builder",
        repository: project.repository,
        issueNumber: 12,
        state: "waiting",
        phase: "implement",
        reasonCode: "review_correction",
        version: 12,
        baseSha: "f".repeat(40),
        candidateSha: first,
        updatedAt: state.updatedAt,
        connection: "connected",
        evidence: null,
      };
      state.attempts = [attempt];
      await page.route("**/api/v1/state", (route) =>
        route.fulfill({ json: state }),
      );
      await page.goto(url + "/#/work?project=p1&id=" + attempt.id);
      const history = page.getByRole("region", { name: "Correction history" });
      const rows = history.getByRole("listitem");
      await page.getByText("No stage evidence synchronized yet.").waitFor();
      assert.equal(await history.count(), 0);
      attempt.evidence = evidence;
      await page.reload();
      await page.getByRole("heading", { name: "Execution evidence" }).waitFor();
      assert.equal(await history.count(), 0);

      evidence.push(stage("implement", second), stage("validate", second));
      Object.assign(attempt, {
        candidateSha: second,
        version: 14,
        phase: "validate",
        state: "running",
        reasonCode: "",
      });
      await page.reload();
      await rows.nth(1).getByText("No validation result").waitFor();
      assert.doesNotMatch(await rows.nth(1).innerText(), /review|exit 0/i);
      await rows.first().getByText("2 important findings").waitFor();
      assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth),
        360,
      );

      evidence.push(
        stage("validate", second, { exitCode: 0 }),
        stage("review", second, { minorFindings: 1 }),
        stage("review", second, { importantFindings: 1 }),
        stage("implement", third),
        stage("validate", third, { exitCode: 0 }),
        stage("review", third),
        stage("review", third),
      );
      Object.assign(attempt, {
        candidateSha: third,
        version: 23,
        phase: "review",
      });
      await page.reload();
      await rows.nth(2).getByText("Validation exit 0 · 2 reviews").waitFor();
      assert.deepEqual(
        await history.locator("code").allTextContents(),
        [first, second, third].map((sha) => sha.slice(0, 10)),
      );
      assert.match(await rows.first().innerText(), /1 review\b/);
      assert.match(
        await rows.nth(1).innerText(),
        /2 reviews\s+1 important finding\b/,
      );
      assert.doesNotMatch(
        await history.innerText(),
        /approved|passed|automatic/i,
      );
      assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth),
        360,
      );

      await page.setViewportSize({ width: 1440, height: 900 });
      evidence.push(stage("validate", third, { exitCode: 1 }));
      Object.assign(attempt, {
        phase: "validate",
        state: "failed",
        version: 24,
      });
      await page.reload();
      await rows.nth(2).getByText("Validation exit 1").waitFor();
      assert.doesNotMatch(await rows.nth(2).innerText(), /reviews/);
      assert.equal(
        await page
          .locator("details summary")
          .filter({ hasText: /^Review/ })
          .count(),
        5,
      );
      assert.equal(await history.getByRole("button").count(), 0);
      assert.equal(await page.locator(".behavior-evidence").count(), 0);
    },
  );
  await t.test(
    "registered behavior evidence follows validation and stays distinct from review",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 320, height: 800 },
      });
      t.after(() => page.close());
      const state = fixture();
      const first = "a".repeat(40),
        second = "b".repeat(40);
      const stage = (candidateSha, phase, fields = {}) => ({
        candidateSha,
        phase,
        changedFiles: phase === "implement" ? 1 : 0,
        importantFindings: 0,
        minorFindings: 0,
        ...fields,
      });
      const mismatch = {
        behaviorOutcome: "behavior_mismatch",
        behaviorChecks: 3,
        exitCode: 42,
      };
      const passed = {
        behaviorOutcome: "passed",
        behaviorChecks: 3,
        exitCode: 0,
      };
      const attempt = {
        id: "d".repeat(32),
        projectId: project.id,
        machine: "Builder",
        repository: project.repository,
        issueNumber: 12,
        phase: "review",
        state: "running",
        version: 10,
        baseSha: "f".repeat(40),
        candidateSha: second,
        updatedAt: state.updatedAt,
        connection: "connected",
        evidence: [
          stage(first, "implement"),
          stage(first, "validate", mismatch),
          stage(second, "implement"),
          stage(second, "validate", passed),
          stage(second, "review", { importantFindings: 1 }),
        ],
      };
      state.attempts = [attempt];
      await page.route("**/api/v1/state", (route) =>
        route.fulfill({ json: state }),
      );
      await page.goto(url + "/#/work?project=p1&id=" + attempt.id);
      const history = page.getByRole("region", { name: "Correction history" });
      const rows = history.getByRole("listitem");
      const details = page.locator("details summary .behavior-evidence");
      await rows.first().getByText("Behavior mismatch").waitFor();
      await rows
        .first()
        .getByText("3 registered checks · Reported by runner")
        .waitFor();
      assert.doesNotMatch(await rows.first().innerText(), /failed|passed/i);
      await rows.last().getByText("3 behavior checks passed").waitFor();
      await rows.last().getByText("1 important finding").waitFor();
      assert.doesNotMatch(
        await history.innerText(),
        /approved|ready|deployed/i,
      );
      assert.equal(await details.count(), 2);
      assert.match(await details.first().innerText(), /Behavior mismatch/);
      assert.match(
        await details.last().innerText(),
        /3 behavior checks passed/,
      );
      assert.equal(await page.getByText(/Reported by runner/).count(), 4);
      assert.equal(await history.getByRole("button").count(), 0);
      for (const width of [320, 375, 768, 1440]) {
        await page.setViewportSize({ width, height: 850 });
        assert.equal(
          await page.evaluate(() => document.documentElement.scrollWidth),
          width,
        );
        assert.equal(
          await history.evaluate((el) => el.scrollWidth <= el.clientWidth),
          true,
        );
      }

      // Generic validation supersedes the previous result only in history.
      attempt.evidence.push(stage(second, "validate", { exitCode: 0 }));
      attempt.version++;
      await page.reload();
      await rows.last().getByText("Validation exit 0 · 0 reviews").waitFor();
      assert.doesNotMatch(
        await rows.last().innerText(),
        /behavior|reported by runner/i,
      );
      assert.equal(await details.count(), 2);
      attempt.evidence = [
        stage(first, "implement"),
        stage(first, "validate", { exitCode: 0 }),
        stage(first, "validate", { exitCode: 40 }),
        stage(first, "validate", { ...mismatch, exitCode: 43 }),
        stage(first, "validate", { ...mismatch, exitCode: 0 }),
        stage(first, "validate", { ...passed, exitCode: 1 }),
        stage(first, "validate", { ...passed, behaviorChecks: 0 }),
        stage(first, "validate", { ...passed, behaviorChecks: 33 }),
        stage(first, "validate", { ...passed, behaviorChecks: 1.5 }),
        stage("", "validate", passed),
        stage(first, "review", passed),
        stage(second, "implement"),
        stage(second, "validate", {
          behaviorOutcome: "passed",
          behaviorChecks: 1,
        }),
      ];
      attempt.version++;
      await page.reload();
      await page.getByRole("heading", { name: "Execution evidence" }).waitFor();
      assert.equal(await page.locator(".behavior-evidence").count(), 0);
      assert.equal(await history.count(), 0);
    },
  );
  await t.test(
    "mobile work shows a version-bound local approval and respects dispatch pause",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 360, height: 800 },
      });
      t.after(() => page.close());
      const state = fixture();
      state.projects[0].paused = false;
      const id = "a".repeat(32);
      state.attempts = [
        {
          id,
          projectId: "p1",
          machine: "Builder",
          repository: "example/storefront",
          issueNumber: 7,
          phase: "implement",
          state: "waiting",
          reasonCode: "plan_review_required",
          version: 12,
          baseSha: "b".repeat(40),
          candidateSha: null,
          updatedAt: state.updatedAt,
          connection: "connected",
        },
      ];
      await page.route("**/api/v1/state", (route) =>
        route.fulfill({ json: state }),
      );
      const location = url + "#/work?project=p1&id=" + id;
      await page.goto(location);
      await page.getByRole("heading", { name: "Next action" }).waitFor();
      await page
        .getByText("Review the implementation plan", { exact: true })
        .waitFor();
      await page
        .getByText("bugsnitch local-continue --id " + id + " --version 12", {
          exact: true,
        })
        .waitFor();
      assert.equal(
        await page.evaluate(() => document.documentElement.scrollWidth),
        360,
      );
      state.workspace.stopped = true;
      await page.reload();
      await page
        .getByText("Workspace dispatch is stopped", { exact: true })
        .waitFor();
      assert.equal(await page.getByText(/bugsnitch local-continue/).count(), 0);
    },
  );
  await t.test(
    "only the named approver sees the ticket decision for the current version",
    async (t) => {
      const page = await browser.newPage({
        viewport: { width: 360, height: 800 },
      });
      t.after(() => page.close());
      const state = fixture();
      state.projects[0].paused = false;
      const id = "e".repeat(32);
      const action = {
        attemptId: id,
        version: 7,
        kind: "review_plan",
        disposition: "ask",
        approver: "assigned",
        expiresAt: new Date(Date.now() + 60_000).toISOString(),
      };
      state.attempts = [
        {
          id,
          projectId: "p1",
          machine: "Builder",
          repository: project.repository,
          issueNumber: 7,
          phase: "implement",
          state: "waiting",
          reasonCode: "plan_review_required",
          version: 7,
          baseSha: "b".repeat(40),
          candidateSha: null,
          connection: "connected",
          updatedAt: state.updatedAt,
          nextAction: action,
        },
      ];
      state.viewer = {
        id: "different",
        role: "approver",
        name: "Other approver",
      };
      let request;
      await page.route("**/api/v1/state", (route) =>
        route.fulfill({ json: state }),
      );
      await page.route(
        "**/api/v1/attempts/" + id + "/ticket-decision",
        (route) => {
          request = route.request().postDataJSON();
          action.answer = "approve";
          return route.fulfill({ json: { answer: "approve" } });
        },
      );
      await page.goto(url + "#/work?project=p1&id=" + id);
      await page.getByText(/Requested from assigned/).waitFor();
      const approve = page.getByRole("button", {
        name: "Approve reviewed plan",
      });
      assert.equal(await approve.count(), 0);
      state.viewer.id = "assigned";
      await page.reload();
      await approve.click();
      await approve.waitFor({ state: "hidden" });
      assert.deepEqual(request, { version: 7, answer: "approve" });
    },
  );
  for (const viewport of [
    { width: 1440, height: 900 },
    { width: 360, height: 800 },
  ]) {
    await t.test(viewport.width + "px viewport", async () => {
      const c = await browser.newContext({ viewport });
      try {
        let state = fixture(),
          mode = "normal",
          answers = [];
        let artifactReads = 0;
        const page = await c.newPage(),
          errors = [];
        page.on("pageerror", (e) => errors.push(e.message));
        await page.route("**/api/v1/**", async (route) => {
          const req = route.request(),
            path = new URL(req.url()).pathname;
          if (path.endsWith("/state")) return route.fulfill({ json: state });
          if (path.endsWith("/answer")) {
            const body = req.postDataJSON();
            answers.push(body);
            if (mode === "lose-request") {
              mode = "normal";
              return route.abort("connectionreset");
            }
            Object.assign(state.decisions[0], {
              answer: body.answer,
              requestId: body.requestId,
              status: "answered",
              version: 2,
            });
            if (mode === "lose-reply") {
              mode = "normal";
              return route.abort("connectionreset");
            }
            return route.fulfill({ json: { id: "d1", answer: body.answer } });
          }
          if (path.endsWith("/policy")) {
            const b = req.postDataJSON();
            assert.deepEqual(b, {
              version: 4,
              preset: "Autonomous within limits",
            });
            Object.assign(state.projects[0], {
              preset: b.preset,
              autoTriage: true,
              requirePlan: true,
              version: 5,
            });
            return route.fulfill({ json: { preset: b.preset } });
          }
          if (path.endsWith("/attempts/a1/diff")) {
            artifactReads++;
            const metadata = state.attempts[0].sharedDiff;
            return route.fulfill({
              json: {
                ...metadata,
                digest: artifactReads === 1 ? "old" : metadata.digest,
                text: "+<img src=x onerror=alert(1)>" + "a".repeat(350),
              },
            });
          }
          if (path.endsWith("/retention")) {
            assert.deepEqual(req.postDataJSON(), { version: 5, days: 7 });
            state.projects[0].version++;
            state.projects[0].retentionDays = 7;
            return route.fulfill({ json: { days: 7 } });
          }
          if (path.endsWith("/devices/desktop/limits")) {
            assert.deepEqual(req.postDataJSON(), { turns: 4, version: 1 });
            state.devices[0].turnLimit = 4;
            state.limits.version++;
            return route.fulfill({ json: { turns: 4, version: 2 } });
          }
          if (path.endsWith("/workspace/dispatch")) {
            const body = req.postDataJSON();
            assert.equal(body.version, state.workspace.dispatchVersion);
            assert.ok(body.requestId);
            Object.assign(state.workspace, {
              stopped: body.stopped,
              dispatchVersion: body.version + 1,
            });
            return route.fulfill({ status: 202, json: { accepted: true } });
          }
          if (path.endsWith("/publications")) {
            const b = req.postDataJSON();
            assert.equal(b.plan.tickets[0].number, 1);
            state.publications = [
              {
                id: "pub1",
                projectId: "p1",
                version: 1,
                status: "proposed",
                document: b.plan,
                issues: [],
              },
            ];
            return route.fulfill({
              status: 201,
              json: { id: "pub1", status: "proposed" },
            });
          }
          if (path.endsWith("/publications/pub1/approve")) {
            assert.deepEqual(req.postDataJSON(), { version: 1 });
            state.publications[0].status = "accepted";
            return route.fulfill({ status: 202, json: { status: "accepted" } });
          }
          if (path.endsWith("/pairings"))
            return route.fulfill({
              status: 201,
              json: {
                code: "0123456789abcdef",
                expiresAt: "2026-11-21T15:16:00Z",
              },
            });
          return route.fulfill({
            status: 404,
            json: { error: "Unconfigured test route" },
          });
        });
        await page.goto(url);
        await page
          .getByRole("heading", { name: "Overview", exact: true })
          .waitFor();
        if (process.env.BUGSNITCH_SCREENSHOTS) {
          await page.evaluate(() => document.fonts.ready);
          await mkdir(process.env.BUGSNITCH_SCREENSHOTS, { recursive: true });
          await page.screenshot({
            path: resolve(
              process.env.BUGSNITCH_SCREENSHOTS,
              "fixture-overview-" + viewport.width + ".png",
            ),
          });
        }
        await page.keyboard.press("Tab");
        assert.equal(
          await page.locator(":focus").innerText(),
          "Skip to content",
        );
        await page.keyboard.press("Enter");
        assert.equal(
          await page.locator(":focus").getAttribute("id"),
          "main-content",
        );
        const noOverflow = async () =>
          assert.ok(
            await page.evaluate(
              () => document.documentElement.scrollWidth <= innerWidth,
            ),
            "horizontal page overflow",
          );
        await noOverflow();
        if (viewport.width === 360) {
          await page.getByRole("button", { name: "Open navigation" }).click();
          await page
            .getByRole("dialog")
            .getByRole("link", { name: /Decisions/ })
            .click();
        } else
          await page
            .getByRole("navigation")
            .getByRole("link", { name: /Decisions/ })
            .click();
        await page
          .getByRole("button", { name: "Keep paused", exact: true })
          .waitFor();
        // The open tab still has the old record. A fresh read on click must prevent this POST.
        state.decisions[0].status = "stale";
        await page
          .getByRole("button", { name: "Keep paused", exact: true })
          .click();
        await page
          .getByRole("alert")
          .filter({ hasText: "This decision changed" })
          .waitFor();
        assert.equal(answers.length, 0);
        state = fixture();
        await page.reload();
        await page
          .getByRole("button", { name: "Keep paused", exact: true })
          .waitFor();
        await c.setOffline(true);
        await page
          .getByText(/Offline. Displaying the last received workspace state/)
          .waitFor();
        assert.equal(
          await page
            .getByRole("button", { name: "Keep paused", exact: true })
            .isDisabled(),
          true,
        );
        await c.setOffline(false);
        await page.waitForFunction(() =>
          [...document.querySelectorAll("button")].some(
            (b) => b.textContent === "Keep paused" && !b.disabled,
          ),
        );
        // Delivery failed before the service committed. An explicit retry must reuse the same ID.
        mode = "lose-request";
        await page
          .getByRole("button", { name: "Keep paused", exact: true })
          .click();
        await page
          .getByRole("alert")
          .filter({ hasText: "service could not be reached" })
          .waitFor();
        assert.equal(answers.length, 1);
        await page
          .getByRole("button", { name: "Keep paused", exact: true })
          .click();
        await page.getByText("Recorded answer · Keep paused").waitFor();
        assert.equal(answers.length, 2);
        assert.equal(answers[0].requestId, answers[1].requestId);
        // A completed answer is read back after reload without replaying a mutation.
        await page.reload();
        await page.getByText("Recorded answer · Keep paused").waitFor();
        assert.equal(answers.length, 2);
        state = fixture();
        await page.reload();
        await page
          .getByRole("button", { name: "Resume dispatch", exact: true })
          .waitFor();
        mode = "lose-reply";
        await page
          .getByRole("button", { name: "Resume dispatch", exact: true })
          .click();
        await page.getByText("Recorded answer · Resume dispatch").waitFor();
        assert.equal(answers.length, 3);
        await page.reload();
        await page.getByText("Recorded answer · Resume dispatch").waitFor();
        assert.equal(answers.length, 3);
        for (const section of [
          "plans",
          "work",
          "prs",
          "incidents",
          "devices",
          "chat",
          "settings",
        ]) {
          await page.goto(url + "/#/" + section + "?project=p1");
          await page
            .getByRole("main")
            .getByRole("heading", { level: 1 })
            .waitFor();
          await noOverflow();
        }
        await page.goto(url + "/#/devices?project=p1");
        await page
          .getByRole("button", { name: "Pair device", exact: true })
          .click();
        await page.getByLabel("Device name").fill("Test Mac");
        await page.getByRole("button", { name: "Generate code" }).click();
        await page.getByText("0123456789abcdef", { exact: true }).waitFor();
        await page.getByRole("button", { name: "Done", exact: true }).click();
        await noOverflow();
        state.devices = [
          {
            id: "desktop",
            name: "Local Mac",
            platform: "darwin/arm64",
            projects: ["p1"],
            revoked: false,
          },
        ];
        await page.goto(url + "/#/settings?project=p1");
        await page.reload();
        await page
          .getByRole("heading", { name: "Workspace capacity" })
          .waitFor();
        assert.equal(
          await page.getByRole("button", { name: "Save device limit" }).count(),
          0,
        );
        state.devices[0].turnLimit = 2;
        await page.reload();
        await page.getByLabel("Local Mac simultaneous model turns").fill("4");
        await page.getByRole("button", { name: "Save device limit" }).click();
        await page.getByText("Device limit updated.").waitFor();
        assert.equal(
          await page
            .getByLabel("Local Mac simultaneous model turns")
            .inputValue(),
          "4",
        );
        await page.getByRole("button", { name: "Edit project policy" }).click();
        await page
          .getByLabel("Autonomy preset")
          .selectOption("Autonomous within limits");
        await page.getByRole("button", { name: "Review changes" }).click();
        await page
          .getByRole("dialog", { name: "Confirm policy change" })
          .waitFor();
        assert.equal(state.projects[0].autoTriage, false);
        await page.getByRole("button", { name: "Apply policy" }).click();
        await page.getByText("Project policy saved.").waitFor();
        await page.goto(url + "/#/plans?project=p1");
        const plan = {
          id: "plan-1",
          projectId: "p1",
          version: 1,
          title: "Storefront launch",
          status: "approved",
          document: {
            title: "Storefront launch",
            milestone: "Release",
            target: "2026-11-28",
            forecast: "2026-11-27",
            assumptions: "Normal traffic",
            tickets: [1, 2, 3].map((n) => ({
              number: n,
              title: "Ticket " + n,
              criteria: ["Behavior verified"],
              verification: "Integration test",
              priority: 1,
              estimateHours: 4,
              dependencies: [],
              resources: [],
            })),
          },
          executionOrder: [1, 2, 3],
          progressForecast: {
            status: "unknown",
            completedTickets: 1,
            totalTickets: 3,
            completedEstimateHours: 4,
            totalEstimateHours: 12,
            asOf: "2026-11-21",
            reason: "Completion evidence spans only one day.",
          },
        };
        state.plans = [plan];
        await page.reload();
        const planPanel = page.locator("section").filter({
          has: page.getByRole("heading", { name: plan.title, exact: true }),
        });
        await planPanel
          .getByText("Completion evidence spans only one day.")
          .waitFor();
        assert.equal(
          await planPanel
            .getByText("Projected finish", { exact: true })
            .count(),
          0,
        );
        Object.assign(plan.progressForecast, {
          status: "projected",
          completedTickets: 2,
          completedEstimateHours: 8,
          date: "2026-11-30",
          targetDeltaDays: 2,
        });
        delete plan.progressForecast.reason;
        await page.reload();
        await planPanel
          .getByText("2026-11-30 · 2 days after target", { exact: true })
          .waitFor();
        await planPanel.getByText("2026-11-28", { exact: true }).waitFor();
        await planPanel.getByText("2026-11-27", { exact: true }).waitFor();
        await planPanel
          .getByText(/2 of 3 tickets with integration evidence/)
          .waitFor();
        await noOverflow();
        Object.assign(plan.progressForecast, {
          status: "complete",
          completedTickets: 3,
          completedEstimateHours: 12,
          date: "2026-11-28",
          asOf: "2026-11-28",
          targetDeltaDays: 0,
        });
        await page.reload();
        await planPanel
          .getByText("Recorded completion", { exact: true })
          .waitFor();
        await planPanel
          .getByText("2026-11-28 · On target date", { exact: true })
          .waitFor();
        assert.equal(
          await planPanel
            .getByText("Projected finish", { exact: true })
            .count(),
          0,
        );
        await page.getByRole("button", { name: "Draft plan" }).click();
        await page.getByLabel("Ticket source").selectOption("new");
        await page
          .getByLabel("Deliverable", { exact: true })
          .fill("Accurate totals");
        await page.getByLabel("Milestone", { exact: true }).fill("Rounding");
        await page.getByLabel("Provisional ticket number").fill("1");
        await page.getByLabel("Ticket title").fill("Round to cents");
        await page
          .getByLabel(/Acceptance criteria/)
          .fill("Fractional cents are rounded.");
        await page.getByLabel("Verification method").fill("Unit tests");
        await page
          .getByRole("button", { name: "Save publication proposal" })
          .click();
        await page.getByRole("button", { name: "Review publication" }).click();
        await page
          .getByRole("dialog", { name: "Create GitHub issues?" })
          .waitFor();
        assert.equal(state.publications[0].status, "proposed");
        await page
          .getByRole("button", { name: "Authorize issue creation" })
          .click();
        await page.getByText(/Publication accepted/).waitFor();
        assert.equal(state.publications[0].status, "accepted");
        await noOverflow();
        await page.goto(url + "/#/settings?project=p1");
        await page
          .getByRole("button", { name: "Review emergency stop" })
          .click();
        assert.equal(state.workspace.stopped, false);
        await page
          .getByRole("button", { name: "Stop workspace", exact: true })
          .click();
        await page
          .getByRole("button", { name: "Review workspace unlock" })
          .waitFor();
        assert.equal(state.workspace.stopped, true);
        await page
          .getByRole("button", { name: "Review workspace unlock" })
          .click();
        await page
          .getByRole("button", { name: "Unlock workspace", exact: true })
          .click();
        await page
          .getByRole("button", { name: "Review emergency stop" })
          .waitFor();
        assert.equal(state.projects[0].paused, true);
        await page.getByRole("button", { name: "Use dark theme" }).click();
        await page.reload();
        await page.getByRole("button", { name: "Use light theme" }).waitFor();
        await noOverflow();
        await page.getByLabel("Content retention in days").fill("7");
        await page.getByRole("button", { name: "Save retention" }).click();
        assert.equal(state.projects[0].retentionDays, 30);
        await page
          .getByRole("button", { name: "Apply shorter retention" })
          .click();
        await page.getByText("Retention period saved.").waitFor();
        const sha = "b".repeat(40),
          base = "a".repeat(40);
        state.attempts = [
          {
            id: "a1",
            projectId: "p1",
            machine: "Test Mac",
            repository: project.repository,
            issueNumber: 1,
            phase: "wrap_up",
            state: "completed",
            updatedAt: state.updatedAt,
            baseSha: base,
            candidateSha: sha,
            connection: "disconnected",
            version: 3,
            sharedDiff: {
              digest: "c".repeat(64),
              candidateSha: sha,
              baseSha: base,
              sharedAt: state.updatedAt,
            },
          },
        ];
        await page.goto(url + "/#/work?project=p1");
        await page.reload();
        await page
          .getByRole("textbox", { name: "Search issues and attempts" })
          .fill("Local candidate ready");
        const row = page.getByRole("link", { name: /Local candidate ready/ });
        assert.ok((await row.innerText()).includes(project.repository + " #1"));
        await row.click();
        const issueLink = page
          .getByRole("heading", { name: project.repository + " #1" })
          .getByRole("link");
        assert.equal(
          await issueLink.getAttribute("href"),
          `https://github.com/${project.repository}/issues/1`,
        );
        await page
          .locator(".panel-head")
          .filter({ has: issueLink })
          .getByText("Local candidate ready", { exact: true })
          .waitFor();
        assert.equal(
          await page.getByText("Completed", { exact: true }).count(),
          0,
        );
        await page.getByRole("button", { name: "Load shared diff" }).waitFor();
        assert.equal(artifactReads, 0);
        await page.getByRole("button", { name: "Load shared diff" }).click();
        await page.getByText(/The shared diff changed/).waitFor();
        assert.equal(
          await page
            .getByRole("region", { name: /Shared source diff/ })
            .count(),
          0,
        );
        await page.getByRole("button", { name: "Load shared diff" }).click();
        await page
          .getByRole("region", { name: /Shared source diff/ })
          .waitFor();
        assert.match(
          await page
            .getByRole("region", { name: /Shared source diff/ })
            .innerText(),
          /^\+<img/,
        );
        assert.equal(
          await page
            .getByRole("region", { name: /Shared source diff/ })
            .locator("img")
            .count(),
          0,
        );
        await noOverflow();
        assert.deepEqual(errors, []);
      } finally {
        await c.close();
      }
    });
  }
});

test("GitHub Projects ticket to worker, owner answer and handover", async (t) => {
  const { server, url } = await staticHost();
  t.after(() => server.close());
  const browser = await chromium.launch(
    process.env.BUGSNITCH_TEST_CHROME
      ? { executablePath: process.env.BUGSNITCH_TEST_CHROME, headless: true }
      : { channel: "chrome", headless: true },
  );
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  const state = fixture();
  state.projects[0].paused = false;
  state.projects[0].requirePlan = true;
  state.viewer = { id: "owner", name: "Owner", role: "owner" };
  state.devices = [
    { id: "other", projects: ["p2"], name: "Other runner" },
    { id: "revoked", projects: ["p1"], name: "Revoked runner", revoked: true },
    { id: "builder", projects: ["p1"], name: "Builder" },
  ];
  const ticket = {
    number: 42,
    title: "Handle empty carts",
    status: "Ready",
    itemId: "board-item",
  };
  const starts = [];
  const requests = [];
  let rejectImport = true;
  const id = "a".repeat(32);
  const writes = [];
  const plan = {
    id: "plan-42",
    projectId: "p1",
    version: 1,
    status: "proposed",
    title: "Handle empty carts",
    document: {
      milestone: "Empty cart",
      tickets: [{ ...ticket, estimateHours: 2 }],
    },
  };
  await page.route("**/api/v1/**", (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace("/api/v1/", "");
    if (path === "state") return route.fulfill({ json: state });
    if (path === "projects/p1/worker-starts")
      return route.fulfill({
        json: {
          starts,
          boardSync: starts.length
            ? [
                {
                  issueNumber: 42,
                  desired: "active",
                  applied: false,
                  reason: "Set an Active status option on GitHub.",
                },
              ]
            : [],
        },
      });
    if (path === "projects/p1/github-project/issues") {
      const payload = req.postDataJSON();
      requests.push(payload);
      const more = !!payload.after;
      return route.fulfill({
        json: {
          number: 8,
          title: "Delivery",
          issues: more ? [ticket] : [],
          nextCursor: more ? null : "next",
        },
      });
    }
    if (path === "projects/p1/github-project/import") {
      writes.push({ path, body: req.postDataJSON() });
      return rejectImport
        ? route.fulfill({
            status: 409,
            json: { error: "Ticket changed. Reload the board." },
          })
        : route.fulfill({
            json: { number: ticket.number, updatedAt: state.updatedAt },
          });
    }
    if (path === "projects/p1/issues/42/start") {
      const body = req.postDataJSON();
      writes.push({ path, body });
      starts.push({
        ...body,
        id: "start-42",
        issueNumber: 42,
        status: "queued",
      });
      return route.fulfill({ status: 202, json: starts[0] });
    }
    if (path === "plans/plan-42/approve") {
      writes.push({ path, body: req.postDataJSON() });
      plan.status = "approved";
      starts[0].attemptId = id;
      starts[0].status = "started";
      state.attempts = [
        {
          id,
          projectId: "p1",
          repository: project.repository,
          issueNumber: 42,
          version: 3,
          state: "waiting",
          phase: "plan",
          machine: "Builder",
          connection: "connected",
          updatedAt: state.updatedAt,
          baseSha: "b".repeat(40),
          reasonCode: "owner_input_required",
          nextAction: {
            attemptId: id,
            version: 3,
            kind: "owner_input",
            decisionKind: "owner_question",
            approver: "owner",
            disposition: "ask",
            question: "Should an empty cart return zero?",
            expiresAt: new Date(Date.now() + 60000).toISOString(),
          },
        },
      ];
      return route.fulfill({ json: {} });
    }
    if (path === "attempts/" + id + "/ticket-decision") {
      writes.push({ path, body: req.postDataJSON() });
      state.attempts[0].nextAction.answer = "answered";
      return route.fulfill({ json: {} });
    }
    return route.fulfill({ status: 404, json: { error: path } });
  });
  const work = url + "/app#/work?project=p1";
  await page.goto(work);
  await page.getByLabel("GitHub Project number").fill("8");
  await page.getByRole("button", { name: "Load tickets", exact: true }).click();
  await page.getByRole("button", { name: "Load more tickets" }).click();
  assert.deepEqual(requests, [{ number: 8 }, { number: 8, after: "next" }]);
  await page.getByLabel("Ticket", { exact: true }).selectOption("42");
  assert.deepEqual(
    await page
      .getByLabel("Assigned runner")
      .locator("option")
      .allTextContents(),
    ["Choose a computer", "Builder"],
  );
  const start = page.getByRole("button", { name: "Start worker", exact: true });
  await start.click();
  await page.getByText("Ticket changed. Reload the board.").waitFor();
  assert.deepEqual(writes, [
    {
      path: "projects/p1/github-project/import",
      body: { number: 8, issue: 42, itemId: "board-item" },
    },
  ]);
  rejectImport = false;
  await start.click();
  await page.getByText("Worker start queued.").waitFor();
  await page
    .getByText(/Active update pending · Set an Active status option/)
    .waitFor();
  const { requestId, ...binding } = writes.at(-1).body;
  assert.match(requestId, /^[a-f0-9-]{36}$/);
  assert.deepEqual(binding, {
    deviceId: "builder",
    planId: "",
    policyVersion: 1,
  });
  assert.equal(await start.count(), 0);
  state.plans = [plan];
  Object.assign(starts[0], { status: "awaiting_plan", planId: plan.id });
  await page.reload();
  await page.getByRole("link", { name: "Review proposed plan" }).click();
  await page.getByRole("button", { name: "Approve plan" }).click();
  await page.getByText("Plan approval recorded.").waitFor();
  assert.deepEqual(writes.at(-1), {
    path: "plans/plan-42/approve",
    body: { version: project.version },
  });
  await page.goto(work);
  await page.getByRole("link", { name: "View attempt" }).click();
  await page.getByText("Should an empty cart return zero?").waitFor();
  const answer = page.getByLabel("Your answer");
  const send = page.getByRole("button", { name: "Send answer to runner" });
  await answer.fill("é".repeat(1025));
  assert.equal(await send.isDisabled(), true);
  await answer.fill("  Return zero and keep the cart open.  ");
  await send.click();
  await send.waitFor({ state: "hidden" });
  assert.deepEqual(writes.at(-1).body, {
    version: 3,
    answer: "answered",
    feedback: "Return zero and keep the cart open.",
  });

  Object.assign(state.attempts[0], {
    state: "completed",
    phase: "wrap_up",
    candidateSha: "f".repeat(40),
    nextAction: {
      attemptId: id,
      version: 3,
      kind: "prepare_signoff",
      disposition: "ask",
    },
  });
  let previewError = true;
  const preview = {
    version: 1,
    digest: "d".repeat(64),
    criteria: ["An empty cart displays zero."],
    verification: "Run cart tests.",
    estimateHours: 2,
    assumptions: "The cart stays open.",
  };
  await page.route("**/draft-plan", (route) =>
    previewError
      ? route.fulfill({
          status: 503,
          json: { error: "Plan temporarily unavailable." },
        })
      : route.fulfill({ json: { plan: preview } }),
  );
  await page.route("**/draft-pr", (route) => {
    writes.push({ path: "draft-pr", body: route.request().postDataJSON() });
    return route.fulfill({ json: {} });
  });
  await page.reload();
  await page.getByLabel("Target branch").fill("main");
  await page.getByRole("button", { name: "Review draft request" }).click();
  const dialog = page.getByRole("dialog");
  const publish = dialog.getByRole("button", { name: "Request draft PR" });
  await dialog.getByText("Plan temporarily unavailable.").waitFor();
  assert.equal(await publish.isDisabled(), true);
  previewError = false;
  await dialog.getByRole("button", { name: "Reload plan preview" }).click();
  await dialog.getByText(preview.criteria[0]).waitFor();
  const share = dialog.getByLabel(
    "Include these assumptions in the GitHub draft",
  );
  assert.equal(await share.isChecked(), false);
  await share.check();
  await publish.click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(writes.at(-1).body.planDigest, preview.digest);
  assert.equal(writes.at(-1).body.sharePlanAssumptions, true);

  state.draftPRs = [
    {
      attemptId: id,
      projectId: "p1",
      candidateSha: "f".repeat(40),
      number: 49,
      status: "created",
      target: "main",
    },
  ];
  const pull = {
    projectId: "p1",
    number: 49,
    issueNumber: 42,
    version: 1,
    state: "OPEN",
    blockers: [],
    title: ticket.title,
    target: "main",
    head: "f".repeat(40),
    base: "b".repeat(40),
    draft: true,
    checks: "SUCCESS",
    checkCount: 1,
    review: "REVIEW_REQUIRED",
    issueState: "OPEN",
  };
  state.pullRequests = [pull];
  await page.reload();
  const nextAction = page
    .locator(".work-action")
    .filter({ has: page.getByRole("heading", { name: "Next action" }) });
  const github = "https://github.com/example/storefront/pull/49";
  assert.equal(
    await nextAction
      .getByRole("link", { name: "Mark draft ready for review on GitHub" })
      .getAttribute("href"),
    github,
  );
  pull.draft = false;
  await page.reload();
  assert.equal(
    await nextAction
      .getByRole("link", { name: "Request a review on GitHub" })
      .getAttribute("href"),
    github,
  );
  Object.assign(pull, {
    review: "APPROVED",
    signOff: { at: state.updatedAt },
    queue: { present: true },
  });
  await page.reload();
  await nextAction
    .getByRole("link", { name: "Review protected queue delivery" })
    .click();
  await page.getByRole("button", { name: "Preview queue policy" }).waitFor();
  pull.queue.present = false;
  await page.reload();
  assert.equal(
    await page
      .getByRole("link", { name: "Open GitHub merge controls" })
      .getAttribute("href"),
    github,
  );

  const handover = {
    environment: "production",
    build: "build-42",
    summary: "Empty carts are handled.",
    testSteps: "Open an empty cart.",
    evidenceDigest: "c".repeat(64),
    recordedAt: state.updatedAt,
    recordedBy: "owner",
    cost: {
      admittedTurns: 4,
      meteredTurns: 2,
      pricedTurns: 1,
      inputTokens: 100,
      outputTokens: 20,
      estimatedUSD: 0.12,
    },
  };
  state.pullRequests = [
    {
      projectId: "p1",
      number: 49,
      issueNumber: 42,
      version: 1,
      state: "MERGED",
      blockers: [],
      title: "Handle empty carts",
      target: "main",
      mergedSha: "d".repeat(40),
      handovers: [handover],
    },
  ];
  await page.goto(url + "/app#/prs?project=p1");
  await page.reload();
  await page.getByText("production · build-42").click();
  await page.getByText(/\$0\.12 partial estimate/).waitFor();
  await page.getByText(/Usage reported for 2 of 4 admitted turns/).waitFor();
  delete handover.cost;
  await page.reload();
  await page.getByText("production · build-42").click();
  await page.getByText(/Estimate unavailable/).waitFor();
  state.viewer.role = "operator";
  await page.goto(work);
  await page.reload();
  await page.getByRole("heading", { name: "Attempts", exact: true }).waitFor();
  assert.equal(
    await page.getByRole("heading", { name: "Start a worker" }).count(),
    0,
  );
});

test("incident triage and before-and-after QA evidence", async (t) => {
  const { server, url } = await staticHost();
  t.after(() => server.close());
  const browser = await chromium.launch(
    process.env.BUGSNITCH_TEST_CHROME
      ? { executablePath: process.env.BUGSNITCH_TEST_CHROME, headless: true }
      : { channel: "chrome", headless: true },
  );
  t.after(() => browser.close());
  const page = await browser.newPage({ viewport: { width: 360, height: 800 } });
  const state = fixture();
  const incident = {
    id: "shipping",
    projectId: "p1",
    version: 1,
    source: "manual",
    occurrences: 1,
    status: "Needs reproduction",
    observed: "Checkout charged for shipping",
    expected: "Free shipping",
  };
  state.incidents = [incident];
  const base = "a".repeat(40),
    head = "b".repeat(40);
  const screenshot = (
    await page.screenshot({ clip: { x: 0, y: 0, width: 8, height: 8 } })
  ).toString("base64");
  const report = {
    protocol: 1,
    attemptId: "c".repeat(32),
    issueNumber: 7,
    assertion: "Orders of $50 ship free",
    checkedAt: "2026-11-26T11:00:00Z",
    before: {
      revision: base,
      result: "fail",
      observed: "$5 shipping fee",
      screenshot,
    },
    after: {
      revision: head,
      result: "pass",
      observed: "Free shipping applied",
      screenshot,
    },
  };
  const path = "projects/p1/incidents/shipping/";
  let shared;
  await page.route("**/api/v1/**", (route) => {
    const req = route.request();
    const routePath = new URL(req.url()).pathname.slice("/api/v1/".length);
    switch (routePath) {
      case "state":
        return route.fulfill({ json: state });
      case path + "related-work":
        return route.fulfill({
          json: {
            items: [
              {
                number: 7,
                title: "Checkout shipping threshold",
                pull: false,
                match: ["checkout", "shipping"],
              },
              {
                number: 8,
                title: "Fix shipping threshold",
                pull: true,
                match: ["shipping", "threshold"],
              },
            ],
          },
        });
      case path + "link-issue":
        assert.deepEqual(req.postDataJSON(), { number: 7, version: 1 });
        Object.assign(incident, {
          issueNumber: 7,
          version: 2,
          promotion: "linked",
        });
        return route.fulfill({ json: { status: "linked" } });
      case path + "browser-qa":
        if (req.method() === "POST") {
          assert.deepEqual(req.postDataJSON(), { version: 2, report });
          shared = report;
        }
        return route.fulfill({ json: { report: shared || null } });
      case "projects/p1/pulls/8/browser-qa":
        return route.fulfill({ json: { report: shared || null } });
      default:
        return route.fulfill({
          status: 404,
          json: { error: "Fixture path unavailable" },
        });
    }
  });
  await page.goto(url + "/app#/incidents?project=p1&id=shipping");
  await page.getByRole("button", { name: "Find related work" }).click();
  const pr = page.getByRole("link", { name: "PR #8 Fix shipping threshold" });
  assert.equal(
    await pr.getAttribute("href"),
    "https://github.com/example/storefront/pull/8",
  );
  await page.getByRole("button", { name: "Link issue #7" }).click();
  await page.getByText("Share a browser QA report", { exact: true }).click();
  await page.getByLabel("Browser QA report file").setInputFiles({
    name: "browser-qa.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(report)),
  });
  await page
    .getByRole("img", { name: /Before browser screenshot/ })
    .evaluate((img) => img.decode());
  assert.equal(shared, undefined);
  await page
    .getByRole("button", { name: "Share QA report with project" })
    .click();
  await page
    .getByText("Browser QA evidence shared.", { exact: true })
    .waitFor();
  state.pullRequests = [
    {
      projectId: "p1",
      number: 8,
      issueNumber: 7,
      version: 1,
      state: "OPEN",
      title: "Fix shipping threshold",
      blockers: [],
      head,
      base,
    },
  ];
  await page.goto(url + "/app#/prs?project=p1&id=8");
  await page.reload();
  await page.getByRole("button", { name: "View browser QA evidence" }).click();
  await page
    .getByRole("img", { name: /After browser screenshot/ })
    .evaluate((img) => img.decode());
  state.pullRequests[0].head = "d".repeat(40);
  await page.reload();
  await page.getByRole("button", { name: "View browser QA evidence" }).click();
  await page
    .getByText(
      "No browser QA evidence has been shared for this pull request head.",
    )
    .waitFor();
});
