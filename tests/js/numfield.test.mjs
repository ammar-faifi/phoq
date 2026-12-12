// Checks of the lab's number boxes (src/phoq/web/js/numfield.js) that need no browser: how a
// box reads typed text, shows a value with the unit beside it, refuses a value outside the
// setting's limits, steps with ↑/↓, takes an Auto value by hand and goes back to the value in
// force when the server refuses one. A few stand-in DOM objects are all a box needs for that.
//
//     node tests/js/numfield.test.mjs
//
// needs Node.js 18 or newer; pytest runs it too, through tests/test_numfield.py. Every failed
// check is printed, and the exit status is 1 if any failed.

// numfield.js listens on window and document as it loads, and asks which element has the focus
const listener = { addEventListener() {} };
globalThis.window = { ...listener, innerWidth: 1200, innerHeight: 800 };
globalThis.document = { ...listener, activeElement: null };

/** Stands in for the elements a box builds and touches: its root, text field, unit and ▾. */
class FakeElement {
  constructor() {
    this.classList = { add() {}, remove() {}, toggle() {} };
    this.value = '';
    this.textContent = '';
    this.disabled = false;
  }

  set innerHTML(html) {
    this.parts = {
      input: new FakeElement(),
      '.nb-unit': new FakeElement(),
      '.nb-list': html.includes('nb-list') ? new FakeElement() : null,
    };
  }

  querySelector(selector) { return this.parts?.[selector] ?? null; }
  addEventListener() {}
  dispatchEvent() {}
}

// imported once the stand-ins exist: a static import would load the module before them
const { NumBox, readValue } = await import(new URL('../../src/phoq/web/js/numfield.js', import.meta.url).href);

let checks = 0, failures = 0;
const show = (x) => (typeof x === 'string' ? JSON.stringify(x) : String(x));

/** One check: `got` must be `want` (numbers to 1e-12, relative). */
function expect(what, got, want) {
  checks++;
  const close = typeof got === 'number' && typeof want === 'number' && Math.abs(got - want) <= 1e-12 * Math.abs(want);
  if (Object.is(got, want) || close) return;
  failures++;
  console.log(`FAIL ${what}: got ${show(got)}, want ${show(want)}`);
}

/** A box showing `value` of the setting `spec`; `sent` collects what it commits, `errors` what it refuses. */
function box(spec, value, options = {}, state = {}) {
  const sent = [], errors = [];
  const b = new NumBox(new FakeElement(), {
    aria: spec.label,
    commit: async (v) => { sent.push(v); return true; },
    error: (msg) => errors.push(msg),
    ...options,
  });
  b.set(value, { spec, ...state });
  return { b, sent, errors };
}

/** Type `text` into a box and press Enter (or leave it). */
function type(b, text) {
  b.input.value = text;
  b.commitText();
}

/** That each text reads as the value beside it. */
function reads(b, pairs) {
  for (const [text, v] of pairs) expect(`${b.spec.label}: "${text}"`, b.parse(text), v);
}

/** That none of the texts reads as a value. */
function unreadable(b, texts) {
  for (const text of texts) expect(`${b.spec.label}: "${text}" is unreadable`, Number.isNaN(b.parse(text)), true);
}

