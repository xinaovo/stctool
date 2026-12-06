# stctool

An **esptool-like command-line programmer for STC MCUs** (STC8, STC15,
STC32, AI8051/STC8051 and related 8051 families).

The implementation speaks the native STC ISP UART protocol directly:

- `46 B9` framed packets with a 16-bit additive checksum
- `@STCISP#` no-power-cycle trigger + `0x7F` synchronization
- `0x50` bootloader status / MCU ID / BSL version
- `0x01` parameters, `0x05` prepare, `0x03` erase, block writes, `0xFF`/`0x82` run
- BSL version-dependent addressing (16-bit + page bit for old BSL,
  18-bit `rel75` for BSL >= 7.5)
- built-in table of 1368 MCU IDs

See [`docs/PROTOCOL.md`](docs/PROTOCOL.md) for the protocol specification.

## Install

This project uses [uv](https://docs.astral.sh/uv/) for its virtual environment.

```bash
# Create/update .venv and install the project + dev dependencies
uv sync

# Run without activating the environment
uv run stctool version

# Or activate it and use the console script directly
source .venv/bin/activate
stctool version
```

`uv sync` creates `.venv/`, resolves dependencies from `pyproject.toml`, and
writes `uv.lock`.  The examples below assume the environment is activated, or
you can prefix the commands with `uv run`.

For a plain pip-based install, `python -m pip install .` still works; the only
runtime dependency is `pyserial`.

## Quick start

```bash
# See available serial ports
stctool ports

# Detect the chip
stctool detect -p /dev/ttyUSB0

# Write an Intel HEX image (default: 115200 baud, auto erase, reset)
stctool program firmware.hex -p /dev/ttyUSB0

# Write a raw binary at address 0
stctool program firmware.bin --address 0x0000 -p COM3

# esptool-style form (address first)
stctool write_flash 0x0000 firmware.bin -p COM3

# Try a higher data rate on an older BSL (BSL >= 7.5 is clamped to 115200)
stctool program firmware.hex -p /dev/ttyUSB0 --baud 460800

# Erase the whole chip and reset
stctool erase -p /dev/ttyUSB0

# Enter ISP and reset/run without writing
stctool reset -p /dev/ttyUSB0

# Search the built-in MCU table
stctool chips --filter STC8H
```

If `--port` is omitted, stctool uses `STCTOOL_PORT` if set, otherwise
auto-selects the only serial port, preferring an STC VID (`0x34BF`).

## Trigger / no-power-cycle

By default stctool sends the STC no-power-cycle magic `@STCISP#` at 115200
8E1, then streams `0x7F` until the bootloader returns its `0x50` status.  The
target application must be built to recognize that magic (the STC-ISP
"不断电下载" feature), or you can power-cycle the target and use:

```bash
stctool program firmware.hex -p /dev/ttyUSB0 --no-trigger
```

Other trigger settings:

```bash
stctool detect -p COM3 \
  --trigger-magic "@STCISP#" \
  --trigger-baud 115200 \
  --trigger-parity even

# Hex magic
stctool detect -p COM3 --trigger-hex --trigger-magic "40 53 54 43 49 53 50 23"
```

If a different trigger baud is used, stctool first syncs at that baud, then
falls back through 115200/57600/38400/19200/9600.

> STC15/STC12-class targets often do not implement the magic trigger.  Use
> `--no-trigger` and power-cycle (or reset) the target while stctool streams
> `0x7F`.

## What gets written

- **Intel HEX** (`.hex`, `.ihx`) — absolute addresses are used as-is, including
  STC's segmented `0xFFxxxx` and `0xFExxxx` conventions.  HEX checksums are
  verified unless `--no-verify-hex` is passed.
- **Binary** (`.bin`) — placed at `--address` (default `0`).

Before erasing, the tool checks the image against the model decoded from the
MCU ID:

- FE-page data requires a chip with more than 64 KiB ROM
- linear, FE-page and FF-page addresses must fit the parsed ROM size

This prevents accidentally erasing a target and then failing because the image
does not fit.

## Erase modes

| `--erase` | Behaviour |
|---|---|
| `auto` (default) | BSL >= 7.5: page erase from the image's first address. Older BSL: whole-chip erase. |
| `whole` | Whole-chip erase (modern BSL sends page 0). |
| `page` | Page erase from the image's first address; requires BSL >= 7.5. |
| `none` | Skip erase (target must already be erased). |

## Useful options

```text
--handshake-baud N     Initial/sync baud (default 115200)
--baud N               Data-write baud after 0x01 (default: handshake baud)
--family auto|stc8|stc15
--fuser HZ             Oscillator for reload calculation (default 24 MHz)
--sync-attempts N      Trigger/sync attempts (default 3)
--sync-pulses N        0x7F iterations per baud (default 12000)
--sync-timeout SEC     Overall sync timeout (default 20; 0 disables)
--block-retries N      Block-write attempts (default 6)
--block-timeout SEC    Override the automatic block ACK timeout
--dry-run              Detect and validate without erasing/writing
                       (still enters ISP and sends a final reset unless
                       --no-reset)
-v                      Frame-level debug logging
-q                     Quiet
```

## Library use

```python
from stctool.hexfile import load_hex
from stctool.session import ProgramOptions, Session
from stctool.transport import SerialTransport

transport = SerialTransport("/dev/ttyUSB0", baud=115200, parity="even").open()
session = Session(transport)
session.program(load_hex("firmware.hex"), ProgramOptions(data_baud=115200))
transport.close()
```

## Development

```bash
uv sync
uv run pytest -q
uv run stctool chips --filter STC32G
```

The test suite includes a simulated STC bootloader, so it does not need
hardware or a serial port.

## Hardware note: STC-USB-Link1D on Linux

The Link1D’s two CDC COM-port functions currently have malformed CDC Union /
Call Management descriptors. Linux’s `cdc_acm` driver therefore may not create
`/dev/ttyACM*`, even though `lsusb` shows `34bf:1005`. Use an external
USB-UART adapter or a WebUSB/libusb path until the descriptor issue is
resolved.

## Limitations

- The implementation supports **write/erase/detect/reset only**; no
  read-back/verify command is defined.
- Only the serial transport is implemented; bridge transports are not part of
  the CLI.
- `nRST` cannot force STC ISP download mode; use the magic trigger or a
  power-cycle.
- Modern BSL (>= 7.5) limits the data stage to 115200 baud, consistent with
  STC-ISP-compatible behavior.
