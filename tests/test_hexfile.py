from __future__ import annotations

import pytest

from stctool.errors import ImageError
from stctool.hexfile import HexImage, load_image, parse_intel_hex


def make_record(address: int, record_type: int, data: bytes) -> str:
    raw = bytes((len(data), (address >> 8) & 0xFF, address & 0xFF, record_type)) + data
    checksum = (-sum(raw)) & 0xFF
    return ":" + (raw + bytes((checksum,))).hex().upper()


def test_parse_simple_hex():
    text = "\n".join(
        [
            make_record(0x0000, 0x00, b"\x01\x02\x03"),
            make_record(0x0010, 0x00, b"\xAA\xBB"),
            make_record(0x0000, 0x01, b""),
        ]
    )
    image = parse_intel_hex(text)
    assert image.written == {0, 1, 2, 0x10, 0x11}
    assert image.read(0, 4) == b"\x01\x02\x03\xFF"
    assert image.read(0x10, 2) == b"\xAA\xBB"
    assert image.min_addr == 0
    assert image.max_addr == 0x11
    assert image.size == 0x12


def test_extended_linear_address():
    text = "\n".join(
        [
            make_record(0x0000, 0x04, b"\x00\xFF"),  # base 0xFF0000
            make_record(0x0010, 0x00, b"\x5A"),
            make_record(0x0000, 0x01, b""),
        ]
    )
    image = parse_intel_hex(text)
    assert image.written == {0xFF0010}
    assert image.data[0xFF0010] == 0x5A


def test_extended_segment_address():
    text = "\n".join(
        [
            make_record(0x0000, 0x02, b"\x12\x34"),  # base 0x12340
            make_record(0x0001, 0x00, b"\x99"),
            make_record(0x0000, 0x01, b""),
        ]
    )
    image = parse_intel_hex(text)
    assert image.written == {0x12341}
    assert image.data[0x12341] == 0x99


def test_bad_checksum():
    good = make_record(0x0000, 0x00, b"\x01\x02\x03")
    bad = good[:-2] + "00"
    with pytest.raises(ImageError):
        parse_intel_hex(bad)
    image = parse_intel_hex(bad, verify_checksum=False)
    assert image.written == {0, 1, 2}


def test_bad_lines():
    with pytest.raises(ImageError):
        parse_intel_hex("not a record")
    with pytest.raises(ImageError):
        parse_intel_hex(":030000000102")
    with pytest.raises(ImageError):
        parse_intel_hex("")


def test_binary_image_and_holes():
    image = HexImage.from_bytes(b"\x01\x02\x03", base=0x100)
    assert image.written == {0x100, 0x101, 0x102}
    assert image.read(0x0FF, 5) == b"\xFF\x01\x02\x03\xFF"
    assert image.is_blank(0x200, 4)
    assert not image.is_blank(0x100, 4)


def test_segments():
    image = HexImage(data={0: 1, 1: 2, 5: 6}, written={0, 1, 5})
    assert image.segments() == [(0, b"\x01\x02"), (5, b"\x06")]


def test_load_image_by_extension(tmp_path):
    hex_path = tmp_path / "firmware.hex"
    hex_path.write_text(make_record(0, 0, b"\x01\x02") + "\n" + make_record(0, 1, b""))
    image = load_image(hex_path)
    assert image.written == {0, 1}

    bin_path = tmp_path / "firmware.bin"
    bin_path.write_bytes(b"\xAA\xBB")
    image = load_image(bin_path, address=0x20)
    assert image.written == {0x20, 0x21}
    assert image.data[0x21] == 0xBB
