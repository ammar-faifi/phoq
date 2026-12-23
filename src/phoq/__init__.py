"""phoq — a headless fiber-optics and quantum-communication lab.

Build an experiment from components, wire it, run it::

    from phoq import Setup, Laser, Fiber, Photodiode, Oscilloscope

    setup = Setup.from_chain(
        Laser(power_dbm=-7), Fiber(length=2), Photodiode(), Oscilloscope()
    )
    print(setup.run().summary())

Every computation happens here in Python. ``phoq serve my_setup.py`` starts a FastAPI
server and the 3D virtual lab (``phoq/web``) as an optional, live visualizer of the same
objects.
"""

import warnings
from importlib.metadata import PackageNotFoundError, version as _version

from . import presets
from .bom import BillOfMaterials, bill_of_materials
from .core import Component, Param, Port, Setup, Transfer
from .detectors import (
    BalancedPhotodetector,
    Photodiode,
    PowerMeter,
    PowerReading,
    SinglePhotonDetector,
)
from .drawing import Schematic, schematic
from .engine import Network, report, synthesize, trace
from .environment import RoomTemperatureController
from .generators import ArbitraryWaveformGenerator, DCPowerSupply
from .instruments import (
    CounterResult,
    Oscilloscope,
    PhotonCounter,
    ScopeResult,
    SpectrumAnalyzer,
    SpectrumResult,
    Trace,
)
from .modulators import IntensityModulator, IQModulator, OpticalSwitch, PhaseModulator
from .passive import (
    Attenuator,
    Coupler,
    Fiber,
    FiberSpool,
    FiberTerminator,
    Isolator,
    MatingSleeve,
    OpticalDelayLine,
    PhaseShifter,
)
from .runner import Results, Runner, Sweep
from .sources import Laser

try:
    __version__ = _version("phoq")
except PackageNotFoundError:  # running from a checkout that is not installed
    __version__ = "0.0.0"

__all__ = [
    "ArbitraryWaveformGenerator",
    "Attenuator",
    "BalancedPhotodetector",
    "BillOfMaterials",
    "Component",
    "CounterResult",
    "Coupler",
    "DCPowerSupply",
    "Fiber",
    "FiberSpool",
    "FiberTerminator",
    "IntensityModulator",
    "IQModulator",
    "Isolator",
    "Laser",
    "MatingSleeve",
    "Network",
    "OpticalDelayLine",
    "OpticalSwitch",
    "Oscilloscope",
    "Param",
    "PhaseModulator",
    "PhaseShifter",
    "PhotonCounter",
    "Photodiode",
    "Port",
    "PowerMeter",
    "PowerReading",
    "Results",
    "RoomTemperatureController",
    "Runner",
    "Schematic",
    "ScopeResult",
    "Setup",
    "SinglePhotonDetector",
    "SpectrumAnalyzer",
    "SpectrumResult",
    "Sweep",
    "Trace",
    "Transfer",
    "bill_of_materials",
    "presets",
    "report",
    "schematic",
    "synthesize",
    "trace",
    "__version__",
]


def __getattr__(name: str):
    if name == "BeamSplitter":  # the old name of Coupler
        from .passive import RENAMED

        warnings.warn(RENAMED, DeprecationWarning, stacklevel=2)
        return Coupler
    if name == "FunctionGenerator":  # the old name of ArbitraryWaveformGenerator
        from .generators import RENAMED

        warnings.warn(RENAMED, DeprecationWarning, stacklevel=2)
        return ArbitraryWaveformGenerator
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