// Settings as the server describes them (Param.spec()), with only what a box reads and with
// shorter preset lists.
const AWG_FREQ = { label: 'CH1 frequency', unit: 'Hz', type: 'float', min: 1e-6, max: 5e10, presets: [1e6, 2e6, 5e6, 1e7] };
const STOP_FREQ = { label: 'Stop frequency', unit: 'Hz', type: 'float', min: 1e3, max: 5e10 };
const START_FREQ = { label: 'Start frequency', unit: 'Hz', type: 'float', min: 0, max: 5e10, display: ['MHz', 1e-6] };
const VBW = { label: 'Video bandwidth', unit: 'Hz', type: 'float', min: 1, max: 1e7, presets: [1e3, 2e3] };
const MONITOR_BW = { label: 'Monitor bandwidth', unit: 'Hz', type: 'float', min: 1, max: 1e10 };
const ATTENUATION = { label: 'Attenuation', unit: 'dB', type: 'float', min: 0, max: 80 };
const REF_LEVEL = { label: 'Reference level', unit: 'dBm', type: 'float', min: -200, max: 40 };
const DUTY = { label: 'CH1 duty cycle', unit: '', type: 'float', min: 0.01, max: 0.99 };
const BIAS = { label: 'CH1 voltage', unit: 'V', type: 'float', min: -30, max: 30 };
const SATURATION = { label: 'Saturation current', unit: 'A', type: 'float', min: 1e-6, max: 1 };
const WAVELENGTH = { label: 'Wavelength', unit: 'm', type: 'float', min: 4e-7, max: 1.7e-6, display: ['nm', 1e9] };
const DELAY = { label: 'CH1 delay', unit: 's', type: 'float', min: -1e-3, max: 1e-3, display: ['ns', 1e9] };
const SPOOL = { label: 'Length', unit: 'm', type: 'float', min: 1, max: 5e5, presets: [1e3, 1e4] };
const PHI0 = { label: 'Intrinsic phase imbalance φ₀', unit: 'rad', type: 'float', min: -Math.PI, max: Math.PI };
const PHASE = { label: 'CH1 phase', unit: 'deg', type: 'float', min: -360, max: 360 };
const SETPOINT = { label: 'Setpoint', unit: '°C', type: 'float', min: -20, max: 60, display: ['°C', 1] };
const GAIN = { label: 'Transimpedance gain', unit: 'V/A', type: 'float', min: 1, max: 1e9, presets: [1e3, 1e4] };
const LOAD = { label: 'Load', unit: 'Ω', type: 'float', min: 1, max: 1e9 };
const SWEEP_COUNT = { label: 'Sweep count', unit: '', type: 'int', min: 1, max: 10000, presets: [1, 10, 100] };
const TIMEBASE = { label: 'Time / div', unit: 's', type: 'float', min: 1e-12, max: 10, presets: [1e-6, 2e-6] };
const SCALE = { label: 'CH1 scale / div', unit: '', type: 'float', min: 1e-12, max: 1e3 };

// ---- a frequency: the prefix beside the box follows the value ------------------------------
{
  const { b, sent, errors } = box(AWG_FREQ, 10e6);
  expect('10 MHz is shown as 10', b.input.value, '10');
  expect('beside it, MHz', b.unitEl.textContent, 'MHz');
  reads(b, [
    ['6.25', 6.25e6], ['6.25M', 6.25e6], ['6.25 MHz', 6.25e6], ['500k', 5e5], ['500 kHz', 5e5],
    ['1.25 GHz', 1.25e9], ['50.13 MHz', 50.13e6], ['2 mHz', 2e-3], ['3 hz', 3], ['1 MHZ', 1e6],
    ['−5', -5e6],
    // a power of ten: the setting's own unit, as in Python
    ['6.25e6', 6.25e6], ['6.25e6 Hz', 6.25e6], ['1e3', 1e3], ['1000', 1e9],
  ]);
  unreadable(b, ['abc', '6.25 MHzz', '5 ns', '', '1,5']);

  type(b, '6.25M');
  expect('6.25M is sent as 6.25e6 Hz', sent.at(-1), 6.25e6);
  expect('and shown as 6.25', b.input.value, '6.25');
  expect('beside it, still MHz', b.unitEl.textContent, 'MHz');
  b.set(6.25e6);   // the server's state comes back

  type(b, '60G');
  expect('60 GHz is refused, naming the limit', errors.at(-1), 'CH1 frequency: 60 GHz is above the maximum, 50 GHz');
  expect('and the box shows the value in force again', b.input.value, '6.25');
  expect('and nothing went to the server', sent.length, 1);
  expect('a value under the limit', b.check(1e-7), 'CH1 frequency: 100 nHz is below the minimum, 1 µHz');
  type(b, 'zz');
  expect('unreadable text is refused', errors.at(-1), 'CH1 frequency: can\'t read "zz" as a value in Hz');

  b.step(1);
  expect('↑ from 6.25 MHz: the next listed value', sent.at(-1), 1e7);
  b.set(6.25e6);
  b.step(-1);
  expect('↓ from 6.25 MHz: the listed value before', sent.at(-1), 5e6);
  b.set(1e7);
  const n = sent.length;
  b.step(1);
  expect('↑ at the end of the list does nothing', sent.length, n);
}

