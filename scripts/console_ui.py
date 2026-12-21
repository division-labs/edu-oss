r"""Pure-stdlib animated terminal progress UI with verbose (`V=1`) passthrough and log capture."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, TextIO

if TYPE_CHECKING:
    from typing import Self

_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
_BRAILLE_FRAMES = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
_ASCII_FRAMES = ("|", "/", "-", "\\")


def is_verbose(env: Mapping[str, str] | None = None) -> bool:
    r"""Return True when verbose console streaming (`V=1` / `VERBOSE=1` / `EDUOSS_VERBOSE=1`) is enabled."""
    source = env if env is not None else os.environ
    for key in ("EDUOSS_VERBOSE", "VERBOSE", "V"):
        val = str(source.get(key, "")).strip().lower()
        if val in {"1", "true", "yes", "on"}:
            return True
    return False


def _supports_utf8(stream: TextIO) -> bool:
    enc = (getattr(stream, "encoding", None) or "").lower()
    return "utf" in enc


def _clean_line(raw: str) -> str:
    return _ANSI_RE.sub("", raw).replace("\r", "").strip()


class StepProgress:
    r"""Render an animated single-line step counter + spinner, or stream raw output when verbose."""

    def __init__(
        self,
        title: str,
        total_steps: int,
        *,
        log_path: Path | None = None,
        verbose: bool | None = None,
        stream: TextIO | None = None,
    ) -> None:
        self.title = title
        self.total_steps = max(1, total_steps)
        self.log_path = log_path
        self.verbose = is_verbose() if verbose is None else verbose
        self.stream: TextIO = stream if stream is not None else sys.stdout
        self.is_tty = bool(getattr(self.stream, "isatty", lambda: False)()) and os.environ.get("TERM", "") != "dumb"
        self._utf8 = _supports_utf8(self.stream)
        self._frames = _BRAILLE_FRAMES if self._utf8 else _ASCII_FRAMES
        self._ok_icon = "✓" if self._utf8 else "+"
        self._fail_icon = "✗" if self._utf8 else "x"

        self._step_idx = 0
        self._step_label = ""
        self._subdetail = ""
        self._step_started = 0.0
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_tail: deque[str] = deque(maxlen=35)
        self._header_printed = False

        if self.log_path is not None and not self.verbose:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text(f"=== {self.title} ({time.strftime('%Y-%m-%d %H:%M:%S')}) ===\n", encoding="utf-8")

    def __enter__(self) -> Self:
        if not self.verbose and not self._header_printed:
            self._header_printed = True
            self.stream.write(f"{self.title}\n")
            self.stream.flush()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self._stop_spinner()

    def _clear_tty_line(self) -> None:
        if self.is_tty and not self.verbose:
            self.stream.write("\r\033[K")
            self.stream.flush()

    def _render_frame(self, frame: str) -> None:
        with self._lock:
            idx = self._step_idx
            label = self._step_label
            sub = self._subdetail
            elapsed = max(0.0, time.monotonic() - self._step_started)
        cols = shutil.get_terminal_size((96, 24)).columns
        base = f"{frame} [{idx}/{self.total_steps}] {label} ({elapsed:.0f}s)"
        if sub:
            avail = cols - len(base) - 4
            if avail >= 12:
                clipped = sub if len(sub) <= avail else sub[: avail - 1] + ("…" if self._utf8 else "~")
                base = f"{base} · {clipped}"
        if len(base) >= cols:
            base = base[: max(10, cols - 1)]
        self.stream.write(f"\r\033[K{base}")
        self.stream.flush()

    def _spinner_loop(self) -> None:
        i = 0
        while not self._stop_evt.is_set():
            self._render_frame(self._frames[i % len(self._frames)])
            i += 1
            self._stop_evt.wait(0.1)

    def _start_spinner(self) -> None:
        if self.verbose or not self.is_tty:
            return
        self._stop_spinner()
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._spinner_loop, name="eduoss-spinner", daemon=True)
        self._thread.start()

    def _stop_spinner(self) -> None:
        if self._thread is not None:
            self._stop_evt.set()
            self._thread.join(timeout=1.0)
            self._thread = None
        self._clear_tty_line()

    def update(self, detail: str) -> None:
        r"""Update the optional sub-detail shown next to the active spinner."""
        cleaned = _clean_line(detail)
        if not cleaned:
            return
        with self._lock:
            self._subdetail = cleaned

    def note(self, message: str) -> None:
        r"""Print a persistent status line cleanly without colliding with any active spinner."""
        if self.verbose:
            self.stream.write(f"{message}\n")
            self.stream.flush()
            return
        was_running = self._thread is not None
        if was_running:
            self._stop_spinner()
        self.stream.write(f"  {message}\n")
        self.stream.flush()
        if was_running:
            self._start_spinner()

    @contextmanager
    def step(self, label: str, *, done_label: str | None = None) -> Iterator[None]:
        r"""Run a numbered step under the animated spinner (or verbose header)."""
        with self._lock:
            self._step_idx += 1
            idx = self._step_idx
            self._step_label = label
            self._subdetail = ""
            self._step_started = time.monotonic()
            self._last_tail.clear()

        if self.verbose:
            self.stream.write(f"==> [{idx}/{self.total_steps}] {label}...\n")
            self.stream.flush()
        elif not self.is_tty:
            self.stream.write(f"[{idx}/{self.total_steps}] {label}...\n")
            self.stream.flush()
        else:
            self._start_spinner()

        try:
            yield
        except Exception as exc:
            elapsed = max(0.0, time.monotonic() - self._step_started)
            self._stop_spinner()
            if not self.verbose:
                self.stream.write(f"{self._fail_icon} [{idx}/{self.total_steps}] {label} failed ({elapsed:.1f}s)\n")
                if self._last_tail:
                    self.stream.write("  --- last output lines ---\n")
                    for ln in list(self._last_tail)[-25:]:
                        self.stream.write(f"  {ln}\n")
                if self.log_path is not None:
                    self.stream.write(f"  Full log: {self.log_path} (or re-run with V=1)\n")
                elif isinstance(exc, subprocess.CalledProcessError) and exc.output:
                    for ln in str(exc.output).splitlines()[-20:]:
                        self.stream.write(f"  {ln}\n")
                self.stream.flush()
            raise
        else:
            elapsed = max(0.0, time.monotonic() - self._step_started)
            self._stop_spinner()
            if not self.verbose:
                finished_text = done_label or label
                self.stream.write(f"{self._ok_icon} [{idx}/{self.total_steps}] {finished_text} ({elapsed:.1f}s)\n")
                self.stream.flush()

    def _append_log(self, text: str) -> None:
        if self.log_path is None:
            return
        with self.log_path.open("a", encoding="utf-8") as fh:
            fh.write(text)

    def run(
        self,
        cmd: Sequence[str],
        *,
        cwd: Path | None = None,
        env: Mapping[str, str] | None = None,
        input_text: str | None = None,
        check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        r"""Run a subprocess, streaming when verbose or capturing to log + spinner detail when quiet."""
        cmd_list = [str(c) for c in cmd]
        if self.verbose:
            return subprocess.run(
                cmd_list,
                cwd=cwd,
                env=dict(env) if env is not None else None,
                input=input_text,
                text=True,
                check=check,
            )

        self._append_log(f"\n$ {' '.join(cmd_list)}\n")
        proc = subprocess.Popen(
            cmd_list,
            cwd=cwd,
            env=dict(env) if env is not None else None,
            stdin=subprocess.PIPE if input_text is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
        captured: list[str] = []
        if input_text is not None and proc.stdin is not None:
            try:
                proc.stdin.write(input_text)
            finally:
                proc.stdin.close()

        assert proc.stdout is not None
        for raw_line in proc.stdout:
            self._append_log(raw_line)
            cleaned = _clean_line(raw_line)
            if cleaned:
                captured.append(cleaned)
                with self._lock:
                    self._last_tail.append(cleaned)
                    self._subdetail = cleaned
        proc.stdout.close()
        rc = proc.wait()
        joined = "\n".join(captured)
        if check and rc != 0:
            raise subprocess.CalledProcessError(rc, cmd_list, output=joined)
        return subprocess.CompletedProcess(cmd_list, rc, stdout=joined, stderr="")
