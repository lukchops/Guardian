"""Native warning window shown over WhatsApp Desktop for suspicious / scam texts (owner: B).

    popup.show(verdict, contact_name="Marieke")   # thread-safe, returns immediately

One Tk root lives in its own thread; each call replaces the current popup. The window is
always on top and centred over the WhatsApp window (or the screen if WhatsApp isn't found).
Looks like A's web overlay: kicker, big reason, safe action, big buttons. No speech for texts.
"""
from __future__ import annotations

import ctypes
import logging
import os
import queue
import tempfile
import threading
import time

log = logging.getLogger("popup")

_q: queue.Queue = queue.Queue()
_thread: threading.Thread | None = None
_lock = threading.Lock()

# colours from A's style.css
THEMES = {
    "scam": {"bg": "#142038", "fg": "#ffffff", "sub": "#c9d4ea", "kicker": "#e0a526",
             "btn": "#e0a526", "btn_fg": "#142038", "btn2": "#24406e", "btn2_fg": "#ffffff",
             "kicker_text": "Guardian thinks this may be a scam"},
    "suspicious": {"bg": "#fff3d1", "fg": "#1d2433", "sub": "#4a3a12", "kicker": "#8a5a00",
                   "btn": "#24406e", "btn_fg": "#ffffff", "btn2": "#f0c75a", "btn2_fg": "#1d2433",
                   "kicker_text": "Worth a second look"},
}


