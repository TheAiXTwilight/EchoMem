"""Live diagnostics dashboard — ``GET /preview``.

A single self-contained HTML page (inline CSS/JS/SVG, zero external requests)
served from the same origin as the API, so it works even inside a sandboxed
iframe with no network access.

Its purpose is to make the WebSocket ``/listen`` contract *observable*: it
connects exactly like ``App.tsx`` does and renders the same six phases, so you
can watch a real interaction drive the orb without running the desktop app.

This is a dev/diagnostic tool. It is not part of the product UI and it does not
touch anything in ``frontend/``.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

logger = logging.getLogger("echomem.preview")

router = APIRouter(tags=["preview"])

PHASES = ("sleeping", "idle", "listening", "thinking", "speaking", "error")

_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>EchoMem — live backend</title>
<style>
  :root {
    --bg: #0a0b0f; --panel: #12141c; --line: #232733;
    --amber: #f59e2e; --amber-soft: #ffd78a; --mint: #4ade80;
    --red: #f87171; --dim: #7c8598; --text: #e6e9f0;
  }
  * { box-sizing: border-box; }
  body {
    margin: 0; background: var(--bg); color: var(--text);
    font: 14px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    padding: 24px; min-height: 100vh;
  }
  h1 { font-size: 15px; letter-spacing: .14em; text-transform: uppercase;
       color: var(--amber); margin: 0 0 4px; }
  .sub { color: var(--dim); font-size: 12px; margin-bottom: 20px; }
  .grid { display: grid; grid-template-columns: 300px 1fr; gap: 20px; align-items: start; }
  @media (max-width: 860px) { .grid { grid-template-columns: 1fr; } }
  .card { background: var(--panel); border: 1px solid var(--line);
          border-radius: 12px; padding: 18px; }
  .card h2 { font-size: 11px; letter-spacing: .14em; text-transform: uppercase;
             color: var(--dim); margin: 0 0 14px; font-weight: 600; }

  /* ---- orb ---- */
  .orb-wrap { display: flex; flex-direction: column; align-items: center; gap: 14px; }
  .orb { position: relative; width: 200px; height: 200px; display: grid; place-items: center; }
  .core {
    position: absolute; border-radius: 50%;
    background: radial-gradient(circle at 35% 32%, var(--amber-soft), var(--amber) 42%, #7a4a10 100%);
    filter: blur(0.4px); transition: opacity .35s ease;
  }
  .ring { position: absolute; border-radius: 50%; border: 1px solid rgba(245,158,46,.30); }
  .halo {
    position: absolute; border-radius: 50%;
    background: radial-gradient(circle, rgba(245,158,46,.34), transparent 68%);
  }
  .phase-label { font-size: 13px; letter-spacing: .18em; text-transform: uppercase;
                 color: var(--amber-soft); }
  .level-bar { width: 200px; height: 6px; background: #1b1e28; border-radius: 3px;
               overflow: hidden; border: 1px solid var(--line); }
  .level-fill { height: 100%; width: 0%;
                background: linear-gradient(90deg, var(--amber), var(--amber-soft));
                transition: width .06s linear; }
  .ws-state { font-size: 11px; color: var(--dim); }
  .ws-state.on { color: var(--mint); }
  .ws-state.off { color: var(--red); }

  /* ---- engines ---- */
  .engines { display: grid; gap: 8px; }
  .eng { display: grid; grid-template-columns: 78px 1fr auto; gap: 10px;
         align-items: center; padding: 8px 10px; background: #0e1017;
         border: 1px solid var(--line); border-radius: 8px; }
  .eng .name { color: var(--dim); font-size: 12px; }
  .eng .val { font-size: 12px; overflow: hidden; text-overflow: ellipsis; }
  .pill { font-size: 10px; padding: 2px 8px; border-radius: 99px; white-space: nowrap; }
  .pill.primary { background: rgba(74,222,128,.14); color: var(--mint);
                  border: 1px solid rgba(74,222,128,.35); }
  .pill.fallback { background: rgba(251,191,36,.14); color: #fbbf24;
                   border: 1px solid rgba(251,191,36,.35); }
  .pill.unavailable { background: rgba(248,113,113,.12); color: var(--red);
                      border: 1px solid rgba(248,113,113,.35); }

  /* ---- log ---- */
  .log { height: 168px; overflow-y: auto; font-size: 11.5px; line-height: 1.7; }
  .log div { border-bottom: 1px solid #171a23; padding: 2px 0; color: var(--dim); }
  .log .t { color: #4b5364; }
  .log .p { color: var(--amber-soft); }
  .log .w { color: var(--amber); }
  .log .e { color: var(--red); }

  /* ---- controls ---- */
  .controls { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 14px; }
  button, .ask-row input {
    background: #171a24; color: var(--text); border: 1px solid var(--line);
    border-radius: 8px; padding: 8px 12px; font: inherit; font-size: 12px;
  }
  button { cursor: pointer; }
  button:hover { border-color: var(--amber); color: var(--amber-soft); }
  .ask-row { display: flex; gap: 8px; margin-top: 10px; }
  .ask-row input { flex: 1; min-width: 0; }
  .stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(96px, 1fr)); gap: 10px; }
  .stat { background: #0e1017; border: 1px solid var(--line); border-radius: 8px; padding: 10px; }
  .stat .k { font-size: 10px; color: var(--dim); text-transform: uppercase; letter-spacing: .1em; }
  .stat .v { font-size: 18px; color: var(--amber-soft); margin-top: 2px; }
  a { color: var(--amber); }
</style>
</head>
<body>
<h1>EchoMem — live backend</h1>
<div class="sub">
  Same-origin diagnostics page. Connects to <code>/listen</code> exactly like
  <code>App.tsx</code> — this is the real WebSocket contract, rendered live.
  &nbsp;·&nbsp; <a href="/api/docs">OpenAPI</a> &nbsp;·&nbsp;
  <a href="/api/status">status JSON</a>
</div>

<div class="grid">
  <div class="card orb-wrap">
    <div class="orb" id="orb">
      <div class="halo" id="halo"></div>
      <div class="ring" id="ring1"></div>
      <div class="ring" id="ring2"></div>
      <div class="core" id="core"></div>
    </div>
    <div class="phase-label" id="phaseLabel">connecting…</div>
    <div class="level-bar"><div class="level-fill" id="levelFill"></div></div>
    <div class="ws-state off" id="wsState">websocket disconnected</div>
  </div>

  <div style="display:grid; gap:20px;">
    <div class="card">
      <h2>Local engines (no cloud)</h2>
      <div class="engines" id="engines"><div class="eng"><span class="name">…</span><span class="val">loading</span></div></div>
    </div>

    <div class="card">
      <h2>Memory</h2>
      <div class="stats" id="stats"></div>
    </div>

    <div class="card">
      <h2>Drive an interaction</h2>
      <div class="controls">
        <button data-act="wake">wake</button>
        <button data-act="ask">ask</button>
        <button data-act="say">say</button>
        <button data-act="tick">capture tick</button>
      </div>
      <div class="ask-row">
        <input id="askText" placeholder="What did I work on most recently?" />
        <button data-act="send">send</button>
      </div>
    </div>

    <div class="card">
      <h2>Event stream</h2>
      <div class="log" id="log"></div>
    </div>
  </div>
</div>

<script>
(function () {
  const $ = (id) => document.getElementById(id);
  const logEl = $("log"), levelFill = $("levelFill"), phaseLabel = $("phaseLabel");
  const core = $("core"), halo = $("halo"), ring1 = $("ring1"), ring2 = $("ring2");

  let phase = "sleeping", level = 0, targetSize = 96, shown = 96;

  function stamp() {
    const d = new Date();
    return d.toTimeString().slice(0, 8);
  }
  function log(msg, kind) {
    const div = document.createElement("div");
    div.innerHTML = '<span class="t">' + stamp() + '</span> <span class="' +
      (kind || "") + '">' + msg.replace(/</g, "&lt;") + "</span>";
    logEl.prepend(div);
    while (logEl.childElementCount > 120) logEl.lastChild.remove();
  }

  // ---------------------------------------------------------------- orb
  function render() {
    // size: grows with phase activity and audio level
    let base = 88;
    if (phase === "listening") base = 104 + Math.sin(Date.now() / 260) * 8;
    else if (phase === "thinking") base = 96 + Math.sin(Date.now() / 520) * 6;
    else if (phase === "speaking") base = 96 + level * 74;
    else if (phase === "error") base = 92 + Math.sin(Date.now() / 90) * 5;
    else if (phase === "sleeping") base = 74;
    else base = 92;
    targetSize = base;
    shown += (targetSize - shown) * 0.22;

    core.style.width = core.style.height = shown + "px";
    const glow = 0.22 + (phase === "speaking" ? level * 0.6 :
                 phase === "listening" ? 0.16 :
                 phase === "thinking" ? 0.12 :
                 phase === "error" ? 0.28 : 0.06);
    halo.style.width = halo.style.height = (shown * 2.1) + "px";
    halo.style.opacity = glow;
    ring1.style.width = ring1.style.height = (shown * 1.30) + "px";
    ring2.style.width = ring2.style.height = (shown * 1.62) + "px";
    ring2.style.opacity = 0.45 + (phase === "speaking" ? level * 0.5 : 0.15);
    core.style.opacity = phase === "error" ? 0.55 : 0.95;

    levelFill.style.width = Math.round(level * 100) + "%";
    requestAnimationFrame(render);
  }
  requestAnimationFrame(render);

  // ------------------------------------------------------------ websocket
  let socket = null, retries = 0;
  function connect() {
    const scheme = location.protocol === "https:" ? "wss" : "ws";
    socket = new WebSocket(scheme + "://" + location.host + "/listen");
    socket.onopen = () => {
      retries = 0;
      $("wsState").textContent = "websocket connected · " + location.host + "/listen";
      $("wsState").className = "ws-state on";
      log("connected to /listen", "p");
    };
    socket.onmessage = (ev) => {
      let msg;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      const t = msg.type;
      if (t === "wake" || t === "wake_detected") { log("◂ " + t + "  (orb reveals)", "p"); }
      else if (t === "audio_level") { level = Math.max(0, Math.min(1, msg.level || 0)); return; }
      else if (t === "ui_command") { log("◂ ui_command: " + msg.command, "w"); }
      else if (t === "hello") { log("◂ hello (phase=" + msg.phase + ")"); }
      else if (t === "notice") { log("◂ notice: " + msg.text, "w"); }
      else if (t === "capture") { log("◂ capture: stored=" + msg.stored + " app=" + (msg.app || "?")); }
      else if (t === "pong") { return; }
      else if (t) { log("◂ " + t); }

      const next = msg.phase || msg.state;
      if (next) {
        phase = next;
        if (phase !== "speaking") level = 0;
        phaseLabel.textContent = phase;
        log("phase → " + phase, "p");
      }
    };
    socket.onclose = () => {
      $("wsState").textContent = "websocket disconnected — retrying";
      $("wsState").className = "ws-state off";
      retries++;
      setTimeout(connect, Math.min(8000, 1200 * retries));
    };
    socket.onerror = () => { try { socket.close(); } catch (e) {} };
  }
  connect();

  // --------------------------------------------------------------- engines
  async function refresh() {
    try {
      const r = await fetch("/api/models/status");
      const d = await r.json();
      const el = $("engines");
      el.innerHTML = "";
      for (const [name, info] of Object.entries(d.components || {})) {
        const row = document.createElement("div");
        row.className = "eng";
        row.innerHTML =
          '<span class="name">' + name + '</span>' +
          '<span class="val">' + (info.engine || "—") + " · " + (info.detail || "") + '</span>' +
          '<span class="pill ' + (info.mode || "unavailable") + '">' + (info.mode || "?") + '</span>';
        el.appendChild(row);
      }
    } catch (e) { /* keep last good render */ }

    try {
      const r2 = await fetch("/api/memory/stats");
      const s = await r2.json();
      const cells = [
        ["stored", s.stored], ["dropped", s.dropped],
        ["sensitive", s.sensitive], ["vectors", s.vector_rows]
      ];
      $("stats").innerHTML = cells.map(([k, v]) =>
        '<div class="stat"><div class="k">' + k + '</div><div class="v">' + (v ?? 0) + '</div></div>'
      ).join("");
    } catch (e) {}
  }
  refresh();
  setInterval(refresh, 6000);

  // -------------------------------------------------------------- controls
  async function post(path, body) {
    try {
      const r = await fetch(path, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {})
      });
      const d = await r.json().catch(() => ({}));
      log("▸ " + path + " → " + r.status + (d.detail ? " " + d.detail : ""), r.ok ? "" : "e");
    } catch (e) { log("▸ " + path + " failed: " + e, "e"); }
  }
  document.querySelectorAll("button[data-act]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const act = btn.dataset.act;
      const text = $("askText").value.trim();
      if (act === "wake") post("/api/assistant/wake", { reason: "preview" });
      else if (act === "ask" || act === "send")
        post("/api/assistant/ask", { text: text || "What did I work on most recently?" });
      else if (act === "say")
        post("/api/assistant/say", { text: text || "EchoMem is running locally." });
      else if (act === "tick") post("/api/capture/tick?force=true", {});
    });
  });
  $("askText").addEventListener("keydown", (e) => {
    if (e.key === "Enter") document.querySelector('button[data-act="send"]').click();
  });
})();
</script>
</body>
</html>
"""


@router.get("/preview", response_class=HTMLResponse, include_in_schema=False)
async def preview() -> HTMLResponse:
    """Serve the self-contained live dashboard."""
    return HTMLResponse(content=_HTML, headers={"Cache-Control": "no-store"})


