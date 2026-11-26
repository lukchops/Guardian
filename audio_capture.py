"""Audio sources for the call pipeline (owner: B).

Both sources are iterables of 4 s chunks: 16 kHz mono 16-bit WAV bytes.
They share one interface so the fallback IS the real pipeline:

    src = LoopbackSource()            # or WavFileSource("fallback/call.wav")
    for wav_bytes in src: ...         # blocks ~4 s per chunk, ends on src.stop()
    src.set_muted(True/False)         # fallback: silences playback (live: no-op, use override.py)
    src.stop()

CLI test:
    python audio_capture.py live                     # play a YouTube video, see transcripts
    python audio_capture.py fallback [file.wav]
    python audio_capture.py convert memo.m4a [fallback/call.wav]   # phone recording -> 16 kHz WAV
"""
from __future__ import annotations

import logging
import queue
import threading
import time

import numpy as np
from scipy.signal import resample_poly

from stt import SAMPLE_RATE, float_to_wav_bytes, wav_bytes_to_float

log = logging.getLogger("audio")

CHUNK_SECONDS = 4.0
CHUNK_SAMPLES = int(CHUNK_SECONDS * SAMPLE_RATE)
PLAYBACK_RATE = 48000  # every Windows output device accepts this


CUT_SEARCH = int(0.8 * SAMPLE_RATE)  # look this far back from the 4 s mark for a pause
_FRAME = int(0.025 * SAMPLE_RATE)


def quiet_cut(audio: np.ndarray, target: int) -> int:
    """Index near `target` (at most CUT_SEARCH earlier) where the audio is quietest,
    so chunk boundaries fall between words instead of through them."""
    end = min(target, len(audio))
    start = max(0, end - CUT_SEARCH)
    seg = audio[start:end]
    if len(seg) < 2 * _FRAME:
        return end
    n = len(seg) // _FRAME
    energy = (seg[: n * _FRAME].reshape(n, _FRAME) ** 2).mean(axis=1)
    return start + int(np.argmin(energy)) * _FRAME + _FRAME // 2


