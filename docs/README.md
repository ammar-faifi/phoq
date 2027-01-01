# phoq documentation

How phoq works and how to drive it, beyond the [main README](../README.md)'s quick start:
the concepts and components, fiber connectors, the command line, analysis scripts, the
parties framework, the physics model, the theory of the modulators, delay lines, balanced
detection and instruments, the server API and the release process. The models' checks against
the literature are in the main README, under
[Checked against the literature](../README.md#checked-against-the-literature). Four documents
in this directory go deeper:

- [engine.md](engine.md): how the engine computes, from tracing and field synthesis to the
  detectors and each instrument's acquisition, and what it leaves out.
- [photon-counter.md](photon-counter.md): the time tagger's acquisition, detector dead time
  across records, and what long dead times do to the clicks.
- [tutorial-laser-noise.md](tutorial-laser-noise.md): laser noise measured by hand in the 3D
  lab, with no Python.
- [tutorial-spad-spectrum.md](tutorial-spad-spectrum.md): a SPAD's clicks on the spectrum
  analyzer, read by hand in the 3D lab, with no Python.

Part presets are documented in [src/phoq/presets/README.md](../src/phoq/presets/README.md),
and the examples, the QKD protocols among them, in [examples/README.md](../examples/README.md).

## Concepts

| | |
| --- | --- |
| **Component** | A piece of equipment. Settings are `Param` class attributes, so `laser.wavelength = 1310e-9` is validated against the type, range and choices, and is observable. |
| **Port** | `laser.out`, `pd.inp`, `pd.rf`, … Each is `optical` or `electrical`. |
| **Setup** | Owns named components and port connections. `add(part)`, or `setup << part`, puts a part on it. `connect(a, b)`, or `a >> b`, joins two ports (see [Wiring](#wiring)). Two bulkhead optical ports automatically get a 1 m `Fiber` patch cord between them. `chain(...)` wires items one after another. |
| **Runner** | `setup.run()` acquires every instrument, and repeats with a seed. `Runner(setup)` goes on in time from one acquisition to the next (see [The lab clock](#the-lab-clock)); its `sweep(comp, "param", values, measure)` sweeps a parameter. |
| **Instruments** | `Oscilloscope` (traces + measurements; selectable analog `bandwidth`, `sample_rate` and record memory `max_points`; `Runner.single(osc)` waits for the first trigger and holds that sweep), `PhotonCounter` (click record per pulse), `PowerMeter`. |

Units are SI throughout: meters, seconds, hertz and watts. Powers use `power_dbm` and losses `*_db`.

### Components

| Category | Classes |
| --- | --- |
| Sources | `Laser` (CW / pulsed / sine / OOK, linewidth, detuning, relative intensity noise, per-pulse phase randomization) |
| Fiber | `Fiber` (patch cord), `FiberSpool` |
| Passive | `Attenuator`, `Coupler` (2×2 fused fiber coupler; `BeamSplitter` is its deprecated old name), `PhaseShifter`, `Isolator` (one-way; with a preset's curve its isolation depends on the wavelength), `MatingSleeve` (FC–FC adapter joining two cords), `FiberTerminator` (cap for an unused port: plugs straight in, absorbs), `OpticalDelayLine` (variable free-space delay: dial, carrier phase, Gaussian-beam coupling loss) |
| Modulators | `PhaseModulator` (φ = π·V/Vπ), `IntensityModulator` (Mach–Zehnder, extinction) — voltage comes only through their `rf` and `bias` inputs; `IQModulator` (dual-parallel MZM: `rf_i`, `rf_q` and three DC biases, `bias_i`, `bias_q`, `bias_p`); `OpticalSwitch` (2×2, bar below the threshold voltage on `ctrl`, cross above: a pattern routes pulse by pulse) |
| Detectors | `Photodiode`, `BalancedPhotodetector` (two FC inputs whose photocurrents subtract before a switchable-gain amplifier: RF OUTPUT, and a MONITOR output per diode), `SinglePhotonDetector`, `PowerMeter` |
| Instruments | `Oscilloscope` (with an optional ADC resolution, `adc_bits`), `SpectrumAnalyzer` (RF spectrum in dBm: RBW, averaging, detectors, trace average and max hold, Lorentzian and short-delay linewidth fits), `PhotonCounter` (time tagger: per-channel input delays, sub-bins for pulses shorter than a bin), `ArbitraryWaveformGenerator` (2 outputs: dc / sine / square / pulse / triangle / ramp / loaded pattern; `FunctionGenerator` is its deprecated old name), `DCPowerSupply` (2 outputs, ±30 V), `RoomTemperatureController` (the room's temperature, which every part sits at; one per setup, with a BNC modulation input an AWG drives) |

Run `phoq catalog` for every port and parameter.

### Wiring

`setup.connect(a, b)` joins two ports. `a >> b` is short for it, and a line of arrows reads like a
drawing of the path:

```python
laser = setup << Laser("LD-1")              # puts a part on the setup, as setup.add() does
laser >> im >> spool >> pd >> scope.ch1     # the light, then the photocurrent
psu.ch1 >> im.bias
im.rf << awg.ch1                            # the same as awg.ch1 >> im.rf

bs_in.b1 >> 0.5 >> ps >> 0.5 >> bs_out.a1   # an interferometer: one line per arm,
bs_in.b2 >> 1.0 >> odl >> 2.0 >> bs_out.a2  # with the lengths of its cords in meters
```

Both ways of wiring give the same bench. The rules of the arrows:

- **Nothing is picked for you.** A part stands for its only port that fits. On a coupler, a switch
  or an oscilloscope several do, so the arrow raises an error that lists them; write
  `bs.b1 >> pd`. Light goes through a part with two fiber ends from `p1` to `p2`; the other way
  round, name them: `laser >> spool.p2`, then `spool.p1 >> pd`.
- **A number is a cord's length** in meters. The cord's ends match the two ports, as with
  `connect(a, b, length=0.5)`, and without a number it is 1 m long. `>> Fiber(length=0.5) >>`
  plugs in that very cord instead, with FC/UPC ends unless it says otherwise.
- **An arrow points along the light or the signal**, so `scope.ch1 >> pd.rf` raises an error.
  `connect()` takes its two ports in either order, for an isolator mounted backward, say.
- **One of the two parts has to be on the setup.** A new one joins it:
  `laser >> Attenuator() >> pd`.

`setup <<` hands back what you give it. So a line can start with a new part or with one of its
ports, `setup << DCPowerSupply().ch1 >> im.bias`, and a tuple adds several parts at once:
`bs1, bs2 = setup << (Coupler("BS-1"), Coupler("BS-2"))`. Between two parts `<<` still connects, so
`setup << a << b` puts `a` on the setup and plugs `b` into it.

An arrow returns the part it arrives at, from which the line goes on; `connect()` returns the cord
it puts in. Ports also go by name, `tagger["ch2"]` or `setup["BS-1.b1"]`, and `laser in setup` says
whether a part is on the bench. An editor that checks with Pyright may mark a line of arrows as an
unused expression; `reportUnusedExpression = false` under `[tool.pyright]` in `pyproject.toml`
turns that off.

### Fiber connectors

Every fiber port has a connector type, following the usual color code: **FC/UPC blue**, **FC/APC
green**, and FC/PC (the older flat polish, as many datasheets still list it) blue too. A part's
`connector` sets all its fiber ports; a `Fiber` patch cord has `connector_a` and `connector_b`, so
a cord with one of each is a hybrid cord. `setup.connect()` between two bulkheads picks the cord a
lab would take, with ends that match the two ports. In the 3D lab connector housings and boots,
and the collar of every bulkhead, show the color. While you carry a connector, free ports where
it would make an angled-to-flat mating light up amber instead of cyan.

| Mated pair | Loss | Reflected back |
| --- | --- | --- |
| FC/UPC ↔ FC/UPC | 0.3 dB | −50 dB |
| FC/APC ↔ FC/APC | 0.3 dB | −60 dB |
| FC/PC ↔ FC/PC or FC/UPC | 0.3 dB | −40 dB (the worse face) |
| FC/APC ↔ FC/PC or FC/UPC | ≈ 5 dB, assumed | 3.6 % (−14.4 dB) into the flat side, −60 dB into the angled side |
| open FC/UPC or FC/PC end (a cord's or a part's) | — | 3.6 % back into the fiber |
| open FC/APC end | — | −60 dB |

The matching-pair values are typical specifications (`phoq.units.RETURN_LOSS_DB`,
`CONNECTOR_LOSS_DB`). An angled face against a flat one fits mechanically in an FC adaptor but
leaves an air gap. The flat face then reflects the full glass–air Fresnel 3.6 % straight back,
and the loss (`MISMATCH_LOSS_DB`) depends on the ferrule geometry. The 5 dB is an assumed value
to replace with your own measurement; the lab warns about any such mating whatever the number.

Reflections are traced, up to two per path: the inspector of every laser shows the setup's return
loss as the laser sees it and names the strongest reflection, e.g. `open FC/UPC end FIB-3.b
(−15.0 dB)`. Light reflected into a detector through a coupler, as in a reflectometer, is counted
like any other path, and interferes with it. A second reflection sends light on again, a double
bounce. These are kept above −90 dB, so two matching pairs (−100 dB) never count, but an open flat
end or an air gap does. Any unmated connector is open, a part's port as much as a cord's end: a
coupler's spare input left open reflects 3.6 %, and the report warns when what it reflects reaches
a detector within −70 dB of the direct light.

**Terminators.** A `FiberTerminator` caps an unused port. It plugs straight in, with no cord
(`setup.terminate(port)` adds one of the port's own type; `setup.terminate_spares()`, or **Cap spare
ports** in the lab's setup overview, caps every unused port of the couplers and other parts at once), and absorbs
the light it takes, so its only reflection is that of the mated pair: −60 dB for an FC/APC cap on
an FC/APC port. A green cap
on a blue port is an air gap, with the 3.6 % and the warning of any APC↔UPC pair. Cap the vacuum
input of a homodyne and the spare outputs of couplers. Left open, the vacuum input of
`examples/laser_noise.py` adds 5.2 dB of noise above the shot noise at 1.1 mA: LO light reflected
at a coupler-output mating leaves by it, comes back 10 ns late, and turns the laser's 100 kHz of
phase noise into intensity noise.

**Mating sleeves.** A `MatingSleeve` is an FC–FC adapter: plug a cord into each side and the two
cords' connectors mate inside it as one pair, with the loss and reflection of their two types. It
has no polish of its own, so a FC/APC cord meeting a FC/UPC one in a sleeve gets the same warning
as anywhere else. With one side empty, the other cord's end is an open connector. Cords plug
straight into a sleeve; between a sleeve and a part's bulkhead, or between two sleeves,
`connect()` inserts a cord, since two female sides cannot mate. Cascading cords shows what every
connection costs:

```bash
phoq run examples/connector_cascade.py
```

```
                                       matings   at the PD   current back to LD  strongest reflection
1 cord                                       2   -0.60 dBm    827 µA   -47.3 dB  LD-1.out (FC/UPC) ↔ FIB-1.a (FC/UPC) (-50.0 dB)
4 cords, 3 sleeves                           5   -1.50 dBm    672 µA   -44.1 dB  LD-1.out (FC/UPC) ↔ FIB-1.a (FC/UPC) (-50.0 dB)
8 cords, 7 sleeves                           9   -2.70 dBm    510 µA   -42.6 dB  LD-1.out (FC/UPC) ↔ FIB-1.a (FC/UPC) (-50.0 dB)
4 FC/APC cords, APC laser and PD             5   -1.50 dBm    672 µA   -54.1 dB  LD-1.out (FC/APC) ↔ FIB-1.a (FC/APC) (-60.0 dB)
4 cords, one FC/APC among FC/UPC             5  -10.91 dBm   77.1 µA   -15.6 dB  FIB-2.b (FC/UPC) ↔ FIB-3.a (FC/APC) in SLV-2 (-15.6 dB)
APC laser → UPC PD, last cord hybrid         4   -1.20 dBm    721 µA   -50.3 dB  FIB-3.b (FC/UPC) ↔ PD-1.inp (FC/UPC) (-51.8 dB)
4 cords, last end unplugged                  4           —      1 nA   -16.8 dB  open FC/UPC end FIB-4.b (-16.8 dB)
```

Each mating costs 0.3 dB on the way out and returns its reflection through all the matings
before it, so the back-reflection grows more slowly than the loss. FC/APC buys 10 dB on every
reflection. One wrong cord costs two air gaps (2 × 5 dB) and a −15 dB reflection, the same as
an unplugged end. `phoq serve examples/connector_cascade.py` puts the bench on the table:
change a cord's connectors in the inspector, or pull a cord out of a sleeve, and watch the
photodiode current and the laser's back-reflection follow.

### Part presets

A preset sets a component up as a specific product, with every number traced to its datasheet,
as in `IntensityModulator("IM-1", preset="exail/mx-ln-10")`.
[src/phoq/presets/README.md](../src/phoq/presets/README.md) lists the shipped presets and
explains the file format and where phoq looks for your own.

### The lab clock

> Nothing in phoq moves by itself. Time is set by a higher authority, everything obeys, and everyone
> is where they should be.
>
> The laser shines because it is time. The room gets colder because it is time. Neither was asked,
> and neither knows. Stop the clock and the whole bench stops with it, mid-photon, without
> complaint. An hour later, nobody asks where it went.
>
> The instruments believe they are watching. They are only being shown, and only what time has got
> to.
>
> A real bench gets each moment once and wastes most of them. Here you may have them back. They will
> not have improved. Time does not take corrections.

The bench has one time, the lab time, and `setup.clock` [s] says what it is now. Every record is a
stretch of it. An instrument's next record starts at the lab clock or, if that is later, where its
last one ended, so its records follow one another. A scope that waits for its trigger searches on
from where it stopped, however far the clock has run on ([Triggering](#oscilloscope)). Which pulse
the laser sends at a time t, which symbol an AWG is at and how warm the room is depend on t alone.
So do a laser's phase and intensity noise and the place of a free-running AWG: the bench's seed
fixes them for all lab time. Two instruments that look at one moment see the same light. A
detector's noise and clicks are still drawn anew for every record. A result says when it was taken:
`lab_time` is the time of a scope's trigger or of the start of an analyzer's sweep, and `t0` that of
a tagger's first bin.

```python
runner = Runner(setup, seed=1)
runner.acquire("OSC-1")    # at 20 ns/div the first 200 ns
runner.acquire("OSC-1")    # what comes after them
setup.clock = 10.0
runner.acquire("OSC-1")    # ten seconds later
setup.rewind()             # and back to 0
```

Where the clock comes from:

| Run | Lab clock |
| --- | --- |
| A protocol (`phoq run --protocol …`, or `phoq serve --protocol …`) | the time taggers' stream: block k starts k blocks in (k × slots × bin time), so 100 blocks of 200 µs are 20 ms of lab time. With a block period (`--block-period`, `Experiment(block_period=…)`), block k starts k periods in instead, the dead time between records included |
| `phoq serve` without a protocol | the wall clock since the session started, read with every frame, at most 15 times a second: a drift plays out in real time, and an instrument whose record lasts 10 s takes one every 10 s |
| A script | whatever it sets `setup.clock` to; 0 until it does |

**Going back.** `setup.rewind(t)` goes back to the lab time t, 0 by default, to look at the same
stretch again. The clock reads t, every instrument's next record starts there, and a spectrum
analyzer's averaged trace starts anew. The light is the same again, and the detectors' noise and
clicks are new. It only goes back; `setup.clock = t` goes forward, and set to an earlier time it
takes the instruments back too. While a protocol runs, nobody can rewind.

**Seeds.** `Setup("bench", seed=7)` or `setup.seed = 7` fixes all that is random on the bench.
`setup.run()` rewinds to the lab clock before it starts, so with a seed it gives the same results
every time. Without a seed every run draws new noise. `run()` and `acquire()` of a `Runner` never
rewind, and the detectors' random numbers run on: to repeat a record, noise and all, rewind and take
a new `Runner` with the same seed. A seed given to `setup.run()`, a `Runner`, a protocol or
`phoq serve` takes the place of the bench's from then on. `setup.history_seed` says which one the
lasers and generators follow, also when phoq drew it.

The lab's top bar shows two times. The clock face stands for the **wall clock**: real time, the
computer's, since the session started. The flask stands for the **lab time**: what the lab clock
reads, the same for every part. Its tooltip says where it comes from (`setup.clock_source`), for
example `100 blocks × 50 ms block period`, `3 blocks × 10 µs, CNT-1's stream` or `wall clock`.
Without a protocol the two agree. In a protocol run they part: a block of 320 µs takes the lab half
a second or more, so the lab time falls far behind. The controller alone runs ahead of the lab
clock, by its time lapse, and its inspector shows this **room time**: at 10⁶×, 2.56 ms of lab time
are `00:42:40 · 1,000,000 × lab time`. The drive is read at the room time, `room.time` in Python.
`report()["room"]` has all of them: `clock`, `clock_source` and `time`.

Without a block period the clock steps by the longest record. A time tagger with a shorter one starts
with every block too, and leaves out the rest of it. A block period has to be a whole number of
records: an AWG's pattern repeats with every record, so a block that began in the middle of one would
meet the wrong symbols. Any other period is refused up front, with the two nearest that fit. If an
edit in the lab changes the record during the run so that the period no longer fits it, the clock
steps by the record instead, and `report()` warns. With `echo`, a run whose room an AWG drives ends
by printing the lab time at its last block, where it comes from, and the room time.

## Command line

```bash
phoq run examples/laser_noise.py --plot noise.png   # an example's analysis, headless
```

```bash
phoq serve examples/mpqkd                  # API + 3D visualizer, the parties as processes
```

```bash
phoq export examples/basic_link.json --format python
```

`phoq run` runs a script that has an `if __name__ == "__main__":` block as `python` would, so the
options after its name are the script's (`python examples/laser_noise.py` works too). A package
directory that defines `PARTIES`, such as `examples/mpqkd`, runs its protocol, each party as a
process, under `phoq run` and `phoq serve` alike, as `--protocol` does; with `--protocol`,
`--party` or `--analysis` the directory is just the setup. Any other setup, a `.py` that only
defines `setup` or `build()` or a saved `.json`, is acquired once and its measurements printed.
phoq's own options go before the file: `phoq run --plot traces.png examples/delay_line.py`
acquires that script's setup once and saves the scope traces.

`run`, `serve` and `export` accept a `.py` file that defines `setup` or `build()` (`setup` wins if
it has both), or a saved `.json`. While serving, every edit made in the browser sets the attribute on the Python
instance and is autosaved. The default target is `<script>.json` next to the script; change it
with `--save PATH`, or turn it off with `--no-save`. Serve that JSON to carry on, or choose
**Export → Python script** in the top bar to get the setup back as a script
(`setup.to_python()`). **Export → Image** saves the setup alone as a PNG for a figure (see
[src/phoq/web/README.md](../src/phoq/web/README.md)).

In the lab, settings are typed into number boxes, in the inspector and on the oscilloscope and
analyzer controls alike. Type a value with or without its unit or SI prefix and press Enter:
`6.25 MHz`, `6.25M` and `6.25e6` set the same frequency. A bare number is read in the unit shown
beside the box, and one with a power of ten in the setting's own SI unit, as Python takes it; `u`
stands for µ, and a phase in rad also takes `pi/2`. The unit beside a box follows the value
(10 MHz, 40 µs), except beside a slider, where it stays the setting's own: 0.5 V on a bias, not
500 mV. A value outside the setting's limits is refused, with the limit named, and never clamped.
Esc puts back the value in force. ▾ lists a setting's common values (its `Param` presets). ↑/↓
step through them, or by the step of the slider a setting keeps for tuning by eye, or else by 1
in the unit shown. With Auto on, the analyzer's VBW and Atten boxes show, dimmed, the value Auto
picked; Enter there takes it by hand.

### API reference

`phoq docs` builds the API reference from the docstrings, as HTML pages. It needs Sphinx and the
furo theme, which `pip install "phoq[docs]"` adds.

```bash
phoq docs --open
```

The pages go to `build/docs`, or to the directory given with `-o`; `--open` shows them in the
browser. Each module has a page, and the first page lists every name `phoq` exports. A part's
settings are listed with their unit, default and limits, read from its `Param`s.

### Bill of materials

`phoq export FILE --format bom` lists the parts a setup needs as a Markdown bill of materials. The
lab's **Export → Bill of materials** saves the same file (`GET /api/export/bom`), and in Python it
is `phoq.bill_of_materials(setup).to_markdown()`.

```bash
phoq export examples/modulated_link.py --format bom -o bom.md
```

Parts of one class, one product and one specification share a line, with their count and names:
the modulated link's three 1 m FC/UPC patch cords are one line, FIB-1 to FIB-3. The specification
lists what a buyer matches, such as a photodiode's bandwidth or a cord's connectors, not how the
part is run, such as a scope's timebase; a part with nothing to list shows its class description.
Each class names these parameters in `bom_params`. Those whose default means none or ideal, such as
an oscilloscope's ADC resolution at 0, are also in `bom_if_set` and are listed only when set. The
Product column names the preset the part was set up from, vendor and part number, with its
datasheet under Sources, or *generic* when no product was chosen. A preset part whose datasheet
values were edited says which, since the part number no longer describes it.

The file also lists the electrical connections, one cable each, from output to input. The room
temperature controller is the lab's climate rather than a part on the bench, so it gets its own
Environment section. A last section names what the file leaves out: a protocol run's laptops and
network, cable and connector types, the optical table and mounts, and parameters the settings don't
use.

### Schematic

`phoq export FILE --format schematic` draws the setup as a 2D schematic, an SVG file for a paper or
a slide. The lab's **Export → Schematic** saves the same file (`GET /api/export/schematic`), and its
**2D** button shows the schematic in place of the 3D scene. In Python it is
`phoq.schematic(setup).to_svg()`; a Jupyter notebook shows `schematic(setup)` as it is.

```bash
phoq export examples/mpqkd --format schematic -o mpqkd.svg
```

![The MP-QKD example as a schematic: Alice's and Bob's lasers, modulators, attenuators and spools in a frame each, their fibers meeting at the coupler in Charlie's frame, with his two detectors and the time tagger below it](images/schematic.svg)

Every component is drawn once, as the symbol of its type with its name. Some have a value under it:
a laser's wavelength, a spool's length, a coupler's split ratio, an attenuator's loss, a delay
line's delay. A fiber patch cord is the line between two parts, without its name and length, and a
terminator is an end mark on the port it closes. Cables are thinner and end in an arrow at the
input. An instrument's connectors are in port order, from the left. The room temperature controller
is drawn too, though the bill of materials doesn't count it as a part. The background is
transparent. The file's metadata names phoq, with the version that drew it, as the creator; none of
that shows in the picture.

The schematic has a layout of its own, not that of the lab's table. The light runs left to right
from the sources, and the parts are ordered so that the fewest fibers cross. For that a coupler may
be turned over, so which of its two ports is drawn above the other means nothing. Instruments that
drive something stand above the optics, and those that only read below.

With a protocol, each party gets a frame around the parts its `instruments` name. Other parts go
with the nearest of these, as on the lab's tables, or outside the frames if they are wired to none.
In Python, pass the parties along: `schematic(setup, PARTIES)`. `--party` adds one from a file, such
as BB84's eavesdropper:

```bash
phoq export --protocol bb84 --party examples/bb84/eve.py --format schematic -o bb84-eve.svg
```

![The symbols: sources and modulators, passive parts, detectors and instruments, the lines of fibers and cables, and the signs for RF drive, DC bias and a control level](images/symbols.svg)

The symbols are phoq's own set and follow no published standard. A modulator's electrical inputs
say what they take: a sine for the RF drive, the direct-current sign for the DC bias. The balanced
photodetector shows its two photodiodes and the amplifier of their difference, whose output is the
middle port; the outer two are the monitor outputs. A component type of your own is drawn as the
phoq part it extends or, with other ports, as a plain box. To give it a symbol, add one to
`phoq.symbols.SYMBOLS`; the module's description in the [API reference](#api-reference) has an
example.

### Driving modulators

Modulators have no drive settings of their own. Each has two electrical inputs whose voltages
add on the electrodes: `rf` for an AWG output and `bias` for a DC supply output.

```python
psu = setup.add(DCPowerSupply(ch1_voltage=im.v_pi / 2))                      # quadrature bias
psu.ch1 >> im.bias
fg = setup.add(ArbitraryWaveformGenerator())
fg.ch1 >> im.rf
fg.set(ch1_shape="sine", ch1_freq=10e6, ch1_vpp=1.0)                           # linear modulation
fg.set_pattern("ch2", pm.voltage_for(2 * np.pi * k / 16), rate=laser.rep_rate)   # one voltage per pulse
```

For the intensity modulator 0 V is maximum transmission, Vπ/2 quadrature and Vπ the null. Real
LiNbO₃ devices have separate RF and DC electrodes with different Vπ: set `v_pi_bias` to the
datasheet's DC-electrode value and the supply on `bias` is referred to the RF electrode, so
quadrature is at Vπ_bias/2 on the supply, as on the bench.
`im.voltage_for(T)` and `pm.voltage_for(phase)` convert a wanted transmission or phase into the
rf voltage needed on top of whatever bias is connected, so protocol code works in optical terms.
An `IQModulator` has an input per electrode: `rf_i` and `rf_q` for the two generator channels, and
`bias_i`, `bias_q` and `bias_p` for three supply outputs. `iqm.operating_bias()` gives the
supply voltages, and `iqm.voltage_for(symbols)` gives both channels' patterns (see
[IQ modulator](#iq-modulator)). `set_pattern` sets the channel's amplitude
and offset from the pattern's extremes, and `chN_freq` is the symbol rate. The generator's time
base (`trigger`) is *aligned* by default: symbol k reaches the modulator together with pulse k of
the laser feeding it, as an AWG calibrated at the reference temperature would. In a warmer room
(see [Room temperature](#room-temperature)) the pulses arrive later by what the room adds to the
fibers' delay and meet the pattern that much off. Use *laser* to set `chN_delay` yourself, or
*free* for a free-running generator, on a clock of its own that is off by `freq_error`
([Time base](#electro-optic-modulators)). A generator output can also go straight to an oscilloscope
channel to look at the drive. Patterns are data, not parameters: they are not saved in the JSON
setup and have to be loaded by code.

A square wave and a pulse spend a fraction `chN_duty` of each period, the duty cycle, at the high
level (offset + Vpp/2) and the rest at the low level. A square wave rises at the start of each
period. Pulse k is centered on t = k / f, f being `chN_freq`, like symbol k of a pattern: on the
*aligned* time base at the laser's repetition rate each drive pulse is centered on the laser pulse
it meets, so a modulator gated by it passes the whole pulse, where a square wave would switch at
the pulse's center. `chN_phase` and `chN_delay` move a pulse off center: a phase of 90° a quarter
period earlier, a delay later by that time. The lab's inspector shows a pulse's delay on every
time base, as it does a pattern's.

```python
psu.ch1_voltage = 0.0                             # no bias: 0 V is the most light
fg.set(ch1_shape="pulse", ch1_freq=laser.rep_rate, ch1_duty=0.2,
       ch1_vpp=im.v_pi, ch1_offset=-im.v_pi / 2)  # 0 V for 20 % of each period, the null (−Vπ) between
```

The generator's edges are ideal unless you give it a `rise_time` and a `jitter`. The rise time
(10–90 %) turns every edge of a pattern, a square wave or a pulse into an error-function step,
rising and falling alike, around the edge's nominal time. The jitter (RMS) moves every edge by its
own Gaussian time error, the same for everyone who looks at it. A modulator takes the drive at the
center of each simulated bin, so the edges show wherever the bins are finer than they are: on a
scope, or on a photon counter with sub-bins (`oversample`).

## Post-processing clicks with your own script

Write the analysis in a file of its own, decorate a function, and point the lab at it. Every
batch a time tagger records is handed to the function, which can keep state between batches:

```python
# my_analysis.py
import numpy as np
from phoq.analysis import task

@task("TAGGER")                         # the counter(s) feeding it; bare @task means every counter
def coincidences(batch):
    t_l, t_r = batch.timestamps("ch1"), batch.timestamps("ch2")   # absolute seconds, continuous
    print(f"batch {batch.seq}: {t_l.size} L, {t_r.size} R, {batch.coincidences('ch1', 'ch2')} both")
    return {"L rate [cps]": batch.rates["ch1"], "R rate [cps]": batch.rates["ch2"]}   # live read-outs
```

```bash
phoq serve examples/mpqkd --analysis my_analysis.py      # live, with a console
```

```bash
phoq run examples/mpqkd --analysis my_analysis.py --batches 20   # headless
```

`@task("TAGGER", party="CHARLIE")` puts a task's console on that party's laptop. A batch is a
`CounterResult`: `clicks[ch]` (one flag per bin), `timestamps(ch)`, `events()`
(time-ordered `(t, ch)` records), `counts`, `rates`, `coincidences(a, b)`, `t0`, `seq`. The time
stamps are lab times: a batch starts at the lab clock or, if that is later, where the last one ended.
As `float64` numbers (IEEE 754 double precision) they keep about 16 digits, so a day after t = 0
they are rounded to the nearest 15 ps.
`timestamps(ch, since=batch.t0)` counts from the batch's start instead: small numbers, whose
rounding is negligible. From Python, `Session(setup).run(10)` does the same, and a script can run
itself with `analysis.main("setup.py")` under `if __name__ == "__main__":`.

[`examples/analysis_tasks.py`](../examples/analysis_tasks.py) is the one to start from: three short
tasks (click rates, g²(0) and the dead time) with a small bench to run them on.
`examples/analysis_pairing.py` computes Charlie's click statistics and the mode-pairing rate against
Eq. (4) of the MP-QKD paper.

**How tasks run.** Each task runs in its own worker process (`multiprocessing`, spawn): a thread
would share the interpreter lock with the simulation and could not be stopped if the user's code
hung, and `print` cannot be captured per thread; Python 3.14's sub-interpreters would give
parallelism in one process, but NumPy's support for them is still immature. A process gives full
isolation, its own interpreter lock, a plain pipe for stdout/stderr that feeds the console, and a
clean kill. **Restart** re-imports the script, so edits take effect without restarting the lab;
the new process starts from nothing.
A task that falls more than two batches behind has the next ones dropped, with a note in its
console (the tagger's buffer overflowing). Only a headless run without a protocol waits for its
tasks, so there every task gets every batch. An exception is printed to the console and the worker
goes on with the next batch.

In the virtual lab every process lives on a laptop (its party's, or the lab PC for plain tasks):
the **Laptops** drawer shows one tab per laptop with its processes' output, status, read-outs,
Stop / Restart / Clear, and "Load script" to attach another file by path; clicking a laptop on
its shelf opens it, and dragging the drawer's top edge resizes it. The API is `GET /api/tasks`,
`POST /api/tasks {path}` and `POST /api/tasks/{name}/{restart|stop|start|clear}`; the WebSocket
streams `console` messages.

## Parties and the classical channel

A protocol is more than hardware: Alice, Bob and Charlie are *computers* that program their own
instruments, read their own detectors and talk to each other. `phoq.parties` models that
split explicitly, following the `[CLASSICAL #N]` annotations in `examples/mpqkd/reference.py`.

| Layer | What | How it is simulated |
| --- | --- | --- |
| **Physical** | lasers, modulators, VOAs, fibers, Charlie's coupler, SPDs, the time tagger | one `Setup` in the lab process, because the fields of both stations interfere at Charlie |
| **Hardware link** | a station's computer ↔ its own instruments (program the AWG, read the tagger) | `self.hw` — request/reply over the party's pipe, limited to the instruments the party `owns`; a USB/PCIe-style local link, not a public channel |
| **Classical channel** | everything the parties tell each other | `self.net` — real TCP sockets on localhost, one listening port per party, messages pickled, every connection HMAC-authenticated with a pre-shared key: an *authenticated but public* channel, exactly what QKD assumes |

Each party is a `Party` subclass in a file of its own and runs in its own process (the same
reasons as for analysis tasks). The framework drives them block by block (`Experiment`):

```
prepare(block, n)   every station programs its transmitter for the next n pulses   [physical]
      ↓             the lab records the block
measure(batch)      the party owning the tagger gets its time stamps                 [physical]
      ↓
receive(message)    whatever the parties say to each other                           [classical]
```

[`examples/mpqkd`](../examples/mpqkd/README.md#parties-and-the-classical-channel) is split
along these layers, and its README maps each `[CLASSICAL #N]` annotation onto a message. Run a
protocol with its parties as processes, headless or live:

```bash
phoq run --protocol mpqkd --blocks 20
```

```bash
phoq serve --protocol mpqkd
```

`--protocol` takes a package exposing `PARTIES` and `build()`; `--party my_party.py` adds a file
that defines a `Party` subclass (an eavesdropper on the switch, for instance). A run goes on for as
many blocks as it was asked, however long that takes. It gives up only when no block has come for
120 s (`Experiment.run(timeout=…)`), a party being stuck, or no time tagger has recorded for 5 s,
and then prints how many blocks it ran and why it stopped. `--block-period SECONDS` gives the time
from one block's start to the next, dead time included: a whole number of the time taggers' records
(see [The lab clock](#the-lab-clock)). In the virtual lab
every party gets a table of its own for its station, with its name on the front, and a laptop on
that table's shelf showing its console, read-outs and TCP port, wired with an Ethernet cable to a
(purely visual) layer-3 switch whose port LEDs blink with the traffic; clicking a laptop opens its
console. The table menu can put all the stations on one table instead. The lab goes on while a
block is computed: an edit shows on the scopes at once and counts from the next block.

**Errors, restarts and idle taggers.** An exception in a party's hook is printed on its laptop, and
the run goes on. It also goes on without a party that is stopped, and with it again from the next
block after Start or Restart. A message waits for a party that is starting; to one that is stopped
it raises `ConnectionError`. A restarted party knows nothing of the run so far, while its
instruments stay as it left them. The others hear of it before its first message, through their
hook `restarted(peer)`, and can drop what they had begun with the old process: the two MP-QKD
stations begin a new key, which would otherwise wait forever for bits that are gone. While no time
tagger records, because it is stopped or has no cable in, the next block waits, and a warning on
the page names the tagger.

A station that re-encodes what it detects — a relay, a trusted node, an eavesdropper — sets
`stage = 1`. The lab then records its counters first, hands it the batch, waits for its
`measure()` to return (that is where it programs its own transmitter through `self.hw`) and only
then records the stations further down the line, so the feed-forward lands in the same block.
That is what a real station does with some latency, which the receiver's clock calibration
absorbs. `examples/bb84/eve.py` is one.

## Physics model

[engine.md](engine.md) walks through the engine step by step (tracing, field synthesis,
detectors, each instrument's acquisition) and lists its current limitations.
[photon-counter.md](photon-counter.md) goes deeper into the time tagger: its acquisition,
detector dead time across records, and what long dead times do to the clicks.

- **Fields, not just powers.** Light is traced as complex amplitudes through every path:
  connector loss and reflection by connector type (see [Fiber connectors](#fiber-connectors)),
  fiber loss vs λ, propagation phase, a 4.9 ns/m delay, the beam-splitter unitary, attenuators
  and modulators. Paths from one laser interfere, and different lasers add coherently only if
  their wavelengths match. One reflection is followed per path; a second (a Fabry–Pérot pass
  between two connectors) is ≤ −80 dB for matching ones.
- **Lasers:** the envelope is averaged over each sample bin, so a 100 ps pulse is exact at any
  timebase. Phase is a Wiener process from the linewidth. It belongs to the laser, for all lab
  time, and is shared by all paths and all instruments. That makes interferometer visibility and
  Alice/Bob phase drift physical. A white excess RIN (`rin_db_hz`, **Excess RIN** in the lab) can be
  added, which is shared in the same way; shot noise comes on top at detection. See
  [examples/laser_noise.md](../examples/laser_noise.md).
- **Photodiode:** I = Σ R(λ)·P + I_dark plus white shot noise (density 2qI) and thermal noise
  (4kT/R), all through a one-pole bandwidth: the noise RMS is √(2qIB) and √(4kTB/R) with
  B = (π/2)·f₃dB. It saturates softly above `saturation`.
- **Room temperature:** every part sits at the room's temperature: 23 °C, the reference at which
  parts have their nominal values, unless a `RoomTemperatureController` sets another. Cords and
  spools then move their phase and group delay by 37.4 fs per meter and kelvin, the delay line its
  fixed part and air path, and a photodiode's load its thermal noise. See
  [Room temperature](#room-temperature).
- **Balanced photodetector:** U_RF = G·(ℜ₊P₊ − ℜ₋P₋), with the CMRR as a responsivity mismatch,
  through the selected gain's pole and swing; both diodes' shot noise plus the amplifier's NEP;
  a monitor per diode. See [Balanced photodetector](#balanced-photodetector).
- **Single-photon detector:** p(click) = 1 − (1 − p_dark)·exp(−η·n̄) per bin, plus dead time. A
  click's time is its bin's center or, on a photon counter with sub-bins, the place in the bin
  where its photon arrived, plus the detector's `timing_jitter`, a Gaussian given by its FWHM. Its
  `rise_time` (10–90 %) shapes the edges of the click pulse. Both are 0 by default; the PDM-IR
  presets set the datasheet's 200 ps of jitter. The click pulse is 1 V high and `pulse_width`
  long: 5 ns by default, the datasheets' 10 ns in the PDM-IR and SPCM-AQRH presets.
- **Modulators, oscilloscope and spectrum analyzer:** see
  [Theory](#theory-modulators-delay-lines-balanced-detection-and-the-instruments) below.
- **Steady-state report:** `phoq.report(setup)` gives mean powers, currents, open-connector
  emission and warnings. It uses the mutual coherence
  γ(Δτ) = exp(−πΔν|Δτ| − 2πi·δf·Δτ) × envelope overlap, with Δν the linewidth and δf the laser's
  frequency offset. Light behind driven modulators is measured instead, with an error
  ([engine.md](engine.md#8-mean-powers-mean_powers-and-report)).
- **Not modeled:** polarization, dispersion, nonlinearity, afterpulsing.

## Theory: modulators, delay lines, balanced detection and the instruments

The virtual lab's Help (?) window links six animated walkthroughs. The first follows
`setup.run()` on `examples/modulated_link.py` through the engine: `trace()` finds the one route
from the laser to the photodiode, `synthesize()` puts its field on the scope's time grid, the
modulator's `drive_voltage()` and Mach–Zehnder `transmission()` scale it, and `Photodiode.detect()`
turns it into a current. The bench's 10 km spool sits in a room an AWG swings, so the walk also
shows each line where the room's temperature enters: the fiber's delay and phase, the two reference
traces that mark what the room adds to each path, the room's motion over the record, and the load's
thermal noise. Its last step runs the bench again at other lab clocks and finds the drift in the
scope's traces. Three step through one acquisition of an instrument line by line, beside a
screen that draws the array each line produces on a real bench: the RF spectrum analyzer's sweep,
the oscilloscope's front end, edge trigger, ADC and measurements, and the photon counter's clicks,
dead time and coincidences. The fifth follows COW vacuum's Bob as he folds his tagger's time stamps
onto Alice's slots, from `read_tagger` through `phoq.timing.fold` to one event per pair. The sixth
follows `examples/clock_sync.py`'s Bob as he finds Alice's clock in his time stamps, through
`recover_clock`, the `periodogram` it calls and `symbol_phase`. `phoq serve` serves them at `/walkthroughs/`. After changing those methods, rebuild
the pages with `uv run python tools/walkthroughs/build.py`; `tests/test_walkthroughs.py` fails until
you do.

### Electro-optic modulators

A modulator is a passive device with two electrical inputs. The electrode voltage is the sum of
what is connected to them, and an open input is 0 V:

```math
V(t) = V_\mathrm{rf}(t) + V_\mathrm{bias}(t)
```

Both modulators also have an insertion loss $L$ (dB), applied to the field as
$\sqrt{10^{-L/10}}$.

**Phase modulator** (`PhaseModulator`). The electro-optic effect shifts the phase in proportion to
the voltage; $V_\pi$ is the voltage for a shift of π:

```math
E_\mathrm{out}(t) = E_\mathrm{in}(t)\,\sqrt{10^{-L/10}}\;e^{\,i\pi V(t)/V_\pi}
```

With $V_\pi = 4$ V, 1 V gives π/4. `pm.voltage_for(phase)` returns $\phi V_\pi/\pi - V_\mathrm{bias}$,
the rf voltage needed on top of the connected bias. This is the linear (Pockels) electro-optic
effect: the index change $\Delta n = \tfrac12 n_0^3 r E$ over a length $l$ with electrode gap $d$
gives $`V_\pi = d\lambda_0/(l\,n_0^3 r)`$ (Fraunhofer IIS 2024, Eqs. 1–3), so $V_\pi$ grows with the
wavelength; here it is a device parameter at its design wavelength. The paper writes the shift as
$\varphi_0 - \pi V/V_\pi$; the sign is a crystal-orientation convention and the code uses $+$.

**Intensity modulator** (`IntensityModulator`). A Mach–Zehnder modulator splits the light into two
arms carrying $P_1 + P_2 = P_\mathrm{in}$, phase-shifts them in push–pull by $\pm\pi V/2V_\pi$ and
recombines them. With the arms' phase difference $\varphi = \pi V/V_\pi + \varphi_0$ the output power
is $P = \tfrac12 P_\mathrm{in} + \sqrt{P_1P_2}\cos\varphi$ (Fraunhofer IIS 2024, Eq. 6), so

```math
T(V) = \tfrac12\left[1 + k\cos\!\left(\frac{\pi V}{V_\pi} + \varphi_0\right)\right],
\qquad k = \frac{2\sqrt{P_1P_2}}{P_\mathrm{in}} = \frac{\mathrm{ER}-1}{\mathrm{ER}+1}
```

A perfectly balanced device ($k = 1$) is the textbook $\cos^2(\pi V/2V_\pi)$ and goes fully dark;
real devices split slightly unequally, which rounds the null off at $T_\min = 1/(\mathrm{ER}+1)$ and
caps the maximum at $T_\max = \mathrm{ER}/(\mathrm{ER}+1)$, where ER is the (linear) extinction
ratio set by `extinction_db`. $\varphi_0$ (`phi0`) is the arms' intrinsic path difference: it
shifts the whole curve along $V$, and in a real device it drifts with temperature and charge, which
is what a bias controller nulls (the drift itself is not modeled). The three bias points for
$\varphi_0 = 0$:

| $V$ | $T$ | Use |
| --- | --- | --- |
| 0 | $\mathrm{ER}/(\mathrm{ER}+1)$ | maximum transmission (default, nothing connected) |
| $V_\pi/2$ | ½ | *quadrature*: $dT/dV = -\pi k/2V_\pi$, the steepest and most linear point, for analog modulation |
| $V_\pi$ | $1/(\mathrm{ER}+1)$ | *null*: pulse carving, vacuum / decoy states |

At quadrature a small drive $v$ gives $T \approx \tfrac12 - \tfrac{\pi}{2V_\pi}v$, i.e. a modulation
depth of $\pi v_\mathrm{pp}/2V_\pi$ for a peak-to-peak drive $v_\mathrm{pp}$ (a 1 Vpp sine on a
device with $V_\pi$ = 4 V swings $T$ between about 0.30 and 0.70). `im.voltage_for(T)` inverts the curve,
$`V = (V_\pi/\pi)\left[\arccos\!\big((2T - 1)/k\big) - \varphi_0\right] - V_\mathrm{bias}`$, so protocol
code can ask for a transmission. Asking for 0 or 1 gives the null or the maximum.

**Time base.** An AWG pattern has one value per symbol, symbol $k$ centered on
$t = k/f_\mathrm{sym}$. With the default *aligned* time base the generator is treated as a
calibrated AWG locked to the laser clock: the voltage a pulse sees is evaluated at the pulse's
emission time, so pulse $k$ meets symbol $k$ in whichever modulator the channel drives, whatever the
fiber length before it. The *laser* time base uses the time of arrival at the modulator minus
`chN_delay` (you calibrate the delay). *free* runs on a clock of its own: it starts at a random
point, once for all lab time, and its rate is off by its **Frequency error** (`freq_error`, in ppm).
At 1 ppm and 1 GBd the pattern gains a symbol on the laser's pulses every millisecond. At 0, the
default, the two clocks stand still against each other. On a bench they drift apart, so the report
warns until you set an error.

**Mean powers.** Behind a driven modulator the live power read-outs come from what a power meter does:
short looks at the light that arrives, averaged. It is the same light as on the oscilloscope, so paths
through driven modulators interfere, and pulses find the voltage they meet. Each reading comes with
its error, such as 515 ± 3 fW. Two settings of the bench say how it is averaged:

```python
setup.averaging_time = 1.0  # s, default 0.1: what is slower shows as it is now
setup.time_bin = 1e-7       # s, default 1 µs: one look in every bin, so more looks, a smaller error
```

In the lab they are in the inspector of a power meter, and with nothing selected. The average goes on
from frame to frame and starts again after a change. Pulses that are short and rare need more looks:
50 ps pulses at 1 MHz read to 30 % by default, and to 10 % with bins of 100 ns, which take ten times as
long. `IntensityModulator.info()` shows the time-averaged transmission $\langle T\rangle$ of the
modulator alone, with the bias taken as DC.

### IQ modulator

`IQModulator` is a dual-parallel Mach–Zehnder: the light splits into an in-phase (I) arm and a
quadrature (Q) arm. Each arm is a push–pull MZM like the intensity modulator above. The arms
recombine after a relative phase set on a third DC electrode (Seimetz 2009, §2.1.2, Fig. 2.3) [1].
It has two RF inputs, `rf_i` and `rf_q`, which are RF1 and RF2 on the Exail MXIQ-LN [2]. It has
three bias inputs, `bias_i`, `bias_q` and `bias_p`, which are DC1, DC2 and DC3. In this section
$j$ is the imaginary unit, as in Seimetz, because $i$ is the in-phase coordinate.

**Field.** Each MZM is the intensity modulator above, written for its field rather than its power.
The field keeps its sign, and an MZM at its null flips that sign as the drive crosses it
(Seimetz Fig. 2.2b):

```math
e(\varphi) = \sqrt{\tfrac{1+k}{2}}\,\cos\tfrac{\varphi}{2} + j\sqrt{\tfrac{1-k}{2}}\,\sin\tfrac{\varphi}{2},
\qquad |e|^2 = \tfrac12\left[1 + k\cos\varphi\right] = T,
```

where $`\varphi_I = \pi V_{\mathrm{rf},I}/V_\pi + \pi V_\mathrm{DC1}/V_{\pi,\mathrm{DC}} + \varphi_{0,I}`$, and
likewise for Q. The outer interferometer adds the two arms (Seimetz Eq. 2.11):

```math
\frac{E_\mathrm{out}}{E_\mathrm{in}} = \sqrt{10^{-L/10}}\;\tfrac12\left[e(\varphi_I) + e^{j\varphi_P}\,e(\varphi_Q)\right],
\qquad \varphi_P = \frac{\pi V_\mathrm{DC3}}{V_{\pi,\mathrm{DC3}}} + \varphi_{0,P}.
```

**Operating point.** `operating_bias()` puts both MZMs at their null
($`V_\mathrm{DC1} = V_\mathrm{DC2} = -V_{\pi,\mathrm{DC}}`$) and the arms in quadrature
($`V_\mathrm{DC3} = V_{\pi,\mathrm{DC3}}/2`$). There the field is Seimetz Eq. (2.16):

```math
\frac{E_\mathrm{out}}{E_\mathrm{in}} = \tfrac12\cos\frac{\Delta\varphi_I}{2} + j\,\tfrac12\cos\frac{\Delta\varphi_Q}{2},
\qquad \Delta\varphi_{I,Q} = \frac{\pi u_{I,Q}}{V_\pi},
```

with $u$ the RF drive on top of the $-V_\pi$ bias. Each arm sweeps the field along its own axis, so
together they reach every point of the square. `voltage_for(i, q)` returns the drive of the
conventional IQ transmitter (Eqs. 2.46–2.47):

```math
u_I = \frac{2V_\pi}{\pi}\arcsin i, \qquad u_Q = \frac{2V_\pi}{\pi}\arcsin q,
```

which puts the field exactly at $`\tfrac12(i + jq)`$ for $i, q \in [-1, 1]$. The arcsin undoes the
MZMs' cosine, so the 16-QAM levels ±1/3 and ±1 come out equidistant. A linear drive with the same
±Vπ swing puts the inner level at $\sin(\pi/6) = \tfrac12$ instead of ⅓, and the outer-to-inner
ratio drops from 3 to 2.

Seimetz sets his phase electrode to $-V_\pi/2$. phoq's phases have the opposite sign, so quadrature
is at $+V_{\pi,\mathrm{DC3}}/2$. At the other null, $+V_\pi$, that axis comes out mirrored.

**Extinction and drift.** The MZMs' finite extinction leaves a carrier at the operating point of
$`|E|^2 = (1-k)/4 = 1/[2(\mathrm{ER}+1)]`$ of full transmission. For 30 dB MZMs that is 33 dB below
full. It also adds a quadrature term $`-j\sqrt{(1-k)/2}\,\sqrt{1-i^2}`$ that moves only the inner
levels; at 30 dB it adds about 2 % EVM to 16-QAM. The $\varphi_0$ are path imbalances that move
every bias point. A bias controller such as Exail's MBC-IQ would track them; phoq holds them fixed.

**Demo.** `examples/iq_modulator.py` sends 16-QAM through a 20 dB channel into a homodyne receiver:

```
                  FG-1 CH1, CH2: I and Q levels      PSU-1: DC1, DC2   PSU-2: DC3
                             │                               │
laser ─ TAP ─┬─ IQM (MXIQ-LN-30) ─ VOA (channel) ─ HYB-S ─┬──────────────── MIX-I ═ BPD-I → CH1
             │                                             └──────────────── MIX-Q ═ BPD-Q → CH2
             └─ 2 m ──────────────────────────────── HYB-L ─┬─ PS-I ───────── MIX-I
                                                            └─ PS-Q ───────── MIX-Q
```

The receiver is a 90° hybrid built from four 50:50 couplers and a phase shifter in each LO branch.
Both branches therefore lose the same; with unequal LO powers, the two quadratures would read the
square as a rectangle seen at an angle, which looks like a bias error. Each balanced detector reads
one quadrature of $`E_S E_\mathrm{LO}^*`$. The shifters are set as a homodyne receiver's phase lock
would set them, so those quadratures are the I and Q axes. They land on 0 and π/2 because each
detector's INPUT+ takes the mixer output where the signal and the LO have passed as many cross
ports, each adding a factor $j$; on the other output the lock would land on π and 3π/2. The LO is
the same laser, and every path is 4 m of cord, so the laser's phase noise cancels.

The DSP finds the frame from the known symbols and fits $`\mathrm{CH1} + j\,\mathrm{CH2} = a\,i + b\,q + c`$:

- the angle between $a$ and $b$ is the I/Q angle;
- $|b/a|$ is the Q/I gain;
- $c$ is the carrier left on the light.

In brackets, the model gives the same fit applied to `IQModulator.field()` of every symbol:

```
phoq run examples/iq_modulator.py

  case                                   EVM        I/Q angle       Q/I gain            carrier  outer/inner
  operating point             5.3 % ( 5.4 %)    90.0° ( 90.0°)  1.001 (1.000)  -34.5 dB (-34.3 dB)  3.00 (3.00)
  DC3 10° off quadrature     10.2 % (10.3 %)    99.9° (100.0°)  1.002 (1.000)  -35.4 dB (-35.1 dB)  3.04 (3.03)
  DC1 0.5 V off the null      7.9 % ( 7.9 %)    89.9° ( 89.7°)  1.012 (1.010)  -23.1 dB (-23.0 dB)  2.37 (2.36)
  linear drive, no arcsin    14.9 % (14.9 %)    90.2° ( 90.1°)  1.004 (1.002)  -35.1 dB (-34.9 dB)  2.00 (2.00)

  receiver noise alone: 5.0 % EVM.
```

Each bias error moves its own number:

- **DC3:** the I/Q angle.
- **DC1:** the carrier, and the inner I levels shift sideways.
- **A linear drive:** the outer-to-inner ratio.

That tells you which knob to turn before the EVM alone could. `--plot` saves the four
constellations. In `phoq serve examples/iq_modulator.py`, the scope shows the four I and Q levels at 200 ns/div,
and IQM-1's inspector shows the bias point in degrees and the carrier it leaves.

**Validation.** `tests/test_iq_modulator.py`:

| Check | Theory | phoq |
| --- | --- | --- |
| Field at the operating point over a 21 × 21 grid of drives | Seimetz Eqs. 2.16–2.18 | to 2·10⁻⁴ (80 dB MZMs) |
| 16-QAM and 64-QAM with the arcsin drive | ½(i + jq), Eqs. 2.46–2.47 | to 2·10⁻⁴ |
| One MZM: the arms in phase and driven alike | the intensity modulator's T(V) | to 10⁻¹² |
| Carrier at the operating point, MZMs of 20, 30 and 40 dB | (1 − k)/4 | exact |
| DC3 alone, both MZMs open | cos²(φ_P/2) | to 10⁻⁹, in the steady-state report |
| 16-QAM mean power: report against synthesized fields | 5/18 of the input | to 1 % |
| Through the receiver against the model, four cases | the fit on `field()` | angle 0.5°, gain 0.02, carrier 1.5 dB, outer/inner 0.06, EVM 8 % |

Not modeled:

- The RF bandwidth (25 GHz for the MXIQ-LN-30): drives act instantly, so keep the symbol rate well
  below it.
- Bias drift and bias control.
- The internal monitor photodiodes (option PD).
- Crosstalk between RF1 and RF2.
- Any imbalance of the outer splitter and combiner, which are taken as 50:50.
- Vπ against wavelength.
- Polarization: the device has PM fibers.

[1] M. Seimetz, *High-Order Modulation for Optical Fiber Transmission*, Springer Series in Optical
Sciences 143 (Springer, 2009), ch. 2 "Transmitter Design",
[doi:10.1007/978-3-540-93771-5_2](https://doi.org/10.1007/978-3-540-93771-5_2).
[2] Exail, *MXIQ-LN series: 1550 nm wide bandwidth IQ modulator*, datasheet ED8 (04/2026); presets
`exail/mxiq-ln-10` and `exail/mxiq-ln-30`.

### Optical delay line

`OpticalDelayLine` is a fiber-coupled free-space delay: a collimator, an air gap set by a
translation stage, and a second collimator. Patch cords come in 0.5 m steps (2.45 ns), so cords set
the coarse delay and the delay line trims it to a fraction of a pulse. Its settings:

- the dial `delay` τ, from 0 to `max_delay` (330 ps);
- the fixed `insertion_delay` τ₀ (100 ps: internal fiber and the shortest gap);
- the stage `resolution`;
- `insertion_loss_db` at the best-coupled gap (1 dB);
- the collimated `beam_waist` w₀ (250 µm).

These generic values are assumed, not from a datasheet; a preset replaces them.

**Delay and phase.** Air is nearly dispersionless (n ≈ 1.00027), so one τ sets both the group
delay and the carrier phase:

```math
\tau_g = \tau_0 + \tau, \qquad \varphi = \varphi_0 + 2\pi\nu\tau .
```

One fringe passes per optical period $1/\nu = \lambda/c$: 5.17 fs at 1550 nm, or 1.55 µm of air
path. A move of a few femtoseconds therefore scrambles an interferometer's phase. The delay line
sets timing; a `PhaseShifter` (a fiber stretcher or heater on a bench) sets and holds the phase,
and is relocked after every move of the dial. A dial set beyond the travel stops at its end, and
`report()` warns.

**Coherence.** In a Mach–Zehnder whose arms differ by δ, a laser of Lorentzian linewidth Δν gives
fringe visibility $`V = V_0\,e^{-\pi\Delta\nu|\delta|}`$. Here
$V_0 = 2|a_1a_2|/(|a_1|^2+|a_2|^2)$ is the ceiling left by unequal arm losses. Scanning the delay
line maps out the coherence time $1/(\pi\Delta\nu)$ of a broad source. Scanning the laser instead,
with its `detuning`, moves the fringe: one full fringe passes a power meter per $1/|\delta|$, the
interferometer's free spectral range.

**Pulse overlap.** In a delay-line interferometer the arms differ by $T+\delta$, so an output slot
holds pulse $k$ and pulse $k-1$ offset by δ. The interference term counted over the slot is the
overlap of their fields, $`\int E_k(t)\,E_{k-1}(t-\delta)\,dt`$. For Gaussian pulses of intensity FWHM
$w$:

```math
V(\delta) = V_0\; e^{-\pi\Delta\nu\,(T+\delta)}\; e^{-\ln 2\,\delta^2/w^2} .
```

V ≥ 0.99 needs $`|\delta| \le 0.12\,w`$: ±120 ps for 1 ns pulses, but ±12 ps (2.4 mm of fiber) for
100 ps pulses. At 100 MHz a 3 m arm against a 1 m arm leaves δ = −205 ps. That costs 1 ns pulses
3 % of their visibility and leaves 100 ps pulses with 5 %, which is why the DLI's long arm carries a
delay line.

**Coupling loss.** The collimated beam (Rayleigh range $z_R = \pi w_0^2/\lambda$) couples into
the output fiber with the Gaussian mode overlap $1/[1+(d/2z_R)^2]$, where $d$ is how far the gap is
from the best-coupled one at mid-travel. The loss therefore rises toward both ends of the travel:

```math
\mathrm{IL}(\tau) = \mathrm{IL} + 10\log_{10}\!\left[1+\left(\frac{c\,(\tau-\tau_\text{max}/2)}{2\,n_\text{air}\,z_R}\right)^{2}\right].
```

With w₀ = 250 µm that is 0.16 dB at either end of the 330 ps travel at 1550 nm (0.12 dB at
1310 nm). Power changes while you scan for the visibility peak, so watch the visibility, not the
power.

The coupling law is the one Wang et al. (2024) derive for a fiber delay line, and phoq reproduces
their computed curves (see [Checked against the literature](../README.md#checked-against-the-literature)).

Not modeled: stage pitch and yaw (beam walk-off adds loss across the travel: for 12 mm lenses 1 m
apart, Wang et al. find that a 0.0085° tilt or a 0.86 mm offset of the coupling lens halves the
coupling), back-reflection from the collimator faces, the stage's thermal expansion, backlash and
repeatability. The room's temperature moves the fixed part and the air path (see
[Room temperature](#room-temperature)).

**Counting pulses that miss each other.** The photon counter averages the light over each bin, and
two pulses inside one bin then interfere as if they overlapped. `PhotonCounter(oversample=m)`
synthesizes $m$ sub-bins per bin and adds their photons. A sub-bin of a quarter of the pulse width
gets the overlap right to 2 %, an eighth to 0.5 %. With sub-bins a click is also stamped where in
its bin the photon arrived, not at the bin's center.

**Validation.** `phoq run examples/odl_validation.py` checks each equation above against phoq's
steady-state `report()` and against fields synthesized by the engine; `tests/test_odl.py` asserts
the same checks. The DLI is the one in `examples/dli.py`, balanced at 105 ps on the dial:

| Check | Theory | phoq |
| --- | --- | --- |
| Group delay at dial 0 / 105 / 330 ps, and 400 ps (beyond the travel) | 100 / 205 / 430 / 430 ps | 100 / 205 / 430 / 430 ps, with a warning at 400 |
| 1 fs resolution, dial 123.4567 ps | 223.457 ps | 223.457 ps |
| Fringe period at 1550 / 1310 nm | 5.17024 / 4.36969 fs | 5.17024 / 4.36969 fs |
| MZI visibility, 1 GHz laser, δ = 100 / 200 / 300 / 430 ps | 0.725 / 0.530 / 0.387 / 0.257 | report 0.725 / 0.530 / 0.388 / 0.257; fields 0.725 / 0.532 / 0.390 / 0.255 |
| DLI visibility, 100 ps pulses, δ = −105 / −50 / 0 / +50 / +100 / +225 ps | 0.459 / 0.832 / 0.991 / 0.835 / 0.497 / 0.030 | report: identical; fields 0.460 / 0.832 / 0.991 / 0.835 / 0.498 / 0.030 |
| Standard cords alone (δ = −205 ps), 1 ns / 100 ps pulses | 0.961 / 0.053 | 0.961 / 0.053 |
| Time tagger, 1 ns bins, δ = +100 ps: oversample 1 / 40 | 0.496 | 0.983 (whole bins) / 0.501 |
| Loss at dial 0 / 82.5 / 165 / 330 ps re mid-travel, 1550 nm | 0.162 / 0.041 / 0 / 0.162 dB | 0.162 / 0.041 / 0.000 / 0.162 dB |
| The same at 1310 nm | 0.117 / 0.029 / 0 / 0.117 dB | 0.117 / 0.029 / 0.000 / 0.117 dB |

The steady-state report computes the pulse overlap in closed form; the synthesized fields reach the
same value from bin-averaged envelopes and one shared phase walk, which is the check on the engine.
`phoq serve examples/odl_validation.py` opens the 100 ps DLI with 20 GHz photodiodes on a 1 ns/div
scope. Turn `DLI-ODL`'s dial away from 105 ps and each port shows the two arms' pulses side by side,
no longer interfering.

### Room temperature

`RoomTemperatureController` sets the temperature every part sits at, all at once: the model has no
thermal lag. A setup has at most one; adding a second raises, and the lab's toolbox greys it out.
Its settings:

- `setpoint`, the room with nothing on its input: 23 °C, the reference temperature at which every
  part has its nominal values;
- `gain`, how far the room moves per volt on its BNC input MOD IN (`mod`): 1 K/V;
- `time_lapse`, how many times faster than the lab's clock the room runs through its drive: 1×.
  Nothing else in the lab follows it.

The room is then at

```math
T(t) = T_\text{set} + k\,V_\text{MOD}(t),
```

where $T_\text{set}$ is the setpoint, $k$ the gain and $V_\text{MOD}$ the voltage on MOD IN. An
`ArbitraryWaveformGenerator` channel there makes the room drift. A slow sine, triangle or ramp
drifts it smoothly, and a loaded pattern steps it through a profile, one temperature per symbol;
channel frequencies go down to 1 µHz, and the lab's list starts at 1 mHz. A `DCPowerSupply` output
offsets it. The room stops at −20 °C and 60 °C, the setpoint's range, and `report()` warns when it
does.

**The drift within a record.** The room follows the [lab clock](#the-lab-clock), sped up by the time
lapse. Every sample of a record sees it at its own time, so it is not held still within a record:
each path's delay and phase follow it sample by sample, by the path's delay per kelvin
(`delay_per_kelvin` on each traced path). How a stream is cut into records changes nothing.

At 1× a short run shows a real room's drift as it is: barely any in 20 ms of stream. Two settings
show more. A block period spaces the blocks as the bench does: for a bench that starts a block
every 50 ms, recording 200 µs and sifting in the rest, 100 blocks span 5 s, and the room drifts at
its true pace inside each record. `time_lapse` fast-forwards the room against the light, inside
the records too. At 10⁶× a block of 200 µs covers 200 s of the drive, so a day of logged room
temperature, loaded as a pattern at one point a minute, plays out in 432 blocks. The arms' phase
then walks within each block, which shows as a Doppler-like shift of the light, −ν·dτ/dt, and the
bins average it. `report()` stays an instant, the room at the clock. It warns when the drive is
faster than 1 Hz, which no room does, and reports the room under `"room"`.

**What the room acts on.**

| Part | What moves | How much |
| --- | --- | --- |
| `Fiber`, `FiberSpool` | phase and group delay | κ = 37.4 fs per meter and kelvin; 45.5 rad/(m·K) at 1550 nm |
| `OpticalDelayLine` | its fixed part τ₀, counted as fiber; the air path its dial opens | κ; air's index n − 1 ∝ 1/T |
| `Photodiode` | thermal noise of the load, 4kT/R | T is its own `temperature` (300 K) plus the room's change from the reference |

Everything else is modeled as unaffected by the room. That includes a modulator's bias point, which
drifts with temperature on a bench and holds here. It also covers a laser's wavelength and power (a
temperature-stabilized source), a single-photon detector's efficiency and dark counts, a coupler's
ratio and the delay line's stage.

**Fiber.** SMF-28's group delay grows by κ = 37.4 ps per kilometer and kelvin, as Slavík et al.
measured at 1535 nm. The thermo-optic change of the glass's index dominates, with the fiber's
elongation adding a little. phoq takes the phase delay to move with the group delay, as that paper
does. A length L of fiber warmed by ΔT therefore changes its group delay τ_g and phase φ by

```math
\Delta\tau_g = \kappa L\,\Delta T, \qquad \Delta\varphi = 2\pi\nu\,\kappa L\,\Delta T,
```

where ν is the optical frequency. At 1550 nm that is 45.5 rad per meter and kelvin, a fringe every
138 mK for every meter by which an interferometer's arms differ. Over a 10 km spool the group delay
moves 374 ps per kelvin.

**Calibrations hold at the reference.** phoq never corrects a drift by itself. A `PhotonCounter`'s
`compensate_delay` is the time of flight at the reference temperature, so a warmer room moves its
clicks by what it adds to the delay, `compensate_delay` or not. Likewise an AWG's *aligned* time
base meets pulse k with symbol k only at the reference: a warmer room shifts the pulses against
the pattern. Each `Path` of the traced network carries the part of its delay that the room adds
(`drift`, and `mod_drifts` at each modulator) and how much it grows per kelvin. Both come from
the network traced at the reference temperature and 1 K above it. Those two traces are kept
until the setup changes, and are needed only while the room is driven or away from the reference.
A loop that holds a bench against the drift is the user's to write: read the clicks, then trim a
channel's `chN_delay`.

`examples/modulated_link.py` runs a modulated link over a 10 km spool in a room that an AWG swings
±1 K every 1000 s. The spool delays the light by 374 ps more per kelvin, so CH1's photocurrent
slides against the drive on CH2 by ±374 ps over a swing. That is 0.4 % of a division at the scope's
100 ns/div, too little to see on the screen, but sine fits to the scope's traces at nine lab clocks
follow the traced paths' drift; every run repeats the setup's seed, so the photodiode's noise is the
same and what differs is the room. The engine walkthrough in the lab's Help (?) window steps through
each line where the room enters that run.

With the controller at its setpoint and nothing on MOD IN, nothing moves at all, and every example
gives the same numbers as without it. `tests/test_room.py` checks this on the QRNG, a modulated
photodiode link and the DLI.

**Air.** At constant pressure the density of air, and with it n_air − 1, falls as 1/T. The air gap
g that the delay line's dial opens therefore adds

```math
\Delta\tau_\text{air} = \frac{g\,(n_\text{air}-1)}{c}\left(\frac{T_0}{T_0+\Delta T}-1\right) \approx -\frac{g\,(n_\text{air}-1)}{c\,T_0}\,\Delta T ,
```

where T₀ = 296.15 K is the reference temperature and c the speed of light. For the DLI's 3.15 cm of
air that is −0.096 fs per kelvin. The line's 100 ps fixed part, 2.04 cm of fiber, adds +0.76 fs.

**A delay-line interferometer.** The arms of `examples/dli.py`'s DLI differ by ΔL = 2.02 m of fiber
(2 m of cord and the delay line's fixed part) and by g = 3.15 cm of air. At the laser's wavelength
λ = 1550 nm its phase θ, the arms' phase difference, therefore walks at

```math
\frac{d\theta}{dT} = \frac{2\pi}{\lambda}\left[c\,\kappa\,\Delta L - \frac{g\,(n_\text{air}-1)}{T_0}\right] = 91.7\ \text{rad/K},
```

one fringe every 68.5 mK. That is why a bench DLI sits in a temperature-controlled housing, or has
its phase locked. The arms' group delays part by only 75 fs/K, and 100 ps pulses need |δ| ≤ 12 ps
for V ≥ 0.99, so the visibility stays while the fringe walks.

**Validation.** `phoq run examples/odl_temperature.py` checks these on `odl_validation.py`'s benches,
in under two seconds; `tests/test_room.py` asserts the same checks.

| Check | Theory | phoq |
| --- | --- | --- |
| DLI phase drift | 91.713 rad/K | 91.713 rad/K |
| The arms' group delays part | 75.47 fs/K | 75.47 fs/K |
| PD-C's fringe period as the room warms | 68.509 mK | 68.509 mK |
| Four-step visibility at 23 °C / 24 °C | unchanged | 0.99127 / 0.99127 |
| Balanced MZI, arms differing by the delay line alone | 0.9281 rad/K | 0.9281 rad/K |
| AWG sine on MOD IN (±25 mK every 20 s), PD-C along the clock | P(0)·[1 + V cos θ(t)]/(1 + V) | within 9 × 10⁻⁸ of P(0) at 41 times |

In the last row P(0) is PD-C's power at the reference temperature, V the four-step visibility and
θ(t) = (dθ/dT)·ΔT(t). `phoq serve examples/odl_temperature.py` opens the DLI in that drifting room.
PD-C's and PD-D's pulses on the scope trade heights as θ swings ±2.3 rad every 20 s, and the
controller's screen on the shelf follows the room.

### Balanced photodetector

`BalancedPhotodetector` is two matched photodiodes behind two FC receptacles, `INPUT+` (`inp_plus`)
and `INPUT−` (`inp_minus`). Their photocurrents subtract before a single transimpedance amplifier.
It has three SMA outputs: `RF OUTPUT` (`rf`) from that amplifier, and `MONITOR+` and `MONITOR−`
(`mon_plus`, `mon_minus`), each following one photodiode alone. The presets are Thorlabs' PDB450C
and PDB450A (switchable gain, 10³–10⁷ V/A) and PDB440C and PDB440A (fixed, 51 × 10³ V/A), taken from
their operation manual [1].

**RF OUTPUT.** Manual §3.3 gives the output into a high-impedance load:

```math
U_\mathrm{RF} = G\,\bigl(\mathcal R_+(\lambda)\,P_+ - \mathcal R_-(\lambda)\,P_-\bigr).
```

The output impedance is 50 Ω, so a 50 Ω load (a spectrum analyzer) gets half. The gain switch
(`gain`) selects one row of `gain_settings`, and each row carries its own −3 dB bandwidth, NEP and
output swing. A gain the unit does not offer is reported as an error. The output follows one pole at
that bandwidth and runs into its rails at ±swing, staying linear to 0.03 % up to 60 % of the swing.

Light that reaches only one input drives the output alone, so the CW saturation power is
$`U_\mathrm{swing}/(G\,\mathcal R)`$: 4.6 mW at 10³ V/A and 46 µW at 10⁵ V/A for the PDB450C. The
manual asks that the *difference* between the inputs stay below it.

**Common-mode rejection.** Light that reaches both inputs equally cancels, except for the CMRR
residue. phoq models the CMRR as the INPUT− diode's responsivity being short by
$`10^{-\mathrm{CMRR}/20}`$ (3.2 % at 30 dB). Equal powers therefore leave
$`U_\mathrm{RF} = G\,\mathcal R P\,10^{-\mathrm{CMRR}/20}`$, and every common-mode fluctuation is
reduced by the same factor: the laser's intensity noise, or a modulation both inputs share.

If the paths from the splitter to the two inputs differ by Δτ, a common-mode component at
frequency $f$ arrives at the two diodes with different phases. The cancellation then becomes
$`|1 - e^{-i2\pi f\Delta\tau}| = 2|\sin(\pi f\Delta\tau)|`$:

```math
\mathrm{CMRR}_\mathrm{path}(f) = -20\log_{10}\bigl(2\sin(\pi f\,\Delta\tau)\bigr).
```

This gives the curves of the manual's §3.7 figure, which is drawn for a path difference in air; in
fiber the allowed difference is 1.5 times smaller. 30 dB at 1 MHz allows 1 m of fiber between the
two cords; at 100 MHz it allows 1 cm. phoq's paths carry their own delays, so this needs no
parameter: a 1 m and a 2 m cord give 30.2 dB at 1 MHz and 10.3 dB at 10 MHz.

**Noise.** Each diode's photocurrent carries shot noise of density $`2q\,i_\pm`$. Behind a 50:50
coupler the two are uncorrelated, because each photon's path is random (RP Photonics, "Balanced
photodetection"). They therefore add in power on RF OUTPUT, even though the mean currents subtract.
The amplifier adds its NEP,
referred to the peak responsivity, and all of it passes through the same pole:

```math
\sigma_\mathrm{RF}^2 = G^2\bigl[2q\,(i_+ + i_-) + (\mathrm{NEP}\,\mathcal R_\mathrm{peak})^2\bigr]\,B,
\qquad B = \tfrac{\pi}{2}\,f_\mathrm{3dB}.
```

This is why balanced detection reaches the shot-noise limit with a strong local oscillator: the
oscillator's noise above the shot noise limit cancels, and its shot noise does not.

**Monitors.** Each monitor reads its own diode's current at 10 V/mW at peak responsivity
(`monitor_gain`), from DC to 1 MHz, up to 10 V into a high-impedance load. They therefore saturate
above 1 mW, as the manual warns. Each adds 180 µV rms of its own noise and has a 220 Ω output
impedance. The manual uses them to balance the two input powers before a measurement.

**Report.** `report()` lists for the detector:

- the power at INPUT+ and at INPUT−;
- RF OUTPUT, both into a high impedance and into 50 Ω;
- both monitors;
- the balance $`(P_+ - P_-)/(P_+ + P_-)`$;
- a status: Balanced, Single input, Saturated or No such gain.

It warns when RF OUTPUT or a monitor would pass its swing, and when one diode receives more than the
preset's 20 mW damage threshold.

**Demo.** `examples/balanced_detection.py` is a heterodyne receiver whose local oscillator is noisy:

```
LO laser, 8 dBm → IM (5 % rms, < 30 kHz) ───────┐            ┌─ 1 m → INPUT+    RF OUTPUT → CH1
                                                ├─ 50:50 ────┤                   MONITOR+  → CH2
signal laser, −30 dBm, +400 kHz ────────────────┘            └─ 1 m → INPUT−    MONITOR−  → CH3
```

The coupler's outputs carry $`P_\pm = \tfrac12(P_\mathrm{LO} + P_S) \pm \sqrt{P_\mathrm{LO}P_S}\cos(2\pi\Delta f\,t + \varphi)`$.
The LO and its noise are the same on both inputs, while the beat has opposite signs:

```
phoq run examples/balanced_detection.py

  INPUT+                       505.2 ± 0.2 µW · -3.0 dBm
  INPUT−                       505.1 ± 0.2 µW · -3.0 dBm
  RF OUTPUT                    +0.1603 V (high-Z), +0.08013 V into 50 Ω
  MONITOR+ / MONITOR−          5.052 V / 4.891 V
  Status                       Balanced

Scope, 100 µs sweeps:
  RF beat             0.536 V amplitude, expected 0.535 V (+0.2 %)
  MONITOR± beat       0.249 V on (MON+ − MON−)/2, expected 0.248 V (+0.2 %): opposite on the two monitors
  signal blocked      LO noise 270 mV rms on MONITOR+ (5.3 % of 5.05 V), the same on MONITOR− (correlation +1.00), 8.7 mV rms on RF
  LO noise rejection  30.0 dB (CMRR 30 dB)
  INPUT− dark         RF would sit at 5.05 V, beyond the ±4.6 V swing
```

RF OUTPUT shows the two diodes' beats added and the LO noise reduced by the CMRR. Without INPUT− the
half milliwatt of LO would saturate the amplifier at this gain. The script ends with the gain
switch: one step up, at 10⁵ V/A, the 5.3 V beat on a 1.6 V residue clips at the +4.6 V rail.
`phoq serve examples/balanced_detection.py` shows the three traces on the scope: the monitors move
together with the LO noise, while the beat on them is in antiphase.

**Validation.** `tests/test_balanced.py` checks the model against the manual and the equations
above:

| Check | Manual or theory | phoq |
| --- | --- | --- |
| RF OUTPUT for a 70:30 split: PDB450C at 1550 nm, PDB450A at 820 nm, PDB440C at 1310 nm | §3.3 | to 10⁻¹² in the report; the scope trace's mean to 1 % |
| Sign in single detector mode (§3.2) | + from INPUT+, − from INPUT− | + / − |
| CW saturation: PDB440C, PDB440A, PDB450C and PDB450A at 10³ V/A | 70 µW, 130 µW, 4.5 mW, 9 mW | 70.6 µW, 134 µW, 4.60 mW, 8.73 mW |
| Monitor conversion gain; monitor saturation | 10 V/mW; above 1 mW | 10 V/mW; 1.00 mW |
| CMRR measured as in §3.6 (one input against both, a sine at 1 and 30 MHz), CMRR 30 dB | 30 dB | 30.01, 30.06 dB |
| 1 m of fiber between the cords (Δτ = 4.90 ns) at 1, 3 and 10 MHz (§3.7) | 30.24, 20.70, 10.27 dB | 30.22, 20.69, 10.28 dB |
| RF noise at 10⁴ V/A: dark, then 50 µW and 400 µW on each input | 1.251, 1.337, 1.829 mV | 1.253, 1.337, 1.827 mV |
| Monitor noise, dark | 180 µV rms | 180 µV rms (±2 %) |
| A 1 MHz tone into the spectrum analyzer's 50 Ω | −0.759 dBm | −0.754 dBm |
| Demo: RF beat, monitor beat, LO noise rejection | 0.535 V, 0.248 V, 30 dB | 0.536 V, 0.249 V, 30.0 dB |

The model leaves out:

- AC-coupled versions (the -AC suffix).
- How a real unit's CMRR falls toward its bandwidth. phoq's mismatch is flat, so attenuating INPUT+
  by 3 % would cancel it at every frequency.
- The amplifier offset and its warm-up drift (§3.3).
- Spot size and power density on the diodes.
- Etalons, polarization and residual frequency modulation, which §3.7 lists as limits on the
  rejection.
- The monitors' swing into 50 Ω: phoq divides 10 V across 220 Ω and 50 Ω, giving 1.85 V, where the
  manual quotes 1.5 V.

The PDB440 has INPUT+ and INPUT− on opposite connectors to the PDB450 (§3.2). In phoq only the port
names matter.

[1] Thorlabs, *PDB440x and PDB450x Balanced Amplified Photodetectors, Operation Manual*, version 2.4
(8 April 2019), document 21709-D02, item M0009-510-1043. The product page,
[Balanced Amplified Photodetectors with Fast Monitor Output](https://www.thorlabs.com/balanced-amplified-photodetectors-with-fast-monitor-output),
lists the same gains, bandwidths and NEPs, and notes that the gain halves into 50 Ω loads. Its
headline CMRR for the PDB450 is ">25 dB"; the presets use the manual's typical 30 dB. The page lists
heterodyne detection, spectroscopy, OCT, optical delay measurements and THz detection as typical
applications. YB Photonics,
[Introduction and application of balance detector](https://www.ybphotonics.com/specials/introduction-and-application-balance-detector),
describes the same principle, two photodiodes followed by a differential amplifier, in coherent
wind lidar, distributed fiber vibration sensing and OCT.

### Oscilloscope

The signal chain is detector → analog front end → sampler → record → display and measurements.

**Front end.** The input bandwidth $f_\mathrm{BW}$ (`bandwidth`) is modeled as two identical
first-order poles at $`f_1 = 1.554\,f_\mathrm{BW}`$, chosen so that $|H(f_\mathrm{BW})|^2 = \tfrac12$:

```math
|H(f)| = \frac{1}{1 + (f/f_1)^2}, \qquad t_\mathrm{rise,10\text{–}90} \approx \frac{0.34}{f_\mathrm{BW}}
```

A 20 MHz front end passes a 10 MHz fundamental at 0.91, its third harmonic at 0.52 and its fifth at
0.28, so a 10 MHz square wave keeps most of its swing but loses its corners, and an SPD click
pulse of 5 ns, the default `pulse_width`, is smeared to about 13 ns. The photodiode's own one-pole
bandwidth acts before the scope's; the slower of the two dominates. A sine at $f_\mathrm{BW}$ reads
up to 0.6 dB less than this, because the simulation's time grid is not infinitely fine
([current limitations](engine.md#10-current-limitations)).

**Sampling.** For a timebase of $s$ s/div the window is $W = 10s$. The effective sample rate is
limited by the record memory $N_\max$ (`max_points`):

```math
f_s = \min\!\left(f_\mathrm{set},\; N_\max / W\right), \qquad N = f_s W, \qquad \Delta t = 1/f_s
```

so a 5 GS/s scope with 20 000 points runs at 5 GS/s up to 400 ns/div and drops to 2 MS/s at
1 ms/div, as a real instrument does. Internally the analog signal is computed on a
[time grid](engine.md#5-synthesize-paths-on-a-time-grid) of $\Delta t/k$ with
$k = \lceil 6 f_\mathrm{BW}\Delta t\rceil$ so the front end is resolved (on slow time bases only
just before each sample, which reads the same), then *point-sampled* at the sample instants with no
anti-alias filter. A component at frequency $f$ therefore appears at the folded frequency

```math
f_\mathrm{alias} = \left|f - f_s\,\mathrm{round}(f/f_s)\right|
```

A 9 MHz sine sampled at 10 MS/s reads 1 MHz; a 10 MHz sine sampled at 10 MS/s collapses to a flat
line. Keep $f_s \gt 2 f_\mathrm{BW}$ for faithful traces. A pulse shorter than the sample interval
shows only when a sample falls on it: at 1 ms/div the samples are 0.5 µs apart, so one in a hundred
of a single-photon detector's 5 ns click pulses shows, at its full 1 V.

**Time bins for clicks.** A single-photon detector is simulated in equal time bins over the whole
record, `time_bin` long (1 ns by default). Fast time bases use shorter ones by themselves. Shorter
bins are more accurate for fast light and short dead times, and slower: a sweep takes about 4 s at
1 ms/div. For a pattern, set half a symbol or less, 0.5 ns at 1 GBd. From 2 ms/div on, a sweep has as
many bins as phoq allows, 20 million, so they get longer. The report then warns that clicks may be
missing.
[What the length of a bin decides](engine.md#6-detectors) has the details, also for a detector class
of your own.

**Noise.** The photodiode's shot noise (density $2qI$) and thermal noise ($4k_BT/R$) pass through
its bandwidth like the signal, so their RMS is $\sqrt{2qIB}$ and $\sqrt{4k_BTB/R}$ with $B$ its
noise bandwidth; the scope's front end then narrows it, so the displayed noise RMS falls
roughly as $\sqrt{f_\mathrm{BW}}$ when the bandwidth is reduced — the usual reason to switch a
20 MHz limit in. It is the same on every time base, since each sample is an instantaneous value.

**Triggering.** The trigger instant, $t = 0$, sits mid-screen: five divisions of pre-trigger show. A
sweep looks at the bench from the [lab clock](#the-lab-clock) on or, if that is later, from where
the last one ended. As on a real scope, the screen up to the trigger fills first. Then *sync* takes
the laser's next pulse and *edge* the next rising crossing of the level on the source channel;
*free* waits for nothing. The edge trigger first searches a window as long as the record; with no
crossing there, it simulates fresh signal from where the search stopped, twice as long each time, so
edges further apart than the screen is wide still trigger every sweep, whatever the source. One
sweep searches at most `EDGE_SEARCH` = $2^{18}$ simulated points, which bounds the time it takes.
Each stretch also holds a record's worth of signal around its search, so the signal searched depends
on the settings: 12 to 26 µs at the default 1 GHz, 5 GS/s, by time base, but as little as 2 µs at
8 GHz or 4 µs at 50 GS/s; a long record at a high bandwidth spends all of it on its first window.
The display marks the trigger instant with a triangle at the top and, for edge mode, the level with
a "T" arrow on the right edge.

The edge trigger sees every sample of the ADC, also those that the memory does not keep on a slow
time base, and the samples kept sit where one falls on the trigger instant. A 5 ns click pulse
triggers at 100 µs/div, too, where they are 50 ns apart, and shows at $t = 0$. One case falls short
of a real scope. Beyond 3 µs/div, at the default bandwidth and memory, light on a photodiode or a
balanced detector and the voltage of a generator are simulated only next to the samples kept. There
a shorter pulse triggers only if a sample falls on it: of 2 ns pulses 39 % do at 10 µs/div and 4 %
at 100 µs/div. If a search finds nothing there, the report says how rarely the trigger looked. A
faster time base or a larger memory (`max_points`) catches more.

A real scope samples each moment once, and phoq's search does not. Where a stretch ends without an
edge, the next one simulates the last of that signal again, as much as the screen shows before the
trigger. A single-photon detector keeps its clicks there, but the noise of a photodiode or a
balanced detector is drawn anew. A scope that triggers on noise can therefore show an edge left of
the trigger that came after it was armed, but did not trigger it. A real scope never does. It
happens on up to 5 % of the sweeps with the trigger at mid-screen and on up to 16 % with it at the
right edge, most often when the noise crosses the level about once per screen.

**When no trigger comes** in that much signal, the trigger mode (`trigger_mode`) decides, as on a
real scope:

- **Auto** draws the sweep all the same, and the status reads Auto. In the lab the next one starts
  at the lab clock again, so the screen is always live. An edge rarer than some 40 000 per second at
  the default settings, such as a click of a detector with a few thousand dark counts per second,
  then comes and goes.
- **Normal** draws only sweeps with a trigger. Until one comes, the last one stays on the screen,
  and the scope searches on from where it stopped: it misses no signal, however rare the edge. The
  status reads WAIT, with how much signal it has searched and how far it is behind the lab clock.
  After a trigger the next search starts at the lab clock. What came in between is lost, as a real
  scope misses signal while it rearms.

The search is far slower than real time, since every point of the signal is simulated. In a second
the lab searches some 0.2 ms of signal behind one photodiode and 2 ms behind a dark single-photon
detector: a 500 Hz laser triggers about every 7 s, and dark counts of 3 kHz three times a second.
More channels, light that interferes, and a higher bandwidth and sample rate slow it down, to 0.1 ms
behind a delay-line interferometer and 0.01 ms at 20 GHz and 50 GS/s.

A **single shot** (`arm()`, `single()`, the SINGLE button) waits the same way in either mode, keeps
that one record and stops. A change of the scope's own settings starts the wait again at the lab
clock. Its channels' scales and offsets and the other parts' settings do not, since it still waits
for the same trigger. If none can come, because the source channel has no input or *sync* finds no
pulsed laser, the report says so.

In a script, `acquire()` in Normal mode and `single()` wait for 2 s at most, or for as long as
`runner.timeout` says. That is the computer's time, as in a VISA timeout. Then they raise a
`TimeoutError` that says how much signal they searched, and the next call goes on from there:

```python
osc.set(trigger="edge", trigger_level=1e-3, trigger_mode="normal")
runner = Runner(setup, seed=1)
runner.timeout = 10
runner.acquire(osc)    # the next edge, if it comes within 10 s of searching
```

**H-pos** (`h_position`) moves the record from the trigger instant, for *sync* and *edge* alike: the
screen shows H-pos − 5 div to H-pos + 5 div after the trigger instant (free run, with no trigger
instant, ignores it). For *edge*, every stretch searched also holds the record wherever H-pos puts
it, so the record and the edge that triggered are one stretch of signal: a beat note keeps its phase
from sweep to sweep, and a single-photon detector stays dead after the click that triggered. That
holds as far from the edge as `EDGE_SEARCH` again reaches, 26 µs at the default settings up to
400 ns/div but about 5 µs at 8 GHz and 50 GS/s, and can make a sweep take up to about twice as long
as an untriggered one at H-pos 0. Further out, the record is simulated on its own, from H-pos after
the trigger instant: a pulse train, an AWG's pattern or a beat note still sits where it should, but
noise and clicks are drawn anew.

**Measurements.** Mean, min, max, peak-to-peak and RMS come from the full record. Frequency is
measured from hysteretic mid-level crossings (±20 % of the swing) when the signal is clean and
well sampled (swing > 8× the sample-to-sample noise estimate); otherwise from the spectral peak
with parabolic interpolation, accepted only if that line carries over 20 % of the AC power and
makes at least two cycles in the record — so a coarsely sampled or aliased sine still reads its
(aliased) frequency. A single pulse or edge reads none: the crossings find one rise, and its
power sits in the lowest FFT bin (one cycle per record). A real scope reads none there either, as
it needs a complete cycle on screen. Noise reads none while its swing stays within 8× the
sample-to-sample estimate. Noise that the front end smooths, noise in a long record and data
patterns pass as clean: the crossings time their edges, and the reading jumps from sweep to
sweep. Records longer than 2 000 points are drawn as a min/max envelope per screen column; the
numbers always use every sample.

**ADC.** With `adc_bits` > 0, each channel is digitized: 2^bits levels across the screen's 8
divisions about its offset, and samples off the screen read the end codes. `ScopeResult.codes(ch)`
returns the integer codes. At 0, the default, samples are exact.

**Not modeled:** ADC non-linearity and interleaving errors, equivalent-time sampling, trigger jitter
and holdoff, a trigger that sees light and generator voltages between the samples of a slow time
base, a search that samples each moment only once (above), probe loading, and an edge-triggered
record's tie to its edge further than `EDGE_SEARCH` away (noise, clicks). On the modulators: the
electrodes' capacitance and velocity mismatch, which make a real EOM a low-pass on its drive (the
generator's voltage is applied instantaneously); bias drift and its controller; chirp of
single-drive devices.

### RF spectrum analyzer

**What it shows.** At every frequency $f$ of the span, an electrical spectrum analyzer (ESA)
displays the power of its input inside the resolution bandwidth (RBW) around $f$, in dBm into its
50 Ω input:

```math
L(f) = 10\log_{10}\frac{\int S(f')\,|H_\mathrm{RBW}(f'-f)|^2\,df'}{1\ \mathrm{mW}}
```

with $S$ the one-sided power spectral density of the input [W/Hz]. A photodiode drives the input
with a current, so $S = R_\mathrm{in} S_i$; a generator drives it with a voltage, $S = S_v/R_\mathrm{in}$.
Two consequences an experimentalist uses all the time:

- a sine of amplitude $A$ shows a line of $A^2/2R_\mathrm{in}$, whatever the RBW;
- noise shows $S \cdot B_N$, with $B_N$ the RBW filter's noise bandwidth, so the noise floor moves
  10 dB per decade of RBW, and the density is $L - 10\log_{10}\mathrm{RBW}$ in dBm/Hz.

`units` picks what the screen shows: **dBm**, the power in the RBW above; **dBm/Hz**, that density
(a tone then moves with the RBW); or **dBc/Hz**, the density over the DC power at the input,
$S/P_\mathrm{DC}$ with $P_\mathrm{DC} = V_\mathrm{DC}^2/R_\mathrm{in}$. On a photodetector's output,
noise and DC pass through the same gain and divider, so dBc/Hz is the RIN of the detected light:

```math
\frac{S}{P_\mathrm{DC}} = \left(\mathrm{RIN} + \frac{2q}{I} + \frac{S_\mathrm{dark}}{I^2}\right)|H(f)|^2 + \frac{\mathrm{DANL}}{P_\mathrm{DC}}
```

the excess RIN, the shot-noise RIN, the detector's floor and the analyzer's, not corrected for the
detector's response $H(f)$ (Obarski and Hale's $C(f)$). An RF analyzer blocks DC, so on the bench
$V_\mathrm{DC}$ comes from a voltmeter or the detector's readout; phoq's analyzer reads it ahead of
its DC block. A DC smaller than the input's AC (the light off, a generator's sine) is no reference,
and the screen says so. The reference level is in the display units, and a change of units moves it so the
trace keeps its place. `SpectrumResult.level` stays dBm in the RBW and `psd()` W/Hz whatever the
units; `dc_power` is the dBc/Hz reference, so `psd()[1] / dc_power` is the RIN spectrum.

**How phoq computes it.** A swept-tuned analyzer mixes the input down with a swept local
oscillator, filters it with the RBW filter, detects the envelope and smooths it with the video
bandwidth. An FFT analyzer samples, windows, transforms and averages. For stationary signals both
estimate the same $L(f)$; phoq takes the FFT route, as modern analyzers do below a few MHz of
span:

1. **Input.** AC-coupled (the DC photocurrent is blocked), impedance $R_\mathrm{in}$ (`input_impedance`,
   50 Ω). A photodiode's current becomes $v = i R_\mathrm{in}$.
2. **Anti-alias and sampling.** The signal is computed on a
   [time grid](engine.md#5-synthesize-paths-on-a-time-grid) at $4f_s$, low-passed by a polyphase
   FIR and decimated to $`f_s = 2.56\,f_\mathrm{stop}`$. Unlike the oscilloscope's point sampling,
   signals above the span do not fold into it. A single-photon detector's clicks are simulated in
   bins of `time_bin` at most, as on the oscilloscope.
3. **RBW is the record length.** Each FFT uses $N$ samples under a Hann window, whose
   equivalent noise bandwidth is $1.5 f_s/N$; phoq sets $N = 1.5 f_s/\mathrm{RBW}$, so one record
   lasts $1.5/\mathrm{RBW}$. The FFT is zero-padded four times, keeping a tone's level within
   0.1 dB wherever it falls between bins.
4. **Scaling.** $P_k = 2|X_k|^2 / (R_\mathrm{in}(\sum w_n)^2)$ gives a tone its true power and noise
   $S\cdot\mathrm{RBW}$: the RBW here is a noise bandwidth (an analog Gaussian RBW filter's noise
   bandwidth is about 1.06× its −3 dB width).
5. **Averaging.** Within a sweep, the video bandwidth (`vbw`) smooths the noise, as an analyzer's
   video filter does: $K$ records, 50 % overlapped (Welch), are power-averaged, with
   $`K = 0.475\,\mathrm{RBW}/\mathrm{VBW} + 0.62`$ (rounded), the count whose scatter matches a
   one-pole video filter on the power scale, after a Gaussian RBW filter. FFT analyzers emulate the
   VBW the same way. The noise trace then fluctuates by about $4.3/\sqrt{K}$ dB, and its level
   stays; an analyzer with its video filter on the log scale scatters 15–20 % more and reads noise
   2.5 dB low (see [Checked against the literature](../README.md#checked-against-the-literature)). With
   `auto_vbw`, VBW = RBW: one record. Across sweeps, the trace can be written fresh each sweep,
   averaged, or held at its maximum (`trace`). The trace average counts sweeps up to `sweep_count`
   (100, R&S's Sweep Count) and then runs on, as an analyzer's does in continuous sweep: each new
   sweep weighs 1/`sweep_count`, so the trace still follows a change on the bench. A parameter
   sweep (`Runner.sweep`) clears the trace at each step, so each reading holds that value alone.
6. **Display.** `points` frequencies from `start_freq` to `stop_freq`. Each point takes the bins in
   its bucket through the `detector`: *peak* (the largest: tones read right even when a bucket is
   wider than the RBW), *RMS* (`rms`, the mean power: right for noise) or *sample*. An analyzer's
   RMS detector takes its samples over its dwell on the point, so a slower sweep smooths it. phoq
   has no sweep time: its samples are the bins in the bucket and the records of the sweep. R&S's
   Average detector, a voltage average that reads noise 1.05 dB low, is not modeled. The top line is
   `ref_level`, in the display units (`units`), with `db_per_div` over ten divisions.
7. **Instrument noise.** The displayed average noise level (`noise_floor`, dBm/Hz, at 0 dB input
   attenuation) is added at the input as white noise; the photodiode's shot noise $2qI$ and thermal
   noise $4k_BT/R$ come on top, as on the bench. The input attenuator ahead of the first mixer
   raises that floor dB for dB, and the IF gain makes up for its loss, so a signal keeps its level.
   With `auto_attenuation`, as on an analyzer, the attenuation follows the reference level: the
   least of 0, 10, … 70 dB that keeps a tone at the top of the screen (in dBm, whatever the units)
   at or below `max_mixer_level`, −10 dBm, at the mixer. At the default Ref 0 dBm that is 10 dB,
   so the floor sits 10 dB above `noise_floor`. A reference level far above the signal can bury a
   detector's noise under the analyzer's: lower it, or set `attenuation` by hand.
   `SpectrumResult.attenuation`, the screen's header and the read-outs show the attenuation in use.
8. **Measurements.** The peak (frequency, level), the median of the trace (the noise floor when
   signals cover little of the span), the −3 dB width around the peak, the frequency where the
   trace has fallen by $N$ dB, the power integrated over the span (in dBc/Hz, relative to the DC:
   the RIN integrated over the span, in dBc), and, when the peak sits at the
   start of the span as a self-homodyne beat does, a Lorentzian fit (`fit_lorentzian()`).
   `fit_self_homodyne(tau_d)` fits the self-homodyne spectrum for any delay, below. Several
   sweeps combine with `SpectrumResult.average(results)`, and `Runner.average_spectrum(esa,
   component, param, values)` steps a parameter (a phase shifter) and averages the sweeps, each
   on a cleared trace so that every value weighs the same whatever the trace mode.

The cost of a sweep is about $`3.84\,f_\mathrm{stop}/\mathrm{RBW}\times(K+1)/2`$ samples (×4 before
decimation), so a narrow RBW over a wide span is slow, as on a real analyzer, and so is a narrow
VBW.

### Laser linewidth by delayed self-homodyne

phoq's laser phase is a Wiener process, $\langle(\phi(t+\tau)-\phi(t))^2\rangle = 2\pi\Delta\nu|\tau|$,
which gives a Lorentzian optical spectrum of full width $\Delta\nu$ (`linewidth`) and a coherence
time $\tau_c = 1/\pi\Delta\nu$. A delayed self-homodyne measures $\Delta\nu$ without a narrower
reference laser: a coupler splits the light, one arm runs through a delay $\tau_d$ (a fiber spool),
a second coupler recombines the arms on a photodiode, and the ESA looks at the photocurrent. The
review by J.-Q. Chen et al., *Sensors* 24, 3656 (2024), [doi:10.3390/s24113656](https://doi.org/10.3390/s24113656),
covers this method (§2.2, Fig. 1b) and its relatives; the section references below are to it.
With $P_1$ and $P_2$ the powers each arm brings to the detector:

```math
i(t) = \mathcal{R}\left[P_1 + P_2 + 2\sqrt{P_1P_2}\cos\!\big(\theta + \phi(t) - \phi(t-\tau_d)\big)\right]
```

For $|\tau| \lt \tau_d$ the two phase increments in $\phi(t+\tau)-\phi(t)$ and
$\phi(t+\tau-\tau_d)-\phi(t-\tau_d)$ cover disjoint intervals, so they are independent. When
$\tau_d \gg \tau_c$ the arms are mutually incoherent, the bias phase $\theta$ washes out, and the
photocurrent's autocovariance and one-sided spectrum are

```math
C_i(\tau) = 2\mathcal{R}^2P_1P_2\,e^{-2\pi\Delta\nu|\tau|}, \qquad
S_i(f) = \frac{4\mathcal{R}^2P_1P_2}{\pi}\,\frac{\Delta\nu}{\Delta\nu^2 + f^2}
```

The RF spectrum is the optical lineshape convolved with itself, a Lorentzian of half width
$\Delta\nu$ centered at 0 Hz. In homodyne (no frequency shift) it folds about DC, so **the −3 dB
frequency equals the laser linewidth**. The heterodyne version, with an acousto-optic shift
$f_\mathrm{AOM}$, shows the same Lorentzian around $f_\mathrm{AOM}$ with a full −3 dB width of $2\Delta\nu$.
The level falls 20 dB at $`f = \sqrt{99}\,\Delta\nu \approx 9.95\,\Delta\nu`$. This is the review's rule
that the beat is twice as wide as the laser (§2.2; §2.3.1 for the heterodyne case), and its
"−20 dB width divided by $2\sqrt{99}$" (§2.3.4), which is $\sqrt{99}$ on a one-sided homodyne trace.
For phoq's laser, which has white frequency noise only, a Lorentzian fit
$S_0/(1+(f/\Delta\nu)^2) + S_\mathrm{floor}$ uses the whole trace and is the most robust estimate. On
a real laser, 1/f frequency noise adds a Gaussian component that widens the −3 dB width most and
the −20 dB width least; the review therefore measures at −20 dB, or fits a Voigt profile that
separates the Lorentzian part (§2.3.4, Fig. 3, after M. Chen et al., *Opt. Express* 23, 6803 (2015)).
The integral of $S_i$, $2\mathcal{R}^2P_1P_2$, checks the arm balance: it is largest for $P_1 = P_2$.

**With a reference laser.** The heterodyne method beats the laser under test against a second,
frequency-offset laser (§2.1, Eq. (4), Fig. 2). Lorentzians convolve, so the beat is a Lorentzian
at the offset with full width $\nu_t + \nu_r$: twice the linewidth for two equal lasers, the tested
linewidth for a much narrower reference. Two phoq `Laser`s at the same wavelength with different
`detuning` reproduce it: fitted full widths of 197, 100 and 79 kHz for 100 + 100, 100 + 1 and
60 + 20 kHz (`fit_lorentzian(center=None)`).

**Choosing the delay.** For any delay, averaged over the bias phase $\theta$ (or around
$f_\mathrm{AOM}$ in the heterodyne version), the spectrum is the Lorentzian above times a fringe term
(§4.2.1, Eqs. (28)–(31), after L. Richter et al., *IEEE J. Quantum Electron.* 22, 2070 (1986)):

```math
S_i(f) = \frac{4\mathcal{R}^2P_1P_2}{\pi}\,\frac{\Delta\nu}{\Delta\nu^2+f^2}\Big\lbrace 1 - e^{-2\pi\Delta\nu\tau_d}\Big[\cos 2\pi f\tau_d + \frac{\Delta\nu}{f}\sin 2\pi f\tau_d\Big]\Big\rbrace
```

plus a coherent line at the center of weight $e^{-2\pi\Delta\nu\tau_d}$ (at 0 Hz in homodyne, where the
AC-coupled input blocks it). The fringes have period $1/\tau_d$ and depth $e^{-2\pi\Delta\nu\tau_d}$, the
coherence left between the arms. Averaged over eight settings of a `PhaseShifter` in the short arm,
phoq's spectrum matches this expression in absolute level to 0.07 dB rms from 20 kHz to 1.5 MHz,
for 0.3 km (fringe depth 0.40) and for 1 km (0.046). Below about 1 %
($`\tau_d \gt 0.73/\Delta\nu \approx 2.3\,\tau_c`$) the fringes are lost in the averaging noise and the
lineshape is the Lorentzian; the review asks for a delay above six coherence times (§2.3.3), which
keeps the depth below 0.25 % in any of the conventions for $\tau_c$. Conventions differ: here
$\tau_c = 1/\pi\Delta\nu$, the decay time of the field correlation; the review writes $\Delta\nu = 1/\tau_c$
in §2.2 and $e^{-\tau_0/\tau_c}$ in Eq. (10). The depth $e^{-2\pi\Delta\nu\tau_d}$ is convention-free.

In the limit $\tau_d \ll \tau_c$ the interferometer is a frequency discriminator: it turns frequency
noise into intensity noise, $`\phi(t)-\phi(t-\tau_d) \approx 2\pi\tau_d\,\delta\nu(t)`$, and with the
review's Eq. (20), $S_{\Delta\varphi}(f) = 4[\sin(\pi f\tau_d)/f]^2 S_F(f)$ for white frequency noise
$S_F = \Delta\nu/\pi$, the beat spectrum at quadrature becomes

```math
S_i(f) \propto \Delta\nu\,\frac{\sin^2(\pi f\tau_d)}{f^2}
```

a sinc² with nulls at multiples of $1/\tau_d$ whose width is set by the delay, not by the laser:
the −3 dB point sits at $0.443/\tau_d$, and the linewidth is overestimated. For 100 kHz the delay
must exceed 7.3 µs, about 1.5 km of SMF-28 (19 µs, 3.9 km, by the six-coherence-time rule); 10 km
gives $e^{-31}$.

**Choosing the analyzer settings.** RBW ≤ Δν/10, so the RBW filter does not widen the line; a
span of at least 20 Δν, so the wings and the floor are both on screen; the *RMS* detector and
a VBW of RBW/100 or less, or a trace average, because the beat is noise, not a tone. The review
makes the same points about the analyzer's resolution and sweep time, and asks for repeated
measurements reported with their mean and standard deviation (§4.1).

**Try it.** `examples/linewidth_homodyne.py` builds the bench above — a 100 kHz laser, two 50:50
couplers, a 10 km spool, an attenuator that gives the short arm the spool's loss, a photodiode and
the analyzer at 0–2 MHz, RBW 5 kHz, VBW 1 Hz, RMS detector — and measures:

```bash
phoq run examples/linewidth_homodyne.py --plot dsh.png
```

```
laser linewidth 100 kHz (coherence time 3.18 µs); delay 49 µs = 15 τc, coherence left e^(−2πΔν·τd) = 4.3e-14

  Lorentzian fit       Δν =  99.7 kHz  (-0.3 %)
  −3 dB point          Δν =   100 kHz  (+0.0 %)
  −20 dB point / √99   Δν =   100 kHz  (+0.2 %)

The delay must beat the coherence time (VBW 2 Hz each):
    spool        τd  τd/τc coherence        fit      −3 dB
    0.3 km   1.47 µs    0.5       0.4    137 kHz    298 kHz
    0.6 km   2.94 µs    0.9      0.16    142 kHz    204 kHz
      1 km    4.9 µs    1.5     0.046    101 kHz    108 kHz
      2 km   9.79 µs    3.1    0.0021    100 kHz   98.2 kHz
     10 km     49 µs   15.4   4.3e-14    100 kHz   99.6 kHz
     25 km    122 µs   38.5   3.9e-34   99.9 kHz   92.1 kHz
```

The measured spectrum matches $S_i(f)$ above in absolute level to within about 0.3 dB from 1 kHz
to 1 MHz. Two lessons from the numbers: the −3 dB point of a noise-like trace scatters by several
per cent even at VBW 2 Hz, over a thousand records a sweep (it is one crossing on a flat top), so
fit the whole trace; and a delay shorter than about two coherence times reports the delay's sinc²
instead of the laser (0.3 km: the −3 dB point sits at $0.443/\tau_d$ = 301 kHz). `phoq serve
examples/linewidth_homodyne.py` shows the same bench live: the analyzer's trace keeps averaging,
the window marks the −3 dB point and reports the Lorentzian half width.

**Narrow lines: 1 kHz and 100 Hz.** Five coherence times are 1.6 ms of delay for 1 kHz, 330 km of
fiber: one spool, and the Lorentzian fit works. For 100 Hz they are 16 ms, 3,300 km and over 600 dB
of loss, beyond any spool (500 km at most here, and the tracer drops paths below −180 dB) and any
bench without amplifiers. The way out is a delay shorter than the coherence time and a fit of the
expression above with the known delay, `fit_self_homodyne(tau_d)` (the review's coherent-envelope
methods, §4.2, rest on the same Eqs. (28)–(31)). Two conditions make it work:

- **Average over the bias phase.** The expression is the average over $\theta$, and phoq's fiber
  phase does not drift as a bench's does. The θ-dependent part varies as $\cos 2\theta$ and
  $\sin 2\theta$, so spectra taken at θ and θ + π/2 (a `PhaseShifter` in the short arm,
  `Runner.average_spectrum`) cancel it. One phase alone is biased either way, by tens of per cent.
- **Show several fringes.** For $\tau_d \ll \tau_c$ the linewidth only sets the fringe depth
  $e^{-2\pi\Delta\nu\tau_d}$, so the span must cover several periods $1/\tau_d$.

`examples/linewidth_narrow.py` measures both lasers. The short arm is left unattenuated: over
hundreds of km a balanced pair would sit below the analyzer's floor, while the beat scales as
$\sqrt{P_\mathrm{short}P_\mathrm{long}}$. The analyzer sits at the least VBW, 1 Hz, which at an RBW
of 10 Hz is only five records a sweep, so the script averages 60 sweeps at each bias phase (10 at
1 kHz), as a trace average would on the bench.

```bash
phoq run examples/linewidth_narrow.py --plot narrow.png
```

```
1 kHz laser, coherence time τc = 318 µs
    spool   loss  τd/τc  depth     RBW     span  short-delay fit     one θ Lorentzian     −3 dB
    100 km   19 dB   1.54   0.05  100 Hz   20 kHz           996 Hz  1.01 kHz   1.03 kHz  1.25 kHz
    200 km   38 dB   3.08   0.00  100 Hz   20 kHz         1.01 kHz  1.01 kHz   1.01 kHz  1.03 kHz
    400 km   76 dB   6.15   0.00  100 Hz   20 kHz         1.01 kHz    987 Hz   1.01 kHz    955 Hz

100 Hz laser, coherence time τc = 3.18 ms
    spool   loss  τd/τc  depth     RBW     span  short-delay fit     one θ Lorentzian     −3 dB
     50 km   10 dB   0.08   0.86   10 Hz 20.4 kHz           102 Hz   33.1 Hz     654 Hz  1.71 kHz
    100 km   19 dB   0.15   0.74   10 Hz 10.2 kHz           100 Hz   68.7 Hz     367 Hz    866 Hz
    200 km   38 dB   0.31   0.54   10 Hz  5.1 kHz           101 Hz   35.6 Hz     217 Hz    449 Hz
    500 km   95 dB   0.77   0.22   10 Hz 2.04 kHz          99.4 Hz     66 Hz     129 Hz    214 Hz
```

At 1 kHz every column agrees once the delay passes a few $\tau_c$. At 100 Hz only the short-delay
fit on phase-averaged spectra finds the laser, from 50 km (a tenth of a coherence time) up; the
Lorentzian and the −3 dB point report the delay instead. In `phoq serve
examples/linewidth_narrow.py` the analyzer window still shows the plain Lorentzian half width,
which assumes $\tau_d \gg \tau_c$; the short-delay fit runs from Python.

**What the model leaves out.** Only white frequency noise: real lasers also have 1/f (flicker)
frequency noise, which adds a Gaussian part that grows with the delay and turns the lineshape into
a Voigt profile (§2.3.4, §4.1). Perfect polarization overlap: a real setup needs a polarization
controller in one arm (or Faraday mirrors, §2.3.2), and a mismatch scales the beat by the overlap.
No low-frequency environmental noise: on a bench, temperature and vibration add noise near 0 Hz,
right under the homodyne beat. That is why the self-heterodyne, which moves the beat to
$f_\mathrm{AOM}$, is the more common method (Table 1, §3.2, §4.2); phoq has no acousto-optic frequency
shifter yet, so only the homodyne version can be built. No dispersion, nonlinearity or Rayleigh
backscattering in the spool (§5 notes double Rayleigh scattering distorts the lineshape).

### Laser intensity noise and shot noise

`Laser(rin_db_hz=…)` gives a laser relative intensity noise above the shot noise limit, its excess
RIN (**Excess RIN** in the lab): a white one-sided PSD of δP/P̄ in dBc/Hz. The noise is the laser's
own, the same on all its paths and for every instrument. Shot noise is drawn at
detection, so a photodiode reads $`S_I = \mathcal R^2\bar P^2\,\mathrm{RIN} + 2q\bar I + 4k_BT/R`$.
`examples/laser_noise.py` measures both with a PDB450C at 10⁵ V/A and the spectrum analyzer:

```
laser (excess RIN −135 dBc/Hz) → VOA → 50:50 ─┬─ 1 m → INPUT+    BPD-1 (PDB450C, 10⁵ V/A)
                                              └─ 1 m → INPUT−    RF OUTPUT → spectrum analyzer
```

| Measurement | Expected | phoq |
| --- | --- | --- |
| Dark | (NEP·ℜ)² = −236.2 dB re 1 A²/Hz | −236.2 dB |
| One input: fit of a·I + b·I², 1.8–28 µA | b = RIN = −135 dBc/Hz, a = 2q | −135.03 dBc/Hz; q to −1.8 % |
| Both inputs, 4 µA to 1.1 mA | the difference at 2q(I₊ + I₋) | within ±0.4 dB; q to −0.9 % |
| The same 1.1 mA on one diode | 20 dB above the shot noise | 20.2 dB |
| Dark-noise clearance at 1.1 mA | shot over amplifier noise | 21.7 dB |

One input bends from the shot noise to the laser's intensity noise at 2q/RIN = 10 µA. The
difference current stays at the shot noise, because the RIN reaches both diodes alike and cancels
to the CMRR residue. The two diodes' shot noises are uncorrelated and do not cancel.
[examples/laser_noise.md](../examples/laser_noise.md) explains where each noise enters phoq's code,
checks the terms against the RP Photonics articles, and has the full tables and plot.
[tutorial-laser-noise.md](tutorial-laser-noise.md) does the same measurements by hand in
the 3D lab, with no Python: the floor, shot noise, RIN read in dBc/Hz, balanced detection and its
CMRR limit, the analyzer's RBW, and an open spare port.
`tests/test_laser_noise.py` checks the photodiode against $`2qI + 4k_BT/R + \mathrm{RIN}\,I^2`$
to 0.1 dB, the variance of δ per bin, and that the noise is shared by every path.

## Server API

`phoq serve …` starts FastAPI. Interactive docs are at `/docs`.

| Method | Path | |
| --- | --- | --- |
| GET | `/api/catalog` | component types, ports, parameter specs, part presets per type, and whether a type is one per setup (`singleton`) |
| GET | `/api/presets`, `/api/presets/{id}` | part presets (`?component=`, `?vendor=`, `?q=`); one in full with provenance, limits and unsupported specs |
| POST | `/api/instruments/{name}/clear` | restart a spectrum analyzer's trace averaging or max hold |
| POST | `/api/components/{name}/preset` | `{id}` applies a preset (`generic` for the class defaults) |
| GET | `/api/state` | the setup: its own settings, components, parameters, connections |
| GET | `/api/report` | mean powers, currents, warnings, per laser the back-reflection and its strongest source, and the room temperature controller's reading (`room`: temperature, setpoint, lab clock and where it comes from, room time) |
| POST | `/api/components` | `{type, name?, params?}` adds a part |
| PATCH | `/api/components/{name}` | `{params}` sets attributes (422 on invalid values) |
| PATCH | `/api/setup` | `{params}` sets how the bench's power meters average: `averaging_time`, `time_bin` |
| DELETE | `/api/components/{name}` | removes it and its connections |
| POST | `/api/connections` | `{a, b}` connects ports (409 if either is in use) |
| POST | `/api/disconnect` | `{port}` |
| POST | `/api/instruments/{name}/autoset` | oscilloscope autoset |
| POST | `/api/instruments/{name}/single` | arm an oscilloscope for a single shot, or cancel one that still waits |
| POST | `/api/run` | acquire all instruments once (409 if an oscilloscope waited for its trigger in vain) |
| POST | `/api/save` | write the autosave file now |
| GET | `/api/export/python`, `/api/export/json` | the setup as code or JSON |
| GET | `/api/export/bom` | the setup's bill of materials, as Markdown |
| GET | `/api/export/schematic` | the setup as a 2D schematic, as SVG |
| GET / POST | `/api/tasks` | analysis tasks; POST `{path}` loads a script's `@task` functions |
| POST | `/api/tasks/{name}/{action}` | `restart`, `stop`, `start` or `clear` a task |
| WS | `/ws` | streams `state`, `report`, `frame` (~15/s), `wait` while an oscilloscope waits for its trigger (how much signal it has `searched` and how far it is `behind` the lab clock [s]), `counter` (~1/s), `console` (task output) and, with every frame of the simulation, `time`: `elapsed`, the wall clock since the session started [s], `clock`, the lab clock of that frame [s], `clock_source`, where it comes from, and `limit`, the most frames per second |

## Development and releases

```bash
uv sync --all-extras && uv run pytest -q
```

The lab's number boxes, the oscilloscope's screen and the read-outs in the top bar run in the
browser, so their checks are Node.js scripts, `numfield`, `scope` and `util.test.mjs` in `tests/js`.
pytest runs them where Node.js 18 or newer is installed and skips them elsewhere;
`node tests/js/numfield.test.mjs` runs one alone.

The docstrings are reStructuredText, which `phoq docs` reads with Sphinx: ` ``code`` `, a role such
as `` :class:`~phoq.Fiber` `` for a reference, `::` before an indented equation or example, and a
docstring under each constant or attribute. `tests/test_docs.py` builds the reference and fails on
a docstring that doesn't parse or a reference that leads nowhere.

`tools/extremes.py` tests the physics at the ends of every instrument's settings: 10 ps to 1 ms
pulses, 1 MHz to 50 GHz bandwidths, 1 ps to 10 s per division. It compares some 13 000 readings with
theory of its own in about two minutes. Some are off today, from limits of the model and errors
still open, so after a change compare with a run before it:

```bash
uv run python tools/extremes.py --save before.jsonl      # before the change
uv run python tools/extremes.py --against before.jsonl   # after it: what came right, what went off
```

Name instruments or grids to run only those, such as `scope` or `tagger.rate`; `--list` shows them
all. `--report` writes a Markdown report with the settings at which each grid is off.

To release: set `version` in `pyproject.toml`, commit, tag it `vX.Y.Z` and push the tag. The
publish workflow checks that the tag matches the version, runs the tests, builds the sdist and
wheel with `uv build` and uploads them with PyPI *trusted publishing*, so no token is stored in
GitHub. One-time setup: on PyPI (Account → Publishing) add a trusted publisher for the project
`phoq` with this repository, workflow `publish.yml` and environment `pypi`, and create the `pypi`
environment under the repository's Settings → Environments.
