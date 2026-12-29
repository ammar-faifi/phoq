// Checks of the oscilloscope's screen (ScopeDisplay in src/phoq/web/js/scope.js): what it says about
// the trigger, and that the sweep on it follows the knobs while no new one comes.
//
//     node tests/js/scope.test.mjs
//
// pytest runs it too, through tests/test_web.py. A failed check throws, and node exits with 1.
import assert from 'node:assert/strict';

// a canvas that notes the texts written on it and the points of its lines
let texts = [], line = [];
const context = new Proxy({
  fillText: (text) => texts.push(text),
  beginPath: () => { line = []; },
  moveTo: (x, y) => line.push([x, y]),
  lineTo: (x, y) => line.push([x, y]),
  stroke: () => { if (context.shadowBlur && context.lineWidth === 2) context.trace = line; },
  measureText: () => ({ width: 0 }),
}, { get: (g, key) => g[key] ?? (() => {}) });
// numfield.js, which scope.js loads, listens on window and document
const listener = { addEventListener() {} };
globalThis.window = listener;
globalThis.document = { ...listener, createElement: () => ({ getContext: () => context }) };

const { ScopeDisplay } = await import(new URL('../../src/phoq/web/js/scope.js', import.meta.url).href);

const knobs = {
  running: true, timebase: 1e-6, h_position: 0, trigger: 'edge', trigger_source: '', trigger_level: 0.5, trigger_mode: 'auto',
  ...Object.fromEntries([1, 2, 3, 4].flatMap((k) => [[`ch${k}_enabled`, true], [`ch${k}_scale`, 1], [`ch${k}_offset`, 0]])),
};
const samples = Buffer.from(new Float32Array([0, 0, 1, 1]).buffer).toString('base64');
const sweep = (triggered) => ({
  triggered, t0: triggered ? -5e-6 : 0, dt: 2.5e-6, n: 4, points: 4, fs: 4e5, bandwidth: 1e9,
  timebase: 1e-6, trigger: 'edge', trigger_source: 'ch1', trigger_level: 0.5,
  channels: [1, 2, 3, 4].map((k) => ({ source: k === 1 ? 'PD' : null, unit: 'V', scale: 1, offset: 0, enabled: true, meas: {}, data: k === 1 ? samples : null })),
});

const scope = new ScopeDisplay('OSC-1');
const set = (params, mode = 'run') => scope.setState({ params: Object.assign(knobs, params), info: { Mode: mode } });
const draw = () => { texts = []; scope.draw(); return texts; };
const says = () => draw().find((t) => ['WAIT', 'SINGLE', 'STOP', "Trig'd", 'Auto'].includes(t));
const told = () => draw().find((t) => t.startsWith('searched'));

set({});
scope.setFrame(sweep(false));
assert.equal(says(), 'Auto');
scope.setFrame(sweep(true));
assert.equal(says(), "Trig'd");

set({ trigger_mode: 'normal' });                // Normal mode: the last sweep stays while it waits
assert.equal(says(), "Trig'd");
scope.setWait({ searched: 1.234e-3, behind: 2.5 });
assert.equal(says(), 'WAIT');
assert.equal(told(), 'searched 1.23 ms, 2.5 s behind the lab clock');
scope.setWait({ searched: 61.7e-3, behind: 87 });
assert.equal(told(), 'searched 61.7 ms, 00:01:27 behind the lab clock');
assert.equal(context.trace.length, 4);
scope.setFrame(sweep(true));
assert.equal(says(), "Trig'd");
assert.equal(told(), undefined);
scope.setFrame(sweep(false));                   // one from Auto mode, before the first word of the wait
assert.equal(says(), 'WAIT');

scope.setWait({ searched: 1e-3, behind: 1 });
set({ running: false }, 'stop');
assert.deepEqual([says(), told()], ['STOP', undefined]);
set({}, 'wait (single shot)');
assert.equal(says(), 'WAIT');
scope.setFrame(sweep(true));
set({}, 'hold (single shot)');
assert.deepEqual([says(), told()], ['SINGLE', undefined]);
set({ running: true, trigger: 'free' });        // free run has no trigger to wait for
assert.equal(says(), "Trig'd");

// The sweep, 0 0 1 1 over the whole screen, 1000 wide with ten divisions; one V is a division high.
const near = (got, want) => got.forEach((g, i) => assert.ok(Math.abs(g - want[i]) < 1e-6, `${got} is not ${want}`));
const xs = () => { draw(); return context.trace.map(([x]) => x); };
const height = () => { draw(); return (context.trace[0][1] - context.trace[3][1]) / ((scope.bottom - scope.top) / 8); };
set({ trigger: 'edge' });
near(xs(), [0, 1000 / 3, 2000 / 3, 1000]);
near([height()], [1]);
set({ h_position: 1e-6 });                      // a division later: it moves to the left
near(xs(), [-100, 1000 / 3 - 100, 2000 / 3 - 100, 900]);
set({ h_position: 0, timebase: 2e-6, ch1_scale: 0.5 });   // half as wide about the trigger, twice as high
near(xs(), [250, 250 + 500 / 3, 250 + 1000 / 3, 750]);
near([height()], [2]);
scope.setFrame(sweep(false));                   // without a trigger it starts at the left edge
near(xs(), [0, 1000 / 3, 2000 / 3, 1000]);
console.log('scope.js: all checks passed');
