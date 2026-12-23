/*
 * BLINK UI — Electron main process.
 *
 *  - Corner orb: 200×200 frameless, transparent, always-on-top window, bottom-right by default,
 *    draggable, remembers its position. Click → HUD. Double-click / ⌥ Space → push-to-talk.
 *    Right-click → Mute mic, Push to talk, Open HUD, Settings, Stop speaking, Quit.
 *  - HUD: full Stark-style window, opened on click or "show the HUD".
 * The windows talk to the Python backend directly over ws://127.0.0.1:<BLINK_WS_PORT>.
 */
'use strict';
const { app, BrowserWindow, Menu, ipcMain, screen, globalShortcut, shell } = require('electron');
const fs = require('fs');
const path = require('path');

const ROOT = path.resolve(__dirname, '..', '..');           // the B_L_I_N_K folder
const ORB_SIZE = 200;
const MARGIN = 18;

function readEnv() {
  const env = {};
  try {
    for (const line of fs.readFileSync(path.join(ROOT, '.env'), 'utf8').split('\n')) {
      const m = line.match(/^\s*([A-Z0-9_]+)\s*=\s*([^#]*)/);
      if (m) env[m[1]] = m[2].trim();
    }
  } catch (e) { /* no .env yet: defaults */ }
  return env;
}
const ENV = readEnv();
const WS_PORT = parseInt(ENV.BLINK_WS_PORT || process.env.BLINK_WS_PORT || '47823', 10);
const HOTKEY = 'Alt+Space';

let orbWin = null;
let hudWin = null;
let muted = false;
let dragOrigin = null;
const posFile = () => path.join(app.getPath('userData'), 'orb-position.json');

// ------------------------------------------------------------------ orb
function defaultOrbPosition() {
  const { workArea } = screen.getPrimaryDisplay();
  return { x: workArea.x + workArea.width - ORB_SIZE - MARGIN, y: workArea.y + workArea.height - ORB_SIZE - MARGIN };
}

function savedOrbPosition() {
  try {
    const p = JSON.parse(fs.readFileSync(posFile(), 'utf8'));
    // Only reuse it if it's still on a connected screen.
    const visible = screen.getAllDisplays().some((d) => {
      const a = d.workArea;
      return p.x >= a.x - ORB_SIZE / 2 && p.y >= a.y - ORB_SIZE / 2 &&
             p.x <= a.x + a.width - ORB_SIZE / 2 && p.y <= a.y + a.height - ORB_SIZE / 2;
    });
    if (visible) return p;
  } catch (e) { /* first run */ }
  return defaultOrbPosition();
}

const webPrefs = {
  preload: path.join(__dirname, 'preload.js'),
  contextIsolation: true,
  nodeIntegration: false,
  sandbox: true,
  additionalArguments: [`--blink-ws-port=${WS_PORT}`],
  backgroundThrottling: false,      // keep the orb smooth when other apps are focused
};

function createOrb() {
  const pos = savedOrbPosition();
  orbWin = new BrowserWindow({
    width: ORB_SIZE, height: ORB_SIZE, x: pos.x, y: pos.y,
    frame: false, transparent: true, backgroundColor: '#00000000', hasShadow: false,
    resizable: false, movable: true, minimizable: false, maximizable: false, fullscreenable: false,
    alwaysOnTop: true, skipTaskbar: true, focusable: true, show: false,
    webPreferences: webPrefs,
  });
  orbWin.setAlwaysOnTop(true, 'floating');
  orbWin.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  orbWin.loadFile(path.join(__dirname, '..', 'orb', 'index.html'));
  orbWin.once('ready-to-show', () => orbWin.showInactive());
  orbWin.on('closed', () => { orbWin = null; });
}

function saveOrbPosition() {
  if (!orbWin) return;
  const [x, y] = orbWin.getPosition();
  try { fs.writeFileSync(posFile(), JSON.stringify({ x, y })); } catch (e) { /* ignore */ }
}

// ------------------------------------------------------------------ HUD
function openHud() {
  if (hudWin) {
    if (hudWin.isMinimized()) hudWin.restore();
    hudWin.show();
    hudWin.focus();
    return;
  }
  const { workArea } = screen.getPrimaryDisplay();
  hudWin = new BrowserWindow({
    width: Math.min(1400, workArea.width - 80), height: Math.min(900, workArea.height - 60),
    minWidth: 960, minHeight: 640, center: true,
    titleBarStyle: 'hiddenInset', backgroundColor: '#050C17', show: false, title: 'BLINK',
    webPreferences: webPrefs,
  });
  hudWin.loadFile(path.join(__dirname, '..', 'hud', 'index.html'));
  hudWin.once('ready-to-show', () => hudWin.show());
  hudWin.on('closed', () => { hudWin = null; });
}

function closeHud() { if (hudWin) hudWin.close(); }

// ------------------------------------------------------------------ settings
function openEnv() {
  const envPath = path.join(ROOT, '.env');
  if (!fs.existsSync(envPath)) fs.copyFileSync(path.join(ROOT, '.env.example'), envPath);
  shell.openPath(envPath);
}

// ------------------------------------------------------------------ menu
function sendToOrb(cmd, arg) { if (orbWin) orbWin.webContents.send('blink-command', cmd, arg); }

function showMenu() {
  const menu = Menu.buildFromTemplate([
    { label: 'Mute microphone', type: 'checkbox', checked: muted,
      click: (item) => { muted = item.checked; sendToOrb('mute', muted); } },
    { label: 'Push to talk', accelerator: HOTKEY, click: () => sendToOrb('ptt') },
    { label: 'Stop speaking', click: () => sendToOrb('stop') },
    { type: 'separator' },
    { label: 'Open HUD', click: openHud },
    { label: 'Settings (.env)…', click: () => { openHud(); openEnv(); } },
    { label: 'Reset orb position', click: () => { const p = defaultOrbPosition(); orbWin.setPosition(p.x, p.y); saveOrbPosition(); } },
    { type: 'separator' },
    { label: 'Quit BLINK', click: quitAll },
  ]);
  menu.popup({ window: orbWin });
}

function quitAll() {
  sendToOrb('quit');                 // ask the Python backend to shut down too
  setTimeout(() => app.quit(), 400);
}

// ------------------------------------------------------------------ IPC
ipcMain.on('open-hud', openHud);
ipcMain.on('show-menu', showMenu);
ipcMain.on('open-env', openEnv);
ipcMain.on('set-muted-menu', (_e, m) => { muted = !!m; });
ipcMain.on('ui-command', (_e, cmd) => {
  if (cmd === 'open_hud') openHud();
  if (cmd === 'close_hud') closeHud();
  if (cmd === 'esc_watch_on') setEscWatch(true);
  if (cmd === 'esc_watch_off') setEscWatch(false);
});

// Esc stops a screen-control job. Registered only while a job runs (it swallows Esc system-wide),
// and BLINK releases it around its own Esc presses.
function setEscWatch(on) {
  if (on && !globalShortcut.isRegistered('Escape')) {
    if (!globalShortcut.register('Escape', () => sendToOrb('esc'))) console.warn('Could not register Esc.');
  } else if (!on && globalShortcut.isRegistered('Escape')) {
    globalShortcut.unregister('Escape');
  }
}
// ------------------------------------------------------------------ click highlight overlay
// One transparent, click-through window per display, shown for a moment when BLINK is about to click
// there and hidden again before the click lands (so it never sits between BLINK and the target).
const overlays = new Map();     // display id -> BrowserWindow
let overlayTimer = null;

function overlayFor(display) {
  let win = overlays.get(display.id);
  if (win && !win.isDestroyed()) { win.setBounds(display.bounds); return win; }
  win = new BrowserWindow({
    ...display.bounds, frame: false, transparent: true, backgroundColor: '#00000000', hasShadow: false,
    resizable: false, movable: false, minimizable: false, maximizable: false, fullscreenable: false,
    focusable: false, skipTaskbar: true, show: false, enableLargerThanScreen: true, webPreferences: webPrefs,
  });
  win.setIgnoreMouseEvents(true);
  win.setAlwaysOnTop(true, 'screen-saver');
  win.setVisibleOnAllWorkspaces(true, { visibleOnFullScreen: true });
  win.loadFile(path.join(__dirname, '..', 'overlay', 'index.html'));
  win.on('closed', () => overlays.delete(display.id));
  overlays.set(display.id, win);
  return win;
}

function showHighlight(r) {
  if (![r.x, r.y, r.w, r.h].every(Number.isFinite)) return;
  const display = screen.getDisplayNearestPoint({ x: Math.round(r.x + r.w / 2), y: Math.round(r.y + r.h / 2) });
  const win = overlayFor(display);
  const rel = { x: r.x - display.bounds.x, y: r.y - display.bounds.y, w: r.w, h: r.h };
  const draw = () => {
    for (const [id, other] of overlays) if (id !== display.id && !other.isDestroyed()) other.hide();
    win.webContents.send('blink-command', 'highlight', rel);
    win.showInactive();
    clearTimeout(overlayTimer);
    overlayTimer = setTimeout(() => {                // gone before BLINK clicks (it waits ~450 ms in all)
      for (const w of overlays.values()) if (!w.isDestroyed()) { w.webContents.send('blink-command', 'clear'); w.hide(); }
    }, 360);
  };
  if (win.webContents.isLoading()) win.webContents.once('did-finish-load', draw); else draw();
}

// Made ahead of time (hidden), so the first ring of a job shows at once.
function prepareOverlays() { for (const d of screen.getAllDisplays()) overlayFor(d); }
ipcMain.on('highlight', (_e, r) => showHighlight(r || {}));
ipcMain.on('drag-start', () => { if (orbWin) dragOrigin = orbWin.getPosition(); });
ipcMain.on('drag-move', (_e, dx, dy) => {
  if (orbWin && dragOrigin) orbWin.setPosition(Math.round(dragOrigin[0] + dx), Math.round(dragOrigin[1] + dy));
});
ipcMain.on('drag-end', () => { dragOrigin = null; saveOrbPosition(); });

// ------------------------------------------------------------------ test hook
// BLINK_UI_SNAPSHOT=/some/dir saves PNG captures of the orb and HUD (used by the build's UI check).
function snapshotForTests(dir) {
  openHud();
  setTimeout(async () => {
    try {
      fs.mkdirSync(dir, { recursive: true });
      if (orbWin) fs.writeFileSync(path.join(dir, 'orb.png'), (await orbWin.webContents.capturePage()).toPNG());
      if (hudWin) fs.writeFileSync(path.join(dir, 'hud.png'), (await hudWin.webContents.capturePage()).toPNG());
    } catch (e) { console.error('snapshot failed', e); }
    if (process.env.BLINK_UI_SNAPSHOT_QUIT) app.quit();
  }, 6000);
}

// ------------------------------------------------------------------ app
if (!app.requestSingleInstanceLock()) {
  app.quit();
} else {
  app.on('second-instance', openHud);
  app.whenReady().then(() => {
    if (process.platform === 'darwin' && app.dock) app.dock.hide();   // orb-only app; HUD still opens
    createOrb();
    prepareOverlays();
    screen.on('display-added', prepareOverlays);
    screen.on('display-metrics-changed', prepareOverlays);
    if (process.argv.includes('--hud')) openHud();
    if (process.env.BLINK_UI_SNAPSHOT) snapshotForTests(process.env.BLINK_UI_SNAPSHOT);
    const ok = globalShortcut.register(HOTKEY, () => { sendToOrb('ptt'); if (hudWin) hudWin.webContents.send('blink-command', 'ptt'); });
    if (!ok) console.warn(`Could not register ${HOTKEY} (another app may own it).`);
  });
  app.on('will-quit', () => globalShortcut.unregisterAll());
  app.on('window-all-closed', () => { /* keep running while the orb exists */ });
}
