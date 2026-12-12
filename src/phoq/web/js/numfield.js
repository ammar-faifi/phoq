// Number boxes: every number the lab edits, in the inspector and on the oscilloscope and spectrum
// analyzer controls. A box shows the value to full precision with its unit beside it, and reads a
// typed value with or without a unit or an SI prefix: 6.25 MHz, 6.25M and 6.25e6 are the same
// frequency. A bare number is read in the unit beside the box (6.25 in a MHz box), and one with a
// power of ten in the setting's own SI unit, as Python takes it (6.25e6 Hz). It refuses a value
// outside the setting's limits, naming the limit, and never clamps or rounds one. Enter or leaving
// the box applies the value; Esc puts back the one in force. ↑/↓ step through the setting's
// suggested values (its Param presets, which ▾ also lists), by the step of the slider beside the
// box, or else by 1 in the unit beside it.
import { esc } from './util.js';

/** The power of ten of each SI prefix a typed value may carry; u stands for µ. */
const PREFIX_EXP = { f: -15, p: -12, n: -9, u: -6, 'µ': -6, 'μ': -6, m: -3, k: 3, M: 6, G: 9, T: 12 };
/** The prefix a box shows for each power of ten. */
const PREFIX_OF = new Map([[12, 'T'], [9, 'G'], [6, 'M'], [3, 'k'], [0, ''], [-3, 'm'], [-6, 'µ'], [-9, 'n'], [-12, 'p'], [-15, 'f']]);
/** Units a box shows with the SI prefix that suits the value (10 MHz, 500 µA, 10 kV/A); the
 *  others (dB, dBm, rad, deg, div, K, A/W, …) as they are. */
const SI_UNITS = new Set(['Hz', 's', 'V', 'A', 'W', 'm', 'S/s', 'Ω', 'V/A']);
/** A typed number: its digits, its power of ten, then what follows it (a unit, or nothing). */
const NUMBER = /^([+-]?(?:\d+\.?\d*|\.\d+))(?:e([+-]?\d+))?\s*(.*)$/i;
/** A typed multiple of π, for a phase in rad: pi/2, -π/4, 3pi/4, 0.5π. */
const PI_TIMES = /^([+-]?)(\d+\.?\d*|\.\d+)?\s*\*?\s*(?:pi|π)\s*(?:\/\s*(\d+\.?\d*|\.\d+))?\s*(?:rad)?$/i;

/** The power of ten, a multiple of 3, whose SI prefix suits `v`: 6 for 10 MHz. */
function engineering(v) {
  const a = Math.abs(v);
  if (!(a > 0)) return 0;
  for (const e of [12, 9, 6, 3, 0, -3, -6, -9, -12]) if (a >= 10 ** e * (1 - 1e-9)) return e;
  return -15;
}

/** `v` in units of 10^exp, to 12 significant digits: a typed value reads back as it was typed.
 *  Never with a power of ten, which a typed number would read in the setting's own unit. */
function digits(v, exp) {
  const x = Number((exp > 0 ? v / 10 ** exp : exp < 0 ? v * 10 ** -exp : v).toPrecision(12));
  const s = String(x);
  if (!/e/i.test(s) || Math.abs(x) >= 1) return s;
  return x.toFixed(Math.min(100, 12 - Math.floor(Math.log10(Math.abs(x))))).replace(/\.?0+$/, '');
}

/** The number a server readout starts with, its SI prefix applied: "100 kHz (auto)" → 1e5,
 *  "10 dB (auto)" → 10. NaN if it starts with none. */
export function readValue(text) {
  const m = NUMBER.exec(String(text ?? '').trim());
  if (!m) return NaN;
  const u = m[3];   // a prefix counts when a unit's letters follow it: kHz, not dB or m
  const exp = u.length > 1 && Object.hasOwn(PREFIX_EXP, u[0]) && /\p{L}/u.test(u[1]) ? PREFIX_EXP[u[0]] : 0;
  return Number(`${m[1]}e${Number(m[2] ?? 0) + exp}`);
}

/** The ▾ list that is open, if any: one at a time. */
let openMenu = null;

