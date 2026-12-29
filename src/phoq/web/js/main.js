// Entry point. The Lab mirrors the Python setup served by `phoq serve …`:
// it renders the components the server reports, lays them out, and sends every edit back.
import * as THREE from 'three';
import { createScene, HOME_VIEW } from './scene.js';
import { Api } from './api.js';
import { Part, Coax } from './parts.js';
import { FiberVisual, REST_Y } from './fiber.js';
import { ScopePanel } from './scope.js';
import { Interaction } from './interaction.js';
import { UI } from './ui.js';
import { SchematicView } from './schematic.js';
import { ConsoleDrawer } from './console.js';
import { Laptop, Switch, EthernetCable } from './laptop.js';
import { autoLayout, layoutShelf, partyOrder, placeNew, restFibers, suggestTableSize } from './layout.js';
import { TABLES, setTables, tableAt, tableNamed, onATable } from './util.js';

const split = (path) => { const i = path.lastIndexOf('.'); return [path.slice(0, i), path.slice(i + 1)]; };
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

class Lab {
  constructor() {
    this.viewport = document.getElementById('viewport');
    Object.assign(this, createScene(this.viewport));
    this.api = new Api();
    this.parts = new Map();          // name → Part (everything except patch cords)
    this.fibers = new Map();         // name → FiberVisual
    this.coax = new Map();           // "a|b" → Coax
    this.counters = new Map();       // name → latest photon-counter result
    this.specs = new Map();          // "Type.param" → Param spec
    this.presets = new Map();        // Type → part presets (generic first)
    this.state = null;
    this.parties = [];               // names of the parties the server runs
    this.shared = false;             // whether they share one table instead of having one each
    this.report = null;
    this.selected = null;
    this.showFlow = true;
    this.dragEnd = null;
    this.pendingPos = new Map();
    this.lastReadout = 0;

    this.selBox = new THREE.BoxHelper(undefined, 0x38bdf8);
    this.selBox.visible = false;
    this.selBox.raycast = () => {};
    this.scene.add(this.selBox);

    this.ui = new UI(this);
    this.schematic = new SchematicView(this);
    this.consoles = new ConsoleDrawer(this);
    this.laptops = new Map();        // laptop name → Laptop on the table
    this.netSwitch = null;
    this.ethernet = new Map();       // laptop name → EthernetCable
    this.scopePanel = new ScopePanel(this);
    this.interaction = new Interaction(this);

    this.api.on('online', (ok) => { this.ui.setOnline(ok); if (ok) this.loadCatalog(); });
    this.api.on('state', (s) => this.applyState(s));
    this.api.on('report', (r) => this.applyReport(r));
    this.api.on('frame', (f) => this.parts.get(f.instrument)?.display?.setFrame(f));
    this.api.on('wait', (w) => this.parts.get(w.instrument)?.display?.setWait(w));
    this.api.on('counter', (c) => { this.counters.set(c.instrument, c); this.parts.get(c.instrument)?.showCounts?.(c); });
    this.api.on('console', (c) => this.onConsole(c));
    this.api.on('time', (t) => this.ui.onFrame(t));
    this.api.on('error', (e) => this.ui.toast(`Server: ${e.message}`, 'err'));

    new ResizeObserver(() => this.resize()).observe(this.viewport);
    this.clock = new THREE.Clock();
    this.viewAnim = null;
    this.renderer.setAnimationLoop(() => this.tick());
    this.boot();
  }

  async boot() {
    this.ui.setOnline(false);
    while (!(await this.loadCatalog())) await sleep(1500);
    this.api.open();
  }

  async loadCatalog() {
    try {
      const cat = await this.api.catalog();
      this.specs.clear();
      for (const t of cat.types) for (const p of t.params) this.specs.set(`${t.type}.${p.name}`, p);
      this.presets = new Map(cat.types.map((t) => [t.type, t.presets ?? []]));
      this.ui.buildToolbox(cat);
      return true;
    } catch {
      return false;
    }
  }

  spec(type, key) { return this.specs.get(`${type}.${key}`); }

