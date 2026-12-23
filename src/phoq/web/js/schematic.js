// The 2D view: the setup's schematic in place of the 3D scene. The server draws it
// (phoq.schematic), as Export → Schematic saves it; here it takes the lab's colors (style.css),
// follows the setup as it changes, pans and zooms, and its parts and fibers can be selected.

const MAX_FIT = 2.4;      // px per unit of the drawing: a small setup is not blown up beyond this
const MAX_ZOOM = 14;
const MARGIN = 28;        // px kept free around the drawing
const CLICK_PX = 4;
const PAUSE = 200;        // ms between two requests while the setup keeps changing

/** A rectangle around a box, `pad` larger on every side. */
function rect(b, pad, cls) {
  const el = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
  const at = { x: b.x - pad, y: b.y - pad, width: b.width + 2 * pad, height: b.height + 2 * pad, rx: 4, class: cls };
  for (const [k, v] of Object.entries(at)) el.setAttribute(k, v);
  return el;
}

export class SchematicView {
  constructor(lab) {
    this.lab = lab;
    this.el = document.getElementById('schematic');
    this.btn = document.getElementById('btn-2d');
    this.shown = false;
    this.text = '';          // the drawing on show, as the server sent it
    this.svg = null;
    this.box = null;         // the whole drawing { x, y, w, h }, in its units
    this.view = null;        // what is shown: { x, y } at the middle, and px per unit
    this.fitted = true;      // not panned or zoomed: a changed drawing is fitted anew
    this.busy = this.again = false;

    this.btn.onclick = () => this.toggle();
    this.el.addEventListener('pointerdown', (e) => this.onDown(e));
    this.el.addEventListener('pointermove', (e) => this.onMove(e));
    this.el.addEventListener('pointerup', (e) => this.onUp(e));
    this.el.addEventListener('pointercancel', () => { this.drag = null; });
    this.el.addEventListener('contextmenu', (e) => e.preventDefault());
    this.el.addEventListener('wheel', (e) => this.onWheel(e), { passive: false });
    new ResizeObserver(() => { if (this.fitted) this.fit(); else this.apply(); }).observe(this.el);
    let was = false;
    try { was = localStorage.getItem('phoq.view') === '2d'; } catch { /* storage unavailable */ }
    if (was) this.toggle(true);
  }

  /** Show the schematic or the 3D scene. The choice is remembered in this browser. */
  toggle(show = !this.shown) {
    this.shown = show;
    this.el.hidden = !show;
    this.lab.viewport.classList.toggle('flat', show);
    this.btn.classList.toggle('on', show);
    this.btn.setAttribute('aria-pressed', String(show));
    for (const id of ['btn-flow', 'btn-table', 'btn-layout']) document.getElementById(id).disabled = show;   // these only change the 3D scene
    try { localStorage.setItem('phoq.view', show ? '2d' : '3d'); } catch { /* storage unavailable */ }
    this.refresh();
  }

  /** Get the drawing of the setup as it is now: one request at a time, and one more after the
   * last change. Another setup (`anew`) is shown whole. */
  async refresh(anew = false) {
    this.fitted ||= anew;
    if (!this.shown || !this.lab.state) return;
    if (this.busy) { this.again = true; return; }
    this.busy = true;
    try {
      do {
        this.again = false;
        this.draw(await this.lab.api.schematic());
        await new Promise((r) => setTimeout(r, PAUSE));
      } while (this.again && this.shown);
    } catch (e) {
      this.lab.ui.toast(`Schematic failed: ${e.message}`, 'err');
    } finally {
      this.busy = false;
    }
  }

