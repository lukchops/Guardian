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
    else:
        for row in list_sessions():
            print(row)
