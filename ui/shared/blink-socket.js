/*
 * BlinkSocket — tiny auto-reconnecting WebSocket client for the orb and HUD.
 *   const sock = new BlinkSocket(port);
 *   sock.on('state', (msg) => ...);      // any server message type, or '*'
 *   sock.send({ type: 'ptt' });
 */
(function (global) {
  'use strict';
  class BlinkSocket {
    constructor(port = 47823) {
      this.url = `ws://127.0.0.1:${port}`;
      this.handlers = {};
      this.connected = false;
      this.retry = 500;
      this._connect();
    }
    on(type, fn) { (this.handlers[type] = this.handlers[type] || []).push(fn); return this; }
    _emit(type, msg) {
      for (const fn of this.handlers[type] || []) { try { fn(msg); } catch (e) { console.error(e); } }
      for (const fn of this.handlers['*'] || []) { try { fn(msg); } catch (e) { console.error(e); } }
    }
    _connect() {
      let ws;
      try { ws = new WebSocket(this.url); } catch (e) { return this._later(); }
      this.ws = ws;
      ws.onopen = () => { this.connected = true; this.retry = 500; this._emit('connection', { type: 'connection', connected: true }); };
      ws.onclose = () => {
        if (this.connected) this._emit('connection', { type: 'connection', connected: false });
        this.connected = false;
        this._later();
      };
      ws.onerror = () => {};
      ws.onmessage = (ev) => {
        let msg; try { msg = JSON.parse(ev.data); } catch (e) { return; }
        this._emit(msg.type, msg);
      };
    }
    _later() {
      clearTimeout(this._t);
      this._t = setTimeout(() => this._connect(), this.retry);
      this.retry = Math.min(this.retry * 1.6, 5000);
    }
    send(msg) {
      if (this.ws && this.ws.readyState === WebSocket.OPEN) { this.ws.send(JSON.stringify(msg)); return true; }
      return false;
    }
  }
  global.BlinkSocket = BlinkSocket;
})(window);
