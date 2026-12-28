# COW with a vacuum decoy sequence, up to a bound on the phase error rate

`examples/cow_vacuum` runs the variant of Gao, Xie, Gu, Liu, Weng, Li, Yin & Chen, *Simple security
proof of coherent-one-way quantum key distribution*, arXiv:2107.09329v5 (2023). The zero-error
attack keeps the coherence between neighboring pulses that the visibility checks, so the paper stops
relying on the visibility. Alice adds one state, and the security figure becomes an upper bound
$E_p^u$ on the phase error rate, computed from what the monitoring line counts for each state she
sent. The hardware does not change.

The package stops at the sifted key, its bit error rate $E_b$ (the QBER) and $E_p^u$. Error
correction and privacy amplification are not implemented, and the paper's key rate, Eq. (6), appears
only in `bound.py`, to choose μ and to check its figures. No attack is simulated here.

```bash
phoq run --protocol cow_vacuum --blocks 20
```

```bash
phoq serve --protocol cow_vacuum
```

```bash
uv run phoq run examples/cow_vacuum/settings.py --plot settings.png   # one wrong setting at a time
```

**The states.** A pair takes two time slots: bit 0 is |0⟩|α⟩, bit 1 is |α⟩|0⟩, decoy sequence 1 is
|α⟩|α⟩ and decoy sequence 2, the new one, is |0⟩|0⟩. The data detector D_T reads the bit from the
time of arrival: T_0 is the slot where bit 0 has its pulse, and T_1 the other. (The paper's Sec. III
calls T_0 the earlier moment, but its states and its Eq. (4) need it this way. Only the label
differs.) A delay-line interferometer (DLI), one slot unbalanced, mixes a pair's two pulses in the
pair's second slot, to D_M0 (constructive) and D_M1.

**The bound.** The X-basis error rate of the paper's virtual protocol needs the gains of
$|0_x\rangle \propto |0\rangle|\alpha\rangle + |\alpha\rangle|0\rangle$, which nobody can send. Its
Eq. (A2) writes that state with the two decoy sequences and $|\beta,\beta\rangle$, the part of
|α⟩|α⟩ with a photon in both pulses. Cauchy's inequality bounds the cross terms by gains Alice and
Bob count, and $Q_{\beta\beta} \le 1$ is all that is known of the rest. `bound.terms` splits the
resulting Eq. (7) into three parts that add up to $E_p^u$, each pointing at different settings:

| Part | What it is | What raises it |
| --- | --- | --- |
| `beta` | \|β,β⟩'s own gain, bounded with $Q_{\beta\beta} \le 1$, and its cross term with \|α,α⟩ at D_M0 | too high a μ for the transmittance |
| `M0` | what the \|α,α⟩ and \|0,0⟩ gains at D_M0 leave unexplained of a single pulse's, and \|β,β⟩'s cross term with \|0,0⟩ there | a modulator's leak, lost interference, dark counts |
| `M1` | \|α,α⟩ and \|0,0⟩ clicks at D_M1, which should be dark, and their cross terms with \|β,β⟩ | the laser's phase noise, the DLI's phase, dark counts |

On a perfect bench (no leak, no dark counts, full interference) `M0` and `M1` go to zero, and `beta`
is what is left: the cost of μ at this transmittance.

With quiet detectors `beta` is most of it, and it grows with μ/η whatever Bob measures. So μ has to
fall with the transmittance, which is where the paper's $R \propto \eta^2$ comes from. The bound also
stands well above the error it bounds: at μ = 0.02 and η = 0.8 the true X-basis error rate is 0.003
and $E_p^u$ is 0.169. The visibility does not see any of this: at `examples/cow`'s μ = 0.5, V on this
bench is still 0.990, while Eq. (7) gives about 1,000, which bounds nothing.

