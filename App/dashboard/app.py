"""Dashboard web app — robot camera, live event log, and a prompt console."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse

from . import bus

ROOT = Path(__file__).resolve().parent.parent
STATIC_DIR = Path(__file__).resolve().parent / "static"
ROBOT_IP = os.environ.get("ROBOT_IP", "192.168.4.1")
MJPEG_URL = f"http://{ROBOT_IP}:81/stream"

app = FastAPI(title="robot")

_dispatcher_lock = threading.Lock()
_dispatcher_proc: subprocess.Popen | None = None


@app.on_event("startup")
async def _startup() -> None:
    bus.attach_loop(asyncio.get_running_loop())
    # Reap any dispatcher orphaned by a previous dashboard run — otherwise it
    # keeps the robot locked and every new job cancels with lock_conflict.
    _reap_stale_dispatcher(reason="startup")
    bus.publish({"src": "dashboard", "kind": "started"})


PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>robot</title>
<style>
  :root { color-scheme: dark; --bg:#111; --bg2:#181818; --bg3:#1b1b1b; --line:#2a2a2a;
          --fg:#eee; --dim:#888; --accent:#4f9; --target:#fc6; }
  * { box-sizing: border-box; }
  body { margin:0; font:14px/1.45 ui-monospace, Menlo, Consolas, monospace;
         background:var(--bg); color:var(--fg); height:100vh; overflow:hidden;
         display:flex; }
  /* Default (landscape): camera left, side right. */
  #cam { flex:2; min-width:0; background:#000; display:flex; flex-direction:column;
         position:relative; }
  #side { flex:0 0 380px; min-width:0; display:flex; flex-direction:column;
          border-left:1px solid var(--line); }
  /* Vertical layout: camera on top, side below. Triggers on narrow/tall screens. */
  @media (max-aspect-ratio: 1/1), (max-width: 720px) {
    body { flex-direction: column; }
    #cam { flex:0 0 50vh; }
    #side { flex:1; border-left:none; border-top:1px solid var(--line); }
  }

  /* Camera frame: image fills the section (crop to fill, no letterbox);
     SVG overlay sits exactly on top. */
  #cam-frame { flex:1; min-height:0; position:relative; overflow:hidden;
               display:flex; align-items:center; justify-content:center; }
  #cam-frame img { width:100%; height:100%; object-fit:cover;
                   image-rendering:pixelated; display:block; }
  #cam-frame svg { position:absolute; inset:0; width:100%; height:100%;
                   pointer-events:none; }
  /* `vector-effect: non-scaling-stroke` keeps strokes a constant pixel width
     regardless of the viewBox scaling — was the source of ugly thick lines. */
  #cam-frame svg rect { fill:rgba(80,255,170,0.05); stroke:var(--accent);
                        stroke-width:1.2; vector-effect:non-scaling-stroke;
                        rx:0.4; ry:0.4; }
  #cam-frame svg rect.follow-target { stroke:var(--target);
                                       fill:rgba(255,200,100,0.08); stroke-width:1.5; }
  #cam-frame svg text { fill:var(--accent); font:600 2.4px ui-monospace,monospace;
                        paint-order:stroke; stroke:rgba(0,0,0,0.7); stroke-width:0.5; }
  #cam-frame svg text.follow-target { fill:var(--target); }
  /* 3D surface ring overlay: translucent WebGL canvas over the camera feed.
     Sits above the video (z:2) but below the YOLO box SVG (z:3). */
  #cam-frame #ring3d { position:absolute; inset:0; width:100%; height:100%;
                       pointer-events:none; z-index:2; }
  #cam-frame svg#overlay { z-index:3; }
  #cam-frame #dist-readout { position:absolute; left:50%; top:8px;
                        transform:translate(-50%,0); color:#cff;
                        background:rgba(0,20,30,0.6); padding:1px 6px; border-radius:3px;
                        font:600 11px ui-monospace,monospace; white-space:nowrap;
                        pointer-events:none; z-index:6; display:none; }
  #cam-frame #dist-readout.show { display:block; }

  /* Distance→color key for the 3D ring (red = near, green = far). */
  #cam-frame #dist-key { position:absolute; left:8px; bottom:8px; z-index:6;
                        background:rgba(0,0,0,0.6); border:1px solid var(--line);
                        border-radius:4px; padding:5px 7px; width:150px;
                        pointer-events:none; font:10px ui-monospace,monospace; }
  #cam-frame #dist-key .k-title { color:#9c9; text-transform:uppercase;
                        letter-spacing:0.5px; margin-bottom:3px; }
  #cam-frame #dist-key .k-bar { height:8px; border-radius:2px;
                        background:linear-gradient(90deg,
                          hsl(0,85%,50%), hsl(60,85%,50%), hsl(120,85%,45%)); }
  #cam-frame #dist-key .k-ticks { display:flex; justify-content:space-between;
                        color:#bcb; margin-top:2px; }

  /* Radar overlay: always visible in the corner of the camera frame. */
  #radar { position:absolute; right:8px; bottom:8px; width:220px; height:220px;
           background:rgba(0,0,0,0.65); border:1px solid var(--line);
           border-radius:50%; display:block; pointer-events:none; z-index:5; }
  #radar svg { width:100%; height:100%; display:block; }
  #radar svg .ring { fill:none; stroke:#264; stroke-width:0.6;
                     vector-effect:non-scaling-stroke; }
  #radar svg .axis { stroke:#264; stroke-width:0.4;
                     vector-effect:non-scaling-stroke; }
  #radar svg .tick { fill:#5a8; font:1.8px ui-monospace,monospace;
                     text-anchor:middle; }
  #radar svg .heading { stroke:#fc6; stroke-width:0.8;
                        vector-effect:non-scaling-stroke; opacity:0.9; }
  #radar svg .ping { fill:#4f9; stroke:none; }
  #radar .meta { position:absolute; left:6px; top:4px; color:#8c8;
                 font-size:10px; line-height:1.2; pointer-events:none; }

  /* Compact scene strip — no longer 30% of camera height. */
  #scene { padding:4px 10px; background:rgba(0,0,0,0.55);
           border-top:1px solid var(--line); display:flex; align-items:baseline;
           gap:8px; min-height:0; flex:0 0 auto; max-height:25%; overflow-y:auto; }
  #scene .label { color:var(--dim); font-size:10px; text-transform:uppercase;
                  letter-spacing:0.5px; flex:0 0 auto; }
  #scene .caption { color:#cde; flex:1; min-width:0; }
  #scene .stale { color:#666; }

  header { padding:6px 10px; background:var(--bg3); border-bottom:1px solid var(--line);
           display:flex; align-items:center; gap:10px; }
  header .title { color:#bbb; }
  header .status { color:var(--dim); margin-left:auto; }
  header button { background:transparent; color:var(--dim); border:1px solid var(--line);
                  padding:2px 8px; cursor:pointer; border-radius:3px; font:inherit;
                  font-size:11px; }
  header button:hover { background:var(--bg2); color:var(--fg); }

  #log { flex:1; overflow:auto; padding:6px 10px; user-select:text; cursor:text; }
  /* Make status/readout text easy to select & copy. */
  #log, #log *, #tools .readout, #tools .hint, #scene, .caption,
  .num, .cal-readout { user-select:text; -webkit-user-select:text; }
  .row { padding:3px 6px; border-bottom:1px solid #1d1d1d; }
  .ts  { color:#666; font-size:11px; margin-right:6px; }
  .kind{ display:inline-block; min-width:140px; color:#9cf; }
  .src-transport   .kind{ color:#fc6; }
  .src-skill       .kind{ color:#6f9; }
  .src-agent       .kind{ color:#f9f; }
  .src-perception  .kind{ color:#9ff; }
  .src-dashboard   .kind{ color:#888; }
  .row.thought     { background:#1a1228; }
  .row.thought pre { color:#dca6ff; font-style:italic; }
  .row.tool_call   { background:#0f1a22; }
  .row.tool_call pre { color:#9cf; }
  .row.tool_result pre { color:#9f9; }
  .row.final       { background:#0c2014; border-left:3px solid #6f9; }
  .row.final .summary { color:#bfb; margin-top:2px; }
  .row.handoff     { background:#241a0d; border-left:3px solid #c93; }
  .row.cancelled   { background:#2a1818; border-left:3px solid #c66; }
  pre { margin:2px 0 0 0; white-space:pre-wrap; word-break:break-word; color:#ccc; }

  /* CLI + autocomplete popup */
  #cli-wrap { position:relative; }
  #cli { display:flex; gap:6px; padding:8px 10px; background:var(--bg2);
         border-top:1px solid var(--line); }
  #cli input { flex:1; background:#0e0e0e; color:var(--fg);
               border:1px solid var(--line); padding:6px 8px;
               font:inherit; border-radius:3px; }
  #cli input:focus { outline:none; border-color:#4a8; }
  #cli button { background:#1b3322; color:#bfb; border:1px solid #2a4a35;
                padding:6px 12px; cursor:pointer; border-radius:3px; font:inherit; }
  #cli button:disabled { opacity:0.4; cursor:default; }
  #cli .fresh { background:#2a1c1c; color:#fbb; border-color:#4a2a2a; }
  #cli .cancel { background:#3a1818; color:#fbb; border-color:#5a2a2a; display:none; }
  #cli .cancel.show { display:inline-block; }
  #suggest { position:absolute; bottom:100%; left:10px; right:10px;
             background:#0d0d0d; border:1px solid var(--line);
             border-bottom:none; border-radius:4px 4px 0 0;
             max-height:240px; overflow-y:auto; display:none; }
  #suggest.show { display:block; }
  #suggest .sug { padding:5px 10px; cursor:pointer; display:flex;
                  align-items:baseline; gap:10px; border-bottom:1px solid #1a1a1a; }
  #suggest .sug:last-child { border-bottom:none; }
  #suggest .sug.selected, #suggest .sug:hover { background:#1a2a1a; }
  #suggest .sug .syntax { color:#bfb; flex:0 0 auto; min-width:200px; }
  #suggest .sug .summary { color:var(--dim); font-size:12px; }

  .badge { display:inline-block; padding:1px 6px; border-radius:3px;
           font-size:11px; margin-right:6px; }
  .badge.warm { background:#1d3a2a; color:#bfb; }
  .badge.cold { background:#3a2a1a; color:#fc9; }
  .badge.none { background:#2a2a2a; color:#aaa; }
  .badge.local { background:#1d3a2a; color:#bfb; }

  /* ── Adobe-style tools dock: one panel, collapsible sections ──────── */
  #tools { background:var(--bg2); border-bottom:1px solid var(--line);
           display:none; flex:0 1 auto; overflow-y:auto; }
  #tools.show { display:block; }
  #tools .section { border-bottom:1px solid var(--line); }
  #tools .section > summary { list-style:none; cursor:pointer; user-select:none;
        display:flex; align-items:center; gap:8px; padding:7px 10px;
        background:var(--bg3); color:var(--dim); font-size:11px;
        text-transform:uppercase; letter-spacing:0.5px; }
  #tools .section > summary::-webkit-details-marker { display:none; }
  #tools .section > summary::before { content:'\\25B8'; font-size:10px;
        color:var(--dim); transition:transform 120ms; display:inline-block; }
  #tools .section[open] > summary::before { transform:rotate(90deg); }
  #tools .section > summary:hover { background:#222; color:var(--fg); }
  #tools .section > summary .pill { margin-left:auto; font-size:10px;
        background:#0d2018; color:#bfb; padding:1px 6px; border-radius:8px;
        text-transform:none; letter-spacing:0; }
  #tools .body { padding:8px 10px; }
  #tools .row { display:flex; align-items:center; gap:8px; margin:4px 0; }
  #tools label { color:var(--dim); font-size:11px; flex:0 0 84px; }
  /* After Effects–style scrubbable number field: click to type, drag to scrub. */
  #tools input.scrub { flex:0 0 66px; background:#0e0e0e; color:var(--accent);
        border:1px solid var(--line); border-bottom:1px dashed #3a6a4a;
        padding:4px 6px; font:600 12px ui-monospace,monospace; text-align:right;
        border-radius:3px; cursor:ew-resize; user-select:none; -webkit-user-select:none; }
  #tools input.scrub:hover { border-color:#4a8; }
  #tools input.scrub.dragging { background:#12241a; border-color:var(--accent);
        box-shadow:0 0 0 1px var(--accent) inset; }
  #tools input.scrub:focus { outline:none; cursor:text; color:var(--fg);
        background:#0a0a0a; border-color:#4a8; border-bottom-style:solid; }
  #tools button.toggle { margin-left:auto; background:#1b2a3a; color:#bdf;
        border:1px solid #2a3a4a; }
  #tools button.toggle.on { background:#3a1818; color:#fbb; border-color:#7a3a3a;
        box-shadow:0 0 0 1px #a55 inset; }
  #tools .actions { display:flex; flex-wrap:wrap; gap:6px; margin-top:8px; }
  #tools button { background:#1b3322; color:#bfb; border:1px solid #2a4a35;
                  padding:5px 10px; cursor:pointer; border-radius:3px;
                  font:inherit; font-size:12px; }
  #tools button:hover { filter:brightness(1.25); }
  #tools button.cal  { background:#1b2a3a; color:#bdf; border-color:#2a3a4a; }
  #tools button.halt { background:#3a1818; color:#fbb; border-color:#5a2a2a; }
  #tools .hint { color:var(--dim); font-size:11px; margin-top:6px; }
  #tools .readout { color:#bdf; font:600 11px ui-monospace,monospace; margin:4px 0;
                    min-height:14px; }
  #tools select, #tools input[type=text] {
    flex:1; background:#0e0e0e; color:var(--fg); border:1px solid var(--line);
    padding:4px 6px; font:inherit; font-size:12px; border-radius:3px; min-width:0; }
  #tools select:focus, #tools input[type=text]:focus { outline:none; border-color:#4a8; }
  .dpad { display:grid; grid-template-columns:repeat(3, 52px);
          grid-template-rows:repeat(3, 40px); gap:4px; justify-content:center;
          margin:8px 0 4px 0; }
  .dpad button { background:#1b2a3a; color:#bdf; border:1px solid #2a3a4a;
                 border-radius:4px; font:600 17px ui-monospace,monospace;
                 cursor:pointer; user-select:none; touch-action:none;
                 transition:background 60ms; }
  .dpad button:hover { background:#243549; }
  .dpad button.active { background:#3a5a7a; color:#fff;
                        box-shadow:0 0 0 1px #6af inset; }
  .dpad button.halt { background:#3a1818; color:#fbb; border-color:#5a2a2a; }
  .dpad button.halt:hover { background:#4a2424; }
  #tools .actions button.cdrv { background:#2a3a1b; color:#dfb;
                                 border:1px solid #3a4a2a; border-radius:4px;
                                 font:600 12px ui-monospace,monospace;
                                 padding:6px 10px; cursor:pointer; user-select:none; }
  #tools .actions button.cdrv:hover { background:#36492a; }
  #tools .actions button.cdrv.active { background:#5a7a3a; color:#fff;
                                        box-shadow:0 0 0 1px #af6 inset; }
  #tools .actions button.cdrv.halt { background:#3a1818; color:#fbb;
                                      border-color:#5a2a2a; }
</style></head>
<body>
  <div id="cam">
    <div id="cam-frame">
      <img src="__MJPEG__" alt="robot camera" onerror="this.style.display='none'">
      <canvas id="ring3d"></canvas>
      <svg id="overlay" viewBox="0 0 100 100" preserveAspectRatio="none">
      </svg>
      <div id="dist-readout">— cm</div>
      <div id="dist-key">
        <div class="k-title">surface distance</div>
        <div class="k-bar"></div>
        <div class="k-ticks"><span id="k-near">near</span><span id="k-mid"></span><span id="k-far">far</span></div>
      </div>
      <div id="radar">
        <svg viewBox="-50 -50 100 100">
          <circle class="ring" r="48"/>
          <circle class="ring" r="36"/>
          <circle class="ring" r="24"/>
          <circle class="ring" r="12"/>
          <line class="axis" x1="-48" y1="0" x2="48" y2="0"/>
          <line class="axis" x1="0" y1="-48" x2="0" y2="48"/>
          <text class="tick" x="0" y="-49">F</text>
          <text class="tick" x="49" y="1.2">R</text>
          <text class="tick" x="0" y="49.5">B</text>
          <text class="tick" x="-49" y="1.2">L</text>
          <g id="radar-pings"></g>
          <line id="radar-heading" class="heading" x1="0" y1="0" x2="0" y2="-48"
                style="display:none"/>
        </svg>
        <div class="meta" id="radar-meta">sonar idle</div>
      </div>
    </div>
    <div id="scene">
      <div class="label">scene <span id="scene-age">—</span></div>
      <div class="caption" id="scene-text">(no caption yet — try /describe or run any tool that captions)</div>
    </div>
  </div>
  <div id="side">
    <header>
      <span class="title">events</span>
      <button id="clear" title="clear routine events but keep prompts/thoughts/results/errors">clear</button>
      <button id="clear-all" title="clear everything">clear all</button>
      <button id="tools-toggle" title="show / hide the tools panel">tools</button>
      <span class="status" id="status">connecting</span>
    </header>
    <div id="tools">

      <details class="section" id="sec-drive" open>
        <summary>drive <span class="pill" id="drive-status">idle</span></summary>
        <div class="body">
          <div class="row">
            <label for="d-speed">drive %</label>
            <input id="d-speed" class="scrub" data-min="10" data-max="100" data-step="1" data-fixed="0" value="60">
          </div>
          <div class="row">
            <label for="h-speed">head °/s</label>
            <input id="h-speed" class="scrub" data-min="20" data-max="200" data-step="5" data-fixed="0" value="80">
          </div>
          <div class="hint">WASD = drive · arrows = aim head · space = stop · c/home = center head</div>
        </div>
      </details>

      <details class="section" id="sec-sonar" open>
        <summary>sonar radar <span class="pill" id="sonar-status">idle</span></summary>
        <div class="body">
          <div class="row">
            <label for="s-spin">speed %</label>
            <input id="s-spin" class="scrub" data-min="55" data-max="100" data-step="1" data-fixed="0" value="60">
            <button id="s-live" type="button" class="toggle" title="passive sonar: stream distance + gyro heading while you drive (no spin)">◉ live</button>
          </div>
          <div class="row">
            <label for="s-len">turns</label>
            <select id="s-len">
              <option value="1">1 rev</option>
              <option value="2">2 revs</option>
              <option value="3">3 revs</option>
              <option value="5">5 revs</option>
              <option value="0" selected>∞ continuous</option>
            </select>
          </div>
          <div class="row">
            <label for="s-dir">spin</label>
            <select id="s-dir">
              <option value="cw" selected>↻ clockwise</option>
              <option value="ccw">↺ counter-cw</option>
            </select>
          </div>
          <div class="row">
            <label for="s-hz">ping Hz</label>
            <input id="s-hz" class="scrub" data-min="1" data-max="25" data-step="0.5" data-fixed="1" value="18">
          </div>
          <div class="actions">
            <button id="s-start" type="button">start scan</button>
            <button id="s-stop"  type="button" class="halt">stop</button>
            <button id="s-save"  type="button" title="persist these levels as default">save defaults</button>
          </div>
          <div class="readout" id="s-predict">—</div>
          <div class="hint" id="s-hint"><b>live</b> = constant distance + gyro-heading radar while you drive (no spin). <b>start scan</b> = autonomous 360° spin map. Head-only: <code>/sonar sweep</code>.</div>
        </div>
      </details>

      <details class="section" id="sec-aim">
        <summary>sensor aim <span class="pill" id="aim-pill">trim</span></summary>
        <div class="body">
          <div class="hint">The sonar rides the camera head, so servo-center doesn't point it straight ahead. Aim it forward, then save — scans start from here.</div>
          <div class="row">
            <label for="a-pan">pan ←→</label>
            <input id="a-pan" class="scrub" data-min="-90" data-max="90" data-step="1" data-fixed="0" value="0">
          </div>
          <div class="row">
            <label for="a-tilt">tilt ↕</label>
            <input id="a-tilt" class="scrub" data-min="-45" data-max="45" data-step="1" data-fixed="0" value="0">
          </div>
          <div class="actions">
            <button id="a-apply" type="button" class="cal">aim head</button>
            <button id="a-save"  type="button" class="cal">save as home</button>
          </div>
        </div>
      </details>

      <details class="section" id="sec-cal">
        <summary>calibrate <span class="pill" id="cal-pill">gyro · spin · dist</span></summary>
        <div class="body">
          <div class="readout" id="cal-readout">gyro: hold still · spin: measures °/s at each speed · distance: face a wall ≥1 m</div>
          <div class="actions">
            <button id="cal-gyro" type="button" class="cal">gyro drift</button>
            <button id="cal-spin" type="button" class="cal">spin profile</button>
            <button id="cal-dist" type="button" class="cal">drive distance</button>
          </div>
        </div>
      </details>

      <details class="section" id="sec-vision">
        <summary>vision <span class="pill">yolo · vlm</span></summary>
        <div class="body">
          <div class="actions">
            <button data-slash="/describe" type="button" class="cal">describe</button>
            <button data-slash="/watch 30" type="button" class="cal">watch 30s</button>
            <button data-slash="/follow 30" type="button" class="cal">follow</button>
          </div>
          <div class="actions">
            <button data-slash="/look left"    type="button">◀ look L</button>
            <button data-slash="/look forward" type="button">■ fwd</button>
            <button data-slash="/look right"   type="button">look R ▶</button>
          </div>
        </div>
      </details>

    </div>
    <div id="log"><div id="rows"></div></div>
    <div id="cli-wrap">
      <div id="suggest"></div>
      <form id="cli" autocomplete="off">
        <input id="prompt" type="text" placeholder="ask the robot... (press / for commands)" autofocus>
        <button id="send" type="submit">send</button>
        <button id="new"  type="button" class="fresh" title="discard cached session and start fresh">new</button>
        <button id="cancel" type="button" class="cancel" title="abort the in-flight command and stop the robot">cancel</button>
      </form>
    </div>
  </div>
<script src="/static/three.min.js"></script>
<script>
const rows = document.getElementById('rows');
const logEl = document.getElementById('log');
const status = document.getElementById('status');
const promptInput = document.getElementById('prompt');
const sendBtn = document.getElementById('send');
const newBtn = document.getElementById('new');
const cancelBtn = document.getElementById('cancel');
const cli = document.getElementById('cli');
const suggest = document.getElementById('suggest');
const clearBtn = document.getElementById('clear');
const clearAllBtn = document.getElementById('clear-all');

// ── slash-command autocomplete ────────────────────────────────────────
let COMMANDS = [];
let suggestIndex = -1;

fetch('/commands').then(r => r.json()).then(list => { COMMANDS = list || []; });

// Routine event kinds get dropped on smart clear. Keep prompts, thoughts,
// finals, errors, slash results, cancels.
const KEEP_KINDS = new Set([
  'prompt','thought','final','tool_call','tool_result',
  'slash_done','slash_error','slash_unknown',
  'follow_done','watch_done','error','cancelled','handoff_saved',
  'lock_conflict','vlm_caption','sonar_start','sonar_done','sonar_skip',
  'calibrate_start','calibrate_done','calibrate_error','calibrate_saved',
  'calibrate_progress','drive_transport_released',
]);

function refreshSuggestions() {
  const v = promptInput.value;
  if (!v.startsWith('/')) { suggest.classList.remove('show'); return; }
  const q = v.slice(1).split(/\\s+/)[0].toLowerCase();
  const matches = COMMANDS.filter(c => c.name.startsWith(q));
  if (!matches.length) { suggest.classList.remove('show'); return; }
  suggest.innerHTML = matches.map((c, i) =>
    `<div class="sug${i === 0 ? ' selected' : ''}" data-name="${c.name}">
       <span class="syntax">${c.syntax}</span>
       <span class="summary">${c.summary}</span>
     </div>`).join('');
  suggestIndex = 0;
  suggest.classList.add('show');
}

function moveSuggest(delta) {
  const items = suggest.querySelectorAll('.sug');
  if (!items.length) return;
  items[suggestIndex]?.classList.remove('selected');
  suggestIndex = (suggestIndex + delta + items.length) % items.length;
  items[suggestIndex].classList.add('selected');
  items[suggestIndex].scrollIntoView({block:'nearest'});
}

function acceptSuggest() {
  const items = suggest.querySelectorAll('.sug');
  if (!items.length || suggestIndex < 0) return false;
  const name = items[suggestIndex].dataset.name;
  promptInput.value = '/' + name + ' ';
  suggest.classList.remove('show');
  promptInput.focus();
  return true;
}

promptInput.addEventListener('input', refreshSuggestions);
promptInput.addEventListener('keydown', (e) => {
  if (!suggest.classList.contains('show')) return;
  if (e.key === 'ArrowDown') { e.preventDefault(); moveSuggest(1); }
  else if (e.key === 'ArrowUp') { e.preventDefault(); moveSuggest(-1); }
  else if (e.key === 'Tab') { if (acceptSuggest()) e.preventDefault(); }
  else if (e.key === 'Escape') { suggest.classList.remove('show'); }
});
suggest.addEventListener('click', (e) => {
  const t = e.target.closest('.sug');
  if (!t) return;
  promptInput.value = '/' + t.dataset.name + ' ';
  suggest.classList.remove('show');
  promptInput.focus();
});
document.addEventListener('click', (e) => {
  if (!e.target.closest('#cli-wrap')) suggest.classList.remove('show');
});

// ── clear log ─────────────────────────────────────────────────────────
clearBtn.addEventListener('click', () => {
  // Smart clear: keep only kinds in KEEP_KINDS.
  const toRemove = [];
  for (const row of rows.children) {
    const cls = row.className.split(' ');
    const isKept = cls.some(c => KEEP_KINDS.has(c));
    if (!isKept) toRemove.push(row);
  }
  toRemove.forEach(r => r.remove());
});
clearAllBtn.addEventListener('click', () => {
  rows.innerHTML = '';
});

let busy = false;
function setBusy(b) {
  busy = b;
  sendBtn.disabled = b; promptInput.disabled = b; newBtn.disabled = b;
  cancelBtn.classList.toggle('show', b);
  status.textContent = b ? 'thinking' : 'live';
}

cancelBtn.addEventListener('click', async () => {
  cancelBtn.disabled = true;
  try {
    await fetch('/cancel', {method: 'POST'});
  } catch (err) {
    appendLocal('cancel error: '+err.message);
  } finally {
    cancelBtn.disabled = false;
  }
});

cli.addEventListener('submit', async (e) => {
  e.preventDefault();
  await sendPrompt(false);
});
newBtn.addEventListener('click', async () => {
  await sendPrompt(true);
});

async function sendPrompt(fresh) {
  const text = promptInput.value.trim();
  if (!text || busy) return;
  setBusy(true);
  promptInput.value = '';
  try {
    const r = await fetch('/prompt', {
      method: 'POST',
      headers: {'content-type': 'application/json'},
      body: JSON.stringify({prompt: text, fresh: !!fresh}),
    });
    if (!r.ok) throw new Error('HTTP '+r.status);
  } catch (err) {
    appendLocal('error: '+err.message);
    setBusy(false);
  }
}

function appendLocal(text) {
  const row = document.createElement('div');
  row.className = 'row src-dashboard';
  row.textContent = text;
  rows.appendChild(row);
  logEl.scrollTop = rows.scrollHeight;
}

// ── camera overlay (YOLO bounding boxes) ──────────────────────────────
const overlay = document.getElementById('overlay');
const sceneText = document.getElementById('scene-text');
const sceneAge = document.getElementById('scene-age');
let sceneTs = 0;
const boxes = new Map(); // key -> {el, label, ts}
const BOX_TTL_MS = 1500; // boxes fade out if no new detection arrives

function drawBox(key, b, isTarget) {
  const x = (b.cx - b.w/2) * 100;
  const y = (b.cy - b.h/2) * 100;
  const w = b.w * 100;
  const h = b.h * 100;
  let entry = boxes.get(key);
  if (!entry) {
    const rect = document.createElementNS('http://www.w3.org/2000/svg','rect');
    const label = document.createElementNS('http://www.w3.org/2000/svg','text');
    overlay.appendChild(rect); overlay.appendChild(label);
    entry = {el: rect, label, ts: 0};
    boxes.set(key, entry);
  }
  entry.el.setAttribute('x', x); entry.el.setAttribute('y', y);
  entry.el.setAttribute('width', w); entry.el.setAttribute('height', h);
  entry.label.setAttribute('x', x + 0.6);
  entry.label.setAttribute('y', Math.max(3.5, y - 0.6));
  entry.label.textContent = (b.conf != null ? `${b.conf.toFixed(2)}` : 'person');
  entry.el.classList.toggle('follow-target', !!isTarget);
  entry.label.classList.toggle('follow-target', !!isTarget);
  entry.ts = performance.now();
}

function gcBoxes() {
  const now = performance.now();
  for (const [k, v] of boxes) {
    if (now - v.ts > BOX_TTL_MS) {
      v.el.remove(); v.label.remove();
      boxes.delete(k);
    }
  }
}
setInterval(gcBoxes, 500);

// ── sonar radar overlay ───────────────────────────────────────────────
const radar = document.getElementById('radar');
const radarPings = document.getElementById('radar-pings');
const radarHeading = document.getElementById('radar-heading');
const radarMeta = document.getElementById('radar-meta');
const PING_TTL_MS = 8000;
const RADAR_EDGE_R = 48;    // farthest active ping always sits here
const RADAR_INNER_R = 6;    // nearest active ping sits here (not dead center)
const radarPingEls = []; // {el, ts, angle, dist}
let radarRange = null;   // [minCm, maxCm] of active pings
let radarSession = null; // {samples, startTs, lastAngle, dist}

// ── distance readout (numeric) — the old beam line is gone; distance now
//    lives in the 3D ring overlay below. ──────────────────────────────────
const distReadout = document.getElementById('dist-readout');
const DIST_READOUT_TTL_MS = 2500;
let lastDistTs = 0;
function updateDist(cm) {
  distReadout.textContent = cm.toFixed(0) + ' cm';
  distReadout.classList.add('show');
  lastDistTs = performance.now();
}
setInterval(() => {
  if (lastDistTs && performance.now() - lastDistTs > DIST_READOUT_TTL_MS) {
    distReadout.classList.remove('show'); lastDistTs = 0;
  }
}, 200);

// ── 3D surface ring overlay (replaces the old distance beam) ───────────────
// Each sonar ping becomes a translucent vertical plane on a WORLD-ANCHORED
// ring: azimuth = absolute gyro heading, radius ∝ distance. The virtual
// camera's yaw tracks the live heading, so spinning the robot sweeps the
// viewport through the accumulated ring — surfaces stay put in the world.
// Planes accumulate one-per-yaw-bucket (latest wins) and fade out over TTL.
const Ring3D = (() => {
  const canvas = document.getElementById('ring3d');
  if (!canvas || !window.THREE) {
    if (!window.THREE) console.warn('three.js not loaded — 3D sonar ring disabled');
    return { addPing() {}, clear() {} };
  }
  // --- tunables ---
  const CAM_HFOV_DEG = 66;    // ~OV2640 horizontal FOV; tweak to align with feed
  const WORLD_PER_CM = 1/50;  // 150 cm → 3 world units
  const CM_MIN = 8, CM_MAX = 220;
  const ANG_STEP_DEG = 6;     // one plane per ~6° of yaw (bucket size)
  // Planes hug the BOTTOM of the frame: their vertical center and height are
  // fractions of the frustum half-extent at each plane's depth, so every plane
  // projects to the same low on-screen band regardless of distance.
  const BAND_CENTER_FRAC = -0.62; // 0 = horizon, -1 = bottom edge of frame
  const BAND_HEIGHT_FRAC = 0.55;  // band height as a fraction of the half-extent
  const TTL_MS = 6000;        // fade-out lifetime
  const BASE_OPACITY = 0.42;
  const D2R = Math.PI / 180;
  let vHalfRad = 0.5;         // vertical half-FOV (rad), kept current by resize()

  const renderer = new THREE.WebGLRenderer({ canvas, alpha: true, antialias: true });
  renderer.setClearColor(0x000000, 0);
  const scene = new THREE.Scene();
  const group = new THREE.Group();   // all ping planes; rotates with heading
  scene.add(group);
  const camera = new THREE.PerspectiveCamera(50, 1, 0.05, 100);
  camera.position.set(0, 0, 0);

  function resize() {
    const w = canvas.clientWidth || 1, h = canvas.clientHeight || 1;
    renderer.setPixelRatio(window.devicePixelRatio || 1);
    renderer.setSize(w, h, false);
    camera.aspect = w / h;
    // derive vertical FOV from the desired horizontal FOV + current aspect
    const vfov = 2 * Math.atan(Math.tan(CAM_HFOV_DEG * D2R / 2) / camera.aspect);
    vHalfRad = vfov / 2;
    camera.fov = vfov / D2R;
    camera.updateProjectionMatrix();
  }
  window.addEventListener('resize', resize);
  new ResizeObserver(resize).observe(canvas);
  resize();

  const buckets = new Map();   // yaw-bucket → mesh (latest ping wins)
  let headingRad = 0, targetHeadingRad = 0, haveHeading = false;

  function distColor(cm) {
    // red (near) → green (far), matching the on-screen key gradient
    const t = (Math.min(CM_MAX, Math.max(CM_MIN, cm)) - CM_MIN) / (CM_MAX - CM_MIN);
    return new THREE.Color().setHSL(t * (120 / 360), 0.85, 0.5);
  }

  function makePlane(azRad, radius, cm) {
    const halfExtent = radius * Math.tan(vHalfRad);          // world y at frame edge
    const halfW = radius * Math.tan(ANG_STEP_DEG * D2R / 2); // tile the ring
    const geo = new THREE.PlaneGeometry(
      Math.max(0.05, halfW * 2), Math.max(0.03, BAND_HEIGHT_FRAC * halfExtent));
    const mat = new THREE.MeshBasicMaterial({
      color: distColor(cm), transparent: true, opacity: BASE_OPACITY,
      side: THREE.DoubleSide, depthWrite: false,
    });
    const m = new THREE.Mesh(geo, mat);
    const cy = BAND_CENTER_FRAC * halfExtent;   // drop the band toward the bottom
    m.position.set(radius * Math.sin(azRad), cy, -radius * Math.cos(azRad));
    m.rotation.y = -azRad;   // stand tangent to the ring (normal points inward)
    return m;
  }

  function addPing(angleDeg, cm) {
    if (angleDeg == null || cm == null) return;
    const clamped = Math.min(CM_MAX, Math.max(CM_MIN, cm));
    const radius = clamped * WORLD_PER_CM;
    const azRad = angleDeg * D2R;
    const key = Math.round(angleDeg / ANG_STEP_DEG);
    const prev = buckets.get(key);
    if (prev) { group.remove(prev); prev.geometry.dispose(); prev.material.dispose(); }
    const m = makePlane(azRad, radius, clamped);
    m.userData.ts = performance.now();
    group.add(m);
    buckets.set(key, m);
    targetHeadingRad = azRad;   // camera yaw tracks the latest heading
    haveHeading = true;
  }

  function clear() {
    for (const m of buckets.values()) {
      group.remove(m); m.geometry.dispose(); m.material.dispose();
    }
    buckets.clear();
  }

  function frame() {
    requestAnimationFrame(frame);
    const now = performance.now();
    for (const [key, m] of buckets) {         // fade + GC
      const age = now - m.userData.ts;
      if (age >= TTL_MS) {
        group.remove(m); m.geometry.dispose(); m.material.dispose(); buckets.delete(key);
      } else {
        m.material.opacity = BASE_OPACITY * (1 - age / TTL_MS);
      }
    }
    // smooth the camera yaw toward the latest heading; rotating the group by
    // +heading maps a plane at azimuth a to on-screen bearing (a − heading),
    // so the newest ping sits dead ahead and the rest wrap around.
    if (haveHeading) headingRad += (targetHeadingRad - headingRad) * 0.15;
    group.rotation.y = headingRad;
    renderer.render(scene, camera);
  }
  requestAnimationFrame(frame);

  // On-screen key labels — keep them in sync with the actual distance bounds.
  const kNear = document.getElementById('k-near');
  const kMid  = document.getElementById('k-mid');
  const kFar  = document.getElementById('k-far');
  if (kNear) kNear.textContent = CM_MIN + 'cm';
  if (kMid)  kMid.textContent  = Math.round((CM_MIN + CM_MAX) / 2) + 'cm';
  if (kFar)  kFar.textContent  = CM_MAX + '+cm';

  return { addPing, clear };
})();
function ring3dAddPing(angle, cm) { Ring3D.addPing(angle, cm); }
function ring3dClear() { Ring3D.clear(); }

function radarProject(angleDeg, r) {
  const a = (angleDeg - 90) * Math.PI / 180; // 0° = forward (up)
  return [r * Math.cos(a), r * Math.sin(a)];
}

// Autoscale: linearly map active pings' [min,max] distance onto
// [RADAR_INNER_R, RADAR_EDGE_R] and reposition every dot. Called on each new
// ping and after GC, so when the min/max holder expires the scale snaps to
// the next min/max.
function radarRescale() {
  if (!radarPingEls.length) { radarRange = null; return; }
  let min = Infinity, max = -Infinity;
  for (const p of radarPingEls) {
    if (p.dist < min) min = p.dist;
    if (p.dist > max) max = p.dist;
  }
  const span = max - min;
  for (const p of radarPingEls) {
    const r = span < 1e-6
      ? (RADAR_INNER_R + RADAR_EDGE_R) / 2
      : RADAR_INNER_R + ((p.dist - min) / span) * (RADAR_EDGE_R - RADAR_INNER_R);
    const [x, y] = radarProject(p.angle, r);
    p.el.setAttribute('cx', x.toFixed(2));
    p.el.setAttribute('cy', y.toFixed(2));
  }
  radarRange = [min, max];
}

function radarAddPing(angle, distCm) {
  const c = document.createElementNS('http://www.w3.org/2000/svg', 'circle');
  c.setAttribute('r', '1.4');
  c.classList.add('ping');
  radarPings.appendChild(c);
  radarPingEls.push({el: c, ts: performance.now(), angle, dist: distCm});
  radarRescale();
  // Update heading cursor.
  const [hx, hy] = radarProject(angle, RADAR_EDGE_R);
  radarHeading.setAttribute('x2', hx.toFixed(2));
  radarHeading.setAttribute('y2', hy.toFixed(2));
  radarHeading.style.display = '';
}

function radarTick() {
  const now = performance.now();
  // Fade + GC.
  let removed = false;
  for (let i = radarPingEls.length - 1; i >= 0; i--) {
    const age = now - radarPingEls[i].ts;
    if (age >= PING_TTL_MS) {
      radarPingEls[i].el.remove();
      radarPingEls.splice(i, 1);
      removed = true;
    } else {
      radarPingEls[i].el.style.opacity = (1 - age / PING_TTL_MS).toFixed(3);
    }
  }
  if (removed) radarRescale();
  // Idle headline.
  const range = radarRange
    ? ` · ${radarRange[0].toFixed(0)}–${radarRange[1].toFixed(0)}cm`
    : '';
  if (radarSession) {
    const dt = ((now - radarSession.startTs) / 1000).toFixed(1);
    radarMeta.textContent = `scanning · ${radarSession.samples} pts · ${dt}s · last ${radarSession.dist ?? '—'}cm @ ${radarSession.lastAngle ?? '—'}°${range}`;
  } else if (radarPingEls.length === 0) {
    radarMeta.textContent = 'sonar idle';
    radarHeading.style.display = 'none';
  } else {
    radarMeta.textContent = `${radarPingEls.length} pts${range}`;
  }
}
setInterval(radarTick, 100);

// ── tools dock (one panel, collapsible sections) ──────────────────────
const toolsPanel  = document.getElementById('tools');
const toolsToggle = document.getElementById('tools-toggle');
const sSpin = document.getElementById('s-spin');
const sLen  = document.getElementById('s-len');
const sDir  = document.getElementById('s-dir');
const sHz   = document.getElementById('s-hz');
const sLive = document.getElementById('s-live');
const sPredict = document.getElementById('s-predict');
const sonarStatus = document.getElementById('sonar-status');
const sonarHint = document.getElementById('s-hint');

// After Effects–style scrub field: drag horizontally to change, click to type.
function scrubGet(el) { const v = parseFloat(el.value); return isNaN(v) ? 0 : v; }
function scrubNorm(el, v) {
  const min = el.dataset.min !== undefined ? Number(el.dataset.min) : -Infinity;
  const max = el.dataset.max !== undefined ? Number(el.dataset.max) :  Infinity;
  const step = Number(el.dataset.step || 1);
  v = Math.min(max, Math.max(min, Math.round(v / step) * step));
  el.value = v.toFixed(Number(el.dataset.fixed || 0));
  return v;
}
function scrubSet(el, v) { scrubNorm(el, Number(v)); el.dispatchEvent(new Event('input')); }
function initScrub(el) {
  const step = Number(el.dataset.step || 1);
  const min = Number(el.dataset.min ?? 0), max = Number(el.dataset.max ?? 100);
  const perPx = Math.max(step, (max - min) / 220);  // ~220px sweeps full range
  let drag = false, x0 = 0, v0 = 0, moved = false;
  el.addEventListener('pointerdown', e => {
    if (document.activeElement === el) return;      // already editing as text
    drag = true; moved = false; x0 = e.clientX; v0 = scrubGet(el);
    try { el.setPointerCapture(e.pointerId); } catch (_) {}
    el.classList.add('dragging'); e.preventDefault();
  });
  el.addEventListener('pointermove', e => {
    if (!drag) return;
    const dx = e.clientX - x0; if (Math.abs(dx) > 2) moved = true;
    scrubNorm(el, v0 + dx * perPx); el.dispatchEvent(new Event('input'));
  });
  const end = e => {
    if (!drag) return; drag = false; el.classList.remove('dragging');
    try { el.releasePointerCapture(e.pointerId); } catch (_) {}
    if (!moved) { el.focus(); el.select(); }        // a click (not a drag) → type
  };
  el.addEventListener('pointerup', end);
  el.addEventListener('pointercancel', end);
  const commit = () => { scrubNorm(el, scrubGet(el)); el.dispatchEvent(new Event('input')); };
  el.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); commit(); el.blur(); } });
  el.addEventListener('change', commit);
  el.addEventListener('blur', commit);
  scrubNorm(el, scrubGet(el));
}
document.querySelectorAll('#tools input.scrub').forEach(initScrub);

toolsToggle.addEventListener('click', () => {
  toolsPanel.classList.toggle('show');
  if (toolsPanel.classList.contains('show')) loadSonarConfig();
});
toolsPanel.classList.add('show');  // docked & open by default

// Spin-rate model (deg/s = m·pct + b), from /calibrate spin — lets us predict
// how long a scan of N turns takes at the chosen speed.
let spinModel = null;
function predictedSecsPerRev(pct) {
  if (!spinModel) return null;
  const dps = spinModel.m * pct + spinModel.b;
  return dps > 1 ? 360 / dps : null;
}
function updatePredict() {
  const spr = predictedSecsPerRev(scrubGet(sSpin));
  if (spr == null) { sPredict.textContent = 'run “spin profile” to predict scan times'; return; }
  const revs = Number(sLen.value);
  const per = `~${spr.toFixed(1)} s/rev`;
  sPredict.textContent = revs === 0 ? `${per} · ∞` : `${per} · ${(revs * spr).toFixed(1)} s for ${revs} rev`;
}
sSpin.addEventListener('input', updatePredict);
sLen.addEventListener('change', updatePredict);

loadSonarConfig();

async function loadSonarConfig() {
  try {
    const r = await fetch('/sonar/config');
    const c = await r.json();
    scrubSet(sSpin, c.spin_pct);
    scrubSet(sHz, c.ping_hz);
    if (c.revs != null) sLen.value = String(Number(c.revs) || 0);
    scrubSet(aPan, c.head_pan ?? 0);
    scrubSet(aTilt, c.head_tilt ?? 0);
    spinModel = c.spin_model || null;
    updatePredict();
  } catch (e) { /* keep defaults */ }
}

function runSlash(text) {
  return fetch('/prompt', {
    method:'POST', headers:{'content-type':'application/json'},
    body: JSON.stringify({prompt: text, fresh: false}),
  });
}

function buildSonarSlash() {
  // /sonar <revs|inf> <spin> <cw|ccw> <ping_hz>  — gyro supplies the angle.
  const revs = Number(sLen.value);
  const lengthArg = revs === 0 ? 'inf' : String(revs);
  return `/sonar ${lengthArg} ${sSpin.value} ${sDir.value} ${sHz.value}`;
}

document.getElementById('s-start').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true);
  try { await runSlash(buildSonarSlash()); }
  catch (err) { appendLocal('sonar start error: '+err.message); setBusy(false); }
});
document.getElementById('s-stop').addEventListener('click', async () => {
  try { await fetch('/cancel', {method:'POST'}); } catch (e) {}
});
document.getElementById('s-save').addEventListener('click', async () => {
  try {
    await fetch('/sonar/config', {
      method:'POST', headers:{'content-type':'application/json'},
      body: JSON.stringify({
        spin_pct: Number(sSpin.value),
        revs: Number(sLen.value),
        ping_hz: Number(sHz.value),
      }),
    });
    sonarHint.textContent = 'saved.';
    setTimeout(() => sonarHint.textContent =
      'Gyro-driven: scans N full turns, reading each ping’s bearing off the IMU.', 2000);
  } catch (err) { appendLocal('save error: '+err.message); }
});

// ── live radar toggle: passive sonar telemetry (works while driving) ───
// This does NOT spin the robot — a dashboard-side poller reads distance + gyro
// heading and plots each ping on the radar by yaw. Drive with WASD (or spin the
// head/chassis) and the radar fills in around you. For an autonomous 360° map,
// use "start scan" instead.
let liveOn = false;
function setLive(on) {
  liveOn = on;
  sLive.classList.toggle('on', on);
  sLive.textContent = on ? '■ live' : '◉ live';
}
sLive.addEventListener('click', async () => {
  setLive(!liveOn);
  try {
    await fetch('/telemetry', {
      method:'POST', headers:{'content-type':'application/json'},
      body: JSON.stringify({on: liveOn, hz: Number(scrubGet(sHz))}),
    });
  } catch (e) { setLive(false); appendLocal('telemetry error: '+e.message); }
});

// ── sensor aim (head trim so the sonar points chassis-forward) ─────────
const aPan  = document.getElementById('a-pan');
const aTilt = document.getElementById('a-tilt');

async function aimHead() {
  try {
    await fetch('/head/aim', {
      method:'POST', headers:{'content-type':'application/json'},
      body: JSON.stringify({pan: Number(aPan.value), tilt: Number(aTilt.value)}),
    });
  } catch (e) {}
}
document.getElementById('a-apply').addEventListener('click', aimHead);
document.getElementById('a-save').addEventListener('click', async () => {
  const pill = document.getElementById('aim-pill');
  try {
    await aimHead();
    await fetch('/sonar/config', {
      method:'POST', headers:{'content-type':'application/json'},
      body: JSON.stringify({head_pan: Number(aPan.value), head_tilt: Number(aTilt.value)}),
    });
    pill.textContent = 'saved';
    setTimeout(() => pill.textContent = 'trim', 1500);
  } catch (err) { pill.textContent = 'err'; }
});

// ── calibrate (gyro drift, drive distance) ────────────────────────────
const calReadout = document.getElementById('cal-readout');
document.getElementById('cal-gyro').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true); calReadout.textContent = 'gyro: hold still, sampling ~10s…';
  try { await runSlash('/calibrate gyro'); }
  catch (err) { calReadout.textContent = 'error: '+err.message; setBusy(false); }
});
document.getElementById('cal-spin').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true); calReadout.textContent = 'spin profile: spinning at several speeds…';
  try { await runSlash('/calibrate spin'); }
  catch (err) { calReadout.textContent = 'error: '+err.message; setBusy(false); }
});
document.getElementById('cal-dist').addEventListener('click', async () => {
  if (busy) return;
  setBusy(true); calReadout.textContent = 'distance: driving at the wall…';
  try { await runSlash('/calibrate distance'); }
  catch (err) { calReadout.textContent = 'error: '+err.message; setBusy(false); }
});

// ── generic slash buttons (vision / look) ─────────────────────────────
document.querySelectorAll('#tools [data-slash]').forEach(btn => {
  btn.addEventListener('click', async () => {
    if (busy) return;
    setBusy(true);
    try { await runSlash(btn.dataset.slash); }
    catch (err) { appendLocal('error: '+err.message); setBusy(false); }
  });
});

// ── manual drive (WASD + head) — controls live in the Drive section ────
const drivePanel = toolsPanel;  // keyboard gating: active whenever tools are shown
const driveStatus = document.getElementById('drive-status');
const dSpeed = document.getElementById('d-speed');
const hSpeed = document.getElementById('h-speed');

// — chassis drive (existing /drive endpoint, hold-to-pulse) ——————
const DRIVE_PULSE_MS = 350;
const DRIVE_REFRESH_MS = 250;
const _heldDirs = new Set();
let _driveTimer = null;

async function _sendDrive(dir) {
  try {
    const r = await fetch('/drive', {
      method:'POST', headers:{'content-type':'application/json'},
      body: JSON.stringify({dir, speed: Number(dSpeed.value), ms: DRIVE_PULSE_MS}),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      driveStatus.textContent = j.error ? `err: ${j.error}` : 'err';
      _heldDirs.clear(); stopDriveRefresh(); return;
    }
    driveStatus.textContent = dir === 'S' ? 'idle' : `→ ${dir} @ ${dSpeed.value}%`;
  } catch (e) {
    driveStatus.textContent = 'err: '+e.message;
  }
}

function startDriveHold(dir) {
  if (_heldDirs.has(dir)) return;
  _heldDirs.add(dir);
  document.querySelectorAll(`.cdrv[data-dir="${dir}"]`).forEach(b => b.classList.add('active'));
  _sendDrive(dir);
  if (_driveTimer == null) {
    _driveTimer = setInterval(() => {
      const last = Array.from(_heldDirs).pop();
      if (last) _sendDrive(last);
    }, DRIVE_REFRESH_MS);
  }
}
function endDriveHold(dir) {
  if (!_heldDirs.has(dir)) return;
  _heldDirs.delete(dir);
  document.querySelectorAll(`.cdrv[data-dir="${dir}"]`).forEach(b => b.classList.remove('active'));
  if (_heldDirs.size === 0) { stopDriveRefresh(); _sendDrive('S'); }
}
function stopDriveRefresh() {
  if (_driveTimer != null) { clearInterval(_driveTimer); _driveTimer = null; }
}

document.querySelectorAll('.cdrv').forEach(btn => {
  const dir = btn.dataset.dir;
  if (dir === 'S') {
    btn.addEventListener('click', () => { _heldDirs.clear(); stopDriveRefresh(); _sendDrive('S'); });
    return;
  }
  btn.addEventListener('pointerdown', e => { e.preventDefault(); btn.setPointerCapture(e.pointerId); startDriveHold(dir); });
  btn.addEventListener('pointerup',     () => endDriveHold(dir));
  btn.addEventListener('pointercancel', () => endDriveHold(dir));
  btn.addEventListener('pointerleave',  () => endDriveHold(dir));
});

// — head slew via firmware N:107 (continuous, true hold) ——————
const _heldHead = new Set();  // entries: 'pan+','pan-','tilt+','tilt-'

async function _sendHead(axis, dir) {
  // Pan is physically reversed on this build — swap left/right so the arrow keys
  // and d-pad match the head's real motion. Tilt and stop ('0') are unchanged.
  if (axis === 'pan' && dir !== '0') dir = (dir === '+') ? '-' : '+';
  try {
    const r = await fetch('/head', {
      method:'POST', headers:{'content-type':'application/json'},
      body: JSON.stringify({axis, dir, speed_dps: Number(hSpeed.value)}),
    });
    if (!r.ok) {
      const j = await r.json().catch(() => ({}));
      driveStatus.textContent = j.error ? `err: ${j.error}` : 'err';
    } else if (dir === '0') {
      // Don't overwrite a more interesting status with "idle" if anything else held
      if (_heldHead.size === 0 && _heldDirs.size === 0) driveStatus.textContent = 'idle';
    } else {
      driveStatus.textContent = `head ${axis}${dir} @ ${hSpeed.value}°/s`;
    }
  } catch (e) {
    driveStatus.textContent = 'err: '+e.message;
  }
}

function startHeadHold(token) {
  if (_heldHead.has(token)) return;
  _heldHead.add(token);
  document.querySelectorAll(`.dpad button[data-head="${token}"]`).forEach(b => b.classList.add('active'));
  const axis = token.startsWith('pan') ? 'pan' : 'tilt';
  const dir  = token.endsWith('+') ? '+' : '-';
  _sendHead(axis, dir);
}
function endHeadHold(token) {
  if (!_heldHead.has(token)) return;
  _heldHead.delete(token);
  document.querySelectorAll(`.dpad button[data-head="${token}"]`).forEach(b => b.classList.remove('active'));
  const axis = token.startsWith('pan') ? 'pan' : 'tilt';
  _sendHead(axis, '0');
}
function centerHead() {
  _heldHead.clear();
  document.querySelectorAll('.dpad button.active').forEach(b => b.classList.remove('active'));
  fetch('/head/center', {method:'POST'}).catch(() => {});
  driveStatus.textContent = 'head centered';
}

document.querySelectorAll('.dpad button').forEach(btn => {
  const tok = btn.dataset.head;
  if (tok === '0') { btn.addEventListener('click', centerHead); return; }
  btn.addEventListener('pointerdown', e => { e.preventDefault(); btn.setPointerCapture(e.pointerId); startHeadHold(tok); });
  btn.addEventListener('pointerup',     () => endHeadHold(tok));
  btn.addEventListener('pointercancel', () => endHeadHold(tok));
  btn.addEventListener('pointerleave',  () => endHeadHold(tok));
});

// — keyboard bindings: WASD = chassis, arrows = head ——————
const KEY_CHASSIS = {w:'F', a:'L', s:'B', d:'R'};
const KEY_HEAD = {
  arrowleft: 'pan-',  arrowright: 'pan+',
  arrowup:   'tilt-', arrowdown:  'tilt+',
};
window.addEventListener('keydown', (e) => {
  if (!drivePanel.classList.contains('show')) return;
  const tag = (e.target.tagName || '').toLowerCase();
  if (tag === 'input' || tag === 'textarea' || tag === 'select') return;
  const k = e.key.toLowerCase();
  if (k === ' ' || k === 'spacebar') {
    e.preventDefault();
    _heldDirs.clear(); stopDriveRefresh(); _sendDrive('S');
    _heldHead.forEach(t => endHeadHold(t));
    return;
  }
  if (k === 'home' || k === 'c') { e.preventDefault(); centerHead(); return; }
  if (KEY_CHASSIS[k]) { e.preventDefault(); if (!e.repeat) startDriveHold(KEY_CHASSIS[k]); return; }
  if (KEY_HEAD[k])    { e.preventDefault(); if (!e.repeat) startHeadHold(KEY_HEAD[k]); return; }
});
window.addEventListener('keyup', (e) => {
  if (!drivePanel.classList.contains('show')) return;
  const k = e.key.toLowerCase();
  if (KEY_CHASSIS[k]) endDriveHold(KEY_CHASSIS[k]);
  if (KEY_HEAD[k])    endHeadHold(KEY_HEAD[k]);
});

// Safety: release window focus or hide tab = drop everything.
function _dropAll() {
  _heldDirs.clear(); stopDriveRefresh(); _sendDrive('S');
  const heldHeadCopy = Array.from(_heldHead);
  heldHeadCopy.forEach(t => endHeadHold(t));
}
window.addEventListener('blur', _dropAll);
document.addEventListener('visibilitychange', () => { if (document.hidden) _dropAll(); });

function updateSceneAge() {
  if (!sceneTs) return;
  const secs = Math.floor((Date.now() - sceneTs) / 1000);
  sceneAge.textContent = secs < 1 ? 'just now' : `${secs}s ago`;
  sceneAge.classList.toggle('stale', secs > 30);
}
setInterval(updateSceneAge, 1000);

const es = new EventSource('/events');
es.onopen = () => setBusy(busy);
es.onerror = () => status.textContent = 'disconnected';

function renderFinal(evt) {
  const dur = evt.duration_ms ? (evt.duration_ms/1000).toFixed(1)+'s' : '?';
  const out = (evt.output_tokens ?? '?')+' out';
  const cache = evt.cache_state || 'none';
  const badge = `<span class="badge ${cache}">${cache} cache</span>`;
  return `${badge}${dur} / ${out} / turns: ${evt.num_turns ?? '?'}`;
}

es.onmessage = (e) => {
  const evt = JSON.parse(e.data);

  // Overlay updates — handled BEFORE building the log row.
  if (evt.kind === 'yolo_detect' && Array.isArray(evt.boxes)) {
    evt.boxes.forEach((b, i) => drawBox('w'+i, b, false));
  }
  if (evt.kind === 'follow_detect' && evt.present && evt.cx != null) {
    drawBox('follow', {
      cx: evt.cx, cy: evt.cy,
      w: evt.w ?? 0.2, h: evt.h ?? 0.4,
      conf: evt.confidence,
    }, true);
  }
  // Sonar updates — radar is always on screen; just feed it.
  if (evt.kind === 'sonar_start') {
    radarPings.innerHTML = '';
    radarPingEls.length = 0;
    ring3dClear();
    radarSession = {samples: 0, startTs: performance.now(),
                    lastAngle: null, dist: null};
    sonarStatus.textContent = 'scanning';
  } else if (evt.kind === 'sonar_ping' && evt.angle != null && evt.dist_cm != null) {
    radarAddPing(evt.angle, evt.dist_cm);
    updateDist(evt.dist_cm);
    ring3dAddPing(evt.angle, evt.dist_cm);
    if (radarSession) {
      radarSession.samples += 1;
      radarSession.lastAngle = evt.angle.toFixed(0);
      radarSession.dist = evt.dist_cm.toFixed(0);
    }
  } else if (evt.kind === 'sonar_done') {
    radarSession = null;
    const revs = evt.revs != null ? ` · ${evt.revs} rev` : '';
    radarMeta.textContent = `done · ${evt.samples ?? 0} pts${revs}`;
    sonarStatus.textContent = 'idle';
  }
  // Telemetry poller state → keep the live toggle in sync with the server.
  if (evt.kind === 'telemetry_start') { setLive(true); sonarStatus.textContent = 'live'; }
  else if (evt.kind === 'telemetry_stop') { setLive(false); sonarStatus.textContent = 'idle'; }
  // Calibration results → readout in the Calibrate section.
  if (evt.kind === 'calibrate_done') {
    const v = evt.value || {};
    if (evt.wizard === 'gyro') {
      calReadout.textContent = v.warning
        ? `gyro drift ${v.drift_dps}°/s — ${v.warning}`
        : `gyro drift ${v.drift_dps ?? '?'}°/s (noise ${v.noise_deg ?? '?'}°, span ${v.yaw_span_deg ?? '?'}°)`;
    } else if (evt.wizard === 'distance') {
      calReadout.textContent = `drive ${v.cm_per_s ?? '?'} cm/s @ ${v.pct ?? '?'}% (moved ${(v.start_cm - v.end_cm)?.toFixed?.(0) ?? '?'} cm)`;
    } else if (evt.wizard === 'spin') {
      calReadout.textContent = `spin: ${v.dps_per_pct ?? '?'}°/s per % (${v.points ?? '?'} pts) — scan times updated`;
      loadSonarConfig();  // pull the new model → refresh predictions
    }
  } else if (evt.kind === 'calibrate_error') {
    calReadout.textContent = `calibration failed: ${evt.error ?? '?'}`;
  }
  // Scene caption updates.
  if (evt.kind === 'vlm_caption' && evt.text) {
    sceneText.textContent = evt.text;
    sceneTs = Date.now();
    updateSceneAge();
  }

  // High-frequency sonar pings live on the radar, not in the event log.
  if (evt.kind === 'sonar_ping') return;

  const row = document.createElement('div');
  row.className = 'row src-' + (evt.src || 'unknown') + ' ' + (evt.kind || '');
  const ts = new Date(evt.ts*1000).toLocaleTimeString();
  const {ts: _t, src, kind, ...rest} = evt;
  row.innerHTML = `<span class="ts">${ts}</span><span class="kind">${src}/${kind}</span>`;
  if (kind === 'final') {
    const sumDiv = document.createElement('div');
    sumDiv.className = 'summary';
    sumDiv.innerHTML = renderFinal(evt);
    row.appendChild(sumDiv);
    if (rest.text) {
      const pre = document.createElement('pre');
      pre.textContent = rest.text;
      row.appendChild(pre);
    }
    setBusy(false);
  } else if ((kind === 'prompt' || kind === 'thought') && rest.text) {
    const pre = document.createElement('pre');
    pre.textContent = rest.text;
    row.appendChild(pre);
  } else {
    const restKeys = Object.keys(rest);
    if (restKeys.length) {
      const pre = document.createElement('pre');
      pre.textContent = restKeys.map(k =>
        `${k}: ${typeof rest[k]==='string' ? rest[k] : JSON.stringify(rest[k])}`
      ).join('\\n');
      row.appendChild(pre);
    }
  }
  if (kind === 'done') setBusy(false);
  rows.appendChild(row);
  // Don't auto-scroll or trim rows while the user is selecting text in the log —
  // otherwise streaming events yank the view and wipe the selection mid-copy.
  if (!_selectionInLog()) {
    const nearBottom = (logEl.scrollTop + logEl.clientHeight) >= rows.scrollHeight - 80;
    if (nearBottom) logEl.scrollTop = rows.scrollHeight;
    while (rows.children.length > 600) rows.removeChild(rows.firstChild);
  }
};

function _selectionInLog() {
  const sel = window.getSelection();
  if (!sel || sel.isCollapsed || sel.rangeCount === 0) return false;
  return logEl.contains(sel.anchorNode) || logEl.contains(sel.focusNode);
}
</script>
</body></html>"""


