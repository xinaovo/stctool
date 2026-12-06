"""MCU-ID to model-name table and capacity helpers.

Each key is the 16-bit bootloader ``MCU ID``; values are model names such as
``STC32G12K128`` or ``STC15F100W``.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from importlib import resources
from typing import Dict, List, Optional, Tuple

from .errors import ChipMismatchError

_LEGACY_RE = re.compile(r"^(STC1[0-5]|IAP1[0-9]|IRC1[0-9]|STC89|STC90)", re.IGNORECASE)
_ROM_RE = re.compile(r"K(\d{1,3})(?![0-9])")

_cache: Optional[Dict[str, str]] = None


def _table() -> Dict[str, str]:
    global _cache
    if _cache is None:
        text = resources.files("stctool").joinpath("data/chips.json").read_text(encoding="utf-8")
        _cache = json.loads(text)
    return _cache


def _key(magic: int) -> str:
    return f"0x{magic & 0xFFFF:04X}"


def chip_name(magic: int) -> str:
    """Return the model name for an MCU ID, or an empty string."""

    return _table().get(_key(magic), "")


def lookup(magic: int) -> Optional[str]:
    """Return the model name or ``None``."""

    return _table().get(_key(magic))


def all_chips() -> List[Tuple[int, str]]:
    """Return all known ``(magic, model)`` pairs sorted by ID."""

    return sorted((int(key, 16), name) for key, name in _table().items())


def find_chips(substring: str) -> List[Tuple[int, str]]:
    """Filter the chip table by a case-insensitive model substring."""

    needle = (substring or "").lower()
    return [(magic, name) for magic, name in all_chips() if needle in name.lower()]


@dataclass(frozen=True)
class ChipCaps:
    model: str
    rom_k: Optional[int]
    has_fe_page: Optional[bool]
    legacy: bool

    @property
    def rom_bytes(self) -> Optional[int]:
        return None if self.rom_k is None else self.rom_k * 1024

    def describe(self) -> str:
        if not self.model:
            return "unknown chip"
        if self.rom_k is None:
            suffix = "legacy series; capacity not parsed" if self.legacy else "capacity not parsed"
            return f"{self.model} ({suffix})"
        page = "FE page" if self.has_fe_page else "FF page only"
        return f"{self.model} ({self.rom_k} KiB ROM, {page})"


def parse_rom_k(model: str) -> Optional[int]:
    """Extract the last ``K<number>`` token from a model name."""

    matches = _ROM_RE.findall(model or "")
    if not matches:
        return None
    value = int(matches[-1], 10)
    if value <= 0 or value > 4096:
        return None
    return value


def chip_caps_from_model(model: str) -> ChipCaps:
    """Derive capacity information from a model name."""

    if not model:
        return ChipCaps(model="", rom_k=None, has_fe_page=None, legacy=False)
    if _LEGACY_RE.match(model):
        return ChipCaps(model=model, rom_k=None, has_fe_page=None, legacy=True)
    rom_k = parse_rom_k(model)
    if rom_k is None:
        return ChipCaps(model=model, rom_k=None, has_fe_page=None, legacy=False)
    return ChipCaps(model=model, rom_k=rom_k, has_fe_page=rom_k > 64, legacy=False)


def resolve_chip_caps(magic: int) -> ChipCaps:
    """Resolve capacity information by MCU ID."""

    return chip_caps_from_model(chip_name(magic))


def validate_image_fits(magic: int, written: set) -> ChipCaps:
    """Raise :class:`ChipMismatchError` if the image cannot fit the chip.

    FE-page data requires a >64 KiB chip, and the highest lower-bank address
    must fit in the parsed ROM size.
    """

    caps = resolve_chip_caps(magic)
    if not written:
        return caps
    if caps.rom_k is None:
        return caps

    fe_bytes = 0
    code_max = -1
    for address in written:
        if ((address >> 16) & 0xFF) == 0xFE:
            fe_bytes += 1
        else:
            low = address & 0xFFFF
            if low > code_max:
                code_max = low

    rom_bytes = caps.rom_k * 1024
    if fe_bytes and caps.has_fe_page is False:
        raise ChipMismatchError(
            f"image contains {fe_bytes} FE-page byte(s) (0xFE0000-0xFEFFFF), "
            f"but {caps.model} has only {caps.rom_k} KiB ROM and no FE page"
        )
    if caps.has_fe_page is False:
        for address in written:
            if address >= 0x10000 and ((address >> 16) & 0xFF) != 0xFF:
                raise ChipMismatchError(
                    f"image uses address 0x{address:06X}, but {caps.model} is a "
                    f"{caps.rom_k} KiB FF-page-only chip"
                )
    linear_max = -1
    for address in written:
        if address >= 0x10000 and ((address >> 16) & 0xFF) not in (0xFE, 0xFF):
            if address > linear_max:
                linear_max = address
    if linear_max >= rom_bytes:
        raise ChipMismatchError(
            f"linear address 0x{linear_max:06X} exceeds {caps.model}'s "
            f"{caps.rom_k} KiB ROM"
        )
    if code_max >= 0 and code_max + 1 > rom_bytes:
        raise ChipMismatchError(
            f"highest code address 0x{code_max:04X} exceeds {caps.model}'s "
            f"{caps.rom_k} KiB ROM"
        )
    return caps