  // ---- server → scene ----------------------------------------------------------------------
  applyState(s) {
    // a new setup, or the server came back with other parties: a fresh scene and tables
    const parties = (s.laptops ?? []).filter((l) => l.kind === 'party').map((l) => l.name);
    const first = !this.state || this.state.name !== s.name || parties.join('|') !== this.parties?.join('|');
    this.parties = parties;
    if (first) this.clearScene();
    this.state = s;
    this.ui.setTitle(s.name);
    this.ui.updateToolbox(s);
    if (s.laptops?.length) this.ensureLaptops(s.laptops);
    const names = new Set(s.components.map((c) => c.name));
    let shelfLeft = false;   // an instrument left a shelf: lay it out again (boards no longer needed go)
    for (const [n, p] of this.parts) if (!names.has(n)) { shelfLeft ||= p.onShelf; p.dispose(); this.parts.delete(n); }
    for (const [n, f] of this.fibers) if (!names.has(n)) { f.dispose(); this.fibers.delete(n); }

    const added = [];
    for (const c of s.components) {
      if (c.category === 'cord') {
        const f = this.fibers.get(c.name);
        if (f) f.refresh(c); else this.fibers.set(c.name, new FiberVisual(this, c));
        continue;
      }
      let p = this.parts.get(c.name);
      if (p && p.type !== c.type) { shelfLeft ||= p.onShelf; p.dispose(); this.parts.delete(c.name); p = null; }
      if (p) { p.refresh(c); continue; }
      p = new Part(this, c);
      this.scene.add(p.group);
      this.parts.set(c.name, p);
      added.push(p);
    }

    // Fiber connectors follow the server's connections (except the one in the user's hand).
    for (const c of s.components) {
      if (c.category !== 'cord') continue;
      for (const e of this.fibers.get(c.name).ends) {
        if (e === this.dragEnd) continue;
        const peer = c.ports.find((p) => p.name === e.portName)?.peer;
        const [pn, port] = peer ? split(peer) : [];
        const part = peer && this.parts.get(pn);
        if (part) e.attached = { part, port };
        else if (e.attached) { e.attached = null; e.group.position.y = REST_Y; e.placed = true; }
      }
    }

    // A plug (a terminator) mated straight onto a part's port rides on it; unplugged, it goes back on the table.
    for (const c of s.components) {
      const p = c.plug && this.parts.get(c.name);
      if (!p) continue;
      const [hn, hp] = c.ports[0]?.peer ? split(c.ports[0].peer) : [];
      const host = hn && this.parts.get(hn);
      const was = p.mount;
      p.mount = host ? { part: host, port: hp } : null;
      p.setMounted?.(!!p.mount);
      if (p.mount) p.placed = true;
      else if (was) placeNew(this, p);
    }

    if (first) {
      this.shared = this.loadShared();
      this.setUpTables();
      this.camera.position.copy(HOME_VIEW.pos);   // framed on the shelves as the layout built them
      this.controls.target.copy(HOME_VIEW.target);
    }
    else {
      for (const p of added) {
        if (p.mount) continue;
        if (p.onShelf) layoutShelf(this);
        else placeNew(this, p, this.pendingPos.get(p.name));
        p.placed = true;
      }
      if (shelfLeft) layoutShelf(this);
      if (added.length) this.rememberLayout();
    }
    restFibers(this, false);
    this.syncCoax(s);
    if (this.selected && !names.has(this.selected)) this.selected = null;
    this.scopePanel.sync();
    this.ui.render();
    this.schematic.refresh(first);
  }

  clearScene() {
    for (const p of this.parts.values()) p.dispose();
    for (const f of this.fibers.values()) f.dispose();
    for (const c of this.coax.values()) c.dispose();
    for (const l of this.laptops.values()) l.dispose();
    for (const c of this.ethernet.values()) c.dispose();
    this.netSwitch?.dispose();
    this.netSwitch = null;
    this.parts.clear(); this.fibers.clear(); this.coax.clear(); this.counters.clear(); this.laptops.clear(); this.ethernet.clear();
    this.selected = null;
  }

  // ---- a table for each party, or one for all (remembered per setup in this browser) -------
  sharedKey() { return `phoq.shared.${this.state?.name}`; }
  loadShared() { try { return localStorage.getItem(this.sharedKey()) === '1'; } catch { return false; } }

  /** The tables of this setup, with its parts laid out on them: one for each party, left to
   * right so that linked stations are neighbors, or a single one. */
  setUpTables() {
    setTables(this.shared ? [] : partyOrder(this, this.parties));
    this.initialTable();
    this.initialLayout();
  }

