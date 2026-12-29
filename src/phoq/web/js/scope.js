// Oscilloscope display and window. Traces and measurements are computed by the Python server and
// streamed as frames; this file only draws them and turns knob changes into API calls.
import { fmtSI, fmtTime, CH_COLORS, esc, clamp, EditGuard } from './util.js';
import { NumBox, readValue } from './numfield.js';

const DIVX = 10, DIVY = 8, PRE_DIV = 5;   // the trigger point sits mid-screen at H-pos 0
const UNIT_OF = { Photodiode: 'A', SinglePhotonDetector: 'V', ArbitraryWaveformGenerator: 'V', DCPowerSupply: 'V' };

function decode(b64) {
  const bin = atob(b64);
  const u8 = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) u8[i] = bin.charCodeAt(i);
  return new Float32Array(u8.buffer);
}

/** Phosphor-style scope screen drawn into its own canvas (also the 3D screen texture). */
export class ScopeDisplay {
  constructor(name) {
    this.name = name;
    this.canvas = document.createElement('canvas');
    this.canvas.width = 1000;
    this.canvas.height = 640;
    this.g = this.canvas.getContext('2d');
    this.W = 1000; this.H = 640; this.top = 46; this.bottom = 594;
    this.frame = null;
    this.data = [];
    this.running = true;
    this.armed = false;        // single shot: waiting for the first trigger
    this.held = false;         // showing the sweep a single shot captured
    this.normal = false;       // Normal mode: only sweeps with a trigger are drawn
    this.wait = null;          // while it waits: the signal it has searched and how far behind it is
    this.trigDiv = PRE_DIV;    // the trigger instant, in divisions from the left edge
    this.dirty = true;
    this.g.fillStyle = '#03090b';
    this.g.fillRect(0, 0, this.W, this.H);
  }

  setFrame(frame) {
    this.frame = frame;
    this.wait = null;
    this.data = frame.channels.map((ch) => (ch.data ? decode(ch.data) : null));
    this.dirty = true;
  }

  /** The scope still waits for its trigger: `searched` and `behind` the lab clock [s]. */
  setWait(wait) {
    this.wait = wait;
    this.dirty = true;
  }

  /** The scope's settings. H-pos moves the trigger instant from mid-screen, as it moves the
   *  record; free run has no trigger instant, so its marker stays put. The sweep on the screen
   *  follows the knobs too, for in Normal mode the next one may be long in coming. */
  setState({ params: p, info }) {
    const mode = info?.Mode ?? '';
    this.running = p.running;
    this.armed = mode.startsWith('wait');
    this.held = mode.startsWith('hold');
    this.normal = p.trigger !== 'free' && p.trigger_mode === 'normal';
    this.trigDiv = p.trigger === 'free' ? PRE_DIV : PRE_DIV - p.h_position / p.timebase;
    const f = this.frame;
    if (f) {
      for (const key of ['timebase', 'trigger', 'trigger_source', 'trigger_level']) f[key] = p[key];
      f.channels.forEach((ch, k) => {
        for (const key of ['enabled', 'scale', 'offset']) ch[key] = p[`ch${k + 1}_${key}`];
      });
    }
    this.dirty = true;
  }