def _whatsapp_rect():
    """(left, top, right, bottom) of the WhatsApp window, or None.

    Plain Win32 (EnumWindows + GetWindowRect): no COM, so it works from any thread.
    Picks the largest visible, non-minimised top-level window titled "WhatsApp".
    """
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        best = {"area": 0, "rect": None}

        @ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        def cb(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n == 0 or n > 64:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value.strip().lower() != "whatsapp":
                return True
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            area = (r.right - r.left) * (r.bottom - r.top)
            if area > best["area"] and r.right - r.left > 200 and r.bottom - r.top > 200:
                best.update(area=area, rect=(r.left, r.top, r.right, r.bottom))
            return True

        user32.EnumWindows(cb, 0)
        if best["rect"]:
            return best["rect"]
    except Exception:
        log.debug("win32 whatsapp rect lookup failed", exc_info=True)
    try:  # fallback: UI Automation
        import uiautomation as auto

        for w in auto.GetRootControl().GetChildren():
            if (w.Name or "").lower() == "whatsapp":
                r = w.BoundingRectangle
                if r.width() > 200 and r.height() > 200:
                    return r.left, r.top, r.right, r.bottom
    except Exception:
        log.debug("whatsapp rect lookup failed", exc_info=True)
    return None


def _ui_loop():
    import ctypes
    import tkinter as tk
    from tkinter import font as tkfont

    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # crisp text on scaled displays
    except Exception:
        pass
    try:  # COM for uiautomation on this thread
        import comtypes

        comtypes.CoInitialize()
    except Exception:
        pass

    root = tk.Tk()
    root.withdraw()
    current = {"win": None}

    def close():
        if current["win"] is not None:
            try:
                current["win"].destroy()
            except Exception:
                pass
            current["win"] = None

    def build(item):
        verdict, contact_name, opts = item
        risk = verdict.get("risk", "suspicious")
        th = dict(THEMES.get(risk, THEMES["suspicious"]))
        if opts.get("kicker"):
            th["kicker_text"] = opts["kicker"]
        close()
        win = tk.Toplevel(root)
        current["win"] = win
        win.overrideredirect(True)           # no title bar: looks like a phone overlay
        win.attributes("-topmost", True)
        win.configure(bg=th["bg"], highlightthickness=3,
                      highlightbackground=th["kicker"], highlightcolor=th["kicker"])

        rect = _whatsapp_rect()
        log.info("popup over %s", f"WhatsApp window {rect}" if rect else "left half (WhatsApp not found)")
        if rect:
            left, top, right, bottom = rect
        else:
            left, top = 0, 0
            right, bottom = win.winfo_screenwidth() // 2, win.winfo_screenheight()
        width = max(420, min(640, int((right - left) * 0.85)))
        wrap = width - 64

        pad = tk.Frame(win, bg=th["bg"], padx=32, pady=28)
        pad.pack(fill="both", expand=True)
        f_kicker = tkfont.Font(family="Segoe UI", size=13, weight="bold")
        f_reason = tkfont.Font(family="Segoe UI", size=22, weight="bold")
        f_action = tkfont.Font(family="Segoe UI", size=16)
        f_btn = tkfont.Font(family="Segoe UI", size=15, weight="bold")

        tk.Label(pad, text=("⚠  " if risk == "scam" else "ⓘ  ") + th["kicker_text"],
                 bg=th["bg"], fg=th["kicker"], font=f_kicker, anchor="w").pack(fill="x")
        tk.Label(pad, text=verdict.get("reason_for_user") or "This message looks unusual.",
                 bg=th["bg"], fg=th["fg"], font=f_reason, wraplength=wrap, justify="left",
                 anchor="w").pack(fill="x", pady=(14, 10))
        if verdict.get("safe_action"):
            tk.Label(pad, text=verdict["safe_action"], bg=th["bg"], fg=th["sub"], font=f_action,
                     wraplength=wrap, justify="left", anchor="w").pack(fill="x", pady=(0, 20))

        def calling():
            for child in pad.winfo_children():
                child.destroy()
            tk.Label(pad, text=f"📞  Calling {contact_name} on her saved number…", bg=th["bg"],
                     fg=th["fg"], font=f_reason, wraplength=wrap, justify="left").pack(pady=30)
            win.after(2500, close)

        def button(text, bg, fg, cmd):
            b = tk.Button(pad, text=text, command=cmd, bg=bg, fg=fg, activebackground=bg,
                          activeforeground=fg, font=f_btn, relief="flat", bd=0, cursor="hand2",
                          padx=16, pady=14)
            b.pack(fill="x", pady=5)
            return b

        button(f"Call {contact_name} on her real number", th["btn"], th["btn_fg"], calling)
        button(opts.get("dismiss") or "OK, I won't reply", th["btn2"], th["btn2_fg"], close)

        win.update_idletasks()
        h = win.winfo_reqheight()
        x = left + ((right - left) - width) // 2
        y = top + max(40, ((bottom - top) - h) // 2)
        win.geometry(f"{width}x{h}+{x}+{y}")
        win.update_idletasks()
        win.lift()
        win.focus_force()

        def pin(w=win):
            # Force the position with Win32: when the server is started hidden, Windows'
            # startup show/position settings can override Tk's geometry (popup at 0,0).
            try:
                if not w.winfo_exists():
                    return
                user32 = ctypes.windll.user32
                hwnd = user32.GetAncestor(w.winfo_id(), 2) or w.winfo_id()  # GA_ROOT
                user32.ShowWindow(hwnd, 5)  # SW_SHOW
                user32.SetWindowPos(hwnd, -1, x, y, width, h, 0x0040)  # HWND_TOPMOST, SWP_SHOWWINDOW
                user32.SetForegroundWindow(hwnd)
            except Exception:
                log.debug("pin failed", exc_info=True)

        pin()
        win.after(80, pin)
        win.after(400, pin)
        log.info("popup placed at +%d+%d (%dx%d)", x, y, width, h)
        if risk != "scam":
            win.after(20000, lambda w=win: (w is current["win"]) and close())  # soft one fades out

    # ------------------------------------------------ incoming / in-call window (call style)
    CALL = {"bg": "#0b141a", "fg": "#e9edef", "sub": "#8696a0", "avatar": "#2a3942",
            "green": "#00a884", "red": "#ea0038", "warn": "#f15c6d", "amber": "#f0b429"}
    call = {"win": None, "body": None, "status": None, "timer": None, "start": None,
            "number": "", "on_hangup": None}

    def place(win, w, h):
        rect = _whatsapp_rect()
        if rect:
            left, top, right, bottom = rect
        else:
            left, top = 0, 0
            right, bottom = win.winfo_screenwidth() // 2, win.winfo_screenheight()
        x = left + ((right - left) - w) // 2
        y = top + max(40, ((bottom - top) - h) // 2)
        win.geometry(f"{w}x{h}+{x}+{y}")

        def pin():
            try:
                if not win.winfo_exists():
                    return
                user32 = ctypes.windll.user32
                hwnd = user32.GetAncestor(win.winfo_id(), 2) or win.winfo_id()
                user32.ShowWindow(hwnd, 5)
                user32.SetWindowPos(hwnd, -1, x, y, w, h, 0x0040)
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass

        pin()
        win.after(80, pin)
        win.after(400, pin)

    ICON = "Segoe MDL2 Assets"           # Windows' icon font
    PHONE, HANGUP, MIC, MORE = "", "", "", ""

    def pill(parent, w, h, color, text, cmd=None, fg="white", size=13, icon=None):
        """Rounded 'pill' button drawn on a canvas (the call screen's button style)."""
        c = tk.Canvas(parent, width=w, height=h, bg=CALL["bg"], highlightthickness=0,
                      cursor="hand2" if cmd else "arrow")
        r = h // 2
        c.create_oval(0, 0, h, h, fill=color, outline=color)
        c.create_oval(w - h, 0, w, h, fill=color, outline=color)
        c.create_rectangle(r, 0, w - r, h, fill=color, outline=color)
        if icon and text:  # icon + label, e.g. "📞 Accept"
            c.create_text(w // 2 - 44, h // 2 + 1, text=icon, fill=fg, font=(ICON, size))
            c.create_text(w // 2 + 14, h // 2, text=text, fill=fg, font=("Segoe UI Semibold", size))
        elif icon:
            c.create_text(w // 2, h // 2 + 1, text=icon, fill=fg, font=(ICON, size + 2))
        else:
            c.create_text(w // 2, h // 2, text=text, fill=fg, font=("Segoe UI Semibold", size))
        if cmd:
            c.bind("<Button-1>", lambda _e: cmd())
        return c

    def call_destroy():
        _ring(False)
        if call["timer"]:
            try:
                root.after_cancel(call["timer"])
            except Exception:
                pass
            call["timer"] = None
        if call["win"] is not None:
            try:
                call["win"].destroy()
            except Exception:
                pass
        call.update(win=None, body=None, status=None, start=None)

    W, H = 550, 560  # same proportions as the real call window

    def call_frame(number, subtitle):
        """Call screen skeleton: avatar, number, subtitle/status line, middle slot, bottom bar."""
        call_destroy()
        win = tk.Toplevel(root)
        win.overrideredirect(True)
        win.attributes("-topmost", True)
        win.configure(bg=CALL["bg"], highlightthickness=1, highlightbackground="#26343d")
        call.update(win=win, number=number)
        top = tk.Frame(win, bg=CALL["bg"])
        top.pack(fill="x", padx=18, pady=(14, 0))
        tk.Label(top, text="🔒 End-to-end encrypted", bg=CALL["bg"], fg=CALL["sub"],
                 font=("Segoe UI", 10)).pack()
        av = tk.Canvas(win, width=120, height=120, bg=CALL["bg"], highlightthickness=0)
        av.create_oval(2, 2, 118, 118, fill=CALL["avatar"], outline=CALL["avatar"])
        av.create_oval(42, 24, 78, 60, fill="#8696a0", outline="#8696a0")      # head
        av.create_oval(22, 66, 98, 140, fill="#8696a0", outline="#8696a0")     # shoulders
        av.pack(pady=(70, 14))
        tk.Label(win, text=number, bg=CALL["bg"], fg=CALL["fg"],
                 font=("Segoe UI", 21)).pack()
        status = tk.Label(win, text=subtitle, bg=CALL["bg"], fg=CALL["sub"],
                          font=("Segoe UI", 13), wraplength=460, justify="center")
        middle = tk.Frame(win, bg=CALL["bg"])   # waveform goes here once connected
        middle.pack(pady=(10, 0))
        status.pack(pady=(6, 0))
        bar = tk.Frame(win, bg=CALL["bg"])
        bar.pack(side="bottom", fill="x", padx=22, pady=(0, 18))
        call.update(body=bar, status=status, middle=middle)
        place(win, W, H)
        return win

    def ui_incoming(number, on_accept, on_decline):
        call_frame(number, "Voice call · Unknown number")

        def accept():
            _ring(False)
            on_accept()

        def decline():
            call_destroy()
            on_decline()

        mic = pill(call["win"], 48, 48, "#202c33", "", icon=MIC, size=13)
        mic.pack(side="bottom", pady=(0, 12))
        call["mic"] = mic
        bar = call["body"]
        pill(bar, 74, 50, "#202c33", "", icon=MORE, size=12).pack(side="left")
        pill(bar, 74, 50, CALL["red"], "", decline, icon=HANGUP, size=16).pack(side="right")
        pill(bar, 320, 50, "#21c063", "Accept", accept, fg="#0b141a", size=14,
             icon=PHONE).pack(side="right", padx=10)
        _ring(True)

    def ui_connected(on_hangup):
        if call["win"] is None:
            return
        _ring(False)
        call["on_hangup"] = on_hangup
        if call.get("mic") is not None:  # the incoming screen's mic button
            call["mic"].destroy()
            call["mic"] = None
        for child in call["body"].winfo_children():
            child.destroy()

        def hangup():
            call["status"]._locked = True
            call["status"].config(text="Call ended", fg=CALL["sub"])
            if call["on_hangup"]:
                call["on_hangup"]()
            root.after(1500, call_destroy)

        bar = call["body"]
        pill(bar, 70, 46, "#202c33", "", icon=MIC, size=13).pack(side="left")
        pill(bar, 90, 46, CALL["red"], "", hangup, icon=HANGUP, size=16).pack(side="right")

        # green audio waveform under the number, like the real call screen
        wave = tk.Canvas(call["middle"], width=90, height=22, bg=CALL["bg"], highlightthickness=0)
        wave.pack()
        bars = [wave.create_line(6 + i * 6, 11, 6 + i * 6, 11, fill="#21c063", width=3,
                                 capstyle="round") for i in range(14)]
        call["wave"] = (wave, bars)
        call["start"] = time.monotonic()

        def tick():
            if call["win"] is None or call["start"] is None:
                return
            s = int(time.monotonic() - call["start"])
            paused = getattr(call["status"], "_locked", False)
            if not paused:
                call["status"].config(text=f"{s // 60:02d}:{s % 60:02d}", fg=CALL["sub"])
            import random

            for i, b in enumerate(bars):
                amp = 1 if paused else random.randint(1, 9 if 3 < i < 10 else 5)
                x = 6 + i * 6
                wave.coords(b, x, 11 - amp, x, 11 + amp)
                wave.itemconfig(b, fill="#3b4a54" if paused else "#21c063")
            call["timer"] = root.after(140, tick)

        if call["timer"]:
            root.after_cancel(call["timer"])
        tick()

    def ui_status(text, alarm):
        if call["status"] is None:
            return
        call["status"]._locked = bool(text)
        if text:
            call["status"].config(text=text, fg=CALL["warn"] if alarm else CALL["green"])

    def ui_end(delay_ms):
        if call["status"] is not None:
            call["status"]._locked = True
            call["status"].config(text="Call ended", fg=CALL["sub"])
        _ring(False)
        root.after(delay_ms, call_destroy)

    _ui.update(incoming=ui_incoming, connected=ui_connected, status=ui_status, end=ui_end)

    def pump():
        try:
            while True:
                item = _q.get_nowait()
                if item is None:
                    root.destroy()
                    return
                try:
                    if isinstance(item, tuple) and item and item[0] == "__ui__":
                        _ui[item[1]](*item[2])
                    else:
                        build(item)
                except Exception:
                    log.exception("popup failed")
        except queue.Empty:
            pass
        root.after(100, pump)

    root.after(100, pump)
    root.mainloop()


def _ensure_ui() -> None:
    global _thread
    with _lock:
        if _thread is None or not _thread.is_alive():
            _thread = threading.Thread(target=_ui_loop, name="popup-ui", daemon=True)
            _thread.start()


def show(verdict: dict, contact_name: str = "Marieke", kicker: str | None = None,
         dismiss: str | None = None) -> None:
    """kicker / dismiss override the small top line and the second button's label."""
    _ensure_ui()
    _q.put((verdict, contact_name, {"kicker": kicker, "dismiss": dismiss}))


# ---------------------------------------------------------------- call window API (thread-safe)
_ui: dict = {}
_RING_PATH = os.path.join(tempfile.gettempdir(), "guardian_ring.wav")


def _make_ring() -> str:
    """Two-tone phone ring: ring-ring, pause (3 s loop)."""
    if not os.path.exists(_RING_PATH):
        import numpy as np

        from stt import float_to_wav_bytes

        sr = 16000

        def tone(sec):
            t = np.arange(int(sr * sec)) / sr
            return 0.25 * (np.sin(2 * np.pi * 440 * t) + np.sin(2 * np.pi * 480 * t))

        silence = lambda sec: np.zeros(int(sr * sec))  # noqa: E731
        loop = np.concatenate([tone(0.4), silence(0.2), tone(0.4), silence(2.0)])
        with open(_RING_PATH, "wb") as f:
            f.write(float_to_wav_bytes(loop.astype("float32"), sr))
    return _RING_PATH


def _ring(on: bool) -> None:
    import winsound

    try:
        if on:
            winsound.PlaySound(_make_ring(), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
        else:
            winsound.PlaySound(None, 0)
    except Exception:
        log.debug("ring failed", exc_info=True)


def _call_ui(name: str, *args) -> None:
    _ensure_ui()
    _q.put(("__ui__", name, args))


def incoming_call(number: str, on_accept, on_decline) -> None:
    """Show the incoming-call window over WhatsApp and ring. Callbacks run on the UI thread."""
    _call_ui("incoming", number, on_accept, on_decline)


def call_connected(on_hangup) -> None:
    _call_ui("connected", on_hangup)


def call_status(text: str, alarm: bool = False) -> None:
    """Replace the timer with a status line (e.g. 'Paused by Guardian'); '' = back to timer."""
    _call_ui("status", text, alarm)


def call_end(delay_ms: int = 2000) -> None:
    _call_ui("end", delay_ms)


if __name__ == "__main__":
    import sys
    import time

    logging.basicConfig(level=logging.INFO)
    risk = sys.argv[1] if len(sys.argv) > 1 else "scam"
    show({"risk": risk,
          "reason_for_user": "This message asks for €950 from a number that isn't Marieke's.",
          "safe_action": "Don't reply or pay. Call Marieke on her saved number first."})
    time.sleep(float(sys.argv[2]) if len(sys.argv) > 2 else 12)