/** Close the open ▾ list. */
export function closeNumMenu() {
  openMenu?.el.remove();
  openMenu = null;
}
window.addEventListener('resize', closeNumMenu);
document.addEventListener('scroll', (e) => { if (!openMenu?.el.contains(e.target)) closeNumMenu(); }, true);
document.addEventListener('pointerdown', (e) => {
  if (openMenu && !openMenu.el.contains(e.target) && !openMenu.box.root.contains(e.target)) closeNumMenu();
}, true);

export class NumBox {
  /**
   * Builds a number box inside `root` and binds it; `set` gives it a value.
   * @param {HTMLElement} root  an empty element, which becomes the box
   * @param {object} o
   * @param {string} [o.id]      the text field's id, for a <label for>
   * @param {string} [o.key]     the setting's name, to give the focus back after a rebuild
   * @param {string} [o.aria]    the accessible name, and the setting's name in messages until a spec gives one
   * @param {boolean} [o.menu]   a ▾ button that lists the suggested values
   * @param {string} [o.suffix]  text after the unit, which a typed value may leave out: "/div"
   * @param {boolean} [o.si]     SI prefixes for a value with no unit (a scope channel with nothing on its input)
   * @param {number} [o.step]    the step of the slider beside the box, for ↑/↓
   * @param {(v: number) => Promise<unknown>} o.commit  applies a value; resolves to null when the server refused it
   * @param {(msg: string) => void} o.error  reports a refused value
   */
  constructor(root, o) {
    this.root = root;
    this.o = o;
    root.classList.add('numbox');
    const key = o.key ? ` data-key="${esc(o.key)}" data-ctl="box"` : '';
    root.innerHTML = `<input type="text" class="nb-input" autocomplete="off" spellcheck="false"${o.id ? ` id="${esc(o.id)}"` : ''}${key} aria-label="${esc(o.aria ?? '')}"/><span class="nb-unit"></span>`
      + (o.menu ? '<button type="button" class="nb-list" tabindex="-1" aria-label="Common values" title="Common values">▾</button>' : '');
    this.input = root.querySelector('input');
    this.unitEl = root.querySelector('.nb-unit');
    this.listBtn = root.querySelector('.nb-list');
    this.spec = {};       // the setting's Param spec: label, unit, display, type, limits, presets
    this.unit = '';       // the setting's unit, or the one given in its place
    this.display = null;  // [unit, scale] when the setting is shown in a fixed unit (1550 nm)
    this.list = [];       // the suggested values: ▾ and ↑/↓
    this.value = NaN;     // the value in force
    this.auto = false;    // the value shown is one an Auto setting picked
    this.exp = 0;         // the power of ten of the unit beside the box: a bare number is read in it
    this.shown = '';      // the text the box last showed: anything else was typed
    this.input.addEventListener('change', () => this.commitText());
    this.input.addEventListener('keydown', (e) => this.key(e));
    this.input.addEventListener('blur', () => { if (openMenu?.box === this) closeNumMenu(); });
    root.addEventListener('animationend', () => root.classList.remove('refused'));
    if (this.listBtn) {
      // the focus stays in the text, so the panel holds its rebuild while the list is open
      this.listBtn.addEventListener('mousedown', (e) => { e.preventDefault(); this.input.focus(); });
      this.listBtn.addEventListener('click', () => (openMenu?.box === this ? closeNumMenu() : this.openList()));
    }
  }

  /**
   * Show the value in force. `spec` is the setting's Param spec; `unit` replaces its unit (a
   * scope channel's follows its input); `list` replaces its presets; `auto` dims the value, one
   * that an Auto setting picked. Text being typed is left alone.
   */
  set(value, { spec, unit, list, disabled = false, auto = false } = {}) {
    if (spec) this.spec = spec;
    const s = this.spec;
    this.unit = unit ?? s.unit ?? '';
    this.display = unit === undefined && s.display ? s.display : null;
    // The prefix beside the box follows the value (10 MHz, 40 µs), except beside a slider: there
    // the box keeps the setting's own unit, which the slider moves in, so that a bare number
    // always means volts on a bias (0.5 V, not 500 mV). Typed prefixes count everywhere they can.
    this.si = !this.display && this.o.step == null && (SI_UNITS.has(this.unit) || (!!this.o.si && !this.unit));
    this.prefixed = SI_UNITS.has(this.unit) || !this.unit;
    this.list = list ?? s.presets ?? [];
    this.value = value;
    this.auto = auto;   // Enter takes such a value by hand
    this.root.classList.toggle('auto', auto);
    this.input.disabled = disabled;
    if (this.listBtn) this.listBtn.disabled = disabled || !this.list.length;
    if (!(document.activeElement === this.input && this.input.value !== this.shown)) this.show(value);
  }

