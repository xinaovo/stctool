# STC ISP UART Download Protocol

This document specifies the UART in-system programming (ISP) protocol used by
STC 8051-family MCUs, including STC8, STC15, STC32 and compatible devices.
It covers bootloader entry, framing, the command set, baud-rate programming,
address mapping and the full download sequence.

The protocol is byte-oriented and independent of the physical transport. The
same byte stream can be carried by a USB-UART bridge, a native USB CDC
interface, or a wireless bridge that forwards UART data.

---

## 1. Overview

The host communicates with the MCU's bootloader (BSL) over a UART. A download
session has five stages:

1. **Enter the bootloader** by reset/power-cycle, or by sending a magic string
   recognized by the user application.
2. **Synchronize** by streaming `0x7F` bytes until the BSL returns a `0x50`
   status frame.
3. **Configure** the BSL UART with the `0x01` command.
4. **Prepare and erase** with `0x05` and `0x03`.
5. **Write blocks**, then send the run/reset command (`0xFF` or `0x82`).

Every command is wrapped in a frame with a 16-bit additive checksum. The BSL
acknowledges each command with a response frame.

There are three protocol generations, selected by the BSL version:

| BSL version | Code threshold | Characteristics |
|---|---|---|
| `< 7.2` | `< 0x72` | Minimal prepare/erase payloads, 16-bit address + page bit |
| `7.2 – 7.4` | `0x72 ≤ version < 0x75` | `5A A5` sentinels on prepare/erase, 16-bit address + page bit |
| `≥ 7.5` | `≥ 0x75` | 64-byte blocks, 18-bit relative address, page erase, `0xFF` run |

---

## 2. Link Layer

### 2.1 UART settings

| Parameter | Value |
|---|---|
| Data bits | 8 |
| Stop bits | 1 |
| Parity during ISP commands | Even (8E1) |
| Parity during application trigger | Configurable; matches the target application |
| Handshake baud | 115200 |
| Data-stage baud | Selected by the host; clamped to 115200 for BSL ≥ 7.5 |
| Reload-calculation oscillator | 24 MHz (typical) |

The application trigger may be sent at the target application's UART settings.
The ISP command phase uses 8E1. When the trigger parity differs from 8E1, the
host switches to 8E1 after receiving the `0x50` status frame.

### 2.2 The `0x7F` synchronization byte

`0x7F` is the synchronization byte. Transmitted LSB-first, its eight data bits
are `1,1,1,1,1,1,1,0`. After the final `0`:

- 8N1 sends a stop bit `1`.
- 8E1 sends an even-parity bit `1` (seven data bits are `1`, so even parity is
  `1`) followed by a stop bit `1`.

The parity bit is indistinguishable from an extra stop/idle `1` to an 8N1
receiver, so `0x7F` synchronizes the link under either parity setting.

### 2.3 Timing requirements

- The BSL expects the `0x01` command within approximately **100 ms** after it
  returns the `0x50` status frame.
- After the `0x05` acknowledgement, the `0x03` erase command must follow
  promptly; a short delay of about **10 ms** is typical.
- After the `0x03` acknowledgement on BSL ≥ 7.5, allow about **10 ms** before
  the first block write.
- The host should not send non-`0x7F` bytes while the target is still trying
  to enter the bootloader; extra traffic can make the BSL exit.

---

## 3. Entering the Bootloader

### 3.1 Reset or power-cycle

The BSL runs briefly after reset. The host streams `0x7F` during this window
until the BSL responds. This is the most universal entry method.

### 3.2 Magic-string trigger

Many applications implement a "no power-cycle" trigger. The default magic
string is:

```text
@STCISP#
```

Its byte representation is:

```text
40 53 54 43 49 53 50 23
```

The host sends the magic string at the application's baud rate and parity,
then immediately streams `0x7F`. The magic string is configurable in text or
hex form. It should be sent once per attempt; repeated non-`0x7F` traffic can
prevent the BSL from locking.

### 3.3 Synchronization loop

