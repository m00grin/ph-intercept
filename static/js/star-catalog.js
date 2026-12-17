// ── Star color utilities ────────────────────────────────────────────
let STAR_COLORS = {};

function bvToColor(bv) {
  if (bv == null) return null;
  bv = Math.max(-0.4, Math.min(2.0, bv));
  const t = 4600 * (1 / (0.92 * bv + 1.7) + 1 / (0.92 * bv + 0.62));
  if (t >= 30000) return '180, 200, 255'; if (t >= 20000) return '185, 205, 250';
  if (t >= 15000) return '190, 205, 245'; if (t >= 10000) return '195, 208, 240';
  if (t >= 8000)  return '210, 215, 235'; if (t >= 6500)  return '225, 225, 225';
  if (t >= 5500)  return '235, 225, 205'; if (t >= 4500)  return '240, 215, 185';
  if (t >= 3500)  return '235, 200, 160'; return '230, 185, 145';
}
function getStarColor(name, mag, bv) {
  if (name && STAR_COLORS[name]) return STAR_COLORS[name];
  const c = bvToColor(bv); if (c) return c;
  if (mag < 2) return '205, 210, 225'; if (mag < 4) return '210, 210, 215';
  return '212, 210, 208';
}

function magToRadius(mag) {
  if (mag < 0.5) return 2.8; if (mag < 1.5) return 2.2; if (mag < 2.5) return 1.7;
  if (mag < 3.5) return 1.4; if (mag < 4.5) return 1.0; if (mag < 5.5) return 0.7;
  if (mag < 6.5) return 0.55; if (mag < 7.5) return 0.42; if (mag < 8.5) return 0.32; return 0.22;
}
function magToBaseOpacity(mag) {
  if (mag < 0.5) return 0.50; if (mag < 1.5) return 0.40; if (mag < 2.5) return 0.32;
  if (mag < 3.5) return 0.28; if (mag < 4.5) return 0.24; if (mag < 5.5) return 0.16;
  if (mag < 6.5) return 0.11; if (mag < 7.5) return 0.09; if (mag < 8.5) return 0.07; return 0.055;
}

function bprpToRgb(bprp) {
  // BP-RP color index → RGB string.  Keypoints span O/B blue to M red.
  const keys = [
    [-0.5, 155, 185, 255],
    [ 0.0, 210, 225, 255],
    [ 0.3, 240, 240, 255],
    [ 0.82,255, 244, 210],
    [ 1.5, 255, 210, 155],
    [ 2.5, 255, 155, 100],
    [ 3.5, 230,  90,  70],
  ];
  const t = Math.max(keys[0][0], Math.min(keys[keys.length-1][0], bprp ?? 0.3));
  for (let i = 1; i < keys.length; i++) {
    if (t <= keys[i][0]) {
      const a = keys[i-1], b = keys[i], f = (t - a[0]) / (b[0] - a[0]);
      return `${Math.round(a[1]+(b[1]-a[1])*f)},${Math.round(a[2]+(b[2]-a[2])*f)},${Math.round(a[3]+(b[3]-a[3])*f)}`;
    }
  }
}
