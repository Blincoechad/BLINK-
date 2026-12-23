/*
 * Safe bridge between the orb/HUD pages and Electron (contextIsolation + sandbox).
 * Pages only get these named functions — no Node access.
 */
'use strict';
const { contextBridge, ipcRenderer } = require('electron');

const portArg = process.argv.find((a) => a.startsWith('--blink-ws-port='));
const wsPort = portArg ? parseInt(portArg.split('=')[1], 10) : 47823;

contextBridge.exposeInMainWorld('blink', {
  config: { wsPort },
  openHud: () => ipcRenderer.send('open-hud'),
  showMenu: () => ipcRenderer.send('show-menu'),
  openEnv: () => ipcRenderer.send('open-env'),
  setMutedMenu: (m) => ipcRenderer.send('set-muted-menu', !!m),
  uiCommand: (cmd) => ipcRenderer.send('ui-command', String(cmd)),
  highlight: (r) => ipcRenderer.send('highlight', { x: Number(r.x), y: Number(r.y), w: Number(r.w), h: Number(r.h) }),
  dragStart: () => ipcRenderer.send('drag-start'),
  dragMove: (dx, dy) => ipcRenderer.send('drag-move', Number(dx), Number(dy)),
  dragEnd: () => ipcRenderer.send('drag-end'),
  onCommand: (fn) => ipcRenderer.on('blink-command', (_e, cmd, arg) => fn(cmd, arg)),
});
