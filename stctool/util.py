"""Small formatting/parsing helpers shared by the CLI and protocol code."""

from __future__ import annotations

import re
from typing import Union

from .errors import ImageError

Number = Union[int, str]


def format_hex(data: bytes, limit: int = 32) -> str:
    """Format bytes as uppercase hex, truncating long buffers."""

    shown = data[:limit]
    text = " ".join(f"{byte:02X}" for byte in shown)
    if len(data) > limit:
        text += f" ... ({len(data)} bytes)"
    return text


def format_size(size: int) -> str:
    """Human-readable byte count."""

    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KiB"
    return f"{size / (1024 * 1024):.2f} MiB"


def parse_int(value: Number) -> int:
    """Parse a CLI integer, accepting ``0x``, decimal, or bare hex."""

    if isinstance(value, int):
        return value
    text = value.strip()
    if not text:
        raise ValueError("empty integer")
    try:
        return int(text, 0)
    except ValueError:
        return int(text, 16)


def normalize_parity(value: str) -> str:
    """Normalize parity spellings to ``none``, ``even`` or ``odd``."""

    text = (value or "").strip().lower()
    mapping = {
        "n": "none",
        "none": "none",
        "8n1": "none",
        "e": "even",
        "even": "even",
        "8e1": "even",
        "o": "odd",
        "odd": "odd",
        "8o1": "odd",
    }
    try:
        return mapping[text]
    except KeyError as exc:
        raise ValueError(f"unknown parity {value!r}") from exc


def parse_magic(value: str, is_hex: bool = False) -> bytes:
    """Convert a trigger command to bytes.

    Text mode encodes the string as UTF-8; hex mode accepts spaces, colons,
    dashes and ``0x`` prefixes.
    """

    if is_hex:
        cleaned = re.sub(r"0[xX]", "", value)
        cleaned = re.sub(r"[^0-9A-Fa-f]", "", cleaned)
        if not cleaned:
            raise ImageError("trigger command is empty after hex normalization")
        if len(cleaned) % 2:
            raise ImageError("trigger hex must contain an even number of digits")
        data = bytes.fromhex(cleaned)
    else:
        data = value.encode("utf-8")
    if not data:
        raise ImageError("trigger command is empty")
    if len(data) > 16:
        raise ImageError("trigger command must be 1..16 bytes")
    return data