@app.get("/static/three.min.js")
def _three_js() -> FileResponse:
    """Vendored three.js (r128 global build) — served locally so the 3D sonar
    ring overlay works with no external CDN dependency (robot may be offline)."""
    return FileResponse(STATIC_DIR / "three.min.js", media_type="text/javascript")


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(PAGE.replace("__MJPEG__", MJPEG_URL))


@app.get("/commands")
def commands() -> JSONResponse:
    """Catalog used by the dashboard autocomplete popup."""
    from dispatcher.commands import COMMAND_DOCS
    return JSONResponse(COMMAND_DOCS)


@app.get("/sonar/config")
def sonar_config() -> JSONResponse:
    """Return effective sonar slider levels.

    Levels come from saved config *only if* the user explicitly saved them;
    otherwise they fall back to the script's DEFAULT_* constants, so editing
    skills/sonar.py stays the source of truth. Angle needs no calibration —
    it's read straight from the gyro during the scan.
    """
    from dispatcher.commands import load_config
    from skills.sonar import (
        DEFAULT_REVS, DEFAULT_SPIN_PCT,
        DEFAULT_PING_HZ, MAX_PING_HZ, SENSOR_MIN_CM, SENSOR_MAX_CM,
    )
    cfg = load_config()
    return JSONResponse({
        "spin_pct": cfg.get("sonar_spin_pct", DEFAULT_SPIN_PCT),
        "revs": cfg.get("sonar_revs", DEFAULT_REVS),
        "ping_hz": cfg.get("sonar_ping_hz", DEFAULT_PING_HZ),
        "head_pan": cfg.get("sonar_head_pan", 0),
        "head_tilt": cfg.get("sonar_head_tilt", 0),
        "spin_model": cfg.get("spin_rate_model"),
        "defaults": {
            "revs": DEFAULT_REVS,
            "spin_pct": DEFAULT_SPIN_PCT,
            "ping_hz": DEFAULT_PING_HZ,
            "max_ping_hz": MAX_PING_HZ,
            "sensor_min_cm": SENSOR_MIN_CM,
            "sensor_max_cm": SENSOR_MAX_CM,
        },
    })


