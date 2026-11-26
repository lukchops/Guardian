"""Mute / unmute WhatsApp's audio on Windows (owner: B).

mute_whatsapp() -> bool      True if at least one WhatsApp audio session was found
unmute_whatsapp() -> bool
No-op + log if WhatsApp has no audio session (e.g. no call running).

Matches audio sessions whose process name, or any parent process name, contains "whatsapp",
because new WhatsApp Desktop plays call audio through msedgewebview2.exe child processes.
Extra names can be added in .env: OVERRIDE_PROCESS=whatsapp,someotherapp

CLI:  python override.py            # list audio sessions
      python override.py mute|unmute
"""
from __future__ import annotations

import logging
import os
import threading

import psutil

log = logging.getLogger("override")

NAMES = [n.strip().lower() for n in os.getenv("OVERRIDE_PROCESS", "whatsapp").split(",") if n.strip()]


def _lineage(pid: int) -> list[str]:
    names = []
    try:
        p = psutil.Process(pid)
        while p is not None and len(names) < 6:
            names.append(p.name().lower())
            p = p.parent()
    except (psutil.Error, OSError):
        pass
    return names


def _matches(pid: int) -> bool:
    return any(n in name for name in _lineage(pid) for n in NAMES)


def _with_com(fn):
    """pycaw is COM; background threads must initialise COM themselves."""
    import comtypes

    try:
        comtypes.CoInitialize()
    except OSError:
        pass  # already initialised on this thread
    try:
        return fn()
    finally:
        try:
            comtypes.CoUninitialize()
        except OSError:
            pass


def _set_mute(muted: bool) -> bool:
    def work():
        from pycaw.pycaw import AudioUtilities

        hits = []
        for s in AudioUtilities.GetAllSessions():
            if s.Process is None:
                continue
            if _matches(s.Process.pid):
                s.SimpleAudioVolume.SetMute(1 if muted else 0, None)
                hits.append(f"{s.Process.name()}({s.Process.pid})")
        return hits

    try:
        hits = _with_com(work)
    except Exception:
        log.exception("override failed")
        return False
    if hits:
        log.info("%s %s", "muted" if muted else "unmuted", ", ".join(hits))
    else:
        log.warning("no WhatsApp audio session found — nothing to %s", "mute" if muted else "unmute")
    return bool(hits)


def mute_whatsapp() -> bool:
    return _set_mute(True)


def unmute_whatsapp() -> bool:
    return _set_mute(False)


_speak_lock = threading.Lock()


def _speak_blocking(text: str) -> None:
    def work():
        import comtypes.client

        voice = comtypes.client.CreateObject("SAPI.SpVoice")
        for v in voice.GetVoices():  # pick an English voice even on a non-English Windows
            if v.GetAttribute("Language").lower().startswith("409") or "english" in v.GetDescription().lower():
                voice.Voice = v
                break
        voice.Volume = 100
        voice.Rate = -1  # a little slower: calm, clear
        voice.Speak(text, 0)

    with _speak_lock:  # never two warnings talking over each other
        try:
            _with_com(work)
        except Exception:
            log.exception("speak failed")


ALERT_WAV = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fallback", "alert.wav")


def _play_alert_blocking(path: str) -> None:
    import winsound

    with _speak_lock:
        try:
            winsound.PlaySound(path, winsound.SND_FILENAME)
        except Exception:
            log.exception("alert playback failed")


def speak_warning(text: str) -> None:
    """The 'audio override': play the recorded warning (fallback/alert.wav) if it exists,
    otherwise speak Claude's warning text with Windows TTS. Non-blocking."""
    if os.path.exists(ALERT_WAV):
        log.info("playing recorded alert %s", ALERT_WAV)
        threading.Thread(target=_play_alert_blocking, args=(ALERT_WAV,), name="alert", daemon=True).start()
    elif text:
        log.info("speaking: %s", text)
        threading.Thread(target=_speak_blocking, args=(text,), name="speak", daemon=True).start()


def list_sessions() -> list[dict]:
    def work():
        from pycaw.pycaw import AudioUtilities

        out = []
        for s in AudioUtilities.GetAllSessions():
            if s.Process is None:
                continue
            out.append({"pid": s.Process.pid, "lineage": " < ".join(_lineage(s.Process.pid)),
                        "muted": bool(s.SimpleAudioVolume.GetMute()),
                        "whatsapp": _matches(s.Process.pid)})
        return out

    return _with_com(work)


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(name)s %(message)s")
    cmd = sys.argv[1] if len(sys.argv) > 1 else "list"
    if cmd == "mute":
        print(mute_whatsapp())
    elif cmd == "unmute":
        print(unmute_whatsapp())
    elif cmd == "speak":
        _speak_blocking(" ".join(sys.argv[2:]) or "This call looks like a scam. Please hang up.")
    else:
        for row in list_sessions():
            print(row)
