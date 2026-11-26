"""Speech-to-text for the call pipeline (owner: B).

transcribe(wav_bytes, language="en") -> str
  - wav_bytes: a WAV file in memory (any rate/channels; audio_capture sends 16 kHz mono).
  - Never raises: on any error returns "" and logs.

Provider is picked in .env:
  STT_PROVIDER=local   (default) faster-whisper on this laptop, free, offline
  STT_PROVIDER=groq    Groq free tier, needs GROQ_API_KEY
  STT_MODEL=base.en    local model (tiny.en / base.en / small.en)

CLI test:  python stt.py some.wav
"""
from __future__ import annotations

import io
import logging
import os
import sys
import threading
import time
import wave

import numpy as np
from dotenv import load_dotenv
from scipy.signal import resample_poly

load_dotenv()
os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")
log = logging.getLogger("stt")
for _noisy in ("httpx", "httpx2", "huggingface_hub", "faster_whisper"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)

PROVIDER = os.getenv("STT_PROVIDER", "local").lower()
LOCAL_MODEL = os.getenv("STT_MODEL", "base.en")
GROQ_MODEL = os.getenv("GROQ_STT_MODEL", "whisper-large-v3-turbo")
# Chunks quieter than this (RMS, float -1..1) are treated as silence and skipped.
SILENCE_RMS = float(os.getenv("STT_SILENCE_RMS", "0.004"))
# Names Whisper should expect (helps it spell "Marieke" instead of "Marie").
HINT = os.getenv("STT_HINT", "Mum, it's Marieke. Peter.")

SAMPLE_RATE = 16000

# Phrases Whisper tends to make up from silence / noise / ringtones.
_HALLUCINATIONS = {
    "", "you", "thank you", "thank you.", "thanks for watching", "thanks for watching!",
    "thank you for watching", "thank you for watching.", "bye", "bye.", "okay.", "so",
    "please subscribe", "subtitles by the amara.org community",
}

_model = None
_model_lock = threading.Lock()


# ---------------------------------------------------------------- audio helpers
def wav_bytes_to_float(wav_bytes: bytes) -> np.ndarray:
    """Decode a PCM WAV into float32 mono at 16 kHz."""
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        sr = wf.getframerate()
        ch = wf.getnchannels()
        width = wf.getsampwidth()
        raw = wf.readframes(wf.getnframes())
    if width == 2:
        audio = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    elif width == 4:
        audio = np.frombuffer(raw, dtype=np.int32).astype(np.float32) / 2147483648.0
    elif width == 1:
        audio = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    else:
        raise ValueError(f"unsupported sample width {width}")
    if ch > 1:
        audio = audio.reshape(-1, ch).mean(axis=1)
    if sr != SAMPLE_RATE:
        g = np.gcd(sr, SAMPLE_RATE)
        audio = resample_poly(audio, SAMPLE_RATE // g, sr // g).astype(np.float32)
    return audio


def float_to_wav_bytes(audio: np.ndarray, sr: int = SAMPLE_RATE) -> bytes:
    """Encode float32 mono (-1..1) as 16-bit PCM WAV bytes."""
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype(np.int16)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(pcm.tobytes())
    return buf.getvalue()


def rms(audio: np.ndarray) -> float:
    return float(np.sqrt(np.mean(audio ** 2))) if audio.size else 0.0


def _clean(text: str) -> str:
    text = " ".join(text.split())
    return "" if text.lower().strip(" .!?,") in {h.strip(" .!?,") for h in _HALLUCINATIONS} else text


# ---------------------------------------------------------------- providers
def _get_model():
    global _model
    with _model_lock:
        if _model is None:
            from faster_whisper import WhisperModel

            t = time.perf_counter()
            try:  # use the cached copy first, so no internet is needed at the venue
                _model = WhisperModel(LOCAL_MODEL, device="cpu", compute_type="int8",
                                      local_files_only=True)
            except Exception:
                _model = WhisperModel(LOCAL_MODEL, device="cpu", compute_type="int8")
            log.info("loaded faster-whisper %s in %.1fs", LOCAL_MODEL, time.perf_counter() - t)
        return _model


def _transcribe_local(audio: np.ndarray, language: str) -> str:
    model = _get_model()
    segments, _ = model.transcribe(
        audio,
        language=language,
        beam_size=1,
        vad_filter=True,
        condition_on_previous_text=False,
        initial_prompt=HINT or None,
    )
    parts = [s.text for s in segments if s.no_speech_prob < 0.6]
    return " ".join(parts)


def _transcribe_groq(wav_bytes: bytes, language: str) -> str:
    import httpx

    key = os.getenv("GROQ_API_KEY")
    if not key:
        raise RuntimeError("GROQ_API_KEY missing in .env")
    r = httpx.post(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        headers={"Authorization": f"Bearer {key}"},
        files={"file": ("chunk.wav", wav_bytes, "audio/wav")},
        data={"model": GROQ_MODEL, "language": language, "response_format": "json",
              "temperature": "0", "prompt": HINT},
        timeout=15,
    )
    r.raise_for_status()
    return r.json().get("text", "")


# ---------------------------------------------------------------- public API
def warmup() -> None:
    """Load the local model ahead of time so the first chunk isn't slow."""
    if PROVIDER == "local":
        try:
            _get_model()
        except Exception:
            log.exception("stt warmup failed")


def transcribe(wav_bytes: bytes, language: str = "en") -> str:
    t = time.perf_counter()
    try:
        audio = wav_bytes_to_float(wav_bytes)
        level = rms(audio)
        if level < SILENCE_RMS:
            log.debug("stt skip silence rms=%.4f", level)
            return ""
        if PROVIDER == "groq":
            text = _transcribe_groq(wav_bytes, language)
        else:
            text = _transcribe_local(audio, language)
        text = _clean(text)
        log.info("stt_ms=%d rms=%.3f text=%r", (time.perf_counter() - t) * 1000, level, text)
        return text
    except Exception:
        log.exception("stt failed")
        return ""


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    if len(sys.argv) < 2:
        print("usage: python stt.py file.wav")
        sys.exit(1)
    data = open(sys.argv[1], "rb").read()
    print(f"provider={PROVIDER} model={LOCAL_MODEL if PROVIDER == 'local' else GROQ_MODEL}")
    warmup()
    t0 = time.perf_counter()
    out = transcribe(data)
    print(f"stt_ms={(time.perf_counter() - t0) * 1000:.0f}")
    print("TEXT:", out)