@app.post("/sonar/config")
async def sonar_config_set(req: Request) -> JSONResponse:
    """Persist sonar GUI settings to .robot_config.json."""
    from dispatcher.commands import load_config, save_config
    body = await req.json()
    cfg = load_config()
    for key in ("spin_pct", "revs", "ping_hz", "head_pan", "head_tilt"):
        if key in body:
            cfg[f"sonar_{key}"] = body[key]
    save_config(cfg)
    return JSONResponse({"ok": True, "config": cfg})


@app.get("/calibrations/{kind}")
def calibrations_list(kind: str) -> JSONResponse:
    from skills.calibrate import list_profiles
    return JSONResponse({"profiles": list_profiles(kind)})


@app.post("/calibrations/{kind}")
async def calibrations_save(kind: str, req: Request) -> JSONResponse:
    """Save the current calibration under a user-chosen name.

    Body: {"name": "<label>", "data": {...arbitrary profile fields...}}
    If `data` is omitted we copy the most recent auto-archived profile.
    """
    from skills.calibrate import list_profiles, save_profile
    body = await req.json()
    name = (body.get("name") or "").strip()
    if not name:
        return JSONResponse({"ok": False, "error": "name required"}, status_code=400)
    data = body.get("data")
    if not data:
        existing = list_profiles(kind)
        if not existing:
            return JSONResponse(
                {"ok": False, "error": "no calibration to save — run one first"},
                status_code=400,
            )
        data = {k: v for k, v in existing[0].items() if k not in ("name", "path")}
    path = save_profile(kind, name, data)
    return JSONResponse({"ok": True, "name": name, "path": str(path)})