**The bench.** The parts of `examples/cow` (30 dB modulator) over 5 km instead of 25, with InGaAs/InP
SPADs: the MPD PDM-IR preset (`mpd/pdm-ir`), free-running, at 25 % PDE, 250 Hz of dark counts,
which at this clock is 2.5·10⁻⁷ per slot, and 200 ps FWHM of timing jitter, with a 40 µs hold-off.
The datasheet quotes that PDE at 7 V of excess bias in fixed-gate mode, those dark counts at 2 V and
a 100 µs hold-off, and that jitter at 4 V, so a unit at full PDE counts more dark counts and jitters
less (100 ps at 7 V). The paper's simulation has 80 %, $p_d$ = 10⁻⁸, no hold-off and no jitter, and
gives no clock rate, decoy shares or μ. Here the clock is 1 GHz, each of the four states takes 25 %
of the pairs, μ = 7.2·10⁻⁴, about 700 times below `examples/cow`'s, and Bob's tap sends 29 % of the
light to the data line: where Eq. (6) peaks on this bench, at 7.7·10⁻⁷ per bit pair, or 190 bit/s.
Another distance, modulator or detector needs its own: `best_mu(setup, p)` finds it, and
`COWParams(mu=0)`, the default, takes it. `build()` then sets Alice's VOA for it, and `theory()`,
`run()` and both parties use it (`with_best`). `best_mu` looks for the peak of Eq. (6), with the
paper's f = 1.1 and the $E_b$ that `theory()` expects. With no key at any μ, as on this bench at
25 km, it takes the μ of the lowest $E_p^u$, 3.7·10⁻⁴ there; with the ID281 and its 30 ns hold-off
it is 3.2·10⁻³ here. Where even the lowest $E_p^u$ lies at the edge of its search, at μ = 10⁻⁷, no μ
helps, and it warns, in each party's console too. That is the case with a Si SPAD at 650 nm
(`excelitas/spcm-aqrh-16-fc`), where these 5 km of fiber lose 37 dB.
`COWParams(t_b=0)`, also the default, picks Bob's tap the same way (`best_tap`), in whole percent,
and `build()` puts that coupler in: where Eq. (6) peaks, each tap at `mu`, or at its own best μ when
`mu=0` too. With no key at any tap, as on this bench at 25 km, it keeps the 50/50 coupler. With the
ID281 it takes 48 % at 25 km and 27 % at 75 km, where a 50/50 tap gives no key; at μ = 4·10⁻⁴ held
fixed, 63 % at 25 km.


Bob reads his tagger as a bench does, from a time stamp per click. He folds the stamps onto Alice's
slots (`phoq.timing.fold`), which tells him each click's slot and where in the slot it fell, so his
click window can be the half of each slot that holds the pulse. That drops half of the dark counts
and the modulator's leak in the other half. The jitter costs the window some signal: a pulse fills
its half slot, so 6.8 % of its clicks are stamped beyond each edge, and the window keeps 86.4 %.
A click outside the window still blinds its detector for
40,000 slots, because every click counts, read or not. So `theory()` takes each detector's open
fraction from its count rate: 63 % on D_T, 68 % on D_M0 and 87 % on D_M1, which count 9.4, 8.0 and
3.3 kHz. D_M0 is the constructive port, and is hit about three times as often as D_M1 in every slot,
not only those Bob reads.

The stamps are still partly the simulator's. The tagger's bins, half a slot each, one symbol of the
modulator, are sampled on two sub-bins each (`SUB_BINS`), so a click is stamped where in its bin the
photon arrived, plus the detector's jitter; the tagger adds no jitter of its own. And the tagger's
delay compensation puts the center of the first pulse at time zero on its clock, so Bob never has
to find t₀, which a bench does once per session from its clicks or a sync channel.

Two other things differ from `examples/cow`. One slot is 1 ns, or 0.20 m of fiber, so the arms of the
DLI differ by a 0.25 m cord instead of 0.5 m, and the delay line in the short arm takes back the
224 ps that gives too much. Its 330 ps of travel covers clocks from 889 MHz to 1.26 GHz; `build`
refuses any other, which needs other cords. And a fixed 30 dB attenuator stands ahead of Alice's VOA,
because −10 dBm and the VOA's 80 dB limit stop at μ = 1.1·10⁻³. A block of 200,000 pairs takes 0.7 s
on an idle core, half of it for the second sub-bin.

