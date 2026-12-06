"""STC ISP wire protocol.

Frame layout::

    46 B9 | dir | 00 | length | payload ... | checksum_hi | checksum_lo | 16

``length`` is ``len(payload) + 6``; the checksum is the 16-bit big-endian sum
of ``length + dir + payload``.  Host commands use ``dir = 0x6A``; bootloader
responses use ``dir = 0x68``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, List, Optional, Sequence

from .baud import BSL_72, BSL_75, Profile, bsl_code_from_string, guess_series
from .errors import ProtocolError, StcTimeoutError
from .util import format_hex

HEADER_TAIL = 0xB9
TRAILER = 0x16
DIR_HOST = 0x6A
DIR_MCU = 0x68

CMD_PARAMS = 0x01
CMD_PREPARE = 0x05
CMD_ERASE = 0x03
CMD_WRITE = 0x02
CMD_WRITE_FIRST = 0x22
CMD_WRITE_LOW = 0x12
CMD_WRITE_FE = CMD_WRITE_LOW  # legacy name for the 0x12 command
CMD_WRITE_FIRST_FE = 0x32
CMD_RUN = 0xFF
CMD_RESET = 0x82
STATUS = 0x50
BLOCK_ACK = (0x02, 0x54)

SENTINEL = b"\x5A\xA5"


@dataclass(frozen=True)
class Frame:
    """A decoded ISP frame."""

    direction: int
    payload: bytes
    raw: bytes


@dataclass(frozen=True)
class Status:
    """Parsed ``0x50`` bootloader status."""

    magic: int
    bsl: str
    bsl_code: int
    arg: int
    series: str
    payload: bytes

    @property
    def model(self) -> str:
        """Resolve the MCU model from the built-in table (may be empty)."""

        from .chips import chip_name

        return chip_name(self.magic)


class FrameParser:
    """Incremental frame parser with resynchronization.

    ``feed()`` accepts arbitrary UART chunks.  ``pop()`` returns the next
    complete, checksum-valid frame or ``None``.  Garbage before a frame and
    frames split across reads are handled.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def reset(self) -> None:
        self._buf.clear()

    @property
    def remainder(self) -> bytes:
        """Bytes kept for a future frame (partial header/frame)."""

        return bytes(self._buf)

    def feed(self, data: bytes) -> None:
        if data:
            self._buf.extend(data)

    def pop_all(self) -> List[Frame]:
        frames: List[Frame] = []
        while True:
            frame = self.pop()
            if frame is None:
                return frames
            frames.append(frame)

    def pop(self) -> Optional[Frame]:
        buf = self._buf
        n = len(buf)
        i = 0
        incomplete: Optional[int] = None

        while i < n:
            if buf[i] != HEADER_TAIL:
                i += 1
                continue

            if i + 4 > n:
                incomplete = i
                break

            direction = buf[i + 1]
            if direction not in (DIR_MCU, DIR_HOST):
                i += 1
                continue

            j = i + 2
            if buf[j] == 0:  # optional reserved byte
                j += 1
            if j + 1 > n:
                if incomplete is None:
                    incomplete = i
                i += 1
                continue

            length = buf[j]
            if length < 6:
                i += 1
                continue

            payload_length = length - 6
            payload_start = j + 1
            checksum_start = payload_start + payload_length
            end = checksum_start + 3  # checksum (2) + trailer (1)
            if end > n:
                if incomplete is None:
                    incomplete = i
                i += 1
                continue
            if buf[end - 1] != TRAILER:
                i += 1
                continue

            payload = bytes(buf[payload_start:checksum_start])
            checksum = (length + direction + sum(payload)) & 0xFFFF
            if (
                buf[checksum_start] != ((checksum >> 8) & 0xFF)
                or buf[checksum_start + 1] != (checksum & 0xFF)
            ):
                i += 1
                continue

            raw = bytes(buf[i:end])
            del self._buf[:end]
            return Frame(direction=direction, payload=payload, raw=raw)

        if incomplete is not None:
            del self._buf[:incomplete]
        else:
            # Keep a possible split header (0xB9 or 0xB9 dir) for the next read.
            if len(self._buf) > 2:
                del self._buf[:-2]
        return None


def build_frame(payload: bytes, direction: int = DIR_HOST) -> bytes:
    """Wrap a payload in an STC ISP frame."""

    if len(payload) > 249:
        raise ProtocolError("payload too large (maximum 249 bytes)")
    length = len(payload) + 6
    checksum = (length + direction + sum(payload)) & 0xFFFF
    return bytes(
        (
            0x46,
            HEADER_TAIL,
            direction,
            0x00,
            length,
            *payload,
            (checksum >> 8) & 0xFF,
            checksum & 0xFF,
            TRAILER,
        )
    )


def parse_frame(data: bytes) -> Frame:
    """Parse exactly one frame from ``data`` (raises on trailing garbage)."""

    parser = FrameParser()
    parser.feed(data)
    frame = parser.pop()
    if frame is None:
        raise ProtocolError(f"not a complete frame: {format_hex(data)}")
    remainder = parser.remainder
    if remainder:
        raise ProtocolError(f"trailing bytes after frame: {format_hex(remainder)}")
    return frame