@app.post("/calibrations/{kind}/load")
async def calibrations_load(kind: str, req: Request) -> JSONResponse:
    """Return a saved profile (generic — sonar no longer stores calibration)."""
    from skills.calibrate import load_profile
    body = await req.json()
    name = (body.get("name") or "").strip()
    if not name:
        return JSONResponse({"ok": False, "error": "name required"}, status_code=400)
    prof = load_profile(kind, name)
    if prof is None:
        return JSONResponse({"ok": False, "error": "not found"}, status_code=404)
    return JSONResponse({"ok": True, "applied": prof})


@app.delete("/calibrations/{kind}/{name}")
def calibrations_delete(kind: str, name: str) -> JSONResponse:
    from skills.calibrate import delete_profile
    ok = delete_profile(kind, name)
    return JSONResponse({"ok": ok})


@app.post("/ingest")
async def ingest(req: Request) -> JSONResponse:
    """Receive events from child processes (MCP server, dispatcher)."""
    payload = await req.json()
    if isinstance(payload, dict):
        bus.publish(payload)
    return JSONResponse({"ok": True})


def _emergency_stop() -> None:
    """Send a best-effort stop to the robot. Used when cancelling mid-motion."""
    try:
        from transport.conqueror import ConquerorTransport
        ip = os.environ.get("ROBOT_IP", "192.168.4.1")
        t = ConquerorTransport(ip=ip)
        t.stop()
        t.close()
    except Exception as e:
        bus.publish({"src": "dashboard", "kind": "stop_failed", "error": str(e)})


