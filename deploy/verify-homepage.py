# SPDX-License-Identifier: MPL-2.0
"""Verify public discovery on either the static demo or the authenticated portal."""

import argparse
import json
import re
import sys
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from urllib.robotparser import RobotFileParser
from xml.etree import ElementTree


CANONICAL = "https://bugsnitch.com/"
GUIDES = {
    "/github-issue-automation/": "GitHub Issues with Local AI Coding Agents",
    "/deployment-verification/": "Verify a Bug Fix After Deployment",
    "/self-hosted-coding-agents/": "Self-Hosted AI Coding Agent Orchestration",
    "/checkout-demo/": "Test a Bug Fix Across Deployments",
}
# Model a visitor following a link from a search result or GitHub.
NAVIGATION = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate", "Sec-Fetch-Dest": "document"}


def fetch(origin, path, *, public_page=False):
    request = Request(origin + path, headers=NAVIGATION if public_page else {})
    with urlopen(request, timeout=10) as response:
        if response.geturl() != origin + path:
            raise ValueError(f"Unexpected redirect for {path}")
        if public_page and "noindex" in response.headers.get("X-Robots-Tag", "").lower():
            raise ValueError(f"{path} blocks indexing")
        return response.read()


def verify(origin, portal=False):
    if b"<svg" not in fetch(origin, "/brand/bugsnitch-logo.svg"):
        raise ValueError("Homepage logo is missing")
    robots = RobotFileParser()
    robots.parse(fetch(origin, "/robots.txt").decode().splitlines())
    if CANONICAL + "sitemap.xml" not in (robots.site_maps() or []):
        raise ValueError("robots.txt does not reference the sitemap")
    sitemap = ElementTree.fromstring(fetch(origin, "/sitemap.xml"))
    locations = [item.text for item in sitemap.findall(".//{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
    expected = [CANONICAL, *(CANONICAL.rstrip("/") + path for path in GUIDES)]
    if sorted(locations) != sorted(expected):
        raise ValueError("The sitemap must list the canonical homepage and guides")
    for agent in ("Googlebot", "bingbot", "OAI-SearchBot", "Claude-SearchBot", "PerplexityBot"):
        if not all(robots.can_fetch(agent, url) for url in expected):
            raise ValueError(f"robots.txt blocks {agent} from a public page")

    home = fetch(origin, "/", public_page=True).decode()
    for path, title in {"/": "Bugsnitch", **GUIDES}.items():
        if path != "/" and f'href="{path}"' not in home:
            raise ValueError(f"The homepage does not link to {path}")
        page = home if path == "/" else fetch(origin, path, public_page=True).decode()
        canonicals = re.findall(r'<link\s+rel="canonical"\s+href="([^"]+)"', page)
        if (
            title not in page
            or canonicals != [CANONICAL.rstrip("/") + path]
            or 'href="/llms.txt"' not in page
            or re.search(r'<meta\s+name="robots"[^>]*noindex', page, re.I)
        ):
            raise ValueError(f"{path} has incorrect discovery metadata")
    for path in ("/llms.txt", "/llms-full.txt"):
        reference = fetch(origin, path).decode()
        if not reference.startswith("# Bugsnitch") or not all(f"({url})" in reference for url in expected):
            raise ValueError(f"{path} must link to every public page")

    if b'<meta name="robots" content="noindex"' not in fetch(origin, "/app/"):
        raise ValueError("The workspace must opt out of search indexing")
    if portal:
        # Never read workspace state from an authenticated installation.
        try:
            with urlopen(origin + "/api/v1/state", timeout=10):
                raise ValueError("Anonymous workspace access must be denied")
        except HTTPError as error:
            if error.code != 401:
                raise
    elif not json.loads(fetch(origin, "/api/v1/state"))["capabilities"]["demo"]:
        raise ValueError("The public workspace must serve demo data")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("origin")
    parser.add_argument("--portal", action="store_true", help="Expect sign-in instead of a read-only demo")
    args = parser.parse_args()
    for attempt in range(6):
        try:
            verify(args.origin.rstrip("/"), args.portal)
        except (OSError, ValueError, KeyError, ElementTree.ParseError) as error:
            if attempt == 5:
                sys.exit(str(error))
            time.sleep(5)
        else:
            print(f"Verified homepage, public guides, discovery files, and workspace on {args.origin}")
            break
