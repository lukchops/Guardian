"""Call pipeline + REST routes (owner: B).

server.py (A) does:
    from call_routes import router as call_router
    app.include_router(call_router)

Routes:
    POST /api/call/start?mode=live|fallback&from_number=+31698765432
    POST /api/call/stop      (also unmutes WhatsApp)  <- overlay "Hang up"
    POST /api/call/resume    (unmute, keep listening)  <- overlay "Continue anyway"
    GET  /api/call/status    (debug: state, transcript, timings)

Pipeline (background thread):
    source chunk -> stt.transcribe -> "transcript" -> analyzer.analyze("call", ...) -> "verdict"
    -> on "scam": mute + "interrupt" + "guardian_alert" + memory.add_event + call_state "interrupted"
"""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, Body, HTTPException, Query

import override
import stt
from audio_capture import LoopbackSource, WavFileSource

log = logging.getLogger("call")
if not logging.getLogger().handlers:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")

router = APIRouter()

BASE = Path(__file__).resolve().parent
FALLBACK_WAV = Path(os.getenv("FALLBACK_WAV", BASE / "fallback" / "call.wav"))
DEFAULT_FROM = os.getenv("CALL_FROM_NUMBER", "+31698765432")
# Preset safe contact shown in the overlay ("Call Marieke on her real number").
CONTACT_NAME = os.getenv("CALL_CONTACT_NAME", "Marieke")
CONTACT_PHONE = os.getenv("CALL_CONTACT_PHONE", "+31 6 11111111")
LANGUAGE = "en"

# Load the speech model in the background so the first call isn't slow.
threading.Thread(target=stt.warmup, daemon=True).start()


# ---------------------------------------------------------------- A's modules (with stubs)
# Rule-based stand-in for A's Claude analyzer: used until analyzer.py exists, and as a
# backup if it crashes. Claude reasons about the whole situation; this only spots patterns.
# (label, regex, strong) — a "strong" flag is something that directly costs her money/access.
_RULES = [
    ("money request", r"\b(money|cash|euros?|eur|\d[\d.,]*\s*(euro|eur|dollars?|pounds?)|€\s*\d|"
     r"pay|payment|transfer|wire|send (me|it|over)|iban|bank account|tikkie|gift ?cards?|"
     r"vouchers?|bitcoin|crypto|loan|borrow|lend me|invoice|deposit|refund)\b", True),
    ("asks for codes / passwords", r"\b(codes?|pin|password|passcode|verification|log ?in|"
     r"sms|card number|cvv|security (number|question)|one[- ]time)\b", True),
    ("remote access / app / link", r"\b(anydesk|teamviewer|remote|screen ?shar\w*|install|"
     r"download (an|the|this) app|click (the|this|on)|links?)\b", True),
    ("personal data request", r"\b(bsn|social security|passport|date of birth|"
     r"bank details|account (number|details)|your address)\b", True),
    ("new / unknown number", r"\b((new|different|other|another) (number|phone|mobile)|"
     r"phone\W+(\w+\W+){0,3}(broken|stolen|lost|dead|kapot|died)|"
     r"(lost|broke|dropped) my phone|(stolen|broken) phone)\b", False),
    ("urgency / pressure", r"\b(urgent\w*|right now|immediately|today|tonight|asap|"
     r"quick(ly)?|hurry|emergency|in trouble|as soon as possible|before tomorrow)\b", False),
    ("asks for secrecy", r"\b(don'?t tell|do not tell|keep (it|this) (a )?secret|between us|"
     r"nobody (needs to|has to|should) know|our secret)\b", False),
    ("impersonates bank / authority", r"\b(bank|police|tax\w*|postnl|dhl|microsoft|"
     r"help ?desk|support team|government|court|lawyer|fraud department)\b", False),
    ("threat / fear", r"\b(arrest\w*|blocked|suspended|frozen|a fine|penalty|lawsuit|or else|"
     r"jail|prison|hospital|accident)\b", False),
]
_RULES_RE = [(label, re.compile(rx, re.I), strong)
             for label, rx, strong in _RULES]