  draw() {
    const { g, W, H, top, bottom } = this;
    const gh = bottom - top, dx = W / DIVX, dy = gh / DIVY, cy = top + gh / 2;
    g.fillStyle = this.running ? 'rgba(3,9,11,0.55)' : '#03090b';
    g.fillRect(0, top, W, gh);
    g.fillStyle = '#060d10';
    g.fillRect(0, 0, W, top);
    g.fillRect(0, bottom, W, H - bottom);

    g.lineWidth = 1;
    g.strokeStyle = 'rgba(90,160,160,0.13)';
    g.beginPath();
    for (let i = 1; i < DIVX; i++) { g.moveTo(i * dx + 0.5, top); g.lineTo(i * dx + 0.5, bottom); }
    for (let j = 1; j < DIVY; j++) { g.moveTo(0, top + j * dy + 0.5); g.lineTo(W, top + j * dy + 0.5); }
    g.stroke();
    g.strokeStyle = 'rgba(120,200,200,0.32)';
    g.beginPath();
    g.moveTo(W / 2 + 0.5, top); g.lineTo(W / 2 + 0.5, bottom);
    g.moveTo(0, cy + 0.5); g.lineTo(W, cy + 0.5);
    for (let i = 0; i <= DIVX * 5; i++) { const x = (i * dx) / 5 + 0.5; g.moveTo(x, cy - 5); g.lineTo(x, cy + 5); }
    for (let j = 0; j <= DIVY * 5; j++) { const y = top + (j * dy) / 5 + 0.5; g.moveTo(W / 2 - 5, y); g.lineTo(W / 2 + 5, y); }
    g.stroke();
    g.strokeStyle = 'rgba(120,200,200,0.4)';
    g.strokeRect(0.5, top + 0.5, W - 1, gh - 1);

    const f = this.frame;
    if (f) {
      // the sweep starts at `left` and spans `wide`, in divisions of the time base set now
      const left = f.triggered ? this.trigDiv + f.t0 / f.timebase : 0;
      const wide = (f.n * f.dt) / f.timebase;
      g.save();
      g.beginPath(); g.rect(0, top, W, gh); g.clip();
      f.channels.forEach((ch, k) => {
        const d = this.data[k];
        if (!d || !ch.enabled) return;
        g.strokeStyle = CH_COLORS[k];
        g.shadowColor = CH_COLORS[k];
        g.shadowBlur = 7;
        g.lineWidth = 2;
        g.beginPath();
        for (let i = 0; i < d.length; i++) {
          const x = (left + (i / (d.length - 1)) * wide) * dx;
          const y = cy - (d[i] / ch.scale + ch.offset) * dy;
          if (i) g.lineTo(x, y); else g.moveTo(x, y);
        }
        g.stroke();
      });
      g.restore();
      f.channels.forEach((ch, k) => {
        if (!ch.enabled || !ch.source) return;
        const y = cy - ch.offset * dy;
        g.fillStyle = CH_COLORS[k];
        g.beginPath(); g.moveTo(0, y - 9); g.lineTo(16, y); g.lineTo(0, y + 9); g.fill();
        g.fillStyle = '#05090b';
        g.font = '700 12px ui-monospace, Menlo, monospace';
        g.fillText(String(k + 1), 2, y + 4);
      });
    }
    // The trigger instant: a ▼ on the top edge, or, when H-pos puts it off screen, a ◀ or ▶ in
    // the top corner on its side.
    const tx = this.trigDiv * dx;
    g.fillStyle = '#fb923c';
    g.beginPath();
    if (tx < -0.5) { g.moveTo(0, top + 8); g.lineTo(12, top); g.lineTo(12, top + 16); }
    else if (tx > W + 0.5) { g.moveTo(W, top + 8); g.lineTo(W - 12, top); g.lineTo(W - 12, top + 16); }
    else { g.moveTo(tx - 8, top); g.lineTo(tx + 8, top); g.lineTo(tx, top + 11); }
    g.fill();
    // Edge trigger: a "T" arrow on the right edge at the trigger level, in the source channel's scale.
    if (f && f.trigger === 'edge') {
      const ch = f.channels[Number((f.trigger_source || 'ch1').slice(2)) - 1];
      if (ch?.source) {
        const y = clamp(cy - (f.trigger_level / ch.scale + ch.offset) * dy, top + 9, bottom - 9);
        g.beginPath(); g.moveTo(W, y - 9); g.lineTo(W - 18, y); g.lineTo(W, y + 9); g.fill();
        g.fillStyle = '#05090b';
        g.font = '700 12px ui-monospace, Menlo, monospace';
        g.fillText('T', W - 9, y + 4);
      }
    }
    this.drawText();
    this.dirty = false;
  }