  /** Put every party's station on one table, or give each party a table of its own. The two
   * arrangements keep their own table size and layout (their storage keys name the tables). */
  setShared(shared) {
    if (shared === this.shared) return;
    this.shared = shared;
    try { localStorage.setItem(this.sharedKey(), shared ? '1' : '0'); } catch { /* storage unavailable */ }
    // every spot was on the other tables: parts the arrangement doesn't remember are placed anew
    for (const p of this.parts.values()) if (!p.onShelf && !p.mount) p.placed = false;
    for (const f of this.fibers.values()) for (const e of f.ends) if (!e.attached) e.placed = false;
    this.setUpTables();
    restFibers(this, false);
    this.resetView();
  }

  // ---- table size (a visual choice, remembered per setup in this browser) ------------------
  /** Storage keys name the tables too: a single-table layout is no use for a table per party. */
  tablesTag() { return TABLES.length > 1 ? `@${TABLES.map((t) => t.name).join('|')}` : ''; }
  tableKey() { return `phoq.table.${this.state?.name}${this.tablesTag()}`; }

  /** Saved size for this setup, else the standard 1.5 × 0.9 m table, made as wide and deep as
   * the auto layout needs. */
  initialTable() {
    let dims = null;
    try { dims = JSON.parse(localStorage.getItem(this.tableKey()) ?? 'null'); } catch { /* storage unavailable */ }
    if (!dims) {
      const need = suggestTableSize(this);
      dims = { w: Math.max(need.w, 150), d: Math.max(need.d, 90) };
    }
    this.resizeTable(dims.w, dims.d, { initial: true });
  }

  /**
   * Rebuild the tables at w × d cm each. Parts stay where they are on their table (pulled back
   * onto smaller tables), or are re-arranged to use the space when `relayout` is set.
   */
  resizeTable(w, d, { relayout = false, initial = false } = {}) {
    // a table's center moves with the size: keep everything at its offset from its own table
    const offsets = new Map();
    const keep = (obj, x) => { const t = tableAt(x); offsets.set(obj, [t, x - t.x]); };
    for (const p of this.parts.values()) if (!p.onShelf && !p.mount) keep(p, p.group.position.x);
    for (const f of this.fibers.values()) for (const e of f.ends) if (!e.attached) keep(e, e.position.x);
    const moved = (obj, x) => { const o = offsets.get(obj); return o ? o[0].x + o[1] : x; };
    const dims = this.setTableSize(w, d);
    this.ui.setTableSize(dims);
    if (initial) return dims;   // the camera goes home once the parts are laid out
    try { localStorage.setItem(this.tableKey(), JSON.stringify(dims)); } catch { /* storage unavailable */ }
    if (relayout) this.relayout();
    else {
      for (const p of this.parts.values()) if (!p.onShelf && !p.mount) p.setPose(moved(p, p.group.position.x), p.group.position.z);
      layoutShelf(this);
      for (const f of this.fibers.values()) {
        for (const e of f.ends) {
          if (e.attached) continue;
          e.group.position.x = moved(e, e.position.x);
          if (!onATable(e.position.x, e.position.z)) e.placed = false;
        }
      }
      restFibers(this, false);
      this.rememberLayout();
    }
    this.resetView();
    return dims;
  }

  initialLayout() {
    const saved = this.loadLayout();
    // each saved spot is [x from its table's center, z, quarter turns, table]
    const tableOf = (name) => tableNamed(saved[name]?.[3] ?? '');
    const known = [...this.parts.values()].filter((p) => !p.onShelf && !p.mount && saved[p.name] && tableOf(p.name));
    if (!known.length) { autoLayout(this); for (const p of this.parts.values()) p.placed = true; this.rememberLayout(); return; }
    for (const p of known) { const [dx, z, rot] = saved[p.name]; p.setPose(tableOf(p.name).x + dx, z, rot); p.placed = true; }
    layoutShelf(this);
    for (const p of this.parts.values()) if (!p.placed) { placeNew(this, p); p.placed = true; }
  }

  syncCoax(s) {
    const want = new Map();
    for (const [a, b] of s.connections) {
      const [an, ap] = split(a), [bn, bp] = split(b);
      const pa = this.parts.get(an), pb = this.parts.get(bn);
      if (pa?.ports.get(ap)?.kind === 'electrical' && pb) want.set(`${a}|${b}`, [{ part: pa, port: ap }, { part: pb, port: bp }]);
    }
    for (const [k, c] of this.coax) if (!want.has(k)) { c.dispose(); this.coax.delete(k); }
    for (const [k, [a, b]] of want) if (!this.coax.has(k)) this.coax.set(k, new Coax(this, a, b));
  }

