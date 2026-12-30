// Every player ship, stock (stock-ships.js) and drawn in the hangar (window.CUSTOM_SHIPS, from the
// server), in one format, turned into what hud.js and game.js draw and fly. Exposes window.Ships.
(function () {
  'use strict';
  // The look a hangar ship gets until the hangar palette lands.
  const CUSTOM_LOOK = { color: 'rgba(195,208,240,0.95)', glow: 'rgba(170,190,235,0.55)', dim: 'rgba(195,208,240,0.55)',
                        pick: 'rgba(195,208,240,0.85)', pickGlow: 'rgba(170,190,235,0.32)' };
  const EDITOR_KEY = '__ship_editor__', MORE_KEY = '__more__';
  const HALF = (PX - 1) / 2;

  // The picker's own slots: ">>" turns the page, "+" (9x9) opens the hangar.
  const MORE_BMP = ['1000100', '0100010', '0010001', '0100010', '1000100'].map(r => [...r].map(Number));
  const EDITOR_BMP = [
    [0,0,0,0,1,0,0,0,0],
    [0,0,0,0,1,0,0,0,0],
    [0,0,0,0,1,0,0,0,0],
    [0,0,0,0,1,0,0,0,0],
    [1,1,1,1,1,1,1,1,1],
    [0,0,0,0,1,0,0,0,0],
    [0,0,0,0,1,0,0,0,0],
    [0,0,0,0,1,0,0,0,0],
    [0,0,0,0,1,0,0,0,0],
  ];

  // The 24 paints a ship can use, by palette index ('1' to '9', then 'a' to 'o'). 1 is the stock hull.
  const PALETTE = [null,
    '195,208,240', '150,162,190', '100,112,140', '236,240,250', '170,210,255', '110,170,255', '70,110,230', '80,220,230',
    '60,170,160',  '89,223,139',  '170,235,90',  '130,150,70',  '250,225,90',  '230,180,60',  '255,140,50', '200,90,40',
    '207,50,33',   '235,70,90',   '255,130,190', '220,80,220',  '150,100,240', '190,170,250', '170,120,80', '76,80,96'];
  const paintOf = ch => (ch === '0' ? 0 : parseInt(ch, 25));
  const rgbOf = i => (Number.isInteger(i) && PALETTE[i]) || null;
  const lookFor = rgb => ({ color: `rgba(${rgb},0.95)`, glow: `rgba(${rgb},0.55)`, dim: `rgba(${rgb},0.55)`,
                            pick: `rgba(${rgb},0.85)`, pickGlow: `rgba(${rgb},0.32)` });
  const GUN_TYPES = ['laser', 'beam', 'seeker'];

  // Engine flame colors (game.js drawEngineFlare, and the hangar's preview): the stock blue, fire, or a
  // palette color as "r,g,b". Ten gradient stops, in the order drawEngineFlare uses them.
  const FLARE_BLUE = ['rgba(80,140,255,0.22)', 'rgba(40,80,255,0)', 'rgba(150,200,255,0)', 'rgba(150,200,255,0.70)', 'rgba(70,120,255,0.55)',
                      'rgba(40,80,255,0)', 'rgba(80,140,255,0.3)', 'rgba(210,235,255,0)', 'rgba(210,235,255,0.90)', 'rgba(160,205,255,0)'];
  const FLARE_FIRE = ['rgba(255,100,30,0.22)', 'rgba(180,30,0,0)', 'rgba(255,160,80,0)', 'rgba(255,160,80,0.70)', 'rgba(220,80,20,0.55)',
                      'rgba(180,30,0,0)', 'rgba(255,100,30,0.3)', 'rgba(255,235,200,0)', 'rgba(255,235,200,0.90)', 'rgba(255,180,100,0)'];
  const flareInks = new Map();
  function flareInk(col) {
    if (!col) return FLARE_BLUE;
    if (col === 'fire') return FLARE_FIRE;
    let k = flareInks.get(col);
    if (!k) {
      const [r, g, b] = col.split(',').map(Number);
      const mix = (w, a) => `rgba(${Math.round(r + (255 - r) * w)},${Math.round(g + (255 - g) * w)},${Math.round(b + (255 - b) * w)},${a})`;
      const dark = a => `rgba(${Math.round(r * 0.6)},${Math.round(g * 0.6)},${Math.round(b * 0.6)},${a})`;
      k = [mix(0, 0.22), dark(0), mix(0.35, 0), mix(0.35, 0.70), mix(0, 0.55), dark(0), mix(0, 0.3), mix(0.75, 0), mix(0.75, 0.90), mix(0.5, 0)];
      flareInks.set(col, k);
    }
    return k;
  }

  // Ships from before guns were a list: two side guns on one row, and a nose that fires beams and seekers.
  function legacyGuns(s, cols) {
    if (!Number.isInteger(s.gunL) || !Number.isInteger(s.gunR) || !Number.isInteger(s.gunRow)) return [];
    const nose = s.nose ?? Math.floor(cols / 2), noseRow = s.noseRow || 0;
    return [{ c: s.gunL, r: s.gunRow, type: 'laser' }, { c: nose, r: noseRow, type: 'beam' },
            { c: s.gunR, r: s.gunRow, type: 'laser' }, { c: nose, r: noseRow, type: 'seeker' }];
  }

  // Which guns answer which threat (game.js fireAt). Small threats: laser guns take turns; medium: every
  // laser gun; big: a beam from every laser and beam gun, spread left to right, or a seeker volley from
  // the seeker guns. A ship missing a kind borrows from the others.
  function firePlan(guns) {
    const of = (...types) => guns.map((g, i) => (types.includes(g.type) ? i : -1)).filter(i => i >= 0);
    let laser = of('laser'); if (!laser.length) laser = of('beam'); if (!laser.length) laser = of('seeker');
    let beam = of('laser', 'beam'); if (!beam.length) beam = of('seeker');
    const seeker = of('seeker');
    const order = beam.slice().sort((a, b) => guns[a].x - guns[b].x || a - b);
    const beamSpread = beam.map(i => order.indexOf(i) - (beam.length - 1) / 2);
    return { laser, beam, beamSpread, seeker };
  }

  // One ship in the shared format -> what the game draws. Flares sit under pixel (c, r), nudged by
  // dx/dy game px; the game wants offsets from the ship's centre (x) and from flareBase, the
  // bottom edge less 5 px (y). Guns keep their offset from the ship's centre.
  function toShip(s, key, stock) {
    const cols = s.rows[0].length, rows = s.rows.length;
    const bmp = s.rows.map(r => Array.from(r, paintOf));
    const count = {};
    for (const row of bmp) for (const v of row) if (v) count[v] = (count[v] || 0) + 1;
    const used = Object.keys(count).map(Number);
    let look = s.look || CUSTOM_LOOK;
    if (used.some(v => v !== 1)) {
      // Painted: drawBmp fills each palette index in its own color, at the alpha of the color it's given.
      bmp.paint = PALETTE;
      bmp.inks = used.sort((a, b) => a - b);
      if (!s.look) look = lookFor(PALETTE[used.reduce((a, b) => (count[b] > count[a] ? b : a))]);
    } else {
      for (const row of bmp) for (let c = 0; c < cols; c++) row[c] = row[c] ? 1 : 0;
    }
    const flares = (s.flares || []).map(f => ({
      xOff: f.c * PX + HALF - cols * PX / 2 + (f.dx || 0),
      yOff: (f.r + 1) * PX - rows * PX + 5 + (f.dy || 0),
      size: f.size, len: f.len ?? f.size, taper: f.taper ?? 0.6, shape: f.shape || 'arch', wobble: f.wobble ?? 1,
      col: f.fire ? 'fire' : rgbOf(f.color), burstWScale: 0,
    }));
    const guns = (Array.isArray(s.guns) ? s.guns : legacyGuns(s, cols)).map(g => ({
      c: g.c, r: g.r, type: GUN_TYPES.includes(g.type) ? g.type : 'laser', color: rgbOf(g.color),
      x: g.c * PX + HALF - cols * PX / 2, y: g.r * PX + HALF - rows * PX / 2,
    }));
    if (!guns.length) guns.push({ c: Math.floor(cols / 2), r: 0, type: 'laser', color: null, x: Math.floor(cols / 2) * PX + HALF - cols * PX / 2, y: HALF - rows * PX / 2 });
    return {
      key, id: s.id, name: s.name, bmp, flares, stock, guns, fire: firePlan(guns),
      split: s.split == null ? null : s.split, blast: s.blast || null,
      look, bayDy: s.bayDy || 0, locked: !!s.locked,
      quotes: (s.quotes || []).slice(),
    };
  }

  // Ships only this browser has (the server couldn't store them; hangar-store.js keeps the copy).
  function localShips(serverIds) {
    try {
      const list = JSON.parse(localStorage.getItem('ph_hangar_local') || '[]');
      return Array.isArray(list) ? list.filter(s => s && typeof s.id === 'string' && /^[a-z0-9]{6,16}$/.test(s.id) &&
        !serverIds.has(s.id) && typeof s.name === 'string' && s.name.length >= 1 && s.name.length <= 10 &&
        (Array.isArray(s.guns) || ['gunL', 'gunR', 'gunRow'].every(k => Number.isInteger(s[k]))) && Array.isArray(s.rows) && s.rows.length >= 3 && s.rows.length <= 40 &&
        s.rows.every(r => typeof r === 'string' && r.length === s.rows[0].length && r.length >= 3 && r.length <= 29 &&
                          /^[0-9a-o]+$/.test(r))).slice(0, 12) : [];
    } catch (_) { return []; }
  }

  const stock = STOCK_SHIPS.map(s => toShip(s, s.id, true));
  const byKey = {};
  for (const s of stock) byKey[s.key] = s;
  const custom = [];
  const gone = {};                                 // names of ships removed since the page loaded: one can still be warping out
  function setCustom(list) {
    for (const s of custom) { gone[s.key] = s.name; delete byKey[s.key]; }
    custom.length = 0;
    for (const s of list) {
      try { const ship = toShip(s, 'custom:' + s.id, false); custom.push(ship); byKey[ship.key] = ship; }
      catch (err) { console.warn('ph-intercept: skipped a custom ship that could not be read', err); }
    }
  }
  const fromServer = Array.isArray(window.CUSTOM_SHIPS) ? window.CUSTOM_SHIPS : [];
  setCustom([...fromServer, ...localShips(new Set(fromServer.map(s => s.id)))]);

  // Where shots leave a ship. Lasers carry the index of the gun they left from; a ship swapped while
  // a shot is still on screen falls back to its first gun.
  const NO_SHIP = toShip({ rows: ['010', '111', '101'] }, '', false);
  window.shipGuns = key => (byKey[key] || byKey.protector || NO_SHIP);
  window.shipGunAt = (key, i) => { const s = window.shipGuns(key); return s.guns[i] || s.guns[0]; };
  // The two guns the launch gun check rings, and the gun seekers leave from, as canvas points.
  window.shipGunTipPos = function (key, cx, cy) {
    const s = window.shipGuns(key), f = s.fire;
    const L = s.guns[f.laser[0]], R = s.guns[f.laser[f.laser.length - 1]], N = s.guns[f.seeker[0] ?? f.beam[0]];
    return { lx: cx + L.x, rx: cx + R.x, gy: cy + L.y, ry: cy + R.y, nx: cx + N.x, ny: cy + N.y };
  };

  const all = () => [...stock, ...custom];
  const map = (list, fn) => Object.fromEntries(list.map(s => [s.key, fn(s)]));
  const listeners = [];
  let memos = {};
  const memo = (k, fn) => memos[k] || (memos[k] = fn());

  // The HANGAR window (hangar.js, hangar-store.js, hangar.css) is only downloaded the first time
  // someone opens it.
  const HANGAR_V = encodeURIComponent((document.currentScript && document.currentScript.dataset.hangarV) || '1');
  let hangar = null;
  function loadHangar() {
    if (!hangar) hangar = new Promise((resolve, reject) => {
      const css = document.createElement('link'); css.rel = 'stylesheet'; css.href = '/static/css/hangar.css?v=' + HANGAR_V;
      document.head.appendChild(css);
      const add = src => new Promise((ok, no) => { const el = document.createElement('script'); el.src = src; el.onload = ok; el.onerror = no; document.head.appendChild(el); });
      add('/static/js/hangar-store.js?v=' + HANGAR_V).then(() => add('/static/js/hangar.js?v=' + HANGAR_V))
        .then(() => resolve(window.PhHangar), err => { hangar = null; reject(err); });
    });
    return hangar;
  }

  window.Ships = {
    EDITOR_KEY, PALETTE, GUN_TYPES, flareInk,
    // A ship in the shared format, as the game would fly it (the hangar's preview).
    build(s) { return toShip(s, '', false); },
    get(key) { return byKey[key] || null; },
    stock() { return STOCK_SHIPS; },
    custom() { return custom; },
    // Stock ships, then hangar ships, then locked stock entries (MISSINGNO.), then the hangar slot.
    pickerList() {
      return memo('picker', () => [...stock.filter(s => !s.locked).map(s => s.key), ...custom.map(s => s.key),
              ...stock.filter(s => s.locked).map(s => s.key), EDITOR_KEY]);
    },
    // The HUD asks for these every frame; they only change when the hangar does.
    bmps()   { return memo('bmps',   () => ({ ...map(all(), s => s.bmp),           [EDITOR_KEY]: EDITOR_BMP, [MORE_KEY]: MORE_BMP })); },
    colors() { return memo('colors', () => ({ ...map(all(), s => s.look.pick),     [EDITOR_KEY]: CUSTOM_LOOK.pick, [MORE_KEY]: CUSTOM_LOOK.pick })); },
    glows()  { return memo('glows',  () => ({ ...map(all(), s => s.look.pickGlow), [EDITOR_KEY]: CUSTOM_LOOK.pickGlow, [MORE_KEY]: CUSTOM_LOOK.pickGlow })); },
    labels() { return memo('labels', () => ({ ...gone, ...map(all(), s => s.name), [EDITOR_KEY]: 'HANGAR', [MORE_KEY]: 'MORE' })); },
    configs() {
      return map(all(), s => ({ bmp: s.bmp, color: s.look.color, glow: s.look.glow, dimColor: s.look.dim, flares: s.flares,
                                flareSplitRow: s.split, launchBlastYOff: s.blast ? s.blast.dy : undefined,
                                launchBlastSourceHW: s.blast ? s.blast.hw : undefined }));
    },
    quotes() { return map(all(), s => s.quotes); },
    // How far a ship sits back in its carrier bay, beyond half its height.
    bayDy(key) { return (byKey[key] && byKey[key].bayDy) || 0; },
    // 8 entries keep the stock 4x2 / 2x4 grid. More widen it to 5 columns, then add rows,
    // then add columns instead once the menu would run off the top of the screen. What still doesn't fit
    // (a sideways phone with a full hangar) goes on more pages: the last slot is MORE, which turns the page.
    pickerPage(all, compact, screenW, menuBottomY, page) {
      const n = all.length;
      const slotW = compact ? 85 : 90, slotH = compact ? 70 : 82, pad = 10;
      let cols = compact ? 2 : (n <= 8 ? 4 : 5);
      let rows = Math.ceil(n / cols);
      while (rows * slotH + pad * 2 > menuBottomY - 12 && (cols + 1) * slotW + pad * 2 <= screenW - 8) {
        cols++; rows = Math.ceil(n / cols);
      }
      rows = Math.min(rows, Math.max(1, Math.floor((menuBottomY - 12 - pad * 2) / slotH)));
      if (n <= cols * rows) return { cols, rows, list: all };
      const per = Math.max(1, cols * rows - 1), at = (page || 0) % Math.ceil(n / per);
      return { cols, rows, list: [...all.slice(at * per, (at + 1) * per), MORE_KEY] };
    },
    isEditor(key) { return key === EDITOR_KEY; },
    isMore(key) { return key === MORE_KEY; },
    // How much a ship shrinks to sit in its slot above its name.
    pickerFit(key, slotW, slotH) {
      const b = this.bmps()[key];
      return Math.min(1, (slotH - 24) / (b.length * 2), (slotW - 6) / (b[0].length * 2));
    },
    // opts: { current, fly(key), taken(key) } from the player whose picker opened it.
    openEditor(opts) {
      loadHangar().then(w => w.open(opts)).catch(err => console.warn('ph-intercept: the hangar could not load', err));
    },
    // The hangar saved or removed ships: the picker and the game take them at once, no reload.
    // A player flying a removed ship is moved to a stock one (game.js).
    apply(list) {
      setCustom(list); memos = {};
      for (const fn of listeners) fn();
    },
    onChange(fn) { listeners.push(fn); },
  };
})();