  drawText() {
    const { g, W, H, bottom } = this;
    const f = this.frame;
    g.textBaseline = 'middle';
    g.font = '600 19px ui-monospace, Menlo, monospace';
    let x = 14;
    for (const [k, ch] of (f?.channels ?? []).entries()) {
      if (!ch.source) continue;
      const txt = `CH${k + 1} ${fmtSI(ch.scale, ch.unit)}/div`;
      g.fillStyle = ch.enabled ? CH_COLORS[k] : '#3b4652';
      g.fillText(txt, x, 15);
      x += g.measureText(txt).width + 22;
    }
    if (!f || !f.channels.some((c) => c.source)) {
      g.fillStyle = '#64748b';
      g.fillText('no input connected', 14, 15);
    }
    g.textAlign = 'right';
    if (f) {
      g.fillStyle = '#e2e8f0';
      g.fillText(`${fmtSI(f.timebase, 's')}/div`, W - 230, 15);
      g.fillStyle = '#fb923c';
      g.fillText(`T ${f.trigger.toUpperCase()}`, W - 100, 15);
    }
    const waits = this.armed || (this.running && this.normal && (this.wait || !f?.triggered));
    const [status, color] = waits ? ['WAIT', '#fbbf24'] : this.held ? ['SINGLE', '#38bdf8']
      : !this.running ? ['STOP', '#f87171'] : f?.triggered ? ["Trig'd", '#34d399'] : ['Auto', '#fbbf24'];
    g.fillStyle = color;
    g.fillText(status, W - 12, 15);
    if (waits && this.wait) {
      const { searched, behind } = this.wait;
      g.font = '500 14px ui-monospace, Menlo, monospace';
      g.fillText(`searched ${fmtTime(searched)}, ${fmtTime(behind)} behind the lab clock`, W - 12, 36);
    }
    g.textAlign = 'left';
    if (f?.fs) {                                    // acquisition settings, like a scope's status line
      g.font = '500 14px ui-monospace, Menlo, monospace';
      g.fillStyle = '#64748b';
      g.fillText(`${fmtSI(f.fs, 'S/s')} · BW ${fmtSI(f.bandwidth, 'Hz')} · ${f.points.toLocaleString()} pts`, 14, 36);
    }

    g.font = '500 18px ui-monospace, Menlo, monospace';
    let fx = 14;
    const y = (bottom + H) / 2;
    for (const [k, ch] of (f?.channels ?? []).entries()) {
      if (!ch.enabled || !ch.source || !ch.meas) continue;
      const m = ch.meas;
      const txt = `CH${k + 1} avg ${fmtSI(m.mean, ch.unit)}  pk-pk ${fmtSI(m.pk_pk, ch.unit)}${m.freq ? `  f ${fmtSI(m.freq, 'Hz')}` : ''}`;
      g.fillStyle = CH_COLORS[k];
      g.fillText(txt, fx, y);
      fx += g.measureText(txt).width + 26;
    }
  }
}

/** Spectrum-analyzer screen: level in the analyzer's units (dBm, dBm/Hz or dBc/Hz) against
 *  frequency, ten divisions down from the reference level, with a peak marker and the −3 dB
 *  markers (also the 3D screen texture). */
export class SpectrumDisplay {
  constructor(name) {
    this.name = name;
    this.canvas = document.createElement('canvas');
    this.canvas.width = 1000;
    this.canvas.height = 640;
    this.g = this.canvas.getContext('2d');
    this.W = 1000; this.H = 640; this.top = 46; this.bottom = 594;
    this.frame = null;
    this.data = null;
    this.running = true;
    this.dirty = true;
  }

  setFrame(frame) {
    this.frame = frame;
    this.data = decode(frame.data);
    this.dirty = true;
  }

  draw() {
    const { g, W, H, top, bottom } = this;
    const gh = bottom - top, dx = W / 10, dy = gh / 10;
    g.fillStyle = '#03090b';
    g.fillRect(0, 0, W, H);
    g.lineWidth = 1;
    g.strokeStyle = 'rgba(90,160,160,0.16)';
    g.beginPath();
    for (let i = 1; i < 10; i++) { g.moveTo(i * dx + 0.5, top); g.lineTo(i * dx + 0.5, bottom); g.moveTo(0, top + i * dy + 0.5); g.lineTo(W, top + i * dy + 0.5); }
    g.stroke();
    g.strokeStyle = 'rgba(120,200,200,0.4)';
    g.strokeRect(0.5, top + 0.5, W - 1, gh - 1);

    const f = this.frame, d = this.data;
    if (f && d) {
      const span = f.stop - f.start || 1;
      const X = (fq) => ((fq - f.start) / span) * W;
      const Y = (dbm) => top + ((f.ref_level - dbm) / f.db_per_div) * dy;
      g.save();
      g.beginPath(); g.rect(0, top, W, gh); g.clip();
      const m = f.meas ?? {};
      if (m.w3_hi != null) {                       // −3 dB markers
        g.strokeStyle = 'rgba(56,189,248,0.75)';
        g.setLineDash([6, 6]);
        g.beginPath();
        for (const fq of [m.w3_lo, m.w3_hi]) if (fq > f.start && fq < f.stop) { g.moveTo(X(fq) + 0.5, top); g.lineTo(X(fq) + 0.5, bottom); }
        g.stroke();
        g.setLineDash([]);
      }
      g.strokeStyle = '#facc15';
      g.shadowColor = '#facc15';
      g.shadowBlur = 6;
      g.lineWidth = 2;
      g.beginPath();
      for (let i = 0; i < d.length; i++) {
        const x = (i / (d.length - 1)) * W, y = Y(d[i]);
        if (i) g.lineTo(x, y); else g.moveTo(x, y);
      }
      g.stroke();
      g.shadowBlur = 0;
      if (m.peak_level != null) {                  // peak marker
        const x = X(m.peak_freq), y = clamp(Y(m.peak_level), top + 8, bottom - 8);
        g.fillStyle = '#34d399';
        g.beginPath(); g.moveTo(x, y - 14); g.lineTo(x - 8, y - 26); g.lineTo(x + 8, y - 26); g.fill();
      }
      g.restore();
    }
    this.drawText();
    this.dirty = false;
  }

