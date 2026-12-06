"""Console progress reporting."""

from __future__ import annotations

import sys
from typing import TextIO


class ConsoleProgress:
    """A small dependency-free progress printer.

    In a TTY it updates one line; when redirected it emits at most one line
    per 10% step.
    """

    def __init__(self, enabled: bool = True, stream: TextIO = sys.stderr) -> None:
        self.enabled = enabled
        self.stream = stream
        self._last_phase = ""
        self._last_percent = -1
        self._last_bucket = -1
        self._tty = bool(getattr(stream, "isatty", lambda: False)())

    def __call__(self, phase: str, done: int, total: int) -> None:
        if not self.enabled:
            return
        total = max(0, total)
        percent = 100 if total == 0 else min(100, int(done * 100 / total))
        phase = phase or "work"

        if self._tty:
            if phase != self._last_phase and self._last_phase:
                self.stream.write("\n")
            if percent != self._last_percent or phase != self._last_phase:
                self.stream.write(f"\r{phase:<8} {percent:3d}% ({done}/{total})")
                self.stream.flush()
        else:
            bucket = percent // 10
            if phase != self._last_phase or bucket != self._last_bucket:
                self.stream.write(f"{phase}: {percent}% ({done}/{total})\n")
                self.stream.flush()
                self._last_bucket = bucket

        self._last_phase = phase
        self._last_percent = percent

    def finish(self) -> None:
        if not self.enabled:
            return
        if self._tty and self._last_phase:
            self.stream.write("\n")
            self.stream.flush()
        self._last_phase = ""
        self._last_percent = -1
        self._last_bucket = -1
