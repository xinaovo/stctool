from __future__ import annotations

import pytest

from stctool.chips import (
    all_chips,
    chip_caps_from_model,
    chip_name,
    find_chips,
    parse_rom_k,
    validate_image_fits,
)
from stctool.errors import ChipMismatchError


def test_chip_lookup():
    assert chip_name(0xF7E3) == "STC32G12K128"
    assert chip_name(0xF721) == "STC8H1K16"
    assert chip_name(0xF290) == "STC15F100W"
    assert chip_name(0xFFFF) == "STC89C516RD"
    assert chip_name(0x0000) == ""


def test_table_size_and_filter():
    entries = all_chips()
    assert len(entries) >= 1000
    assert any(magic == 0xF7E3 for magic, _ in entries)
    hits = find_chips("STC32G")
    assert hits
    assert all("STC32G" in name for _, name in hits)


def test_capacity_parsing():
    assert parse_rom_k("STC32G12K128") == 128
    assert parse_rom_k("STC8H1K16") == 16
    assert parse_rom_k("AI8051U34K64") == 64
    assert parse_rom_k("STC89C516RD") is None

    caps = chip_caps_from_model("STC32G12K128")
    assert caps.rom_k == 128
    assert caps.has_fe_page is True
    assert not caps.legacy

    caps = chip_caps_from_model("STC8H1K16")
    assert caps.rom_k == 16
    assert caps.has_fe_page is False

    caps = chip_caps_from_model("STC15F100W")
    assert caps.legacy
    assert caps.rom_k is None


def test_validate_image_fits():
    # 128 KiB chip accepts FE-page data.
    validate_image_fits(0xF7E3, {0xFE0000, 0xFE0001})

    # 16 KiB chip rejects FE-page data.
    with pytest.raises(ChipMismatchError):
        validate_image_fits(0xF721, {0xFE0000})

    # 64 KiB chip rejects linear addresses above 64 KiB.
    with pytest.raises(ChipMismatchError):
        validate_image_fits(0xF721, {0x10000})

    # 128 KiB chip accepts a full linear 128 KiB image, but not more.
    validate_image_fits(0xF7E3, set(range(0x20000)))
    with pytest.raises(ChipMismatchError):
        validate_image_fits(0xF7E3, {0x20000})

    # 16 KiB chip rejects code above 0x3FFF.
    with pytest.raises(ChipMismatchError):
        validate_image_fits(0xF721, set(range(0x4001)))

    # Exactly 16 KiB is fine.
    validate_image_fits(0xF721, set(range(0x4000)))

    # Legacy chips skip capacity validation.
    validate_image_fits(0xF290, {0xFFFF})
