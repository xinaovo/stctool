from __future__ import annotations

from stctool.cli import build_parser, main


def test_version_command(capsys):
    assert main(["version"]) == 0
    output = capsys.readouterr().out
    assert "stctool" in output


def test_chips_filter(capsys):
    assert main(["chips", "--filter", "STC32G12K128"]) == 0
    output = capsys.readouterr().out
    assert "0xF7E3" in output
    assert "STC32G12K128" in output


def test_missing_file_is_reported(capsys, tmp_path):
    missing = tmp_path / "missing.hex"
    assert main(["program", str(missing)]) == 1
    error = capsys.readouterr().err
    assert "No such file" in error or "error" in error.lower()


def test_parser_aliases():
    parser = build_parser()
    args = parser.parse_args(["write_flash", "0x1000", "firmware.bin", "--no-trigger"])
    assert args.command == "write_flash"
    assert args.address == 0x1000
    assert args.trigger is False
    assert args.func.__name__ == "cmd_program"