DISPATCHER_PID_LOCK = ROOT / ".dispatcher.pid"


def _reap_stale_dispatcher(*, reason: str = "startup") -> int | None:
    """Kill and clear an orphaned dispatcher recorded in the PID lock file.

    A dispatcher subprocess can outlive the dashboard (restart the dashboard
    while a continuous scan is running and the old process keeps the robot
    locked — one this dashboard never spawned, so /cancel can't reach it and
    every new job hits lock_conflict). This reaps it, but only after psutil
    confirms the pid is actually a dispatcher, so PID reuse can't make us kill
    an innocent process.
    """
    try:
        raw = DISPATCHER_PID_LOCK.read_text(encoding="utf-8").strip() \
            if DISPATCHER_PID_LOCK.exists() else ""
    except OSError:
        return None
    if not raw:
        return None
    try:
        pid = int(raw)
    except ValueError:
        DISPATCHER_PID_LOCK.unlink(missing_ok=True)  # garbage lock file
        return None
    if pid == os.getpid():
        return None
    try:
        import psutil
    except Exception:
        return None  # can't verify safely → leave the lock untouched
    reaped = None
    try:
        if psutil.pid_exists(pid):
            p = psutil.Process(pid)
            if "dispatcher" in " ".join(p.cmdline()).lower():
                p.terminate()
                try:
                    p.wait(timeout=2)
                except psutil.TimeoutExpired:
                    p.kill()
                reaped = pid
            # else: pid was reused by an unrelated process — don't kill it,
            # just drop the stale lock file below.
    except Exception:
        pass
    try:
        DISPATCHER_PID_LOCK.unlink(missing_ok=True)
    except OSError:
        pass
    if reaped:
        bus.publish({"src": "dashboard", "kind": "dispatcher_reaped",
                     "pid": reaped, "reason": reason})
    return reaped