  draw(text) {
    if (text === this.text) return;
    this.text = text;
    this.el.innerHTML = text;
    this.svg = this.el.querySelector('svg');
    const b = this.svg.viewBox.baseVal;
    this.box = { x: b.x, y: b.y, w: b.width, h: b.height };
    this.svg.removeAttribute('width');
    this.svg.removeAttribute('height');
    // easy to hit: a part anywhere from its symbol to its name, a fiber beside its thin line too
    for (const part of this.svg.querySelectorAll('.part')) part.prepend(rect(part.getBBox(), 0, 'hit'));
    for (const fiber of this.svg.querySelectorAll('.fiber')) {
      const wide = fiber.cloneNode();
      wide.classList.replace('fiber', 'hit');
      wide.setAttribute('stroke-width', '9');
      fiber.before(wide);
    }
    if (this.fitted) this.fit(); else this.apply();
    this.mark();
  }

  // ---- view ------------------------------------------------------------------------------
  /** Show the whole drawing. */
  fit() {
    this.fitted = true;
    const w = this.el.clientWidth, h = this.el.clientHeight, b = this.box;
    if (!b || !w || !h) return;
    const scale = Math.min(MAX_FIT, (w - 2 * MARGIN) / b.w, (h - 2 * MARGIN) / b.h);
    this.view = { x: b.x + b.w / 2, y: b.y + b.h / 2, scale };
    this.apply();
  }

  apply() {
    const v = this.view, w = this.el.clientWidth, h = this.el.clientHeight;
    if (!this.svg || !v || !w || !h) return;
    this.svg.setAttribute('viewBox', `${v.x - w / 2 / v.scale} ${v.y - h / 2 / v.scale} ${w / v.scale} ${h / v.scale}`);
  }

  onWheel(e) {
    e.preventDefault();
    const v = this.view, b = this.box;
    if (!v) return;
    const r = this.el.getBoundingClientRect();
    const dx = e.clientX - r.left - r.width / 2, dy = e.clientY - r.top - r.height / 2;
    const least = 0.4 * Math.min(MAX_FIT, r.width / b.w, r.height / b.h);
    const scale = Math.min(MAX_ZOOM, Math.max(least, v.scale * Math.exp(-e.deltaY * (e.deltaMode ? 0.05 : 0.0015))));
    v.x += dx / v.scale - dx / scale;                           // the point under the pointer stays there
    v.y += dy / v.scale - dy / scale;
    v.scale = scale;
    this.fitted = false;
    this.apply();
  }

  onDown(e) {
    if (e.button > 2) return;                                   // any of the three pans, the left one selects
    this.drag = { x: e.clientX, y: e.clientY, target: e.target, button: e.button, moved: false };
    this.el.setPointerCapture(e.pointerId);
  }

  onMove(e) {
    const d = this.drag, v = this.view;
    if (!d || !v) return;
    if (!d.moved && Math.hypot(e.clientX - d.x, e.clientY - d.y) < CLICK_PX) return;
    d.moved = true;
    v.x -= (e.clientX - d.x) / v.scale;
    v.y -= (e.clientY - d.y) / v.scale;
    d.x = e.clientX;
    d.y = e.clientY;
    this.fitted = false;
    this.apply();
  }

  onUp() {
    const d = this.drag;
    this.drag = null;
    if (!d || d.moved || d.button !== 0) return;
    const name = d.target.closest('[data-name]')?.dataset.name ?? null;
    this.lab.select(name ? name.split(' ')[0] : null);          // a line of several cords: the first
  }

  // ---- selection -------------------------------------------------------------------------
  /** Mark the selected part with a box, as in the 3D scene, or the selected cord's line. */
  mark() {
    if (!this.svg) return;
    this.svg.querySelector('.sel-box')?.remove();
    for (const el of this.svg.querySelectorAll('.sel')) el.classList.remove('sel');
    const name = this.lab.selected;
    if (!name) return;
    for (const el of this.svg.querySelectorAll('[data-name]')) {
      if (!el.dataset.name.split(' ').includes(name)) continue;
      el.classList.add('sel');
      if (!el.classList.contains('part')) continue;
      const box = rect(el.getBBox(), 5, 'sel-box');
      if (el.hasAttribute('transform')) box.setAttribute('transform', el.getAttribute('transform'));
      this.svg.append(box);
    }
  }
}
