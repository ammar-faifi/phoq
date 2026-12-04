# SPAD clicks on the spectrum analyzer

A hands-on tour of what the clicks of a single-photon avalanche diode (SPAD) look like on an RF
spectrum analyzer, done entirely in phoq's 3D lab: no Python. A pulsed laser, attenuated to far
below a photon per pulse, lights a SPAD, and the analyzer looks at the SPAD's click output. You see
the laser's clock as a line on a pedestal, find what sets how far the line stands out, watch the
dead time split it into copies, and then see the whole comb up to 1.25 GHz, shaped by the
detector's output pulse and thinned by its timing jitter.

Every reading quoted below is what the lab shows for these settings, to within a few tenths of a
dB. The clicks are random, and on the first bench they are few: a sweep's record holds about eight
of them, so even an average of 100 sweeps wanders by about ±0.2 dB. The physics of each bench is in
the docstrings of [examples/spad_tones.py](../examples/spad_tones.py) and
[examples/spad_comb.py](../examples/spad_comb.py), and the analyzer's in
[docs/README.md, "RF spectrum analyzer"](README.md#rf-spectrum-analyzer). The detector terms (dead
time, hold-off time, dark count rate, timing jitter, saturation) follow [RP Photonics][rp-spd].

**Contents**

1. [Open the lab](#1-open-the-lab)
2. [The bench](#2-the-bench)
3. [Read the detector first](#3-read-the-detector-first)
4. [The clock's line](#4-the-clocks-line)
5. [The line against the RBW](#5-the-line-against-the-rbw)
6. [A saturated SPAD](#6-a-saturated-spad)
7. [The comb, DC to 1.25 GHz](#7-the-comb-dc-to-125-ghz)
8. [The output pulse's nulls](#8-the-output-pulses-nulls)
9. [Timing jitter](#9-timing-jitter)
10. [What to remember](#10-what-to-remember)

## 1. Open the lab

```bash
uv run phoq serve examples/spad_tones.py
```

Open <http://localhost:8000>. The script builds the bench, because three of its settings are not
on the lab's lists: the SPAD's 40 µs dead time, the analyzer's 50.13 MHz stop frequency and the
second attenuator's 61.94 dB (its slider moves in 0.5 dB steps). A list offers its fixed steps and
the current value, so once you leave one of these settings, only a restart of the server brings it
back. Sections 3 to 5 leave them alone; section 6 moves the attenuator for good, so it comes last
on this bench. The lab autosaves your edits to `examples/spad_tones.json`; add `--no-save` to start
from the script's bench every time.

Section 7 moves to a second bench, built by [examples/spad_comb.py](../examples/spad_comb.py).

## 2. The bench

```
laser (pulsed, 50 MHz) → ATT 40 dB → VOA 61.94 dB → SPAD (PDM-IR)   SMA click out → analyzer
```

| Part | Settings, in the inspector |
|---|---|
| **Laser module** `LD` | Modulation **pulsed**; Average power **−10 dBm**; Wavelength **1550 nm**; Repetition / modulation rate **50 MHz**; Pulse width (FWHM) **100 ps** |
| **Variable attenuator** `ATT` | Attenuation **40 dB** |
| **Variable attenuator** `VOA` | Attenuation **61.94 dB** |
| **Single-photon detector** `SPD` | Part preset **MPD PDM-IR (SMF-28, desktop)**; Dead time **40 µs** |
| **RF spectrum analyzer** `ESA` | on the shelf |

Select the laser: its readouts include **Photons / pulse 1.56e+07**. Bringing that down to 5×10⁻⁴
at the SPAD takes 105 dB, more than one attenuator's 80 dB, hence the two. The preset gives the
detector its datasheet values: a detection efficiency of 0.25 at 1550 nm, a dark count rate of
250 Hz, 200 ps FWHM of timing jitter, and an **Output pulse width** of 10 ns, the length of the 1 V
pulse that each click puts on the SMA output. On the PDM-IR the dead time follows the hold-off
time, which its software selects from 1 µs to 3 ms. The preset's 100 µs is the hold-off at which
the datasheet quotes the dark count rate; this bench uses 40 µs. Under **Electrical
connections**, the detector's **SMA click out** goes to the analyzer's input, `ESA.inp`.

The instrument panel shows the analyzer, ESA; if it is hidden, click **Oscilloscope** in the top
bar. If it covers a part you want to select, drag it aside by its title bar, or click its **–** to
fold it to the title bar and its **+** to open it again. Its settings are Start **49.87** MHz,
Stop **50.1 MHz** (50.13 MHz, rounded), RBW **1 kHz**, VBW **Auto**, Detector **RMS**, Trace
**average**, Count **100**, Ref **0 dBm** and Scale **10 dB/div**: a ±130 kHz view around the
laser's 50 MHz clock, in 1601 display points.

The measurement box under the screen shows the **Peak level** and **Peak at**, the tallest point
of the trace, and the **Median level**: where noise covers most of the span, the noise power in one
RBW. A change on the analyzer restarts its average by itself; after a change anywhere else on the
bench, press **Clear trace** and check that **Sweeps** starts again from 1. Then read once it
reaches **100 / 100**, after about two minutes here: the clicks are few, and at 20 sweeps the Peak
level still scatters by ±0.7 dB and the Median level by ±0.4 dB.

## 3. Read the detector first

Select the detector. Its readouts include:

> Photons / pulse 0.0005; PDE at 1550 nm 0.25; Click probability 0.00013; Expected click rate
> 6.5 kHz

- **Photons / pulse** is μ, the mean photon number of a pulse at the detector. A laser pulse is a
  coherent state, so the SPAD detects it with probability 1 − e^(−ημ) ≈ ημ = 1.25×10⁻⁴, with
  η = 0.25. The dark counts add 250 Hz × 20 ns = 5×10⁻⁶ per pulse period: **Click probability
  0.00013**.
- **Expected click rate** is that probability times 50 MHz: 6.25 kHz from the light and 0.25 kHz of
  dark counts. It is the rate of a detector that is never blind. A live SPAD therefore waits on
  average W = 1/(ημ · 50 MHz) = **160 µs** for its next click from the light.
- After each click the SPAD is blind for its dead time, τd = 40 µs. It counts
  r = 1/(τd + W) = **5.0 kHz** of the light's clicks, not 6.25 kHz, and about 0.2 kHz of dark
  counts. The readout leaves the dead time out: it is not the count rate.

Two regimes follow:

- **W ≫ τd:** the dead time costs little, and r ≈ 1/W.
- **W ≪ τd:** the SPAD is **saturated**. It clicks almost as soon as it is live again, and r
  approaches 1/τd = 25 kHz whatever the light. Light that reaches phoq's detector while it is blind
  is lost and does not extend the dead time: in RP Photonics' terms, the detector is
  non-paralyzable.

This bench starts at W = 4τd.

## 4. The clock's line

The screen shows one line at 50 MHz on a flat pedestal:

| | Peak level, at 50 MHz | Median level |
|---|---|---|
| W = 4τd | **−73.4 dBm** | **−80.7 dBm** |

- **The line.** A SPAD clicks only where the pulses are: every click sits in one of the laser's
  slots, 20 ns apart. Which slots click is random, but every slot has the same chance, so on
  average the click output repeats every 20 ns, and a waveform that repeats every 20 ns has lines
  at 50 MHz and its multiples. The line is the laser's clock, carried by the clicks.
- **The pedestal.** That randomness is noise, spread over all frequencies: the shot noise of the
  clicks, as 2qI is a photocurrent's, with each click's pulse in place of the electron's charge.

Check both levels. Each click puts a 1 V, 10 ns rectangle on the output. Its spectrum is
P(f) = 1 V · w · sinc(fw), with w = 10 ns and sinc(x) = sin(πx)/(πx); at 50 MHz, sinc(0.5) = 2/π,
so P = 6.37 V·ns. Into the analyzer's 50 Ω:

- the line, 2(r·P)² / 50 Ω, is −73.9 dBm, with r = 5.0 kHz of the light's clicks;
- the pedestal, 2r·P²·RBW / 50 Ω, is −80.8 dBm, with r = 5.2 kHz, dark counts included.

Only the light's clicks keep time with the slots. The dark counts fall anywhere, so they add to the
pedestal and not to the line. The Median level agrees with the pedestal. The Peak level reads
0.5 dB above the line's −73.9 dBm because it also holds the pedestal under the line, in the same
RBW.

The ratio of the two is the line's margin, (r·P)² / (r·P²·RBW) = **r/RBW**: about 7 dB here. P
cancels, so the margin is the same at every multiple of the clock, which section 7 shows.

Look closer at the pedestal. Set Scale to **2 dB/div** and Ref to **−70 dBm**, and let the average
build up again: right beside the line the pedestal dips by about 2 dB, a division, and it recovers
about 10 kHz out. The dead time spaces the clicks out. Over times longer than τd + W they come more
regularly than at random, so their number in a long window varies less than a Poisson count does,
by the factor (W/(τd + W))² = 0.64, or −1.9 dB. Section 6 takes this to its end. Set Scale back to
**10 dB/div** and Ref to **0 dBm**.

## 5. The line against the RBW

Change the RBW and read again:

| RBW | Peak level | Median level |
|---|---|---|
| 500 Hz | −73.7 dBm | −83.7 dBm |
| 1 kHz | **−73.4 dBm** | **−80.7 dBm** |
| 2 kHz | −73.0 dBm | −77.7 dBm |
| 5 kHz | −71.9 dBm | −73.9 dBm |

The line is a tone: its power, −73.9 dBm, does not depend on the RBW. The pedestal is noise: it
rises 3 dB for every doubling of the RBW. So the margin r/RBW shrinks from 10 dB at 500 Hz to 0 dB
at 5 kHz, where the line has drowned. There the Peak level, which holds the line and the pedestal
under it, stands only 2 dB over the Median level, barely above the pedestal's own ripples.

To see a clock line in clicks, keep the RBW well under the count rate. A record lasts 1.5/RBW, and
the line stands out once each record holds several clicks. A wide RBW also makes the readings
wander more: at 5 kHz a record holds one or two clicks, and even after 100 sweeps the Peak level
scatters by about ±0.5 dB. A narrow one costs time instead: at 500 Hz each record, and each sweep,
is twice as long. Set the RBW back to **1 kHz**.

## 6. A saturated SPAD

Now give the SPAD more light. Set Ref to **−55 dBm** and Scale to **5 dB/div**, select the VOA,
and step its attenuation down, pressing **Clear trace** each time. The last column is read by eye
on the graticule, so its dB are approximate:

| VOA | Expected click rate | W | Count rate, 1/(τd + W) | Peak level | The screen |
|---|---|---|---|---|---|
| 61.94 dB | 6.5 kHz | 160 µs, 4τd | 5.0 kHz | −73.4 dBm | one line |
| 52 dB | 61.9 kHz | 16 µs, τd/2.5 | 17.8 kHz | −63.0 dBm | section 4's dip, now about 9 dB deep, and low humps about 20 kHz out, 8 dB under the line |
| 46 dB | 245 kHz | 4.1 µs, τd/10 | 22.7 kHz | −60.9 dBm | copies about 23 kHz apart, sinking outward: the first 3 dB under the line, the fifth 12 dB |
| 36 dB | 2.4 MHz | 0.42 µs, τd/100 | 24.7 kHz | −60.2 dBm | copies every 24.7 kHz, all within 1.5 dB of the line |

W is 1/(Expected click rate − 250 Hz): the dark counts left out.

- **At 36 dB the SPAD is saturated.** Once live, it clicks after half a microsecond on average, so
  its clicks come almost every τd + W = 40.4 µs: a clock of their own, at 24.7 kHz. That rhythm
  strobes the laser's clock, and it puts a copy of the line every 24.7 kHz on each side of it,
  nearly as tall as the line itself. The copies stand a little less than one division (26 kHz)
  apart: their spacing is the SPAD's count rate, read off the screen.
- **The line grows as r²,** from −73.9 dBm alone (section 4) to −60.2 dBm, 14 dB for five times
  the clicks. It can grow no further: the count rate cannot pass 1/τd = 25 kHz.
- **The pedestal falls,** although the SPAD clicks five times as often: the Median level reads
  −86.9 dBm, 6 dB under section 4's. A perfectly regular click train would be all lines and no
  noise. The short random wait W is all that is left of the randomness.
- **As W grows toward τd,** the random part of each interval grows and the rhythm blurs. The copies
  broaden and sink, the outer ones first, until only low humps are left.

On a real bench, copies of a clock line at the count rate mean a saturated detector, not a
modulated laser: add attenuation until they merge into the pedestal. Clock recovery from time
stamps meets the same copies; see
[Three SPADs behind a DLI at 1 GHz](../examples/README.md#three-spads-behind-a-dli-at-1-ghz).

## 7. The comb, DC to 1.25 GHz

Stop the server (Ctrl+C in its terminal) and serve the second bench:

```bash
uv run phoq serve examples/spad_comb.py
```

Reload the page once the server is up. This bench autosaves to `examples/spad_comb.json`; add
`--no-save` here too to start from the script's bench every time. It is the same chain, set for
many more clicks and a wide view:

| Part | Settings, in the inspector |
|---|---|
| **Variable attenuator** `ATT` | Attenuation **30 dB** |
| **Variable attenuator** `VOA` | Attenuation **55.92 dB** |
| **Single-photon detector** `SPD` | Dead time **1 µs**, the shortest the PDM-IR's hold-off allows |
| **RF spectrum analyzer** `ESA` | Start **0** MHz, Stop **1.25 GHz**, RBW **3 kHz**, VBW **Auto**, Detector **peak**, Trace **average**, Count **20**; 2001 display points |

Again three settings are off the lab's lists or its slider's steps, and this tutorial leaves them
alone: the analyzer's Stop and RBW, and the VOA. The detector reads **Photons / pulse 0.02** and
**Expected click rate 250 kHz**, so a live SPAD waits W = 4 µs: four dead times, as on the first
bench. It counts 1/(τd + W) = **200 kHz**, forty times as many clicks as section 4's. A sweep
here takes about four seconds, so the 20-sweep average fills in a minute and a half; it runs on
after that, and its readings wander by about ±0.2 dB.

The screen shows a comb: lines at 50, 150, 250 MHz and every odd multiple of 50 MHz, each on top
of an arch of pedestal. At every multiple of 100 MHz the trace dives toward the analyzer's own
floor, and the lines and the arches shrink together as the frequency rises.

| | Peak level, at 50 MHz | Median level |
|---|---|---|
| W = 4τd, 200 kHz of clicks | **−41.9 dBm** | **−77.7 dBm** |

Over this span the Median level is no single arch's level, but it follows the arches: when they
move, it moves with them.

The line checks as in section 4: 2(r·P)² / 50 Ω with r = 200 kHz is −41.9 dBm.

- **The comb.** The clicks keep time with the laser's 20 ns slots, so their spectrum has a line at
  every multiple of 50 MHz: the repetition spectrum.
- **The envelope.** Each click is the same 10 ns pulse, so everything on the screen is the clicks'
  spectrum times the pulse's, P(f)² ∝ sinc²(f · 10 ns). It is zero at every multiple of
  1/(10 ns) = 100 MHz, which takes the even lines and the pedestal there with it (section 8). The
  line at n × 50 MHz, for odd n, falls as 1/n²: the 150 MHz line stands 9.5 dB under the 50 MHz
  one, and the 1.15 GHz line, n = 23, 27 dB under, and 1.6 dB more for the jitter (section 9).
- **The margin.** Every line stands about a division, 10 dB, above its own arch, at 50 MHz as at
  1.15 GHz: P(f) cancels from the margin r/RBW (section 4).

But r/RBW is 200 kHz / 3 kHz, 18 dB, not 10. The rest goes to the **peak** detector. Each of the
2001 display points spans 625 kHz, about 200 RBWs, and peak shows the highest bin among them. A
line keeps its level, but noise shows its highest of a few hundred random values, about 8 dB above
its mean. Set **Detector** to **RMS**. The arches drop by 8 dB, the Median level with them, to
**−85.8 dBm**, and the lines all but vanish into them: RMS averages each line with the 200 RBWs of
pedestal in its display point, which dilutes it by 23 dB. The Peak level now reads **−56.0 dBm**,
a few MHz from DC: the top of the pedestal, where the envelope is 1. Set the Detector back to
**peak**. On a span this wide it is the one that shows the lines, and it reads noise high.

The margin grows with the count rate. Set the detector's **Dead time** to **10 µs** and press
**Clear trace**: with the same light it counts 1/(10 µs + 4 µs) = 71 kHz. The Peak level falls by
9 dB, to **−50.8 dBm**, as r². The arches fall half as far, as r: the Median level reads
**−82.3 dBm**, 4.6 dB down. So the lines stand about 4.5 dB less clear.
[spad_comb.py](../examples/spad_comb.py) also runs a 40 µs dead time: at 5 kHz of clicks, as on
the first bench, the comb drowns at this RBW. Set the Dead time back to **1 µs**.

## 8. The output pulse's nulls

The pulse's spectrum decides where the comb can be seen. Select the detector and change its
**Output pulse width**, pressing **Clear trace** each time:

| Output pulse width | Nulls at multiples of | Peak level | The screen |
|---|---|---|---|
| 10 ns | 100 MHz | −41.9 dBm, at 50 MHz | lines at the odd multiples of 50 MHz |
| 5 ns | 200 MHz | **−44.8 dBm**, at 50 MHz | lines at 100, 300, 500 MHz … too |
| 20 ns | 50 MHz | −41.8 dBm, near DC | no line at all, only arches 50 MHz wide |

A shorter pulse moves the nulls up and carries less area: at 50 MHz, P = 5 ns · sinc(0.25) =
4.50 V·ns against 6.37 V·ns, 3 dB less for the line and its pedestal alike. A 20 ns pulse puts a
null on every multiple of 50 MHz, and the whole comb vanishes. The Peak level then reads the
pedestal near DC, where the longer pulse puts more of its energy. The clicks still keep perfect
time with the laser; only the analyzer has lost sight of it.

Set the width back to **10 ns** and the laser's **Repetition / modulation rate** to **100 MHz**.
Every line now falls on a null of the 10 ns pulse, and the screen shows the arches alone: the Peak
level reads −47.8 dBm, near DC. The SPAD clicks just as often, because the light is the same: the
detector reads **Photons / pulse 0.01** and still **Expected click rate 250 kHz**. This is why both
benches clock at 50 MHz. The limit is the pulse's, not the clicks'. A time tagger reads the
clicks' time stamps, which carry no pulse shape, and finds a 100 MHz clock as easily as a 50 MHz
one. Set the rate back to **50 MHz**.

## 9. Timing jitter

Set **Start** to **1100** MHz. The span now holds two lines, at 1.15 and 1.25 GHz; the box's Peak
level reads the first, and the Median level the pedestal around them. Read them at the preset's
200 ps, then change the detector's **Timing jitter (FWHM)**, pressing **Clear trace** each time:

| Timing jitter (FWHM) | Peak level | Median level |
|---|---|---|
| 0 ps | −69.4 dBm, the line | −84.0 dBm |
| 200 ps, the preset's | **−71.1 dBm**, the line | **−84.0 dBm** |
| 1000 ps | −80.2 dBm, the top of the pedestal: no line | −84.0 dBm |

Each click lands off its slot by a random time, Gaussian with σ = FWHM/2.355. A line at f keeps
e^(−(2πfσ)²) of its power: for 200 ps, 1.6 dB less at 1.15 GHz, as the table shows, but only
0.003 dB less at 50 MHz; for 1 ns, 41 dB less at 1.15 GHz, and 6 dB less already at 450 MHz. The
Median level does not move. Jitter moves randomly placed clicks to other random places, where
they are as random as before, so the pedestal keeps its level: jitter takes from the lines alone,
the high ones first. Set Start back to **0** with the jitter still at 1000 ps: the lines fade from
about 300 MHz up, and none is left above 600 MHz. Set the jitter back to **200 ps**.

## 10. What to remember

| On the analyzer | Its level | Grows with | Shaped by |
|---|---|---|---|
| a line, at each multiple of the clock | 2(r·P(f))² / 50 Ω | r² | the pulse's P(f), and the jitter's e^(−(2πfσ)²) |
| the pedestal | 2r·P(f)²·RBW / 50 Ω | r and the RBW | the pulse's P(f) |
| copies of a line, at multiples of r | nearly the line's | — | appear when W ≪ τd |

- **The count rate** is r = 1/(τd + W), at most 1/τd. The Expected click rate readout is 1/W: it
  leaves the dead time out.
- **A line stands r/RBW above its pedestal,** at every frequency: keep the RBW well under the count
  rate.
- **Copies of a line at the count rate** mean a saturated SPAD, W ≪ τd.
- **The output pulse** puts nulls at multiples of 1/w. A clock there is lost to the analyzer, not
  to the time stamps.
- **Timing jitter** takes e^(−(2πfσ)²) off the lines and leaves the pedestal.
- **On a wide span** the peak detector shows the lines and reads the pedestal high; RMS reads the
  pedestal right and dilutes the lines.

[rp-spd]: https://www.rp-photonics.com/single_photon_detectors.html