  drawText() {
    const { g, W, H, bottom } = this;
    const f = this.frame;
    g.textBaseline = 'middle';
    g.font = '600 19px ui-monospace, Menlo, monospace';
    if (!f) {
      g.fillStyle = '#64748b';
      g.fillText('waiting for a sweep…', 14, 15);
      return;
    }
    const u = f.units ?? 'dBm', relative = u === 'dBc/Hz';
    g.fillStyle = '#e2e8f0';
    g.fillText(`Ref ${f.ref_level.toFixed(1)} ${u}  Atten ${f.attenuation ?? 0} dB  ${f.db_per_div} dB/div`, 14, 15);
    g.textAlign = 'right';
    g.fillStyle = this.running ? '#facc15' : '#f87171';
    g.fillText(this.running ? `RBW ${fmtSI(f.rbw, 'Hz')}  VBW ${fmtSI(f.vbw, 'Hz')}` : 'STOP', W - 12, 15);
    g.textAlign = 'left';
    g.font = '500 14px ui-monospace, Menlo, monospace';
    g.fillStyle = '#64748b';
    const tr = f.trace === 'average' ? ` · average of ${f.sweeps}/${f.sweep_count} sweeps`
      : f.sweeps > 1 ? ` · trace of ${f.sweeps} sweeps` : '';
    const dc = relative ? ` · DC ${f.dc_dbm != null ? `${f.dc_dbm.toFixed(1)} dBm` : 'none'}` : '';
    g.fillText(`${f.source ?? 'no input'} · ${f.detector.replace('rms', 'RMS')} detector${tr}${dc}`, 14, 36);
    const m = f.meas ?? {};
    g.font = '500 18px ui-monospace, Menlo, monospace';
    if (relative && !f.n) {
      g.textAlign = 'center';
      g.fillText('no DC at the input: dBc/Hz has no reference', W / 2, (this.top + bottom) / 2);
      g.textAlign = 'left';
    }
    const y = (bottom + H) / 2;
    g.fillStyle = '#94a3b8';
    g.fillText(`Start ${fmtSI(f.start, 'Hz')}`, 14, y);
    g.textAlign = 'right';
    g.fillText(`Stop ${fmtSI(f.stop, 'Hz')}`, W - 12, y);
    g.textAlign = 'center';
    g.fillStyle = '#34d399';
    if (m.peak_level != null) g.fillText(`MKR ${fmtSI(m.peak_freq, 'Hz')}  ${m.peak_level.toFixed(1)} ${u}`, W / 2, y);
    g.textAlign = 'left';
  }
}

