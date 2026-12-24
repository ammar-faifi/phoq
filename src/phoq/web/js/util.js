// Shared constants and formatting. Scene unit: 1 = 1 cm; the breadboard top is at y = 0.
// No physics lives here: every number shown comes from the Python lab server.

export const GRID = 2.5;                // M6 hole pitch: 25 mm
// Size of each optical table (they are all alike).
export const TABLE = { width: 150, depth: 90, thickness: 20, legHeight: 72 };
// The tables, side by side along x and centered on x = 0: one per party when the lab runs
// parties (left to right in their declared order, unless another order keeps linked stations
// closer) and they don't share one, else a single one without a name. `x` is a table's center;
// the shelf layout adds `boards`, the heights of its shelf's boards from the lower one up, and
// `shelfTop`, the height of the top of the highest thing on them.
export const TABLES = [{ name: '', x: 0 }];
export const TABLE_GAP = 30;            // cm between neighboring tables; a multiple of 5 keeps the hole grid
// The shelf behind each table: the setup's instruments on the upper board (top at y), the laptops
// and the network switch on the lower one (top at lowerY); both boards are `depth` deep, and what
// sits on them stays `inset` in from their ends. What doesn't fit on them goes on boards added
// above, the laptops below the instruments.
export const SHELF = { y: 48.8, lowerY: 18, depth: 28, z: -59, inset: 3 };

// Common optical-table / breadboard sizes [cm] (width along x, depth along z).
export const TABLE_PRESETS = [
  { w: 90, d: 60, label: 'Breadboard' },
  { w: 120, d: 90, label: 'Small table' },
  { w: 150, d: 90, label: 'Standard' },
  { w: 180, d: 120, label: '6′ × 4′' },
  { w: 240, d: 120, label: '8′ × 4′' },
  { w: 300, d: 150, label: '10′ × 5′' },
  { w: 360, d: 150, label: '12′ × 5′' },
  { w: 480, d: 180, label: '16′ × 6′' },
];
export const TABLE_LIMITS = { wMin: 60, wMax: 500, dMin: 45, dMax: 200 };

/** Resize the tables (multiples of 5 cm keep the hole grid aligned with the edges). */
export function setTableDims(w, d) {
  const r5 = (v) => Math.round(v / 5) * 5;
  TABLE.width = clamp(r5(w), TABLE_LIMITS.wMin, TABLE_LIMITS.wMax);
  TABLE.depth = clamp(r5(d), TABLE_LIMITS.dMin, TABLE_LIMITS.dMax);
  SHELF.z = -TABLE.depth / 2 - 14;
  const pitch = TABLE.width + TABLE_GAP;
  TABLES.forEach((t, i) => { t.x = (i - (TABLES.length - 1) / 2) * pitch; });
  return { w: TABLE.width, d: TABLE.depth };
}

/** One table per name, left to right (none or one name: the single table). */
export function setTables(names) {
  TABLES.length = 0;
  for (const name of names.length > 1 ? names : ['']) TABLES.push({ name, x: 0 });
  setTableDims(TABLE.width, TABLE.depth);
}

/** The table nearest x. */
export const tableAt = (x) => TABLES.reduce((a, b) => (Math.abs(b.x - x) < Math.abs(a.x - x) ? b : a));
export const tableNamed = (name) => TABLES.find((t) => t.name === name);
/** x range of a table's top, or of its shelf boards. */
export const tableSpan = (t) => ({ xMin: t.x - TABLE.width / 2, xMax: t.x + TABLE.width / 2 });
export const shelfSpan = (t) => ({ xMin: t.x - TABLE.width / 2 + SHELF.inset, xMax: t.x + TABLE.width / 2 - SHELF.inset });
/** x range of the whole row of tables. */
export function rowSpan() {
  const half = (TABLES.length * TABLE.width + (TABLES.length - 1) * TABLE_GAP) / 2;
  return { xMin: -half, xMax: half, width: 2 * half };
}
/** Whether (x, z) lies on a table top, at least `margin` in from its edges. */
export function onATable(x, z, margin = 0) {
  return Math.abs(x - tableAt(x).x) <= TABLE.width / 2 - margin && Math.abs(z) <= TABLE.depth / 2 - margin;
}

/** Table size as meters, e.g. "1.5 × 0.9 m". */
export const fmtTable = (w, d) => `${w / 100} × ${d / 100} m`;
export const CH_COLORS = ['#facc15', '#22d3ee', '#f472b6', '#4ade80'];

// Fiber connector color code: flat polish (UPC, and PC) blue, angled polish (APC) green.
export const CONNECTOR_COLORS = { 'FC/UPC': 0x2563eb, 'FC/PC': 0x2563eb, 'FC/APC': 0x16a34a };
export const connectorColor = (type) => CONNECTOR_COLORS[type] ?? CONNECTOR_COLORS['FC/UPC'];
export const connectorCss = (type) => `#${connectorColor(type).toString(16).padStart(6, '0')}`;
export const isAngled = (type) => typeof type === 'string' && type.endsWith('APC');

const PREFIX = [[1e9, 'G'], [1e6, 'M'], [1e3, 'k'], [1, ''], [1e-3, 'm'], [1e-6, 'µ'], [1e-9, 'n'], [1e-12, 'p'], [1e-15, 'f']];

