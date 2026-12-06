"""Command-line interface for stctool."""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Optional, Sequence

from . import __version__
from .baud import BSL_75
from .chips import all_chips, find_chips, resolve_chip_caps
from .errors import StcToolError
from .hexfile import load_image
from .progress import ConsoleProgress
from .session import (
    EraseResult,
    ProgramOptions,
    ProgramResult,
    Session,
    SyncResult,
    TriggerConfig,
)
from .transport import SerialTransport, auto_detect_port, list_serial_ports
from .util import format_size, normalize_parity, parse_int, parse_magic

LOGGER = logging.getLogger("stctool")


def _add_common_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-p",
        "--port",
        help="serial port (for example COM3 or /dev/ttyUSB0); auto-detect if omitted",
    )
    parser.add_argument(
        "--handshake-baud",
        type=int,
        default=115200,
        help="initial/handshake baud (default: 115200)",
    )
    parser.add_argument(
        "--trigger",
        dest="trigger",
        action="store_true",
        default=True,
        help="send the no-power-cycle trigger (default)",
    )
    parser.add_argument(
        "--no-trigger",
        dest="trigger",
        action="store_false",
        help="do not send a trigger; power-cycle/reset the target manually",
    )
    parser.add_argument(
        "--trigger-magic",
        default="@STCISP#",
        help="trigger command, text or hex (default: @STCISP#)",
    )
    parser.add_argument(
        "--trigger-hex",
        action="store_true",
        help="interpret --trigger-magic as hex bytes",
    )
    parser.add_argument(
        "--trigger-baud",
        type=int,
        default=115200,
        help="trigger baud (default: 115200)",
    )
    parser.add_argument(
        "--trigger-parity",
        choices=("even", "odd", "none", "8e1", "8n1", "8o1"),
        default="even",
        help="trigger parity (default: even)",
    )
    parser.add_argument(
        "--isp-parity",
        choices=("even", "odd", "none", "8e1", "8n1", "8o1"),
        default="even",
        help="parity used for ISP commands (default: even)",
    )
    parser.add_argument(
        "--fuser",
        type=parse_int,
        default=24_000_000,
        help="oscillator frequency for baud reload (default: 24000000)",
    )
    parser.add_argument(
        "--family",
        choices=("auto", "stc8", "stc15"),
        default="auto",
        help="force a protocol family instead of using the MCU-ID heuristic",
    )
    parser.add_argument(
        "--sync-attempts",
        type=int,
        default=3,
        help="number of trigger/sync attempts (default: 3)",
    )
    parser.add_argument(
        "--sync-pulses",
        type=int,
        default=12000,
        help="0x7F sync iterations per baud (default: 12000)",
    )
    parser.add_argument(
        "--sync-timeout",
        type=float,
        default=20.0,
        help="overall trigger/sync timeout in seconds (default: 20; 0 disables)",
    )
    parser.add_argument(
        "--sync-batch",
        type=int,
        default=8,
        help="0x7F bytes per sync iteration (default: 8)",
    )
    parser.add_argument(
        "--sync-interval-ms",
        type=float,
        default=1.0,
        help="delay between sync iterations in ms (default: 1.0)",
    )
    parser.add_argument(
        "--ack-timeout",
        type=float,
        default=0.5,
        help="0x01 ACK timeout in seconds (default: 0.5)",
    )
    parser.add_argument(
        "--erase-timeout",
        type=float,
        default=3.0,
        help="erase ACK timeout in seconds (default: 3.0)",
    )
    parser.add_argument(
        "--block-timeout",
        type=float,
        default=None,
        help="block ACK timeout in seconds (default: auto, at least 3.0)",
    )
    parser.add_argument(
        "--block-retries",
        type=int,
        default=6,
        help="block-write attempts (default: 6)",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="enable frame-level debug logging",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="suppress progress and informational logging",
    )


def _add_reset_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--no-reset",
        action="store_true",
        help="do not send the final run/reset command",
    )


