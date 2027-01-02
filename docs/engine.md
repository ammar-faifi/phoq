# How phoq computes: the core and the engine

This document explains what happens between building a `Setup` and reading a number off an
instrument: the object model, how light is traced through a setup, how fields are put on a time
grid, how detectors turn fields into currents and clicks, and how each instrument acquires. It ends
with what the model leaves out. It is written for people who extend phoq or want to know how far to
trust its results; this directory's [README](README.md) covers usage, and its *Theory* section
the modulator, oscilloscope and spectrum-analyzer physics in more depth.

| Module | Role |
| --- | --- |
| `core.py` | `Param`, `Port`, `Transfer`, `Component`, `Setup`: the object model |
| `wiring.py` | `>>` and `<<` between ports and parts, which find the ports for `Setup.connect()` |
| `engine.py` | `trace()` → `Network`, `synthesize()`, `report()`: the light |
| `sources.py` | `Laser`: the bin-averaged envelope and the phase noise |
| `passive.py`, `modulators.py` | `scatter()` of every optical part; modulators' time-dependent factors |
| `generators.py` | arbitrary waveform generator and DC supply: the voltages that drive modulators |
| `labtime.py` | `LabTimes`: times on the lab clock, without the `float64` rounding of large numbers |
| `detectors.py` | photodiode, single-photon detector, power meter |
| `instruments.py` | oscilloscope, photon counter (time tagger), RF spectrum analyzer |
| `runner.py` | `Runner`: acquire, run, sweep, average spectra |
| `server.py`, `parties.py` | the live lab's 15 Hz loop; protocol experiments block by block |
| `units.py` | constants, fiber and connector data, unit helpers |

## 1. The object model

**Parameters.** Every setting is a `Param` declared on the class: `Laser.power_dbm = Param(-7.0,
unit="dBm", min=-90, max=20)`. On an instance it reads and writes like a plain attribute, but every
write is converted to the declared type, checked against `min`, `max` and `choices`, and reported to
the setup's listeners (the lab server and autosave). `Param.spec()` describes the setting to the
web lab, which builds its inspector from it.

**Ports.** A `Port` belongs to a component and is `optical` or `electrical`, with a direction
(`in`, `out`, `bidi`) and at most one `peer`. Optical ports also have a connector type
(`FC/UPC`, `FC/APC`, `FC/PC`), which decides what a mated pair transmits and reflects.

**Components.** A `Component` subclass declares its `Param`s, creates its ports in `_build()`,
and implements whichever of these contracts apply:

| Method | Who implements it | Called by |
| --- | --- | --- |
| `scatter(port, λ) → [Transfer]` | everything light passes through | `trace()` |
| `envelope(t, dt)`, `phase(t)`, `intensity_factor(t, dt)` | `Laser` | `synthesize()` |
| `overlap(tau)` | `Laser` | `coherence()`, for undriven light |
| `factor(t_mod, t_emit)`, `is_static()`, `static_factor()`, `drivers()` | modulators, switch routes | `synthesize()`, `mean_powers()` |
| `voltage(ch, t_mod, t_emit)`, `is_static(ch)` | generators, DC supply | modulators, instruments |
| `clock_error() → ppm` | parts whose output is timed by a clock: lasers that are not CW, generators | a free-running generator's warning |
| `detect(fields, dt, rng, n)` | photodiode, balanced photodetector, single-photon detector | instruments |
| `acquire(net, rng) → Result` | instruments | `Runner`, the lab server, `Experiment` |
| `report_warnings(net) → [text]` | any part with something to warn about | `report()` |

What is a function of time here is asked for any moments, in any order: by the scope in bins of
different lengths, by the power meter for single moments (section 8). A part has to work its answer
out from the time alone, never from the sample before; `tests/test_power_meter.py` asks phoq's own
parts that way.

What a part does at random it takes from `self.history`, so that everyone who asks for a moment gets
the same answer. Each kind of random number has a name of your choice, here `what`:

| Call | Gives |
| --- | --- |
| `uniform(what, k)`, `normal(what, k)` | one number for event `k`: a pulse's phase, an edge's time error, or without a `k` something drawn once |
| `walk(what, t)` | where a random walk is at the lab times `t`, whose variance grows by 1 per second |
| `white(what, t, dt)` | white noise averaged over the bins from `t` to `t + dt`, with the variance 1/`dt` |

Section 4 says how they work. phoq no longer passes a random generator to a source, as it did up to
version 0.8. A part whose `start()`, `phase()` or `intensity_factor()` still takes an `rng` gets a
warning when it joins a bench. The name `history` is phoq's: a part of your own that stores something
in `self.history` raises an `AttributeError`.

The times a part is asked for are `LabTimes`. Your code can treat them as a NumPy array of times on
the lab clock, in seconds. Section 5 says how far such numbers are rounded late on the clock, and how
to avoid it.

A `Transfer(port, amp, delay, mod)` says: light that entered through one port leaves through
`port`, multiplied by the complex amplitude `amp`, after `delay` seconds, and, if `mod` is set,
multiplied at that moment by the modulator's time-dependent factor. A component is therefore a
small scattering matrix with delays, plus at most one time-varying element per route. Subclasses
register themselves by class name, which is how JSON setups and the lab's toolbox find them.