/** The floating HTML oscilloscope window, bound to one Oscilloscope component on the server. */
export class ScopePanel {
  constructor(lab) {
    this.lab = lab;
    const $ = (id) => document.getElementById(id);
    this.el = $('scope-panel');
    this.guard = new EditGuard(this.el, () => this.sync());
    this.select = $('scope-select');
    this.canvas = $('scope-canvas');
    this.ctx = this.canvas.getContext('2d');
    this.empty = $('scope-empty');
    this.body = this.el.querySelector('.scope-body');
    this.trig = $('scope-trig');
    this.hposOut = $('scope-hpos');
    this.runBtn = $('scope-run');
    this.singleBtn = $('scope-single');
    this.chEl = $('scope-channels');
    this.measEl = $('scope-meas');
    this.current = null;
    this.lastMeas = 0;

    const set = (params) => (this.current ? lab.setParams(this.current, params) : null);
    // a number box (numfield.js) for every number: `commit` sends what was typed or picked
    const box = (el, aria, commit, o = {}) => new NumBox(el, { aria, commit, error: (msg) => lab.ui.toast(msg, 'err'), ...o });
    this.select.onchange = () => { this.current = this.select.value; this.sync(); };
    this.tb = box($('scope-tb'), 'Time per division', (v) => set({ timebase: v }), { menu: true, suffix: '/div' });
    this.trig.onchange = () => {
      const [trigger, src] = this.trig.value.split(':');
      set({ trigger, trigger_source: src ?? '' });
    };
    this.trigMode = $('scope-trig-mode');
    this.trigMode.onchange = () => set({ trigger_mode: this.trigMode.value });
    this.level = box($('scope-level'), 'Trigger level', (v) => set({ trigger_level: v }), { si: true });
    this.bw = box($('scope-bw'), 'Analog bandwidth', (v) => set({ bandwidth: v }), { menu: true });
    this.fs = box($('scope-fs'), 'Sample rate', (v) => set({ sample_rate: v }), { menu: true });
    this.el.querySelectorAll('[data-h]').forEach((b) => {
      b.onclick = () => { const c = this.comp(); if (c) set({ h_position: c.params.h_position + Number(b.dataset.h) * c.params.timebase }); };
      b.ondblclick = () => set({ h_position: 0 });
    });
    this.runBtn.onclick = () => { const c = this.comp(); if (c) set({ running: !c.params.running }); };
    this.singleBtn.onclick = () => this.current && lab.single(this.current);   // arms, or cancels a pending wait
    $('scope-auto').onclick = () => this.current && lab.autoset(this.current);
    $('scope-min').onclick = () => {
      this.el.classList.toggle('collapsed');
      $('scope-min').textContent = this.el.classList.contains('collapsed') ? '+' : '–';
    };
    if (window.matchMedia('(max-width: 820px)').matches) $('scope-min').click();

    this.rows = CH_COLORS.map((color, k) => {
      const row = document.createElement('div');
      row.className = 'chrow';
      row.style.setProperty('--c', color);
      row.innerHTML = `
        <label class="chname"><input type="checkbox" aria-label="CH${k + 1} on" /><span>CH${k + 1}</span></label>
        <select class="src" aria-label="CH${k + 1} input"></select>
        <span class="scale"></span>
        <span class="pos"><button data-d="1" title="Move trace up">▲</button><button data-d="-1" title="Move trace down">▼</button></span>`;
      const on = row.querySelector('input'), src = row.querySelector('.src');
      const ch = `ch${k + 1}`;
      // the unit follows the channel's input; with none, a bare SI prefix: 2 m/div
      const scale = box(row.querySelector('.scale'), `CH${k + 1} scale`, (v) => set({ [`${ch}_scale`]: v }), { menu: true, suffix: '/div', si: true });
      on.onchange = () => set({ [`${ch}_enabled`]: on.checked });
      src.onchange = async () => {
        const port = `${this.current}.${ch}`;
        const c = this.comp();
        const peer = c?.ports.find((p) => p.name === ch)?.peer;
        if (peer) await lab.disconnect(port, true);
        if (src.value) await lab.connect(src.value, port);
      };
      row.querySelectorAll('[data-d]').forEach((b) => {
        b.onclick = () => { const c = this.comp(); if (c) set({ [`${ch}_offset`]: c.params[`${ch}_offset`] + Number(b.dataset.d) * 0.5 }); };
      });
      this.chEl.appendChild(row);
      return { row, on, src, scale };
    });
    const e = this.esa = {
      src: $('esa-src'), det: $('esa-det'), trace: $('esa-trace'), units: $('esa-units'),
      vbwAuto: $('esa-vbw-auto'), attenAuto: $('esa-atten-auto'),
      start: box($('esa-start'), 'Start frequency', (v) => set({ start_freq: v })),
      stop: box($('esa-stop'), 'Stop frequency', (v) => set({ stop_freq: v }), { menu: true }),
      rbw: box($('esa-rbw'), 'Resolution bandwidth', (v) => set({ rbw: v }), { menu: true }),
      // typing or picking a VBW or an attenuation turns its Auto off
      vbw: box($('esa-vbw'), 'Video bandwidth', (v) => set({ auto_vbw: false, vbw: v }), { menu: true }),
      count: box($('esa-count'), 'Sweep count', (v) => set({ sweep_count: v }), { menu: true }),
      ref: box($('esa-ref'), 'Reference level', (v) => set({ ref_level: v })),
      atten: box($('esa-atten'), 'Input attenuation', (v) => set({ auto_attenuation: false, attenuation: v }), { menu: true }),
      div: box($('esa-div'), 'dB per division', (v) => set({ db_per_div: v }), { menu: true, suffix: '/div' }),
    };
    this.label = this.el.querySelector('.scope-head .muted');
    e.vbwAuto.onchange = () => set({ auto_vbw: e.vbwAuto.checked });
    e.attenAuto.onchange = () => set({ auto_attenuation: e.attenAuto.checked });
    e.det.onchange = () => set({ detector: e.det.value });
    e.trace.onchange = () => set({ trace: e.trace.value });
    e.units.onchange = () => set({ units: e.units.value });   // the server moves Ref with them
    e.src.onchange = async () => {
      const port = `${this.current}.inp`;
      const peer = this.comp()?.ports.find((p) => p.name === 'inp')?.peer;
      if (peer) await lab.disconnect(port, true);
      if (e.src.value) await lab.connect(e.src.value, port);
    };
    $('esa-clear').onclick = () => this.current && lab.clearTrace(this.current);
    this.makeDraggable($('scope-drag'));
  }