_drive_transport = None


def _dashboard_transport():
    """Process-local transport for direct manual drive — no subprocess spawn.

    Reuses across calls so we don't re-handshake the TCP socket every press.
    Released by `_release_dashboard_transport()` whenever the dispatcher
    subprocess starts, so the ESP32 (single-client TCP) doesn't bounce us.
    """
    global _drive_transport
    if _drive_transport is None:
        # Honor ROBOT_TRANSPORT=mock so the dashboard (drive + telemetry) runs
        # headless; otherwise build the real transport directly so we don't
        # pollute the per-module singleton.
        if os.environ.get("ROBOT_TRANSPORT") == "mock":
            from transport import get_transport
            _drive_transport = get_transport()
        else:
            from transport.conqueror import ConquerorTransport
            ip = os.environ.get("ROBOT_IP", "192.168.4.1")
            _drive_transport = ConquerorTransport(ip=ip)
        try:
            _drive_transport.set_event_hook(bus.publish)
        except Exception:
            pass
    return _drive_transport


def _release_dashboard_transport() -> None:
    """Hand the robot back to the dispatcher subprocess."""
    global _drive_transport
    if _drive_transport is not None:
        try:
            _drive_transport.stop()
        except Exception:
            pass
        try:
            _drive_transport.close()
        except Exception:
            pass
        _drive_transport = None
        bus.publish({"src": "dashboard", "kind": "drive_transport_released"})