The host writes batches of `0x7F` and waits for a valid status frame. A
practical batch size is **8 bytes per 1 ms** on a USB-UART link. Very sparse
traffic takes longer to lock; very large bursts can leave echoed `0x7F` bytes
in the receive buffer, which can interfere with later block acknowledgements.

On receiving the `0x50` frame:

1. If the trigger parity was not 8E1, switch the host UART to 8E1 and send one
   more short `0x7F` burst.
2. Allow a short settling interval (about 45 ms is typical).
3. Discard remaining input bytes and begin the command phase.

A reset-line pulse only resets the MCU; it does not by itself force ISP
download mode. The magic trigger or a power-cycle is required.

---

## 4. Frame Format

### 4.1 Layout

| Offset | Size | Field | Value |
|---:|---:|---|---|
| 0 | 2 | Preamble | `46 B9` |
| 2 | 1 | Direction | `6A` host → MCU; `68` MCU → host |
| 3 | 1 | Reserved | `00` (may be omitted on receive) |
| 4 | 1 | Length | `payload_length + 6` |
| 5 | N | Payload | Command byte and data |
| 5+N | 2 | Checksum | Big-endian 16-bit sum |
| 7+N | 1 | Trailer | `16` |

The total frame length is `N + 8`. Because the length field is one byte, the
maximum payload is **249 bytes** and the maximum frame is **257 bytes**.

### 4.2 Checksum

```text
checksum = length + direction + sum(payload[0..N-1])
checksum_hi = (checksum >> 8) & 0xFF
checksum_lo =  checksum       & 0xFF
```

The checksum covers the length, direction and payload. It does not cover the
preamble or the trailer.

### 4.3 Frame examples

Host command `0x05 00 00 5A A5`:

```text
46 B9 6A 00 0B 05 00 00 5A A5 01 79 16
```

Host command `0x03 00 00 5A A5`:

```text
46 B9 6A 00 0B 03 00 00 5A A5 01 77 16
```

Host command `0xFF`:

```text
46 B9 6A 00 07 FF 01 70 16
```

Host command `0x82`:

```text
46 B9 6A 00 07 82 00 F3 16
```

### 4.4 Receive framing

The receiver should scan for `0xB9`, accept an optional `0x00` reserved byte,
validate the length, trailer and checksum, and discard any bytes outside a
valid frame. This allows the host to recover from partial reads, line noise or
echoed data.

---

## 5. Status Frame (`0x50`)

After synchronization, the BSL returns a normal frame with direction `0x68`
and a payload beginning with `0x50`. The payload must be at least **22 bytes**;
the complete frame is at least **30 bytes**.

| Payload offset | Meaning |
|---:|---|
| 0 | Status opcode: `0x50` |
| 4 | Parameter byte (`arg`) |
| 17 | BSL version, packed as two nibbles: high nibble major, low nibble minor |
| 20–21 | MCU ID, 16-bit big-endian |

The remaining payload bytes are reserved or chip-specific and are not required
for the download sequence.

### 5.1 BSL version encoding

The version byte is displayed as `major.minor` from its two nibbles. Protocol
comparisons use the nibbles concatenated and interpreted as hex:

```text
BSL 7.2  -> byte 0x72 -> comparison code 0x72
BSL 7.5  -> byte 0x75 -> comparison code 0x75
```

### 5.2 Family selection

For protocol-profile selection, MCU IDs with high byte `0xF2` use the legacy
STC15 profile; all other IDs use the STC8 profile. The profile determines the
block size, reload formula and parameter-tail bytes. The selected family can
also be forced by the host when the automatic classification is unsuitable.

---

## 6. Command Set

All commands are host → MCU (direction `0x6A`). Responses are MCU → host
(direction `0x68`).

### 6.1 `0x01` — Set UART parameters

Payload:

```text
01  P1  P2  RL_H  RL_L  T0  T1  T2
```

| Field | BSL < 7.5 | BSL ≥ 7.5 |
|---|---|---|
| `P1` | `arg` from the status frame | `0x00` |
| `P2` | `0x40` | `0x00` |
| `RL` | 16-bit UART reload, big-endian | same |
| `T0..T2` | Profile tail (see below) | same |

