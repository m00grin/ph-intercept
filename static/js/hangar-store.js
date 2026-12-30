// The hangar's copy in this browser (used by hangar.js). The server copy (/api/ships, /app/data/hangar.json) is
// shared by every screen at home; this copy keeps a drawing safe when the server can't take it
// (no writable /app/data, server down, a save refused) and holds autosaved drafts.
//
// IndexedDB 'ph-hangar':
//   ships:  { id, ship, onServer, pending, error, trashedAt, updatedAt }
//           pending = changed here and not yet on the server; error = why the server refused it
//   drafts: { id, ship, updatedAt }  the hangar window's unsaved work, one per ship
// Ships that exist only in this browser are also mirrored to localStorage 'ph_hangar_local' so
// ships.js can fly them without waiting on IndexedDB at page load.
(function () {
  'use strict';
  const DB_NAME = 'ph-hangar', DB_VERSION = 2;   // 2: rebuilds the stores if a version 1 database came up empty
  const LOCAL_KEY = 'ph_hangar_local';
  const NOTICE_KEY = 'ph_hangar_local_notice';
  const TRASH_MS = 30 * 86400 * 1000;
  const ID_CHARS = 'abcdefghijklmnopqrstuvwxyz0123456789';

  let dbp = null;
  function db() {
    if (dbp) return dbp;
    dbp = new Promise((resolve, reject) => {
      const req = indexedDB.open(DB_NAME, DB_VERSION);
      req.onupgradeneeded = () => {
        const d = req.result;
        if (!d.objectStoreNames.contains('ships')) d.createObjectStore('ships', { keyPath: 'id' });
        if (!d.objectStoreNames.contains('drafts')) d.createObjectStore('drafts', { keyPath: 'id' });
      };
      req.onsuccess = () => {
        const d = req.result;
        d.onclose = d.onversionchange = () => { dbp = null; try { d.close(); } catch (_) {} };
        resolve(d);
      };
      req.onerror = () => reject(req.error);
    });
    dbp.catch(() => { dbp = null; });
    return dbp;
  }
  async function tx(store, mode, fn) {
    const d = await db();
    return new Promise((resolve, reject) => {
      const t = d.transaction(store, mode), s = t.objectStore(store);
      let out;
      Promise.resolve(fn(s, v => { out = v; })).catch(reject);
      t.oncomplete = () => resolve(out);
      t.onerror = t.onabort = () => reject(t.error);
    });
  }
  // A browser that blocks site storage still saves to the server: its copy just lives until the page closes.
  let memory = null;
  async function reach() {
    if (memory) return true;
    try { await db(); return false; } catch (_) { memory = { ships: new Map(), drafts: new Map() }; return true; }
  }
  const copy = rec => JSON.parse(JSON.stringify(rec));
  const all = async store => ((await reach()) ? [...memory[store].values()].map(copy)
    : tx(store, 'readonly', (s, set) => { s.getAll().onsuccess = e => set(e.target.result); }));
  const put = async (store, rec) => { if (await reach()) memory[store].set(rec.id, copy(rec)); else await tx(store, 'readwrite', s => { s.put(rec); }); };
  const del = async (store, id) => { if (await reach()) memory[store].delete(id); else await tx(store, 'readwrite', s => { s.delete(id); }); };

  // 12 characters: far past the server's 8-character ids, so a ship drawn here can keep its id
  // when it reaches the server without landing on another screen's ship.
  function newId() {
    const b = crypto.getRandomValues(new Uint8Array(12));
    return Array.from(b, x => ID_CHARS[x % ID_CHARS.length]).join('');
  }

  async function api(path, body) {
    const opt = body ? { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {};
    if (window.AbortSignal && AbortSignal.timeout) opt.signal = AbortSignal.timeout(15000);
    const res = await fetch(path, opt);
    let data = {}; try { data = await res.json(); } catch (_) {}
    if (!res.ok) { const e = new Error(data.error || `server said ${res.status}`); e.status = res.status; throw e; }
    return data;
  }

  let server = { reachable: false, writable: false, readOnly: !!window.READ_ONLY, limits: null, trash: [], versions: {} };

  // A ship's id changed on the way to the server (an id already in the trash): keep each screen's picked ship pointing at it.
  function followId(oldId, newIdv) {
    for (const k of ['ph_ship', 'ph_p2_ship']) {
      try { if (localStorage.getItem(k) === 'custom:' + oldId) localStorage.setItem(k, 'custom:' + newIdv); } catch (_) {}
    }
  }

  function mirrorLocal(recs) {
    const local = recs.filter(r => !r.onServer && !r.trashedAt && !r.error).map(r => r.ship);
    try {
      if (local.length) localStorage.setItem(LOCAL_KEY, JSON.stringify(local));
      else localStorage.removeItem(LOCAL_KEY);
    } catch (_) {}
  }

  async function purgeTrash(recs) {
    const now = Date.now(), keep = [];
    for (const r of recs) {
      if (r.trashedAt && now - r.trashedAt > TRASH_MS) await del('ships', r.id);
      else keep.push(r);
    }
    return keep;
  }

  // Send one record to the server. Returns the record as it now stands.
  async function push(rec) {
    try {
      const { ship } = await api('/api/ships/save', { ship: rec.ship });
      if (ship.id !== rec.id) { await del('ships', rec.id); followId(rec.id, ship.id); }
      const out = { id: ship.id, ship, onServer: true, pending: false, error: null, trashedAt: null, updatedAt: Date.now() };
      await put('ships', out);
      return out;
    } catch (err) {
      // A 400 is the ship itself (kept here, not retried until it changes); anything else is the
      // server (full, or locked since the last look) or the network, so it's tried again next time.
      rec.error = err.status === 400 ? err.message : null;
      rec.full = err.status === 409;
      if (err.message === 'read-only mode') server.readOnly = true;
      rec.lastTry = err.message;
      await put('ships', rec);
      return rec;
    }
  }

  // Under READ_ONLY ships stay in the browser they were drawn in, until it's unlocked with ADMIN_KEY.
  const canPush = () => server.reachable && server.writable && !server.readOnly;
  const MAX_SHIPS = 12;   // the server's own limit; here it counts the ones the server never sees too

  // Under READ_ONLY a change to a ship on the server becomes a ship of this browser's own; the server's stays as it is.
  async function asCopy(rec) {
    const id = newId(), out = { ...rec, id, ship: { ...rec.ship, id }, onServer: false };
    await put('ships', out); await del('ships', rec.id);
    return out;
  }
  // Bring the two copies together. The server wins for ships changed only there; ships changed
  // here first (pending) go up when the server can take them.
  let syncing = null;   // the last sync: a save or a removal waits for it, so it knows whether the server is there
  const sync = () => (syncing = syncOnce());
  const settled = () => Promise.resolve(syncing).catch(() => {});
  async function syncOnce() {
    let recs = await purgeTrash(await all('ships'));
    let data = null;
    try { data = await api('/api/ships'); } catch (_) {}
    if (data) {
      server = { reachable: true, writable: !!data.writable, readOnly: !!data.read_only,
                 limits: data.limits || null, trash: data.trash || [], versions: data.versions || {} };
      if (server.readOnly) recs = await Promise.all(recs.map(r => (r.pending && r.onServer ? asCopy(r) : r)));
      const byId = new Map(recs.map(r => [r.id, r]));
      const onServer = new Set();
      for (const ship of data.ships || []) {
        onServer.add(ship.id);
        const mine = byId.get(ship.id);
        if (mine && (mine.pending || mine.trashedAt)) continue;
        const rec = { id: ship.id, ship, onServer: true, pending: false, error: null, trashedAt: null, updatedAt: Date.now() };
        await put('ships', rec); byId.set(ship.id, rec);
      }
      // Gone from the server and not changed here. In the server's trash: another screen moved it there. Gone without
      // a trace: the server lost it (a damaged file, a container made again with no volume), so this copy goes back up.
      // Too long since this browser last saw it to know which: into this browser's own trash.
      const trashed = new Set((data.trash || []).map(t => t.id));
      for (const r of [...byId.values()]) {
        if (!r.onServer || r.pending || onServer.has(r.id)) continue;
        if (trashed.has(r.id)) { await del('ships', r.id); byId.delete(r.id); continue; }
        r.onServer = false;
        if (Date.now() - r.updatedAt < TRASH_MS) r.pending = true; else r.trashedAt = Date.now();
        await put('ships', r);
      }
      recs = [...byId.values()];
      if (canPush()) {
        for (const r of recs.filter(r => r.pending && !r.error && !r.trashedAt)) await push(r);
        recs = await all('ships');
      }
      // Order: the server's hangar order, then ships only this browser has.
      const order = new Map((data.ships || []).map((s, i) => [s.id, i]));
      recs.sort((a, b) => (order.get(a.id) ?? 1e9) - (order.get(b.id) ?? 1e9) || a.updatedAt - b.updatedAt);
    } else {
      server = { ...server, reachable: false, writable: false };
      recs.sort((a, b) => a.updatedAt - b.updatedAt);
    }
    mirrorLocal(recs);
    return recs;
  }

  // Ask the browser not to clear this site's storage under pressure. Called on a save (a user
  // action), since some browsers ask the person first.
  let persistAsked = false;
  function persist() {
    if (persistAsked || !navigator.storage || !navigator.storage.persist) return;
    persistAsked = true;
    navigator.storage.persisted().then(p => p || navigator.storage.persist()).catch(() => {});
  }

  // True the first time a ship is saved here only because the server can't store ships.
  function firstLocal() {
    try {
      if (localStorage.getItem(NOTICE_KEY)) return false;
      localStorage.setItem(NOTICE_KEY, String(Date.now()));
    } catch (_) {}
    return true;
  }

  const view = r => ({ ...r.ship, local: !r.onServer, pending: !!r.pending, error: r.error || null });

  window.HangarStore = {
    newId,
    // An imported ship file, through the server's save checks with nothing written: the clean
    // ship, or an error saying what's wrong. No server, no import: nothing unchecked gets in.
    async check(ship) { return (await api('/api/ships/check', { ship })).ship; },
    // { ships, mode: 'server' | 'browser' | 'offline', readOnly, limits, trash, versions }
    async list() {
      const recs = await sync();
      const live = recs.filter(r => !r.trashedAt);
      return {
        ships: live.map(view),
        mode: !server.reachable ? 'offline' : (server.writable ? 'server' : 'browser'),
        readOnly: server.readOnly, limits: server.limits, trash: server.trash, versions: server.versions,
      };
    },
    // Save a ship (from the hangar window, already in server shape). It's in this browser before the
    // server is asked, so nothing is lost if the server says no. Returns
    // { ship, where: 'server' | 'browser', error, firstLocal }.
    async save(ship) {
      persist();
      await put('drafts', { id: ship.id || 'new', ship, updatedAt: Date.now() });   // kept until the save is done
      await settled();
      const recs = await all('ships');
      let id = ship.id || newId(), prev = recs.find(r => r.id === id) || null;
      if (server.readOnly && prev && prev.onServer) { id = newId(); prev = null; }   // a shared ship stays as it is
      if (!prev && recs.filter(r => !r.trashedAt).length >= MAX_SHIPS) throw new Error(`the hangar is full (${MAX_SHIPS} ships)`);
      let rec = { id, ship: { ...ship, id }, onServer: !!(prev && prev.onServer), pending: true, error: null,
                  trashedAt: null, updatedAt: Date.now() };
      await put('ships', rec);
      if (canPush()) rec = await push(rec);
      if (server.readOnly && rec.pending && rec.onServer) rec = await asCopy(rec);
      await del('drafts', ship.id || 'new');
      if (rec.id !== id) await del('drafts', id);
      mirrorLocal(await all('ships'));
      const where = rec.pending ? 'browser' : 'server';
      return { ship: view(rec), where, error: rec.error || null, full: !!rec.full,
               firstLocal: where === 'browser' && !rec.error && server.reachable && !server.writable && firstLocal() };
    },
    // Server ships go to the server's trash; ships only this browser has go to a local trash
    // kept 30 days. Returns { where }.
    async remove(id) {
      await settled();
      const rec = (await all('ships')).find(r => r.id === id);
      if (!rec) return { where: null };
      if (rec.onServer && canPush()) {
        await api('/api/ships/delete', { id });
        await del('ships', id);
        mirrorLocal(await all('ships'));
        return { where: 'server' };
      }
      if (rec.onServer) throw new Error(server.readOnly ? 'READ_ONLY: ships on the server can\'t be moved to the trash'
                                                         : 'the server can\'t be reached; try again later');
      rec.trashedAt = Date.now(); rec.pending = false;
      await put('ships', rec);
      mirrorLocal(await all('ships'));
      return { where: 'browser' };
    },
    // Ships only this browser has that are in its trash (newest first).
    async localTrash() {
      return (await all('ships')).filter(r => r.trashedAt).sort((a, b) => b.trashedAt - a.trashedAt)
        .map(r => ({ id: r.id, name: r.ship.name, deletedAt: Math.floor(r.trashedAt / 1000) }));
    },
    async restoreLocal(id) {
      const rec = (await all('ships')).find(r => r.id === id && r.trashedAt);
      if (!rec) return null;
      rec.trashedAt = null; rec.pending = true; rec.error = null; rec.updatedAt = Date.now();
      await put('ships', rec);
      return (await this.save(rec.ship)).ship;
    },
    // Drafts: the hangar window's unsaved work, written every few strokes.
    async putDraft(key, ship) { await put('drafts', { id: key || 'new', ship, updatedAt: Date.now() }); },
    async drafts() { return (await all('drafts')).sort((a, b) => a.updatedAt - b.updatedAt); },
    async getDraft(key) { return (await all('drafts')).find(d => d.id === (key || 'new')) || null; },
    async dropDraft(key) { await del('drafts', key || 'new'); },
  };
})();