def _add_program_options(parser: argparse.ArgumentParser, *, include_address: bool) -> None:
    parser.add_argument(
        "--baud",
        type=int,
        default=None,
        help="data-write baud after the 0x01 parameter stage "
        "(default: same as --handshake-baud, normally 115200)",
    )
    parser.add_argument(
        "--format",
        choices=("auto", "hex", "bin"),
        default="auto",
        help="input format (default: guess from extension/content)",
    )
    if include_address:
        parser.add_argument(
            "--address",
            type=parse_int,
            default=0,
            help="base address for a binary image (default: 0)",
        )
    parser.add_argument(
        "--erase",
        choices=("auto", "whole", "page", "none"),
        default="auto",
        help="erase mode: auto=page for BSL>=7.5, whole for older; "
        "whole/page are explicit; none skips erase",
    )
    parser.add_argument(
        "--no-verify-hex",
        action="store_true",
        help="accept Intel HEX records with bad checksums",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="detect/validate and report the plan without erasing or writing",
    )
    _add_reset_arg(parser)
    _add_common_args(parser)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="stctool",
        description="esptool-like programmer for STC 8051/STC8/STC15/STC32 MCUs",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    detect = subparsers.add_parser(
        "detect",
        aliases=["chip_id", "flash_id"],
        help="enter ISP and print the MCU ID / BSL / model",
    )
    _add_common_args(detect)
    detect.set_defaults(func=cmd_detect)

    program = subparsers.add_parser(
        "program",
        help="write an Intel HEX or binary image",
    )
    program.add_argument("file", help="firmware file (.hex, .ihx or .bin)")
    _add_program_options(program, include_address=True)
    program.set_defaults(func=cmd_program)

    write_flash = subparsers.add_parser(
        "write_flash",
        help="esptool-style form: write_flash <address> <file>",
    )
    write_flash.add_argument(
        "address",
        type=parse_int,
        help="base address for a binary image (ignored for Intel HEX)",
    )
    write_flash.add_argument("file", help="firmware file (.hex, .ihx or .bin)")
    _add_program_options(write_flash, include_address=False)
    write_flash.set_defaults(func=cmd_program)

    erase = subparsers.add_parser(
        "erase",
        aliases=["erase_flash"],
        help="erase the entire user flash",
    )
    erase.add_argument(
        "--baud",
        type=int,
        default=None,
        help="data baud used for the erase stage "
        "(default: same as --handshake-baud, normally 115200)",
    )
    _add_reset_arg(erase)
    _add_common_args(erase)
    erase.set_defaults(func=cmd_erase)

    reset = subparsers.add_parser(
        "reset",
        aliases=["run"],
        help="enter ISP and reset/run the target",
    )
    _add_common_args(reset)
    reset.set_defaults(func=cmd_reset)

    chips = subparsers.add_parser("chips", help="list known MCU IDs and models")
    chips.add_argument(
        "--filter",
        default="",
        help="only show models containing this substring",
    )
    chips.set_defaults(func=cmd_chips)

    ports = subparsers.add_parser("ports", help="list serial ports")
    ports.set_defaults(func=cmd_ports)

    version = subparsers.add_parser("version", help="print version information")
    version.set_defaults(func=cmd_version)

    return parser


def _configure_logging(args: argparse.Namespace) -> None:
    if getattr(args, "verbose", 0) >= 1:
        level = logging.DEBUG
    elif getattr(args, "quiet", False):
        level = logging.WARNING
    else:
        level = logging.INFO
    logging.basicConfig(level=level, format="%(message)s", force=True)


def _make_options(args: argparse.Namespace) -> ProgramOptions:
    magic = (
        parse_magic(args.trigger_magic, is_hex=args.trigger_hex)
        if args.trigger
        else b"@STCISP#"
    )
    trigger = TriggerConfig(
        enabled=bool(args.trigger),
        magic=magic,
        baud=int(args.trigger_baud),
        parity=normalize_parity(args.trigger_parity),
    )
    data_baud = (
        int(args.baud)
        if getattr(args, "baud", None) is not None
        else int(args.handshake_baud)
    )
    return ProgramOptions(
        handshake_baud=int(args.handshake_baud),
        data_baud=data_baud,
        fuser=int(args.fuser),
        family=args.family,
        trigger=trigger,
        sync_attempts=int(args.sync_attempts),
        sync_pulses=int(args.sync_pulses),
        sync_timeout=float(args.sync_timeout),
        pulse_batch=int(args.sync_batch),
        pulse_interval=float(args.sync_interval_ms) / 1000.0,
        isp_parity=normalize_parity(args.isp_parity),
        erase=getattr(args, "erase", "auto"),
        reset=not getattr(args, "no_reset", False),
        dry_run=bool(getattr(args, "dry_run", False)),
        block_retries=int(args.block_retries),
        ack_timeout=float(args.ack_timeout),
        erase_timeout=float(args.erase_timeout),
        block_timeout=(
            None if args.block_timeout is None else float(args.block_timeout)
        ),
    )


