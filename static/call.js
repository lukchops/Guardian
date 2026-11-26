// call.js — call screen + live transcript (owner: B)
//
// Renders only inside #call-view and a transcript section inside #brain.
// Listens to the CustomEvents A's shared `ws` dispatches on window:
//   call_state, transcript, verdict, interrupt, reset   (detail = the WS event object)
// On a scam call it calls A's window.showInterrupt(detail).
//
// For A's overlay buttons:
//   window.callActions.hangUp()   -> POST /api/call/stop    ("Hang up", "Call Marieke")
//   window.callActions.resume()   -> POST /api/call/resume  ("Continue anyway")
(function () {
  "use strict";

  const DEFAULT_FROM = "+31698765432";
  const NUMBER_KEY = "guardian.call.from_number";

  // ------------------------------------------------------------------ styles (scoped, gc-)
  const css = `
  .gc { --gc-ok:#1f9d55; --gc-warn:#c98a00; --gc-bad:#d64545; --gc-muted:#8a94a0;
        --gc-bg:#0b141a; --gc-fg:#e9edef; --gc-chip:#3a1d1d;
        font-family: inherit; color: var(--gc-fg); }
  .gc-screen { background: var(--gc-bg); border-radius: 12px; padding: 20px 16px;
        display:flex; flex-direction:column; align-items:center; gap:10px; text-align:center; }
  .gc-avatar { width:72px; height:72px; border-radius:50%; background:#2a3942;
        display:flex; align-items:center; justify-content:center; font-size:34px; }
  .gc-number { font-size:22px; font-weight:600; letter-spacing:.5px; }
  .gc-unknown { font-size:13px; color:var(--gc-warn); }
  .gc-status { display:flex; align-items:center; gap:8px; font-size:14px; color:var(--gc-muted); }
  .gc-dot { width:9px; height:9px; border-radius:50%; background:var(--gc-muted); }
  .gc-dot.live { background:var(--gc-ok); animation: gc-pulse 1.4s infinite; }
  .gc-dot.bad { background:var(--gc-bad); }
  @keyframes gc-pulse { 0%{opacity:1} 50%{opacity:.25} 100%{opacity:1} }
  .gc-timer { font-variant-numeric: tabular-nums; font-size:15px; color:var(--gc-fg); }
  .gc-risk { font-size:12px; font-weight:700; padding:3px 10px; border-radius:999px;
        text-transform:uppercase; letter-spacing:.6px; background:#2a3942; color:var(--gc-muted); }
  .gc-risk.safe { background:rgba(31,157,85,.18); color:var(--gc-ok); }
  .gc-risk.suspicious { background:rgba(201,138,0,.2); color:#f0b429; }
  .gc-risk.scam { background:rgba(214,69,69,.22); color:#ff6b6b; }
  .gc-banner { display:none; width:100%; box-sizing:border-box; background:#f7d774; color:#3d2e00;
        border-radius:10px; padding:10px 12px; font-size:15px; line-height:1.35; text-align:left; }
  .gc-banner.show { display:block; }
  .gc-fallback-alert { display:none; width:100%; box-sizing:border-box; background:var(--gc-bad);
        color:#fff; border-radius:10px; padding:12px; font-size:18px; line-height:1.35; }
  .gc-fallback-alert.show { display:block; }
  .gc-ops { display:flex; flex-wrap:wrap; gap:6px; margin-top:10px; justify-content:center; }
  .gc-ops button, .gc-ops input { font: inherit; font-size:13px; border-radius:8px;
        border:1px solid #3b4a54; padding:6px 10px; background:#202c33; color:var(--gc-fg); }
  .gc-ops button { cursor:pointer; }
  .gc-ops button:hover { background:#2a3942; }
  .gc-ops button.gc-primary { background:#005c4b; border-color:#00a884; }
  .gc-ops input { width:130px; }
  .gc-ops .gc-err { flex-basis:100%; font-size:12px; color:#ff6b6b; min-height:1em; }
  .gc-ops-inline { display:contents; }
  .gc-ops-inline .gc-num { width:130px; cursor:text; }
  .gc-ops-inline .gc-err { font-size:12px; color:#d64545; }
  .gc-brain { margin-bottom:16px; }
  .gc-compact { margin-bottom:12px; }
  .gc-compact .gc-screen { flex-direction:row; flex-wrap:wrap; align-items:center; justify-content:flex-start;
        gap:8px 14px; padding:12px 14px; text-align:left; }
  .gc-compact .gc-avatar { width:40px; height:40px; font-size:20px; }
  .gc-compact .gc-number { font-size:18px; }
  .gc-compact .gc-banner, .gc-compact .gc-fallback-alert { flex-basis:100%; }
  #call-view .gc { height:100%; }
  #call-view .gc-screen { height:100%; box-sizing:border-box; justify-content:center; border-radius:0; }
  .gc-brain h3 { margin: 0 0 6px; font-size:14px; }
  .gc-transcript { max-height: 220px; overflow-y:auto; font-size:14px; line-height:1.45;
        padding:8px 10px; border-radius:8px; background: rgba(127,127,127,.08); min-height:3em; }
  .gc-transcript .gc-new { background: rgba(255,214,10,.28); border-radius:3px; }
  .gc-transcript .gc-empty { color: #8a94a0; font-style: italic; }
  .gc-chips { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
  .gc-chip { font-size:12px; padding:3px 9px; border-radius:999px; background:var(--gc-chip);
        color:#ff8a8a; border:1px solid rgba(255,107,107,.35); animation: gc-in .3s ease-out; }
  @keyframes gc-in { from { transform: scale(.7); opacity:0 } to { transform: scale(1); opacity:1 } }
  .gc-meta { font-size:12px; color:#8a94a0; margin-top:6px; }
  `;
  const style = document.createElement("style");
  style.textContent = css;
  document.head.appendChild(style);

  // ------------------------------------------------------------------ helpers
  function el(tag, cls, text) {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = text;
    return e;
  }
  function storedNumber() {
    try { return localStorage.getItem(NUMBER_KEY) || DEFAULT_FROM; } catch (_) { return DEFAULT_FROM; }
  }
  function saveNumber(v) {
    try { localStorage.setItem(NUMBER_KEY, v); } catch (_) { /* ignore */ }
  }
  function pretty(num) {
    // +31698765432 -> +31 6 98765432
    const m = /^\+31\s*6\s*(\d{8})$/.exec((num || "").replace(/\s+/g, ""));
    return m ? `+31 6 ${m[1]}` : num || "";
  }
  async function post(path) {
    errEl.textContent = "";
    try {
      const r = await fetch(path, { method: "POST" });
      const body = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(body.detail || `HTTP ${r.status}`);
      return body;
    } catch (e) {
      errEl.textContent = `Error: ${e.message}`;
      throw e;
    }
  }

  // ------------------------------------------------------------------ call view
  const view = document.getElementById("call-view") || document.body;
  const root = el("div", "gc");
  const screen = el("div", "gc-screen");
  const avatar = el("div", "gc-avatar", "👤");
  const numberEl = el("div", "gc-number", pretty(storedNumber()));
  const unknownEl = el("div", "gc-unknown", "Unknown number · not in your contacts");
  const status = el("div", "gc-status");
  const dot = el("span", "gc-dot");
  const statusText = el("span", "", "No call");
  status.append(dot, statusText);
  const timerEl = el("div", "gc-timer", "00:00");
  const riskEl = el("div", "gc-risk", "—");
  const banner = el("div", "gc-banner");
  const fallbackAlert = el("div", "gc-fallback-alert");
  screen.append(avatar, numberEl, unknownEl, status, timerEl, riskEl, banner, fallbackAlert);

  // Operator controls go in A's header bar (.operator) next to "Send scam text";
  // standalone (dev harness) they sit under the call screen.
  const opBar = document.querySelector(".operator");
  const ops = opBar ? el("span", "gc-ops-inline") : el("div", "gc-ops");
  const numInput = el("input");
  numInput.value = storedNumber();
  numInput.title = "Caller number (the scam phone)";
  numInput.addEventListener("change", () => {
    saveNumber(numInput.value.trim());
    numberEl.textContent = pretty(numInput.value.trim());
  });
  const btnWaText = el("button", opBar ? "op" : "gc-primary", "Send WhatsApp scam text");
  btnWaText.title = "Sends the scam text as a real WhatsApp message from the scam account";
  const btnLive = el("button", opBar ? "op" : "gc-primary", "Start live call");
  const btnFallback = el("button", opBar ? "op" : "", opBar ? "3 · Play scam call" : "Play fallback call");
  const btnStop = el("button", opBar ? "op" : "", "Stop call");
  const errEl = el(opBar ? "span" : "div", "gc-err");
  if (opBar) numInput.className = "op gc-num";
  // A's "Send scam text" button already sends via WhatsApp in no-phone mode, so btnWaText is
  // only shown when that header bar is missing (dev harness).
  // Header bar = the pitch: only the demo steps. The caller number comes from .env
  // (CALL_FROM_NUMBER) and a real WhatsApp call starts listening by itself.
  ops.append(...(opBar ? [btnFallback, btnStop, errEl]
                       : [btnWaText, numInput, btnLive, btnFallback, btnStop, errEl]));

  root.append(screen);
  if (opBar) {
    opBar.insertBefore(ops, document.getElementById("btn-reset") || opBar.firstChild);
  } else {
    root.append(ops);
  }

  // ------------------------------------------------------------------ brain section
  // Without the simulated phone (body.no-phone, real WhatsApp on the left half) the call card
  // lives in the AI brain panel, right under the risk meter, and only shows during a call.
  const noPhone = document.body.classList.contains("no-phone");
  const brain = document.getElementById("brain");
  const brainSec = el("section", "gc gc-brain");
  brainSec.style.color = "inherit";
  const brainTitle = el("h3", "", "Live call transcript");
  const transcriptEl = el("div", "gc-transcript");
  if (noPhone && brain) {
    root.classList.add("gc-compact");
    brainSec.append(root, brainTitle, transcriptEl);
    brainSec.hidden = true;  // shown on the first call_state
    const meter = document.getElementById("risk-meter");
    brain.insertBefore(brainSec, meter ? meter.nextSibling : brain.firstChild);
  } else {
    view.appendChild(root);
    brainSec.append(brainTitle, transcriptEl);
    // Red flags, risk meter, claim/number facts are rendered by chat.js for calls too.
    if (brain) brain.appendChild(brainSec);
  }

  // ------------------------------------------------------------------ state
  let timerId = null;
  let activeSince = null;

  function setStatus(text, dotClass) {
    statusText.textContent = text;
    dot.className = "gc-dot" + (dotClass ? " " + dotClass : "");
  }
  function startTimer() {
    if (timerId) return;
    activeSince = Date.now();
    timerId = setInterval(() => {
      const s = Math.floor((Date.now() - activeSince) / 1000);
      timerEl.textContent = `${String(Math.floor(s / 60)).padStart(2, "0")}:${String(s % 60).padStart(2, "0")}`;
    }, 500);
  }
  function stopTimer() {
    clearInterval(timerId);
    timerId = null;
  }
  function setRisk(risk) {
    riskEl.className = "gc-risk" + (risk ? " " + risk : "");
    riskEl.textContent = risk || "—";
  }
  function renderTranscript(full, chunk) {
    transcriptEl.textContent = "";
    if (!full) {
      transcriptEl.append(el("span", "gc-empty", "Waiting for speech…"));
      return;
    }
    const idx = chunk ? full.lastIndexOf(chunk) : -1;
    if (idx >= 0) {
      transcriptEl.append(document.createTextNode(full.slice(0, idx)));
      transcriptEl.append(el("span", "gc-new", chunk));
      transcriptEl.append(document.createTextNode(full.slice(idx + chunk.length)));
    } else {
      transcriptEl.textContent = full;
    }
    transcriptEl.scrollTop = transcriptEl.scrollHeight;
  }
  function clearAll() {
    stopTimer();
    timerEl.textContent = "00:00";
    setStatus("No call", "");
    setRisk(null);
    banner.className = "gc-banner";
    fallbackAlert.className = "gc-fallback-alert";
    transcriptEl.textContent = "";
    transcriptEl.append(el("span", "gc-empty", "No call yet."));
  }
  clearAll();

  // ------------------------------------------------------------------ WS events
  const d = (e) => e.detail || {};

  window.addEventListener("call_state", (e) => {
    const ev = d(e);
    brainSec.hidden = false;
    if (ev.from_number) numberEl.textContent = pretty(ev.from_number);
    switch (ev.state) {
      case "ringing":
        clearAll();
        if (ev.from_number) numberEl.textContent = pretty(ev.from_number);
        setStatus(ev.mode === "live" ? "Guardian is listening — waiting for the call…"
                                     : "Incoming call…", "live");
        renderTranscript("", "");
        break;
      case "active":
        setStatus("Guardian is listening", "live");
        startTimer();
        break;
      case "interrupted":
        setStatus("Call muted by Guardian", "bad");
        break;
      case "ended":
        setStatus("Call ended", "");
        stopTimer();
        break;
    }
  });

  window.addEventListener("transcript", (e) => {
    const ev = d(e);
    renderTranscript(ev.text || "", ev.chunk || "");
  });

  window.addEventListener("verdict", (e) => {
    const ev = d(e);
    if (ev.channel !== "call") return;
    const v = ev.verdict || {};
    setRisk(v.risk);
    if (v.risk === "suspicious") {
      banner.textContent = `⚠ Be careful: ${v.reason_for_user || "something about this call is unusual."}`;
      banner.className = "gc-banner show";
    } else {
      banner.className = "gc-banner";
    }
  });

  window.addEventListener("interrupt", (e) => {
    const ev = d(e);
    if (ev.channel !== "call") return;
    // chat.js already calls window.showInterrupt() for every interrupt event.
    if (typeof window.showInterrupt === "function") return;
    // A's overlay not loaded (standalone testing): show it inline and speak it.
    fallbackAlert.textContent = `${ev.reason_for_user} ${ev.safe_action}`;
    fallbackAlert.className = "gc-fallback-alert show";
    try {
      const u = new SpeechSynthesisUtterance(`${ev.reason_for_user} ${ev.safe_action}`);
      u.lang = "en-US";
      u.rate = 0.9;
      speechSynthesis.speak(u);
    } catch (_) { /* no speech */ }
  });

  window.addEventListener("reset", () => {
    clearAll();
    if (noPhone) brainSec.hidden = true;
  });

  // ------------------------------------------------------------------ operator buttons
  const num = () => encodeURIComponent(numInput.value.trim() || DEFAULT_FROM);
  btnLive.addEventListener("click", () => post(`/api/call/start?mode=live&from_number=${num()}`));
  btnFallback.addEventListener("click", () => post(`/api/call/start?mode=fallback&from_number=${num()}`));
  btnStop.addEventListener("click", () => post("/api/call/stop"));
  btnWaText.addEventListener("click", async () => {
    btnWaText.disabled = true;
    const label = btnWaText.textContent;
    btnWaText.textContent = "Sending…";
    try {
      await post("/api/wa/send-scam");
      btnWaText.textContent = "Sent ✓";
    } catch (_) {
      btnWaText.textContent = label;
    } finally {
      setTimeout(() => { btnWaText.textContent = label; btnWaText.disabled = false; }, 3000);
    }
  });

  // Default caller number = the scam phone (server .env CALL_FROM_NUMBER), unless edited here.
  fetch("/api/call/config").then((r) => r.json()).then((cfg) => {
    let edited = null;
    try { edited = localStorage.getItem(NUMBER_KEY); } catch (_) { /* ignore */ }
    if ((!edited || opBar) && cfg.from_number) {  // number box hidden in the header: always .env
      numInput.value = cfg.from_number;
      numberEl.textContent = pretty(cfg.from_number);
    }
    if (cfg.wa_sender_linked === false) btnWaText.title += " (not linked yet: run wa_sender.py setup)";
  }).catch(() => {});

  window.callActions = {
    hangUp: () => post("/api/call/stop"),
    resume: () => post("/api/call/resume").then((r) => {
      if (r && r.ok) setStatus("Guardian is listening (warning dismissed)", "live");
      return r;
    }),
    startLive: () => btnLive.click(),
    startFallback: () => btnFallback.click(),
  };
})();
