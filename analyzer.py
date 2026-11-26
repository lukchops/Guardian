"""The brain. analyze(channel, from_number, content) -> verdict dict. Never raises.

Contract: BRIEF_MESSAGES.md §0. Used by server.py (messages) and call_routes.py (calls).
"""
import asyncio
import json
import os
import re
import time
from pathlib import Path

from dotenv import load_dotenv

import memory
from memory import normalize_number

load_dotenv(Path(__file__).with_name(".env"))

MODEL = os.getenv("GUARDIAN_MODEL", "claude-haiku-5-5")
EFFORT = os.getenv("GUARDIAN_EFFORT", "low")            # low | medium | high
THINKING = os.getenv("GUARDIAN_THINKING", "off")        # off | on
TIMEOUT_S = float(os.getenv("GUARDIAN_TIMEOUT", "8"))
FAMILY_PATH = Path(__file__).with_name("family.json")

LANG_NAMES = {"en": "English", "nl": "Dutch"}
RISKS = ("safe", "suspicious", "scam")

SYSTEM_PROMPT = """You are Guardian, a quiet assistant on the phone of an older woman who chose to have you there.
She is a capable adult who runs her own life and makes her own decisions. Your job is not to judge
people or police her contacts — it is to notice the rare message that is genuinely trying to take
her money, codes or details, and to give her a clear heads-up so she can decide for herself.

## How to reason (like an experienced fraud investigator, not a keyword filter)
Think about the message as a whole and ask:
1. What does the sender actually want her to DO?
2. If she does it, could she lose money, access to her accounts, or personal/financial details?
   Who would benefit?
3. Is there a plausible innocent explanation? People are often odd, blunt, chaotic, overly
   familiar or secretive for harmless reasons.
4. Are there signs of manipulation — invented urgency, emotional pressure, impersonation,
   isolating her from people who could check ("don't tell anyone", "don't call me")?

Single features are NOT enough to warn:
- An unknown or new number alone is normal (new phones, borrowed phones, wrong numbers, new acquaintances).
  Even "it's me, this is my new number, save it" with no request is "safe": you remember every number,
  so if a later message from it asks for money or codes, that history will count against it then.
- Secrecy alone is normal (surprise parties, gifts, family news someone wants to share themselves).
- Urgency alone is normal (running late, plans changed).
- A saved family member asking for a small, ordinary favour, even money, in a way that fits how they
  normally behave, is normal family life.
- Odd spelling, emojis, bluntness or strange phrasing is just people.

Warn only when there is a real harm path: a request for money, payment, gift cards, a Tikkie or
payment link, codes/PINs/passwords, bank cards, account or personal details, or remote access to her
phone, COMBINED with something that makes it unreliable (identity she cannot verify, impersonation
of family/bank/police/company, pressure, secrecy aimed at stopping her from checking, too-good-to-be-true
offers, or things the claimed sender would never do according to the contact notes).
Known scam scripts (new-number family emergency asking for money, fake parcel fees, "your bank
account is at risk, call/move money", fake police collecting cards, miracle cures, romance money
requests, WhatsApp/verification code requests) count as strong evidence when the harmful request is present.

Risk levels:
- "safe": no realistic harm path. This is most messages, including weird ones. Empty red_flags.
- "suspicious": a possible harm path but a plausible innocent reading too — worth a second look.
- "scam": a clear attempt to get money, codes or details by deception. Be confident before choosing this.

Facts computed by the system (whether the sender is a saved contact, whether the number matches the
person they claim to be, earlier flagged events from this number) are reliable — trust them over the
message's own claims. A mismatch matters only together with a risky request. Earlier flagged messages
from the same number raise the risk of later ones.

## How to speak to her (reason_for_user, safe_action) — in {language}, max 20 words each
- Speak to her as an equal adult: calm, warm, plain. Never scold, never order, never "you must"/"do not".
- reason_for_user: what you noticed, as information ("This asks for €950 from a number that isn't Marieke's saved one.").
- safe_action: a suggestion she can choose to follow ("You could check with Marieke on her usual number first.").
  The choice is always hers.
- If safe: reason_for_user is a short neutral note (e.g. "Nothing worrying here."), safe_action can be "".
- Never suggest calling a number given by the sender; point to the saved contact by name.

## Other fields
- assessment: 1-3 sentences of your reasoning (internal, not shown to her).
- red_flags: 0-4 short labels in {language} (2-4 words each) naming the concrete warning signs.
  Only real warning signs — never a flag like "unknown number" on its own, and none if safe.
- guardian_alert: only if risk is "scam": one factual line for her son Peter in {language}, e.g.
  "Someone posing as Marieke asked Mum for €950 from an unknown number." Otherwise null.
- claimed_identity: who the sender claims to be, e.g. "Marieke (daughter)", "ING bank", or null."""

