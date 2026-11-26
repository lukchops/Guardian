# BRIEF A — MESSAGES + CORE (owner: teammate)
Read BRIEF.md for the full product picture. This brief is YOUR slice. The call slice is built in
parallel by your teammate (BRIEF_CALLS.md). Section 0 is identical in both briefs — it is the
contract. Do not change it without telling the other person.

---
## 0. SHARED CONTRACT (identical in both briefs)

### File ownership — only edit your own files
| File | Owner |
|---|---|
| server.py, analyzer.py, memory.py, family.json, tests/*, static/index.html, static/chat.js, static/style.css | A (messages) |
| call_routes.py, stt.py, audio_capture.py, override.py, fallback/call.wav, static/call.js | B (calls) |
| .env | both (local only, never commit) |

### analyzer.analyze() — A builds it, B calls it
```python
def analyze(channel: str, from_number: str, content: str) -> dict
# channel: "message" | "call". content: message text, or the FULL call transcript so far.
# Reads family.json and memory.get_history(from_number) itself.
# Returns:
{
  "risk": "safe" | "suspicious" | "scam",
  "claimed_identity": str | None,
  "number_matches_claim": bool | None,
  "red_flags": [str],
  "reason_for_user": str,   # user's language, <= 20 words
  "safe_action": str,       # user's language, <= 20 words
  "guardian_alert": str | None,
  "latency_ms": int
}
# Never raises: on any error returns risk "suspicious" with reason "Could not check — be careful."
```
Until A's real version exists, B uses this stub (same signature):
`return {"risk": "scam" if "geld" in content.lower() or "money" in content.lower() else "safe", ...}`

### memory.py — A builds it, B uses it
```python
add_event(channel, from_number, content, verdict) -> None
get_history(from_number=None, limit=10) -> list[dict]   # newest last
reset() -> None
```

### Server wiring
A owns server.py (FastAPI). It must contain:
```python
from call_routes import router as call_router   # B's file
app.include_router(call_router)
```
plus a broadcast helper B can import:
```python
async def broadcast(event: dict) -> None   # sends JSON to all /ws clients
```

### WebSocket events (all JSON, field "type" first)
| type | sent by | payload |
|---|---|---|
| message_received | A | from_number, content, ts |
| verdict | A & B | channel, from_number, verdict (analyzer dict) |
| transcript | B | text (full so far), chunk, ts |
| call_state | B | state: "ringing"\|"active"\|"interrupted"\|"ended", from_number, mode: "live"\|"fallback" |
| interrupt | A & B | channel, reason_for_user, safe_action, contact_name, contact_phone |
| guardian_alert | A & B | text, ts |
| reset | A | — |

### Frontend
A owns index.html: phone frame with two tabs (#chat-view, #call-view), AI-brain panel
(#brain), guardian panel (#guardian), overlay (#overlay), and a shared `ws` connection that
dispatches `window.dispatchEvent(new CustomEvent(type, {detail}))` for every WS event.
B's call.js only renders inside #call-view and the transcript area in #brain, and listens to
those CustomEvents. The overlay + spoken warning is ONE shared function A writes in chat.js:
`window.showInterrupt({reason_for_user, safe_action, contact_name, contact_phone, channel})`.

### Integration checkpoints
- 12:00 A pushes analyzer.py + memory.py + server.py skeleton -> B swaps stub for real analyzer.
- 13:15 Full run-through together: scam text -> call -> interrupt -> guardian alert.
- 14:00 Code freeze.
---

## 1. Your goal
The scam WhatsApp text appears on the simulated phone, gets analysed LIVE, and is covered by a
warm warning. Genuine messages pass. A judge can type their own message and get a verdict.
You also own the brain of the system (analyzer + memory) that the call part reuses.

## 2. Build order
1. **(by 11:30)** .env + one successful LLM call from Python returning JSON.
2. **(by 11:45)** family.json (see BRIEF.md §4) + memory.py.
3. **(by 12:00)** analyzer.py: system prompt from BRIEF.md §5, structured JSON output, validation,
   one retry on bad JSON, never raises. Python computes `number_matches_claim` by comparing
   from_number to family.json contacts and passes it to the model as a fact. Push it -> tell B.
4. **(by 12:15)** server.py: FastAPI, serve /static, `/ws`, `broadcast()`, include B's router,
   `POST /api/check {channel, from_number, content}` -> analyze -> memory.add_event ->
   broadcast verdict (+ interrupt + guardian_alert if scam) -> return verdict.
   `POST /api/demo/message {preset}` sends a preset message as if it arrived.
   `POST /api/reset`.
5. **(by 12:30)** tests/test_set.json (20 items, BRIEF.md §8) + run_eval.py -> print accuracy,
   false alarms, avg latency. Tune the prompt until ≥9/10 scams caught, ≤1 false alarm.
6. **(by 13:15)** index.html + chat.js + style.css: phone frame, WhatsApp-style chat, red-flag
   chips in #brain, guardian panel, overlay, `showInterrupt()` with `speechSynthesis`
   (nl-NL or en-US from family.json language). Operator buttons: "Send scam text",
   "Send genuine text", "Reset". "Try it yourself" box -> /api/check.
7. **(13:15)** Integration run with B.

## 3. Demo presets (exact texts)
- scam: from `+31 6 98765432`: "Hoi mam, met Marieke. Mijn telefoon is kapot, dit is mijn nieuwe
  nummer. Ik moet vandaag een rekening betalen, kun je €950 overmaken? Zeg nog niks tegen Peter."
- genuine 1: from Marieke's saved number: "Hoi mam, kom je zondag eten? Liefs, Marieke"
- genuine 2: from `PostNL`: "Je pakket wordt vandaag tussen 14:00 en 16:00 bezorgd."
(If the demo is in English, add English versions and pick via family.json language.)

## 4. UX rules
- Overlay text min 28px, high contrast, no red flashing panic. Tone: calm, respectful.
- Buttons: [Call Marieke on her real number] [Delete message] [Show anyway].
- Never block: "Show anyway" always works.
- Suspicious = small yellow banner on the message, no overlay, no voice.

## 5. Done when
- Scam preset -> overlay + voice + 3 red-flag chips + guardian alert, < 5s.
- Both genuine presets -> no warning.
- Eval script: ≥9/10 scams, ≤1 false alarm.
- B's call.js renders inside your page without you touching it.