**The protocol, per block:**

1. Bob reduces each pair to one event, inside his click window: D_T in T_0 or T_1, or D_M0 or D_M1
   in the pair's second slot. If several clicked he takes one at random, the paper's squashing rule.
   With `all_open`, he first drops the events of every pair that begins while one of his detectors
   may still be in its hold-off, and announces those pairs (below).
   He announces the pairs with a data-line event, but not the slot, and the monitoring events with
   their detector. He also announces the monitoring clicks at the boundaries, the pairs' first
   slots, except beside a data-line event, where such a click would say something about that bit.
2. Alice flags the data-line events on decoys, which leave the key, discloses her bits at a random
   10 % of the rest, and publishes the gains: per state she sent, the events at D_M0 and D_M1 over
   the pairs Bob kept. She also publishes the boundary clicks where both pulses were sent.
3. Bob answers with his bits at the sample. Both laptops show the same tally: $E_p^u$ with its
   counting error and its three parts, $E_b$, the sifted bits, the rare counts, and V inside the
   pairs and at the boundaries, neither of which is in the bound.

**What the real bench costs.** The paper's gains put all of a pair's light into the interference:
2μ(1 − t_B)η at D_M0 for |α,α⟩. A passive one-slot DLI holds half of that in the pair's second slot,
and the rest meets the neighboring pairs' pulses. At 5 km and this bench's 29 % tap, with μ chosen to
maximize Eq. (6) at each step, or to minimize $E_p^u$ where no μ gives a key, and with the paper's
detectors down to the 30 dB modulator:

| Model, adding one effect per row | μ | $E_p^u$ | $Q$ (sifted per bit pair) |
| --- | --- | --- | --- |
| The paper's model, this bench's fiber and tap | 3.0·10⁻² | 0.233 | 3.9·10⁻³ |
| One-slot DLI | 1.5·10⁻² | 0.235 | 1.9·10⁻³ |
| The DLI's 3.8 dB excess loss | 5.9·10⁻³ | 0.237 | 7.7·10⁻⁴ |
| 1 MHz laser | 5.6·10⁻³ | 0.239 | 7.3·10⁻⁴ |
| 40 dB modulator | 5.0·10⁻³ | 0.248 | 6.5·10⁻⁴ |
| 30 dB modulator | 3.4·10⁻³ | 0.264 | 4.4·10⁻⁴ |
| The SPADs' 25 % PDE | 1.1·10⁻³ | 0.269 | 4.3·10⁻⁵ |
| Their 250 Hz of dark counts | 1.0·10⁻³ | 0.341 | 4.2·10⁻⁵ |
| Their 40 µs hold-off | 5.1·10⁻⁴ | 0.328 | 1.5·10⁻⁵ |
| Their 200 ps timing jitter | 4.1·10⁻⁴ | 0.401 | 1.3·10⁻⁵ |
| A 0.5 ns click window | 7.2·10⁻⁴ | 0.310 | 1.6·10⁻⁵ |

Down to the 30 dB modulator $E_p^u$ hardly moves because μ absorbs each loss, so the cost is in the
sifted key: 8.8 times less, about 110 kbit/s at the real clock. Eq. (6) reaches 10⁻⁸ at 68 km there,
or 73 km with a 40 dB modulator, each distance at its own best μ and tap, against 103 km in the
paper's model at $e_a$ = 0.