def parse_status(payload: bytes) -> Status:
    """Parse a ``0x50`` status payload."""

    if len(payload) < 22 or payload[0] != STATUS:
        raise ProtocolError(f"not a 0x50 status payload: {format_hex(payload)}")
    magic = (payload[20] << 8) | payload[21]
    bsl = f"{(payload[17] >> 4) & 0xF}.{payload[17] & 0xF}"
    return Status(
        magic=magic,
        bsl=bsl,
        bsl_code=bsl_code_from_string(bsl),
        arg=payload[4],
        series=guess_series(magic),
        payload=payload,
    )


def is_status(frame: Frame) -> bool:
    return frame.payload[:1] == bytes((STATUS,))


def is_ack(frame: Frame, command: int) -> bool:
    return bool(frame.payload) and frame.payload[0] == command


def is_block_ack(frame: Frame) -> bool:
    return (
        len(frame.payload) >= 2
        and frame.payload[0] == BLOCK_ACK[0]
        and frame.payload[1] == BLOCK_ACK[1]
    )


def rel75(address: int) -> int:
    """Map an Intel-HEX absolute address into the BSL's 18-bit space."""

    if address >= 0xFC2800:
        return address - 0xFC2800
    if address < 0x10000:
        return 0x2D800 + address
    return (address - 0xFC2800) & 0x3FFFF


def block_size(fwver: int, profile: Profile) -> int:
    """Block size used by the selected BSL generation."""

    return 64 if fwver >= BSL_75 else profile.block_size


def build_params_payload(
    profile: Profile,
    fuser: int,
    baud: int,
    arg: int,
    fwver: int,
) -> bytes:
    """Build the ``0x01`` payload."""

    new_bsl = fwver >= BSL_75
    p1 = 0 if new_bsl else (arg & 0xFF)
    p2 = 0 if new_bsl else 0x40
    rl = profile.calc_rl(fuser, baud)
    tail = profile.param_tail(fuser, baud)
    return bytes((CMD_PARAMS, p1, p2, (rl >> 8) & 0xFF, rl & 0xFF)) + tail


def build_prepare_payload(fwver: int) -> bytes:
    """Build the ``0x05`` payload."""

    if fwver >= BSL_72:
        return bytes((CMD_PREPARE, 0x00, 0x00)) + SENTINEL
    return bytes((CMD_PREPARE,))


def build_erase_payload(fwver: int, first_address: Optional[int] = None) -> bytes:
    """Build the ``0x03`` payload.

    ``first_address=None`` requests a whole-chip erase.  For BSL >= 7.5 the
    payload is a page number; ``None`` sends page 0.
    """

    if fwver >= BSL_75:
        page = 0 if first_address is None else (rel75(first_address) >> 8) & 0xFFFF
        return bytes((CMD_ERASE, (page >> 8) & 0xFF, page & 0xFF)) + SENTINEL
    if fwver >= BSL_72:
        return bytes((CMD_ERASE, 0x00, 0x00)) + SENTINEL
    return bytes((CMD_ERASE, 0x00))


def build_write_payload(
    fwver: int,
    profile: Profile,
    address: int,
    data: bytes,
    first: bool,
) -> bytes:
    """Build a block-write payload for the selected BSL generation."""

    size = block_size(fwver, profile)
    if len(data) > size:
        raise ProtocolError(f"block data too large: {len(data)} > {size}")
    if len(data) < size:
        data = data + b"\xFF" * (size - len(data))

    if fwver >= BSL_75:
        rel = rel75(address)
        command = CMD_WRITE_LOW if (rel >> 16) == 0 else CMD_WRITE
        # 32-bit rel as two big-endian 16-bit words, low word first.
        return bytes(
            (
                command,
                (rel >> 8) & 0xFF,
                rel & 0xFF,
                (rel >> 24) & 0xFF,
                (rel >> 16) & 0xFF,
            )
        ) + data

    command = CMD_WRITE_FIRST if first else CMD_WRITE
    if ((address >> 16) & 0xFF) == 0xFE:
        command |= 0x10
    return bytes(
        (
            command,
            (address >> 8) & 0xFF,
            address & 0xFF,
        )
    ) + SENTINEL + data


def build_run_payload(fwver: int) -> bytes:
    """Build the run/reset payload."""

    return bytes((CMD_RUN,)) if fwver >= BSL_75 else bytes((CMD_RESET,))


def select_status(frames: Iterable[Frame]) -> Optional[Status]:
    """Return the first status payload in ``frames``, if any."""

    for frame in frames:
        if is_status(frame):
            try:
                return parse_status(frame.payload)
            except ProtocolError:
                continue
    return None


def require_status(frames: Iterable[Frame]) -> Status:
    """Return the first status or raise a timeout-style protocol error."""

    status = select_status(frames)
    if status is None:
        raise StcTimeoutError("no 0x50 status frame received")
    return status


def payload_bytes(values: Sequence[int]) -> bytes:
    """Small helper for readable test code and callers."""

    return bytes(values)
