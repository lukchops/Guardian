"""Send the demo scam text as a REAL WhatsApp message from the scam account (owner: B).

The scam phone's WhatsApp is linked once as WhatsApp Web in a separate Edge profile
(.wa_sender_profile/, git-ignored). After that, sending runs headless, nothing pops up.

One-time setup (scan the QR code with the SCAM phone: WhatsApp > Linked devices):
    .venv\\Scripts\\python.exe wa_sender.py setup
Test:
    .venv\\Scripts\\python.exe wa_sender.py send "+386 40 123 456" "hello"

.env:
    WA_GRANDMA_NUMBER=+386...   # the account logged in on WhatsApp Desktop (receiver)
    WA_SCAM_TEXT=...            # optional, default below
"""
from __future__ import annotations

import concurrent.futures
import logging
import os
import queue
import re
import threading
import time
from pathlib import Path
from urllib.parse import quote

from dotenv import load_dotenv

load_dotenv()
log = logging.getLogger("wa_sender")

PROFILE = Path(__file__).resolve().parent / ".wa_sender_profile"
DEFAULT_TEXT = ("Hi mum, it's Marieke. My phone broke, this is my new number. I need to pay a bill "
                "today, can you transfer €950? Don't tell Peter yet.")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/140.0.0.0 Safari/537.36 Edg/140.0.0.0")
COMPOSE = '#main footer [contenteditable="true"], #main footer [role="textbox"]'
LOGGED_IN = "#pane-side"


def _digits(number: str) -> str:
    return re.sub(r"\D", "", number or "")


class _Worker:
    """Playwright's sync API must stay on one thread: all browser work runs here."""

    def __init__(self):
        self._q: queue.Queue = queue.Queue()
        self._thread = threading.Thread(target=self._run, name="wa-sender", daemon=True)
        self._thread.start()

    def submit(self, fn, *args) -> concurrent.futures.Future:
        fut: concurrent.futures.Future = concurrent.futures.Future()
        self._q.put((fn, args, fut))
        return fut

    def _run(self):
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            self.pw = pw
            self.ctx = None
            while True:
                fn, args, fut = self._q.get()
                try:
                    fut.set_result(fn(self, *args))
                except Exception as e:  # report to caller, keep the worker alive
                    log.exception("wa_sender job failed")
                    fut.set_exception(e)

    def context(self, headless: bool):
        if self.ctx is not None and getattr(self, "_headless", None) != headless:
            self.ctx.close()
            self.ctx = None
        if self.ctx is None:
            PROFILE.mkdir(exist_ok=True)
            self.ctx = self.pw.chromium.launch_persistent_context(
                str(PROFILE), channel="msedge", headless=headless, user_agent=UA,
                viewport={"width": 1200, "height": 850})
            self._headless = headless
        return self.ctx

    def page(self, headless: bool):
        ctx = self.context(headless)
        return ctx.pages[0] if ctx.pages else ctx.new_page()


_worker: _Worker | None = None
_worker_lock = threading.Lock()


def _get_worker() -> _Worker:
    global _worker
    with _worker_lock:
        if _worker is None:
            _worker = _Worker()
        return _worker


# ---------------------------------------------------------------- jobs (run on worker thread)
def _job_setup(w: _Worker) -> bool:
    page = w.page(headless=False)
    page.goto("https://web.whatsapp.com/")
    print("Scan the QR code with the SCAM phone (WhatsApp > Settings > Linked devices)...")
    page.wait_for_selector(LOGGED_IN, timeout=180_000)
    time.sleep(5)  # let it finish syncing
    return True


def _job_warm(w: _Worker) -> bool:
    page = w.page(headless=True)
    page.goto("https://web.whatsapp.com/")
    page.wait_for_selector(LOGGED_IN, timeout=60_000)
    return True


def _job_send(w: _Worker, number: str, text: str) -> dict:
    t = time.perf_counter()
    page = w.page(headless=True)
    page.goto(f"https://web.whatsapp.com/send?phone={_digits(number)}&text={quote(text)}")
    box = page.locator(COMPOSE)
    dialog = page.locator('[role="dialog"]')
    deadline = time.monotonic() + 45
    while True:
        if box.count():
            break
        if dialog.count():
            msg = dialog.first.inner_text().strip()
            if "whatsapp" in msg.lower() and ("isn't" in msg or "not on" in msg or "invalid" in msg.lower()):
                dialog.first.locator("button").first.click()
                raise RuntimeError(f"WhatsApp: {msg.splitlines()[0]} (check WA_GRANDMA_NUMBER in .env)")
        if page.locator("canvas[aria-label], [data-ref]").count():
            raise RuntimeError("scam account not linked — run: python wa_sender.py setup")
        if time.monotonic() > deadline:
            raise RuntimeError("WhatsApp Web did not open the chat within 45 s")
        time.sleep(0.5)
    time.sleep(1.0)  # prefilled text settles into the box
    box.last.press("Enter")
    time.sleep(2.5)  # give it time to leave the outbox
    ms = int((time.perf_counter() - t) * 1000)
    log.info("sent WhatsApp text to %s in %d ms", number, ms)
    return {"ok": True, "to": number, "ms": ms}


# ---------------------------------------------------------------- public API
def linked() -> bool:
    return PROFILE.exists() and any(PROFILE.iterdir())


def warm_up() -> None:
    """Load WhatsApp Web in the background so the first send is quick."""
    if linked():
        _get_worker().submit(_job_warm)


def send(number: str, text: str, timeout: float = 90) -> dict:
    return _get_worker().submit(_job_send, number, text).result(timeout=timeout)


def send_scam_text() -> dict:
    to = os.getenv("WA_GRANDMA_NUMBER", "")
    if not _digits(to):
        raise RuntimeError("set WA_GRANDMA_NUMBER in .env (the account on WhatsApp Desktop)")
    return send(to, os.getenv("WA_SCAM_TEXT", DEFAULT_TEXT))


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "setup"
    if cmd == "setup":
        _get_worker().submit(_job_setup).result(timeout=240)
        print("Linked. You can close this; sending will run invisibly from now on.")
    elif cmd == "send":
        print(send(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else DEFAULT_TEXT))
    elif cmd == "scam":
        print(send_scam_text())
