"""Reply guard: Grandma starts replying to a number Guardian flagged as a scam (owner: B).

Reads WhatsApp Desktop's message box through Windows UI Automation. Its accessible name is
"Type a message in chat <number>" (in Windows' language), so one element tells us which chat
is open and what she's typing.

  typing in a flagged chat  -> reminder popup over WhatsApp (once per draft)
  draft suddenly empties     -> message was sent -> guardian_alert to Peter

"Flagged" = any event in memory with risk "scam" from that number (texts and calls).
Started by whatsapp_watcher.start(). Disable with REPLY_GUARD=0 in .env.

CLI (prints what it sees, no popup/alerts):  python reply_guard.py
"""
from __future__ import annotations

import logging
import os
import re
import threading
import time
from datetime import datetime

log = logging.getLogger("reply_guard")

POLL_S = 0.4
REFIND_S = 8.0  # re-locate the message box this often (chat switches can replace it)
_NUM_RE = re.compile(r"\+?\d[\d\s\-()]{6,}\d")


def _norm(number: str) -> str:
    try:
        import memory

        return memory.normalize_number(number)
    except Exception:
        return re.sub(r"[\s\-().]", "", number or "").lower()


def flagged_numbers() -> set[str]:
    try:
        import memory

        return {_norm(e["from_number"]) for e in memory.get_history(limit=200)
                if (e.get("verdict") or {}).get("risk") == "scam"}
    except Exception:
        return set()


def _find_compose(win):
    """WhatsApp's message box: an Edit control without AutomationId in the lower half."""
    import uiautomation as auto

    wr = win.BoundingRectangle
    mid = wr.top + wr.height() // 2

    def match(c, _depth):
        if c.ControlType != auto.ControlType.EditControl or c.AutomationId:
            return False
        r = c.BoundingRectangle
        return r.top > mid and r.width() > 100

    box = win.Control(searchDepth=40, Compare=match)
    return box if box.Exists(0, 0) else None


def _whatsapp_window():
    import uiautomation as auto

    for w in auto.GetRootControl().GetChildren():
        if (w.Name or "").lower() == "whatsapp":
            return w
    return None


def _chat_of(box_name: str) -> str:
    """'Type a message in chat +386 40 123 456' -> '+38640123456' (or the trailing name)."""
    m = None
    for m in _NUM_RE.finditer(box_name or ""):
        pass
    if m:
        return _norm(m.group(0))
    return (box_name or "").strip().lower()


def _remind(number: str) -> None:
    import popup

    contact = os.getenv("CALL_CONTACT_NAME", "Marieke")
    popup.show({"risk": "scam",
                "reason_for_user": "Wait — this is the number I warned you about.",
                "safe_action": f"Please don't send money, codes or bank details. "
                               f"Call {contact} on her saved number first."},
               contact, kicker="Before you reply…", dismiss="OK, I won't send it")
    log.info("reminder shown for %s", number)


def _alert_peter(number: str, text: str) -> None:
    import whatsapp_watcher

    short = text if len(text) <= 80 else text[:77] + "…"
    msg = f"{datetime.now():%H:%M} — Mum replied to the number Guardian flagged as a scam ({number}): “{short}”"
    whatsapp_watcher._emit({"type": "guardian_alert", "text": msg, "ts": time.time()})
    log.info("peter alerted: %s", msg)


def _loop(dry_run: bool = False) -> None:
    import uiautomation as auto

    with auto.UIAutomationInitializerInThread():
        box, found_at = None, 0.0
        last_chat, last_text, reminded_for = "", "", None
        while True:
            try:
                if box is None or time.monotonic() - found_at > REFIND_S:
                    win = _whatsapp_window()
                    box = _find_compose(win) if win else None
                    found_at = time.monotonic()
                    if box is None:
                        time.sleep(2)
                        continue
                name = box.Name
                try:
                    text = (box.GetPattern(auto.PatternId.ValuePattern).Value or "").strip()
                except Exception:
                    text = ""
                chat = _chat_of(name)
                if chat != last_chat:  # switched chats: new draft
                    last_chat, last_text, reminded_for = chat, text, None
                flagged = chat in flagged_numbers()
                if dry_run:
                    if text != last_text:
                        print(f"chat={chat} flagged={flagged} draft={text!r}")
                elif flagged:
                    if text and reminded_for != chat:
                        reminded_for = chat
                        threading.Thread(target=_remind, args=(chat,), daemon=True).start()
                    if len(last_text) >= 2 and not text:  # whole draft vanished at once = sent
                        threading.Thread(target=_alert_peter, args=(chat, last_text), daemon=True).start()
                        reminded_for = None  # remind again on the next draft
                last_text = text
            except Exception:
                log.debug("reply guard poll failed", exc_info=True)
                box = None
                time.sleep(1)
            time.sleep(POLL_S)


_started = False


def start() -> None:
    global _started
    if _started or os.getenv("REPLY_GUARD", "1") == "0":
        return
    _started = True
    threading.Thread(target=_loop, name="reply-guard", daemon=True).start()
    log.info("reply guard watching WhatsApp's message box")


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    print("type in a WhatsApp chat to see what the guard sees (Ctrl+C to stop)")
    _loop(dry_run=True)
