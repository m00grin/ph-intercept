// HANGAR window: draw your own ships over the running game.
// Loaded the first time someone opens it (ships.js), together with hangar-store.js.
//
// Four tools: PEN, FILL, GUN, and ENGINE. The canvas is a fixed space; saving cuts the empty
// border, keeping the ship centred on the dashed line. Every change is kept in this browser a
// moment later (drafts), so closing never loses a drawing.
(function () {
  'use strict';
  const PX = 3;                                    // game pixel size (game-bitmaps.js)
  const LIMITS = { min: 3, cols: 29, rows: 40, ships: 12, flares: 8, guns: 8, quotes: 8, quoteLen: 140, name: 10 };
  const CANVAS = { cols: 23, rows: 31 };           // the space to draw in; bigger ships get more
  const PALETTE = window.Ships.PALETTE;            // index 1 to 24 -> "r,g,b"
  const MARK = { laser: '240,180,76', beam: '255,221,68', seeker: '255,120,200', flare: '110,180,255' };
  const FINE = matchMedia('(hover: hover) and (pointer: fine)').matches;
  const TOOLS = [
    ['pen', 'PEN', 'P', 'Tap or drag to paint. The same color again rubs it out.' + (FINE ? ' Alt-click picks a color.' : '')],
    ['fill', 'FILL', 'F', 'Tap to fill an area.' + (FINE ? ' Right-click empties it.' : '')],
    ['gun', 'GUN', 'G', 'Tap the ship to add this gun. Drag a gun to move it.'],
    ['engine', 'ENGINE', 'E', 'Tap the ship to add this engine. Drag an engine to move it.'],
  ];
  const ERASE_HINT = 'Tap or drag to erase.', ERASE_FILL_HINT = 'Tap to empty an area.';
  const GUN_KINDS = [
    ['laser', 'LASER', 'Fires at every threat.'],
    ['beam', 'BEAM', 'Saves itself for big threats.'],
    ['seeker', 'SEEKER', 'Homing shots at big threats.'],
  ];
  const ENGINE_KINDS = [[1, 'SMALL'], [1.5, 'MEDIUM'], [2.2, 'BIG']];

  const h = (tag, cls, text) => { const e = document.createElement(tag); if (cls) e.className = cls; if (text != null) e.textContent = text; return e; };
  const btn = (label, cls, onClick, title) => {
    const b = h('button', 'hg-btn' + (cls ? ' ' + cls : ''), label); b.type = 'button';
    if (title) { b.title = title; b.setAttribute('aria-label', title); }
    if (onClick) b.addEventListener('click', onClick);
    return b;
  };
  const clone = o => JSON.parse(JSON.stringify(o));
  const inkChar = i => (i < 10 ? String(i) : String.fromCharCode(87 + i));   // 10 -> 'a' ... 24 -> 'o'
  const inkOf = ch => (ch === '0' ? 0 : parseInt(ch, 25));
  const filled = v => v !== '0' && v !== 0;
  // A plain name for a palette color, for screen readers ("dark blue").
  function colorName(rgbStr) {
    const [r, g, b] = rgbStr.split(',').map(n => n / 255), mx = Math.max(r, g, b), mn = Math.min(r, g, b), l = (mx + mn) / 2, d = mx - mn;
    const sat = d === 0 ? 0 : d / (1 - Math.abs(2 * l - 1));
    if (sat < 0.15) return l < 0.15 ? 'black' : l < 0.45 ? 'dark gray' : l < 0.8 ? 'gray' : 'white';
    let hue = mx === r ? ((g - b) / d) % 6 : mx === g ? (b - r) / d + 2 : (r - g) / d + 4; hue = (hue * 60 + 360) % 360;
    const name = [[15, 'red'], [40, 'orange'], [65, 'yellow'], [160, 'green'], [195, 'cyan'], [255, 'blue'], [290, 'purple'], [335, 'pink'], [360, 'red']].find(x => hue < x[0])[1];
    return (l < 0.3 ? 'dark ' : l > 0.72 ? 'light ' : '') + name;
  }

  // ── The ship being drawn ───────────────────────────────────────────
  // bmp holds palette indexes as the server stores them ('0' empty, '1' to '9', 'a' to 'o').
  function blank() {
    return { id: HangarStore.newId(), name: '', quotes: [], cols: CANVAS.cols, rows: CANVAS.rows,
             bmp: Array.from({ length: CANVAS.rows }, () => Array(CANVAS.cols).fill('0')), guns: [], flares: [], split: null };
  }
  // Fine-tuning the hangar has no controls for (stock ships use it): carried through untouched.
  const pick = (o, keys) => Object.fromEntries(keys.filter(k => o[k] != null).map(k => [k, o[k]]));
  const FLARE_EXTRA = ['dx', 'dy', 'taper', 'wobble'];
  // Same key order as the server (core/custom_ships.py), so a saved ship compares equal.
  const gunOut = g => ({ c: g.c, r: g.r, type: g.type, ...pick(g, ['color']) });
  const flareOut = f => ({ c: f.c, r: f.r, size: f.size, len: f.len, shape: f.shape, fire: !!f.fire, ...pick(f, ['color']), ...pick(f, FLARE_EXTRA) });
  // The ship as stored: the empty border cut away, the same amount from each side so the
  // centre line stays the ship's centre.
  function toServer(s) {
    let c0 = s.cols, c1 = -1, r0 = s.rows, r1 = -1;
    const see = (c, r) => { c0 = Math.min(c0, c); c1 = Math.max(c1, c); r0 = Math.min(r0, r); r1 = Math.max(r1, r); };
    s.bmp.forEach((row, r) => row.forEach((v, c) => { if (filled(v)) see(c, r); }));
    for (const o of [...s.guns, ...s.flares]) see(o.c, o.r);
    if (c1 < 0) { c0 = 0; c1 = s.cols - 1; r0 = 0; r1 = s.rows - 1; }
    const m = Math.min(c0, s.cols - 1 - c1); c0 = m; c1 = s.cols - 1 - m;
    while (c1 - c0 + 1 < LIMITS.min && c0 > 0) { c0--; c1++; }
    while (r1 - r0 + 1 < LIMITS.min && r1 < s.rows - 1) r1++;
    const nr = r1 - r0 + 1, at = o => ({ ...o, c: o.c - c0, r: o.r - r0 });
    const split = s.split != null && s.split - r0 >= 1 && s.split - r0 < nr ? s.split - r0 : null;
    return { ...pick(s, ['blast']), id: s.id, name: s.name.trim(), rows: s.bmp.slice(r0, r1 + 1).map(r => r.slice(c0, c1 + 1).join('')),
             guns: s.guns.map(at).map(gunOut), flares: s.flares.map(at).map(flareOut), split, quotes: s.quotes.map(q => q.trim()).filter(Boolean) };
  }
  // Ships from before guns were a list: two side guns on a row, and a nose.
  function legacyGuns(o, cols) {
    if (![o.gunL, o.gunR, o.gunRow].every(Number.isInteger)) return [];
    const nose = o.nose ?? Math.floor(cols / 2), nr = o.noseRow || 0;
    return [{ c: o.gunL, r: o.gunRow, type: 'laser' }, { c: nose, r: nr, type: 'beam' },
            { c: o.gunR, r: o.gunRow, type: 'laser' }, { c: nose, r: nr, type: 'seeker' }];
  }
  // A stored ship, set in the middle of the canvas (same odd or even width, so it stays centred).
  function fromServer(o) {
    const cols = o.rows[0].length, rows = o.rows.length;
    const W = Math.max(cols, CANVAS.cols - ((CANVAS.cols - cols) & 1)), H = Math.max(rows, CANVAS.rows);
    const dc = (W - cols) / 2, dr = Math.floor((H - rows) / 2);
    const bmp = Array.from({ length: H }, (_, r) => Array.from({ length: W }, (_, c) => (o.rows[r - dr] || '')[c - dc] || '0'));
    return { id: o.id, name: o.name || '', quotes: (o.quotes || []).slice(), cols: W, rows: H, bmp,
             guns: (Array.isArray(o.guns) ? o.guns : legacyGuns(o, cols)).map(g => ({ c: g.c + dc, r: g.r + dr, type: g.type || 'laser', color: g.color ?? null })),
             flares: (o.flares || []).map(f => ({ c: f.c + dc, r: f.r + dr, size: f.size ?? 1.5, len: f.len ?? f.size ?? 1.5, shape: f.shape || 'arch', fire: !!f.fire,
                                                  color: f.color ?? null, ...pick(f, FLARE_EXTRA) })),
             split: o.split == null ? null : o.split + dr, ...pick(o, ['blast']) };
  }

  let S = null, dirty = false, undoStack = [], redoStack = [];
  let saved = [], drafts = [], mode = 'server', readOnly = !!window.READ_ONLY;
  let tool = 'pen', mirror = true, selGun = -1, selFlare = -1;
  let paint = 1, gunColor = null, engineColor = null;    // paint: 0 erases; gunColor: null by threat; engineColor: null blue, 'fire', or a palette index
  let gunKind = 'laser', engineSize = 1.5;         // what the next tap adds; picking up a placed one sets these to match it
  let opener = {};
  let switching = false;                           // a ship is opening: input waits, so it can't land on the old one

  // ── Elements ───────────────────────────────────────────────────────
  let overlay, win, listEl, newBtn, toolBtns = {}, optsEl, swatchEl, hintEl, mirrorBtn, undoBtn, stage, grid, g,
      preview, pv, nameIn, linesIn, statusEl, saveBtn, flyBtn, copyBtn, trashBtn, exportBtn, importBtn, fileIn;

  function build() {
    overlay = h('div'); overlay.id = 'hangar-overlay';
    win = h('div'); win.id = 'hangar-win'; win.tabIndex = -1;
    win.setAttribute('role', 'dialog'); win.setAttribute('aria-modal', 'true'); win.setAttribute('aria-label', 'Hangar');

    // Top: your ships.
    const top = h('div', 'hg-top');
    listEl = h('div', 'hg-list'); listEl.setAttribute('role', 'group'); listEl.setAttribute('aria-label', 'Your ships');
    // More ships than fit: the wheel moves along the strip, and an edge with more behind it fades out.
    listEl.addEventListener('wheel', e => { if (listEl.scrollWidth > listEl.clientWidth && !e.deltaX) { listEl.scrollLeft += e.deltaY; e.preventDefault(); } }, { passive: false });
    listEl.addEventListener('scroll', fadeEdges);
    newBtn = btn('+ NEW', 'hg-new', () => { writeDraft(); load(blank(), false); setStatus(''); }, 'Start a new ship');
    const x = h('button', 'hg-close', '✕'); x.type = 'button'; x.setAttribute('aria-label', 'Close hangar');
    x.addEventListener('click', close);
    top.append(h('div', 'hg-title', 'HANGAR'), listEl, newBtn, x);

    // Left: tools, colors, and the drawing.
    const main = h('div', 'hg-main');
    const tools = h('div', 'hg-tools'); tools.setAttribute('role', 'toolbar'); tools.setAttribute('aria-label', 'Tools');
    for (const [key, label, k] of TOOLS) {
      const b = btn(label, null, () => setTool(key)); b.title = label + ' (' + k + ')';
      b.setAttribute('aria-pressed', 'false');
      toolBtns[key] = b; tools.append(b);
    }
    mirrorBtn = btn('MIRROR', 'hg-mirror', toggleMirror, 'Draw both sides at once (M)');
    undoBtn = btn('UNDO', null, undo, 'Undo (Ctrl+Z)');
    tools.append(h('span', 'hg-gap'), mirrorBtn, undoBtn);
    optsEl = h('div', 'hg-opts');
    swatchEl = h('div', 'hg-swatches'); swatchEl.setAttribute('role', 'radiogroup'); swatchEl.setAttribute('aria-label', 'Color');
    // Arrow keys move through the colors and pick as they go, like any radio group.
    swatchEl.addEventListener('keydown', e => {
      const step = { ArrowRight: 1, ArrowDown: 1, ArrowLeft: -1, ArrowUp: -1 }[e.key];
      if (!step) return;
      e.preventDefault();
      const radios = [...swatchEl.children], i = radios.indexOf(document.activeElement);
      if (i >= 0) radios[(i + step + radios.length) % radios.length].click();
    });
    stage = h('div', 'hg-stage');
    grid = h('canvas', 'hg-grid'); grid.tabIndex = 0;
    grid.setAttribute('role', 'application');
    grid.setAttribute('aria-label', 'Drawing. Arrow keys move the cursor, Space uses the tool, Shift+Space takes away, Delete removes the picked gun or engine.');
    g = grid.getContext('2d');
    stage.append(grid);
    hintEl = h('div', 'hg-hint hg-note');
    main.append(tools, optsEl, swatchEl, stage, hintEl);

    // Right: how it flies, its name, and saving. MORE holds what most people never need.
    const panel = h('div', 'hg-panel');
    preview = h('canvas', 'hg-preview'); preview.setAttribute('aria-hidden', 'true'); pv = preview.getContext('2d');
    nameIn = h('input', 'hg-input'); nameIn.maxLength = LIMITS.name; nameIn.placeholder = 'NAME IT'; nameIn.autocomplete = 'off'; nameIn.spellcheck = false;
    nameIn.setAttribute('aria-label', 'Ship name');
    nameIn.addEventListener('input', () => { S.name = nameIn.value.toUpperCase(); touch(false); });
    saveBtn = btn('SAVE', 'go', save);
    flyBtn = btn('FLY IT', null, fly);
    const actions = h('div', 'hg-actions'); actions.append(saveBtn, flyBtn);
    statusEl = h('div', 'hg-status hg-note'); statusEl.setAttribute('role', 'status');
    const more = h('details', 'hg-more');
    linesIn = h('textarea', 'hg-lines'); linesIn.rows = 3; linesIn.placeholder = 'What it says when you click it. One per line.';
    linesIn.setAttribute('aria-label', 'What the ship says when clicked, one line each');
    linesIn.addEventListener('input', () => { S.quotes = linesIn.value.split('\n'); touch(false); });
    copyBtn = btn('DUPLICATE', null, copyShip, 'Start a new ship from this one');
    trashBtn = btn('TRASH', 'danger', () => { const by = flownBy(S.id); if (by) setStatus(WHY_KEPT[by], 'warn'); else twoTap(trashBtn, 'SURE?', trash); });
    const moreBtns = h('div', 'hg-actions'); moreBtns.append(copyBtn, trashBtn);
    exportBtn = btn('EXPORT', null, exportShip, 'Save this ship as a file to share');
    importBtn = btn('IMPORT', null, () => fileIn.click(), 'Open a ship file someone shared');
    fileIn = h('input'); fileIn.type = 'file'; fileIn.accept = '.json,application/json'; fileIn.hidden = true;
    fileIn.addEventListener('change', () => { const f = fileIn.files[0]; fileIn.value = ''; if (f) importShip(f); });
    const shareBtns = h('div', 'hg-actions'); shareBtns.append(exportBtn, importBtn);
    more.append(h('summary', null, 'MORE'), h('div', 'hg-k', 'LINES'), linesIn, moreBtns, shareBtns, fileIn);
    panel.append(preview, nameIn, actions, statusEl, more);

    win.append(top, main, panel);
    overlay.append(win);
    // Nothing in here reaches the game underneath; a click on the dimmed space around it closes it.
    for (const ev of ['click', 'mousedown', 'mouseup', 'pointerdown', 'pointerup', 'touchstart', 'touchend', 'mousemove', 'wheel'])
      overlay.addEventListener(ev, e => e.stopPropagation(), { passive: ev.startsWith('touch') || ev === 'wheel' });
    overlay.addEventListener('click', e => { if (e.target === overlay) close(); });
    document.body.append(overlay);

    wireGrid();
    new ResizeObserver(() => { if (isOpen()) { fitGrid(); fitPreview(); } }).observe(stage);
  }

  // A destructive button asks once more on itself instead of a browser dialog.
  function twoTap(b, ask, action) {
    if (b.dataset.armed) { clearTimeout(+b.dataset.armed); delete b.dataset.armed; b.textContent = b.dataset.label; action(); return; }
    b.dataset.label = b.textContent; b.textContent = ask;
    b.dataset.armed = String(setTimeout(() => { delete b.dataset.armed; b.textContent = b.dataset.label; }, 3000));
  }

  // ── Tools and colors ───────────────────────────────────────────────
  function setTool(t) {
    tool = t;
    for (const [k, b] of Object.entries(toolBtns)) { b.classList.toggle('on', k === t); b.setAttribute('aria-pressed', String(k === t)); }
    if (t !== 'gun') selGun = -1;
    if (t !== 'engine') selFlare = -1;
    paintTools(); drawGrid();
  }
  function toggleMirror() { mirror = !mirror; paintTools(); drawGrid(); }
  // Two rows under the tools. First, what a tap adds: the kind of gun or the size of engine, which also
  // change the picked one. Then its color: the paint, a gun's shots, or an engine's flame.
  function paintTools() {
    mirrorBtn.classList.toggle('on', mirror); mirrorBtn.setAttribute('aria-pressed', String(mirror));
    undoBtn.disabled = !undoStack.length;
    const gun = selGun >= 0 ? S.guns[selGun] : null, eng = selFlare >= 0 ? S.flares[selFlare] : null;
    const at = document.activeElement, optFocus = optsEl.contains(at) ? at.textContent : null, hadFocus = swatchEl.contains(at);
    paintOptions(gun, eng);
    if (optFocus) ([...optsEl.querySelectorAll('button')].find(b => b.textContent === optFocus && !b.disabled) || grid).focus();
    // The palette sits in the same place for every tool. The first cell is the tool's own: the eraser, shots that
    // match the threat, or the stock blue flame. Fire comes after the last color.
    let cur, set, first, last = null;
    if (tool === 'gun') { cur = gunColor; set = setGunColor; first = [null, 'hg-threat', 'By threat: green for small, blue for medium, yellow for big']; }
    else if (tool === 'engine') { cur = engineColor; set = setEngineColor; first = [null, 'hg-blue', 'Blue flame']; last = ['fire', 'hg-fire', 'Fire']; }
    else { cur = paint; set = i => { paint = i; paintTools(); drawGrid(); }; first = [0, 'hg-eraser', 'Eraser (X)']; }
    swatchEl.setAttribute('aria-label', tool === 'gun' ? 'Shot color' : tool === 'engine' ? 'Flame color' : 'Color');
    swatchEl.replaceChildren();
    const radio = (b, on, v) => {
      b.setAttribute('role', 'radio'); b.setAttribute('aria-checked', String(on)); b.tabIndex = on ? 0 : -1;
      b.addEventListener('click', () => set(v)); swatchEl.append(b);
    };
    const special = ([v, cls, text]) => {
      const b = h('button', 'hg-swatch ' + cls + (v === cur ? ' on' : '')); b.type = 'button';
      b.title = text; b.setAttribute('aria-label', text.replace(' (X)', ''));
      if (cls === 'hg-threat') { const [x, y, z] = TIER_INK.slice(1).map(c => `rgb(${c})`); b.style.background = `linear-gradient(to right, ${x} 33%, ${y} 33% 67%, ${z} 67%)`; }
      radio(b, v === cur, v);
    };
    special(first);
    for (let i = 1; i < PALETTE.length; i++) {
      const b = h('button', 'hg-swatch' + (i === cur ? ' on' : '')); b.type = 'button';
      b.style.background = `rgb(${PALETTE[i]})`; b.setAttribute('aria-label', colorName(PALETTE[i]) + ', color ' + i);
      radio(b, i === cur, i);
    }
    if (last) special(last);
    // One tab stop for the row: the checked color.
    const radios = [...swatchEl.children];
    if (!radios.some(b => b.tabIndex === 0)) radios[0].tabIndex = 0;
    if (hadFocus) radios.find(b => b.tabIndex === 0).focus();
    let hint = TOOLS.find(x => x[0] === tool)[3];
    if (paint === 0 && tool === 'pen') hint = ERASE_HINT;
    if (paint === 0 && tool === 'fill') hint = ERASE_FILL_HINT;
    if (tool === 'gun') hint = GUN_KINDS.find(k => k[0] === gunKind)[2] + ' ' + hint;
    hintEl.textContent = hint;
  }
  function paintOptions(gun, eng) {
    const kinds = tool === 'gun' ? GUN_KINDS.map(([v, text, what]) => [text, v === gunKind, () => setGunKind(v), what])
                : tool === 'engine' ? ENGINE_KINDS.map(([v, text]) => [text, v === engineSize, () => setEngineSize(v), '']) : [];
    optsEl.replaceChildren(h('span', 'hg-k', { gun: 'GUN TYPE', engine: 'ENGINE SIZE' }[tool] || (paint === 0 ? 'ERASER' : 'COLOR')));
    for (const [text, on, pickIt, what] of kinds) {
      const b = btn(text, 'hg-word' + (on ? ' on' : ''), pickIt); b.setAttribute('aria-pressed', String(on));
      if (what) b.title = what;
      optsEl.append(b);
    }
    if (kinds.length) {
      const off = btn('REMOVE', 'hg-word danger', removePicked, 'Take the picked ' + tool + ' off (Delete)');
      off.disabled = !gun && !eng; optsEl.append(h('span', 'hg-gap'), off);
    }
  }
  const mirrorC = c => S.cols - 1 - c;
  // The mirrored partner of a gun or engine: same row, opposite column, same kind.
  const twinOf = (list, o) => (mirror && mirrorC(o.c) !== o.c ? list.find(x => x !== o && x.r === o.r && x.c === mirrorC(o.c) && (x.type === undefined || x.type === o.type)) : null);
  function change(list, o, patch) {
    if (Object.keys(patch).every(k => (o[k] ?? null) === patch[k])) return;
    pushUndo();
    const twin = twinOf(list, o);
    Object.assign(o, patch); if (twin) Object.assign(twin, patch);
    touch();
  }
  function setGunKind(v) { gunKind = v; if (selGun >= 0) change(S.guns, S.guns[selGun], { type: v }); paintTools(); drawGrid(); }
  function setGunColor(v) { gunColor = v; if (selGun >= 0) change(S.guns, S.guns[selGun], { color: v }); paintTools(); drawGrid(); }
  const flameOf = v => (v === 'fire' ? { fire: true, color: null } : { fire: false, color: v });
  function setEngineSize(v) { engineSize = v; if (selFlare >= 0) change(S.flares, S.flares[selFlare], { size: v, len: v }); paintTools(); drawGrid(); }
  function setEngineColor(v) { engineColor = v; if (selFlare >= 0) change(S.flares, S.flares[selFlare], flameOf(v)); paintTools(); drawGrid(); }
  function removePicked() {
    const list = tool === 'gun' ? S.guns : S.flares, o = tool === 'gun' ? S.guns[selGun] : S.flares[selFlare];
    if (!o) return;
    pushUndo();
    if (tool === 'gun') S.guns = removeFrom(list, o); else S.flares = removeFrom(list, o);
    selGun = selFlare = -1; touch(); paintTools();
  }
  function removeFrom(list, o) { const t = twinOf(list, o); return list.filter(x => x !== o && x !== t); }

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
  // Guns and engines work the same way: a tap on a free cell adds one (and its mirror twin), a tap on a
  // placed one picks it up so the rows above change it, and dragging moves it. `take` removes it.
  const partList = () => (tool === 'gun' ? S.guns : S.flares);
  const selected = () => partList()[tool === 'gun' ? selGun : selFlare] || null;
  function select(o) {
    const i = o ? partList().indexOf(o) : -1;
    if (tool === 'gun') { selGun = i; if (o) { gunKind = o.type; gunColor = o.color ?? null; } }
    else { selFlare = i; if (o) { engineSize = o.size; engineColor = o.fire ? 'fire' : o.color ?? null; } }
  }
  function tapPart(p, take) {
    const list = partList(), here = list.filter(o => o.c === p.c && o.r === p.r);
    if (here.length) {
      // Older ships can have two guns in one cell: each tap picks the next.
      const o = here[(here.indexOf(selected()) + 1) % here.length];
      if (take) { const left = removeFrom(list, o); if (tool === 'gun') S.guns = left; else S.flares = left; select(null); } else select(o);
      return;
    }
    if (take) return;
    const max = tool === 'gun' ? LIMITS.guns : LIMITS.flares;
    if (list.length >= max) { setStatus(`${max} ${tool}s is the most a ship can have.`, 'bad'); return; }
    const o = tool === 'gun' ? { c: p.c, r: p.r, type: gunKind, color: gunColor }
                             : { c: p.c, r: p.r, size: engineSize, len: engineSize, shape: 'arch', ...flameOf(engineColor) };
    list.push(o);
    const m = mirrorC(p.c);
    if (mirror && m !== p.c && list.length < max && !list.some(x => x.c === m && x.r === p.r)) list.push({ ...o, c: m });
    select(o);
  }
  // A drag carries the picked one along, its twin opposite. Taken cells are passed over.
  function movePart(p, st) {
    const list = partList(), o = selected();
    if (!o) return;
    if (st.twin === undefined) st.twin = twinOf(list, o) || null;
    const m = mirrorC(p.c);
    if (st.twin && m === p.c) return;
    if (list.some(x => x !== o && x !== st.twin && x.r === p.r && (x.c === p.c || (st.twin && x.c === m)))) return;
    o.c = p.c; o.r = p.r;
    if (st.twin) { st.twin.c = m; st.twin.r = p.r; }
  }

  // One step of a tool at a cell. `first` is the tap itself; drags only paint, with the ink the
  // tap chose (painting over the paint color rubs out, so one tool does both).
  function apply(p, st, first) {
    if (tool === 'pen') {
      if (first) {
        if (st.pick) { if (filled(S.bmp[p.r][p.c])) { paint = inkOf(S.bmp[p.r][p.c]); paintTools(); } st.ink = null; return; }
        st.ink = st.take || S.bmp[p.r][p.c] === inkChar(paint) ? '0' : inkChar(paint);
      }
      if (st.ink != null) put(p.c, p.r, st.ink);
      return;
    }
    if (!first) { if (tool !== 'fill' && !st.take) movePart(p, st); return; }
    if (tool === 'fill') {
      const ink = st.take ? '0' : inkChar(paint);
      flood(p.c, p.r, ink);
      if (mirror && mirrorC(p.c) !== p.c) flood(mirrorC(p.c), p.r, ink);
    } else { tapPart(p, st.take); paintTools(); }
  }

  // ── History ────────────────────────────────────────────────────────
  function pushUndo(snap) { undoStack.push(snap || clone(S)); if (undoStack.length > 200) undoStack.shift(); redoStack = []; }
  function undo() { if (!undoStack.length) return; redoStack.push(clone(S)); S = undoStack.pop(); selFlare = selGun = -1; syncFields(); touch(); paintTools(); fitGrid(); }
  function redo() { if (!redoStack.length) return; undoStack.push(clone(S)); S = redoStack.pop(); selFlare = selGun = -1; syncFields(); touch(); paintTools(); fitGrid(); }

  // ── The drawing ────────────────────────────────────────────────────
  let cell = 16, kc = null, hover = null;          // hover: the mouse's cell; kc: the keyboard's
  function fitGrid() {
    if (!S) return;
    const w = stage.clientWidth, hgt = stage.clientHeight;
    cell = Math.max(6, Math.min(26, Math.floor(Math.min((w - 2) / S.cols, (hgt - 2) / S.rows))));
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
    for (let r = 0; r < S.rows; r++) for (let c = 0; c < S.cols; c++) {
      const v = S.bmp[r][c];
      if (filled(v)) { g.fillStyle = `rgba(${PALETTE[inkOf(v)]},0.95)`; g.fillRect(c * cell + 1, r * cell + 1, cell - 1, cell - 1); }
    }
    g.strokeStyle = 'rgba(140,160,175,0.09)'; g.lineWidth = 1; g.beginPath();
    for (let c = 0; c <= S.cols; c++) { g.moveTo(c * cell + .5, 0); g.lineTo(c * cell + .5, H); }
    for (let r = 0; r <= S.rows; r++) { g.moveTo(0, r * cell + .5); g.lineTo(W, r * cell + .5); }
    g.stroke();
    if (mirror) {
      // Dark, then green over it: it shows on an empty canvas and on a pale hull.
      const mid = Math.floor(W / 2) + .5;
      for (const [ink, w, dash] of [['rgba(0,0,0,0.55)', 3, []], ['rgba(50,215,120,0.55)', 1, [3, 3]]]) {
        g.strokeStyle = ink; g.lineWidth = w; g.setLineDash(dash); g.beginPath(); g.moveTo(mid, 0); g.lineTo(mid, H); g.stroke();
      }
      g.setLineDash([]);
    }
    for (const f of S.flares) drawEngine(f);
    for (const gun of S.guns) drawGun(gun);
    const sel = tool === 'gun' || tool === 'engine' ? selected() : null;
    if (sel) for (const o of [sel, twinOf(partList(), sel)]) if (o) ring(o.c, o.r, '89,255,170', 2);
    drawCursor();
  }
  // Guns: lasers a box, beams a diamond, seekers a triangle; their own color if they have one. Each sits on
  // a dark backing, so it shows on any hull color.
  function drawGun(gun) {
    const rgb = gun.color ? PALETTE[gun.color] : MARK[gun.type], x = gun.c * cell + 1, y = gun.r * cell + 1, s = cell - 1, m = s / 2;
    g.fillStyle = 'rgba(5,8,14,0.8)'; g.fillRect(x, y, s, s);
    g.fillStyle = g.strokeStyle = `rgb(${rgb})`;
    if (gun.type === 'laser') { const lw = Math.max(2, Math.round(cell / 7)); g.lineWidth = lw; g.strokeRect(x + 1 + lw / 2, y + 1 + lw / 2, s - 2 - lw, s - 2 - lw); return; }
    g.beginPath();
    if (gun.type === 'beam') { g.moveTo(x + m, y + s * 0.12); g.lineTo(x + s * 0.88, y + m); g.lineTo(x + m, y + s * 0.88); g.lineTo(x + s * 0.12, y + m); }
    else { g.moveTo(x + m, y + s * 0.12); g.lineTo(x + s * 0.88, y + s * 0.85); g.lineTo(x + s * 0.12, y + s * 0.85); }
    g.closePath(); g.fill();
  }
  // Engines: a little flame pointing down from the cell, as big as the engine.
  function drawEngine(f) {
    const rgb = f.fire ? '255,140,50' : f.color ? PALETTE[f.color] : MARK.flare;
    const x = f.c * cell + 1, y = f.r * cell + 1, s = cell - 1, w = s * Math.min(1, 0.3 + f.size * 0.3), len = s * (0.5 + f.len * 0.3);
    g.beginPath(); g.moveTo(x + (s - w) / 2, y + s * 0.35); g.lineTo(x + (s + w) / 2, y + s * 0.35); g.lineTo(x + s / 2, y + s * 0.35 + len); g.closePath();
    g.lineJoin = 'round'; g.strokeStyle = 'rgba(5,8,14,0.85)'; g.lineWidth = 3; g.stroke();
    g.fillStyle = `rgb(${rgb})`; g.fill();
  }
  // A cell outline in black and a bright color together, so one of the two always shows.
  function ring(c, r, rgb, w) {
    const x = c * cell + .5, y = r * cell + .5;
    g.lineJoin = 'miter';
    g.strokeStyle = 'rgba(0,0,0,0.95)'; g.lineWidth = w + 3; g.strokeRect(x, y, cell, cell);
    g.strokeStyle = `rgb(${rgb})`; g.lineWidth = w; g.strokeRect(x, y, cell, cell);
  }
  // Where the next tap lands, on both sides when mirroring, with a see-through look at what it adds.
  function drawCursor() {
    const cur = hover || (document.activeElement === grid ? kc : null);
    if (!cur) return;
    const spots = [cur];
    if (mirror && mirrorC(cur.c) !== cur.c) spots.push({ c: mirrorC(cur.c), r: cur.r });
    const adds = (tool === 'gun' || tool === 'engine') && !partList().some(o => o.c === cur.c && o.r === cur.r);
    if (adds) {
      g.save(); g.globalAlpha = 0.6;
      for (const q of spots) if (tool === 'gun') drawGun({ ...q, type: gunKind, color: gunColor });
                             else drawEngine({ ...q, size: engineSize, len: engineSize, ...flameOf(engineColor) });
      g.restore();
    }
    for (const q of spots) ring(q.c, q.r, '255,255,255', q === cur ? 2 : 1);
    grid.style.cursor = tool !== 'pen' && tool !== 'fill' && !adds ? 'grab' : '';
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
  function wireGrid() {
    let stroke = null;
    grid.addEventListener('contextmenu', e => e.preventDefault());
    grid.addEventListener('pointerdown', e => {
      if (e.button > 2 || switching) return;
      const p = cellAt(e); if (!p) return;
      e.preventDefault(); grid.focus({ preventScroll: true }); kc = p;
      grid.setPointerCapture(e.pointerId);
      stroke = { snap: clone(S), last: p, take: e.button === 2, pick: e.altKey };
      apply(p, stroke, true); afterStroke(false);
    });
    grid.addEventListener('pointermove', e => {
      const p = cellAt(e);
      if (e.pointerType !== 'touch' && (hover?.c !== p?.c || hover?.r !== p?.r)) { hover = p; if (!stroke) drawGrid(); }
      if (!stroke) return;
      if (!p || (p.c === stroke.last.c && p.r === stroke.last.r)) return;
      for (const q of line(stroke.last, p).slice(1)) apply(q, stroke, false);
      stroke.last = p; kc = p; afterStroke(false);
    });
    const end = () => { if (!stroke) return; const snap = stroke.snap; stroke = null; afterStroke(true, snap); };
    grid.addEventListener('pointerup', end); grid.addEventListener('pointercancel', end);
    grid.addEventListener('pointerleave', () => { if (hover) { hover = null; drawGrid(); } });
    grid.addEventListener('focus', () => { if (!kc) kc = { c: Math.floor(S.cols / 2), r: Math.floor(S.rows / 2) }; drawGrid(); });
    grid.addEventListener('blur', () => { drawGrid(); });
    // Keyboard drawing: arrows move the cursor; Space or Enter uses the tool (Shift takes away);
    // holding Space while moving paints a line.
    let held = null;
    grid.addEventListener('keydown', e => {
      const d = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (d) {
        e.preventDefault(); hover = null;
        kc = { c: Math.max(0, Math.min(S.cols - 1, kc.c + d[0])), r: Math.max(0, Math.min(S.rows - 1, kc.r + d[1])) };
        if (held) { apply(kc, held, false); afterStroke(false); } else drawGrid();
        return;
      }
      if ((e.key === 'Delete' || e.key === 'Backspace') && (tool === 'gun' || tool === 'engine')) { e.preventDefault(); removePicked(); return; }
      if ((e.key === ' ' || e.key === 'Enter') && !e.repeat && !switching) {
        e.preventDefault(); hover = null;
        held = { snap: clone(S), take: e.shiftKey };
        apply(kc, held, true); afterStroke(false);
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
    pushUndo(snap); touch(); paintTools();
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
    if (!flying) return;   // nothing drawn yet
    const bob = Math.sin(t / 700) * 2;
    const cx = Math.round(W / 2), cy = Math.round(Math.min(H / 2 + 24, H - 44 - flying.bmp.length * PX / 2) + bob);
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
    }
    const missing = [guns.length ? '' : 'a gun', flying.flares.length ? '' : 'an engine'].filter(Boolean).join(' and ');
    if (missing) {
      pv.font = '12px "IBM Plex Mono", monospace'; pv.fillStyle = 'rgba(240,180,76,0.85)'; pv.fillText('Needs ' + missing + '.', 8, H - (guns.length ? 22 : 8));
    }
    const split = flying.split ?? flying.bmp.length, base = cy + flying.bmp.length * PX / 2 - 5, ft = t * 0.008;
    drawBmp(pv, flying.bmp, cx, cy, flying.look.color, flying.look.glow, PX, false, 0, split);
    pv.save(); pv.globalAlpha = 0.85 + 0.15 * Math.sin(t * 0.02);
    for (const f of flying.flares) flame(pv, cx + f.xOff, base + f.yOff, ft, f);
    pv.restore();
    if (flying.split != null) drawBmp(pv, flying.bmp, cx, cy, flying.look.color, flying.look.glow, PX, false, split);
  }

  // ── Checks: only what stops a save, said when you press SAVE ───────
  function blockers() {
    const b = [];
    if (!S.bmp.some(r => r.some(filled))) b.push('Draw the ship first.');
    else {
      if (!S.guns.length) b.push('It needs a gun: pick GUN and tap the ship.');
      if (!S.flares.length) b.push('It needs an engine: pick ENGINE and tap the ship.');
    }
    if (!S.name.trim()) b.push('Give it a name.');
    else if (!/^[A-Z0-9 .\-!'?]+$/.test(S.name.trim())) b.push("Names can use letters, numbers, spaces, and . - ! ' ?");
    const q = S.quotes.map(x => x.trim()).filter(Boolean);
    if (q.length > LIMITS.quotes) b.push(`Up to ${LIMITS.quotes} lines.`);
    if (q.some(x => x.length > LIMITS.quoteLen)) b.push(`Keep each line to ${LIMITS.quoteLen} characters.`);
    return b;
  }

  // ── Your ships, opening, saving ────────────────────────────────────
  const isSaved = id => saved.some(o => o.id === id);
  function thumb(rows) {
    const c = h('canvas'); const dpr = window.devicePixelRatio || 1;
    c.width = c.height = Math.round(32 * dpr);
    const x = c.getContext('2d'); x.scale(dpr, dpr);
    const k = Math.min(3, 30 / Math.max(rows.length, rows[0].length));
    const ox = 16 - rows[0].length * k / 2, oy = 16 - rows.length * k / 2;
    rows.forEach((row, r) => { for (let col = 0; col < row.length; col++) if (row[col] !== '0') {
      x.fillStyle = `rgba(${PALETTE[inkOf(row[col])]},0.85)`; x.fillRect(ox + col * k, oy + r * k, k, k);
    } });
    return c;
  }
  // Who is flying a ship right now: 'you', 'other', or null.
  const flownBy = id => (opener.flying && opener.flying('custom:' + id) ? 'you' : opener.taken && opener.taken('custom:' + id) ? 'other' : null);
  function fadeEdges() {
    listEl.classList.toggle('more-l', listEl.scrollLeft > 1);
    listEl.classList.toggle('more-r', listEl.scrollLeft + listEl.clientWidth < listEl.scrollWidth - 1);
  }
  let shownId = null;   // the ship the strip last moved to
  function paintList() {
    const at = listEl.scrollLeft;
    const items = [...saved.map(o => ({ o, tag: o.error ? 'NOT SAVED' : o.local ? 'BROWSER' : '' })),
                   ...drafts.map(o => (o.id === S.id ? { o: toServer(S), tag: 'NEW' } : { o, tag: 'DRAFT' }))];
    if (!isSaved(S.id) && !drafts.some(o => o.id === S.id) && (dirty || S.name || S.bmp.some(r => r.some(filled)))) items.push({ o: toServer(S), tag: 'NEW' });
    listEl.replaceChildren(...items.map(({ o, tag }) => {
      const me = o.id === S.id;
      const b = h('button', 'hg-ship' + (me ? ' on' : '')); b.type = 'button';
      if (me) b.setAttribute('aria-current', 'true');
      const name = (me ? S.name : o.name) || 'NEW';
      const by = flownBy(o.id);
      b.title = name + (by ? by === 'you' ? ' (flying now)' : ' (the other player is flying it)' : '') + (tag ? ' (' + tag.toLowerCase() + ')' : '') + (o.error ? ': ' + o.error : '');
      b.append(thumb(me ? toServer(S).rows : o.rows), h('span', 'hg-ship-name' + (o.error ? ' bad' : ''), name));
      if (by) { b.classList.add('flying'); b.setAttribute('aria-label', b.title); }
      b.addEventListener('click', () => { if (!me) openShip(o.id); });
      return b;
    }));
    listEl.scrollLeft = at;
    const cur = listEl.querySelector('.on');
    if (cur && S.id !== shownId) {
      // Just enough to bring the open ship clear of the faded edges.
      const l = cur.offsetLeft - listEl.offsetLeft, r = l + cur.offsetWidth;
      if (l - 24 < listEl.scrollLeft) listEl.scrollLeft = l - 24;
      else if (r + 24 > listEl.scrollLeft + listEl.clientWidth) listEl.scrollLeft = r + 24 - listEl.clientWidth;
      shownId = S.id;
    }
    fadeEdges();
    newBtn.disabled = saved.length >= LIMITS.ships;
    newBtn.title = newBtn.disabled ? `The hangar holds ${LIMITS.ships} ships` : 'Start a new ship';
  }
  const WHY_KEPT = { you: 'You\'re flying this one. Pick another ship first.', other: 'The other player is flying this one.' };
  function paintActions() {
    const cur = saved.find(o => o.id === S.id), shared = cur && !cur.local;
    saveBtn.textContent = readOnly && shared ? 'SAVE COPY' : 'SAVE';
    saveBtn.classList.toggle('go', dirty || !cur);
    const by = flownBy(S.id), here = by === 'you' && !dirty;
    flyBtn.textContent = here ? 'FLYING' : 'FLY IT'; flyBtn.classList.toggle('hg-flying', here);
    flyBtn.disabled = !opener.fly || by === 'other' || here;
    flyBtn.title = by === 'other' ? 'The other player is flying it' : here ? 'You\'re flying this one' : dirty || !cur ? 'Saves it, then flies it' : '';
    copyBtn.disabled = importBtn.disabled = saved.length >= LIMITS.ships;
    importBtn.title = importBtn.disabled ? `The hangar holds ${LIMITS.ships} ships` : 'Open a ship file someone shared';
    trashBtn.disabled = readOnly && shared;
    trashBtn.setAttribute('aria-disabled', String(!!by || trashBtn.disabled));
    trashBtn.title = by ? WHY_KEPT[by] : trashBtn.disabled ? 'READ_ONLY: ships everyone shares stay put' : '';
  }
  function syncFields() { nameIn.value = S.name; linesIn.value = S.quotes.join('\n'); }
  // A status line, with an optional button after it: [label, onClick].
  function setStatus(msg, cls, action) {
    statusEl.replaceChildren(msg || '');
    if (action) statusEl.append(' ', btn(action[0], 'hg-inline', action[1]));
    statusEl.className = 'hg-status hg-note' + (cls ? ' ' + cls : '');
  }

  let draftTimer = null;
  function writeDraft() {
    clearTimeout(draftTimer); draftTimer = null;
    if (!S || !dirty) return;
    const o = toServer(S);
    HangarStore.putDraft(S.id, o).catch(() => {});
    // A ship that was never saved stays on the strip as a draft when another one is opened.
    if (!isSaved(S.id)) { const i = drafts.findIndex(d => d.id === S.id); if (i < 0) drafts.push(o); else drafts[i] = o; }
  }
  // Back to exactly the saved ship (undo all the way, say): nothing unsaved, no draft.
  function sameAsSaved() {
    const o = saved.find(x => x.id === S.id);
    if (!o) return false;
    const a = toServer(S), keys = ['name', 'rows', 'guns', 'flares', 'split', 'blast', 'quotes'];
    return keys.every(k => JSON.stringify(a[k] ?? null) === JSON.stringify(o[k] ?? null));
  }
  function touch(redrawGrid = true) {
    dirty = !sameAsSaved();
    if (redrawGrid) { drawGrid(); rebuildPreview(); }
    if (statusEl.classList.contains('bad') || Object.values(WHY_KEPT).includes(statusEl.textContent) || (statusEl.classList.contains('ok') && !statusEl.querySelector('button'))) setStatus('');
    paintList(); paintActions();
    clearTimeout(draftTimer);
    if (dirty) draftTimer = setTimeout(writeDraft, 400); else HangarStore.dropDraft(S.id).catch(() => {});
  }
  function load(ship, isDirty) {
    S = ship; dirty = isDirty; undoStack = []; redoStack = []; selFlare = selGun = -1;
    rebuildPreview(); syncFields(); fitGrid(); paintList(); paintActions(); paintTools();
  }
  // Open a ship, picking up its autosaved draft when that's newer than the saved ship.
  async function openShip(id) {
    writeDraft();
    switching = true;
    let d = null;
    try { d = await HangarStore.getDraft(id); } catch (_) { /* no draft */ } finally { switching = false; }
    const o = saved.find(s => s.id === id);
    // savedAt is whole seconds, so a draft only wins if it's from a later second than the save.
    const useDraft = d && (!o || d.updatedAt >= ((o.savedAt || 0) + 1) * 1000);
    if (!o && !d) return;
    const ship = fromServer(useDraft ? d.ship : o); ship.id = id;
    load(ship, !!useDraft);
    if (useDraft && sameAsSaved()) { dirty = false; HangarStore.dropDraft(id).catch(() => {}); paintList(); paintActions(); setStatus(''); return; }
    if (!useDraft) { setStatus(''); return; }
    // Unsaved changes on a saved ship can always be thrown away for the saved one.
    setStatus(o ? 'Unsaved changes.' : '', 'ok', o ? ['USE SAVED', () => useSaved(id)] : null);
  }
  function useSaved(id) {
    const o = saved.find(s => s.id === id); if (!o) return;
    clearTimeout(draftTimer); draftTimer = null;
    HangarStore.dropDraft(id).catch(() => {});
    const ship = fromServer(o); ship.id = id;
    load(ship, false);
    setStatus('');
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
  // True when the ship is safely kept (on the server, or in this browser when that's all there is).
  async function save() {
    if (switching) return false;
    const problems = blockers();
    if (problems.length) { setStatus(problems[0], 'bad'); return false; }
    clearTimeout(draftTimer); draftTimer = null;
    saveBtn.disabled = true;
    let ok = false;
    try {
      const was = S.id, r = await HangarStore.save(toServer(S));
      S.id = r.ship.id; dirty = false; ok = !r.error;
      // The save has everything the draft had; an old draft must never cover it later.
      if (!r.error) for (const k of new Set([was, S.id])) HangarStore.dropDraft(k).catch(() => {});
      await refresh();
      if (r.error) setStatus('Saved in this browser only. The server said: ' + r.error, 'bad');
      else if (r.where === 'browser') setStatus('Saved in this browser only.', 'warn');
      else setStatus(readOnly ? 'Saved as a new copy.' : 'Saved.', 'ok');
      if (ok) window.PhSound.ui('save');
    } catch (err) { setStatus('Not saved: ' + err.message, 'bad'); }
    saveBtn.disabled = false;
    paintList(); paintActions();
    return ok;
  }
  async function fly() {
    if (switching) return;
    if ((dirty || !isSaved(S.id)) && !(await save())) return;
    const key = 'custom:' + S.id;
    close();
    if (opener.fly) opener.fly(key);
  }
  // The next free number after a name: FALCON, FALCON 2, FALCON 3. Long names lose letters to make room for it.
  function nextName(name) {
    const used = new Set([S.name, ...saved.map(o => o.name), ...drafts.map(o => o.name)]), m = name.match(/^(.*?) (\d+)$/), base = m ? m[1] : name;
    for (let n = m ? +m[2] + 1 : 2; ; n++) {
      const tail = ' ' + n, next = (base.slice(0, LIMITS.name - tail.length).trimEnd() + tail).trim();
      if (!used.has(next)) return next;
    }
  }
  function copyShip() {
    writeDraft();
    const c = clone(S); c.id = HangarStore.newId(); c.name = nextName(S.name);
    load(c, true); touch();
    setStatus('Duplicated. It\'s a draft until you save it.', 'ok');
  }
  // Sharing: a ship as a small file, and back. A file only gets in after the server has run it
  // through every check a save does (HangarStore.check); it lands as a new, unsaved ship.
  const FILE_KIND = 'ph-intercept ship';
  function exportShip() {
    const problems = blockers();
    if (problems.length) { setStatus(problems[0], 'bad'); return; }
    const { id, ...ship } = toServer(S);
    const blob = new Blob([JSON.stringify({ kind: FILE_KIND, version: 1, ship }, null, 1) + '\n'], { type: 'application/json' });
    const a = h('a'); a.href = URL.createObjectURL(blob);
    a.download = (ship.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '') || 'ship') + '.ship.json';
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
    setStatus('Exported. Share the file; anyone can import it.', 'ok');
  }
  async function importShip(file) {
    if (file.size > 64 * 1024) { setStatus('Not imported: too big to be a ship file.', 'bad'); return; }
    let raw;
    try { raw = JSON.parse(await file.text()); } catch (_) { setStatus('Not imported: that isn\'t a ship file.', 'bad'); return; }
    if (raw && raw.kind === FILE_KIND) raw = raw.ship;
    let clean;
    try { clean = await HangarStore.check(raw); }
    catch (err) {
      setStatus(err.status ? 'Not imported: ' + err.message + '.' : 'Not imported: the server has to check it first, and it can\'t be reached.', 'bad');
      return;
    }
    writeDraft();
    const ship = fromServer({ ...clean, id: HangarStore.newId() });
    load(ship, true); touch();
    setStatus('Checked: ' + ship.name + ' passed every rule. Save to keep it.', 'ok');
  }
  async function trash() {
    try {
      if (isSaved(S.id)) await HangarStore.remove(S.id);
      await HangarStore.dropDraft(S.id).catch(() => {});
      await refresh();
      load(blank(), false);
      setStatus('In the trash. It can come back for 30 days.', 'ok');
      window.PhSound.ui('off');
    } catch (err) { setStatus('Not moved: ' + err.message, 'bad'); }
  }

  // ── Window ─────────────────────────────────────────────────────────
  const isOpen = () => !!overlay && overlay.classList.contains('open');
  let lastFocus = null;
  // opts: { current: 'custom:<id>' or a stock key, fly(key), taken(key): the other player has it, flying(key): this one does }
  async function open(opts) {
    if (!overlay) build();
    opener = opts || {};
    lastFocus = document.activeElement;
    overlay.classList.add('open');
    window.PhSound.ui('open');
    fitPreview();
    if (!S) load(blank(), false);
    setTool(tool);
    setStatus('');
    try { await refresh(); } catch (err) { setStatus('Could not read the hangar: ' + err.message, 'bad'); }
    const cur = typeof opener.current === 'string' && opener.current.startsWith('custom:') ? opener.current.slice(7) : null;
    if (cur && isSaved(cur)) await openShip(cur);
    else if (!isSaved(S.id) && !dirty && drafts.length) await openShip(drafts[drafts.length - 1].id);
    else { paintList(); paintActions(); }
    if (MODE_MSG[mode]) setStatus(...MODE_MSG[mode]);
    else if (readOnly && !statusEl.textContent) setStatus('READ_ONLY is on, so saving makes a new copy.', 'warn');
    cancelAnimationFrame(raf); raf = requestAnimationFrame(renderPreview);
    win.focus({ preventScroll: true });
  }
  function close() {
    if (!isOpen()) return;
    writeDraft();
    overlay.classList.remove('open');
    window.PhSound.ui('close');
    cancelAnimationFrame(raf); raf = 0;
    if (lastFocus && lastFocus.focus) lastFocus.focus();
  }
  // Shortcuts while it's open. Escape is caught first, before the page's own (which can leave for RETURN_URL).
  document.addEventListener('keydown', e => {
    if (!isOpen()) return;
    if (e.key === 'Escape') { e.stopPropagation(); e.preventDefault(); close(); return; }
    // Tab stays inside the window (it's modal: the game underneath can't be reached).
    if (e.key === 'Tab') {
      const stops = [...win.querySelectorAll('button, input, textarea, summary, canvas[tabindex], [tabindex="0"]')]
        .filter(x => !x.disabled && x.tabIndex >= 0 && x.getClientRects().length
          && !(x.closest('details:not([open])') && x.tagName !== 'SUMMARY'));
      if (!stops.length) return;
      const first = stops[0], last = stops[stops.length - 1], at = document.activeElement;
      if (e.shiftKey && (at === first || !win.contains(at) || at === win)) { e.preventDefault(); last.focus(); }
      else if (!e.shiftKey && (at === last || !win.contains(at))) { e.preventDefault(); first.focus(); }
      return;
    }
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName)) return;
    const mod = e.ctrlKey || e.metaKey, k = e.key.toLowerCase();
    if (mod && k === 'z') { e.preventDefault(); e.shiftKey ? redo() : undo(); return; }
    if (mod && k === 'y') { e.preventDefault(); redo(); return; }
    if (mod || e.altKey) return;
    const t = TOOLS.find(x => x[2].toLowerCase() === k);
    if (t) { setTool(t[0]); return; }
    if (k === 'x') { if (tool !== 'fill') setTool('pen'); paint = 0; paintTools(); drawGrid(); return; }
    if (k === 'm') toggleMirror();
  }, true);
  window.addEventListener('pagehide', writeDraft);

  window.PhHangar = { open, close, isOpen };
})();