The SPADs' dark counts leave a key at 5 km, but only just: 10 bit/s. The |0,0⟩ gain enters Eq. (7)
through its square root, and μ cannot rise to drown it without raising `beta`. Read over the whole
slot, $E_p^u$ is 0.327 at its lowest, and Eq. (6) reaches 10⁻⁸ only to 5.2 km, or 9.9 km with a
40 dB modulator. The hold-off then ends the key at every μ: at 1.0·10⁻³ it adds 0.012 to the bound
and takes 45 % of the sifted key. Their 200 ps of timing jitter costs more read whole. A bit's pulse
fills its half slot, and the jitter stamps the 6.8 % of its clicks that come early in the slot
before, the other bit's: $E_b$ rises from 0.014 to 0.066 and $E_p^u$ to 0.40. The click window drops
those clicks, with half of the dark counts and of the leak, at the cost of the 13.6 % of each
pulse's clicks stamped outside it. It brings $E_p^u$ down to 0.310 and $E_b$ to 0.006, and the key
back. $E_p^u$ now stays below 1/2 up to 20 km, and Eq. (6) reaches 10⁻⁸ at 10 km, or 14 km with a
40 dB modulator. Without the jitter the window would give 0.292, 24 km, 14 km and 17 km.

Three of these steps go beyond the paper. It does not discuss the light a passive DLI leaves out of
the pair's slot; the proof only asks for measured gains, so this package takes it as loss inside the
monitoring line, which is its own reading. The proof assumes exact vacuum: with a modulator's leak,
Eq. (7) is a formula evaluated on counted gains, not a proven bound. And its detectors have no
memory: with a hold-off, a click depends on Bob's earlier clicks, and Eq. (7) is again only evaluated.
`theory()` follows the jitter across the windows' edges (`spills`), and `tests/test_cow_vacuum.py`
checks it against runs with and without the click window, at 200 and 500 ps.

**All three detectors open.** Each detector's hold-off blinds that detector alone, so a pair can
begin with D_T blind and the monitoring line open: on this bench D_T is blind in 37 % of the slots,
D_M0 in 32 % and D_M1 in 13 %. Weier et al. (New J. Phys. 13, 073024, 2011) turned such a difference
into an attack on BB84 with passive basis choice. Dim pulses, sent just before the signal and
outside Bob's time window, can leave all of his detectors but one in their hold-off through the
signal, so the detector left tells Eve the bit while Bob's error rate barely changes. Their
countermeasure is to use only the events in which all detectors were active.
`COWParams(all_open=True)` applies it to whole pairs, since a pair is what gives an event here: Bob
drops a pair's events when one of his three detectors may still be in its hold-off as the pair
begins (`blind_pairs`).

Bob tells that from his time stamps and the hold-off he sets, `dead_time`, where Weier et al.
suggest monitoring each detector's state through its bias voltage. Every click counts, read or not,
because the blinding pulses arrive outside the time window, where Bob reads nothing. A click drops
the 20,000 pairs after its own. That is the hold-off in whole slots, one slot more than
`theory()`'s, because where in its slot the click fell and the timing jitter can move its stamp by
up to a slot, then in whole pairs, so that a click in either slot drops the same pairs. The click's
own pair stays, since its hold-off begins inside it, although that detector is blind for the rest
of the pair. So whether a pair is kept depends only on clicks before it, never on what Alice sent
in it. A session's first 20,001 pairs are dropped too, since Bob cannot see a click from before the
session, and with a block period those of every block, since he records nothing between the blocks.

Bob announces the pairs he dropped, as runs, and Alice divides each state's events by the pairs of
that state he kept. In a kept pair all three detectors are open, so the gains are those of a bench
with no hold-off, and so is the bound: $E_p^u$ = 0.304 at μ = 7.2·10⁻⁴, as with `dead_time=0`, against
0.310 without the rule, and as with no hold-off it is lowest at μ = 4.1·10⁻⁴. The cost is in the
key: Bob keeps 37 % of the pairs, the product of the three open fractions, so $Q$ falls from
1.61·10⁻⁵ to 9.50·10⁻⁶ per bit pair sent, or 2.57·10⁻⁵ per bit pair kept, and Eq. (6) from
7.7·10⁻⁷ to 5.3·10⁻⁷. The runs show which pairs follow a click, never in which slot it fell. After a
click on D_T they run one pair longer, so that a monitoring click at the next boundary, which
depends on that pair's bit, cannot lengthen a run. The rule drops events only: the boundary clicks,
which stay out of the bound, are announced as before.