Profile tail:

- **STC8:** `00 00 97`
- **STC15:** `RL2_H RL2_L 81`

The command is sent at the handshake baud. Its acknowledgement means the BSL
has accepted the new parameters; the host then switches to the data baud.

- **Response:** payload byte 0 is `0x01`.
- **Timeout:** 500 ms.
- **Retry:** up to 4 attempts, with 16 × `0x7F` and a 20 ms pause between
  attempts.

Example, STC8 at 115200, BSL ≥ 7.5:

```text
46 B9 6A 00 0E 01 00 00 FF CC 00 00 97 02 DB 16
```

### 6.2 `0x05` — Prepare programming

Payload:

| BSL version | Payload |
|---|---|
| ≥ 7.2 | `05 00 00 5A A5` |
| < 7.2 | `05` |

- **Response:** payload byte 0 is `0x05`.
- **Timeout:** 300 ms.
- **Retry:** up to 3 attempts, 40 ms between attempts.
- **Post-ack:** for BSL ≥ 7.5, wait about 10 ms before sending `0x03`.

Example:

```text
46 B9 6A 00 0B 05 00 00 5A A5 01 79 16
```

### 6.3 `0x03` — Erase

Payload:

| BSL version | Payload | Meaning |
|---|---|---|
| ≥ 7.5 | `03  P_H  P_L  5A A5` | Erase from page number `P` |
| 7.2 – 7.4 | `03  00  00  5A A5` | Whole-chip erase |
| < 7.2 | `03  00` | Whole-chip erase |

For BSL ≥ 7.5:

```text
rel = rel75(first_address)
P = (rel >> 8) & 0xFFFF
payload = 03  (P >> 8)  (P & 0xFF)  5A  A5
```

`P` is a 64-byte page number. Using the first written address produces a
"page erase from here" operation. Sending `P = 0` requests a whole-chip erase
(best effort).

- **Response:** payload byte 0 is `0x03`.
- **Timeout:** 3 s.
- **Post-ack:** for BSL ≥ 7.5, wait about 10 ms before writing blocks.

Example, whole-chip erase on BSL 7.2–7.4:

```text
46 B9 6A 00 0B 03 00 00 5A A5 01 77 16
```

### 6.4 Block write — BSL < 7.5

Payload:

```text
CMD  A_H  A_L  5A  A5  DATA[block_size]
```

- `DATA` size is 128 bytes for STC8 and 64 bytes for STC15.
- `A` is the low 16 bits of the absolute image address.
- Command bits:
  - `0x20` — first block of the programming session
  - `0x10` — target is the `0xFE` page
  - `0x02` — block write

| First block | Page | Command |
|---|---|---|
| yes | `0xFE` | `0x32` |
| yes | `0xFF` / normal | `0x22` |
| no | `0xFE` | `0x12` |
| no | `0xFF` / normal | `0x02` |

`0xFF0000 + offset` and plain `offset` both address the `0xFF` page. The
address field is 16-bit; the page is selected by the command bit.

- **Response:** payload begins `02 54`.
- **Timeout:** `max(3 s, 3000 / baud)`.
- **Retry:** up to 6 attempts.
- **Block selection:** blocks whose bytes are all `0xFF` may be skipped.

### 6.5 Block write — BSL ≥ 7.5

Payload:

```text
CMD  B1  B0  B3  B2  DATA[64]
```

- Block size is fixed at 64 bytes.
- `rel = rel75(absolute_address)` is an 18-bit BSL-relative address.
- Address byte order:
  - `B1 = (rel >> 8) & 0xFF`
  - `B0 =  rel       & 0xFF`
  - `B3 = (rel >> 24) & 0xFF`
  - `B2 = (rel >> 16) & 0xFF`
- Command is `0x12` when `rel < 0x10000`, otherwise `0x02`.

Example for `rel = 0x0002D800`:

```text
... 02 D8 00 00 02 <64 bytes> ...
```

