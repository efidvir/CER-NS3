/* Network map (DESIGN.md sections 6 and 7): class NetMap and function sketch.
   Canvas 2D in Web Mercator, no library.  Four canvases keep the work per frame small:
     base  land or OpenStreetMap tiles, graticule, place names     } larger than the view by a margin: a pan slides the
     net   links, sites, markers, names                            } finished picture and draws again at the margin's end
     glow  light behind the valid targets while picking            breathes through CSS, costs no frames
     fx    hover, selection, pulses, moving traffic                the only layer an animation draws again
   Positions are "world" units, x and y of Web Mercator in 0..1.  The management tree lies in the same plane, so one camera
   serves both views and a site can travel from its place on the map to its place in the tree.
   Colours are tokens of css/tokens.css; they are read again when <html data-theme> changes. */

const TAU = 2 * Math.PI, DEG = 180 / Math.PI, EARTH_KM = 40075.017;
const clamp = (v, a, b) => v < a ? a : v > b ? b : v;
const lerp = (a, b, t) => a + (b - a) * t;
const inOut = t => t < .5 ? 4 * t * t * t : 1 - (2 - 2 * t) ** 3 / 2;
const none = v => v === null || v === undefined || v === '';
const mercX = lon => (lon + 180) / 360;
const mercY = lat => {
  const s = Math.sin(clamp(lat, -85, 85) / DEG);
  return .5 - Math.log((1 + s) / (1 - s)) / (2 * TAU);
};
const lonOf = x => x * 360 - 180;
const latOf = y => Math.atan(Math.sinh(Math.PI * (1 - 2 * y))) * DEG;
const kmPerWorld = y => EARTH_KM * Math.cos(latOf(y) / DEG);
const formats = [0, 1, 2].map(d => new Intl.NumberFormat('en-GB', { maximumFractionDigits: d }));
const num = (v, d = 1) => formats[d].format(v);
const pixelRatio = () => Math.min(3, devicePixelRatio || 1);
const calm = matchMedia('(prefers-reduced-motion: reduce)');

/* ------------------------------------------------------------------ colours and text */
const probe = document.createElement('canvas').getContext('2d', { willReadFrequently: true });
/** Colours and fonts as the canvas needs them: a token name ("--truth", "var(--truth)") or any CSS colour. */
const theme = {
  known: new Map(), subs: new Set(),
  css(c) {
    let v = this.known.get(c);
    if (v === undefined) {
      const token = /^var\(\s*(--[\w-]+)/.exec(c)?.[1] || String(c);
      v = token.startsWith('--') ? getComputedStyle(document.documentElement).getPropertyValue(token).trim() || '#888888' : token;
      this.known.set(c, v);
    }
    return v;
  },
  /** [r, g, b, opacity] */
  rgb(c) {
    const k = 'rgb ' + c;
    if (!this.known.has(k)) {
      probe.fillStyle = '#888888';
      probe.fillStyle = this.css(c);
      const s = probe.fillStyle;
      this.known.set(k, s[0] === '#' ? [1, 3, 5].map(i => parseInt(s.slice(i, i + 2), 16)).concat(1) : s.match(/[\d.]+/g).map(Number));
    }
    return this.known.get(k);
  },
  fade(c, a) {
    const k = a + ' ' + c;
    if (!this.known.has(k)) { const [r, g, b, o] = this.rgb(c); this.known.set(k, `rgba(${r},${g},${b},${a * (o ?? 1)})`) }
    return this.known.get(k);
  },
  /** dark or white text, whichever has more contrast with the colour (WCAG luminance; both have 4.6:1 at .179) */
  on(c) {
    const [r, g, b] = this.rgb(c).map(v => v / 255 <= .04045 ? v / 255 / 12.92 : ((v / 255 + .055) / 1.055) ** 2.4);
    return .2126 * r + .7152 * g + .0722 * b > .179 ? '#06121a' : '#ffffff';
  },
  get dark() { const [r, g, b] = this.rgb('--bg'); return r + g + b < 384 },
};
const widths = new Map();
new MutationObserver(() => {
  theme.known.clear();
  widths.clear();
  for (const fn of [...theme.subs]) fn();
}).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });

const fonts = new Map();
function font(px, weight = 400) {
  const k = px * 1000 + weight;
  if (!fonts.has(k)) fonts.set(k, `${weight} ${px}px ${theme.css('--f-head')}`);
  return fonts.get(k);
}
function textWidth(f, s) {
  const k = f + s;
  let w = widths.get(k);
  if (w === undefined) {
    if (widths.size > 20000) widths.clear();
    probe.font = f;
    widths.set(k, w = probe.measureText(s).width);
  }
  return w;
}

/* ------------------------------------------------------------------ looks, shared by map, legend and sketch */
const SHAPE = {
  circle(c, x, y, r) { c.moveTo(x + r, y); c.arc(x, y, r, 0, TAU) },
  square(c, x, y, r) { c.rect(x - r * .9, y - r * .9, r * 1.8, r * 1.8) },
  diamond(c, x, y, r) { polygon(c, x, y, r * 1.3, 4, -TAU / 4) },
  hex(c, x, y, r) { polygon(c, x, y, r * 1.12, 6, 0) },
  triangle(c, x, y, r) { polygon(c, x, y, r * 1.3, 3, -TAU / 4) },
};
function polygon(c, x, y, r, n, from) {
  for (let i = 0; i < n; i++) c[i ? 'lineTo' : 'moveTo'](x + r * Math.cos(from + i * TAU / n), y + r * Math.sin(from + i * TAU / n));
  c.closePath();
}
/** Look of a site by its role; r is the radius at the normal scale. */
const ROLE = {
  core: { r: 6.2, shape: 'hex', fill: '--net-core', stroke: '--net-node', width: 1.6, rank: 0, text: 'core site' },
  hub: { r: 5, shape: 'circle', fill: '--net-node', stroke: '--net-core', width: 1.6, rank: 1, text: 'hub' },
  relay: { r: 4, shape: 'circle', fill: '--net-node', stroke: null, width: 0, rank: 2, text: 'relay' },
  leaf: { r: 3.1, shape: 'circle', fill: '--net-node', stroke: null, width: 0, rank: 3, text: 'end site' },
};
const roleOf = n => ROLE[n.core ? 'core' : n.role] || ROLE.leaf;
const LINK = {
  radio: { color: '--net-link-2', width: 1.25, dash: null, text: 'radio link' },
  leased: { color: '--net-leased', width: 1.9, dash: [9, 5], text: 'leased line' },
};
const linkLook = l => LINK[l.type] || LINK.radio;
const PULSE = { alarm: '--crit', clear: '--ok', fault: '--truth', rank: '--algo' };
/** markers: text of the legend, colour, drawing order; on one site a rank stands around the diamond, so both stay readable */
const MARK = {
  core: ['management core', '--net-core', 0], affected: ['affected by the fault', '--affected', 1], fault: ['planned fault', '--truth', 2],
  root: ['true root cause', '--truth', 3], rank: ["Magneton's ranking", '--algo', 4], pin: ['pin', '--accent', 5], selected: ['selected', '--accent', 5],
};
const markOf = kind => MARK[kind] || MARK.pin;

function ring(c, x, y, r, w, color, alpha = 1, dash) {
  c.globalAlpha = alpha;
  c.strokeStyle = color;
  c.lineWidth = w;
  if (dash) c.setLineDash(dash);
  c.beginPath();
  c.arc(x, y, r, 0, TAU);
  c.stroke();
  if (dash) c.setLineDash([]);
  c.globalAlpha = 1;
}
/** One marker on a site of radius r; u scales lines and text.  Shape and colour carry the meaning together. */
function drawMarker(c, kind, x, y, r, { text = '', u = 1, ground = '--panel' } = {}) {
  const color = theme.css(markOf(kind)[1]), bg = theme.css(ground);
  c.lineJoin = 'round';
  if (kind === 'root' || kind === 'fault') {              // diamond in a double ring; planned: hollow, with a dashed outer ring
    const R = Math.max(6.4 * u, r * 1.1 + 1.6 * u), solid = kind === 'root';
    c.globalAlpha = solid ? .2 : .12;
    c.fillStyle = color;
    c.beginPath(); c.arc(x, y, R + 9 * u, 0, TAU); c.fill();
    ring(c, x, y, R + 4.6 * u, 2.1 * u, color);
    ring(c, x, y, R + 8.8 * u, 1.3 * u, color, .85, solid ? null : [3.4 * u, 3 * u]);
    c.beginPath(); SHAPE.diamond(c, x, y, R * .86);
    c.strokeStyle = bg; c.lineWidth = 4 * u; c.stroke();
    c.fillStyle = solid ? color : bg; c.fill();
    c.strokeStyle = color; c.lineWidth = 2 * u; c.stroke();
  } else if (kind === 'affected') ring(c, x, y, r + 3.4 * u, 1.9 * u, color);
  else if (kind === 'rank') {                             // numbered ring; a number in brackets belongs to a compared answer
    const s = String(text), first = s === '1', other = s[0] === '(', R = r + (first ? 7.5 : 6) * u;
    ring(c, x, y, R, (first ? 2.8 : 2) * u, color, 1, other ? [3 * u, 3 * u] : null);
    if (first) ring(c, x, y, R + 3.4 * u, 1 * u, color, .6);
    if (!s) return;
    const f = font(Math.round(22 * u) / 2, 700), w = Math.max(15 * u, textWidth(f, s) + 7.5 * u), a = R * .72 + 1.5 * u, left = x + a - 7 * u, top = y - a - 8 * u;
    c.beginPath(); c.roundRect(left, top, w, 15 * u, 7.5 * u);
    c.strokeStyle = bg; c.lineWidth = 3 * u; c.stroke();
    c.fillStyle = other ? bg : color; c.fill();
    if (other) { c.strokeStyle = color; c.lineWidth = 1.2 * u; c.stroke() }
    c.fillStyle = other ? theme.css('--algo-ink') : theme.on('--algo'); c.font = f; c.textAlign = 'center'; c.textBaseline = 'middle';
    c.fillText(s, left + w / 2, top + 7.9 * u);
  } else if (kind === 'core') {
    c.beginPath(); SHAPE.hex(c, x, y, r + 4 * u);
    c.strokeStyle = color; c.lineWidth = 1.5 * u; c.stroke();
  } else if (kind === 'selected') brackets(c, x, y, r + 8 * u, color, u);
  else {
    const q = 7.4 * u, top = y - r - 21 * u + q;
    c.beginPath(); c.moveTo(x, y - r);
    c.bezierCurveTo(x - 2 * u, top + 10 * u, x - q, top + 6 * u, x - q, top); c.arc(x, top, q, Math.PI, 0);
    c.bezierCurveTo(x + q, top + 6 * u, x + 2 * u, top + 10 * u, x, y - r);
    c.strokeStyle = bg; c.lineWidth = 3 * u; c.stroke();
    c.fillStyle = color; c.fill();
    c.beginPath(); c.arc(x, top, 2.7 * u, 0, TAU); c.fillStyle = bg; c.fill();
  }
}
/** Four corners around a place: the selection. */
function brackets(c, x, y, a, color, u = 1) {
  const b = a * .42;
  c.strokeStyle = color; c.lineWidth = 2 * u;
  for (const [p, q] of [[-1, -1], [1, -1], [1, 1], [-1, 1]]) {
    c.beginPath(); c.moveTo(x + p * a, y + q * (a - b)); c.lineTo(x + p * a, y + q * a); c.lineTo(x + p * (a - b), y + q * a); c.stroke();
  }
}

/* ------------------------------------------------------------------ offline background (tools/make_geo.py) */
const KINDS = ['land', 'lake', 'isle', 'border', 'state', 'river'], CLOSED = new Set(['land', 'lake', 'isle']);
const VAL = new Uint8Array(128);
for (let c = 35, v = 0; c < 127; c++) if (c !== 92) VAL[c] = v++;
/** Text of make_geo.encode() -> {p: x and y in turn, box, runs} in world units. */
function decodeLine(text, q) {
  const p = new Float64Array(text.length);
  let i = 0, n = 0, x = 0, y = 0;
  while (i < text.length) {
    let v = VAL[text.charCodeAt(i++)];
    if (v === 90) { v = VAL[text.charCodeAt(i)] * 8281 + VAL[text.charCodeAt(i + 1)] * 91 + VAL[text.charCodeAt(i + 2)]; i += 3 }
    else if (v >= 70) v = (v - 70) * 91 + VAL[text.charCodeAt(i++)] + 70;
    v = v & 1 ? (v + 1) / 2 : -v / 2;
    if (n & 1) p[n++] = mercY((y += v) / q); else p[n++] = mercX((x += v) / q);
  }
  /* boxes of 64 points each, so that a picture of the land can skip what is far away */
  const runs = new Float64Array(Math.ceil(n / 128) * 4), all = [9, 9, -9, -9];
  for (let k = 0, r = 0; k < n; k += 128, r += 4) {
    let a = 9, b = 9, c = -9, d = -9;
    for (let j = k; j < Math.min(n, k + 128); j += 2) { a = Math.min(a, p[j]); c = Math.max(c, p[j]); b = Math.min(b, p[j + 1]); d = Math.max(d, p[j + 1]) }
    runs[r] = a; runs[r + 1] = b; runs[r + 2] = c; runs[r + 3] = d;
    all[0] = Math.min(all[0], a); all[1] = Math.min(all[1], b); all[2] = Math.max(all[2], c); all[3] = Math.max(all[3], d);
  }
  return { p: p.subarray(0, n), x0: all[0], y0: all[1], x1: all[2], y1: all[3], runs: n > 1024 ? runs : null };
}
/** Land, water, borders and places.  One copy per page; files are fetched when a view needs them. */
const background = {
  dir: new URL('../geo/', import.meta.url), blocks: [], cells: [], subs: new Set(), error: '', q: 500,
  open() {
    this._open ??= this.fetch('world').then(w => {
      this.q = w.q;
      this.cells = w.cells.map(([file, a, b, c, d]) => ({ file, x0: mercX(a), x1: mercX(c), y0: mercY(d), y1: mercY(b), asked: false }));
      this.add(w);
    }).catch(e => { this.error = `The offline map is missing (${e.message}). Build it with tools/make_geo.py.`; this.tell() });
  },
  async fetch(name) {
    const r = await fetch(new URL(name + '.json', this.dir));
    if (!r.ok) throw Error(`${name}.json: ${r.status}`);
    return r.json();
  },
  add(d) {
    const b = {};
    for (const k of KINDS) b[k] = (d[k] || []).map(s => decodeLine(s, this.q));
    const at = d.place ? decodeLine(d.place.c, this.q).p : [];
    b.places = (d.place ? d.place.n.split('|') : []).map((name, i) => (
      { name, x: at[2 * i], y: at[2 * i + 1], z: parseInt(d.place.z[i], 16), k: +d.place.k[i] }));
    this.blocks.push(b);
    this.tell();
  },
  tell() { for (const fn of [...this.subs]) fn() },
  /** fetches the cells that touch this part of the world */
  need(x0, y0, x1, y1) {
    for (const c of this.cells) if (!c.asked && c.x0 < x1 && c.x1 > x0 && c.y0 < y1 && c.y1 > y0) {
      c.asked = true;
      this.fetch(c.file).then(d => this.add(d)).catch(() => {
        this.error = 'A part of the offline map did not load.';
        this.tell();
        setTimeout(() => { c.asked = false }, 15000);
      });
    }
  },
};

let raw = new Float64Array(8192), bent = new Float64Array(32768);
/** A shape in pixels of one picture, left in "bent"; returns the number of points.  Corners near the picture are rounded on
    the whole line, before it is cut, so that neighbouring pictures meet exactly. */
