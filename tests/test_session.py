from __future__ import annotations

import pytest

from stctool.errors import ChipMismatchError, ImageError
from stctool.hexfile import HexImage
from stctool.protocol import (
    CMD_ERASE,
    CMD_PARAMS,
    CMD_PREPARE,
    CMD_RESET,
    CMD_RUN,
    CMD_WRITE,
    CMD_WRITE_FE,
    CMD_WRITE_FIRST,
    DIR_MCU,
    Frame,
    FrameParser,
    build_frame,
)
from stctool.session import ProgramOptions, Session, TriggerConfig


def make_status(magic: int, bsl_byte: int, arg: int = 0x12) -> bytes:
    payload = bytearray(22)
    payload[0] = 0x50
    payload[4] = arg
    payload[17] = bsl_byte
    payload[20] = (magic >> 8) & 0xFF
    payload[21] = magic & 0xFF
    return bytes(payload)


class FakeTransport:
    """A tiny bootloader simulator for host-side protocol tests."""

    def __init__(self, status_payload: bytes) -> None:
        self.status_payload = status_payload
        self.status_sent = False
        self.sync_bytes = 0
        self.rx = bytearray()
        self.parser = FrameParser()
        self.baud = 115200
        self.parity = "even"
        self.open_flag = True
        self.reopen_calls = []
        self.frames: list[Frame] = []
        self.blocks = []
        self.reset_commands = []
        self.fail_blocks = 0

    # SerialTransport-compatible surface ---------------------------------
    def open(self):
        self.open_flag = True
        return self

    def close(self):
        self.open_flag = False

    def reopen(self, baud=None, parity=None, settle_ms=None):
        if baud is not None:
            self.baud = int(baud)
        if parity is not None:
            self.parity = parity
        self.reopen_calls.append((self.baud, self.parity, settle_ms))

    def set_baud(self, baud):
        self.reopen(baud, None)

    def set_parity(self, parity):
        self.reopen(None, parity)

    def reset_input_buffer(self):
        self.rx.clear()

    def read(self):
        data = bytes(self.rx)
        self.rx.clear()
        return data

    def write(self, data: bytes):
        if data and all(byte == 0x7F for byte in data):
            self.sync_bytes += len(data)
            if not self.status_sent and self.sync_bytes >= 8:
                self._enqueue(self.status_payload)
                self.status_sent = True
            return
        self.parser.feed(data)
        for frame in self.parser.pop_all():
            self.frames.append(frame)
            self._handle(frame)

    # Simulator internals ------------------------------------------------
    def _enqueue(self, payload: bytes):
        self.rx.extend(build_frame(payload, DIR_MCU))

    def _handle(self, frame: Frame):
        payload = frame.payload
        if not payload:
            return
        command = payload[0]
        if command == CMD_PARAMS:
            self._enqueue(bytes((CMD_PARAMS,)))
        elif command == CMD_PREPARE:
            self._enqueue(bytes((CMD_PREPARE,)))
        elif command == CMD_ERASE:
            self._enqueue(bytes((CMD_ERASE,)))
        elif command in (CMD_WRITE, CMD_WRITE_FIRST, CMD_WRITE_FE, 0x32):
            self.blocks.append(payload)
            if self.fail_blocks > 0:
                self.fail_blocks -= 1
                return
            self._enqueue(bytes((0x02, 0x54)))
        elif command in (CMD_RUN, CMD_RESET):
            self.reset_commands.append(command)


def test_program_modern_bsl():
    fake = FakeTransport(make_status(0xF7E3, 0x75))
    session = Session(fake)
    image = HexImage.from_bytes(bytes(range(128)), base=0)
    options = ProgramOptions(data_baud=460800)  # clamps to 115200 on BSL 7.5
    result = session.program(image, options)

    assert result.fwver == 0x75
    assert result.data_baud == 115200
    assert result.sync_baud == 115200
    assert result.blocks_written == 2
    assert result.bytes_written == 128
    assert result.erased is True
    assert result.reset_sent is True
    assert fake.reset_commands == [CMD_RUN]

    params = [frame.payload for frame in fake.frames if frame.payload[0] == CMD_PARAMS][0]
    assert params == bytes.fromhex("01 00 00 FF CC 00 00 97")

    erase = [frame.payload for frame in fake.frames if frame.payload[0] == CMD_ERASE][0]
    assert erase == bytes.fromhex("03 02 D8 5A A5")

    assert len(fake.blocks) == 2
    assert fake.blocks[0][:5] == bytes.fromhex("02 D8 00 00 02")
    assert fake.blocks[1][:5] == bytes.fromhex("02 D8 40 00 02")