With the ID281's 30 ns hold-off (`detector="idq/id281-standard-1550"`, `dead_time=30e-9`), 99.6 % of
the pairs find all three detectors open, and $E_p^u$ stays at 0.142. The rule is off by default. It
removes the difference between the lines but not the memory: which pairs Bob drops still depends on
his earlier clicks. Counting the gains over the pairs kept takes that selection as fair, since it
cannot depend on what Alice sent in a pair. That is this package's reading, and Eq. (7) is still
only evaluated.

**Which setting is wrong.** The expected reading of the default bench, at μ = 7.2·10⁻⁴ and its 29 %
tap, and what one wrong setting does to it:

| Setting | $E_p^u$ | `beta` | `M0` | `M1` | V |
| --- | --- | --- | --- | --- | --- |
| Default | 0.310 | 0.162 | 0.111 | 0.038 | 0.984 |
| No click window | 0.418 | 0.147 | 0.193 | 0.078 | 0.955 |
| μ = 2·10⁻³ | 0.444 | 0.322 | 0.081 | 0.041 | 0.989 |
| 40 dB modulator | 0.284 | 0.162 | 0.085 | 0.037 | 0.984 |
| 25 dB modulator | 0.347 | 0.162 | 0.147 | 0.038 | 0.984 |
| DLI 30° off its fringe | 0.414 | 0.158 | 0.135 | 0.120 | 0.824 |
| 10 MHz laser | 0.338 | 0.161 | 0.116 | 0.060 | 0.949 |
| No phase shared between pulses | 0.865 | 0.126 | 0.313 | 0.426 | 0.000 |
| Dark counts at 600 Hz, the datasheet's maximum | 0.372 | 0.159 | 0.149 | 0.063 | 0.967 |
| Hold-off of 100 µs, the datasheet's | 0.323 | 0.178 | 0.101 | 0.044 | 0.980 |
| No timing jitter | 0.287 | 0.150 | 0.104 | 0.033 | 0.985 |

![E_p^u stacked from beta, M0 and M1 for each setting, then each part on one scale: μ moves beta far more than any fault does, the modulator, the click window and dark counts move M0, and the DLI, the laser and dark counts move M1](../../docs/images/cow-vacuum-settings.png)

*`settings.py --plot`: the table, with $E_p^u$ stacked from its three parts, then each part on one
scale with the default dashed. Without `--plot`, `settings.py` prints the table.*

The modulator's leak matters more than its power suggests, because it adds to a pulse in amplitude:
√ε of the pulse's field against ε of its photons. The row with no shared phase uses a very broad
laser (`linewidth=10e9`), which does to the monitoring line what a gain-switched source does.

**The boundaries between pairs.** A pair's first slot holds its first pulse and the second pulse of
the pair before, and half of all monitoring clicks land in these slots. They stay out of Eq. (7),
which needs a gain per state Alice sent. Half of the time a |0,0⟩ pair's first slot holds the pair
before's pulse, so crediting these clicks to a pair would take $Q_{00}$ at D_M1 from 5·10⁻⁹ to
1.1·10⁻⁵ with the paper's detectors, and $E_p^u$ from 0.148 to 0.647. `examples/cow` counts them in
its V. Here they give a second V outside the bound, where both pulses were sent. On a healthy bench
it reads what V reads, from as many clicks, so it doubles the statistics for aligning the DLI, and
the settings above move both alike.

It parts from V at a phase break between pairs. A phase modulator at Alice's output that gives each
pair a new random phase keeps a pair's two pulses in step, so the gains, $E_p^u$ and V stay where
they are, and only the boundaries see it: at μ = 0.5 with no hold-off, 12 blocks read V = 0.997
inside the pairs and −0.003 at the boundaries (10,252 and 10,159 clicks). The paper's proof does not
rely on this coherence, so the bound is not expected to react.

