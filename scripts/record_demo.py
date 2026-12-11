"""Drive the UI end to end and record a demo video + screenshots (optional helper).

Requires Playwright (`pip install playwright`) and either Google Chrome or `playwright install chromium`.
Start the server first (`uvicorn app.main:app --port 8000`), then:

    python scripts/record_demo.py --out docs/demo
"""

from __future__ import annotations

import argparse
import shutil
from pathlib import Path

from playwright.sync_api import sync_playwright


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8000")
    ap.add_argument("--out", default="docs/demo")
    ap.add_argument("--channel", default="chrome", help="'chrome' for installed Chrome, '' for bundled chromium")
    args = ap.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    size = {"width": 1440, "height": 900}

    with sync_playwright() as p:
        browser = p.chromium.launch(channel=args.channel or None)
        ctx = browser.new_context(viewport=size, record_video_dir=str(out / "_video"), record_video_size=size)
        page = ctx.new_page()
        page.request.post(f"{args.url}/api/reset")
        page.goto(args.url)
        page.wait_for_selector("#records-table tbody tr")
        page.wait_for_timeout(1500)

        def ask_and_wait(trigger, n):
            trigger()
            page.wait_for_function(f"document.querySelectorAll('.msg.bot:not(.pending)').length >= {n}")
            page.wait_for_timeout(900)

        # 1) grounded answer with sources
        ask_and_wait(lambda: page.click("text=Overdue follow-ups"), 1)
        page.screenshot(path=str(out / "1_overdue_answer.png"))
        page.locator(".msg.bot").last.locator(".sources").scroll_into_view_if_needed()
        page.wait_for_timeout(1500)
        page.locator(".msg.bot").last.locator(".pbsec summary").first.click()
        page.wait_for_timeout(1200)
        page.screenshot(path=str(out / "2_overdue_sources.png"))

        # 2) next step for a selected customer
        page.select_option("#customer-select", label="Sunvale Produce (C-211)")
        page.wait_for_timeout(600)
        ask_and_wait(lambda: page.click("#next-step-btn"), 2)
        page.wait_for_timeout(1500)
        page.screenshot(path=str(out / "3_next_step.png"))

        # 3) date change proposal -> approval -> resulting record
        page.fill("#question", "")
        page.type("#question", "Move the follow-up for D-1002 to 2026-12-15", delay=35)
        ask_and_wait(lambda: page.click("#ask-btn"), 3)
        card = page.locator(".proposal").last
        card.scroll_into_view_if_needed()
        page.wait_for_timeout(1800)
        page.screenshot(path=str(out / "4_proposal_pending.png"))
        card.locator("button.approve").click()
        page.wait_for_selector(".proposal .p-status.approved")
        page.wait_for_timeout(800)
        page.locator("#records-table tr.changed").scroll_into_view_if_needed()
        page.wait_for_timeout(1800)
        page.screenshot(path=str(out / "5_approved_record_updated.png"))

        # 4) rejection leaves the record unchanged
        page.type("#question", "Reschedule the follow-up for D-1020 to 2026-12-20", delay=35)
        ask_and_wait(lambda: page.click("#ask-btn"), 4)
        card = page.locator(".proposal").last
        card.scroll_into_view_if_needed()
        page.wait_for_timeout(1200)
        card.locator("button.reject").click()
        page.wait_for_selector(".proposal .p-status.rejected")
        page.wait_for_timeout(1000)
        page.click(".tab[data-tab=audit]")
        page.wait_for_timeout(2200)
        page.screenshot(path=str(out / "6_rejected_and_audit.png"))

        video = page.video.path()
        ctx.close()
        browser.close()
        shutil.move(video, out / "demo_recording.webm")
        shutil.rmtree(out / "_video", ignore_errors=True)
    print(f"Saved screenshots and {out / 'demo_recording.webm'}")


if __name__ == "__main__":
    main()
