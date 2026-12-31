// Every ship that comes with the game: its art, guns, and flames have to line up, and it has to fly.
import { test } from 'node:test'; import assert from 'node:assert/strict'; import fs from 'node:fs'; import vm from 'node:vm';
const read = f => fs.readFileSync(new URL('../../static/js/' + f, import.meta.url), 'utf8');
const ctx = { window: {}, document: { currentScript: null }, localStorage: { getItem: () => null }, console };
vm.createContext(ctx);
vm.runInContext(read('game-bitmaps.js') + read('stock-ships.js') + ';window.STOCK = STOCK_SHIPS; window.ORDER = CARRIER_SHIP_ORDER;' + read('ships.js'), ctx);
const { STOCK, ORDER, Ships } = ctx.window;

test('ids are unique, and every bay on the carrier has a ship', () => {
  const ids = [...STOCK].map(s => s.id);
  assert.equal(new Set(ids).size, ids.length);
  for (const id of ORDER) assert.ok(ids.includes(id), id);
});
for (const s of STOCK) test(`${s.name} is drawn and armed right`, () => {
  const w = s.rows[0].length, h = s.rows.length;
  assert.ok(s.rows.every(r => r.length === w && /^[0-9a-o]+$/.test(r)), 'rows are the same width');
  assert.ok(w >= 3 && w <= 29 && h >= 3 && h <= 40, `${w}x${h} fits the ship builder`);
  assert.ok(s.rows[0].includes('1') && s.rows[h - 1].includes('1'), 'no empty edge rows');
  if (!s.locked) assert.ok(s.rows.some(r => r[0] !== '0') && s.rows.some(r => r[w - 1] !== '0'), 'no empty edge columns');
  for (const g of s.guns) assert.ok([-1, 0, 1].some(d => (s.rows[g.r]?.[g.c + d] ?? '0') !== '0'), `gun ${JSON.stringify(g)} sits on the ship, or between two prongs`);
  for (const f of s.flares) assert.ok(f.c >= 0 && f.c < w && f.r >= 0 && f.r < h, `flame ${JSON.stringify(f)} is on the ship`);
  assert.ok(s.split == null || (s.split > 0 && s.split <= h), 'the split row is on the ship');
  assert.ok(s.name.length <= 10 && s.quotes.length > 0);
  const f = Ships.get(s.id).fire;
  for (const k of ['laser', 'beam']) assert.ok(f[k].length > 0, `it can fire a ${k}`);
});

test('visitor ships in this browser stay in the picker when the server has twelve', () => {
  const shared = [...Array(12)].map((_, i) => ({ id: 'srv' + i })), mine = [...Array(5)].map((_, i) => ({ id: 'mine0' + i }));
  const art = { name: 'X', rows: ['010', '111', '101'], guns: [{ c: 1, r: 0, type: 'laser' }], flares: [], quotes: [], split: null };
  const box = { window: { CUSTOM_SHIPS: shared.map(s => ({ ...s, ...art })) }, document: { currentScript: null }, console,
    localStorage: { getItem: k => (k === 'ph_hangar_local' ? JSON.stringify(mine.map(s => ({ ...s, ...art }))) : null) } };
  vm.createContext(box);
  vm.runInContext(read('game-bitmaps.js') + read('stock-ships.js') + read('ships.js'), box);
  const keys = Object.keys(box.window.Ships.bmps()).filter(k => k.startsWith('custom:'));
  assert.equal(keys.length, 17);
});
