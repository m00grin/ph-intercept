// HANGAR window: draw your own ships over the running game, in the SETTINGS window's style.
// Loaded the first time someone opens it (ships.js), together with hangar-store.js.
//
// Mouse, touch, and keyboard all draw: tap or drag to use the tool, right-click (or the ERASE
// tool) to take away; with the drawing focused, arrow keys move a cursor and Space uses the tool.
// Every change is kept in this browser a moment later (drafts), so closing never loses a drawing.
(function () {
  'use strict';
  const PX = 3;                                    // game pixel size (game-bitmaps.js)
  const LIMITS = { min: 3, cols: 29, rows: 40, ships: 12, flares: 8, guns: 8, quotes: 8, quoteLen: 140, name: 10 };
  const PALETTE = window.Ships.PALETTE;            // index 1 to 24 -> "r,g,b"
  const MARK = { laser: '240,180,76', beam: '255,221,68', seeker: '255,120,200', flare: '110,180,255', split: '150,120,255' };
  const FINE = matchMedia('(hover: hover) and (pointer: fine)').matches;
  const TOOLS = [
    ['draw', 'DRAW', 'D', 'Tap or drag to paint.' + (FINE ? ' Right-click rubs out.' : '')],
    ['fill', 'FILL', 'B', 'Tap to fill a patch of one color.'],
    ['rect', 'BOX', 'R', 'Drag to draw a box.'],
    ['oval', 'CIRCLE', 'C', 'Drag to draw a circle or oval.'],
    ['pick', 'PICK', 'I', 'Tap a pixel to paint with its color.'],
    ['erase', 'ERASE', 'E', 'Tap or drag to rub pixels out.'],
    ['guns', 'GUNS', 'G', 'Tap to add a gun, or tap one to change it.' + (FINE ? ' Right-click removes.' : '')],
    ['flare', 'ENGINES', 'F', 'Tap to add an engine, or tap one to change it.' + (FINE ? ' Right-click removes.' : '')],
    ['split', 'SPLIT', 'S', 'Tap a row: from there down, the ship draws over its engines, like an engine bell.'],
  ];
  const PAINT_TOOLS = ['draw', 'fill', 'rect', 'oval', 'pick'];
  const GUN_NOTES = {
    laser: 'Fires at every threat. Small ones get one laser at a time.',
    beam: 'Waits for big threats, then fires a beam with the lasers.',
    seeker: 'Waits for big threats, then sends homing shots.',
  };

  const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const btn = (label, cls, onClick, title) => {
    const b = h('button', 'hg-btn' + (cls ? ' ' + cls : ''), label); b.type = 'button';
    if (title) { b.title = title; b.setAttribute('aria-label', title); }
    if (onClick) b.addEventListener('click', onClick);
    return b;
  };
  const sw = (label, on, onChange) => {
    const b = h('button', 'hg-sw'); b.type = 'button'; b.setAttribute('role', 'switch'); b.setAttribute('aria-checked', String(on));
    b.append(h('span', 'hg-pill'), h('span', null, label));
    b.addEventListener('click', () => { const v = b.getAttribute('aria-checked') !== 'true'; b.setAttribute('aria-checked', String(v)); onChange(v); });
    return b;
  };
  // A row of one-of buttons.
  const choice = (label, opts, cur, onPick) => {
    const g = h('span', 'hg-group');
    if (label) g.append(h('span', 'hg-k', label));
    for (const [v, text] of opts) {
      const b = btn(text, v === cur ? 'on' : null, () => onPick(v)); b.setAttribute('aria-pressed', String(v === cur)); g.append(b);
    }
    return g;
  };
  // The palette as swatches; `extra` puts named choices (AUTO, BLUE, FIRE) in front.
  function swatches(cur, onPick, extra = []) {
    const g = h('span', 'hg-swatches'); g.setAttribute('role', 'radiogroup'); g.setAttribute('aria-label', 'Color');
    for (const [v, text] of extra) {
      const b = btn(text, 'hg-sw-word' + (v === cur ? ' on' : ''), () => onPick(v)); b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(v === cur)); g.append(b);
    }
    for (let i = 1; i < PALETTE.length; i++) {
      const b = h('button', 'hg-swatch' + (i === cur ? ' on' : '')); b.type = 'button';
      b.style.background = `rgb(${PALETTE[i]})`; b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(i === cur));
      b.setAttribute('aria-label', 'Color ' + i); b.addEventListener('click', () => onPick(i)); g.append(b);
    }
    return g;
  }
  const clone = o => JSON.parse(JSON.stringify(o));
  const inkChar = i => (i < 10 ? String(i) : String.fromCharCode(87 + i));   // 10 -> 'a' ... 24 -> 'o'
  const inkOf = ch => (ch === '0' ? 0 : parseInt(ch, 25));

  // ── The ship being drawn ───────────────────────────────────────────
  // bmp holds palette indexes as the server stores them ('0' empty, '1' to '9', 'a' to 'o').
  function blank(cols, rows) {
    return { id: HangarStore.newId(), name: '', quotes: [], cols, rows,
             bmp: Array.from({ length: rows }, () => Array(cols).fill('0')), guns: [], flares: [], split: null };
  }
  // Fine-tuning the hangar has no controls for yet (stock ships use it): carried through untouched.
  const pick = (o, keys) => Object.fromEntries(keys.filter(k => o[k] != null).map(k => [k, o[k]]));
  const FLARE_EXTRA = ['dx', 'dy', 'taper', 'wobble'];
  // Same key order as the server (core/custom_ships.py), so a saved ship compares equal.
  const gunOut = g => ({ c: g.c, r: g.r, type: g.type, ...pick(g, ['color']) });
  const flareOut = f => ({ c: f.c, r: f.r, size: f.size, len: f.len, shape: f.shape, fire: !!f.fire, ...pick(f, ['color']), ...pick(f, FLARE_EXTRA) });
  function toServer(s) {
    return { ...pick(s, ['blast']), id: s.id, name: s.name.trim(), rows: s.bmp.map(r => r.join('')),
             guns: s.guns.map(gunOut), flares: s.flares.map(flareOut), split: s.split, quotes: s.quotes.map(q => q.trim()).filter(Boolean) };
  }
  // Ships from before guns were a list: two side guns on a row, and a nose.
  function legacyGuns(o, cols) {
    if (![o.gunL, o.gunR, o.gunRow].every(Number.isInteger)) return [];
    const nose = o.nose ?? Math.floor(cols / 2), nr = o.noseRow || 0;
    return [{ c: o.gunL, r: o.gunRow, type: 'laser' }, { c: nose, r: nr, type: 'beam' },
            { c: o.gunR, r: o.gunRow, type: 'laser' }, { c: nose, r: nr, type: 'seeker' }];
  }
  function fromServer(o) {
    const bmp = o.rows.map(r => Array.from(r));
    return { id: o.id, name: o.name || '', quotes: (o.quotes || []).slice(), cols: bmp[0].length, rows: bmp.length, bmp,
             guns: (Array.isArray(o.guns) ? o.guns : legacyGuns(o, bmp[0].length)).map(g => ({ c: g.c, r: g.r, type: g.type || 'laser', color: g.color ?? null })),
             flares: (o.flares || []).map(f => ({ c: f.c, r: f.r, size: f.size ?? 1.5, len: f.len ?? f.size ?? 1.5, shape: f.shape || 'arch', fire: !!f.fire,
                                                  color: f.color ?? null, ...pick(f, FLARE_EXTRA) })),
             split: o.split ?? null, ...pick(o, ['blast']) };
  }
  const filled = v => v !== '0' && v !== 0;

  let S = null, dirty = false, undoStack = [], redoStack = [];
  let saved = [], drafts = [], mode = 'server', readOnly = !!window.READ_ONLY;
  let tool = 'draw', lastPaintTool = 'draw', mirror = true, selFlare = -1, selGun = -1;
  let paint = 1, shapeFill = true;
  const gunOpts = { type: 'laser', color: null };
  const flareOpts = { size: 1.5, len: 1.5, shape: 'arch', fire: false, color: null };
  let trace = null, traceAlpha = 0.35;
  let opener = {};

  // ── Elements ───────────────────────────────────────────────────────
  let overlay, win, listEl, countEl, newBtn, toolBtns = {}, optsEl, stage, grid, g, barEls = {},
      preview, pv, nameIn, linesIn, checksEl, statusEl, saveBtn, flyBtn, copyBtn, trashBtn;

  function build() {
    overlay = h('div'); overlay.id = 'hangar-overlay';
    win = h('div'); win.id = 'hangar-win'; win.tabIndex = -1;
    win.setAttribute('role', 'dialog'); win.setAttribute('aria-modal', 'true'); win.setAttribute('aria-label', 'Hangar');

    // Left: the hangar.
    const side = h('div', 'hg-side');
    listEl = h('div', 'hg-list'); listEl.setAttribute('role', 'listbox'); listEl.setAttribute('aria-label', 'Your ships');
    const foot = h('div', 'hg-side-foot');
    newBtn = btn('+ NEW SHIP', null, () => { writeDraft(); load(blank(15, 17), false); setStatus(''); });
    countEl = h('div', 'hg-count');
    foot.append(newBtn, countEl);
    side.append(h('div', 'hg-title', 'HANGAR'), listEl, foot);

    // Middle: tools, the drawing, and the canvas bar.
    const main = h('div', 'hg-main');
    const tools = h('div', 'hg-tools'); tools.setAttribute('role', 'toolbar'); tools.setAttribute('aria-label', 'Tools');
    for (const [key, label, k, tip] of TOOLS) {
      const b = btn(label, null, () => setTool(key)); b.title = tip + ' (' + k + ')';
      b.append(h('span', 'hg-key', k)); b.setAttribute('aria-pressed', 'false');
      toolBtns[key] = b; tools.append(b);
    }
    optsEl = h('div', 'hg-opts');
    stage = h('div', 'hg-stage');
    grid = h('canvas', 'hg-grid'); grid.tabIndex = 0;
    grid.setAttribute('role', 'application');
    grid.setAttribute('aria-label', 'Drawing. Arrow keys move the cursor, Space uses the tool, Shift+Space takes away.');
    g = grid.getContext('2d');
    stage.append(grid);
    main.append(tools, optsEl, stage, buildBar());

    // Right: how it flies, name, lines, saving.
    const panel = h('div', 'hg-panel');
    preview = h('canvas', 'hg-preview'); preview.setAttribute('aria-hidden', 'true'); pv = preview.getContext('2d');
    nameIn = h('input', 'hg-input'); nameIn.maxLength = LIMITS.name; nameIn.placeholder = 'NAME'; nameIn.autocomplete = 'off'; nameIn.spellcheck = false;
    nameIn.setAttribute('aria-label', 'Ship name');
    nameIn.addEventListener('input', () => { S.name = nameIn.value.toUpperCase(); touch(false); });
    linesIn = h('textarea', 'hg-lines'); linesIn.rows = 3; linesIn.placeholder = 'What it says when you click it. One line each, up to 8.';
    linesIn.setAttribute('aria-label', 'What the ship says when clicked, one line each');
    linesIn.addEventListener('input', () => { S.quotes = linesIn.value.split('\n'); touch(false); });
    const nameField = h('label', 'hg-field'); nameField.append(h('span', 'hg-k', 'NAME'), nameIn);
    const linesField = h('label', 'hg-field'); linesField.append(h('span', 'hg-k', 'LINES'), linesIn);
    checksEl = h('div', 'hg-checks hg-note');
    statusEl = h('div', 'hg-status hg-note'); statusEl.setAttribute('role', 'status');
    saveBtn = btn('SAVE', 'go', save);
    flyBtn = btn('FLY IT', null, fly);
    copyBtn = btn('COPY', null, copyShip, 'Start a new ship from this one');
    trashBtn = btn('TRASH', 'danger', () => twoTap(trashBtn, 'SURE?', trash));
    const actions = h('div', 'hg-actions'); actions.append(saveBtn, flyBtn, copyBtn, trashBtn);
    panel.append(preview, nameField, linesField, checksEl, statusEl, actions);

    const x = h('button', 'hg-close', '✕'); x.type = 'button'; x.setAttribute('aria-label', 'Close hangar');
    x.addEventListener('click', close);
    win.append(side, main, panel, x);
    overlay.append(win);
    // Nothing in here reaches the game underneath; a click on the dimmed space around it closes it.
    for (const ev of ['click', 'mousedown', 'mouseup', 'pointerdown', 'pointerup', 'touchstart', 'touchend', 'mousemove', 'wheel'])
      overlay.addEventListener(ev, e => e.stopPropagation(), { passive: ev.startsWith('touch') || ev === 'wheel' });
    overlay.addEventListener('click', e => { if (e.target === overlay) close(); });
    document.body.append(overlay);

    wireGrid();
    new ResizeObserver(() => { if (isOpen()) { fitGrid(); fitPreview(); } }).observe(stage);
  }

  // The canvas bar: size, nudge, mirror, undo and redo, clear, and a picture to trace over.
  function buildBar() {
    const bar = h('div', 'hg-bar');
    // With MIRROR on, width moves two at a time so the centre line stays on a pixel.
    const stepW = d => resize(S.cols + d * (mirror ? 2 : 1), S.rows);
    const stepH = d => resize(S.cols, S.rows + d);
    barEls.cols = h('span', 'hg-num'); barEls.rows = h('span', 'hg-num');
    const size = h('span', 'hg-group');
    size.append(btn('−', 'sq', () => stepW(-1), 'Narrower'), barEls.cols, btn('+', 'sq', () => stepW(1), 'Wider'),
                h('span', 'hg-k', 'WIDE'));
    const tall = h('span', 'hg-group');
    tall.append(btn('−', 'sq', () => stepH(-1), 'Shorter (from the bottom)'), barEls.rows, btn('+', 'sq', () => stepH(1), 'Taller (at the bottom)'),
                h('span', 'hg-k', 'TALL'));
    barEls.fit = btn('TRIM', null, trim, 'Cut the empty space around the drawing');
    const move = h('span', 'hg-group');
    move.append(h('span', 'hg-k', 'MOVE'), btn('←', 'sq', () => shift(-1, 0), 'Move the drawing left'), btn('↑', 'sq', () => shift(0, -1), 'Move the drawing up'),
                btn('↓', 'sq', () => shift(0, 1), 'Move the drawing down'), btn('→', 'sq', () => shift(1, 0), 'Move the drawing right'));
    barEls.mirror = sw('MIRROR', mirror, v => { mirror = v; drawGrid(); });
    barEls.mirror.title = 'Copy everything across the centre line (M)';
    barEls.undo = btn('UNDO', null, undo, 'Undo (Ctrl+Z)');
    barEls.redo = btn('REDO', null, redo, 'Redo (Ctrl+Shift+Z)');
    const hist = h('span', 'hg-group'); hist.append(barEls.undo, barEls.redo);
    barEls.clear = btn('CLEAR', 'danger', () => twoTap(barEls.clear, 'SURE?', clearDrawing));
    const file = h('input'); file.type = 'file'; file.accept = 'image/*'; file.hidden = true;
    file.addEventListener('change', () => {
      const f = file.files[0]; if (!f) return;
      const img = new Image(); img.onload = () => { trace = img; paintTrace(); drawGrid(); }; img.src = URL.createObjectURL(f);
      file.value = '';
    });
    barEls.trace = h('span', 'hg-group');
    const paintTrace = () => {
      barEls.trace.replaceChildren(file);
      if (!trace) { barEls.trace.append(btn('TRACE', null, () => file.click(), 'Put a picture under the drawing to trace over. It stays in this browser.')); return; }
      const r = h('input', 'hg-range'); r.type = 'range'; r.min = '5'; r.max = '90'; r.value = String(Math.round(traceAlpha * 100));
      r.setAttribute('aria-label', 'How strongly the picture shows');
      r.addEventListener('input', () => { traceAlpha = +r.value / 100; drawGrid(); });
      barEls.trace.append(h('span', 'hg-k', 'TRACE'), r, btn('✕', 'sq', () => { trace = null; paintTrace(); drawGrid(); }, 'Remove the picture'));
    };
    paintTrace();
    bar.append(size, tall, barEls.fit, move, barEls.mirror, hist, barEls.clear, barEls.trace);
    return bar;
  }

  // A destructive button asks once more on itself instead of a browser dialog.
  function twoTap(b, ask, action) {
    if (b.dataset.armed) { clearTimeout(+b.dataset.armed); delete b.dataset.armed; b.textContent = b.dataset.label; action(); return; }
    b.dataset.label = b.textContent; b.textContent = ask;
    b.dataset.armed = String(setTimeout(() => { delete b.dataset.armed; b.textContent = b.dataset.label; }, 3000));
  }

  // ── Tools ──────────────────────────────────────────────────────────
  function setTool(t) {
    tool = t;
    if (PAINT_TOOLS.includes(t) && t !== 'pick') lastPaintTool = t;
    for (const [k, b] of Object.entries(toolBtns)) { b.classList.toggle('on', k === t); b.setAttribute('aria-pressed', String(k === t)); }
    if (t !== 'flare') selFlare = -1;
    if (t !== 'guns') selGun = -1;
    paintOpts(); drawGrid();
  }
  function paintOpts() {
    const tip = TOOLS.find(x => x[0] === tool)[3];
    optsEl.replaceChildren(h('span', 'hg-note', tip));
    if (PAINT_TOOLS.includes(tool)) {
      optsEl.append(swatches(paint, i => { paint = i; if (tool === 'pick') setTool(lastPaintTool); else paintOpts(); }));
      if (tool === 'rect' || tool === 'oval') optsEl.insertBefore(choice(null, [[true, 'FILLED'], [false, 'OUTLINE']], shapeFill, v => { shapeFill = v; paintOpts(); }), optsEl.lastChild);
      return;
    }
    if (tool === 'guns') {
      const gun = selGun >= 0 ? S.guns[selGun] : gunOpts;
      optsEl.firstChild.textContent = GUN_NOTES[gun.type];
      optsEl.append(choice('FIRES', [['laser', 'LASER'], ['beam', 'BEAM'], ['seeker', 'SEEKER']], gun.type, v => setGun({ type: v })));
      if (selGun >= 0) optsEl.append(btn('REMOVE', 'danger', () => { pushUndo(); removeGunAt(S.guns[selGun]); selGun = -1; touch(); paintOpts(); }));
      optsEl.append(swatches(gun.color, v => setGun({ color: v }), [[null, 'AUTO']]));
      optsEl.lastChild.title = 'AUTO colors shots by threat size: green, blue, then gold.';
      return;
    }
    if (tool !== 'flare') return;
    const f = selFlare >= 0 ? S.flares[selFlare] : flareOpts;
    const num = (label, key, lo, hi, step) => {
      const v = h('span', 'hg-num', f[key].toFixed(1));
      const set = d => { const n = Math.round(Math.max(lo, Math.min(hi, f[key] + d)) * 10) / 10; setFlare({ [key]: n }); };
      const grp = h('span', 'hg-group');
      grp.append(h('span', 'hg-k', label), btn('−', 'sq', () => set(-step), 'Less ' + label.toLowerCase()), v, btn('+', 'sq', () => set(step), 'More ' + label.toLowerCase()));
      return grp;
    };
    const col = f.fire ? 'fire' : f.color;
    optsEl.append(num('SIZE', 'size', 0.3, 5, 0.1), num('LENGTH', 'len', 0.3, 5, 0.1),
                  choice(null, [['arch', 'POINTED'], ['column', 'COLUMN']], f.shape, v => setFlare({ shape: v })));
    if (selFlare >= 0) optsEl.append(btn('REMOVE', 'danger', () => { pushUndo(); removeFlareAt(S.flares[selFlare]); selFlare = -1; touch(); paintOpts(); }));
    optsEl.append(swatches(col, v => setFlare(v === 'fire' ? { fire: true, color: null } : { fire: false, color: v }), [[null, 'BLUE'], ['fire', 'FIRE']]));
  }
  const mirrorC = c => S.cols - 1 - c;
  // The mirrored partner of a gun or engine: same row, opposite column, same kind.
  const twinOf = (list, o) => (mirror && mirrorC(o.c) !== o.c ? list.find(x => x !== o && x.r === o.r && x.c === mirrorC(o.c) && (x.type === undefined || x.type === o.type)) : null);
  // Engine and gun settings: the picked one (and its mirror twin) change, and new ones start from them.
  function setFlare(patch) {
    Object.assign(flareOpts, patch);
    if (selFlare >= 0) {
      pushUndo();
      const f = S.flares[selFlare], twin = twinOf(S.flares, f);
      Object.assign(f, patch); if (twin) Object.assign(twin, patch);
      touch();
    }
    paintOpts();
  }
  function setGun(patch) {
    Object.assign(gunOpts, patch);
    if (selGun >= 0) {
      pushUndo();
      const gun = S.guns[selGun], twin = twinOf(S.guns, gun);
      Object.assign(gun, patch); if (twin) Object.assign(twin, patch);
      touch();
    }
    paintOpts();
  }
  function removeFlareAt(f) { const t = twinOf(S.flares, f); S.flares = S.flares.filter(o => o !== f && o !== t); }
  function removeGunAt(gun) { const t = twinOf(S.guns, gun); S.guns = S.guns.filter(o => o !== gun && o !== t); }

  // Paint one cell (and its mirror).
  function put(c, r, v) {
    S.bmp[r][c] = v;
    if (mirror) S.bmp[r][mirrorC(c)] = v;
  }
  // Every connected cell of the same color, from (c, r).
  function flood(c, r, v) {
    const from = S.bmp[r][c]; if (from === v) return;
    const stack = [[c, r]];
    while (stack.length) {
      const [x, y] = stack.pop();
      if (x < 0 || y < 0 || x >= S.cols || y >= S.rows || S.bmp[y][x] !== from) continue;
      S.bmp[y][x] = v;
      stack.push([x + 1, y], [x - 1, y], [x, y + 1], [x, y - 1]);
    }
  }
  // A box or oval from corner a to corner b, drawn over `base` (the drawing as the drag began).
  function shape(a, b, v, base) {
    S.bmp = clone(base);
    const x0 = Math.min(a.c, b.c), x1 = Math.max(a.c, b.c), y0 = Math.min(a.r, b.r), y1 = Math.max(a.r, b.r);
    const cx = (x0 + x1) / 2, cy = (y0 + y1) / 2, rx = (x1 - x0) / 2 + 0.5, ry = (y1 - y0) / 2 + 0.5;
    const inside = (c, r) => c >= x0 && c <= x1 && r >= y0 && r <= y1 &&
      (tool === 'rect' || ((c - cx) / rx) ** 2 + ((r - cy) / ry) ** 2 <= 1);
    for (let r = y0; r <= y1; r++) for (let c = x0; c <= x1; c++) {
      if (!inside(c, r)) continue;
      if (!shapeFill && inside(c - 1, r) && inside(c + 1, r) && inside(c, r - 1) && inside(c, r + 1)) continue;
      put(c, r, v);
    }
  }

  // One step of a tool at a cell. `first` is the tap itself; drags only paint. Shapes get the drag's start.
  function apply(p, take, first, from) {
    const ink = take || tool === 'erase' ? '0' : inkChar(paint);
    if (tool === 'draw' || tool === 'erase') { put(p.c, p.r, ink); return; }
    if (tool === 'rect' || tool === 'oval') { shape(from.at, p, ink, from.base); return; }
    if (!first) return;
    if (tool === 'fill') {
      flood(p.c, p.r, ink);
      if (mirror && mirrorC(p.c) !== p.c) flood(mirrorC(p.c), p.r, ink);
    } else if (tool === 'pick') {
      if (filled(S.bmp[p.r][p.c])) paint = inkOf(S.bmp[p.r][p.c]);
      setTool(lastPaintTool);
    } else if (tool === 'split') {
      if (S.split === p.r) S.split = null; else if (!take) S.split = p.r === 0 ? null : p.r;
    } else if (tool === 'guns') {
      const here = S.guns.map((x, i) => (x.c === p.c && x.r === p.r ? i : -1)).filter(i => i >= 0);
      if (take) { for (const i of here.reverse()) if (S.guns[i]) removeGunAt(S.guns[i]); selGun = -1; }
      else if (here.length) selGun = here[(here.indexOf(selGun) + 1) % here.length];
      else if (S.guns.length < LIMITS.guns) {
        const gun = { c: p.c, r: p.r, ...gunOpts };
        S.guns.push(gun);
        const m = mirrorC(p.c);
        if (mirror && m !== p.c && S.guns.length < LIMITS.guns && !S.guns.some(o => o.c === m && o.r === p.r)) S.guns.push({ ...gun, c: m });
        selGun = S.guns.indexOf(gun);
      }
      paintOpts();
    } else if (tool === 'flare') {
      const i = S.flares.findIndex(f => f.c === p.c && f.r === p.r);
      if (take) { if (i >= 0) removeFlareAt(S.flares[i]); selFlare = -1; }
      else if (i >= 0) selFlare = i;
      else if (S.flares.length < LIMITS.flares) {
        const f = { c: p.c, r: p.r, ...flareOpts };
        S.flares.push(f);
        const m = mirrorC(p.c);
        if (mirror && m !== p.c && S.flares.length < LIMITS.flares && !S.flares.some(o => o.c === m && o.r === p.r)) S.flares.push({ ...f, c: m });
        selFlare = S.flares.indexOf(f);
      }
      paintOpts();
    }
  }

  // ── History ────────────────────────────────────────────────────────
  function pushUndo(snap) { undoStack.push(snap || clone(S)); if (undoStack.length > 200) undoStack.shift(); redoStack = []; }
  function undo() { if (!undoStack.length) return; redoStack.push(clone(S)); S = undoStack.pop(); selFlare = selGun = -1; syncFields(); touch(); paintOpts(); fitGrid(); }
  function redo() { if (!redoStack.length) return; undoStack.push(clone(S)); S = redoStack.pop(); selFlare = selGun = -1; syncFields(); touch(); paintOpts(); fitGrid(); }

  // Everything placed on the drawing (guns, engines, the split) moves with it, or goes if it falls off.
  function moveMarks(dc, dr, nc, nr) {
    const keep = o => o.c >= 0 && o.c < nc && o.r >= 0 && o.r < nr;
    S.guns = S.guns.map(o => ({ ...o, c: o.c + dc, r: o.r + dr })).filter(keep);
    S.flares = S.flares.map(o => ({ ...o, c: o.c + dc, r: o.r + dr })).filter(keep);
    if (S.split != null) { S.split += dr; if (S.split < 1 || S.split >= nr) S.split = null; }
    selFlare = selGun = -1;
  }
  // New size, cutting or adding at the left and right equally (MIRROR) or at the right, and at the bottom.
  function resize(nc, nr, dc = mirror ? Math.round((nc - S.cols) / 2) : 0, dr = 0) {
    nc = Math.max(LIMITS.min, Math.min(LIMITS.cols, nc)); nr = Math.max(LIMITS.min, Math.min(LIMITS.rows, nr));
    if (nc === S.cols && nr === S.rows) return;
    pushUndo();
    S.bmp = Array.from({ length: nr }, (_, r) => Array.from({ length: nc }, (_, c) => {
      const oc = c - dc, or = r - dr;
      return (or >= 0 && or < S.rows && oc >= 0 && oc < S.cols) ? S.bmp[or][oc] : '0';
    }));
    moveMarks(dc, dr, nc, nr);
    S.cols = nc; S.rows = nr;
    touch(); fitGrid(); paintOpts();
  }
  // Cut the empty border; with MIRROR on, the same from both sides so the ship stays centred.
  function trim() {
    const rowsUsed = S.bmp.map((r, i) => (r.some(filled) ? i : -1)).filter(i => i >= 0);
    if (!rowsUsed.length) return;
    let c0 = S.cols, c1 = -1;
    for (const r of S.bmp) r.forEach((v, c) => { if (filled(v)) { c0 = Math.min(c0, c); c1 = Math.max(c1, c); } });
    if (mirror) { const m = Math.min(c0, S.cols - 1 - c1); c0 = m; c1 = S.cols - 1 - m; }
    const r0 = rowsUsed[0], r1 = rowsUsed[rowsUsed.length - 1];
    const nc = Math.max(LIMITS.min, c1 - c0 + 1), nr = Math.max(LIMITS.min, r1 - r0 + 1);
    resize(nc, nr, -c0, -r0);
  }
  function shift(dc, dr) {
    pushUndo();
    S.bmp = Array.from({ length: S.rows }, (_, r) => Array.from({ length: S.cols }, (_, c) => { const or = r - dr, oc = c - dc; return (or >= 0 && or < S.rows && oc >= 0 && oc < S.cols) ? S.bmp[or][oc] : '0'; }));
    moveMarks(dc, dr, S.cols, S.rows);
    touch(); paintOpts();
  }
  function clearDrawing() {
    pushUndo();
    S.bmp = S.bmp.map(r => r.map(() => '0'));
    S.guns = []; S.flares = []; S.split = null; selFlare = selGun = -1;
    touch(); paintOpts();
  }

  // ── The drawing ────────────────────────────────────────────────────
  let cell = 16, kc = null, hover = null;
  function fitGrid() {
    if (!S) return;
    const w = stage.clientWidth, hgt = stage.clientHeight;
    cell = Math.max(6, Math.min(30, Math.floor(Math.min((w - 2) / S.cols, (hgt - 2) / S.rows))));
    const dpr = window.devicePixelRatio || 1, W = S.cols * cell + 1, H = S.rows * cell + 1;
    grid.style.width = W + 'px'; grid.style.height = H + 'px';
    grid.width = Math.round(W * dpr); grid.height = Math.round(H * dpr);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    drawGrid();
  }
  function drawGrid() {
    if (!S || !g) return;
    const W = S.cols * cell, H = S.rows * cell;
    g.clearRect(0, 0, W + 1, H + 1);
    g.fillStyle = 'rgba(0,0,0,0.45)'; g.fillRect(0, 0, W, H);
    if (trace) {
      g.save(); g.globalAlpha = traceAlpha;
      const k = Math.min(W / trace.width, H / trace.height);
      g.drawImage(trace, (W - trace.width * k) / 2, (H - trace.height * k) / 2, trace.width * k, trace.height * k); g.restore();
    }
    if (S.split != null) { g.fillStyle = `rgba(${MARK.split},0.10)`; g.fillRect(0, S.split * cell, W, (S.rows - S.split) * cell); }
    const a = trace ? 0.8 : 0.95;
    for (let r = 0; r < S.rows; r++) for (let c = 0; c < S.cols; c++) {
      const v = S.bmp[r][c];
      if (filled(v)) { g.fillStyle = `rgba(${PALETTE[inkOf(v)]},${a})`; g.fillRect(c * cell + 1, r * cell + 1, cell - 1, cell - 1); }
    }
    g.strokeStyle = 'rgba(140,160,175,0.13)'; g.lineWidth = 1; g.beginPath();
    for (let c = 0; c <= S.cols; c++) { g.moveTo(c * cell + .5, 0); g.lineTo(c * cell + .5, H); }
    for (let r = 0; r <= S.rows; r++) { g.moveTo(0, r * cell + .5); g.lineTo(W, r * cell + .5); }
    g.stroke();
    if (mirror) {
      g.strokeStyle = 'rgba(50,215,120,0.35)'; g.setLineDash([3, 3]); g.beginPath();
      g.moveTo(W / 2 + .5, 0); g.lineTo(W / 2 + .5, H); g.stroke(); g.setLineDash([]);
    }
    const lw = Math.max(2, Math.round(cell / 7));
    const box = (c, r, rgb, strong) => {
      g.strokeStyle = `rgba(${rgb},${strong ? 1 : 0.9})`; g.lineWidth = strong ? lw + 1 : lw;
      g.strokeRect(c * cell + 1 + lw / 2, r * cell + 1 + lw / 2, cell - 1 - lw, cell - 1 - lw);
    };
    // Guns: lasers a box, beams a diamond, seekers a triangle; their own color if they have one.
    S.guns.forEach((gun, i) => {
      const rgb = gun.color ? PALETTE[gun.color] : MARK[gun.type], on = i === selGun;
      const x = gun.c * cell + 1, y = gun.r * cell + 1, s = cell - 1, m = s / 2;
      if (gun.type === 'laser') { box(gun.c, gun.r, rgb, on); return; }
      g.fillStyle = `rgba(${rgb},${on ? 1 : 0.85})`; g.strokeStyle = on ? 'rgba(255,255,255,0.95)' : 'rgba(0,0,0,0.5)'; g.lineWidth = 1;
      g.beginPath();
      if (gun.type === 'beam') { g.moveTo(x + m, y + s * 0.18); g.lineTo(x + s * 0.82, y + m); g.lineTo(x + m, y + s * 0.82); g.lineTo(x + s * 0.18, y + m); }
      else { g.moveTo(x + m, y + s * 0.15); g.lineTo(x + s * 0.85, y + s * 0.8); g.lineTo(x + s * 0.15, y + s * 0.8); }
      g.closePath(); g.fill(); g.stroke();
    });
    S.flares.forEach((f, i) => box(f.c, f.r, f.fire ? '255,140,50' : f.color ? PALETTE[f.color] : MARK.flare, i === selFlare));
    if (selFlare >= 0 && S.flares[selFlare]) { const f = S.flares[selFlare]; g.fillStyle = `rgba(${MARK.flare},0.35)`; g.fillRect(f.c * cell + 1, f.r * cell + 1, cell - 1, cell - 1); }
    if (S.split != null) { g.strokeStyle = `rgba(${MARK.split},0.95)`; g.lineWidth = 2; g.beginPath(); g.moveTo(0, S.split * cell + 1); g.lineTo(W, S.split * cell + 1); g.stroke(); }
    const cur = document.activeElement === grid && kc ? kc : hover;
    if (cur) { g.strokeStyle = 'rgba(50,215,120,0.85)'; g.lineWidth = 1; g.strokeRect(cur.c * cell + 1.5, cur.r * cell + 1.5, cell - 2, cell - 2); }
  }
  function cellAt(e) {
    const b = grid.getBoundingClientRect();
    const c = Math.floor((e.clientX - b.left) / cell), r = Math.floor((e.clientY - b.top) / cell);
    return (c >= 0 && r >= 0 && c < S.cols && r < S.rows) ? { c, r } : null;
  }
  // Every cell between two points, so a quick drag leaves no gaps.
  function line(a, b) {
    const out = []; let x = a.c, y = a.r; const dx = Math.abs(b.c - x), dy = -Math.abs(b.r - y), sx = x < b.c ? 1 : -1, sy = y < b.r ? 1 : -1;
    let err = dx + dy;
    for (;;) { out.push({ c: x, r: y }); if (x === b.c && y === b.r) break; const e2 = 2 * err; if (e2 >= dy) { err += dy; x += sx; } if (e2 <= dx) { err += dx; y += sy; } }
    return out;
  }
  const isShape = () => tool === 'rect' || tool === 'oval';
  function wireGrid() {
    let stroke = null;
    grid.addEventListener('contextmenu', e => e.preventDefault());
    grid.addEventListener('pointerdown', e => {
      if (e.button > 2) return;
      const p = cellAt(e); if (!p) return;
      e.preventDefault(); grid.focus({ preventScroll: true }); kc = p;
      grid.setPointerCapture(e.pointerId);
      stroke = { snap: clone(S), last: p, take: e.button === 2, at: p, base: clone(S.bmp) };
      apply(p, stroke.take, true, stroke); afterStroke(false);
    });
    grid.addEventListener('pointermove', e => {
      const p = cellAt(e);
      if (!stroke) { if (e.pointerType === 'mouse' && (hover?.c !== p?.c || hover?.r !== p?.r)) { hover = p; drawGrid(); } return; }
      if (!p || (p.c === stroke.last.c && p.r === stroke.last.r)) return;
      if (isShape()) apply(p, stroke.take, false, stroke);
      else for (const q of line(stroke.last, p).slice(1)) apply(q, stroke.take, false, stroke);
      stroke.last = p; kc = p; afterStroke(false);
    });
    const end = () => { if (!stroke) return; const snap = stroke.snap; stroke = null; afterStroke(true, snap); };
    grid.addEventListener('pointerup', end); grid.addEventListener('pointercancel', end);
    grid.addEventListener('pointerleave', () => { if (hover) { hover = null; drawGrid(); } });
    grid.addEventListener('focus', () => { if (!kc) kc = { c: Math.floor(S.cols / 2), r: Math.floor(S.rows / 2) }; drawGrid(); });
    grid.addEventListener('blur', () => { drawGrid(); });
    // Keyboard drawing: arrows move the cursor; Space or Enter uses the tool (Shift takes away); holding
    // Space while moving paints a line, or stretches a box or circle.
    let held = null;
    grid.addEventListener('keydown', e => {
      const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (d) {
        e.preventDefault();
        kc = { c: Math.max(0, Math.min(S.cols - 1, kc.c + d[0])), r: Math.max(0, Math.min(S.rows - 1, kc.r + d[1])) };
        if (held) { apply(kc, held.take, false, held); afterStroke(false); } else drawGrid();
        return;
      }
      if ((e.key === ' ' || e.key === 'Enter') && !e.repeat) {
        e.preventDefault();
        held = { snap: clone(S), take: e.shiftKey, at: kc, base: clone(S.bmp) };
        apply(kc, held.take, true, held); afterStroke(false);
      }
    });
    grid.addEventListener('keyup', e => {
      if ((e.key === ' ' || e.key === 'Enter') && held) { const snap = held.snap; held = null; afterStroke(true, snap); }
    });
  }
  // While a stroke is going: redraw. When it ends: one undo step, if anything changed.
  function afterStroke(done, snap) {
    if (!done) { drawGrid(); return; }
    if (JSON.stringify(snap) === JSON.stringify(S)) { drawGrid(); return; }
    pushUndo(snap); touch();
  }

  // ── Preview: the ship in flight, answering small, medium, and big threats in turn ──
  // Built with the game's own conversion (Ships.build), so guns and engines sit where they will in flight.
  let flying = null;
  function rebuildPreview() {
    try { flying = S.bmp.some(r => r.some(filled)) ? window.Ships.build(toServer(S)) : null; } catch (_) { flying = null; }
    if (flying && !S.guns.length) flying.guns = [];
  }
  function fitPreview() {
    const dpr = window.devicePixelRatio || 1, w = preview.clientWidth, hh = preview.clientHeight;
    if (!w) return;
    preview.width = Math.round(w * dpr); preview.height = Math.round(hh * dpr);
    pv.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  // The game's engine flame (game.js drawEngineFlare), drawn the same way with the same colors.
  function flame(ctx, x, base, ft, f) {
    const k = window.Ships.flareInk(f.col), taper = f.taper, wScale = f.size, lScale = f.len;
    const l = (21 + 2 * Math.sin(ft * 1.9) + 1.5 * Math.sin(ft * 3.1 + 0.7)) * lScale;
    const fw = (3.5 + 0.4 * f.wobble * Math.sin(ft * 2.7 + 0.3)) * wScale;
    const og = ctx.createRadialGradient(x, base + l * 0.3, 0, x, base + l * 0.3, l * 0.7);
    og.addColorStop(0, k[0]); og.addColorStop(1, k[1]);
    ctx.fillStyle = og; ctx.beginPath(); ctx.ellipse(x, base + l * 0.3, l * 0.35, l * 0.7, 0, 0, Math.PI * 2); ctx.fill();
    const fg = ctx.createLinearGradient(x, base, x, base + l);
    fg.addColorStop(0, k[2]); fg.addColorStop(0.12, k[3]); fg.addColorStop(0.4, k[4]); fg.addColorStop(1, k[5]);
    ctx.fillStyle = fg; ctx.shadowColor = k[6]; ctx.shadowBlur = 8;
    ctx.beginPath();
    if (f.shape === 'column') { ctx.moveTo(x - fw, base); ctx.lineTo(x - fw * taper, base + l * 0.72); ctx.quadraticCurveTo(x, base + l, x + fw * taper, base + l * 0.72); ctx.lineTo(x + fw, base); }
    else { ctx.moveTo(x - fw, base); ctx.quadraticCurveTo(x - fw * taper, base + l * 0.65, x, base + l); ctx.quadraticCurveTo(x + fw * taper, base + l * 0.65, x + fw, base); }
    ctx.closePath(); ctx.fill(); ctx.shadowBlur = 0; ctx.shadowColor = 'transparent';
    const ig = ctx.createLinearGradient(x, base, x, base + l * 0.5);
    ig.addColorStop(0, k[7]); ig.addColorStop(0.15, k[8]); ig.addColorStop(1, k[9]);
    ctx.fillStyle = ig; ctx.beginPath();
    ctx.moveTo(x - fw * 0.3, base); ctx.quadraticCurveTo(x, base + l * 0.5, x, base + l * 0.5); ctx.quadraticCurveTo(x, base + l * 0.5, x + fw * 0.3, base);
    ctx.closePath(); ctx.fill();
  }
  // Shot colors as the game draws them: by threat size, unless the gun has its own.
  const TIER_INK = [null, '79,255,170', '0,221,255', '255,221,68'];
  const PHASES = [['SMALL THREAT', 1], ['MEDIUM THREAT', 2], ['BIG THREAT', 3], ['BIG THREAT', 3]];
  const PHASE_MS = 1600;
  let raf = 0;
  function renderPreview(t) {
    raf = requestAnimationFrame(renderPreview);
    if (!S || !preview.width) return;
    const W = preview.clientWidth, H = preview.clientHeight;
    pv.clearRect(0, 0, W, H);
    if (!flying) {
      pv.font = '12px "IBM Plex Mono", monospace'; pv.fillStyle = 'rgba(175,200,238,0.35)'; pv.textAlign = 'center';
      pv.fillText('Draw something to see it fly.', W / 2, H / 2); pv.textAlign = 'left';
      return;
    }
    const bob = Math.sin(t / 700) * 2;
    const cx = Math.round(W / 2), cy = Math.round(Math.min(H / 2 + 24, H - 44 - S.rows * PX / 2) + bob);
    const k = Math.floor(t / PHASE_MS), age = t - k * PHASE_MS, [label, tier] = PHASES[k % PHASES.length];
    // The shots for this phase, with the game's rules (ships.js firePlan, game.js fireAt).
    const guns = flying.guns, plan = flying.fire;
    if (guns.length) {
      const shots = [];
      if (tier === 1) for (let i = 0; i < 3; i++) shots.push([plan.laser[(k * 3 + i) % plan.laser.length], i * 420, 0]);
      else if (tier === 2) for (const i of plan.laser) shots.push([i, 0, 0]);
      else if (k % PHASES.length === 2 || !plan.seeker.length) plan.beam.forEach((i, n) => shots.push([i, 0, plan.beamSpread[n] * 10]));
      else for (let n = 0; n < 5; n++) shots.push([plan.seeker[n % plan.seeker.length], n * 60, [-52, 38, -24, 58, -10][n], true]);
      const ty = 14;
      for (const [i, delay, spread, seek] of shots) {
        const gun = guns[i], a = age - delay; if (a < 0) continue;
        const sx = cx + gun.x, sy = cy + gun.y, rgb = gun.color || TIER_INK[tier];
        if (seek) {
          const p = Math.min(1, a / 260); if (a > 320) continue;
          const tx = cx, mx = (sx + tx) / 2 + spread, my = (sy + ty) / 2;
          const bx = (1 - p) ** 2 * sx + 2 * (1 - p) * p * mx + p * p * tx, by = (1 - p) ** 2 * sy + 2 * (1 - p) * p * my + p * p * ty;
          pv.fillStyle = `rgba(${gun.color || '255,200,60'},0.9)`; pv.shadowColor = pv.fillStyle; pv.shadowBlur = 10;
          pv.beginPath(); pv.arc(bx, by, 2.5, 0, Math.PI * 2); pv.fill(); pv.shadowBlur = 0;
          continue;
        }
        const fade = Math.max(0, 1 - a / 300); if (!fade) continue;
        pv.globalAlpha = fade; pv.strokeStyle = `rgb(${rgb})`; pv.lineWidth = 2; pv.shadowColor = `rgba(${rgb},0.8)`; pv.shadowBlur = 10;
        pv.beginPath(); pv.moveTo(sx, sy); pv.lineTo(cx + spread, ty); pv.stroke();
        pv.globalAlpha = 1; pv.shadowBlur = 0;
      }
      pv.font = '7px "Press Start 2P", monospace'; pv.fillStyle = 'rgba(175,200,238,0.4)';
      pv.fillText(label, 8, H - 8);
    } else {
      pv.font = '12px "IBM Plex Mono", monospace'; pv.fillStyle = 'rgba(240,180,76,0.6)'; pv.fillText('No guns yet.', 8, H - 8);
    }
    const split = flying.split ?? S.rows, base = cy + S.rows * PX / 2 - 5, ft = t * 0.008;
    drawBmp(pv, flying.bmp, cx, cy, flying.look.color, flying.look.glow, PX, false, 0, split);
    pv.save(); pv.globalAlpha = 0.85 + 0.15 * Math.sin(t * 0.02);
    for (const f of flying.flares) flame(pv, cx + f.xOff, base + f.yOff, ft, f);
    pv.restore();
    if (flying.split != null) drawBmp(pv, flying.bmp, cx, cy, flying.look.color, flying.look.glow, PX, false, split);
  }

  // ── Checks ─────────────────────────────────────────────────────────
  function blockers() {
    const b = [];
    if (!S.name.trim()) b.push('Give it a name.');
    else if (!/^[A-Z0-9 .\-!'?]+$/.test(S.name.trim())) b.push("Names can use letters, numbers, spaces, and . - ! ' ?");
    if (!S.bmp.some(r => r.some(filled))) b.push('Draw the ship.');
    if (!S.guns.length) b.push('Add at least one gun.');
    const q = S.quotes.map(x => x.trim()).filter(Boolean);
    if (q.length > LIMITS.quotes) b.push(`Up to ${LIMITS.quotes} lines.`);
    if (q.some(x => x.length > LIMITS.quoteLen)) b.push(`Keep each line to ${LIMITS.quoteLen} characters.`);
    return b;
  }
  function paintChecks() {
    const out = blockers().map(m => ['bad', m]);
    if (!out.length && !S.flares.length) out.push(['warn', 'No engines yet.']);
    if (S.guns.length && !S.guns.some(x => x.type === 'laser')) out.push(['warn', 'No lasers: the other guns fire at small threats too.']);
    if (S.rows > 31) out.push(['warn', 'Taller than any stock ship, so the picker trims it.']);
    if (S.cols % 2 === 0) out.push(['warn', 'Even widths sit half a pixel off centre.']);
    checksEl.replaceChildren(...out.map(([k, m]) => h('div', k, (k === 'bad' ? '✗ ' : '! ') + m)));
  }

  // ── Hangar list, opening, saving ───────────────────────────────────
  const isSaved = id => saved.some(o => o.id === id);
  function thumb(rows) {
    const c = h('canvas'); const dpr = window.devicePixelRatio || 1;
    c.width = c.height = Math.round(36 * dpr);
    const x = c.getContext('2d'); x.scale(dpr, dpr);
    // Fit to 36 px; whole cells (no game-pixel gap) so tall ships still read at this size.
    const k = Math.min(3, 34 / Math.max(rows.length, rows[0].length));
    const ox = 18 - rows[0].length * k / 2, oy = 18 - rows.length * k / 2;
    rows.forEach((row, r) => { for (let col = 0; col < row.length; col++) if (row[col] !== '0') {
      x.fillStyle = `rgba(${PALETTE[inkOf(row[col])]},0.85)`; x.fillRect(ox + col * k, oy + r * k, k, k);
    } });
    return c;
  }
  function paintList() {
    const items = [...saved.map(o => ({ o, tag: o.error ? ['NOT SAVED', 'bad'] : o.local ? ['THIS BROWSER ONLY', ''] : null })),
                   ...drafts.filter(o => o.id !== S.id).map(o => ({ o, tag: ['DRAFT', ''] }))];
    if (!isSaved(S.id) && (dirty || drafts.some(o => o.id === S.id))) items.push({ o: toServer(S), tag: ['DRAFT', ''] });
    listEl.replaceChildren(...items.map(({ o, tag }) => {
      const b = h('button', 'hg-ship' + (o.id === S.id ? ' on' : '')); b.type = 'button'; b.setAttribute('role', 'option');
      b.setAttribute('aria-selected', String(o.id === S.id));
      const text = h('span', 'hg-ship-text');
      text.append(h('span', 'hg-ship-name', (o.id === S.id ? S.name : o.name) || 'NEW SHIP'));
      if (tag) { const t = h('span', 'hg-tag' + (tag[1] ? ' ' + tag[1] : ''), tag[0]); if (o.error) t.title = o.error; text.append(t); }
      b.append(thumb(o.id === S.id ? S.bmp.map(r => r.join('')) : o.rows), text);
      b.addEventListener('click', () => { if (o.id !== S.id) openShip(o.id); });
      return b;
    }));
    if (!items.length) listEl.append(h('div', 'hg-note', 'No ships yet.'));
    countEl.textContent = `${saved.length} / ${LIMITS.ships}`;
    newBtn.disabled = saved.length >= LIMITS.ships;
  }
  function paintActions() {
    const cur = saved.find(o => o.id === S.id);
    const shared = cur && !cur.local;
    saveBtn.textContent = readOnly && shared ? 'SAVE COPY' : 'SAVE';
    flyBtn.disabled = !cur || cur.error || dirty || !opener.fly || (opener.taken && opener.taken('custom:' + S.id));
    flyBtn.title = opener.taken && cur && opener.taken('custom:' + S.id) ? 'The other player is flying it' : '';
    copyBtn.disabled = saved.length >= LIMITS.ships;
    trashBtn.disabled = readOnly && shared;
    trashBtn.title = trashBtn.disabled ? 'READ_ONLY: ships everyone shares stay put' : '';
  }
  function syncFields() {
    nameIn.value = S.name; linesIn.value = S.quotes.join('\n');
    barEls.cols.textContent = S.cols; barEls.rows.textContent = S.rows;
  }
  function setStatus(msg, cls) { statusEl.textContent = msg || ''; statusEl.className = 'hg-status hg-note' + (cls ? ' ' + cls : ''); }

  let draftTimer = null;
  function writeDraft() {
    clearTimeout(draftTimer); draftTimer = null;
    if (S && dirty) HangarStore.putDraft(S.id, toServer(S)).catch(() => {});
  }
  // Back to exactly the saved ship (undo all the way, say): nothing unsaved, no draft.
  function sameAsSaved() {
    const o = saved.find(x => x.id === S.id);
    if (!o) return false;
    const a = toServer(S), keys = ['name', 'rows', 'guns', 'flares', 'split', 'blast', 'quotes'];
    return keys.every(k => JSON.stringify(a[k]) === JSON.stringify(o[k]));
  }
  function touch(redrawGrid = true) {
    dirty = !sameAsSaved();
    if (redrawGrid) { drawGrid(); rebuildPreview(); }
    barEls.cols.textContent = S.cols; barEls.rows.textContent = S.rows;
    paintChecks(); paintList(); paintActions();
    clearTimeout(draftTimer);
    if (dirty) draftTimer = setTimeout(writeDraft, 400); else HangarStore.dropDraft(S.id).catch(() => {});
  }
  function load(ship, isDirty) {
    S = ship; dirty = isDirty; undoStack = []; redoStack = []; selFlare = selGun = -1;
    rebuildPreview(); syncFields(); fitGrid(); paintChecks(); paintList(); paintActions(); paintOpts();
  }
  // Open a ship, picking up its autosaved draft when that's newer than the saved ship.
  async function openShip(id) {
    writeDraft();
    const o = saved.find(s => s.id === id), d = await HangarStore.getDraft(id).catch(() => null);
    const useDraft = d && (!o || d.updatedAt > (o.savedAt || 0) * 1000);
    if (!o && !d) return;
    const ship = fromServer(useDraft ? d.ship : o); ship.id = id;
    load(ship, !!useDraft);
    if (useDraft && sameAsSaved()) { dirty = false; HangarStore.dropDraft(id).catch(() => {}); paintList(); paintActions(); setStatus(''); return; }
    setStatus(useDraft ? 'Picked up where you left off.' : '', useDraft ? 'ok' : '');
  }
  const MODE_MSG = {
    browser: ['The server can\'t save ships (is /app/data writable?), so they stay in this browser.', 'warn'],
    offline: ['Can\'t reach the server. Ships stay in this browser until it\'s back.', 'warn'],
  };
  async function refresh() {
    const data = await HangarStore.list();
    saved = data.ships; readOnly = data.readOnly; mode = data.mode;
    drafts = (await HangarStore.drafts()).filter(d => !isSaved(d.id)).map(d => d.ship);
    if (window.Ships && window.Ships.apply) window.Ships.apply(saved.filter(s => !s.error));
  }
  async function save() {
    const problems = blockers();
    if (problems.length) { setStatus(problems.join(' '), 'bad'); return; }
    clearTimeout(draftTimer); draftTimer = null;
    saveBtn.disabled = true;
    try {
      const r = await HangarStore.save(toServer(S));
      S.id = r.ship.id; dirty = false;
      await refresh();
      if (r.error) setStatus('Saved in this browser only. The server said: ' + r.error, 'bad');
      else if (r.where === 'browser') setStatus('Saved in this browser only.', 'warn');
      else setStatus(readOnly ? 'Saved as a new copy.' : 'Saved. It\'s in the ship picker.', 'ok');
    } catch (err) { setStatus('Not saved: ' + err.message, 'bad'); }
    saveBtn.disabled = false;
    paintList(); paintActions(); paintChecks();
  }
  function fly() {
    const key = 'custom:' + S.id;
    close();
    if (opener.fly) opener.fly(key);
  }
  function copyShip() {
    writeDraft();
    const c = clone(S); c.id = HangarStore.newId(); c.name = (S.name.slice(0, LIMITS.name - 2) + ' 2').trim();
    load(c, true); touch();
    setStatus('This is a copy. Save to keep it.', 'ok');
  }
  async function trash() {
    try {
      if (isSaved(S.id)) await HangarStore.remove(S.id);
      await HangarStore.dropDraft(S.id).catch(() => {});
      await refresh();
      load(blank(15, 17), false);
      setStatus('In the trash. It can come back for 30 days.', 'ok');
    } catch (err) { setStatus('Not moved: ' + err.message, 'bad'); }
  }

  // ── Window ─────────────────────────────────────────────────────────
  const isOpen = () => !!overlay && overlay.classList.contains('open');
  let lastFocus = null;
  // opts: { current: 'custom:<id>' or a stock key, fly(key), taken(key) }
  async function open(opts) {
    if (!overlay) build();
    opener = opts || {};
    lastFocus = document.activeElement;
    overlay.classList.add('open');
    fitPreview();
    if (!S) load(blank(15, 17), false);
    setTool(tool);
    setStatus('');
    try { await refresh(); } catch (err) { setStatus('Could not read the hangar: ' + err.message, 'bad'); }
    const cur = typeof opener.current === 'string' && opener.current.startsWith('custom:') ? opener.current.slice(7) : null;
    if (cur && isSaved(cur)) await openShip(cur);
    else if (!isSaved(S.id) && !dirty && drafts.length) await openShip(drafts[drafts.length - 1].id);
    else { paintList(); paintActions(); }
    if (MODE_MSG[mode]) setStatus(...MODE_MSG[mode]);
    else if (readOnly && !statusEl.textContent) setStatus('READ_ONLY is on, so saving makes a new copy and shared ships stay as they are.', 'warn');
    cancelAnimationFrame(raf); raf = requestAnimationFrame(renderPreview);
    win.focus({ preventScroll: true });
  }
  function close() {
    if (!isOpen()) return;
    writeDraft();
    overlay.classList.remove('open');
    cancelAnimationFrame(raf); raf = 0;
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  // Shortcuts while it's open. Escape is caught first, before the page's own (which can leave for RETURN_URL).
  document.addEventListener('keydown', e => {
    if (!isOpen()) return;
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); close(); return; }
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
    const mod = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
    if (mod && k === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
    if (mod && k === 'y') { e.preventDefault(); redo(); return; }
    if (mod || e.altKey) return;
    const t = TOOLS.find(x => x[2].toLowerCase() === k);
    if (t) { setTool(t[0]); return; }
    if (k === 'm') { mirror = !mirror; barEls.mirror.setAttribute('aria-checked', String(mirror)); drawGrid(); }
  }, true);
  window.addEventListener('pagehide', writeDraft);

  window.PhHangar = { open, close, isOpen };
})();
