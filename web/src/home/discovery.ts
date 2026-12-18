// SPDX-License-Identifier: MPL-2.0
import type { HtmlTagDescriptor } from "vite";

// Vite writes these tags into the HTML. The workspace has its own noindex head.
export const publicPages = [
  {
    path: "/",
    imageAlt:
      "Black and red bug icon above the Bugsnitch wordmark on a light background.",
    title: "Bugsnitch | AI Code Repair for GitHub Issues",
    description:
      "Run AI coding agents on your own machines. Bugsnitch turns GitHub issues into reviewed pull requests and helps you verify fixes on the deployed build.",
  },
  {
    path: "/github-issue-automation/",
    illustration: "terminal",
    imageAlt: "A local computer running the regression test.",
    title: "Automate GitHub Issues with Local AI Coding Agents | Bugsnitch",
    description:
      "Set up a local runner to turn an approved GitHub issue into a draft pull request. Define the test, review the patch, and approve the exact commit.",
  },
  {
    path: "/deployment-verification/",
    illustration: "verified",
    imageAlt: "A browser confirming that the deployed fix works.",
    title: "Verify a Bug Fix After Deployment | Bugsnitch",
    description:
      "Match a GitHub deployment to the build your users receive. Repeat the action that failed and learn when a redeploy or rollback needs a fresh check.",
  },
  {
    path: "/self-hosted-coding-agents/",
    illustration: "architecture",
    imageAlt: "A workspace connected to the service and a runner.",
    title: "Self-Hosted AI Coding Agent Orchestration | Bugsnitch",
    description:
      "Run Bugsnitch with Docker Compose, PostgreSQL, and a macOS runner. See what data leaves your machine and test the workflow on one GitHub issue.",
  },
  {
    path: "/checkout-demo/",
    illustration: "review",
    imageAlt: "A magnifying glass over a code change.",
    title: "Test a Bug Fix Across Deployments | Bugsnitch Checkout Demo",
    description:
      "Reproduce a $5 shipping error, check a scripted repair in Chromium, and see why Bugsnitch requires fresh evidence after a redeploy. Run the demo locally.",
  },
];

const site = "https://bugsnitch.com/";
const repo = "https://github.com/lucasmkrx/bugsnitch";

export function discoveryTags(path: string): HtmlTagDescriptor[] {
  const page = publicPages.find((item) => item.path === path);
  if (!page) return [];

  const { title, description } = page;
  const home = path === "/";
  const url = new URL(path, site).href;
  const image =
    site + "brand/" + (home ? "social-share" : path.slice(1, -1)) + ".png";
  const alt = home ? page.imageAlt : title + ". " + page.imageAlt;
  const schema = {
    "@context": "https://schema.org",
    ...(home
      ? { "@type": "WebSite", "@id": site + "#website", name: "Bugsnitch" }
      : {
          "@type": "TechArticle",
          headline: title.split(" | ")[0],
          isPartOf: { "@id": site + "#website" },
          mainEntityOfPage: url,
        }),
    url,
    description,
    inLanguage: "en",
    image,
    about: {
      "@type": "SoftwareSourceCode",
      "@id": site + "#source",
      name: "Bugsnitch",
      codeRepository: repo,
      license: repo + "/blob/main/LICENSE",
      programmingLanguage: ["Go", "Rust", "TypeScript"],
    },
  };
  const properties = {
    "og:site_name": "Bugsnitch",
    "og:type": home ? "website" : "article",
    "og:url": url,
    "og:title": title,
    "og:description": description,
    "og:image": image,
    "og:image:type": "image/png",
    "og:image:width": "1200",
    "og:image:height": "630",
    "og:image:alt": alt,
  };
  const names = {
    description,
    robots: "max-image-preview:large",
    "twitter:card": "summary_large_image",
    "twitter:title": title,
    "twitter:description": description,
    "twitter:image": image,
    "twitter:image:alt": alt,
  };
  const tags: HtmlTagDescriptor[] = [
    { tag: "title", children: title },
    { tag: "link", attrs: { rel: "canonical", href: url } },
    {
      tag: "link",
      attrs: { rel: "describedby", href: "/llms.txt", type: "text/plain" },
    },
    ...Object.entries(names).map(([name, content]) => ({
      tag: "meta",
      attrs: { name, content },
    })),
    ...Object.entries(properties).map(([property, content]) => ({
      tag: "meta",
      attrs: { property, content },
    })),
    {
      tag: "script",
      attrs: { type: "application/ld+json" },
      children: JSON.stringify(schema).replaceAll("<", "\\u003c"),
    },
  ];
  return tags.map((tag) => ({ ...tag, injectTo: "head" }));
}