  /** Show `v`, with the unit beside it. */
  show(v) {
    const b = Number.isFinite(v) ? this.beside(v) : { exp: 0, text: '' };
    this.exp = b.exp;
    this.input.value = Number.isFinite(v) ? digits(v, b.exp) : '';
    this.unitEl.textContent = b.text;
    this.shown = this.input.value;
  }

  /** The power of ten and the text of the unit beside the box, for `v`. */
  beside(v) {
    const sfx = this.o.suffix ?? '';
    if (this.display) return { exp: Math.round(-Math.log10(this.display[1])), text: this.display[0] + sfx };
    if (!this.si) return { exp: 0, text: this.unit + sfx };
    const exp = engineering(v);
    return { exp, text: PREFIX_OF.get(exp) + this.unit + sfx };
  }

  /** `v` with its unit, as messages and the ▾ list show it: 10 MHz. */
  format(v) {
    const b = this.beside(v);
    return b.text ? `${digits(v, b.exp)} ${b.text}` : digits(v, b.exp);
  }

  /** The value `text` stands for, in the setting's own unit, or NaN. */
  parse(text) {
    const t = text.trim().replace(/−/g, '-');
    const pi = this.unit === 'rad' && PI_TIMES.exec(t);
    if (pi) return (pi[1] === '-' ? -1 : 1) * Number(pi[2] ?? 1) * Math.PI / Number(pi[3] ?? 1);
    const m = NUMBER.exec(t);
    const exp = m ? this.unitExp(m[3], m[2] !== undefined) : null;
    return exp === null ? NaN : Number(`${m[1]}e${Number(m[2] ?? 0) + exp}`);
  }

  /** The power of ten the unit typed after a number stands for, or null if it is not this
   *  setting's unit. With none, the unit beside the box, or the setting's own unit when the
   *  number has a power of ten (`powered`): 6.25e6 is 6.25 MHz, as in Python. */
  unitExp(text, powered = false) {
    let u = text.trim();
    const sfx = this.o.suffix;
    if (sfx && u.endsWith(sfx)) u = u.slice(0, -sfx.length).trim();
    if (!u) return powered ? 0 : this.exp;
    const unit = this.unit;
    if (u === unit || (unit === 'deg' && u === '°')) return 0;
    if (this.display && u === this.display[0]) return Math.round(-Math.log10(this.display[1]));
    if (this.prefixed && Object.hasOwn(PREFIX_EXP, u[0])) {
      const rest = u.slice(1);
      if (!rest || rest === unit || (unit && rest.toLowerCase() === unit.toLowerCase())) return PREFIX_EXP[u[0]];
    }
    if (unit && u.toLowerCase() === unit.toLowerCase()) return 0;
    return null;
  }

  /** Why `v` cannot be applied, or '' if it can. */
  check(v) {
    const s = this.spec, name = s.label ?? this.o.aria;
    if (s.type === 'int' && !Number.isInteger(v)) return `${name}: ${this.format(v)} is not a whole number`;
    if (s.min != null && v < s.min) return `${name}: ${this.format(v)} is below the minimum, ${this.format(s.min)}`;
    if (s.max != null && v > s.max) return `${name}: ${this.format(v)} is above the maximum, ${this.format(s.max)}`;
    return '';
  }

  /** Apply what was typed: on Enter, or on leaving the box. */
  commitText() {
    const text = this.input.value;
    if (text === this.shown && !this.auto) return;
    const v = this.parse(text);
    if (Number.isFinite(v)) { this.apply(v); return; }
    const unit = this.display?.[0] ?? this.unit;
    this.refuse(`${this.spec.label ?? this.o.aria}: can't read "${text.trim()}" as ${unit ? `a value in ${unit}` : 'a number'}`);
  }

