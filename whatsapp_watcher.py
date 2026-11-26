"""Read real WhatsApp Desktop texts and calls from Windows notifications (owner: B).

WhatsApp Desktop posts a Windows toast for every incoming message/call while its window is
not focused on that chat. Windows stores those toasts in wpndatabase.db; we poll it read-only.

    new text toast  -> analyzer (Claude) -> browser events + native popup over WhatsApp
    new call toast  -> start live call listening with the REAL caller number

Started automatically by call_routes when the server runs. Disable with WA_WATCH=0 in .env.
Demo needs: WhatsApp notifications ON with message preview, Do Not Disturb OFF, and the
scam chat not open+focused when the text arrives.

CLI (prints what it sees, no analysis):  python whatsapp_watcher.py
"""
from __future__ import annotations

import html
import itertools
import logging
import os
import re
import sqlite3
import sys
import threading
import time

log = logging.getLogger("whatsapp")

DB = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Windows\Notifications\wpndatabase.db")
POLL_S = 0.5
_CALL_RE = re.compile(r"\b(incoming (voice |video )?call|voice call|video call|is calling|calling you)\b", re.I)
_ids = itertools.count(100000)  # msg_ids that can't clash with A's simulated messages
_started = False


# ---------------------------------------------------------------- notification DB
def _connect():
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=2)


_QUERY = ("select n.Id, n.Type, n.Payload from Notification n join NotificationHandler h "
          "on h.RecordId = n.HandlerId where lower(h.PrimaryId) like '%whatsapp%' {where} order by n.Id")


def _latest_id() -> int:
    with _connect() as con:
        row = con.execute("select max(n.Id) from Notification n join NotificationHandler h on "
                          "h.RecordId = n.HandlerId where lower(h.PrimaryId) like '%whatsapp%'").fetchone()
    return row[0] or 0


def _new_toasts(after_id: int) -> list[tuple[int, str, str]]:
    """[(id, sender_title, body)] for WhatsApp toasts newer than after_id."""
    out = []
    with _connect() as con:
        rows = con.execute(_QUERY.format(where="and n.Id > ?"), (after_id,)).fetchall()
    for nid, typ, payload in rows:
        if typ != "toast":
            out.append((nid, "", ""))  # badge etc.: just advance the cursor
            continue
        p = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
        texts = [html.unescape(t).strip() for t in re.findall(r"<text[^>]*>(.*?)</text>", p, re.S)]
        if len(texts) >= 2:
            # drop WhatsApp's summary line, e.g. "✉ 2 unread messages" (in Windows' language)
            lines = [ln for t in texts[1:] for ln in t.splitlines()
                     if ln.strip() and not ln.lstrip().startswith("✉")]
            out.append((nid, texts[0], "\n".join(lines)))
        elif texts:
            out.append((nid, texts[0], ""))
        else:
            out.append((nid, "", ""))
    return out


# ---------------------------------------------------------------- helpers
def _server():
    main = sys.modules.get("__main__")
    if getattr(main, "broadcast_threadsafe", None):
        return main
    return sys.modules.get("server")


def _emit(event: dict) -> None:
    srv = _server()
    fn = getattr(srv, "broadcast_threadsafe", None) if srv else None
    if fn:
        fn(event)
    else:
        log.info("[event] %s", event)


def _resolve_sender(title: str) -> str:
    """WhatsApp shows a saved contact's name, else the number. Map family names to numbers."""
    title = title.lstrip("~").strip()
    # unsaved numbers can look like "+386 40 123 456 ~Tina" -> keep just the number
    m = re.search(r"\+?\d[\d\s\-()]{6,}\d", title)
    if m:
        return re.sub(r"[\s\-()]", "", m.group(0))
    try:
        import analyzer

        for c in analyzer.load_family().get("contacts", []):
            if c.get("name", "").lower() == title.lower():
                return c.get("phone") or title
    except Exception:
        pass
    return title


def _contact_name(verdict: dict, default: str) -> str:
    try:
        import analyzer

        c = analyzer.lookup_contact(verdict.get("claimed_identity"))
        if c and c.get("name"):
            return c["name"]
    except Exception:
        pass
    return default


# ---------------------------------------------------------------- handlers
def handle_message(sender_title: str, text: str) -> dict:
    import call_routes
    import popup

    from_number = _resolve_sender(sender_title)
    msg_id = next(_ids)
    log.info("text from %s: %r", from_number, text)
    _emit({"type": "message_received", "from_number": from_number, "content": text,
           "ts": time.time(), "msg_id": msg_id, "source": "whatsapp"})
    verdict = call_routes._analyze("message", from_number, text)
    call_routes._memory_add("message", from_number, text, verdict)
    _emit({"type": "verdict", "channel": "message", "from_number": from_number,
           "verdict": verdict, "msg_id": msg_id})
    risk = verdict.get("risk")
    log.info("text verdict %s in %sms %s", risk, verdict.get("latency_ms"), verdict.get("red_flags"))
    contact = _contact_name(verdict, call_routes.CONTACT_NAME)
    if risk in ("suspicious", "scam"):
        popup.show(verdict, contact)  # native window over WhatsApp, no speech
    if risk == "scam":
        _emit({"type": "interrupt", "channel": "message", "msg_id": msg_id,
               "reason_for_user": verdict.get("reason_for_user"),
               "safe_action": verdict.get("safe_action"),
               "contact_name": contact, "contact_phone": None,
               "browser_speak": False})
        if verdict.get("guardian_alert"):
            _emit({"type": "guardian_alert", "text": verdict["guardian_alert"], "ts": time.time()})
    return verdict


def handle_call(caller_title: str) -> None:
    import call_routes

    from_number = _resolve_sender(caller_title)
    log.info("incoming WhatsApp call from %s", from_number)
    srv = _server()
    call_routes.start_call("live", from_number, getattr(srv, "_loop", None), only_if_idle=True)


# ---------------------------------------------------------------- loop
def _loop() -> None:
    # wait until the server's event loop exists (so events reach the browser)
    for _ in range(600):
        srv = _server()
        if srv is not None and getattr(srv, "_loop", None) is not None:
            break
        time.sleep(0.5)
    try:
        last = _latest_id()
    except Exception:
        log.exception("cannot open notification DB — WhatsApp texts will not be read")
        return
    log.info("watching WhatsApp notifications (from id %d)", last)
    while True:
        try:
            for nid, title, body in _new_toasts(last):
                last = max(last, nid)
                if not title:
                    continue
                if _CALL_RE.search(body) or _CALL_RE.search(title):
                    threading.Thread(target=handle_call, args=(title,), daemon=True).start()
                elif body:
                    threading.Thread(target=handle_message, args=(title, body), daemon=True).start()
        except Exception:
            log.exception("watcher poll failed")
            time.sleep(2)
        time.sleep(POLL_S)


def start() -> None:
    global _started
    if _started or os.getenv("WA_WATCH", "1") == "0":
        return
    _started = True
    threading.Thread(target=_loop, name="whatsapp-watch", daemon=True).start()
    import reply_guard  # reminder + Peter alert if she replies to a flagged number

    reply_guard.start()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    last = _latest_id()
    print(f"watching WhatsApp notifications (from id {last}) — send a text or call. Ctrl+C to stop")
    while True:
        for nid, title, body in _new_toasts(last):
            last = max(last, nid)
            if title:
                kind = "CALL" if (_CALL_RE.search(body) or _CALL_RE.search(title)) else "TEXT"
                print(f"{time.strftime('%H:%M:%S')}  {kind}  from={_resolve_sender(title)!r}  {body!r}")
        time.sleep(POLL_S)
