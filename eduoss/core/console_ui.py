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
    r"""Return ``True`` when verbose console streaming (``V=1`` / ``VERBOSE=1`` / ``EDUOSS_VERBOSE=1``) is enabled.

    Args:
        env: Optional environment mapping overriding ``os.environ``.

    Returns:
        ``True`` if any verbosity flag evaluates to a truthy toggle, else ``False``.
    """
    # Inspect environment variables in precedence order for truthy verbosity flags.
    source = env if env is not None else os.environ
    for key in ("EDUOSS_VERBOSE", "VERBOSE", "V"):
        val = str(source.get(key, "")).strip().lower()
        # Return True on standard truthy CLI flag strings (`1`, `true`, `yes`, `on`).
        if val in {"1", "true", "yes", "on"}:
            return True
    return False


def _supports_utf8(stream: TextIO) -> bool:
    """Return ``True`` when the output stream encoding supports UTF-8 Braille frames.

    Args:
        stream: Target text output stream to inspect.

    Returns:
        ``True`` if ``stream.encoding`` contains ``"utf"``.
    """
    enc = (getattr(stream, "encoding", None) or "").lower()
    return "utf" in enc


def _clean_line(raw: str) -> str:
    """Strip ANSI escape codes, carriage returns, and surrounding whitespace from log lines.

    Args:
        raw: Raw captured subprocess stdout/stderr line.

    Returns:
        Sanitized single-line string safe for spinner display.
    """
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
        """Initialize terminal progress controller, TTY/UTF-8 capabilities, and log file.

        Args:
            title: Header title printed at context entry in quiet mode.
            total_steps: Total number of expected numbered workflow steps.
            log_path: Optional log file receiving raw command stdout/stderr in quiet mode.
            verbose: Optional override for ``is_verbose()``.
            stream: Optional output stream (defaults to ``sys.stdout``).
        """
        # Configure stream formatting, Braille vs ASCII spinner glyphs, and step bounds.
        self.title = title
        self.total_steps = max(1, total_steps)
        self.log_path = log_path
        self.verbose = is_verbose() if verbose is None else verbose
        # Detect interactive TTY and UTF-8 support to pick Braille vs ASCII glyphs.
        self.stream: TextIO = stream if stream is not None else sys.stdout
        self.is_tty = bool(getattr(self.stream, "isatty", lambda: False)()) and os.environ.get("TERM", "") != "dumb"
        self._utf8 = _supports_utf8(self.stream)
        self._frames = _BRAILLE_FRAMES if self._utf8 else _ASCII_FRAMES
        # Choose check/cross glyphs matching UTF-8 vs ASCII terminal capability.
        self._ok_icon = "✓" if self._utf8 else "+"
        self._fail_icon = "✗" if self._utf8 else "x"

        # Initialize thread synchronization, spinner state, and rolling tail buffer.
        self._step_idx = 0
        self._step_label = ""
        self._subdetail = ""
        # Store step start timestamp for elapsed-seconds display.
        self._step_started = 0.0
        # Guard shared step state updates between the worker thread and spinner renderer.
        self._lock = threading.Lock()
        self._stop_evt = threading.Event()
        # Background daemon spinner handle and bounded rolling output tail buffer.
        self._thread: threading.Thread | None = None
        self._last_tail: deque[str] = deque(maxlen=35)
        self._header_printed = False

        # Truncate and initialize quiet-mode log file with timestamp banner.
        if self.log_path is not None and not self.verbose:
            self.log_path.parent.mkdir(parents=True, exist_ok=True)
            self.log_path.write_text(f"=== {self.title} ({time.strftime('%Y-%m-%d %H:%M:%S')}) ===\n", encoding="utf-8")

    def __enter__(self) -> Self:
        """Print the top-level banner once when entering quiet mode.

        Returns:
            ``self`` progress controller instance.
        """
        # Emit header once on context entry unless verbose passthrough is active.
        if not self.verbose and not self._header_printed:
            self._header_printed = True
            # Write banner line and flush immediately before steps begin.
            self.stream.write(f"{self.title}\n")
            self.stream.flush()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        """Stop any running background spinner thread cleanly on context exit.

        Args:
            exc_type: Exception class if raised inside ``with`` block, else ``None``.
            exc: Exception instance if raised, else ``None``.
            tb: Traceback object if raised, else ``None``.
        """
        self._stop_spinner()

    def _clear_tty_line(self) -> None:
        """Erase the current ANSI terminal line when running in quiet TTY mode."""
        if self.is_tty and not self.verbose:
            self.stream.write("\r\033[K")
            self.stream.flush()

    def _render_frame(self, frame: str) -> None:
        """Draw a single width-clipped spinner frame with elapsed seconds and sub-detail.

        Args:
            frame: Current Braille or ASCII spinner glyph.
        """
        # Snapshot step index, label, subdetail, and elapsed duration under lock.
        with self._lock:
            idx = self._step_idx
            # Read active step title, clipped subdetail, and elapsed runtime atomically.
            label = self._step_label
            sub = self._subdetail
            elapsed = max(0.0, time.monotonic() - self._step_started)
        # Fit base progress string and truncated subdetail cleanly inside terminal width.
        cols = shutil.get_terminal_size((96, 24)).columns
        base = f"{frame} [{idx}/{self.total_steps}] {label} ({elapsed:.0f}s)"
        if sub:
            avail = cols - len(base) - 4
            # Append clipped subdetail only when at least 12 columns remain.
            if avail >= 12:
                clipped = sub if len(sub) <= avail else sub[: avail - 1] + ("…" if self._utf8 else "~")
                base = f"{base} · {clipped}"
        # Hard-clip final string to terminal width so line wrapping never breaks `\r\033[K`.
        if len(base) >= cols:
            base = base[: max(10, cols - 1)]
        self.stream.write(f"\r\033[K{base}")
        self.stream.flush()

    def _spinner_loop(self) -> None:
        """Cycle spinner frames at 10 Hz until the stop event is signaled."""
        # Render advancing frames every 100ms until `_stop_evt` is set.
        i = 0
        while not self._stop_evt.is_set():
            # Draw next spinner frame glyph and wait up to 100ms for stop signal.
            self._render_frame(self._frames[i % len(self._frames)])
            i += 1
            self._stop_evt.wait(0.1)

    def _start_spinner(self) -> None:
        """Spawn the background daemon spinner thread when attached to a quiet TTY."""
        # Skip spinner animation in verbose mode or non-TTY CI environments.
        if self.verbose or not self.is_tty:
            return
        # Stop any stale spinner thread before resetting stop event and spawning a daemon.
        self._stop_spinner()
        self._stop_evt.clear()
        self._thread = threading.Thread(target=self._spinner_loop, name="eduoss-spinner", daemon=True)
        self._thread.start()

    def _stop_spinner(self) -> None:
        """Signal the spinner thread to exit, join briefly, and clear the line."""
        # Join daemon thread if active and clear any partial spinner text.
        if self._thread is not None:
            self._stop_evt.set()
            # Join briefly to avoid lingering spinner writes after step completion.
            self._thread.join(timeout=1.0)
            self._thread = None
        self._clear_tty_line()

    def update(self, detail: str) -> None:
        r"""Update the optional sub-detail shown next to the active spinner.

        Args:
            detail: Status snippet displayed alongside the active step label.
        """
        # Sanitize ANSI sequences and update `_subdetail` atomically under lock.
        cleaned = _clean_line(detail)
        if not cleaned:
            return
        # Acquire lock briefly to publish cleaned sub-detail string to spinner thread.
        with self._lock:
            self._subdetail = cleaned

    def note(self, message: str) -> None:
        r"""Print a persistent status line cleanly without colliding with any active spinner.

        Args:
            message: Informational line to write to the output stream.
        """
        # Write directly in verbose mode; pause/resume spinner cleanly in TTY mode.
        if self.verbose:
            self.stream.write(f"{message}\n")
            self.stream.flush()
            return
        # Temporarily stop spinner before writing line, then restart if it was running.
        was_running = self._thread is not None
        if was_running:
            self._stop_spinner()
        # Indent persistent note line beneath header and flush immediately.
        self.stream.write(f"  {message}\n")
        self.stream.flush()
        # Resume spinner animation if a step was actively running.
        if was_running:
            self._start_spinner()

    @contextmanager
    def step(self, label: str, *, done_label: str | None = None) -> Iterator[None]:
        r"""Run a numbered step under the animated spinner (or verbose header).

        Args:
            label: Active step description shown while running.
            done_label: Optional summary label printed upon successful completion.

        Yields:
            ``None`` while the caller executes the step body.
        """
        # Advance step counter and reset subdetail, start timestamp, and tail buffer.
        with self._lock:
            self._step_idx += 1
            idx = self._step_idx
            # Store active label and reset subdetail before capturing timestamps.
            self._step_label = label
            self._subdetail = ""
            # Record monotonic start time and clear previous step's captured tail lines.
            self._step_started = time.monotonic()
            self._last_tail.clear()

        # Print step header in verbose/non-TTY modes, or start animated TTY spinner.
        if self.verbose:
            self.stream.write(f"==> [{idx}/{self.total_steps}] {label}...\n")
            self.stream.flush()
        elif not self.is_tty:
            # Emit plain non-TTY progress line when redirected to CI logs.
            self.stream.write(f"[{idx}/{self.total_steps}] {label}...\n")
            self.stream.flush()
        else:
            self._start_spinner()

        # Execute caller body and handle failure tail output vs clean completion line.
        try:
            yield
        except Exception as exc:
            # Stop spinner and dump recent captured output + log path on step failure.
            elapsed = max(0.0, time.monotonic() - self._step_started)
            self._stop_spinner()
            if not self.verbose:
                self.stream.write(f"{self._fail_icon} [{idx}/{self.total_steps}] {label} failed ({elapsed:.1f}s)\n")
                # Print up to 25 trailing captured lines to help diagnose failure immediately.
                if self._last_tail:
                    self.stream.write("  --- last output lines ---\n")
                    for ln in list(self._last_tail)[-25:]:
                        self.stream.write(f"  {ln}\n")
                # Surface full log file pointer or `CalledProcessError.output` fallback.
                if self.log_path is not None:
                    self.stream.write(f"  Full log: {self.log_path} (or re-run with V=1)\n")
                elif isinstance(exc, subprocess.CalledProcessError) and exc.output:
                    # Print trailing captured exception output when no file log was configured.
                    for ln in str(exc.output).splitlines()[-20:]:
                        self.stream.write(f"  {ln}\n")
                self.stream.flush()
            raise
        else:
            # Stop spinner and emit completion checkmark line with elapsed duration.
            elapsed = max(0.0, time.monotonic() - self._step_started)
            self._stop_spinner()
            if not self.verbose:
                # Print completion summary line using custom `done_label` if supplied.
                finished_text = done_label or label
                self.stream.write(f"{self._ok_icon} [{idx}/{self.total_steps}] {finished_text} ({elapsed:.1f}s)\n")
                self.stream.flush()

    def _append_log(self, text: str) -> None:
        """Append raw command output text to ``self.log_path`` when configured.

        Args:
            text: Raw text chunk to append to the log file.
        """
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
        r"""Run a subprocess, streaming when verbose or capturing to log + spinner detail when quiet.

        Args:
            cmd: Command sequence to execute.
            cwd: Optional working directory.
            env: Optional full environment mapping.
            input_text: Optional stdin string passed to the child process.
            check: Raise ``subprocess.CalledProcessError`` on non-zero exit when ``True``.

        Returns:
            Completed process result containing captured stdout in quiet mode.
        """
        # Pass output directly to terminal in verbose mode without capturing/buffering.
        cmd_list = [str(c) for c in cmd]
        if self.verbose:
            # Execute child command directly attached to parent stdout/stderr streams.
            return subprocess.run(
                cmd_list,
                cwd=cwd,
                # Copy env mapping when supplied so `subprocess.run` receives a mutable dict.
                env=dict(env) if env is not None else None,
                # Pass stdin, decode text, and enforce `check` on verbose subprocesses.
                input=input_text,
                text=True,
                check=check,
            )

        # Log command banner and launch child process with merged stdout/stderr pipe.
        self._append_log(f"\n$ {' '.join(cmd_list)}\n")
        proc = subprocess.Popen(
            cmd_list,
            cwd=cwd,
            # Convert optional env mapping and pipe stdin only when `input_text` is provided.
            env=dict(env) if env is not None else None,
            stdin=subprocess.PIPE if input_text is not None else None,
            stdout=subprocess.PIPE,
            # Merge stderr into stdout and enable line buffering for live spinner updates.
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
            bufsize=1,
        )
        # Feed optional stdin text and close pipe immediately so child sees EOF.
        captured: list[str] = []
        if input_text is not None and proc.stdin is not None:
            # Stream input_text and always close stdin so subprocess receives EOF.
            try:
                proc.stdin.write(input_text)
            finally:
                proc.stdin.close()

        # Stream output lines to log file, rolling tail deque, and active spinner detail.
        assert proc.stdout is not None
        for raw_line in proc.stdout:
            self._append_log(raw_line)
            cleaned = _clean_line(raw_line)
            # Store non-empty sanitized lines for failure summaries and spinner updates.
            if cleaned:
                captured.append(cleaned)
                # Update rolling tail buffer and live spinner detail atomically.
                with self._lock:
                    self._last_tail.append(cleaned)
                    self._subdetail = cleaned
        # Close stdout pipe, wait for process termination, and raise if `check=True` failed.
        proc.stdout.close()
        rc = proc.wait()
        # Join captured lines for caller return value and `CalledProcessError.output`.
        joined = "\n".join(captured)
        if check and rc != 0:
            # Raise CalledProcessError carrying combined stdout/stderr tail on non-zero exit.
            raise subprocess.CalledProcessError(rc, cmd_list, output=joined)
        return subprocess.CompletedProcess(cmd_list, rc, stdout=joined, stderr="")