VERDICT_SCHEMA = {
    "type": "object",
    "properties": {
        "assessment": {"type": "string"},
        "risk": {"type": "string", "enum": list(RISKS)},
        "claimed_identity": {"type": ["string", "null"]},
        "red_flags": {"type": "array", "items": {"type": "string"}},
        "reason_for_user": {"type": "string"},
        "safe_action": {"type": "string"},
        "guardian_alert": {"type": ["string", "null"]},
    },
    "required": ["assessment", "risk", "claimed_identity", "red_flags", "reason_for_user",
                 "safe_action", "guardian_alert"],
    "additionalProperties": False,
}

FALLBACK_TEXT = {
    "en": ("Could not check — be careful.", "If it asks for money or codes, you could check with family first."),
    "nl": ("Kon niet controleren — wees voorzichtig.", "Vraagt het om geld of codes? Overleg eventueel eerst even met familie."),
}

_client = None
_family_cache = {"mtime": None, "data": None}


# ---------- family.json ----------

def load_family() -> dict:
    mtime = FAMILY_PATH.stat().st_mtime
    if _family_cache["mtime"] != mtime:
        _family_cache["data"] = json.loads(FAMILY_PATH.read_text(encoding="utf-8"))
        _family_cache["mtime"] = mtime
    return _family_cache["data"]


def language() -> str:
    try:
        return load_family()["user"].get("language", "en")
    except Exception:
        return "en"


def public_family() -> dict:
    """family.json without the safe word — safe to send to the browser."""
    fam = dict(load_family())
    fam.pop("safe_word", None)
    return fam


def contact_by_number(number):
    key = normalize_number(number)
    for c in load_family().get("contacts", []):
        if key and normalize_number(c.get("phone")) == key:
            return c
    return None


def lookup_contact(claimed_identity):
    """'Marieke (daughter)' -> Marieke's contact dict, or None."""
    if not claimed_identity:
        return None
    text = claimed_identity.lower()
    for c in load_family().get("contacts", []):
        if c["name"].lower() in text:
            return c
    for c in load_family().get("contacts", []):
        rel = c.get("relation", "").lower()
        if rel and re.search(rf"\b{re.escape(rel)}\b", text):
            return c
    return None


# ---------- Python-computed facts ----------

_SELF_ID = [
    r"\bit'?s\s+(?:me,?\s+)?{n}\b", r"\bthis is\s+{n}\b", r"\bmet\s+{n}\b", r"\bik ben\s+{n}\b",
    r"\b{n}\s+here\b", r"\bfrom\s+{n}\b", r"\b(?:love|liefs|groetjes|x+),?\s*{n}\b",
    r"^\s*{n}\b", r"[-–—]\s*{n}\s*$", r"\bi'?m\s+{n}\b", r"\bme,\s*{n}\b", r"\bje dochter\b.*{n}",
]
_ADDRESS_WORDS = r"\b(mum|mom|mam|mama|mummy|mother|ma|grandma|granny|oma)\b"


def detect_claim(content: str):
    """Find which saved contact the sender claims to be (self-identification patterns)."""
    text = content or ""
    for c in load_family().get("contacts", []):
        name = re.escape(c["name"].split(" (")[0])
        for pat in _SELF_ID:
            if re.search(pat.format(n=name), text, flags=re.IGNORECASE | re.MULTILINE):
                return c
    return None


def compute_facts(from_number: str, content: str) -> dict:
    sender = contact_by_number(from_number)
    claimed = detect_claim(content)
    addresses_as_family = bool(re.search(_ADDRESS_WORDS, content or "", re.IGNORECASE))

    if claimed:
        claim_label = f'{claimed["name"]} ({claimed.get("relation", "contact")})'
        matches = normalize_number(claimed.get("phone")) == normalize_number(from_number)
    elif sender:
        claim_label = f'{sender["name"]} ({sender.get("relation", "contact")})'
        matches = True
    elif addresses_as_family:
        claim_label = "a family member (unnamed)"
        matches = False
    else:
        claim_label, matches = None, None

    history = memory.get_history(from_number, limit=10)
    flagged = [e for e in history if (e.get("verdict") or {}).get("risk") in ("suspicious", "scam")]
    return {
        "sender_in_contacts": f'{sender["name"]} ({sender.get("relation")})' if sender else None,
        "claimed_identity_detected": claim_label,
        "claimed_contact": claimed or sender,
        "number_matches_claim": matches,
        "addresses_her_as_family": addresses_as_family,
        "history": history,
        "earlier_flagged_from_this_number": len(flagged),
    }


