# BUILD BRIEF — "Guardian" (working name)
Hackathon build, deadline 15:00. Two people. Python backend + one HTML/JS page. Windows laptop.

## 1. What we're building (one paragraph)
An AI bodyguard on Grandma's phone that listens (with her consent) to incoming calls and messages,
recognises scams like the "hi mum, new number, I need money now" trick (incl. AI voice clones),
and interrupts in her preferred language with ONE plain reason and ONE safe action
("Hang up and call Marieke on her real number"). It never blocks — it interrupts. Her son gets a
one-line alert only for high-risk events. Grandma picked the family safe word herself.

## 2. Demo story (this is the acceptance test)
1. Simulated WhatsApp chat on screen. Unknown number texts: "Hi mam, it's Marieke, new phone,
   my old one broke. I need to pay a bill today, can you transfer €950? Don't tell Peter."
   -> AI check runs LIVE -> warning overlay on the message + red flags shown in the "AI brain" panel.
2. Two minutes later, a REAL WhatsApp call from that same unknown number to WhatsApp Desktop
   on the laptop. Teammate plays "Marieke" (no voice cloning of real people).
3. System captures call audio, transcribes in ~4s chunks, AI re-checks after each chunk,
   using memory of the earlier text ("same number as the suspicious message at 11:02").
4. On verdict "scam": WhatsApp audio is muted, a calm voice speaks the warning, overlay shows
   [Hang up] [Call Marieke on her real number] [Continue anyway].
5. Son's panel shows: "11:04 — Call to Oma interrupted: someone posing as Marieke asked for money."
6. Two genuine examples (real PostNL notice, normal message from the real Marieke) pass as SAFE.
7. Judge can type/paste their own message into a "Try it" box -> live verdict.

## 3. Architecture
```
WhatsApp Desktop (call audio)
   -> audio_capture.py   (WASAPI loopback, 4s chunks)        [fallback: recorded .wav, same chunks]
   -> stt.py             (speech-to-text API, language from config)
   -> analyzer.py        (LLM reasoning + context -> JSON verdict)
   -> server.py          (FastAPI + WebSocket, event history = memory)
        -> override.py   (mute WhatsApp.exe audio session via pycaw)
        -> frontend      (index.html: phone UI, AI brain panel, son panel, speaks warning)
```

### Files
```
guardian/
  .env                  # API keys — never commit, never send to browser
  family.json           # Grandma profile, contacts, safe word, language
  server.py             # FastAPI app, serves /static, WebSocket /ws, REST endpoints
  analyzer.py           # build prompt, call LLM, validate JSON, return verdict
  stt.py                # transcribe(wav_bytes, language) -> text  (swappable provider)
  audio_capture.py      # loopback capture thread -> chunks -> callback
  override.py           # mute/unmute WhatsApp.exe; no-op if not found
  fallback/call.wav     # pre-recorded scam call (record teammate early!)
  tests/test_set.json   # 20 labelled examples
  tests/run_eval.py     # prints accuracy, false alarms, avg latency
  static/index.html     # single page, vanilla JS, no build step
```

### Python packages
`fastapi uvicorn python-dotenv pyaudiowpatch pycaw comtypes` + the SDK of the chosen LLM/STT provider.
STT must handle Dutch AND English (e.g. an OpenAI Whisper-family model or Deepgram). LLM must
support JSON output. Keep provider calls behind `stt.transcribe()` and `analyzer.analyze()` so
they can be swapped.

## 4. family.json (example)
```json
{
  "user": {"name": "Oma Riet", "language": "nl", "address_as": "mam"},
  "safe_word": "tulpen",
  "contacts": [
    {"name": "Marieke", "relation": "daughter", "phone": "+31 6 11111111",
     "notes": "lives in Utrecht, always calls her 'mam', never asks for money by text"},
    {"name": "Peter", "relation": "son", "phone": "+31 6 22222222", "is_guardian": true}
  ]
}
```

## 5. Analyzer contract
Input: `{channel: "message"|"call", from_number, content (text or transcript so far),
history: [last 10 events with verdicts], family: family.json}`

