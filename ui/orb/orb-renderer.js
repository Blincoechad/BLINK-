/*
 * BLINK holographic orb — canvas 2D, requestAnimationFrame, no libraries.
 * Shared by the 200×200 corner orb and the large orb in the HUD.
 *
 *   const orb = new OrbRenderer(canvasElement);
 *   orb.setState('idle' | 'listening' | 'thinking' | 'speaking' | 'error');
 *   orb.setMicLevel(0..1); orb.setVoiceLevel(0..1); orb.setMuted(true|false);
 *
 * Palette: #00B4FF (primary), #4FD8FF (highlight), #0A1A2F (deep glow).
 * When idle it draws about 12 times a second (it's on screen all day); any other state, a change of
 * mute, or the mouse over it brings back full speed at once. Movement is by elapsed time, so it looks
 * equally fast either way.
 *
 * Everything is drawn relative to the canvas size, so it scales from 200px to 600px.
 */
(function (global) {
  'use strict';

  const BLUE = [0, 180, 255];
  const CYAN = [79, 216, 255];
  const AMBER = [255, 176, 32];
  const RED = [255, 59, 78];
  const GREEN = [60, 255, 190];      // controlling the Mac
  const TAU = Math.PI * 2;
  const REST_MS = 75;               // wait between idle frames; the next screen refresh makes it ~83 ms
  const SETTLE_MS = 1500;           // stay at full speed this long after a change, so it glides into idle

  const lerp = (a, b, t) => a + (b - a) * t;
  const mix = (c1, c2, t) => [lerp(c1[0], c2[0], t), lerp(c1[1], c2[1], t), lerp(c1[2], c2[2], t)];
  const rgba = (c, a) => `rgba(${c[0] | 0},${c[1] | 0},${c[2] | 0},${a})`;

  // Per-state targets. The renderer eases toward these every frame, so changes glide.
  const STATES = {
    idle:      { spin: 0.25, tight: 1.00, glow: 0.55, particles: 0.55, breathe: 1, trail: 0 },
    listening: { spin: 0.45, tight: 1.06, glow: 0.85, particles: 0.85, breathe: 0, trail: 0 },
    thinking:  { spin: 2.40, tight: 0.86, glow: 0.90, particles: 1.00, breathe: 0, trail: 1 },
    speaking:  { spin: 0.70, tight: 1.00, glow: 1.00, particles: 0.90, breathe: 0, trail: 0 },
    error:     { spin: 0.30, tight: 1.00, glow: 1.00, particles: 0.60, breathe: 0, trail: 0 },
    controlling: { spin: 1.20, tight: 0.92, glow: 0.95, particles: 0.80, breathe: 0, trail: 0.6 },
  };

  class OrbRenderer {
    constructor(canvas, opts = {}) {
      this.canvas = canvas;
      this.ctx = canvas.getContext('2d');
      this.state = 'idle';
      this.mic = 0; this.micSmooth = 0;
      this.voice = 0; this.voiceSmooth = 0;
      this.muted = false; this.mutedMix = 0;
      this.errorUntil = 0; this.alertMix = 0; this.controlMix = 0;
      this.p = Object.assign({}, STATES.idle);
      this.angle = 0;
      this.ripples = [];
      this.lastRipple = 0;
      this.particleCount = opts.particles || 70;
      this.running = false;
      this.hover = false;
      this.busyUntil = 0;            // full speed until then
      this._timer = null;
      this._tick = (now) => {
        if (!this.running) return;
        this._frame(now);
        this._next();
      };
      canvas.addEventListener('mouseenter', () => { this.hover = true; this._wake(); });
      canvas.addEventListener('mouseleave', () => { this.hover = false; });
      this._resize();
      this._makeParticles();
      this._makeRings();
      global.addEventListener('resize', () => this._resize());
    }

    // ------------------------------------------------------------------ public API
    setState(s) {
      if (!STATES[s]) return;
      const now = performance.now();
      if (s === 'error') this.errorUntil = now + 900;  // brief amber flash
      if (s !== this.state || s === 'error') this.busyUntil = Math.max(now, this.errorUntil) + SETTLE_MS;
      this.state = s;
      this._wake();
    }
    setMicLevel(v) { this.mic = Math.max(0, Math.min(1, v || 0)); }
    setVoiceLevel(v) { this.voice = Math.max(0, Math.min(1, v || 0)); }
    setMuted(m) {
      if (this.muted !== !!m) this.busyUntil = Math.max(this.busyUntil, performance.now() + SETTLE_MS);
      this.muted = !!m;
      this._wake();
    }
    start() {
      if (this.running) return;
      this.running = true;
      this.last = performance.now();
      requestAnimationFrame(this._tick);
    }
    stop() { this.running = false; clearTimeout(this._timer); this._timer = null; }

    // ------------------------------------------------------------------ frame rate
    _resting() { return this.state === 'idle' && !this.hover && performance.now() > this.busyUntil; }
    _next() {
      if (!this._resting()) { requestAnimationFrame(this._tick); return; }
      this._timer = setTimeout(() => { this._timer = null; requestAnimationFrame(this._tick); }, REST_MS);
    }
    _wake() {
      if (this._timer === null || this._resting()) return;
      clearTimeout(this._timer);     // cut the idle wait short
      this._timer = null;
      requestAnimationFrame(this._tick);
    }

    // ------------------------------------------------------------------ setup
    _resize() {
      const dpr = Math.min(global.devicePixelRatio || 1, 2);
      const rect = this.canvas.getBoundingClientRect();
      const css = Math.max(50, Math.min(rect.width || 200, rect.height || 200));
      this.size = css;
      this.canvas.width = css * dpr;
      this.canvas.height = css * dpr;
      this.ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      this.R = css / 2;              // half-size
      this._sprites = {};            // bloom sprites are rebuilt lazily for the new size
    }

    _makeParticles() {
      this.particles = [];
      for (let i = 0; i < this.particleCount; i++) {
        this.particles.push({
          a: Math.random() * TAU,
          r: 0.28 + Math.random() * 0.62,      // fraction of the orb radius
          speed: (0.15 + Math.random() * 0.6) * (Math.random() < 0.5 ? -1 : 1),
          size: 0.4 + Math.random() * 1.2,
          phase: Math.random() * TAU,
          tw: 1 + Math.random() * 3,           // twinkle speed
        });
      }
    }

    _makeRings() {
      // r = fraction of radius, seg = [startFraction, lengthFraction] arcs, dir = spin direction
      this.rings = [
        { r: 0.86, w: 1.0, dir: 1, mult: 0.35, alpha: 0.55, seg: [[0, 0.22], [0.27, 0.10], [0.42, 0.30], [0.78, 0.16]] },
        { r: 0.74, w: 2.2, dir: -1, mult: 0.60, alpha: 0.85, seg: [[0, 0.12], [0.18, 0.28], [0.52, 0.06], [0.64, 0.30]] },
        { r: 0.63, w: 1.2, dir: 1, mult: 1.00, alpha: 0.70, seg: [[0, 0.45], [0.50, 0.45]] },
        { r: 0.52, w: 3.0, dir: -1, mult: 1.40, alpha: 0.55, seg: [[0.05, 0.08], [0.30, 0.08], [0.55, 0.08], [0.80, 0.08]] },
        { r: 0.43, w: 0.8, dir: 1, mult: 2.00, alpha: 0.60, seg: [[0, 1]] },
      ];
    }

    _glow(color) {
      // Pre-rendered soft bloom sprite (cheaper than shadowBlur every frame), one per colour.
      const key = color.join(',') + '@' + this.size;
      this._sprites = this._sprites || {};
      if (this._sprites[key]) return this._sprites[key];
      const s = Math.ceil(this.size);
      const c = document.createElement('canvas');
      c.width = c.height = s;
      const g = c.getContext('2d');
      const grad = g.createRadialGradient(s / 2, s / 2, 0, s / 2, s / 2, s / 2);
      grad.addColorStop(0.00, rgba(color, 0.55));
      grad.addColorStop(0.25, rgba(color, 0.22));
      grad.addColorStop(0.55, rgba([10, 26, 47], 0.18));
      grad.addColorStop(1.00, rgba([10, 26, 47], 0));
      g.fillStyle = grad;
      g.fillRect(0, 0, s, s);
      this._sprites[key] = c;
      return c;
    }

    // ------------------------------------------------------------------ frame
    _frame(now) {
      const dt = Math.min(0.15, (now - this.last) / 1000);   // above an idle frame, so idle isn't slowed down
      this.last = now;
      const t = now / 1000;
      const target = STATES[this.state] || STATES.idle;
      const ease = 1 - Math.pow(0.02, dt);  // frame-rate independent easing
      for (const k in target) this.p[k] = lerp(this.p[k], target[k], ease);
      this.micSmooth = lerp(this.micSmooth, this.mic, 1 - Math.pow(0.0005, dt));
      this.voiceSmooth = lerp(this.voiceSmooth, this.voice, 1 - Math.pow(0.0001, dt));
      this.mutedMix = lerp(this.mutedMix, this.muted ? 1 : 0, ease);
      const alerting = now < this.errorUntil;
      this.alertMix = lerp(this.alertMix, alerting ? 1 : 0, 1 - Math.pow(alerting ? 1e-6 : 0.01, dt));
      if (!alerting && this.state === 'error') this.state = 'idle';
      this.controlMix = lerp(this.controlMix, this.state === 'controlling' ? 1 : 0, ease);

      this.angle += dt * this.p.spin;

      const ctx = this.ctx, R = this.R, cx = R, cy = R;
      const color = mix(mix(BLUE, GREEN, this.controlMix), AMBER, this.alertMix);
      const hi = mix(mix(CYAN, [170, 255, 225], this.controlMix), [255, 214, 140], this.alertMix);

      // Reactivity
      const breathe = this.p.breathe * (Math.sin(t * 1.6) * 0.5 + 0.5);
      const listen = this.state === 'listening' ? this.micSmooth : 0;
      const speak = this.state === 'speaking' ? this.voiceSmooth : 0;
      const pulse = 1 + breathe * 0.04 + listen * 0.10 + speak * 0.12;
      const scale = this.p.tight * pulse;

      ctx.clearRect(0, 0, this.size, this.size);

      // Bloom
      ctx.globalCompositeOperation = 'lighter';
      const glowAmt = this.p.glow * (0.75 + breathe * 0.2 + listen * 0.4 + speak * 0.5);
      const gs = this.size * (0.95 + speak * 0.1);
      ctx.globalAlpha = Math.min(1, glowAmt) * (1 - this.alertMix);
      ctx.drawImage(this._glow(BLUE), cx - gs / 2, cy - gs / 2, gs, gs);
      if (this.alertMix > 0.01) {
        ctx.globalAlpha = Math.min(1, glowAmt) * this.alertMix;
        ctx.drawImage(this._glow(AMBER), cx - gs / 2, cy - gs / 2, gs, gs);
      }
      ctx.globalAlpha = 1;

      // Listening ripples: rings that expand outward with the voice
      if (this.state === 'listening' && listen > 0.08 && now - this.lastRipple > 140) {
        this.ripples.push({ r: 0.45, a: Math.min(1, listen * 1.6) });
        this.lastRipple = now;
      }
      for (const rp of this.ripples) {
        rp.r += dt * 0.55;
        rp.a -= dt * 1.1;
        if (rp.a > 0) {
          ctx.strokeStyle = rgba(hi, rp.a * 0.6);
          ctx.lineWidth = 1.2;
          ctx.beginPath();
          ctx.arc(cx, cy, R * rp.r, 0, TAU);
          ctx.stroke();
        }
      }
      this.ripples = this.ripples.filter((rp) => rp.a > 0 && rp.r < 1.0);

      // Tick marks around the outside (HUD dial)
      const ticks = 72;
      ctx.strokeStyle = rgba(color, 0.35);
      ctx.lineWidth = 1;
      ctx.beginPath();
      for (let i = 0; i < ticks; i++) {
        const a = (i / ticks) * TAU - this.angle * 0.15;
        const long = i % 6 === 0;
        const r1 = R * 0.93 * scale, r2 = R * (long ? 0.885 : 0.91) * scale;
        ctx.moveTo(cx + Math.cos(a) * r1, cy + Math.sin(a) * r1);
        ctx.lineTo(cx + Math.cos(a) * r2, cy + Math.sin(a) * r2);
      }
      ctx.stroke();

      // Concentric rotating segmented rings
      ctx.lineCap = 'round';
      for (const ring of this.rings) {
        const wobble = 1 + (listen * 0.08 + speak * 0.06) * Math.sin(t * 6 + ring.r * 10);
        const r = R * ring.r * scale * wobble;
        const rot = this.angle * ring.mult * ring.dir;
        ctx.strokeStyle = rgba(ring.alpha > 0.7 ? hi : color, ring.alpha * (0.75 + speak * 0.25 + listen * 0.25));
        ctx.lineWidth = ring.w * (this.size / 200) * (1 + speak * 0.6);
        for (const [s, len] of ring.seg) {
          const a0 = rot + s * TAU;
          ctx.beginPath();
          ctx.arc(cx, cy, r, a0, a0 + len * TAU);
          ctx.stroke();
        }
      }

      // Orbiting particle trail while thinking
      if (this.p.trail > 0.02) {
        const head = t * 4.2;
        for (let i = 0; i < 26; i++) {
          const a = head - i * 0.07;
          const rr = R * 0.69 * scale;
          ctx.fillStyle = rgba(hi, this.p.trail * (1 - i / 26) * 0.95);
          ctx.beginPath();
          ctx.arc(cx + Math.cos(a) * rr, cy + Math.sin(a) * rr, (2.2 - i * 0.07) * (this.size / 200), 0, TAU);
          ctx.fill();
          const b = -head * 0.8 - i * 0.06;
          const rr2 = R * 0.47 * scale;
          ctx.fillStyle = rgba(color, this.p.trail * (1 - i / 26) * 0.6);
          ctx.beginPath();
          ctx.arc(cx + Math.cos(b) * rr2, cy + Math.sin(b) * rr2, (1.4 - i * 0.045) * (this.size / 200), 0, TAU);
          ctx.fill();
        }
      }

      // Particle shimmer
      for (const pt of this.particles) {
        pt.a += dt * pt.speed * (0.4 + this.p.spin * 0.6);
        const tw = 0.5 + 0.5 * Math.sin(t * pt.tw + pt.phase);
        const r = R * pt.r * scale * (1 + speak * 0.08 * Math.sin(t * 9 + pt.phase));
        const alpha = this.p.particles * tw * 0.8;
        if (alpha < 0.03) continue;
        ctx.fillStyle = rgba(tw > 0.85 ? [220, 245, 255] : hi, alpha);
        ctx.beginPath();
        ctx.arc(cx + Math.cos(pt.a) * r, cy + Math.sin(pt.a) * r, pt.size * (this.size / 200), 0, TAU);
        ctx.fill();
      }

      // Inner glowing core
      const coreR = R * 0.30 * scale * (1 + speak * 0.35 + listen * 0.15 + breathe * 0.05);
      const core = ctx.createRadialGradient(cx, cy, 0, cx, cy, coreR);
      core.addColorStop(0.00, 'rgba(235,250,255,0.95)');
      core.addColorStop(0.22, rgba(hi, 0.85));
      core.addColorStop(0.55, rgba(color, 0.45));
      core.addColorStop(1.00, rgba(color, 0));
      ctx.fillStyle = core;
      ctx.beginPath();
      ctx.arc(cx, cy, coreR, 0, TAU);
      ctx.fill();

      // Hexagonal reticle inside the core (subtle)
      ctx.strokeStyle = rgba(hi, 0.35 + speak * 0.3);
      ctx.lineWidth = 0.8;
      ctx.beginPath();
      for (let i = 0; i <= 6; i++) {
        const a = (i / 6) * TAU + this.angle * 0.5;
        const rr = R * 0.17 * scale;
        const x = cx + Math.cos(a) * rr, y = cy + Math.sin(a) * rr;
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      }
      ctx.stroke();

      // Muted: red ring (the spec's visible mute indicator)
      ctx.globalCompositeOperation = 'source-over';
      if (this.mutedMix > 0.02) {
        ctx.strokeStyle = rgba(RED, 0.9 * this.mutedMix);
        ctx.lineWidth = 2.5 * (this.size / 200);
        ctx.beginPath();
        ctx.arc(cx, cy, R * 0.965, 0, TAU);
        ctx.stroke();
      }
    }
  }

  global.OrbRenderer = OrbRenderer;
})(window);
