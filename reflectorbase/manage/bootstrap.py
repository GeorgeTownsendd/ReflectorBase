"""Replay a downloaded range of days through the engine, as a subprocess.

The engine's replay command is run as a process of its own, so it can be stopped
part way and a crash cannot take the server with it.  Progress is the daily
checkpoints it writes.  A run directory is named for the station and range it
holds, and an existing one is refused.
"""

from __future__ import annotations

import subprocess
import threading
from datetime import date
from pathlib import Path
from typing import Any, Iterable

from .. import engines
from . import live

#: Lines of the engine's output kept to show.
LOG_LINES = 6


def run_name(station: str, start: date, stop: date) -> str:
    """The run directory name for a station and range of days."""
    return f'bootstrap_{station.lower()}_{start.isoformat()}_{stop.isoformat()}'


def refuse_existing(run_dir: Path) -> None:
    """Refuse an occupied run directory before anything is downloaded."""
    if run_dir.exists():
        raise RuntimeError(f'{run_dir} already exists; move it aside or pick another range')


class Processing:
    """The engine's replay of the days a download fetched, with progress read from its daily checkpoints."""

    def __init__(self, run_dir: Path, station: str, refl_code: Path, debug: bool = True,
                 latitude: float | None = None, longitude: float | None = None):
        self.run_dir = Path(run_dir)
        self.station = station.lower()
        self.refl_code = Path(refl_code)
        self.debug = debug
        # The station's position is passed to the replay, which otherwise asks
        # UNR; UNR does not hold every station the explorer offers.
        self.latitude = latitude
        self.longitude = longitude
        self.days: list[tuple[int, int]] = []
        self.state = 'waiting'
        self.message = ''
        self.log: list[str] = []
        self.process: subprocess.Popen | None = None
        self.cancelled = threading.Event()
        self.lock = threading.Lock()

    # -- the run -----------------------------------------------------------

    def command(self, days: list[tuple[int, int]]) -> list[str]:
        """The replay command for those days, with missing days allowed."""
        (year, doy_start), (year_end, doy_end) = days[0], days[-1]
        argv = [*engines.current().replay_command(), self.station, str(year), str(doy_start),
                '-doy_end', str(doy_end)]
        if year_end != year:
            argv += ['-year_end', str(year_end)]
        if self.latitude is not None and self.longitude is not None:
            argv += ['--latitude', repr(float(self.latitude)),
                     '--longitude', repr(float(self.longitude))]
        return argv + ['--allow-missing', '--debug' if self.debug else '--no-debug',
                       '--output-dir', str(self.run_dir)]

    def run(self, days: Iterable[tuple[int, int]]) -> None:
        """Replay the days whose SNR arrived, failing when there are none or the run directory exists."""
        with self.lock:
            self.days = list(days)
        days = list(self.days)
        if not days:
            return self._settle('failed', 'no SNR files arrived, so there is nothing to process')
        if self.run_dir.exists():
            return self._settle('failed', f'{self.run_dir} already exists')
        self.run_dir.parent.mkdir(parents=True, exist_ok=True)
        self._replay(days, self.command(days))

    def extend(self, days: Iterable[tuple[int, int]]) -> None:
        """Carry the finished run on over later days, resuming from its checkpoint."""
        days = list(days)
        if not days:
            return
        with self.lock:
            self.days = [*self.days, *days]
        self._replay(days, self.command(days) + ['--resume'])

    def _replay(self, days: list[tuple[int, int]], command: list[str]) -> None:
        if self.cancelled.is_set():
            return self._settle('cancelled', 'stopped before the engine started')
        with self.lock:
            self.state = 'running'
        try:
            process = subprocess.Popen(
                command, env=live.environment(self.refl_code), stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1)
        except OSError as error:
            return self._settle('failed', f'{type(error).__name__}: {error}')
        with self.lock:
            self.process = process
        if self.cancelled.is_set():
            process.terminate()
        for line in process.stdout:
            self._note(line)
        code = process.wait()
        if self.cancelled.is_set():
            self._settle('cancelled', f'stopped after {self.processed()} of {len(self.days)} days')
        elif code == 0:
            self._settle('done', '')
        else:
            with self.lock:
                last = self.log[-1] if self.log else ''
            self._settle('failed', last or f'the engine exited {code}')

    def cancel(self) -> None:
        """Terminate the engine; the days it already checkpointed stay on disk."""
        self.cancelled.set()
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            process.terminate()

    # -- reporting ---------------------------------------------------------

    def processed(self) -> int:
        """The days done: those with a daily checkpoint file."""
        checkpoints = self.run_dir / 'checkpoints'
        return sum(1 for year, doy in self.days
                   if (checkpoints / f'{year}_{doy:03d}.json.gz').is_file())

    def status(self) -> dict[str, Any]:
        with self.lock:
            return {
                'state': self.state,
                'run': self.run_dir.name,
                'run_dir': str(self.run_dir),
                'total': len(self.days),
                'processed': self.processed(),
                'debug': self.debug,
                'message': self.message,
                'log': list(self.log),
            }

    def _note(self, line: str) -> None:
        line = line.strip()
        if not line:
            return
        with self.lock:
            self.log = [*self.log[1 - LOG_LINES:], line[:200]]

    def _settle(self, state: str, message: str) -> None:
        with self.lock:
            self.state = state
            self.message = message