// ---- every digit, and never a power of ten ---------------------------------------------------
expect('50.13 MHz is not rounded to 50.1', box(STOP_FREQ, 50.13e6).b.input.value, '50.13');
expect('a float\'s last bits are', box(DUTY, 0.1 + 0.2).b.input.value, '0.3');
{
  const { b } = box(DELAY, 1e-16);
  expect('a tiny delay in ns, written out', b.input.value, '0.0000001');
  reads(b, [['2', 2e-9], ['2e-9', 2e-9], ['2 ps', 2e-12]]);
}

// ---- beside a slider: the setting's own unit, values kept as typed ----------------------------
{
  const { b, sent } = box(ATTENUATION, 40, { step: 0.5 });
  expect('dB beside an attenuation', b.unitEl.textContent, 'dB');
  type(b, '61.94');
  expect('61.94 dB stays 61.94 on a 0.5 dB slider', sent.at(-1), 61.94);
  reads(b, [['61.94 dB', 61.94], ['61.94db', 61.94]]);
  unreadable(b, ['6k']);
  b.set(61.94);
  b.step(1);
  expect('↑ by the slider\'s step', sent.at(-1), 62.44);
}
{
  const { b, sent } = box(DUTY, 0.3, { step: 0.001 });
  expect('no unit beside a duty cycle', b.unitEl.textContent, '');
  type(b, '0.137');
  expect('a duty cycle of 0.137', sent.at(-1), 0.137);
  b.set(0.137);
  b.step(1);
  expect('↑ by 0.001', sent.at(-1), 0.138);
}
{
  const { b, errors } = box(DUTY, 0.3, { step: 0.001 });
  type(b, '1.2');
  expect('a unitless limit', errors.at(-1), 'CH1 duty cycle: 1.2 is above the maximum, 0.99');
}
{
  const { b } = box(BIAS, 0.5, { step: 0.05 });
  expect('a 0.5 V bias is shown in V', b.input.value, '0.5');
  expect('beside it, V, not mV', b.unitEl.textContent, 'V');
  reads(b, [['1.5', 1.5], ['500m', 0.5], ['500 mV', 0.5]]);
  b.set(0.95);
  expect('0.95 V does not jump to 950 mV', b.input.value, '0.95');
}
{
  const { b } = box(SATURATION, 0.005, { step: 0.001 });
  expect('a slider\'s current in A', b.input.value, '0.005');
  reads(b, [['5m', 0.005]]);
}

// ---- a display unit: the setting is shown in it, and other prefixes still read -------------
{
  const { b } = box(WAVELENGTH, 1550e-9);
  expect('1550 nm', b.input.value, '1550');
  expect('beside it, nm', b.unitEl.textContent, 'nm');
  reads(b, [
    ['1310', 1310e-9], ['1310 nm', 1310e-9], ['1.31 µm', 1.31e-6], ['1.31 um', 1.31e-6],
    ['1310n', 1310e-9], ['1310e-9', 1310e-9], ['1.31e-6 m', 1.31e-6],
  ]);
  expect('1700 nm is the maximum exactly, not a bit above', b.check(b.parse('1700')), '');
}
{
  const { b } = box(START_FREQ, 0);
  expect('a start frequency of 0 MHz', b.input.value, '0');
  expect('beside it, MHz', b.unitEl.textContent, 'MHz');
  reads(b, [['49.87', 49.87e6], ['49870 kHz', 49.87e6]]);
}
{
  const { b } = box(SETPOINT, 23);
  expect('a setpoint in °C', b.input.value, '23');
  reads(b, [['23.456', 23.456], ['23.456 °C', 23.456]]);
  unreadable(b, ['23k']);
}

