"""Dashboard web app — robot camera, live event log, and a prompt console."""
from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse

from . import bus

ROOT = Path(__file__).resolve().parent.parent
ROBOT_IP = os.environ.get("ROBOT_IP", "192.168.4.1")
MJPEG_URL = f"http://{ROBOT_IP}:81/stream"

app = FastAPI(title="robot")

_dispatcher_lock = threading.Lock()
_dispatcher_proc: subprocess.Popen | None = None


@app.on_event("startup")
async def _startup() -> None:
    bus.attach_loop(asyncio.get_running_loop())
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

  /* Camera frame: image fills, SVG overlay sits exactly on top. */
  #cam-frame { flex:1; min-height:0; position:relative; overflow:hidden;
               display:flex; align-items:center; justify-content:center; }
  #cam-frame img { max-width:100%; max-height:100%; image-rendering:pixelated;
                   display:block; }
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

  #log { flex:1; overflow:auto; padding:6px 10px; }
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
</style></head>
<body>
  <div id="cam">
    <div id="cam-frame">
      <img src="__MJPEG__" alt="robot camera" onerror="this.style.display='none'">
      <svg id="overlay" viewBox="0 0 100 100" preserveAspectRatio="none"></svg>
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
      <span class="status" id="status">connecting</span>
    </header>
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
  'lock_conflict','vlm_caption',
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
  // Scene caption updates.
  if (evt.kind === 'vlm_caption' && evt.text) {
    sceneText.textContent = evt.text;
    sceneTs = Date.now();
    updateSceneAge();
  }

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
  const nearBottom = (logEl.scrollTop + logEl.clientHeight) >= rows.scrollHeight - 80;
  if (nearBottom) logEl.scrollTop = rows.scrollHeight;
  while (rows.children.length > 600) rows.removeChild(rows.firstChild);
};
</script>
</body></html>"""


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    return HTMLResponse(PAGE.replace("__MJPEG__", MJPEG_URL))


@app.get("/commands")
def commands() -> JSONResponse:
    """Catalog used by the dashboard autocomplete popup."""
    from dispatcher.commands import COMMAND_DOCS
    return JSONResponse(COMMAND_DOCS)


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
    # Always send a safety stop, even if no process was running.
    _emergency_stop()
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