  applyReport(r) {
    this.report = r;
    for (const [n, f] of this.fibers) {
      f.flow = r.fibers[n] ?? { fwd: 0, bwd: 0, wavelength: 1550e-9 };
      for (const e of f.ends) e.emit = 0;
    }
    for (const p of this.parts.values()) for (const n of p.glows.keys()) p.setPortGlow(n, 0);
    for (const o of r.open_ends) {
      const [fn, pn] = split(o.port);
      const e = this.fibers.get(fn)?.ends.find((x) => x.portName === pn);
      if (e) { e.emit = o.power; e.emitLambda = o.wavelength; }
      else this.parts.get(fn)?.setPortGlow(pn, o.power, o.wavelength);   // an open bulkhead on a part
    }
    for (const [n, p] of this.parts) p.setReport(r.detectors[n]);
    if (r.room) this.parts.get(r.room.name)?.setRoom?.(r.room);
    this.ui.updateWarnings(r);
    const now = performance.now();
    if (now - this.lastReadout > 250) { this.lastReadout = now; this.ui.updateReadouts(); }
  }

  /** Console output of a process: update the drawer and the laptop it belongs to. */
  onConsole(c) {
    const p = this.consoles.onMessage(c);
    if (!this.laptops.has(p.laptop)) this.ensureLaptops([{ name: p.laptop, kind: c.kind === 'party' ? 'party' : 'lab', port: c.port, host: c.host }]);
    this.laptops.get(p.laptop)?.draw(this.consoles.laptopRecord(p.laptop));
    if (p.traffic) this.netSwitch?.blink(this.laptops.get(p.laptop)?.index ?? 0);
  }

  /** Laptops the server declares: one per party, plus the lab PC for plain analysis tasks. */
  ensureLaptops(list) {
    this.consoles.setLaptops(list);
    let added = false;
    for (const info of list) {
      if (this.laptops.has(info.name)) continue;
      if (!this.netSwitch) this.netSwitch = new Switch(this);
      const laptop = new Laptop(this, info, this.laptops.size);
      this.laptops.set(info.name, laptop);
      this.ethernet.set(info.name, new EthernetCable(this, laptop, this.netSwitch, laptop.index));
      this.netSwitch.setLinked(laptop.index, true);
      added = true;
    }
    if (added) layoutShelf(this);
  }
  taskAction(name, action) { return this.call(this.api.taskAction(name, action)); }
  loadScript(path) { return this.call(this.api.loadScript(path), `Loaded ${path.split('/').pop()}`); }

  // ---- commands → server -------------------------------------------------------------------
  async call(promise, ok) {
    try {
      const r = await promise;
      if (ok) this.ui.toast(ok, 'ok');
      return r ?? true;
    } catch (e) {
      this.ui.toast(e.message, 'err');
      return null;
    }
  }

  async add(type, at) {
    const r = await this.call(this.api.add(type));
    if (!r) return;
    const part = this.parts.get(r.name);
    if (at && part && !part.onShelf) { part.setPose(at.x, at.z); this.rememberLayout(); }
    else if (at) this.pendingPos.set(r.name, at);
    this.select(r.name);
    this.ui.toast(`Added ${r.name}`);
  }
  setBench(params) { return this.call(this.api.patchSetup(params)); }
  setParams(name, params) { return this.call(this.api.patch(name, params)); }
  setPreset(name, id) { return this.call(this.api.setPreset(name, id), `${name} is now ${id === 'generic' || id.startsWith('generic/') ? 'generic' : id}`); }
  remove(name) { return this.call(this.api.remove(name), `Removed ${name}`); }
  autoset(name) { return this.call(this.api.autoset(name)); }
  single(name) { return this.call(this.api.single(name)); }
  clearTrace(name) { return this.call(this.api.clearTrace(name)); }
  connect(a, b) { return this.call(this.api.connect(a, b), `${a} → ${b}`); }
  async capSpares() {
    const r = await this.call(this.api.terminateSpares());
    const n = r?.caps?.length ?? 0;
    if (r) this.ui.toast(n ? `Capped ${n} spare port${n > 1 ? 's' : ''}` : 'No spare ports to cap');
  }
  disconnect(port, quiet = false) { return this.call(this.api.disconnect(port), quiet ? null : `Unplugged ${port}`); }