// ---- other units ------------------------------------------------------------------------------
reads(box(PHI0, 0).b, [
  ['pi/2', Math.PI / 2], ['-π/4', -Math.PI / 4], ['3pi/4', (3 * Math.PI) / 4], ['0.5π', Math.PI / 2],
  ['pi', Math.PI], ['2*pi/3 rad', (2 * Math.PI) / 3], ['1.5708', 1.5708],
]);
reads(box(PHASE, 0).b, [['90°', 90], ['90 deg', 90]]);
{
  const { b } = box(SPOOL, 1e4);
  expect('a 10 km spool', b.input.value, '10');
  expect('beside it, km', b.unitEl.textContent, 'km');
  reads(b, [['25', 25e3], ['25 km', 25e3], ['1.5m', 1.5], ['2500 mm', 2.5]]);
}
{
  const { b } = box(GAIN, 1e4);
  expect('a gain in kV/A', b.unitEl.textContent, 'kV/A');
  reads(b, [['100k', 1e5]]);
}
reads(box(LOAD, 50).b, [['50', 50], ['1k', 1e3], ['10 kΩ', 1e4]]);
{
  const { b } = box(REF_LEVEL, -55, {}, { unit: 'dBc/Hz' });
  expect('the unit given in the setting\'s place', b.unitEl.textContent, 'dBc/Hz');
  reads(b, [['-120 dBc/Hz', -120]]);
}
{
  const { b, sent, errors } = box(SWEEP_COUNT, 100);
  type(b, '2.5');
  expect('a count takes whole numbers only', errors.at(-1), 'Sweep count: 2.5 is not a whole number');
  type(b, '1k');
  expect('a count of 1k', sent.at(-1), 1000);
}
{
  const { b } = box(TIMEBASE, 1e-6, { suffix: '/div' });
  expect('1 µs/div', b.input.value, '1');
  expect('beside it, µs/div', b.unitEl.textContent, 'µs/div');
  reads(b, [['500 ns/div', 5e-7], ['2', 2e-6], ['2 ms', 2e-3]]);
  expect('a listed value', b.format(2e-6), '2 µs/div');
}
{
  const { b } = box(SCALE, 2e-3, { suffix: '/div', si: true }, { unit: 'A' });
  expect('a channel scale in its input\'s unit', b.unitEl.textContent, 'mA/div');
  reads(b, [['5', 5e-3], ['50 µA', 5e-5]]);
  b.set(2e-3, { unit: '' });
  expect('with nothing on the input, a bare prefix', b.unitEl.textContent, 'm/div');
  reads(b, [['5m', 5e-3]]);
}
{
  const { b, sent } = box(MONITOR_BW, 1e6);
  expect('a box with neither list nor slider', b.input.value, '1');
  b.step(1);
  expect('↑ by 1 in the unit beside it', sent.at(-1), 2e6);
}

// ---- Auto, and the server's refusal -------------------------------------------------------------
{
  const { b, sent } = box(VBW, 2e3, { menu: true }, { auto: true });
  expect('the VBW Auto picked', b.input.value, '2');
  b.commitText();
  expect('Enter takes it by hand', sent.at(-1), 2e3);
  b.commitText();
  expect('once', sent.length, 1);
}
{
  const b = new NumBox(new FakeElement(), { aria: 'Stop frequency', commit: async () => null, error() {} });
  b.set(5e7, { spec: STOP_FREQ });
  type(b, '60M');
  expect('the value typed, while the request is out', b.input.value, '60');
  await new Promise((resolve) => setTimeout(resolve));
  expect('refused by the server: the value in force again', b.input.value, '50');
}

// ---- a server's readout -----------------------------------------------------------------------
expect('100 kHz (auto)', readValue('100 kHz (auto)'), 1e5);
expect('10 dB (auto)', readValue('10 dB (auto)'), 10);
expect('500 Hz (by hand)', readValue('500 Hz (by hand)'), 500);
expect('1.5 MHz', readValue('1.5 MHz'), 1.5e6);
expect('no number', Number.isNaN(readValue('—')), true);
expect('no readout', Number.isNaN(readValue(undefined)), true);

if (failures) {
  console.log(`${failures} of ${checks} checks failed`);
  process.exitCode = 1;
} else {
  console.log(`numfield.js: ${checks} checks passed`);
}
