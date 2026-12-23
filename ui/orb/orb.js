/*
 * Corner orb: animates from BLINK's state, reacts to mic / voice levels,
 * click = push-to-talk (long-press or double-click opens the HUD), drag to move,
 * right-click = menu (Mute mic, Open HUD, Settings, Quit) handled by Electron.
 */
(function () {
  'use strict';
  const api = window.blink || {};                // from preload.js
  const port = (api.config && api.config.wsPort) || 47823;
  const wrap = document.getElementById('orb-wrap');
  const caption = document.getElementById('caption');
  const orb = new OrbRenderer(document.getElementById('orb'), { particles: 60 });
  orb.start();

  const sock = new BlinkSocket(port);
  let lastActivity = Date.now();
  let muted = false;
  let captionTimer;

  const LABELS = { listening: 'Listening', thinking: 'Thinking', speaking: '', error: 'Alert',
                   controlling: 'Controlling your Mac' };
  const STICKY = { listening: 1, thinking: 1, controlling: 1 };   // captions that stay until the state changes

  function activity() { lastActivity = Date.now(); wrap.classList.remove('dim'); }
  function showCaption(text, ms = 1800) {
    caption.textContent = text;
    caption.classList.toggle('show', !!text);
    clearTimeout(captionTimer);
    if (text && ms) captionTimer = setTimeout(() => caption.classList.remove('show'), ms);
  }

  sock.on('connection', (m) => {
    wrap.classList.toggle('disconnected', !m.connected);
    if (!m.connected) showCaption('Offline', 0);
    else showCaption('', 0);
  });
  sock.on('snapshot', (m) => { orb.setState(m.state || 'idle'); setMuted(!!m.muted); });
  sock.on('state', (m) => {
    orb.setState(m.state);
    if (m.muted !== undefined) setMuted(m.muted);
    if (m.state !== 'idle') activity();
    showCaption(LABELS[m.state] || '', STICKY[m.state] ? 0 : 1500);
  });
  sock.on('mic_level', (m) => orb.setMicLevel(m.level));
  sock.on('voice_level', (m) => orb.setVoiceLevel(m.level));
  sock.on('alert', (m) => { orb.setState('error'); activity(); showCaption(m.level === 'info' ? 'Notice' : 'Alert'); });
  sock.on('ui_command', (m) => { if (api.uiCommand) api.uiCommand(m.command); });
  sock.on('control_highlight', (m) => { if (api.highlight) api.highlight(m); });

  function setMuted(m) { muted = m; orb.setMuted(m); if (api.setMutedMenu) api.setMutedMenu(m); }

  // Dim to 40% after 30 s of inactivity
  setInterval(() => {
    if (Date.now() - lastActivity > 30000 && orb.state === 'idle') wrap.classList.add('dim');
  }, 1000);
  wrap.addEventListener('mouseenter', activity);

  // ---- drag to move (manual, so clicks still work) ----
  let down = null, dragged = false;
  window.addEventListener('mousedown', (e) => {
    if (e.button !== 0) return;
    down = { x: e.screenX, y: e.screenY, t: Date.now() };
    dragged = false;
    if (api.dragStart) api.dragStart();
  });
  window.addEventListener('mousemove', (e) => {
    if (!down) return;
    const dx = e.screenX - down.x, dy = e.screenY - down.y;
    if (!dragged && Math.hypot(dx, dy) > 4) dragged = true;
    if (dragged && api.dragMove) api.dragMove(dx, dy);
  });
  window.addEventListener('mouseup', (e) => {
    if (!down) return;
    const held = Date.now() - down.t;
    down = null;
    if (dragged) { if (api.dragEnd) api.dragEnd(); return; }
    activity();
    if (held > 600) { if (api.openHud) api.openHud(); return; }   // long-press: HUD
    clickTimer(e);
  });
  // Single click = open the HUD (per spec); double click = push-to-talk.
  let clickT = null;
  function clickTimer() {
    if (clickT) { clearTimeout(clickT); clickT = null; talk(); return; }
    clickT = setTimeout(() => { clickT = null; if (api.openHud) api.openHud(); }, 260);
  }
  function talk() {
    if (!sock.send({ type: 'ptt' })) showCaption('Offline');
  }
  window.addEventListener('contextmenu', (e) => { e.preventDefault(); if (api.showMenu) api.showMenu(); });

  // From Electron: ⌥ Space global shortcut and menu actions
  if (api.onCommand) api.onCommand((cmd, arg) => {
    if (cmd === 'ptt') { activity(); talk(); }
    if (cmd === 'mute') sock.send({ type: 'mute', muted: arg });
    if (cmd === 'stop') sock.send({ type: 'stop' });
    if (cmd === 'quit') sock.send({ type: 'quit' });
    if (cmd === 'esc') sock.send({ type: 'esc' });
  });
})();
