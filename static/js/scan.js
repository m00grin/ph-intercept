// Target scan: click or tap a ship to lock on and see what its ad-blocker knows
// about the domain. A reticle tracks the ship while the panel is up.
(function () {
  'use strict';

  let root = null, reticle = null, label = null, tether = null, panel = null, body = null;
  let tracked = null, alive = null, raf = 0, reqId = 0, lastX = 0, lastY = 0, lastLabel = '', at = null;

  function el(tag, cls, text) {
    const n = document.createElement(tag);
    if (cls) n.className = cls;
    if (text != null) n.textContent = text;
    return n;
  }

  function fmtSpan(s) {
    s = Math.max(0, s);
    if (s < 60) return Math.round(s) + 's';
    if (s < 3600) return Math.round(s / 60) + 'm';
    if (s < 48 * 3600) return Math.round(s / 3600) + 'h';
    return Math.round(s / 86400) + 'd';
  }

  const now = () => Date.now() / 1000;

  function build() {
    root = el('div', 'scan-root');
    root.addEventListener('click', e => { if (e.target === root) close(); });
    reticle = el('div', 'scan-reticle');
    for (const c of ['tl', 'tr', 'bl', 'br']) reticle.appendChild(el('i', 'scan-ret-' + c));
    label = el('span', 'scan-ret-label', 'LOCK');
    reticle.appendChild(label);
    tether = el('div', 'scan-tether');
    panel = el('div', 'scan-panel');
    panel.setAttribute('role', 'dialog');
    panel.setAttribute('aria-label', 'Target scan');
    panel.addEventListener('click', e => e.stopPropagation());
    root.append(tether, reticle, panel);
    document.body.appendChild(root);
    document.addEventListener('keydown', e => { if (e.key === 'Escape' && isOpen()) close(); });
    window.addEventListener('resize', () => { if (isOpen() && at) place(at[0], at[1]); });
  }

  function row(parent, k, v, cls) {
    const r = el('div', 'scan-row' + (cls ? ' ' + cls : ''));
    r.append(el('span', 'scan-k', k), el('span', 'scan-v', v == null || v === '' ? '--' : String(v)));
    parent.appendChild(r);
  }

  function section(title) {
    const s = el('section', 'scan-sec');
    s.appendChild(el('h3', 'scan-h', title));
    body.appendChild(s);
    return s;
  }

  function bars(parent, items, total) {
    for (const [name, n] of items) {
      const r = el('div', 'scan-bar');
      const fill = el('span', 'scan-bar-fill');
      fill.style.setProperty('--w', Math.max(3, Math.round(100 * n / Math.max(1, total))) + '%');
      r.append(fill, el('span', 'scan-bar-name', name), el('span', 'scan-bar-n', String(n)));
      parent.appendChild(r);
    }
  }

  function header(ent, source) {
    const hostile = ent.type === 'blocked';
    panel.className = 'scan-panel';
    root.classList.toggle('hostile', hostile);
    root.classList.toggle('friendly', !hostile);
    panel.textContent = '';
    const top = el('div', 'scan-top');
    top.appendChild(el('span', 'scan-title', 'TARGET SCAN'));
    if (source && source.name) {
      const src = el('span', 'scan-source');
      if (source.icon) {
        const img = el('img');
        img.src = source.icon; img.alt = ''; img.draggable = false;
        src.appendChild(img);
      }
      src.appendChild(el('span', null, source.name));
      top.appendChild(src);
    }
    const x = el('button', 'scan-x', '×');
    x.setAttribute('aria-label', 'Close scan');
    x.addEventListener('click', close);
    top.appendChild(x);
    const name = window.HIDE_DOMAIN ? el('div', 'scan-domain hidden', 'Domain hidden') : el('div', 'scan-domain' + (ent.domain.length > 60 ? ' long' : ''), ent.domain);
    const tag = el('div', 'scan-tag', hostile ? 'BLOCKED' : (ent.source === 'cache' ? 'ALLOWED / CACHED' : 'ALLOWED'));
    body = el('div', 'scan-body');
    panel.append(top, name, tag, body);
  }

  function loading() {
    const l = el('div', 'scan-loading');
    l.append(el('div', 'scan-load-txt', 'SCANNING'), el('div', 'scan-load-bar'));
    body.appendChild(l);
  }

  function shortList(address) {
    try {
      const u = new URL(address);
      const parts = u.pathname.split('/').filter(Boolean);
      return { name: parts.slice(-2).join('/') || u.hostname, host: u.hostname };
    } catch (e) {
      return { name: address || '', host: '' };
    }
  }

  function render(ent, data) {
    body.textContent = '';
    if (data.error) {
      row(section('NO SIGNAL'), 'ERROR', data.error, 'warn');
      return finish();
    }

    const q = data.queries;
    if (q) {
      const s = section('ACTIVITY');
      const span = q.since ? ' in ' + fmtSpan(now() - q.since) : '';
      row(s, 'QUERIES', q.total.toLocaleString() + (q.more ? '+' : '') + span);
      if (q.sampled) {
        const of = q.total > q.sampled || q.more ? ` of last ${q.sampled}` : '';
        // 0% and 100% only when it's none or all of them.
        const pct = n => (n === 0 ? 0 : n === q.sampled ? 100 : Math.min(99, Math.max(1, Math.round(100 * n / q.sampled)))) + '%' + of;
        row(s, 'BLOCKED', pct(q.blocked));
        if (q.cache + q.upstream) row(s, 'CACHED', pct(q.cache));
      }
      row(s, 'LAST SEEN', q.last ? fmtSpan(now() - q.last) + ' ago' : null);
      if (q.upstream && q.upstreams.length) row(s, 'UPSTREAM', q.upstreams.map(([t]) => t).join(', '));
      if (q.upstream && q.reply_ms != null) row(s, 'REPLY', q.reply_ms + ' ms avg');
      if (q.cnames.length) row(s, 'CNAME', q.cnames.map(([t]) => t).join(', '));

      if (q.client_count) {
        const c = section(q.client_count === 1 ? 'DEVICE' : `DEVICES (${q.client_count})`);
        if (q.clients.length) bars(c, q.clients, q.sampled);
        else c.appendChild(el('div', 'scan-none', `Seen from ${q.client_count} device${q.client_count === 1 ? '' : 's'}.`));
      }
    }

    const matches = data.matches || [];
    const hostile = ent.type === 'blocked';
    const title = !matches.length ? 'LISTS' : hostile ? 'BLOCKED BY' : matches.some(m => m.allow) ? 'ALLOWED BY' : 'MATCHED BY';
    const why = section(title);
    if (!matches.length) why.appendChild(el('div', 'scan-none', 'Not on any list or rule.'));
    const domain = (ent.domain || '').toLowerCase();
    for (const m of matches) {
      const item = el('div', 'scan-match ' + (m.allow ? 'allow' : 'deny'));
      const l = shortList(m.url);
      item.appendChild(el('span', 'scan-match-name', m.label || l.name || 'List'));
      const sub = [];
      if (l.host) sub.push(l.host);
      if (m.note) sub.push(m.note);
      const target = (m.cname || domain).toLowerCase();
      if (m.cname) sub.push('via CNAME ' + m.cname);
      if (m.pattern && m.pattern.toLowerCase() !== target) sub.push((m.cname ? 'as ' : 'via ') + m.pattern);
      if (m.comment) sub.push('"' + m.comment + '"');
      if (sub.length) item.appendChild(el('span', 'scan-match-sub', sub.join('  ')));
      why.appendChild(item);
    }
    finish();
  }

  function finish() {
    body.querySelectorAll('.scan-sec').forEach((n, i) => n.style.setProperty('--d', (i * 60) + 'ms'));
    panel.classList.add('done');
  }

  function place(mx, my) {
    const W = window.innerWidth, H = window.innerHeight;
    if (W < 560) {
      // Phones: a full-width sheet on the half of the screen away from the ship.
      panel.style.width = (W - 16) + 'px';
      panel.style.left = '8px';
      const ph = panel.offsetHeight;
      panel.style.top = (my > H * 0.45 ? 8 : Math.max(8, H - ph - 8)) + 'px';
      return;
    }
    const pw = Math.min(400, W - 24);
    panel.style.width = pw + 'px';
    let left = mx < W / 2 ? mx + 70 : mx - 70 - pw;
    left = Math.max(12, Math.min(W - pw - 12, left));
    panel.style.left = Math.round(left) + 'px';
    const ph = Math.min(panel.offsetHeight || 480, H - 24);
    panel.style.top = Math.round(Math.max(12, Math.min(H - ph - 12, my - 120))) + 'px';
  }

  function track() {
    raf = requestAnimationFrame(track);
    if (!tracked) return;
    const shot = tracked.state === 'shot';
    const lost = shot || (alive ? !alive() : false);
    const text = lost ? (shot ? 'DESTROYED' : 'OUT OF RANGE') : 'LOCK';
    if (text !== lastLabel) {
      lastLabel = text;
      label.textContent = text;
      reticle.classList.toggle('lost', lost);
    }
    if (!lost) {
      // Whole pixels keep the pixel font sharp.
      lastX = Math.round(tracked.x); lastY = Math.round(tracked.y);
      reticle.style.transform = `translate(${lastX}px, ${lastY}px)`;
    }
    const pr = panel.getBoundingClientRect();
    let px, py;
    if (lastX >= pr.left && lastX <= pr.right) {
      px = Math.max(pr.left + 20, Math.min(pr.right - 20, lastX));
      py = lastY < pr.top ? pr.top : pr.bottom;
    } else {
      px = lastX < pr.left ? pr.left : pr.right;
      py = Math.max(pr.top + 20, Math.min(pr.bottom - 20, lastY));
    }
    const dx = px - lastX, dy = py - lastY;
    tether.style.width = Math.hypot(dx, dy) + 'px';
    tether.style.transform = `translate(${lastX}px, ${lastY}px) rotate(${Math.atan2(dy, dx)}rad)`;
  }

  function isOpen() { return !!root && root.classList.contains('open'); }

  // opts: api (endpoint base), source ({name, icon} or null), alive (() => bool: ship still in play)
  function open(ent, mx, my, opts) {
    const { api, source, alive: isAlive } = opts || {};
    if (!root) build();
    tracked = ent;
    alive = isAlive || null;
    at = [mx, my];
    lastLabel = '';
    header(ent, source);
    loading();
    root.classList.remove('open', 'closing');
    void root.offsetWidth;
    root.classList.add('open');
    place(mx, my);
    cancelAnimationFrame(raf);
    lastX = Math.round(ent.x); lastY = Math.round(ent.y);
    track();
    const snd = k => { if (window.PhSound && window.PhSound.ui) window.PhSound.ui(k); };
    snd('scanStart');
    const id = ++reqId;
    const minDelay = new Promise(r => setTimeout(r, 450));
    const req = fetch(`/api/${api || 'pihole'}/scan?domain=` + encodeURIComponent(ent.domain), { signal: AbortSignal.timeout(15000) })
      .then(r => r.json()).catch(() => ({ error: 'no response' }));
    Promise.all([req, minDelay]).then(([data]) => {
      if (id !== reqId || !isOpen()) return;
      render(ent, data || {});
      snd(data && !data.error ? 'scanDone' : 'scanFail');
      place(mx, my);
    });
  }

  function close() {
    if (!isOpen()) return;
    reqId++;
    if (window.PhSound && window.PhSound.ui) window.PhSound.ui('close');
    if (root.contains(document.activeElement)) document.activeElement.blur();   // or the keys keep going to a button nobody sees
    root.classList.remove('open');
    root.classList.add('closing');
    setTimeout(() => {
      if (isOpen()) return;
      root.classList.remove('closing');
      cancelAnimationFrame(raf);
      tracked = null; alive = null;
    }, 220);
  }

  window.Scan = { open, close, isOpen };
})();
