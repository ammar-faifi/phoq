"""A CW laser and an intensity modulator biased at quadrature by a DC supply and driven
by an arbitrary waveform generator, with a scope watching the photocurrent next to the
drive, in a room whose temperature a second generator swings.

    # headless
    uv run phoq run examples/modulated_link.py
    # live 3D visualizer
    uv run phoq serve examples/modulated_link.py

The modulator has no settings of its own beyond Vπ: the supply's CH1 sits on its
``bias`` input and the generator's CH1 on its ``rf`` input. CH2 of the generator goes
straight to the oscilloscope so the drive can be seen next to the photocurrent.

Every part sits at the room's temperature, which RTC-1 sets: FG-2's CH1 on its MOD IN
swings it ±1 K about 23 °C, the reference temperature, every 1000 s. On this bench the
room moves the two patch cords' delay and phase, by 37.4 fs and 45.5 rad per meter and
kelvin, and the temperature T of PD-1's load resistor R, whose thermal noise has the
density 4kT/R, with k Boltzmann's constant. The script sets the lab clock,
``setup.clock``, to 100 s, where the room is 0.59 K above the reference and warming;
``phoq serve`` runs the clock with the wall clock instead. The modulator's bias point
holds: phoq models it as unaffected by the room, though on a bench it drifts with
temperature.
"""

import numpy as np

from phoq import (
    ArbitraryWaveformGenerator,
    DCPowerSupply,
    IntensityModulator,
    Laser,
    Oscilloscope,
    Photodiode,
    RoomTemperatureController,
    Setup,
)
from phoq.engine import trace

setup = Setup("Modulated link", seed=4)
laser = setup.add(Laser("LD-1", mode="cw", power_dbm=-6.0))
im = setup.add(IntensityModulator("IM-1"))
pd = setup.add(Photodiode("PD-1", bandwidth=5e9))
scope = setup.add(
    Oscilloscope("OSC-1", timebase=100e-9, ch1_scale=20e-6, ch2_scale=0.5)
)
fg = setup.add(ArbitraryWaveformGenerator("FG-1"))
# quadrature: the linear point
psu = setup.add(DCPowerSupply("PSU-1", ch1_voltage=im.v_pi / 2))
# the room: 1 K per volt on MOD IN, about its 23 °C setpoint
room = setup.add(RoomTemperatureController("RTC-1", gain=1.0))
fg2 = setup.add(ArbitraryWaveformGenerator("FG-2"))

setup.chain(laser, im, pd, scope)  # optical path, then PD → OSC ch1
setup.connect(psu.ch1, im.bias)  # DC bias
setup.connect(fg.ch1, im.rf)  # small-signal drive
setup.connect(fg.ch2, scope.ch2)  # monitor a copy of the drive
setup.connect(fg2.ch1, room.mod)  # the room's drive

# A 1 Vpp sine about quadrature modulates the power almost linearly.
fg.set(ch1_shape="sine", ch1_freq=10e6, ch1_vpp=1.0)
fg.set(ch2_shape="sine", ch2_freq=10e6, ch2_vpp=1.0)
# A 2 Vpp sine at 1 mHz swings the room ±1 K every 1000 s.
fg2.set(ch1_shape="sine", ch1_freq=1e-3, ch1_vpp=2.0)
# The lab clock [s]: 100 s into the swing, the room is warming.
setup.clock = 100.0

if __name__ == "__main__":
    print(setup.run().summary())
    print("IM:", im.info())
    print("RTC:", room.info())

    # Move the bias to the null and drive 0 → Vπ with a 30 % duty square wave: a pulse
    # carver.
    psu.ch1_voltage = im.v_pi
    fg.set(
        ch1_shape="square",
        ch1_freq=5e6,
        ch1_vpp=im.v_pi,
        ch1_offset=-im.v_pi / 2,
        ch1_duty=0.3,
    )
    print("\nas a pulse carver (bias at the null):")
    print(setup.run().summary())

    # Or load an 8-level staircase of transmissions, one symbol per 100 ns.
    psu.ch1_voltage = 0.0
    fg.set_pattern("ch1", im.voltage_for(np.linspace(1.0, 0.0, 8)), rate=10e6)
    scope.set(timebase=200e-9)
    print("\nwith a pattern:")
    print(setup.run().summary())

    # The room along one swing of FG-2, each number against the reference, 23 °C: how
    # much later the light reaches PD-1, and how much later CH1 follows the drive on
    # CH2. FG-1's aligned time base matched the drive to the light at 23 °C, so CH1
    # falls behind CH2 only by what the cord after IM-1 adds.
    print("\nthe room along the lab clock, against 23 °C:")
    print("    clock       room  light at PD-1  CH1 behind CH2  PD-1's load")
    for clock in range(0, 1001, 125):
        setup.clock = clock
        (path,) = trace(setup).paths[pd]
        (at_im,) = path.mod_drifts
        print(
            f"  {clock:5d} s  {room.temperature:6.3f} °C"
            f"  {path.drift * 1e15:+10.2f} fs  {(path.drift - at_im) * 1e15:+11.2f} fs"
            f"  {pd.load_temperature:9.3f} K"
        )
    per_k = path.delay_per_kelvin * 1e15
    print(
        f"2 m of cord move {per_k:.1f} fs/K and the load's thermal noise"
        f" {100 / pd.temperature:.2f} %/K: the room barely touches this link."
    )
    print("Where it bites, a DLI's phase walks with it: examples/odl_temperature.py.")
