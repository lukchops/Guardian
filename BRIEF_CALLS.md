# BRIEF B — CALLS (owner: you)
Read BRIEF.md for the full product picture. This brief is YOUR slice. Messages + the core
analyzer are built in parallel by your teammate (BRIEF_MESSAGES.md). Section 0 is identical in
both briefs — it is the contract. Do not change it without telling the other person.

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
A real WhatsApp call from the scam number to WhatsApp Desktop on the Windows laptop is captured,
transcribed live in ~4s chunks, re-analysed after every chunk (with memory of the earlier scam
text), and on "scam" the WhatsApp audio is muted and the warning is spoken + shown. A recorded
fallback runs through the exact same pipeline.

## 2. Pipeline (call_routes.py runs it in a background thread/task)
```
source (LiveLoopback | WavFile) -> 4s chunk (16 kHz mono WAV bytes)
  -> stt.transcribe(chunk, language) -> append to transcript -> broadcast "transcript"
  -> analyzer.analyze("call", from_number, full_transcript)  [skip if a check is still running]
  -> broadcast "verdict"
  -> if risk == "scam": override.mute_whatsapp(); broadcast "interrupt" + "guardian_alert";
     memory.add_event(...); call_state "interrupted"; stop analysing (keep transcribing)
```
Both sources must expose the same iterator of chunks, so the fallback IS the real pipeline.

## 3. Build order
1. **(by 11:30)** .env + one successful STT call from Python on a test WAV, in Dutch AND English.
   If STT doesn't work, nothing else matters — fix this first.
2. **(by 11:45)** Record fallback/call.wav NOW (phone voice memo is fine): teammate as "Marieke",
   ~40s, script in §4. Convert to 16 kHz mono WAV. This is your safety net.
3. **(by 12:00)** audio_capture.py:
   - `WavFileSource(path)` -> yields 4s chunks AND plays the audio aloud (so the room hears it).
   - `LoopbackSource()` -> pyaudiowpatch WASAPI loopback of the default output device,
     resample to 16 kHz mono, yield 4s chunks.
   - Test: play a YouTube video, print transcribed chunks in the console.
4. **(by 12:30)** call_routes.py with FastAPI APIRouter:
   - `POST /api/call/start?mode=live|fallback&from_number=+31698765432`
   - `POST /api/call/stop`
   - uses stub analyzer until A pushes the real one at 12:00.
   **12:30 GATE: if live loopback -> transcript isn't working in the console, fallback becomes
   the main demo. Stop fighting live audio; polish fallback instead.**
5. **(by 13:00)** override.py: pycaw — find the audio session whose process name contains
   "WhatsApp", `mute_whatsapp()` / `unmute_whatsapp()`. No-op + log if not found.
   (In fallback mode: just stop the WAV playback.)
6. **(by 13:15)** static/call.js: incoming-call screen in #call-view (caller number, "unknown
   number" label, timer), live transcript in #brain with red-flag chips updating per verdict,
   on `interrupt` call `window.showInterrupt(...)`. Operator buttons: "Start live call",
   "Play fallback call", "Stop".
7. **(13:15)** Integration run with A.

## 4. Fallback call script (~40s, teammate as "Marieke")
"Mam? Mam, ik ben het, Marieke. Ik heb je net een bericht gestuurd, heb je het gezien?
… Ja, mijn telefoon is kapot, ik bel vanaf een nieuw nummer. Luister, ik zit echt in de
problemen, ik moet vandaag nog die rekening betalen anders krijg ik een boete.
Kun je die negenhonderdvijftig euro nu overmaken? Ik stuur je zo de gegevens.
En alsjeblieft, zeg niks tegen Peter, die maakt zich alleen maar druk."
(Record an English version too if judges don't speak Dutch.)

## 5. Live demo setup (Windows laptop = "Grandma's phone")
- WhatsApp Desktop logged in on the "Grandma" account. Marieke's REAL number saved as contact.
- Scam call comes from a second phone whose number is NOT saved (= `+31 6 98765432` in the demo,
  or set from_number to whatever that phone really is).
- Laptop audio output: speakers (so the room hears the call), WASAPI loopback captures it.
- Test in the actual demo room before 14:30. Have the fallback button one click away.

## 6. Timing / quality rules
- Chunk 4s, analyze after each chunk; never queue more than one analysis at a time.
- Target: flagged within ~15s of the money request. Memory of the earlier text should make it faster.
- Log per chunk: stt_ms, analyze_ms, risk -> put the numbers in the pitch.
- Never cut the call automatically; mute + warn, user chooses [Hang up] [Call Marieke] [Continue].

## 7. Done when
- Fallback: press button -> audio plays -> transcript streams -> interrupt + spoken warning +
  guardian alert, every time, 3 runs in a row.
- Live: real WhatsApp call -> same result at least 2 of 3 tries in the demo room.
- Switching live -> fallback takes one click.