- **Response:** payload begins `02 54`.
- **Timeout and retry:** same as the previous block-write form.

### 6.6 Run / reset

| BSL version | Payload | Meaning |
|---|---|---|
| ≥ 7.5 | `FF` | Run user application / reset |
| < 7.5 | `82` | Reset |

No acknowledgement is required.

### 6.7 Response summary

| Response payload | Meaning |
|---|---|
| `50 ...` | Status frame |
| `01 ...` | `0x01` parameters accepted |
| `05 ...` | `0x05` programming prepared |
| `03 ...` | `0x03` erase complete |
| `02 54 ...` | Block write acknowledged |
| anything else | Ignore during block wait; log if debugging |

---

## 7. Address Model

### 7.1 Intel HEX input

The download image is normally an Intel HEX file. The host should support:

| Record type | Meaning |
|---|---|
| `00` | Data: `address = extended_base + record_address` |
| `01` | End of file |
| `02` | Extended segment address: `value << 4` |
| `04` | Extended linear address: `value << 16` |

Record types `03` and `05` are start addresses and do not contribute data.
Missing bytes read as `0xFF` (erased flash). The protocol itself is
address-based; the host does not need to send a contiguous image if entire
blocks can be skipped.

### 7.2 BSL < 7.5: 16-bit address plus page bit

- Normal code / `0xFF` page: send `address & 0xFFFF`.
- `0xFE` page: send `address & 0xFFFF` and set command bit `0x10`.
- The first transmitted block also sets bit `0x20`.

Therefore:

- `0x000000–0x00FFFF` and `0xFF0000–0xFFFFFF` address the same `0xFF` page.
- `0xFE0000–0xFEFFFF` address the `FE` page, available only on chips with
  more than 64 KiB of ROM.
- Other high-address ranges are not representable by this form and should be
  rejected by the host.

### 7.3 BSL ≥ 7.5: `rel75` mapping

```text
rel75(address):
    if address >= 0xFC2800:
        return address - 0xFC2800
    if address < 0x10000:
        return 0x2D800 + address
    return (address - 0xFC2800) & 0x3FFFF
```

`rel` is an 18-bit address in the BSL's 256 KiB space. The standard mappings
are:

| Absolute image address | `rel75` | Region |
|---|---|---|
| `0x000000–0x00FFFF` | `0x2D800–0x3D7FF` | `0xFF` page / main 64 KiB code |
| `0x010000–0x01FFFF` | `0x0D800–0x1D7FF` | linear second 64 KiB code |
| `0xFE0000–0xFEFFFF` | `0x1D800–0x2D7FF` | `FE` page / second 64 KiB bank |
| `0xFF0000–0xFFFFFF` | `0x2D800–0x3D7FF` | `FF` page, same as low 64 KiB |
| `0xFC2800–0xFDFFFF` | `0x00000–0x1D7FF` | remaining alias of the high range |

The expected code-page layout is:

```text
0x00000 ┌─────────────────────────────┐
        │ reserved / bootloader       │ 54 KiB
0x0D800 ├─────────────────────────────┤
        │ linear bank 0x10000–0x1FFFF │ 64 KiB
0x1D800 ├─────────────────────────────┤
        │ FE page 0xFE0000–0xFEFFFF   │ 64 KiB
0x2D800 ├─────────────────────────────┤
        │ FF page 0xFF0000–0xFFFFFF   │ 64 KiB
        │ (and low 0x0000–0xFFFF)     │
0x3D800 └─────────────────────────────┘
```

Addresses in `0x020000–0xFC27FF` fall through the mask in the general branch
and wrap modulo `0x40000`. Such addresses are not part of the normal code
images and should be rejected.

### 7.4 Image validation

Before erasing, validate the image against the chip model identified by the
MCU ID:

- Data in the `0xFE` page requires a chip with more than 64 KiB ROM.
- Linear addresses above 64 KiB require a chip with more than 64 KiB ROM.
- The highest address must fit the chip's ROM size.
- On a ≤64 KiB chip, the top 1 KiB of the `0xFF` page is reserved for user
  EEPROM; warn if code reaches it.
