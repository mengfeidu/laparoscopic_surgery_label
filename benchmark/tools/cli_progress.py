#!/usr/bin/env python3
"""Zero-dependency terminal progress bar and step logging for benchmark CLI tools."""

from __future__ import annotations

import shutil
import sys
import threading
import time
import unicodedata
from typing import TextIO


def display_width(text: str) -> int:
    """Return terminal display width accounting for wide CJK characters."""
    width = 0
    for ch in text:
        width += 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
    return width


def truncate_to_width(text: str, max_cols: int) -> str:
    """Truncate text cleanly to fit within max_cols terminal columns."""
    if max_cols <= 0:
        return ""
    if display_width(text) <= max_cols:
        return text
    if max_cols <= 3:
        out: list[str] = []
        used = 0
        for ch in text:
            w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
            if used + w > max_cols:
                break
            out.append(ch)
            used += w
        return "".join(out)

    limit = max_cols - 3
    out = []
    used = 0
    for ch in text:
        w = 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if used + w > limit:
            break
        out.append(ch)
        used += w
    return "".join(out) + "..."


def log_banner(title: str, stream: TextIO = sys.stderr, enabled: bool = True) -> None:
    """Print a visual banner line to stderr."""
    if not enabled:
        return
    print(f"\n=== {title} ===", file=stream, flush=True)


def log_step(
    step: int,
    total_steps: int,
    title: str,
    detail: str = "",
    stream: TextIO = sys.stderr,
    enabled: bool = True,
) -> None:
    """Print a numbered execution step message to stderr."""
    if not enabled:
        return
    suffix = f" — {detail}" if detail else ""
    print(f"[{step}/{total_steps}] {title}{suffix}", file=stream, flush=True)


class ProgressBar:
    """Thread-safe CLI progress bar with TTY live refresh and non-TTY log snapshots."""

    def __init__(
        self,
        total: int,
        desc: str,
        unit: str = "项",
        width: int = 22,
        stream: TextIO = sys.stderr,
        enabled: bool = True,
    ) -> None:
        self.total = max(0, int(total))
        self.desc = desc
        self.unit = unit
        self.width = max(8, int(width))
        self.stream = stream
        self.enabled = enabled
        self.completed = 0
        self.status = ""
        self._start = time.monotonic()
        self._lock = threading.Lock()
        self._closed = False
        try:
            self._is_tty = bool(stream.isatty())
        except Exception:
            self._is_tty = False
        self._log_step = 1 if self.total <= 30 else max(1, (self.total + 4) // 5)
        self._last_logged = -1
        if self.enabled and self._is_tty:
            self._render_tty()

    def _format_bar(self, status: str) -> str:
        elapsed = time.monotonic() - self._start
        if self.total <= 0:
            ratio = 1.0
        else:
            ratio = min(1.0, max(0.0, self.completed / self.total))
        filled = int(round(self.width * ratio))
        bar = "█" * filled + "░" * (self.width - filled)
        pct = ratio * 100.0
        head = f"{self.desc} [{bar}] {pct:5.1f}% ({self.completed}/{self.total} {self.unit}, {elapsed:.1f}s)"
        return f"{head} | {status}" if status else head

    def _render_tty(self) -> None:
        cols = shutil.get_terminal_size((120, 24)).columns
        line = truncate_to_width(self._format_bar(self.status), max(20, cols - 1))
        self.stream.write(f"\r\033[K{line}")
        self.stream.flush()

    def set_status(self, status: str) -> None:
        """Update current in-flight status without incrementing progress."""
        with self._lock:
            self.status = status
            if not self.enabled or self._closed:
                return
            if self._is_tty:
                self._render_tty()

    def update(self, n: int = 1, status: str = "") -> None:
        """Advance progress by n items and emit live/snapshot feedback."""
        with self._lock:
            if self.total > 0:
                self.completed = min(self.total, self.completed + int(n))
            else:
                self.completed += int(n)
            if status:
                self.status = status
            if not self.enabled or self._closed:
                return
            if self._is_tty:
                self._render_tty()
            else:
                should_log = (
                    self.completed >= self.total
                    or self._last_logged < 0
                    or (self.completed - self._last_logged) >= self._log_step
                )
                if should_log:
                    self._last_logged = self.completed
                    self.stream.write(self._format_bar(self.status) + "\n")
                    self.stream.flush()

    def close(self, final_status: str = "") -> None:
        """Finalize progress bar output cleanly (idempotent)."""
        with self._lock:
            if self._closed:
                return
            if final_status:
                self.status = final_status
            if self.enabled and self._is_tty:
                self._render_tty()
                self.stream.write("\n")
                self.stream.flush()
            self._closed = True

    def __enter__(self) -> ProgressBar:
        return self

    def __exit__(self, exc_type: object, exc_val: object, exc_tb: object) -> None:
        self.close()