_FAMILY_RE = re.compile(
    r"\b(it'?s me|grandma|granny|nana|oma|mum|mom|mam|mother|your (son|daughter|grandson|granddaughter))\b",
    re.I)


def _stub_analyze(channel: str, from_number: str, content: str) -> dict:
    hits = [(label, strong) for label, rx, strong in _RULES_RE if rx.search(content)]
    flags = [label for label, _ in hits]
    strong = any(s for _, s in hits)
    claims_family = bool(_FAMILY_RE.search(content))
    if claims_family and "new / unknown number" in flags:
        flags.insert(0, "claims to be family from an unknown number")
    if (strong and len(flags) >= 2) or len(flags) >= 3:
        risk = "scam"
    elif strong or len(flags) >= 2:
        risk = "suspicious"
    else:
        risk = "safe"
    who = "family" if claims_family else "someone"
    reasons = {
        "scam": f"This caller asks for {'money' if 'money request' in flags else 'something risky'}"
                f" and the signs match a known scam.",
        "suspicious": "Something about this call is unusual. Don't send money or codes yet.",
        "safe": "",
    }
    return {
        "risk": risk,
        "claimed_identity": "family member" if claims_family else None,
        "number_matches_claim": False if claims_family else None,
        "red_flags": flags if risk != "safe" else [],
        "reason_for_user": reasons[risk],
        "safe_action": (f"Hang up and call {CONTACT_NAME} on her real number."
                        if risk != "safe" else ""),
        "guardian_alert": (f"{datetime.now():%H:%M} — Call interrupted: {who} on an unknown number "
                           f"({', '.join(flags[:3])})." if risk == "scam" else None),
        "latency_ms": 0,
    }


def _analyze(channel: str, from_number: str, content: str) -> dict:
    try:
        from analyzer import analyze
    except ImportError:
        analyze = _stub_analyze
    try:
        return analyze(channel, from_number, content)
    except Exception:  # A's analyze() should never raise, but never let it kill the call
        log.exception("analyze raised")
        return {"risk": "suspicious", "claimed_identity": None, "number_matches_claim": None,
                "red_flags": [], "reason_for_user": "Could not check — be careful.",
                "safe_action": "", "guardian_alert": None, "latency_ms": 0}


def _memory_add(channel: str, from_number: str, content: str, verdict: dict) -> None:
    try:
        import memory
    except ImportError:
        log.info("[stub memory] add_event %s %s risk=%s", channel, from_number, verdict.get("risk"))
        return
    try:
        memory.add_event(channel, from_number, content, verdict)
    except Exception:
        log.exception("memory.add_event failed")


def _get_broadcast():
    # If server.py is run as `python server.py`, it lives in __main__; importing "server"
    # again would create a second app with no WebSocket clients.
    fn = getattr(sys.modules.get("__main__"), "broadcast", None)
    if fn is None:
        try:
            from server import broadcast as fn
        except ImportError:
            fn = None
    return fn


def pretty_number(num: str) -> str:
    """'+38640123456' -> '+386 40 123 456' (how the call screen shows it)."""
    d = re.sub(r"\D", "", num or "")
    if d.startswith("386") and len(d) == 11:
        return f"+386 {d[3:5]} {d[5:8]} {d[8:]}"
    if d.startswith("31") and len(d) == 11:
        return f"+31 {d[2]} {d[3:]}"
    return num


def _now() -> float:
    return time.time()  # epoch seconds, same as A's events (chat.js fmtTime expects this)


