from __future__ import annotations

import pytest

from stctool.baud import (
    BSL_72,
    BSL_75,
    DEFAULT_FUSER,
    KNOWN_BAUD_TABLE,
    STC8,
    STC15,
    bsl_code_from_string,
    bsl_string_from_byte,
    fallback_bauds,
    get_profile,
    guess_series,
)


def test_known_baud_table():
    for baud, rl8, rl15, rl15_2 in KNOWN_BAUD_TABLE:
        assert STC8.calc_rl(DEFAULT_FUSER, baud) == rl8
        assert STC15.calc_rl(DEFAULT_FUSER, baud) == rl15
        assert STC15.calc_rl2(DEFAULT_FUSER, baud) == rl15_2


def test_bsl_conversion():
    assert bsl_code_from_string("7.5") == BSL_75
    assert bsl_code_from_string("7.2") == BSL_72
    assert bsl_string_from_byte(0x75) == "7.5"
    assert bsl_string_from_byte(0x64) == "6.4"


def test_guess_series():
    assert guess_series(0xF290) == "STC15"
    assert guess_series(0xF7E3) == "STC8"
    assert guess_series(0x78B4) == "STC8"


def test_fallback_bauds():
    assert fallback_bauds(115200) == [115200, 57600, 38400, 19200, 9600]
    assert fallback_bauds(9600) == [9600, 19200]
    assert fallback_bauds(460800) == [460800, 115200, 57600, 38400, 19200, 9600]


def test_profiles_and_tails():
    assert get_profile("stc8") is STC8
    assert get_profile("STC15") is STC15
    assert STC8.block_size == 128
    assert STC15.block_size == 64
    assert STC8.param_tail(DEFAULT_FUSER, 115200) == b"\x00\x00\x97"
    tail = STC15.param_tail(DEFAULT_FUSER, 38400)
    assert tail[-1] == 0x81
    assert len(tail) == 3


def test_bad_values():
    with pytest.raises(ValueError):
        get_profile("nope")
    with pytest.raises(ValueError):
        STC8.calc_rl(DEFAULT_FUSER, 0)
    with pytest.raises(ValueError):
        STC8.calc_rl2(DEFAULT_FUSER, 115200)