function bend(s, S, x0, y0, size, closed) {
  const { p, runs } = s, far = 60, ax = x0 - far / S, ay = y0 - far / S, bx = x0 + (size + far) / S, by = y0 + (size + far) / S;
  if (raw.length < p.length) raw = new Float64Array(p.length * 2);
  let n = 0, m = 0, lx = 1e9, ly = 1e9;
  for (let i = 0; i < p.length; i += 2) {
    if (runs && !(i & 127)) {                             // a run on one outer side: its first and last point are enough
      const r = i >> 5, e = Math.min(i + 126, p.length - 2);
      if (runs[r] > bx || runs[r + 2] < ax || runs[r + 1] > by || runs[r + 3] < ay) {
        raw[n++] = (p[i] - x0) * S; raw[n++] = (p[i + 1] - y0) * S; raw[n++] = lx = (p[e] - x0) * S; raw[n++] = ly = (p[e + 1] - y0) * S;
        i = e;
        continue;
      }
    }
    const x = (p[i] - x0) * S, y = (p[i + 1] - y0) * S;
    if (Math.abs(x - lx) + Math.abs(y - ly) < .7 && i < p.length - 2) continue;         // steps below .7 px
    raw[n++] = lx = x; raw[n++] = ly = y;
  }
  n /= 2;
  if (bent.length < n * 20) bent = new Float64Array(n * 24);
  const side = v => v < -far ? -1 : v > size + far ? 1 : 0;
  for (let i = 0; i < n; i++) {
    const a = i ? i - 1 : closed ? n - 1 : 0, b = i + 1 < n ? i + 1 : closed ? 0 : n - 1;
    const x = raw[2 * i], y = raw[2 * i + 1], px = raw[2 * a], py = raw[2 * a + 1], qx = raw[2 * b], qy = raw[2 * b + 1];
    const sx = side(x), sy = side(y), off = sx && sx === side(px) && sx === side(qx) || sy && sy === side(py) && sy === side(qy);
    const L = off || a === i || b === i ? 0 : Math.abs(qx - px) + Math.abs(qy - py);
    if (L <= 12) { bent[m++] = x; bent[m++] = y; continue }
    for (let j = 0, k = clamp(Math.ceil(Math.sqrt(L) * .5), 2, 8); j <= k; j++) {
      const t = j / k, u = 1 - t, f = u * u / 2, g = t * t / 2, h = f + 2 * u * t + g;
      bent[m++] = f * px + h * x + g * qx; bent[m++] = f * py + h * y + g * qy;
    }
  }
  return m / 2;
}
const scratch = [new Float64Array(4096), new Float64Array(4096)];
/** The polygon in "bent" cut to 0..size (Sutherland-Hodgman): [points, count]. */
function cut(n, size) {
  let src = bent;
  for (let side = 0; side < 4; side++) {
    if (scratch[side & 1].length < n * 4 + 16) scratch[side & 1] = new Float64Array(n * 8);
    const out = scratch[side & 1], axis = side & 1, lim = side < 2 ? 0 : size, sign = side < 2 ? 1 : -1;
    let m = 0, px = src[2 * n - 2], py = src[2 * n - 1], pd = sign * ((axis ? py : px) - lim);
    for (let i = 0; i < n; i++) {
      const x = src[2 * i], y = src[2 * i + 1], d = sign * ((axis ? y : x) - lim);
      if (d >= 0 !== pd >= 0) { const t = pd / (pd - d); out[m++] = px + (x - px) * t; out[m++] = py + (y - py) * t }
      if (d >= 0) { out[m++] = x; out[m++] = y }
      px = x; py = y; pd = d;
    }
    src = out;
    n = m / 2;
    if (n < 3) return [src, 0];
  }
  return [src, n];
}
function addPolygon(path, s, S, x0, y0, size) {
  let n = bend(s, S, x0, y0, size, true), p = bent;
  if (s.x0 < x0 || s.y0 < y0 || (s.x1 - x0) * S > size || (s.y1 - y0) * S > size) [p, n] = cut(n, size);
  if (n < 3) return;
  path.moveTo(p[0], p[1]);
  for (let i = 1; i < n; i++) path.lineTo(p[2 * i], p[2 * i + 1]);
  path.closePath();
}
function addLine(path, s, S, x0, y0, size) {
  const n = bend(s, S, x0, y0, size, false), p = bent, side = v => v < 0 ? -1 : v > size ? 1 : 0;
  let pen = false;
  for (let i = 1; i < n; i++) {
    const a = 2 * i - 2, sx = side(p[a]), sy = side(p[a + 1]);
    if (sx && sx === side(p[a + 2]) || sy && sy === side(p[a + 3])) { pen = false; continue }
    if (!pen) path.moveTo(p[a], p[a + 1]);
    path.lineTo(p[a + 2], p[a + 3]);
    pen = true;
  }
}
/** Draws the land of one square picture: world position x0, y0, scale S (pixels per world), side in pixels. */
function paintLand(c, S, x0, y0, side) {
  const M = 24, z = Math.log2(S / 256), wx = x0 - M / S, wy = y0 - M / S, size = side + 2 * M, x1 = wx + size / S, y1 = wy + size / S, path = {};
  for (const kind of KINDS) {
    const p = path[kind] = new Path2D(), closed = CLOSED.has(kind);
    if (kind === 'river' && z < 6.2 || kind === 'state' && z < 4) continue;
    for (const b of background.blocks) for (const s of b[kind]) {
      if (s.x0 > x1 || s.x1 < wx || s.y0 > y1 || s.y1 < wy || closed && Math.max(s.x1 - s.x0, s.y1 - s.y0) * S < 1.6) continue;
      (closed ? addPolygon : addLine)(p, s, S, wx, wy, size);
    }
  }
  const line = (p, color, width, a = 1) => { c.strokeStyle = theme.fade(color, a); c.lineWidth = width; c.stroke(p) };
  const fill = (p, color) => { c.fillStyle = theme.css(color); c.fill(p) };
  c.fillStyle = theme.css('--map-water'); c.fillRect(0, 0, side, side);
  c.translate(-M, -M);
  c.lineJoin = 'round';
  line(path.land, '--map-coast', 13, .1); line(path.land, '--map-coast', 5, .16);
  fill(path.land, '--map-land');
  line(path.river, '--map-river', clamp(z - 6.6, .8, 2.6));
  fill(path.lake, '--map-water'); line(path.lake, '--map-coast', 1, .65);
  fill(path.isle, '--map-land');
  c.setLineDash([3, 3]); line(path.state, '--map-border', 1, .8); c.setLineDash([]);
  line(path.border, '--map-border', 4, .35); line(path.border, '--map-border', 1.3);
  line(path.land, '--map-coast', 1.2);
}
/** Pictures of the land, 512 device pixels wide, made a few per frame and copied afterwards.  While the zoom changes, the old
    pictures are stretched until the sharp ones are ready. */
class Land {
  constructor() { this.clear() }
  clear() { this.now = this.old = null }
  /** true while pictures are missing */
  draw(c, m, zooming) {
    const { S, dpr, cam, W, H } = m, stamp = background.blocks.length, t0 = performance.now();
    if (!this.now || this.now.stamp !== stamp || this.now.S !== S && (!zooming || Math.abs(Math.log2(S / this.now.S)) > .8)) {
      if (this.now && this.now.tiles.size > 3) this.old = this.now;
      this.now = { S, stamp, side: 512 / dpr, tiles: new Map() };
    }
    const missing = [], px = v => Math.round(v * dpr) / dpr, put = (set, t, i, j) => {
      const k = S / set.S * set.side, x = (i * set.side / set.S - cam.x) * S + W / 2, y = (j * set.side / set.S - cam.y) * S + H / 2;
      if (t) c.drawImage(t, px(x), px(y), px(x + k) - px(x), px(y + k) - px(y));
      return Math.hypot(x + k / 2 - W / 2, y + k / 2 - H / 2);
    };
    for (const set of [this.old, this.now]) if (set) {
      const q = set.S / set.side, f = v => clamp(Math.floor(v * q), 0, Math.ceil(q) - 1), w = (W / 2 + m.M) / S, h = (H / 2 + m.M) / S;
      for (let j = f(cam.y - h); j <= f(cam.y + h); j++) for (let i = f(cam.x - w); i <= f(cam.x + w); i++) {
        const t = set.tiles.get(i + ' ' + j), d = put(set, t, i, j);
        if (!t && set === this.now) missing.push([i, j, d]);
      }
    }
    missing.sort((a, b) => a[2] - b[2]);
    let done = 0;
    for (const [i, j] of missing) {
      const t = document.createElement('canvas');
      t.width = t.height = 512;
      const x = t.getContext('2d', { alpha: false }), g = this.now;
      x.scale(dpr, dpr);
      paintLand(x, g.S, i * g.side / g.S, j * g.side / g.S, g.side);
      g.tiles.set(i + ' ' + j, t);
      if (g.tiles.size > 120) g.tiles.delete(g.tiles.keys().next().value);
      put(g, t, i, j);
      done++;
      if (performance.now() - t0 > 7) break;
    }
    if (done === missing.length) this.old = null;
    return done < missing.length;
  }
}

/* ------------------------------------------------------------------ OpenStreetMap tiles (only after the user switched them on) */
/** A small memory cache of tiles.  Each tile is repainted once per theme with a canvas filter, so that the network stays readable. */
class Tiles {
  constructor(changed) { this.all = new Map(); this.queue = []; this.busy = 0; this.good = 0; this.bad = 0; this.changed = changed }
  get(z, x, y) {
    const k = z + '/' + x + '/' + y;
    let t = this.all.get(k);
    if (t) { this.all.delete(k); this.all.set(k, t); return t }              // the last used ones stay
    t = { k, img: null, pic: {}, ok: false };
    this.all.set(k, t);
    if (this.all.size > 320) for (const old of [...this.all.keys()].slice(0, 60)) this.all.delete(old);
    this.queue.push(t);
    return t;
  }
  /** loads the tiles that are still wanted, nearest to the centre first, four at a time */
  pump(wanted) {
    if (wanted) {
      for (const t of this.queue) if (!wanted.has(t.k)) this.all.delete(t.k);
      this.queue = this.queue.filter(t => wanted.has(t.k)).sort((a, b) => wanted.get(a.k) - wanted.get(b.k));
    }
    while (this.busy < 4 && this.queue.length) {
      const t = this.queue.shift(), img = new Image(256, 256), done = ok => {
        this.busy--;
        if (ok) { t.img = img; t.ok = true; this.good++ } else { this.bad++; setTimeout(() => this.all.delete(t.k), 8000) }
        this.changed();
        this.pump();
      };
      this.busy++;
      img.crossOrigin = 'anonymous';                                          // keeps toBlob() possible
      img.onload = () => done(true);
      img.onerror = () => done(false);
      img.src = `https://tile.openstreetmap.org/${t.k}.png`;
    }
  }
  picture(t, dark) {
    if (!t.pic[dark]) {
      const e = t.pic[dark] = document.createElement('canvas'), c = e.getContext('2d');
      e.width = e.height = 256;
      c.filter = dark ? 'invert(1) hue-rotate(180deg) saturate(.45) brightness(.82) contrast(.88)' : 'saturate(.5) brightness(1.04)';
      c.drawImage(t.img, 0, 0, 256, 256);
      c.filter = 'none';
      c.fillStyle = dark ? 'rgba(10,24,38,.34)' : 'rgba(247,249,251,.42)';
      c.fillRect(0, 0, 256, 256);
    }
    return t.pic[dark];
  }
  draw(c, m) {
    const { cam, S, W, H, M, dpr } = m, dark = theme.dark, z = clamp(Math.round(cam.z + (dpr > 1.4 ? .5 : 0)), 0, 19), n = 2 ** z, k = S / n;
    const w = (W / 2 + M) / S, h = (H / 2 + M) / S, px = v => Math.round(v * dpr) / dpr, wanted = new Map();
    c.fillStyle = theme.css('--map-land'); c.fillRect(-M, -M, W + 2 * M, H + 2 * M);
    c.imageSmoothingQuality = 'high';
    for (let y = Math.max(0, Math.floor((cam.y - h) * n)); y <= Math.min(n - 1, Math.floor((cam.y + h) * n)); y++) {
      for (let x = Math.floor((cam.x - w) * n); x <= Math.floor((cam.x + w) * n); x++) {
        const tx = (x % n + n) % n, t = this.get(z, tx, y), X = (x / n - cam.x) * S + W / 2, Y = (y / n - cam.y) * S + H / 2;
        const l = px(X), u = px(Y), r = px(X + k), b = px(Y + k);
        wanted.set(t.k, Math.hypot(X + k / 2 - W / 2, Y + k / 2 - H / 2));
        if (t.ok) { c.drawImage(this.picture(t, dark), l, u, r - l, b - u); continue }
        for (let up = 1; up <= 4 && z - up >= 0; up++) {                      // a coarser tile fills the hole while this one loads
          const q = 2 ** up, p = this.all.get(`${z - up}/${Math.floor(tx / q)}/${Math.floor(y / q)}`), s = 256 / q;
          if (p && p.ok) { c.drawImage(this.picture(p, dark), tx % q * s, y % q * s, s, s, l, u, r - l, b - u); break }
        }
      }
    }
    this.pump(wanted);
  }
}

/* ------------------------------------------------------------------ management tree */
/** Tidy radial layout in a disc of radius 1, or null when fewer than half of the sites know their father.
    A ring is one hop from the core.  The end sites of one father stand in rows when a single row would be too dense. */
function treeLayout(nodes, index) {
  const n = nodes.length, up = new Int32Array(n).fill(-1), stamp = new Int32Array(n);
  let known = 0;
  nodes.forEach((s, i) => {
    const f = none(s.father) ? undefined : index.get(String(s.father));
    if (f !== undefined && f !== i) { up[i] = f; known++ }
  });
  if (!n || known < n / 2) return null;
  for (let i = 0; i < n; i++) {                                               // a loop in the data would hang the walk: cut it
    let j = i;
    while (j >= 0 && !stamp[j]) { stamp[j] = i + 1; j = up[j] }
    if (j >= 0 && stamp[j] === i + 1) up[j] = -1;
  }
  const kids = nodes.map(() => []), depth = new Int32Array(n), roots = [], loose = [], order = [];
  for (let i = 0; i < n; i++) if (up[i] >= 0) kids[up[i]].push(i);
  for (let i = 0; i < n; i++) if (up[i] < 0) (kids[i].length ? roots : loose).push(i);
  order.push(...roots);
  for (let k = 0; k < order.length; k++) for (const j of kids[order[k]]) { depth[j] = depth[order[k]] + 1; order.push(j) }
  const D = Math.max(1, ...order.map(i => depth[i])), R0 = roots.length > 1 ? .5 / (D + 1) : 0, gap = (1 - R0) / (D + .6), R = d => R0 + gap * d;
  const span = new Float64Array(n), ends = kids.map(l => l.filter(j => !kids[j].length)), inner = kids.map(l => l.filter(j => kids[j].length));
  /* the angle each subtree needs when neighbours are one unit apart, with this many rows of end sites */
  const measure = rows => {
    let all = 0;
    for (let k = order.length - 1; k >= 0; k--) {
      const i = order[k], here = 1 / Math.max(R(depth[i]), gap * .7), below = 1 / R(depth[i] + 1);
      let a = ends[i].length ? (Math.ceil(ends[i].length / rows) + .5) * below : 0;
      for (const j of inner[i]) a += span[j];
      span[i] = Math.max(a, kids[i].length ? 1.4 * here : here);
      if (up[i] < 0) all += span[i];
    }
    return all;
  };
  let best = { eff: 0 };
  for (let rows = 1; rows <= 6; rows++) {
    const s = Math.min(TAU / measure(rows), gap * .8), step = rows > 1 ? gap * .6 / (rows - 1) : 0, eff = rows > 1 ? Math.min(s, Math.hypot(step, s / 2)) : s;
    if (eff > best.eff * 1.04) best = { eff, rows, step };
  }
  const { rows, step } = best, scale = TAU / measure(rows), th = new Float64Array(n), rad = new Float64Array(n), from = new Float64Array(n);
  let cursor = -Math.PI / 2;
  for (const i of order) {
    const a = span[i] * scale;
    if (up[i] < 0) { from[i] = cursor; cursor += a }
    if (!kids[i].length) continue;
    th[i] = from[i] + a / 2; rad[i] = R(depth[i]);
    const below = scale / R(depth[i] + 1), cols = Math.ceil(ends[i].length / rows), width = cols ? (cols + .5) * below : 0;
    const used = inner[i].reduce((t, j) => t + span[j] * scale, width), start = from[i] + (a - used) / 2;
    let at = start, placed = !cols;
    const place = () => {
      ends[i].forEach((j, k) => { const q = k % rows; th[j] = at + (Math.floor(k / rows) + .5 + (q & 1 ? .5 : 0)) * below; rad[j] = R(depth[j]) + q * step });
      at += width;
      placed = true;
    };
    for (const j of inner[i].sort((p, q) => span[q] - span[p])) {              // the end sites stand between the subtrees
      if (!placed && at - start >= used * .3) place();
      from[j] = at;
      at += span[j] * scale;
    }
    if (!placed) place();
  }
  loose.forEach((i, k) => { th[i] = Math.PI / 2 + (k - (loose.length - 1) / 2) * .05; rad[i] = 1.12 });
  const rings = Array.from({ length: D + 1 }, (_, d) => ({ d, r: R(d) })).filter(r => r.r > 0);
  /* the ray, within 40 degrees of the vertical, that meets the fewest sites: the ring names stand on it */
  const near = a => { let k = 0; for (let i = 0; i < n; i++) if (Math.cos(th[i] - a) > 0 && Math.abs(Math.sin(th[i] - a)) * rad[i] < .07) k++; return k };
  const rays = [-90, 90].flatMap(v => [0, 10, -10, 20, -20, 30, -30, 40, -40].map(d => (v + d) * Math.PI / 180)), free = rays.map(a => [near(a), a]).reduce((p, q) => q[0] < p[0] ? q : p)[1];
  return { th, rad, up, depth, rings, gap: best.eff, loose: loose.length, D, free };
}

/* ------------------------------------------------------------------ stamps and room for names */
/** Small pictures of sites, names and badges, painted once into a few large sheets.  Copying from a sheet costs less than
    drawing outlined text in every frame, and on whole device pixels it stays sharp.  put() collects the copies and flush()
    makes them together: a sheet that is painted on between two copies would have to be duplicated by the browser. */
class Stamps {
  constructor() { this.dpr = 1; this.clear() }
  clear() { this.all = new Map(); this.sheets = []; this.queue = [] }
  /** paint(c) draws around (0, 0) into w x h pixels whose top left corner is (x, y) */
  get(key, x, y, w, h, paint) {
    let t = this.all.get(key);
    if (t) return t;
    const k = this.dpr, sw = Math.ceil(w * k), sh = Math.ceil(h * k), W = 2048, H = 1024;
    let s = this.sheets[this.sheets.length - 1];
    if (s && s.x + sw + 2 > W) { s.x = 0; s.y += s.row; s.row = 0 }
    if (!s || s.y + sh + 2 > H) {
      if (this.sheets.length > 3 && !this.queue.length) { this.all.clear(); this.sheets = [] }
      const c = document.createElement('canvas');
      c.width = W; c.height = H;
      this.sheets.push(s = { c: c.getContext('2d'), x: 0, y: 0, row: 0 });
    }
    const { c } = s;
    c.setTransform(k, 0, 0, k, s.x + 1 - x * k, s.y + 1 - y * k);
    c.textBaseline = 'middle'; c.textAlign = 'left'; c.lineJoin = 'round';
    paint(c);
    c.setLineDash([]);
    this.all.set(key, t = { sheet: c.canvas, sx: s.x + 1, sy: s.y + 1, sw, sh, x, y, w: sw / k, h: sh / k });
    s.x += sw + 2; s.row = Math.max(s.row, sh + 2);
    return t;
  }
  put(c, t, x, y) { const k = this.dpr; this.queue.push(t, Math.round((x + t.x) * k) / k, Math.round((y + t.y) * k) / k, c.globalAlpha) }
  flush(c) {
    const q = this.queue;
    for (let i = 0; i < q.length; i += 4) {
      const t = q[i];
      if (c.globalAlpha !== q[i + 3]) c.globalAlpha = q[i + 3];
      c.drawImage(t.sheet, t.sx, t.sy, t.sw, t.sh, q[i + 1], q[i + 2], t.w, t.h);
    }
    q.length = 0;
    c.globalAlpha = 1;
  }
  /** one line of text with an outline in the colour of the ground; (x, y) = left end, middle height */
  text(c, text, x, y, f, color, ground, spacing = 0) {
    const key = text + f + color + ground + spacing, t = this.all.get(key) || this.get(key, -4, -11, textWidth(f, text) + spacing * text.length + 8, 22, q => {
      q.font = f; q.lineWidth = 3.2; q.strokeStyle = theme.fade(ground, .9); q.fillStyle = theme.css(color);
      if ('letterSpacing' in q) q.letterSpacing = spacing + 'px';
      q.strokeText(text, 0, 0); q.fillText(text, 0, 0);
      if ('letterSpacing' in q) q.letterSpacing = '0px';
    });
    this.put(c, t, x, y);
  }
}
/** A coarse bitmap of the picture with its margin: "hard" places are taken by names, "soft" ones are covered by sites. */
class Room {
  size(W, H, M) {
    this.M = M; this.w = Math.ceil((W + 2 * M) / 4) + 1; this.h = Math.ceil((H + 2 * M) / 4) + 1;
    this.hard = new Uint8Array(this.w * this.h); this.soft = new Uint8Array(this.w * this.h);
  }
  clear() { this.hard.fill(0); this.soft.fill(0) }
  copy(r) { this.hard.set(r.hard); this.soft.set(r.soft) }
  sum(a, x, y, w, h) {
    const { M } = this, x0 = Math.max(0, x + M >> 2), y0 = Math.max(0, y + M >> 2), x1 = Math.min(this.w - 1, x + w + M >> 2), y1 = Math.min(this.h - 1, y + h + M >> 2);
    let n = 0;
    for (let j = y0; j <= y1; j++) for (let k = j * this.w + x0, e = k + x1 - x0; k <= e; k++) n += a[k];
    return n;
  }
  mark(a, x, y, w, h) {
    const { M } = this, x0 = Math.max(0, x + M >> 2), x1 = Math.min(this.w - 1, x + w + M >> 2), y1 = Math.min(this.h - 1, y + h + M >> 2);
    if (x1 >= x0) for (let j = Math.max(0, y + M >> 2); j <= y1; j++) a.fill(1, j * this.w + x0, j * this.w + x1 + 1);
  }
  taken(x, y, w, h) { return this.sum(this.hard, x, y, w, h) > 0 }
  crowd(x, y, w, h) { return this.sum(this.soft, x, y, w, h) }
  take(x, y, w, h) { this.mark(this.hard, x, y, w, h) }
  cover(x, y, r) { this.mark(this.soft, x - r, y - r, 2 * r, 2 * r) }
}

