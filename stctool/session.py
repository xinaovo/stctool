"""High-level STC ISP session: trigger, sync, erase, write and reset."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Tuple

from .baud import BSL_75, DEFAULT_FUSER, Profile, fallback_bauds, get_profile
from .chips import ChipCaps, resolve_chip_caps, validate_image_fits
from .errors import (
    ChipMismatchError,
    ImageError,
    ProtocolError,
    StcTimeoutError,
    UnsupportedFeature,
)
from .hexfile import HexImage
from .protocol import (
    CMD_ERASE,
    CMD_PARAMS,
    CMD_PREPARE,
    Frame,
    FrameParser,
    Status,
    block_size,
    build_erase_payload,
    build_frame,
    build_params_payload,
    build_prepare_payload,
    build_run_payload,
    build_write_payload,
    is_ack,
    is_block_ack,
    is_status,
    parse_status,
)
from .transport import SerialTransport
from .util import format_hex, normalize_parity

ProgressCallback = Callable[[str, int, int], None]

SYNC_PULSES_DEFAULT = 12000
SYNC_BATCH_DEFAULT = 8
SYNC_INTERVAL_DEFAULT = 0.001
TRIGGER_TAIL_DEFAULT = 16


@dataclass
class TriggerConfig:
    """No-power-cycle trigger settings."""

    enabled: bool = True
    magic: bytes = b"@STCISP#"
    baud: int = 115200
    parity: str = "even"
    tail_bytes: int = TRIGGER_TAIL_DEFAULT
    pre_magic_delay: float = 0.030
    post_magic_delay: float = 0.005


@dataclass
class ProgramOptions:
    """Options shared by detect/program/erase/reset."""

    handshake_baud: int = 115200
    data_baud: int = 115200
    fuser: int = DEFAULT_FUSER
    family: str = "auto"
    trigger: TriggerConfig = field(default_factory=TriggerConfig)
    sync_attempts: int = 3
    sync_pulses: int = SYNC_PULSES_DEFAULT
    sync_timeout: float = 20.0
    pulse_batch: int = SYNC_BATCH_DEFAULT
    pulse_interval: float = SYNC_INTERVAL_DEFAULT
    isp_parity: str = "even"
    erase: str = "auto"  # auto | whole | page | none
    reset: bool = True
    dry_run: bool = False
    params_retries: int = 4
    prepare_retries: int = 3
    block_retries: int = 6
    ack_timeout: float = 0.5
    prepare_timeout: float = 0.3
    erase_timeout: float = 3.0
    block_timeout: Optional[float] = None
    settle_after_status: float = 0.045
    settle_after_prepare: float = 0.010
    settle_after_erase: float = 0.010


@dataclass
class SyncResult:
    status: Status
    baud: int


@dataclass
class ProgramResult:
    status: Status
    profile: Profile
    fwver: int
    data_baud: int
    caps: ChipCaps
    blocks_written: int
    bytes_written: int
    erased: bool
    reset_sent: bool
    sync_baud: int


@dataclass
class EraseResult:
    status: Status
    fwver: int
    data_baud: int
    caps: ChipCaps
    reset_sent: bool
    sync_baud: int


class Session:
    """Drive the STC bootloader over a serial transport."""

    def __init__(
        self,
        transport: SerialTransport,
        logger: Optional[logging.Logger] = None,
        progress: Optional[ProgressCallback] = None,
    ) -> None:
        self.transport = transport
        self.logger = logger or logging.getLogger("stctool")
        self.progress = progress or (lambda phase, done, total: None)
        self.parser = FrameParser()
        self._pending: List[Frame] = []

    # ------------------------------------------------------------------ RX/TX
    def _clear_rx(self) -> None:
        self.parser.reset()
        self._pending.clear()
        self.transport.reset_input_buffer()

    def _poll(self) -> List[Frame]:
        frames = self._pending
        self._pending = []
        data = self.transport.read()
        if data:
            self.logger.debug("RX raw: %s", format_hex(data, 64))
            self.parser.feed(data)
        frames.extend(self.parser.pop_all())
        return frames

    def _write(self, payload: bytes) -> None:
        raw = build_frame(payload)
        self.logger.debug("TX: %s", format_hex(raw, 64))
        self.transport.write(raw)

    def _wait_for(self, predicate, timeout: float, description: str) -> Frame:
        deadline = time.monotonic() + timeout
        while True:
            for frame in self._poll():
                self.logger.debug("RX: %s", format_hex(frame.raw, 64))
                if predicate(frame):
                    return frame
            if time.monotonic() >= deadline:
                raise StcTimeoutError(f"timeout waiting for {description}")
            time.sleep(0.001)

    def _send_command(
        self,
        payload: bytes,
        command: int,
        timeout: float,
        description: str,
        retries: int = 1,
        retry_delay: float = 0.0,
        pad: bool = False,
    ) -> Frame:
        last_error: Optional[StcTimeoutError] = None
        for attempt in range(1, max(1, retries) + 1):
            self._clear_rx()
            self._write(payload)
            try:
                return self._wait_for(
                    lambda frame: is_ack(frame, command), timeout, description
                )
            except StcTimeoutError as exc:
                last_error = exc
                if attempt >= retries:
                    break
                self.logger.warning(
                    "%s: no ACK (attempt %d/%d)", description, attempt, retries
                )
                if pad:
                    self.transport.write(b"\x7f" * 16)
                if retry_delay:
                    time.sleep(retry_delay)
        raise last_error or StcTimeoutError(f"timeout waiting for {description}")

    # ----------------------------------------------------------------- sync
    def _send_magic(self, trigger: TriggerConfig) -> None:
        if not trigger.magic:
            raise ProtocolError("trigger command is empty")
        if len(trigger.magic) > 16:
            raise ProtocolError("trigger command must be 1..16 bytes")
        parity = normalize_parity(trigger.parity)
        self.logger.info(
            "Sending trigger %s at %d 8%s1",
            format_hex(trigger.magic),
            trigger.baud,
            {"none": "N", "even": "E", "odd": "O"}[parity],
        )
        self.transport.reopen(trigger.baud, parity, settle_ms=0)
        self._clear_rx()
        time.sleep(trigger.pre_magic_delay)
        self.transport.write(trigger.magic)
        if trigger.tail_bytes:
            self.transport.write(b"\x7f" * trigger.tail_bytes)
        time.sleep(trigger.post_magic_delay)

    def sync(
        self,
        options: Optional[ProgramOptions] = None,
        trigger: Optional[TriggerConfig] = None,
    ) -> SyncResult:
        """Enter the bootloader and return the parsed status.

        The trigger is sent once per attempt.  Each attempt tries the initial
        baud (trigger baud when a trigger is used, otherwise the handshake
        baud), then the standard lower-baud fallback ladder.
        """

        options = options or ProgramOptions()
        trigger = trigger or options.trigger
        isp_parity = normalize_parity(options.isp_parity)
        initial = trigger.baud if trigger.enabled else options.handshake_baud
        ladder = [initial]
        for baud in fallback_bauds(options.handshake_baud):
            if baud not in ladder:
                ladder.append(baud)
        if trigger.enabled:
            for baud in fallback_bauds(trigger.baud):
                if baud not in ladder:
                    ladder.append(baud)

        deadline = (
            time.monotonic() + options.sync_timeout
            if options.sync_timeout and options.sync_timeout > 0
            else None
        )

        for attempt in range(1, max(1, options.sync_attempts) + 1):
            if deadline is not None and time.monotonic() >= deadline:
                raise StcTimeoutError(
                    f"sync timed out after {options.sync_timeout:.1f}s"
                )
            if trigger.enabled:
                self._send_magic(trigger)
                first_rung = True
            else:
                self.transport.reopen(
                    options.handshake_baud, isp_parity, settle_ms=60
                )
                self._clear_rx()
                first_rung = False

            for baud in ladder:
                if deadline is not None and time.monotonic() >= deadline:
                    raise StcTimeoutError(
                        f"sync timed out after {options.sync_timeout:.1f}s"
                    )
                parity = normalize_parity(trigger.parity) if trigger.enabled else isp_parity
                # After the trigger the port is already at the trigger baud and
                # parity.  Do not reopen (reopening clears the input buffer and
                # would discard the 0x50 response) for that first rung.
                if (
                    first_rung
                    and self.transport.baud == baud
                    and normalize_parity(self.transport.parity) == parity
                ):
                    first_rung = False
                else:
                    self.transport.reopen(baud, parity, settle_ms=60)
                    self._clear_rx()
                self.logger.info(
                    "Syncing at %d baud (attempt %d/%d)",
                    baud,
                    attempt,
                    max(1, options.sync_attempts),
                )
                self.progress("sync", 0, options.sync_pulses)
                for pulse in range(max(1, options.sync_pulses)):
                    if deadline is not None and time.monotonic() >= deadline:
                        raise StcTimeoutError(
                            f"sync timed out after {options.sync_timeout:.1f}s"
                        )
                    self.transport.write(b"\x7f" * max(1, options.pulse_batch))
                    time.sleep(max(0.0, options.pulse_interval))
                    for frame in self._poll():
                        self.logger.debug("RX: %s", format_hex(frame.raw, 64))
                        if not is_status(frame):
                            continue
                        try:
                            status = parse_status(frame.payload)
                        except ProtocolError:
                            continue
                        self._finish_sync(status, trigger, options, isp_parity)
                        self.progress("sync", options.sync_pulses, options.sync_pulses)
                        return SyncResult(status=status, baud=baud)
                    if pulse and pulse % 500 == 0:
                        self.progress("sync", pulse, options.sync_pulses)
        raise StcTimeoutError(
            "no 0x50 status frame; check wiring, power, trigger settings and baud"
        )

    def _finish_sync(
        self,
        status: Status,
        trigger: TriggerConfig,
        options: ProgramOptions,
        isp_parity: str,
    ) -> None:
        self.logger.info(
            "Detected %s (MCU ID 0x%04X, BSL %s, family %s)",
            status.model or "unknown chip",
            status.magic,
            status.bsl,
            status.series,
        )
        trigger_parity = normalize_parity(trigger.parity) if trigger.enabled else isp_parity
        if trigger_parity != isp_parity:
            self.logger.debug("Switching to ISP parity 8%s1", isp_parity[0].upper())
            self.transport.set_parity(isp_parity)
            self.transport.write(b"\x7f" * max(1, options.pulse_batch))
        if options.settle_after_status:
            time.sleep(options.settle_after_status)
        self._clear_rx()

    def detect(self, options: Optional[ProgramOptions] = None) -> SyncResult:
        return self.sync(options)

    # --------------------------------------------------------------- setup
    def _open_session(
        self,
        options: ProgramOptions,
        trigger: Optional[TriggerConfig],
        image: Optional[HexImage] = None,
    ) -> Tuple[SyncResult, Status, Profile, int, int, ChipCaps]:
        sync_result = self.sync(options, trigger)
        status = sync_result.status
        fwver = status.bsl_code
        family = options.family if options.family not in ("", "auto") else status.series
        profile = get_profile(family)
        caps = resolve_chip_caps(status.magic)
        if image is not None:
            caps = validate_image_fits(status.magic, image.written)
            if fwver < BSL_75:
                unsupported = [
                    address
                    for address in image.written
                    if address >= 0x10000
                    and ((address >> 16) & 0xFF) not in (0xFE, 0xFF)
                ]
                if unsupported:
                    raise ImageError(
                        "BSL < 7.5 supports only 0xFFxxxx and 0xFExxxx "
                        f"addresses, but the image uses 0x{unsupported[0]:06X}; "
                        "use an FE/FF-page HEX file for this target"
                    )

        requested_baud = options.data_baud or options.handshake_baud
        data_baud = requested_baud
        if fwver >= BSL_75 and data_baud > 115200:
            self.logger.warning(
                "BSL %s limits the data stage to 115200 baud (requested %d)",
                status.bsl,
                data_baud,
            )
            data_baud = 115200

        self.logger.info("Using %s profile, data baud %d", profile.name, data_baud)

        self.progress("params", 0, 1)
        params = build_params_payload(profile, options.fuser, data_baud, status.arg, fwver)
        self._send_command(
            params,
            CMD_PARAMS,
            options.ack_timeout,
            "set parameters (0x01)",
            retries=options.params_retries,
            retry_delay=0.020,
            pad=True,
        )
        self.progress("params", 1, 1)

        if data_baud != sync_result.baud:
            self.transport.reopen(data_baud, normalize_parity(options.isp_parity), settle_ms=60)
            self._clear_rx()

        self.progress("prepare", 0, 1)
        prepare = build_prepare_payload(fwver)
        self._send_command(
            prepare,
            CMD_PREPARE,
            options.prepare_timeout,
            "prepare programming (0x05)",
            retries=options.prepare_retries,
            retry_delay=0.040,
        )
        self.progress("prepare", 1, 1)
        if fwver >= BSL_75 and options.settle_after_prepare:
            time.sleep(options.settle_after_prepare)

        return sync_result, status, profile, fwver, data_baud, caps

    def _erase(
        self,
        fwver: int,
        payload: bytes,
        options: ProgramOptions,
    ) -> None:
        self.progress("erase", 0, 1)
        self._send_command(
            payload,
            CMD_ERASE,
            options.erase_timeout,
            "erase (0x03)",
            retries=1,
        )
        self.progress("erase", 1, 1)
        if fwver >= BSL_75 and options.settle_after_erase:
            time.sleep(options.settle_after_erase)

    def _write_blocks(
        self,
        image: HexImage,
        profile: Profile,
        fwver: int,
        data_baud: int,
        options: ProgramOptions,
    ) -> Tuple[int, int]:
        size = block_size(fwver, profile)
        block_indices = sorted({address // size for address in image.written})
        data_blocks = [
            index for index in block_indices if not image.is_blank(index * size, size)
        ]
        total = len(data_blocks)
        if total == 0:
            self.logger.warning("image has no non-0xFF blocks to write")
            return 0, 0
        self.logger.info("Writing %d block(s) of %d bytes", total, size)
        self.progress("write", 0, total)
        bytes_written = 0
        timeout = options.block_timeout
        for position, block_index in enumerate(data_blocks, 1):
            address = block_index * size
            data = image.read(address, size)
            payload = build_write_payload(
                fwver, profile, address, data, first=(position == 1)
            )
            last_error: Optional[StcTimeoutError] = None
            for attempt in range(1, max(1, options.block_retries) + 1):
                if attempt == 1:
                    self._clear_rx()
                self._write(payload)
                block_timeout = (
                    timeout
                    if timeout is not None
                    else max(3.0, 3000.0 / max(1, data_baud))
                )
                try:
                    self._wait_for(
                        is_block_ack,
                        block_timeout,
                        f"block ACK at 0x{address:06X}",
                    )
                    last_error = None
                    break
                except StcTimeoutError as exc:
                    last_error = exc
                    if attempt < options.block_retries:
                        self.logger.warning(
                            "block 0x%06X: no ACK (attempt %d/%d)",
                            address,
                            attempt,
                            options.block_retries,
                        )
            if last_error is not None:
                raise StcTimeoutError(
                    f"block write failed at 0x{address:06X}: {last_error}"
                )
            bytes_written += len(data)
            self.progress("write", position, total)
        return len(data_blocks), bytes_written

    # -------------------------------------------------------------- public
    def program(
        self,
        image: HexImage,
        options: Optional[ProgramOptions] = None,
        trigger: Optional[TriggerConfig] = None,
    ) -> ProgramResult:
        """Detect, erase (unless disabled), write the image and reset."""

        options = options or ProgramOptions()
        if not image.written:
            raise ChipMismatchError("image is empty")

        sync_result, status, profile, fwver, data_baud, caps = self._open_session(
            options, trigger, image=image
        )

        if options.dry_run:
            self.logger.info("Dry run: would write %d bytes", image.written_size)
            reset_sent = False
            if options.reset:
                self._write(build_run_payload(fwver))
                reset_sent = True
            return ProgramResult(
                status=status,
                profile=profile,
                fwver=fwver,
                data_baud=data_baud,
                caps=caps,
                blocks_written=0,
                bytes_written=0,
                erased=False,
                reset_sent=reset_sent,
                sync_baud=sync_result.baud,
            )

        erased = False
        if options.erase not in ("none", "auto", "whole", "page"):
            raise ValueError("erase must be one of auto, whole, page, none")
        if options.erase != "none":
            if options.erase == "page" and fwver < BSL_75:
                raise UnsupportedFeature("page erase requires BSL >= 7.5")
            first = image.min_addr if image.written else None
            if fwver >= BSL_75:
                if options.erase == "whole":
                    erase_payload = build_erase_payload(fwver, None)
                else:
                    erase_payload = build_erase_payload(fwver, first)
            else:
                erase_payload = build_erase_payload(fwver, None)
            self._erase(fwver, erase_payload, options)
            erased = True

        blocks_written, bytes_written = self._write_blocks(
            image, profile, fwver, data_baud, options
        )

        reset_sent = False
        if options.reset:
            self.logger.info("Sending run/reset")
            self._write(build_run_payload(fwver))
            self.progress("reset", 1, 1)
            reset_sent = True

        return ProgramResult(
            status=status,
            profile=profile,
            fwver=fwver,
            data_baud=data_baud,
            caps=caps,
            blocks_written=blocks_written,
            bytes_written=bytes_written,
            erased=erased,
            reset_sent=reset_sent,
            sync_baud=sync_result.baud,
        )

    def erase(
        self,
        options: Optional[ProgramOptions] = None,
        trigger: Optional[TriggerConfig] = None,
    ) -> EraseResult:
        """Erase the whole chip (best effort on modern BSL)."""

        options = options or ProgramOptions()
        _sync_result, status, _profile, fwver, data_baud, caps = self._open_session(
            options, trigger
        )
        self._erase(fwver, build_erase_payload(fwver, None), options)
        reset_sent = False
        if options.reset:
            self._write(build_run_payload(fwver))
            reset_sent = True
        return EraseResult(
            status=status,
            fwver=fwver,
            data_baud=data_baud,
            caps=caps,
            reset_sent=reset_sent,
            sync_baud=_sync_result.baud,
        )

    def reset(
        self,
        options: Optional[ProgramOptions] = None,
        trigger: Optional[TriggerConfig] = None,
    ) -> SyncResult:
        """Enter ISP and send the run/reset command."""

        options = options or ProgramOptions()
        sync_result = self.sync(options, trigger)
        fwver = sync_result.status.bsl_code
        self.logger.info("Sending run/reset")
        self._write(build_run_payload(fwver))
        self.progress("reset", 1, 1)
        return sync_result