  unplugEnd(end) {
    const was = end.attached;
    end.attached = null;
    this.api.disconnect(end.path)
      .then(() => this.ui.toast(`${end.path} unplugged from ${was.part.name}.${was.port}`, 'off'))
      .catch((e) => this.ui.toast(e.message, 'err'));
  }

  plugEnd(end, part, port) {
    end.attached = { part, port };
    end.seat(part, port);
    this.api.connect(end.path, `${part.name}.${port}`)
      .then(() => this.ui.toast(`${end.path} → ${part.name}.${port}`, 'ok'))
      .catch((e) => {
        end.attached = null;
        end.group.position.y = REST_Y;
        this.ui.toast(e.message, 'err');
      });
  }

  /** An optical port is free if neither the server nor an optimistic local plug uses it. */
  portFree(partName, port) {
    const c = this.state?.components.find((x) => x.name === partName);
    if (c?.ports.find((p) => p.name === port)?.peer) return false;
    for (const f of this.fibers.values()) for (const e of f.ends) if (e.attached?.part.name === partName && e.attached.port === port) return false;
    return true;
  }

  select(name) {
    if (this.selected === name) return;
    this.selected = name;
    this.ui.render();
    this.schematic.mark();
  }

  // ---- layout memory (per setup, in this browser only) ----------------------------------
  layoutKey() { return `phoq.layout.${this.state?.name}${this.tablesTag()}`; }
  loadLayout() {
    try { return JSON.parse(localStorage.getItem(this.layoutKey()) ?? '{}'); } catch { return {}; }
  }
  rememberLayout() {
    const out = {};
    for (const p of this.parts.values()) {
      if (p.onShelf || p.mount) continue;
      const t = tableAt(p.group.position.x);
      out[p.name] = [p.group.position.x - t.x, p.group.position.z, p.rot, t.name];
    }
    try { localStorage.setItem(this.layoutKey(), JSON.stringify(out)); } catch { /* storage unavailable */ }
  }
  relayout() {
    autoLayout(this);
    for (const p of this.parts.values()) p.placed = true;
    this.rememberLayout();
  }

  // ---- view ----------------------------------------------------------------------------------
  resize() {
    const w = this.viewport.clientWidth, h = this.viewport.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    this.fitView();                                  // a row of tables: the home view fits the new shape
  }

  resetView() {
    if (this.schematic.shown) { this.schematic.fit(); return; }
    this.viewAnim = { t: 0, fromPos: this.camera.position.clone(), fromTarget: this.controls.target.clone() };
  }

  tick() {
    this.ui.drawn.mark(performance.now());
    const dt = Math.min(this.clock.getDelta(), 0.05);
    const t = this.clock.elapsedTime;
    if (this.viewAnim) {
      const a = this.viewAnim;
      a.t = Math.min(1, a.t + dt / 0.7);
      const k = 1 - Math.pow(1 - a.t, 3);
      this.camera.position.lerpVectors(a.fromPos, HOME_VIEW.pos, k);
      this.controls.target.lerpVectors(a.fromTarget, HOME_VIEW.target, k);
      if (a.t >= 1) this.viewAnim = null;
    }
    this.controls.update();

    for (const p of this.parts.values()) {
      if (p.mount) p.followMount();
      p.update(dt, t);
      if (p.display?.dirty) { p.display.draw(); p.screenTex.needsUpdate = true; }
    }
    for (const f of this.fibers.values()) f.update(dt, this.showFlow);
    for (const c of this.coax.values()) c.update();
    for (const c of this.ethernet.values()) c.update();
    this.netSwitch?.update(performance.now());
    this.interaction.update(t);

    const sel = this.selected && (this.parts.get(this.selected)?.group ?? this.fibers.get(this.selected)?.mesh);
    this.selBox.visible = !!sel;
    if (sel) this.selBox.setFromObject(sel);
    this.scopePanel.render(performance.now());
    if (this.schematic.shown) return;                // it covers the scene
    this.fitDepth();
    this.renderer.render(this.scene, this.camera);
  }
}

window.lab = new Lab();