- `.bin` images can be placed at a base address and use the same rules.

---

## 8. Baud-Rate Reload Calculation

The BSL uses a 16-bit UART reload value computed from the oscillator frequency
and the target baud. The conventional oscillator value is 24 MHz.

### 8.1 STC8 profile

```text
RL = (0x10000 - floor((FUSER / baud + 2) / 4)) & 0xFFFF
```

- Integer truncation is intentional.
- Parameter tail: `00 00 97`.

### 8.2 STC15 profile

```text
RL  = (0x10000 - round((FUSER + baud / 2) / baud)) & 0xFFFF
RL2 = (0x10000 - round((FUSER + baud / 2) / baud * 1.5)) & 0xFFFF
```

- `round` means nearest integer, half up.
- Parameter tail: `RL2_H RL2_L 81`.
- Block size: 64 bytes.

### 8.3 Example values at 24 MHz

| Baud | STC8 `RL` | STC15 `RL` | STC15 `RL2` |
|---:|---:|---:|---:|
| 9600 | `0xFD8F` | `0xF63B` | `0xF159` |
| 38400 | `0xFF64` | `0xFD8E` | `0xFC56` |
| 57600 | `0xFF98` | `0xFE5F` | `0xFD8E` |
| 115200 | `0xFFCC` | `0xFF2F` | `0xFEC7` |
| 230400 | `0xFFE6` | `0xFF97` | `0xFF63` |
| 460800 | `0xFFF3` | `0xFFCB` | `0xFFB1` |
| 921600 | `0xFFF9` | `0xFFE5` | `0xFFD8` |
| 1000000 | `0xFFFA` | `0xFFE7` | `0xFFDB` |
| 2000000 | `0xFFFD` | `0xFFF3` | `0xFFED` |
| 4000000 | `0xFFFE` | `0xFFF9` | `0xFFF6` |

### 8.4 Effective data baud

- The `0x01` packet is sent at the handshake rate and advertises the data
  rate.
- After the `0x01` acknowledgement, the host switches to the advertised rate.
- If the handshake succeeded at a lower fallback rate, that rate should be
  used for the data stage unless the host explicitly changes it.
- For BSL ≥ 7.5, the data stage is limited to **115200 baud**.
- On a host-side retry, avoid switching baud in the middle of the session.

---

## 9. Programming Sequence

### 9.1 Detect

```text
[optional] magic + 0x7F
repeat 0x7F batches until 0x50
parse 0x50:
    MCU ID
    BSL version
    arg
    family profile
```

### 9.2 Program

```text
1. Enter bootloader and synchronize.
2. Read the 0x50 status; derive BSL generation, family and data baud.
3. Validate the image against the chip model.
4. Send 0x01; wait for 0x01 ACK.
5. Switch to the data baud.
6. Send 0x05; wait for 0x05 ACK.
7. For BSL >= 7.5, wait about 10 ms.
8. Send 0x03 with the required erase mode; wait for 0x03 ACK.
9. For BSL >= 7.5, wait about 10 ms.
10. Build the block list, skip all-0xFF blocks, and write each block.
11. Send 0xFF (BSL >= 7.5) or 0x82 (older) to run.
```

### 9.3 Retry policy

| Phase | Behaviour |
|---|---|
| Sync | Repeat `0x7F`; optionally retry at lower baud rates |
| `0x01` | 4 attempts, 500 ms each, `0x7F` pad and 20 ms pause |
| `0x05` | 3 attempts, 300 ms each, 40 ms pause |
| `0x03` | 1 attempt, 3 s |
| Block | 6 attempts, 3 s or longer depending on baud |
| Whole session | Host may retry safe pre-erase failures |

Non-acknowledgement frames received during a block wait should be discarded.
Echoed host frames (direction `0x6A`) are a sign that the target has left the
BSL and is running the user application.

### 9.4 Read-back and verification

The protocol sequence described here is write/erase/detect/reset only. It does
not define a read-back or image-verification command. A host may compute a
local digest of the image for logging, but the MCU does not return flash
contents through this sequence.