  /** Send `v` to the server, or refuse it with the reason. Resolves to null if it was refused. */
  async apply(v) {
    const why = this.check(v);
    if (why) { this.refuse(why); return null; }
    const auto = this.auto;
    this.auto = false;
    this.root.classList.remove('auto');
    this.show(v);
    const ok = await this.o.commit(v);
    if (ok == null) {   // the server refused it: back to the value in force
      this.auto = auto;
      this.root.classList.toggle('auto', auto);
      this.show(this.value);
    }
    return ok;
  }

  /** Report why a value was refused, flash the box and show the value in force again. */
  refuse(msg) {
    this.o.error?.(msg);
    this.show(this.value);
    this.root.classList.remove('refused');
    void this.root.offsetWidth;   // restart the flash
    this.root.classList.add('refused');
  }

  key(e) {
    // A change event applies the text and tells the panel's edit guard (util.js) that this edit
    // is over, so the panel may rebuild. It goes out once this keydown has reached the guard,
    // which counts a key as an edit in progress.
    const done = () => setTimeout(() => this.input.dispatchEvent(new Event('change', { bubbles: true })));
    if (e.key === 'Enter') {
      e.preventDefault();
      closeNumMenu();
      done();
    } else if (e.key === 'Escape') {
      e.preventDefault();
      closeNumMenu();
      this.show(this.value);
    } else if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      e.preventDefault();
      closeNumMenu();
      this.step(e.key === 'ArrowUp' ? 1 : -1);
      done();
    } else if (e.key.length === 1) {
      closeNumMenu();   // typing: the list is in the way
    }
  }

  /** ↑/↓: the next suggested value, a slider step, or 1 in the unit beside the box. */
  step(dir) {
    const typed = this.parse(this.input.value);
    const from = Number.isFinite(typed) ? typed : this.value;
    if (!Number.isFinite(from)) return;
    let v;
    if (this.list.length) {
      const sorted = [...this.list].sort((a, b) => a - b);
      v = dir > 0 ? sorted.find((x) => x > from) : sorted.findLast((x) => x < from);
      if (v === undefined) return;   // the end of the list
    } else {
      v = Number((from + dir * (this.o.step ?? 10 ** this.exp)).toPrecision(12));
    }
    this.apply(v);
  }

  /** Open the ▾ list of suggested values under the box (above it if there is more room). */
  openList() {
    closeNumMenu();
    if (!this.list.length || this.input.disabled) return;
    const el = document.createElement('div');
    el.className = 'nb-menu';
    el.setAttribute('role', 'listbox');
    el.innerHTML = [...this.list].sort((a, b) => a - b).map((v) => {
      const on = v === this.value ? ' class="on" aria-selected="true"' : '';
      return `<button type="button" role="option" data-v="${v}"${on}>${esc(this.format(v))}</button>`;
    }).join('');
    el.addEventListener('mousedown', (e) => e.preventDefault());   // the focus stays in the box
    el.addEventListener('click', async (e) => {
      const b = e.target.closest('button');
      if (!b) return;
      closeNumMenu();
      await this.apply(Number(b.dataset.v));
      this.input.dispatchEvent(new Event('change', { bubbles: true }));   // done: the panel may rebuild
    });
    document.body.appendChild(el);
    openMenu = { el, box: this };
    const r = this.root.getBoundingClientRect();
    const below = window.innerHeight - r.bottom - 8, above = r.top - 8;
    const down = below >= Math.min(el.scrollHeight, 240) || below >= above;
    el.style.maxHeight = `${Math.max(80, Math.min(280, down ? below : above))}px`;
    el.style.minWidth = `${r.width}px`;
    el.style.left = `${Math.max(4, Math.min(r.left, window.innerWidth - el.offsetWidth - 4))}px`;
    el.style.top = `${down ? r.bottom + 3 : r.top - 3 - el.offsetHeight}px`;
    el.querySelector('.on')?.scrollIntoView({ block: 'center' });
  }
}