_DRIVE_DIRS = {
    "F": (1, 1), "B": (-1, -1),
    "L": (-1, 1), "R": (1, -1),
}


# ── passive sonar telemetry: constant distance + gyro heading while driving ──
# A background poller in the dashboard process (NOT a subprocess) that reads
# ultrasonic + yaw off the shared drive transport and publishes sonar_ping
# events straight onto the bus. Because it shares _dashboard_transport(), it
# coexists with manual /drive; because it publishes in-process, the radar
# updates with zero subprocess/forwarding plumbing. It pauses whenever the
# dispatcher owns the robot (spin scans, follow, etc.).
_telemetry_stop = threading.Event()
_telemetry_thread: threading.Thread | None = None
_last_drive_ts = 0.0  # monotonic time of the last chassis-drive command


def _telemetry_loop(hz: float) -> None:
    period = 1.0 / max(1.0, min(15.0, hz))
    from dispatcher.commands import load_config
    cfg = load_config()
    pan0, tilt0 = int(cfg.get("sonar_head_pan", 0)), int(cfg.get("sonar_head_tilt", 0))
    try:
        _dashboard_transport().servo(pan0, tilt0)  # aim sensor chassis-forward
    except Exception:
        pass

    # Prefer the combined N:25 read (distance + yaw in one round-trip) when the
    # transport and firmware support it — halves the per-sample round-trips.
    # Probe once; fall back to separate reads on stock/old firmware.
    combined = False
    try:
        t0 = _dashboard_transport()
        if hasattr(t0, "read_telemetry"):
            _c, _y = t0.read_telemetry()
            combined = _y is not None
    except Exception:
        combined = False

    # Auto drift correction. When the robot is stationary the gyro should hold,
    # so any steady yaw creep is drift — we estimate it online (EMA) and cancel
    # it, seeding from the saved stationary-drift calibration for a fast start.
    # Only learn when no drive command is recent AND the rate is slow enough to
    # be drift rather than real turning.
    drift_dps = float(cfg.get("gyro_drift_dps", 0.0) or 0.0)
    yaw0 = None
    offset = 0.0                 # accumulated drift correction, degrees
    last_y = last_t = None
    STILL_AFTER_S = 1.2          # no drive for this long ⇒ treat as stationary
    LEARN_MAX_DPS = 15.0         # faster yaw than this = real motion, don't learn
    #  (real in-place spins are 85°/s+, well clear of any plausible drift)
    ALPHA = 0.05
    last_status = 0.0            # periodic diagnostic emit (visible in the event log)
    last_rate = 0.0
    max_jump = 0.0              # largest single-step yaw change seen (spots freezes)

    bus.publish({"src": "dashboard", "kind": "telemetry_start", "hz": hz})
    while not _telemetry_stop.is_set():
        with _dispatcher_lock:
            busy = _dispatcher_proc is not None and _dispatcher_proc.poll() is None
        if busy:                       # dispatcher owns the socket — stand down
            last_y = last_t = None     # yaw jumps while it drives; don't learn across it
            _telemetry_stop.wait(0.25)
            continue
        try:
            t = _dashboard_transport()
            if combined:
                cm, y = t.read_telemetry()          # one round-trip
            else:
                cm = t.ultrasonic_cm()
                y = t.yaw_deg() if hasattr(t, "yaw_deg") else None
        except Exception:
            _telemetry_stop.wait(0.3)
            continue
        now = time.monotonic()
        if y is not None:
            if yaw0 is None:
                yaw0 = y
            if last_y is not None and now > last_t:
                dt = now - last_t
                offset += drift_dps * dt
                last_rate = (y - last_y) / dt
                max_jump = max(max_jump, abs(y - last_y))
                stationary = (now - _last_drive_ts) > STILL_AFTER_S
                if stationary and abs(last_rate) < LEARN_MAX_DPS:
                    drift_dps = (1 - ALPHA) * drift_dps + ALPHA * last_rate
            last_y, last_t = y, now
        if cm is not None and 2.0 <= cm <= 400.0:
            angle = round(((y - yaw0 - offset) % 360.0) if y is not None else 0.0, 1)
            bus.publish({"src": "dashboard", "kind": "sonar_ping",
                         "angle": angle, "dist_cm": round(cm, 1),
                         "drift_dps": round(drift_dps, 4)})
        # Periodic, log-visible diagnostic — this is how we "read the logs":
        # raw yaw rate, learned drift, corrected heading, biggest per-read jump
        # (a large jump = the firmware loop froze, e.g. an unbounded sonar read).
        if now - last_status >= 2.0:
            bus.publish({
                "src": "dashboard", "kind": "telemetry_diag",
                "raw_rate_dps": round(last_rate, 2),
                "learned_drift_dps": round(drift_dps, 3),
                "max_jump_deg": round(max_jump, 1),
                "yaw_raw": round(y, 1) if y is not None else None,
                "corrected_deg": round(((y - yaw0 - offset)) % 360.0, 1) if y is not None else None,
                "last_cm": round(cm, 1) if cm is not None else None,
                "moving": (now - _last_drive_ts) <= STILL_AFTER_S,
            })
            last_status = now
            max_jump = 0.0
        _telemetry_stop.wait(period)
    bus.publish({"src": "dashboard", "kind": "telemetry_stop"})