# ---------------------------------------------------------------- call session
class CallSession:
    def __init__(self, mode: str, from_number: str, loop: asyncio.AbstractEventLoop | None):
        self.mode = mode
        self.from_number = from_number
        self.loop = loop
        self.source = WavFileSource(str(FALLBACK_WAV)) if mode == "fallback" else LoopbackSource()
        self.state = "ringing"
        self.transcript = ""
        self.last_verdict: dict | None = None
        self.flagged = False
        self.muted = False
        self.stopped = threading.Event()
        self.replaced = False  # replaced by a new call: send no more events
        self.started = time.monotonic()
        self.active_at: float | None = None
        self.flagged_at: float | None = None
        self.stats: list[dict] = []
        self._lock = threading.Lock()
        self._dirty = False       # transcript changed since last analysis
        self._analysing = False   # one analysis at a time, never a queue
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analyze")
        self._thread = threading.Thread(target=self._run, name="call", daemon=True)

    # -- events
    def emit(self, event: dict) -> None:
        if self.replaced:
            return
        fn = _get_broadcast()
        if fn is not None and self.loop is not None and not self.loop.is_closed():
            asyncio.run_coroutine_threadsafe(fn(event), self.loop)
        else:
            log.info("[event] %s", event)

    def _set_state(self, state: str) -> None:
        self.state = state
        self.emit({"type": "call_state", "state": state, "from_number": self.from_number,
                   "mode": self.mode})

    # -- lifecycle
    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self.stopped.set()
        self.source.stop()

    def resume(self) -> None:
        """'Continue anyway': unmute and keep transcribing (analysis stays off once flagged)."""
        # No call_state "active" here: chat.js resets the brain panel on "active", which would
        # wipe the scam verdict. call.js updates its own status when resume succeeds.
        if self.muted:
            self._set_muted(False)
            self.state = "active"
            if self.mode == "fallback":
                import popup

                popup.call_status("")  # back to the timer

    def _set_muted(self, muted: bool) -> None:
        self.muted = muted
        if self.mode == "live":
            override.mute_whatsapp() if muted else override.unmute_whatsapp()
        else:
            self.source.set_muted(muted)

    def _wait_for_answer(self, timeout: float = 45.0) -> bool:
        """Recorded call: show the incoming-call window over WhatsApp and wait for Accept."""
        import popup

        answered = threading.Event()
        popup.incoming_call(pretty_number(self.from_number), answered.set, self.stop)
        deadline = time.monotonic() + timeout
        while not answered.is_set() and not self.stopped.is_set():
            if time.monotonic() > deadline:
                log.info("call not answered in %.0fs", timeout)
                popup.call_end(0)
                return False
            time.sleep(0.1)
        if self.stopped.is_set():
            return False
        popup.call_connected(lambda: threading.Thread(target=self.stop, daemon=True).start())
        return True

    def _run(self) -> None:
        log.info("call start mode=%s from=%s", self.mode, self.from_number)
        self._set_state("ringing")
        try:
            if self.mode == "fallback" and not self._wait_for_answer():
                return  # declined / not answered -> finally sends "ended"
            for i, wav in enumerate(self.source):
                if self.stopped.is_set():
                    break
                if self.muted:
                    # while muted, live loopback only hears our own spoken warning
                    continue
                t = time.perf_counter()
                text = stt.transcribe(wav, LANGUAGE)
                stt_ms = int((time.perf_counter() - t) * 1000)
                if not text:
                    continue
                if self.active_at is None:
                    self.active_at = time.monotonic()
                    self._set_state("active")
                with self._lock:
                    self.transcript = f"{self.transcript} {text}".strip()
                    snapshot = self.transcript
                self.emit({"type": "transcript", "text": snapshot, "chunk": text, "ts": _now(),
                           "from_number": self.from_number})
                self.stats.append({"chunk": i, "stt_ms": stt_ms, "text": text})
                log.info("chunk %02d stt_ms=%d %r", i, stt_ms, text)
                self._request_analysis(i)
        except Exception:
            log.exception("call pipeline crashed")
        finally:
            self._executor.shutdown(wait=True)  # let the last verdict land
            if self.muted and self.mode == "live":
                override.unmute_whatsapp()
            if not self.flagged and self.last_verdict is not None:
                _memory_add("call", self.from_number, self.transcript, self.last_verdict)
            if self.mode == "fallback" and not self.replaced:
                import popup

                popup.call_end(2500 if self.flagged else 1200)
            self._set_state("ended")
            log.info("call end: %s", self.summary())

    # -- analysis
    def _request_analysis(self, chunk_idx: int) -> None:
        with self._lock:
            if self.flagged:
                return
            self._dirty = True
            if self._analysing:
                return  # the running worker will pick up the latest transcript
            self._analysing = True
        self._executor.submit(self._analysis_worker, chunk_idx)

    def _analysis_worker(self, chunk_idx: int) -> None:
        while True:
            with self._lock:
                if self.flagged or self.stopped.is_set() or not self._dirty:
                    self._analysing = False
                    return
                self._dirty = False
                content = self.transcript
            t = time.perf_counter()
            verdict = _analyze("call", self.from_number, content)
            analyze_ms = int((time.perf_counter() - t) * 1000)
            if self.stopped.is_set():
                with self._lock:
                    self._analysing = False
                return
            self.last_verdict = verdict
            risk = verdict.get("risk")
            log.info("analyze_ms=%d risk=%s flags=%s", analyze_ms, risk, verdict.get("red_flags"))
            if self.stats:
                self.stats[-1].update(analyze_ms=analyze_ms, risk=risk)
            self.emit({"type": "verdict", "channel": "call", "from_number": self.from_number,
                       "verdict": verdict})
            if risk == "scam":
                with self._lock:
                    self.flagged = True
                    self._analysing = False
                self._interrupt(verdict)
                return

    def _interrupt(self, verdict: dict) -> None:
        self.flagged_at = time.monotonic()
        self._set_muted(True)
        reason = verdict.get("reason_for_user") or "This call looks like a scam."
        action = verdict.get("safe_action") or f"Hang up and call {CONTACT_NAME} on her real number."
        # Audio override: WhatsApp is muted, Windows speaks the warning over the call.
        override.speak_warning(f"Warning from Guardian. {reason} {action}")
        if self.mode == "fallback":
            import popup

            popup.call_status("⚠ Paused by Guardian — likely scam", alarm=True)
        self.emit({"type": "interrupt", "channel": "call",
                   "reason_for_user": reason, "safe_action": action,
                   "contact_name": CONTACT_NAME, "contact_phone": CONTACT_PHONE,
                   "browser_speak": False})  # Python already speaks; the browser stays quiet
        alert = verdict.get("guardian_alert") or (
            f"{datetime.now():%H:%M} — Call interrupted: someone posing as "
            f"{verdict.get('claimed_identity') or 'family'} asked for money.")
        self.emit({"type": "guardian_alert", "text": alert, "ts": _now()})
        _memory_add("call", self.from_number, self.transcript, verdict)
        self._set_state("interrupted")
        log.info("INTERRUPT after %.1fs of speech", self.flagged_at - (self.active_at or self.started))

    def summary(self) -> dict:
        return {
            "mode": self.mode,
            "from_number": self.from_number,
            "state": self.state,
            "muted": self.muted,
            "flagged": self.flagged,
            "seconds_to_flag": round(self.flagged_at - (self.active_at or self.started), 1)
            if self.flagged_at else None,
            "transcript": self.transcript,
            "last_verdict": self.last_verdict,
            "chunks": self.stats,
        }


