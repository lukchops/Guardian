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

from fastapi import APIRouter, HTTPException, Query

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

    def _set_muted(self, muted: bool) -> None:
        self.muted = muted
        if self.mode == "live":
            override.mute_whatsapp() if muted else override.unmute_whatsapp()
        else:
            self.source.set_muted(muted)

    def _run(self) -> None:
        log.info("call start mode=%s from=%s", self.mode, self.from_number)
        self._set_state("ringing")
        try:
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
        self.emit({"type": "interrupt", "channel": "call",
                   "reason_for_user": verdict.get("reason_for_user") or "This call looks like a scam.",
                   "safe_action": verdict.get("safe_action")
                   or f"Hang up and call {CONTACT_NAME} on her real number.",
                   "contact_name": CONTACT_NAME, "contact_phone": CONTACT_PHONE})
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


# ---------------------------------------------------------------- routes
@router.post("/api/call/start")
async def call_start(mode: str = Query("fallback", pattern="^(live|fallback)$"),
                     from_number: str = Query(DEFAULT_FROM)):
    global _session
    if mode == "fallback" and not FALLBACK_WAV.exists():
        raise HTTPException(400, f"fallback recording missing: {FALLBACK_WAV}")
    loop = asyncio.get_running_loop()
    with _session_lock:
        _stop_current(replacing=True)  # one click switches live <-> fallback
        _session = CallSession(mode, from_number, loop)
        _session.start()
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
