"""Exception hierarchy for :mod:`stctool`."""

from __future__ import annotations


class StcToolError(Exception):
    """Base class for all stctool errors."""


class ProtocolError(StcToolError):
    """A frame was malformed or the target returned an unexpected response."""


class StcTimeoutError(ProtocolError):
    """The target did not respond within the allotted time."""


class TransportError(StcToolError):
    """The serial port could not be opened or used."""


class ImageError(StcToolError):
    """The firmware image is invalid or cannot be represented."""


class ChipMismatchError(ImageError):
    """The image does not fit the detected MCU."""


class UnsupportedFeature(StcToolError):
    """The requested feature is not present in the known protocol."""