**Reading it.** The single-process reference `run()` keeps both records in one place and compares
every figure with `theory()`, which computes the gains from the traced losses, the DLI's phase, the
laser's coherence and the modulator's leak:

```python
from phoq.loading import import_source

cv = import_source("examples/cow_vacuum")
print(cv.run(blocks=20, seed=4).summary())
```

```
COW with vacuum decoys over 5 km, μ = 0.000721, decoys 0.25 + 0.25, t_B = 0.29, 4,000,000 pairs (8,000,000 slots at 1000 MHz)
sifted 28: Q 1.401e-05 (expected 1.606e-05) · E_b 0.0000 on the whole sifted key (expected 0.0060)
E_p^u 0.322 ± 0.230 (expected 0.310): |β,β⟩ 0.135, M0 0.188, M1 0.000 (expected 0.162, 0.111, 0.038)
|α,α⟩ at D_M0 17, D_M1 0 · |0,0⟩ at D_M0 0, D_M1 0 · V 1.0000 (expected 0.9838, not in the bound)
boundaries where both pulses meet: D_M0 13, D_M1 0 · V 1.0000 (expected 0.9838, not in the bound)
```

The ± is the counting error: each of the eight counts moved by its Poisson σ, and by one count when
it is zero. It is not a finite-key term. The paper's bound is asymptotic, and a block holds about
1.6 sifted bits, 0.88 |α,α⟩ clicks at D_M0 and 0.007 at D_M1, so a short run is far from that limit.
It tends to read low while the rare gains count zero, and high once one of them counts a click.
Here they count none and M1 reads 0, but M0 reads high. At the expected counts the counting error is
0.22 after 20 blocks (14 s), 0.025 after 1,000 (12 minutes) and 0.012 after 5,000 (an hour).

Over 2,000 blocks, eight seeds of 250 (400 million pairs), the sifted bits and every monitoring
count are within 0.9σ of what `theory()` expects, but the errors in the sifted key read low: 8
against 19, 2.5σ. The seeds' readings (seeds 1 to 8) spread by 0.06 against the 0.05 expected at
250 blocks:

| Quantity | Counted | Expected |
| --- | --- | --- |
| $Q$ | 1.59·10⁻⁵ | 1.61·10⁻⁵ |
| $E_b$ on the whole sifted key | 0.0025 (8 of 3,189) | 0.0060 |
| \|0,α⟩ events at D_M0, D_M1 | 479, 550 | 477, 538 |
| \|α,0⟩ events at D_M0, D_M1 | 481, 519 | 477, 538 |
| \|α,α⟩ events at D_M0, D_M1 | 1,765, 12 | 1,766, 14.4 |
| \|0,0⟩ events at D_M0, D_M1 | 13, 8 | 10.5, 10.9 |
| Boundary clicks where both pulses meet, at D_M0, D_M1 | 1,797, 17 | 1,766, 14.4 |
| V inside the pairs, at the boundaries | 0.986, 0.981 | 0.984, 0.984 |
| $E_p^u$ | 0.316 ± 0.018 | 0.310 |
| `beta`, `M0`, `M1` | 0.162, 0.122, 0.032 | 0.162, 0.111, 0.038 |

![E_p^u and the key rate of Eq. (6) against distance: run() as dots with ±1σ bars, from 1 m to 10 km on the PDM-IR SPADs and to 70 km on the ID281, theory() as lines, and the paper's model dashed](../../docs/images/cow-vacuum-distance.png)

*`run()` against `theory()` over distance, at the μ and tap that `best_mu` and `best_tap` pick for
each distance. The key rate is Eq. (6) on each reading, and the bars are ±1σ from the counts.*

The comparison with the paper is in the main README, under
[Checked against the literature](../../README.md#checked-against-the-literature).