/** Format a number with an SI prefix: fmtSI(2.3e-4, 'A') -> "230 µA". */
export function fmtSI(v, unit = '', digits = 3) {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  if (v === 0) return `0 ${unit}`.trim();
  const a = Math.abs(v);
  for (const [s, p] of PREFIX) {
    if (a >= s * 0.9995) return `${Number((v / s).toPrecision(digits))} ${p}${unit}`;
  }
  return `${Number((v / 1e-15).toPrecision(digits))} f${unit}`;
}

/** Wavelength → color: true color in the visible, false color for the infrared bands. */
export function wavelengthColor(m) {
  const nm = m * 1e9;
  if (nm >= 380 && nm <= 700) {
    let r = 0, g = 0, b = 0;
    if (nm < 440) { r = (440 - nm) / 60; b = 1; }
    else if (nm < 490) { g = (nm - 440) / 50; b = 1; }
    else if (nm < 510) { g = 1; b = (510 - nm) / 20; }
    else if (nm < 580) { r = (nm - 510) / 70; g = 1; }
    else if (nm < 645) { r = 1; g = (645 - nm) / 65; }
    else { r = 1; }
    const c = [r, g, b].map((v) => Math.round(255 * Math.min(1, v * 0.9 + 0.1)));
    return { hex: (c[0] << 16) | (c[1] << 8) | c[2], css: `rgb(${c.join(',')})` };
  }
  if (nm < 1000) return { hex: 0xe0245e, css: '#ff4d7d' };
  if (nm < 1450) return { hex: 0x9b5cff, css: '#a978ff' };
  return { hex: 0xff3fb4, css: '#ff5cc0' };
}

export const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

/** Snap a coordinate to the center of the nearest breadboard hole. */
export const snapToHole = (v) => Math.round((v - GRID / 2) / GRID) * GRID + GRID / 2;

export const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

/** Seconds since a start as hours:minutes:seconds, 00:03:25. The hours don't stop at 99. */
export function fmtElapsed(s) {
  const n = Math.floor(s + 1e-6), two = (v) => String(v).padStart(2, '0');   // 87 s may come as 86.99999999999999
  return `${two(Math.floor(n / 3600))}:${two(Math.floor(n / 60) % 60)}:${two(n % 60)}`;
}

/** A time that may be short: 2.56 ms, and from a minute on 00:42:40. */
export const fmtTime = (s) => (s >= 60 ? fmtElapsed(s) : fmtSI(s, 's'));

/** How often something happens: mark(t) each time, hz(t) for the rate now, with t in ms. */
export class Rate {
  constructor(window = 3000) {
    this.window = window;   // ms averaged over
    this.times = [];
  }

  mark(t) {
    this.times.push(t);
    while (this.times.length > 2 && t - this.times[0] > this.window) this.times.shift();
  }

  /** Mean rate [Hz], falling towards 0 once nothing comes any more; null before the second mark. */
  hz(t) {
    const n = this.times.length - 1;
    if (n < 1) return null;
    const mean = (this.times[n] - this.times[0]) / n, since = t - this.times[n];
    return 1000 / (since > 2 * mean ? since : mean);
  }

  clear() { this.times = []; }
}

/** Set a toggle button's state, for the eye and for a screen reader. */
export function press(btn, on) {
  btn.classList.toggle('on', on);
  btn.setAttribute('aria-pressed', String(on));
}

/**
 * Holds a panel's rebuild while the user works in one of its controls. The lab's state
 * arrives on every change on the server, a party's AWG pattern each block among them, and a
 * rebuild would close an open dropdown or drop what is being typed: it is made once the
 * control is changed or left instead.
 */
export class EditGuard {
  constructor(root, rebuild) {
    this.root = root;
    this.active = null;   // the control in use
    this.stale = false;   // a rebuild waits for it
    this.quiet = false;   // the rebuild giving the focus back is not the user
    const start = (e) => {
      if (this.quiet) return;
      const el = e.target.closest?.('.numbox')?.querySelector('input') ?? e.target;   // a number box's ▾ is part of it
      if (el.matches?.('select, input, textarea')) this.active = el;
    };
    const done = () => {
      this.active = null;
      // a tick later, once a Tab has moved the focus on: rebuilt under it, the focus would go back
      if (this.stale) { this.stale = false; setTimeout(rebuild); }
    };
    for (const ev of ['pointerdown', 'keydown', 'focusin']) root.addEventListener(ev, start);
    root.addEventListener('change', done);
    // once the focus has settled: on another control here, that one is in use instead
    root.addEventListener('focusout', () => setTimeout(() => { if (document.activeElement !== this.active) done(); }));
  }

  /** Whether a rebuild has to wait; it is then made when the control is changed or left. */
  hold() {
    const busy = !!this.active && this.active === document.activeElement && this.root.contains(this.active);
    if (busy) this.stale = true;
    return busy;
  }

  /** Give the focus back after a rebuild without counting it as the user's. */
  refocus(el) {
    this.quiet = true;
    el?.focus();
    this.quiet = false;
  }
}
