"""Real browser UI verification & screenshot capture using Playwright (Chromium)."""

from __future__ import annotations

import pathlib
import subprocess
import sys
import tempfile
import time
from urllib.request import urlopen

from playwright.sync_api import sync_playwright

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "reports" / "ui_screenshots"
OUT_DIR.mkdir(parents=True, exist_ok=True)
PORT = 18096
BASE = f"http://127.0.0.1:{PORT}"
VENV_PY = str(ROOT / ".venv" / "Scripts" / "python.exe")


def main() -> None:
    tmp_db = pathlib.Path(tempfile.mkdtemp()) / "ui_test.db"
    proc = subprocess.Popen(
        [VENV_PY, "-m", "src.main", "--mode", "replay", "--profile", "eco", "--host", "127.0.0.1", "--port", str(PORT), "--db", str(tmp_db)],
        cwd=str(ROOT),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(40):
            try:
                if urlopen(f"{BASE}/api/health", timeout=1.5).status == 200:
                    break
            except Exception:
                time.sleep(0.25)
        else:
            raise RuntimeError("Backend did not start for Playwright UI test")

        console_errors: list[str] = []
        with sync_playwright() as p:
            browser = p.chromium.launch(headless=True)
            ctx = browser.new_context(viewport={"width": 1440, "height": 900})
            page = ctx.new_page()
            page.on("pageerror", lambda e: console_errors.append(str(e)))
            page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

            page.goto(BASE, wait_until="networkidle")
            page.wait_for_timeout(1400)

            # 1. Live Dashboard
            assert page.locator("#val-RPM").inner_text() != "N/A"
            # VED has no ECT — verify explicit N/A (never fabricated 0!)
            assert page.locator("#val-ECT").inner_text() == "N/A"
            page.screenshot(path=str(OUT_DIR / "01_live_desktop.png"), full_page=True)

            # 2. Diagnostic Assistant (click quick abstention test)
            page.click('button[data-view="assistant"]')
            page.wait_for_timeout(300)
            page.click('button[data-q="Why is my glovebox rattling?"]')
            page.wait_for_timeout(1200)
            assert "Insufficient sensor data" in page.locator("#assistant-history").inner_text()
            page.screenshot(path=str(OUT_DIR / "02_assistant_desktop.png"), full_page=True)

            # 3. Historical Analytics (switch to MAF)
            page.click('button[data-view="analytics"]')
            page.select_option("#trend-pid", "MAF")
            page.wait_for_timeout(600)
            assert int(page.locator("#st-count").inner_text()) > 40
            page.screenshot(path=str(OUT_DIR / "03_analytics_desktop.png"), full_page=True)

            # 4. Settings & System Status + simulate overheat fault
            page.click('button[data-view="settings"]')
            page.wait_for_timeout(700)
            assert "2048" in page.locator("#sys-kv-grid").inner_text()
            page.click('button[data-fault="coolant"]')
            page.wait_for_timeout(700)
            page.screenshot(path=str(OUT_DIR / "04_settings_desktop.png"), full_page=True)

            # 5. Anomaly Log (should show injected overheat!)
            page.click('button[data-view="anomalies"]')
            page.wait_for_timeout(600)
            page.screenshot(path=str(OUT_DIR / "05_anomalies_desktop.png"), full_page=True)

            # 6. Mobile Responsive Viewport (390x844)
            page.set_viewport_size({"width": 390, "height": 844})
            page.click('button[data-view="live"]')
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT_DIR / "06_live_mobile.png"), full_page=True)

            browser.close()

        print("UI_TEST_OK screenshots=", len(list(OUT_DIR.glob("*.png"))), "console_errors=", console_errors)
        if console_errors:
            sys.exit(1)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:
            proc.kill()


if __name__ == "__main__":
    main()
