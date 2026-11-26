"""Throwaway dev harness for B's call slice — delete once A's server.py exists.

Mimics A's contract: /ws broadcast, #call-view / #brain page, CustomEvent dispatch.
Run from the project root:   .venv\\Scripts\\python.exe dev\\dev_server.py
Then open http://127.0.0.1:8000
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from fastapi import FastAPI, WebSocket, WebSocketDisconnect  # noqa: E402
from fastapi.responses import FileResponse  # noqa: E402
from fastapi.staticfiles import StaticFiles  # noqa: E402

clients: set[WebSocket] = set()


async def broadcast(event: dict) -> None:
    for ws in list(clients):
        try:
            await ws.send_json(event)
        except Exception:
            clients.discard(ws)


from call_routes import router as call_router  # noqa: E402  (after broadcast exists)

app = FastAPI()
app.include_router(call_router)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")


@app.get("/")
async def index():
    return FileResponse(Path(__file__).parent / "dev_index.html")


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    clients.add(ws)
    try:
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        clients.discard(ws)


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=8000, log_level="warning")