---

## 10. Version Matrix

| Feature | BSL < 7.2 | BSL 7.2–7.4 | BSL ≥ 7.5 |
|---|---|---|---|
| `0x01` P1/P2 | `arg`, `0x40` | `arg`, `0x40` | `0x00`, `0x00` |
| `0x05` payload | `05` | `05 00 00 5A A5` | `05 00 00 5A A5` |
| `0x03` payload | `03 00` | `03 00 00 5A A5` | `03 <page_hi> <page_lo> 5A A5` |
| Block size | 128 (STC8) / 64 (STC15) | 128 / 64 | 64 |
| Block address | 16-bit + page bit | 16-bit + page bit | `rel75` + 4-byte address |
| First-block bit | `0x20` | `0x20` | none |
| Run/reset | `0x82` | `0x82` | `0xFF` |
| Data baud | host-selected | host-selected | limited to 115200 |

---

## Appendix A — Constants

| Constant | Value |
|---|---|
| Frame preamble | `46 B9` |
| Host direction | `6A` |
| MCU direction | `68` |
| Frame trailer | `16` |
| Length adjustment | `+6` |
| Maximum payload | 249 bytes |
| Sync byte | `7F` |
| Status opcode | `50` |
| Set parameters | `01` |
| Prepare programming | `05` |
| Erase | `03` |
| Block write | `02` |
| First-block bit | `20` |
| FE-page bit | `10` |
| Block acknowledgement | `02 54` |
| Run, BSL ≥ 7.5 | `FF` |
| Reset, older BSL | `82` |
| Payload sentinel | `5A A5` |
| Default trigger | `@STCISP#` = `40 53 54 43 49 53 50 23` |
| BSL 7.2 threshold | `0x72` |
| BSL 7.5 threshold | `0x75` |
| `rel75` low base | `0x2D800` |
| `rel75` high base | `0xFC2800` |
| `rel75` mask | `0x3FFFF` |

## Appendix B — Frame Examples

The `0x01` examples use `P1 = P2 = 0`, the BSL ≥ 7.5 form. For BSL < 7.5,
replace the two payload bytes after `01` with `arg, 0x40`.

| Purpose | Frame |
|---|---|
| STC8 `0x01` at 115200, BSL ≥ 7.5 | `46 B9 6A 00 0E 01 00 00 FF CC 00 00 97 02 DB 16` |
| STC8 `0x01` at 460800, P1/P2 = 0 (illustrative) | `46 B9 6A 00 0E 01 00 00 FF F3 00 00 97 03 02 16` |
| STC15 `0x01` at 38400, P1/P2 = 0 (illustrative) | `46 B9 6A 00 0E 01 00 00 FD 8E FC 56 81 03 D7 16` |
| `0x05` BSL ≥ 7.2 | `46 B9 6A 00 0B 05 00 00 5A A5 01 79 16` |
| `0x03` BSL 7.2–7.4 whole-chip | `46 B9 6A 00 0B 03 00 00 5A A5 01 77 16` |
| `0xFF` run | `46 B9 6A 00 07 FF 01 70 16` |
| `0x82` reset | `46 B9 6A 00 07 82 00 F3 16` |
| Old block 0, FF page, 128 zero bytes | `46 B9 6A 00 8B 22 00 00 5A A5 00 ×128 02 16` |

## Appendix C — Glossary

| Term | Meaning |
|---|---|
| BSL | Bootloader / in-system programming monitor |
| MCU ID | 16-bit chip identifier returned in the `0x50` status frame |
| `arg` | Parameter byte from status offset 4, used by older BSLs |
| `RL` | 16-bit UART reload value |
| `RL2` | STC15 secondary 1.5× reload value |
| `FE` page | Upper 64 KiB code bank on chips with more than 64 KiB ROM |
| `FF` page | Main 64 KiB code page; also aliases low addresses |
| `rel75` | 18-bit relative address used by BSL ≥ 7.5 |

*End of specification.*
