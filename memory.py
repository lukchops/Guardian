"""Event memory shared by messages (A) and calls (B). In-process, thread-safe."""
import re
import threading
import time

_lock = threading.Lock()
_events: list[dict] = []


def normalize_number(number) -> str:
    """'+31 6 1111-1111' -> '+31611111111'. Sender IDs like 'PostNL' -> 'postnl'."""
    if number is None:
        return ""
    s = str(number).strip()
    digits = re.sub(r"[\s\-().]", "", s)
    if re.fullmatch(r"\+?\d+", digits):
        return digits
    return s.lower()


def add_event(channel, from_number, content, verdict) -> None:
    with _lock:
        _events.append({
            "ts": time.time(),
            "time": time.strftime("%H:%M"),
            "channel": channel,
            "from_number": from_number,
            "content": content,
            "verdict": verdict,
        })


def get_history(from_number=None, limit=10) -> list[dict]:
    """Newest last. If from_number is given, only events from that number."""
    with _lock:
        events = list(_events)
    if from_number is not None:
        key = normalize_number(from_number)
        events = [e for e in events if normalize_number(e["from_number"]) == key]
    return events[-limit:]


def reset() -> None:
    with _lock:
        _events.clear()
