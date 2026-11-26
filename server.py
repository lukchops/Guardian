"""Guardian server. Run:  uvicorn server:app --reload   then open http://localhost:8000"""
import asyncio
import itertools
import time
from pathlib import Path

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

import analyzer
import memory

STATIC = Path(__file__).with_name("static")
app = FastAPI(title="Guardian")

# ---------- WebSocket hub (defined BEFORE importing call_routes so B can `from server import broadcast`) ----------

_clients: set[WebSocket] = set()
_loop: asyncio.AbstractEventLoop | None = None


async def broadcast(event: dict) -> None:
    """Send a JSON event to every /ws client. Dead sockets are dropped."""
    dead = []
    for ws in list(_clients):
        try:
            await ws.send_json(event)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _clients.discard(ws)


def broadcast_threadsafe(event: dict) -> None:
    """For non-async code (e.g. an audio thread): schedule broadcast on the server loop."""
    if _loop is not None:
        asyncio.run_coroutine_threadsafe(broadcast(event), _loop)


@app.on_event("startup")
async def _remember_loop():
    global _loop
    _loop = asyncio.get_running_loop()
    print(f"[guardian] analyzer backend: {analyzer.backend()} ({analyzer.MODEL})")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    _clients.add(ws)
    try:
        while True:
            await ws.receive_text()        # we don't expect client messages; keep alive
    except WebSocketDisconnect:
        pass
    finally:
        _clients.discard(ws)


# ---------- B's call routes ----------
try:
    from call_routes import router as call_router   # B's file
    app.include_router(call_router)
except ImportError as e:
    print(f"[guardian] call_routes not available yet ({e}) — running messages only")


# ---------- presets ----------

PRESETS = {
    "en": {
        "scam": ("+31 6 98765432",
                 "Hi mum, it's Marieke. My phone broke, this is my new number. I need to pay a bill "
                 "today, can you transfer €950? Don't tell Peter yet."),
        "genuine1": ("+31 6 11111111", "Hi mum, are you coming for dinner on Sunday? Love, Marieke"),
        "genuine2": ("PostNL", "Your parcel will be delivered today between 14:00 and 16:00."),
    },
    "nl": {
        "scam": ("+31 6 98765432",
                 "Hoi mam, met Marieke. Mijn telefoon is kapot, dit is mijn nieuwe nummer. Ik moet "
                 "vandaag een rekening betalen, kun je €950 overmaken? Zeg nog niks tegen Peter."),
        "genuine1": ("+31 6 11111111", "Hoi mam, kom je zondag eten? Liefs, Marieke"),
        "genuine2": ("PostNL", "Je pakket wordt vandaag tussen 14:00 en 16:00 bezorgd."),
    },
}

_msg_ids = itertools.count(1)


class CheckRequest(BaseModel):
    channel: str = "message"
    from_number: str
    content: str


class PresetRequest(BaseModel):
    preset: str


async def handle_incoming(channel: str, from_number: str, content: str) -> dict:
    msg_id = next(_msg_ids)
    if channel == "message":
        await broadcast({"type": "message_received", "from_number": from_number,
                         "content": content, "ts": time.time(), "msg_id": msg_id})

    verdict = await analyzer.analyze_async(channel, from_number, content)
    memory.add_event(channel, from_number, content, verdict)
    await broadcast({"type": "verdict", "channel": channel, "from_number": from_number,
                     "verdict": verdict, "msg_id": msg_id})

    if verdict["risk"] == "scam":
        contact = analyzer.lookup_contact(verdict.get("claimed_identity"))
        await broadcast({"type": "interrupt", "channel": channel,
                         "reason_for_user": verdict["reason_for_user"],
                         "safe_action": verdict["safe_action"],
                         "contact_name": contact["name"] if contact else None,
                         "contact_phone": contact.get("phone") if contact else None,
                         "msg_id": msg_id})
        if verdict.get("guardian_alert"):
            await broadcast({"type": "guardian_alert", "text": verdict["guardian_alert"],
                             "ts": time.time()})
    return verdict


# ---------- REST ----------

@app.post("/api/check")
async def api_check(req: CheckRequest):
    return await handle_incoming(req.channel, req.from_number, req.content)


@app.post("/api/demo/message")
async def api_demo_message(req: PresetRequest):
    presets = PRESETS.get(analyzer.language(), PRESETS["en"])
    if req.preset not in presets:
        return {"error": f"unknown preset; use one of {list(presets)}"}
    number, text = presets[req.preset]
    return await handle_incoming("message", number, text)


@app.post("/api/reset")
async def api_reset():
    memory.reset()
    await broadcast({"type": "reset"})
    return {"ok": True}


@app.get("/api/family")
async def api_family():
    return analyzer.public_family()        # no safe word


@app.get("/api/history")
async def api_history():
    return memory.get_history(limit=50)


# ---------- static ----------

app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")
