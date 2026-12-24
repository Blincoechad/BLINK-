"""The orb's frame rate, run in Node with a fake clock and canvas (skipped without Node)."""
import json
import shutil
import subprocess

import pytest

from blink.config import ROOT

HARNESS = r"""
const fs = require('fs'), vm = require('vm');
let now = 0, id = 0; const jobs = new Map();
const add = (at, fn) => { jobs.set(++id, { at, fn }); return id; };
const ctx2d = new Proxy({}, { get: (t, k) => k in t ? t[k] : () => ({ addColorStop() {} }), set: (t, k, v) => (t[k] = v, true) });
const on = {};
const canvas = { getContext: () => ctx2d, getBoundingClientRect: () => ({ width: 200, height: 200 }),
                 addEventListener: (e, f) => { on[e] = f; } };
const win = { addEventListener() {}, devicePixelRatio: 1 };
const box = { window: win, performance: { now: () => now }, document: { createElement: () => ({ getContext: () => ctx2d }) },
  requestAnimationFrame: (f) => add((Math.floor(now / (1000 / 60) + 1e-6) + 1) * (1000 / 60), () => f(now)),
  setTimeout: (f, ms) => add(now + ms, f), clearTimeout: (i) => jobs.delete(i), Math, Object, console };
vm.runInNewContext(fs.readFileSync(process.argv[1], 'utf8'), box);
const orb = new win.OrbRenderer(canvas);
let frames = 0; const draw = orb._frame.bind(orb); orb._frame = (t) => { frames++; draw(t); };
function run(ms) {                          // returns frames drawn, and how far it turned
  const end = now + ms, f0 = frames, a0 = orb.angle;
  for (;;) {
    let next = null; for (const [i, j] of jobs) if (j.at <= end && (!next || j.at < next.j.at)) next = { i, j };
    if (!next) break;
    jobs.delete(next.i); now = next.j.at; next.j.fn();
  }
  now = end; return { fps: (frames - f0) / (ms / 1000), turn: orb.angle - a0, frames: frames - f0 };
}
const out = {};
orb.start(); run(3000);
out.idle = run(10000);
orb.setState('listening'); out.firstTwoTicks = run(34).frames; out.listening = run(3000);
for (const s of ['thinking', 'speaking', 'controlling']) { orb.setState(s); out[s] = run(3000); }
orb.setState('idle'); out.settling = run(1000); run(1500); out.idleAgain = run(3000);
on.mouseenter(); out.hover = run(3000); on.mouseleave(); run(200); out.left = run(3000);
orb.setState('error'); out.error = run(900); run(3000); out.afterError = run(3000);
orb.setMuted(true); out.muting = run(1000); run(1500); out.muted = run(3000);
orb.stop(); run(500); out.stopped = run(1000); out.pending = jobs.size;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
def test_orb_rests_when_idle_and_wakes_at_once():
    r = subprocess.run(["node", "-e", HARNESS, str(ROOT / "ui" / "orb" / "orb-renderer.js")],
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    o = json.loads(r.stdout)
    for k in ("idle", "idleAgain", "left", "afterError", "muted"):
        assert 10.5 <= o[k]["fps"] <= 13.5, (k, o[k])
    for k in ("listening", "thinking", "speaking", "controlling", "settling", "hover", "error", "muting"):
        assert o[k]["fps"] >= 55, (k, o[k])
    assert o["firstTwoTicks"] >= 2                                  # no waiting for the idle timer
    assert o["idle"]["turn"] == pytest.approx(0.25 * 10, rel=0.03)  # idle spins 0.25 a second, as before
    assert o["stopped"]["frames"] == 0 and o["pending"] == 0