def _open_transport(args: argparse.Namespace, options: ProgramOptions) -> SerialTransport:
    port = args.port or os.environ.get("STCTOOL_PORT") or auto_detect_port()
    if options.trigger.enabled:
        initial_baud = options.trigger.baud
        initial_parity = options.trigger.parity
    else:
        initial_baud = options.handshake_baud
        initial_parity = options.isp_parity
    LOGGER.info("Using serial port %s", port)
    transport = SerialTransport(
        port=port,
        baud=initial_baud,
        parity=initial_parity,
        logger=LOGGER,
    )
    return transport.open()


def _run_session(
    args: argparse.Namespace,
    callback,
):
    options = _make_options(args)
    transport = _open_transport(args, options)
    progress = ConsoleProgress(enabled=not getattr(args, "quiet", False))
    session = Session(transport, logger=LOGGER, progress=progress)
    try:
        return callback(session, options)
    finally:
        progress.finish()
        transport.close()


def _print_status(result: SyncResult) -> None:
    status = result.status
    caps = resolve_chip_caps(status.magic)
    model = caps.model or "unknown"
    print(f"Chip:    {model}")
    print(f"MCU ID:  0x{status.magic:04X}")
    print(f"BSL:     {status.bsl}")
    print(f"Family:  {status.series}")
    print(f"ROM:     {caps.describe() if caps.model else 'unknown'}")
    print(f"Synced:  {result.baud} baud")


def cmd_detect(args: argparse.Namespace) -> int:
    result = _run_session(args, lambda session, options: session.detect(options))
    _print_status(result)
    return 0


def cmd_program(args: argparse.Namespace) -> int:
    image = load_image(
        args.file,
        fmt=args.format,
        address=parse_int(args.address),
        verify_checksum=not args.no_verify_hex,
    )
    print(f"Image:   {image.describe()}", flush=True)

    def action(session: Session, options: ProgramOptions) -> ProgramResult:
        return session.program(image, options)

    result = _run_session(args, action)
    _print_status(SyncResult(status=result.status, baud=result.sync_baud))
    print(f"Data:    {result.data_baud} baud")
    if result.erased:
        erase_text = "page erase" if result.fwver >= BSL_75 else "whole-chip erase"
    else:
        erase_text = "skipped"
    print(f"Erase:   {erase_text}")
    print(
        f"Write:   {result.blocks_written} block(s), "
        f"{format_size(result.bytes_written)} transmitted at {result.data_baud} baud"
    )
    print(f"Reset:   {'sent' if result.reset_sent else 'skipped'}")
    if result.blocks_written == 0 and not result.erased:
        print("Note:    image contained no non-0xFF blocks")
    return 0


def cmd_erase(args: argparse.Namespace) -> int:
    def action(session: Session, options: ProgramOptions) -> EraseResult:
        return session.erase(options)

    result = _run_session(args, action)
    _print_status(SyncResult(status=result.status, baud=result.sync_baud))
    print(f"Data:    {result.data_baud} baud")
    print("Erase:   whole chip (best effort)")
    print(f"Reset:   {'sent' if result.reset_sent else 'skipped'}")
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    result = _run_session(args, lambda session, options: session.reset(options))
    _print_status(result)
    print("Reset:   sent")
    return 0


def cmd_chips(args: argparse.Namespace) -> int:
    entries = find_chips(args.filter) if args.filter else all_chips()
    for magic, name in entries:
        print(f"0x{magic:04X}  {name}")
    print(f"\n{len(entries)} chip(s)")
    return 0


def cmd_ports(args: argparse.Namespace) -> int:
    ports = list_serial_ports()
    if not ports:
        print("No serial ports found.")
        return 0
    for device, description in ports:
        print(f"{device}  {description}")
    return 0


def cmd_version(args: argparse.Namespace) -> int:
    print(f"stctool {__version__}")
    try:
        import serial

        print(f"pyserial {serial.VERSION}")
    except Exception:
        print("pyserial not installed")
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    _configure_logging(args)
    try:
        return int(args.func(args))
    except StcToolError as exc:
        print(f"stctool: error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"stctool: error: {exc}", file=sys.stderr)
        return 1
    except ValueError as exc:
        print(f"stctool: error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("stctool: interrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