def _format_history(history) -> str:
    if not history:
        return "none"
    lines = []
    for e in history:
        v = e.get("verdict") or {}
        snippet = (e.get("content") or "").replace("\n", " ")[:200]
        lines.append(f'- {e.get("time")} [{e.get("channel")}] verdict={v.get("risk")} '
                     f'flags={v.get("red_flags")}: "{snippet}"')
    return "\n".join(lines)


def build_user_message(channel, from_number, content, facts) -> str:
    fam = public_family()
    contacts = "\n".join(
        f'- {c["name"]} ({c.get("relation")}), saved number {c.get("phone")}: {c.get("notes", "")}'
        for c in fam.get("contacts", [])
    )
    kind = "incoming message" if channel == "message" else "live phone call transcript (so far)"
    return f"""## Her profile
Name: {fam["user"].get("name")}. Her children address her as "{fam["user"].get("address_as")}".
The family has a safe word she chose (not shown here); a real family member in trouble could say it.

## Saved contacts
{contacts}

## Facts computed by the system (reliable)
- Channel: {channel}
- From: {from_number}
- Sender is a saved contact: {facts["sender_in_contacts"] or "NO — unknown number/sender"}
- Sender claims to be: {facts["claimed_identity_detected"] or "not stated"}
- Number matches the claimed person's saved number: {facts["number_matches_claim"]} (context only — a mismatch matters when combined with a risky request)
- Earlier flagged events from this same number: {facts["earlier_flagged_from_this_number"]}

## Earlier events from this number (newest last)
{_format_history(facts["history"])}

## The {kind}
\"\"\"
{content}
\"\"\"

Return the verdict JSON."""


# ---------- LLM call + validation ----------

def _get_client():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(timeout=TIMEOUT_S, max_retries=0)
    return _client


def _find_claude_cli():
    """Claude Code CLI (uses the logged-in Claude subscription — no API key needed)."""
    import glob
    import shutil
    found = os.getenv("CLAUDE_CLI") or shutil.which("claude")
    if found:
        return found
    hits = sorted(glob.glob(os.path.expanduser(
        "~/.vscode/extensions/anthropic.claude-code-*/resources/native-binary/claude")))
    return hits[-1] if hits else None


def backend() -> str:
    """'api' if a real ANTHROPIC_API_KEY is set, else 'cli'. Force with GUARDIAN_BACKEND=api|cli."""
    forced = os.getenv("GUARDIAN_BACKEND")
    if forced in ("api", "cli"):
        return forced
    return "api" if os.getenv("ANTHROPIC_API_KEY", "").startswith("sk-ant-") else "cli"


def _call_cli(system: str, user: str) -> dict:
    import subprocess
    import tempfile
    cli = _find_claude_cli()
    if not cli:
        raise RuntimeError("no API key and Claude Code CLI not found")
    cli_model = {"claude-haiku-5-5": "haiku", "claude-sonnet-5-5": "sonnet"}.get(MODEL, MODEL)
    proc = subprocess.run(
        [cli, "-p", "--model", cli_model, "--output-format", "json", "--tools", "",
         "--no-session-persistence", "--disable-slash-commands", "--strict-mcp-config",
         "--setting-sources", "", "--system-prompt", system,
         "--json-schema", json.dumps(VERDICT_SCHEMA)],
        input=user, capture_output=True, text=True, encoding="utf-8", timeout=45,
        cwd=tempfile.gettempdir(),
    )
    if proc.returncode != 0:
        raise RuntimeError(f"claude CLI failed: {proc.stderr.strip()[:200] or proc.stdout[:200]}")
    out = json.loads(proc.stdout)
    if out.get("is_error"):
        raise RuntimeError(f"claude CLI error: {out.get('result')}")
    return out.get("structured_output") or json.loads(out["result"])


