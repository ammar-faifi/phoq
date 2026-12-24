// Checks of the lab's shared helpers (src/phoq/web/js/util.js) behind the read-outs in the top bar:
// the text of the wall clock and the lab time, and the rate at which frames arrive.
//
//     node tests/js/util.test.mjs
//
// pytest runs it too, through tests/test_web.py. A failed check throws, and node exits with 1.
import assert from 'node:assert/strict';

const { Rate, fmtElapsed, fmtTime } = await import(new URL('../../src/phoq/web/js/util.js', import.meta.url).href);

assert.deepEqual([0, 0.99, 59.9, 60, 3599, 3600, 445_845.2].map(fmtElapsed),
  ['00:00:00', '00:00:00', '00:00:59', '00:01:00', '00:59:59', '01:00:00', '123:50:45']);
// as fmt_time() in Python writes them (tests/test_web.py)
assert.deepEqual([0, 320e-6, 2.56e-3, 5.25, 59.9, 60, 86.99999999999999, 2560, 90_000].map(fmtTime),
  ['0 s', '320 µs', '2.56 ms', '5.25 s', '59.9 s', '00:01:00', '00:01:27', '00:42:40', '25:00:00']);

const near = (a, b, tol = 1e-9) => assert.ok(Math.abs(a - b) <= tol, `${a} is not ${b}`);
const run = (rate, from, period, n) => { for (let i = 0; i < n; i++) rate.mark(from + i * period); return from + (n - 1) * period; };

const rate = new Rate(3000);
assert.equal(rate.hz(0), null);                 // nothing yet, and one mark is no rate
rate.mark(0);
assert.equal(rate.hz(10), null);

let last = run(rate, 0, 80, 100);               // 12.5 a second
near(rate.hz(last), 12.5);
near(rate.hz(last + 79), 12.5);                 // between two marks: steady
assert.ok(rate.times.length <= 39);             // only the last three seconds are kept
near(rate.hz(last + 1000), 1);                  // nothing for a second: at most 1 a second
near(rate.hz(last + 10_000), 0.1);              // and on towards 0

last = run(rate, last + 10_000, 80, 3);         // they come again: the pause is forgotten at once
near(rate.hz(last), 12.5);

last = run(rate, last + 200, 200, 30);          // a change shows fully within the three seconds
near(rate.hz(last), 5);

const slow = new Rate(3000);                    // slower than the window: from the last two marks
near(slow.hz(run(slow, 0, 5000, 4)), 0.2);

rate.clear();
assert.equal(rate.hz(last), null);
console.log('util.js: all checks passed');
