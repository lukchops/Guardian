/* Guardian — chat, brain, guardian panel, shared overlay (owner: A).
 * Every WS event is re-dispatched as  window CustomEvent(type, {detail: event}).
 * B's call.js listens to those and calls window.showInterrupt(...) if needed.
 */
(() => {
  "use strict";

  const $ = (id) => document.getElementById(id);
  const state = {
    family: { user: { language: "en" }, contacts: [] },
    bubbles: new Map(),          // msg_id -> bubble element
    lastInterruptKey: null,
    lastInterruptAt: 0,
  };

  // ---------------- family / language ----------------
  const VOICE_LANG = { en: "en-US", nl: "nl-NL" };
  const T = {
    en: {
      checking: "Guardian is checking…", checked: "Checked by Guardian",
      careful: "Worth a second look", hidden: "Guardian thinks this may be a scam.",
      showAnyway: "Show anyway", del: "Delete message", hangUp: "Hang up",
      cont: "Continue anyway", callReal: (n, p) => `Call ${n} on ${p} real number`,
      callFamily: "Call family on their saved number", calling: (n, num) => `Calling ${n} on ${num}…`,
      deleted: "Message deleted.", quiet: "All quiet. Mum is fine.",
    },
    nl: {
      checking: "Guardian controleert…", checked: "Gecontroleerd door Guardian",
      careful: "Even goed kijken", hidden: "Guardian denkt dat dit oplichting kan zijn.",
      showAnyway: "Toch tonen", del: "Bericht verwijderen", hangUp: "Ophangen",
      cont: "Toch doorgaan", callReal: (n) => `Bel ${n} op het echte nummer`,
      callFamily: "Bel familie op het bekende nummer", calling: (n, num) => `${n} wordt gebeld op ${num}…`,
      deleted: "Bericht verwijderd.", quiet: "Alles rustig. Mam is in orde.",
    },
  };
  const lang = () => state.family.user?.language || "en";
  const t = () => T[lang()] || T.en;

  const PRONOUN = { daughter: "her", granddaughter: "her", mother: "her", sister: "her",
                    son: "his", grandson: "his", father: "his", brother: "his" };

  function contactByNumber(num) {
    const norm = (s) => String(s || "").replace(/[\s\-().]/g, "").toLowerCase();
    return state.family.contacts?.find((c) => norm(c.phone) === norm(num));
  }
  function contactByName(name) {
    return state.family.contacts?.find((c) => c.name === name);
  }
  const displayName = (num) => contactByNumber(num)?.name || num;

  fetch("/api/family").then((r) => r.json()).then((f) => { state.family = f; }).catch(() => {});

  // ---------------- WebSocket (shared) ----------------
  function connect() {
    const ws = new WebSocket(`${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/ws`);
    window.ws = ws;
    ws.onopen = () => setStatus(true);
    ws.onclose = () => { setStatus(false); setTimeout(connect, 1000); };
    ws.onmessage = (e) => {
      let ev;
      try { ev = JSON.parse(e.data); } catch { return; }
      if (!ev || !ev.type) return;
      window.dispatchEvent(new CustomEvent(ev.type, { detail: ev }));
    };
  }
  function setStatus(on) {
    const el = $("ws-status");
    el.textContent = on ? "● live" : "● offline";
    el.classList.toggle("on", on);
  }
  connect();

  // ---------------- helpers ----------------
  const fmtTime = (ts) => new Date((ts || Date.now() / 1000) * 1000)
    .toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }
  function toast(msg) {
    const n = $("toast");
    n.textContent = msg;
    n.hidden = false;
    clearTimeout(toast._t);
    toast._t = setTimeout(() => { n.hidden = true; }, 3500);
  }
  function showTab(id) {
    document.querySelectorAll(".tab").forEach((b) => b.classList.toggle("active", b.dataset.tab === id));
    document.querySelectorAll(".view").forEach((v) => v.classList.toggle("active", v.id === id));
  }
  window.showTab = showTab;
  document.querySelectorAll(".tab").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));

  setInterval(() => { $("clock").textContent = fmtTime(); }, 10000);
  $("clock").textContent = fmtTime();

  // ---------------- chat bubbles ----------------
  window.addEventListener("message_received", ({ detail }) => {
    $("chat-empty")?.remove();
    const b = el("div", "bubble pending");
    b.dataset.msgId = detail.msg_id;
    const head = el("div", "bubble-from", displayName(detail.from_number));
    const known = contactByNumber(detail.from_number);
    if (!known) head.appendChild(el("span", "bubble-unknown", " · unknown number"));
    b.appendChild(head);
    b.appendChild(el("div", "bubble-text", detail.content));
    const meta = el("div", "bubble-meta");
    meta.appendChild(el("span", "bubble-status", t().checking));
    meta.appendChild(el("span", "bubble-time", fmtTime(detail.ts)));
    b.appendChild(meta);
    $("chat-feed").appendChild(b);
    b.scrollIntoView({ behavior: "smooth", block: "end" });
    state.bubbles.set(detail.msg_id, b);
    showTab("chat-view");
    resetBrain(detail.from_number, "message");
  });

  function decorateBubble(b, v) {
    b.classList.remove("pending");
    b.classList.add(`risk-${v.risk}`);
    const status = b.querySelector(".bubble-status");
    b.querySelector(".bubble-banner")?.remove();
    if (v.risk === "safe") {
      status.textContent = `✓ ${t().checked}`;
    } else if (v.risk === "suspicious") {
      status.textContent = "";
      const banner = el("div", "bubble-banner banner-suspicious");
      banner.appendChild(el("strong", null, `${t().careful}: `));
      banner.appendChild(document.createTextNode(v.reason_for_user));
      b.insertBefore(banner, b.querySelector(".bubble-text"));
    } else if (v.risk === "scam") {
      status.textContent = "";
      b.classList.add("concealed");
      const banner = el("div", "bubble-banner banner-scam");
      banner.appendChild(el("span", null, t().hidden + " "));
      const show = el("button", "link-btn", t().showAnyway);
      show.addEventListener("click", () => b.classList.remove("concealed"));
      banner.appendChild(show);
      b.insertBefore(banner, b.querySelector(".bubble-text"));
    }
  }

  // ---------------- brain panel ----------------
  function resetBrain(from, channel) {
    $("risk-meter").dataset.risk = "checking";
    $("f-channel").textContent = channel;
    $("f-from").textContent = displayName(from) + (contactByNumber(from) ? "" : " (unknown)");
    $("f-claim").textContent = "…";
    $("f-match").textContent = "…";
    $("f-latency").textContent = "…";
    $("chips").innerHTML = '<span class="muted">Analysing…</span>';
    $("brain-reason").textContent = "…";
    $("brain-action").textContent = "";
    $("brain-assessment").textContent = "…";
  }

  function renderVerdict(channel, from, v) {
    $("risk-meter").dataset.risk = v.risk;
    $("f-channel").textContent = channel;
    $("f-from").textContent = displayName(from) + (contactByNumber(from) ? "" : " (unknown)");
    $("f-claim").textContent = v.claimed_identity || "—";
    const m = $("f-match");
    m.className = "";
    if (v.number_matches_claim === true) { m.textContent = "Yes — saved number"; m.classList.add("ok"); }
    else if (v.number_matches_claim === false) { m.textContent = "No — not the saved number"; m.classList.add("bad"); }
    else m.textContent = "—";
    $("f-latency").textContent = `${(v.latency_ms / 1000).toFixed(1)} s`;
    const chips = $("chips");
    chips.innerHTML = "";
    if (!v.red_flags?.length) chips.appendChild(el("span", "muted", "None"));
    (v.red_flags || []).forEach((f, i) => {
      const c = el("span", `chip chip-${v.risk}`, f);
      c.style.animationDelay = `${i * 220}ms`;
      chips.appendChild(c);
    });
    $("brain-reason").textContent = v.reason_for_user || "—";
    $("brain-action").textContent = v.risk === "safe" ? "" : v.safe_action || "";
    $("brain-assessment").textContent = v.assessment || "—";
  }

  window.addEventListener("verdict", ({ detail }) => {
    const v = detail.verdict || {};
    renderVerdict(detail.channel, detail.from_number, v);
    if (detail.channel === "message") {
      const b = state.bubbles.get(detail.msg_id);
      if (b) decorateBubble(b, v);
    }
  });

  // ---------------- guardian panel ----------------
  window.addEventListener("guardian_alert", ({ detail }) => {
    document.querySelector(".alerts-empty")?.remove();
    const li = el("li", "alert");
    li.appendChild(el("span", "alert-time", fmtTime(detail.ts)));
    li.appendChild(el("span", "alert-text", detail.text));
    $("alerts").prepend(li);
  });

  // ---------------- shared overlay + spoken warning ----------------
  function speak(text) {
    if (!("speechSynthesis" in window) || !text) return;
    try {
      speechSynthesis.cancel();
      const u = new SpeechSynthesisUtterance(text);
      u.lang = VOICE_LANG[lang()] || "en-US";
      const voice = speechSynthesis.getVoices().find((vv) => vv.lang === u.lang)
                 || speechSynthesis.getVoices().find((vv) => vv.lang?.startsWith(u.lang.slice(0, 2)));
      if (voice) u.voice = voice;
      u.rate = 0.92;
      u.pitch = 1.0;
      speechSynthesis.speak(u);
    } catch (e) { console.warn("speech failed", e); }
  }
  if ("speechSynthesis" in window) speechSynthesis.getVoices();   // warm up voice list

  function closeOverlay() {
    $("overlay").hidden = true;
    if ("speechSynthesis" in window) speechSynthesis.cancel();
  }

  function overlayAction(action, info) {
    window.dispatchEvent(new CustomEvent("overlay_action", { detail: { action, ...info } }));
  }

  /** Shared by messages and calls. Never blocks: "Show anyway"/"Continue anyway" always works. */
  window.showInterrupt = function showInterrupt(info) {
    const { reason_for_user, safe_action, contact_name, contact_phone, channel = "message" } = info || {};
    const key = `${channel}|${info?.msg_id ?? ""}|${reason_for_user}`;
    const now = Date.now();
    if (key === state.lastInterruptKey && now - state.lastInterruptAt < 15000) return;   // no double fire
    state.lastInterruptKey = key;
    state.lastInterruptAt = now;

    $("overlay-reason").textContent = reason_for_user || "";
    $("overlay-action").textContent = safe_action || "";

    const contact = contactByName(contact_name);
    const phone = contact_phone || contact?.phone;
    const callLabel = contact_name
      ? t().callReal(contact_name, PRONOUN[contact?.relation] || "their")
      : t().callFamily;

    const btns = $("overlay-buttons");
    btns.innerHTML = "";
    const add = (label, cls, fn) => {
      const b = el("button", `ov-btn ${cls}`, label);
      b.addEventListener("click", fn);
      btns.appendChild(b);
    };
    const callReal = () => {
      closeOverlay();
      toast(contact_name ? t().calling(contact_name, phone) : t().callFamily);
      overlayAction("call_real", info);
    };

    // B's call.js exposes window.callActions; fall back to the REST routes if it isn't loaded.
    const hangUpCall = () => (window.callActions?.hangUp
      ? window.callActions.hangUp()
      : fetch("/api/call/stop", { method: "POST" }).catch(() => {}));
    const resumeCall = () => (window.callActions?.resume
      ? window.callActions.resume()
      : fetch("/api/call/resume", { method: "POST" }).catch(() => {}));

    if (channel === "call") {
      add(t().hangUp, "ov-primary", () => {
        closeOverlay();
        overlayAction("hang_up", info);
        hangUpCall();
      });
      add(callLabel, "ov-secondary", () => { hangUpCall(); callReal(); });
      add(t().cont, "ov-quiet", () => { closeOverlay(); overlayAction("continue", info); resumeCall(); });
    } else {
      add(callLabel, "ov-primary", callReal);
      add(t().del, "ov-secondary", () => {
        closeOverlay();
        const b = state.bubbles.get(info?.msg_id);
        if (b) b.remove();
        toast(t().deleted);
        overlayAction("delete", info);
      });
      add(t().showAnyway, "ov-quiet", () => {
        closeOverlay();
        state.bubbles.get(info?.msg_id)?.classList.remove("concealed");
        overlayAction("show_anyway", info);
      });
    }

    if (channel === "call") showTab("call-view");
    $("overlay").hidden = false;
    btns.querySelector("button")?.focus();
    // Real WhatsApp mode: Python speaks over the call / shows a native popup, so stay quiet.
    if (info?.browser_speak !== false) speak(`${reason_for_user || ""} ${safe_action || ""}`.trim());
  };

  window.addEventListener("interrupt", ({ detail }) => window.showInterrupt(detail));

  // A call starting should bring the call screen forward (B renders inside it).
  window.addEventListener("call_state", ({ detail }) => {
    if (detail.state === "ringing" || detail.state === "active") showTab("call-view");
    if (detail.state === "active" || detail.state === "ringing") resetBrain(detail.from_number, "call");
  });

  // ---------------- reset ----------------
  window.addEventListener("reset", () => {
    closeOverlay();
    state.bubbles.clear();
    state.lastInterruptKey = null;
    $("chat-feed").innerHTML = '<div class="chat-empty" id="chat-empty">No new messages</div>';
    $("alerts").innerHTML = `<li class="muted alerts-empty">${t().quiet}</li>`;
    $("risk-meter").dataset.risk = "none";
    ["f-channel", "f-from", "f-claim", "f-match", "f-latency"].forEach((id) => { $(id).textContent = "—"; $(id).className = ""; });
    $("chips").innerHTML = '<span class="muted">Waiting for a message…</span>';
    $("brain-reason").textContent = "—";
    $("brain-action").textContent = "";
    $("brain-assessment").textContent = "—";
    showTab("chat-view");
  });

  // ---------------- operator + try-it ----------------
  async function post(url, body) {
    const r = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: body ? JSON.stringify(body) : undefined,
    });
    return r.json();
  }

  // no-phone mode: presets go out as REAL WhatsApp messages (scam account -> Grandma's WhatsApp
  // Desktop); the WhatsApp watcher then picks them up. Otherwise: simulated chat as before.
  const realWhatsApp = document.body.classList.contains("no-phone");
  document.querySelectorAll(".op[data-preset]").forEach((b) => b.addEventListener("click", async () => {
    b.disabled = true;
    const label = b.textContent;
    try {
      if (realWhatsApp) {
        b.textContent = "Sending…";
        const r = await post("/api/wa/send", { preset: b.dataset.preset });
        b.textContent = r && r.ok ? "Sent ✓" : "Failed";
        if (!(r && r.ok)) toast(`WhatsApp send failed: ${r?.detail || "unknown error"}`);
        await new Promise((res) => setTimeout(res, 2500));
      } else {
        await post("/api/demo/message", { preset: b.dataset.preset });
      }
    } finally { b.textContent = label; b.disabled = false; }
  }));
  $("btn-reset").addEventListener("click", () => post("/api/reset"));

  $("tryit-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = $("tryit-btn");
    const content = $("tryit-text").value.trim();
    if (!content) return;
    btn.disabled = true;
    btn.textContent = "Checking…";
    try {
      await post("/api/check", { channel: "message", from_number: $("tryit-from").value.trim(), content });
    } finally {
      btn.disabled = false;
      btn.textContent = "Check it";
    }
  });
})();