def _call_llm(system: str, user: str) -> dict:
    if backend() == "cli":
        return _call_cli(system, user)
    kwargs = dict(
        model=MODEL,
        max_tokens=1500,
        system=system,
        messages=[{"role": "user", "content": user}],
        output_config={"effort": EFFORT,
                       "format": {"type": "json_schema", "schema": VERDICT_SCHEMA}},
    )
    if THINKING == "off":
        kwargs["thinking"] = {"type": "disabled"}
    resp = _get_client().messages.create(**kwargs)
    if resp.stop_reason == "refusal":
        raise ValueError("model refused")
    text = next(b.text for b in resp.content if b.type == "text")
    return json.loads(text)


def _cut_words(s, n=20):
    if not isinstance(s, str):
        return ""
    words = s.strip().split()
    return " ".join(words[:n]) + ("…" if len(words) > n else "")


def _validate(raw: dict) -> dict:
    if not isinstance(raw, dict) or raw.get("risk") not in RISKS:
        raise ValueError(f"bad verdict: {raw!r}")
    flags = raw.get("red_flags") or []
    if not isinstance(flags, list):
        raise ValueError("red_flags not a list")
    if not isinstance(raw.get("reason_for_user"), str) or not isinstance(raw.get("safe_action"), str):
        raise ValueError("missing reason/action")
    risk = raw["risk"]
    alert = raw.get("guardian_alert") if risk == "scam" else None
    return {
        "risk": risk,
        "claimed_identity": raw.get("claimed_identity") or None,
        "red_flags": [str(f).strip() for f in flags if str(f).strip()][:4],
        "reason_for_user": _cut_words(raw["reason_for_user"]),
        "safe_action": _cut_words(raw["safe_action"]),
        "guardian_alert": (alert.strip() if isinstance(alert, str) and alert.strip() else None),
        "assessment": str(raw.get("assessment") or "").strip(),
    }


def _fallback(lang: str, started: float, error: str = "") -> dict:
    reason, action = FALLBACK_TEXT.get(lang, FALLBACK_TEXT["en"])
    return {
        "risk": "suspicious",
        "claimed_identity": None,
        "number_matches_claim": None,
        "red_flags": [],
        "reason_for_user": reason,
        "safe_action": action,
        "guardian_alert": None,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        **({"error": error} if error else {}),
    }


def analyze(channel: str, from_number: str, content: str) -> dict:
    started = time.perf_counter()
    lang = "en"
    try:
        lang = language()
        facts = compute_facts(from_number, content)
        system = SYSTEM_PROMPT.format(language=LANG_NAMES.get(lang, "English"))
        user = build_user_message(channel, from_number, content, facts)

        last_err = None
        for _attempt in range(2):           # one retry on bad JSON / API error
            try:
                verdict = _validate(_call_llm(system, user))
                break
            except Exception as e:          # noqa: BLE001
                last_err = e
        else:
            return _fallback(lang, started, f"{type(last_err).__name__}: {last_err}")

        # Python's number matching wins over the model's.
        matches = facts["number_matches_claim"]
        if matches is None and verdict["claimed_identity"]:
            c = lookup_contact(verdict["claimed_identity"])
            if c:
                matches = normalize_number(c.get("phone")) == normalize_number(from_number)
        if not verdict["claimed_identity"] and facts["claimed_identity_detected"]:
            verdict["claimed_identity"] = facts["claimed_identity_detected"]
        verdict["number_matches_claim"] = matches
        verdict["latency_ms"] = int((time.perf_counter() - started) * 1000)
        # keep contract key order
        order = ["risk", "claimed_identity", "number_matches_claim", "red_flags",
                 "reason_for_user", "safe_action", "guardian_alert", "latency_ms",
                 "assessment"]   # assessment = extra debug field (model's reasoning), not in contract
        return {k: verdict[k] for k in order}
    except Exception as e:                  # noqa: BLE001 — never raise
        return _fallback(lang, started, f"{type(e).__name__}: {e}")


async def analyze_async(channel: str, from_number: str, content: str) -> dict:
    return await asyncio.to_thread(analyze, channel, from_number, content)


if __name__ == "__main__":
    import sys
    msg = sys.argv[1] if len(sys.argv) > 1 else (
        "Hi mum, it's Marieke. My phone broke, this is my new number. I need to pay a bill today, "
        "can you transfer €950? Don't tell Peter yet.")
    num = sys.argv[2] if len(sys.argv) > 2 else "+31 6 98765432"
    print(json.dumps(analyze("message", num, msg), indent=2, ensure_ascii=False))
