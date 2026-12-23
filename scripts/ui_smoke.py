"""Browser smoke test of the running UI (default http://127.0.0.1:3108) against a running API.

Drives the locally installed Google Chrome with Playwright:
1. landing page renders with fixture/synthetic labels;
2. guided demo (transcript mode) books only after the read-back, including a real barge-in;
3. booking + insights panels show the result; screenshots at desktop and narrow widths;
4. browser-voice mode: consent gate, fake microphone permission, push-to-talk control, End call releases the mic.

Usage: uv run --group e2e python scripts/ui_smoke.py [--ui URL] [--shots docs/screenshots]
Speech *recognition* is not exercised (headless Chrome has no speech service); that needs a human tester.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from playwright.sync_api import Page, expect, sync_playwright


def run(ui: str, shots: Path, *, fresh_db: bool = True) -> None:
    shots.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(
            channel="chrome",
            args=["--use-fake-ui-for-media-stream", "--use-fake-device-for-media-stream"],
        )
        context = browser.new_context(viewport={"width": 1366, "height": 900}, permissions=["microphone"])
        # Test-only instrumentation: remember every microphone track so we can prove they are released.
        context.add_init_script(
            """
            window.__vdTracks = [];
            const original = navigator.mediaDevices.getUserMedia.bind(navigator.mediaDevices);
            navigator.mediaDevices.getUserMedia = async (c) => {
              const stream = await original(c);
              window.__vdTracks.push(...stream.getTracks());
              return stream;
            };
            """
        )
        page = context.new_page()
        console_errors: list[str] = []
        page.on("console", lambda m: console_errors.append(m.text) if m.type == "error" else None)

        page.goto(ui)
        expect(page.get_by_text("Fixture mode · simulated dialogue")).to_be_visible()
        expect(page.get_by_text("Synthetic data · fictional business")).to_be_visible()
        expect(page.get_by_role("button", name="Play the guided demo")).to_be_enabled(timeout=10_000)
        page.screenshot(path=str(shots / "01-start.png"))

        page.get_by_role("button", name="Play the guided demo").click()
        # The correction is sent while the agent is mid-sentence -> the first agent turn is marked interrupted.
        expect(page.locator(".tag--warn", has_text="interrupted").first).to_be_visible(timeout=30_000)
        expect(page.get_by_text("Read-back heard in full")).to_be_visible(timeout=30_000)
        page.screenshot(path=str(shots / "02-readback.png"))
        expect(page.get_by_text("Simulated booking")).to_be_visible(timeout=30_000)
        expect(page.locator(".booked")).to_contain_text("Thu, Jan 7")
        if fresh_db:  # on a reused database earlier runs took 10:00 AM and the demo accepts an offered slot instead
            expect(page.locator(".booked")).to_contain_text("10:00 AM")
        _wait_playback_done(page)
        page.screenshot(path=str(shots / "03-booked.png"), full_page=True)

        page.get_by_role("tab", name="Tool calls").click()
        expect(page.locator(".tool-list li").first).to_be_visible()
        page.get_by_role("tab", name="Events").click()
        expect(page.locator(".event-list")).to_contain_text("booking.committed")
        expect(page.locator(".event-list")).to_contain_text("agent.interrupted")
        page.screenshot(path=str(shots / "04-events.png"), full_page=True)

        page.set_viewport_size({"width": 390, "height": 844})
        page.screenshot(path=str(shots / "05-narrow.png"), full_page=True)
        page.set_viewport_size({"width": 1366, "height": 900})

        page.get_by_role("button", name="End call").click()
        expect(page.get_by_role("status").filter(has_text="Call ended")).to_be_visible()
        page.get_by_role("button", name="New call").click()

        # Browser voice: consent is mandatory before the call can start.
        page.get_by_text("Talk in the browser").click()
        start = page.get_by_role("button", name="Start call")
        expect(start).to_be_disabled()
        page.get_by_label("I agree to use my microphone for this demo call.").check()
        expect(start).to_be_enabled()
        start.click()
        ptt = page.get_by_role("button", name="Hold to talk (Space)")
        expect(ptt).to_be_visible(timeout=10_000)
        page.screenshot(path=str(shots / "06-voice-mode.png"))
        ptt.hover()
        page.mouse.down()  # hold to talk: microphone opens only now
        page.wait_for_function("() => window.__vdTracks.some(t => t.readyState === 'live')", timeout=5_000)
        page.mouse.up()
        page.get_by_role("button", name="Mute mic").click()
        expect(page.get_by_role("button", name="Hold to talk (Space)")).to_be_disabled()
        page.get_by_role("button", name="End call").click()
        expect(page.get_by_role("status").filter(has_text="Call ended")).to_be_visible()
        tracks = page.evaluate(
            "() => ({total: window.__vdTracks.length,"
            " live: window.__vdTracks.filter(t => t.readyState === 'live').length})"
        )
        assert tracks["total"] >= 1 and tracks["live"] == 0, f"microphone not released: {tracks}"

        unexpected = [e for e in console_errors if "favicon" not in e]
        if unexpected:
            raise AssertionError(f"browser console errors: {unexpected}")
        browser.close()
    print(f"UI smoke passed; screenshots in {shots}")


def _wait_playback_done(page: Page) -> None:
    expect(page.locator(".speaking-bar")).to_have_count(0, timeout=20_000)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ui", default="http://127.0.0.1:3108")
    parser.add_argument("--shots", type=Path, default=Path("docs/screenshots"))
    parser.add_argument(
        "--reused-db", action="store_true", help="the API database already has demo bookings; skip the exact-slot check"
    )
    args = parser.parse_args()
    run(args.ui, args.shots, fresh_db=not args.reused_db)
    return 0


if __name__ == "__main__":
    sys.exit(main())
