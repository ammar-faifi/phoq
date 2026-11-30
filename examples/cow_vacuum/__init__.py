"""Coherent one-way QKD (COW) with a vacuum decoy sequence, on the simulated hardware,
up to the sifted key and the bound on its phase error rate.

Gao, Xie, Gu, Liu, Weng, Li, Yin & Chen, "Simple security proof of coherent-one-way
quantum key distribution", arXiv:2107.09329v5 (2023). The hardware is that of the
original protocol (``examples/cow``); Alice adds one state, |0⟩|0⟩, and the security
figure is no longer a visibility but the upper bound E_p^u of Eq. (7), computed from
what the monitoring line counts for each state she sent. Physical layer (one
:class:`~phoq.Setup`; see ``common.build``)::

    ALICE-AWG ch1 ──────┐
    ALICE-LD (CW) → ALICE-IM → ALICE-ATT → ALICE-VOA → SPL → BOB-TAP

    BOB-TAP ─ t_B ───→ DT ──────────────┐
       └─── 1−t_B → DLI → DM0, DM1 ─────┴→ TAGGER

    DLI = [BOB-BS1 ⇒ short: PS + ODL ⇒ BOB-BS2]
                     long: VOA

Alice's intensity modulator carves her CW laser into pulses of μ photons, or blocks a
slot: bit 0 is (0, μ), bit 1 (μ, 0), decoy 1 (μ, μ) and decoy 2 (0, 0). Bob reads the
bit from the time of arrival on DT; the delay-line interferometer, one slot unbalanced,
mixes the two pulses of a pair in its second slot. Bob folds his time tagger's stamps
onto Alice's slots and reads only the half of a slot that holds the pulse; each pair
gives him at most one event.

Parties, each in its own file and its own process, talking over an authenticated public
channel:

* :class:`Alice` (:mod:`.alice`) draws the sequence, removes the decoys from Bob's
  data-line events, discloses a sample of her bits and counts the gains.
* :class:`Bob` (:mod:`.bob`) announces his events and answers with his bits at the
  sample.

``PARTIES`` and ``build()`` make this a protocol package: ``phoq run --protocol
cow_vacuum``. The single-process reference ``run()`` (one god's-eye view of every
record) and ``theory()`` are kept for tests. ``bound`` holds the paper's arithmetic.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from phoq.core import Setup
from phoq.runner import Runner
from . import bound
from .alice import Alice
from .bob import Bob
from .bound import Gains, phase_error, terms
from .common import (
    BINS_PER_PAIR,
    BIT0,
    BIT1,
    DECOY1,
    DECOY2,
    DM0,
    DM1,
    DT,
    M0,
    M1,
    NONE,
    NO_SPILL,
    STATES,
    SUB_BINS,
    T0,
    T1,
    COWParams,
    Port,
    Spill,
    Tally,
    Topic,
    account,
    announcements,
    best_mu,
    best_tap,
    blind_pairs,
    boundary_clicks,
    boundary_counts,
    build,
    calibrate,
    carving,
    click_rates,
    counting_error,
    describe,
    draw,
    events,
    flags_of,
    gains_of,
    jitter_spill,
    kept_share,
    monitor_table,
    occupied,
    one_event,
    open_fractions,
    pair_gains,
    pulse_photons,
    read_tagger,
    readouts,
    slot_clicks,
    spans_of,
    spills,
    theory,
    veto_pairs,
    windows,
    with_best,
    without,
)

PARTIES = [Alice, Bob]
"""Left to right on the lab table."""

params = COWParams()

__all__ = [
    "Alice",
    "Bob",
    "PARTIES",
    "BINS_PER_PAIR",
    "BIT0",
    "BIT1",
    "COWParams",
    "COWResult",
    "DECOY1",
    "DECOY2",
    "DM0",
    "DM1",
    "DT",
    "Gains",
    "M0",
    "M1",
    "NONE",
    "NO_SPILL",
    "Port",
    "SUB_BINS",
    "STATES",
    "Spill",
    "T0",
    "T1",
    "Tally",
    "Topic",
    "account",
    "announcements",
    "best_mu",
    "best_tap",
    "blind_pairs",
    "bound",
    "boundary_clicks",
    "boundary_counts",
    "build",
    "calibrate",
    "carving",
    "click_rates",
    "counting_error",
    "describe",
    "draw",
    "events",
    "flags_of",
    "gains_of",
    "jitter_spill",
    "kept_share",
    "monitor_table",
    "occupied",
    "one_event",
    "open_fractions",
    "pair_gains",
    "params",
    "phase_error",
    "pulse_photons",
    "read_tagger",
    "readouts",
    "run",
    "slot_clicks",
    "spans_of",
    "spills",
    "terms",
    "theory",
    "veto_pairs",
    "windows",
    "with_best",
    "without",
]


@dataclass
class COWResult:
    params: COWParams
    tally: Tally
    expected: dict
    alice_key: np.ndarray
    bob_key: np.ndarray
    dropped: int = 0
    """Pairs Bob dropped under ``all_open``, a detector blind as they began."""

    @property
    def kept(self) -> float:
        """Under ``all_open``, the share of the pairs Bob kept after the session's first
        ``max(veto_pairs(p))``, in which he keeps none: what ``theory()``'s ``"kept"``
        expects."""
        first = max(veto_pairs(self.params))
        rest = self.tally.pairs - first
        return 1 - (self.dropped - first) / rest if rest > 0 else float("nan")

    @property
    def e_b(self) -> float:
        """Error rate of the whole sifted key (god's-eye: both keys are in one
        place)."""
        return (
            float(np.mean(self.alice_key != self.bob_key))
            if self.alice_key.size
            else float("nan")
        )

    def summary(self) -> str:
        p, t, e = self.params, self.tally, self.expected
        split, want = terms(p.mu, t.gains), e["terms"]
        m = t.monitor
        return "\n".join(
            [
                (
                    f"COW with vacuum decoys over {p.distance / 1e3:.0f} km, μ ="
                    f" {p.mu:.3g}, decoys {p.decoy1} + {p.decoy2}, t_B = {p.t_b:g},"
                    f" {t.pairs:,} pairs"
                    f" ({2 * t.pairs:,} slots at {p.rate / 1e6:.0f} MHz)"
                ),
                (
                    f"sifted {t.sifted:,}: Q {t.q:.3e} (expected {e['Q']:.3e}) · E_b"
                    f" {self.e_b:.4f} on the whole sifted key (expected {e['E_b']:.4f})"
                ),
                (
                    f"E_p^u {t.phase_error(p.mu):.3f} ± {t.counting_error(p.mu):.3f}"
                    f" (expected {e['E_p^u']:.3f}): |β,β⟩ {split['beta']:.3f}, M0"
                    f" {split['M0']:.3f}, M1 {split['M1']:.3f} (expected"
                    f" {want['beta']:.3f}, {want['M0']:.3f}, {want['M1']:.3f})"
                ),
                (
                    f"|α,α⟩ at D_M0 {m[DECOY1, 0]:,}, D_M1 {m[DECOY1, 1]:,} · |0,0⟩ at"
                    f" D_M0 {m[DECOY2, 0]:,}, D_M1 {m[DECOY2, 1]:,} · V"
                    f" {t.visibility:.4f} (expected {e['V']:.4f}, not in the bound)"
                ),
                (
                    f"boundaries where both pulses meet: D_M0 {t.boundary[0]:,}, D_M1"
                    f" {t.boundary[1]:,} · V {t.boundary_visibility:.4f} (expected"
                    f" {e['V at boundaries']:.4f}, not in the bound)"
                ),
            ]
            + (
                [
                    f"pairs kept with all three detectors open, after the session's"
                    f" first {max(veto_pairs(p)):,}: {self.kept:.3f}"
                    f" (expected {e['kept']:.3f})"
                ]
                if p.all_open
                else []
            )
        )


def run(
    p: COWParams | None = None,
    blocks: int = 4,
    slots: int = 400_000,
    seed: int | None = None,
    setup: Setup | None = None,
) -> COWResult:
    """Single-process reference: prepare, record and sift ``blocks`` blocks with both
    records in one place; E_b is counted on the whole sifted key."""
    p = p or COWParams()
    setup = setup or build(p, slots)
    p = with_best(p, setup)
    runner = Runner(setup, seed=seed)
    im, awg, tagger = setup["ALICE-IM"], setup["ALICE-AWG"], setup["TAGGER"]
    tally, alice_key, bob_key, dropped = Tally(), [], [], 0
    # the run is the session: Alice's first pulse is where the tagger's clock stands
    t0 = tagger.position / tagger.bin_rate
    until = max(veto_pairs(p))
    for block in range(blocks):
        kind = draw(runner.rng, tagger.slots // BINS_PER_PAIR, p)
        awg.set_pattern("ch1", im.voltage_for(carving(occupied(kind))), 2 * p.rate)
        batch = runner.acquire("TAGGER")
        clicked = read_tagger(batch, block, p, t0)
        blind, until = blind_pairs(batch, block, p, until, t0)
        dropped += int(np.count_nonzero(blind))
        event, multi = events(without(clicked, blind), runner.rng)
        idx, bits, mon, det = announcements(event)
        sent = kind[idx]
        decoy = sent >= DECOY1
        keep = np.flatnonzero(~decoy)
        tally += account(
            kind.size,
            idx.size,
            decoy,
            multi,
            keep,
            sent[keep],
            bits[keep],
            monitor_table(kind, mon, det, flags_of(spans_of(blind), kind.size)),
            boundary_counts(kind, *boundary_clicks(clicked, event)),
        )
        alice_key.append(sent[keep].astype(np.int8))
        bob_key.append(bits[keep])
    return COWResult(
        p,
        tally,
        theory(setup, p),
        np.concatenate(alice_key),
        np.concatenate(bob_key),
        dropped,
    )
