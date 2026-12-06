"""Serial transport for STC ISP.

The implementation reopens the port for baud/parity changes because some
USB-UART drivers are unreliable when parity is changed in place.  A baud
change uses a short settle delay.
"""

from __future__ import annotations

import logging
import time
from typing import List, Optional, Tuple

from .errors import TransportError
from .util import normalize_parity

try:  # Keep the package importable without pyserial (useful for unit tests).
    import serial  # type: ignore
    from serial.tools import list_ports  # type: ignore
except Exception:  # pragma: no cover - exercised only when dependency is absent
    serial = None  # type: ignore
    list_ports = None  # type: ignore

_PARITY_MAP = {"none": "N", "even": "E", "odd": "O"}
_STC_VID = 0x34BF


def list_serial_ports() -> List[Tuple[str, str]]:
    """Return ``(device, description)`` pairs."""

    if list_ports is None:
        return []
    return [(port.device, port.description or "") for port in list_ports.comports()]


def auto_detect_port() -> str:
    """Choose a serial port when the user did not pass ``--port``."""

    if list_ports is None:
        raise TransportError("pyserial is not installed; run 'pip install pyserial'")
    ports = list(list_ports.comports())
    if not ports:
        raise TransportError("no serial ports found; use --port")

    # Linux exposes many /dev/ttyS* motherboard ports with description "n/a"
    # and no USB VID.  Prefer ports that look like real USB-UART adapters.
    real_ports = [
        port
        for port in ports
        if getattr(port, "vid", None) is not None
        or (port.description and port.description.strip().lower() not in ("n/a", "none"))
    ]
    if real_ports:
        candidates = real_ports
    elif len(ports) == 1:
        return ports[0].device
    else:
        names = ", ".join(port.device for port in ports[:12])
        if len(ports) > 12:
            names += f", ... ({len(ports) - 12} more)"
        raise TransportError(
            "no USB serial adapter detected "
            f"(found only built-in ports: {names}); use --port"
        )

    stc_ports = [
        port
        for port in candidates
        if getattr(port, "vid", None) == _STC_VID
        or "STC" in (port.description or "").upper()
    ]
    if len(stc_ports) == 1:
        return stc_ports[0].device
    if len(candidates) == 1:
        return candidates[0].device

    names = ", ".join(f"{port.device} ({port.description or 'n/a'})" for port in candidates[:12])
    if len(candidates) > 12:
        names += f", ... ({len(candidates) - 12} more)"
    raise TransportError(f"multiple serial ports found: {names}; use --port")


class SerialTransport:
    """Thin synchronous wrapper around ``serial.Serial``."""

    def __init__(
        self,
        port: str,
        baud: int = 115200,
        parity: str = "even",
        timeout: float = 0.02,
        write_timeout: float = 2.0,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        if serial is None:
            raise TransportError("pyserial is not installed; run 'pip install pyserial'")
        self.port = port
        self._baud = int(baud)
        self._parity = normalize_parity(parity)
        self.timeout = timeout
        self.write_timeout = write_timeout
        self.logger = logger or logging.getLogger("stctool")
        self._ser = None

    @property
    def baud(self) -> int:
        return self._baud

    @property
    def parity(self) -> str:
        return self._parity

    @property
    def is_open(self) -> bool:
        return bool(self._ser is not None and self._ser.is_open)

    def _open_serial(self) -> None:
        assert serial is not None
        self._ser = serial.Serial(
            port=self.port,
            baudrate=self._baud,
            bytesize=serial.EIGHTBITS,
            parity=_PARITY_MAP[self._parity],
            stopbits=serial.STOPBITS_ONE,
            timeout=self.timeout,
            write_timeout=self.write_timeout,
        )

    def open(self) -> "SerialTransport":
        if self.is_open:
            return self
        try:
            self._open_serial()
            self._ser.reset_input_buffer()  # type: ignore[union-attr]
        except Exception as exc:
            raise TransportError(f"cannot open serial port {self.port}: {exc}") from exc
        self.logger.debug("opened %s at %d 8%s1", self.port, self._baud, _PARITY_MAP[self._parity])
        return self

    def close(self) -> None:
        if self._ser is not None:
            try:
                self._ser.close()
            except Exception:
                pass
            self._ser = None

    def reopen(
        self,
        baud: Optional[int] = None,
        parity: Optional[str] = None,
        settle_ms: Optional[float] = None,
    ) -> None:
        """Reopen at new line settings, applying the settle delays."""

        old_baud = self._baud
        old_parity = self._parity
        if baud is not None:
            self._baud = int(baud)
        if parity is not None:
            self._parity = normalize_parity(parity)
        baud_changed = self._baud != old_baud
        parity_changed = self._parity != old_parity

        if not self.is_open:
            self.open()
            return

        self.close()
        time.sleep(0.002)
        try:
            self._open_serial()
            self._ser.reset_input_buffer()  # type: ignore[union-attr]
        except Exception as exc:
            raise TransportError(f"cannot reopen serial port {self.port}: {exc}") from exc

        if baud_changed:
            delay = 0.060 if settle_ms is None else settle_ms / 1000.0
        elif parity_changed:
            delay = 0.003 if settle_ms is None else settle_ms / 1000.0
        else:
            delay = 0.0
        if delay:
            time.sleep(delay)
        self.logger.debug(
            "reopened %s at %d 8%s1", self.port, self._baud, _PARITY_MAP[self._parity]
        )

    def set_baud(self, baud: int) -> None:
        if int(baud) != self._baud:
            self.reopen(baud=int(baud))

    def set_parity(self, parity: str) -> None:
        if normalize_parity(parity) != self._parity:
            self.reopen(parity=parity)

    def reset_input_buffer(self) -> None:
        if self._ser is not None and self._ser.is_open:
            try:
                self._ser.reset_input_buffer()
            except Exception:
                pass

    def write(self, data: bytes) -> None:
        if not self.is_open:
            raise TransportError("serial port is not open")
        try:
            self._ser.write(data)  # type: ignore[union-attr]
        except Exception as exc:
            raise TransportError(f"serial write failed: {exc}") from exc

    def read(self) -> bytes:
        """Return currently available bytes without blocking."""

        if not self.is_open:
            raise TransportError("serial port is not open")
        try:
            waiting = self._ser.in_waiting  # type: ignore[union-attr]
            if waiting:
                return self._ser.read(waiting)  # type: ignore[union-attr]
        except Exception as exc:
            raise TransportError(f"serial read failed: {exc}") from exc
        return b""

    def __enter__(self) -> "SerialTransport":
        return self.open()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()