@app.post("/telemetry")
async def telemetry(req: Request) -> JSONResponse:
    """Start/stop the passive sonar telemetry poller. Body: {on: bool, hz?: float}."""
    global _telemetry_thread
    body = await req.json()
    on = bool(body.get("on"))
    hz = float(body.get("hz", 6))
    running = _telemetry_thread is not None and _telemetry_thread.is_alive()
    if on and not running:
        _telemetry_stop.clear()
        _telemetry_thread = threading.Thread(
            target=_telemetry_loop, args=(hz,), name="telemetry", daemon=True)
        _telemetry_thread.start()
    elif not on and running:
        _telemetry_stop.set()
    return JSONResponse({"ok": True, "on": on})


@app.post("/head")
async def head_endpoint(req: Request) -> JSONResponse:
    """Continuous-slew head aim (firmware N:107). Hold-button semantics.

    Body: {axis: 'pan'|'tilt', dir: '+'|'-'|'0', speed_dps: float}
    """
    body = await req.json()
    axis_name = (body.get("axis") or "").lower()
    axis = {"pan": 1, "tilt": 2}.get(axis_name)
    if axis is None:
        return JSONResponse({"ok": False, "error": "axis must be 'pan' or 'tilt'"}, status_code=400)
    dir_map = {"+": 1, "-": 2, "0": 0, 0: 0, 1: 1, 2: 2}
    direction = dir_map.get(body.get("dir"))
    if direction is None:
        return JSONResponse({"ok": False, "error": "dir must be '+'/'-'/'0'"}, status_code=400)
    speed_dps = float(body.get("speed_dps", 80))
    with _dispatcher_lock:
        busy = _dispatcher_proc is not None and _dispatcher_proc.poll() is None
    if busy:
        return JSONResponse({"ok": False, "error": "dispatcher busy"}, status_code=409)
    try:
        t = _dashboard_transport()
        t.servo_slew(axis, direction, speed_dps)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "axis": axis_name, "dir": direction, "speed_dps": speed_dps})


@app.post("/head/center")
async def head_center() -> JSONResponse:
    with _dispatcher_lock:
        busy = _dispatcher_proc is not None and _dispatcher_proc.poll() is None
    if busy:
        return JSONResponse({"ok": False, "error": "dispatcher busy"}, status_code=409)
    try:
        t = _dashboard_transport()
        t.servo_slew(1, 0, 0)
        t.servo_slew(2, 0, 0)
        t.servo(0, 0)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse({"ok": True})


@app.post("/head/aim")
async def head_aim(req: Request) -> JSONResponse:
    """Aim the head to an absolute pose — used to preview the sonar head trim.

    Body: {pan: -90..90, tilt: -45..45}
    """
    body = await req.json()
    try:
        pan = max(-90, min(90, int(body.get("pan", 0))))
        tilt = max(-45, min(45, int(body.get("tilt", 0))))
    except (TypeError, ValueError):
        return JSONResponse({"ok": False, "error": "pan/tilt must be integers"}, status_code=400)
    with _dispatcher_lock:
        busy = _dispatcher_proc is not None and _dispatcher_proc.poll() is None
    if busy:
        return JSONResponse({"ok": False, "error": "dispatcher busy"}, status_code=409)
    try:
        t = _dashboard_transport()
        t.servo_slew(1, 0, 0)
        t.servo_slew(2, 0, 0)
        t.servo(pan, tilt)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "pan": pan, "tilt": tilt})


@app.post("/drive")
async def drive_endpoint(req: Request) -> JSONResponse:
    """Direct manual drive — bypasses the dispatcher subprocess for low latency.

    Body: {dir: 'F'|'B'|'L'|'R'|'S', speed: 0..100, ms: 200..1500}
    """
    body = await req.json()
    direction = (body.get("dir") or "S").upper()
    speed = max(0, min(100, int(body.get("speed", 50))))
    ms = max(50, min(1500, int(body.get("ms", 400))))
    # Refuse if a dispatcher job (calibration, scan) owns the robot — they
    # share one TCP socket on the firmware and concurrent commands collide.
    with _dispatcher_lock:
        busy = _dispatcher_proc is not None and _dispatcher_proc.poll() is None
    if busy:
        return JSONResponse(
            {"ok": False, "error": "dispatcher busy — cancel current job first"},
            status_code=409,
        )
    try:
        t = _dashboard_transport()
        if direction == "S":
            t.stop()
        else:
            global _last_drive_ts
            _last_drive_ts = time.monotonic()  # tells telemetry we're moving
            ls, rs = _DRIVE_DIRS.get(direction, (0, 0))
            t.drive(ls * speed, rs * speed, ms)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=500)
    return JSONResponse({"ok": True, "dir": direction, "speed": speed, "ms": ms})


@app.post("/cancel")
async def cancel() -> JSONResponse:
    """Kill the in-flight dispatcher process and stop the robot."""
    global _dispatcher_proc
    killed_pid = None
    with _dispatcher_lock:
        proc = _dispatcher_proc
        if proc is not None and proc.poll() is None:
            killed_pid = proc.pid
            try:
                proc.terminate()
            except Exception:
                pass
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except Exception:
                    pass
            _dispatcher_proc = None
    # Also reap a dispatcher we DIDN'T spawn (orphan holding the PID lock) — this
    # is what fixes "cancelled killed_pid=null but lock_conflict keeps firing".
    reaped = _reap_stale_dispatcher(reason="cancel")
    # Always send a safety stop, even if no process was running.
    _emergency_stop()
    killed_pid = killed_pid or reaped
    bus.publish({"src": "agent", "kind": "cancelled", "killed_pid": killed_pid})
    bus.publish({"src": "agent", "kind": "done", "exit_code": -1, "cancelled": True})
    return JSONResponse({"ok": True, "killed_pid": killed_pid})


@app.post("/prompt")
async def prompt(req: Request) -> JSONResponse:
    """Spawn the dispatcher with a user prompt from the browser."""
    body = await req.json()
    text = (body.get("prompt") or "").strip()
    fresh = bool(body.get("fresh"))
    if not text:
        return JSONResponse({"ok": False, "error": "empty prompt"}, status_code=400)

    global _dispatcher_proc
    with _dispatcher_lock:
        if _dispatcher_proc is not None and _dispatcher_proc.poll() is None:
            return JSONResponse(
                {"ok": False, "error": "another prompt is still running"},
                status_code=409,
            )
        # ESP32 only handles one TCP client; release our manual-drive socket
        # so the dispatcher subprocess has clean access.
        _release_dashboard_transport()
        args = [sys.executable, "-m", "dispatcher.run"]
        if fresh:
            args.append("--fresh")
        args.append(text)
        env = os.environ.copy()
        env.setdefault("DASHBOARD_URL", "http://127.0.0.1:8765")
        _dispatcher_proc = subprocess.Popen(
            args, cwd=str(ROOT), env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    return JSONResponse({"ok": True, "pid": _dispatcher_proc.pid})


@app.get("/events")
async def events(request: Request):
    queue = bus.subscribe()

    async def gen():
        try:
            while True:
                if await request.is_disconnected():
                    return
                try:
                    evt = await asyncio.wait_for(queue.get(), timeout=15.0)
                    yield f"data: {json.dumps(evt)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            bus.unsubscribe(queue)

    return StreamingResponse(gen(), media_type="text/event-stream")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run("dashboard.app:app", host="127.0.0.1", port=8765, log_level="warning")