def test_program_old_bsl():
    STC8_RL_115200 = bytes.fromhex("FF CC")
    fake = FakeTransport(make_status(0xF721, 0x64, arg=0x34))
    session = Session(fake)
    image = HexImage.from_bytes(bytes(range(128)), base=0)
    options = ProgramOptions(data_baud=115200)
    result = session.program(image, options)

    assert result.fwver == 0x64
    assert result.blocks_written == 1
    assert result.data_baud == 115200
    assert fake.reset_commands == [CMD_RESET]

    params = [frame.payload for frame in fake.frames if frame.payload[0] == CMD_PARAMS][0]
    assert params[:3] == bytes((CMD_PARAMS, 0x34, 0x40))
    assert params[3:5] == STC8_RL_115200

    prepare = [frame.payload for frame in fake.frames if frame.payload[0] == CMD_PREPARE][0]
    assert prepare == b"\x05"

    erase = [frame.payload for frame in fake.frames if frame.payload[0] == CMD_ERASE][0]
    assert erase == b"\x03\x00"

    assert len(fake.blocks) == 1
    assert fake.blocks[0][:5] == bytes.fromhex("22 00 00 5A A5")


def test_block_retry():
    fake = FakeTransport(make_status(0xF7E3, 0x75))
    fake.fail_blocks = 1
    session = Session(fake)
    image = HexImage.from_bytes(b"\x00" * 64, base=0)
    options = ProgramOptions(block_timeout=0.05)
    result = session.program(image, options)
    assert result.blocks_written == 1
    assert len(fake.blocks) == 2  # first attempt + retry


def test_image_too_large_is_rejected_before_writing():
    fake = FakeTransport(make_status(0xF721, 0x75))  # 16 KiB chip
    session = Session(fake)
    image = HexImage.from_bytes(b"\x00" * 0x5000, base=0)  # 20 KiB
    with pytest.raises(ChipMismatchError):
        session.program(image, ProgramOptions(block_timeout=0.05))
    assert fake.frames == []
    assert fake.blocks == []


def test_old_bsl_rejects_linear_high_address():
    fake = FakeTransport(make_status(0xF7E3, 0x64))
    session = Session(fake)
    image = HexImage.from_bytes(b"\x00" * 16, base=0x10000)
    with pytest.raises(ImageError):
        session.program(image, ProgramOptions(block_timeout=0.05))
    assert fake.frames == []


def test_old_bsl_rejects_linear_high_address():
    fake = FakeTransport(make_status(0xF7E3, 0x64))
    session = Session(fake)
    image = HexImage.from_bytes(b"\x00" * 16, base=0x10000)
    with pytest.raises(ImageError):
        session.program(image, ProgramOptions(block_timeout=0.05))
    assert fake.frames == []


def test_detect_without_trigger():
    fake = FakeTransport(make_status(0xF7E3, 0x75))
    session = Session(fake)
    options = ProgramOptions(trigger=TriggerConfig(enabled=False))
    result = session.detect(options)
    assert result.status.magic == 0xF7E3
    assert result.baud == 115200
    # No magic was sent; the simulator still replies to the 0x7F stream.
    assert fake.status_sent


def test_erase_and_reset():
    fake = FakeTransport(make_status(0xF7E3, 0x75))
    session = Session(fake)
    result = session.erase(ProgramOptions(block_timeout=0.05))
    assert result.fwver == 0x75
    assert result.reset_sent
    assert fake.reset_commands == [CMD_RUN]
    assert any(frame.payload[0] == CMD_ERASE for frame in fake.frames)