  comp() { return this.lab.state?.components.find((c) => c.name === this.current) ?? null; }

  /** Rebuild the controls from the latest server state. */
  sync() {
    if (this.guard.hold()) return;
    const state = this.lab.state;
    const scopes = state?.components.filter((c) => c.type === 'Oscilloscope' || c.type === 'SpectrumAnalyzer') ?? [];
    if (!scopes.some((s) => s.name === this.current)) this.current = scopes[0]?.name ?? null;
    this.select.innerHTML = scopes.map((s) => `<option value="${esc(s.name)}">${esc(s.name)}</option>`).join('') || '<option>—</option>';
    this.select.value = this.current ?? '';
    this.select.disabled = scopes.length < 2;
    const c = this.comp();
    this.empty.hidden = !!c;
    this.body.hidden = !c;
    if (!c) return;
    const isEsa = c.type === 'SpectrumAnalyzer';
    this.el.classList.toggle('esa', isEsa);
    this.label.textContent = isEsa ? 'RF spectrum' : 'Photocurrent monitor';
    if (isEsa) { this.syncEsa(c); return; }

    const p = c.params;
    const spec = (n) => this.lab.spec('Oscilloscope', n);
    this.tb.set(p.timebase, { spec: spec('timebase') });
    this.trig.innerHTML = ['<option value="sync">Laser SYNC</option>']
      .concat([1, 2, 3, 4].map((i) => `<option value="edge:ch${i}">CH${i} edge ↑</option>`), ['<option value="free">Free run</option>']).join('');
    this.trig.value = p.trigger === 'edge' ? `edge:${p.trigger_source || 'ch1'}` : p.trigger;
    this.trigMode.value = p.trigger_mode;
    this.trigMode.closest('.ctl').hidden = p.trigger === 'free';
    const edgeCh = p.trigger === 'edge' ? Number((p.trigger_source || 'ch1').slice(2)) - 1 : -1;
    const unit = edgeCh >= 0 ? this.unitOf(c, edgeCh) : 'A';
    this.level.set(p.trigger_level, { spec: spec('trigger_level'), unit, disabled: p.trigger !== 'edge' });
    this.hposOut.textContent = fmtSI(p.h_position, 's');
    this.bw.set(p.bandwidth, { spec: spec('bandwidth') });
    this.fs.set(p.sample_rate, { spec: spec('sample_rate') });
    this.runBtn.textContent = p.running ? 'RUN' : 'STOP';
    this.runBtn.classList.toggle('on', p.running);
    this.el.classList.toggle('stopped', !p.running);
    const mode = c.info?.Mode ?? (p.running ? 'run' : 'stop');
    const armed = mode.startsWith('wait'), held = mode.startsWith('hold');
    this.singleBtn.textContent = armed ? 'WAIT…' : 'SINGLE';
    this.singleBtn.classList.toggle('armed', armed);
    this.singleBtn.title = armed ? 'Waiting for the first trigger — press again to cancel' : 'Capture the first triggered sweep and hold it';
    this.el.classList.toggle('armed', armed);
    this.el.classList.toggle('held', held);

    const outs = state.components.flatMap((d) => d.ports.filter((pt) => pt.kind === 'electrical' && pt.direction === 'out').map((pt) => ({ comp: d, port: pt })));
    this.rows.forEach((r, k) => {
      const ch = `ch${k + 1}`;
      const peer = c.ports.find((pt) => pt.name === ch)?.peer;
      r.on.checked = p[`${ch}_enabled`];
      r.src.innerHTML = '<option value="">— no input —</option>' + outs
        .filter(({ port }) => !port.peer || port.peer === `${c.name}.${ch}`)
        .map(({ comp, port }) => `<option value="${esc(comp.name)}.${esc(port.name)}">${esc(comp.name)} · ${esc(port.label)}</option>`).join('');
      r.src.value = peer ?? '';
      r.scale.set(p[`${ch}_scale`], { spec: spec(`${ch}_scale`), unit: this.unitOf(c, k) });
      r.row.classList.toggle('idle', !peer);
    });
  }

