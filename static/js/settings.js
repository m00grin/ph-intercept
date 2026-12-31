// SETTINGS window: setup that doesn't need the live view in front of you (sound, players).
// Things you set while watching them change stay in the corner panel (hud.js).
//
// It also owns sound's on/off. The sound engine (sound.js and the chip files it loads) is only
// downloaded once someone turns sound on; until then window.PhSound is the no-op stub below.
(function () {
  window.PhSound = { ship() {}, shot() {}, boom() {}, missile() {}, drone() {}, engine() {}, fx() {}, ui() {}, setMenuSounds() {}, ahead() { return 0; } };

  const SOUND_SRC = '/static/js/sound/sound.js?v=' + encodeURIComponent((document.currentScript && document.currentScript.dataset.soundV) || '1');
  const SCAPES = [
    { key: 'nebula',  name: 'NEBULA',     hw: 'PS1', note: 'Soft and warm' },
    { key: 'deep',    name: 'DEEP SPACE', hw: 'PS2', note: 'Low and wide' },
    { key: 'crystal', name: 'CRYSTAL',    hw: 'N64', note: 'Bright and glassy' },
  ];
  const VOL_MIN = -40;
  // What a voice is playing (the engine's voice roles) and its light color: the bed's chord and bass,
  // friendlies, baddies, shots and hits, and the ship's and menus' effects.
  const ROLE_RGB = { 1: '80,220,150', 2: '150,120,255', 3: '110,180,255', 5: '255,110,80', 6: '255,205,90', 7: '200,205,220' };
  const ROLE_KEYS = [[1, 'CHORD'], [2, 'BASS'], [3, 'FRIENDLIES'], [5, 'BADDIES'], [6, 'SHOTS'], [7, 'FX']];

  const read = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) || d; } catch { return d; } };
  const write = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} };
  // ph_sound: on/off and volume (dB, 0 = the measured level). ph_sound_mix: the engine's own saved
  // choices (scape, what plays); written here too while the engine isn't loaded.
  const pref = Object.assign({ on: false, db: 0 }, read('ph_sound', {}));
  pref.db = Math.max(VOL_MIN, Math.min(0, Math.round(+pref.db || 0)));
  const mixPref = () => Object.assign({ scape: 'nebula', enemies: true, friendlies: true, ui: true }, read('ph_sound_mix', {}));
  const setMixPref = patch => write('ph_sound_mix', Object.assign(read('ph_sound_mix', {}), patch));

  let engine = null;
  function loadEngine() {
    if (!engine) engine = new Promise((res, rej) => {
      const s = document.createElement('script');
      s.src = SOUND_SRC;
      s.onload = () => { if (window.PhSound.loaded) res(window.PhSound); else { engine = null; rej(new Error('sound engine missing')); } };
      s.onerror = () => { engine = null; rej(new Error('sound engine failed to load')); };
      document.head.appendChild(s);
    });
    return engine;
  }
  let loadFailed = false;
  async function soundOn(v) {
    loadFailed = false;
    pref.on = v; write('ph_sound', pref);
    if (!v) { if (window.PhSound.loaded) await window.PhSound.setOn(false); return; }
    try {
      const S = await loadEngine();
      if (!pref.on) return;   // turned off again while it downloaded
      S.setVolume(pref.db);
      await S.setOn(true);
    } catch (err) { loadFailed = !window.PhSound.loaded; console.warn('Sound could not start:', err); }
  }
  // Sound left on last visit loads again once the splash has flown, so building the chips doesn't steal its
  // frames. The browser holds it silent until the first click or tap anyway.
  if (pref.on) {
    const later = () => (window.requestIdleCallback ? requestIdleCallback(() => soundOn(true), { timeout: 1000 }) : setTimeout(() => soundOn(true), 0));
    const splash = document.getElementById('splash-canvas');
    if (!splash || !splash.isConnected) later();
    else {
      const mo = new MutationObserver(() => { if (!splash.isConnected) { mo.disconnect(); later(); } });
      mo.observe(splash.parentNode, { childList: true });
    }
  }

  // ── The window ─────────────────────────────────────────────────────
  const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  let overlay = null, win = null, body = null, tabBtns = {}, tab = 'sound', live = null;
  const tabs = () => [['sound', 'AUDIO'], ...(window.TWO_PLAYER_ENABLED !== false && !window.READ_ONLY ? [['players', 'PLAYERS']] : []),
                      ...(window.ADMIN_ENABLED ? [['admin', 'ADMIN']] : [])];

  function build() {
    overlay = h('div'); overlay.id = 'settings-overlay';
    win = h('div'); win.id = 'settings-win';
    win.setAttribute('role', 'dialog'); win.setAttribute('aria-modal', 'true'); win.setAttribute('aria-label', 'Settings');
    const nav = h('div', 'set-tabs'); nav.setAttribute('role', 'tablist');
    // ADMIN sits at the foot of the list, above the version; every other tab stacks from the top.
    for (const [key, label] of tabs()) {
      const b = h('button', 'set-tab' + (key === 'admin' ? ' foot' : ''), label); b.type = 'button'; b.setAttribute('role', 'tab');
      b.addEventListener('click', () => { if (key !== tab) window.PhSound.ui('tap'); show(key); });
      tabBtns[key] = b; nav.append(b);
    }
    // The app's version, quietly at the foot of the tabs.
    if (window.APP_VERSION) nav.append(h('div', 'set-version', 'v' + window.APP_VERSION));
    body = h('div', 'set-body');
    const x = h('button', 'set-close', '✕'); x.type = 'button'; x.setAttribute('aria-label', 'Close settings');
    x.addEventListener('click', close);
    win.append(nav, body, x);
    overlay.append(win);
    // Nothing in here reaches the game underneath; a click on the dimmed space around it closes it.
    for (const ev of ['click', 'mousedown', 'mouseup', 'pointerdown', 'pointerup', 'touchstart', 'touchend', 'mousemove', 'wheel'])
      overlay.addEventListener(ev, e => e.stopPropagation(), { passive: ev.startsWith('touch') || ev === 'wheel' });
    overlay.addEventListener('click', e => { if (e.target === overlay) close(); });
    document.body.append(overlay);
  }

  function show(key) {
    tab = key;
    for (const [k, b] of Object.entries(tabBtns)) { b.classList.toggle('on', k === key); b.setAttribute('aria-selected', String(k === key)); }
    body.replaceChildren();
    stopLive();
    if (key === 'sound') soundTab(); else if (key === 'admin') adminTab(); else playersTab();
  }

  const pill = (checked, label, onChange) => {
    const b = h('button', 'set-pill'); b.type = 'button'; b.setAttribute('role', 'switch'); b.setAttribute('aria-label', label);
    b.setAttribute('aria-checked', String(checked));
    b.addEventListener('click', () => { const v = b.getAttribute('aria-checked') !== 'true'; b.setAttribute('aria-checked', String(v)); window.PhSound.ui(v ? 'on' : 'off'); onChange(v); });
    return b;
  };

  function soundTab() {
    const top = h('div', 'set-row');
    const state = h('span', 'set-state');
    // The chip view dims with the sound, on the audio's own fade times (sound.js FADE_ON_S / FADE_OFF_S).
    let lightsUntil = 0;
    top.append(h('span', 'set-strong', 'AUDIO'), state, pill(pref.on, 'Audio', v => {
      soundOn(v); paintState();
      chip.classList.toggle('off', !v);
      if (!v) lightsUntil = performance.now() + 650;
    }));
    body.append(top, h('div', 'set-hr'));

    const grid = h('div', 'set-scapes'); grid.setAttribute('role', 'radiogroup'); grid.setAttribute('aria-label', 'Mood');
    const cur = window.PhSound.loaded ? window.PhSound.scape() : mixPref().scape;
    for (const sc of SCAPES) {
      const b = h('button', 'set-scape'); b.type = 'button'; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(sc.key === cur));
      b.append(h('span', 'set-scape-name', sc.name), h('span', 'set-note', sc.note), h('span', 'set-tag', sc.hw));
      b.addEventListener('click', () => {
        for (const o of grid.children) o.setAttribute('aria-checked', String(o === b));
        if (window.PhSound.loaded) window.PhSound.setScape(sc.key); else setMixPref({ scape: sc.key });
      });
      grid.append(b);
    }
    body.append(grid);

    const vol = h('div', 'set-row'); vol.style.marginTop = '10px';
    const range = h('input', 'set-vol'); range.type = 'range'; range.min = String(VOL_MIN); range.max = '0'; range.step = '1';
    range.value = String(pref.db); range.setAttribute('aria-label', 'Volume in decibels');
    const db = h('span', 'set-db');
    const paintDb = () => { db.textContent = (pref.db === 0 ? '0' : String(pref.db)) + ' dB'; };
    range.addEventListener('input', () => {
      pref.db = +range.value; paintDb(); write('ph_sound', pref);
      if (window.PhSound.loaded) window.PhSound.setVolume(pref.db);
    });
    paintDb();
    vol.append(h('span', null, 'VOLUME'), range, db);
    body.append(vol, h('div', 'set-hr'));

    const saved = mixPref();
    let enemies = saved.enemies !== false, friendlies = saved.friendlies !== false;
    const plays = () => { if (window.PhSound.loaded) window.PhSound.setPlays(enemies, friendlies); else setMixPref({ enemies, friendlies }); };
    // What plays, on one row: baddies, friendlies, and FX (menus, windows, scans, saves, list updates; the ship's own sounds stay).
    const sw = (label, aria, checked, fn) => { const g = h('span', 'set-play'); g.append(h('span', null, label), pill(checked, aria, fn)); return g; };
    const r1 = h('div', 'set-row set-plays');
    r1.append(sw('BADDIES', 'Baddies', enemies, v => { enemies = v; plays(); }),
              sw('FRIENDLIES', 'Friendlies', friendlies, v => { friendlies = v; plays(); }),
              sw('FX', 'FX: menus, scans, and saves', saved.ui !== false, v => {
                if (window.PhSound.loaded) window.PhSound.setMenuSounds(v); else setMixPref({ ui: v });
                if (v) window.PhSound.ui('on'); // the switch's own sound was held while menu sounds were off
              }));
    body.append(r1, h('div', 'set-hr'));

    // Hardware: one light per hardware voice, lit by its real envelope level and colored by
    // what it's playing right now.
    const head = h('div', 'set-row set-head'); const count = h('span', 'set-strong');
    head.append(h('span', null, 'HARDWARE'), count);
    const rows = [0, 1].map(() => {
      const row = h('div', 'set-chip'), name = h('span', 'set-chip-name'), leds = h('div', 'set-leds');
      const cells = Array.from({ length: 24 }, () => leds.appendChild(h('span', 'set-led')));
      row.append(name, leds); return { row, name, cells };
    });
    const legend = h('div', 'set-legend');
    for (const [k, label] of ROLE_KEYS) { const it = h('span', null, label); it.prepend(h('i', 'set-led')); it.firstChild.style.background = `rgb(${ROLE_RGB[k]})`; legend.append(it); }
    // The spec sheet (chord, chip, reverb, clock, sample memory, output), or 'Audio is off.' once it has faded.
    const facts = h('div', 'set-spec');
    const chip = h('div', 'set-chip-live' + (pref.on ? '' : ' off'));
    chip.append(head, ...rows.map(r => r.row), legend, facts);
    body.append(chip);

    // TAP TO START only once the browser has really held the audio for a moment; a context that's just
    // starting or resuming passes through 'waiting' for a few frames.
    let waitingSince = 0;
    function paintState() {
      let s = !pref.on ? 'off' : window.PhSound.loaded ? window.PhSound.state() : loadFailed ? 'error' : 'starting';
      if (s === 'waiting') { waitingSince = waitingSince || performance.now(); if (performance.now() - waitingSince < 1200) s = 'starting'; }
      else waitingSince = 0;
      state.textContent = { off: '', starting: 'STARTING', waiting: 'TAP TO START', on: 'ON', stale: 'RELOAD THE PAGE', error: 'FAILED' }[s] || '';
      state.className = 'set-state' + (s === 'on' ? ' on' : s === 'waiting' || s === 'stale' || s === 'error' ? ' warn' : '');
    }
    // Brightness follows the voice's envelope in three steps, so the lights read as levels, not flicker.
    const lit = (v, role) => v <= 0.03 ? '' : `rgba(${ROLE_RGB[role] || ROLE_RGB[3]},${v > 0.66 ? 0.95 : v > 0.33 ? 0.6 : 0.3})`;
    function paint() {
      paintState();
      // Lights follow the real chip while it plays, including its fade-out after sound is switched off.
      const S = window.PhSound, running = S.loaded && (pref.on ? S.state() === 'on' : performance.now() < lightsUntil);
      const view = running ? S.chipView() : null;
      // Off and faded: back to a clean 'Audio is off.' (not the last mood's details, dimmed).
      const info = view || (pref.on && S.loaded && S.chipView().spec.length ? S.chipView() : null);
      let n = 0;
      rows.forEach((r, c) => {
        r.name.textContent = info ? info.rows[c] : '';
        r.cells.forEach((cell, k) => {
          const i = c * 24 + k, v = view ? view.env[i] / 0x7FFF : 0;
          if (v > 0.03) n++;
          const bg = lit(v, view && view.roles[i]);
          if (cell.style.background !== bg) cell.style.background = bg;
        });
      });
      count.textContent = view ? `${n} / 48` : '';
      const spec = info ? info.spec : [], key = info ? spec.map(r => r.join(':')).join('|') : pref.on ? '' : 'off';
      if (facts.dataset.key !== key) {
        facts.dataset.key = key;
        facts.replaceChildren(...(info ? spec.flatMap(([k, v]) => [h('span', 'set-spec-k', k), h('span', 'set-spec-v', v)])
                                       : pref.on ? [] : [h('span', 'set-spec-off', 'Audio is off.')]));
      }
    }
    paint();
    live = setInterval(paint, 66);
  }
  function stopLive() { if (live) { clearInterval(live); live = null; } }

  // 2-player mode: the same switch the old 2-player window had, in this window's style.
  let p2Changed = false;
  function playersTab() {
    const top = h('div', 'set-row'), state = h('span', 'set-state');
    let st = null, busy = false, err = '';
    const sw = pill(false, '2-player mode', async v => {
      if (busy || !st) { paint(); return; }
      busy = true; err = ''; paint();
      try {
        const r = await fetch('/api/2p/mode', { method: 'POST', headers: { 'Content-Type': 'application/json' },
                                                 body: JSON.stringify({ mode: v ? 'local' : 'off' }) });
        const res = await r.json();
        if (res.error) err = String(res.error);
        else {
          st = res; p2Changed = true;
          if (!isOpen()) { p2Changed = false; if (window._game2PReconnect) window._game2PReconnect(); }   // closed before the answer came
        }
      } catch { err = 'Request failed'; }
      busy = false; paint();
    });
    top.append(h('span', 'set-strong', '2-PLAYER MODE'), state, sw);
    const info = h('div', 'set-note'), error = h('div', 'set-note set-error');
    info.style.marginTop = '10px';
    body.append(top, h('div', 'set-hr'), info, error);
    function paint() {
      const on = !!st && st.mode !== 'off';
      sw.setAttribute('aria-checked', String(on));
      sw.disabled = busy || !st;
      state.textContent = !st ? '' : busy ? '…' : on ? 'ON' : 'OFF';
      state.className = 'set-state' + (on && !busy ? ' on' : '');
      const p2 = window.P2_PROVIDER === undefined ? window.PROVIDER : window.P2_PROVIDER;
      const name = { adguard: 'AdGuard Home', technitium: 'Technitium', blocky: 'Blocky', telltale: 'TelltaleDNS', '': 'ad-blocker' }[p2] || 'Pi-hole';
      info.textContent = !st ? 'Checking…'
        : on ? (p2 === (window.PROVIDER || 'pihole') ? `A second ${name} is connected.` : `Player 2: ${name} is connected.`)
        : 'Watch a second ad-blocker side by side with the first.';
      error.textContent = err;
    }
    paint();
    fetch('/api/2p/status').then(r => r.json()).then(j => { st = j; paint(); }).catch(() => { err = 'Could not read 2-player status'; paint(); });
  }

  // ADMIN_KEY: this browser types the key once and sees and does everything; everyone else stays
  // as the compose set them. The server checks the key and keeps the unlock in a cookie only it reads.
  // The new view is applied in place (no reload), and the window rebuilds for the tabs it now allows.
  // Locking or unlocking counts for this browser's other tabs too: they share the cookie, and a tab left open
  // would keep showing names after a LOCK.
  const otherTabs = 'BroadcastChannel' in window ? new BroadcastChannel('ph-admin') : null;
  if (otherTabs) otherTabs.onmessage = e => {
    if (window._gameApplyView) window._gameApplyView(e.data);
    if (isOpen()) close();
    if (overlay) { overlay.remove(); overlay = null; tabBtns = {}; }
  };
  function adminTab() {
    const unlocked = !!window.ADMIN;
    const top = h('div', 'set-row'), state = h('span', 'set-state' + (unlocked ? ' on' : ''), unlocked ? 'UNLOCKED' : 'LOCKED');
    top.append(h('span', 'set-strong', 'ADMIN'), state);
    const info = h('div', 'set-note', unlocked ? 'Showing names, domains, and controls on this browser.'
                                               : 'Shows names, domains, and controls on this browser.');
    info.style.margin = '10px 0';
    const error = h('div', 'set-note set-error');
    body.append(top, h('div', 'set-hr'), info);
    const post = async (path, payload) => {
      const r = await fetch(path, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload || {}) });
      let res = {}; try { res = await r.json(); } catch {}
      return { status: r.status, res };
    };
    const apply = res => {
      if (window._gameApplyView) window._gameApplyView(res);
      if (otherTabs) otherTabs.postMessage(res);
      const wasOpen = isOpen();
      overlay.remove(); overlay = null; tabBtns = {};
      if (!wasOpen) return;
      build(); overlay.classList.add('open'); show('admin');
      (tabBtns.admin || win).focus();
    };
    const row = h('div', 'set-row');
    if (unlocked) {
      const lock = h('button', 'set-btn', 'LOCK'); lock.type = 'button';
      lock.addEventListener('click', async () => {
        lock.disabled = true; error.textContent = '';
        try {
          const { status, res } = await post('/api/admin/lock');
          if (status === 200) { apply(res); return; }
          error.textContent = 'Couldn’t lock. Try again.';
        } catch { error.textContent = 'Couldn’t reach the server.'; }
        lock.disabled = false;
      });
      row.append(lock);
      body.append(row, error);
      return;
    }
    // A plain text field drawn as dots, not a password field, so browsers and password managers
    // don't offer to save it. Where the dots aren't supported, it falls back to a password field
    // with the managers' own opt-out attributes.
    const field = h('input', 'set-key');
    field.type = CSS.supports('-webkit-text-security', 'disc') ? 'text' : 'password';
    Object.assign(field, { name: 'ph-unlock', autocomplete: 'off', spellcheck: false, placeholder: 'Key' });
    for (const [k, v] of [['aria-label', 'Admin key'], ['autocapitalize', 'off'], ['autocorrect', 'off'], ['data-1p-ignore', ''],
                          ['data-lpignore', 'true'], ['data-bwignore', 'true'], ['data-form-type', 'other']]) field.setAttribute(k, v);
    const go = h('button', 'set-btn', 'UNLOCK'); go.type = 'button'; go.disabled = true;
    let busy = false;
    const paint = () => { go.disabled = busy || !field.value.trim(); };
    const setState = (text, warn) => { state.textContent = text; state.className = 'set-state' + (warn ? ' warn' : ''); };
    field.addEventListener('input', () => { if (state.textContent !== 'LOCKED') setState('LOCKED'); error.textContent = ''; paint(); });
    const submit = async () => {
      if (go.disabled) return;
      busy = true; paint(); error.textContent = '';
      try {
        const { status, res } = await post('/api/admin/unlock', { key: field.value });
        if (status === 200) { apply(res); return; }
        field.value = '';
        if (status === 403) setState('WRONG KEY', true);
        else if (status === 429) { setState('LOCKED'); error.textContent = 'Too many tries. Wait a few minutes.'; }
        else error.textContent = res.error || 'Couldn’t unlock. Try again.';
      } catch { error.textContent = 'Couldn’t reach the server.'; }
      busy = false; paint(); field.focus();
    };
    field.addEventListener('keydown', e => { if (e.key === 'Enter') { e.preventDefault(); submit(); } });
    go.addEventListener('click', submit);
    row.append(field, go);
    body.append(row, error);
    setTimeout(() => field.focus(), 0);
  }

  let lastFocus = null;
  function open(which) {
    if (!overlay) build();
    lastFocus = document.activeElement;
    overlay.classList.add('open');
    window.PhSound.ui('open');
    // Always opens on SOUND unless a caller asks for a tab (the old 2-player entry asks for PLAYERS).
    show(which && tabBtns[which] ? which : 'sound');
    (tabBtns[tab] || win).focus();
  }
  function close() {
    if (!overlay || !overlay.classList.contains('open')) return;
    overlay.classList.remove('open');
    window.PhSound.ui('close');
    stopLive();
    if (p2Changed && window._game2PReconnect) window._game2PReconnect();
    p2Changed = false;
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  const isOpen = () => !!overlay && overlay.classList.contains('open');
  // Escape closes the window first (before the page's own Escape, which can leave for RETURN_URL).
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && isOpen()) { e.stopPropagation(); e.preventDefault(); close(); } }, true);

  // A tiny tick for any other click on a control in the SETTINGS or HANGAR windows or a ship scan, a moment later so a control's own
  // sound (a switch, a tab, opening, closing, saving) plays instead.
  document.addEventListener('click', e => {
    const el = e.target.closest && e.target.closest('button, summary, [role="radio"], [role="switch"], input, select, label');
    // Not the mood cards: switching mood is heard as its own crossfade.
    if (el && !el.closest('.set-scape') && el.closest('#settings-win, #hangar-win, .scan-panel')) setTimeout(() => window.PhSound.ui('tick'), 40);
  }, true); // capture: the scan panel stops its clicks from bubbling

  window.PhSettings = { open, close, isOpen };
  window.open2PModal = () => open('players');
})();
