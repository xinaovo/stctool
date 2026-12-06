"""Sparse Intel HEX / binary image handling."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Set, Tuple, Union

from .errors import ImageError

PathLike = Union[str, Path]


@dataclass
class HexImage:
    """A sparse firmware image keyed by absolute address.

    Missing addresses read as ``0xFF`` (the erased flash value).  This avoids
    allocating a 16 MiB flat buffer for STC's segmented ``0xFFxxxx`` /
    ``0xFExxxx`` address convention.
    """

    data: Dict[int, int] = field(default_factory=dict)
    written: Set[int] = field(default_factory=set)

    @classmethod
    def from_bytes(cls, payload: bytes, base: int = 0) -> "HexImage":
        data = {base + offset: byte for offset, byte in enumerate(payload)}
        return cls(data=data, written=set(data))

    @property
    def min_addr(self) -> Optional[int]:
        return min(self.written) if self.written else None

    @property
    def max_addr(self) -> Optional[int]:
        return max(self.written) if self.written else None

    @property
    def size(self) -> int:
        if not self.written:
            return 0
        return self.max_addr - self.min_addr + 1  # type: ignore[operator]

    @property
    def written_size(self) -> int:
        return len(self.written)

    def read(self, address: int, length: int) -> bytes:
        """Read ``length`` bytes, filling holes with 0xFF."""

        return bytes(self.data.get(address + offset, 0xFF) for offset in range(length))

    def is_blank(self, address: int, length: int) -> bool:
        """True if every byte in the range reads as 0xFF."""

        return all(self.data.get(address + offset, 0xFF) == 0xFF for offset in range(length))

    def segments(self) -> List[Tuple[int, bytes]]:
        """Return contiguous explicitly-written ranges as ``(start, bytes)``."""

        if not self.written:
            return []
        addresses = sorted(self.written)
        result: List[Tuple[int, bytes]] = []
        start = addresses[0]
        previous = start
        chunk = bytearray((self.data[start],))

        for address in addresses[1:]:
            if address == previous + 1:
                chunk.append(self.data[address])
            else:
                result.append((start, bytes(chunk)))
                start = address
                chunk = bytearray((self.data[address],))
            previous = address
        result.append((start, bytes(chunk)))
        return result

    def describe(self) -> str:
        if not self.written:
            return "empty image"
        segments = self.segments()
        parts = [f"{len(self.written)} written bytes, {self.size} byte span"]
        for start, payload in segments[:4]:
            parts.append(f"0x{start:06X}-0x{start + len(payload) - 1:06X} ({len(payload)} B)")
        if len(segments) > 4:
            parts.append(f"... {len(segments) - 4} more segment(s)")
        return "; ".join(parts)


def parse_intel_hex(text: str, verify_checksum: bool = True) -> HexImage:
    """Parse Intel HEX text into a :class:`HexImage`."""

    image = HexImage()
    extended = 0
    saw_eof = False

    for line_number, raw_line in enumerate(text.splitlines(), 1):
        line = raw_line.strip()
        if not line:
            continue
        if not line.startswith(":"):
            raise ImageError(f"line {line_number}: Intel HEX record does not start with ':'")
        try:
            record = bytes.fromhex(line[1:])
        except ValueError as exc:
            raise ImageError(f"line {line_number}: invalid hex data") from exc
        if len(record) < 5:
            raise ImageError(f"line {line_number}: record is too short")
        count = record[0]
        if len(record) != count + 5:
            raise ImageError(
                f"line {line_number}: byte count {count} does not match record length"
            )
        if verify_checksum and (sum(record) & 0xFF) != 0:
            raise ImageError(f"line {line_number}: Intel HEX checksum mismatch")

        address = (record[1] << 8) | record[2]
        record_type = record[3]
        data = record[4 : 4 + count]

        if record_type == 0x00:
            absolute = extended + address
            for offset, byte in enumerate(data):
                target = absolute + offset
                image.data[target] = byte
                image.written.add(target)
        elif record_type == 0x01:
            saw_eof = True
            break
        elif record_type == 0x02:
            if count != 2:
                raise ImageError(f"line {line_number}: type 02 record must have 2 data bytes")
            extended = int.from_bytes(data, "big") << 4
        elif record_type == 0x04:
            if count != 2:
                raise ImageError(f"line {line_number}: type 04 record must have 2 data bytes")
            extended = int.from_bytes(data, "big") << 16
        elif record_type in (0x03, 0x05):
            # Start segment/linear address; irrelevant for flashing.
            continue
        else:
            # Unknown record types are ignored.
            continue

    if not saw_eof and not image.written:
        raise ImageError("Intel HEX file contains no data records")
    return image


def load_hex(path: PathLike, verify_checksum: bool = True) -> HexImage:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return parse_intel_hex(text, verify_checksum=verify_checksum)


def load_binary(path: PathLike, address: int = 0) -> HexImage:
    payload = Path(path).read_bytes()
    return HexImage.from_bytes(payload, base=address)


def load_image(
    path: PathLike,
    fmt: str = "auto",
    address: int = 0,
    verify_checksum: bool = True,
) -> HexImage:
    """Load a HEX or BIN image.

    ``fmt`` is ``auto``, ``hex`` or ``bin``.  In auto mode the extension is
    used first; for unknown extensions, a file whose first non-space byte is
    ``:`` is treated as Intel HEX.
    """

    p = Path(path)
    choice = (fmt or "auto").lower()
    if choice == "auto":
        suffix = p.suffix.lower()
        if suffix in (".hex", ".ihx"):
            choice = "hex"
        elif suffix in (".bin",):
            choice = "bin"
        else:
            head = p.read_bytes()[:64]
            choice = "hex" if head.lstrip().startswith(b":") else "bin"
    if choice == "hex":
        return load_hex(p, verify_checksum=verify_checksum)
    if choice == "bin":
        return load_binary(p, address=address)
    raise ImageError(f"unknown image format {fmt!r}")