  syncEsa(c) {
    const p = c.params, e = this.esa;
    const spec = (n) => this.lab.spec('SpectrumAnalyzer', n);
    const fill = (sel, key, fmt) => {
      const vals = [...new Set([...(spec(key)?.presets ?? spec(key)?.choices ?? []), p[key]])];
      if (typeof p[key] === 'number') vals.sort((a, b) => a - b);
      sel.innerHTML = vals.map((v) => `<option value="${esc(v)}">${esc(fmt(v))}</option>`).join('');
      sel.value = String(p[key]);
    };
    e.start.set(p.start_freq, { spec: spec('start_freq') });
    e.stop.set(p.stop_freq, { spec: spec('stop_freq') });
    e.rbw.set(p.rbw, { spec: spec('rbw') });
    // with Auto on, a box shows, dimmed, the value Auto picked: "100 kHz (auto)", "10 dB (auto)"
    const vbwUsed = readValue(c.info?.['VBW used']);
    const autoVbw = p.auto_vbw && Number.isFinite(vbwUsed);
    e.vbw.set(autoVbw ? vbwUsed : p.vbw, { spec: spec('vbw'), auto: autoVbw });
    e.vbwAuto.checked = p.auto_vbw;
    fill(e.det, 'detector', (v) => v.replace('rms', 'RMS'));
    fill(e.trace, 'trace', (v) => v);
    e.count.set(p.sweep_count, { spec: spec('sweep_count') });
    e.count.root.closest('.ctl').hidden = p.trace !== 'average';
    fill(e.units, 'units', (v) => v);
    e.div.set(p.db_per_div, { spec: spec('db_per_div') });
    e.ref.set(p.ref_level, { spec: spec('ref_level'), unit: p.units });
    const attUsed = readValue(c.info?.['Input attenuation']);
    const autoAtt = p.auto_attenuation && Number.isFinite(attUsed);
    e.atten.set(autoAtt ? attUsed : p.attenuation, { spec: spec('attenuation'), auto: autoAtt });
    e.attenAuto.checked = p.auto_attenuation;
    const peer = c.ports.find((pt) => pt.name === 'inp')?.peer;
    const outs = this.lab.state.components.flatMap((d) => d.ports
      .filter((pt) => pt.kind === 'electrical' && pt.direction === 'out' && (!pt.peer || pt.peer === `${c.name}.inp`))
      .map((pt) => `<option value="${esc(d.name)}.${esc(pt.name)}">${esc(d.name)} · ${esc(pt.label)}</option>`));
    e.src.innerHTML = '<option value="">— no input —</option>' + outs.join('');
    e.src.value = peer ?? '';
    this.runBtn.textContent = p.running ? 'RUN' : 'STOP';
    this.runBtn.classList.toggle('on', p.running);
    this.el.classList.toggle('stopped', !p.running);
    this.el.classList.remove('armed', 'held');
    const part = this.lab.parts.get(c.name);
    if (part?.display) { part.display.running = p.running; part.display.dirty = true; }
  }