_session: CallSession | None = None
_session_lock = threading.Lock()


def _stop_current(replacing: bool = False) -> None:
    global _session
    if _session is not None:
        if replacing:
            _session.replaced = True
            if _session.muted and _session.mode == "live":
                override.unmute_whatsapp()
        _session.stop()
        _session = None


def start_call(mode: str, from_number: str, loop, only_if_idle: bool = False) -> bool:
    """Start (or switch to) a call session. Used by the route and by whatsapp_watcher.

    only_if_idle: a real incoming WhatsApp call. If the operator already pressed
    "Start live call" and nobody has spoken yet, just fill in the real caller number.
    """
    global _session
    with _session_lock:
        if only_if_idle and _session is not None and _session.state != "ended":
            if _session.mode == "live" and _session.active_at is None:
                _session.from_number = from_number
                _session._set_state("ringing")
                log.info("live call: caller number set to %s", from_number)
            return False
        _stop_current(replacing=True)  # one click switches live <-> fallback
        _session = CallSession(mode, from_number, loop)
        _session.start()
        return True


# ---------------------------------------------------------------- routes
@router.post("/api/call/start")
async def call_start(mode: str = Query("fallback", pattern="^(live|fallback)$"),
                     from_number: str = Query(DEFAULT_FROM)):
    if mode == "fallback" and not FALLBACK_WAV.exists():
        raise HTTPException(400, f"fallback recording missing: {FALLBACK_WAV}")
    start_call(mode, from_number, asyncio.get_running_loop())
    return {"ok": True, "mode": mode, "from_number": from_number}


