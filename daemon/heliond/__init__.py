"""HELION Hardware Telemetry, HID & Control Daemon (heliond).

Targeted for Acer Predator Helios Neo 16 AI (PHN16-73, Macan_ARX, BIOS V1.28)
on Fedora Linux 45 (Python 3.15).
"""

__version__ = "3.1.0"
__all__ = ["__version__", "HelionController", "HelionClient"]


def __getattr__(name: str):
    if name in ("HelionController", "HelionClient"):
        from .controller import HelionClient, HelionController

        return HelionController if name == "HelionController" else HelionClient
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