/* ------------------------------------------------------------------ small DOM helpers (text is always set as text) */
function make(tag, cls, props = {}, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const [k, v] of Object.entries(props)) {
    if (k.startsWith('on')) e.addEventListener(k.slice(2), v); else if (v !== null && v !== undefined && v !== false) e.setAttribute(k, v === true ? '' : v);
  }
  e.append(...kids.filter(k => !none(k)));
  return e;
}
function glyph(d, size = 16) {
  const ns = 'http://www.w3.org/2000/svg', s = document.createElementNS(ns, 'svg'), p = document.createElementNS(ns, 'path');
  const set = (e, o) => { for (const [k, v] of Object.entries(o)) e.setAttribute(k, v) };
  set(s, { viewBox: '0 0 16 16', width: size, height: size, 'aria-hidden': 'true' });
  set(p, { d, fill: 'none', stroke: 'currentColor', 'stroke-width': 1.5, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' });
  s.append(p);
  return s;
}
const ICON = {
  plus: 'M8 3v10M3 8h10', minus: 'M3 8h10', fit: 'M2.5 6V2.5H6M10 2.5h3.5V6M13.5 10v3.5H10M6 13.5H2.5V10M6.5 8h3M8 6.5v3',
  map: 'M2 4l4-1.5 4 1.5 4-1.5v9.5l-4 1.5-4-1.5-4 1.5zM6 2.5v9.5M10 4v9.5', tree: 'M8 2.5v3M8 5.5L3.5 9M8 5.5L12.5 9M8 5.5V9M3.5 9v2.5M12.5 9v2.5M8 9v4.5',
  layers: 'M8 2l6 3-6 3-6-3zM2 8l6 3 6-3M2 11l6 3 6-3', down: 'M4 6l4 4 4-4',
  target: 'M8 1.5v3M8 11.5v3M1.5 8h3M11.5 8h3M8 4.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7z',
};
const BASEMAPS = [['none', 'No background', 'graticule only'], ['vector', 'Offline map', 'coast, borders, rivers, places'],
  ['osm', 'OpenStreetMap', 'online: loads tiles of this area from tile.openstreetmap.org']];
const NO_TREE = 'The management tree of this network is not known yet. The simulator works it out: load the network with its probe.';
const NO_TILES = 'OpenStreetMap stays off for this network: its positions are rotated and moved, so streets and towns would be wrong.';
const NO_ANSWER = 'OpenStreetMap does not answer: no internet, or the web filter refuses tile.openstreetmap.org. The offline map works without it.';

/** What to write next to a site: "Spoke_4_21 (Le Cap)" -> "21 Le Cap", "S0021" stays. */
function siteName(n) {
  const s = String(n.name ?? ''), id = String(n.id), place = /\(([^)]+)\)\s*$/.exec(s)?.[1];
  if (!s || s === id) return id;
  if (place) return `${id} ${place}`;
  return new RegExp(`(^|\\D)0*${id}$`).test(s) ? s : `${id} ${s}`;
}
/** Remembered per browser, in the form core.js mem uses; works without storage. */
function recall(k, v) {
  try {
    if (v !== undefined) localStorage.setItem('mwdash.' + k, JSON.stringify(v));
    return JSON.parse(localStorage.getItem('mwdash.' + k));
  } catch (e) { return null }
}

/** A legend picture of 24 x 16 px. */
function legendIcon(c, i) {
  const x = 12, y = 8, color = theme.css(i.color || '--accent');
  const line = (v, dash, w = 2) => {
    c.strokeStyle = theme.css(v); c.lineWidth = w; c.setLineDash(dash || []);
    c.beginPath(); c.moveTo(2, y); c.lineTo(22, y); c.stroke();
    c.setLineDash([]);
  };
  const dot = (px, py, r, v = '--net-node') => { c.fillStyle = theme.css(v); c.beginPath(); c.arc(px, py, r, 0, TAU); c.fill() };
  c.lineJoin = 'round'; c.textBaseline = 'middle';
  if (i.role) {
    const d = ROLE[i.role];
    c.beginPath(); SHAPE[d.shape](c, x, y, d.r * .85); c.fillStyle = theme.css(d.fill); c.fill();
    if (d.stroke) { c.strokeStyle = theme.css(d.stroke); c.lineWidth = d.width; c.stroke() }
  } else if (i.ramp) i.ramp.forEach((r, k) => { c.fillStyle = theme.css(r); c.fillRect(1 + k * 22 / i.ramp.length, 4, 22 / i.ramp.length + .5, 8) });
  else if (i.line === 'other') { c.globalAlpha = .5; line('--net-link-2', null, 1.4); c.globalAlpha = 1 } else if (i.line || LINK[i.kind]) {
    const d = LINK[i.line || i.kind];
    line(d.color, d.dash && [5, 3]);
  } else if (i.kind === 'tree' || i.color === '--net-tree') line('--net-tree');
  else if (i.kind === 'bare') line('--net-link', [2, 4], 1.8);
  else if (i.kind === 'down' || i.color === '--net-down') {
    line('--net-down', [4, 3]);
    c.lineWidth = 1.8; c.beginPath(); c.moveTo(9, 5); c.lineTo(15, 11); c.moveTo(15, 5); c.lineTo(9, 11); c.stroke();
  } else if (i.kind === 'alarm') {
    const v = i.color || '--crit';
    c.globalAlpha = .35; dot(x, y, 7, v); ring(c, x, y, 7, 1.2, theme.css(v), .8); dot(x, y, 3);
  } else if (MARK[i.kind]) {
    /* shift, radius of the site, scale */
    const [dx, dy, r, u] = { root: [0, 0, 0, .48], fault: [0, 0, 0, .48], affected: [0, 0, 3, .9], rank: [-3.5, 2.2, 1.6, .58], core: [0, 0, 2, .9],
      pin: [0, 7, 0, .62], selected: [0, 0, 0, .8] }[i.kind];
    if (r) dot(x + dx, y + dy, 2.4);
    drawMarker(c, i.kind, x + dx, y + dy, r, { u, text: i.kind === 'rank' ? '1' : '' });
  } else { c.fillStyle = color; c.beginPath(); c.roundRect(6, 3, 12, 10, 3); c.fill() }
}

/* ================================================================== NetMap */
/** what a frame has to do: draw the base, net, fx or glow layer again; CAM = the camera moved */
const BASE = 1, NET = 2, FX = 4, GLOW = 8, CAM = 16, ALL = 31;
let serial = 0;

export class NetMap {
  constructor(el, { basemap = 'vector', view = 'geo', legend = true, controls = true, tooltip = null } = {}) {
    if (!document.querySelector('link[href$="map.css"]')) document.head.append(make('link', '', { rel: 'stylesheet', href: new URL('../css/map.css', import.meta.url) }));
    this.el = el;
    this.id = 'nm' + ++serial;
    this.opt = { legend, controls };
    this.basemap = basemap === 'none' ? 'none' : 'vector';                     // the online layer waits for a click
    this.wantTree = view === 'tree';
    this.tipFn = tooltip;
    this.cam = { x: .5, y: .35, z: 3 };
    this.user = {};
    this.events = { select: new Set(), hover: new Set(), view: new Set() };
    this.placeNow = new Map();
    this.marks = []; this.ringList = []; this.legendItems = []; this.legendSet = {};
    this.sel = this.hov = this.picking = this.tiles = null;
    this.W = this.H = this.M = this.need = this.rest = 0;
    this.dpr = 1;
    this.S = 256 * 2 ** this.cam.z;
    this.room = new Room(); this.placeRoom = new Room(); this.stamps = new Stamps(); this.land = new Land();
    this.told = '';
    this.pace = 16;                                                            // ms per frame while the zoom changes
    this.frames = { n: 0, last: 0, max: 0, sum: 0 };
    this._build();
    this._input();
    this._clearGraph();
    theme.subs.add(this._onTheme = () => { this.land.clear(); this.stamps.clear(); this._legend(); this.redraw(); this._dirty(ALL) });
    background.subs.add(this._onLand = () => {
      if (background.error !== this.told && this.basemap === 'vector') this._note(this.told = background.error);
      this._dirty(BASE);
    });
    calm.addEventListener('change', this._onCalm = () => this._dirty(FX));
    if (this.basemap === 'vector') background.open();
    this.shown = true;
    this._io = new IntersectionObserver(e => { this.shown = e[e.length - 1].isIntersecting; if (this.shown) this._dirty(FX) });
    this._io.observe(this.root);
    this._ro = new ResizeObserver(() => this.resize());
    this._ro.observe(this.root);
    this.resize();
  }

  /* ---------------------------------------------------------------- public: data and views */
  /** Shows a Graph (DESIGN.md 4.2), or nothing for null.  The camera stays when the same sites come again, as after a probe. */
  setGraph(graph) {
    const old = this.graph, same = !!old && !!graph && old.set === graph.set && old.name === graph.name && old.nodes.length === graph.nodes.length;
    if (this.picking) this.pick(null);
    this.select(null);
    this._hover(null);
    this._clearGraph();
    this.note.hidden = true;
    if (graph && graph.nodes && graph.nodes.length) {
      this._index(graph);
      this.shifted = graph.coords === 'shifted';
      /* a background would show towns that are not there; the user can still switch the offline map on */
      if (this.shifted && (this.basemap === 'osm' || this.basemap === 'vector' && !(same && old.coords === 'shifted'))) { this._basemap('none'); this.autoNone = true }
      else if (!this.shifted && this.autoNone) { this._basemap('vector'); this.autoNone = false }
      if (this.viewName === 'tree' && !this.tree) { this.viewName = 'geo'; this._note(NO_TREE) }
      this.mix = this.viewName === 'tree' ? 1 : 0;
      this._travel();
      this.sum.textContent = (graph.says || `${graph.name || 'Network'}: ${graph.nodes.length} sites, ${this.links.length} links`) + (graph.where ? `, ${graph.where}` : '')
        + (this.shifted ? '. Positions are shifted: distances are right, places are not.' : '.');
      this._legend();
      if (!same) {
        this.touched = false;
        this.shownAt = performance.now(); this.legendTall = 0;
        this.fit(null, { animate: false });
        this.net.canvas.classList.remove('nm-in'); void this.net.canvas.offsetWidth; this.net.canvas.classList.add('nm-in');
      }
      if (this.wantTree) { this.wantTree = false; this.setView('tree') }
    } else this.viewName = 'geo';
    this.marks = this.marks.map(m => ({ ...m, t: this._find(m) }));
    this._buttons(); this._legend(); this._status();
    this.redraw();
    this._dirty(ALL);
    return this;
  }

  /** "geo" = positions on the map, "tree" = management tree; false when the tree is unknown */
  setView(view) {
    const tree = view === 'tree';
    if (!this.graph) { this.wantTree = tree; return true }
    if (tree && !this.tree) { this._note(NO_TREE); return false }
    if (tree === (this.viewName === 'tree')) return true;
    this.viewName = tree ? 'tree' : 'geo';
    this._hover(null);
    this.morph = { from: this.mix, to: tree ? 1 : 0, t0: 0, ms: calm.matches ? 0 : 950 };
    this.touched = false;
    this.fit(null, { ms: this.morph.ms, mix: this.morph.to });
    this._buttons(); this._legend(); this._status();
    this.redraw();
    this._dirty(ALL);
    return true;
  }
  /** "none", "vector" (offline) or "osm" (online tiles, refused for shifted positions) */
  setBasemap(kind) {
    if (kind === 'osm' && this.shifted) this._note(NO_TILES);
    else if (BASEMAPS.some(b => b[0] === kind)) { this.autoNone = false; this._basemap(kind) }
    return this;
  }
  _basemap(kind) {
    this.basemap = kind;
    if (kind === 'vector') background.open();
    if (kind === 'osm') this.tiles ??= new Tiles(() => { if (this.tiles.bad > 5 && !this.tiles.good) this._note(NO_ANSWER); this._dirty(BASE) });
    this._buttons(); this._status();
    this._dirty(BASE | NET);
    this._tellView();
  }

  /** Shows all sites, or the listed ones: ids of sites and links, {node} or {link}. */
  fit(ids, { animate = true, ms = 520, mix = this.mix > .5 ? 1 : 0 } = {}) {
    if (!this.graph) return this;
    if (!this.W || !this.H) { this.needFit = { ids }; return this }             // the panel is not on the page yet: done with its first size
    const set = !ids ? this.graph.nodes.keys() : [...ids].flatMap(id => {
      const t = this._find(id !== null && typeof id === 'object' ? id : { any: id });
      return !t ? [] : t.kind === 'node' ? [t.i] : [this.links[t.k].a, this.links[t.k].b];
    });
    const pts = [...set].map(i => mix ? [this.tx[i], this.ty[i]] : [this.gx[i], this.gy[i]]).filter(p => p[0] === p[0]), { W, H } = this;
    if (!pts.length) return this;
    let [x0, y0] = pts[0], [x1, y1] = pts[0];
    for (const [x, y] of pts) { x0 = Math.min(x0, x); x1 = Math.max(x1, x); y0 = Math.min(y0, y); y1 = Math.max(y1, y) }
    const small = W < 520 || H < 320, [r, t, b] = small ? [22, 22, this.opt.controls ? 40 : 30] : [62, 40, 54];
    const view = l => {                                                        // the camera that leaves l pixels free on the left
      const w = Math.max(60, W - l - r), h = Math.max(60, H - t - b), scale = Math.min(w / Math.max(x1 - x0, 1e-9), h / Math.max(y1 - y0, 1e-9), 150 / this.linkLen);
      const z = Math.min(Math.log2(scale / 256), 16), S = 256 * 2 ** z;
      return { x: (x0 + x1) / 2 + (r - l) / 2 / S, y: (y0 + y1) / 2 + (b - t) / 2 / S, z };
    };
    /* the network moves out from behind the legend when that costs little size */
    const lw = this.legendBox.offsetWidth + 16, lh = this.legendBox.offsetHeight + 16, hides = v => {
      const S = 256 * 2 ** v.z;
      return lw > 16 && pts.some(([x, y]) => (x - v.x) * S + W / 2 < lw && (y - v.y) * S + H / 2 < lh);
    };
    let to = view(small ? 22 : 58);
    if (hides(to)) { const v = view(lw + 12); if (v.z > to.z - .3) to = v }
    this._fly(to, animate && !calm.matches ? ms : 0);
    if (ids) this.touched = true;
    return this;
  }

  /* ---------------------------------------------------------------- public: looks */
  /** {node(n), link(l)} return a NodeStyle / LinkStyle or null for the default look; fields that are left out keep the default.
      Beyond DESIGN.md: NodeStyle.state "off" (no power) or "dark" (not reachable), halo as {color, r, alpha}, badge as
      {text, color}; LinkStyle.ab and .ba = colour of one direction, .down, .flow as {ab, ba} with shares 0..1. */
  style(fns) { this.user = fns || {}; this.userError = false; return this.redraw() }
  /** Call this after the data behind the style functions changed. */
  redraw() { this.styleDirty = true; this._dirty(NET | FX); return this }
  markers(list) { this.marks = (list || []).map(m => ({ ...m, t: this._find(m) })); this._buttons(); this._legend(); return this.redraw() }
  rings(list) { this.ringList = (list || []).filter(r => r && r.km > 0); return this.redraw() }
  /** A short expanding ring: alarm, clear, fault or rank.  At most two of a kind stand on one element, so a fast run leaves the
      network visible. */
  pulse(p) {
    const t = this._find(p), t0 = performance.now(), same = x => x.kind === p.kind && x.t.kind === t.kind && (t.kind === 'node' ? x.t.i === t.i : x.t.k === t.k);
    if (t && this.shown && !this.pulses.some(x => t0 - x.t0 < 500 && same(x))) {
      this.pulses.push({ t, kind: p.kind, color: p.color || PULSE[p.kind] || '--accent', t0 });
      if (this.pulses.length > 160) this.pulses.shift();
      this._dirty(FX);
    }
    return this;
  }
  /** Legend entries of the page: {kind, text}, {color, text} or {ramp: [colours], from, to, text}; the map adds sites and links. */
  legend(items) { this.legendItems = (items || []).filter(Boolean); this._legend(); return this }
  /** fn({kind, id, node | link}) returns more lines for the tooltip: a string, or rows [[label, value], ...] */
  tooltip(fn) { this.tipFn = fn; return this }

  /* ---------------------------------------------------------------- public: interaction */
  /** Lets the user choose a target.  nodes / links: the valid ids, null = none of this kind (both null = everything).
      onPick gets {kind, id, node | link} with the element of the graph and ends the choice; pick(null) ends it silently. */
  pick(o) {
    const ids = v => v ? new Set([...v].map(String)) : null, p = o && o.preferred || {}, both = Array.isArray(p) || p instanceof Set;
    this.root.classList.toggle('nm-picking', !!o);
    this.hint.hidden = !o;
    this._cover = null;
    this.picking = null;
    this._hover(null);
    if (o) {
      this.picking = { ...o, any: !o.nodes && !o.links, nodes: ids(o.nodes), links: ids(o.links),
        prefNodes: ids(both ? p : p.nodes) || new Set(), prefLinks: ids(both ? p : p.links) || new Set() };
      const n = this.graph ? this.graph.nodes.filter(x => this._valid('node', x.id)).length : 0, l = this.links.filter(e => this._valid('link', e.l.id)).length;
      this.hintText.textContent = o.hint || 'Choose a target on the map';
      this._say(`${this.hintText.textContent}. ${n} sites and ${l} links are valid. Arrow keys move between them, Enter chooses, Escape cancels.`);
    }
    this._dirty(GLOW);
    return this.redraw();
  }
  /** {node}, {link} (id or element) or null: brackets around it, and the management path of a site */
  select(t) {
    const f = t ? this._find(t) : null;
    if (this._same(f, this.sel)) return this;
    this.sel = f;
    this.selAt = performance.now();
    this.selText.textContent = f ? 'Selected: ' + this._words(f) : 'Nothing is selected.';
    this._dirty(FX | NET);
    return this;
  }
  /** Marks an element as if the pointer were on it, for tables next to the map. */
  highlight(t) { this._hover(t ? this._find(t) : null, true); return this }
  /** "select" and "hover" get {kind, id, node | link} or null, "view" gets {view, basemap, zoom, center, bbox}; returns off() */
  on(ev, fn) { this.events[ev]?.add(fn); return () => this.events[ev]?.delete(fn) }

  resize() {
    const r = this.root.getBoundingClientRect(), W = Math.round(r.width), H = Math.round(r.height), dpr = pixelRatio();
    if (this.dead || W === this.W && H === this.H && dpr === this.dpr) return this;
    this.W = W; this.H = H; this.dpr = this.stamps.dpr = dpr;
    if (!W || !H) return this;
    const M = this.M = Math.round(clamp(Math.min(W, H) * .22, 40, 200));
    for (const l of [this.base, this.net, this.fx]) {
      const m = l === this.fx ? 0 : M, s = l.canvas.style;
      l.canvas.width = Math.round((W + 2 * m) * dpr); l.canvas.height = Math.round((H + 2 * m) * dpr);
      s.left = s.top = -m + 'px'; s.width = W + 2 * m + 'px'; s.height = H + 2 * m + 'px';
      l.shot = null;
    }
    this.room.size(W, H, M); this.placeRoom.size(W, H, M);
    this.land.clear(); this.stamps.clear();
    this._cover = null;
    this._fold();
    const f = this.needFit;
    if (f || !this.touched) { this.needFit = null; this.fit(f && f.ids || null, { animate: false, mix: this.viewName === 'tree' ? 1 : 0 }) }
    this._dirty(ALL);
    this._frame(performance.now());                                            // at once: a cleared canvas must not flash
    return this;
  }
  destroy() {
    this.dead = true;
    cancelAnimationFrame(this._raf);
    clearTimeout(this._noteTimer);
    this._ro.disconnect(); this._io.disconnect();
    theme.subs.delete(this._onTheme); background.subs.delete(this._onLand);
    calm.removeEventListener('change', this._onCalm);
    document.removeEventListener('keydown', this._onEsc);
    this.root.remove();
  }
  /** The picture as a PNG, with scale and attribution, and with the legend unless the page draws its own. */
  async toBlob({ legend = true } = {}) {
    const { W, H, M, dpr } = this, out = make('canvas'), c = out.getContext('2d');
    out.width = W * dpr; out.height = H * dpr;
    this.base.shot = this.net.shot = null;
    this._dirty(ALL);
    for (let i = 0; i < 80 && (!i || this.need & BASE); i++) this._frame(performance.now());        // until no picture of the land is missing
    for (const l of [this.base, this.net]) c.drawImage(l.canvas, -M * dpr, -M * dpr);
    c.drawImage(this.fx.canvas, 0, 0);
    c.setTransform(dpr, 0, 0, dpr, 0, 0);
    c.textBaseline = 'middle';
    const items = legend ? this._legendAll() : [];
    if (items.length) {
      const f = font(12.5), w = 48 + Math.max(...items.map(i => textWidth(f, i.text || '')));
      c.fillStyle = theme.fade('--panel', .9); c.strokeStyle = theme.css('--line-2');
      c.beginPath(); c.roundRect(12, 12, w, 14 + items.length * 20, 6); c.fill(); c.stroke();
      items.forEach((i, k) => {
        c.save(); c.translate(20, 19 + k * 20); legendIcon(c, i); c.restore();
        c.font = f; c.fillStyle = theme.css('--ink'); c.textAlign = 'left'; c.textBaseline = 'middle'; c.fillText(i.text || '', 48, 27 + k * 20);
      });
    }
    const f = font(11.5), bar = this._scale(), words = this._credit().map(x => x[0]).join('   '), x = W - 22 - textWidth(f, words);
    c.fillStyle = theme.fade('--panel', .86); c.fillRect(0, H - 22, W, 22);
    c.font = f; c.textAlign = 'right'; c.fillStyle = c.strokeStyle = theme.css('--ink-2');
    c.fillText(words, W - 10, H - 11);
    if (bar) {
      const r = x - textWidth(f, bar.text) - 10;
      c.fillText(bar.text, x, H - 11);
      c.lineWidth = 1.5; c.beginPath(); c.moveTo(r - bar.px, H - 14); c.lineTo(r - bar.px, H - 8); c.lineTo(r, H - 8); c.lineTo(r, H - 14); c.stroke();
    }
    return new Promise((ok, no) => out.toBlob(b => b ? ok(b) : no(Error('the browser could not make a picture')), 'image/png'));
  }

  /* ---------------------------------------------------------------- page elements */
  _build() {
    const layers = ['base', 'glow', 'net', 'fx'].map(k => {
      const e = make('canvas', `nm-canvas nm-${k}`, { 'aria-hidden': 'true', width: 1, height: 1 });
      this[k] = e.getContext('2d', { alpha: k !== 'base' });
      return e;
    });
    this.sum = make('p', '', { id: this.id + 's' }, 'No network is shown.');
    this.selText = make('p', '', { id: this.id + 't' }, 'Nothing is selected.');
    this.live = make('p', '', { 'aria-live': 'polite' });
    this.pad = make('div', 'nm-pad', { tabindex: 0, role: 'application', 'aria-roledescription': 'network map', 'aria-describedby': `${this.id}s ${this.id}t`,
      'aria-label': 'Network map. Arrow keys move, plus and minus zoom, 0 shows everything, Shift with arrow keys selects a site, Escape clears the selection.' });
    this.hintText = make('span', 'nm-hint-text');
    this.hint = make('div', 'nm-hint', { hidden: true }, glyph(ICON.target), this.hintText,
      make('button', 'nm-mini', { type: 'button', onclick: () => this._cancelPick() }, 'Cancel (Esc)'));
    this.note = make('div', 'nm-note', { hidden: true, role: 'status' });
    this.tip = make('div', 'nm-tip', { hidden: true });
    this.legendBox = make('div', 'nm-legend', { hidden: true });
    this.coord = make('span', 'nm-coord'); this.info = make('span', 'nm-info'); this.credit = make('span', 'nm-credit');
    this.scaleBar = make('i'); this.scaleText = make('span');
    const strip = make('div', 'nm-strip', {}, this.coord, this.info, make('span', 'nm-sp'),
      make('span', 'nm-scale', { title: 'scale at the centre of the map' }, this.scaleBar, this.scaleText), this.credit);
    const words = make('div', 'nm-sr', { role: 'region', 'aria-label': 'Map in words' }, this.sum, this.selText, this.live);
    this.root = make('div', 'nm', {}, layers[0], make('div', 'nm-edge', { 'aria-hidden': 'true' }), ...layers.slice(1), this.pad, strip, this.legendBox,
      this.opt.controls ? this._controls() : null, this.hint, this.note, this.tip, words);
    this.el.append(this.root);
  }
  _controls() {
    const b = (icon, text, fn) => make('button', 'nm-btn', { type: 'button', title: text, 'aria-label': text, onclick: fn }, glyph(ICON[icon]));
    this.bGeo = b('map', 'Map: sites at their positions', () => this.setView('geo'));
    this.bTree = b('tree', 'Management tree: sites by their way to the core', () => this.setView('tree'));
    this.bLayers = b('layers', 'Background of the map', () => this._menu(this.menu.hidden));
    this.bLayers.setAttribute('aria-expanded', 'false');
    this.menuItems = BASEMAPS.map(([id, title, text]) => {
      const sub = make('small', '', {}, text), e = make('button', 'nm-item', { type: 'button', role: 'radio', onclick: () => {
        if (e.getAttribute('aria-disabled') === 'true') return this._note(NO_TILES);
        this.setBasemap(id);
        if (id !== 'osm') recall('basemap', id);                               // the online layer is never switched on from memory
        this._menu(false);
        this.bLayers.focus();
      } }, make('b', '', {}, title), sub);
      return { id, e, sub, text };
    });
    this.bFault = b('target', 'Zoom to the fault', () => this.fit(this._faultMarks().map(m => ({ [m.t.kind]: m.t.id }))));
    this.bFault.classList.add('nm-fault');
    const esc = e => { if (e.key === 'Escape') { e.stopPropagation(); this._menu(false); this.bLayers.focus() } };
    this.menu = make('div', 'nm-menu', { hidden: true, role: 'radiogroup', 'aria-label': 'Background of the map', onkeydown: esc }, ...this.menuItems.map(m => m.e));
    return make('div', 'nm-ctl', { role: 'group', 'aria-label': 'Map controls' },
      make('div', 'nm-group', {}, this.bGeo, this.bTree), make('div', 'nm-group', {}, this.bLayers),
      make('div', 'nm-group', {}, b('plus', 'Zoom in (+)', () => this._zoomBy(1)), b('minus', 'Zoom out (-)', () => this._zoomBy(-1)),
        b('fit', 'Show everything (0)', () => { this.touched = false; this.fit() }), this.bFault), this.menu);
  }
  /** markers of the fault that stand on this network: its root cause and what it affects */
  _faultMarks() { return this.marks.filter(m => m.t && (m.kind === 'root' || m.kind === 'fault' || m.kind === 'affected')) }
  _menu(open) {
    if (!this.menu || this.menu.hidden === !open) return;
    this.menu.hidden = !open;
    this.bLayers.setAttribute('aria-expanded', String(open));
    if (open) (this.menuItems.find(m => m.id === this.basemap) || this.menuItems[0]).e.focus();
  }
  _buttons() {
    this.root.dataset.view = this.viewName;
    if (!this.bGeo) return;
    this.bGeo.setAttribute('aria-pressed', String(this.viewName === 'geo'));
    this.bTree.setAttribute('aria-pressed', String(this.viewName === 'tree'));
    this.bTree.classList.toggle('nm-off', !!this.graph && !this.tree);
    this.bTree.hidden = !!this.graph && !this.links.length;                    // points without links, such as the networks of the Overview
    const noFault = !this._faultMarks().some(m => m.kind !== 'affected');
    if (this.bFault.hidden !== noFault) { this.bFault.hidden = noFault; this._cover = null }
    for (const m of this.menuItems) {
      const off = m.id === 'osm' && this.shifted;
      m.e.setAttribute('aria-checked', String(m.id === this.basemap));
      m.e.setAttribute('aria-disabled', String(!!off));
      m.sub.textContent = off ? 'not for this network: its positions are not the real ones'
        : m.id === 'vector' && this.shifted ? 'this network is shown at another place than the real one' : m.text;
    }
  }
  /** a message over the map that goes away by itself */
  _note(text, ms = 9000) {
    this.note.textContent = text;
    this.note.hidden = false;
    clearTimeout(this._noteTimer);
    this._noteTimer = setTimeout(() => { this.note.hidden = true }, ms);
  }
  _say(text) { this.live.textContent = text }
  _credit() {
    const osm = 'https://www.openstreetmap.org/copyright', tree = this.viewName === 'tree';
    /* the shipped sets have names and positions of settlements from OpenStreetMap */
    const sites = /^generator_/.test((this.graph || {}).set || '') ? [['Sites: © OpenStreetMap contributors', osm]] : [];
    if (tree || this.basemap === 'none') return sites;
    return this.basemap === 'osm' ? [['© OpenStreetMap contributors', osm]]
      : [...sites, ['Land: GSHHG (LGPL)', 'https://www.soest.hawaii.edu/pwessel/gshhg/'], ['Places: GeoNames (CC BY 4.0)', 'https://www.geonames.org/']];
  }
  /** scale bar of at most 110 px: {px, text} */
  _scale() {
    if (!this.graph || this.mix > .5) return null;
    const kmPx = kmPerWorld(clamp(this.cam.y, .02, .98)) / this.S, top = 110 * kmPx, p = 10 ** Math.floor(Math.log10(top));
    const km = [5, 2, 1].map(k => k * p).find(k => k <= top);
    return { px: km / kmPx, text: km >= 1 ? num(km, 0) + ' km' : num(km * 1000, 0) + ' m' };
  }
  _status() {
    const g = this.graph, t = this.viewName === 'tree' && this.tree;
    this.info.textContent = !g ? '' : g.says ? g.says : t ? `management tree, ${t.D} hops deep` + (t.loose ? `, ${t.loose} sites outside` : '')
      : `${num(g.nodes.length, 0)} sites  ${num(this.links.length, 0)} links` + (this.shifted ? '  positions shifted: distances are right, places are not' : '');
    this.credit.replaceChildren(...this._credit().map(([s, href]) => make('a', '', { href, target: '_blank', rel: 'noopener' }, s)));
  }
  /** entries of the page first, then markers it did not name, then the kinds of sites and links of this network */
  _legendAll() {
    const g = this.graph, named = new Set(this.legendItems.map(i => i.kind)), auto = [];
    for (const k of ['root', 'fault', 'affected', 'rank', 'core', 'pin']) {
      if (!named.has(k) && this.marks.some(m => m.kind === k && m.t)) auto.push({ kind: k, text: MARK[k][0] });
    }
    for (const k of Object.keys(ROLE)) if (g && g.nodes.some(n => roleOf(n) === ROLE[k])) auto.push({ role: k, text: ROLE[k].text });
    for (const k of Object.keys(LINK)) if (this.links.some(e => linkLook(e.l) === LINK[k])) auto.push({ line: k, text: LINK[k].text });
    if (this.viewName === 'tree') auto.push({ line: 'other', text: 'link outside the tree' });
    return [...this.legendItems, ...auto];
  }
  _legend() {
    if (!this.opt.legend) return;
    const items = this._legendAll(), key = JSON.stringify(items) + theme.css('--bg');
    if (key === this._legendKey) return;
    this._legendKey = key;
    const focus = this.legendHead && document.activeElement === this.legendHead;
    this.legendBox.hidden = !items.length;
    const body = this.legendBody = make('div', 'nm-legend-body');
    const head = this.legendHead = make('button', 'nm-legend-head', { type: 'button', onclick: () => {
      const k = this._foldKey();
      recall(k, this.legendSet[k] = body.hidden);
      this._fold();
      this._dirty(NET | BASE);
    } }, 'Legend', glyph(ICON.down, 12));
    const net = make('div', 'nm-legend-net');                                   // sites and links of this network, in two columns
    for (const i of items) {
      const c = make('canvas', '', { 'aria-hidden': 'true' }), k = Math.max(2, Math.ceil(devicePixelRatio || 1)), x = c.getContext('2d');
      c.width = 24 * k; c.height = 16 * k;
      x.scale(k, k);
      legendIcon(x, i);
      const ends = i.ramp ? make('small', '', {}, `${i.from ?? ''} to ${i.to ?? ''}`) : null;
      (i.role || i.line ? net : body).append(make('div', 'nm-legend-row', {}, c, make('span', '', {}, i.text || ''), ends));
    }
    if (net.firstChild) body.append(net);
    this.legendBox.replaceChildren(head, body);
    this._fold();
    if (focus) head.focus();
    /* the page names its colours after the network: keep the network out from behind a legend that is larger than before */
    const young = performance.now() - this.shownAt < 800, tall = this.legendBox.offsetHeight;
    if (this.graph && !this.touched && (young || tall > this.legendTall + 4)) this.fit(null, { animate: !young });
    this.legendTall = young ? tall : Math.max(tall, this.legendTall);
  }
  _foldKey() { return this.W < 430 || this.H < 300 ? 'maplegend.small' : 'maplegend' }
  /** Opens or closes the legend: on a small map it starts closed, and each of the two sizes remembers its own choice. */
  _fold() {
    if (!this.legendBody) return;
    const k = this._foldKey(), open = this.legendSet[k] ?? recall(k) ?? k === 'maplegend';
    this.legendBody.hidden = !open;
    this.legendHead.setAttribute('aria-expanded', String(open));
    this._cover = null;
  }
  /** rectangles of the panels on the map, measured when they change */
  _covers() {
    if (!this._cover) {
      const o = this.root.getBoundingClientRect();
      this._cover = [...this.root.querySelectorAll('.nm-legend,.nm-group,.nm-hint,.nm-strip')].map(e => e.getBoundingClientRect()).filter(r => r.width)
        .map(r => [r.left - o.left - 3, r.top - o.top - 3, r.width + 6, r.height + 6]);
    }
    return this._cover;
  }

  /* ---------------------------------------------------------------- graph: indexes, layout, words */
  _clearGraph() {
    this.graph = this.tree = this.morph = null;
    this.shifted = false;
    this.pulses = [];
    this.links = []; this.at = []; this.ns = []; this.order = []; this.names = []; this.places = []; this.boxes = [];
    this.lineSets = []; this.dotSets = []; this.haloSets = []; this.flows = []; this.badges = []; this.halves = [];
    this.index = new Map(); this.linkIndex = new Map(); this.fade = new Map();
    this.gx = this.gy = this.nx = this.ny = this.tx = this.ty = new Float64Array(0);
    this.sx = this.sy = this.nr = this.ox = this.oy = new Float32Array(0);
    this.linkLen = 1e-4; this.mix = 0;
    this.viewName ??= 'geo';
    this.sum.textContent = 'No network is shown.';
  }
  _index(graph) {
    const { nodes } = graph, N = nodes.length, at = new Map(), pairs = new Map();
    this.graph = graph;
    this.index = new Map(nodes.map((n, i) => [String(n.id), i]));
    const placed = n => Number.isFinite(n.lat) && Number.isFinite(n.lon);       // a site without a position is not drawn
    this.gx = Float64Array.from(nodes, n => placed(n) ? mercX(n.lon) : NaN); this.gy = Float64Array.from(nodes, n => placed(n) ? mercY(n.lat) : NaN);
    this.nx = this.gx.slice(); this.ny = this.gy.slice();
    [this.sx, this.sy, this.nr, this.ox, this.oy] = Array.from({ length: 5 }, () => new Float32Array(N));
    nodes.forEach((n, i) => { const k = placed(n) ? `${n.lat.toFixed(5)} ${n.lon.toFixed(5)}` : i; if (at.has(k)) at.get(k).push(i); else at.set(k, [i]) });
    for (const l of at.values()) if (l.length > 1) l.forEach((i, k) => {       // sites with one position are shown next to each other
      this.ox[i] = 7 * Math.cos(k * TAU / l.length); this.oy[i] = 7 * Math.sin(k * TAU / l.length);
    });
    this.ns = nodes.map(() => ({ r: 3 }));
    this.order = nodes.map((_, i) => i).sort((a, b) => roleOf(nodes[a]).rank - roleOf(nodes[b]).rank || (nodes[b].degree || 0) - (nodes[a].degree || 0));
    this.names = nodes.map(siteName);
    this.places = this.names.map(s => s.replace(/^\S+ /, ''));
    this.at = nodes.map(() => []);
    for (const l of graph.links || []) {
      const a = this.index.get(String(l.a)), b = this.index.get(String(l.b)), id = String(l.id), k = this.links.length;
      if (a === undefined || b === undefined || a === b) continue;
      const pair = Math.min(a, b) + ' ' + Math.max(a, b);
      if (pairs.has(pair)) pairs.get(pair).push(k); else pairs.set(pair, [k]);
      this.links.push({ l, a, b, bend: 0, s: {}, tree: !!l.tree, g: new Float32Array(8) });
      if (!this.linkIndex.has(id)) this.linkIndex.set(id, k);
      this.at[a].push(k); this.at[b].push(k);
    }
    /* parallel links and opposite directions of one pair bend apart */
    for (const l of pairs.values()) l.forEach((k, i) => { const e = this.links[k]; e.bend = (i - (l.length - 1) / 2) * (e.a < e.b ? 1 : -1) });
    const len = this.links.map(e => Math.hypot(this.gx[e.a] - this.gx[e.b], this.gy[e.a] - this.gy[e.b])).filter(v => v > 0).sort((p, q) => p - q);
    this.linkLen = Math.max(len[len.length >> 1] || 1e-4, 1e-9);
    this._layoutTree();
  }
  _layoutTree() {
    const t = this.tree = treeLayout(this.graph.nodes, this.index), { gx, gy } = this;
    this.tx = gx; this.ty = gy;
    if (!t) return;
    let x0 = 9, y0 = 9, x1 = -9, y1 = -9;
    for (let i = 0; i < gx.length; i++) if (gx[i] === gx[i]) { x0 = Math.min(x0, gx[i]); x1 = Math.max(x1, gx[i]); y0 = Math.min(y0, gy[i]); y1 = Math.max(y1, gy[i]) }
    t.x = (x0 + x1) / 2; t.y = (y0 + y1) / 2; t.size = Math.max(x1 - x0, y1 - y0, 4 * this.linkLen) / 2;
    const at = (a, r) => [t.x + Math.cos(a) * r * t.size, t.y + Math.sin(a) * r * t.size], xy = this.graph.nodes.map((_, i) => at(t.th[i], t.rad[i]));
    this.tx = Float64Array.from(xy, p => p[0]); this.ty = Float64Array.from(xy, p => p[1]);
    for (const e of this.links) {                                              // control points of the curve in the tree, from a to b
      const up = t.up[e.b] === e.a ? 1 : t.up[e.a] === e.b ? -1 : 0, p = up < 0 ? e.b : e.a, c = up < 0 ? e.a : e.b, mid = (t.rad[p] + t.rad[c]) / 2;
      const q = up ? [at(t.rad[p] < .001 ? t.th[c] : t.th[p], mid), at(t.th[c], mid)] : [at(t.th[p], t.rad[p] * .72), at(t.th[c], t.rad[c] * .72)];
      e.tree = up !== 0;
      e.t = (up < 0 ? q.reverse() : q).flat();
    }
  }
  /** positions between map (0) and tree (1); sites near the core leave first */
  _travel() {
    const { tree: t, mix: m, gx, gy, tx, ty } = this;
    if (!t || !m) { this.nx.set(gx); this.ny.set(gy); return }
    for (let i = 0; i < gx.length; i++) {
      const k = inOut(clamp(m * 1.35 - .35 * t.depth[i] / t.D, 0, 1));
      this.nx[i] = lerp(gx[i], tx[i], k); this.ny[i] = lerp(gy[i], ty[i], k);
    }
  }
  /** {node}, {link} or {any} with an id or an element -> {kind, id, i | k, node | link} */
  _find(t) {
    if (!t || !this.graph) return null;
    const id = v => String(v !== null && typeof v === 'object' ? v.id : v);
    if (!none(t.any)) return this._find({ node: t.any }) || this._find({ link: t.any });
    if (!none(t.node)) { const i = this.index.get(id(t.node)); return i === undefined ? null : this._site(i) }
    if (none(t.link)) return null;
    const s = id(t.link).split('#')[0], k = this.linkIndex.get(s) ?? this.linkIndex.get(s.split('-').reverse().join('-'));
    return k === undefined ? null : this._line(k);
  }
  _site(i) { const node = this.graph.nodes[i]; return { kind: 'node', id: node.id, i, node } }
  _line(k) { const { l } = this.links[k]; return { kind: 'link', id: l.id, k, link: l } }
  _same(a, b) { return a === b || !!a && !!b && a.kind === b.kind && a.i === b.i && a.k === b.k }
  _public(t) { return !t ? null : { kind: t.kind, id: t.id, [t.kind]: t[t.kind] } }
  _valid(kind, id) { const p = this.picking; return !p || p.any || !!(kind === 'node' ? p.nodes : p.links)?.has(String(id)) }
  _emit(ev, v) { for (const fn of [...this.events[ev]]) try { fn(v) } catch (e) { console.error('map ' + ev, e) } }
  _tellView() {
    const { W, H, cam, S } = this, w = W / 2 / S, h = H / 2 / S;
    this._emit('view', { view: this.viewName, basemap: this.basemap, zoom: cam.z, center: [lonOf(cam.x), latOf(cam.y)],
      bbox: [lonOf(cam.x - w), latOf(cam.y + h), lonOf(cam.x + w), latOf(cam.y - h)] });
  }
  /** label and value pairs of an element; missing values are left out */
  _facts(t) {
    const row = (l, v, f = x => x) => none(v) ? null : [l, f(v)];
    const name = i => { const n = this.graph.nodes[i]; return n.name && n.name !== String(n.id) ? `${n.name} (${n.id})` : String(n.id) };
    if (t.kind === 'node') {
      const n = t.node, f = none(n.father) ? undefined : this.index.get(String(n.father));
      if (this.graph.says) return [];                                          // a point of the Overview: the page names its facts
      return [['Role', roleOf(n).text], ['Number', n.id], ['Links', this.at[t.i].length], f === undefined ? null : ['Managed through', name(f)],
        row('Hops to the core', n.depth), row('Device', n.device_type), row('Power group', n.power_group)].filter(Boolean);
    }
    const l = t.link, e = this.links[t.k];
    return [['Type', linkLook(l).text], ['Between', `${name(e.a)} and ${name(e.b)}`],
      row('Length', l.km, v => num(v) + ' km'), row('Frequency', l.freq_mhz, v => num(v / 1000, 2) + ' GHz'),
      row('Carriers', l.carriers, v => v + (l.protection ? ` (${l.protection}${l.xpic ? ', XPIC' : ''})` : '')), row('Fade margin', l.margin_db, v => num(v) + ' dB'),
      row('Capacity', l.cap_mbps, v => num(v, 0) + ' Mbit/s'), l.tree ? ['Management', 'part of the tree'] : null].filter(Boolean);
  }
  _tips(t) { return this.marks.filter(m => this._same(m.t, t)).map(m => [markOf(m.kind)[1], m.tip || `${markOf(m.kind)[0]} ${m.text || ''}`]) }
  _words(t) {
    const name = t.kind === 'node' ? t.node.name || t.id : 'link ' + t.id;
    return `${name}. ${this._facts(t).map(r => r.join(' ')).join(', ')}.` + this._tips(t).map(x => ` ${x[1]}.`).join('');
  }

  /* ---------------------------------------------------------------- camera */
  _limit() { const c = this.cam; c.z = clamp(c.z, 1.6, 18); c.x = clamp(c.x, 0, 1); c.y = clamp(c.y, .02, .98) }
  _fly(to, ms, pan = false) {
    this.zooming = this.glide = this.fly = null;
    if (ms) this.fly = { from: { ...this.cam }, to, t0: 0, ms, pan }; else { Object.assign(this.cam, to); this._limit() }
    this._dirty(CAM);
  }
  _zoomBy(dz, x = this.W / 2, y = this.H / 2) {
    const c = this.cam, S = 256 * 2 ** c.z, z = clamp((this.zooming ? this.zooming.z : c.z) + dz, 1.6, 18);
    this.fly = this.glide = null;
    this.touched = true;
    this.zooming = { z, x, y, wx: c.x + (x - this.W / 2) / S, wy: c.y + (y - this.H / 2) / S };
    this._dirty(CAM);
  }
  /** keeps the world point of a zoom under its place on the screen */
  _anchor() { const q = this.zooming, c = this.cam, S = 256 * 2 ** c.z; c.x = q.wx - (q.x - this.W / 2) / S; c.y = q.wy - (q.y - this.H / 2) / S; this._limit() }
  _panBy(dx, dy, ms = 180) {
    const S = 256 * 2 ** this.cam.z, at = this.fly && this.fly.pan ? this.fly.to : this.cam;
    this.touched = true;
    this._fly({ x: at.x + dx / S, y: at.y + dy / S, z: this.cam.z }, calm.matches ? 0 : ms, true);
  }
  /** one step of every movement; true while something still moves */
  _step(now, dt) {
    const c = this.cam;
    if (this.fly) {
      const f = this.fly, t = clamp((now - (f.t0 ||= now)) / f.ms, 0, 1), k = f.pan ? 1 - (1 - t) ** 3 : inOut(t), a = 2 ** -f.from.z, b = 2 ** -f.to.z;
      c.z = lerp(f.from.z, f.to.z, k);
      const u = Math.abs(a - b) < 1e-9 * a ? k : (2 ** -c.z - a) / (b - a);    // one point stays still while the scale changes
      c.x = lerp(f.from.x, f.to.x, u); c.y = lerp(f.from.y, f.to.y, u);
      if (t >= 1) { this.fly = null; Object.assign(c, f.to); this._limit() }
      this.need |= CAM;
    } else if (this.zooming) {
      const q = this.zooming;
      c.z = calm.matches || Math.abs(q.z - c.z) < .003 ? q.z : c.z + (q.z - c.z) * (1 - Math.exp(-dt / 75));
      this._anchor();
      if (c.z === q.z) this.zooming = null;
      this.need |= CAM;
    } else if (this.glide) {
      const g = this.glide, S = 256 * 2 ** c.z, k = Math.exp(-dt / 190);
      c.x -= g.x * dt / S; c.y -= g.y * dt / S; g.x *= k; g.y *= k;
      this._limit();
      if (Math.hypot(g.x, g.y) < .02) this.glide = null;
      this.need |= CAM;
    }
    if (this.morph) {
      const m = this.morph, t = m.ms ? clamp((now - (m.t0 ||= now)) / m.ms, 0, 1) : 1;
      this.mix = lerp(m.from, m.to, t);
      this._travel();
      if (t >= 1) this.morph = null;
      this.need |= CAM | BASE | NET;
    }
    return !!(this.fly || this.zooming || this.glide || this.morph);
  }

  /* ---------------------------------------------------------------- frames */
  _dirty(what) {
    this.need |= what;
    if (!this._raf && !this.dead) this._raf = requestAnimationFrame(t => { this._raf = 0; this._frame(t) });
  }
  _frame(now) {
    if (!this.W || !this.H || this.dead) return;
    if (pixelRatio() !== this.dpr) { this.resize(); return }
    const t0 = performance.now(), gap = this._last ? now - this._last : 0, moves = this._step(now, clamp(gap || 16, 1, 50)), busy = moves || !!this.held, g = this.graph;
    /* a frame that follows a full picture tells how fast this machine draws */
    if (this._full && gap > 0 && busy) { this.pace = lerp(this.pace, gap, .3); this.slow = this.pace > (this.slow ? 19 : 27) }
    let need = this.need | (busy ? 0 : this.rest), next = moves ? CAM : 0;     // next: what the following frame has to do
    this.need = 0;
    if (!busy) this.rest = 0;
    this._last = now;
    this.S = 256 * 2 ** this.cam.z;
    if (need & CAM) {
      if (!this._fits(this.base, busy, now)) need |= BASE;
      if (!this._fits(this.net, busy, now)) need |= NET | GLOW;
    }
    /* styles are asked at every redraw (DESIGN.md 6); a slow page function is spared while the camera moves */
    if (need & NET && g && (this.styleDirty || !busy || this.styleCost < 2.5)) this._styles();
    if (need & (CAM | NET)) this._project();
    if (need & NET && this._drawNet(clamp(gap || 16, 1, 50), now)) next |= NET;
    if (need & (GLOW | NET) && (this.picking || this._glowing)) this._drawGlow();
    if ((need & BASE || this.labelsMoved) && this._drawBase(clamp(gap || 16, 1, 50), now)) next |= BASE;
    this.labelsMoved = false;
    this._place(this.base); this._place(this.net); this._place(this.glow);
    if (need && this._drawFx(now)) next |= FX;
    if (need & CAM) this._moved(moves, now);
    this._full = !!(need & NET);
    const f = this.frames;
    f.last = performance.now() - t0; f.n++; f.sum += f.last; f.max = Math.max(f.max, f.last);
    /* on a slow machine the unfinished rest (pictures of the land, fading names) waits for the end of the movement */
    if (busy && this.slow) { this.rest |= next & (BASE | NET); next &= ~(BASE | NET) }
    if (next) this._dirty(next); else this._last = 0;
  }
  /** May the picture of a layer, made for another camera, still be shown?  At rest only the exact one is sharp. */
  _fits(layer, busy, now) {
    const s = layer.shot, { cam, S, W, H, M } = this;
    if (!s) return false;
    const k = S / s.S, dx = Math.abs(s.x - cam.x) * S, dy = Math.abs(s.y - cam.y) * S;
    if (!busy) return k === 1 && !dx && !dy;
    if (Math.abs(k - 1) > 1e-6 && (!this.slow || k > 1.4 || now - s.t > 240)) return false;
    return (W / 2 + M) * k - dx >= W / 2 && (H / 2 + M) * k - dy >= H / 2;
  }
  /** while a picture slides, new names appear at once: fading them in would draw everything again */
  _sliding() { return calm.matches || this.held === 'pan' || !!this.glide || !!(this.fly && this.fly.pan) }
  /** slides (and while zooming on a slow machine, stretches) a finished picture to the camera of now */
  _place(layer) {
    const s = layer.shot, { cam, S, W, H, M, dpr } = this;
    if (!s) return;
    const k = S / s.S, px = v => Math.round(v * dpr) / dpr, x = px((W / 2 + M) * (1 - k) + (s.x - cam.x) * S), y = px((H / 2 + M) * (1 - k) + (s.y - cam.y) * S);
    const t = k === 1 && !x && !y ? '' : `translate(${x}px,${y}px) scale(${k})`;
    if (layer.canvas.style.transform !== t) layer.canvas.style.transform = t;
  }
  _begin(c, now) {
    const m = c === this.fx ? 0 : this.M, d = this.dpr;
    c.setTransform(d, 0, 0, d, m * d, m * d);
    c.clearRect(-m, -m, this.W + 2 * m, this.H + 2 * m);
    c.globalAlpha = 1; c.lineJoin = 'round'; c.textBaseline = 'middle';
    c.shot = { x: this.cam.x, y: this.cam.y, S: this.S, t: now };
  }
  _moved(moves, now) {
    const s = this._scale(), text = s ? s.text : '';
    if (this.scaleText.textContent !== text) { this.scaleText.textContent = text; this.scaleBar.parentNode.hidden = !s }
    this.scaleBar.style.width = s ? Math.round(s.px) + 'px' : '0';
    if (!moves || now - (this._told || 0) > 150) { this._told = now; this._tellView() }
  }
  /** places on the screen, radii and curves for the camera of now */
  _project() {
    const { cam, S, W, H, tree, mix, sx, sy, nr, ns, nx, ny, ox, oy } = this, near = this.linkLen * S;
    this.L = mix && tree ? Math.exp(lerp(Math.log(near), Math.log(tree.gap * tree.size * S * 1.7), mix)) : near;     // pixels between neighbours
    const f = this.f = clamp(.3 + .7 * Math.sqrt(this.L / 34), .42, 1.45);
    this.lw = clamp(.5 + .5 * Math.sqrt(this.L / 34), .55, 1.3);
    for (let i = 0; i < sx.length; i++) {
      sx[i] = (nx[i] - cam.x) * S + W / 2 + ox[i] * f; sy[i] = (ny[i] - cam.y) * S + H / 2 + oy[i] * f;
      nr[i] = Math.max(.9, ns[i].r * f);
    }
    for (const m of this.marks) if (m.t && m.t.kind === 'node' && m.kind !== 'affected') nr[m.t.i] = Math.max(nr[m.t.i], 3.4);
    for (const e of this.links) this._curve(e);
  }
  /** e.g = start, two control points, end on the screen; on the way to the tree links bend late, straight ones are drawn faster */
  _curve(e) {
    const { sx, sy, nr, cam, S, W, H } = this, m = clamp((this.mix - .8) / .2, 0, 1), g = e.g, dx = sx[e.b] - sx[e.a], dy = sy[e.b] - sy[e.a], d = Math.hypot(dx, dy) || 1;
    let ax = sx[e.a], ay = sy[e.a], bx = sx[e.b], by = sy[e.b];
    e.curved = !!e.bend || m > 0 && !!e.t;
    if (!e.curved) {                                                           // a straight link leaves a thin gap around its sites
      const gap = this.f > .62 ? 1.6 : 0, p = nr[e.a] + gap, q = nr[e.b] + gap, k = d > (p + q) * 1.5 ? 1 / d : 0;
      ax += dx * p * k; ay += dy * p * k; bx -= dx * q * k; by -= dy * q * k;
    }
    g[0] = ax; g[1] = ay; g[6] = bx; g[7] = by;
    g[2] = ax + (bx - ax) / 3; g[3] = ay + (by - ay) / 3; g[4] = bx + (ax - bx) / 3; g[5] = by + (ay - by) / 3;
    if (e.bend) { const k = e.bend * 9 * clamp(this.f, .6, 1.2) / d; g[2] -= dy * k; g[3] += dx * k; g[4] -= dy * k; g[5] += dx * k }
    if (m && e.t) for (let i = 0; i < 4; i++) g[2 + i] = lerp(g[2 + i], (e.t[i] - (i & 1 ? cam.y : cam.x)) * S + (i & 1 ? H : W) / 2, m);
  }
  _trace(c, e) { const g = e.g; c.beginPath(); c.moveTo(g[0], g[1]); if (e.curved) c.bezierCurveTo(g[2], g[3], g[4], g[5], g[6], g[7]); else c.lineTo(g[6], g[7]) }
  /** a dashed link, dash by dash and only on the screen: single flat strokes are the fastest thing the GPU draws */
  _dashes(c, e, on, off) {
    if (e.curved) { c.setLineDash([on, off]); this._trace(c, e); c.stroke(); c.setLineDash([]); return }
    const g = e.g, dx = g[6] - g[0], dy = g[7] - g[1], d = Math.hypot(dx, dy) || 1, ux = dx / d, uy = dy / d;
    const n = Math.max(1, Math.round((d + off) / (on + off))), step = (d + off) / n;
    let a = 0, b = d;
    for (const [p, u, hi] of [[g[0], ux, this.W], [g[1], uy, this.H]]) {
      const q = (-this.M - p) / u, r = (hi + this.M - p) / u;
      if (Math.abs(u) > 1e-6) { a = Math.max(a, Math.min(q, r)); b = Math.min(b, Math.max(q, r)) }
    }
    for (let i = Math.floor(a / step); i < n && i * step < b; i++) {
      const s = i * step, t = Math.min(d, s + step - off);
      c.beginPath(); c.moveTo(g[0] + ux * s, g[1] + uy * s); c.lineTo(g[0] + ux * t, g[1] + uy * t); c.stroke();
    }
  }
  /** the point of a link at t = 0..1 */
  _point(e, t) {
    const g = e.g, u = 1 - t, a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, d = t * t * t;
    return [a * g[0] + b * g[2] + c * g[4] + d * g[6], a * g[1] + b * g[3] + c * g[5] + d * g[7]];
  }
  _spot(t) { return t.kind === 'node' ? [this.sx[t.i], this.sy[t.i]] : this._point(this.links[t.k], .5) }
  /** may a link touch the picture? */
  _seen({ g }, m = 20) {
    const q = this.M + m, X = this.W + q, Y = this.H + q;
    return !(g[0] < -q && g[2] < -q && g[4] < -q && g[6] < -q || g[0] > X && g[2] > X && g[4] > X && g[6] > X
      || g[1] < -q && g[3] < -q && g[5] < -q && g[7] < -q || g[1] > Y && g[3] > Y && g[5] > Y && g[7] > Y);
  }
  _inside(x, y, m = 24) { const q = this.M + m; return x > -q && x < this.W + q && y > -q && y < this.H + q }
  /** token of the colour behind the network */
  _ground() { return this.mix > .5 || this.basemap === 'none' ? '--map-water' : '--map-land' }

  /* ---------------------------------------------------------------- base layer */
  /** true while pictures are missing or names still fade in */
  _drawBase(dt, now) {
    const { base: c, W, H, M, mix } = this, geo = 1 - mix, vector = this.basemap === 'vector';
    let more = false;
    this._begin(c, now);
    c.fillStyle = theme.css('--map-water');
    c.fillRect(-M, -M, W + 2 * M, H + 2 * M);
    if (geo > 0) {
      c.globalAlpha = geo;
      if (vector) {
        const { cam, S } = this, w = W / S, h = H / S;
        if (cam.z > 4.6) background.need(cam.x - .8 * w, cam.y - .8 * h, cam.x + .8 * w, cam.y + .8 * h);
        more = this.land.draw(c, this, !!(this.zooming || this.fly && !this.fly.pan || this.held === 'pinch'));
      }
      if (this.basemap === 'osm') this.tiles.draw(c, this);
      if (this.graph) {
        c.fillStyle = this.basemap === 'osm' ? theme.fade('--accent', .16) : theme.css('--grid-2');
        for (const [, x, y] of this._grid(M)) if (none(x)) c.fillRect(-M, y, W + 2 * M, 1); else c.fillRect(x, -M, 1, H + 2 * M);
      }
      c.globalAlpha = 1;
    }
    if (mix > 0 && this.tree) this._drawRings(c, mix);
    if (geo > .5 && vector) more = this._drawPlaces(c, dt) || more;
    return more;
  }
  /** lines of the graticule as [text, x, y] with one of x, y empty; a grid in kilometres where degrees would be wrong */
  _grid(M) {
    const { cam, S, W, H } = this, out = [], w = (W / 2 + M) / S, h = (H / 2 + M) / S;
    const x0 = cam.x - w, x1 = cam.x + w, y0 = clamp(cam.y - h, 0, 1), y1 = clamp(cam.y + h, 0, 1);
    const X = x => Math.round((x - cam.x) * S + W / 2), Y = y => Math.round((y - cam.y) * S + H / 2);
    if (this.shifted && this.basemap !== 'vector') {
      const b = this.graph.bbox || [0, 0, 0, 0], cx = (mercX(b[0]) + mercX(b[2])) / 2, cy = (mercY(b[1]) + mercY(b[3])) / 2, unit = 1 / kmPerWorld(cy);
      const step = [.1, .2, .5, 1, 2, 5, 10, 20, 50, 100, 200, 500, 1000].find(s => s * unit * S >= 105) || 2000;
      for (let k = Math.ceil((x0 - cx) / unit / step); cx + k * step * unit < x1; k++) out.push([`${num(k * step)} km`, X(cx + k * step * unit)]);
      for (let k = Math.ceil((y0 - cy) / unit / step); cy + k * step * unit < y1; k++) out.push([`${num(-k * step)} km`, null, Y(cy + k * step * unit)]);
      return out;
    }
    const step = [1 / 60, 2 / 60, 5 / 60, 10 / 60, 20 / 60, 30 / 60, 1, 2, 5, 10, 20, 30].find(s => s * S / 360 >= 105) || 30;
    const text = (v, p, m) => {
      const a = Math.round(Math.abs(v) * 60), d = Math.floor(a / 60);
      return `${d}°${step < 1 ? String(a % 60).padStart(2, '0') + '′' : ''}${a ? v > 0 ? p : m : ''}`;
    };
    for (let k = Math.ceil(lonOf(x0) / step); k * step <= lonOf(x1); k++) out.push([text(k * step, 'E', 'W'), X(mercX(k * step))]);
    for (let k = Math.ceil(latOf(y1) / step); k * step <= latOf(y0); k++) out.push([text(k * step, 'N', 'S'), null, Y(mercY(k * step))]);
    return out;
  }
  _drawRings(c, alpha) {
    const { cam, S, W, H, M, tree: t } = this, R = t.size * S, cx = (t.x - cam.x) * S + W / 2, cy = (t.y - cam.y) * S + H / 2;
    const g = c.createRadialGradient(cx, cy, 0, cx, cy, R * 1.05);
    g.addColorStop(0, theme.fade('--accent', theme.dark ? .11 : .09)); g.addColorStop(1, theme.fade('--accent', 0));
    c.globalAlpha = alpha;
    c.fillStyle = g; c.fillRect(-M, -M, W + 2 * M, H + 2 * M);
    c.strokeStyle = theme.css('--grid-2'); c.lineWidth = 1;
    const every = this._everyRing();
    for (const r of t.rings) if (r.d % every === 0 || r.d === 1) { c.beginPath(); c.arc(cx, cy, r.r * R, 0, TAU); c.stroke() }
    c.globalAlpha = 1;
  }
  /** deep trees show every second, fifth, ... ring */
  _everyRing() {
    const { tree: t } = this, apart = t.rings.length > 1 ? (t.rings[1].r - t.rings[0].r) * t.size * this.S : 99;
    return [1, 2, 5, 10, 20, 50].find(n => n * apart >= 22) || 100;
  }
  /** names of the rings, above the sites, on the ray with the fewest of them */
  _drawHops(c) {
    const { cam, S, W, H, tree: t } = this, R = t.size * S, cx = (t.x - cam.x) * S + W / 2, cy = (t.y - cam.y) * S + H / 2, f = font(11), every = this._everyRing();
    c.font = f; c.textAlign = 'center'; c.textBaseline = 'middle';
    for (const r of t.rings) if (r.d % every === 0 && (r.d || r.r * R > 30)) {
      const k = r.d ? r.r * R : 0, s = r.d ? `${r.d} hop${r.d > 1 ? 's' : ''}` : 'cores', w = textWidth(f, s) + 10, x = Math.round(cx + Math.cos(t.free) * k), y = Math.round(cy + Math.sin(t.free) * k);
      if (this.room.taken(x - w / 2, y - 8, w, 16)) continue;                    // a name, a badge or a panel stands there
      c.fillStyle = theme.fade('--map-water', .86); c.beginPath(); c.roundRect(x - w / 2, y - 8, w, 16, 4); c.fill();
      c.fillStyle = theme.css('--ink-2'); c.fillText(s, x, y + .5);
    }
  }
  /** Names of places, the larger ones first, each where no site, name or panel is in the way. */
  _drawPlaces(c, dt) {
    const { cam, S, W, H, M, placeRoom: room } = this, zoom = cam.z + .35, w2 = (W / 2 + M) / S, h2 = (H / 2 + M) / S;
    const list = [], step = this._sliding() ? 1 : dt / 160, old = this.placeNow, now = this.placeNow = new Map();          // place -> {side, opacity}
    for (const b of background.blocks) for (const p of b.places) {
      if (p.z > zoom) break;
      if (Math.abs(p.x - cam.x) < w2 && Math.abs(p.y - cam.y) < h2) list.push(p);
    }
    list.sort((a, b) => a.z - b.z || b.k - a.k);
    room.copy(this.room);
    for (const [, x, y] of this._grid(0)) if (none(x)) room.take(0, y - 15, 64, 16); else room.take(x, 0, 60, 17);          // the numbers at the edges
    const twins = new Set(this.boxes.map(b => this.places[b.i]));               // a site of the same name is written already
    let more = false;
    for (const p of list) {
      const x = (p.x - cam.x) * S + W / 2, y = (p.y - cam.y) * S + H / 2, big = p.k > 2, f = font([11, 11, 12, 13.5, 15, 15][p.k], big ? 600 : 400);
      const t = p.k > 3 ? p.name.toUpperCase() : p.name, gap = p.k > 3 ? .8 : 0, w = textWidth(f, t) + t.length * gap, h = big ? 17 : 14;
      const side = q => [big ? [-w / 2, 0] : [6, 0], [6, 0], [-w - 6, 0], [-w / 2, -13], [-w / 2, 13], [17, 0], [-w - 17, 0], [-w / 2, -22], [-w / 2, 22]][q];
      const was = old.get(p) || { q: -1, a: 0 };
      let best = -1, low = 2.5;
      if (!twins.has(p.name)) for (const q of was.q < 0 ? [0, 1, 2, 3, 4, 5, 6, 7, 8] : [was.q, 0, 1, 2, 3, 4, 5, 6, 7, 8]) {      // it keeps its side while that is free
        const [dx, dy] = side(q);
        if (room.taken(x + dx - 4, y + dy - h / 2 - 2, w + 8, h + 4)) continue;
        const n = room.crowd(x + dx, y + dy - h / 2, w, h);
        if (n < low) { low = n; best = q; if (!n) break }
      }
      if (best >= 0) {
        const [dx, dy] = side(best);
        if (best !== was.q) { was.q = best; was.a = 0 }
        room.take(x + dx - 4, y + dy - h / 2 - 2, w + 8, h + 4);
      }
      was.a = clamp(was.a + (best >= 0 ? step : -step), 0, 1);
      if (was.a > 0 && was.a < 1) more = true;
      if (!was.a || was.q < 0) continue;
      const [dx, dy] = side(was.q);
      now.set(p, was);
      c.globalAlpha = was.a * [.75, .8, .88, .94, 1, 1][p.k];
      if (!big || was.q) { c.fillStyle = theme.css('--map-label'); c.beginPath(); c.arc(x, y, big ? 1.9 : 1.5, 0, TAU); c.fill() }
      this.stamps.text(c, t, x + dx, y + dy, f, '--map-label', '--map-land', gap);
    }
    this.stamps.flush(c);
    return more;
  }

  /* ---------------------------------------------------------------- net layer */
  /** Asks the page for the looks of all elements and sorts them into groups that share colour and width. */
  _styles() {
    const t0 = performance.now(), { graph: g, user, picking } = this, tree = this.viewName === 'tree', lines = new Map(), dots = new Map(), halos = new Map();
    const ask = (fn, x) => {
      try { return fn && fn(x) || {} } catch (e) { if (!this.userError) { this.userError = true; console.error('map style', e) } return {} }
    };
    const into = (map, key, first, i) => { let b = map.get(key); if (!b) map.set(key, b = { ...first(), list: [] }); b.list.push(i) };
    this.flows = []; this.badges = []; this.halves = [];
    this.links.forEach((e, k) => {
      const l = e.l, d = linkLook(l), u = ask(user.link, l), s = e.s, own = tree && e.tree;
      s.color = u.color ?? (own ? '--net-tree' : d.color);
      s.width = u.width ?? d.width + (d === LINK.radio ? .22 * Math.min(3, (l.carriers || 1) - 1) : 0) + (own ? .4 : 0);
      s.down = u.down ?? (u.color === '--net-down' || u.color === 'var(--net-down)');
      s.dash = u.dash ?? (s.down ? [4, 4] : d.dash);
      s.alpha = (u.alpha ?? 1) * (tree && !e.tree ? .38 : 1) * (picking && !this._valid('link', l.id) ? .3 : 1);
      s.glow = u.glow ? typeof u.glow === 'string' ? u.glow : s.color : null;
      s.flow = u.flow === true ? 1 : u.flow || 0;
      s.label = u.label; s.ab = u.ab; s.ba = u.ba;
      const z = s.down ? 3 : none(u.color) ? own ? 1 : 0 : 2;
      if (s.ab || s.ba) this.halves.push(k);
      else into(lines, `${z}|${s.color}|${s.width}|${s.dash}|${s.alpha}|${s.glow}`, () => (
        { z, color: theme.css(s.color), width: s.width, dash: s.dash && s.dash.length ? s.dash : null, alpha: s.alpha, glow: s.glow && theme.css(s.glow) }), k);
      if (s.flow) this.flows.push(k);
    });
    g.nodes.forEach((n, i) => {
      const d = roleOf(n), u = ask(user.node, n), s = this.ns[i], { state } = u, off = state === 'off' || state === 'dark';
      const fill = u.fill ?? (off ? '--map-land' : d.fill), stroke = u.stroke ?? (state === 'off' ? '--crit' : off ? '--ink-3' : d.stroke);
      const width = u.width ?? (u.stroke || off ? 1.6 : d.width), shape = SHAPE[u.shape] ? u.shape : d.shape;
      s.r = u.r ?? d.r; s.label = u.label; s.alpha = (u.alpha ?? 1) * (picking && !this._valid('node', n.id) ? .25 : 1);
      s.halo = null; s.badge = null;
      if (u.halo) {
        const h = typeof u.halo === 'object' ? u.halo : { color: u.halo === true ? '--crit' : u.halo }, alpha = (h.alpha ?? .3) * s.alpha;
        s.haloR = h.r; s.halo = h.color || '--crit';
        into(halos, s.halo + alpha, () => ({ color: theme.css(s.halo), alpha }), i);
      }
      if (!none(u.badge)) {
        const b = typeof u.badge === 'object' ? u.badge : { text: u.badge };
        s.badge = String(b.text); s.badgeColor = b.color || s.halo || '--accent';
        this.badges.push(i);
      }
      const key = `${shape}|${fill}|${stroke}|${width}|${state}`;
      into(dots, key + s.alpha, () => (
        { key, shape: SHAPE[shape], fill: theme.css(fill), stroke: stroke && theme.css(stroke), width, alpha: s.alpha, state, rank: d.rank }), i);
    });
    this.badges.sort((a, b) => (parseFloat(this.ns[b].badge) || 0) - (parseFloat(this.ns[a].badge) || 0));
    this.lineSets = [...lines.values()].sort((a, b) => a.z - b.z);
    this.dotSets = [...dots.values()].sort((a, b) => b.rank - a.rank);
    this.haloSets = [...halos.values()];
    const own = this.marks.filter(m => m.t && m.t.kind === 'node' && m.kind !== 'affected');
    this.marked = new Map(own.sort((a, b) => markOf(a.kind)[2] - markOf(b.kind)[2]).map(m => [m.t.i, m.kind]));
    this.styleDirty = false;
    this.styleCost = performance.now() - t0;
  }
  /** true while names still fade in */
  _drawNet(dt, now) {
    const { net: c, f, lw, sx, sy, nr, room, stamps, links, ns } = this, ground = this._ground(), marks = this.marks.filter(m => m.t);
    this._begin(c, now);
    room.clear();
    this.boxes = [];
    if (!this.graph) return false;
    for (const r of this._covers()) room.take(...r);
    this._drawDistance(c);

    /* ---- links: many small strokes with flat ends; long paths and round ends are far slower on the GPU */
    const run = (b, width, color, alpha, dash) => {
      c.globalAlpha = alpha; c.strokeStyle = color; c.lineWidth = width;
      for (const k of b.list) {
        const e = links[k];
        if (!this._seen(e)) continue;
        if (dash) this._dashes(c, e, dash[0] * lw, (dash[1] ?? dash[0]) * lw); else { this._trace(c, e); c.stroke() }
      }
    };
    for (const b of this.lineSets) {
      if (b.glow) { run(b, b.width * lw + 9, b.glow, .13 * b.alpha); run(b, b.width * lw + 4, b.glow, .22 * b.alpha) }
      run(b, Math.max(.55, b.width * lw), b.color, b.alpha, b.dash);
    }
    for (const k of this.halves) this._drawHalves(c, links[k]);
    for (const m of marks) if (m.t.kind === 'link') this._drawMarkedLink(c, m);
    c.globalAlpha = 1;
    if (this.L > 13) for (const e of links) if (e.s.down && this._seen(e)) {
      const [x, y] = this._point(e, .5);
      c.strokeStyle = theme.css('--net-down'); c.lineWidth = 2;
      c.beginPath(); c.moveTo(x - 4, y - 4); c.lineTo(x + 4, y + 4); c.moveTo(x + 4, y - 4); c.lineTo(x - 4, y + 4); c.stroke();
    }

    /* ---- halos */
    for (const b of this.haloSets) {
      c.fillStyle = c.strokeStyle = b.color; c.lineWidth = 1.2;
      for (const i of b.list) if (this._inside(sx[i], sy[i], 40)) {
        const q = ns[i].haloR, r = Math.max(nr[i] + 3, none(q) ? nr[i] + 7 * Math.sqrt(f) : q * clamp(Math.sqrt(f), .62, 1.15));
        c.beginPath(); c.arc(sx[i], sy[i], r, 0, TAU);
        c.globalAlpha = b.alpha; c.fill();
        c.globalAlpha = Math.min(1, b.alpha * 2.1); c.stroke();
      }
    }

    /* ---- sites: plain discs are drawn, everything else is copied from a stamp */
    for (const b of this.dotSets) {
      const edge = b.stroke && f > .5 ? Math.round(b.width * clamp(f, .6, 1.2) * 4) / 4 : 0, plain = b.shape === SHAPE.circle && !edge && !b.state;
      let t = null, was = -1;
      c.globalAlpha = b.alpha; c.fillStyle = b.fill;
      for (const i of b.list) if (this._inside(sx[i], sy[i])) {
        room.cover(sx[i], sy[i], nr[i] + 1);
        if (plain) { c.beginPath(); c.arc(sx[i], sy[i], nr[i], 0, TAU); c.fill(); continue }
        const r = Math.round(nr[i] * 4) / 4, a = Math.ceil(r * 1.35 + edge + 1);
        if (r !== was) t = stamps.get(`${b.key}|${r}|${edge}`, -a, -a, 2 * a, 2 * a, q => {
          q.fillStyle = b.fill; q.beginPath(); b.shape(q, 0, 0, r); q.fill();
          q.strokeStyle = b.stroke; q.lineWidth = edge;
          if (b.state === 'dark') q.setLineDash([2.5, 2]);
          if (edge) q.stroke();
          if (b.state === 'off') { const k = r * .55; q.lineWidth = 1.6; q.beginPath(); q.moveTo(-k, -k); q.lineTo(k, k); q.moveTo(k, -k); q.lineTo(-k, k); q.stroke() }
        });
        was = r;
        stamps.put(c, t, sx[i], sy[i]);
      }
    }
    stamps.flush(c);

    /* ---- markers; several on one site stand around each other */
    const u = clamp(f, .74, 1.12), outer = new Map();
    for (const m of [...marks].sort((a, b) => markOf(a.kind)[2] - markOf(b.kind)[2] || (parseFloat(b.text) || 0) - (parseFloat(a.text) || 0))) {
      const [x, y] = this._spot(m.t), key = m.t.kind + m.t.id, r = Math.max(m.t.kind === 'node' ? nr[m.t.i] : 2.5, outer.get(key) || 0);
      if (!this._inside(x, y, 40) || m.t.kind === 'link' && m.kind === 'affected') continue;
      drawMarker(c, m.kind, x, y, r, { text: m.kind === 'rank' ? m.text : '', u, ground });
      outer.set(key, m.kind === 'root' || m.kind === 'fault' ? Math.max(6.4 * u, r * 1.1 + 1.6 * u) + 6 * u : r + ({ affected: 5, rank: 8 }[m.kind] ?? 3) * u);
      room.cover(x, y, r + 12 * u);
      if (m.kind === 'rank') room.take(x + r, y - r - 18 * u, 18 * u, 17 * u);
    }
    return this._drawWords(c, marks, dt, ground);
  }
  /** a link whose two directions have their own colour: each half belongs to the direction that leaves its site */
  _drawHalves(c, e) {
    if (!this._seen(e)) return;
    const { s, g } = e, [mx, my] = this._point(e, .5);
    for (const [v, x, y] of [[s.ab, g[0], g[1]], [s.ba, g[6], g[7]]]) {
      const o = v && typeof v === 'object' ? v : { color: v }, d = Math.hypot(mx - x, my - y) || 1, ux = (mx - x) / d, uy = (my - y) / d;
      const w = Math.max(1, (o.width || s.width) * this.lw), a = w + 2.4, tip = Math.max(0, d - 1.5), end = d > 16 ? tip - a * 1.4 : tip, ex = x + ux * end, ey = y + uy * end;
      c.globalAlpha = s.alpha; c.strokeStyle = c.fillStyle = theme.css(o.color || s.color); c.lineWidth = w;
      c.beginPath(); c.moveTo(x, y); c.lineTo(ex, ey); c.stroke();
      if (d <= 16) continue;
      c.beginPath(); c.moveTo(x + ux * tip, y + uy * tip); c.lineTo(ex - uy * a * .8, ey + ux * a * .8); c.lineTo(ex + uy * a * .8, ey - ux * a * .8); c.fill();
    }
  }
  _drawMarkedLink(c, m) {
    const e = this.links[m.t.k], strong = m.kind === 'root' || m.kind === 'fault', w = Math.max(1.4, e.s.width * this.lw);
    if (!this._seen(e)) return;
    c.strokeStyle = theme.css(markOf(m.kind)[1]);
    for (const [width, alpha] of strong ? [[w + 11, .14], [w + 5.5, .28]] : [[w + 5, .38]]) { c.globalAlpha = alpha; c.lineWidth = width; this._trace(c, e); c.stroke() }
    c.globalAlpha = 1; c.lineWidth = w + .8;
    if (strong) if (m.kind === 'fault' || e.s.down) this._dashes(c, e, 7, 5); else { this._trace(c, e); c.stroke() }
  }
  /** circles of a given number of kilometres, for a weather cell or a distance */
  _drawDistance(c) {
    if (this.mix > .5) return;
    for (const r of this.ringList) {
      const t = this._find(r);
      if (!t) continue;
      const [x, y] = this._spot(t), R = r.km / kmPerWorld(t.kind === 'node' ? this.gy[t.i] : this.cam.y) * this.S;
      const color = r.color || { fault: '--truth', root: '--truth', rank: '--algo', alarm: '--crit' }[r.kind] || '--accent';
      if (R < 3 || x + R < -this.M || x - R > this.W + this.M || y + R < -this.M || y - R > this.H + this.M) continue;
      c.globalAlpha = .075; c.fillStyle = theme.css(color); c.beginPath(); c.arc(x, y, R, 0, TAU); c.fill();
      ring(c, x, y, R, 1.4, theme.css(color), .85, [6, 5]);
      this._plate(c, r.text || num(r.km) + ' km', x, y - R, color);
    }
  }
  /** small text on a plate, centred */
  _plate(c, text, x, y, color = '--ink') {
    const f = font(11, 600), w = textWidth(f, text) + 10;
    this.stamps.put(c, this.stamps.get('plate ' + color + text, -w / 2 - 1, -9, w + 2, 18, q => {
      q.beginPath(); q.roundRect(-w / 2, -8, w, 16, 4); q.fillStyle = theme.fade('--panel', .92); q.fill();
      q.strokeStyle = theme.fade(color, .55); q.lineWidth = 1; q.stroke();
      q.font = f; q.textAlign = 'center'; q.fillStyle = theme.css({ '--truth': '--truth-ink', '--algo': '--algo-ink' }[color] || color); q.fillText(text, 0, .5);
    }), x, y);
    this.room.take(x - w / 2, y - 9, w, 18);
  }
  /** Badges, names of links and sites, each only where there is room; true while names still fade in. */
  _drawWords(c, marks, dt, ground) {
    const { sx, sy, nr, f, L, room, W, H, ns, stamps, graph: g } = this;
    /* the name of a fault comes first and is always written: below its diamond, else above it or beside it.  Its root site and its
       root link stand close together in a small picture: one name is enough there */
    const done = [];
    const first = m => m.kind === 'root' || m.kind === 'fault', named = marks.filter(m => m.text && m.kind !== 'rank' && !(m.kind === 'affected' && L < 40));
    const label = m => {
      const must = first(m), [x, y] = this._spot(m.t), w = textWidth(font(11, 600), String(m.text)) + 10;
      const R = Math.max(6.4, (m.t.kind === 'node' ? nr[m.t.i] : 3) * 1.1 + 1.6) + 14, sides = [[0, R], [0, -R], [R + w / 2, 0], [-R - w / 2, 0]];
      if (!this._inside(x, y, 0) || must && done.some(d => d[0] === m.text && Math.hypot(d[1] - x, d[2] - y) < 40)) return;
      if (must) done.push([m.text, x, y]);
      const cut = (a, b) => x >= 0 && x <= W && y >= 0 && y <= H && (x + a < w / 2 || x + a > W - w / 2 || y + b < 9 || y + b > H - 31);
      const free = sides.slice(0, must ? 4 : 1).filter(([a, b]) => !room.taken(x + a - w / 2, y + b - 7, w, 14) && !(must && cut(a, b)));
      const at = must && free.find(([a, b]) => room.crowd(x + a - w / 2, y + b - 7, w, 14) < w / 4) || free[0] || must && sides[0];
      if (at) this._plate(c, String(m.text), x + at[0], y + at[1], markOf(m.kind)[1]);
    };
    named.filter(first).forEach(label);
    let left = L > 10 ? 400 : 60;
    for (const i of this.badges) {
      if (!left || !this._inside(sx[i], sy[i])) continue;
      const s = ns[i], px = f > 1.05 ? 11 : 10, ff = font(px, 700), w = Math.max(px + 4, textWidth(ff, s.badge) + 7), h = px + 4;
      const x = sx[i] + nr[i] * .7 + 1, y = this.marked.get(i) === 'rank' ? sy[i] + nr[i] * .7 + 3 : sy[i] - nr[i] * .7 - h;          // the number of a rank is at the top
      if (room.taken(x + 1, y + 1, w - 2, h - 2)) continue;
      left--;
      room.take(x, y, w, h);
      c.globalAlpha = s.alpha;
      stamps.put(c, stamps.get(`badge ${s.badge}|${s.badgeColor}|${px}|${ground}`, -2, -2, w + 4, h + 4, q => {
        q.beginPath(); q.roundRect(0, 0, w, h, h / 2); q.strokeStyle = theme.css(ground); q.lineWidth = 2.5; q.stroke();
        q.fillStyle = theme.css(s.badgeColor); q.fill();
        q.fillStyle = theme.on(s.badgeColor); q.font = ff; q.textAlign = 'center'; q.fillText(s.badge, w / 2, h / 2 + .5);
      }), x, y);
    }
    c.globalAlpha = 1;
    for (const e of this.links) if (!none(e.s.label) && this._seen(e) && Math.hypot(e.g[6] - e.g[0], e.g[7] - e.g[1]) > 46) {
      const [x, y] = this._point(e, .5);
      if (!room.taken(x - 14, y - 7, 28, 14)) this._plate(c, String(e.s.label), x, y);
    }
    named.filter(m => !first(m)).forEach(label);
    /* sites: chosen and marked ones first, then by role; every name tries four sides and keeps the side it has */
    const step = this._sliding() ? 1 : dt / 130, from = [16, 24, 52, 64], old = this.fade, next = this.fade = new Map(), must = new Set(this.marked.keys());
    let more = false, sign = 0;
    if (this.sel && this.sel.kind === 'node') must.add(this.sel.i);
    const name = (i, force) => {
      const s = ns[i], rank = roleOf(g.nodes[i]).rank, x = sx[i], y = sy[i];
      if (s.label === '' || s.label === false || !force && (none(s.label) && L < from[rank] || s.alpha < .5) || !this._inside(x, y, 0)) return;
      const t = none(s.label) ? this.names[i] : String(s.label), px = rank < 2 ? 12 : 11, ff = font(px, force ? 600 : 400), w = textWidth(ff, t), h = px + 2;
      const d = nr[i] + 4 + (this.marked.has(i) ? 13 : 0), was = old.get(i);
      let best = -1, low = force ? 60 : 4.5, bx = 0, by = 0;
      for (let j = was ? -1 : 0; j < 4; j++) {                                  // right, left, above, below; first the side it has
        const q = j < 0 ? was.q : j, qx = q === 0 ? x + d : q === 1 ? x - d - w : x - w / 2, qy = q < 2 ? y - h / 2 : q === 2 ? y - d - h + 1 : y + d - 1;
        if (room.taken(qx - 1, qy, w + 2, h)) continue;
        const off = x > 0 && x < W && (qx < 2 || qx + w > W - 2 || qy < 2 || qy + h > H - 24) ? force ? 20 : 2 : 0, n = room.crowd(qx, qy, w, h) + off - (j < 0 ? 1.5 : 0);
        if (n < low) { low = n; best = q; bx = qx; by = qy; if (n <= 0) break }
      }
      if (best < 0) return;
      const a = clamp((was ? was.a : 0) + step, 0, 1);
      if (a < 1) more = true;
      room.take(bx - 1, by, w + 2, h);
      next.set(i, { q: best, a });
      c.globalAlpha = a * s.alpha;
      stamps.text(c, t, bx, by + h / 2, ff, force ? '--ink' : '--ink-2', ground);
      this.boxes.push({ i, x: bx - x, y: by - y, w, h });
      sign = (sign * 31 + i * 4 + best) % 1e9;
    };
    for (const i of must) name(i, true);
    if (L > from[0] || ns.some(s => s.label)) for (const i of this.order) if (!must.has(i)) name(i, false);
    stamps.flush(c);
    if (sign !== this.nameSign) { this.nameSign = sign; this.labelsMoved = this.basemap === 'vector' }           // place names make room
    return more;
  }
  _drawGlow() {
    const { glow: c, picking: p, net, f, sx, sy, nr } = this;
    this._glowing = !!p;
    if (c.canvas.width !== (p ? net.canvas.width : 1)) {                       // the layer has a size only while it is used
      c.canvas.width = p ? net.canvas.width : 1; c.canvas.height = p ? net.canvas.height : 1;
      for (const k of ['left', 'top', 'width', 'height']) c.canvas.style[k] = net.canvas.style[k];
    }
    if (!p || !this.graph) return;
    this._begin(c, 0);
    Object.assign(c.shot, net.shot);
    if (p.any) return;
    c.strokeStyle = c.fillStyle = theme.css('--accent');
    const q = clamp(f, .5, 1.1);
    for (const e of this.links) if (this._valid('link', e.l.id) && this._seen(e)) {
      for (const [w, a] of p.prefLinks.has(String(e.l.id)) ? [[13, .16], [7.5, .34]] : [[7, .2]]) { c.globalAlpha = a; c.lineWidth = w * q; this._trace(c, e); c.stroke() }
    }
    this.graph.nodes.forEach((n, i) => {
      if (this._valid('node', n.id) && this._inside(sx[i], sy[i])) for (const [w, a] of p.prefNodes.has(String(n.id)) ? [[13, .16], [7, .4]] : [[4.5, .3]]) {
        c.globalAlpha = a; c.beginPath(); c.arc(sx[i], sy[i], nr[i] + w * q, 0, TAU); c.fill();
      }
    });
    c.globalAlpha = 1;
  }

  /* ---------------------------------------------------------------- fx layer */
  /** true while something moves */
  _drawFx(now) {
    const { fx: c, nr, sx, sy, sel, hov } = this, accent = theme.css('--accent');
    let more = false;
    this._begin(c, now);
    if (!this.graph) return false;
    if (this.mix < .5) this._drawEdge(c); else if (this.tree && this.mix === 1) this._drawHops(c);
    if (this.flows.length && this.shown) more = this._drawFlows(c, now);
    if (hov && !this._same(hov, sel)) {
      if (hov.kind === 'link') this._lift(c, this.links[hov.k], .8);
      else {
        c.strokeStyle = accent; c.globalAlpha = .55; c.lineWidth = 1.8;
        for (const k of this.at[hov.i]) { this._trace(c, this.links[k]); c.stroke() }
        ring(c, sx[hov.i], sy[hov.i], nr[hov.i] + 4, 1.8, accent);
        ring(c, sx[hov.i], sy[hov.i], nr[hov.i] + 6.5, 5, accent, .18);
      }
    }
    if (sel) {                                                                 // brackets close in on the element; a site shows its way to the core
      const t = clamp((now - this.selAt) / 320, 0, 1), k = calm.matches ? 0 : (1 - t) ** 3, [x, y] = this._spot(sel), r = sel.kind === 'node' ? nr[sel.i] : 3;
      if (sel.kind === 'link') this._lift(c, this.links[sel.k], 1); else if (this.tree) this._drawPath(c, sel.i, accent);
      ring(c, x, y, r + 4.5, 5, accent, .2);
      brackets(c, x, y, r + 8 + 26 * k, accent);
      more ||= k > .001;
    }
    if (this.pulses.length) more = this._drawPulses(c, now) || more;
    return more;
  }
  /** numbers of the graticule at the left and top edge, where no panel, name or badge stands */
  _drawEdge(c) {
    const { W } = this, color = this.basemap === 'osm' ? '--ink' : '--ink-3', f = font(11);
    for (const [t, gx, gy] of this._grid(0)) {
      const row = none(gx), x = row ? 8 : gx + 4, y = row ? gy - 7 : 10, w = textWidth(f, t);
      c.fillStyle = theme.css('--line-2');
      if (row) c.fillRect(0, gy, 5, 1); else c.fillRect(gx, 0, 1, 5);
      if (row ? gy < 34 : gx < 40 || x + w > W - 4) continue;
      if (!this.room.taken(x, y - 7, w, 14)) this.stamps.text(c, t, x, y, f, color, this._ground());
    }
    this.stamps.flush(c);
  }
  /** Traffic: short dashes move along the link.  With reduced motion one arrow shows the direction. */
  _drawFlows(c, now) {
    const f = this.f, still = calm.matches, light = theme.dark ? .55 : -.25;
    c.lineWidth = clamp(2.4 * f, 1.4, 3);
    c.globalAlpha = .95;
    for (const k of this.flows) {
      const e = this.links[k], g = e.g, len = Math.hypot(g[6] - g[0], g[7] - g[1]), fl = e.s.flow;
      if (len < 9 || Math.max(g[0], g[6]) < 0 || Math.min(g[0], g[6]) > this.W || Math.max(g[1], g[7]) < 0 || Math.min(g[1], g[7]) > this.H) continue;
      c.strokeStyle = this._tint(e.s.color, light);
      for (const [v, dir] of typeof fl === 'object' ? [[fl.ab || 0, 1], [fl.ba || 0, -1]] : [[Math.abs(fl), Math.sign(fl)]]) {
        if (!v) continue;
        const gap = lerp(70, 24, clamp(v, 0, 1)), n = still ? 1 : Math.max(1, Math.round(len / gap)), tail = Math.min(6 * f, len * .3) / len;
        const phase = still ? .5 : now * (.018 + .035 * clamp(v, 0, 1.5)) / gap % 1;
        for (let i = 0; i < n; i++) {
          const q = dir < 0 ? 1 - (i + phase) / n : (i + phase) / n, p = this._point(e, q), o = this._point(e, clamp(q - dir * tail, 0, 1));
          c.beginPath();
          if (still) {
            const d = Math.hypot(p[0] - o[0], p[1] - o[1]) || 1, ux = (p[0] - o[0]) / d * 5, uy = (p[1] - o[1]) / d * 5;
            c.moveTo(p[0] - ux - uy * .8, p[1] - uy + ux * .8); c.lineTo(p[0], p[1]); c.lineTo(p[0] - ux + uy * .8, p[1] - uy - ux * .8);
          } else { c.moveTo(o[0], o[1]); c.lineTo(p[0], p[1]) }
          c.stroke();
        }
      }
    }
    c.globalAlpha = 1;
    return !still;
  }
  /** lighter (k > 0) or darker (k < 0) */
  _tint(color, k) {
    const key = `tint ${k} ${color}`;
    if (!theme.known.has(key)) theme.known.set(key, `rgb(${theme.rgb(color).slice(0, 3).map(v => Math.round(k > 0 ? lerp(v, 255, k) : v * (1 + k))).join(',')})`);
    return theme.known.get(key);
  }
  _drawPath(c, from, color) {
    const { up } = this.tree;
    c.strokeStyle = color; c.globalAlpha = .8; c.lineWidth = 2; c.setLineDash([3, 4]);
    for (let i = from, n = 0; up[i] >= 0 && n < 99; i = up[i], n++) {
      const e = this.at[i].map(k => this.links[k]).find(q => q.a === up[i] || q.b === up[i]);
      if (e) this._trace(c, e); else { c.beginPath(); c.moveTo(this.sx[i], this.sy[i]); c.lineTo(this.sx[up[i]], this.sy[up[i]]) }
      c.stroke();
    }
    c.setLineDash([]); c.globalAlpha = 1;
  }
  _lift(c, e, a) {
    c.strokeStyle = theme.css('--accent');
    for (const [w, o] of [[12, .16], [6, .28], [2.4, 1]]) { c.globalAlpha = o * a; c.lineWidth = w; this._trace(c, e); c.stroke() }
    c.globalAlpha = 1;
  }
  _drawPulses(c, now) {
    const still = calm.matches, q = clamp(this.f, .6, 1.1);
    this.pulses = this.pulses.filter(p => now - p.t0 < 1000);
    for (const p of this.pulses) {
      const t = clamp((now - p.t0) / 1000, 0, 1), k = still ? .35 : 1 - (1 - t) ** 3, color = theme.css(p.color);
      const [x, y] = this._spot(p.t), r = p.t.kind === 'node' ? this.nr[p.t.i] : 2;
      if (x < -50 || x > this.W + 50 || y < -50 || y > this.H + 50) continue;
      if (p.t.kind === 'link') { c.globalAlpha = (1 - t) * .7; c.strokeStyle = color; c.lineWidth = 2 + 7 * (1 - k); this._trace(c, this.links[p.t.k]); c.stroke() }
      ring(c, x, y, r + 3 + 30 * k * q, 2.6 * (1 - t) + .5, color, (1 - t) * .95);
      if (p.kind === 'fault' && !still) ring(c, x, y, r + 3 + 52 * k * q, 1.4, color, (1 - t) * .6);
    }
    if (this.pulses.length && still) setTimeout(() => this._dirty(FX), 1010);
    return this.pulses.length > 0 && !still;
  }

  /* ---------------------------------------------------------------- pointer and keyboard */
  /** The element at a point: sites within 12 px or their name, links within 7 px; while picking only valid ones. */
  _hit(x, y) {
    if (!this.graph) return null;
    const { sx, sy, nr, graph: g, picking } = this, ok = (kind, id) => !picking || this._valid(kind, id);
    let i = -1, d = 1e9, k = -1, e = 7;
    for (let j = 0; j < sx.length; j++) {
      const q = Math.hypot(sx[j] - x, sy[j] - y);
      if (q < d && q <= Math.max(12, nr[j] + 5) && ok('node', g.nodes[j].id)) { d = q; i = j }
    }
    this.links.forEach((l, j) => { if (this._seen(l, 8) && ok('link', l.l.id)) { const q = this._away(l, x, y); if (q < e) { e = q; k = j } } });
    if (i >= 0 && (k < 0 || d <= nr[i] + 4 || e > 3)) return this._site(i);
    if (k >= 0) return this._line(k);
    const b = this.boxes.find(q => x >= sx[q.i] + q.x && x <= sx[q.i] + q.x + q.w && y >= sy[q.i] + q.y && y <= sy[q.i] + q.y + q.h);
    return b && ok('node', g.nodes[b.i].id) ? this._site(b.i) : null;
  }
  /** distance of a point from a link */
  _away(e, x, y) {
    let best = 1e9, [ax, ay] = this._point(e, 0);
    for (let j = 1, n = e.curved ? 8 : 1; j <= n; j++) {
      const [bx, by] = this._point(e, j / n), dx = bx - ax, dy = by - ay, t = clamp(((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy || 1), 0, 1);
      best = Math.min(best, Math.hypot(ax + dx * t - x, ay + dy * t - y));
      ax = bx; ay = by;
    }
    return best;
  }
  _hover(t, quiet) {
    if (!t) this.tip.hidden = true;
    if (this._same(t, this.hov)) return;
    this.hov = t;
    this.pad.style.cursor = t ? 'pointer' : '';
    this._dirty(FX);
    if (!quiet) this._emit('hover', this._public(t));
  }
  _showTip(t, x, y) {
    const row = ([a, b]) => make('div', 'nm-tip-row', {}, make('span', '', {}, a), make('span', '', {}, String(b)));
    let extra = null;
    try { extra = this.tipFn && this.tipFn(this._public(t)) } catch (e) { console.error('map tooltip', e) }
    const marks = this._tips(t).map(([color, text]) => { const e = make('div', 'nm-tip-mark', {}, text); e.style.setProperty('--c', `var(${color})`); return e });
    this.tip.replaceChildren(make('b', '', {}, t.kind === 'node' ? t.node.name || `site ${t.id}` : `Link ${t.id}`), ...marks, ...this._facts(t).map(row));
    if (typeof extra === 'string') this.tip.append(make('div', 'nm-tip-extra', {}, extra));
    else if (Array.isArray(extra)) this.tip.append(...extra.filter(Boolean).map(row));
    if (this.picking) this.tip.append(make('div', 'nm-tip-extra', {}, 'Click to choose'));
    this.tip.hidden = false;
    const w = this.tip.offsetWidth, h = this.tip.offsetHeight, left = x + 16 + w > this.W ? Math.max(4, x - w - 14) : x + 16;
    const top = clamp(y + 14 + h > this.H ? y - h - 12 : y + 14, 4, Math.max(4, this.H - h - 4));
    this.tip.style.transform = `translate(${Math.round(left)}px,${Math.round(top)}px)`;
  }
  _choose(t) {
    const p = this.picking;
    if (p) {
      if (!t) return;
      this.pick(null);
      this._say('Chosen: ' + this._words(t));
      p.onPick?.(this._public(t));
      return;
    }
    this.select(t && { [t.kind]: t[t.kind] });
    this._emit('select', this._public(this.sel));
  }
  _cancelPick() { const p = this.picking; if (!p) return; this.pick(null); this._say('The choice is cancelled.'); p.onCancel?.() }
  _input() {
    const { pad } = this, down = new Map(), at = e => { const r = pad.getBoundingClientRect(); return [e.clientX - r.left, e.clientY - r.top] };
    const pair = () => { const [a, b] = [...down.values()]; return { x: (a[0] + b[0]) / 2, y: (a[1] + b[1]) / 2, d: Math.max(8, Math.hypot(a[0] - b[0], a[1] - b[1])) } };
    let start = null, moved = false, pinch = null, trail = [];
    pad.addEventListener('pointerdown', e => {
      if (e.button) return;
      this._menu(false);
      pad.setPointerCapture(e.pointerId);
      down.set(e.pointerId, at(e));
      this.glide = this.zooming = this.fly = null;
      if (down.size === 1) { start = at(e); moved = false; trail = [] }
      if (down.size === 2) { pinch = { d: pair().d, z: this.cam.z }; moved = true; this.held = 'pinch' }
    });
    pad.addEventListener('pointermove', e => {
      const p = at(e), was = down.get(e.pointerId), c = this.cam, S = 256 * 2 ** c.z;
      if (!was) {
        if (e.pointerType === 'touch') return;
        const t = this._hit(...p), la = latOf(c.y + (p[1] - this.H / 2) / S), lo = lonOf(c.x + (p[0] - this.W / 2) / S);
        this.coord.textContent = !this.graph || this.mix > .5 || this.shifted ? ''
          : `${Math.abs(la).toFixed(4)} ${la < 0 ? 'S' : 'N'}  ${Math.abs(lo).toFixed(4)} ${lo < 0 ? 'W' : 'E'}`;
        this._hover(t);
        if (t) this._showTip(t, ...p);
        return;
      }
      if (down.size === 2) {
        const a = pair();
        down.set(e.pointerId, p);
        const b = pair();
        c.z = clamp(pinch.z + Math.log2(b.d / pinch.d), 1.6, 18);
        this.zooming = { z: c.z, x: b.x, y: b.y, wx: c.x + (a.x - this.W / 2) / S, wy: c.y + (a.y - this.H / 2) / S };
        this._anchor();
        this.zooming = null;
      } else {
        if (!moved && Math.hypot(p[0] - start[0], p[1] - start[1]) < 4) return;
        if (!moved) { moved = true; this.held = 'pan'; this._hover(null); pad.classList.add('nm-drag') }
        c.x -= (p[0] - was[0]) / S; c.y -= (p[1] - was[1]) / S;
        this._limit();
        trail.push([performance.now(), ...p]);
        if (trail.length > 6) trail.shift();
        down.set(e.pointerId, p);
      }
      this.touched = true;
      this._dirty(CAM);
    });
    const up = e => {
      if (!down.delete(e.pointerId)) return;
      if (down.size) { pinch = null; this.held = 'pan'; return }
      const now = performance.now(), a = trail.find(t => now - t[0] < 110), p = at(e);
      pad.classList.remove('nm-drag');
      this.held = null;
      if (!moved && e.type === 'pointerup') {
        const t = this._hit(...p);
        this._choose(t);
        if (!t) this._hover(null); else if (e.pointerType === 'touch') this._showTip(t, ...p);
      } else if (a && now - a[0] > 8 && !calm.matches && !pinch) this.glide = { x: (p[0] - a[1]) / (now - a[0]), y: (p[1] - a[2]) / (now - a[0]) };
      start = pinch = null;
      this._dirty(CAM);
    };
    pad.addEventListener('pointerup', up);
    pad.addEventListener('pointercancel', up);
    pad.addEventListener('pointerleave', e => { this.coord.textContent = ''; if (e.pointerType !== 'touch') this._hover(null) });        // a finger leaves after every tap
    pad.addEventListener('wheel', e => {
      e.preventDefault();
      const d = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
      this.tip.hidden = true;
      this._zoomBy(clamp(-d * (e.ctrlKey ? .012 : .0034), -1.2, 1.2), ...at(e));
    }, { passive: false });
    pad.addEventListener('dblclick', e => this._zoomBy(e.shiftKey ? -1 : 1, ...at(e)));
    pad.addEventListener('keydown', e => { if (!e.ctrlKey && !e.metaKey && !e.altKey && this._key(e)) { e.preventDefault(); e.stopPropagation() } });
    /* Escape also works while the focus is in a form next to the map */
    document.addEventListener('keydown', this._onEsc = e => { if (e.key === 'Escape' && this.picking) { e.preventDefault(); this._cancelPick() } });
  }
  /** true when the key meant the map */
  _key(e) {
    const dir = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
    if (dir) { if (this.picking || e.shiftKey) this._walk(...dir); else this._panBy(dir[0] * 110, dir[1] * 110) }
    else if (e.key === '+' || e.key === '=') this._zoomBy(.7);
    else if (e.key === '-' || e.key === '_') this._zoomBy(-.7);
    else if (e.key === '0') { this.touched = false; this.fit() }
    else if ((e.key === 'Enter' || e.key === ' ') && this.hov) this._choose(this.hov);
    else if (e.key === 'Escape' && this.picking) this._cancelPick();
    else if (e.key === 'Escape' && this.sel) this._choose(null);
    else return false;
    return true;
  }
  /** keyboard: the nearest site (or valid target) in one direction; the first key press takes the one nearest to the centre */
  _walk(dx, dy) {
    if (!this.graph) return;
    const from = this.picking ? this.hov : this.sel, [x, y] = from ? this._spot(from) : [this.W / 2, this.H / 2], m = 60;
    let best = null, low = 1e9;
    const look = t => {
      const p = this._spot(t), along = (p[0] - x) * dx + (p[1] - y) * dy, side = Math.abs((p[0] - x) * dy - (p[1] - y) * dx);
      const s = from ? along + 2.2 * side : Math.hypot(along, side);
      if ((along > .5 || !from) && s < low && !this._same(t, from)) { low = s; best = t }
    };
    this.graph.nodes.forEach((n, i) => { if (this._valid('node', n.id)) look(this._site(i)) });
    if (this.picking) this.links.forEach((e, k) => { if (this._valid('link', e.l.id)) look(this._line(k)) });
    if (!best) return;
    const [bx, by] = this._spot(best);
    if (bx < m || bx > this.W - m || by < m || by > this.H - m) this._panBy(bx - this.W / 2, by - this.H / 2, 260);
    if (this.picking) { this._hover(best); this._say(this._words(best)) } else this._choose(best);
  }
}

/* ================================================================== sketch */
const sketches = new WeakMap(), alive = new Set();
theme.subs.add(() => { for (const r of alive) { const c = r.deref(); if (!c) alive.delete(r); else if (c.isConnected) paint(c) } });
const sizes = new ResizeObserver(list => { for (const e of list) paint(e.target) });

/** Small static drawing for lists and cards: links, sites by role, diamonds for faults and roots.
    faults, roots: site ids, link ids, {node}, {link} or Truth objects.  It draws itself again when the canvas changes its size
    or the theme changes. */
export function sketch(canvas, graph, { faults = [], roots = [] } = {}) {
  const known = sketches.has(canvas);
  sketches.set(canvas, { graph, faults, roots });
  if (!known) { alive.add(new WeakRef(canvas)); sizes.observe(canvas) }
  paint(canvas);
  return canvas;
}
function paint(canvas) {
  const { graph: g, faults, roots } = sketches.get(canvas) || {}, k = pixelRatio(), c = canvas.getContext('2d');
  if (!g) return;
  const W = canvas.clientWidth || +canvas.getAttribute('width') || 240, H = canvas.clientHeight || +canvas.getAttribute('height') || 140;
  const w = Math.round(W * k), h = Math.round(H * k);
  if (canvas.clientWidth && (canvas.width !== w || canvas.height !== h)) { canvas.width = w; canvas.height = h }
  c.setTransform(canvas.width / W, 0, 0, canvas.height / H, 0, 0);
  c.clearRect(0, 0, W, H);
  const nodes = g.nodes.filter(n => Number.isFinite(n.lat) && Number.isFinite(n.lon));
  if (!nodes.length) return;
  const X = nodes.map(n => mercX(n.lon)), Y = nodes.map(n => mercY(n.lat)), pad = Math.min(16, H * .12);
  const x0 = Math.min(...X), x1 = Math.max(...X), y0 = Math.min(...Y), y1 = Math.max(...Y);
  const S = Math.min((W - 2 * pad) / (x1 - x0 || 1e-6), (H - 2 * pad) / (y1 - y0 || 1e-6));
  const px = X.map(x => W / 2 + (x - (x0 + x1) / 2) * S), py = Y.map(y => H / 2 + (y - (y0 + y1) / 2) * S);
  const at = new Map(nodes.map((n, i) => [String(n.id), i])), f = clamp(Math.sqrt(W * H / nodes.length) / 17, .3, 1) * clamp(H / 250, .55, 1);
  const ends = l => l ? [at.get(String(l.a)), at.get(String(l.b))] : [];
  for (const d of Object.values(LINK)) {
    c.strokeStyle = theme.css(d.color); c.lineWidth = Math.max(.5, d.width * f * .9); c.setLineDash(d.dash ? [3, 2] : []); c.globalAlpha = .9;
    c.beginPath();
    for (const l of g.links || []) if (linkLook(l) === d) {
      const [a, b] = ends(l);
      if (a !== undefined && b !== undefined) { c.moveTo(px[a], py[a]); c.lineTo(px[b], py[b]) }
    }
    c.stroke();
  }
  c.setLineDash([]); c.globalAlpha = 1;
  for (const d of [ROLE.leaf, ROLE.relay, ROLE.hub, ROLE.core]) {
    c.fillStyle = theme.css(d.fill); c.beginPath();
    nodes.forEach((n, i) => { if (roleOf(n) === d) SHAPE[d.shape](c, px[i], py[i], Math.max(d === ROLE.core ? 2 : .75, d.r * f * .8)) });
    c.fill();
  }
  const links = new Map((g.links || []).map(l => [String(l.id), l])), u = clamp(H / 190, .34, .95);
  /** every form the pages use -> points */
  const spots = v => {
    if (none(v)) return [];
    if (typeof v === 'object') {
      if (v.root_nodes || v.root_links) return [...v.root_nodes || [], ...v.root_links || []].flatMap(spots);
      return spots(v.node ?? v.link ?? v.id);
    }
    const id = String(v).split('#')[0], i = at.get(id), l = links.get(id) || links.get(id.split('-').reverse().join('-'));
    if (i !== undefined) return [[px[i], py[i]]];
    const [a, b] = ends(l);
    return a === undefined || b === undefined ? [] : [[(px[a] + px[b]) / 2, (py[a] + py[b]) / 2]];
  };
  for (const [list, kind] of [[faults, 'fault'], [roots, 'root']]) for (const v of [...list || []].flatMap(spots).slice(0, 60)) drawMarker(c, kind, v[0], v[1], 0, { u });
}