def _resample(audio: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    if src_rate == dst_rate:
        return audio.astype(np.float32)
    g = np.gcd(src_rate, dst_rate)
    return resample_poly(audio, dst_rate // g, src_rate // g).astype(np.float32)


class WavFileSource:
    """Plays a WAV aloud (so the room hears the 'call') and yields it in real-time 4 s chunks."""

    def __init__(self, path: str, play: bool = True):
        self.path = path
        self.play = play
        self._stop = threading.Event()
        self._muted = False
        self._pos = 0  # playback position in PLAYBACK_RATE samples
        self._stream = None

    def set_muted(self, muted: bool) -> None:
        self._muted = muted

    def stop(self) -> None:
        self._stop.set()

    def _start_playback(self, audio16: np.ndarray) -> bool:
        if not self.play:
            return False
        try:
            import sounddevice as sd

            out = _resample(audio16, SAMPLE_RATE, PLAYBACK_RATE)

            def callback(outdata, frames, _time, _status):
                start = self._pos
                block = out[start:start + frames]
                self._pos = start + frames
                outdata.fill(0)
                if not self._muted and len(block):
                    outdata[: len(block), 0] = block

            self._stream = sd.OutputStream(samplerate=PLAYBACK_RATE, channels=1,
                                           dtype="float32", callback=callback)
            self._stream.start()
            return True
        except Exception:
            log.exception("playback failed, continuing silently")
            return False

    def __iter__(self):
        with open(self.path, "rb") as f:
            audio = wav_bytes_to_float(f.read())
        # chunk boundaries ~every 4 s, nudged back to the nearest pause
        bounds = [0]
        while len(audio) - bounds[-1] > CHUNK_SAMPLES + CUT_SEARCH // 2:
            bounds.append(quiet_cut(audio, bounds[-1] + CHUNK_SAMPLES))
        bounds.append(len(audio))
        playing = self._start_playback(audio)
        t0 = time.monotonic()
        try:
            for a, b in zip(bounds, bounds[1:]):
                # wait until this chunk has actually been "heard"
                target = b / SAMPLE_RATE
                while not self._stop.is_set():
                    elapsed = (self._pos / PLAYBACK_RATE) if playing else (time.monotonic() - t0)
                    if elapsed >= target:
                        break
                    time.sleep(0.05)
                if self._stop.is_set():
                    return
                yield float_to_wav_bytes(audio[a:b])
        finally:
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass


class LoopbackSource:
    """WASAPI loopback of the default output device -> 4 s 16 kHz mono chunks.

    Loopback delivers no data while nothing is playing, so chunks are cut by the clock and
    padded with silence instead of waiting for N frames.
    """

    def __init__(self):
        self._stop = threading.Event()
        self._q: queue.Queue[bytes] = queue.Queue()
        self.device_name = None

    def set_muted(self, muted: bool) -> None:  # live mute is done by override.py
        pass

    def stop(self) -> None:
        self._stop.set()

    @staticmethod
    def _find_device(p):
        import pyaudiowpatch as pyaudio

        wasapi = p.get_host_api_info_by_type(pyaudio.paWASAPI)
        speakers = p.get_device_info_by_index(wasapi["defaultOutputDevice"])
        if speakers.get("isLoopbackDevice"):
            return speakers
        for dev in p.get_loopback_device_info_generator():
            if speakers["name"] in dev["name"]:
                return dev
        raise RuntimeError(f"no loopback device for {speakers['name']!r}")

    def __iter__(self):
        import pyaudiowpatch as pyaudio

        p = pyaudio.PyAudio()
        stream = None
        try:
            dev = self._find_device(p)
            rate = int(dev["defaultSampleRate"])
            channels = max(1, int(dev["maxInputChannels"]))
            self.device_name = dev["name"]
            log.info("loopback on %r (%d Hz, %d ch)", dev["name"], rate, channels)

            def callback(in_data, _frames, _time, _status):
                self._q.put(in_data)
                return (None, pyaudio.paContinue)

            stream = p.open(format=pyaudio.paInt16, channels=channels, rate=rate, input=True,
                            input_device_index=dev["index"], frames_per_buffer=1024,
                            stream_callback=callback)
            stream.start_stream()

            buf = np.zeros(0, dtype=np.float32)
            deadline = time.monotonic() + CHUNK_SECONDS
            while not self._stop.is_set():
                try:
                    data = self._q.get(timeout=max(0.0, min(0.1, deadline - time.monotonic())))
                    pcm = np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0
                    if channels > 1:
                        pcm = pcm.reshape(-1, channels).mean(axis=1)
                    buf = np.concatenate([buf, _resample(pcm, rate, SAMPLE_RATE)])
                except queue.Empty:
                    pass
                if time.monotonic() >= deadline:
                    deadline += CHUNK_SECONDS
                    if len(buf) < CHUNK_SAMPLES:
                        buf = np.concatenate([buf, np.zeros(CHUNK_SAMPLES - len(buf), np.float32)])
                    cut = quiet_cut(buf, CHUNK_SAMPLES)  # leftover goes into the next chunk
                    chunk, buf = buf[:cut], buf[cut:]
                    yield float_to_wav_bytes(chunk)
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            p.terminate()


if __name__ == "__main__":
    import sys

    import stt

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("stt").setLevel(logging.WARNING)  # the loop below prints each chunk
    mode = sys.argv[1] if len(sys.argv) > 1 else "live"
    if mode == "convert":  # python audio_capture.py convert memo.m4a fallback/call.wav
        from pathlib import Path

        import av  # installed with faster-whisper; decodes m4a/mp3/ogg/wav

        src_path, dst_path = sys.argv[2], (sys.argv[3] if len(sys.argv) > 3 else "fallback/call.wav")
        parts = []
        with av.open(src_path) as container:
            rs = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            for frame in container.decode(audio=0):
                parts += [f.to_ndarray().reshape(-1) for f in rs.resample(frame)]
            parts += [f.to_ndarray().reshape(-1) for f in rs.resample(None)]
        audio = np.concatenate(parts).astype(np.float32) / 32768.0
        peak = float(np.max(np.abs(audio))) or 1.0
        audio = audio * (0.9 / peak)  # normalise loudness
        Path(dst_path).parent.mkdir(parents=True, exist_ok=True)
        Path(dst_path).write_bytes(float_to_wav_bytes(audio))
        print(f"wrote {dst_path}: {len(audio) / SAMPLE_RATE:.1f}s, 16 kHz mono")
        sys.exit(0)
    src = WavFileSource(sys.argv[2] if len(sys.argv) > 2 else "fallback/call.wav") \
        if mode == "fallback" else LoopbackSource()
    from pathlib import Path

    log_dir = Path(__file__).resolve().parent / "logs"
    log_dir.mkdir(exist_ok=True)
    log_path = log_dir / f"{mode}_{time.strftime('%Y%m%d_%H%M%S')}.txt"
    stt.warmup()
    print(f"[{mode}] listening... Ctrl+C to stop   (saving to {log_path})")
    try:
        with open(log_path, "a", encoding="utf-8") as logf:
            for i, wav in enumerate(src):
                t = time.perf_counter()
                text = stt.transcribe(wav)
                line = (f"{time.strftime('%H:%M:%S')}  chunk {i:02d}  "
                        f"stt_ms={(time.perf_counter() - t) * 1000:4.0f}  {text or '(silence)'}")
                print(line, flush=True)
                logf.write(line + "\n")
                logf.flush()
    except KeyboardInterrupt:
        src.stop()