@router.post("/api/call/stop")
async def call_stop():
    with _session_lock:
        was = _session is not None
        _stop_current()
    if not was:
        override.unmute_whatsapp()  # safety: never leave WhatsApp muted
    return {"ok": True, "was_running": was}


@router.post("/api/call/resume")
async def call_resume():
    if _session is None:
        return {"ok": False, "reason": "no call running"}
    _session.resume()
    return {"ok": True}


@router.get("/api/call/status")
async def call_status():
    return _session.summary() if _session else {"state": "idle"}


@router.get("/api/call/config")
async def call_config():
    """Defaults for the operator bar: the scam phone's number links text, call and memory."""
    import wa_sender

    return {"from_number": DEFAULT_FROM, "wa_sender_linked": wa_sender.linked(),
            "fallback_ready": FALLBACK_WAV.exists()}


@router.post("/api/debug/popup")
async def debug_popup():
    """Rehearsal helper: show a test popup over WhatsApp without sending anything."""
    import popup

    popup.show({"risk": "scam", "reason_for_user": "Test: this is where the warning appears.",
                "safe_action": "If you can read this over WhatsApp, the popup is placed right."},
               CONTACT_NAME, kicker="Guardian test popup", dismiss="Close test")
    return {"ok": True}


@router.post("/api/wa/send-scam")
async def wa_send_scam():
    """Send the demo scam text as a real WhatsApp message (scam account -> Grandma)."""
    return await wa_send({"preset": "scam"})


@router.post("/api/wa/send")
async def wa_send(body: dict = Body(default={})):
    """Send one of A's demo presets (scam / genuine1 / genuine2) as a real WhatsApp message."""
    import wa_sender

    preset = (body or {}).get("preset", "scam")
    srv = sys.modules.get("server") or sys.modules.get("__main__")
    presets = getattr(srv, "PRESETS", {}).get("en", {})
    if preset not in presets:
        raise HTTPException(400, f"unknown preset {preset!r}; use one of {list(presets)}")
    text = presets[preset][1]
    if preset == "scam":
        text = os.getenv("WA_SCAM_TEXT", text)
    to = os.getenv("WA_GRANDMA_NUMBER", "")
    try:
        return await asyncio.to_thread(wa_sender.send, to, text)
    except Exception as e:
        raise HTTPException(500, str(e)) from e


# Real WhatsApp texts + incoming calls (reads Windows notifications). WA_WATCH=0 disables.
import whatsapp_watcher  # noqa: E402

whatsapp_watcher.start()

if os.getenv("WA_WATCH", "1") != "0":  # pre-load the scam account's WhatsApp Web (headless)
    import wa_sender  # noqa: E402

    threading.Thread(target=wa_sender.warm_up, daemon=True).start()