  unitOf(c, k) {
    const peer = c.ports.find((pt) => pt.name === `ch${k + 1}`)?.peer;
    if (!peer) return '';
    const comp = this.lab.state.components.find((d) => d.name === peer.split('.')[0]);
    return UNIT_OF[comp?.type] ?? '';
  }

  /** Called every animation frame: mirror the selected scope's display into the window. */
  render(now) {
    const part = this.current && this.lab.parts.get(this.current);
    if (!part?.display || this.el.classList.contains('hidden') || this.el.classList.contains('collapsed')) return;
    this.ctx.drawImage(part.display.canvas, 0, 0, this.canvas.width, this.canvas.height);
    if (now - this.lastMeas > 250) {
      this.lastMeas = now;
      this.updateMeasurements(part.display.frame);
    }
  }

  updateMeasurements(frame) {
    if (!frame) { this.measEl.innerHTML = ''; return; }
    if (frame.kind === 'spectrum') {
      const m = frame.meas ?? {};
      const atStart = m.w3_lo <= frame.start + (frame.stop - frame.start) * 1e-3;
      const lvl = (v, u) => (v == null ? '—' : `${v.toFixed(1)} ${u}`);
      const u = frame.units ?? 'dBm';
      const rows = [
        ['Peak level', lvl(m.peak_level, u)],
        ['Peak at', m.peak_freq == null ? '—' : fmtSI(m.peak_freq, 'Hz')],
        [atStart ? '−3 dB point' : '−3 dB width', m.w3_hi == null ? '—' : atStart ? fmtSI(m.w3_hi, 'Hz') : fmtSI(m.w3_hi - m.w3_lo, 'Hz')],
        ['Median level', lvl(m.median_level, u)],
        ['In span', lvl(m.span_level, frame.span_unit ?? 'dBm')],
        ['Lorentzian HWHM', m.fit_hwhm ? fmtSI(m.fit_hwhm, 'Hz') : '—'],
        ...(u === 'dBc/Hz' ? [['DC at input', lvl(frame.dc_dbm, 'dBm')]] : []),
        ['RBW', fmtSI(frame.rbw, 'Hz')],
        ['VBW', fmtSI(frame.vbw, 'Hz')],
        ['Sweeps', frame.trace === 'average' ? `${frame.sweeps} / ${frame.sweep_count}` : String(frame.sweeps)],
      ];
      this.measEl.innerHTML = `<div class="meas wide" style="--c:#facc15"><h4>${esc(frame.instrument)} · ${esc(frame.source ?? 'no input')}</h4><dl>${rows.map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join('')}</dl></div>`;
      return;
    }
    this.measEl.innerHTML = frame.channels.map((ch, k) => {
      if (!ch.source) return '';
      const m = ch.meas ?? {};
      const rows = [['Mean', fmtSI(m.mean, ch.unit)], ['Pk-pk', fmtSI(m.pk_pk, ch.unit)], ['Max', fmtSI(m.max, ch.unit)], ['RMS', fmtSI(m.rms, ch.unit)], ['Freq', m.freq ? fmtSI(m.freq, 'Hz') : '—']];
      return `<div class="meas" style="--c:${CH_COLORS[k]}"><h4>CH${k + 1} · ${esc(ch.source)}</h4><dl>${rows.map(([a, b]) => `<dt>${a}</dt><dd>${b}</dd>`).join('')}</dl></div>`;
    }).join('');
  }

  makeDraggable(handle) {
    let start = null;
    handle.addEventListener('pointerdown', (e) => {
      if (e.target.closest('button, select')) return;
      const r = this.el.getBoundingClientRect(), pr = this.el.offsetParent.getBoundingClientRect();
      start = { x: e.clientX, y: e.clientY, left: r.left - pr.left, top: r.top - pr.top, pr, w: r.width };
      handle.setPointerCapture(e.pointerId);
    });
    handle.addEventListener('pointermove', (e) => {
      if (!start) return;
      const left = Math.min(Math.max(0, start.left + e.clientX - start.x), start.pr.width - start.w);
      const top = Math.min(Math.max(0, start.top + e.clientY - start.y), start.pr.height - 40);
      Object.assign(this.el.style, { left: `${left}px`, top: `${top}px`, right: 'auto', bottom: 'auto' });
      this.el.classList.add('moved');
    });
    handle.addEventListener('pointerup', () => { start = null; });
  }
}
