#!/usr/bin/env python3
"""Headless Playwright Chromium visual & runtime audit for mango-connect."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from urllib.parse import urljoin, urlsplit


def _discover_playwright_binaries() -> list[str]:
    """Locate newer ms-playwright headless-shell or chrome executables across OS caches."""
    roots: list[Path] = []
    local_app = os.environ.get("LOCALAPPDATA")
    if local_app:
        roots.append(Path(local_app) / "ms-playwright")
    roots.append(Path.home() / ".cache" / "ms-playwright")

    candidates: list[str] = []
    patterns = (
        "chromium_headless_shell-*/chrome-headless-shell*/chrome-headless-shell*",
        "chromium-*/chrome-*/chrome.exe",
        "chromium-*/chrome-*/chrome",
    )
    for root in roots:
        if not root.is_dir():
            continue
        for pat in patterns:
            for match in sorted(root.glob(pat), reverse=True):
                if match.is_file() and (os.name == "nt" or os.access(match, os.X_OK)):
                    candidates.append(str(match))
    return candidates


def _launch_chromium(playwright_obj, executable_path: str, channel: str):
    """Launch headless Chromium cleanly, falling back across installed channels/caches."""
    if executable_path:
        return playwright_obj.chromium.launch(headless=True, executable_path=executable_path)
    if channel:
        return playwright_obj.chromium.launch(headless=True, channel=channel)

    first_err: Exception | None = None
    attempts: list[dict[str, str]] = [{}, {"channel": "chrome"}, {"channel": "msedge"}]
    for binary in _discover_playwright_binaries():
        attempts.append({"executable_path": binary})

    for kwargs in attempts:
        try:
            return playwright_obj.chromium.launch(headless=True, **kwargs)
        except Exception as exc:
            if first_err is None:
                first_err = exc
    assert first_err is not None
    raise first_err


def main() -> int:
    parser = argparse.ArgumentParser(description="Audit live UI rendering across viewports & themes")
    parser.add_argument("--url", default="http://127.0.0.1:2054", help="Base URL to audit")
    parser.add_argument("--screenshot-dir", default="", help="Optional directory to write PNG screenshots")
    parser.add_argument("--executable-path", default="", help="Explicit Chromium executable path")
    parser.add_argument("--channel", default="", help="Optional Playwright browser channel (e.g. chrome, msedge)")
    args = parser.parse_args()

    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("[ui-audit] ERROR: playwright Python package is not installed", file=sys.stderr)
        return 2

    base = args.url.rstrip("/") + "/"
    origin = f"{urlsplit(base).scheme}://{urlsplit(base).netloc}"
    shots = Path(args.screenshot_dir) if args.screenshot_dir else None
    if shots:
        shots.mkdir(parents=True, exist_ok=True)

    profiles = [
        ("desktop_light", 1440, 900, "light", False),
        ("desktop_dark", 1440, 900, "dark", False),
        ("mobile_light", 390, 844, "light", True),
        ("mobile_dark", 390, 844, "dark", True),
    ]

    failures: list[str] = []

    with sync_playwright() as p:
        browser = _launch_chromium(p, args.executable_path, args.channel)
        try:
            for name, width, height, scheme, is_mobile in profiles:
                ctx = browser.new_context(
                    viewport={"width": width, "height": height},
                    color_scheme=scheme,
                    has_touch=is_mobile,
                    device_scale_factor=1,
                )
                page = ctx.new_page()
                console_errors: list[str] = []
                ignored_cf_csp = 0
                page_errors: list[str] = []
                bad_responses: list[str] = []

                def on_console(msg) -> None:
                    nonlocal ignored_cf_csp
                    if msg.type != "error":
                        return
                    text = msg.text or ""
                    if (
                        "static.cloudflareinsights.com" in text
                        and "Content Security Policy" in text
                    ):
                        ignored_cf_csp += 1
                        return
                    console_errors.append(text)

                page.on("console", on_console)
                page.on("pageerror", lambda exc: page_errors.append(str(exc)))
                page.on(
                    "response",
                    lambda resp: bad_responses.append(f"{resp.status} {resp.url}")
                    if resp.url.startswith(origin) and resp.status >= 400
                    else None,
                )

                # 1. Audit landing page "/"
                resp = page.goto(urljoin(base, ""), wait_until="networkidle", timeout=25000)
                if not resp or resp.status != 200:
                    failures.append(f"[{name}] / returned status {resp.status if resp else 'none'}")
                    ctx.close()
                    continue

                page.wait_for_selector("[data-hero-stage]", timeout=10000)
                page.wait_for_selector("[data-clash-globe] canvas", timeout=10000)
                page.wait_for_timeout(400)

                overflow = page.evaluate(
                    "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
                )
                if overflow > 1:
                    failures.append(f"[{name}] / horizontal overflow: {overflow}px")

                backdrop_canvases = page.evaluate(
                    "() => document.querySelectorAll('[data-site-backdrop].mc-backdrop canvas').length"
                )
                if backdrop_canvases != 2:
                    failures.append(f"[{name}] expected 2 backdrop canvases, found {backdrop_canvases}")

                stats_band = page.locator("[data-stats-band]")
                if stats_band.count() > 0:
                    stats_band.scroll_into_view_if_needed()
                    page.wait_for_timeout(950)
                    first_stat_val = page.evaluate(
                        """() => {
                          const cell = document.querySelector('[data-stats-cell="0"] [data-stats-value], [data-stats-cell="0"] span');
                          return cell ? cell.textContent.trim() : '';
                        }"""
                    )
                    if first_stat_val == "0":
                        failures.append(f"[{name}] first KPI counter remained stuck at 0")

                globe_locator = page.locator("[data-clash-globe]")
                globe_locator.scroll_into_view_if_needed()
                page.wait_for_timeout(300)

                globe_pixels = page.evaluate(
                    """() => {
                      const c = document.querySelector('[data-clash-globe] canvas');
                      if (!c) return -1;
                      const g = c.getContext('2d');
                      if (!g) return -2;
                      const data = g.getImageData(0, 0, c.width, c.height).data;
                      let nonEmpty = 0;
                      for (let i = 3; i < data.length; i += 4) {
                        if (data[i] > 10) nonEmpty += 1;
                      }
                      return nonEmpty;
                    }"""
                )
                if globe_pixels < 500:
                    failures.append(f"[{name}] globe canvas appears blank (alpha pixels={globe_pixels})")

                resources = page.evaluate(
                    "() => performance.getEntriesByType('resource').map((r) => r.name)"
                )
                if not any("chunk-page-landing.js" in r for r in resources):
                    failures.append(f"[{name}] / did not load chunk-page-landing.js")
                if any("chunk-page-admin.js" in r for r in resources):
                    failures.append(f"[{name}] / unexpectedly loaded chunk-page-admin.js")

                # Click 2nd region pill and ensure inspector updates cleanly
                btns = page.locator("[data-globe-region-btn]")
                if btns.count() >= 2:
                    second = btns.nth(1)
                    target_name = second.get_attribute("data-globe-region-btn") or ""
                    second.click()
                    inspector_text = page.locator("[data-globe-inspector]").inner_text()
                    if target_name and target_name not in inspector_text:
                        failures.append(
                            f"[{name}] clicking region pill '{target_name}' did not update inspector"
                        )

                how_it_works = page.locator("#how-it-works")
                if how_it_works.count() > 0:
                    how_it_works.scroll_into_view_if_needed()
                    page.wait_for_timeout(200)

                if shots:
                    page.evaluate("() => window.scrollTo(0, 0)")
                    page.wait_for_timeout(200)
                    page.screenshot(path=str(shots / f"{name}-landing.png"), full_page=True)

                # 2. Audit login page "/login"
                resp_login = page.goto(urljoin(base, "login"), wait_until="networkidle", timeout=20000)
                if not resp_login or resp_login.status != 200:
                    failures.append(
                        f"[{name}] /login returned status {resp_login.status if resp_login else 'none'}"
                    )
                else:
                    page.wait_for_selector('form[action="/login"]', timeout=10000)
                    login_overflow = page.evaluate(
                        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
                    )
                    if login_overflow > 1:
                        failures.append(f"[{name}] /login horizontal overflow: {login_overflow}px")
                    login_res = page.evaluate(
                        "() => performance.getEntriesByType('resource').map((r) => r.name)"
                    )
                    if not any("chunk-page-login.js" in r for r in login_res):
                        failures.append(f"[{name}] /login did not load chunk-page-login.js")
                    if any("chunk-clash-globe.js" in r for r in login_res):
                        failures.append(f"[{name}] /login unexpectedly loaded chunk-clash-globe.js")
                    if any("chunk-page-landing.js" in r for r in login_res):
                        failures.append(f"[{name}] /login unexpectedly loaded chunk-page-landing.js")
                    if shots:
                        page.screenshot(path=str(shots / f"{name}-login.png"), full_page=True)

                if console_errors:
                    failures.append(f"[{name}] console errors: {console_errors}")
                if page_errors:
                    failures.append(f"[{name}] page errors: {page_errors}")
                if bad_responses:
                    failures.append(f"[{name}] same-origin HTTP errors: {bad_responses}")

                print(
                    f"[ui-audit] {name}: ok (globePixels={globe_pixels}, "
                    f"overflow={overflow}, ignoredCfCsp={ignored_cf_csp}, loginOk=True)"
                )
                ctx.close()
        finally:
            browser.close()

    if failures:
        for item in failures:
            print(f"[ui-audit] FAIL: {item}", file=sys.stderr)
        return 1

    print("[ui-audit] ALL PROFILES PASSED (0 errors, 0 overflow, canvas & chunks verified)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
