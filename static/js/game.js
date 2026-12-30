// ── Pi-hole DNS game mode ─────────────────────────────────────────────
(function() {
  const canvas = document.getElementById('pihole-canvas');
  const ctx = canvas.getContext('2d');
  const phLinkEl = document.getElementById('pihole-link');
  // Provider branding per side. Side 2 can run a different provider than side 1.
  // An empty provider means the server hasn't been identified yet: no icon, a generic name.
  // Icon aspect is each viewBox's width/height: Pi-hole 88.32x129.93, AdGuard 91.3x93.5,
  // Technitium 16x16, Blocky 452x498, TelltaleDNS 64x64. Technitium's logo is a 16x16 grid of square cells,
  // so it's drawn at a whole number of device pixels per cell to stay sharp. The toggle
  // label names each provider's lists: Pi-hole GRAVITY, AdGuard BLOCKLIST, Technitium
  // BLOCK LIST, Blocky DENYLIST, TelltaleDNS LISTS.
  const _PROVIDER_META = {
    pihole:     { name: 'PI-HOLE',    icon: '/static/icons/pihole.svg',     aspect: 88.32 / 129.93, grid: 0,  toggle: 'GRAVITY' },
    adguard:    { name: 'ADGUARD',    icon: '/static/icons/adguard.svg',    aspect: 91.3 / 93.5,    grid: 0,  toggle: 'BLOCKLIST' },
    technitium: { name: 'TECHNITIUM', icon: '/static/icons/technitium.svg', aspect: 1.0,            grid: 16, toggle: 'BLOCK LIST' },
    blocky:     { name: 'BLOCKY',     icon: '/static/icons/blocky.svg',     aspect: 452 / 498,      grid: 0,  toggle: 'DENYLIST' },
    telltale:   { name: 'TELLTALE',   icon: '/static/icons/telltale.svg',   aspect: 1.0,            grid: 0,  toggle: 'LISTS' },
  };
  const _PENDING_META = { name: 'AD-BLOCKER', icon: '', aspect: 1.0, grid: 0, toggle: 'LISTS' };
  const _meta = p => p === '' ? _PENDING_META : (_PROVIDER_META[p] || _PROVIDER_META.pihole);
  const PROVIDER = window.PROVIDER === '' ? '' : (window.PROVIDER || 'pihole');
  const P2_PROVIDER = window.P2_PROVIDER === undefined ? PROVIDER : (window.P2_PROVIDER === '' ? '' : window.P2_PROVIDER);
  const _M1 = _meta(PROVIDER), _M2 = _meta(P2_PROVIDER);
  const PROVIDER_NAME = _M1.name, PROVIDER_ICON = _M1.icon;
  const PROVIDER_ICON_ASPECT = _M1.aspect, PROVIDER_ICON_GRID = _M1.grid;
  const PROVIDER_TOGGLE_LABEL = _M1.toggle;
  const P2_PROVIDER_NAME = _M2.name, P2_PROVIDER_ICON = _M2.icon;
  const P2_PROVIDER_ICON_ASPECT = _M2.aspect, P2_PROVIDER_ICON_GRID = _M2.grid;
  const settingsBtnEl = document.getElementById('settings-btn');

  // ── CRT power flash (on/off) ──────────────────────────────────────────
  // A pure CSS animation toggled by a class; playing it just re-adds the class
  // after a reflow so it restarts.
  const crtPowerEl   = document.getElementById('crt-power');
  // Fires only on a deliberate CRT toggle (never continuously), and the whole CRT
  // look is opt-in, so it intentionally ignores prefers-reduced-motion.
  function _playCrtOneShot(el, cls) {
    if (!el) return;
    el.classList.remove(cls);
    void el.offsetWidth;            // force reflow so the animation restarts
    el.classList.add(cls);
  }
  // The power flash and the filter's warm-up/cool-down (crt-warming / crt-cooling
  // fade the scanlines, glow and content bump) run together and end together, so
  // the flash drives the tube coming to life / dying rather than sitting over an
  // instant toggle. Cleared here on the flash's animationend; for power-off the
  // filter (crt-on) is dropped in the same frame the cool-down ends.
  if (crtPowerEl) crtPowerEl.addEventListener('animationend', () => {
    const wasOff = crtPowerEl.classList.contains('off');
    crtPowerEl.classList.remove('on', 'off');
    if (wasOff && !crtEnabled) document.body.classList.remove('crt-on', 'crt-cooling');
    else document.body.classList.remove('crt-warming');
  });

  let W = 0, H = 0;
  let _dpr = 1; // device pixel ratio the backing store is currently sized for

  let safeBottom = 0, safeTop = 0, hudSH = 108;
  let active = false, sseRetryDelay = 3000, _rafId = null;
  let lastT = 0;
  let activeEnemies = 0;
  let _vigGrad = null, _vigGradL = null, _vigGradR = null;
  let _vigGradW = -1, _vigGradH = -1, _vigGradIs2P = false;
  const HUD_SLIDE_DUR = 340;
  // HUD auto-hide: slides the whole strip off-screen after idle; summoned back by
  // pointer activity in the bottom reveal zone. Device-agnostic (mouse/touch/pen).
  // perf-clock ts of last reveal-keeping activity
  // 0 = fully shown, 1 = fully hidden (slide progress)
  // previous render ts, for frame-rate-independent easing
  // is the strip mostly shown (gates HUD interactions)
  let _lastPtrType = 'mouse';  // last pointer type seen (mouse hover keeps HUD alive; touch has no hover)
  // last --hud-h written (CRT HUD-easing band height), change-detected
  // last --crt-floor written (CRT reduction over that band)
  const AUTOHIDE_MS = 4000;    // idle time before the HUD slides away
  const HUD_FADE_DUR = 240;    // slide time-constant (ms)
  const explosions = [];
  let drone = { state: 'docked', x: 0, y: 0, lastFire: 0, side: 0, angle: 0, targetX: null, targetY: null, deployedAt: 0, recallAt: 0 };
  const droneMissiles = [];
  let drone2 = { state: 'docked', x: 0, y: 0, lastFire: 0, side: 0, angle: 0, targetX: null, targetY: null, deployedAt: 0, recallAt: 0 };
  const drone2Missiles = [];
  let hudStatsPollTimer = null, _onVisible = null, _onFocus = null, _sleepCheckTimer = null, _exitTimer = null;

  const domainFragments = [];
  const debris = [];
  const chainRings = [];
  // null=unknown, true, false
  // Reconciliation guard for the local blocking toggle: while a command is
  // pending, ignore stale poll reads (which lag the toggle round-trip + Pi-hole
  // propagation) so a delayed poll can't spuriously flip shipPowerState after a
  // genuine toggle. null = none pending, else true/false.
  let blockingCmdExpected = null, blockingCmdDeadline = 0;
  let _firstEnterFetch = false;
  // When blocking last transitioned to off. Unlike blockingOffAt (which the poll
  // recalibrates every tick to track a live countdown), this is set once per
  // off-transition so the 30s ground-crew timer can actually elapse even when the
  // provider reports a counting-down timer (e.g. an AdGuard remote timed disable).
  // ms; 0 = indefinite
  let shipPowerState = 'up';  // 'up' | 'down' | 'startup'
  const STARTUP_DUR = 1800;
  const POWERDOWN_DUR = 800;
  // 'none'|'arriving'|'present'|'leaving'
  const CARRIER_ARRIVE_DUR = 2200;
  const CARRIER_LEAVE_DUR = 1800;
  const LAUNCH_BOOST_DUR = 550;
  let gunCheckState = 0;
  const GUN_CHECK_AT = [0.68, 0.76];
  const GUN_CHECK_DUR = 130;
  let settingsMenuOpen = false;
  let mouseX = -1, mouseY = -1;

  function _storeGet(area, key) { try { return window[area].getItem(key); } catch { return null; } }
  function _storeSet(area, key, val) { try { window[area].setItem(key, val); } catch {} }
  function _storeDel(area, key) { try { window[area].removeItem(key); } catch {} }

  // Display toggles (persisted to localStorage)
  let showFriendlies = true;
  let showDomain     = true;
  let showClient     = false;
  let hudAutoHide    = false;   // slide the HUD away when idle
  let crtEnabled     = false;   // retro CRT-filter overlay
  // Read time: k stretches how long a blocked ship waits for its reply and how long a
  // friendly's label lasts; drop moves the ship's rest point toward the HUD (0 = today,
  // 1 = just above it) so the longer-lived ships have room to come down. Level 0 must
  // stay exactly the original behavior.
  const READ_LEVELS = [
    { k: 1,   drop: 0 },
    { k: 1.6, drop: 0.5 },
    { k: 2.2, drop: 0.9 },
  ];
  let readLevel      = 0;
  let gunnerMode     = false;   // the player flies the ship
  // Not on phones and tablets for now: a finger has to stay down to steer, so the gun never stops firing.
  const GUNNER_OFFERED = !(window.matchMedia && window.matchMedia('(pointer: coarse)').matches);
  (function _loadDisplaySettings() {
    try {
      const s = JSON.parse(localStorage.getItem('ph_display'));
      if (s) {
        if (s.friendlies != null) showFriendlies = !!s.friendlies;
        if (s.domain     != null) showDomain     = !!s.domain;
        if (s.client     != null) showClient      = !!s.client;
        if (s.autohide   != null) hudAutoHide     = !!s.autohide;
        if (s.crt        != null) crtEnabled      = !!s.crt;
        if (s.gunner     != null) gunnerMode      = !!s.gunner && GUNNER_OFFERED;
        if (Number.isInteger(s.read)) readLevel   = Math.max(0, Math.min(READ_LEVELS.length - 1, s.read));
      }
    } catch {}
    if (crtEnabled && document.body) document.body.classList.add('crt-on');
  })();
  // With HIDE_DOMAIN the server sends opaque tokens: never draw them, but keep the stored preference.
  let _domainPref = showDomain;
  if (window.HIDE_DOMAIN) showDomain = false;
  function _saveDisplaySettings() {
    const domain = window.HIDE_DOMAIN ? _domainPref : showDomain;
    try { localStorage.setItem('ph_display', JSON.stringify({ friendlies: showFriendlies, domain: domain, client: showClient, autohide: hudAutoHide, crt: crtEnabled, read: readLevel, gunner: gunnerMode })); } catch {}
  }
  function _shipRestY() {
    const base = H * 0.65;
    const drop = READ_LEVELS[readLevel].drop;
    if (!drop) return base;
    const floor = H - hudSH - safeBottom - 80;
    return base + Math.max(0, floor - base) * drop;
  }
  // Where a ship is placed outright (page load, resize), rather than where it glides to.
  const _shipSnapY = () => readLevel ? _shipRestY() : (H - safeBottom) * 0.65;
  // A busy network eases the stretch back toward normal so the screen doesn't pile up.
  function _readK(P) {
    const k = READ_LEVELS[readLevel].k;
    if (k === 1) return 1;
    const ease = Math.max(0, Math.min(1, 1 - (P.entities.length - 18) / 18));
    return 1 + (k - 1) * ease;
  }
  // ── Background settings (mode + sky preset) ───────────────────────
  // Persisted under ph_bg and applied live via window.applyBgMode / window.applySkyPreset
  // (see starfield-lite.js). Initial values come from window.BG_CONFIG, which index.html
  // already reconciled with localStorage. The picker is always shown; the compose/env values
  // load as the default and stay authoritative for CUSTOM: BG_IMAGE (if set) is always loaded
  // into #bg-image, so CUSTOM works regardless of the in-app selection (backward compatible).
  const SKY_PRESET_ORDER  = ['summer_triangle', 'orion', 'scorpius', 'southern_cross'];
  const SKY_PRESET_LABELS = { summer_triangle: 'SUMMER TRIANGLE', orion: 'ORION', scorpius: 'SCORPIUS', southern_cross: 'SOUTHERN CROSS' };
  // 'image' mode is labelled CUSTOM in the UI; it's only selectable when BG_IMAGE is configured.
  const BG_MODE_ORDER  = ['starfield', 'nebula', 'outrun', 'dark', 'image'];
  const BG_MODE_LABELS = { starfield: 'STARFIELD', nebula: 'NEBULA', outrun: 'OUTRUN', dark: 'DARK', image: 'CUSTOM' };
  const _bgCfg0 = window.BG_CONFIG || {};
  const bgImageAvailable = !!_bgCfg0.bg_image;   // BG_IMAGE set in compose -> CUSTOM is selectable
  let bgMode   = BG_MODE_ORDER.includes(_bgCfg0.bg_mode) ? _bgCfg0.bg_mode : 'starfield';
  let bgPreset = SKY_PRESET_ORDER.includes(_bgCfg0.sky_preset) ? _bgCfg0.sky_preset : 'summer_triangle';
  // Background picker flyouts. The BACKGROUND row opens a mode flyout (STARS/NEBULA/DARK);
  // choosing STARS opens a further sky-preset flyout that cascades off it. Selections apply
  // live and keep the flyouts open (compare freely); clicking away closes them.
  let bgMenuOpen = false;   // mode flyout open
  let bgSkyOpen  = false;   // sky-preset cascade open (only meaningful with starfield)
  function _saveBgSettings() {
    try { localStorage.setItem('ph_bg', JSON.stringify({ mode: bgMode, preset: bgPreset })); } catch {}
  }
  function _applyBgMode(mode) {
    bgMode = mode;
    if (window.applyBgMode) window.applyBgMode(mode);
    _saveBgSettings();
  }
  function _applyBgPreset(preset) {
    bgPreset = preset;
    const _p = (window.SKY_PRESETS || {})[preset];
    if (_p && window.applySkyPreset) window.applySkyPreset(_p.ra, _p.dec);
    _saveBgSettings();
  }
  // ── 2P state ──────────────────────────────────────────────────────
  let twoPlayerMode = 'off';        // 'off' | 'local'
  // 'none' | 'out' | 'in'
  // set once per off-transition; see blockingOffSince
  // Reconciliation guard for locally-issued remote toggles. While a command is
  // pending, ignore stale poll reads (which lag the toggle round-trip + Pi-hole
  // propagation) so they can't clobber optimistic state or kill the in-flight
  // startup/powerdown animation. p2CmdExpected: null = none pending, else true/false.
  let p2CmdExpected = null, p2CmdDeadline = 0;
  let p2StatsPollTimer = null;
  let _p1ShipVisible = false;       // true once P1 has live data (gated in 2P mode)
  let _p2ShipVisible = false;       // true once P2 has live data (drives ship arrival)
  let _p2ShipRipInAt = 0;           // perf.now() when ship arrival animation fires
  let _2pBannerAt = 0;              // perf.now() when 2P mode first activated (banner anim)
  // lerped carrier center X for smooth 2P mode transitions
  // 'none'|'arriving'|'present'|'leaving'
  let _p2FastDepart = false;    // true while ship is animating off-screen after disconnect
  let _p2BottomEntry = false;   // true when ship enters from bottom (suppress rip-in trail)
  let _p2SnapReveal = false;    // true on page-load refresh: snap P2 ship to position, no animation

  // 'protector'|'falcon'|'swordfish'|'arwing'|'enterprise'|'serenity'|'normandy'|'pes'
  // 'none' | 'out' | 'in'
  const WARP_OUT_DUR = 300;
  const WARP_IN_DUR = 500;
  let shakeAt = 0, shakeDur = 0, shakeAmp = 0;
  let missingnoGlitchAt = 0, missingnoGlitchCooldown = 0;
  // ── Per-player state ────────────────────────────────────────────────────
  // P1 is the left (or only) ship; P2 is the right-hand ship in 2P mode. These
  // two objects replace the hand-mirrored p2*-prefixed globals so the drawing
  // and state-machine code can take a player and run once instead of twice.
  // Only fields whose P1/P2 initial values genuinely differ are passed in.
  function makePlayer(init) {
    return {
      api: 'pihole',          // endpoint base: /api/<api>/...
      gravityPollTimer: null,
      shipQuote: null,        // { text: string, shownAt: number } | null
      shipQuoteCooldown: 0,   // performance.now() ts; no new quotes until after this
      shipQuoteDeck: [],      // shuffled queue for the current ship
      shipQuoteDeckFor: null, // which ship the deck was built for
      shipQuoteLastShown: null,
      shipMenuOpen: false,
      shipMenuHovered: false,
      shipMenuItems: [], shipMenuPage: 0,
      shipMenuHitbox: { x: 0, y: 0, w: 0, h: 0 },
      shipMenuPopupBox: null,
      shieldMenuOpen: false,
      shieldHovered: false,
      shieldMenuItems: [],
      shieldHitbox: { x: 0, y: 0, w: 0, h: 0 },
      shieldMenuPopupBox: null,
      arrowHovered: false,
      arrowHitbox: { x: 0, y: 0, w: 0, h: 0 },
      shipBodyHitbox: { x: 0, y: 0, w: 0, h: 0 },
      gravityState: 'idle',
      gravityDoneAt: 0,
      hudStats: { blocked: null, queries: null, no_error: null, percent: null },
      hudGravity: null,
      blockingEnabled: null,
      blockingDuration: 0,
      blockingOffAt: 0,
      blockingOffSince: 0,
      powerdownAt: 0,
      startupAt: 0,
      launchAt: 0,
      carrierState: 'none',
      carrierY: 0,
      carrierRestY: 0,
      carrierArrivingAt: 0,
      carrierLeavingAt: 0,
      _carrierSmoothX: 0,
      crewMembers: [],
      crewNextSpawn: 0,
      lastFuelAt: 0,
      currentShip: 'protector',
      shipX: 0,
      shipY: 0,
      warpState: 'none',
      warpAt: 0,
      warpNextShip: null,
      warpPrevShip: null,
      entities: [],
      queue: [],
      lasers: [],
      evtSource: null,
      gunCheckFiredAt: [0, 0],
      lastEnemyAt: 0,
      idleBlend: 0,
      lastGun: 0,
      lastSpawn: 0,
      ...init,
    };
  }
  const P1 = makePlayer({});
  const P2 = makePlayer({ api: 'pihole2', shipY: -300, currentShip: _storeGet('localStorage', 'ph_p2_ship') || 'falcon',});
  // Quintuple-click easter egg: embiggen the P1 ship to 3x for 5 seconds, then it
  // bounces back to normal on its own. A squash-and-stretch drives the grow/shrink.
  const SHIP_EGG_BIG = 3;
  const SHIP_EGG_HOLD = 5000;  // ms the ship stays big before auto-reverting
  let shipEggBig    = false;  // currently big (or growing to big)
  let shipEggBigUntil = 0;    // performance.now() timestamp the auto-revert fires
  let shipEggFrom   = 1;      // scale at the start of the running grow/shrink
  let shipEggTo     = 1;      // scale the current animation is heading to
  let shipEggAnimAt = -1;     // performance.now() the grow/shrink began (-1 = settled)
  let shipEggScale  = 1;      // last computed magnitude, reused for the hitbox + bubble
  let shipClickTimes = [];    // recent ship-click times, windowed for quintuple-click detection
  // Overshoot easing: settles past the target then eases back, for the "boing".
  function _easeOutBack(x) { const c1 = 2.2, c3 = c1 + 1; return 1 + c3 * Math.pow(x - 1, 3) + c1 * Math.pow(x - 1, 2); }
  const SHIP_QUOTES = Ships.quotes();
  function _secsUntilMidnight() {
    const now = new Date(), midnight = new Date(now);
    midnight.setHours(24, 0, 0, 0);
    return Math.round((midnight - now) / 1000);
  }
  // Timed-disable choices per provider: AdGuard offers its own set.
  const _disableOptions = p => p === 'adguard' ? [
    { label: '30 SEC',   timer: 30,   ms: 30000 },
    { label: '1 MIN',    timer: 60,   ms: 60000 },
    { label: '10 MIN',   timer: 600,  ms: 600000 },
    { label: '1 HR',     timer: 3600, ms: 3600000 },
    { label: 'TOMORROW', timerFn: _secsUntilMidnight },
    { label: 'DISABLE',  timer: null, ms: 0 },
  ] : p === 'technitium' ? [   // from Technitium's own "Disable Blocking For" menu (1, 2, 5, 10, 15, 30 min, 1, 3 hr), trimmed
    { label: '1 MIN',   timer: 60,   ms: 60000 },
    { label: '5 MIN',   timer: 300,  ms: 300000 },
    { label: '30 MIN',  timer: 1800, ms: 1800000 },
    { label: '1 HR',    timer: 3600, ms: 3600000 },
    { label: 'DISABLE', timer: null, ms: 0 },
  ] : p === 'telltale' ? [     // TelltaleDNS pauses for 1 minute to 1 day, then turns blocking back on itself
    { label: '1 MIN',  timer: 60,    ms: 60000 },
    { label: '5 MIN',  timer: 300,   ms: 300000 },
    { label: '30 MIN', timer: 1800,  ms: 1800000 },
    { label: '1 HR',   timer: 3600,  ms: 3600000 },
    { label: '1 DAY',  timer: 86400, ms: 86400000 },
  ] : [
    { label: '10 SEC', timer: 10,  ms: 10000 },
    { label: '30 SEC', timer: 30,  ms: 30000 },
    { label: '5 MIN',  timer: 300, ms: 300000 },
    { label: 'DISABLE', timer: null, ms: 0 },
  ];
  const DISABLE_OPTIONS = _disableOptions(PROVIDER);
  const P2_DISABLE_OPTIONS = _disableOptions(P2_PROVIDER);
  // Blocked-entity tier palette [bodyColor, bodyGlow, reticleColor, reticleGlow], indexed
  // 0 = tier 0/1, 1 = tier 2, 2 = tier 3+. Hoisted out of the per-frame entity draw so the
  // array isn't re-allocated for every blocked entity every frame (values unchanged).
  const ENTITY_TIER_COLORS = [
    ['rgba(255,50,50,1)',  'rgba(255,60,40,0.35)',  'rgba(80,255,160,0.9)', 'rgba(60,240,140,0.6)'],
    ['rgba(255,130,30,1)', 'rgba(255,130,30,0.35)', 'rgba(0,220,255,0.9)',  'rgba(0,190,255,0.6)'],
    ['rgba(190,60,255,1)', 'rgba(190,60,255,0.35)', 'rgba(255,210,50,0.9)', 'rgba(255,175,30,0.6)'],
  ];
  // Draws one nacelle engine exhaust flame centered at (x, base).
  const flareInk = Ships.flareInk;
  function drawEngineFlare(x, base, ft, wScale = 1, lScale = wScale, taper = 0.6, shape = 'arch', wobble = 1, col = null) {
    const k = flareInk(col);
    const l = (21 + 2 * Math.sin(ft * 1.9) + 1.5 * Math.sin(ft * 3.1 + 0.7)) * lScale;
    const fw = (3.5 + 0.4 * wobble * Math.sin(ft * 2.7 + 0.3)) * wScale;
    const og = ctx.createRadialGradient(x, base + l * 0.3, 0, x, base + l * 0.3, l * 0.7);
    og.addColorStop(0, k[0]);
    og.addColorStop(1, k[1]);
    ctx.fillStyle = og;
    ctx.beginPath(); ctx.ellipse(x, base + l * 0.3, l * 0.35, l * 0.7, 0, 0, Math.PI * 2); ctx.fill();
    const fg = ctx.createLinearGradient(x, base, x, base + l);
    fg.addColorStop(0,    k[2]);
    fg.addColorStop(0.12, k[3]);
    fg.addColorStop(0.4,  k[4]);
    fg.addColorStop(1,    k[5]);
    ctx.fillStyle = fg;
    ctx.shadowColor = k[6]; ctx.shadowBlur = 8;
    ctx.beginPath();
    if (shape === 'column') {
      ctx.moveTo(x - fw, base);
      ctx.lineTo(x - fw * taper, base + l * 0.72);
      ctx.quadraticCurveTo(x, base + l, x + fw * taper, base + l * 0.72);
      ctx.lineTo(x + fw, base);
    } else {
      ctx.moveTo(x - fw, base);
      ctx.quadraticCurveTo(x - fw * taper, base + l * 0.65, x, base + l);
      ctx.quadraticCurveTo(x + fw * taper, base + l * 0.65, x + fw, base);
    }
    ctx.closePath(); ctx.fill(); ctx.shadowBlur = 0;
    const ig = ctx.createLinearGradient(x, base, x, base + l * 0.5);
    ig.addColorStop(0,    k[7]);
    ig.addColorStop(0.15, k[8]);
    ig.addColorStop(1,    k[9]);
    ctx.fillStyle = ig;
    ctx.beginPath();
    ctx.moveTo(x - fw * 0.3, base);
    ctx.quadraticCurveTo(x, base + l * 0.5, x, base + l * 0.5);
    ctx.quadraticCurveTo(x, base + l * 0.5, x + fw * 0.3, base);
    ctx.closePath(); ctx.fill();
  }

  function createExplosionFromBmp(bmp, x, y, killedBy, color) {
    const ps = [];
    const cols = bmpW(bmp), rows = bmpH(bmp);
    const pxSize = PX;
    const ox = x - (cols * pxSize) / 2;
    const oy = y - (rows * pxSize) / 2;
    const col = color.split('(')[1].split(')')[0].split(',').slice(0, 3).join(',');
    for (let r = 0; r < rows; r++) {
      for (let c = 0; c < cols; c++) {
        if (bmp[r][c]) {
          const px = ox + c * pxSize + (pxSize - 1) / 2;
          const py = oy + r * pxSize + (pxSize - 1) / 2;
          const dx = px - x;
          const dy = py - y;
          const a = Math.atan2(dy, dx) + (Math.random() - 0.5) * 0.5;
          let speed = 0.05 + Math.random() * 0.05;
          if (killedBy === 'drone') speed *= 0.5;
          else if (killedBy === 1) speed *= 0.8;
          else if (killedBy === 2) speed *= 1.2;
          else if (killedBy === 3) speed *= 1.5;
          ps.push({ x: px, y: py, vx: Math.cos(a) * speed, vy: Math.sin(a) * speed, r: Math.random() < 0.5 ? 1.5 : 1.0, col });
        }
      }
    }
    explosions.push({ ps, born: performance.now(), dur: 1200 });
    // Sparse drifting debris - a few slow pixels that linger for several seconds
    const nd = 3 + Math.floor(Math.random() * 3);
    const dnow = performance.now();
    for (let di = 0; di < nd; di++) {
      const da = Math.random() * Math.PI * 2;
      const ds = 0.005 + Math.random() * 0.011;
      debris.push({ x: x + (Math.random()-0.5)*10, y: y + (Math.random()-0.5)*10,
                    vx: Math.cos(da)*ds, vy: Math.sin(da)*ds,
                    sz: Math.random() < 0.5 ? 1 : 2,
                    col, born: dnow, dur: 8000 + Math.random() * 5000 });
    }
    while (debris.length > 70) debris.shift();
  }

  function createDomainFragments(domain, ex, labelY, tier) {
    const dom = domain.length > 32 ? '…' + domain.slice(-30) : domain;
    const col = tier >= 3 ? '200,100,255' : tier === 2 ? '255,160,60' : '255,120,100';
    const charW = 7; // approximate IBM Plex Mono width at 11px
    const ox = ex - (dom.length * charW) / 2;
    const now = performance.now();
    for (let i = 0; i < dom.length; i++) {
      const ang = Math.random() * Math.PI * 2;
      const spd = 0.022 + Math.random() * 0.055;
      domainFragments.push({
        ch: dom[i], x: ox + (i + 0.5) * charW, y: labelY,
        vx: Math.cos(ang) * spd, vy: Math.sin(ang) * spd - 0.018,
        rot: 0, vrot: (Math.random() - 0.5) * 0.007,
        born: now, dur: 750 + Math.random() * 450, col,
      });
    }
  }

  // ── Entity management ─────────────────────────────────────────────
  // Horizontal spawn band and off-screen exit targets for a player, as
  // [start, spread] fractions of W. P2 always owns the right half; P1 owns the
  // left half in 2P mode and the full width in 1P. Kept as one table so the two
  // ships' geometry can be compared at a glance instead of across two functions.
  function spawnGeom(P) {
    if (P === P2) return { blocked: [0.55, 0.40], allowed: [0.55, 0.40], exitR: W + 100, exitL: W / 2 + 50 };
    if (twoPlayerMode !== 'off') return { blocked: [0.05, 0.40], allowed: [0.03, 0.44], exitR: W / 2 - 20, exitL: -100 };
    return { blocked: [0.1, 0.8], allowed: [0.05, 0.9], exitR: W + 100, exitL: -100 };
  }

  function spawnEntity(P, ev) {
    if (ev.status === 'allowed' && !showFriendlies) return;
    const blocked = ev.status === 'blocked';
    const isCache = ev.source === 'cache';
    const existing = P.entities.find(e => e.domain === ev.domain && e.type === ev.status && e.state !== 'shot');
    if (existing) {
      const prevTier = Math.min(existing.count, 3);
      existing.count++;
      const newTier = Math.min(existing.count, 3);
      if (blocked && newTier > prevTier) {
        const tierColor = newTier >= 3 ? '190,60,255' : '255,130,30';
        existing.mutateAt = performance.now();
        existing.mutateColor = tierColor;
        const ps = [];
        for (let i = 0; i < 14; i++) {
          const a = (Math.PI * 2 * i / 14) + (Math.random() - 0.5) * 0.3;
          const s = 0.05 + Math.random() * 0.12;
          ps.push({ x: existing.x, y: existing.y, vx: Math.cos(a)*s, vy: Math.sin(a)*s,
                    r: 1.5 + Math.random() * 2.5, col: tierColor });
        }
        explosions.push({ ps, born: performance.now(), dur: 600 });
      }
      return;
    }
    if (P.entities.length >= 50) return;

    const now = performance.now();
    const g = spawnGeom(P);
    let x, y, vx, vy, headStart = 0;
    if (blocked) {
      const spd = 0.055 + Math.random() * 0.03;
      x = W * (g.blocked[0] + Math.random() * g.blocked[1]);
      if (Math.random() < 0.65) {
        y = -50;
      } else {
        y = H * (0.05 + Math.random() * 0.14);
        headStart = Math.min((y + 50) / spd, 1800);
      }
      vx = (Math.random() - 0.5) * 0.018; vy = spd;
    } else {
      const spd = isCache ? (0.095 + Math.random() * 0.03) : (0.078 + Math.random() * 0.03);
      x = W * (g.allowed[0] + Math.random() * g.allowed[1]);
      y = -50;
      const goRight = Math.random() < 0.5;
      const tx = goRight ? g.exitR : g.exitL;
      const ty = H * (0.35 + Math.random() * 0.5);
      const d = Math.hypot(tx - x, ty - y);
      vx = (tx - x) / d * spd; vy = (ty - y) / d * spd;
    }

    P.entities.push({
      type: ev.status,
      source: ev.source || 'upstream',
      design: blocked ? Math.floor(Math.random() * 2) : Math.floor(Math.random() * 3),
      x, y, vx, vy,
      wobble: Math.random() * Math.PI * 2,
      domain: ev.domain,
      client: ev.client || '',
      spawnTime: now - headStart,
      readK: _readK(P),
      appearAt: now,
      state: 'alive',  // alive | targeted | seeker-incoming | shot
      targetedAt: 0,
      shotAt: 0,
      labelAlpha: 1,
      count: 1,
      mutateAt: 0,
      mutateColor: '',
      warpPushed: false,
    });
  }

  // Fires `P`'s guns at `ent`. Tier picks the weapon: 3 = beam spread or
  // seeker volley (coin flip), 2 = both wing guns, 1 = alternating single.
  // The blocked ship that has waited longest since it was heard (its pop-in sound), so ships are
  // answered in the order they arrived and the call and response never swaps.
  const claimed = e => droneMissiles.some(m => m.target === e) || drone2Missiles.some(m => m.target === e);
  function nextInLine(P) {
    let best = null;
    for (const e of P.entities) {
      if (e.type !== 'blocked' || !e.voiced || (e.state !== 'alive' && e.state !== 'targeted') || claimed(e) || reserved(e)) continue;
      if (!best || e.voicedAt < best.voicedAt) best = e;
    }
    return best;
  }
  const byHeard = (a, b) => (a.voicedAt ?? Infinity) - (b.voicedAt ?? Infinity);
  // Every reply (ship or drone) is due a fixed time after the ship's pop-in sound, so the replies keep
  // the exact rhythm of the arrivals: two pop-ins 200 ms apart are answered 200 ms apart.
  const RESPOND_MS = 2800;
  // Read time stretches the reply. It's fixed per ship when the ship is heard, so the replies still
  // keep the arrivals' rhythm, and never runs past the point where the ship would reach ours.
  function replyDelay(e) {
    const k = e.readK || 1;
    if (k === 1) return RESPOND_MS;
    const ms = RESPOND_MS * k;
    if (!(e.vy > 0)) return ms;
    return Math.max(RESPOND_MS, Math.min(ms, (_shipRestY() - 150 - e.y) / e.vy));
  }
  const reply = e => e.replyMs || RESPOND_MS;
  // How far the engines have died down in a quiet stretch (0 to 1): they sink over about 3.5 s and come back over 1.2.
  const _engineIdle = (now, quiet, dt) => Math.max(0, Math.min(1, now + (quiet ? dt / 3500 : -dt / 1200)));
  const due = e => e.voiced && performance.now() - e.voicedAt >= reply(e);
  // While the player flies the drones hang back: they wait a little longer on each target and fire less often.
  const droneEase = () => (gunner.flying ? 1.6 : 1);
  const droneDue = e => due(e) && (!gunner.flying || performance.now() - e.voicedAt >= reply(e) + 800);
  // A drone reserves its target when it picks it (the ship then leaves it alone) and fires when it's due.
  // A reservation lapses a second after it was due, so the ship still answers if the drone docks first.
  const reserved = e => e.reservedBy && performance.now() - e.voicedAt < reply(e) + 1000;
  const droneTarget = (list, id) => list.find(e => e.reservedBy === id && reserved(e)) || list.filter(e => !reserved(e)).sort(byHeard)[0];

  // Output latency (Bluetooth headphones add 150-250 ms): sounds for moments the game can see coming
  // are started this much early, so they reach the ears with the picture. 0 when sound is off or unknown.
  const soundAhead = () => (window.PhSound.ahead ? window.PhSound.ahead() : 0);
  // A ship's arrival is voiced early by the output latency; voicedAt stays the moment it appears on screen.
  function voiceArrival(e, side, t) {
    if (e.voiced) return;
    const L = soundAhead(), toEdge = e.vy > 0 ? (-10 - e.y) / e.vy : 0;
    if (e.y <= -10 && !(e.vy > 0 && toEdge <= L)) return;
    e.voiced = true; e.voicedAt = t + Math.max(0, Math.min(L, toEdge));
    e.replyMs = replyDelay(e);
    window.PhSound.ship(e.domain, e.type === 'blocked', e.x / W, () => e.x / W, side, e.client);
  }
  // A locked shot's sound goes out early by the output latency (beam and lasers hit at once, so the
  // explosion too). Seeker volleys keep their sound at launch: it follows bolts that don't exist yet.
  function shotStyle(ent, P) {
    if (!ent.style) ent.style = Math.min(ent.count, 3) >= 3
      ? (!shipGuns(P.currentShip).fire.seeker.length ? 'beam' : Math.random() < 0.5 ? 'beam' : 'seeker') : 'laser';
    return ent.style;
  }
  // Shot colors: by threat size, unless the gun was given its own in the hangar.
  const LASER_INK = [null, ['#4fffaa', 'rgba(80,255,160,0.8)'], ['#00ddff', 'rgba(0,200,255,0.8)'], ['#ffdd44', 'rgba(255,200,40,0.8)']];
  const MUZZLE_INK = [null, ['rgba(100,255,175,0.9)', 'rgba(100,255,175,0.7)'], ['rgba(0,220,255,0.9)', 'rgba(0,200,255,0.7)'], ['rgba(255,220,70,0.9)', 'rgba(255,195,30,0.7)']];
  const SEEKER_INK = { trail: 'rgba(255,180,20,0.45)', trailGlow: 'rgba(255,160,0,0.6)', core: '#ffee66', coreGlow: 'rgba(255,220,60,0.9)',
                       head: 'rgba(255,200,60,0.85)', headGlow: 'rgba(255,180,0,0.9)', ring: 'rgba(255,230,100,0.9)', ringGlow: 'rgba(255,200,40,0.8)' };
  const _inkCache = new Map();
  function gunInk(kind, gun, tier) {
    const rgb = gun && gun.color;
    if (!rgb) return kind === 'seeker' ? SEEKER_INK : (kind === 'laser' ? LASER_INK : MUZZLE_INK)[Math.min(tier, 3)];
    const k = kind + rgb;
    if (!_inkCache.has(k)) _inkCache.set(k, kind === 'laser' ? [`rgb(${rgb})`, `rgba(${rgb},0.8)`]
      : kind === 'muzzle' ? [`rgba(${rgb},0.9)`, `rgba(${rgb},0.7)`]
      : { trail: `rgba(${rgb},0.45)`, trailGlow: `rgba(${rgb},0.6)`, core: `rgb(${rgb})`, coreGlow: `rgba(${rgb},0.9)`,
          head: `rgba(${rgb},0.85)`, headGlow: `rgba(${rgb},0.9)`, ring: `rgba(${rgb},0.9)`, ringGlow: `rgba(${rgb},0.8)` });
    return _inkCache.get(k);
  }
  function preSound(P, ent) {
    ent.preTried = true;
    if (shotStyle(ent, P) === 'seeker') return;
    ent.preSounded = true;
    const tier = Math.min(ent.count, 3);
    window.PhSound.boom(ent.domain, ent.x / W, P === P2 ? 2 : 1);
    window.PhSound.shot(ent.domain, ent.x / W, { kind: tier >= 3 ? 'beam' : tier === 2 ? 'double' : 'single', ship: P.currentShip, side: P === P2 ? 2 : 1, W, bolts: null });
  }

  function fireAt(P, ent, mine, also) {   // mine: the gun the player's shot came from, 1 to 4 (gunner mode); also: caught beside the shot's target
    const lasersBefore = P.lasers.length;
    ent.shotAt = performance.now();
    ent.mine = mine ? (also ? 2 : 1) : 0;
    ent.mutateAt = 0;
    const now = performance.now();
    const tier = Math.min(mine || ent.count, 3);
    if (mine >= 3) ent.style = mine === 4 && shipGuns(P.currentShip).fire.seeker.length ? 'seeker' : 'beam';
    let seekerFire = false;
    const ship = shipGuns(P.currentShip), plan = ship.fire;
    if (tier >= 3) {
      if (shotStyle(ent, P) !== 'seeker') {
        // Beam style - a spread from every laser and beam gun, left to right
        ent.state = 'shot';
        const sp = 10;
        plan.beam.forEach((gun, i) => P.lasers.push({ gun, tier, x1: ent.x + plan.beamSpread[i] * sp, y1: ent.y, born: now }));
      } else {
        // Seeker style - 5 rapid bolts from the seeker guns in turn, each arcing a different path to target
        // Delay explosion until the last bolt arrives (born offset 4*30 + dur 210 = 330ms)
        seekerFire = true;
        ent.state = 'seeker-incoming';
        ent.detonateAt = now + 330;
        const shx = Math.round(P.shipX), shy = Math.round(P.shipY);
        const tx = ent.x, ty = ent.y;
        const offsets = [-52, 38, -24, 58, -10];
        for (let bi = 0; bi < offsets.length; bi++) {
          const gun = plan.seeker[bi % plan.seeker.length], g = ship.guns[gun];
          const sx0 = shx + g.x, sy0 = shy + g.y;
          const ddx = tx - sx0, ddy = ty - sy0, ddist = Math.hypot(ddx, ddy) || 1;
          const px = -ddy / ddist, py = ddx / ddist; // unit perpendicular to path
          const midX = (sx0 + tx) / 2, midY = (sy0 + ty) / 2;
          const off = offsets[bi] + (Math.random() - 0.5) * 18;
          P.lasers.push({ style: 'seeker', gun, tier, target: ent,
                        x0: sx0, y0: sy0, x1: tx, y1: ty,
                        cpx: midX + px * off, cpy: midY + py * off,
                        born: now + bi * 30, dur: 210 });
        }
      }
    } else if (tier === 2) {
      // Double: every laser gun converges on target
      ent.state = 'shot';
      for (const gun of plan.laser) P.lasers.push({ gun, tier, x1: ent.x, y1: ent.y, born: now });
    } else {
      // Single: the laser guns take turns
      ent.state = 'shot';
      const k = P.lastGun % plan.laser.length;
      P.lastGun = (k + 1) % plan.laser.length;
      P.lasers.push({ gun: plan.laser[k], tier, x1: ent.x, y1: ent.y, born: now });
    }
    if (!seekerFire) {
      const ps = [];
      const n = 10 + Math.floor(Math.random() * 6);
      for (let i = 0; i < n; i++) {
        const a = (Math.PI * 2 * i / n) + (Math.random() - 0.5) * 0.5;
        const s = 0.06 + Math.random() * 0.14;
        const palettes = ['255,60,30', '255,130,40', '255,200,70', '255,255,180'];
        ps.push({ x: ent.x, y: ent.y, vx: Math.cos(a)*s, vy: Math.sin(a)*s,
                  r: 1.5 + Math.random() * 2.5, col: palettes[Math.floor(Math.random() * 4)] });
      }
      if (!ent.preSounded) window.PhSound.boom(ent.domain, ent.x / W, P === P2 ? 2 : 1, ent.mine);
      explosions.push({ ps, born: performance.now(), dur: 680 });
    }
    if (!ent.preSounded) window.PhSound.shot(ent.domain, ent.x / W, {
      kind: tier >= 3 ? (seekerFire ? 'seeker' : 'beam') : tier === 2 ? 'double' : 'single',
      ship: P.currentShip, side: P === P2 ? 2 : 1, W, bolts: seekerFire ? P.lasers.filter(l => l.style === 'seeker' && l.target === ent) : null, ...(mine ? (also ? { beside: true } : _gunnerShot()) : null),
    });
    else if (mine && !also) window.PhSound.shot('', ent.x / W, { ship: P.currentShip, ..._gunnerShot(), body: true });   // its ping already went out
    if (mine) for (let i = lasersBefore; i < P.lasers.length; i++) P.lasers[i].mine = true;
  }

  // Starts `P`'s warp-out. The P1 path additionally tears down shared chrome
  // (settings menu, the triple-click size egg) and the entity warp flags; the P2
  // ship has no equivalent of those, so that work is genuinely one-sided rather
  // than a mirror waiting to be filled in.
  // The hangar opens over the game for the player whose picker asked; FLY IT warps that player to the ship.
  function _openHangar(P, other) {
    Ships.openEditor({
      current: P.currentShip,
      taken: key => twoPlayerMode !== 'off' && other.currentShip === key,
      flying: key => (P.warpState === 'out' ? P.warpNextShip : P.currentShip) === key,
      fly: key => { if (_SHIP_CONFIGS[key] && key !== P.currentShip) _flyOrSwitch(P, key); },
    });
  }
  // Sound for the ship's own moments (warps, power down and start-up, the carrier, the gun check, comms, the menus):
  // each frame compares the state with the last and tells the sound engine what changed. It changes nothing in the
  // game, and with sound off the calls are no-ops.
  let _sfx = null;
  function _sfxWatch(t) {
    const S = window.PhSound;
    const now = {
      w1: P1.warpState, w2: P2.warpState, pw: shipPowerState, c1: P1.carrierState, c2: P2.carrierState,
      g10: P1.gunCheckFiredAt[0], g11: P1.gunCheckFiredAt[1], g20: P2.gunCheckFiredAt[0], g21: P2.gunCheckFiredAt[1],
      s2: P2.startupAt, l2: P2.launchAt, d2: P2.powerdownAt, q1: P1.shipQuote, q2: P2.shipQuote, gv1: P1.gravityState, gv2: P2.gravityState,
      // Docked: the carrier has settled and the ship has reached its bay (it glides in after the carrier stops).
      dk1: P1.carrierState === 'present' && (shipPowerState === 'down' || shipPowerState === 'startup')
        && Math.abs(P1.shipY - (P1.carrierRestY + (CARRIER_SHIP_ORDER.indexOf(P1.currentShip) >= 0 ? CARRIER_BAY_DY[CARRIER_SHIP_ORDER.indexOf(P1.currentShip)] : 0))) < 3,
      gvBeat: 0,
      menu: !!(settingsMenuOpen || bgMenuOpen || P1.shieldMenuOpen || P1.shipMenuOpen || P2.shieldMenuOpen || P2.shipMenuOpen),
    };
    const was = _sfx; _sfx = now;
    if (!was || !S.fx || !W) return;
    now.gvBeat = was.gvBeat;
    now.dkOnce = now.c1 === 'present' && (was.dkOnce || now.dk1);
    const fx = (k, o) => S.fx(k, o), p1 = { x: P1.shipX / W }, p2 = { x: P2.shipX / W }, two = _p2ShipVisible;
    if (now.w1 !== was.w1 && now.w1 !== 'none') fx(now.w1 === 'out' ? 'warpOut' : 'warpIn', p1);
    if (two && now.w2 !== was.w2 && now.w2 !== 'none') fx(now.w2 === 'out' ? 'warpOut' : 'warpIn', p2);
    if (now.pw !== was.pw) {
      if (was.pw === 'up' && (now.pw === 'powerdown' || now.pw === 'down')) fx('powerDown', p1);
      else if (now.pw === 'startup') fx('startup', p1);
      else if (was.pw === 'startup' && now.pw === 'up') fx('launch', p1);
    }
    if (two && now.d2 && now.d2 !== was.d2) fx('powerDown', p2);
    if (two && now.s2 && now.s2 !== was.s2) fx('startup', p2);
    if (two && now.l2 && now.l2 !== was.l2) fx('launch', p2);
    for (const [c, w, p] of [[now.c1, was.c1, p1], [two ? now.c2 : was.c2, was.c2, p2]]) {
      if (c === w) continue;
      if (c === 'arriving') fx('carrierIn');
      else if (c === 'present' && w === 'arriving' && p === p2) fx('dock', p);
      else if (c === 'leaving') fx('carrierOut');
    }
    if (now.g10 && now.g10 !== was.g10) fx('gunCheck', { ...p1, n: 0, ship: P1.currentShip });
    if (now.g11 && now.g11 !== was.g11) fx('gunCheck', { ...p1, n: 1, ship: P1.currentShip });
    if (two && now.g20 && now.g20 !== was.g20) fx('gunCheck', { ...p2, n: 0, ship: P2.currentShip });
    if (two && now.g21 && now.g21 !== was.g21) fx('gunCheck', { ...p2, n: 1, ship: P2.currentShip });
    if (now.q1 && now.q1 !== was.q1) fx('quote', p1);
    if (now.q2 && now.q2 !== was.q2) fx('quote', p2);
    if (now.dk1 && !was.dkOnce) fx('dock', p1);
    if (now.menu !== was.menu && S.ui) S.ui(now.menu ? 'open' : 'close');
    // A list update: started, ticking over every 1.5 s while it works, then done (or given up).
    for (const [g, w] of [[now.gv1, was.gv1], [two ? now.gv2 : was.gv2, was.gv2]]) {
      if (g === w) continue;
      if (g === 'updating') S.ui('listStart');
      else if (g === 'done') S.ui('listDone');
      else if (w === 'updating') S.ui('listFail');
    }
    // While it works, the HUD's arrow bobs down and back (hud.js: max(0, sin(t * 0.005)) * 3 px, on the frame clock).
    // Each dip's lowest point gets a tick, scheduled ahead by the output latency so it lands with the picture.
    if (now.gv1 === 'updating' || (two && now.gv2 === 'updating')) {
      const L = soundAhead(), k = Math.ceil((t * 0.005 - Math.PI / 2) / (2 * Math.PI)), low = (Math.PI / 2 + 2 * Math.PI * k) / 0.005;
      if (low !== now.gvBeat && low - t - L < 60) { now.gvBeat = low; S.ui('listWork', { delayMs: Math.max(0, low - t - L) }); }
    }
  }

  function initWarpOut(P, nextShip) {
    P.warpPrevShip = null;
    P.warpNextShip = nextShip;
    P.warpState = 'out';
    P.warpAt = performance.now();
    P.shipMenuOpen = false;
    P.shipQuote = null; P.shipQuoteCooldown = 0; P.shipQuoteDeck = []; P.shipQuoteDeckFor = null; P.shipQuoteLastShown = null;
    P.lasers.length = 0;
    shakeAt = P.warpAt; shakeDur = 500; shakeAmp = 16;
    if (P === P1) {
      settingsMenuOpen = false;
      if (settingsBtnEl) settingsBtnEl.classList.remove('menu-open');
      // Snap the triple-click size egg back so a giant ship doesn't warp out huge.
      shipEggBig = false; shipEggFrom = 1; shipEggTo = 1; shipEggAnimAt = -1; shipEggScale = 1; shipClickTimes = [];
      // P1's warp clears P2's quote state too: they share the carrier chrome.
      P2.shipQuote = null; P2.shipQuoteCooldown = 0; P2.shipQuoteDeck = []; P2.shipQuoteDeckFor = null; P2.shipQuoteLastShown = null;
      for (const e of P1.entities) e.warpPushed = false;
    }
  }

  // ── Dev traffic layers (the sound Mix panel's Traffic switch) ─────
  // Adds copies of this network's own recent events on top of the real ones, so the domains, devices,
  // and allowed/blocked mix stay true to the network: level 1 ("busier") adds the real rate again (at
  // least one a second), level 2 ("way busier") adds four times it (at least four a second). Nothing
  // is sent anywhere; the copies only enter this page's spawn queue. Off unless the panel sets it.
  const spoof = { pool: [], acc: 0 };
  window.PhTraffic = { level: 0, realPerMin: () => spoof.pool.filter(x => performance.now() - x.t < 60000).length };
  function spoofSeen(evts) {
    const now = performance.now();
    for (const e of evts) spoof.pool.push({ e, t: now });
    while (spoof.pool.length > 600 || (spoof.pool.length && now - spoof.pool[0].t > 180000)) spoof.pool.shift();
  }
  setInterval(() => {
    const level = window.PhTraffic.level;
    if (!level || !active || !spoof.pool.length) { spoof.acc = 0; return; }
    const real = window.PhTraffic.realPerMin() / 60;
    spoof.acc += (level === 1 ? Math.max(1, real) : Math.max(4, 4 * real)) * 0.25;
    while (spoof.acc >= 1) {
      spoof.acc -= 1;
      P1.queue.push({ ...spoof.pool[Math.floor(Math.random() * spoof.pool.length)].e });
    }
    if (P1.queue.length > 200) P1.queue.splice(0, P1.queue.length - 200);
  }, 250);

  // ── Gunner mode ───────────────────────────────────────────────────
  // The player flies P1's ship. With enemies on screen and no input for GUNNER_IDLE_MS the autopilot takes over,
  // so a screen left alone goes back to defending itself. Quiet spells don't count, and the gun keeps its power.
  // No score: the gun's power is what a run earns. The player's own hits charge it a level at a time, and each level
  // adds a bigger gun to the mix (single, double, beam, seekers). An enemy that gets past, or that the ship flies into,
  // costs GUNNER_LEAK hits of that charge. Drones help hold the line but charge nothing. How busy the network is changes the pace, not what a level takes.
  const GUNNER_IDLE_MS = 10000, GUNNER_COOLDOWN = [230, 222, 214, 206], GUNNER_DRAG_PX = 10, GUNNER_HOLD_MS = 220;   // ms between shots at each level: only a little quicker, since the held melody plays at this pace
  const GUNNER_CHARGE = [6, 10, 14];   // hits to earn each level after the first
  const GUNNER_MIX = [[1], [0.6, 0.4], [0.32, 0.33, 0.35], [0.18, 0.24, 0.28, 0.3]];   // each level's chance of each gun, single first
  const GUNNER_SAT_INK = '#d7e4ff';
  const GUNNER_INK = ['#4fffaa', '#00ddff', '#ffdd44', '#ff5fc8'];   // each level's color
  const GUNNER_LEAK = 5, GUNNER_SPARE = 10;   // what one getting past costs, in hits; and how many the top level can bank against it
  const GUNNER_HIT_MS = 1500;          // a swarm slipping by together costs once, not once each
  const GUNNER_SPEED_MIN = 0.5, GUNNER_SPEED = 1.3, GUNNER_RAMP_MS = 500;   // px per ms: a tap nudges, a held key builds up to full speed
  const GUNNER_RISE = 0.8, GUNNER_TOP = 0.2;   // up and down is a little slower, and the ship stays below the top fifth, where enemies come in
  // Hits in a row without a miss. The computer calls each of these once per streak, then every 50 more.
  const GUNNER_STREAKS = [[10, 'TARGET LOCK'], [25, 'DEADEYE'], [50, 'ACE']];
  const GUNNER_THRUST_MS = 55, GUNNER_COAST_MS = 85, GUNNER_CHASE_MS = 110;   // how fast it gets going, drifts to rest, and follows a drag
  const GUNNER_GRACE_MS = 700, GUNNER_SPIN = 0.0016;   // after a save; and how fast the satellites circle
  const GUNNER_LOW_POWER = 0.67;   // how much of its speed the ship gives up in a quiet stretch
  const GUNNER_EDGE_MS = 65;   // how gently it meets the edges of its space
  const GUNNER_KEYS = { ArrowLeft: 'left', KeyA: 'left', ArrowRight: 'right', KeyD: 'right', ArrowUp: 'up', KeyW: 'up', ArrowDown: 'down', KeyS: 'down', Space: 'fire' };
  const GUNNER_FLAME_UP_MS = 130, GUNNER_FLAME_DOWN_MS = 320, GUNNER_FLAME_GROW = 1.1;   // the engine flames grow faster than they settle
  const GUNNER_SHOW_MS = 5000, GUNNER_EVENT_MS = 3000, GUNNER_SWITCH_MS = 2000;   // how long the key hint, a level or a hit, and an autopilot switch stay up
  const gunner = {
    spin: 0, lostAt: -Infinity, lost: null,   // the beam breaking up when a streak ends
    sats: [], flew: [], savedAt: -Infinity, lights: 0,   // the satellites, each one a save; the ones on their way out
    beamOn: 0, satsAt: 0, beamRank: 0, beamLean: 0, beamLock: 0, beamLen: 0, beamTip: 0, beamAt: null, beamGone: null, enemyAt: -Infinity, drawnAt: 0,
    flown: false, firstAt: -Infinity, hintEnd: -Infinity, title: 0, bars: 0, note: 0, noteText: '', noteInk: '',   // the top of the screen: what's faded in, and how far
    flying: false, parked: false, flyAt: -Infinity,   // parked: a window is open, and the autopilot covers from where the player left the ship
    boost: 0, inputAt: -Infinity, x: 0, vx: 0, dir: 0, heldMs: 0, y: 0, vy: 0, dirY: 0, heldMsY: 0, firedAt: -Infinity, power: 1, gun: 1, charge: 0, streak: 0, streakAt: -Infinity, streakText: '', holdAt: 0, hurtAt: -Infinity, hurtText: '', upAt: -Infinity, hintAt: -Infinity, endedAt: -Infinity,
    keys: new Set(), tapped: false,   // tapped: a fire key went down since the last frame
    drag: null, steering: false, goalX: 0, goalY: 0, swallowClick: false,
  };
  const _gunnerHeld = action => [...gunner.keys].some(code => GUNNER_KEYS[code] === action);
  const _gunnerWindowOpen = () => [window.Scan, window.PhSettings, window.PhHangar].some(w => w && w.isOpen());
  // Which gun the next shot comes from.
  function _gunnerPick() {
    const mix = GUNNER_MIX[gunner.power - 1]; let r = Math.random(), i = 0;
    while (i < mix.length - 1 && (r -= mix[i]) >= 0) i++;
    return i + 1;
  }
  // What the sound needs to know about a shot: the gun it came from, how long the trigger has been held, and the time to the next one.
  const _gunnerShot = () => ({ gunner: gunner.gun, held: gunner.holdAt ? performance.now() - gunner.holdAt : 0, gap: GUNNER_COOLDOWN[gunner.power - 1] });
  const _gunnerW = () => twoPlayerMode !== 'off' ? W / 2 : W;
  // How far right the ship may go. With two players its wing stops at the line: the other half is the other ad-blocker's.
  const _gunnerMaxX = () => twoPlayerMode !== 'off' ? W / 2 - Math.max(40, bmpW(_SHIP_CONFIGS[P1.currentShip].bmp) * PX / 2 * shipEggScale + 6) : W - 40;

  function _gunnerInput() {
    gunner.inputAt = performance.now();
  }
  function _gunnerRelease() {
    gunner.keys.clear(); gunner.tapped = false;
    gunner.drag = null; gunner.steering = false;
  }
  function _setGunnerMode(on) {
    gunnerMode = on;
    _gunnerRelease();
    gunner.power = 1; gunner.charge = gunner.streak = 0; gunner.sats.length = 0; gunner.lost = null; gunner.lostAt = -Infinity;
    for (const e of P1.entities) e.aim = 0;
    gunner.inputAt = gunner.hintAt = gunner.endedAt = gunner.hurtAt = gunner.upAt = gunner.streakAt = gunner.flyAt = gunner.firstAt = -Infinity;
    gunner.flown = false; gunner.title = gunner.bars = gunner.note = 0; gunner.noteText = '';
    if (on) _gunnerInput();
    _applyGunnerTouch();
  }
  // The player takes the ship. The first time brings up the power bars, and keeps the key hint a little longer if it's
  // still there. After that it's only the autopilot switching off.
  function _gunnerTook(t) {
    if (gunner.flown) { gunner.flyAt = t; return; }
    gunner.flown = true; gunner.firstAt = t;
    if (t < gunner.hintEnd) gunner.hintEnd = t + GUNNER_SHOW_MS;
  }
  // A drag steers, so the browser mustn't take it as a pan.
  function _applyGunnerTouch() { canvas.style.touchAction = gunnerMode ? 'none' : ''; }
  _applyGunnerTouch();

  const _gunnerTopY = () => Math.min(_shipRestY() - 60, H * GUNNER_TOP + safeTop);
  // How far the ship reaches below its middle, with its flames at their longest.
  function _gunnerReach() {
    const cfg = _SHIP_CONFIGS[P1.currentShip], half = bmpH(cfg.bmp) * PX / 2;
    return shipEggScale * Math.max(half, ...cfg.flares.map(f => half - 5 + f.yOff + 25 * (f.len ?? f.size) * (1 + GUNNER_FLAME_GROW)));
  }
  // The ship never touches the HUD, flames included. The 20 is for its bob and the gun's recoil.
  const _gunnerBottomY = () => Math.max(_gunnerTopY(), H - hudSH - safeBottom - 20 - _gunnerReach());
  // A finger moves the ship by a little more than it moves, wherever it is on the
  // screen, so a thumb never has to sit on the ship. At the edges the grip slides, so turning back is instant.
  function _gunnerSteer(clientX, clientY) {
    const d = gunner.drag, lo = 40, hi = _gunnerMaxX();
    gunner.goalX += (clientX - d.lastX) * 1.3;
    gunner.goalX = Math.max(lo, Math.min(hi, gunner.goalX));
    gunner.goalY = Math.max(_gunnerTopY(), Math.min(_gunnerBottomY(), gunner.goalY + (clientY - d.lastY) * 1.3));
    d.lastX = clientX; d.lastY = clientY;
  }
  function _gunnerGrab() {
    gunner.steering = true;
    gunner.goalX = gunner.flying ? gunner.x : P1.shipX;
    gunner.goalY = gunner.flying ? gunner.y : P1.shipY;
    _gunnerInput();
  }

  // One axis of flight for one frame: the new position and speed. `scale` slows the axis down.
  function _gunnerThrust(pos, v, dir, heldMs, goal, scale, dt, drive = 1) {
    const top = GUNNER_SPEED * scale, min = GUNNER_SPEED_MIN * scale;
    const want = gunner.steering
      ? Math.max(-top, Math.min(top, (goal - pos) / GUNNER_CHASE_MS))
      : dir * (min + (top - min) * Math.min(1, heldMs / GUNNER_RAMP_MS));
    const tau = gunner.steering || dir ? GUNNER_THRUST_MS / drive : GUNNER_COAST_MS, k = Math.exp(-dt / tau);
    return [pos + want * dt + (v - want) * tau * (1 - k), want + (v - want) * k];
  }

  // The edges of its space are soft: the closer the ship gets to one, the slower it may close in, so it settles there
  // instead of stopping dead. Turning away is never held back.
  // Gives back the place and the speed; an edge that moved in past the ship (a smaller window) sets it down there, still.
  function _gunnerEdge(from, to, v, lo, hi, dt) {
    const k = Math.exp(-dt / GUNNER_EDGE_MS), at = Math.max(lo, Math.min(hi, from));
    const pos = Math.max(lo + (at - lo) * k, Math.min(hi - (hi - at) * k, to));
    return [pos, pos === to ? v : dt > 0 ? (pos - at) / dt : 0];
  }

  function _tickGunner(t, dt) {
    const windowOpen = _gunnerWindowOpen();
    if (windowOpen) {
      // The autopilot covers while a scan or a window is open, and the run waits.
      if (gunner.keys.size || gunner.drag) _gunnerRelease();
      if (t - gunner.inputAt < GUNNER_IDLE_MS) gunner.inputAt = t;
    }
    if (gunner.drag && !gunner.steering && t - gunner.drag.at > GUNNER_HOLD_MS) _gunnerGrab();
    if (gunner.keys.size || gunner.steering) gunner.inputAt = t;
    else if (gunner.flying && !P1.entities.some(e => e.type === 'blocked' && e.y >= 0)) gunner.inputAt += dt;   // nothing to shoot: the clock waits
    const wasFlying = gunner.flying, wasParked = gunner.parked;
    gunner.parked = gunnerMode && windowOpen && (wasFlying || wasParked) && shipPowerState === 'up' && P1.warpState === 'none';
    gunner.flying = gunnerMode && !windowOpen && shipPowerState === 'up' && P1.warpState === 'none' && t - gunner.inputAt < GUNNER_IDLE_MS
      && !(P1.launchAt > 0 && t - P1.launchAt < LAUNCH_BOOST_DUR);   // the launch flies itself
    const tapped = gunner.tapped;
    gunner.tapped = false;
    if (!gunner.flying) { gunner.holdAt = 0; if (wasFlying && !windowOpen) gunner.endedAt = t; return; }
    if (!wasFlying) { if (!wasParked) _gunnerTook(t); gunner.x = P1.shipX; gunner.vx = 0; gunner.dir = 0; gunner.y = P1.shipY; gunner.vy = 0; gunner.dirY = 0; }
    // The longer a key is held the faster the ship goes; turning starts over, and letting go lets it drift to rest.
    // A drag flies the same way: the ship heads for the pointer with its own weight and top speed.
    const dir = gunner.steering ? 0 : _gunnerHeld('right') - _gunnerHeld('left');
    const dirY = gunner.steering ? 0 : _gunnerHeld('down') - _gunnerHeld('up');
    gunner.heldMs = dir === gunner.dir ? gunner.heldMs + dt : 0;
    gunner.heldMsY = dirY === gunner.dirY ? gunner.heldMsY + dt : 0;
    gunner.dir = dir; gunner.dirY = dirY;
    const fromX = gunner.x, fromY = gunner.y;
    const drive = _gunnerDrive();   // low power while the engines are down to a glow in a quiet stretch: a third of the speed, and slower to get going
    [gunner.x, gunner.vx] = _gunnerThrust(gunner.x, gunner.vx, dir, gunner.heldMs, gunner.goalX, drive, dt, drive);
    [gunner.y, gunner.vy] = _gunnerThrust(gunner.y, gunner.vy, dirY, gunner.heldMsY, gunner.goalY, GUNNER_RISE * drive, dt, drive);
    // Taking over below the limit (a tall ship on a short screen) eases up to it instead of jumping.
    const [edgeY, edgeVy] = _gunnerEdge(fromY, gunner.y, gunner.vy, _gunnerTopY(), _gunnerBottomY(), dt), easeY = Math.min(gunner.y, P1.shipY - 0.4 * dt);
    [gunner.y, gunner.vy] = easeY > edgeY ? [easeY, 0] : [edgeY, edgeVy];
    [gunner.x, gunner.vx] = _gunnerEdge(fromX, gunner.x, gunner.vx, 40, _gunnerMaxX(), dt);
    const holding = gunner.steering || _gunnerHeld('fire');
    gunner.holdAt = holding ? gunner.holdAt || t : 0;
    if ((tapped || holding) && t - gunner.firedAt >= GUNNER_COOLDOWN[gunner.power - 1]) _gunnerFire(t);
  }

  // Aims from the middle of the ship, wherever its guns are, so every ship lines up the same way. An enemy straight
  // ahead is hit first; otherwise the shot bends to the best one a little to either side (aim assist: about 5% of the
  // field, more for a thumb).
  function _gunnerAim() {
    const aimX = P1.shipX, aimY = P1.shipY;
    const assist = Math.max(26, Math.min(48, _gunnerW() * 0.05)) * (gunner.steering ? 1.3 : 1);
    const open = P1.entities.filter(e => e.type === 'blocked' && e.state !== 'shot' && e.state !== 'seeker-incoming' && e.y >= 0 && e.y <= aimY);
    let hit = null, best = Infinity;
    for (const e of open) {
      const bmp = e.count >= 3 ? E3 : e.count === 2 ? E2 : (e.design === 0 ? E0 : E1);
      const off = Math.max(0, Math.abs(e.x - aimX) - bmpW(bmp) * PX / 2 - 8);
      const cost = off * 12 + (aimY - e.y);
      if (off <= assist && cost < best) { best = cost; hit = e; }
    }
    return { hit, open };
  }
  // At the top streak level every shot also takes the target's nearest neighbors, the ones the reticles mark: two, or one
  // on a weak gun. Below that a shot takes one enemy.
  const _gunnerNear = (hit, open) => _gunnerRank() < 3 || !hit ? [] : open.filter(e => e !== hit && Math.hypot(e.x - hit.x, e.y - hit.y) < 130)
    .sort((p, q) => Math.hypot(p.x - hit.x, p.y - hit.y) - Math.hypot(q.x - hit.x, q.y - hit.y)).slice(0, gunner.power > 2 ? 2 : 1);
  function _gunnerFire(t) {
    gunner.firedAt = t;
    const gun = gunner.gun = _gunnerPick(), aimX = P1.shipX, { hit, open } = _gunnerAim();
    if (!hit) {
      // A miss heads for the aim line and ends well above the screen, clear of ships still on their way in. Small
      // shots take turns between the guns, in the same order hits do (fireAt).
      const f = shipGuns(P1.currentShip).fire, k = P1.lastGun % f.laser.length;
      if (gun === 1) P1.lastGun = (k + 1) % f.laser.length;
      const guns = gun === 1 ? [f.laser[k]] : gun === 2 ? f.laser : f.beam;
      for (const g of guns) P1.lasers.push({ gun: g, tier: Math.min(gun, 3), mine: true, x1: aimX, y1: -200, born: t });
      window.PhSound.shot('', aimX / W, { ship: P1.currentShip, ..._gunnerShot(), miss: true });
      _gunnerSlip(t);
      return;
    }
    const near = _gunnerNear(hit, open);
    fireAt(P1, hit, gun);
    for (const e of near) fireAt(P1, e, gun, true);
    if (gunner.power > GUNNER_CHARGE.length) gunner.charge = Math.min(GUNNER_SPARE, gunner.charge + 1);
    else if (++gunner.charge >= GUNNER_CHARGE[gunner.power - 1]) {
      gunner.power++; gunner.charge = 0; gunner.upAt = t;
      window.PhSound.fx('gunUp', { x: P1.shipX / W, n: gunner.power });
    }
    const n = ++gunner.streak, tier = n >= 50 && n % 50 === 0 ? 3 : GUNNER_STREAKS.findIndex(s => s[0] === n) + 1;
    if (tier) {
      const ink = GUNNER_INK[tier];
      while (gunner.sats.length < tier) gunner.sats.push({ off: gunner.sats.length ? gunner.sats[gunner.sats.length - 1].off : 0 });
      gunner.streakAt = t; gunner.streakText = `${GUNNER_STREAKS[tier - 1][1]}  ${n} STRAIGHT`; gunner.streakInk = ink;
      for (let i = 0; i < tier; i++) chainRings.push({ x: P1.shipX, y: P1.shipY, born: t, dur: 520 + 160 * i, maxR: 70 + 45 * i, col1: ink, colS: ink });
      window.PhSound.fx('gunStreak', { x: P1.shipX / W, n: tier, delayMs: gunner.upAt === t ? 320 : 0 });
    }
  }

  // A missed shot or a crash. A satellite takes it and is gone; with none left the streak ends. One mistake is never
  // charged twice: what follows right behind it (a held trigger, a cluster) is free.
  function _gunnerSlip(t) {
    if (t - gunner.savedAt < GUNNER_GRACE_MS) return;
    const sat = gunner.sats.pop();
    if (sat) { gunner.savedAt = t; gunner.flew.push({ a: gunner.spin + sat.off, born: t }); window.PhSound.fx('gunSave', { x: P1.shipX / W, n: gunner.sats.length }); }
    else {
      if (_gunnerRank()) {
        gunner.lost = { at: t, ink: GUNNER_INK[_gunnerRank()], lean: gunner.beamLean, len: P1.shipY * GUNNER_BEAM[_gunnerRank()] };
        gunner.beamOn = 0;
        if (gunner.hurtAt === t) gunner.hurtText += '  STREAK LOST'; else gunner.lostAt = t;   // a crash says both on its one line
        window.PhSound.fx('gunLost', { x: P1.shipX / W });
      }
      gunner.streak = 0;
    }
  }

  // An enemy reaching the bottom while the player flies. It only counts if they had a fair shot at it.
  function _gunnerLeak(e, t) {
    if (!gunner.flying || e.leaked || e.state === 'shot' || e.state === 'seeker-incoming') return;
    if (e.y > 0 && e.y < P1.shipY - 120) e.fairShot = true;
    if (!e.fairShot || e.y < H - hudSH - safeBottom - 10) return;
    e.leaked = true;
    if (_gunnerHurt(t, 'ONE GOT PAST YOU')) window.PhSound.fx('gunHurt', { x: P1.shipX / W });
  }

  // Flying into an enemy blows it up on the hull: it costs as much as letting one past, and knocks the ship away.
  function _gunnerBump(e, t) {
    if (!gunner.flying || e.state === 'shot' || e.state === 'seeker-incoming') return;
    const b = P1.shipBodyHitbox, bmp = e.count >= 3 ? E3 : e.count === 2 ? E2 : (e.design === 0 ? E0 : E1);
    const dx = e.x - P1.shipX, dy = e.y - P1.shipY;
    // A little inside both outlines, so a near miss stays a near miss.
    if (!b || Math.abs(dx) > (b.w + bmpW(bmp) * PX) * 0.4 || Math.abs(dy) > (b.h + bmpH(bmp) * PX) * 0.4) return;
    e.state = 'shot'; e.shotAt = t; e.killedBy = 3;
    const d = Math.hypot(dx, dy) || 1;
    gunner.vx = -dx / d * 1.1; gunner.vy = -dy / d * 0.9;
    gunner.heldMs = gunner.heldMsY = 0;
    chainRings.push({ x: (e.x + P1.shipX) / 2, y: (e.y + P1.shipY) / 2, born: t, dur: 420, maxR: 80, col1: 'rgba(255,120,80,0.95)', colS: 'rgba(255,80,40,0.8)' });
    _gunnerHurt(t, 'HULL HIT');
    _gunnerSlip(t);
    shakeAt = t; shakeDur = 420; shakeAmp = 12;
    window.PhSound.fx('gunBump', { x: P1.shipX / W });
  }

  // What a leak or a collision costs. True when it counted: a cluster costs once.
  function _gunnerHurt(t, text) {
    if (t - gunner.hurtAt < GUNNER_HIT_MS) return false;
    gunner.hurtAt = t; gunner.hurtText = text; gunner.upAt = -Infinity;
    gunner.charge -= GUNNER_LEAK;
    if (gunner.charge < 0) {
      if (gunner.power > 1) { gunner.power--; gunner.charge += GUNNER_CHARGE[gunner.power - 1]; }
      else gunner.charge = 0;
    }
    shakeAt = t; shakeDur = 380; shakeAmp = 9;
    return true;
  }

  function _fitLabelFont(text, maxW, baseSize) {
    ctx.font = `${baseSize}px "Press Start 2P", monospace`;
    const w = ctx.measureText(text).width;
    if (w > maxW) ctx.font = `${Math.max(6, Math.floor(baseSize * maxW / w))}px "Press Start 2P", monospace`;
  }
  const _coarsePointer = window.matchMedia ? window.matchMedia('(pointer: coarse)') : { matches: false };
  // A streak earns two things. Each level fills up its satellites (one, two, then three, whatever was lost on
  // the way), and each one saves the streak once (_gunnerSlip). And it brings an aim beam, for as long as the streak lasts.
  const _gunnerRank = () => gunner.streak >= 50 ? 3 : GUNNER_STREAKS.filter(s => gunner.streak >= s[0]).length;
  // The beam: a faint line from the nose, reaching further with each level. It leans to the enemy the next shot would
  // hit, and fades out when there's nothing to shoot. The second level also hints at that enemy with a faint reticle, and
  // the third locks on in full, with the neighbors the shot will take marked too.
  const GUNNER_BEAM = [0, 0.5, 0.75, 1], GUNNER_QUIET_MS = 1200;
  // How far above its middle a ship's nose is: the first filled square down its centre line. A ship open there starts at its top.
  const _noses = new WeakMap();
  function _shipNose(bmp) {
    if (!_noses.has(bmp)) {
      const mid = bmpW(bmp) / 2, cols = [Math.floor(mid - 0.5), Math.ceil(mid - 0.5)], row = bmp.findIndex(r => cols.some(c => r[c]));
      _noses.set(bmp, (bmpH(bmp) / 2 - Math.max(0, row)) * PX);
    }
    return _noses.get(bmp) * shipEggScale;
  }
  // A streak ending: the beam flickers and comes apart, its pieces drifting off, while a thin ring closes on the ship.
  function _drawGunnerLost(t) {
    const u = (t - gunner.lost.at) / 750, { ink, lean, len } = gunner.lost;
    if (u >= 1) { gunner.lost = null; return; }
    if (u < 0) return;
    const x = P1.shipX, y = P1.shipY - _shipNose(_SHIP_CONFIGS[P1.currentShip].bmp), n = 9, piece = len / n;
    ctx.save();
    if (twoPlayerMode !== 'off') { ctx.beginPath(); ctx.rect(0, 0, W / 2, H); ctx.clip(); }
    ctx.strokeStyle = ink; ctx.lineWidth = 1.5;
    const flicker = u < 0.25 && Math.floor(u * 24) % 2 ? 0.35 : 1;
    for (let i = 0; i < n; i++) {
      const at = i * piece, away = (i % 2 ? 1 : -1) * (6 + i * 2) * u * u, drop = 26 * u * u, tilt = (i % 2 ? 1 : -1) * 5 * u;
      ctx.globalAlpha = 0.5 * (1 - u) * (1 - u) * flicker * (1 - i / n * 0.6);
      ctx.beginPath(); ctx.moveTo(x + lean * at + away - tilt, y - at + drop); ctx.lineTo(x + lean * (at + piece * 0.7) + away + tilt, y - at - piece * 0.7 + drop); ctx.stroke();
    }
    ctx.globalAlpha = 0.45 * Math.sin(Math.PI * u); ctx.lineWidth = 1;
    ctx.beginPath(); ctx.arc(x, P1.shipY, 78 - 50 * u, 0, Math.PI * 2); ctx.stroke();
    ctx.restore();
  }
  function _drawGunnerBeam(t) {
    if (gunner.lost) _drawGunnerLost(t);
    const dt = Math.min(100, t - gunner.drawnAt); gunner.drawnAt = t;
    const rank = gunner.flying ? _gunnerRank() : 0;
    if (rank) gunner.beamRank = rank;
    const { hit, open } = rank ? _gunnerAim() : { hit: null, open: [] };
    if (open.length) gunner.enemyAt = t;
    const want = rank && t - gunner.enemyAt < GUNNER_QUIET_MS ? 1 : 0;
    gunner.beamOn += (want - gunner.beamOn) * (1 - Math.exp(-dt / (want ? 200 : 450)));
    const near = rank ? _gunnerNear(hit, open) : [];
    for (const e of P1.entities) {
      const mark = rank < 2 ? 0 : e === hit ? (rank === 3 ? 0.95 : 0.2) : near.includes(e) ? 0.35 : 0;
      if (!mark && !e.aim) continue;
      if (mark && !e.aim) e.aimAt = t;
      e.aim = (e.aim || 0) + (mark - (e.aim || 0)) * (1 - Math.exp(-dt / 90));
      if (!mark && e.aim < 0.02) e.aim = 0;
    }
    if (gunner.beamOn < 0.02) { gunner.beamLock = gunner.beamLean = gunner.beamLen = gunner.beamTip = 0; gunner.beamAt = gunner.beamGone = null; return; }
    const x = P1.shipX, y = P1.shipY - _shipNose(_SHIP_CONFIGS[P1.currentShip].bmp), reach = y * GUNNER_BEAM[gunner.beamRank];
    // Its target gone, the old line fades where it is, ending at the enemy and never past it, then a new one grows
    // straight up from the nose.
    if (!hit && gunner.beamAt) {
      const { e, x: ex, y: ey } = gunner.beamAt;
      gunner.beamGone = { at: t, dx: ex - x, dy: ey - y, x: ex, y: ey, pin: e.state === 'shot' || !P1.entities.includes(e), ink: GUNNER_INK[gunner.beamRank], tip: gunner.beamTip, a: gunner.beamOn };
      gunner.beamAt = null; gunner.beamLean = gunner.beamLock = gunner.beamTip = 0; gunner.beamLen = 1;
    }
    const ease = 1 - Math.exp(-dt / (hit ? 65 : 240));
    gunner.beamLean += ((hit ? (hit.x - x) / Math.max(40, y - hit.y) : 0) - gunner.beamLean) * ease;
    gunner.beamLock += ((hit ? 1 : 0) - gunner.beamLock) * ease;
    const wantLen = Math.min(hit ? Math.max(0, y - hit.y) : y, reach);
    if (hit || !gunner.beamGone) gunner.beamLen = gunner.beamLen ? gunner.beamLen + (wantLen - gunner.beamLen) * ease : wantLen;
    const len = Math.min(gunner.beamLen, reach), tipX = x + gunner.beamLean * len, tipY = y - len, ink = GUNNER_INK[gunner.beamRank];
    gunner.beamTip += ((hit && reach >= y - hit.y ? 1 : 0) - gunner.beamTip) * ease;
    if (hit) gunner.beamAt = { e: hit, x: tipX, y: tipY };
    ctx.save();
    if (twoPlayerMode !== 'off') { ctx.beginPath(); ctx.rect(0, 0, W / 2, H); ctx.clip(); }
    const line = (toX, toY, col, tip, on) => {   // it only fades out on the way if it doesn't reach the enemy
      const fade = ctx.createLinearGradient(x, y, toX, toY);
      fade.addColorStop(0, col); fade.addColorStop(1, col + Math.round(tip * 144).toString(16).padStart(2, '0'));
      ctx.strokeStyle = fade;
      for (const [width, a] of [[6, 0.03], [1.5, 0.11]]) {
        ctx.globalAlpha = on * a; ctx.lineWidth = width;
        ctx.beginPath(); ctx.moveTo(x, y); ctx.lineTo(toX, toY); ctx.stroke();
      }
    };
    line(tipX, tipY, ink, gunner.beamTip, gunner.beamOn * (1 + 0.35 * gunner.beamLock));
    const gone = gunner.beamGone, left = gone ? 1 - (t - gone.at) / 180 : 0;
    if (left > 0) line(gone.pin ? gone.x : x + gone.dx, gone.pin ? gone.y : y + gone.dy, gone.ink, gone.tip, gone.a * 1.35 * left);
    else gunner.beamGone = null;
    ctx.restore();
  }
  // How much of its power the ship has: all of it, or far less while the engines are down in a quiet stretch.
  const _gunnerDrive = () => 1 - GUNNER_LOW_POWER * P1.idleBlend * P1.idleBlend * (3 - 2 * P1.idleBlend);
  function _drawGunnerSats(t, dt) {
    gunner.spin = (gunner.spin + dt * GUNNER_SPIN * _gunnerDrive()) % (Math.PI * 2);   // they wind down with the engines
    gunner.lights += ((gunner.flying ? 1 : 0) - gunner.lights) * (1 - Math.exp(-dt / 180));
    gunner.flew = gunner.flew.filter(f => t - f.born < 900);
    if (gunner.lights < 0.02 || !(gunner.sats.length + gunner.flew.length)) return;
    const bmp = _SHIP_CONFIGS[P1.currentShip].bmp, far = Math.max(bmpW(bmp), bmpH(bmp)) * PX / 2 * shipEggScale + 9;
    ctx.save();
    if (twoPlayerMode !== 'off') { ctx.beginPath(); ctx.rect(0, 0, W / 2, H); ctx.clip(); }
    ctx.fillStyle = GUNNER_SAT_INK;
    const dot = (angle, dist, alpha) => {
      for (let tail = 3; tail >= 0; tail--) {
        const a = angle - tail * 0.09, size = tail ? 2 : 3;
        ctx.globalAlpha = gunner.lights * alpha * (tail ? 0.32 - tail * 0.08 : 0.85);
        ctx.fillRect(Math.round(P1.shipX + Math.cos(a) * dist - size / 2), Math.round(P1.shipY + Math.sin(a) * dist - size / 2), size, size);
      }
    };
    // They keep an even spacing, and close ranks when one goes.
    gunner.sats.forEach((sat, i) => {
      sat.off += (Math.PI * 2 * i / gunner.sats.length - sat.off) * (1 - Math.exp(-dt / 250));
      dot(gunner.spin + sat.off, far, 1);
    });
    // One used up: its whole orbit lights for a moment, it flares where it was, then it's flung away with a long trail.
    ctx.strokeStyle = GUNNER_SAT_INK;
    const box = (angle, dist, size) => ctx.fillRect(Math.round(P1.shipX + Math.cos(angle) * dist - size / 2), Math.round(P1.shipY + Math.sin(angle) * dist - size / 2), size, size);
    for (const f of gunner.flew) {
      const age = Math.max(0, t - f.born), flash = Math.max(0, 1 - age / 380), out = Math.max(0, (age - 140) / 760), gone = far + 130 * (1 - (1 - out) * (1 - out));
      if (flash > 0) {
        ctx.globalAlpha = gunner.lights * flash * 0.5; ctx.lineWidth = 1.5;
        ctx.beginPath(); ctx.arc(P1.shipX, P1.shipY, far, 0, Math.PI * 2); ctx.stroke();
        ctx.globalAlpha = gunner.lights * flash * 0.9;
        ctx.beginPath(); ctx.arc(P1.shipX + Math.cos(f.a) * far, P1.shipY + Math.sin(f.a) * far, 4 + 20 * (1 - flash), 0, Math.PI * 2); ctx.stroke();
      }
      for (let tail = 6; tail >= 0; tail--) {
        const back = gone - tail * 7 * Math.min(1, out * 4);
        if (tail && back < far) continue;
        ctx.globalAlpha = gunner.lights * (1 - out) * (tail ? 0.5 - tail * 0.07 : 1);
        box(f.a, back, tail ? 2 : 4 + Math.round(3 * flash));
      }
    }
    ctx.restore();
  }

  function _drawGunner() {
    if (!gunnerMode || !active) return;
    const t = performance.now(), maxW = _gunnerW() - 24, midX = _gunnerW() / 2;
    const dt = Math.min(100, t - gunner.satsAt); gunner.satsAt = t;
    _drawGunnerSats(t, dt);
    const up = shipPowerState === 'up';
    if (up && gunner.hintAt === -Infinity) { gunner.hintAt = t; gunner.hintEnd = t + 11000; }   // long enough to outlast the intro
    // Everything up here fades: the title, the power bars, and one line of text under them. The bars and the text that
    // came with them leave together, and the key hint shows once.
    const ease = (v, on, down = 700) => Math.max(0, Math.min(1, v + (on ? dt / 250 : -dt / down)));
    const shows = up && !_gunnerWindowOpen(), hinting = t < gunner.hintEnd;
    const eventAt = Math.max(gunner.upAt, gunner.hurtAt, gunner.streakAt), event = gunner.flying && t - eventAt < GUNNER_EVENT_MS;
    const switchAt = Math.max(gunner.flyAt, gunner.endedAt);
    let text = '', ink = 'rgba(175,200,238,0.65)';
    if (gunner.flying && t - gunner.lostAt < GUNNER_SWITCH_MS && gunner.lostAt > Math.max(eventAt, switchAt)) text = 'STREAK LOST';
    else if (event && eventAt >= switchAt) {
      if (eventAt === gunner.hurtAt) { text = gunner.hurtText; ink = 'rgba(255,90,80,0.95)'; }
      else if (eventAt === gunner.streakAt) { text = gunner.streakText; ink = gunner.streakInk; }
      else { text = ['', '', 'DOUBLE SHOT', 'BEAM', shipGuns(P1.currentShip).fire.seeker.length ? 'SEEKERS' : 'FULL POWER'][gunner.power]; ink = GUNNER_INK[gunner.power - 1]; }
    } else if (t - switchAt < GUNNER_SWITCH_MS) text = gunner.flying ? 'AUTOPILOT OFF' : 'AUTOPILOT ON';
    else if (hinting) text = _lastPtrType === 'touch' || _coarsePointer.matches ? 'HOLD AND DRAG TO FLY' : 'ARROWS OR WASD: MOVE   SPACE: FIRE';
    if (gunner.note <= 0 && text) { gunner.noteText = text; gunner.noteInk = ink; }
    const same = text === gunner.noteText;
    gunner.note = ease(gunner.note, shows && text && same, text && !same ? 120 : 700);   // quicker when another line is waiting
    gunner.title = ease(gunner.title, shows && !gunner.flown && hinting, gunner.flown ? 220 : 700);
    gunner.bars = ease(gunner.bars, shows && gunner.flying && gunner.title < 0.15 && (event || t - gunner.firstAt < GUNNER_SHOW_MS));
    if (gunner.title + gunner.bars + gunner.note <= 0) return;
    const line = (words, size, y, color, alpha) => { _fitLabelFont(words, maxW, size); ctx.globalAlpha = alpha; ctx.fillStyle = color; ctx.fillText(words, midX, y); };
    ctx.save();
    ctx.textAlign = 'center';
    if (gunner.title > 0) line('GUNNER MODE', 12, 34 + safeTop, 'rgba(215,225,248,0.85)', gunner.title);
    if (gunner.bars > 0) {
      // Gun power: one bar per level, the next one filling as it charges.
      const bw = 34, gap = 6, bh = 7, y = 24 + safeTop, x0 = midX - (bw * 4 + gap * 3) / 2, hurt = t - gunner.hurtAt;
      for (let i = 0; i < 4; i++) {
        const x = Math.round(x0 + i * (bw + gap)), fill = i < gunner.power ? 1 : i === gunner.power ? gunner.charge / GUNNER_CHARGE[i - 1] : 0;
        ctx.globalAlpha = gunner.bars; ctx.fillStyle = 'rgba(140,160,190,0.22)'; ctx.fillRect(x, y, bw, bh);
        ctx.fillStyle = hurt < 1600 && Math.floor(hurt / 120) % 2 === 0 ? '#ff4040' : GUNNER_INK[gunner.power - 1];
        ctx.globalAlpha = (i < gunner.power ? 0.95 : 0.5) * gunner.bars; ctx.fillRect(x, y, Math.round(bw * fill), bh);
      }
    }
    if (gunner.note > 0) line(gunner.noteText, 9, 53 + safeTop, gunner.noteInk, gunner.note);
    ctx.restore();
  }

  // ── Game tick ─────────────────────────────────────────────────────
  // A hidden tab (or a covered window) gets no animation frames, so the game would freeze and the
  // sound with it. While sound is playing, a timer watches for frames stopping and keeps the game
  // going without drawing, so what you hear stays live until it's turned off. With sound off the
  // game pauses out of sight as it always has.
  let _bgTimer = null, _lastFrameAt = 0;
  const _soundLive = () => !!(window.PhSound.loaded && window.PhSound.state() === 'on');
  function _bgStep() {
    if (!active || !_soundLive()) { clearInterval(_bgTimer); _bgTimer = null; return; }
    const now = performance.now();
    if (now - _lastFrameAt < 250) return;
    // Background timers can be held back to once a second; catch up in steps tick won't clamp.
    for (let n = 0; now - lastT > 50 && n < 40; n++) tick(lastT + 50, true);
    if (now > lastT) tick(now, true);
  }

  function tick(t, offscreen) {
    if (_rafId !== null) cancelAnimationFrame(_rafId);
    _rafId = null;
    if (!active) return;
    _rafId = requestAnimationFrame(tick);
    if (!offscreen) {
      _lastFrameAt = performance.now();
      if (!_bgTimer && _soundLive()) _bgTimer = setInterval(_bgStep, 50);
    }
    const dt = Math.max(0, Math.min(t - lastT, 80));
    lastT = t;

    const spawnRate = P1.queue.length > 10 ? 70 : 130;
    if (P1.queue.length > 0 && t - P1.lastSpawn > spawnRate) {
      spawnEntity(P1, P1.queue.shift());
      P1.lastSpawn = t;
    }

    if (twoPlayerMode !== 'off') {
      const p2Rate = P2.queue.length > 10 ? 70 : 130;
      if (P2.queue.length > 0 && t - P2.lastSpawn > p2Rate) {
        spawnEntity(P2, P2.queue.shift());
        P2.lastSpawn = t;
      }
      // P2 entity movement + AI
      const p2Next = nextInLine(P2);
      for (let i = P2.entities.length - 1; i >= 0; i--) {
        const e = P2.entities[i];
        const age = t - e.spawnTime;
        e.x += e.vx * dt;
        e.y += e.vy * dt;
        voiceArrival(e, 2, t);
        if (e.type === 'blocked') {
          e.x += Math.sin(e.wobble + age * 0.002) * 0.012 * dt;
          if (_p2ShipVisible && P1.warpState === 'none' && P2.blockingEnabled !== false) {
            if (e.state === 'alive' && e === p2Next && t - e.voicedAt > reply(e) - 1200) { e.state = 'targeted'; e.targetedAt = t; }
            if (e.state === 'targeted' && !e.preTried && t - e.voicedAt >= reply(e) - soundAhead()) preSound(P2, e);
            if (e.state === 'targeted' && t - e.voicedAt >= reply(e)) fireAt(P2, e);
          } else if (e.state === 'targeted') {
            e.state = 'alive'; e.preTried = e.preSounded;
          }
          if (e.state === 'seeker-incoming' && !e.boomSent && t >= e.detonateAt - soundAhead()) { e.boomSent = true; window.PhSound.boom(e.domain, e.x / W, 2); }
          if (e.state === 'seeker-incoming' && t >= e.detonateAt) {
            e.state = 'shot';
            e.killedBy = Math.min(e.count, 3);
          }
          if (e.state === 'shot') {
            const tier = Math.min(e.count, 3);
            const bmp = tier >= 3 ? E3 : tier === 2 ? E2 : (e.design === 0 ? E0 : E1);
            const color = tier >= 3 ? `rgba(190,60,255,0.9)` : tier === 2 ? `rgba(255,130,30,0.9)` : `rgba(255,50,50,0.9)`;
            createExplosionFromBmp(bmp, e.x, e.y, e.killedBy, color);
            P2.entities.splice(i, 1); continue;
          }
          if (e.y > H + 80) { P2.entities.splice(i, 1); continue; }
        } else {
          e.labelAlpha = Math.max(0, 1 - (age - 2400 * (e.readK || 1)) / 1000);
          if (e.x < W / 2 - 50 || e.x > W + 130 || e.y > H + 80) {
            P2.entities.splice(i, 1);
          }
        }
      }
      // P2 ship movement: drop in, passive drift, track targeted enemy, dock to carrier
      const _p2targeted = P2.entities.find(e => e.state === 'targeted');
      const _p2ActiveEnemies = P2.entities.filter(e => e.type === 'blocked' && e.state !== 'shot').length;
      if (_p2ActiveEnemies > 0) P2.lastEnemyAt = t;
      P2.idleBlend = (P2.blockingEnabled !== false) ? _engineIdle(P2.idleBlend, t - P2.lastEnemyAt > 15000, dt) : 0;
      const _p2PassiveDrift = 5 * Math.sin(t * 0.00038 + Math.PI) + 2 * Math.sin(t * 0.00067 + Math.PI);
      const _p2FreeCX = W * 3 / 4;
      P2._carrierSmoothX += (W * 0.80 - P2._carrierSmoothX) * Math.min(1, 0.003 * dt);
      const _p2BayIdx = CARRIER_SHIP_ORDER.indexOf(P2.currentShip);
      const _p2effCarrierState = twoPlayerMode !== 'off'
        ? (P2.blockingEnabled === false ? P1.carrierState : (P2.startupAt > 0 ? P1.carrierState : (P2.launchAt > 0 && t - P2.launchAt < CARRIER_LEAVE_DUR ? 'leaving' : 'none')))
        : P2.carrierState;
      const _p2effCarrierX     = twoPlayerMode !== 'off' ? P1._carrierSmoothX : P2._carrierSmoothX;
      const _p2effCarrierY     = twoPlayerMode !== 'off' ? P1.carrierRestY    : P2.carrierRestY;
      const _p2effLaunchAt     = P2.launchAt;
      const _p2ActiveBayX  = _p2effCarrierX + (_p2BayIdx >= 0 ? CARRIER_BAY_DX[_p2BayIdx] : 0);
      const _p2CarrierDockY = _p2effCarrierY + (_p2BayIdx >= 0 ? CARRIER_BAY_DY[_p2BayIdx] : 0);
      let _p2GoalX, _p2GoalXLerp;
      if (_p2effCarrierState === 'arriving') {
        _p2GoalX = _p2ActiveBayX; _p2GoalXLerp = 0.002;
      } else if (_p2effCarrierState === 'present') {
        _p2GoalX = _p2ActiveBayX; _p2GoalXLerp = twoPlayerMode === 'off' ? 1 : 0.003;
      } else if (_p2effCarrierState === 'leaving' && t - _p2effLaunchAt < LAUNCH_BOOST_DUR) {
        _p2GoalX = _p2ActiveBayX; _p2GoalXLerp = 0.0015;
      } else {
        _p2GoalX = _p2ShipVisible
          ? (_p2targeted ? _p2FreeCX + Math.max(-80, Math.min(80, _p2targeted.x - _p2FreeCX)) : _p2FreeCX + _p2PassiveDrift)
          : _p2FreeCX;
        _p2GoalXLerp = 0.0038;
      }
      P2.shipX += (_p2GoalX - P2.shipX) * Math.min(1, _p2GoalXLerp * dt);
      const _p2inCarrier = _p2effCarrierState === 'arriving' || _p2effCarrierState === 'present';
      let _p2GoalY, _p2GoalYLerp;
      if (_p2inCarrier) {
        _p2GoalY = _p2CarrierDockY;
        _p2GoalYLerp = _p2effCarrierState === 'present' ? 0.003 : 0.0015;
      } else if (_p2effCarrierState === 'leaving' && t - _p2effLaunchAt < LAUNCH_BOOST_DUR) {
        _p2GoalY = _shipRestY() - 90; _p2GoalYLerp = 0.02;
      } else {
        _p2GoalY = _p2ShipVisible
          ? _shipRestY() + (_p2ActiveEnemies > 0 ? -42 : 0)
          : (_p2BottomEntry ? H + 100 : (_p2SnapReveal ? _shipSnapY() : -300));
        _p2GoalYLerp = (_p2GoalY > P2.shipY + 10 || P2.shipY > Math.max(H * 0.8, _shipRestY() + 10)) ? 0.009 : (_p2FastDepart ? 0.007 : 0.0008);
      }
      P2.shipY += (_p2GoalY - P2.shipY) * Math.min(1, _p2GoalYLerp * dt);
      if (_p2FastDepart && P2.shipY <= -250) _p2FastDepart = false;
    }

    _tickGunner(t, dt);
    const _push = gunner.flying ? Math.min(1, Math.hypot(gunner.vx, gunner.vy) / GUNNER_SPEED) : 0;
    gunner.boost += (_push - gunner.boost) * (1 - Math.exp(-dt / (_push > gunner.boost ? GUNNER_FLAME_UP_MS : GUNNER_FLAME_DOWN_MS)));
    window.PhSound.engine(gunner.flying ? { x: gunner.x / W, speed: Math.hypot(gunner.vx, gunner.vy) / GUNNER_SPEED, ship: P1.currentShip } : null);
    const p1Next = nextInLine(P1);
    for (let i = P1.entities.length - 1; i >= 0; i--) {
      const e = P1.entities[i];
      const age = t - e.spawnTime;
      e.x += e.vx * dt;
      e.y += e.vy * dt;
      voiceArrival(e, 1, t);

      if (e.type === 'blocked') {
        e.x += Math.sin(e.wobble + age * 0.002) * 0.012 * dt;
        _gunnerBump(e, t);
        _gunnerLeak(e, t);
        if (shipPowerState === 'up' && P1.warpState === 'none' && !gunner.flying) {
          if (e.state === 'alive' && e === p1Next && t - e.voicedAt > reply(e) - 1200) { e.state = 'targeted'; e.targetedAt = t; }
          if (e.state === 'targeted' && !e.preTried && t - e.voicedAt >= reply(e) - soundAhead()) preSound(P1, e);
          if (e.state === 'targeted' && t - e.voicedAt >= reply(e)) fireAt(P1, e);
        } else if (e.state === 'targeted') {
          e.state = 'alive'; e.preTried = e.preSounded; // drop targeting lock when shields are down or the player is flying
        }
        if (e.state === 'seeker-incoming' && !e.boomSent && t >= e.detonateAt - soundAhead()) { e.boomSent = true; window.PhSound.boom(e.domain, e.x / W, 1, e.mine, true); }
        if (e.state === 'seeker-incoming' && t >= e.detonateAt) {
          e.state = 'shot';
          e.killedBy = Math.min(e.count, 3);
        }
        if (e.state === 'shot') {
          const tier = Math.min(e.count, 3);
          const bmp = tier >= 3 ? E3 : tier === 2 ? E2 : (e.design === 0 ? E0 : E1);
          const color = tier >= 3
            ? `rgba(190,60,255,0.9)`
            : tier === 2
            ? `rgba(255,130,30,0.9)`
            : `rgba(255,50,50,0.9)`;
          createExplosionFromBmp(bmp, e.x, e.y, e.killedBy, color);
          if (showDomain) {
            const _fBase = e.y + bmpH(bmp) * PX / 2 + 13;
            createDomainFragments(e.domain, e.x, (showClient && e.client) ? _fBase + 14 : _fBase, tier);
          }
          P1.entities.splice(i, 1);
          continue;
        }
        if (e.y > H + 80) { P1.entities.splice(i, 1); continue; }
      } else {
        e.labelAlpha = Math.max(0, 1 - (age - 2400 * (e.readK || 1)) / 1000);
        if (e.x < -130 || e.x > W + 130 || e.y > H + 80) {
          P1.entities.splice(i, 1);
        }
      }
    }

    // Laser collision
    for (let i = P1.lasers.length - 1; i >= 0; i--) {
      const l = P1.lasers[i];
      if (t < l.born) continue;
      if (l.style === 'seeker') continue; // detonation handled by timer, not proximity to destination
      for (const e of P1.entities) {
        if (e.state === 'alive' && Math.hypot(e.x - l.x1, e.y - l.y1) < 25) {
          e.state = 'shot';
          e.killedBy = l.tier;
          P1.lasers.splice(i, 1);
          break;
        }
      }
    }
    // P2 laser collision
    if (twoPlayerMode !== 'off') {
      for (let i = P2.lasers.length - 1; i >= 0; i--) {
        const l = P2.lasers[i];
        if (t < l.born) continue;
        if (l.style === 'seeker') continue;
        for (const e of P2.entities) {
          if (e.state === 'alive' && Math.hypot(e.x - l.x1, e.y - l.y1) < 25) {
            e.state = 'shot';
            e.killedBy = l.tier;
            P2.lasers.splice(i, 1);
            break;
          }
        }
      }
    }
    // Ship movement - passive hover drift + idle wander; track targeted enemy
    activeEnemies = 0;
    for (const e of P1.entities) {
      if (e.type === 'blocked' && e.state !== 'shot') activeEnemies++;
    }
    if (activeEnemies > 0) P1.lastEnemyAt = t;
    P1.idleBlend = shipPowerState === 'up' ? _engineIdle(P1.idleBlend, t - P1.lastEnemyAt > 15000, dt) : 0;
    const passiveDrift = 5 * Math.sin(t * 0.00038) + 2 * Math.sin(t * 0.00067);
    const idleDrift = P1.idleBlend * 26 * Math.sin(t * 0.00021);
    const targeted = P1.entities.find(e => e.state === 'targeted');
    const _carrierTargetX = twoPlayerMode !== 'off' ? W * 0.50 : W * 0.40;
    P1._carrierSmoothX += (_carrierTargetX - P1._carrierSmoothX) * Math.min(1, 0.003 * dt);
    const _carrierCX = P1._carrierSmoothX;
    const _shipBayIdx = CARRIER_SHIP_ORDER.indexOf(P1.currentShip);
    const _activeBayX = _carrierCX + (_shipBayIdx >= 0 ? CARRIER_BAY_DX[_shipBayIdx] : 0);
    const _freeCX = twoPlayerMode !== 'off' ? W / 4 : W / 2;
    let goalX, goalXLerp;
    if ((P1.carrierState === 'arriving' || P1.carrierState === 'present') && (shipPowerState === 'down' || shipPowerState === 'startup')) {
      // In 2P the carrier may already be present (the other player brought it up),
      // so a welding lerp of 1 would snap P1 to the bay. Glide instead, matching the
      // P2 ship's handling; single-player still welds since the carrier arrives with it.
      goalX = _activeBayX; goalXLerp = P1.carrierState === 'present' ? (twoPlayerMode === 'off' ? 1 : 0.003) : 0.002;
      // Gunner mode can send it off from anywhere, so it may still be on its way when the carrier has arrived.
      if (gunnerMode && goalXLerp === 1 && Math.abs(goalX - P1.shipX) > 1.5) goalXLerp = 0.006;
    } else if (P1.launchAt > 0 && t - P1.launchAt < LAUNCH_BOOST_DUR) {
      goalX = _activeBayX; goalXLerp = 0.0015;
    } else if (gunnerMode && shipPowerState === 'powerdown') {
      goalX = P1.shipX; goalXLerp = 1;   // the engines die where the player left it; the carrier comes next
    } else if (gunner.flying) {
      goalX = gunner.x; goalXLerp = 1;   // gunner.x already carries the ship's momentum
    } else {
      goalX = gunner.parked ? gunner.x : targeted ? _freeCX + Math.max(-80, Math.min(80, targeted.x - _freeCX)) : _freeCX + passiveDrift + idleDrift;
      goalXLerp = 0.0038;
    }
    // Leaving for the carrier from far off: it gathers speed instead of darting away.
    const _setOff = gunnerMode && P1.carrierState === 'arriving' && shipPowerState === 'down' ? Math.min(1, (t - P1.carrierArrivingAt) / 800) : 1;
    P1.shipX += (goalX - P1.shipX) * Math.min(1, goalXLerp * _setOff * dt);

    // Ship Y retreat - rise when enemies descend, settle back during gaps
    const _carrierDockY = P1.carrierRestY + (_shipBayIdx >= 0 ? CARRIER_BAY_DY[_shipBayIdx] : 0);
    let goalY, goalYLerp;
    if ((P1.carrierState === 'arriving' || P1.carrierState === 'present') &&
        (shipPowerState === 'down' || shipPowerState === 'startup')) {
      goalY = _carrierDockY;
      goalYLerp = P1.carrierState === 'present' ? 0.003 : 0.0015;
    } else if (P1.launchAt > 0 && t - P1.launchAt < LAUNCH_BOOST_DUR) {
      goalY = _shipRestY() - 90;
      goalYLerp = 0.02;
    } else {
      const startupSurge = shipPowerState === 'startup' ? -22 * Math.min(1, (t - P1.startupAt) / STARTUP_DUR) : 0;
      goalY = _shipRestY() + (shipPowerState === 'up' && activeEnemies > 0 ? -42 : 0) + startupSurge;
      goalYLerp = 0.0008;
    }
    if (gunner.flying) P1.shipY = gunner.y;   // the player holds the height too
    else if (!gunner.parked && !(gunnerMode && shipPowerState === 'powerdown')) P1.shipY += (goalY - P1.shipY) * Math.min(1, goalYLerp * _setOff * dt);

    // Support drone state machine - flanks the ship elevated and to one side, fires missiles
    const droneHoverX = P1.shipX + drone.side * 110;
    const droneHoverY = P1.shipY - 65;
    if (shipPowerState !== 'up' && drone.state !== 'docked' && drone.state !== 'docking') drone.state = 'docking';
    if (drone.state === 'docked' && activeEnemies >= DRONE_DEPLOY_THRESHOLD && shipPowerState === 'up') {
      drone.side = Math.random() < 0.5 ? -1 : 1;
      drone.angle = 0; drone.targetX = null; drone.targetY = null;
      drone.deployedAt = t; drone.recallAt = 0; drone.dockSounded = false;
      drone.state = 'launching'; drone.x = P1.shipX; drone.y = P1.shipY; window.PhSound.drone('deploy', 1, () => drone.x / W);
      // Eject burst - spray outward toward the chosen side
      const lps = [];
      const ejectDir = drone.side < 0 ? Math.PI : 0;
      for (let i = 0; i < 10; i++) {
        const a = ejectDir + (Math.random() - 0.5) * Math.PI * 0.65;
        const s = 0.05 + Math.random() * 0.1;
        lps.push({ x: P1.shipX, y: P1.shipY, vx: Math.cos(a) * s, vy: Math.sin(a) * s,
                    r: 1 + Math.random() * 1.5, col: '80,220,255' });
      }
      explosions.push({ ps: lps, born: t, dur: 380 });
    }
    if (drone.state === 'launching' || drone.state === 'active') {
      if (activeEnemies >= DRONE_RECALL_THRESHOLD) {
        drone.recallAt = 0;
      } else {
        if (drone.recallAt === 0) drone.recallAt = t;
        if (t - drone.recallAt > 2500) drone.state = 'docking';
      }
    }
    if (drone.state === 'launching') {
      drone.x += (droneHoverX - drone.x) * Math.min(1, 0.007 * dt);
      drone.y += (droneHoverY - drone.y) * Math.min(1, 0.007 * dt);
      if (Math.hypot(drone.x - droneHoverX, drone.y - droneHoverY) < 3) drone.state = 'active';
    }
    if (drone.state === 'active') {
      const droneBob = Math.sin(t * (Math.PI * 2 / 3200)) * 11;
      drone.x += (droneHoverX - drone.x) * Math.min(1, 0.003 * dt);
      drone.y += ((droneHoverY + droneBob) - drone.y) * Math.min(1, 0.003 * dt);
      if (shipPowerState === 'up' && t - drone.lastFire > DRONE_FIRE_INTERVAL * droneEase()) {
        const droneTargets = P1.entities.filter(e => e.type === 'blocked' && e.voiced && Math.min(e.count, 3) < 3 && e.state !== 'shot' && e.state !== 'targeted' && e.state !== 'seeker-incoming' && !droneMissiles.some(m => m.target === e) && !drone2Missiles.some(m => m.target === e) && e.x >= 120 && e.x <= W - 120 && e.y >= 100 && e.y <= H - hudSH - safeBottom - 30);
        const shipHasTarget = P1.entities.some(e => e.state === 'targeted');
        const tgt = droneTargets.length && (droneTargets.length > 1 || shipHasTarget) ? droneTarget(droneTargets, 1) : null;
        if (tgt && !reserved(tgt)) tgt.reservedBy = 1;
        if (tgt && droneDue(tgt)) {
          drone.targetX = tgt.x; drone.targetY = tgt.y;
          // Launch from nose (top of sprite, drone always points up)
          const msx = drone.x;
          const msy = drone.y - bmpH(DRONE_BMP) * DRONE_PX / 2;
          const mdx = tgt.x - msx, mdy = tgt.y - msy;
          const mdist = Math.hypot(mdx, mdy) || 1;
          const mspd = 1.1;
          droneMissiles.push({ x: msx, y: msy, vx: mdx/mdist*mspd, vy: mdy/mdist*mspd,
                              tx: tgt.x, ty: tgt.y, born: t, dur: mdist/mspd, spd: mspd,
                              target: tgt, exploded: false, explodeAt: 0 });
          window.PhSound.missile(tgt.domain, droneMissiles[droneMissiles.length - 1], W, 1, 1);
          drone.lastFire = t;
        }
      }
    }
    if (drone.state === 'docking') {
      drone.x += (P1.shipX - drone.x) * Math.min(1, 0.012 * dt);
      drone.y += (P1.shipY - drone.y) * Math.min(1, 0.012 * dt);
      const _dd = Math.hypot(drone.x - P1.shipX, drone.y - P1.shipY);
      // The dock sound starts as the sprite starts fading (45 px), so its seat thud (0.2 s in) lands as the drone vanishes.
      if (!drone.dockSounded && _dd < 45) { drone.dockSounded = true; window.PhSound.drone('dock', 1, () => drone.x / W); }
      if (_dd < 3) { drone.state = 'docked'; if (!drone.dockSounded) window.PhSound.drone('dock', 1, () => drone.x / W); }
    }
    // Keep drone clear of main ship's weapon fire path (weapons fire ~±20px from shipX)
    if (drone.state === 'launching' || drone.state === 'active') {
      if (drone.side < 0) drone.x = Math.min(drone.x, P1.shipX - 80);
      else               drone.x = Math.max(drone.x, P1.shipX + 80);
    }

    // Support drone 2 - heavier swept-wing variant, opposite side from drone 1
    const drone2HoverX = P1.shipX + drone2.side * 110;
    const drone2HoverY = P1.shipY - 58;
    if (shipPowerState !== 'up' && drone2.state !== 'docked' && drone2.state !== 'docking') drone2.state = 'docking';
    if (drone2.state === 'docked' && activeEnemies >= DRONE2_DEPLOY_THRESHOLD && shipPowerState === 'up') {
      drone2.side = drone.side !== 0 ? -drone.side : (Math.random() < 0.5 ? -1 : 1);
      drone2.angle = 0; drone2.targetX = null; drone2.targetY = null;
      drone2.deployedAt = t; drone2.recallAt = 0; drone2.dockSounded = false;
      drone2.state = 'launching'; drone2.x = P1.shipX; drone2.y = P1.shipY; window.PhSound.drone('deploy', 2, () => drone2.x / W);
      const lps2 = [];
      const ejectDir2 = drone2.side < 0 ? Math.PI : 0;
      for (let i = 0; i < 10; i++) {
        const a = ejectDir2 + (Math.random() - 0.5) * Math.PI * 0.65;
        const s = 0.05 + Math.random() * 0.1;
        lps2.push({ x: P1.shipX, y: P1.shipY, vx: Math.cos(a) * s, vy: Math.sin(a) * s,
                    r: 1 + Math.random() * 1.5, col: '255,190,60' });
      }
      explosions.push({ ps: lps2, born: t, dur: 380 });
    }
    if (drone2.state === 'launching' || drone2.state === 'active') {
      if (activeEnemies >= DRONE2_RECALL_THRESHOLD) {
        drone2.recallAt = 0;
      } else {
        if (drone2.recallAt === 0) drone2.recallAt = t;
        if (t - drone2.recallAt > 2500) drone2.state = 'docking';
      }
    }
    if (drone2.state === 'launching') {
      drone2.x += (drone2HoverX - drone2.x) * Math.min(1, 0.007 * dt);
      drone2.y += (drone2HoverY - drone2.y) * Math.min(1, 0.007 * dt);
      if (Math.hypot(drone2.x - drone2HoverX, drone2.y - drone2HoverY) < 3) drone2.state = 'active';
    }
    if (drone2.state === 'active') {
      const drone2Bob = Math.sin(t * (Math.PI * 2 / 2800) + Math.PI) * 11;
      drone2.x += (drone2HoverX - drone2.x) * Math.min(1, 0.003 * dt);
      drone2.y += ((drone2HoverY + drone2Bob) - drone2.y) * Math.min(1, 0.003 * dt);
      if (shipPowerState === 'up' && t - drone2.lastFire > DRONE2_FIRE_INTERVAL * droneEase()) {
        const drone2Targets = P1.entities.filter(e => e.type === 'blocked' && e.voiced && Math.min(e.count, 3) < 3 && e.state !== 'shot' && e.state !== 'targeted' && e.state !== 'seeker-incoming'
          && !droneMissiles.some(m => m.target === e) && !drone2Missiles.some(m => m.target === e)
          && e.x >= 120 && e.x <= W - 120 && e.y >= 100 && e.y <= H - hudSH - safeBottom - 30);
        const ship2HasTarget = P1.entities.some(e => e.state === 'targeted');
        const tgt = drone2Targets.length && (drone2Targets.length > 1 || ship2HasTarget) ? droneTarget(drone2Targets, 2) : null;
        if (tgt && !reserved(tgt)) tgt.reservedBy = 2;
        if (tgt && droneDue(tgt)) {
          drone2.targetX = tgt.x; drone2.targetY = tgt.y;
          const msx = drone2.x;
          const msy = drone2.y - bmpH(DRONE2_BMP) * DRONE2_PX / 2;
          const mdx = tgt.x - msx, mdy = tgt.y - msy;
          const mdist = Math.hypot(mdx, mdy) || 1;
          const mspd = 1.1;
          drone2Missiles.push({ x: msx, y: msy, vx: mdx/mdist*mspd, vy: mdy/mdist*mspd,
                                 tx: tgt.x, ty: tgt.y, born: t, dur: mdist/mspd, spd: mspd,
                                 target: tgt, exploded: false, explodeAt: 0 });
          window.PhSound.missile(tgt.domain, drone2Missiles[drone2Missiles.length - 1], W, 1, 2);
          drone2.lastFire = t;
        }
      }
    }
    if (drone2.state === 'docking') {
      drone2.x += (P1.shipX - drone2.x) * Math.min(1, 0.012 * dt);
      drone2.y += (P1.shipY - drone2.y) * Math.min(1, 0.012 * dt);
      const _dd = Math.hypot(drone2.x - P1.shipX, drone2.y - P1.shipY);
      // The dock sound starts as the sprite starts fading (45 px), so its seat thud (0.2 s in) lands as the drone vanishes.
      if (!drone2.dockSounded && _dd < 45) { drone2.dockSounded = true; window.PhSound.drone('dock', 2, () => drone2.x / W); }
      if (_dd < 3) { drone2.state = 'docked'; if (!drone2.dockSounded) window.PhSound.drone('dock', 2, () => drone2.x / W); }
    }
    if (drone2.state === 'launching' || drone2.state === 'active') {
      if (drone2.side < 0) drone2.x = Math.min(drone2.x, P1.shipX - 80);
      else                 drone2.x = Math.max(drone2.x, P1.shipX + 80);
    }

    // Missile travel, impact, and cleanup
    for (let i = droneMissiles.length - 1; i >= 0; i--) {
      const m = droneMissiles[i];
      if (m.exploded) {
        if (t - m.explodeAt > 700) droneMissiles.splice(i, 1);
        continue;
      }
      const _tgt = m.target && m.target.state !== 'shot' && m.target.x >= 0 && m.target.x <= W && m.target.y >= 0 && m.target.y <= H ? m.target : null;
      const _htx = _tgt ? _tgt.x : m.tx;
      const _hty = _tgt ? _tgt.y : m.ty;
      if (_tgt) { const _hd = Math.hypot(_htx - m.x, _hty - m.y) || 1; m.vx = (_htx - m.x) / _hd * m.spd; m.vy = (_hty - m.y) / _hd * m.spd; }
      m.x += m.vx * dt; m.y += m.vy * dt;
      if (Math.hypot(m.x - _htx, m.y - _hty) < 20 || t - m.born > m.dur + 150) {
        m.exploded = true; m.explodeAt = t;
        if (m.target && m.target.state !== 'shot') {
          m.target.state = 'shot'; m.target.killedBy = 'drone'; window.PhSound.boom(m.target.domain, m.x / W, 1);
        }
        const mps = [];
        for (let j = 0; j < 50; j++) {
          const a = Math.random() * Math.PI * 2;
          const sp = 0.08 + Math.random() * 0.30;
          mps.push({ x: m.x, y: m.y, vx: Math.cos(a)*sp, vy: Math.sin(a)*sp,
                     r: 2 + Math.random() * 3, col: j < 25 ? '80,220,255' : j < 40 ? '210,245,255' : '255,255,255' });
        }
        explosions.push({ ps: mps, born: t, dur: 900 });
        chainRings.push({ x: m.x, y: m.y, born: t, dur: 420,
                          col1: 'rgba(80,220,255,1)', colS: 'rgba(40,180,255,0.9)', maxR: 75 });
        chainRings.push({ x: m.x, y: m.y, born: t, dur: 280,
                          col1: 'rgba(200,245,255,1)', colS: 'rgba(180,235,255,0.9)', maxR: 38 });
      }
    }

    // Drone 2 missile travel, impact, and cleanup
    for (let i = drone2Missiles.length - 1; i >= 0; i--) {
      const m = drone2Missiles[i];
      if (m.exploded) {
        if (t - m.explodeAt > 700) drone2Missiles.splice(i, 1);
        continue;
      }
      const _tgt2 = m.target && m.target.state !== 'shot' && m.target.x >= 0 && m.target.x <= W && m.target.y >= 0 && m.target.y <= H ? m.target : null;
      const _htx2 = _tgt2 ? _tgt2.x : m.tx;
      const _hty2 = _tgt2 ? _tgt2.y : m.ty;
      if (_tgt2) { const _hd2 = Math.hypot(_htx2 - m.x, _hty2 - m.y) || 1; m.vx = (_htx2 - m.x) / _hd2 * m.spd; m.vy = (_hty2 - m.y) / _hd2 * m.spd; }
      m.x += m.vx * dt; m.y += m.vy * dt;
      if (Math.hypot(m.x - _htx2, m.y - _hty2) < 20 || t - m.born > m.dur + 150) {
        m.exploded = true; m.explodeAt = t;
        if (m.target && m.target.state !== 'shot') {
          m.target.state = 'shot'; m.target.killedBy = 'drone'; window.PhSound.boom(m.target.domain, m.x / W, 1);
        }
        const mps = [];
        for (let j = 0; j < 50; j++) {
          const a = Math.random() * Math.PI * 2;
          const sp = 0.08 + Math.random() * 0.30;
          mps.push({ x: m.x, y: m.y, vx: Math.cos(a)*sp, vy: Math.sin(a)*sp,
                     r: 2 + Math.random() * 3, col: j < 25 ? '255,190,60' : j < 40 ? '255,230,140' : '255,255,220' });
        }
        explosions.push({ ps: mps, born: t, dur: 900 });
        chainRings.push({ x: m.x, y: m.y, born: t, dur: 420,
                          col1: 'rgba(255,190,60,1)', colS: 'rgba(255,150,30,0.9)', maxR: 75 });
        chainRings.push({ x: m.x, y: m.y, born: t, dur: 280,
                          col1: 'rgba(255,240,180,1)', colS: 'rgba(255,220,140,0.9)', maxR: 38 });
      }
    }

    for (let i = P1.lasers.length - 1; i >= 0; i--) {
      const _l = P1.lasers[i];
      if (t - _l.born > (_l.style === 'seeker' ? _l.dur + 60 : 300)) P1.lasers.splice(i, 1);
    }
    for (let i = P2.lasers.length - 1; i >= 0; i--) {
      const _l = P2.lasers[i];
      if (t - _l.born > (_l.style === 'seeker' ? _l.dur + 60 : 300)) P2.lasers.splice(i, 1);
    }

    // Defensive caps; these arrays expire fast and are bounded by game mechanics,
    // but trim the oldest entries if something anomalous pumps them.
    if (P1.lasers.length > 120) P1.lasers.length = 120;
    if (P2.lasers.length > 120) P2.lasers.length = 120;
    if (explosions.length > 120) explosions.length = 120;
    if (domainFragments.length > 800) domainFragments.length = 800;
    if (chainRings.length > 80) chainRings.length = 80;
    if (droneMissiles.length > 12) droneMissiles.length = 12;
    if (drone2Missiles.length > 12) drone2Missiles.length = 12;

    for (let i = explosions.length - 1; i >= 0; i--) {
      const ex = explosions[i];
      if (t - ex.born > ex.dur) { explosions.splice(i, 1); continue; }
      for (const p of ex.ps) { p.x += p.vx * dt; p.y += p.vy * dt; }
    }

    // Domain fragment & debris drift
    for (let i = domainFragments.length - 1; i >= 0; i--) {
      const f = domainFragments[i];
      if (t - f.born > f.dur) { domainFragments.splice(i, 1); continue; }
      f.x += f.vx * dt; f.y += f.vy * dt; f.rot += f.vrot * dt;
    }
    for (let i = debris.length - 1; i >= 0; i--) {
      const d = debris[i];
      if (t - d.born > d.dur) { debris.splice(i, 1); continue; }
      d.x += d.vx * dt; d.y += d.vy * dt;
    }
    for (let i = chainRings.length - 1; i >= 0; i--) {
      if (t - chainRings[i].born >= chainRings[i].dur) chainRings.splice(i, 1);
    }

    // Warp state machine
    if (P1.warpState === 'out' && t - P1.warpAt >= WARP_OUT_DUR) {
      P1.warpPrevShip = P1.currentShip;
      P1.currentShip = P1.warpNextShip; P1.warpNextShip = null;
      _storeSet('localStorage', 'ph_ship', P1.currentShip);
      P1.warpState = 'in'; P1.warpAt = t;
      for (const c of P1.crewMembers) { if (c.state !== 'fleeing') { c.state = 'fleeing'; c.stateAt = t; c.wpIdx = 0; c.fromX = c.x; c.fromY = c.y; } }
    } else if (P1.warpState === 'in' && t - P1.warpAt >= WARP_IN_DUR) {
      P1.warpState = 'none'; P1.warpPrevShip = null; shipPowerState = 'up';
      gunCheckState = 0; P1.gunCheckFiredAt = [0, 0];
    }

    if (P2.warpState === 'out' && t - P2.warpAt >= WARP_OUT_DUR) {
      P2.warpPrevShip = P2.currentShip;
      P2.currentShip = P2.warpNextShip; P2.warpNextShip = null;
      _storeSet('localStorage', 'ph_p2_ship', P2.currentShip);
      P2.warpState = 'in'; P2.warpAt = t;
      for (const c of P2.crewMembers) { if (c.state !== 'fleeing') { c.state = 'fleeing'; c.stateAt = t; c.wpIdx = 0; c.fromX = c.x; c.fromY = c.y; } }
    } else if (P2.warpState === 'in' && t - P2.warpAt >= WARP_IN_DUR) {
      P2.warpState = 'none'; P2.warpPrevShip = null;
    }

    // Warp-out shockwave: permanent velocity impulse as ship passes each entity
    if (P1.warpState === 'out') {
      const _wp = Math.min(1, (t - P1.warpAt) / WARP_OUT_DUR);
      const _p2 = Math.max(0, (_wp - 0.40) / 0.60);
      if (_p2 > 0) {
        const warpFrontY = P1.shipY - _p2 * (H + 300);
        for (const e of P1.entities) {
          if (!e.warpPushed && warpFrontY <= e.y) {
            const lateralDist = e.x - P1.shipX;
            const falloff = Math.exp(-Math.abs(lateralDist) / 160);
            e.vx += Math.sign(lateralDist || 1) * 0.12 * falloff;
            e.vy -= 0.04 * falloff;
            e.warpPushed = true;
          }
        }
      }
    }
    if (twoPlayerMode !== 'off' && P2.warpState === 'out') {
      const _p2wp = Math.max(0, Math.min(1, (t - P2.warpAt) / WARP_OUT_DUR));
      const _p2p2 = Math.max(0, (_p2wp - 0.40) / 0.60);
      if (_p2p2 > 0) {
        const _p2warpFrontY = P2.shipY - _p2p2 * (H + 300);
        for (const e of P2.entities) {
          if (!e.warpPushed && _p2warpFrontY <= e.y) {
            const lateralDist = e.x - P2.shipX;
            const falloff = Math.exp(-Math.abs(lateralDist) / 160);
            e.vx += Math.sign(lateralDist || 1) * 0.12 * falloff;
            e.vy -= 0.04 * falloff;
            e.warpPushed = true;
          }
        }
      }
    }

    // Startup sequence completion
    if (shipPowerState === 'startup' && t - P1.startupAt >= STARTUP_DUR) {
      shipPowerState = 'up';
      P1.launchAt = t;
      if (P1.carrierState === 'present' && (twoPlayerMode === 'off' || (P2.blockingEnabled !== false && P2.startupAt === 0))) {
        P1.carrierState = 'leaving'; P1.carrierLeavingAt = t;
        P1.crewMembers = []; P1.crewNextSpawn = 0; P1.lastFuelAt = 0;
        if (twoPlayerMode !== 'off') { P2.crewMembers = []; P2.crewNextSpawn = 0; P2.lastFuelAt = 0; }
        chainRings.push({ x: P1.shipX, y: P1.shipY, born: t, dur: 380, maxR: 90,
          col1: 'rgba(180,220,255,0.9)', colS: 'rgba(120,180,255,0.7)' });
      }
    }
    // Gun check arm/fire during startup
    if (shipPowerState === 'startup') {
      const sp = (t - P1.startupAt) / STARTUP_DUR;
      if (gunCheckState === 0 && sp >= GUN_CHECK_AT[0]) { gunCheckState = 1; P1.gunCheckFiredAt[0] = t; }
      if (gunCheckState === 1 && sp >= GUN_CHECK_AT[1]) { gunCheckState = 2; P1.gunCheckFiredAt[1] = t; }
    }
    // Powerdown completion - trigger carrier arrival
    if (shipPowerState === 'powerdown' && t - P1.powerdownAt >= POWERDOWN_DUR) {
      shipPowerState = 'down';
      if (P1.carrierState === 'none') {
        P1.carrierState = 'arriving'; P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
        P1.carrierY = H + 240; P1.carrierArrivingAt = t;
      }
    }
    // Also trigger carrier if blocking was detected off via poll (e.g. external Pi-hole toggle)
    if (shipPowerState === 'down' && P1.blockingEnabled === false && P1.carrierState === 'none') {
      P1.carrierState = 'arriving'; P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
      P1.carrierY = H + 240; P1.carrierArrivingAt = t;
    }
    // Timed-block countdown → auto re-enable with startup sequence
    if (P1.blockingEnabled === false && P1.blockingDuration > 0 && shipPowerState === 'down') {
      if (t - P1.blockingOffAt >= P1.blockingDuration) {
        P1.blockingEnabled = true; P1.blockingDuration = 0;
        gunCheckState = 0; P1.gunCheckFiredAt = [0, 0];
        shipPowerState = 'startup'; P1.startupAt = t;
        if (P1.carrierState === 'arriving' && (twoPlayerMode === 'off' || P2.blockingEnabled !== false)) { P1.carrierState = 'leaving'; P1.carrierLeavingAt = t; P1.launchAt = t; }
      }
    }
    // Carrier position animation
    if (P1.carrierState === 'arriving') {
      const cp = Math.min(1, (t - P1.carrierArrivingAt) / CARRIER_ARRIVE_DUR);
      const ease = 1 - Math.pow(1 - cp, 3);
      P1.carrierY = (H + 240) + (P1.carrierRestY - (H + 240)) * ease;
      if (cp >= 1) { P1.carrierState = 'present'; P1.carrierY = P1.carrierRestY; }
    }
    // Guard: carrier must not stay present while ship is up (happens when startup completes before
    // carrier finishes arriving - e.g. rapid remote toggle or returning from a backgrounded tab)
    if (shipPowerState === 'up' && (P1.carrierState === 'present' || P1.carrierState === 'arriving') && (twoPlayerMode === 'off' || (P2.blockingEnabled !== false && P2.startupAt === 0))) {
      P1.carrierState = 'leaving'; P1.carrierLeavingAt = t;
      if (twoPlayerMode === 'off') P1.launchAt = t;
      P1.crewMembers = []; P1.crewNextSpawn = 0; P1.lastFuelAt = 0;
      if (twoPlayerMode !== 'off') { P2.crewMembers = []; P2.crewNextSpawn = 0; P2.lastFuelAt = 0; }
    }
    if (P1.carrierState === 'leaving') {
      const lp = Math.min(1, (t - P1.carrierLeavingAt) / CARRIER_LEAVE_DUR);
      P1.carrierY = P1.carrierRestY + lp * lp * (H + 240 - P1.carrierRestY);
      // Carrier gone -> no ship docked, so no crew should remain. The P2 crew loop
      // is gated on carrierState !== 'none', so any still-fleeing crew would freeze
      // and reappear on the next arrival; force-clear them here as a catch-all.
      if (lp >= 1) { P1.carrierState = 'none'; P1.carrierY = 0; P1.carrierRestY = 0; if (twoPlayerMode !== 'off') { P2.crewMembers = []; P2.crewNextSpawn = 0; P2.lastFuelAt = 0; } }
    }

    // P2 timed-block auto-re-enable
    if (P2.blockingEnabled === false && P2.blockingDuration > 0 && t - P2.blockingOffAt >= P2.blockingDuration) {
      P2.blockingEnabled = true; P2.blockingDuration = 0;
      P2.startupAt = t; P2.gunCheckFiredAt[0] = 0; P2.gunCheckFiredAt[1] = 0;
      if ((twoPlayerMode !== 'off' ? P1.carrierState : P2.carrierState) === 'none') chainRings.push({ x: P2.shipX, y: P2.shipY, born: t, dur: 380, maxR: 90, col1: 'rgba(180,220,255,0.9)', colS: 'rgba(120,180,255,0.7)' });
    }
    // In 2P mode, trigger shared carrier when P2 goes offline (poll-detected or setP2Blocking missed it)
    if (twoPlayerMode !== 'off' && P2.blockingEnabled === false && _p2ShipVisible && P1.carrierState === 'none') {
      P1.carrierState = 'arriving'; P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
      P1.carrierY = H + 240; P1.carrierArrivingAt = t;
    }
    // P2 startup sequence: engine on → weapon check → launch
    if (P2.startupAt > 0 && P2.blockingEnabled === true) {
      const _p2sp = (t - P2.startupAt) / STARTUP_DUR;
      if (P2.gunCheckFiredAt[0] === 0 && _p2sp >= GUN_CHECK_AT[0]) { P2.gunCheckFiredAt[0] = t; }
      if (P2.gunCheckFiredAt[0] > 0 && P2.gunCheckFiredAt[1] === 0 && _p2sp >= GUN_CHECK_AT[1]) { P2.gunCheckFiredAt[1] = t; }
      if (_p2sp >= 1.0) { P2.launchAt = t; P2.startupAt = 0; }
    }

    // ── P2 carrier state tick (1P mode only — in 2P mode P2 shares the main carrier) ───
    if (twoPlayerMode === 'off') {
      if (P2.blockingEnabled === false && _p2ShipVisible && P2.carrierState === 'none') {
        P2.carrierState = 'arriving'; P2.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
        P2.carrierY = H + 240; P2.carrierArrivingAt = t;
      }
      if (P2.blockingEnabled === true && P2.startupAt === 0 && P2.launchAt > 0 && (P2.carrierState === 'present' || P2.carrierState === 'arriving')) {
        P2.carrierState = 'leaving'; P2.carrierLeavingAt = t;
      }
      if (P2.carrierState === 'arriving') {
        const _p2cp = Math.min(1, (t - P2.carrierArrivingAt) / CARRIER_ARRIVE_DUR);
        const _p2ease = 1 - Math.pow(1 - _p2cp, 3);
        P2.carrierY = (H + 240) + (P2.carrierRestY - (H + 240)) * _p2ease;
        if (_p2cp >= 1) { P2.carrierState = 'present'; P2.carrierY = P2.carrierRestY; }
      }
      if (P2.carrierState === 'leaving') {
        const _p2lp = Math.min(1, (t - P2.carrierLeavingAt) / CARRIER_LEAVE_DUR);
        P2.carrierY = P2.carrierRestY + _p2lp * _p2lp * (H + 240 - P2.carrierRestY);
        if (_p2lp >= 1) { P2.carrierState = 'none'; P2.carrierY = 0; P2.carrierRestY = 0; }
      }
    }
    _sfxWatch(t);

    if (settingsBtnEl) {
      const _startupPhase = shipPowerState === 'startup' ? (t - P1.startupAt) / STARTUP_DUR : -1;
      // Auto-hide slide + warp shake are applied to the button as a transform in
      // render() (below), locked to the canvas HUD. Here we only fade it out for
      // power-up/down transitions.
      const _btnHide = twoPlayerMode === 'off' && (shipPowerState === 'powerdown' || (_startupPhase >= 0 && _startupPhase <= 0.72));
      settingsBtnEl.style.transition = _btnHide ? 'opacity 100ms ease' : '';
      settingsBtnEl.style.opacity = _btnHide ? '0' : '';
      settingsBtnEl.style.pointerEvents = _btnHide ? 'none' : '';
      if (_btnHide) {
        // Close the canvas menu but leave menu-open class so the button fades out as-is
        // (removing it would trigger the X→burger span animation while fading, visible to the user)
        if (settingsMenuOpen) settingsMenuOpen = false;
      } else if (!settingsMenuOpen) {
        // Snap the button state clean while opacity is still 0; the class removal is invisible
        settingsBtnEl.classList.remove('menu-open');
      }
    }

    if (offscreen) return;
    try {
      render(t);
    } catch (e) {
      console.error('Render error, resetting canvas context:', e);
      // Reassigning canvas.width resets the entire 2D context state (transform, clip,
      // save stack) so a dirty ctx from a mid-render throw can't corrupt future frames.
      canvas.width = canvas.width;
      // The reset above also clears the device-pixel transform; restore it.
      ctx.setTransform(_dpr, 0, 0, _dpr, 0, 0);
    }

  }

  const _phIcon = new Image();
  if (PROVIDER_ICON) _phIcon.src = PROVIDER_ICON;
  const _p2Icon = P2_PROVIDER_ICON === PROVIDER_ICON ? _phIcon : new Image();
  if (_p2Icon !== _phIcon && P2_PROVIDER_ICON) _p2Icon.src = P2_PROVIDER_ICON;

  const _SHIP_CONFIGS = Ships.configs();
  // Ships saved in the hangar fly without a reload.
  Ships.onChange(() => {
    Object.assign(_SHIP_CONFIGS, Ships.configs()); Object.assign(SHIP_QUOTES, Ships.quotes());
    P1.shipQuoteDeck = []; P2.shipQuoteDeck = [];
    _leaveRemovedShip(P1, P2, 'ph_ship', 'protector', 'falcon');
    _leaveRemovedShip(P2, P1, 'ph_p2_ship', 'falcon', 'protector');
  });
  // Nobody keeps flying a ship that's gone from the hangar: they warp to a stock one, or just switch
  // when a warp can't play (docked, powered down, or no second player on screen).
  function _leaveRemovedShip(P, other, key, first, second) {
    const leaving = P.warpState === 'out';
    if (Ships.get(leaving ? P.warpNextShip : P.currentShip)) return;
    const stored = _storeGet('localStorage', key);
    if (!leaving && stored !== P.currentShip && Ships.get(stored)) { P.currentShip = stored; return; }   // same ship, new id
    const next = twoPlayerMode !== 'off' && (other.currentShip === first || other.warpNextShip === first) ? second : first;
    if (leaving) { P.warpNextShip = next; return; }
    _flyOrSwitch(P, next);
  }
  function _flyOrSwitch(P, next) {
    if (P.warpState === 'out') { P.warpNextShip = next; return; }
    const onScreen = P === P1 ? shipPowerState === 'up' : twoPlayerMode !== 'off' && _p2ShipVisible;
    if (onScreen && P.blockingEnabled === true && P.warpState === 'none') { initWarpOut(P, next); return; }
    P.currentShip = next; _storeSet('localStorage', P === P1 ? 'ph_ship' : 'ph_p2_ship', next);
  }

  // ── Render ────────────────────────────────────────────────────────
  // Hand the strip its immutables once; the rest arrives per frame in draw().
  HUD.init({
    AUTOHIDE_MS, BG_MODE_LABELS, BG_MODE_ORDER, DISABLE_OPTIONS, P2_DISABLE_OPTIONS,
    HUD_FADE_DUR, HUD_SLIDE_DUR, POWERDOWN_DUR, PROVIDER, P2_PROVIDER,
    PROVIDER_ICON_ASPECT, PROVIDER_ICON_GRID, PROVIDER_NAME, PROVIDER_TOGGLE_LABEL,
    P2_PROVIDER_ICON_ASPECT, P2_PROVIDER_ICON_GRID, P2_PROVIDER_NAME, P2_PROVIDER_TOGGLE_LABEL: _M2.toggle, _p2Icon,
    SKY_PRESET_LABELS, SKY_PRESET_ORDER, STARTUP_DUR,
    _phIcon, bgImageAvailable, settingsBtnEl, P1, P2,
  });

  function render(t) {
    ctx.clearRect(0, 0, W, H);

    // Screen shake - decaying oscillation on warp-out blast
    const shakeAge = t - shakeAt;
    let shakeOn = false;
    let shakeSx = 0, shakeSy = 0;
    if (shakeAge < shakeDur) {
      const decay = 1 - shakeAge / shakeDur;
      shakeSx = Math.sin(shakeAge * 0.072) * shakeAmp * decay;
      shakeSy = Math.cos(shakeAge * 0.055) * shakeAmp * 0.6 * decay;
      ctx.save();
      ctx.translate(shakeSx, shakeSy);
      shakeOn = true;
    }

    // Debris - sparse drifting wreckage, fades over 8-13 s
    for (const d of debris) {
      const prog = (t - d.born) / d.dur;
      const a = prog < 0.65 ? 0.28 : 0.28 * (1 - (prog - 0.65) / 0.35);
      ctx.fillStyle = `rgba(${d.col},${a.toFixed(3)})`;
      ctx.fillRect(Math.round(d.x), Math.round(d.y), d.sz, d.sz);
    }

    // End shake translate - entities get warp-blast distortion instead of shaking
    if (shakeOn) { ctx.restore(); shakeOn = false; }


    // Ship-position-based warp distortion: Gaussian bell centered on ship's current Y
    let warpFrontY = null;
    if (P1.warpState === 'out') {
      const _wp = Math.max(0, Math.min(1, (t - P1.warpAt) / WARP_OUT_DUR));
      const _p2 = Math.max(0, (_wp - 0.40) / 0.60);
      if (_p2 > 0) warpFrontY = P1.shipY - _p2 * (H + 300);
    }

    // Bay trapdoor: two panels slide in/out at a ship's carrier bay during ship swaps
    const _drawTrapDoor = (shName, isClosing, p, _cx, _cy) => {
      const _bi = CARRIER_SHIP_ORDER.indexOf(shName);
      if (_bi < 0) return;
      const _bx = _cx + CARRIER_BAY_DX[_bi];
      const _by = _cy + CARRIER_BAY_DY[_bi];
      const _ep = isClosing ? p : 1 - p;  // 0 = open, 1 = closed
      const hw = 38, ph = 28;
      const _lx = _bx - hw * (2 - _ep);   // left panel left edge
      const _rx = _bx + hw * (1 - _ep);   // right panel left edge
      ctx.save();
      ctx.fillStyle = 'rgba(8, 28, 105, 1)';
      ctx.fillRect(_lx, _by - ph, hw, ph * 2);
      ctx.fillRect(_rx, _by - ph, hw, ph * 2);
      const _gA = Math.min(1, _ep * 2.5);
      ctx.shadowColor = 'rgba(145, 210, 255, 1)';
      ctx.shadowBlur = 16;
      ctx.fillStyle = `rgba(220, 248, 255, ${_gA.toFixed(2)})`;
      ctx.fillRect(_lx + hw - 1, _by - ph, 3, ph * 2);
      ctx.fillRect(_rx, _by - ph, 3, ph * 2);
      ctx.shadowBlur = 0;
      if (_ep > 0.60) {
        const _fa = (_ep - 0.60) / 0.40;
        ctx.fillStyle = `rgba(200, 242, 255, ${(_fa * 0.90).toFixed(2)})`;
        ctx.fillRect(_bx - hw, _by - ph, hw * 2, ph * 2);
      }
      ctx.restore();
    };

    // ── Carrier ship ──────────────────────────────────────────────────────
    if (P1.carrierState !== 'none') {
      const ccx = Math.round(P1._carrierSmoothX);
      const ccy = Math.round(P1.carrierY);
      const _cFade = P1.carrierState === 'arriving'
        ? Math.min(1, (t - P1.carrierArrivingAt) / 700)
        : P1.carrierState === 'leaving'
        ? Math.max(0, 1 - (t - P1.carrierLeavingAt) / 550)
        : 1;
      ctx.save();
      ctx.globalAlpha = _cFade;
      { // Interior fill - subtle sci-fi deck surface (drawn before hull so hull is on top)
        const _iOx = Math.round(ccx - 75 * CARRIER_PX / 2) + 2 * CARRIER_PX;
        const _iOy = Math.round(ccy - CARRIER_BMP.length * CARRIER_PX / 2) + 1 * CARRIER_PX;
        ctx.fillStyle = 'rgba(25, 65, 140, 0.07)';
        ctx.fillRect(_iOx, _iOy, 71 * CARRIER_PX, (CARRIER_BMP.length - 2) * CARRIER_PX);
      }
      drawBmp(ctx, CARRIER_BMP, ccx, ccy, 'rgba(130,145,170,0.88)', 'rgba(100,120,160,0.28)', CARRIER_PX);
      for (let li = 0; li < CARRIER_LIGHT_OFFSETS.length; li++) {
        const lo = CARRIER_LIGHT_OFFSETS[li];
        const lx = ccx + lo.dx, ly = ccy + lo.dy;
        const brightness = 0.35 + 0.65 * (0.5 + 0.5 * Math.sin(t * 0.003 + li * 0.47));
        ctx.fillStyle = `rgba(255,155,30,${brightness.toFixed(3)})`;
        ctx.shadowColor = 'rgba(255,120,10,0.9)'; ctx.shadowBlur = 12;
        ctx.fillRect(lx - 2, ly - 2, 5, 5);
      }
      ctx.shadowBlur = 0;
      // Ground crew - emerge from top-centre hatch when blocking off 30s+
      {
        const _hatchX = ccx;
        const _hatchY = ccy - 111;  // under island structure (bitmap row 1, 40-row carrier)
        const _topRail = ccy - 90;  // above row 1 ships (top safe corridor)
        const _midCY   = ccy +   6; // between ship rows (mid safe corridor)
        const _botRail = ccy + 102; // below row 2 ships (bottom safe corridor)
        // Gap X offsets from ccx for routing fuel crew to each ship bay (between column pairs)
        const _gapDXs = [-90, 0, 90, 90, -90, 0, 90];

        const _crewEligible = P1.carrierState === 'present' && shipPowerState === 'down'
            && P1.blockingEnabled === false && t - P1.blockingOffSince >= 30000;

        // Build a ship-avoiding flee path using per-crew fleeX/fleeViaY safe corridor
        const _makeFleePath = c => {
          const fx = c.fleeX;
          const fy = c.fleeViaY;
          const pts = [];
          if (c.y <= fy) {
            if (Math.abs(c.x - _hatchX) > 6) pts.push({ x: _hatchX, y: c.y });
            pts.push({ x: _hatchX, y: _hatchY });
          } else {
            if (Math.abs(c.x - fx) > 10) pts.push({ x: fx, y: c.y });
            pts.push({ x: fx, y: fy });
            if (Math.abs(fx - _hatchX) > 6) pts.push({ x: _hatchX, y: fy });
            pts.push({ x: _hatchX, y: _hatchY });
          }
          return pts;
        };

        if (shipPowerState === 'startup') {
          for (const c of P1.crewMembers) {
            if (c.state !== 'fleeing') {
              c.state = 'fleeing'; c.stateAt = t; c.wpIdx = 0;
              c.fromX = c.x; c.fromY = c.y;
              c.returnPath = _makeFleePath(c); c.fleepathReady = true;
            }
          }
        }
        // Crew set fleeing from outside the render block (e.g. warp) need fresh flee path
        for (const c of P1.crewMembers) {
          if (c.state === 'fleeing' && !c.fleepathReady) {
            c.fromX = c.x; c.fromY = c.y;
            c.returnPath = _makeFleePath(c); c.fleepathReady = true;
          }
        }

        // Waypoint movement - all movement states use waypoint lists
        for (const c of P1.crewMembers) {
          const _dt = (t - c.stateAt) / 1000;
          if (c.state === 'walking' || c.state === 'returning' || c.state === 'fleeing') {
            const _path = (c.state === 'walking') ? c.waypoints : c.returnPath;
            const _speed = c.state === 'fleeing' ? 85 : 28;
            if (c.wpIdx >= _path.length) {
              if (c.state === 'walking') { c.state = 'at_post'; c.stateAt = t; }
              continue;
            }
            const _wp = _path[c.wpIdx];
            const _dist = Math.hypot(_wp.x - c.fromX, _wp.y - c.fromY);
            const _p = _dist > 0 ? Math.min(1, _dt * _speed / _dist) : 1;
            c.x = c.fromX + (_wp.x - c.fromX) * _p;
            c.y = c.fromY + (_wp.y - c.fromY) * _p;
            if (_p >= 1) {
              c.x = _wp.x; c.y = _wp.y; c.wpIdx++;
              c.fromX = c.x; c.fromY = c.y; c.stateAt = t;
              if (c.wpIdx >= _path.length && c.state === 'walking') {
                c.state = 'at_post'; c.stateAt = t;
              }
            }
          } else if (c.state === 'at_post') {
            if (t - c.stateAt >= c.lifetime) {
              c.state = 'returning'; c.stateAt = t; c.wpIdx = 0;
              c.fromX = c.x; c.fromY = c.y;
              if (c.type === 'fuel') P1.lastFuelAt = t;
            }
          }
        }

        P1.crewMembers = P1.crewMembers.filter(c =>
          (c.state !== 'returning' && c.state !== 'fleeing') ||
          Math.hypot(c.x - _hatchX, c.y - _hatchY) > 5
        );

        // Spawn crew to service the active ship (skip if ship has no carrier bay yet)
        if (_crewEligible && t > P1.crewNextSpawn && P1.crewMembers.length < 3 &&
            CARRIER_SHIP_ORDER.indexOf(P1.currentShip) >= 0) {
          const _hasFuel = P1.crewMembers.some(c => c.type === 'fuel');
          const _fuelOk = !_hasFuel && t - P1.lastFuelAt >= 300000;
          const _firstCrew = P1.crewMembers.length === 0 && P1.lastFuelAt === 0;
          const _type = (_firstCrew || _fuelOk) && !_hasFuel
            ? 'fuel'
            : ['inspect', 'signal', 'repair', 'idle'][Math.floor(Math.random() * 4)];
          const _shipIdx = CARRIER_SHIP_ORDER.indexOf(P1.currentShip);
          const _bayX = ccx + CARRIER_BAY_DX[_shipIdx];
          const _bayDY = CARRIER_BAY_DY[_shipIdx];
          const _gapX = ccx + _gapDXs[_shipIdx];
          const _isRow1 = _bayDY < 0;
          const _rowTopCY = _isRow1 ? _topRail : _midCY;
          const _bumpX = ccx + CARRIER_BUMP_DX[_shipIdx];
          const _bumpY = ccy + CARRIER_BUMP_DY[_shipIdx];
          const _isSideBump = _isRow1; // row 1 ships fuel from port/starboard side bumps

          let _waypoints, _returnPath, _fleeX, _fleeViaY;
          if (_type === 'fuel') {
            const _shipBackY = ccy + _bayDY + Math.ceil(bmpH(_SHIP_CONFIGS[P1.currentShip].bmp) * PX / 2) + Ships.bayDy(P1.currentShip);
            if (_isSideBump) {
              _fleeX = _gapX; _fleeViaY = _topRail;
              _waypoints = [
                { x: _hatchX, y: _topRail },        // step into top corridor
                { x: _gapX,   y: _topRail },        // slide to gap column
                { x: _gapX,   y: _bumpY },          // descend in gap to bump level
                { x: _bumpX,  y: _bumpY },          // walk to fuel port
                { x: _bayX,   y: _shipBackY },       // park under ship bottom edge
              ];
              _returnPath = [
                { x: _bumpX,  y: _bumpY },          // step back from ship
                { x: _gapX,   y: _bumpY },          // walk back toward gap column
                { x: _gapX,   y: _topRail },        // climb to top corridor
                { x: _hatchX, y: _topRail },        // slide to hatch column
                { x: _hatchX, y: _hatchY },         // return to hatch
              ];
            } else {
              _fleeX = _gapX; _fleeViaY = _midCY;
              _waypoints = [
                { x: _hatchX, y: _midCY },      // descend to mid corridor
                { x: _gapX,   y: _midCY },      // slide to gap lane
                { x: _gapX,   y: _botRail },    // drop to bottom rail
                { x: _bumpX,  y: _bumpY - 4 }, // approach bottom bump
                { x: _bayX,   y: _shipBackY },  // walk hose up to ship back
              ];
              _returnPath = [
                { x: _bumpX,  y: _bumpY - 4 }, // walk hose back to bump
                { x: _gapX,   y: _botRail },    // slide to gap lane
                { x: _gapX,   y: _midCY },      // climb through gap to mid corridor
                { x: _hatchX, y: _midCY },      // slide to hatch column
                { x: _hatchX, y: _hatchY },     // return to hatch
              ];
            }
          } else {
            const _takenSpots = P1.crewMembers
              .filter(c => c.type !== 'fuel' && c.waypoints)
              .map(c => c.waypoints[c.waypoints.length - 1]);
            if (Math.random() < 0.4) {
              // Work alongside the ship in the gap lane
              _fleeX = _gapX; _fleeViaY = _rowTopCY;
              let _sideY, _sa = 0;
              do {
                _sideY = ccy + _bayDY + Math.round((Math.random() - 0.5) * 48);
                _sa++;
              } while (_sa < 20 && _takenSpots.some(s => Math.abs(s.x - _gapX) < 5 && Math.abs(s.y - _sideY) < 14));
              _waypoints = [
                { x: _hatchX, y: _rowTopCY },
                { x: _gapX,   y: _rowTopCY },
                { x: _gapX,   y: _sideY },
              ];
              _returnPath = [
                { x: _gapX,   y: _rowTopCY },
                { x: _hatchX, y: _rowTopCY },
                { x: _hatchX, y: _hatchY },
              ];
            } else {
              // Work in the corridor at the active ship's row level
              _fleeX = _hatchX; _fleeViaY = _rowTopCY;
              let _workX, _attempts = 0;
              do {
                _workX = _bayX + Math.round((Math.random() - 0.5) * 40);
                _attempts++;
              } while (_attempts < 20 && _takenSpots.some(s => Math.abs(s.y - _rowTopCY) < 5 && Math.abs(s.x - _workX) < 14));
              _waypoints = [
                { x: _hatchX, y: _rowTopCY },
                { x: _workX,  y: _rowTopCY },
              ];
              _returnPath = [
                { x: _hatchX, y: _rowTopCY },
                { x: _hatchX, y: _hatchY },
              ];
            }
          }

          P1.crewMembers.push({
            type: _type, x: _hatchX, y: _hatchY, fromX: _hatchX, fromY: _hatchY,
            state: 'walking', stateAt: t, wpIdx: 0,
            waypoints: _waypoints, returnPath: _returnPath,
            bumpX: _bumpX, bumpY: _bumpY, fleeX: _fleeX, fleeViaY: _fleeViaY,
            hoseFwdWpIdx: _waypoints.length - 1,
            spawnedAt: t, lifetime: 18000 + Math.random() * 14000,
          });
          P1.crewNextSpawn = t + 5000 + Math.random() * 8000;
        }

        // Draw crew
        for (const c of P1.crewMembers) {
          const _distToHatch = Math.hypot(c.x - _hatchX, c.y - _hatchY);
          const _a = Math.min(1, (t - c.spawnedAt) / 400) * Math.min(1, _distToHatch / 16);
          if (_a < 0.01) continue;
          ctx.save();
          ctx.globalAlpha *= _a;
          const _dx = Math.round(c.x), _dy = Math.round(c.y);
          const _col = c.type === 'fuel'    ? 'rgba(240,175,70,0.95)'
                     : c.type === 'inspect' ? 'rgba(120,195,255,0.95)'
                     : c.type === 'repair'  ? 'rgba(255,140,80,0.95)'
                     : c.type === 'idle'    ? 'rgba(180,200,180,0.85)'
                     :                        'rgba(255,225,70,0.95)';

          // Fuel hose - extends as he walks to ship, retracts as he returns
          if (c.type === 'fuel' && (
              c.state === 'at_post' ||
              (c.state === 'walking'   && c.wpIdx === c.hoseFwdWpIdx) ||
              (c.state === 'returning' && c.wpIdx === 0)
          )) {
            ctx.strokeStyle = `rgba(255,160,40,${(0.7 + 0.2 * Math.sin(t * 0.005)).toFixed(2)})`;
            ctx.lineWidth = 0.3;
            ctx.beginPath();
            ctx.moveTo(_dx, _dy + 4);
            ctx.quadraticCurveTo((_dx + c.bumpX) / 2 + 7, (_dy + 4 + c.bumpY) / 2, c.bumpX, c.bumpY);
            ctx.stroke();
          }

          if (c.state === 'at_post') {
            if (c.type === 'fuel') {
              const _by = _dy + Math.round(Math.sin(t * 0.0025) * 1);
              drawBmp(ctx, Math.floor(t / 1100) % 2 === 0 ? CREW_CROUCH : CREW_STAND_A, _dx, _by, _col, null, CREW_PX);
            } else if (c.type === 'inspect') {
              const _raised = Math.sin(t * 0.0014) > 0.55;
              drawBmp(ctx, _raised ? CREW_REACH : CREW_STAND_A, _dx, _dy, _col, null, CREW_PX);
              if (_raised) {
                ctx.fillStyle = 'rgba(190,235,255,0.6)';
                ctx.shadowColor = 'rgba(80,190,255,0.5)'; ctx.shadowBlur = 3;
                ctx.fillRect(_dx + 3, _dy - 5, 2, 4); ctx.shadowBlur = 0;
              }
            } else if (c.type === 'repair') {
              drawBmp(ctx, CREW_CROUCH, _dx, _dy, _col, null, CREW_PX);
              if (Math.sin(t * 0.007) > 0.85) {
                ctx.fillStyle = 'rgba(255,220,80,0.9)';
                ctx.shadowColor = 'rgba(255,200,40,0.8)'; ctx.shadowBlur = 5;
                ctx.fillRect(_dx + 2, _dy - 3, 2, 2); ctx.shadowBlur = 0;
              }
            } else if (c.type === 'idle') {
              drawBmp(ctx, Math.floor(t / 2200) % 2 === 0 ? CREW_STAND_A : CREW_STAND_B, _dx, _dy, _col, null, CREW_PX);
            } else {
              drawBmp(ctx, Math.floor(t / 700) % 2 === 0 ? CREW_REACH : CREW_STAND_A, _dx, _dy, _col, null, CREW_PX);
            }
          } else {
            const _rate = c.state === 'fleeing' ? 110 : 260;
            drawBmp(ctx, Math.floor(t / _rate) % 2 === 0 ? CREW_STAND_A : CREW_STAND_B, _dx, _dy, _col, null, CREW_PX);
          }
          ctx.restore();
        }
      }
      // Ground crew for P2 ship on shared carrier (2P mode)
      if (twoPlayerMode !== 'off') {
        const _p2HatchX = ccx, _p2HatchY = ccy - 111;
        const _p2TopRail = ccy - 90, _p2MidCY = ccy + 6, _p2BotRail = ccy + 102;
        const _p2GapDXs = [-90, 0, 90, 90, -90, 0, 90];
        const _p2CrewEligible = P1.carrierState === 'present' && P2.blockingEnabled === false && t - P2.blockingOffSince >= 30000;
        const _p2MakeFleePath = c => {
          const fx = c.fleeX, fy = c.fleeViaY, pts = [];
          if (c.y <= fy) {
            if (Math.abs(c.x - _p2HatchX) > 6) pts.push({ x: _p2HatchX, y: c.y });
            pts.push({ x: _p2HatchX, y: _p2HatchY });
          } else {
            if (Math.abs(c.x - fx) > 10) pts.push({ x: fx, y: c.y });
            pts.push({ x: fx, y: fy });
            if (Math.abs(fx - _p2HatchX) > 6) pts.push({ x: _p2HatchX, y: fy });
            pts.push({ x: _p2HatchX, y: _p2HatchY });
          }
          return pts;
        };
        if (P2.startupAt > 0) {
          for (const c of P2.crewMembers) {
            if (c.state !== 'fleeing') { c.state = 'fleeing'; c.stateAt = t; c.wpIdx = 0; c.fromX = c.x; c.fromY = c.y; c.returnPath = _p2MakeFleePath(c); c.fleepathReady = true; }
          }
        }
        for (const c of P2.crewMembers) {
          if (c.state === 'fleeing' && !c.fleepathReady) { c.fromX = c.x; c.fromY = c.y; c.returnPath = _p2MakeFleePath(c); c.fleepathReady = true; }
        }
        for (const c of P2.crewMembers) {
          const _dt = (t - c.stateAt) / 1000;
          if (c.state === 'walking' || c.state === 'returning' || c.state === 'fleeing') {
            const _path = c.state === 'walking' ? c.waypoints : c.returnPath;
            const _speed = c.state === 'fleeing' ? 85 : 28;
            if (c.wpIdx >= _path.length) { if (c.state === 'walking') { c.state = 'at_post'; c.stateAt = t; } continue; }
            const _wp = _path[c.wpIdx];
            const _dist = Math.hypot(_wp.x - c.fromX, _wp.y - c.fromY);
            const _p = _dist > 0 ? Math.min(1, _dt * _speed / _dist) : 1;
            c.x = c.fromX + (_wp.x - c.fromX) * _p; c.y = c.fromY + (_wp.y - c.fromY) * _p;
            if (_p >= 1) { c.x = _wp.x; c.y = _wp.y; c.wpIdx++; c.fromX = c.x; c.fromY = c.y; c.stateAt = t; if (c.wpIdx >= _path.length && c.state === 'walking') { c.state = 'at_post'; c.stateAt = t; } }
          } else if (c.state === 'at_post') {
            if (t - c.stateAt >= c.lifetime) { c.state = 'returning'; c.stateAt = t; c.wpIdx = 0; c.fromX = c.x; c.fromY = c.y; if (c.type === 'fuel') P2.lastFuelAt = t; }
          }
        }
        P2.crewMembers = P2.crewMembers.filter(c => (c.state !== 'returning' && c.state !== 'fleeing') || Math.hypot(c.x - _p2HatchX, c.y - _p2HatchY) > 5);
        if (_p2CrewEligible && t > P2.crewNextSpawn && P2.crewMembers.length < 3 && CARRIER_SHIP_ORDER.indexOf(P2.currentShip) >= 0) {
          const _hasFuel = P2.crewMembers.some(c => c.type === 'fuel');
          const _fuelOk = !_hasFuel && t - P2.lastFuelAt >= 300000;
          const _firstCrew = P2.crewMembers.length === 0 && P2.lastFuelAt === 0;
          const _type = (_firstCrew || _fuelOk) && !_hasFuel ? 'fuel' : ['inspect', 'signal', 'repair', 'idle'][Math.floor(Math.random() * 4)];
          const _p2SI = CARRIER_SHIP_ORDER.indexOf(P2.currentShip);
          const _p2BayX = ccx + CARRIER_BAY_DX[_p2SI], _p2BayDY = CARRIER_BAY_DY[_p2SI];
          const _p2GapX = ccx + _p2GapDXs[_p2SI], _p2IsRow1 = _p2BayDY < 0;
          const _p2RowTopCY = _p2IsRow1 ? _p2TopRail : _p2MidCY;
          const _p2BumpX = ccx + CARRIER_BUMP_DX[_p2SI], _p2BumpY = ccy + CARRIER_BUMP_DY[_p2SI];
          let _p2Wp, _p2Ret, _p2FleeX, _p2FleeViaY;
          if (_type === 'fuel') {
            const _p2ShipBackY = ccy + _p2BayDY + Math.ceil(bmpH(_SHIP_CONFIGS[P2.currentShip].bmp) * PX / 2) + Ships.bayDy(P2.currentShip);
            if (_p2IsRow1) {
              _p2FleeX = _p2GapX; _p2FleeViaY = _p2TopRail;
              _p2Wp  = [{ x: _p2HatchX, y: _p2TopRail }, { x: _p2GapX, y: _p2TopRail }, { x: _p2GapX, y: _p2BumpY }, { x: _p2BumpX, y: _p2BumpY }, { x: _p2BayX, y: _p2ShipBackY }];
              _p2Ret = [{ x: _p2BumpX, y: _p2BumpY }, { x: _p2GapX, y: _p2BumpY }, { x: _p2GapX, y: _p2TopRail }, { x: _p2HatchX, y: _p2TopRail }, { x: _p2HatchX, y: _p2HatchY }];
            } else {
              _p2FleeX = _p2GapX; _p2FleeViaY = _p2MidCY;
              _p2Wp  = [{ x: _p2HatchX, y: _p2MidCY }, { x: _p2GapX, y: _p2MidCY }, { x: _p2GapX, y: _p2BotRail }, { x: _p2BumpX, y: _p2BumpY - 4 }, { x: _p2BayX, y: _p2ShipBackY }];
              _p2Ret = [{ x: _p2BumpX, y: _p2BumpY - 4 }, { x: _p2GapX, y: _p2BotRail }, { x: _p2GapX, y: _p2MidCY }, { x: _p2HatchX, y: _p2MidCY }, { x: _p2HatchX, y: _p2HatchY }];
            }
          } else {
            const _taken = P2.crewMembers.filter(c => c.type !== 'fuel' && c.waypoints).map(c => c.waypoints[c.waypoints.length - 1]);
            if (Math.random() < 0.4) {
              _p2FleeX = _p2GapX; _p2FleeViaY = _p2RowTopCY;
              let _sy, _sa = 0; do { _sy = ccy + _p2BayDY + Math.round((Math.random() - 0.5) * 48); _sa++; } while (_sa < 20 && _taken.some(s => Math.abs(s.x - _p2GapX) < 5 && Math.abs(s.y - _sy) < 14));
              _p2Wp  = [{ x: _p2HatchX, y: _p2RowTopCY }, { x: _p2GapX, y: _p2RowTopCY }, { x: _p2GapX, y: _sy }];
              _p2Ret = [{ x: _p2GapX, y: _p2RowTopCY }, { x: _p2HatchX, y: _p2RowTopCY }, { x: _p2HatchX, y: _p2HatchY }];
            } else {
              _p2FleeX = _p2HatchX; _p2FleeViaY = _p2RowTopCY;
              let _wx, _wa = 0; do { _wx = _p2BayX + Math.round((Math.random() - 0.5) * 40); _wa++; } while (_wa < 20 && _taken.some(s => Math.abs(s.y - _p2RowTopCY) < 5 && Math.abs(s.x - _wx) < 14));
              _p2Wp  = [{ x: _p2HatchX, y: _p2RowTopCY }, { x: _wx, y: _p2RowTopCY }];
              _p2Ret = [{ x: _p2HatchX, y: _p2RowTopCY }, { x: _p2HatchX, y: _p2HatchY }];
            }
          }
          P2.crewMembers.push({ type: _type, x: _p2HatchX, y: _p2HatchY, fromX: _p2HatchX, fromY: _p2HatchY, state: 'walking', stateAt: t, wpIdx: 0, waypoints: _p2Wp, returnPath: _p2Ret, bumpX: _p2BumpX, bumpY: _p2BumpY, fleeX: _p2FleeX, fleeViaY: _p2FleeViaY, hoseFwdWpIdx: _p2Wp.length - 1, spawnedAt: t, lifetime: 18000 + Math.random() * 14000 });
          P2.crewNextSpawn = t + 5000 + Math.random() * 8000;
        }
        for (const c of P2.crewMembers) {
          const _distToHatch = Math.hypot(c.x - _p2HatchX, c.y - _p2HatchY);
          const _a = Math.min(1, (t - c.spawnedAt) / 400) * Math.min(1, _distToHatch / 16);
          if (_a < 0.01) continue;
          ctx.save(); ctx.globalAlpha *= _a;
          const _dx = Math.round(c.x), _dy = Math.round(c.y);
          const _col = c.type === 'fuel' ? 'rgba(240,175,70,0.95)' : c.type === 'inspect' ? 'rgba(120,195,255,0.95)' : c.type === 'repair' ? 'rgba(255,140,80,0.95)' : c.type === 'idle' ? 'rgba(180,200,180,0.85)' : 'rgba(255,225,70,0.95)';
          if (c.type === 'fuel' && (c.state === 'at_post' || (c.state === 'walking' && c.wpIdx === c.hoseFwdWpIdx) || (c.state === 'returning' && c.wpIdx === 0))) {
            ctx.strokeStyle = `rgba(255,160,40,${(0.7 + 0.2 * Math.sin(t * 0.005)).toFixed(2)})`; ctx.lineWidth = 0.3;
            ctx.beginPath(); ctx.moveTo(_dx, _dy + 4); ctx.quadraticCurveTo((_dx + c.bumpX) / 2 + 7, (_dy + 4 + c.bumpY) / 2, c.bumpX, c.bumpY); ctx.stroke();
          }
          if (c.state === 'at_post') {
            if (c.type === 'fuel') { const _by = _dy + Math.round(Math.sin(t * 0.0025) * 1); drawBmp(ctx, Math.floor(t / 1100) % 2 === 0 ? CREW_CROUCH : CREW_STAND_A, _dx, _by, _col, null, CREW_PX);
            } else if (c.type === 'inspect') { const _raised = Math.sin(t * 0.0014) > 0.55; drawBmp(ctx, _raised ? CREW_REACH : CREW_STAND_A, _dx, _dy, _col, null, CREW_PX); if (_raised) { ctx.fillStyle = 'rgba(190,235,255,0.6)'; ctx.shadowColor = 'rgba(80,190,255,0.5)'; ctx.shadowBlur = 3; ctx.fillRect(_dx + 3, _dy - 5, 2, 4); ctx.shadowBlur = 0; }
            } else if (c.type === 'repair') { drawBmp(ctx, CREW_CROUCH, _dx, _dy, _col, null, CREW_PX); if (Math.sin(t * 0.007) > 0.85) { ctx.fillStyle = 'rgba(255,220,80,0.9)'; ctx.shadowColor = 'rgba(255,200,40,0.8)'; ctx.shadowBlur = 5; ctx.fillRect(_dx + 2, _dy - 3, 2, 2); ctx.shadowBlur = 0; }
            } else if (c.type === 'idle') { drawBmp(ctx, Math.floor(t / 2200) % 2 === 0 ? CREW_STAND_A : CREW_STAND_B, _dx, _dy, _col, null, CREW_PX);
            } else { drawBmp(ctx, Math.floor(t / 700) % 2 === 0 ? CREW_REACH : CREW_STAND_A, _dx, _dy, _col, null, CREW_PX); }
          } else { const _rate = c.state === 'fleeing' ? 110 : 260; drawBmp(ctx, Math.floor(t / _rate) % 2 === 0 ? CREW_STAND_A : CREW_STAND_B, _dx, _dy, _col, null, CREW_PX); }
          ctx.restore();
        }
      }
      // Redraw hatch structure rows on top of crew so crew appears behind it
      drawBmp(ctx, CARRIER_BMP.slice(1, 3), ccx, ccy - 108, 'rgba(130,145,170,0.88)', 'rgba(100,120,160,0.28)', CARRIER_PX);
      // Inactive ships drawn after crew so crew always appears underneath parked ships
      for (let bi = 0; bi < CARRIER_SHIP_ORDER.length; bi++) {
        const bShip = CARRIER_SHIP_ORDER[bi];
        if (bShip === P1.currentShip || (twoPlayerMode !== 'off' && bShip === P2.currentShip)) continue;
        const bx = ccx + CARRIER_BAY_DX[bi];
        const by = ccy + CARRIER_BAY_DY[bi];
        drawBmp(ctx, _SHIP_CONFIGS[bShip].bmp, bx, by, _SHIP_CONFIGS[bShip].dimColor, null, PX);
      }
      // Bay trapdoor effects for P1 ship swap
      if (P1.warpState === 'out' && P1.warpNextShip !== null) { _drawTrapDoor(P1.warpNextShip, true, Math.min(1, (t - P1.warpAt) / (WARP_OUT_DUR * 0.50)), ccx, ccy); }
      if (P1.warpState === 'in' && P1.warpPrevShip !== null) { _drawTrapDoor(P1.warpPrevShip, false, Math.min(1, (t - P1.warpAt) / (WARP_IN_DUR * 0.45)), ccx, ccy); }
      // Bay trapdoor effects for P2 ship swap (shared carrier in 2P mode)
      if (twoPlayerMode !== 'off') {
        if (P2.warpState === 'out' && P2.warpNextShip !== null) { _drawTrapDoor(P2.warpNextShip, true, Math.min(1, (t - P2.warpAt) / (WARP_OUT_DUR * 0.50)), ccx, ccy); }
        if (P2.warpState === 'in' && P2.warpPrevShip !== null) { _drawTrapDoor(P2.warpPrevShip, false, Math.min(1, (t - P2.warpAt) / (WARP_IN_DUR * 0.45)), ccx, ccy); }
      }

      // Carrier propulsion jets
      const _jft = t * 0.005;
      const _cHalfH = CARRIER_BMP.length * CARRIER_PX / 2;
      const _jXOffs = [-155, -55, 55, 155];
      if (P1.carrierState === 'arriving') {
        const _cp = Math.min(1, (t - P1.carrierArrivingAt) / CARRIER_ARRIVE_DUR);
        const _js = (1 - _cp * 0.65) * 0.3;
        const _jBase = ccy + _cHalfH;
        for (const jdx of _jXOffs) drawEngineFlare(ccx + jdx, _jBase, _jft, _js, _js * 1.6);
      } else if (P1.carrierState === 'leaving') {
        const _lp = Math.min(1, (t - P1.carrierLeavingAt) / CARRIER_LEAVE_DUR);
        const _js = (0.08 + _lp * 0.35) * 0.9;
        const _jBase = ccy - _cHalfH;
        ctx.save();
        ctx.scale(1, -1);
        for (const jdx of _jXOffs) drawEngineFlare(ccx + jdx, -_jBase, _jft, _js, _js * 1.6);
        ctx.restore();
      }
      ctx.restore();
    }

    // ── P2 Carrier ship (1P mode only — in 2P mode P2 shares the centered main carrier) ───
    if (P2.carrierState !== 'none' && twoPlayerMode === 'off') {
      const _p2ccx = Math.round(P2._carrierSmoothX);
      const _p2ccy = Math.round(P2.carrierY);
      const _p2cFade = P2.carrierState === 'arriving'
        ? Math.min(1, (t - P2.carrierArrivingAt) / 700)
        : P2.carrierState === 'leaving'
        ? Math.max(0, 1 - (t - P2.carrierLeavingAt) / 550)
        : 1;
      ctx.save();
      ctx.globalAlpha = _p2cFade;
      { const _iOx = Math.round(_p2ccx - 75 * CARRIER_PX / 2) + 2 * CARRIER_PX;
        const _iOy = Math.round(_p2ccy - CARRIER_BMP.length * CARRIER_PX / 2) + 1 * CARRIER_PX;
        ctx.fillStyle = 'rgba(25, 65, 140, 0.07)';
        ctx.fillRect(_iOx, _iOy, 71 * CARRIER_PX, (CARRIER_BMP.length - 2) * CARRIER_PX); }
      drawBmp(ctx, CARRIER_BMP, _p2ccx, _p2ccy, 'rgba(130,145,170,0.88)', 'rgba(100,120,160,0.28)', CARRIER_PX);
      for (let _li = 0; _li < CARRIER_LIGHT_OFFSETS.length; _li++) {
        const _lo = CARRIER_LIGHT_OFFSETS[_li];
        const _lb = 0.35 + 0.65 * (0.5 + 0.5 * Math.sin(t * 0.003 + _li * 0.47));
        ctx.fillStyle = `rgba(255,155,30,${_lb.toFixed(3)})`;
        ctx.shadowColor = 'rgba(255,120,10,0.9)'; ctx.shadowBlur = 12;
        ctx.fillRect(_p2ccx + _lo.dx - 2, _p2ccy + _lo.dy - 2, 5, 5);
      }
      ctx.shadowBlur = 0;
      // Ground crew for P2 ship
      {
        const _p2HatchX = _p2ccx, _p2HatchY = _p2ccy - 111;
        const _p2TopRail = _p2ccy - 90, _p2MidCY = _p2ccy + 6, _p2BotRail = _p2ccy + 102;
        const _p2GapDXs = [-90, 0, 90, 90, -90, 0, 90];
        const _p2CrewEligible = P2.carrierState === 'present' && P2.blockingEnabled === false && t - P2.blockingOffSince >= 30000;
        const _p2MakeFleePath = c => {
          const fx = c.fleeX, fy = c.fleeViaY, pts = [];
          if (c.y <= fy) {
            if (Math.abs(c.x - _p2HatchX) > 6) pts.push({ x: _p2HatchX, y: c.y });
            pts.push({ x: _p2HatchX, y: _p2HatchY });
          } else {
            if (Math.abs(c.x - fx) > 10) pts.push({ x: fx, y: c.y });
            pts.push({ x: fx, y: fy });
            if (Math.abs(fx - _p2HatchX) > 6) pts.push({ x: _p2HatchX, y: fy });
            pts.push({ x: _p2HatchX, y: _p2HatchY });
          }
          return pts;
        };
        if (P2.startupAt > 0) {
          for (const c of P2.crewMembers) {
            if (c.state !== 'fleeing') { c.state = 'fleeing'; c.stateAt = t; c.wpIdx = 0; c.fromX = c.x; c.fromY = c.y; c.returnPath = _p2MakeFleePath(c); c.fleepathReady = true; }
          }
        }
        for (const c of P2.crewMembers) {
          if (c.state === 'fleeing' && !c.fleepathReady) { c.fromX = c.x; c.fromY = c.y; c.returnPath = _p2MakeFleePath(c); c.fleepathReady = true; }
        }
        for (const c of P2.crewMembers) {
          const _dt = (t - c.stateAt) / 1000;
          if (c.state === 'walking' || c.state === 'returning' || c.state === 'fleeing') {
            const _path = c.state === 'walking' ? c.waypoints : c.returnPath;
            const _speed = c.state === 'fleeing' ? 85 : 28;
            if (c.wpIdx >= _path.length) { if (c.state === 'walking') { c.state = 'at_post'; c.stateAt = t; } continue; }
            const _wp = _path[c.wpIdx];
            const _dist = Math.hypot(_wp.x - c.fromX, _wp.y - c.fromY);
            const _p = _dist > 0 ? Math.min(1, _dt * _speed / _dist) : 1;
            c.x = c.fromX + (_wp.x - c.fromX) * _p; c.y = c.fromY + (_wp.y - c.fromY) * _p;
            if (_p >= 1) { c.x = _wp.x; c.y = _wp.y; c.wpIdx++; c.fromX = c.x; c.fromY = c.y; c.stateAt = t; if (c.wpIdx >= _path.length && c.state === 'walking') { c.state = 'at_post'; c.stateAt = t; } }
          } else if (c.state === 'at_post') {
            if (t - c.stateAt >= c.lifetime) { c.state = 'returning'; c.stateAt = t; c.wpIdx = 0; c.fromX = c.x; c.fromY = c.y; if (c.type === 'fuel') P2.lastFuelAt = t; }
          }
        }
        P2.crewMembers = P2.crewMembers.filter(c => (c.state !== 'returning' && c.state !== 'fleeing') || Math.hypot(c.x - _p2HatchX, c.y - _p2HatchY) > 5);
        if (_p2CrewEligible && t > P2.crewNextSpawn && P2.crewMembers.length < 3 && CARRIER_SHIP_ORDER.indexOf(P2.currentShip) >= 0) {
          const _hasFuel = P2.crewMembers.some(c => c.type === 'fuel');
          const _fuelOk = !_hasFuel && t - P2.lastFuelAt >= 300000;
          const _firstCrew = P2.crewMembers.length === 0 && P2.lastFuelAt === 0;
          const _type = (_firstCrew || _fuelOk) && !_hasFuel ? 'fuel' : ['inspect', 'signal', 'repair', 'idle'][Math.floor(Math.random() * 4)];
          const _p2SI = CARRIER_SHIP_ORDER.indexOf(P2.currentShip);
          const _p2BayX = _p2ccx + CARRIER_BAY_DX[_p2SI], _p2BayDY = CARRIER_BAY_DY[_p2SI];
          const _p2GapX = _p2ccx + _p2GapDXs[_p2SI], _p2IsRow1 = _p2BayDY < 0;
          const _p2RowTopCY = _p2IsRow1 ? _p2TopRail : _p2MidCY;
          const _p2BumpX = _p2ccx + CARRIER_BUMP_DX[_p2SI], _p2BumpY = _p2ccy + CARRIER_BUMP_DY[_p2SI];
          let _p2Wp, _p2Ret, _p2FleeX, _p2FleeViaY;
          if (_type === 'fuel') {
            const _p2ShipBackY = _p2ccy + _p2BayDY + Math.ceil(bmpH(_SHIP_CONFIGS[P2.currentShip].bmp) * PX / 2) + Ships.bayDy(P2.currentShip);
            if (_p2IsRow1) {
              _p2FleeX = _p2GapX; _p2FleeViaY = _p2TopRail;
              _p2Wp  = [{ x: _p2HatchX, y: _p2TopRail }, { x: _p2GapX, y: _p2TopRail }, { x: _p2GapX, y: _p2BumpY }, { x: _p2BumpX, y: _p2BumpY }, { x: _p2BayX, y: _p2ShipBackY }];
              _p2Ret = [{ x: _p2BumpX, y: _p2BumpY }, { x: _p2GapX, y: _p2BumpY }, { x: _p2GapX, y: _p2TopRail }, { x: _p2HatchX, y: _p2TopRail }, { x: _p2HatchX, y: _p2HatchY }];
            } else {
              _p2FleeX = _p2GapX; _p2FleeViaY = _p2MidCY;
              _p2Wp  = [{ x: _p2HatchX, y: _p2MidCY }, { x: _p2GapX, y: _p2MidCY }, { x: _p2GapX, y: _p2BotRail }, { x: _p2BumpX, y: _p2BumpY - 4 }, { x: _p2BayX, y: _p2ShipBackY }];
              _p2Ret = [{ x: _p2BumpX, y: _p2BumpY - 4 }, { x: _p2GapX, y: _p2BotRail }, { x: _p2GapX, y: _p2MidCY }, { x: _p2HatchX, y: _p2MidCY }, { x: _p2HatchX, y: _p2HatchY }];
            }
          } else {
            const _taken = P2.crewMembers.filter(c => c.type !== 'fuel' && c.waypoints).map(c => c.waypoints[c.waypoints.length - 1]);
            if (Math.random() < 0.4) {
              _p2FleeX = _p2GapX; _p2FleeViaY = _p2RowTopCY;
              let _sy, _sa = 0; do { _sy = _p2ccy + _p2BayDY + Math.round((Math.random() - 0.5) * 48); _sa++; } while (_sa < 20 && _taken.some(s => Math.abs(s.x - _p2GapX) < 5 && Math.abs(s.y - _sy) < 14));
              _p2Wp  = [{ x: _p2HatchX, y: _p2RowTopCY }, { x: _p2GapX, y: _p2RowTopCY }, { x: _p2GapX, y: _sy }];
              _p2Ret = [{ x: _p2GapX, y: _p2RowTopCY }, { x: _p2HatchX, y: _p2RowTopCY }, { x: _p2HatchX, y: _p2HatchY }];
            } else {
              _p2FleeX = _p2HatchX; _p2FleeViaY = _p2RowTopCY;
              let _wx, _wa = 0; do { _wx = _p2BayX + Math.round((Math.random() - 0.5) * 40); _wa++; } while (_wa < 20 && _taken.some(s => Math.abs(s.y - _p2RowTopCY) < 5 && Math.abs(s.x - _wx) < 14));
              _p2Wp  = [{ x: _p2HatchX, y: _p2RowTopCY }, { x: _wx, y: _p2RowTopCY }];
              _p2Ret = [{ x: _p2HatchX, y: _p2RowTopCY }, { x: _p2HatchX, y: _p2HatchY }];
            }
          }
          P2.crewMembers.push({ type: _type, x: _p2HatchX, y: _p2HatchY, fromX: _p2HatchX, fromY: _p2HatchY, state: 'walking', stateAt: t, wpIdx: 0, waypoints: _p2Wp, returnPath: _p2Ret, bumpX: _p2BumpX, bumpY: _p2BumpY, fleeX: _p2FleeX, fleeViaY: _p2FleeViaY, hoseFwdWpIdx: _p2Wp.length - 1, spawnedAt: t, lifetime: 18000 + Math.random() * 14000 });
          P2.crewNextSpawn = t + 5000 + Math.random() * 8000;
        }
        for (const c of P2.crewMembers) {
          const _distToHatch = Math.hypot(c.x - _p2HatchX, c.y - _p2HatchY);
          const _a = Math.min(1, (t - c.spawnedAt) / 400) * Math.min(1, _distToHatch / 16);
          if (_a < 0.01) continue;
          ctx.save(); ctx.globalAlpha *= _a;
          const _dx = Math.round(c.x), _dy = Math.round(c.y);
          const _col = c.type === 'fuel' ? 'rgba(240,175,70,0.95)' : c.type === 'inspect' ? 'rgba(120,195,255,0.95)' : c.type === 'repair' ? 'rgba(255,140,80,0.95)' : c.type === 'idle' ? 'rgba(180,200,180,0.85)' : 'rgba(255,225,70,0.95)';
          if (c.type === 'fuel' && (c.state === 'at_post' || (c.state === 'walking' && c.wpIdx === c.hoseFwdWpIdx) || (c.state === 'returning' && c.wpIdx === 0))) {
            ctx.strokeStyle = `rgba(255,160,40,${(0.7 + 0.2 * Math.sin(t * 0.005)).toFixed(2)})`; ctx.lineWidth = 0.3;
            ctx.beginPath(); ctx.moveTo(_dx, _dy + 4); ctx.quadraticCurveTo((_dx + c.bumpX) / 2 + 7, (_dy + 4 + c.bumpY) / 2, c.bumpX, c.bumpY); ctx.stroke();
          }
          if (c.state === 'at_post') {
            if (c.type === 'fuel') { const _by = _dy + Math.round(Math.sin(t * 0.0025) * 1); drawBmp(ctx, Math.floor(t / 1100) % 2 === 0 ? CREW_CROUCH : CREW_STAND_A, _dx, _by, _col, null, CREW_PX);
            } else if (c.type === 'inspect') { const _raised = Math.sin(t * 0.0014) > 0.55; drawBmp(ctx, _raised ? CREW_REACH : CREW_STAND_A, _dx, _dy, _col, null, CREW_PX); if (_raised) { ctx.fillStyle = 'rgba(190,235,255,0.6)'; ctx.shadowColor = 'rgba(80,190,255,0.5)'; ctx.shadowBlur = 3; ctx.fillRect(_dx + 3, _dy - 5, 2, 4); ctx.shadowBlur = 0; }
            } else if (c.type === 'repair') { drawBmp(ctx, CREW_CROUCH, _dx, _dy, _col, null, CREW_PX); if (Math.sin(t * 0.007) > 0.85) { ctx.fillStyle = 'rgba(255,220,80,0.9)'; ctx.shadowColor = 'rgba(255,200,40,0.8)'; ctx.shadowBlur = 5; ctx.fillRect(_dx + 2, _dy - 3, 2, 2); ctx.shadowBlur = 0; }
            } else if (c.type === 'idle') { drawBmp(ctx, Math.floor(t / 2200) % 2 === 0 ? CREW_STAND_A : CREW_STAND_B, _dx, _dy, _col, null, CREW_PX);
            } else { drawBmp(ctx, Math.floor(t / 700) % 2 === 0 ? CREW_REACH : CREW_STAND_A, _dx, _dy, _col, null, CREW_PX); }
          } else { const _rate = c.state === 'fleeing' ? 110 : 260; drawBmp(ctx, Math.floor(t / _rate) % 2 === 0 ? CREW_STAND_A : CREW_STAND_B, _dx, _dy, _col, null, CREW_PX); }
          ctx.restore();
        }
      }
      // Redraw island on top of crew, then inactive ships on top of both
      drawBmp(ctx, CARRIER_BMP.slice(1, 3), _p2ccx, _p2ccy - 108, 'rgba(130,145,170,0.88)', 'rgba(100,120,160,0.28)', CARRIER_PX);
      for (let _bi2 = 0; _bi2 < CARRIER_SHIP_ORDER.length; _bi2++) {
        const _bs2 = CARRIER_SHIP_ORDER[_bi2];
        if (_bs2 !== P2.currentShip) {
          drawBmp(ctx, _SHIP_CONFIGS[_bs2].bmp, _p2ccx + CARRIER_BAY_DX[_bi2], _p2ccy + CARRIER_BAY_DY[_bi2], _SHIP_CONFIGS[_bs2].dimColor, null, PX);
        }
      }
      const _p2jft = t * 0.005, _p2cHH = CARRIER_BMP.length * CARRIER_PX / 2;
      const _p2jX = [-155, -55, 55, 155];
      if (P2.carrierState === 'arriving') {
        const _cp2 = Math.min(1, (t - P2.carrierArrivingAt) / CARRIER_ARRIVE_DUR);
        const _js2 = (1 - _cp2 * 0.65) * 0.3;
        for (const jdx of _p2jX) drawEngineFlare(_p2ccx + jdx, _p2ccy + _p2cHH, _p2jft, _js2, _js2 * 1.6);
      } else if (P2.carrierState === 'leaving') {
        const _lp2 = Math.min(1, (t - P2.carrierLeavingAt) / CARRIER_LEAVE_DUR);
        const _js2 = (0.08 + _lp2 * 0.35) * 0.9;
        ctx.save(); ctx.scale(1, -1);
        for (const jdx of _p2jX) drawEngineFlare(_p2ccx + jdx, -(_p2ccy - _p2cHH), _p2jft, _js2, _js2 * 1.6);
        ctx.restore();
      }
      ctx.restore();
    }

    // Entities (drawn after carrier so they appear over it during powerdown)
    ctx.font = '12px "IBM Plex Mono", monospace';
    ctx.textAlign = 'center';
    ctx.imageSmoothingEnabled = false;
    for (const e of P1.entities) {
      const age = t - e.spawnTime;
      const alpha = Math.min(1, (t - e.appearAt) / 400);

      // Warp-blast push: visual distortion peaks as ship passes each entity, then fades naturally
      let ex = e.x, ey = e.y;
      if (warpFrontY !== null) {
        const lateralDist = e.x - P1.shipX;
        const vertDist = e.y - warpFrontY; // positive = entity below ship (not yet passed)
        const proximity = Math.exp(-Math.pow(vertDist / 75, 2));
        const lateralFalloff = Math.exp(-Math.abs(lateralDist) / 160);
        ex = e.x + Math.sign(lateralDist || 1) * proximity * lateralFalloff * 30;
        ey = e.y - proximity * lateralFalloff * 10;
      }

      ctx.save();
      ctx.globalAlpha = alpha;

      const EPX = PX;
      if (e.type === 'blocked') {
        const tier = Math.min(e.count, 3);
        const bmp  = tier >= 3 ? E3 : tier === 2 ? E2 : (e.design === 0 ? E0 : E1);
        const pulse = 0.75 + 0.25 * Math.sin(age * 0.005);
        const [colFull, glow, rcol, rglow] = ENTITY_TIER_COLORS[tier >= 3 ? 2 : tier === 2 ? 1 : 0];
        // Mutation scale pulse
        // mutateAt comes from performance.now() and t is the frame's start, which on a slow device can be
        // earlier, so the age is clamped at 0 (a negative radius makes arc() throw).
        const mp = e.mutateAt > 0 ? Math.max(0, Math.min(1, (t - e.mutateAt) / 500)) : 1;
        const mutActive = mp < 1;
        ctx.save();
        ctx.translate(ex, ey);
        if (mutActive) {
          const sc = 1 + 0.45 * Math.sin(mp * Math.PI);
          ctx.scale(sc, sc);
        }

        const _sp = getCachedSprite(bmp, colFull, glow, EPX);
        ctx.globalAlpha = alpha * pulse;
        ctx.drawImage(_sp.bitmap, -_sp.w / 2, -_sp.h / 2);
        ctx.globalAlpha = alpha;

        // Targeting reticle
        if (e.state === 'targeted' || e.aim) {   // aim: marked by the player's aim beam, softer
          const soft = e.state === 'targeted' ? 1 : e.aim, rAge = Math.max(0, t - (e.state === 'targeted' ? e.targetedAt : e.aimAt));
          const rPulse = 0.5 + 0.5 * Math.sin(rAge * 0.015);
          const r = 22 + Math.max(0, 1 - rAge / 500) * 10;
          ctx.globalAlpha = alpha * soft * (0.5 + 0.4 * rPulse);
          ctx.strokeStyle = rcol;
          ctx.lineWidth = 1;
          ctx.shadowColor = rglow;
          ctx.shadowBlur = 6;
          ctx.beginPath(); ctx.arc(0, 0, r, 0, Math.PI * 2); ctx.stroke();
          const arm = 6;
          ctx.beginPath();
          ctx.moveTo(-r, 0); ctx.lineTo(-r + arm, 0);
          ctx.moveTo(r - arm, 0); ctx.lineTo(r, 0);
          ctx.moveTo(0, -r); ctx.lineTo(0, -r + arm);
          ctx.moveTo(0, r - arm); ctx.lineTo(0, r);
          ctx.stroke();
          ctx.shadowBlur = 0;
          ctx.globalAlpha = alpha;
        }

        ctx.restore();

        // Expanding ring (world space - unaffected by scale)
        if (mutActive) {
          const rr = Math.round(12 + 36 * mp);
          ctx.save();
          ctx.globalAlpha = alpha * (1 - mp);
          ctx.strokeStyle = `rgba(${e.mutateColor},1)`;
          ctx.lineWidth = 2;
          ctx.shadowColor = `rgba(${e.mutateColor},0.6)`;
          ctx.shadowBlur = 8;
          ctx.beginPath(); ctx.arc(ex, ey, rr, 0, Math.PI * 2); ctx.stroke();
          ctx.shadowBlur = 0;
          ctx.restore();
        }
      } else {
        const tier = Math.min(e.count, 3);
        const bmp = tier >= 3 ? F4 : tier === 2 ? F3 : [F0, F1, F2][e.design % 3];
        const [color, glow] = tier >= 3
          ? ['rgba(205,170,75,0.72)', 'rgba(205,170,75,0.2)']
          : tier === 2
          ? ['rgba(100,220,255,0.72)', 'rgba(100,220,255,0.2)']
          : [['rgba(50,215,120,0.72)','rgba(80,175,255,0.72)','rgba(175,220,70,0.72)'][e.design % 3],
              ['rgba(50,215,120,0.2)','rgba(80,175,255,0.2)','rgba(175,220,70,0.2)'][e.design % 3]];
        ctx.save();
        ctx.translate(ex, ey);
        ctx.rotate(Math.atan2(e.vy, e.vx) + Math.PI / 2);
        const _sp = getCachedSprite(bmp, color, glow, EPX - 1);
        ctx.imageSmoothingEnabled = true;
        ctx.drawImage(_sp.bitmap, -_sp.w / 2, -_sp.h / 2);
        ctx.imageSmoothingEnabled = false;
        ctx.restore();
      }

      ctx.restore();

      // Domain / client labels (always upright)
      const la = e.type === 'blocked' ? alpha : e.labelAlpha * alpha;
      if (la > 0.02 && (showDomain || showClient)) {
        const tier = Math.min(e.count, 3);
        const lbmp = e.type === 'blocked'
          ? (tier >= 3 ? E3 : tier === 2 ? E2 : (e.design === 0 ? E0 : E1))
          : (tier >= 3 ? F4 : tier === 2 ? F3 : [F0, F1, F2][e.design % 3]);
        const baseY = ey + (bmpH(lbmp) * EPX / 2) + 13;
        const both = showDomain && showClient;
        ctx.save();
        ctx.globalAlpha = la * 0.85;
        if (showClient && e.client) {
          ctx.fillStyle = 'rgba(130,185,225,0.80)';
          const cli = e.client.length > 32 ? '…' + e.client.slice(-30) : e.client;
          ctx.fillText(cli, ex, baseY);
        }
        if (showDomain) {
          const domY = both && showClient && e.client ? baseY + 14 : baseY;
          if (e.type === 'blocked') {
            ctx.fillStyle = tier >= 3 ? 'rgba(200,100,255,1)' : tier === 2 ? 'rgba(255,160,60,1)' : 'rgba(255,120,100,1)';
          } else {
            ctx.fillStyle = 'rgba(150,230,175,0.72)';
          }
          const dom = e.domain.length > 32 ? '…' + e.domain.slice(-30) : e.domain;
          ctx.fillText(dom, ex, domY);
        }
        ctx.restore();
      }
    }

    // ── P2 entities (right half, cosmetic) ───────────────────────────
    if (twoPlayerMode !== 'off' && P2.entities.length > 0) {
      ctx.save();
      // When carrier is present it's centered at W/2, so the right-half clip would cut through
      // the carrier's center bay column. Lift the left edge to 0 so entities can reach any bay.
      const _p2eClipX = P1.carrierState !== 'none' ? 0 : W / 2;
      ctx.beginPath(); ctx.rect(_p2eClipX, 0, W - _p2eClipX, H - hudSH - safeBottom); ctx.clip();
      ctx.font = '12px "IBM Plex Mono", monospace';
      ctx.textAlign = 'center';
      ctx.imageSmoothingEnabled = false;
      for (const e of P2.entities) {
        const age = t - e.spawnTime;
        const alpha = Math.min(1, (t - e.appearAt) / 400) * 0.80;
        if (alpha < 0.02) continue;
        const EPX = PX;
        ctx.save();
        ctx.globalAlpha = alpha;
        if (e.type === 'blocked') {
          const tier = Math.min(e.count, 3);
          const bmp = tier >= 3 ? E3 : tier === 2 ? E2 : (e.design === 0 ? E0 : E1);
          const pulse = 0.75 + 0.25 * Math.sin(age * 0.005);
          const _tc = ENTITY_TIER_COLORS[tier >= 3 ? 2 : tier === 2 ? 1 : 0];
          const colFull = _tc[0], glow = _tc[1];
          const _sp = getCachedSprite(bmp, colFull, glow, EPX);
          ctx.globalAlpha = alpha * pulse;
          ctx.save(); ctx.translate(e.x, e.y);
          ctx.drawImage(_sp.bitmap, -_sp.w / 2, -_sp.h / 2);
          ctx.restore();
          ctx.globalAlpha = alpha;
        } else {
          const tier = Math.min(e.count, 3);
          const bmp = tier >= 3 ? F4 : tier === 2 ? F3 : [F0, F1, F2][e.design % 3];
          const [color, glow] = tier >= 3
            ? ['rgba(205,170,75,0.72)', 'rgba(205,170,75,0.2)']
            : tier === 2
            ? ['rgba(100,220,255,0.72)', 'rgba(100,220,255,0.2)']
            : [['rgba(50,215,120,0.72)','rgba(80,175,255,0.72)','rgba(175,220,70,0.72)'][e.design % 3],
               ['rgba(50,215,120,0.2)','rgba(80,175,255,0.2)','rgba(175,220,70,0.2)'][e.design % 3]];
          ctx.save();
          ctx.translate(e.x, e.y);
          ctx.rotate(Math.atan2(e.vy, e.vx) + Math.PI / 2);
          const _sp = getCachedSprite(bmp, color, glow, EPX - 1);
          ctx.imageSmoothingEnabled = true;
          ctx.drawImage(_sp.bitmap, -_sp.w / 2, -_sp.h / 2);
          ctx.imageSmoothingEnabled = false;
          ctx.restore();
        }
        ctx.restore();
        const la = e.type === 'blocked' ? alpha : e.labelAlpha * alpha;
        if (la > 0.02 && (showDomain || showClient)) {
          const tier = Math.min(e.count, 3);
          const lbmp = e.type === 'blocked'
            ? (tier >= 3 ? E3 : tier === 2 ? E2 : (e.design === 0 ? E0 : E1))
            : (tier >= 3 ? F4 : tier === 2 ? F3 : [F0, F1, F2][e.design % 3]);
          const baseY = e.y + (bmpH(lbmp) * EPX / 2) + 13;
          const both = showDomain && showClient;
          ctx.save(); ctx.globalAlpha = la * 0.85;
          if (showClient && e.client) {
            ctx.fillStyle = 'rgba(55,210,185,0.78)';
            const cli = e.client.length > 32 ? '…' + e.client.slice(-30) : e.client;
            ctx.fillText(cli, e.x, baseY);
          }
          if (showDomain) {
            const domY = both && showClient && e.client ? baseY + 14 : baseY;
            if (e.type === 'blocked') {
              ctx.fillStyle = tier >= 3 ? 'rgba(200,100,255,1)' : tier === 2 ? 'rgba(255,160,60,1)' : 'rgba(255,120,100,1)';
            } else {
              ctx.fillStyle = 'rgba(150,230,175,0.72)';
            }
            const dom = e.domain.length > 26 ? '…' + e.domain.slice(-24) : e.domain;
            ctx.fillText(dom, e.x, domY);
          }
          ctx.restore();
        }
      }
      ctx.restore();
    }

    // Explosions
    for (const ex of explosions) {
      const pa = Math.max(0, 1 - (t - ex.born) / ex.dur * 1.4);
      if (pa <= 0) continue;
      const paStr = pa.toFixed(2);
      let lastCol = null;
      for (const p of ex.ps) {
        if (p.col !== lastCol) {
          ctx.fillStyle = `rgba(${p.col},${paStr})`;
          lastCol = p.col;
        }
        const half = Math.max(1, Math.round(p.r));
        ctx.fillRect(Math.round(p.x) - half, Math.round(p.y) - half, half * 2, half * 2);
      }
    }

    // Chain shockwave rings - expanding concussive ring at chain detonation point
    for (const r of chainRings) {
      const prog = Math.max(0, (t - r.born) / r.dur);
      const radius = prog * (r.maxR || 52);
      const a = Math.max(0, (1 - prog) * 0.75);
      ctx.save();
      ctx.globalAlpha = a;
      ctx.strokeStyle = r.col1 || 'rgba(255,210,80,1)';
      ctx.lineWidth = 1.5;
      ctx.shadowColor = r.colS || 'rgba(255,180,40,0.9)';
      ctx.shadowBlur = 12;
      ctx.beginPath();
      ctx.arc(Math.round(r.x), Math.round(r.y), radius, 0, Math.PI * 2);
      ctx.stroke();
      ctx.restore();
    }

    // Domain fragments - letters scatter from killed enemies (only when domain labels are on)
    if (showDomain && domainFragments.length > 0) {
      ctx.font = '12px "IBM Plex Mono", monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      for (const f of domainFragments) {
        const prog = (t - f.born) / f.dur;
        if (prog >= 1) continue;
        const a = Math.max(0, 1 - prog * 1.3);
        ctx.save();
        ctx.globalAlpha = a;
        ctx.fillStyle = `rgba(${f.col},1)`;
        ctx.translate(Math.round(f.x), Math.round(f.y));
        ctx.rotate(f.rot);
        ctx.fillText(f.ch, 0, 0);
        ctx.restore();
      }
      ctx.textBaseline = 'alphabetic';
    }

    // Ship and drone positions
    const passiveBob = shipPowerState === 'up' ? 2.5 * Math.sin(t * 0.00055) + 1 * Math.sin(t * 0.00093) : 0;
    const cx = Math.round(P1.shipX);
    // Gunner mode: the gun kicks the ship back, harder with more power. The kick fades out with speed,
    // or steady fire on the move reads as the ship juddering.
    const kick = gunner.flying ? Math.max(0, 1 - (t - gunner.firedAt) / 130) : 0;
    const cy = Math.round(P1.shipY + passiveBob + kick * kick * (5 + 2 * gunner.gun) * Math.max(0, 1 - Math.hypot(gunner.vx, gunner.vy) / 0.6));

    // Triple-click size egg: bouncy grow/shrink with squash-and-stretch. _eggSX/_eggSY are
    // the per-axis scale and _eggRot a decaying tilt; all identity when settled at 1x.
    let _eggSX = 1, _eggSY = 1, _eggRot = 0;
    {
      // Auto-revert once the hold expires: bounce back to normal size on its own.
      if (shipEggBig && t >= shipEggBigUntil) {
        shipEggBig = false; shipEggFrom = shipEggScale; shipEggTo = 1; shipEggAnimAt = t;
      }
      // The shrink is also kicked off early when blocking is disabled (see setBlocking) and
      // plays out during the 'powerdown' hold, so the ship is normal-size by the time it
      // descends. Only snap instantly for cases with no powerdown window: warp, or a
      // ship already committed to 'down'/'startup' (e.g. an external poll-driven toggle).
      if ((P1.warpState !== 'none' || shipPowerState === 'down' || shipPowerState === 'startup') && (shipEggBig || shipEggAnimAt >= 0 || shipEggScale !== 1)) {
        shipEggBig = false; shipEggFrom = 1; shipEggTo = 1; shipEggAnimAt = -1; shipEggScale = 1; shipClickTimes = [];
      }
      let _mag = shipEggTo;
      if (shipEggAnimAt >= 0) {
        const _dur = shipEggTo >= shipEggFrom ? 650 : 520;   // grow lingers, shrink snaps
        const _p = Math.min(1, (t - shipEggAnimAt) / _dur);
        _mag = shipEggFrom + (shipEggTo - shipEggFrom) * _easeOutBack(_p);
        // Jelly wobble: width and height pulse out of phase, decaying over the animation.
        const _wob = Math.sin(_p * Math.PI * 4) * Math.pow(1 - _p, 1.6) * 0.24;
        _eggRot = Math.sin(_p * Math.PI * 5) * Math.pow(1 - _p, 2) * 0.13;
        _eggSX = _mag * (1 + _wob);
        _eggSY = _mag * (1 - _wob);
        if (_p >= 1) shipEggAnimAt = -1;
      } else {
        _eggSX = _mag; _eggSY = _mag;
      }
      shipEggScale = _mag;
    }

    if (gunnerMode) _drawGunnerBeam(t);
    // Laser lines - before ship so hull covers the origin end
    if (twoPlayerMode !== 'off') { ctx.save(); ctx.beginPath(); ctx.rect(0, 0, W / 2, H); ctx.clip(); }
    for (const l of P1.lasers) {
      if (l.style === 'seeker') {
        const age = t - l.born;
        if (age < 0 || age > l.dur + 60) continue;
        const prog = Math.min(1, age / l.dur);
        const inv = 1 - prog;
        // Translate bezier so origin tracks the live gun tip (fixes floating after ship recoil)
        const sg = shipGunAt(P1.currentShip, l.gun), ink = gunInk('seeker', sg, l.tier);
        const odx = cx + sg.x - l.x0, ody = cy + sg.y - l.y0;
        const ox = l.x0 + odx, oy = l.y0 + ody;
        const cpx = l.cpx + odx, cpy = l.cpy + ody;
        const ex1 = l.target && l.target.state === 'seeker-incoming' ? l.target.x : l.x1;
        const ey1 = l.target && l.target.state === 'seeker-incoming' ? l.target.y : l.y1;
        const bx = inv*inv*ox + 2*inv*prog*cpx + prog*prog*ex1;
        const by = inv*inv*oy + 2*inv*prog*cpy + prog*prog*ey1;
        const tp = Math.max(0, prog - 0.28);
        const tinv = 1 - tp;
        const trx = tinv*tinv*ox + 2*tinv*tp*cpx + tp*tp*ex1;
        const trY = tinv*tinv*oy + 2*tinv*tp*cpy + tp*tp*ey1;
        const inFlight = age <= l.dur;
        // fade in quickly at source, hold full brightness - no fade at target end
        const alpha = Math.min(1, age / (l.dur * 0.12));
        // impact phase: how far through the 55ms post-arrival window (1→0)
        const impactF = inFlight ? 0 : Math.max(0, 1 - (age - l.dur) / 55);
        // head grows in last 20% of flight, peaks on arrival
        const approachF = inFlight ? Math.max(0, (prog - 0.80) / 0.20) : 1;
        const headR = 5 + approachF * 7;
        ctx.save();
        ctx.globalAlpha = alpha;
        if (inFlight) {
          // outer glow trail
          ctx.strokeStyle = ink.trail;
          ctx.lineWidth = 5;
          ctx.shadowColor = ink.trailGlow;
          ctx.shadowBlur = 18;
          ctx.beginPath(); ctx.moveTo(trx, trY); ctx.lineTo(bx, by); ctx.stroke();
          // bright core trail
          ctx.strokeStyle = ink.core;
          ctx.lineWidth = 2;
          ctx.shadowColor = ink.coreGlow;
          ctx.shadowBlur = 10;
          ctx.beginPath(); ctx.moveTo(trx, trY); ctx.lineTo(bx, by); ctx.stroke();
        }
        // head / impact burst - full alpha in flight, impactF fade after arrival
        ctx.globalAlpha = inFlight ? alpha : impactF;
        ctx.fillStyle = ink.head;
        ctx.shadowColor = ink.headGlow;
        ctx.shadowBlur = 22 + approachF * 24;
        ctx.beginPath(); ctx.arc(bx, by, headR, 0, Math.PI * 2); ctx.fill();
        ctx.fillStyle = 'rgba(255,255,220,1)';
        ctx.shadowBlur = 8;
        ctx.beginPath(); ctx.arc(bx, by, inFlight ? 2.5 : 4, 0, Math.PI * 2); ctx.fill();
        // expanding ring on arrival
        if (!inFlight) {
          const ringR = 6 + (1 - impactF) * 26;
          ctx.strokeStyle = ink.ring;
          ctx.lineWidth = 1.5;
          ctx.shadowColor = ink.ringGlow;
          ctx.shadowBlur = 12;
          ctx.globalAlpha = impactF * 0.85;
          ctx.beginPath(); ctx.arc(bx, by, ringR, 0, Math.PI * 2); ctx.stroke();
        }
        ctx.restore();
      } else {
        const a = Math.max(0, 1 - (t - l.born) / 300);
        const lg = shipGunAt(P1.currentShip, l.gun);
        const sx = cx + lg.x, sy = cy + lg.y;
        const [lCol, lGlow] = gunInk('laser', lg, l.tier);
        ctx.save();
        ctx.globalAlpha = a;
        ctx.strokeStyle = lCol;
        ctx.lineWidth = 2;
        ctx.shadowColor = lGlow;
        ctx.shadowBlur = 10;
        if (l.mine) ctx.lineWidth = 6;
        ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(l.x1, l.y1); ctx.stroke();
        if (l.mine) { ctx.strokeStyle = 'rgba(255,255,255,0.9)'; ctx.lineWidth = 1.5; ctx.shadowBlur = 0; ctx.stroke(); }   // the player's own shots burn hotter
        ctx.restore();
      }
    }
    if (twoPlayerMode !== 'off') ctx.restore();

    // P2 laser lines (right half, clipped)
    if (twoPlayerMode !== 'off' && P2.lasers.length > 0) {
      const _p2cx_l = Math.round(P2.shipX);
      const _p2cy_l = Math.round(P2.shipY + 2.5 * Math.sin(t * 0.00055 + Math.PI));
      ctx.save(); ctx.beginPath(); ctx.rect(W / 2, 0, W / 2, H); ctx.clip();
      for (const l of P2.lasers) {
        if (l.style === 'seeker') {
          const age = t - l.born;
          if (age < 0 || age > l.dur + 60) continue;
          const prog = Math.min(1, age / l.dur);
          const inv = 1 - prog;
          const sg = shipGunAt(P2.currentShip, l.gun), ink = gunInk('seeker', sg, l.tier);
          const odx = _p2cx_l + sg.x - l.x0, ody = _p2cy_l + sg.y - l.y0;
          const ox = l.x0 + odx, oy = l.y0 + ody;
          const cpx = l.cpx + odx, cpy = l.cpy + ody;
          const ex1 = l.target && l.target.state === 'seeker-incoming' ? l.target.x : l.x1;
          const ey1 = l.target && l.target.state === 'seeker-incoming' ? l.target.y : l.y1;
          const bx = inv*inv*ox + 2*inv*prog*cpx + prog*prog*ex1;
          const by = inv*inv*oy + 2*inv*prog*cpy + prog*prog*ey1;
          const tp = Math.max(0, prog - 0.28);
          const tinv = 1 - tp;
          const trx = tinv*tinv*ox + 2*tinv*tp*cpx + tp*tp*ex1;
          const trY = tinv*tinv*oy + 2*tinv*tp*cpy + tp*tp*ey1;
          const inFlight = age <= l.dur;
          const alpha = Math.min(1, age / (l.dur * 0.12));
          const impactF = inFlight ? 0 : Math.max(0, 1 - (age - l.dur) / 55);
          const approachF = inFlight ? Math.max(0, (prog - 0.80) / 0.20) : 1;
          const headR = 5 + approachF * 7;
          ctx.save();
          ctx.globalAlpha = alpha;
          if (inFlight) {
            ctx.strokeStyle = ink.trail; ctx.lineWidth = 5;
            ctx.shadowColor = ink.trailGlow; ctx.shadowBlur = 18;
            ctx.beginPath(); ctx.moveTo(trx, trY); ctx.lineTo(bx, by); ctx.stroke();
            ctx.strokeStyle = ink.core; ctx.lineWidth = 2;
            ctx.shadowColor = ink.coreGlow; ctx.shadowBlur = 10;
            ctx.beginPath(); ctx.moveTo(trx, trY); ctx.lineTo(bx, by); ctx.stroke();
          }
          ctx.globalAlpha = inFlight ? alpha : impactF;
          ctx.fillStyle = ink.head;
          ctx.shadowColor = ink.headGlow; ctx.shadowBlur = 22 + approachF * 24;
          ctx.beginPath(); ctx.arc(bx, by, headR, 0, Math.PI * 2); ctx.fill();
          ctx.fillStyle = 'rgba(255,255,220,1)'; ctx.shadowBlur = 8;
          ctx.beginPath(); ctx.arc(bx, by, inFlight ? 2.5 : 4, 0, Math.PI * 2); ctx.fill();
          if (!inFlight) {
            const ringR = 6 + (1 - impactF) * 26;
            ctx.strokeStyle = ink.ring; ctx.lineWidth = 1.5;
            ctx.shadowColor = ink.ringGlow; ctx.shadowBlur = 12;
            ctx.globalAlpha = impactF * 0.85;
            ctx.beginPath(); ctx.arc(bx, by, ringR, 0, Math.PI * 2); ctx.stroke();
          }
          ctx.restore();
        } else {
          const a = Math.max(0, 1 - (t - l.born) / 300);
          const lg = shipGunAt(P2.currentShip, l.gun);
          const sx = _p2cx_l + lg.x, sy = _p2cy_l + lg.y;
          const [lCol, lGlow] = gunInk('laser', lg, l.tier);
          ctx.save();
          ctx.globalAlpha = a;
          ctx.strokeStyle = lCol; ctx.lineWidth = 2;
          ctx.shadowColor = lGlow; ctx.shadowBlur = 10;
          ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(l.x1, l.y1); ctx.stroke();
          ctx.restore();
        }
      }
      ctx.restore();
    }

    // Drone missiles (traveling) and sprite (rotated toward target)
    if (drone.state !== 'docked') {
      const dAlpha = drone.state === 'docking'
        ? Math.min(1, Math.hypot(drone.x - P1.shipX, drone.y - P1.shipY) / 45)
        : 1;
      const dx = Math.round(drone.x), dy = Math.round(drone.y);

      // Draw in-flight missiles
      for (const m of droneMissiles) {
        if (m.exploded) continue;
        const mAge = t - m.born;
        const mAlpha = Math.min(1, mAge / 50) * dAlpha;
        if (mAlpha <= 0) continue;
        const mAng = Math.atan2(m.vy, m.vx);
        const trailLen = 15;
        ctx.save();
        ctx.globalAlpha = mAlpha;
        ctx.strokeStyle = 'rgba(120,255,80,1)';
        ctx.lineWidth = 2;
        ctx.shadowColor = 'rgba(80,255,50,0.85)';
        ctx.shadowBlur = 8;
        ctx.beginPath();
        ctx.moveTo(m.x - Math.cos(mAng) * trailLen, m.y - Math.sin(mAng) * trailLen);
        ctx.lineTo(m.x, m.y);
        ctx.stroke();
        ctx.fillStyle = 'rgba(230,255,200,0.95)';
        ctx.shadowBlur = 5;
        ctx.beginPath(); ctx.arc(m.x, m.y, 2.5, 0, Math.PI * 2); ctx.fill();
        ctx.restore();
      }

      // Drone sprite - always points up, engine flare at exhaust end
      ctx.save();
      ctx.globalAlpha = dAlpha;
      ctx.translate(dx, dy);
      const burstAge = t - drone.deployedAt;
      if (burstAge < 280) {
        const sc = 1 + 0.5 * Math.pow(1 - burstAge / 280, 2);
        ctx.scale(sc, sc);
      }
      const halfH = bmpH(DRONE_BMP) * DRONE_PX / 2;
      const dfl = 7 + 2 * Math.sin(t * 0.013);
      const dfg = ctx.createLinearGradient(0, halfH - 2, 0, halfH + dfl);
      dfg.addColorStop(0, 'rgba(80,220,255,0)');
      dfg.addColorStop(0.2, 'rgba(80,220,255,0.55)');
      dfg.addColorStop(1, 'rgba(40,150,255,0)');
      ctx.fillStyle = dfg;
      ctx.beginPath();
      ctx.moveTo(-2, halfH - 2);
      ctx.quadraticCurveTo(0, halfH + dfl * 0.7, 0, halfH + dfl);
      ctx.quadraticCurveTo(0, halfH + dfl * 0.7, 2, halfH - 2);
      ctx.closePath(); ctx.fill();
      drawBmp(ctx, DRONE_BMP, 0, 0, 'rgba(80,220,255,0.95)', 'rgba(60,200,255,0.5)', DRONE_PX);
      ctx.restore();
    }

    // Drone 2 missiles and sprite
    if (drone2.state !== 'docked') {
      const d2Alpha = drone2.state === 'docking'
        ? Math.min(1, Math.hypot(drone2.x - P1.shipX, drone2.y - P1.shipY) / 45)
        : 1;
      const d2x = Math.round(drone2.x), d2y = Math.round(drone2.y);

      for (const m of drone2Missiles) {
        if (m.exploded) continue;
        const mAge = t - m.born;
        const mAlpha = Math.min(1, mAge / 50) * d2Alpha;
        if (mAlpha <= 0) continue;
        const mAng = Math.atan2(m.vy, m.vx);
        const trailLen = 15;
        ctx.save();
        ctx.globalAlpha = mAlpha;
        ctx.strokeStyle = 'rgba(255,200,60,1)';
        ctx.lineWidth = 2;
        ctx.shadowColor = 'rgba(255,160,30,0.85)';
        ctx.shadowBlur = 8;
        ctx.beginPath();
        ctx.moveTo(m.x - Math.cos(mAng) * trailLen, m.y - Math.sin(mAng) * trailLen);
        ctx.lineTo(m.x, m.y);
        ctx.stroke();
        ctx.fillStyle = 'rgba(255,245,200,0.95)';
        ctx.shadowBlur = 5;
        ctx.beginPath(); ctx.arc(m.x, m.y, 2.5, 0, Math.PI * 2); ctx.fill();
        ctx.restore();
      }

      ctx.save();
      ctx.globalAlpha = d2Alpha;
      ctx.translate(d2x, d2y);
      const burst2Age = t - drone2.deployedAt;
      if (burst2Age < 280) {
        const sc = 1 + 0.5 * Math.pow(1 - burst2Age / 280, 2);
        ctx.scale(sc, sc);
      }
      const halfH2 = bmpH(DRONE2_BMP) * DRONE2_PX / 2;
      const dfl2 = 7 + 2 * Math.sin(t * 0.011);
      const dfg2 = ctx.createLinearGradient(0, halfH2 - 2, 0, halfH2 + dfl2);
      dfg2.addColorStop(0, 'rgba(255,190,60,0)');
      dfg2.addColorStop(0.2, 'rgba(255,190,60,0.55)');
      dfg2.addColorStop(1, 'rgba(255,140,30,0)');
      ctx.fillStyle = dfg2;
      ctx.beginPath();
      ctx.moveTo(-2, halfH2 - 2);
      ctx.quadraticCurveTo(0, halfH2 + dfl2 * 0.7, 0, halfH2 + dfl2);
      ctx.quadraticCurveTo(0, halfH2 + dfl2 * 0.7, 2, halfH2 - 2);
      ctx.closePath(); ctx.fill();
      drawBmp(ctx, DRONE2_BMP, 0, 0, 'rgba(255,190,60,0.95)', 'rgba(255,160,40,0.5)', DRONE2_PX);
      ctx.restore();
    }

    // Muzzle flash and gun checks - drawn before ship so hull renders on top
    if (P1.warpState === 'none') {
      for (const gl of P1.lasers) {
        const glAge = t - gl.born;
        if (glAge < 0 || glAge >= 120) continue;
        const mg = shipGunAt(P1.currentShip, gl.gun);
        const fx = gl.style === 'seeker' ? gl.x0 : cx + mg.x;
        const fy = gl.style === 'seeker' ? gl.y0 : cy + mg.y;
        const [fCol, fGlow] = gunInk('muzzle', mg, gl.tier);
        ctx.fillStyle = fCol;
        ctx.shadowColor = fGlow;
        ctx.shadowBlur = 10;
        ctx.beginPath(); ctx.arc(fx, fy, gl.mine ? 9 - glAge / 24 : 3, 0, Math.PI * 2); ctx.fill();
        ctx.shadowBlur = 0;
      }
      if (shipPowerState === 'startup' && gunCheckState > 0) {
        const gtp2 = shipGunTipPos(P1.currentShip, cx, cy);
        for (let gi = 0; gi < 2; gi++) {
          if (gunCheckState <= gi) continue;
          const age = t - P1.gunCheckFiredAt[gi];
          if (age < 0 || age > GUN_CHECK_DUR) continue;
          const a = Math.max(0, 1 - age / GUN_CHECK_DUR);
          const gx = gi === 0 ? gtp2.lx : gtp2.rx;
          const r = 4 + 8 * (1 - a);
          ctx.save();
          ctx.globalAlpha = a * 0.9;
          ctx.strokeStyle = 'rgba(100,255,175,1)';
          ctx.lineWidth = 1.5;
          ctx.shadowColor = 'rgba(80,255,160,0.8)';
          ctx.shadowBlur = 14;
          ctx.beginPath(); ctx.arc(gx, gi === 0 ? gtp2.gy : gtp2.ry, r, 0, Math.PI * 2); ctx.stroke();
          ctx.fillStyle = 'rgba(180,255,220,0.95)';
          ctx.shadowBlur = 6;
          ctx.beginPath(); ctx.arc(gx, gi === 0 ? gtp2.gy : gtp2.ry, 2.5, 0, Math.PI * 2); ctx.fill();
          ctx.restore();
        }
      }
    }

    // Ship config for current selection
    const _SCFG = _SHIP_CONFIGS[P1.currentShip];
    const _shipBmp = _SCFG.bmp;
    const flareBase = cy + bmpH(_shipBmp) * PX / 2 - 5;
    const _shipHW = bmpW(_shipBmp) * PX / 2, _shipHH = bmpH(_shipBmp) * PX / 2;
    // Grow the clickable body with the size egg so the enlarged ship still takes clicks.
    const _hbHW = _shipHW * shipEggScale, _hbHH = _shipHH * shipEggScale;
    P1.shipBodyHitbox = (_p1ShipVisible || twoPlayerMode === 'off') && P1.warpState === 'none' ? { x: cx - _hbHW, y: cy - _hbHH, w: _hbHW * 2, h: _hbHH * 2 } : { x: 0, y: 0, w: 0, h: 0 };
    const ft = t * 0.005;
    if (!_p1ShipVisible && twoPlayerMode !== 'off') {
      const _ca = 0.25 + 0.20 * Math.sin(t * 0.0025);
      ctx.save(); ctx.globalAlpha = _ca;
      ctx.font = '8px "Press Start 2P", monospace';
      ctx.textAlign = 'center';
      ctx.fillStyle = 'rgba(65,165,200,1)';
      ctx.fillText('P1', W * 0.25, H * 0.44);
      ctx.fillText('CONNECTING', W * 0.25, H * 0.44 + 18);
      ctx.restore();
    } else {

    // Descent streak (landing) and launch streak (departing)
    if (P1.carrierState !== 'none' && P1.warpState === 'none') {
      if ((P1.carrierState === 'arriving' || P1.carrierState === 'present') && shipPowerState === 'down') {
        const _shipBi = CARRIER_SHIP_ORDER.indexOf(P1.currentShip);
        const _dockY = P1.carrierRestY + (_shipBi >= 0 ? CARRIER_BAY_DY[_shipBi] : 0);
        const _restY = _shipRestY();
        const _descTotal = _dockY - _restY;
        const _descProg = _descTotal > 0 ? Math.min(1, (P1.shipY - _restY) / _descTotal) : 0;
        // Fade out when within 30px of dock to kill the trail on arrival
        const _dockFade = Math.min(1, Math.abs(P1.shipY - _dockY) / 30);
        const _sa = Math.min(0.55, _descProg) * _dockFade;
        if (_sa > 0.02) {
          for (let si = 1; si <= 4; si++) {
            ctx.save();
            ctx.globalAlpha = _sa * (1 - si / 5) * 0.45;
            drawBmp(ctx, _shipBmp, cx, cy - si * 11, _SCFG.dimColor, null, PX);
            ctx.restore();
          }
        }
      }
      if (P1.launchAt > 0 && t - P1.launchAt < LAUNCH_BOOST_DUR) {
        const _lp = (t - P1.launchAt) / LAUNCH_BOOST_DUR;
        const _la = Math.pow(1 - _lp, 0.7);
        for (let si = 1; si <= 4; si++) {
          ctx.save();
          ctx.globalAlpha = _la * (1 - si / 5) * 0.45;
          drawBmp(ctx, _shipBmp, cx, cy + si * 16 * _la, _SCFG.color, null, PX);
          ctx.restore();
        }
      }
    }

    // Apply the size egg around the whole ship rig (hull + engine flares) so they scale
    // together about the ship centre. Skipped during warp (which has its own scaling).
    const _eggOn = P1.warpState === 'none' && (Math.abs(_eggSX - 1) > 0.001 || Math.abs(_eggSY - 1) > 0.001 || Math.abs(_eggRot) > 0.0001);
    if (_eggOn) {
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(_eggRot);
      ctx.scale(_eggSX, _eggSY);
      ctx.translate(-cx, -cy);
    }

    if (P1.warpState !== 'none') {
      // ── Warp animation ────────────────────────────────────
      const wdur = P1.warpState === 'out' ? WARP_OUT_DUR : WARP_IN_DUR;
      const wp = Math.max(0, Math.min(1, (t - P1.warpAt) / wdur));
      ctx.save();
      ctx.translate(cx, cy);
      if (P1.warpState === 'out') {
        const p1 = Math.min(1, wp / 0.45);
        const p2 = Math.max(0, (wp - 0.40) / 0.60);
        const scX = Math.max(0.07, 1 - p1 * 0.93);
        const offY = -p2 * (H + 300);

        // Departure flash - bright radial bloom at ignition
        if (wp < 0.35) {
          const fp = 1 - wp / 0.35;
          const fr = 18 + wp * 560;
          const fg = ctx.createRadialGradient(0, 0, 0, 0, 0, fr);
          fg.addColorStop(0,    `rgba(255,255,255,${fp.toFixed(2)})`);
          fg.addColorStop(0.12, `rgba(210,228,255,${(fp * 0.85).toFixed(2)})`);
          fg.addColorStop(0.4,  `rgba(195,208,240,${(fp * 0.35).toFixed(2)})`);
          fg.addColorStop(1,    'rgba(195,208,240,0)');
          ctx.fillStyle = fg;
          ctx.beginPath(); ctx.arc(0, 0, fr, 0, Math.PI * 2); ctx.fill();
        }

        // Shockwave ring - expands outward and fades
        if (wp < 0.55) {
          const rp = wp / 0.55;
          const rr = 10 + rp * 260;
          const ra = Math.max(0, 1 - rp);
          ctx.save();
          ctx.strokeStyle = `rgba(185,212,255,${(ra * 0.9).toFixed(2)})`;
          ctx.lineWidth = Math.max(0.5, 2.5 - rp * 2);
          ctx.shadowColor = 'rgba(160,200,255,0.9)';
          ctx.shadowBlur = 10;
          ctx.beginPath(); ctx.arc(0, 0, rr, 0, Math.PI * 2); ctx.stroke();
          ctx.restore();
        }

        // Streak trail - three layers: outer glow, mid, core
        if (p1 > 0.25) {
          const tlen = 80 + p1 * 340;
          const top  = p1 * 0.88;
          const sg0 = ctx.createLinearGradient(0, offY, 0, offY + tlen);
          sg0.addColorStop(0, `rgba(195,208,240,${(top * 0.42).toFixed(2)})`);
          sg0.addColorStop(1, 'rgba(195,208,240,0)');
          ctx.fillStyle = sg0; ctx.fillRect(-16, offY, 32, tlen);

          const sg1 = ctx.createLinearGradient(0, offY, 0, offY + tlen);
          sg1.addColorStop(0, `rgba(215,228,255,${(top * 0.68).toFixed(2)})`);
          sg1.addColorStop(1, 'rgba(215,225,248,0)');
          ctx.fillStyle = sg1; ctx.fillRect(-6, offY, 12, tlen);

          const sg2 = ctx.createLinearGradient(0, offY, 0, offY + tlen);
          sg2.addColorStop(0, `rgba(245,248,255,${top.toFixed(2)})`);
          sg2.addColorStop(1, 'rgba(240,244,255,0)');
          ctx.fillStyle = sg2; ctx.fillRect(-2, offY, 4, tlen);
        }

        ctx.save();
        ctx.translate(0, offY);
        ctx.scale(scX, 1 + p1 * 7.5);
        const wa = p2 > 0.3 ? Math.max(0, 1 - (p2 - 0.3) / 0.7) : 1;
        const wGlow = p1 > 0.25 ? _SCFG.glow.replace(/[\d.]+\)$/, `${Math.min(0.95, p1).toFixed(2)})`) : _SCFG.glow;
        drawBmp(ctx, _shipBmp, 0, 0, _SCFG.color.replace(/[\d.]+\)$/, `${wa.toFixed(2)})`), wGlow, PX);
        ctx.restore();
      } else {
        // warp-in
        const p1 = Math.min(1, wp / 0.50);
        const p2 = Math.max(0, (wp - 0.40) / 0.55);
        // Incoming streak from bottom
        if (p1 < 1) {
          const streakY = (1 - p1) * (H + 250);
          const tlen = 80 + p1 * 80;
          const sg = ctx.createLinearGradient(0, streakY, 0, streakY + tlen);
          sg.addColorStop(0, `rgba(195,208,240,${(0.5 + p1 * 0.4).toFixed(2)})`);
          sg.addColorStop(1, 'rgba(170,190,235,0)');
          ctx.fillStyle = sg; ctx.fillRect(-2, streakY, 4, tlen);
        }
        // Ship materializes
        if (p2 > 0) {
          const scX2 = Math.min(1, p2 / 0.55);
          const scY2 = Math.max(1, 4 - p2 * 4.5);
          const wa2 = Math.min(1, p2 * 1.4).toFixed(2);
          ctx.save();
          ctx.scale(Math.max(0.08, scX2), Math.max(1, scY2));
          drawBmp(ctx, _shipBmp, 0, 0, _SCFG.color.replace(/[\d.]+\)$/, `${wa2})`), _SCFG.glow, PX);
          ctx.restore();
        }
      }
      ctx.restore();
    } else if (shipPowerState === 'down') {
      drawBmp(ctx, _shipBmp, cx, cy, _SCFG.dimColor, null, PX);
    } else if (shipPowerState === 'powerdown') {
      const sp = Math.max(0, 1 - (t - P1.powerdownAt) / POWERDOWN_DUR);
      const flicker = sp < 0.55
        ? Math.abs(Math.sin(t * 0.045)) * Math.abs(Math.sin(t * 0.011 + 1.3))
        : 1;
      const sa = 0.55 + sp * 0.40;
      const pdCol  = _SCFG.color.replace(/[\d.]+\)$/, `${sa.toFixed(3)})`);
      const pdGlow = sp > 0.35 ? _SCFG.glow : null;
      const _sr = _SCFG.flareSplitRow ?? bmpH(_shipBmp);
      drawBmp(ctx, _shipBmp, cx, cy, pdCol, pdGlow, PX, false, 0, _sr);
      ctx.save(); ctx.globalAlpha = Math.max(0, flicker * sp); for (const f of _SCFG.flares) drawEngineFlare(cx + f.xOff, flareBase + f.yOff, ft, f.size, (f.len ?? f.size), (f.taper ?? 0.6), (f.shape ?? 'arch'), (f.wobble ?? 1), (f.col ?? null)); ctx.restore();
      if (_SCFG.flareSplitRow != null) drawBmp(ctx, _shipBmp, cx, cy, pdCol, pdGlow, PX, false, _sr);
    } else if (shipPowerState === 'startup') {
      const sp = Math.min(1, (t - P1.startupAt) / STARTUP_DUR);
      const burstBase = sp < 0.20 ? 2.5 * (1 - sp / 0.20) : 0;
      const flicker = sp > 0.20 && sp < 0.48
        ? Math.abs(Math.sin(t * 0.045)) * Math.abs(Math.sin(t * 0.011 + 1.3))
        : 1;
      const sa = 0.55 + sp * 0.40;
      const suCol  = _SCFG.color.replace(/[\d.]+\)$/, `${sa.toFixed(3)})`);
      const suGlow = sp > 0.35 ? _SCFG.glow : null;
      const _sr = _SCFG.flareSplitRow ?? bmpH(_shipBmp);
      drawBmp(ctx, _shipBmp, cx, cy, suCol, suGlow, PX, false, 0, _sr);
      ctx.save(); ctx.globalAlpha = sp < 0.20 ? sp / 0.20 : Math.min(1, flicker); for (const f of _SCFG.flares) { const fbW = 1 + burstBase * (f.burstWScale ?? (f.burstScale ?? 1)); const fbL = 1 + burstBase * (f.burstScale ?? 1); drawEngineFlare(cx + f.xOff, flareBase + f.yOff, ft, f.size * fbW, (f.len ?? f.size) * fbL, (f.taper ?? 0.6), (f.shape ?? 'arch'), (f.wobble ?? 1), (f.col ?? null)); } ctx.restore();
      if (_SCFG.flareSplitRow != null) drawBmp(ctx, _shipBmp, cx, cy, suCol, suGlow, PX, false, _sr);
    } else {
      const _launchBoost = (P1.launchAt > 0 && t - P1.launchAt < LAUNCH_BOOST_DUR)
        ? Math.pow(1 - (t - P1.launchAt) / LAUNCH_BOOST_DUR, 0.6) : 0;
      const idleWScale      = (1 - P1.idleBlend * 0.50);
      const idleEngineAlpha = Math.min(1, (1 - P1.idleBlend * (0.45 - 0.12 * Math.abs(Math.sin(t * 0.0018)))) + _launchBoost * 0.4);
      if (_launchBoost > 0) {
        // Exhaust plume - wide downward blast cone below ship
        const _pl = _launchBoost * 95;
        const _pw = _launchBoost * 28;
        const _blastBase = flareBase + (_SCFG.launchBlastYOff ?? 0);
        const _srcHW = _SCFG.launchBlastSourceHW ?? _pw * 0.3;
        const pg = ctx.createLinearGradient(cx, _blastBase, cx, _blastBase + _pl);
        pg.addColorStop(0, `rgba(160,200,255,${(_launchBoost * 0.75).toFixed(2)})`);
        pg.addColorStop(0.25, `rgba(100,150,255,${(_launchBoost * 0.45).toFixed(2)})`);
        pg.addColorStop(1, 'rgba(60,100,220,0)');
        ctx.fillStyle = pg;
        ctx.beginPath();
        ctx.moveTo(cx - _srcHW, _blastBase);
        ctx.quadraticCurveTo(cx - _pw, _blastBase + _pl * 0.6, cx - _pw * 0.5, _blastBase + _pl);
        ctx.quadraticCurveTo(cx, _blastBase + _pl * 1.05, cx + _pw * 0.5, _blastBase + _pl);
        ctx.quadraticCurveTo(cx + _pw, _blastBase + _pl * 0.6, cx + _srcHW, _blastBase);
        ctx.closePath(); ctx.fill();
      }
      const _sr = _SCFG.flareSplitRow ?? bmpH(_shipBmp);
      // Hit by an enemy that got past (gunner mode): the ship blinks.
      const blink = t - gunner.hurtAt < 700 && Math.floor((t - gunner.hurtAt) / 90) % 2 === 0 ? 0.25 : 1;
      ctx.globalAlpha = blink;
      drawBmp(ctx, _shipBmp, cx, cy, _SCFG.color, _SCFG.glow, PX, false, 0, _sr);
      ctx.globalAlpha = 1;
      // Gunner mode: the flames stretch, widen, and brighten with the ship's speed.
      const _gb = gunner.boost;
      ctx.save(); ctx.globalAlpha = idleEngineAlpha + (1 - idleEngineAlpha) * _gb; for (const f of _SCFG.flares) { const fes = idleWScale * (1 + _launchBoost * 2.8 * (f.burstScale ?? 1) + _gb * GUNNER_FLAME_GROW); drawEngineFlare(cx + f.xOff, flareBase + f.yOff, ft, f.size * idleWScale * (1 + _gb * 0.3), (f.len ?? f.size) * fes, (f.taper ?? 0.6), (f.shape ?? 'arch'), (f.wobble ?? 1), (f.col ?? null)); } ctx.restore();
      ctx.globalAlpha = blink;
      if (_SCFG.flareSplitRow != null) drawBmp(ctx, _shipBmp, cx, cy, _SCFG.color, _SCFG.glow, PX, false, _sr);
      ctx.globalAlpha = 1;
    }

    if (_eggOn) ctx.restore();

    // ── Ship easter-egg speech bubble ──────────────────────────
    if (P1.shipQuote) {
      const _qAge = t - P1.shipQuote.shownAt;
      const _qTotal = 3500, _qFadeIn = 100, _qFadeStart = 3000;
      if (_qAge > _qTotal) {
        P1.shipQuote = null;
        P1.shipQuoteCooldown = performance.now() + 800;
      } else {
        const _qA = _qAge < _qFadeIn ? _qAge / _qFadeIn : _qAge > _qFadeStart ? 1 - (_qAge - _qFadeStart) / (_qTotal - _qFadeStart) : 1;
        ctx.save();
        ctx.globalAlpha = _qA;
        const _qFont = 10;
        ctx.font = `${_qFont}px "Press Start 2P", monospace`;
        const _qMaxW = Math.min(200, W - 40);
        const _qWords = P1.shipQuote.text.split(' ');
        const _qLines = [];
        let _qCur = '';
        for (const _qW of _qWords) {
          const _qTest = _qCur ? _qCur + ' ' + _qW : _qW;
          if (ctx.measureText(_qTest).width > _qMaxW && _qCur) { _qLines.push(_qCur); _qCur = _qW; }
          else _qCur = _qTest;
        }
        if (_qCur) _qLines.push(_qCur);
        const _qLineH = _qFont + 8;
        const _qBY = cy - _shipHH * shipEggScale - 14;
        ctx.fillStyle = 'rgba(215,225,248,0.95)';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'bottom';
        ctx.shadowColor = 'rgba(0,0,0,0.8)';
        ctx.shadowBlur = 6;
        for (let _qi = 0; _qi < _qLines.length; _qi++) {
          ctx.fillText(_qLines[_qi], cx, _qBY - (_qLines.length - 1 - _qi) * _qLineH);
        }
        ctx.restore();
      }
    }
    } // end P1 ship visible

    // ── P2 ship + status (right half) ────────────────────────
    if (twoPlayerMode !== 'off') {
      const _p2cx = Math.round(P2.shipX);
      const _p2InCarrierNow = twoPlayerMode !== 'off'
        ? (P2.blockingEnabled === false || P2.startupAt > 0 || (P2.launchAt > 0 && t - P2.launchAt < CARRIER_LEAVE_DUR))
        : P2.carrierState !== 'none';
      const _p2cy = Math.round(P2.shipY + (_p2InCarrierNow ? 0 : 2.5 * Math.sin(t * 0.00055 + Math.PI)));
      const _p2cfg = _SHIP_CONFIGS[P2.currentShip] || _SHIP_CONFIGS.protector;
      const _p2base = _p2cy + bmpH(_p2cfg.bmp) * PX / 2 - 5;
      const _p2HW = bmpW(_p2cfg.bmp) * PX / 2, _p2HH = bmpH(_p2cfg.bmp) * PX / 2;
      P2.shipBodyHitbox = (_p2ShipVisible && P2.warpState === 'none') ? { x: _p2cx - _p2HW, y: _p2cy - _p2HH, w: _p2HW * 2, h: _p2HH * 2 } : { x: 0, y: 0, w: 0, h: 0 };
      const _ripAge = _p2ShipRipInAt > 0 ? t - _p2ShipRipInAt : 99999;

      if (!_p2ShipVisible && !_p2FastDepart && twoPlayerMode === 'local') {
        // P2 connecting in local mode
        const _ca = 0.25 + 0.20 * Math.sin(t * 0.0025);
        ctx.save(); ctx.globalAlpha = _ca;
        ctx.font = '8px "Press Start 2P", monospace';
        ctx.textAlign = 'center';
        ctx.fillStyle = 'rgba(65,165,200,1)';
        ctx.fillText('P2', W * 0.75, H * 0.44);
        ctx.fillText('CONNECTING', W * 0.75, H * 0.44 + 18);
        ctx.restore();
      }

      if (P2.shipY > -250) {
        // Descent streak during rip-in
        if (_ripAge < 700) {
          const _rp = _ripAge / 700;
          for (let si = 1; si <= 5; si++) {
            ctx.save();
            ctx.globalAlpha = (1 - _rp) * (1 - si / 6) * 0.45;
            drawBmp(ctx, _p2cfg.bmp, _p2cx, _p2cy - si * 15 * (1 - _rp), _p2cfg.dimColor, null, PX);
            ctx.restore();
          }
        }

        if (P2.warpState !== 'none') {
          const _p2wdur = P2.warpState === 'out' ? WARP_OUT_DUR : WARP_IN_DUR;
          const _p2wp  = Math.max(0, Math.min(1, (t - P2.warpAt) / _p2wdur));
          ctx.save();
          ctx.beginPath(); ctx.rect(W / 2, 0, W / 2, H); ctx.clip();
          ctx.translate(_p2cx, _p2cy);
          if (P2.warpState === 'out') {
            const _w1 = Math.min(1, _p2wp / 0.45);
            const _w2 = Math.max(0, (_p2wp - 0.40) / 0.60);
            const _scX = Math.max(0.07, 1 - _w1 * 0.93);
            const _oY  = -_w2 * (H + 300);
            if (_p2wp < 0.35) {
              const fp = 1 - _p2wp / 0.35;
              const fr = 18 + _p2wp * 560;
              const fg = ctx.createRadialGradient(0, 0, 0, 0, 0, fr);
              fg.addColorStop(0, `rgba(255,255,255,${fp.toFixed(2)})`);
              fg.addColorStop(0.12, `rgba(210,228,255,${(fp * 0.85).toFixed(2)})`);
              fg.addColorStop(0.4,  `rgba(195,208,240,${(fp * 0.35).toFixed(2)})`);
              fg.addColorStop(1,   'rgba(195,208,240,0)');
              ctx.fillStyle = fg; ctx.beginPath(); ctx.arc(0, 0, fr, 0, Math.PI * 2); ctx.fill();
            }
            if (_p2wp < 0.55) {
              const rp = _p2wp / 0.55;
              const rr = 10 + rp * 260;
              const ra = Math.max(0, 1 - rp);
              ctx.save();
              ctx.strokeStyle = `rgba(185,212,255,${(ra * 0.9).toFixed(2)})`;
              ctx.lineWidth = Math.max(0.5, 2.5 - rp * 2);
              ctx.shadowColor = 'rgba(160,200,255,0.9)'; ctx.shadowBlur = 10;
              ctx.beginPath(); ctx.arc(0, 0, rr, 0, Math.PI * 2); ctx.stroke();
              ctx.restore();
            }
            if (_w1 > 0.25) {
              const tlen = 80 + _w1 * 340;
              const top  = _w1 * 0.88;
              const sg0 = ctx.createLinearGradient(0, _oY, 0, _oY + tlen);
              sg0.addColorStop(0, `rgba(195,208,240,${(top * 0.42).toFixed(2)})`); sg0.addColorStop(1, 'rgba(195,208,240,0)');
              ctx.fillStyle = sg0; ctx.fillRect(-16, _oY, 32, tlen);
              const sg1 = ctx.createLinearGradient(0, _oY, 0, _oY + tlen);
              sg1.addColorStop(0, `rgba(215,228,255,${(top * 0.68).toFixed(2)})`); sg1.addColorStop(1, 'rgba(215,225,248,0)');
              ctx.fillStyle = sg1; ctx.fillRect(-6, _oY, 12, tlen);
              const sg2 = ctx.createLinearGradient(0, _oY, 0, _oY + tlen);
              sg2.addColorStop(0, `rgba(245,248,255,${top.toFixed(2)})`); sg2.addColorStop(1, 'rgba(240,244,255,0)');
              ctx.fillStyle = sg2; ctx.fillRect(-2, _oY, 4, tlen);
            }
            ctx.save();
            ctx.translate(0, _oY); ctx.scale(_scX, 1 + _w1 * 7.5);
            const _wa = _w2 > 0.3 ? Math.max(0, 1 - (_w2 - 0.3) / 0.7) : 1;
            drawBmp(ctx, _p2cfg.bmp, 0, 0, _p2cfg.color.replace(/[\d.]+\)$/, `${(_wa * 0.72).toFixed(2)})`), _p2cfg.glow, PX);
            ctx.restore();
          } else {
            const _w1 = Math.min(1, _p2wp / 0.50);
            const _w2 = Math.max(0, (_p2wp - 0.40) / 0.55);
            if (_w1 < 1) {
              const streakY = (1 - _w1) * (H + 250);
              const tlen = 80 + _w1 * 80;
              const sg = ctx.createLinearGradient(0, streakY, 0, streakY + tlen);
              sg.addColorStop(0, `rgba(195,208,240,${(0.5 + _w1 * 0.4).toFixed(2)})`);
              sg.addColorStop(1, 'rgba(170,190,235,0)');
              ctx.fillStyle = sg; ctx.fillRect(-2, streakY, 4, tlen);
            }
            if (_w2 > 0) {
              const wa2 = (Math.min(1, _w2 * 1.4) * 0.72).toFixed(2);
              ctx.save();
              ctx.scale(Math.max(0.08, Math.min(1, _w2 / 0.55)), Math.max(1, 4 - _w2 * 4.5));
              drawBmp(ctx, _p2cfg.bmp, 0, 0, _p2cfg.color.replace(/[\d.]+\)$/, `${wa2})`), _p2cfg.glow, PX);
              ctx.restore();
            }
          }
          ctx.restore();
        } else {
          const _p2powered = P2.blockingEnabled !== false;
          const _p2RipAlpha = (_ripAge < 400 ? Math.min(1, _ripAge / 180) : 1) * 0.72;
          const _p2LaunchBoost = (P2.launchAt > 0 && t - P2.launchAt < LAUNCH_BOOST_DUR)
            ? Math.pow(1 - (t - P2.launchAt) / LAUNCH_BOOST_DUR, 0.6) : 0;
          const _p2IdleWS = 1 - P2.idleBlend * 0.50;
          const _p2IdleEA = Math.min(1, (1 - P2.idleBlend * (0.45 - 0.12 * Math.abs(Math.sin(t * 0.0018 + Math.PI)))) + _p2LaunchBoost * 0.4);
          const _p2sr = _p2cfg.flareSplitRow ?? bmpH(_p2cfg.bmp);
          if (P2.startupAt > 0) {
            const _p2sp = Math.min(1, (t - P2.startupAt) / STARTUP_DUR);
            const _p2burstBase = _p2sp < 0.20 ? 2.5 * (1 - _p2sp / 0.20) : 0;
            const _p2flicker = (_p2sp > 0.20 && _p2sp < 0.48) ? Math.abs(Math.sin(t * 0.045)) * Math.abs(Math.sin(t * 0.011 + 1.3)) : 1;
            const _p2sa = 0.55 + _p2sp * 0.40;
            const _p2suCol = _p2cfg.color.replace(/[\d.]+\)$/, `${_p2sa.toFixed(3)})`);
            const _p2suGlow = _p2sp > 0.35 ? _p2cfg.glow : null;
            ctx.save(); ctx.globalAlpha = _p2RipAlpha;
            drawBmp(ctx, _p2cfg.bmp, _p2cx, _p2cy, _p2suCol, _p2suGlow, PX, false, 0, _p2sr);
            ctx.restore();
            ctx.save(); ctx.globalAlpha = _p2sp < 0.20 ? _p2RipAlpha * _p2sp / 0.20 : _p2RipAlpha * Math.min(1, _p2flicker);
            for (const f of _p2cfg.flares) {
              const _fbW = 1 + _p2burstBase * (f.burstWScale ?? (f.burstScale ?? 1));
              const _fbL = 1 + _p2burstBase * (f.burstScale ?? 1);
              drawEngineFlare(_p2cx + f.xOff, _p2base + f.yOff, t * 0.005, f.size * _fbW, (f.len ?? f.size) * _fbL, (f.taper ?? 0.6), (f.shape ?? 'arch'), (f.wobble ?? 1), (f.col ?? null));
            }
            ctx.restore();
            if (_p2cfg.flareSplitRow != null) {
              ctx.save(); ctx.globalAlpha = _p2RipAlpha;
              drawBmp(ctx, _p2cfg.bmp, _p2cx, _p2cy, _p2suCol, _p2suGlow, PX, false, _p2sr);
              ctx.restore();
            }
          } else {
            if (_p2powered && _p2LaunchBoost > 0) {
              const _p2pl = _p2LaunchBoost * 95;
              const _p2pw = _p2LaunchBoost * 28;
              const _p2blastBase = _p2base + (_p2cfg.launchBlastYOff ?? 0);
              const _p2srcHW = _p2cfg.launchBlastSourceHW ?? _p2pw * 0.3;
              const _p2pg = ctx.createLinearGradient(_p2cx, _p2blastBase, _p2cx, _p2blastBase + _p2pl);
              _p2pg.addColorStop(0, `rgba(160,200,255,${(_p2LaunchBoost * 0.75).toFixed(2)})`);
              _p2pg.addColorStop(0.25, `rgba(100,150,255,${(_p2LaunchBoost * 0.45).toFixed(2)})`);
              _p2pg.addColorStop(1, 'rgba(60,100,220,0)');
              ctx.save(); ctx.globalAlpha = _p2RipAlpha; ctx.fillStyle = _p2pg;
              ctx.beginPath();
              ctx.moveTo(_p2cx - _p2srcHW, _p2blastBase);
              ctx.quadraticCurveTo(_p2cx - _p2pw, _p2blastBase + _p2pl * 0.6, _p2cx - _p2pw * 0.5, _p2blastBase + _p2pl);
              ctx.quadraticCurveTo(_p2cx, _p2blastBase + _p2pl * 1.05, _p2cx + _p2pw * 0.5, _p2blastBase + _p2pl);
              ctx.quadraticCurveTo(_p2cx + _p2pw, _p2blastBase + _p2pl * 0.6, _p2cx + _p2srcHW, _p2blastBase);
              ctx.closePath(); ctx.fill(); ctx.restore();
            }
            ctx.save(); ctx.globalAlpha = _p2RipAlpha;
            drawBmp(ctx, _p2cfg.bmp, _p2cx, _p2cy, _p2powered ? _p2cfg.color : _p2cfg.dimColor, _p2powered ? _p2cfg.glow : null, PX, false, 0, _p2sr);
            ctx.restore();
            if (_p2powered) {
              ctx.save(); ctx.globalAlpha = _p2RipAlpha * _p2IdleEA;
              for (const f of _p2cfg.flares) {
                const _p2fes = _p2IdleWS * (1 + _p2LaunchBoost * 2.8 * (f.burstScale ?? 1));
                drawEngineFlare(_p2cx + f.xOff, _p2base + f.yOff, t * 0.005, f.size * _p2IdleWS, (f.len ?? f.size) * _p2fes, (f.taper ?? 0.6), (f.shape ?? 'arch'), (f.wobble ?? 1), (f.col ?? null));
              }
              ctx.restore();
              if (_p2cfg.flareSplitRow != null) {
                ctx.save(); ctx.globalAlpha = _p2RipAlpha;
                drawBmp(ctx, _p2cfg.bmp, _p2cx, _p2cy, _p2cfg.color, _p2cfg.glow, PX, false, _p2sr);
                ctx.restore();
              }
            }
          }
        }

        // P2 gun check rings on launch
        if (P2.gunCheckFiredAt[0] > 0 || P2.gunCheckFiredAt[1] > 0) {
          const _gctp2 = shipGunTipPos(P2.currentShip, _p2cx, _p2cy);
          for (let gi = 0; gi < 2; gi++) {
            const at = P2.gunCheckFiredAt[gi]; if (at <= 0) continue;
            const age = t - at; if (age < 0 || age > GUN_CHECK_DUR) continue;
            const a = Math.max(0, 1 - age / GUN_CHECK_DUR);
            const gx = gi === 0 ? _gctp2.lx : _gctp2.rx;
            const r = 4 + 8 * (1 - a);
            ctx.save();
            ctx.globalAlpha = a * 0.9;
            ctx.strokeStyle = 'rgba(100,255,175,1)'; ctx.lineWidth = 1.5;
            ctx.shadowColor = 'rgba(80,255,160,0.8)'; ctx.shadowBlur = 14;
            ctx.beginPath(); ctx.arc(gx, gi === 0 ? _gctp2.gy : _gctp2.ry, r, 0, Math.PI * 2); ctx.stroke();
            ctx.fillStyle = 'rgba(180,255,220,0.95)'; ctx.shadowBlur = 6;
            ctx.beginPath(); ctx.arc(gx, gi === 0 ? _gctp2.gy : _gctp2.ry, 2.5, 0, Math.PI * 2); ctx.fill();
            ctx.restore();
          }
        }

        // "P2 ONLINE" label fades in after arrival, persists briefly
        if (_p2ShipRipInAt > 0 && _ripAge > 350 && _ripAge < 2200) {
          const _fa = _ripAge < 500 ? (_ripAge - 350) / 150 : Math.max(0, 1 - (_ripAge - 1800) / 400);
          ctx.save(); ctx.globalAlpha = _fa * 0.90;
          ctx.font = '8px "Press Start 2P", monospace';
          ctx.textAlign = 'center';
          ctx.fillStyle = 'rgba(50,215,120,1)';
          ctx.shadowColor = 'rgba(50,215,120,0.55)'; ctx.shadowBlur = 10;
          ctx.fillText('P2 ONLINE', _p2cx, _p2cy - bmpH(_p2cfg.bmp) * PX / 2 - 16);
          ctx.shadowBlur = 0; ctx.restore();
        }
      }

      // Arrival chain ring
      if (_p2ShipRipInAt > 0 && _ripAge > 380 && _ripAge < 780) {
        const _rp = (_ripAge - 380) / 400;
        ctx.save(); ctx.globalAlpha = Math.max(0, (1 - _rp) * 0.75);
        ctx.strokeStyle = 'rgba(50,215,120,1)';
        ctx.lineWidth = 1.5;
        ctx.shadowColor = 'rgba(50,215,120,0.7)'; ctx.shadowBlur = 14;
        ctx.beginPath(); ctx.arc(_p2cx, _p2cy, 12 + _rp * 70, 0, Math.PI * 2); ctx.stroke();
        ctx.shadowBlur = 0; ctx.restore();
      }

      // P2 ship easter-egg speech bubble
      if (P2.shipQuote) {
        const _q2Age = t - P2.shipQuote.shownAt;
        const _q2Total = 3500, _q2FadeIn = 100, _q2FadeStart = 3000;
        if (_q2Age > _q2Total) {
          P2.shipQuote = null;
          P2.shipQuoteCooldown = performance.now() + 800;
        } else {
          const _q2A = _q2Age < _q2FadeIn ? _q2Age / _q2FadeIn : _q2Age > _q2FadeStart ? 1 - (_q2Age - _q2FadeStart) / (_q2Total - _q2FadeStart) : 1;
          ctx.save();
          ctx.globalAlpha = _q2A;
          const _q2Font = 10;
          ctx.font = `${_q2Font}px "Press Start 2P", monospace`;
          const _q2MaxW = Math.min(200, W / 2 - 20);
          const _q2Words = P2.shipQuote.text.split(' ');
          const _q2Lines = [];
          let _q2Cur = '';
          for (const _q2W of _q2Words) {
            const _q2Test = _q2Cur ? _q2Cur + ' ' + _q2W : _q2W;
            if (ctx.measureText(_q2Test).width > _q2MaxW && _q2Cur) { _q2Lines.push(_q2Cur); _q2Cur = _q2W; }
            else _q2Cur = _q2Test;
          }
          if (_q2Cur) _q2Lines.push(_q2Cur);
          const _q2LineH = _q2Font + 8;
          const _q2BY = _p2cy - _p2HH - 14;
          ctx.fillStyle = 'rgba(215,225,248,0.95)';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'bottom';
          ctx.shadowColor = 'rgba(0,0,0,0.8)';
          ctx.shadowBlur = 6;
          for (let _q2i = 0; _q2i < _q2Lines.length; _q2i++) {
            ctx.fillText(_q2Lines[_q2i], _p2cx, _q2BY - (_q2Lines.length - 1 - _q2i) * _q2LineH);
          }
          ctx.restore();
        }
      }

      // Full-width 2P activation banner (first 2.8s)
      if (_2pBannerAt > 0) {
        const _bAge = t - _2pBannerAt;
        if (_bAge < 2800) {
          const _ba = _bAge < 300 ? _bAge / 300 : _bAge > 2200 ? Math.max(0, 1 - (_bAge - 2200) / 600) : 1;
          ctx.save(); ctx.globalAlpha = _ba * 0.92;
          ctx.font = '10px "Press Start 2P", monospace';
          ctx.textAlign = 'center';
          ctx.fillStyle = 'rgba(50,215,120,1)';
          ctx.shadowColor = 'rgba(50,215,120,0.55)'; ctx.shadowBlur = 14;
          ctx.fillText('2-PLAYER MODE', W / 2, H * 0.28);
          ctx.shadowBlur = 0; ctx.restore();
        }
      }
    }

    _drawGunner();

    // ── HUD Strip ────────────────────────────────────────────
    ctx.save();
    ctx.translate(shakeSx, shakeSy);
    // The strip and its menus live in hud.js. save/translate/globalAlpha above and
    // restore below stay here: the vignette after this call draws under the same
    // transform, so the HUD is not free to restore it.
    // _isP2 used to be declared inside the strip and read by the vignette below,
    // so it has to be re-established on this side of the call.
    const _isP2 = twoPlayerMode !== 'off';
    HUD.draw(ctx, {
      t: t, W: W, H: H, hudSH: hudSH, safeBottom: safeBottom,
      mouseX: mouseX, mouseY: mouseY,
      twoPlayerMode: twoPlayerMode, shipPowerState: shipPowerState,
      showDomain: showDomain, showClient: showClient, showFriendlies: showFriendlies,
      crtEnabled: crtEnabled, hudAutoHide: hudAutoHide,
      readLevel: readLevel, readLevels: READ_LEVELS.length, gunnerMode: gunnerMode, gunnerOffered: GUNNER_OFFERED,
      bgMode: bgMode, bgPreset: bgPreset, bgMenuOpen: bgMenuOpen, bgSkyOpen: bgSkyOpen,
      settingsMenuOpen: settingsMenuOpen, _p2ShipVisible: _p2ShipVisible,
      missingnoGlitchAt: missingnoGlitchAt, _lastPtrType: _lastPtrType,
      shakeSx: shakeSx, shakeSy: shakeSy,
    });
    // Intercept-off vignette -- full screen in 1P, per-half in 2P
    const _p1Off = P1.blockingEnabled === false && shipPowerState === 'down';
    const _p2Off = _isP2 && P2.blockingEnabled === false;
    if (_p1Off || _p2Off) {
      if (_vigGradW !== W || _vigGradH !== H || _vigGradIs2P !== _isP2) {
        _vigGradIs2P = _isP2;
        _vigGrad = ctx.createRadialGradient(W / 2, H / 2, H * 0.28, W / 2, H / 2, Math.hypot(W, H) * 0.62);
        _vigGrad.addColorStop(0, 'rgba(0,0,0,0)'); _vigGrad.addColorStop(1, 'rgba(210,25,25,1)');
        _vigGradL = ctx.createRadialGradient(W / 4, H / 2, H * 0.28, W / 4, H / 2, Math.hypot(W / 2, H) * 0.62);
        _vigGradL.addColorStop(0, 'rgba(0,0,0,0)'); _vigGradL.addColorStop(1, 'rgba(210,25,25,1)');
        _vigGradR = ctx.createRadialGradient(W * 3 / 4, H / 2, H * 0.28, W * 3 / 4, H / 2, Math.hypot(W / 2, H) * 0.62);
        _vigGradR.addColorStop(0, 'rgba(0,0,0,0)'); _vigGradR.addColorStop(1, 'rgba(210,25,25,1)');
        _vigGradW = W; _vigGradH = H;
      }
      const pulse = 0.5 + 0.5 * Math.sin(t * 0.0018);
      ctx.save(); ctx.globalAlpha = 0.07 + 0.05 * pulse;
      if (!_isP2) {
        ctx.fillStyle = _vigGrad; ctx.fillRect(0, 0, W, H);
      } else {
        if (_p1Off) {
          ctx.save(); ctx.beginPath(); ctx.rect(0, 0, W / 2, H); ctx.clip();
          ctx.fillStyle = _vigGradL; ctx.fillRect(0, 0, W / 2, H);
          ctx.restore();
        }
        if (_p2Off) {
          ctx.save(); ctx.beginPath(); ctx.rect(W / 2, 0, W / 2, H); ctx.clip();
          ctx.fillStyle = _vigGradR; ctx.fillRect(W / 2, 0, W / 2, H);
          ctx.restore();
        }
      }
      ctx.restore();
    }

    ctx.restore();
  }

  // ── SSE ───────────────────────────────────────────────────────────
  function connect() {
    if (P1.evtSource) { P1.evtSource.close(); P1.evtSource = null; }
    P1.evtSource = new EventSource('/api/pihole/events');
    P1.evtSource.onopen = () => { sseRetryDelay = 3000; };
    P1.evtSource.onmessage = e => {
      try {
        const evts = JSON.parse(e.data);
        if (Array.isArray(evts)) {
          spoofSeen(evts);
          P1.queue.push(...evts);
          if (P1.queue.length > 200) P1.queue.splice(0, P1.queue.length - 200);
        }
      } catch {}
    };
    P1.evtSource.onerror = () => {
      if (P1.evtSource) { P1.evtSource.close(); P1.evtSource = null; }
      if (active) setTimeout(connect, sseRetryDelay);
      sseRetryDelay = Math.min(sseRetryDelay * 2, 60000);
    };
  }

  // ── 2P connection management ──────────────────────────────────────
  function _p1Reveal() {
    if (_p1ShipVisible) return;
    _p1ShipVisible = true;
  }

  function _p2Reveal() {
    if (_p2ShipVisible) return;
    _p2ShipVisible = true;
    if (_p2SnapReveal) {
      _p2SnapReveal = false;
      P2.shipY = _shipSnapY();
      _p2ShipRipInAt = 0;
    } else {
      _p2ShipRipInAt = _p2BottomEntry ? 0 : performance.now();
    }
    _p2BottomEntry = false;
  }

  function _disconnectP2() {
    if (P2.evtSource) { P2.evtSource.close(); P2.evtSource = null; }
    if (p2StatsPollTimer) { clearInterval(p2StatsPollTimer); p2StatsPollTimer = null; }
    _p2FastDepart = P2.shipY > -100;
    _p2BottomEntry = false;
    _p2SnapReveal = false;
    _p2ShipVisible = false;
    _p2ShipRipInAt = 0;
    P2.queue.length = 0;
    P2.entities.length = 0;
    P2.lasers.length = 0;
    P2.hudStats = { blocked: null, queries: null, no_error: null, percent: null };
    P2.blockingEnabled = null;
    p2CmdExpected = null; p2CmdDeadline = 0;
    P2.warpState = 'none'; P2.warpAt = 0; P2.warpNextShip = null; P2.warpPrevShip = null;
    P2.carrierState = 'none'; P2.carrierY = 0; P2.carrierRestY = 0; P2.carrierArrivingAt = 0; P2.carrierLeavingAt = 0; P2.launchAt = 0; P2.startupAt = 0; P2.powerdownAt = 0;
    P2.crewMembers = []; P2.crewNextSpawn = 0; P2.lastFuelAt = 0;
    P2.hudGravity = null; P2.gravityState = 'idle'; P2.gravityDoneAt = 0;
    P2.shieldMenuOpen = false; P2.shieldMenuItems = []; P2.shieldMenuPopupBox = null;
    P2.shipMenuOpen = false; P2.shipMenuItems = []; P2.shipMenuPopupBox = null;
  }

  function fetchP2Stats() {
      fetch('/api/pihole2/stats', { signal: AbortSignal.timeout(1800) })
        .then(r => r.json())
        .then(d => {
          if (P2_PROVIDER === '' && d.provider) { location.reload(); return; }
          if (d.blocked != null) P2.hudStats.blocked = d.blocked;
          if (d.queries != null) P2.hudStats.queries = d.queries;
          if (d.no_error != null) P2.hudStats.no_error = d.no_error;
          if (d.percent != null) P2.hudStats.percent = d.percent;
          // Reconciliation: while a locally-issued toggle is pending, a poll that
          // still reflects the pre-toggle state is stale. Ignore it so it can't
          // revert optimistic state or cancel the running startup/powerdown.
          if (p2CmdExpected !== null && d.blocking != null) {
            if (d.blocking === p2CmdExpected || performance.now() >= p2CmdDeadline) p2CmdExpected = null;
            else d = { ...d, blocking: null };
          }
          if (d.blocking != null) {
            const _pb = P2.blockingEnabled; P2.blockingEnabled = d.blocking;
            // Stamp the off-transition once so the P2 crew timer runs even under a live countdown.
            if (d.blocking === false && _pb !== false) P2.blockingOffSince = performance.now();
            if (d.blocking === false && d.block_timer > 0) { P2.blockingOffAt = performance.now(); P2.blockingDuration = d.block_timer * 1000; }
            else if (d.blocking === true) { P2.blockingDuration = 0; }
            if (d.blocking === true && _pb === false && P2.startupAt === 0 && P2.launchAt === 0) { const _now = performance.now(); P2.startupAt = _now; P2.powerdownAt = 0; P2.gunCheckFiredAt[0] = 0; P2.gunCheckFiredAt[1] = 0; if ((twoPlayerMode !== 'off' ? P1.carrierState : P2.carrierState) === 'none') chainRings.push({ x: P2.shipX, y: P2.shipY, born: _now, dur: 380, maxR: 90, col1: 'rgba(180,220,255,0.9)', colS: 'rgba(120,180,255,0.7)' }); }
            // Only tear down startup on a genuine enabled->disabled transition; a
            // stray poll reporting 'false' must not nuke a running startup.
            // Clear P2.launchAt too, else its stale value blocks the next enable's
            // startup trigger (guarded by P2.launchAt === 0).
            if (d.blocking === false && _pb !== false) { P2.startupAt = 0; P2.launchAt = 0; if (_pb === true) P2.powerdownAt = performance.now(); }
            if (twoPlayerMode === 'off' && _pb !== false && d.blocking === false && _p2ShipVisible && P2.carrierState === 'none') { P2.carrierState = 'arriving'; P2.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10; P2.carrierY = H + 240; P2.carrierArrivingAt = performance.now(); }
            if (twoPlayerMode !== 'off' && _pb !== false && d.blocking === false && _p2ShipVisible && P1.carrierState === 'none') { P1.carrierState = 'arriving'; P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10; P1.carrierY = H + 240; P1.carrierArrivingAt = performance.now(); }
          }
          if (d.gravity != null && P2.gravityState === 'idle') P2.hudGravity = d.gravity;
          if (!_p2ShipVisible && (d.blocked != null || d.queries != null)) _p2Reveal();
        }).catch(() => {});
  }

  function _connectP2Local(snapReveal) {
    _disconnectP2();
    P2.shipX = W * 3 / 4;
    if (snapReveal) {
      P2.shipY = _shipSnapY();
      _p2SnapReveal = true;
      _p2BottomEntry = false;
    } else {
      P2.shipY = H + 100;
      _p2BottomEntry = true;
    }
    fetchP2Stats();
    p2StatsPollTimer = setInterval(fetchP2Stats, 1000);
    _openP2Events();
  }

  function _openP2Events() {
    if (P2.evtSource) { P2.evtSource.close(); P2.evtSource = null; }
    P2.evtSource = new EventSource('/api/pihole2/events');
    P2.evtSource.onmessage = e => {
      try {
        const evts = JSON.parse(e.data);
        if (Array.isArray(evts)) {
          P2.queue.push(...evts);
          if (P2.queue.length > 200) P2.queue.splice(0, P2.queue.length - 200);
          if (!_p2ShipVisible) _p2Reveal();
        }
      } catch {}
    };
    // The browser retries a dropped connection by itself, but gives up for good on an error page (a proxy while the
    // server restarts).
    const src = P2.evtSource;
    src.onerror = () => { if (src.readyState === 2) setTimeout(() => { if (active && P2.evtSource === src) _openP2Events(); }, 5000); };
  }

  async function _init2P(isInitialLoad) {
    try {
      const s = await fetch('/api/2p/status', { signal: AbortSignal.timeout(1800) }).then(r => r.json());
      const newMode = s.mode === 'local' ? 'local' : 'off';
      const wasOff = twoPlayerMode === 'off';
      const modeChanged = newMode !== twoPlayerMode;
      const _prevHudSH = hudSH;
      twoPlayerMode = newMode;
      resize(modeChanged && active && !isInitialLoad);
      if (modeChanged && active && !isInitialLoad) {
        HUD.slideFrom = _prevHudSH;
        HUD.slideTo = hudSH;
        HUD.slideAt = performance.now();
      }
      if (newMode === 'local') {
        _connectP2Local(isInitialLoad);
        P2.shipX = W * 3 / 4;
        if (wasOff && !isInitialLoad) { _2pBannerAt = performance.now(); }
      }
    } catch {}
  }

  function resize(skipShipSnap) {
    safeBottom = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--sab')) || 0;
    safeTop = parseInt(getComputedStyle(document.documentElement).getPropertyValue('--sat')) || 0;
    // Render the backing store at physical-pixel resolution so fractional OS/browser
    // scaling (e.g. Windows 150% => devicePixelRatio 1.5) stays crisp instead of the
    // browser nearest-neighbor upscaling a CSS-resolution canvas into uneven blocks.
    // At devicePixelRatio 1 (100% scaling) this is a no-op: _dpr=1, transform=identity.
    // Cap at 3 to bound the backing-store size on very high-DPR displays.
    _dpr = Math.min(window.devicePixelRatio || 1, 3);
    W = window.innerWidth; H = window.innerHeight;
    canvas.width = Math.round(W * _dpr); canvas.height = Math.round(H * _dpr);
    canvas.style.width = W + 'px'; canvas.style.height = H + 'px';
    // All game coordinates stay in CSS pixels; the transform maps them to device pixels.
    ctx.setTransform(_dpr, 0, 0, _dpr, 0, 0);
    P1._carrierSmoothX = twoPlayerMode !== 'off' ? W * 0.50 : W * 0.40;
    P2._carrierSmoothX = W * 0.80;
    const _2pH = twoPlayerMode !== 'off' ? (W < 480 ? 66 : W < 660 ? 76 : 86) : 0;
    hudSH = _2pH > 0 ? _2pH * 2 + 1 : (W < 480 ? 84 : W < 660 ? 94 : 108);
    // Carrier rest Y for the new viewport; docked-ship bay offsets hang off this.
    const _restY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;

    // A docked ship must be snapped onto its bay on the re-centered carrier, not
    // reset to the free-flight position, or it lands off the carrier after a resize.
    const _p1Docked = (P1.carrierState === 'arriving' || P1.carrierState === 'present') && (shipPowerState === 'down' || shipPowerState === 'startup');
    if (_p1Docked) {
      P1.carrierRestY = _restY;
      if (P1.carrierState === 'present') P1.carrierY = _restY;
      const _bi = CARRIER_SHIP_ORDER.indexOf(P1.currentShip);
      P1.shipX = P1._carrierSmoothX + (_bi >= 0 ? CARRIER_BAY_DX[_bi] : 0);
      P1.shipY = _restY + (_bi >= 0 ? CARRIER_BAY_DY[_bi] : 0);
    } else {
      if (!skipShipSnap) P1.shipX = twoPlayerMode !== 'off' ? W / 4 : W / 2;
      P1.shipY = _shipSnapY();
    }

    // P2 shares the main carrier in 2P, has its own in 1P.
    const _p2Own = twoPlayerMode === 'off';
    if (_p2Own) P2.carrierRestY = _restY;
    const _p2CarrierSt = _p2Own ? P2.carrierState : P1.carrierState;
    const _p2Docked = _p2ShipVisible && P2.blockingEnabled === false && (_p2CarrierSt === 'arriving' || _p2CarrierSt === 'present');
    if (_p2Docked) {
      if (_p2Own && _p2CarrierSt === 'present') P2.carrierY = _restY;
      const _p2cx = _p2Own ? P2._carrierSmoothX : P1._carrierSmoothX;
      const _p2bi = CARRIER_SHIP_ORDER.indexOf(P2.currentShip);
      P2.shipX = _p2cx + (_p2bi >= 0 ? CARRIER_BAY_DX[_p2bi] : 0);
      P2.shipY = _restY + (_p2bi >= 0 ? CARRIER_BAY_DY[_p2bi] : 0);
    } else {
      P2.shipX = W * 3 / 4;
      if (_p2ShipVisible && P2.carrierState === 'none') P2.shipY = _shipSnapY();
    }

    // Crew coordinates are anchored to the old carrier position; drop them so they
    // re-emerge cleanly at the new hatch instead of floating off the carrier.
    P1.crewMembers = []; P1.crewNextSpawn = 0; P1.lastFuelAt = 0;
    P2.crewMembers = []; P2.crewNextSpawn = 0; P2.lastFuelAt = 0;

    // Settings button centered on the full HUD strip
    if (settingsBtnEl) settingsBtnEl.style.bottom = Math.round(hudSH / 2 - 10 + safeBottom) + 'px';
  }
  window.addEventListener('resize', () => { if (active) resize(); });
  document.addEventListener('dragstart', e => e.preventDefault());
  document.addEventListener('contextmenu', e => e.preventDefault());

  // ── Public API ────────────────────────────────────────────────────
  window.enterPiholeMode = function() {
    if (_exitTimer !== null) { clearTimeout(_exitTimer); _exitTimer = null; active = false; }
    if (active) return;
    active = true;
    canvas.tabIndex = -1;
    canvas.focus({ preventScroll: true });
    resize();
    canvas.style.opacity = '0';
    canvas.style.zIndex = '15';   // ensure it's above the dash when entering
    document.body.classList.add('pihole-mode');
    if (window._startZenFade) window._startZenFade(true);
    _gunnerRelease(); gunner.flying = gunner.parked = false; gunner.inputAt = -Infinity;
    P1.entities.length = 0; P1.lasers.length = 0; explosions.length = 0; P1.queue.length = 0;
    P2.entities.length = 0; P2.lasers.length = 0; P2.queue.length = 0;
    domainFragments.length = 0; debris.length = 0; chainRings.length = 0;
    drone.state = 'docked'; drone.x = 0; drone.y = 0; drone.lastFire = 0;
    drone.side = 0; drone.angle = 0; drone.targetX = null; drone.targetY = null;
    drone.deployedAt = 0; drone.recallAt = 0;
    droneMissiles.length = 0;
    drone2.state = 'docked'; drone2.x = 0; drone2.y = 0; drone2.lastFire = 0;
    drone2.side = 0; drone2.angle = 0; drone2.targetX = null; drone2.targetY = null;
    drone2.deployedAt = 0; drone2.recallAt = 0;
    drone2Missiles.length = 0;
    P1.hudGravity = null;
    P1.hudStats = { blocked: null, queries: null, no_error: null, percent: null };
    _p1ShipVisible = false;
    if (hudStatsPollTimer) { clearInterval(hudStatsPollTimer); hudStatsPollTimer = null; }
    P1.gravityState = 'idle'; P1.gravityDoneAt = 0;
    if (P1.gravityPollTimer) { clearTimeout(P1.gravityPollTimer); P1.gravityPollTimer = null; }
    P1.blockingEnabled = null; // preserve blockingOffAt/blockingDuration so active timers survive exit/re-enter
    blockingCmdExpected = null; blockingCmdDeadline = 0;
    shipPowerState = 'up'; P1.startupAt = 0; P1.lastEnemyAt = 0;
    gunCheckState = 0; P1.gunCheckFiredAt = [0, 0];
    P1.carrierState = 'none'; P1.carrierY = 0; P1.carrierRestY = 0; P1.carrierArrivingAt = 0; P1.carrierLeavingAt = 0; P1.launchAt = 0;
    P1.shieldMenuOpen = false; P1.shieldMenuItems = []; P1.shieldHovered = false;
    P1.shipMenuOpen = false; P1.shipMenuItems = []; P1.shipMenuHovered = false;
    settingsMenuOpen = false; HUD.settingsMenuItems = [];
    P2.hudGravity = null; P2.gravityState = 'idle'; P2.gravityDoneAt = 0;
    P2.shieldMenuOpen = false; P2.shieldMenuItems = []; P2.shieldHovered = false; P2.shieldMenuPopupBox = null;
    P2.shipMenuOpen = false; P2.shipMenuItems = []; P2.shipMenuHovered = false; P2.shipMenuPopupBox = null;
    P2.arrowHovered = false;
    { const _s2 = _storeGet('localStorage', 'ph_p2_ship'); P2.currentShip = (_s2 && _SHIP_CONFIGS[_s2]) ? _s2 : 'falcon'; }
    if (settingsBtnEl) { settingsBtnEl.style.display = 'block'; settingsBtnEl.classList.remove('menu-open'); }
    { const _s = _storeGet('localStorage', 'ph_ship'); P1.currentShip = (_s && _SHIP_CONFIGS[_s]) ? _s : 'protector'; } P1.warpState = 'none'; P1.warpAt = 0; P1.warpNextShip = null; P1.warpPrevShip = null;
    shakeAt = 0; shakeDur = 0; shakeAmp = 0;
    mouseX = -1; mouseY = -1;
    // Restore timed-block state that may have been set before navigating away
    _firstEnterFetch = true;
    let _saved = null;
    try { _saved = JSON.parse(_storeGet('sessionStorage', 'ph_block_timer') || 'null'); } catch {}
    if (_saved && _saved.duration > 0) {
      const _elapsed = Date.now() - _saved.wallOffAt;
      if (_elapsed < _saved.duration) {
        P1.blockingOffAt = performance.now() - _elapsed;
        P1.blockingDuration = _saved.duration;
        shipPowerState = 'down';
        // Blocking was already off before we arrived - snap carrier/ship to docked state
        P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
        P1.carrierY = P1.carrierRestY;
        P1.carrierState = 'present';
        { const _bi = CARRIER_SHIP_ORDER.indexOf(P1.currentShip); P1.shipX = P1._carrierSmoothX + (_bi >= 0 ? CARRIER_BAY_DX[_bi] : 0); P1.shipY = P1.carrierRestY + (_bi >= 0 ? CARRIER_BAY_DY[_bi] : 0); }
        _firstEnterFetch = false;
      } else {
        _storeDel('sessionStorage', 'ph_block_timer');
      }
    }
    function fetchPiholeStats() {
      fetch('/api/pihole/stats', { signal: AbortSignal.timeout(1800) }).then(r => r.json()).then(d => {
        if (PROVIDER === '' && d.provider) { location.reload(); return; }
        if (d.gravity != null) P1.hudGravity = d.gravity;
        // Reconciliation: while a local toggle is pending, a poll still reflecting
        // the pre-toggle state is stale. Ignore it until the backend catches up
        // (or the deadline lapses) so it can't spuriously flip shipPowerState.
        if (blockingCmdExpected !== null && d.blocking != null) {
          if (d.blocking === blockingCmdExpected || performance.now() >= blockingCmdDeadline) blockingCmdExpected = null;
          else d = { ...d, blocking: null };
        }
        if (d.blocking != null) {
          const _wasFirst = _firstEnterFetch;
          if (_firstEnterFetch) _firstEnterFetch = false;
          const _prev = P1.blockingEnabled;
          P1.blockingEnabled = d.blocking;
          // Stamp the off-transition once (not every poll) so the crew timer runs.
          // Already-off on first load: backdate so crew can emerge promptly.
          if (!d.blocking && _prev !== false) P1.blockingOffSince = _wasFirst ? performance.now() - 30000 : performance.now();
          if (!d.blocking && !_wasFirst && _prev !== false) {
            P1.shieldMenuOpen = false;
            P1.shipMenuOpen = false; P1.shipMenuItems = [];
            settingsMenuOpen = false;
            _closeSettingsBtnAnimated();
          }
          if (!d.blocking) {
            // Recalibrate countdown from Pi-hole's timer whenever blocking is off with a known duration
            if (d.block_timer > 0) {
              P1.blockingOffAt = performance.now();
              P1.blockingDuration = d.block_timer * 1000;
            }
            if (_wasFirst && shipPowerState === 'up') {
              // Blocking was already off when we arrived - snap to docked, skip animation
              shipPowerState = 'down';
              if (P1.shipQuote) P1.shipQuote.shownAt = performance.now() - 3000;
              P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
              P1.carrierY = P1.carrierRestY;
              P1.carrierState = 'present';
              { const _bi = CARRIER_SHIP_ORDER.indexOf(P1.currentShip); P1.shipX = P1._carrierSmoothX + (_bi >= 0 ? CARRIER_BAY_DX[_bi] : 0); P1.shipY = P1.carrierRestY + (_bi >= 0 ? CARRIER_BAY_DY[_bi] : 0); }
            } else if (!_wasFirst && shipPowerState === 'up') {
              shipPowerState = 'down';
              if (P1.shipQuote) P1.shipQuote.shownAt = performance.now() - 3000;
              if (drone.state !== 'docked') drone.state = 'docking';
              if (drone2.state !== 'docked') drone2.state = 'docking';
            }
          } else if (_prev === false && !_wasFirst && shipPowerState === 'down') {
            // Blocking re-enabled remotely - start startup; carrier departs when startup completes (same as normal flow)
            P1.blockingDuration = 0;
            _storeDel('sessionStorage', 'ph_block_timer');
            gunCheckState = 0; P1.gunCheckFiredAt = [0, 0];
            P1.shipMenuOpen = false; P1.shipMenuItems = [];
            settingsMenuOpen = false;
            // No classList.remove here - button is about to fade via _btnHide; removing now would flash X→burger while fading
            shipPowerState = 'startup'; P1.startupAt = performance.now();
          }
        }
        if (d.blocked != null) P1.hudStats.blocked = d.blocked;
        if (d.queries != null) P1.hudStats.queries = d.queries;
        if (d.no_error != null) P1.hudStats.no_error = d.no_error;
        if (d.percent != null) P1.hudStats.percent = d.percent;
        if (!_p1ShipVisible && (d.blocking != null || d.blocked != null || d.queries != null)) _p1Reveal();
      }).catch(() => {});
    }
    if (settingsBtnEl) settingsBtnEl.style.display = 'block';
    fetchPiholeStats();
    hudStatsPollTimer = setInterval(fetchPiholeStats, 1000);
    if (_onVisible) document.removeEventListener('visibilitychange', _onVisible);
    _onVisible = function() {
      if (document.visibilityState !== 'visible') return;
      clearSpriteCache();
      fetchPiholeStats();
      if (!P1.evtSource) connect();
      if (hudStatsPollTimer) { clearInterval(hudStatsPollTimer); }
      hudStatsPollTimer = setInterval(fetchPiholeStats, 1000);
      if (p2StatsPollTimer) { fetchP2Stats(); clearInterval(p2StatsPollTimer); p2StatsPollTimer = setInterval(fetchP2Stats, 1000); }
      if (active) { if (_rafId !== null) cancelAnimationFrame(_rafId); _rafId = requestAnimationFrame(tick); }
    };
    document.addEventListener('visibilitychange', _onVisible);
    // Also clear on window focus: tab may stay visible all day while machine idles,
    // skipping visibilitychange entirely, yet the browser can still reclaim GPU-backed
    // canvas memory. Focus fires when the user returns and is cheap to handle.
    if (_onFocus) window.removeEventListener('focus', _onFocus);
    _onFocus = () => {
      clearSpriteCache();
      fetchPiholeStats();
      if (!P1.evtSource) connect();
      if (hudStatsPollTimer) clearInterval(hudStatsPollTimer);
      hudStatsPollTimer = setInterval(fetchPiholeStats, 1000);
      if (p2StatsPollTimer) { fetchP2Stats(); clearInterval(p2StatsPollTimer); p2StatsPollTimer = setInterval(fetchP2Stats, 1000); }
      if (active) { if (_rafId !== null) cancelAnimationFrame(_rafId); _rafId = requestAnimationFrame(tick); }
    };
    window.addEventListener('focus', _onFocus);
    // Sleep/wake detection: neither visibilitychange nor focus fires when the machine
    // sleeps while the tab stays focused. A timer that fires significantly late means
    // the machine woke from sleep -- rebuild the sprite cache, revive the RAF loop,
    // and restart SSE + stats polling which may have dropped during the sleep.
    if (_sleepCheckTimer) clearInterval(_sleepCheckTimer);
    let _sleepCheckLast = Date.now();
    _sleepCheckTimer = setInterval(() => {
      const now = Date.now();
      if (now - _sleepCheckLast > 12000) {
        clearSpriteCache();
        fetchPiholeStats();
        if (!P1.evtSource) connect();
        if (hudStatsPollTimer) clearInterval(hudStatsPollTimer);
        hudStatsPollTimer = setInterval(fetchPiholeStats, 1000);
        if (p2StatsPollTimer) { fetchP2Stats(); clearInterval(p2StatsPollTimer); p2StatsPollTimer = setInterval(fetchP2Stats, 1000); }
        if (active) { if (_rafId !== null) cancelAnimationFrame(_rafId); _rafId = requestAnimationFrame(tick); }
      }
      _sleepCheckLast = now;
    }, 4000);
    connect();
    if (window.TWO_PLAYER_ENABLED !== false) _init2P(true);
    requestAnimationFrame(t => {
      lastT = t; P1.lastSpawn = t;
      canvas.style.opacity = '1';  // triggers the 0.6s transition after first paint
      _rafId = requestAnimationFrame(tick);
    });
  };

  window.exitPiholeMode = function() {
    if (!active) return;
    if (window.close2PModal) window.close2PModal();
    _disconnectP2();
    twoPlayerMode = 'off'; _2pBannerAt = 0;
    canvas.style.opacity = '0';
    canvas.style.zIndex = '1';    // drop below dashboard so it fades under, not over
    document.body.classList.remove('pihole-mode');
    if (window._startZenFade) window._startZenFade(false);
    if (hudStatsPollTimer) { clearInterval(hudStatsPollTimer); hudStatsPollTimer = null; }
    if (P1.gravityPollTimer) { clearTimeout(P1.gravityPollTimer); P1.gravityPollTimer = null; }
    P1.gravityState = 'idle'; P1.arrowHovered = false;
    P1.shieldMenuOpen = false; P1.shieldHovered = false; P1.shieldMenuItems = [];
    P1.shipMenuOpen = false; P1.shipMenuHovered = false; P1.shipMenuItems = [];
    settingsMenuOpen = false; HUD.settingsMenuItems = [];
    P2.shieldMenuOpen = false; P2.shieldMenuItems = []; P2.shipMenuOpen = false; P2.shipMenuItems = [];
    if (settingsBtnEl) { settingsBtnEl.style.display = 'none'; settingsBtnEl.classList.remove('menu-open'); }
    P1.warpState = 'none'; P1.warpNextShip = null;
    P1.blockingEnabled = null; // preserve blockingOffAt/blockingDuration so active timers survive exit/re-enter
    canvas.style.cursor = '';
    if (P1.evtSource) { P1.evtSource.close(); P1.evtSource = null; }
    if (_onVisible) { document.removeEventListener('visibilitychange', _onVisible); _onVisible = null; }
    if (_onFocus) { window.removeEventListener('focus', _onFocus); _onFocus = null; }
    if (_sleepCheckTimer) { clearInterval(_sleepCheckTimer); _sleepCheckTimer = null; }
    _exitTimer = setTimeout(() => {
      _exitTimer = null;
      active = false; if (_rafId !== null) { cancelAnimationFrame(_rafId); _rafId = null; }
      ctx.clearRect(0, 0, W, H);
      shipPowerState = 'up'; gunCheckState = 0; P1.lastEnemyAt = 0;
      P1.carrierState = 'none'; P1.carrierY = 0; P1.carrierRestY = 0;
      P1.entities.length = 0; P1.lasers.length = 0; explosions.length = 0; P1.queue.length = 0;
      P2.entities.length = 0; P2.lasers.length = 0; P2.queue.length = 0;
      domainFragments.length = 0; debris.length = 0; chainRings.length = 0;
      drone.state = 'docked'; drone.angle = 0; drone.targetX = null; drone.targetY = null;
      drone.deployedAt = 0; drone.recallAt = 0;
      droneMissiles.length = 0;
      drone2.state = 'docked'; drone2.angle = 0; drone2.targetX = null; drone2.targetY = null;
      drone2.deployedAt = 0; drone2.recallAt = 0;
      drone2Missiles.length = 0;
      canvas.style.zIndex = '';   // restore to CSS default (15) for next session
    }, 650);
  };

  // ── Blocking toggle ───────────────────────────────────────────────
  function setBlocking(enable, timerSec = null) {
    P1.blockingEnabled = enable;
    // Arm the reconciliation guard: suppress stale polls until the backend
    // reports this value (or the 4s deadline lapses if the toggle silently failed).
    blockingCmdExpected = enable; blockingCmdDeadline = performance.now() + 4000;
    P1.shieldMenuOpen = false;
    if (!enable) {
      P1.blockingOffAt = performance.now();
      P1.blockingOffSince = performance.now();
      P1.blockingDuration = timerSec ? timerSec * 1000 : 0;
      if (P1.blockingDuration > 0)
        _storeSet('sessionStorage', 'ph_block_timer', JSON.stringify({ wallOffAt: Date.now(), duration: P1.blockingDuration }));
      shipPowerState = 'powerdown'; P1.powerdownAt = performance.now();
      // If the ship is embiggened (triple-click egg), shrink it back with the bouncy
      // animation during the powerdown hold so it docks at normal size.
      if (shipEggBig || shipEggTo > 1) {
        shipEggBig = false; shipEggFrom = shipEggScale; shipEggTo = 1; shipEggAnimAt = performance.now();
      }
      if (P1.shipQuote) P1.shipQuote.shownAt = performance.now() - 3000;
      if (drone.state !== 'docked') drone.state = 'docking';
      if (drone2.state !== 'docked') drone2.state = 'docking';
    } else {
      P1.blockingDuration = 0;
      _storeDel('sessionStorage', 'ph_block_timer');
      gunCheckState = 0; P1.gunCheckFiredAt = [0, 0];
      shipPowerState = 'startup'; P1.startupAt = performance.now();
      if (P1.carrierState === 'arriving' && (twoPlayerMode === 'off' || P2.blockingEnabled !== false)) {
        P1.carrierState = 'leaving'; P1.carrierLeavingAt = performance.now(); P1.launchAt = performance.now();
      }
    }
    fetch('/api/pihole/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enable, timer: timerSec }),
    }).then(r => r.json()).then(d => {
      if ('blocking' in d) {
        // Server disagrees with the request (rejected/failed) -> drop the guard and
        // let reality win; agrees -> keep it armed until a poll confirms.
        if (d.blocking !== blockingCmdExpected) blockingCmdExpected = null;
        P1.blockingEnabled = d.blocking;
        if (!P1.blockingEnabled && shipPowerState === 'startup') shipPowerState = 'down';
      }
    }).catch(() => {});
  }

  // ── Gravity update ────────────────────────────────────────────────
  // Kicks off `P`'s gravity/filter update, then polls that player's stats until
  // the list count actually changes (or 25s elapses) before reporting 'done'.
  function triggerGravityUpdate(P) {
    const prevGravity = P.hudGravity;
    const triggeredAt = performance.now();
    P.gravityState = 'updating';
    fetch(`/api/${P.api}/gravity-update`, { method: 'POST', headers: { 'Content-Type': 'application/json' } })
      .then(r => r.json())
      .then(d => {
        if (d.error || !d.ok) { P.gravityState = 'idle'; return; }
        let polls = 0;
        function poll() {
          if (!active || P.gravityState !== 'updating') return;
          if (polls++ > 40) { P.gravityState = 'idle'; return; }
          fetch(`/api/${P.api}/stats`, { signal: AbortSignal.timeout(4000) })
            .then(r => r.json())
            .then(d => {
              const elapsed = performance.now() - triggeredAt;
              const countChanged = d.gravity != null && d.gravity !== prevGravity;
              const minWaitPassed = elapsed > 25000;
              if (countChanged || (d.gravity != null && minWaitPassed)) {
                if (d.gravity != null) P.hudGravity = d.gravity;
                P.gravityState = 'done';
                P.gravityDoneAt = performance.now();
              } else {
                P.gravityPollTimer = setTimeout(poll, 3000);
              }
            })
            .catch(() => { P.gravityPollTimer = setTimeout(poll, 5000); });
        }
        P.gravityPollTimer = setTimeout(poll, 4000);
      })
      .catch(() => { P.gravityState = 'idle'; });
  }

  function setP2Blocking(enable, timerSec = null) {
    const _prevP2 = P2.blockingEnabled;
    // Arm the reconciliation guard: suppress stale polls until the backend reports
    // this value (or the deadline lapses if the toggle silently failed).
    p2CmdExpected = enable; p2CmdDeadline = performance.now() + 4000;
    P2.blockingEnabled = enable;
    if (enable === false && _prevP2 !== false) P2.blockingOffSince = performance.now();
    if (enable === false && timerSec > 0) { P2.blockingOffAt = performance.now(); P2.blockingDuration = timerSec * 1000; }
    else if (enable === true) { P2.blockingDuration = 0; }
    if (enable === true && _prevP2 === false) { const _now = performance.now(); P2.startupAt = _now; P2.powerdownAt = 0; P2.gunCheckFiredAt[0] = 0; P2.gunCheckFiredAt[1] = 0; const _p2rc = twoPlayerMode !== 'off' ? P1.carrierState : P2.carrierState; if (_p2rc === 'none') chainRings.push({ x: P2.shipX, y: P2.shipY, born: _now, dur: 380, maxR: 90, col1: 'rgba(180,220,255,0.9)', colS: 'rgba(120,180,255,0.7)' }); }
    if (enable === false) { P2.startupAt = 0; P2.launchAt = 0; if (_prevP2 === true) P2.powerdownAt = performance.now(); }
    if (twoPlayerMode === 'off' && _prevP2 !== false && enable === false && _p2ShipVisible && P2.carrierState === 'none') {
      P2.carrierState = 'arriving'; P2.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
      P2.carrierY = H + 240; P2.carrierArrivingAt = performance.now();
    }
    if (twoPlayerMode !== 'off' && _prevP2 !== false && enable === false && _p2ShipVisible && P1.carrierState === 'none') {
      P1.carrierState = 'arriving'; P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10;
      P1.carrierY = H + 240; P1.carrierArrivingAt = performance.now();
    }
    P2.shieldMenuOpen = false;
    fetch('/api/pihole2/toggle', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enable, timer: timerSec }),
    }).then(r => r.json()).then(d => {
      if ('blocking' in d) {
        // If the server disagrees with what we asked (toggle rejected/failed),
        // the command didn't take: drop the guard and let reality win. If it
        // agrees, keep the guard armed until a stats poll confirms, covering the
        // Pi-hole propagation window.
        if (d.blocking !== p2CmdExpected) p2CmdExpected = null;
        const _pb2 = P2.blockingEnabled; P2.blockingEnabled = d.blocking;
        if (d.blocking === true && _pb2 === false && P2.startupAt === 0 && P2.launchAt === 0) { const _now = performance.now(); P2.startupAt = _now; P2.powerdownAt = 0; P2.gunCheckFiredAt[0] = 0; P2.gunCheckFiredAt[1] = 0; const _p2rc = twoPlayerMode !== 'off' ? P1.carrierState : P2.carrierState; if (_p2rc === 'none') chainRings.push({ x: P2.shipX, y: P2.shipY, born: _now, dur: 380, maxR: 90, col1: 'rgba(180,220,255,0.9)', colS: 'rgba(120,180,255,0.7)' }); }
        if (d.blocking === false && _pb2 !== false) { P2.startupAt = 0; P2.launchAt = 0; if (_pb2 === true) P2.powerdownAt = performance.now(); }
        if (twoPlayerMode === 'off' && _pb2 !== false && d.blocking === false && _p2ShipVisible && P2.carrierState === 'none') { P2.carrierState = 'arriving'; P2.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10; P2.carrierY = H + 240; P2.carrierArrivingAt = performance.now(); }
        if (twoPlayerMode !== 'off' && _pb2 !== false && d.blocking === false && _p2ShipVisible && P1.carrierState === 'none') { P1.carrierState = 'arriving'; P1.carrierRestY = (H - hudSH - safeBottom) - Math.round(CARRIER_BMP.length * CARRIER_PX / 2) - 10; P1.carrierY = H + 240; P1.carrierArrivingAt = performance.now(); }
      }
    }).catch(() => {});
  }

  // A box with no size hasn't been laid out yet (they all start at 0,0 0x0), so nothing is in it;
  // otherwise a pointer at the top-left corner before the first HUD layout hovers or clicks them all.
  function _inBox(mx, my, box) {
    return box.w > 0 && box.h > 0 && mx >= box.x && mx <= box.x + box.w && my >= box.y && my <= box.y + box.h;
  }

  function _closeSettingsBtnAnimated() {
    if (!settingsBtnEl || !settingsBtnEl.classList.contains('menu-open')) return;
    // Freeze the current animated transform on each span so the CSS transition
    // has a real start value to animate from (animation overrides transition otherwise).
    const spans = settingsBtnEl.querySelectorAll('span');
    spans.forEach(s => { s.style.transform = getComputedStyle(s).transform; });
    settingsBtnEl.classList.remove('menu-open');
    settingsBtnEl.getBoundingClientRect(); // force reflow
    spans.forEach(s => { s.style.transform = ''; });
  }

  canvas.addEventListener('click', e => {
    if (!active) return;
    if (gunner.swallowClick) { gunner.swallowClick = false; return; }   // the end of a steering drag, not a click
    const rect = canvas.getBoundingClientRect();
    const mx = e.clientX - rect.left, my = e.clientY - rect.top;
    // When the HUD is auto-hidden, the first click in the bottom band just summons
    // it back rather than firing an unseen control underneath.
    if (hudAutoHide && !HUD.visible && my >= H - hudSH - safeBottom - 50) {
      HUD.revealAt = performance.now();
      e.stopPropagation();
      return;
    }
    const _isP2Active = twoPlayerMode !== 'off' && _p2ShipVisible;

    // Settings menu open - click toggles a setting or dismisses
    if (settingsMenuOpen) {
      e.stopPropagation();
      // Background flyouts take priority and stay open after a pick (so you can compare).
      // Sky cascade first (it sits on top of / beside the mode flyout).
      if (bgSkyOpen) {
        for (const it of HUD.bgSkyItems) {
          if (_inBox(mx, my, it.hitbox)) { _applyBgPreset(it.key); return; }
        }
        if (HUD.bgSkyBox && _inBox(mx, my, HUD.bgSkyBox)) return;   // padding click: consume
      }
      if (bgMenuOpen) {
        for (const it of HUD.bgModeItems) {
          if (_inBox(mx, my, it.hitbox)) {
            if (it.disabled) return;                // CUSTOM with no BG_IMAGE: inert, keep menu open
            _applyBgMode(it.key);
            bgSkyOpen = (it.key === 'starfield');   // STARFIELD reveals the sky cascade; others hide it
            return;
          }
        }
        if (HUD.bgModeBox && _inBox(mx, my, HUD.bgModeBox)) return;
      }
      for (const item of HUD.settingsMenuItems) {
        if (_inBox(mx, my, item.hitbox)) {
          if (item.key !== 'bg-mode') { bgMenuOpen = false; bgSkyOpen = false; }
          if      (item.key === 'friendlies')  { showFriendlies = !showFriendlies; _saveDisplaySettings(); }
          else if (item.key === 'domain')      { showDomain     = !showDomain;     _saveDisplaySettings(); }
          else if (item.key === 'client')      { showClient     = !showClient;     _saveDisplaySettings(); }
          else if (item.key === 'crt') {
            crtEnabled = !crtEnabled;
            _saveDisplaySettings();
            if (crtEnabled) {
              document.body.classList.remove('crt-cooling');
              document.body.classList.add('crt-on', 'crt-warming'); // fade the filter in with the flash
              _playCrtOneShot(crtPowerEl, 'on');
              window.PhSound.ui('crtOn');
            } else if (!crtPowerEl) {
              document.body.classList.remove('crt-on', 'crt-warming', 'crt-cooling'); // no element -> drop now
            } else {
              document.body.classList.remove('crt-warming');
              document.body.classList.add('crt-cooling');        // keep crt-on; fade out with the collapse
              _playCrtOneShot(crtPowerEl, 'off');
              window.PhSound.ui('crtOff');
            }
          }
          else if (item.key === 'autohide')    { hudAutoHide     = !hudAutoHide; HUD.revealAt = performance.now(); _saveDisplaySettings(); }
          else if (item.key === 'gunner')      { _setGunnerMode(!gunnerMode); _saveDisplaySettings(); }
          else if (item.key === 'bg-mode')     { bgMenuOpen = !bgMenuOpen; if (!bgMenuOpen) bgSkyOpen = false; }
          else if (item.key === 'read-time')   { readLevel = item.level != null ? item.level : (readLevel + 1) % READ_LEVELS.length; _saveDisplaySettings(); }
          else if (item.key === 'settings') {
            settingsMenuOpen = false;
            _closeSettingsBtnAnimated();
            if (window.PhSettings) window.PhSettings.open();
          }
          else if (item.key === 'pihole-link') {
            const url = phLinkEl ? phLinkEl.dataset.href : null;
            if (url && /^https?:\/\//i.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
            settingsMenuOpen = false;
            _closeSettingsBtnAnimated();
          }
          else if (item.key === 'pihole-link-2') {
            const url2 = window.P2_DASHBOARD;
            if (url2 && /^https?:\/\//i.test(url2)) window.open(url2, '_blank', 'noopener,noreferrer');
            settingsMenuOpen = false;
            _closeSettingsBtnAnimated();
          }
          return;
        }
      }
      if (HUD.settingsMenuPopupBox && _inBox(mx, my, HUD.settingsMenuPopupBox)) { bgMenuOpen = false; bgSkyOpen = false; return; }
      settingsMenuOpen = false;
      bgMenuOpen = false; bgSkyOpen = false;
      _closeSettingsBtnAnimated();
      // fall through; let the click reach shield/ship hitboxes
    }

    // P2 ship menu open
    if (P2.shipMenuOpen) {
      e.stopPropagation();
      for (const item of P2.shipMenuItems) {
        if (_inBox(mx, my, item.hitbox)) {
          if (Ships.isEditor(item.ship)) { P2.shipMenuOpen = false; _openHangar(P2, P1); return; }
          if (Ships.isMore(item.ship)) { P2.shipMenuPage++; return; }
          if (!item.active && !item.locked) initWarpOut(P2, item.ship);
          if (item.locked && !item.taken && performance.now() >= missingnoGlitchCooldown) { missingnoGlitchAt = performance.now(); missingnoGlitchCooldown = missingnoGlitchAt + 2200; }
          return;
        }
      }
      if (P2.shipMenuPopupBox && _inBox(mx, my, P2.shipMenuPopupBox)) return;
      P2.shipMenuOpen = false;
      if (_inBox(mx, my, P2.shipMenuHitbox)) return;
    }

    // P2 shield menu open
    if (P2.shieldMenuOpen) {
      e.stopPropagation();
      for (const item of P2.shieldMenuItems) {
        if (_inBox(mx, my, item.hitbox)) { setP2Blocking(false, item.timer); return; }
      }
      if (P2.shieldMenuPopupBox && _inBox(mx, my, P2.shieldMenuPopupBox)) return;
      P2.shieldMenuOpen = false;
      if (_inBox(mx, my, P2.shieldHitbox)) return;
    }

    // Ship menu open - click selects or dismisses; fall through to activate other targets
    if (P1.shipMenuOpen) {
      e.stopPropagation();
      for (const item of P1.shipMenuItems) {
        if (_inBox(mx, my, item.hitbox)) {
          if (Ships.isEditor(item.ship)) { P1.shipMenuOpen = false; _openHangar(P1, P2); return; }
          if (Ships.isMore(item.ship)) { P1.shipMenuPage++; return; }
          if (!item.active && !item.locked) initWarpOut(P1, item.ship);
          if (item.locked && !item.taken && performance.now() >= missingnoGlitchCooldown) { missingnoGlitchAt = performance.now(); missingnoGlitchCooldown = missingnoGlitchAt + 2200; }
          return;
        }
      }
      if (P1.shipMenuPopupBox && _inBox(mx, my, P1.shipMenuPopupBox)) return;
      P1.shipMenuOpen = false;
      if (_inBox(mx, my, P1.shipMenuHitbox)) return; // don't immediately reopen
    }

    // Shield menu open - click selects or dismisses; fall through to activate other targets
    if (P1.shieldMenuOpen) {
      e.stopPropagation();
      for (const item of P1.shieldMenuItems) {
        if (_inBox(mx, my, item.hitbox)) { setBlocking(false, item.timer); return; }
      }
      if (P1.shieldMenuPopupBox && _inBox(mx, my, P1.shieldMenuPopupBox)) return;
      P1.shieldMenuOpen = false;
      if (_inBox(mx, my, P1.shieldHitbox)) return; // don't immediately reopen
    }

    // Ship selector toggle
    if (_inBox(mx, my, P1.shipMenuHitbox) && P1.blockingEnabled === true && shipPowerState === 'up' && P1.warpState === 'none') {
      e.stopPropagation();
      P1.shipMenuOpen = !P1.shipMenuOpen;
      return;
    }

    // Ship body easter egg
    if (_inBox(mx, my, P1.shipBodyHitbox) && P1.warpState === 'none' && shipPowerState === 'up') {
      e.stopPropagation();
      // Quintuple-click within 1000ms embiggens the ship to 3x; it auto-reverts after
      // SHIP_EGG_HOLD on its own. While already big, clicks don't affect the size at all
      // (no re-arm, no shrink) - but a single click still pops a quote, below.
      if (!shipEggBig) {
        const _now = performance.now();
        shipClickTimes = shipClickTimes.filter(_ct => _now - _ct < 1000);
        shipClickTimes.push(_now);
        if (shipClickTimes.length >= 5) {
          shipClickTimes = [];
          shipEggBig = true;
          shipEggFrom = shipEggScale;
          shipEggTo = SHIP_EGG_BIG;
          shipEggAnimAt = _now;
          shipEggBigUntil = _now + SHIP_EGG_HOLD;
        }
      }
      if (SHIP_QUOTES[P1.currentShip].length && !P1.shipQuote && performance.now() >= P1.shipQuoteCooldown) {
        if (P1.shipQuoteDeck.length === 0 || P1.shipQuoteDeckFor !== P1.currentShip) {
          const _src = [...SHIP_QUOTES[P1.currentShip]];
          for (let _i = _src.length - 1; _i > 0; _i--) {
            const _j = Math.floor(Math.random() * (_i + 1));
            [_src[_i], _src[_j]] = [_src[_j], _src[_i]];
          }
          // seam protection: don't let first card of new deck match last shown (same ship reshuffle only)
          if (_src.length > 1 && P1.shipQuoteDeckFor === P1.currentShip && _src[0] === P1.shipQuoteLastShown) {
            const _sw = 1 + Math.floor(Math.random() * (_src.length - 1));
            [_src[0], _src[_sw]] = [_src[_sw], _src[0]];
          }
          P1.shipQuoteDeck = _src;
          P1.shipQuoteDeckFor = P1.currentShip;
        }
        const _chosen = P1.shipQuoteDeck.shift();
        P1.shipQuoteLastShown = _chosen;
        P1.shipQuote = { text: _chosen, shownAt: performance.now() };
      }
      return;
    }

    // P2 ship body easter egg
    if (_p2ShipVisible && _inBox(mx, my, P2.shipBodyHitbox) && P2.warpState === 'none' && P2.blockingEnabled !== false) {
      e.stopPropagation();
      const _p2q = P2.currentShip || 'protector';
      if ((SHIP_QUOTES[_p2q] || SHIP_QUOTES.protector).length && !P2.shipQuote && performance.now() >= P2.shipQuoteCooldown) {
        if (P2.shipQuoteDeck.length === 0 || P2.shipQuoteDeckFor !== _p2q) {
          const _src = [...(SHIP_QUOTES[_p2q] || SHIP_QUOTES.protector)];
          for (let _i = _src.length - 1; _i > 0; _i--) {
            const _j = Math.floor(Math.random() * (_i + 1));
            [_src[_i], _src[_j]] = [_src[_j], _src[_i]];
          }
          if (_src.length > 1 && P2.shipQuoteDeckFor === _p2q && _src[0] === P2.shipQuoteLastShown) {
            const _sw = 1 + Math.floor(Math.random() * (_src.length - 1));
            [_src[0], _src[_sw]] = [_src[_sw], _src[0]];
          }
          P2.shipQuoteDeck = _src;
          P2.shipQuoteDeckFor = _p2q;
        }
        const _chosen = P2.shipQuoteDeck.shift();
        P2.shipQuoteLastShown = _chosen;
        P2.shipQuote = { text: _chosen, shownAt: performance.now() };
      }
      return;
    }

    // Shield toggle - also closes settings menu
    if (!window.READ_ONLY && _inBox(mx, my, P1.shieldHitbox)) {
      e.stopPropagation();
      settingsMenuOpen = false;
      _closeSettingsBtnAnimated();
      if (P1.blockingEnabled === false && shipPowerState === 'down') { setBlocking(true); }
      else if (P1.blockingEnabled === true && shipPowerState === 'up') { P1.shieldMenuOpen = true; }
      return;
    }

    // Gravity arrow
    if (!window.READ_ONLY && P1.gravityState === 'idle' && _inBox(mx, my, P1.arrowHitbox)) {
      e.stopPropagation();
      triggerGravityUpdate(P1);
      return;
    }

    // P2 ship selector toggle
    if (_isP2Active && _inBox(mx, my, P2.shipMenuHitbox) && P2.blockingEnabled === true && P2.warpState === 'none') {
      e.stopPropagation();
      P2.shipMenuOpen = !P2.shipMenuOpen;
      return;
    }

    // P2 shield toggle
    if (!window.READ_ONLY && _isP2Active && _inBox(mx, my, P2.shieldHitbox)) {
      e.stopPropagation();
      if (P2.blockingEnabled === false) setP2Blocking(true);
      else if (P2.blockingEnabled === true) P2.shieldMenuOpen = true;
      return;
    }

    // P2 gravity arrow
    if (!window.READ_ONLY && _isP2Active && P2.gravityState === 'idle' && _inBox(mx, my, P2.arrowHitbox)) {
      e.stopPropagation();
      triggerGravityUpdate(P2);
      return;
    }

    const _scanHit = _scanTargetAt(mx, my, _lastPtrType === 'touch' ? 48 : 34);
    if (_scanHit && window.Scan) {
      e.stopPropagation();
      const { ent: _se, P: _sp } = _scanHit;
      window.Scan.open(_se, mx, my, { api: _sp.api, source: _scanSource(_sp), alive: () => _sp.entities.includes(_se) });
    }
  });

  // Which ad-blocker a scanned ship came from, named the way the HUD names it.
  // Only shown in 2-player mode, where there are two to tell apart.
  function _scanSource(P) {
    if (twoPlayerMode === 'off') return null;
    const two = P === P2;
    const name = two ? P2_PROVIDER_NAME : PROVIDER_NAME;
    const icon = two ? P2_PROVIDER_ICON : PROVIDER_ICON;
    return { name: P2_PROVIDER === PROVIDER ? `${name} ${two ? 2 : 1}` : name, icon };
  }

  // Nearest live ship within reach of a click or tap, on either side.
  function _scanTargetAt(mx, my, reach) {
    if (window.READ_ONLY) return null;
    let best = null, bestD = reach;
    const sides = twoPlayerMode !== 'off' ? [P1, P2] : [P1];
    for (const P of sides) {
      for (const ent of P.entities) {
        if (ent.state === 'shot') continue;
        const d = Math.hypot(ent.x - mx, ent.y - my);
        if (d < bestD) { best = { ent, P }; bestD = d; }
      }
    }
    return best;
  }

  canvas.addEventListener('mousemove', e => {
    if (!active) { P1.arrowHovered = false; P1.shieldHovered = false; P1.shipMenuHovered = false; P2.arrowHovered = false; P2.shieldHovered = false; P2.shipMenuHovered = false; canvas.style.cursor = ''; return; }
    const rect = canvas.getBoundingClientRect();
    mouseX = e.clientX - rect.left; mouseY = e.clientY - rect.top;
    const _p2mv = twoPlayerMode !== 'off' && _p2ShipVisible;
    const _rw = !window.READ_ONLY;
    P1.arrowHovered = _rw && P1.gravityState === 'idle' && _inBox(mouseX, mouseY, P1.arrowHitbox);
    P1.shieldHovered = _rw && _inBox(mouseX, mouseY, P1.shieldHitbox);
    P1.shipMenuHovered = _inBox(mouseX, mouseY, P1.shipMenuHitbox) && P1.blockingEnabled === true && shipPowerState === 'up' && P1.warpState === 'none';
    P2.arrowHovered = _rw && _p2mv && P2.gravityState === 'idle' && _inBox(mouseX, mouseY, P2.arrowHitbox);
    P2.shieldHovered = _rw && _p2mv && _inBox(mouseX, mouseY, P2.shieldHitbox);
    P2.shipMenuHovered = _p2mv && _inBox(mouseX, mouseY, P2.shipMenuHitbox) && P2.blockingEnabled === true && P2.warpState === 'none';
    const overShieldMenu   = P1.shieldMenuOpen   && P1.shieldMenuItems.some(item => _inBox(mouseX, mouseY, item.hitbox));
    const overShipMenu     = P1.shipMenuOpen     && P1.shipMenuItems.some(item => !item.active && !item.locked && _inBox(mouseX, mouseY, item.hitbox));
    const overSettingsMenu = settingsMenuOpen && HUD.settingsMenuItems.some(item => _inBox(mouseX, mouseY, item.hitbox));
    const overBgFlyout     = (bgMenuOpen && HUD.bgModeItems.some(item => !item.disabled && _inBox(mouseX, mouseY, item.hitbox)))
                          || (bgSkyOpen && HUD.bgSkyItems.some(item => _inBox(mouseX, mouseY, item.hitbox)));
    const overP2ShieldMenu = P2.shieldMenuOpen && P2.shieldMenuItems.some(item => _inBox(mouseX, mouseY, item.hitbox));
    const overP2ShipMenu   = P2.shipMenuOpen   && P2.shipMenuItems.some(item => !item.active && !item.locked && _inBox(mouseX, mouseY, item.hitbox));
    canvas.style.cursor = (_scanTargetAt(mouseX, mouseY, 34) || P1.arrowHovered || P1.shieldHovered || overShieldMenu || P1.shipMenuHovered || overShipMenu || overSettingsMenu || overBgFlyout || P2.arrowHovered || P2.shieldHovered || overP2ShieldMenu || P2.shipMenuHovered || overP2ShipMenu) ? 'pointer' : '';
  });

  // HUD auto-hide: any pointer activity in the bottom reveal zone re-arms the idle
  // timer. Pointer Events unify mouse/touch/pen, so touch taps summon the HUD too.
  function _onHudPointer(e) {
    _lastPtrType = e.pointerType || 'mouse';
    HUD.ptrY = e.clientY;
    if (!hudAutoHide) return;
    if (e.clientY >= H - hudSH - safeBottom - 50) HUD.revealAt = performance.now();
  }
  window.addEventListener('pointermove', _onHudPointer, { passive: true });
  window.addEventListener('pointerdown', _onHudPointer, { passive: true });
  // A tiny tick for a click inside an open menu, a moment later so a menu opening or closing plays its own sound instead.
  canvas.addEventListener('click', () => { if (_sfx && _sfx.menu) setTimeout(() => window.PhSound.ui('tick'), 40); });
  // No move event fires once the cursor is outside the window, so forget where it was
  // or the HUD would count it as still hovering. The whole page, not the canvas: the
  // settings button sits on top of the canvas and must keep the HUD up.
  document.documentElement.addEventListener('mouseleave', () => { HUD.ptrY = -1; });

  // Gunner mode input. The mouse only scans; a finger's drag steers, and its tap still scans a ship.
  document.addEventListener('keydown', e => {
    if (!gunnerMode || !active || !GUNNER_KEYS[e.code] || e.ctrlKey || e.altKey || e.metaKey) return;
    if (e.target.closest && e.target.closest('button, a, input, textarea, select')) return;
    if (_gunnerWindowOpen()) return;   // the keys belong to the open window
    e.preventDefault();
    _gunnerInput();
    if (GUNNER_KEYS[e.code] === 'fire' && !e.repeat) gunner.tapped = true;
    gunner.keys.add(e.code);
  });
  // While Cmd is held a Mac never says another key was let go, so Cmd lets go of everything.
  document.addEventListener('keydown', e => { if (e.key === 'Meta') _gunnerRelease(); });
  document.addEventListener('keyup', e => { if (e.key === 'Meta') _gunnerRelease(); else gunner.keys.delete(e.code); });
  window.addEventListener('blur', _gunnerRelease);
  canvas.addEventListener('pointerdown', e => {
    if (!e.isPrimary) return;
    gunner.swallowClick = false;
    if (!gunnerMode || !active || e.pointerType === 'mouse' || e.clientY >= H - hudSH - safeBottom) return;
    if (settingsMenuOpen || P1.shipMenuOpen || P1.shieldMenuOpen || P2.shipMenuOpen || P2.shieldMenuOpen) return;
    gunner.drag = { id: e.pointerId, x: e.clientX, y: e.clientY, lastX: e.clientX, lastY: e.clientY, at: performance.now() };
  });
  canvas.addEventListener('pointermove', e => {
    const d = gunner.drag;
    if (!d || d.id !== e.pointerId) return;
    if (!gunner.steering) {
      if (Math.hypot(e.clientX - d.x, e.clientY - d.y) < GUNNER_DRAG_PX) return;
      _gunnerGrab();
      canvas.setPointerCapture(e.pointerId);
    }
    _gunnerSteer(e.clientX, e.clientY);
  });
  function _gunnerDragEnd(e) {
    if (!gunner.drag || gunner.drag.id !== e.pointerId) return;
    gunner.swallowClick = gunner.steering;
    gunner.drag = null; gunner.steering = false;
  }
  canvas.addEventListener('pointerup', _gunnerDragEnd);
  canvas.addEventListener('pointercancel', _gunnerDragEnd);

  // The settings button sits above the canvas (z-index 16) and captures pointer events,
  // so canvas mousemove never fires while hovering it.
  if (phLinkEl) {
    phLinkEl.addEventListener('mouseenter', () => {
      P1.arrowHovered = false; P1.shieldHovered = false; P1.shipMenuHovered = false;
      P2.arrowHovered = false; P2.shieldHovered = false; P2.shipMenuHovered = false;
      canvas.style.cursor = '';
    });
    phLinkEl.addEventListener('click', () => {
      const url = phLinkEl.dataset.href;
      if (url && /^https?:\/\//i.test(url)) window.open(url, '_blank', 'noopener,noreferrer');
    });
  }
  if (settingsBtnEl) {
    settingsBtnEl.addEventListener('mouseenter', () => {
      P1.arrowHovered = false; P1.shieldHovered = false; P1.shipMenuHovered = false;
      P2.arrowHovered = false; P2.shieldHovered = false; P2.shipMenuHovered = false;
      canvas.style.cursor = '';
    });
    settingsBtnEl.addEventListener('click', e => {
      e.stopPropagation();
      if (!active) return;
      settingsMenuOpen = !settingsMenuOpen;
      bgMenuOpen = false; bgSkyOpen = false;   // never reopen straight into a background flyout
      if (settingsMenuOpen) { settingsBtnEl.classList.add('menu-open'); }
      else { _closeSettingsBtnAnimated(); }
      if (settingsMenuOpen) {
        P1.shieldMenuOpen = false;
        P1.shipMenuOpen = false;
        P2.shieldMenuOpen = false;
        P2.shipMenuOpen = false;
      }
    });
  }

  // Escape: navigates back to return_url with a fade transition when one is configured.
  // Does nothing if return_url is not set. An open scan or settings window takes the first Escape.
  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    if (window.Scan && window.Scan.isOpen()) return;
    if (window.PhSettings && window.PhSettings.isOpen()) return;
    if (window.PhHangar && window.PhHangar.isOpen()) return;
    const ret = (window.BG_CONFIG || {}).return_url;
    if (!ret || /^(javascript|vbscript|data|blob):/i.test(ret.replace(/[\t\n\r]/g, '').replace(/^[\x00-\x20]+/, ''))) return;
    const veil = document.createElement('div');
    veil.dataset.navVeil = '1';
    veil.style.cssText = 'position:fixed;inset:0;background:#000;opacity:0;transition:opacity 180ms linear;z-index:9999;pointer-events:none;';
    document.body.appendChild(veil);
    void veil.offsetWidth;
    veil.style.opacity = '1';
    veil.addEventListener('transitionend', () => { window.location.href = ret; }, { once: true });
  });

  // Restore from browser back-forward cache (e.g. after ESC navigation + back button)
  window.addEventListener('pageshow', e => {
    if (!e.persisted) return;
    document.querySelectorAll('[data-nav-veil]').forEach(el => el.remove());
    active = false;
    if (P1.evtSource) { P1.evtSource.close(); P1.evtSource = null; }
    if (hudStatsPollTimer) { clearInterval(hudStatsPollTimer); hudStatsPollTimer = null; }
    if (P1.gravityPollTimer) { clearTimeout(P1.gravityPollTimer); P1.gravityPollTimer = null; }
    window.enterPiholeMode();
  });

  // ADMIN_KEY: the settings window unlocks or locks this browser and hands over what it may now see.
  // Applied in place, no reload: the live streams reopen so the server sends the matching copy, and on
  // lock anything already here that the compose hides is dropped or blanked.
  window._gameApplyView = function(v) {
    const wasHidden = !!window.HIDE_DOMAIN;
    window.READ_ONLY = !!v.read_only; window.HIDE_CLIENT = !!v.hide_client; window.HIDE_DOMAIN = !!v.hide_domain;
    window.ADMIN = !!v.admin;
    if (window.HIDE_DOMAIN && !wasHidden) { _domainPref = showDomain; showDomain = false; }
    else if (!window.HIDE_DOMAIN && wasHidden) {
      showDomain = _domainPref;
      // Ships already on screen only know their domain's stand-in, which would show as its name.
      for (const P of [P1, P2]) P.queue.length = P.entities.length = 0;
    }
    if (window.HIDE_CLIENT || window.HIDE_DOMAIN) {
      P1.queue.length = 0; P2.queue.length = 0;
      if (window.HIDE_CLIENT) for (const e of [...P1.entities, ...P2.entities]) e.client = '';
    }
    if (!active) return;
    connect();
    if (P2.evtSource) _openP2Events();
  };

  // Called by the settings window (settings.js) when it closes after a 2-player change, so mode changes take effect immediately
  window._game2PReconnect = function() {
    if (!active) return;
    _disconnectP2();
    setTimeout(() => { if (active) _init2P().catch(() => {}); }, 900);
  };

  // ── Test-only hook ─────────────────────────────────────────────────
  // Opt-in (window.__PH_TEST must be set before load); never present in
  // production. Exposes a read-only state snapshot plus direct drivers so the
  // blocking/animation state machine can be exercised without canvas hit-testing.
  if (window.__PH_TEST) {
    window.__phTest = {
      // Written with explicit keys, not shorthand: the fields behind them move
      // into the P1/P2 player objects, and the key names here are the contract
      // the 2P race tests assert on. The shape must not change with them.
      state: () => ({
        blockingEnabled: P1.blockingEnabled,
        shipPowerState: shipPowerState,
        startupAt: P1.startupAt,
        launchAt: P1.launchAt,
        blockingCmdExpected: blockingCmdExpected,
        p2BlockingEnabled: P2.blockingEnabled,
        p2StartupAt: P2.startupAt,
        p2LaunchAt: P2.launchAt,
        p2PowerdownAt: P2.powerdownAt,
        p2CmdExpected: p2CmdExpected,
        carrierState: P1.carrierState,
        twoPlayerMode: twoPlayerMode,
        crewCount: P1.crewMembers.length,
        p2CrewCount: P2.crewMembers.length,
        entities: P1.entities.length,
        p2Entities: P2.entities.length,
        shieldMenu: P1.shieldMenuOpen ? P1.shieldMenuPopupBox : null,
        p2ShieldMenu: P2.shieldMenuOpen ? P2.shieldMenuPopupBox : null,
        shieldItems: (P1.shieldMenuItems || []).map(i => i.hitbox),
        p2ShieldItems: (P2.shieldMenuItems || []).map(i => i.hitbox),
        settingsMenu: settingsMenuOpen ? HUD.settingsMenuPopupBox : null,
        settingsItems: settingsMenuOpen ? HUD.settingsMenuItems.map(i => ({ key: i.key, level: i.level, hitbox: i.hitbox })) : [],
        shipY: P1.shipY, p2ShipY: P2.shipY,
      }),
      // Live ships on one side, for tests that click or tap them (ship scans).
      ships: side => (side === 2 ? P2 : P1).entities.filter(e => e.state !== 'shot')
        .map(e => ({ x: e.x, y: e.y, domain: e.domain, type: e.type, age: performance.now() - e.spawnTime, reply: reply(e), heard: e.voiced ? performance.now() - e.voicedAt : null, label: e.labelAlpha })),
      setBlocking: (e, t = null) => setBlocking(e, t),
      openShieldMenu: (side = 1) => { (side === 2 ? P2 : P1).shieldMenuOpen = true; },
      setP2Blocking: (e, t = null) => setP2Blocking(e, t),
      // Open a canvas-drawn menu directly. Only the settings menu has a DOM
      // affordance (#settings-btn); the rest are canvas hit-tested, so the
      // visual-baseline harness needs a way in that does not depend on hit-box
      // coordinates (which move whenever the HUD layout changes). settings and
      // bg are shared chrome; ship and shield are per-player and live on P1,
      // since the harness only ever drives the left ship's menus. The bg flyout
      // lives inside the settings menu, so it opens both.
      openMenu: (name) => {
        settingsMenuOpen = bgMenuOpen = false;
        P1.shipMenuOpen = P1.shieldMenuOpen = false;
        if (name === 'settings') settingsMenuOpen = true;
        else if (name === 'ship') P1.shipMenuOpen = true;
        else if (name === 'shield') P1.shieldMenuOpen = true;
        else if (name === 'bg') { settingsMenuOpen = true; bgMenuOpen = true; }
      },
      menus: () => ({
        settingsMenuOpen: settingsMenuOpen,
        shipMenuOpen: P1.shipMenuOpen,
        shieldMenuOpen: P1.shieldMenuOpen,
        bgMenuOpen: bgMenuOpen,
      }),
      // Inject a dummy P2 crew member parked at post, to verify it is force-cleared
      // when the shared carrier departs (rather than left orphaned).
      // Placed far from the hatch so it cannot coincidentally reach the hatch and
      // be filtered out within the carrier-leave window; only an explicit clear
      // removes it.
      addP2Crew: () => P2.crewMembers.push({
        type: 'fuel', x: 9000, y: 9000, fromX: 9000, fromY: 9000, state: 'at_post',
        stateAt: performance.now(), wpIdx: 0, waypoints: [], returnPath: [],
        bumpX: 0, bumpY: 0, fleeX: 9000, fleeViaY: 9000, hoseFwdWpIdx: 0,
        spawnedAt: performance.now(), lifetime: 9e9,
      }),
    };
  }
})();