A modulator's factor is a function of the voltages on its electrical inputs, listed in `rf_ports`
and `bias_ports`: one of each for the phase and intensity modulators (`rf`, `bias`), and for the
IQ modulator two RF inputs (`rf_i`, `rf_q`) and three DC inputs (`bias_i`, `bias_q`, `bias_p`).
`drivers()` returns what feeds them, and `static_factor()` the complex factor when none of them
varies. The report checks each of those ports against a preset's `bias_voltage_v` and
`rf_input_dbm`. The IQ modulator's factor is
$`\tfrac12[e(\varphi_I) + e^{j\varphi_P}e(\varphi_Q)]`$, with $e$ the signed field of an MZM of finite
extinction. Its `mean_factor()` averages $|\cdot|^2$ symbol by symbol when I and Q are patterns of
one length, and over every pairing otherwise ([README](README.md#iq-modulator), "IQ modulator").

**Setup.** A `Setup` owns named components and the connections between their ports. `connect(a, b)`,
or `a >> b`, mates two ports. Two bulkhead optical ports never touch directly: phoq inserts a 1 m
`Fiber` patch cord whose two connectors match the two ports, as a lab would. `chain(...)` wires
parts one after another through their declared `inputs` and `outputs`. A `MatingSleeve` is an
adaptor: the connectors plugged into its two sides mate with each other inside it. The setup has two
settings of its own, declared as a part's are: how its power meters average (section 8). It
serializes to JSON and to a runnable Python script; part presets (`presets.py`) set a component's
parameters from a datasheet and are stored by id.

## 2. The pipeline

```mermaid
flowchart LR
    S[Setup] -->|trace| N[Network<br/>paths per detector]
    N -->|report| R[mean powers,<br/>warnings]
    N -->|synthesize on a time grid| F[complex fields<br/>per detector and λ]
    F -->|detect| D[photocurrent,<br/>clicks, voltages]
    D -->|instrument model| A[ScopeResult,<br/>CounterResult,<br/>SpectrumResult]
```

The lab's Help (?) window links an animated walkthrough of this pipeline, line by line, on
`examples/modulated_link.py` (`walkthroughs/engine.html`). An AWG swings that bench's room, so the
walkthrough also steps through where the room's temperature enters a run: `_span()` for the fiber,
`_mark_room()`'s two reference traces, `_room_motion()` over the record and the photodiode's
`load_temperature`. Its last step finds the spool's drift in the scope's traces.

`trace()` runs once per snapshot of the setup and depends only on the setup. Everything that moves
or is random comes afterward, in `synthesize()` and the detector and instrument models, so one
`Network` can feed many acquisitions. Three callers drive the pipeline:

- **`Runner`** (headless): `run()` traces once and acquires every instrument on that snapshot,
  together with `report()`; `acquire()`, `sweep()` and `average_spectrum()` build on it. A seed,
  `Setup(seed=…)` or `Runner(seed=…)`, makes runs repeatable. It fixes what the lasers and
  generators do (section 4) and seeds the runner's one `numpy` generator, from which the detectors
  draw. `Setup.run()` makes a new runner each time, after rewinding the bench (section 7).
- **The lab server** (`phoq serve`): up to 15 times a second it traces, sends the `report`, and an
  oscilloscope frame per running scope. The frames keep a steady beat of 1/15 s; one that takes
  longer is followed by the next after 10 ms, in which edits get their turn. The lab's top bar shows
  the rate reached. A spectrum analyzer sweeps at most every max(0.2 s, 3 × its last sweep time),
  and photon counters acquire once a second unless a protocol runs. The lab clock runs with the wall
  clock, and an instrument takes its next record once the clock has reached the end of the last one
  (`is_over()`): a scope at 1 s/div shows a new sweep every 10 s, as on a bench. Any change to the
  bench starts it again at once, at the lab clock. Beside a protocol, whose blocks take the lab far
  longer than they last, nobody waits.
- **`Experiment`** (protocols): per block of pulses, every party programs its generators
  (`prepare`), the lab clock steps to the block's start, the time tagger records the block from
  there (`acquire(at=…)`), and the party owning it receives the batch (`measure`). In the lab the
  frames go on meanwhile: a block is computed in a thread of its own, on a copy of the bench as it
  stood when the block began (`Setup.copy()`), so an edit shows in the frames at once and counts
  from the next block. With a relay station each stage has its own copy, so there an edit counts
  from the next stage. Of what the block leaves on the copy's parts, the time tagger gets back where
  its stream stopped and the dead time its detectors carry over (`PhotonCounter.resume()`). A bench
  with a part that can't be copied waits for its blocks, and a warning in the lab names the part. No
  block is prepared or recorded while every time tagger on the bench is stopped or without a cable.

## 3. `trace()`: from components to paths

phoq does not build a global matrix. It enumerates **paths**: for every laser, every way its light
can reach every detector, each with one complex amplitude, one delay and the list of modulators it
passes:

```python
@dataclass
class Path:
    source: Laser
    amp: complex          # product of every transmission on the way, including fiber phase
    delay: float          # sum of every delay on the way [s]
    mods: tuple           # ((modulator, delay at which the light reaches it), ...)
    port: str             # the detector input it arrives at
    reflections: int      # 0 for the route itself, 1 or 2 for a stray that bounced off connectors
    sites: tuple          # where it reflected, in order: (label, the open port's path or None)
    drift: float          # what the room's temperature adds to delay [s]; 0 at the reference
    mod_drifts: tuple     # the same at each modulator of mods
    delay_per_kelvin: float      # how much delay grows per kelvin of the room [s/K]
    mod_delay_per_kelvin: tuple  # the same at each modulator of mods
```

The four room fields come from the network traced at the reference temperature and 1 K above
it, kept until the setup changes, and are filled only while a `RoomTemperatureController` drives
the room or holds it away from the reference. Calibrations made at the reference (a time
tagger's `compensate_delay`, an AWG's *aligned* time base) leave `drift` uncorrected. Within a
record `synthesize()` follows a driven room sample by sample: each path's emission time slides by
`delay_per_kelvin` × the room's change from the traced temperature, and its carrier phase by 2πν
times that.

The tracer is a depth-first search with an explicit stack. Each entry is the port the light is
about to leave through, the amplitude and delay so far, the modulators met, a hop count, a
reflection count and the places it reflected. Popping an entry:

1. **Find the mating partner.** Normally the port's `peer`. If the peer is a `MatingSleeve`, the
   partner is whatever is plugged into the sleeve's other side.
2. **Open connector.** With no partner, the connector is open, a cord's end or a part's port alike
   (a coupler's spare input, a laser with nothing plugged in): its emitted power is recorded in
   `Network.open_ends`, and the end reflects back into the fiber, 3.6 % (−14.4 dB, the glass–air
   Fresnel reflection) for a flat end, −60 dB for an angled one. A `FiberTerminator` is a plug
   (`is_plug`): `Setup.connect` mates it straight onto a port, with no cord, or into a sleeve to end
   a cord (`Setup.terminate(port)` adds one of the port's own type; `Setup.terminate_spares()` caps
   every unused port of the parts other than lasers and detectors). It absorbs what the mated pair
   transmits, so its only reflection is that pair's.
3. **Mated pair.** Otherwise `mating(type_a, type_b)` gives the power transmission and the power
   reflected back into each side: 0.3 dB and −50 dB for FC/UPC pairs, −60 dB for FC/APC pairs,
   about 5 dB and a 3.6 % reflection into the flat side when an angled connector meets a flat one.
   The transmitted part enters the partner; the reflected part re-enters the component it came from.
4. **Entering a component** (`_enter`): the power is added to `port_power`, by wavelength to
   `port_wavelengths` and, for a patch cord, to its forward or backward flow (the lab draws the
   light flow from this). A detector's input
   (`inp`, or a balanced detector's `inp_plus` and `inp_minus`) ends the path and stores it in
   `Network.paths`, with the input it arrived at as `Path.port`. A laser ends it too and records the light in
   `Network.returned`: its own light by reflection site, others' by name. Anything else is asked for
   `scatter(port, λ)`, and every `Transfer` becomes a new stack entry with `amp × transfer.amp`,
   `delay + transfer.delay` and, for a modulator, the pair (modulator, delay at which the light
   reaches it).

A path is abandoned after 40 hops (`MAX_HOPS`), below a power gain of 10⁻¹⁸ (`MIN_GAIN`, −180 dB),
and after two reflections (`MAX_REFLECTIONS = 2`). One reflection carries the light back to the
lasers and reflectometry-like paths; light that goes on after reflecting needs a second, a double
bounce (one Fabry–Pérot pass). A doubly reflected path is kept only above 10⁻⁹
(`MIN_GAIN_TWICE_REFLECTED`, −90 dB): a stray at power ratio r beats with the light it meets at
2√r, and on the vacuum-noise QRNG −80 dB is already invisible next to the shot noise. That drops
every double bounce between two matching pairs (−100 dB for FC/UPC) and keeps the ones that matter:
an open flat end (−14.4 dB) or an angled-against-flat air gap (3.6 %) against any pair. A 1 m
FC/UPC cord from a laser to a photodiode therefore gives one path to the detector, and the laser
sees its two connector pairs at −50.0 dB and −50.6 dB (the far one has crossed the near one twice).

Left open, a coupler's spare input is such a reflector. In a balanced homodyne, LO light reflected
at the mating on a coupler output (−50 dB) leaves by the open input, comes back 3.6 % of it, and
reaches the detectors about 10 ns late, r·F·(½)² ≈ −71 dB of the direct light per path. It beats
with the LO, so the DC balance moves, and the delay turns the laser's phase noise into intensity
noise: on `examples/laser_noise.py` with a 100 kHz laser, 5.2 dB above the shot noise at
I₊ + I₋ = 1.1 mA, against 0.0 dB with the input capped.
`Network.delays()` returns the routes only (`reflected=True` adds the strays), so code that finds
an interferometer's arms by delay is not misled by them.

The resulting `Network` holds:

| Field | Content |
| --- | --- |
| `paths` | detector → list of `Path`, routes and strays (`Path.reflections`) |
| `fibers` | cord name → forward and backward power and the dominant wavelength (for the lab's light flow) |
| `open_ends` | each open connector's emitted power and wavelength (the report merges them per port) |
| `port_power` | `"NAME.port"` → power arriving there (absolute maximum ratings) |
| `port_wavelengths` | `"NAME.port"` → the same power by wavelength (light an isolator's curve does not cover) |
| `returned` | laser → light coming back into it, by reflection site or by the other laser's name |
| `light` | the mean powers that have to be measured, and `wait`, how long that may take (section 8) |

Fiber is handled entirely inside `scatter`: a `Fiber` or `FiberSpool` of length $L$ multiplies the
amplitude by $`10^{-\alpha(\lambda)L/20}\,e^{-i2\pi n_\mathrm{eff}L/\lambda}`$, with $\alpha(\lambda)$
the SMF-28 attenuation table (0.19 dB/km at 1550 nm), $n_\mathrm{eff} = 1.4677$, and adds a group
delay $n_g L/c$ ($n_g = 1.4682$, 4.9 ns/m). A `Coupler` with bar ratio $r$ and excess loss is
the unitary $`b_1 = \sqrt r\,a_1 + i\sqrt{1-r}\,a_2`$, $`b_2 = i\sqrt{1-r}\,a_1 + \sqrt r\,a_2`$, in both
directions. An `Isolator` weakens light by its insertion loss forward and by its isolation backward;
with a preset's curve the isolation depends on λ (`isolation_at`). Because the phase of each path is
exact, interference between paths with any delay difference is exact too; the price is that the path
count grows with every interferometer in series.

## 4. The laser's field

A laser emits the complex field, in √W,

```math
E(t) = \sqrt{P(t)}\;e^{i\varphi(t)}
```

**Envelope, bin-averaged.** Instruments sample time in bins $[t, t+\Delta t)$, and $\Delta t$ ranges
from picoseconds (a fast scope) to hundreds of microseconds (a narrow-RBW spectrum analyzer). Point
sampling would make results depend on where the samples fall: a 100 ps pulse sampled every 1 ns is
missed between samples, or, if a sample lands on its peak, over-counted. phoq never samples the
envelope; `envelope(t, dt)` returns the square root of the **power averaged over each bin**,
computed in closed form:

| Mode | Average power over $[t, t+\Delta t)$ |
| --- | --- |
| `cw` | $P$ |
| `sine` | $`P\left[1 + m\,\dfrac{\cos\omega t - \cos\omega(t+\Delta t)}{\omega\Delta t}\right]`$ |
| `ook` | $\dfrac{P}{d}\cdot\dfrac{\mathrm{on}(t+\Delta t) - \mathrm{on}(t)}{\Delta t}$, with $\mathrm{on}(x)$ the cumulative on-time at duty $d$ |
| `pulsed` | $\dfrac{P}{f}\cdot\dfrac{C(t+\Delta t) - C(t)}{\Delta t}$, with $C(x) = \sum_k \tfrac12\big[1 + \mathrm{erf}\big((x - k/f)/\sigma\sqrt2\big)\big]$ |

Pulses are Gaussian, centered on $t = k/f$, with $\sigma = \min(\mathrm{FWHM}, 0.45/f)/2.355$. The
energy is exact at any bin size: a 100 ps pulse train integrates to 1.000000 pulse energy per period
with bins of 1 ps, 10 ps, 1 ns or 100 ns, while point-sampling it at 1 ns gives 9.4× the energy in
the same test. Within a bin the field has no structure, so a detector sees the bin's energy. Further
than $6\sqrt2\,\sigma$ from a pulse its erf is ±1 to the last bit, so it is computed only nearer than
that: with short pulses, for a small part of the bins.

**Phase noise.** $\varphi$ is a Wiener process: a uniform random start, plus independent Gaussian
increments with $`\mathrm{Var}[\varphi(t+\tau)-\varphi(t)] = 2\pi\Delta\nu\,\tau`$, where
$\Delta\nu$ is `linewidth`. That is white frequency noise and a Lorentzian line of full width
$\Delta\nu$; the field correlation decays as $e^{-\pi\Delta\nu|\tau|}$, so the coherence time is
$\tau_c = 1/\pi\Delta\nu$. (Measured on the code: 0.629 ± 0.001 rad² at τ = 1 µs and 100 kHz,
against 2πΔντ = 0.628.) `phase(t)` reads this one walk at any lab times, in any order. This is what
makes interference physical: two paths with delays $\tau_1$ and $\tau_2$ read it at $t-\tau_1$ and
$t-\tau_2$. `detuning` adds $`2\pi\,\delta f\,t`$, which is how two lasers beat at a chosen offset.
`phase_randomized` adds a uniform random phase of its own to each pulse, for weak-coherent-pulse
sources.

**Intensity noise.** `rin_db_hz` is the laser's relative intensity noise above the shot noise limit,
the one-sided PSD $S$ of $\delta P/\bar P$, white. `intensity_factor(t, dt)` multiplies the field by
$\sqrt{1+\delta}$, where $\delta$ is this noise averaged over the bin, with variance $S/2\Delta t$
(the PSD over the bin's bandwidth $1/2\Delta t$). Light that left the laser at the same time carries
the same $\delta$, whichever path it takes, so the noise is common to all of them and a balanced
detector can cancel it. Shot noise is not part of it: it is drawn at detection (section 6), so a
detector reads $`\mathrm{RIN} + 2h\nu/\eta P`$. `rin_db_hz` is the *excess RIN*, in the terms of
Obarski and Hale ([*How to measure relative intensity noise in
lasers*](https://www.laserfocusworld.com/detectors-imaging/article/16548496/how-to-measure-relative-intensity-noise-in-lasers),
Laser Focus World, 1999), which losses leave unchanged. $`2h\nu/\eta P`$ is the *shot-noise RIN*
(their "Poisson RIN"), which every loss raises as 1/η. A detector measures their sum. At the
default, −200 dBc/Hz, there is none. See [examples/laser_noise.md](../examples/laser_noise.md).

**History.** What a laser or a generator does at random is fixed for all lab time. Each part has a
`history` (`history.py`), which draws nothing in order and stores nothing. It computes a number when
it is asked for, by a hash of the bench's seed (`Setup.history_seed`), the part's name, the kind of
noise, and the number of the event or the lab time. So whoever looks at a moment sees the same
there: two instruments, a protocol's time tagger on its copy of the bench, or the same scope again
after `Setup.rewind()`.

A pulse's random phase and an edge's time error are numbers per event. The phase's random walk is
built by halving. It starts at 0 and is back there after 68 years. Halfway it is at a normal random
number with the spread such a walk has there. In the middle of each half it is at the mean of that
half's ends plus another normal number, which belongs to this half. So it goes on down to intervals
of $2^{-50}$ s, about 1 fs, for every time that is asked for. White noise over a bin is how far
another such walk gets in it, divided by the bin's width.

Every look goes down that far, whatever else it asks for. So the walk depends on the lab time alone,
and two moments 1 fs or more apart never share their last interval: from one to the other the walk
goes a normal distance, whose variance is the time between them. (It falls short by 0.004 % for each
day in between, as the walk comes back to 0 in the end.) That holds between the bins of two paths,
between the pieces of a long record and between two instruments. A time tagger with one bin of 1 µs
per pulse finds the same phase in a pulse as a scope with bins of 0.2 ns.

`tests/test_history.py` checks this without statistics. The walk only adds up independent normal
numbers. A look with one of them at 1 and all others at 0 shows how much that one counts in each
value, and the squares of these weights add up to the variance.

It has its price: 17 numbers of its own for each path and bin of 0.1 ns, 0.27 µs on an Apple M1. That
is most of a sweep's time from 1 µs/div on.

Intensity noise is an average over each instrument's own bins. Two scopes of 1 GHz or 200 MHz whose
bins differ in width by a factor of 1.25 to 8 share 92 to 96 % of the noise power that they show.

A changed `linewidth` or `rin_db_hz` applies to the whole history, so the phase jumps at the edit.
So does another name of the part, or another seed.

## 5. `synthesize()`: paths on a time grid

**The time grid.** phoq never computes a continuous signal. Each acquisition picks evenly spaced
times $t_n = t_0 + n\,\Delta t$ and computes fields, photocurrents, clicks and output voltages at
those times only; $\Delta t$ is the grid's sample interval, and sample $n$ stands for the bin
$[t_n, t_n + \Delta t)$. The grid belongs to the simulation, not to a part: a laser or a detector
has no sample interval. An instrument's own sampling is modeled on it: the scope point-samples the
grid at its sample rate, the analyzer decimates it to its $f_s$, and the photon counter's bins are
the grid itself, or groups of its sub-bins. Each instrument chooses its grid from its settings
(section 7), as coarse as what it shows allows, because the cost grows with the number of samples:

| Instrument | Sample interval of its grid | Example |
| --- | --- | --- |
| Oscilloscope | its own sample interval $1/f_s$ divided by $`k = \lceil 6\,f_\mathrm{BW}/f_s\rceil`$; on slow time bases that fine only just before each sample (below). A single-photon detector has bins of its own (section 6) | the defaults (20 ns/div, 5 GS/s, 1 GHz): 0.2 ns samples on a 0.1 ns grid |
| RF spectrum analyzer | $`1/(4 f_s) = 1/(10.24\,f_\mathrm{stop})`$ | 78 ps for a stop frequency of 1.25 GHz, 0.98 ns for 100 MHz |
| Photon counter | a bin, one period of `bin_rate` or of the laser feeding its detectors, or a sub-bin of it with `oversample` | COW vacuum's 0.5 ns bins of 2 sub-bins: 0.25 ns |
| Power meter | none: one look of 1 ps at a random moment of every time bin (section 8) | 1 µs by default |

**Precision of times.** Python and NumPy store a time as an IEEE 754 double-precision number, called
`float` in Python and `float64` in NumPy. It has 53 significant bits, about 16 decimal digits. So the
larger a time is, the farther apart are the numbers it is rounded to:

| Time on the lab clock | Spacing of `float64` numbers there |
| --- | --- |
| 1 ms | $2\cdot10^{-19}$ s |
| 1 s | $2\cdot10^{-16}$ s |
| 1 hour | 0.5 ps |
| 1 day | 15 ps: 1.5 periods of a 100 GHz beat |

A record therefore keeps its start as a fraction of two whole numbers (Python's `Fraction`), which is
never rounded, and in `float64` only how long after the start each sample is. Those are small numbers,
at the top of the table. The two together are `LabTimes`. phoq's parts ask them for `t.periods(f)`:
how many periods of the frequency $f$ were over at the start, and the times counted from the end of the
last one. That makes pulse, symbol and edge numbers and the phase of a detuning right at any lab time,
so a bench reads the same at $10^5$ s as at 0.

A part of your own can use `t` like any NumPy array (`np.asarray(t)` makes it one, for compiled code).
It then computes with absolute times in `float64`, rounded as in the table. For example, a laser of
your own whose `envelope()` averages over bins of 0.1 ns is off by 0.1 % rms in each bin after an hour,
and by 5 % after a day. `periods()` avoids that:

```python
from phoq.labtime import LabTimes

def voltage(self, channel, t_mod, t_emit=None):
    _, t = LabTimes.of(t_mod).periods(self.freq)      # from the end of the last period on
    return np.sin(2 * np.pi * self.freq * t)
```

**Slow time bases.** At 1 ms/div the scope's samples are 500 ns apart. A grid fine enough for its
1 GHz front end would take 3 000 bins from each sample to the next, 60 million for the record. But
a sample depends only on the signal that the filters still remember. So where the full grid would
take more than 200 000 bins (`FULL_GRID`), the scope uses bins of different widths
(`Oscilloscope._bins`). Over the last $`1/f_\mathrm{BW}`$ before each sample they are
$`1/6f_\mathrm{BW}`$ wide. Further back they widen to a third of their distance from the sample, but
never beyond what 200 000 equal bins would be. One last bin holds everything older than any input
remembers: four time constants of a detector's pole. That is 9 bins per sample for a 1 GHz
photodiode and up to 30 for a balanced detector's fast and slow outputs together, on any time base.
The noise of CW light and the swing of a fast signal then read the same from 1 µs/div to 10 ms/div.
Light that changes within the wide bins is the exception (section 10). A single-photon detector
cannot do without the light between two samples, because whether it clicks depends on its clicks
before. Section 6 says what its bins are.

Whatever the sample interval, energy is kept. A laser's envelope is the power averaged over each
bin (section 4), so a pulse's energy is exact, and so are the mean photocurrent and photon number
it gives; a single-photon detector's output pulse keeps its area (section 6). The sample interval
decides the rest:

- Nothing shorter than a sample is resolved. Within a bin the field has no structure, so two
  pulses inside one bin interfere as if they overlapped; the photon counter's `oversample` splits
  its bins (section 7).
- Times fall on samples. Phases and modulator voltages are taken at bin centers (below), a click is
  stamped at its bin's center unless sub-bins or `timing_jitter` place it, and a detector clicks
  at most once per bin. A single-photon detector's output pulse starts on a sample, its jitter
  rounded to whole samples, and the nulls of its spectrum are complete only when `pulse_width` is a
  whole number of samples (section 6).
- The cost is samples × paths (section 10). The scope's grid takes up to 200 000 bins at full
  resolution, or some 10 to 30 per sample beyond that, and up to 20 million for a single-photon
  detector (section 6); the analyzer keeps a sweep under 4 million
  samples after decimation, and the photon counter synthesizes a million bins at a time by default.

`synthesize(net, detectors, t, dt, offsets=None, noise_bin=None)` returns, for each
requested detector, a dict wavelength → complex field array on the grid `t` (bin starts, with `dt`
their width: one number, or one per bin), in √W; for a detector with several optical inputs (the
balanced detector) the keys are (input port,
wavelength), so each photodiode gets its own fields. `offsets` moves one
detector's grid to `t + offset` (the time tagger's channel delays):

1. **Group paths by laser.** For a laser with paths of delays $\tau_j$ to detectors with grid
   offsets $o_j$, the emission times are `emit = t + oⱼ − τⱼ` (bin starts) and `mid = emit + dt/2`
   (bin centers).
2. **One envelope and one phase call per laser**, over all its paths at once:
   `envelope(emit, dt) · exp(i·phase(mid))`. Paths that are equally late carry the same light, so
   each delay is computed once.
3. **Per path**, multiply by `amp`, then by each modulator's factor at the moment the light passes
   it: `mod.factor(t_mod = mid + at, t_emit = mid)`. The emission time is passed too, because a
   generator on the *aligned* time base indexes its pattern by emission time, so pattern symbol $k$
   meets pulse $k$ whatever the fiber delay to the modulator.
4. **Sum the paths of one wavelength coherently.** Different wavelengths stay separate keys and
   add in power at the detector. Two lasers at the same wavelength interfere and beat at their
   `detuning` difference.

**A record in several calls.** Nothing is drawn here: the grid's times are lab times, and the
lasers, the generators (section 4) and the room (`_room_motion()`) are then what they are, whoever
asks. So a record may take several calls, as a photon counter's does in chunks, a slow click sweep
in pieces, and a scope's sweep that searches for its edge in several stretches. The light is the
same as in one call, to the last bit.

**Why bin centers.** Phases and modulator voltages are evaluated at the bin center. Pulses and
pattern symbols are centered on $k/f$; evaluating at bin starts would put many samples exactly on a
symbol boundary, where rounding decides the symbol.

**Cost.** Memory and time scale as (number of samples) × (number of different delays among the paths
of each laser). Each delay has a phase walk to work out, which takes most of the time (section 4): a
sweep at 1 µs/div takes 24 ms with two arms of the same length and 41 ms with any other.

## 6. Detectors

**Photodiode** (`detect` returns current in A, one value per bin):

```math
i = I_\mathrm{dark} + \sum_\lambda \mathcal R(\lambda)\,|E_\lambda|^2
```

plus white Gaussian noise of one-sided density $`2qi + 4k_BT/R_\mathrm{load}`$ (shot noise of the
instantaneous current and thermal noise of the load: per sample, a variance of that density over
$2\Delta t$). Shot noise belongs to the light, not to the detector (RP Photonics, "Shot noise").
phoq draws it at detection, which gives the same photocurrent statistics for coherent and classical
light: loss, including a quantum efficiency below 1, keeps them Poissonian, so $2qi$ holds for any
η. Light with sub-shot-noise (squeezed) statistics is outside the model.
Signal and noise then pass together through the bandwidth as one exact discrete pole,
$\alpha = 1 - e^{-2\pi B\Delta t}$, so the noise has the density $`(2qi + 4k_BT/R)\,|H(f)|^2`$ and
the variance $`(2qi + 4k_BT/R)\,B_N`$ with the pole's noise bandwidth
$B_N = \alpha/(2-\alpha)/2\Delta t \approx \tfrac{\pi}{2}B$. Bins of different widths each get
their own α and their own share of the noise (`one_pole`). Finally a soft saturation
$x \to x/(1 + (x/I_\mathrm{sat})^4)^{1/4}$. $\mathcal R(\lambda)$ is the material's typical curve or
a preset's datasheet curve, scaled to the responsivity at the reference wavelength. Instruments
start the record early by `settle_time` = $6/2\pi B$ so the filter has settled, however slow it is:
in bins as wide as the record's, up to 4 000 of them (50 000 on the spectrum analyzer), and as many
as 4 000 wider ones before those for a detector that needs longer (`_warm_up`).

**Balanced photodetector** (`detect` returns the open-circuit voltages of `rf`, `mon_plus` and
`mon_minus`, from one noise realization). Each photodiode's current is computed as above from the
fields of its own input, with the INPUT− diode's responsivity short by $`10^{-\mathrm{CMRR}/20}`$
(the model of the common-mode rejection), and carries its own shot noise $2qi_\pm$, uncorrelated
with the other diode's: behind a 50:50 coupler each photon's path is random. The amplifier
adds its input noise, the NEP of the selected gain referred to peak responsivity. Then

```math
U_\mathrm{RF} = G\,H(f)\,\bigl(i_+ - i_- + i_\mathrm{amp}\bigr), \qquad
U_{\mathrm{MON}\pm} = G_\mathrm{mon}\,H_\mathrm{mon}(f)\,\bigl(i_\pm + i_{\mathrm{mon}}\bigr),
```

each through one pole (the gain's bandwidth; 1 MHz for the monitors), the monitors with their own
noise $i_\mathrm{mon}$ (`monitor_noise` rms over the monitor's noise bandwidth). The outputs run into
their rails at ±swing with a 16th-power knee, $x \to x/(1 + (x/U_\mathrm{swing})^{16})^{1/16}$:
linear to 0.03 % up to 60 % of the swing. An instrument with a 50 Ω input sees
$`U\,R_\mathrm{in}/(R_\mathrm{in} + R_\mathrm{out})`$, half for RF OUTPUT. The shot noises of the
two diodes add in power while their mean currents subtract; a path difference between the inputs
needs no extra model, since each path keeps its own delay.

**Single-photon detector** (`detect` returns a boolean per bin). The mean photon number in a bin is
$`\bar n = \sum_\lambda k(\lambda)\,|E_\lambda|^2\,\Delta t / h\nu`$, with $k(\lambda)$ the preset's
spectral efficiency curve relative to its reference wavelength (1 without a curve). Each bin clicks
with

```math
p = 1 - (1 - p_\mathrm{dark})\,e^{-\eta\bar n}, \qquad p_\mathrm{dark} = 1 - e^{-R_\mathrm{dark}\Delta t}
```

independently, which is exact for coherent light: its photon number is Poissonian. Dead time then
removes every click within $\lceil t_d/\Delta t\rceil$ bins of the last kept one (non-paralyzable).

`click_offsets` then gives each kept click its time from the center of its bin. With one sample per
bin the light's place in the bin is unknown, and the click stays at the center. With $m$ sub-bins
of rates $r_j = \eta\bar n_j + R_\mathrm{dark}\Delta t/m$, the click is the first detection of a
Poisson process with those rates, given that the bin has one: for a uniform $u$, the time at which
the accumulated rate reaches $-\ln\bigl(1 - u\,(1 - e^{-\sum_j r_j})\bigr)$. Dim light is stamped
in proportion to its intensity, bright light at its leading edge. The `timing_jitter`, a Gaussian of
σ = FWHM/2.355, adds to either. These draws come from a random stream split off the run's
(`units.side_stream`), so the click record is the same with or without them.

For an oscilloscope or a spectrum analyzer, `waveform()` turns the clicks into 1 V pulses at those
times, `pulse_width` long (5 ns by default, 10 ns in the PDM-IR and SPCM-AQRH presets), with the
output's `rise_time` on both edges. A pulse starts in the middle of its click's time bin, moved by
its jitter rounded to whole bins. It fills whole bins, and the bin after them holds what is left of
the width as a fraction of 1 V: the pulse keeps its width and its area on any grid. Unless the width
is a whole number of bins, the nulls of the pulse's spectrum, at multiples of 1/`pulse_width`, are
deep but not complete.

**Time bins of its own.** On these two instruments a single-photon detector is simulated in equal
time bins over the whole record, and `detect()` draws every click. You set how long they are: with
`time_bin` on the scope or the analyzer, 1 ns by default. Fast time bases use shorter ones, as the
front end needs them ($`1/6f_\mathrm{BW}`$, as long as that makes no more than 200 000 per record),
and so do high stop frequencies ($`1/(10.24\,f_\mathrm{stop})`$, 0.98 ns for 100 MHz). Other
detectors on the same scope keep the bins of section 5, and see the same light.

What the length of a bin decides:

- **A bin holds one click at most, and a click blinds whole bins.** Counted from the click, the dead
  time is therefore up to half a bin too short or too long on average. A saturated detector with a
  dead time of 22 ns clicks 2 % too often in 1 ns bins, and 0.2 % in 0.1 ns bins.
- **The light in a bin is averaged,** and a modulator's drive or the beat of two lasers is taken at
  its center. A pattern needs bins of half a symbol or shorter. For a 1 GBd pattern behind a
  delay-line interferometer, sweeps in 1 ns bins read 4 % too low on average and scatter by 12 %. In
  0.5 ns bins they are right to 1 %.
- **The time that a sweep takes.** A million bins take about 0.4 s: 0.4 s per sweep at 100 µs/div,
  4 s at 1 ms/div. An edge trigger doubles that, since it searches as much signal again, and so does
  a photodiode on the same scope, since its light is computed along with the clicks'.

A record has 20 million bins at most (`CLICK_BINS`), about 8 s of work. One that lasts more than
20 ms, beyond 2 ms/div or below an RBW of 75 Hz, gets longer bins: 5 ns at 10 ms/div, 50 ns at
100 ms/div. Then clicks are lost where the light is bright or
fast: of 96 random benches at 100 ms/div, 22 were more than 5 % off, all but one too low, by up to
79 %. The report warns whenever the limit makes bins longer than you asked for, and whenever they
are longer than a click pulse or a quarter of the dead time (`report_warnings()`).

Long records are simulated in pieces of 100 000 bins (`PIECE`), so they take little memory, except
for an edge trigger on a slow time base: it keeps all bins of its search, up to some 300 MB. Dead
time, pulses and jitter run on from piece to piece (`ClickOutput`), and so do the front end and all
that moves on the bench (section 5). They also run on from stretch to stretch of a search for an
edge, and bins that two stretches share keep their clicks (`ClickOutput.go_on`). In the lab, all
sweeps together work for 50 ms per frame and go on in the next one, so the lab stays responsive
while a slow trace is on its way. If you change the bench meanwhile, the sweep starts again, for
other parts' settings only once: a protocol, which loads new patterns with every block, would
otherwise never let it finish. Such a trace may show the change halfway, as on a real scope. A
channel's scale and offset, which matter only at the end, never start it again.

**A detector of your own** works on every time base. A subclass whose `detect()` adds afterpulsing,
say, or whose `waveform()` draws another pulse is used as it is. Its `detect()` has to take the same
arguments, `blind` included, which carries the dead time from piece to piece. If its pulses last
longer than `pulse_width`, `reach` has to say how long. Whatever else it remembers from one click to
the next it has to keep itself between the calls, or it ends with a piece, every 100 µs in 1 ns bins.

**Power meter.** No time grid: it reads `Network.mean_powers` (section 8), weighted by its InGaAs
head's responsivity relative to the calibration wavelength. A power that had to be measured knows
its error (`power.error`).

## 7. Acquisition

Every instrument implements `acquire(net, rng)` and returns a result object with `summary()` (text)
and `to_json()` (what the lab draws). An acquisition always:

1. chooses a time grid from the instrument's settings,
2. calls `synthesize()` for the detectors on its inputs,
3. runs the detector models,
4. applies the instrument's own signal chain and measurements.

The scope and the analyzer also have `sweep(net, rng)`: the same work as a generator, which yields
between the pieces of a long record or the stretches of a search for an edge and returns the result.
`acquire()` runs it to its end, and the lab a little in every frame (section 6).

**When a record is taken.** The scope, the analyzer and the photon counter are `Recorder`s: a record
starts at the lab clock (`Setup.clock`) or, if that is later, where that instrument's last record
ended (`next_start()`, `recorded_until`). While it waits for a trigger it goes on at
`recorded_until`, however far the lab clock is ahead (`waiting_since`). Pulses, patterns, the
lasers' phases and the room are where they are at that time, so the records of one instrument follow
one another, and two instruments that look at the same moment see the same light. Each result says
when it was taken (`lab_time`, or `t0` for the counter). `Setup.rewind(t)` goes back to look again.
A drive of your own that does something only near t = 0 does it once, at lab time 0. An instrument
of your own becomes a `Recorder` by inheriting from it (`phoq.core`) and setting `recorded_until` at
the end of its `acquire()`.

**Random numbers.** A laser and a generator have one history (section 4), and an acquisition is a
window on it. Two instruments that record the same moment see the same phase and intensity noise.
Detectors still draw their noise and clicks for each acquisition. Only a single-photon detector's
dead time carries over, on the photon counter and the scope.

### Oscilloscope

- **Record.** A window of 10 divisions, $`W = 10\,s_\mathrm{div}`$. The sample rate is capped by the
  record memory, $f_s = \min(f_\mathrm{set}, N_\max/W)$, so $N = f_sW$ points (at least 100). At
  1 µs/div with 5 GS/s and 20 000 points: 2 GS/s, 20 000 points, 0.5 ns apart.
- **Analog signal.** Simulated $`k = \lceil 6\,f_\mathrm{BW}\Delta t\rceil`$ times finer than the
  sample interval, or that finely just before each sample only, where the whole record would take
  more than 200 000 bins (section 5). It starts early enough for the slowest detector and the front
  end to settle. Inputs are photodiode currents, single-photon-detector pulse trains, which have
  time bins of their own (section 6), or generator voltages.
- **Front end.** Two identical poles at $`1.554\,f_\mathrm{BW}`$, so the −3 dB point is the set
  bandwidth. `two_poles()` is exact for an input that holds one value in each bin, however wide the
  bins are. Running one pole twice would let 3 to 12 % too much noise through.
- **Sampling.** One bin per sample: point sampling with no anti-alias filter, so a signal above
  half the sample rate aliases, at its full swing, as on a real scope. A click pulse shorter than
  the sample interval is caught only when a sample falls on it.
- **ADC.** With `adc_bits` > 0, each sample is rounded to one of $2^\mathrm{bits}$ levels across the
  8 divisions about the channel's offset; off the screen it reads the end code
  (`ScopeResult.codes`). At 0 the samples are exact.
- **Trigger.** The trigger instant, $t = 0$, sits mid-screen at `h_position` 0 (`PRE_DIV` = 5
  divisions of pre-trigger). From `next_start()` on, the screen up to the trigger fills first, as on
  a real scope. *sync* then takes the next pulse of the laser feeding the inputs, at $k/f$. *edge*
  simulates twice the record and takes the first rising crossing of the level. Where the memory
  keeps fewer samples than the ADC takes, it looks at all that is simulated between them too, if the
  bins are equal: a click's bins always are, those of other inputs up to 3 µs/div at the default
  settings. The samples kept then sit where one falls on the crossing: they are picked anew from
  what is simulated or, where an input has only its samples, the record becomes a stretch of its
  own. With no crossing there it goes on: fresh signal from where the search stopped, twice as long
  each time, until the crossing comes or `EDGE_SEARCH` ($2^{18}$ simulated points: 12 to 26 µs of
  signal at the default settings, less at a higher bandwidth or sample rate) runs out, which leaves
  the sweep untriggered. *free* waits for nothing.
- **Waiting.** In Auto mode (`trigger_mode`) an untriggered sweep is drawn like any other. In Normal
  mode, and for a single shot (`arm()`, `single()`), the scope waits: sweep after sweep searches on
  from where the last one stopped, until one is triggered. `waiting_since` is the lab time at which
  the wait began, and all signal from there to `recorded_until` has been searched. `acquire()` goes
  from sweep to sweep for `net.timeout` seconds at most, then it raises a `TimeoutError`. The lab
  does it for as long as each frame allows (section 6). The detectors' dead times run on from sweep
  to sweep of a wait as they do from stretch to stretch (section 6). Generators and lasers run on by
  themselves, so the edge of a slow, free-running AWG comes when it is due.
- **H-pos.** `h_position` moves the record from the trigger instant, with *sync* and *edge*. With
  *edge*, every stretch searched is simulated as [before | searched | after], long enough to hold
  the record wherever `h_position` puts it, so the record belongs to the realization that triggered;
  that extra is left out of the search's count, and allowed up to another `EDGE_SEARCH` points.
  Further out, once the edge is found, the record is simulated as a stretch of its own from
  `h_position` − 5 div after it. The light is what it is at those lab times, but the detectors'
  noise and clicks are new.
- **Measurements.** Mean, extremes, peak-to-peak and RMS on every sample; frequency from hysteretic
  mid-level crossings, or from the FFT peak when the trace is coarsely sampled, if that peak makes
  two or more cycles in the record. A single pulse or edge reads none, as on a real scope; noise
  and data patterns that pass as clean read a value that jumps from sweep to sweep. Records over
  2 000 points go to the screen as a min/max envelope per column.

### Photon counter (time tagger)

- **Bins.** One bin per pulse: the bin rate is `bin_rate` or the repetition rate of the laser
  feeding its detectors. Bin $k$ is centered on pulse $k$; with `compensate_delay` the bins shift by
  the shortest delay from that laser, so bin $k$ holds pulse $k$ after the fiber.
- **Channel delays.** `chN_delay` is added to channel N's time stamps, like a tagger's input delay:
  a detector whose light arrives Δ before the others' lines up with them at +Δ. Channel N's bin $k$
  then holds the light that arrived at its bin time minus `chN_delay` (a grid offset in
  `synthesize`), and `compensate_delay` uses the earliest time stamp, path delay plus channel
  delay. All channels still read one phase walk, each at its own times.
- **Lab time.** Bins are numbered from the lab clock's zero, bin $k$ at $k$ over the bin rate, and
  `timestamps()` are lab times, less the delay that `compensate_delay` takes off. A record starts with
  the bin that `next_start()` falls in, and a protocol's block with the bin of the block's start. In
  `float64` such times are rounded to the nearest 15 ps after a day (section 5).
  `timestamps(ch, since=batch.t0)` counts from the batch's start instead: small numbers, whose
  rounding is negligible.
- **Sub-bins.** With `oversample` = $m$ the light is synthesized on $m$ sub-bins per bin and their
  photons are added before the click is drawn. A single bin averages each path's envelope over the
  whole bin, so two pulses that miss each other inside it (a delay-line interferometer set δ off)
  would still interfere fully; sub-bins of a quarter of the pulse width get their overlap right to
  2 %, at $m$ times the cost. With sub-bins a click's time stamp is also the place in the bin where
  its photon arrived (section 6): a histogram of the light in steps of a sub-bin.
- **Chunks.** Long records are synthesized in chunks of `chunk` bins (one million by default;
  `chunk` divided by $m$ with sub-bins). A detector that clicked near the end of a chunk stays dead
  into the next (`SinglePhotonDetector.detect(..., blind=)` and `blind_after()`), and into the next
  acquisition when that starts where this one ended. The generators, the lasers' phases and the room
  run on from chunk to chunk (section 5).

[photon-counter.md](photon-counter.md) walks through `acquire()` step by step and covers what a long
dead time does to the clicks: how many there are, how a saturated detector strobes a clock, and how
fine the tagger's bin must be.
- **Result.** A boolean click record per channel; `timestamps`, `events`, `counts`, `rates` and
  `coincidences` are derived from it. For a channel whose detector has `timing_jitter` or whose
  bins are split into sub-bins, `fine` holds each click's time from the center of its bin, and
  `timestamps` and `events` add it; otherwise a click is stamped at its bin's center.
  `coincidences` count the bins in which both channels clicked.

### RF spectrum analyzer

An FFT analyzer: for stationary signals it estimates the same thing as a swept one, the power in the
resolution bandwidth against frequency, in dBm into its input impedance.

- **Sample rate and record.** $`f_s = 2.56\,f_\mathrm{stop}`$. A periodic Hann window has an
  equivalent noise bandwidth of $1.5 f_s/N$, so the record is $N = 1.5 f_s/\mathrm{RBW}$ samples
  ($1.5/\mathrm{RBW}$ seconds), and the RBW is a noise bandwidth.
- **Averaging.** The video bandwidth sets $`K = 0.475\,\mathrm{RBW}/\mathrm{VBW} + 0.62`$ records
  (rounded, `vbw_records()`), overlapped by half (Welch) and power-averaged per sweep. A one-pole
  video filter on the power scale, after a Gaussian RBW filter, averages about
  $`(\sqrt2/\pi)\,\mathrm{RBW}/\mathrm{VBW} + 2/\pi`$ independent readings of noise, and $K$ Hann
  records at 50 % overlap count as $(18/19)K + 0.05$ of them, so the trace scatters as a swept
  analyzer's does at that VBW. An analyzer with its video filter on the log scale scatters 15–20 %
  more (0.75 dB against 0.64 dB at RBW/VBW = 100) and reads noise 2.5 dB low; phoq has no such
  mode. Auto VBW is the RBW: one record. A sweep is capped at 4 million samples: fewer records (a
  wider VBW, the *VBW used*) first, then a coarser RBW.
- **Signal.** Simulated at $4f_s$, then low-passed and decimated by a polyphase FIR (`resample_poly`).
  A single-photon detector is simulated in bins of `time_bin` at most (section 6), averaged to
  $4f_s$.
  Unlike the scope's point sampling, a signal above the span does not fold into it. A photodiode's
  current becomes a voltage across the input impedance; the input is AC-coupled, so the mean is
  removed.
- **Instrument noise.** White noise at the displayed average noise level (`noise_floor`, dBm/Hz) is
  added at the input; the photodiode's shot and thermal noise come from its own model. The input
  attenuation (`input_attenuation()`) adds to that level dB for dB and leaves signals in place. It
  is set by hand, or with `auto_attenuation` it is the least of 0, 10, … 70 dB that keeps a tone at
  the reference level, converted to dBm, at or below `max_mixer_level` at the first mixer.
- **Spectrum.** Each record is zero-padded 4× (a tone's level is right wherever it falls between
  bins) and scaled as $P_k = 2|X_k|^2/(R_\mathrm{in}(\sum w_n)^2)$: a sine of amplitude $A$ reads
  $A^2/2R_\mathrm{in}$ whatever the RBW, and white noise reads its density times the RBW.
- **Display.** `points` frequencies from start to stop. Each display point takes the FFT bins in its
  bucket through the detector: *peak* (tones), *RMS* (noise) or *sample*. *RMS* is the power mean
  over the bins in the bucket and the $K$ records; a bucket too narrow to hold a bin keeps the
  interpolated value, as *sample* does. The trace mode (*write*, *average*, *max hold*) combines
  sweeps. *average* is the mean of the sweeps so far until `sweep_count` of them are in; from then
  on each new sweep weighs 1/`sweep_count` and the sweep counter stays at the count.
  `Runner.sweep()` clears the trace at each step, so each reading holds that value alone.
- **Results and fits.** `SpectrumResult` keeps the display trace and the full-resolution bins
  (`psd()`): peak, median level, $N$ dB widths, integrated power, a Lorentzian fit, and
  `fit_self_homodyne(tau_d)` for a delayed self-homodyne at any delay. `SpectrumResult.average()`
  and `Runner.average_spectrum()` combine sweeps, e.g. over an interferometer's bias phase; the
  latter clears the trace before each one, so a running trace does not weigh the first ones more.
- **Cost.** About $4 \times N(K+1)/2$ simulated samples per sweep, times the number of paths: a
  narrow RBW over a wide span is slow, as on a real analyzer.

## 8. Mean powers: `mean_powers()` and `report()`

The lab needs every detector's mean power, the light flow in every cord and the warnings 15 times a
second. `Network.mean_powers(detector)` gives the time-averaged power per wavelength, in one of two
ways.

**Undriven light of phoq's own lasers has a formula.** It follows from the paths:

```math
\bar P = P_\mathrm{laser}\Big[\sum_j |a_j|^2 + 2\sum_{j \lt k}\mathrm{Re}\big(a_j a_k^{*}\,\gamma(\tau_j - \tau_k)\big)\Big]
```

summed over the paths of each laser to each input (different lasers add in power, and so does the
light on a balanced detector's two inputs), with the mutual coherence, a complex number
(`coherence()`)

```math
\gamma(\tau) = e^{-\pi\Delta\nu|\tau|}\;e^{-2\pi i\,\delta f\,\tau}\;O(\tau), \qquad O(\tau) = \frac{\big\langle\sqrt{P(t)\,P(t-\tau)}\,\big\rangle}{P_\mathrm{laser}} .
```

The linewidth $\Delta\nu$ fades the fringe. An offset $\delta f$ of the laser's frequency (`detuning`)
moves it, by one full fringe per $1/\tau$. The overlap $O$ (`Laser.overlap`) is what the envelope keeps
when it meets itself $\tau$ later, with the period $T = 1/f$:

| Mode | $O(\tau)$ |
| --- | --- |
| `cw` | 1 |
| `ook` | the share of an on-window that falls on on-windows, before and after: $`[\max(0, d - x) + \max(0, d - 1 + x)]/d`$, with $d$ the duty cycle and $x$ the delay in periods, less the whole ones |
| `pulsed` | $e^{-r^2/8\sigma^2}$, with $r$ the delay from the nearest pulse. Pulses that reach their neighbors ($\sigma$ above $T/20$) take the autocorrelation of one period of $\sqrt P$, by FFT |
| `pulsed`, phase-randomized | the same with $r = \tau$: a pulse interferes with itself only, so nothing is left a period away |
| `sine` | the autocorrelation by FFT. Half a period out it is 0.81 at a modulation depth of 0.8, and $2/\pi = 0.64$ at 1 |

On an unbalanced Mach–Zehnder it agrees
with the time average of synthesized fields: 0.1085 mW against 0.1091 ± 0.0016 mW with a 300 m arm
($\gamma = 0.63$ at 100 kHz), and 0.268 against 0.274 ± 0.003 mW with 3 km ($\gamma = 0.01$). On 600
random benches of two unbalanced interferometers in a row, with any mode and offsets up to 5 GHz, it
agrees to $10^{-4}$ of the laser's power.

**All other light is measured**, as a power meter does it: $|E|^2$ of the light that arrives, averaged
over the bench's *averaging time* (`Setup.averaging_time`, 100 ms). That is light behind a driven
modulator, and light of a laser of your own. The `Averager` takes the field from `synthesize()`, as the
scope does, and knows nothing of lasers, modulators, pulses or patterns.

- **Short looks.** It looks at the light once in every *time bin* (`Setup.time_bin`, 1 µs), for 0.9 ps
  (`LOOK`) and at a random moment. The mean over random moments is right however fast the light
  changes, so a bin need not resolve it. Averaging the light over its bins, as the instruments do,
  would need bins that do: a 1 GHz drive meets every bin of 1 ns at the same phase, and a square wave
  that lets 190 µW through would read 380 µW, without a sign.
- **The error.** The looks come in stretches, and how much these differ gives the standard deviation
  of their mean: "515 ± 3 fW". It falls with the square root of the number of looks that meet light.
  The default 100 000 looks read steady light and GHz pulses to about 1 %, but 50 ps pulses at 1 MHz
  only to 30 %. The error is at least what one look at all the light sent there would add. As with
  counts, seeing nothing does not mean that there is nothing: flashes that no look has met read
  "0 ± 871 µW", not zero.
- **Slow changes.** The looks begin at the lab clock and go on through the averaging time, and so
  does a moving room. What is slower than the averaging time shows as it is now, as on a real meter.
  A free-running generator with a frequency error of 0 stands still, so the meter reads the power at
  that one place of its signal. With an error it drifts through, and the meter reads the mean.
- **Kept until something changes.** The bench keeps the mean, and any change starts it again. The
  random moments are the same every time, so a sweep gives a smooth curve, whose points share one
  error. In the lab a frame looks for 10 ms (`LOOKING`) and goes on where the last one stopped. The
  read-outs say how much light the mean covers so far.

On 500 random benches of one or two interferometers, with any mode and waveform, and with modulators
before the interferometers and inside them, 918 readings were compared with a calculation that shares
no code with the fields. They scatter about it by 0.99 times the error they claim.

`mean_powers(detector, port)` counts only the light that arrives at one input.
`report(setup, net)` builds on it:

- **Per detector:** incident power; photodiode current and status (linear, saturated, blind at this
  λ); a balanced detector's power at each input, RF OUTPUT (high impedance and into 50 Ω), both
  monitors, the balance $(P_+ - P_-)/(P_+ + P_-)$ and its status; a single-photon detector's photons per pulse, PDE at each wavelength, click probability and
  expected rate.
- **Per laser:** the back-reflection it sees and its strongest source.
- **Per cord and open end:** the light flow, and what each open end emits.
- **Warnings:** too much light on a single-photon detector; a balanced detector's RF OUTPUT or
  monitor driven past its swing, or set to a gain it does not offer; absolute maximum ratings from
  presets (optical input, per photodiode for a balanced detector, bias voltage, RF drive, photons
  per pulse); light entering an isolator's output outside its preset's isolation curve; a loaded
  pattern missing; open connectors emitting more than 1 µW; an open connector whose reflections
  reach a detector within −70 dB of its direct light (`STRAY_WARN`); angled connectors mated to flat
  ones; a free-running generator whose clock never drifts against another one on the bench.

## 9. Conventions

- SI units throughout. Fields in √W, so $|E|^2$ is power. Powers in the API as `power_dbm`,
  losses as `*_db`.
- One-sided power spectral densities (W/Hz into the analyzer's input impedance).
- Beam splitter: real bar, $+i$ cross amplitude. Fiber: $e^{-i2\pi n_\mathrm{eff}L/\lambda}$ phase,
  $n_gL/c$ delay.
- Time: a generator's pattern symbol $k$ and a laser's pulse $k$ are centered on $t = k/f$; the
  photon counter's bin $k$ is centered on pulse $k$.
- Randomness: lasers and generators take theirs from their `history` (section 4), detectors from the
  one `numpy.random.Generator` of a runner or session. `Setup(seed=…)` fixes both and makes a run
  repeatable.

## 10. Current limitations

**Light and fiber**

- Scalar fields: no polarization, so no polarization drift, no polarization-dependent loss and no
  need for polarization controllers; interferometers have perfect polarization overlap.
- No chromatic dispersion: fiber adds loss, phase and a group delay, but pulses do not broaden.
- No nonlinearity (self-phase modulation, Brillouin, Raman) and no Rayleigh backscattering.
- Fiber phase moves only with the room's temperature, which a `RoomTemperatureController` sets:
  there is no acoustic phase drift, and without a controller an interferometer's bias phase never
  wanders (the delayed self-homodyne needs an explicit phase step for that reason). The room
  reaches every part at once, with no thermal lag, and a path sees it at the time its light is
  detected, not while the light crosses the fiber.
- Couplers, attenuators and modulators are wavelength-independent, and so is an isolator's insertion
  loss; only fiber loss, detector responsivity, single-photon-detector efficiency and, with a
  preset's curve, an isolator's isolation depend on λ.
- At most two reflections per path: one Fabry–Pérot pass, no third reflection and no resummed
  cavity; doubly reflected paths below −90 dB are dropped. Light returning into a laser is reported
  but does not affect it (an internal isolator is assumed).
- Path enumeration: the number of paths grows with every interferometer in series, and loops (fiber
  rings, recirculating delay lines) are cut at 40 hops and −180 dB. That cut also drops paths
  weaker than −180 dB, e.g. a second 500 km spool.
- No optical amplifiers, frequency shifters (AOM) or optical filters.

**Sources**

- Coherent states only: no single-photon or entangled-pair sources, no Fock-state statistics, no
  Hong–Ou–Mandel interference.
- Laser phase noise is white frequency noise only: no 1/f (flicker) frequency noise, no chirp, no
  wavelength drift. Its intensity noise is white too: no relaxation-oscillation peak, no excess
  low-frequency (pump) noise, and no coupling between intensity and phase noise (linewidth
  enhancement).
- Pulses are Gaussian; no pulse shape from a datasheet.

**Modulators and electronics**

- Modulators respond instantly to the electrode voltage: no RF bandwidth or electrode capacitance,
  no bias drift or bias controller, no chirp, Vπ independent of wavelength and frequency. The IQ
  modulator's outer splitter and combiner are exactly 50:50, with no crosstalk between its RF
  inputs and no internal monitor photodiodes.
- Generators have no output impedance. Their `rise_time` is an error-function step on every edge and
  their `jitter` an independent Gaussian time error per edge: no overshoot or ringing, no
  data-dependent or periodic jitter, no amplitude noise. Both are 0 by default, and only patterns,
  square waves and pulses have edges to shape.

**Detectors**

- Photodiode: one pole, Gaussian approximation of shot noise (fine except at a few photons per
  sample), no avalanche gain or excess noise, no 1/f (flicker) noise, no ringing or impulse
  undershoot.
- Balanced photodetector: the CMRR is a flat responsivity mismatch, so it does not fall toward the
  bandwidth as a real unit's does, and attenuating INPUT+ by the mismatch would trim it out at every
  frequency; one pole per output; no AC-coupled versions, amplifier offset or warm-up drift; no
  spot size or power density on the diodes. Its steady-state report checks the swing on the mean
  output only: a beat or modulation that clips shows in the time domain.
- Single-photon detector: the `timing_jitter` is a Gaussian, without the exponential tail of a
  SPAD's response, and 0 by default; no afterpulsing, no gating or twilight events. Dead time is
  non-paralyzable. It carries across the photon counter's chunks and the stretches of a scope's
  search, and into the next acquisition when that continues the record, so it may be longer than a
  chunk. The output pulse is 1 V high, whatever the module's NIM or TTL level, and a rectangle whose
  two edges share one `rise_time`. On the scope and the analyzer its clicks are as good as their
  time bins are short (section 6). Beyond 2 ms/div, or below an RBW of 75 Hz, the limit of 20
  million bins makes them longer, and the report warns that clicks may be missing. A record that
  does not go on where the last one ended starts with the detector live: in the lab every sweep,
  except while a scope waits for its trigger. That is wrong for a saturated one. Behind 10 MHz
  pulses, each of which makes it click, and with a dead time of 10 µs, a free-running scope at
  20 ns/div shows a click on 74 % of its sweeps instead of 2 %. With *sync* it shows none, because
  the detector clicks just before each record.

**Instruments**

- Oscilloscope: the ADC quantizes ideally (no non-linearity or interleaving errors); no trigger
  jitter or holdoff, equivalent-time sampling or probe loading. Where light and generator voltages
  are simulated only next to the samples kept (section 5), a pulse shorter than the sample interval
  triggers only if a sample falls on it, in Normal mode too. The report says so when a search finds
  nothing. A real scope samples each moment once, but where two stretches of a search overlap, the
  noise of a photodiode or a balanced detector is drawn anew. Of the sweeps that noise triggers, up
  to 5 % then show an edge that the search passed over, and up to 16 % with the trigger at the right
  edge of the screen. An edge-triggered record that `h_position` puts more than `EDGE_SEARCH` points
  from its edge is a stretch of its own: the light runs on, but its noise and its clicks are new. On
  slow time bases (section 5), light that changes faster than an output can follow is not averaged
  in full: a wide bin reads a beat's phase and a modulator's drive at its center only. An output
  much slower than the light then shows too much ripple. With samples 500 ns apart, a balanced
  detector's 1 MHz monitor shows a 20 MHz beat as 27 % of its level instead of 4 %, and a 1 GBd
  pattern as 26 % instead of 6 %. The power of a pulsed, sine or OOK laser is averaged exactly, and
  a faster time base resolves everything. Single-photon detectors have short bins throughout
  (section 6). Because light and voltages hold one value in each bin, signals near the bandwidth
  read a little low. With 10 bins per $`1/f_\mathrm{BW}`$, as up to 400 ns/div at the default
  settings, a sine at $`f_\mathrm{BW}`$ is 0.1 to 0.3 dB short of its right size. With 6, the
  fewest, it is 0.2 to 0.6 dB. A detector's noise RMS is up to 1 % too high or 4 % too low. Both are
  worst behind a photodiode much faster than the scope.
- Photon counter: one bin per pulse and no tagger dead time. Each bin averages the light, so two
  pulses inside one bin interfere as if they overlapped, unless `oversample` splits the bin into
  sub-bins shorter than the pulses (a quarter of the width: the overlap is right to 2 %). Channel
  delays are set by hand (`examples/dli_for_cow.py` computes its 9.8 ns from the traced paths); there
  is no arrival-time histogram to read them from.
- Spectrum analyzer: FFT method on the power scale only (no log-scale video filter, swept-filter
  artifacts, spurs or local-oscillator phase noise), a white noise floor, and an input attenuator
  that sets only that floor: no mixer compression or overload, so a signal above the reference level
  still reads right. The lab window shows a plain Lorentzian half width, which assumes a delay much
  longer than the coherence time; the short-delay fit runs from Python.

**Time and statistics**

- Detectors draw their noise and clicks anew for every acquisition. So two instruments on one
  detector see the same light at the same moment, but other noise and other clicks.
- A mean power that has a formula (section 8) takes the room as it is at the lab clock. In a room
  that moves an interferometer by a fringe within the averaging time, a real power meter reads the
  mean.
- The time grid's cost is samples × paths. Long records with many paths, or a narrow RBW over a wide
  span, are slow. On a slow time base the scope takes about 0.1 s per sweep for a photodiode at the
  default 20 000 points, 0.4 s for all three outputs of a balanced detector, and ten times as long
  at 200 000 points. A single-photon detector takes 0.4 s per million time bins (section 6): 4 s at
  1 ms/div and about 8 s, the most, from 2 ms/div on. The analyzer widens the VBW (fewer
  records) and then coarsens the RBW to stay under 4 million samples per sweep.
- Mean powers that have no formula come from short looks at the light (section 8), where a real
  power meter collects all of it. Light that comes in moments rarer than about one look in 10 000
  reads with a large error. If such flashes sit on steady light of the same wavelength, the looks may
  miss them without a sign: half of a laser's light in 1 ns flashes every 5 ms reads as if it were not
  there. More looks take longer in proportion: for the default 100 000 a script waits 0.1 s behind a
  modulator or an interferometer, and 1.4 s on a bench with 32 paths.
- A drive or light source of your own that works a value out from the sample before, such as a filter,
  reads wrong on the power meter, and nothing shows it (section 1).
