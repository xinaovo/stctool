"""STC8 / STC15 UART profiles and baud-rate reload calculations.

The oscillator defaults to 24 MHz; callers may override ``fuser``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Tuple

DEFAULT_FUSER = 24_000_000

# BSL version thresholds used by the protocol.
BSL_72 = 0x72  # displayed "7.2"
BSL_75 = 0x75  # displayed "7.5"


@dataclass(frozen=True)
class Profile:
    """A family-specific block size and UART reload formula."""

    name: str
    max_baud: int
    block_size: int

    def calc_rl(self, fuser: int, baud: int) -> int:
        """Return the 16-bit UART reload value for the requested baud."""

        if baud <= 0:
            raise ValueError("baud must be positive")
        if self.name == "STC8":
            # floor((FUSER / baud + 2) / 4), expressed with integers.
            divisor = 4 * baud
            value = (fuser + 2 * baud) // divisor
            return (0x10000 - value) & 0xFFFF
        if self.name == "STC15":
            # round((FUSER + baud / 2) / baud), half up.
            value = (fuser + baud) // baud
            return (0x10000 - value) & 0xFFFF
        raise ValueError(f"unknown profile {self.name!r}")

    def calc_rl2(self, fuser: int, baud: int) -> int:
        """STC15's 1.5x reload value (``RL2``)."""

        if self.name != "STC15":
            raise ValueError("RL2 is only defined for the STC15 profile")
        if baud <= 0:
            raise ValueError("baud must be positive")
        # round(1.5 * (FUSER + baud/2) / baud), half up, in integer math.
        value = (6 * fuser + 5 * baud) // (4 * baud)
        return (0x10000 - value) & 0xFFFF

    def param_tail(self, fuser: int, baud: int) -> bytes:
        """Return the three trailing bytes of the 0x01 parameter packet."""

        if self.name == "STC8":
            return bytes((0x00, 0x00, 0x97))
        if self.name == "STC15":
            rl2 = self.calc_rl2(fuser, baud)
            return bytes(((rl2 >> 8) & 0xFF, rl2 & 0xFF, 0x81))
        raise ValueError(f"unknown profile {self.name!r}")


STC8 = Profile(name="STC8", max_baud=115200, block_size=128)
STC15 = Profile(name="STC15", max_baud=38400, block_size=64)

PROFILES: Dict[str, Profile] = {"STC8": STC8, "STC15": STC15}


def get_profile(name: str) -> Profile:
    """Look up a profile by name (case-insensitive)."""

    key = (name or "").strip().upper()
    try:
        return PROFILES[key]
    except KeyError as exc:
        raise ValueError(f"unknown STC family {name!r} (expected STC8 or STC15)") from exc


def bsl_code_from_string(bsl: str) -> int:
    """Convert a dotted BSL string such as ``"7.5"`` to its comparison code."""

    return int(bsl.replace(".", ""), 16)


def bsl_string_from_byte(value: int) -> str:
    """Decode the packed BSL version byte (high nibble . low nibble)."""

    return f"{(value >> 4) & 0xF}.{value & 0xF}"


def guess_series(magic: int) -> str:
    """Classify an MCU ID into the STC8 or legacy STC15 profile.

    Only MCU IDs with high byte ``0xF2`` are classified as the legacy STC15
    profile; everything else defaults to STC8.
    """

    if (magic & 0xFF00) == 0xF200:
        return "STC15"
    return "STC8"


def fallback_bauds(baud: int) -> List[int]:
    """Return a de-duplicated handshake ladder starting at ``baud``."""

    if baud > 115200:
        tail = [115200, 57600, 38400, 19200, 9600]
    elif baud > 57600:
        tail = [57600, 38400, 19200, 9600]
    elif baud > 38400:
        tail = [38400, 19200, 9600]
    else:
        tail = [19200, 9600]
    seen: List[int] = []
    for value in [baud, *tail]:
        if value not in seen:
            seen.append(value)
    return seen


# Convenience values for documentation/tests.
KNOWN_BAUD_TABLE: Tuple[Tuple[int, int, int, int], ...] = (
    (9600, 0xFD8F, 0xF63B, 0xF159),
    (38400, 0xFF64, 0xFD8E, 0xFC56),
    (57600, 0xFF98, 0xFE5F, 0xFD8E),
    (115200, 0xFFCC, 0xFF2F, 0xFEC7),
    (230400, 0xFFE6, 0xFF97, 0xFF63),
    (460800, 0xFFF3, 0xFFCB, 0xFFB1),
    (921600, 0xFFF9, 0xFFE5, 0xFFD8),
    (1000000, 0xFFFA, 0xFFE7, 0xFFDB),
    (2000000, 0xFFFD, 0xFFF3, 0xFFED),
    (4000000, 0xFFFE, 0xFFF9, 0xFFF6),
)
