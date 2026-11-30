// Custom ships from the ship editor (SHIP_EDITOR=true). The server injects them as
// window.CUSTOM_SHIPS; this turns them into the same shapes as the stock ships and
// exposes window.CustomShips to hud.js and game.js.
(function () {
  'use strict';
  const COLOR = 'rgba(195,208,240,0.95)', GLOW = 'rgba(170,190,235,0.55)', DIM = 'rgba(195,208,240,0.55)';
  const PICK_COLOR = 'rgba(195,208,240,0.85)', PICK_GLOW = 'rgba(170,190,235,0.32)';
  const DEFAULT_QUOTES = ['Custom ship, standing by.'];
  const EDITOR_KEY = '__ship_editor__';
  const EDITOR_URL = '/static/ship-editor.html';

  // "+" icon for the picker slot that opens the editor (9x9)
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

  const ships = [];
  const byKey = {};
  for (const s of (Array.isArray(window.CUSTOM_SHIPS) ? window.CUSTOM_SHIPS : [])) {
    try {
      const bmp = s.rows.map(r => Array.from(r, ch => (ch === '1' ? 1 : 0)));
      const cols = bmp[0].length, rows = bmp.length;
      // Flares are stored by pixel; convert to the offsets game.js expects:
      // x from ship centre, y from flareBase (= bottom edge - 5px), both in canvas px.
      const flares = (s.flares || []).map(f => ({
        xOff: f.c * PX + (PX - 1) / 2 - cols * PX / 2,
        yOff: (f.r + 1) * PX - rows * PX + 5,
        size: f.size, len: f.len, shape: f.shape, col: f.fire ? 'fire' : null, burstWScale: 0,
      }));
      const ship = {
        key: 'custom:' + s.id, id: s.id, name: s.name, bmp, flares,
        gunL: s.gunL, gunR: s.gunR, gunRow: s.gunRow, nose: s.nose,
        split: s.split == null ? null : s.split,
        quotes: s.quotes && s.quotes.length ? s.quotes.slice() : DEFAULT_QUOTES.slice(),
      };
      ships.push(ship);
      byKey[ship.key] = ship;
    } catch (err) {
      console.warn('ph-intercept: skipped a custom ship that could not be read', err);
    }
  }

  // Shot origins: same maths as shipGunTipPos() in game-bitmaps.js.
  const stockGunTipPos = shipGunTipPos;
  shipGunTipPos = function (ship, cx, cy) {
    const s = byKey[ship];
    if (!s) return stockGunTipPos(ship, cx, cy);
    const ox = cx - bmpW(s.bmp) * PX / 2, oy = cy - bmpH(s.bmp) * PX / 2, half = (PX - 1) / 2;
    return { lx: ox + s.gunL * PX + half, rx: ox + s.gunR * PX + half,
             nx: ox + s.nose * PX + half, gy: oy + s.gunRow * PX + half, ny: oy + half };
  };

  // Carrier: the stock layout has one empty bay (row 2, far right). The first custom
  // ship parks there; any others have no bay and dock at the carrier centre, which
  // game.js already handles for ships missing from CARRIER_SHIP_ORDER.
  if (ships.length && CARRIER_SHIP_ORDER.length === 7) {
    CARRIER_SHIP_ORDER.push(ships[0].key);
    CARRIER_BAY_DX.push(135);  CARRIER_BAY_DY.push(42);
    CARRIER_BUMP_DX.push(135); CARRIER_BUMP_DY.push(111);
  }

  const map = fn => Object.fromEntries(ships.map(s => [s.key, fn(s)]));
  const editorOn = () => window.SHIP_EDITOR === true && !window.READ_ONLY;

  window.CustomShips = {
    EDITOR_KEY, EDITOR_URL,
    ships,
    // Stock ships, then custom ships, then trailing stock entries (MISSINGNO), then the editor slot.
    pickerList(stock, trailing) {
      return [...stock, ...ships.map(s => s.key), ...trailing, ...(editorOn() ? [EDITOR_KEY] : [])];
    },
    bmps()   { return { ...map(s => s.bmp),     [EDITOR_KEY]: EDITOR_BMP }; },
    colors() { return { ...map(() => PICK_COLOR), [EDITOR_KEY]: PICK_COLOR }; },
    glows()  { return { ...map(() => PICK_GLOW),  [EDITOR_KEY]: PICK_GLOW }; },
    labels() { return { ...map(s => s.name),    [EDITOR_KEY]: 'EDITOR' }; },
    configs() {
      return map(s => ({ bmp: s.bmp, color: COLOR, glow: GLOW, dimColor: DIM,
                         flares: s.flares, flareSplitRow: s.split }));
    },
    quotes() { return map(s => s.quotes); },
    // 8 entries keep the stock 4x2 / 2x4 grid. More widen it to 5 columns, then add rows,
    // then add columns instead once the menu would run off the top of the screen.
    pickerGrid(n, compact, screenW, menuBottomY) {
      const slotW = compact ? 85 : 90, slotH = compact ? 70 : 82, pad = 10;
      let cols = compact ? 2 : (n <= 8 ? 4 : 5);
      let rows = Math.ceil(n / cols);
      while (rows * slotH + pad * 2 > menuBottomY - 12 && (cols + 1) * slotW + pad * 2 <= screenW - 8) {
        cols++; rows = Math.ceil(n / cols);
      }
      return { cols, rows };
    },
    isEditor(key) { return key === EDITOR_KEY; },
    openEditor() { window.location.href = EDITOR_URL; },
  };
})();
