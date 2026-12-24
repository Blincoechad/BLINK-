/*
 * HUD logic: live panels (time, weather, next event, inbox, quota/spend, systems),
 * scrolling transcript, text command box, push-to-talk / mute / stop buttons.
 */
(function () {
  'use strict';
  const api = window.blink || {};
  const port = (api.config && api.config.wsPort) || 47823;
  const $ = (id) => document.getElementById(id);

  const orb = new OrbRenderer($('hud-orb'), { particles: 120 });
  orb.start();
  const sock = new BlinkSocket(port);
  let muted = false;

  // ---------------------------------------------------------------- clock
  function tick() {
    const now = new Date();
    $('time').textContent = now.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
    $('date').textContent = now.toLocaleDateString([], { weekday: 'long', month: 'long', day: 'numeric' });
  }
  tick();
  setInterval(tick, 1000);

  // ---------------------------------------------------------------- connection
  sock.on('connection', (m) => {
    $('conn-dot').classList.toggle('off', !m.connected);
    $('conn-text').textContent = m.connected ? 'Online · localhost' : 'Backend offline — start ./run_blink.sh';
    if (m.connected) sock.send({ type: 'snapshot' });
  });

  // ---------------------------------------------------------------- state
  const STATE_LABEL = { idle: 'Idle', listening: 'Listening', thinking: 'Thinking', speaking: 'Speaking', error: 'Alert',
                        controlling: 'Controlling your Mac' };
  function setState(s) {
    orb.setState(s);
    $('orb-state').textContent = STATE_LABEL[s] || s;
  }
  sock.on('state', (m) => { setState(m.state); if (m.muted !== undefined) setMuted(m.muted); });
  sock.on('mic_level', (m) => orb.setMicLevel(m.level));
  sock.on('voice_level', (m) => orb.setVoiceLevel(m.level));

  function setMuted(m) {
    muted = m;
    orb.setMuted(m);
    $('btn-mute').classList.toggle('on', m);
    $('btn-mute').textContent = m ? 'Unmute' : 'Mute';
  }

  // ---------------------------------------------------------------- transcript
  const tx = $('transcript');
  function addLine(who, text, meta = '', proactive = false) {
    if (!text) return;
    const div = document.createElement('div');
    div.className = `line ${who === 'user' ? 'user' : 'blink'}${proactive ? ' proactive' : ''}`;
    const w = document.createElement('span');
    w.className = 'who';
    w.textContent = who === 'user' ? 'You' : 'BLINK';
    if (meta) {
      const m = document.createElement('span');
      m.className = 'meta';
      m.textContent = meta;
      w.appendChild(m);
    }
    const t = document.createElement('span');
    t.className = 'text';
    t.textContent = text;                 // textContent: never inject HTML
    div.append(w, t);
    tx.appendChild(div);
    while (tx.children.length > 120) tx.removeChild(tx.firstChild);
    tx.scrollTop = tx.scrollHeight;
  }
  sock.on('transcript', (m) => addLine(m.who, m.text, m.provider ? m.provider.replace('_', ' ') : '', !!m.proactive));

  // ---------------------------------------------------------------- alerts
  let alertTimer;
  sock.on('alert', (m) => {
    $('alert-bar').textContent = m.text || '';
    clearTimeout(alertTimer);
    alertTimer = setTimeout(() => { $('alert-bar').textContent = ''; }, 8000);
    if (m.level !== 'info') orb.setState('error');
  });
  sock.on('confirm_request', (m) => {
    $('alert-bar').textContent = 'Awaiting confirmation — say "yes" or type it.';
  });
  sock.on('status', (m) => {
    if (m.panel === 'voice') renderSystems({ voice: m });
    if (m.panel === 'latency' && m.first_audio_ms) lastLatency = m;
  });
  let lastLatency = null;
  let lastSnapshot = {};

  // ---------------------------------------------------------------- snapshot → panels
  sock.on('snapshot', (s) => {
    lastSnapshot = s;
    setState(s.state || 'idle');
    setMuted(!!s.muted);
    renderWeather(s.weather, s.location);
    renderEvents(s.next_event, s.events_today, s.calendar_problem);
    $('m-unread').textContent = s.unread_important === null || s.unread_important === undefined ? '—' : s.unread_important;
    renderQuota(s.cost);
    renderSystems(s);
    renderMissing(s.missing || []);
    if (s.transcript && !tx.children.length) s.transcript.forEach((l) => addLine(l.who, l.text, l.provider || '', l.proactive));
  });

  function renderWeather(w, loc) {
    $('w-loc').textContent = loc || '';
    if (!w) { $('w-temp').textContent = '--°'; $('w-cond').textContent = 'unavailable'; return; }
    $('w-temp').textContent = `${w.temp}°`;
    $('w-cond').textContent = `${w.conditions} · feels ${w.feels_like}° · wind ${w.wind_mph} mph`;
    const names = ['Today', 'Tomorrow', 'Next'];
    $('w-days').replaceChildren(...(w.days || []).slice(0, 3).map((d, i) => {
      const el = document.createElement('div');
      el.className = 'day';
      el.textContent = names[i];
      const b = document.createElement('b');
      b.textContent = `${d.high}° / ${d.low}°`;
      el.appendChild(b);
      el.title = `${d.conditions}, ${d.rain_chance ?? 0}% rain`;
      return el;
    }));
  }

  function renderEvents(next, today, problem) {
    if (today === null || today === undefined) {
      $('e-next').textContent = problem ? "Calendar couldn't be read" : 'Calendar not connected';
      $('e-when').textContent = problem || 'Sign in to Google to enable (see README)';
      $('e-today').replaceChildren();
      return;
    }
    $('e-next').textContent = next ? next.summary : 'Nothing else today';
    $('e-when').textContent = next ? `${next.start}${next.location ? ' · ' + next.location : ''}` : '';
    $('e-today').replaceChildren(...today.slice(0, 5).map((e) => {
      const li = document.createElement('li');
      const a = document.createElement('span'); a.textContent = e.start;
      const b = document.createElement('span'); b.textContent = e.summary;
      li.append(a, b);
      return li;
    }));
  }

  function meter(barId, textId, used, limit, label) {
    const pct = limit ? Math.min(1, used / limit) : 0;
    const bar = $(barId);
    bar.style.width = `${(pct * 100).toFixed(1)}%`;
    bar.className = pct >= 1 ? 'full' : pct >= 0.8 ? 'warn' : '';
    $(textId).textContent = label || `${used} / ${limit}`;
  }

  function renderQuota(c) {
    if (!c) return;
    const g = c.groq.dims, cc = c.claude_code.dims;
    meter('q-groq', 'q-groq-t', g.requests_per_day.used, g.requests_per_day.limit);
    meter('q-groq-m', 'q-groq-m-t', g.tokens_per_minute.used, g.tokens_per_minute.limit,
      `${g.tokens_per_minute.used} tok`);
    meter('q-cc', 'q-cc-t', cc.requests_per_day.used, cc.requests_per_day.limit);
    const sub = c.claude_code.subscription || {};
    if (sub.five_hour !== undefined && sub.five_hour !== null) {
      meter('q-sub', 'q-sub-t', Math.round(sub.five_hour * 100), 100, `${Math.round(sub.five_hour * 100)}%`);
    }
    const spend = c.spent_today || 0;
    $('q-spend').textContent = `$${spend.toFixed(2)} today · budget $${(c.budget || 0).toFixed(2)}`;
  }

  function renderSystems(s) {
    const v = s.voice || (lastSnapshot.voice || {});
    const brains = s.brains || lastSnapshot.brains || {};
    const rows = [
      ['Microphone', muted ? 'muted' : (v.mic || '—'), v.mic && v.mic !== 'on'],
      ['Wake word', v.wake_word || '—', false],
      ['Speech-to-text', v.stt || '—', v.stt === 'unavailable'],
      ['Voice', v.tts || '—', false],
      ['Brain mode', s.brain_mode || lastSnapshot.brain_mode || '—', false],
      ['Groq', brains.groq ? 'ready' : 'no key', !brains.groq],
      ['Claude Code', brains.claude_code ? 'ready' : 'missing', !brains.claude_code],
      ['Last brain', (s.last_provider || lastSnapshot.last_provider || '—').replace('_', ' '), false],
    ];
    if (lastLatency) rows.push(['Last reply', `${Math.round(lastLatency.first_audio_ms + (lastLatency.stt_ms || 0))} ms`, false]);
    $('sys').replaceChildren(...rows.flatMap(([k, val, bad]) => {
      const dt = document.createElement('dt'); dt.textContent = k;
      const dd = document.createElement('dd'); dd.textContent = val; if (bad) dd.className = 'bad';
      return [dt, dd];
    }));
  }

  function renderMissing(list) {
    $('setup-count').textContent = list.length ? `${list.length} optional` : 'all set';
    $('missing').replaceChildren(...list.map((m) => {
      const li = document.createElement('li'); li.textContent = m; return li;
    }));
  }

  // ---------------------------------------------------------------- input
  $('cmd-form').addEventListener('submit', (e) => {
    e.preventDefault();
    const text = $('cmd').value.trim();
    if (!text) return;
    if (!sock.send({ type: 'text', text })) { $('alert-bar').textContent = 'Backend offline.'; return; }
    $('cmd').value = '';
  });
  $('btn-ptt').addEventListener('click', () => sock.send({ type: 'ptt' }));
  $('btn-mute').addEventListener('click', () => sock.send({ type: 'mute', muted: !muted }));
  $('btn-stop').addEventListener('click', () => sock.send({ type: 'stop' }));
  $('btn-env').addEventListener('click', () => api.openEnv && api.openEnv());
  window.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') sock.send({ type: 'stop' });
    if (e.key === '/' && document.activeElement !== $('cmd')) { e.preventDefault(); $('cmd').focus(); }
  });
  if (api.onCommand) api.onCommand((cmd, arg) => {
    if (cmd === 'ptt') sock.send({ type: 'ptt' });
    if (cmd === 'focus-input') $('cmd').focus();
  });
  setInterval(() => sock.send({ type: 'snapshot' }), 60000);
})();
