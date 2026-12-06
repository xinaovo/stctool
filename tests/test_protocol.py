from __future__ import annotations

import pytest

from stctool.baud import BSL_72, BSL_75, STC8, STC15
from stctool.errors import ProtocolError
from stctool.protocol import (
    CMD_PARAMS,
    CMD_RUN,
    CMD_WRITE,
    CMD_WRITE_FE,
    CMD_WRITE_FIRST,
    DIR_HOST,
    DIR_MCU,
    FrameParser,
    build_erase_payload,
    build_frame,
    build_params_payload,
    build_prepare_payload,
    build_run_payload,
    build_write_payload,
    parse_frame,
    parse_status,
    rel75,
)


def test_build_params_stc8_115200():
    payload = build_params_payload(STC8, 24_000_000, 115200, 0x12, BSL_75)
    assert payload == bytes.fromhex("01 00 00 FF CC 00 00 97")
    frame = build_frame(payload)
    assert frame.hex(" ").upper() == "46 B9 6A 00 0E 01 00 00 FF CC 00 00 97 02 DB 16"


def test_build_params_old_bsl_uses_arg_and_64():
    payload = build_params_payload(STC8, 24_000_000, 115200, 0x12, 0x64)
    assert payload[:3] == bytes((CMD_PARAMS, 0x12, 0x40))


def test_build_params_stc15_38400():
    frame = build_frame(build_params_payload(STC15, 24_000_000, 38400, 0, BSL_75))
    assert frame.hex(" ").upper() == "46 B9 6A 00 0E 01 00 00 FD 8E FC 56 81 03 D7 16"


def test_prepare_erase_run_payloads():
    assert build_prepare_payload(BSL_75) == bytes.fromhex("05 00 00 5A A5")
    assert build_prepare_payload(BSL_72) == bytes.fromhex("05 00 00 5A A5")
    assert build_prepare_payload(0x64) == bytes.fromhex("05")

    assert build_erase_payload(BSL_75, None) == bytes.fromhex("03 00 00 5A A5")
    assert build_erase_payload(BSL_75, 0) == bytes.fromhex("03 02 D8 5A A5")
    assert build_erase_payload(BSL_72, None) == bytes.fromhex("03 00 00 5A A5")
    assert build_erase_payload(0x64, None) == bytes.fromhex("03 00")

    assert build_run_payload(BSL_75) == bytes((CMD_RUN,))
    assert build_run_payload(0x64) == b"\x82"


def test_write_payload_new_and_old():
    new = build_write_payload(BSL_75, STC8, 0, b"\x00" * 64, first=True)
    assert len(new) == 5 + 64
    assert new[:5] == bytes.fromhex("02 D8 00 00 02")
    assert new[0] == CMD_WRITE

    # rel < 0x10000 selects 0x12.
    at_linear = build_write_payload(BSL_75, STC8, 0x10000, b"\x00" * 64, first=True)
    assert at_linear[0] == CMD_WRITE_FE
    assert at_linear[:5] == bytes.fromhex("12 D8 00 00 00")

    old = build_write_payload(0x64, STC8, 0, b"\x00" * 128, first=True)
    assert len(old) == 5 + 128
    assert old[:5] == bytes.fromhex("22 00 00 5A A5")
    assert old[0] == CMD_WRITE_FIRST

    old_fe = build_write_payload(0x64, STC8, 0xFE0000, b"\x00" * 128, first=False)
    assert old_fe[:5] == bytes.fromhex("12 00 00 5A A5")


def test_frame_parser_split_and_garbage():
    a = build_frame(bytes.fromhex("01 00 00 FF CC 00 00 97"))
    b = build_frame(bytes.fromhex("05 00 00 5A A5"))
    stream = b"\x00\x99garbage" + a + b

    parser = FrameParser()
    frames = []
    for index in range(0, len(stream), 3):
        parser.feed(stream[index : index + 3])
        frames.extend(parser.pop_all())
    assert [frame.payload for frame in frames] == [
        bytes.fromhex("01 00 00 FF CC 00 00 97"),
        bytes.fromhex("05 00 00 5A A5"),
    ]
    assert all(frame.direction == DIR_HOST for frame in frames)


def test_frame_parser_rejects_bad_checksum_then_recovers():
    good = bytearray(build_frame(b"\x01"))
    bad = bytearray(good)
    bad[-2] ^= 0xFF

    parser = FrameParser()
    parser.feed(bytes(bad))
    assert parser.pop() is None
    parser.feed(bytes(good))
    frame = parser.pop()
    assert frame is not None
    assert frame.payload == b"\x01"


def test_parse_frame_rejects_trailing_bytes():
    frame = build_frame(b"\x01")
    with pytest.raises(ProtocolError):
        parse_frame(frame + b"\x00")


def test_parse_status():
    payload = bytearray(22)
    payload[0] = 0x50
    payload[4] = 0x12
    payload[17] = 0x75
    payload[20] = 0xF7
    payload[21] = 0xE3
    status = parse_status(bytes(payload))
    assert status.magic == 0xF7E3
    assert status.bsl == "7.5"
    assert status.bsl_code == 0x75
    assert status.arg == 0x12
    assert status.series == "STC8"
    assert status.model == "STC32G12K128"


def test_parse_status_rejects_short_payload():
    with pytest.raises(ProtocolError):
        parse_status(b"\x50" + b"\x00" * 20)


def test_rel75_expected_ranges():
    assert rel75(0x000000) == 0x2D800
    assert rel75(0x00FFFF) == 0x3D7FF
    assert rel75(0x010000) == 0x0D800
    assert rel75(0x01FFFF) == 0x1D7FF
    assert rel75(0xFE0000) == 0x1D800
    assert rel75(0xFEFFFF) == 0x2D7FF
    assert rel75(0xFF0000) == 0x2D800
    assert rel75(0xFFFFFF) == 0x3D7FF
    assert rel75(0xFC2800) == 0x00000
    assert rel75(0xFDFFFF) == 0x1D7FF


def test_directions_and_block_helpers():
    host = parse_frame(build_frame(b"\x01", DIR_HOST))
    mcu = parse_frame(build_frame(b"\x02\x54", DIR_MCU))
    assert host.direction == DIR_HOST
    assert mcu.direction == DIR_MCU
    from stctool.protocol import is_block_ack, is_status

    assert is_block_ack(mcu)
    assert not is_status(mcu)
