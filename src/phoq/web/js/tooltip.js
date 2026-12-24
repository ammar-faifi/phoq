// The top bar's tooltips: a button's name (aria-label), its key (aria-keyshortcuts) and what it does
// (data-tip), under the button the pointer rests on or the keyboard has moved to. A read-out has one
// too; data-name names the one without a symbol. One element serves all of them. It is not in the
// bar, whose buttons scroll in a narrow window and would cut it off.
import { esc } from './util.js';

const DELAY = 350;   // ms the pointer rests before the first one
const NEXT = 400;    // ms after one closes in which the next opens at once
const GAP = 8;       // px under the button, and from the window's edges

export class Tooltips {
  constructor(bar) {
    this.bar = bar;
    this.el = document.createElement('div');
    this.el.id = 'tooltip';
    this.el.hidden = true;
    this.el.setAttribute('role', 'tooltip');
    document.body.append(this.el);
    this.over = null;          // the button under the pointer
    this.shown = null;         // the button whose tooltip is open
    this.closed = -Infinity;   // when the last one closed
    this.timer = 0;

    // The bar listens, not the buttons: a disabled one gets no pointer events. Touch has no hover.
    bar.addEventListener('pointermove', (e) => { if (e.pointerType !== 'touch') this.enter(this.under(e)); });
    bar.addEventListener('pointerleave', () => this.enter(null));
    bar.addEventListener('pointerdown', () => this.hide());   // stays closed until the pointer comes back
    bar.addEventListener('click', () => this.hide());         // pressed from the keyboard
    bar.addEventListener('scroll', () => this.hide(), { capture: true });   // the buttons' own scrolling
    bar.addEventListener('focusin', (e) => { if (e.target.matches('[data-tip]:focus-visible')) this.show(e.target); });
    bar.addEventListener('focusout', () => this.hide());
    document.addEventListener('keydown', (e) => { if (e.key === 'Escape') this.hide(); });
  }

  under(e) {
    return [...this.bar.querySelectorAll('[data-tip]')].find((b) => {
      const r = b.getBoundingClientRect();
      return e.clientX >= r.left && e.clientX < r.right && e.clientY >= r.top && e.clientY < r.bottom;
    }) ?? null;
  }

  enter(btn) {
    if (btn === this.over) return;
    this.over = btn;
    this.hide();
    if (btn) this.timer = setTimeout(() => this.show(btn), performance.now() - this.closed < NEXT ? 0 : DELAY);
  }

  show(btn) {
    this.hide();
    if (document.querySelector('.popover:not([hidden])')) return;   // an open menu hangs there
    const key = btn.getAttribute('aria-keyshortcuts');
    this.el.innerHTML = `<b>${esc(btn.getAttribute('aria-label') ?? btn.dataset.name)}</b>${key ? `<kbd>${esc(key)}</kbd>` : ''}<span>${esc(btn.dataset.tip)}</span>`
      + (btn.disabled ? `<span class="off">${esc(btn.dataset.off)}</span>` : '');
    this.el.hidden = false;
    const r = btn.getBoundingClientRect(), w = this.el.offsetWidth;
    this.el.style.left = `${Math.max(GAP, Math.min(r.left + (r.width - w) / 2, innerWidth - w - GAP))}px`;
    this.el.style.top = `${r.bottom + GAP}px`;
    btn.setAttribute('aria-describedby', 'tooltip');
    this.shown = btn;
  }

  hide() {
    clearTimeout(this.timer);
    if (!this.shown) return;
    this.el.hidden = true;
    this.shown.removeAttribute('aria-describedby');
    this.shown = null;
    this.closed = performance.now();
  }
}