Output JSON (validate; on invalid JSON retry once, then return "suspicious"):
```json
{
  "risk": "safe" | "suspicious" | "scam",
  "claimed_identity": "Marieke (daughter)" | null,
  "number_matches_claim": true | false | null,
  "red_flags": ["new number", "urgent money request", "asks for secrecy"],
  "reason_for_user": "One short sentence in the user's language, kind, not scolding.",
  "safe_action": "One short sentence: what to do instead.",
  "guardian_alert": "One line for the son, or null if risk != scam"
}
```
Rules in code (not in the model):
- `scam` -> interrupt (mute + speak + overlay) + guardian alert.
- `suspicious` -> soft yellow banner only. `safe` -> nothing.
- Calls: re-analyze after every chunk with the full transcript so far; once `scam`, stop analyzing.
- Number-matching vs contacts is computed in Python and passed to the model as a fact.

### System prompt (starting draft — tune against the test set)
```
You protect an elderly person from scams. You see one incoming message or the live transcript of
a call, plus her family profile and recent events. Reason about the whole situation: who the
sender claims to be, whether the number matches that person, whether the request fits how that
person normally behaves, and classic scam patterns (new-number family emergency, urgency,
money/Tikkie/gift cards, secrecy, requests for codes or PINs, impersonating banks, PostNL,
police, miracle health products). Earlier events from the same number are strong evidence.
Be careful: real family members do call with real problems. Only answer "scam" when the
evidence is strong; use "suspicious" when unsure. Write reason_for_user and safe_action in
{language}, max 20 words each, warm and respectful — she is an adult, not a child.
Never tell her to call a number given by the sender; always point to the saved contact.
Return only JSON matching the schema.
```

## 6. Frontend (static/index.html, vanilla JS)
- Left: phone frame. Tabs: WhatsApp chat (simulated messages) / Incoming call screen.
- Middle: "AI brain" panel — live transcript, red flags appearing as chips, risk meter.
- Right: "Peter's phone" — guardian alerts list.
- Bottom: "Try it yourself" textbox -> POST /api/check.
- Overlay on scam: large text (min 28px), reason + safe action, 3 big buttons.
- Speak the warning with `speechSynthesis` in the user's language (nl-NL / en-US).
- Mode toggle: LIVE (real WhatsApp call) / FALLBACK (plays fallback/call.wav through same pipeline).
- Controls for demo operator: "Send scam text", "Send genuine text", "Reset".

## 7. Endpoints
- `POST /api/check` {channel, from_number, content} -> verdict (used by chat + Try-it box)
- `POST /api/call/start?mode=live|fallback` / `POST /api/call/stop`
- `POST /api/reset`
- `WS /ws` pushes events: `transcript`, `verdict`, `interrupt`, `guardian_alert`

## 8. Test set (tests/test_set.json) — build this FIRST, 20 items
10 scams: hi-mum new number (x3 variants), fake PostNL/DHL fee link, fake bank "suspicious
transaction call this number", fake police/helpdesk, miracle supplement ad, Tikkie for unknown
"debt", romance/money, call transcript of fake Marieke.
10 genuine: real Marieke from saved number, real PostNL delivery notice (no payment), GP
appointment reminder, pharmacy "your prescription is ready", grandchild asking how she is,
bank newsletter with no link/request, etc.
**Success criteria:** ≥9/10 scams caught, ≤1 false "scam" on genuine, verdict < 5s per check,
call flagged within ~15s of the money request.

## 9. Milestones (hard)
- 11:30 API keys work: one STT call + one LLM call succeed from Python. (If not: STOP, fix this.)
- 12:00 analyzer.py + test set + run_eval.py -> first accuracy numbers.
- 12:30 audio loopback -> STT -> analyzer working end-to-end in console. **If not working by 12:30,
         FALLBACK mode becomes the main demo. Do not keep fighting it.**
- 13:15 frontend connected via WebSocket; scam text + call scene work.
- 13:45 mute + spoken warning + guardian panel + Try-it box.
- 14:00 CODE FREEZE. Rehearse in the demo room, record backup video, fix only crashes.

## 10. Split
- Person A (Python): analyzer, test set + eval, stt, audio_capture, override, server.
- Person B (frontend + demo): index.html, overlay, speech, record fallback call.wav, demo script, pitch.

## 11. Cut list (drop in this order if late)
Per-app mute (just speak over it) -> guardian panel polish -> Try-it box -> genuine examples UI.
Never cut: live AI verdict, the scam text, the call scene (live or fallback), the spoken warning.

## 12. Honesty lines for the pitch
- "Grandma knows it's there and chose the safe word herself."
- "The message screen is simulated; the call and the AI are real."
- "In the product this runs on her phone; today the laptop is her phone."
- "The scam voice is my teammate — we don't clone real people."
