"""Replay a downloaded range of days through the engine, as a subprocess.

The engine's replay command is run as a process of its own, so it can be stopped
part way and a crash cannot take the server with it.  Progress is the daily
checkpoints it writes.  A run directory is named for the station and range it
holds, and an existing one is refused.
"""

from __future__ import annotations

import subprocess
import threading
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable

from .. import engines, feed
from ..runs import read_checkpoint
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

    def __init__(self, run_dir: Path, station: str, refl_code: Path, engine: engines.Engine | None = None,
                 env: dict[str, str] | None = None):
        #: What is added to the engine's environment, such as the word to keep the masks it finds.
        self.env = dict(env or {})
        #: The engine replayed through: this instance's own unless another is named.
        self.engine = engine or engines.current()
        self.run_dir = Path(run_dir)
        self.station = station.lower()
        self.refl_code = Path(refl_code)
        self.days: list[tuple[int, int]] = []
        self.state = 'waiting'
        self.message = ''
        self.log: list[str] = []
        self.process: subprocess.Popen | None = None
        self.cancelled = threading.Event()
        self.lock = threading.Lock()

    # -- the run -----------------------------------------------------------

    def command(self) -> list[str]:
        return [*self.engine.run_command(), self.station, '--output-dir', str(self.run_dir)]

    def _cursor(self) -> float:
        """How far the run has got, from its checkpoint, or the beginning when it has none."""
        try:
            return float(read_checkpoint(self.run_dir / 'checkpoint.json.gz')['cursor']['event_time_ns']) / 1e9
        except (OSError, ValueError, KeyError, TypeError):
            return float('-inf')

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
        self._replay(days)

    def extend(self, days: Iterable[tuple[int, int]]) -> None:
        """Carry the finished run on over later days, resuming from its checkpoint."""
        days = list(days)
        if not days:
            return
        with self.lock:
            self.days = [*self.days, *days]
        self._replay(days)

    def _replay(self, days: list[tuple[int, int]]) -> None:
        """Run the engine with those days fed to it as a stream, from where the run has got to."""
        if self.cancelled.is_set():
            return self._settle('cancelled', 'stopped before the engine started')
        with self.lock:
            self.state = 'running'
        try:
            process = subprocess.Popen(
                self.command(), env={**self.engine.environment(live.environment(self.refl_code)), **self.env},
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1)
        except OSError as error:
            return self._settle('failed', f'{type(error).__name__}: {error}')
        with self.lock:
            self.process = process
        if self.cancelled.is_set():
            process.terminate()
        rows = feed.Feed(self.refl_code, self.station, self._cursor())
        dates = [date(year, 1, 1) + timedelta(days=doy - 1) for year, doy in days]
        threading.Thread(target=feed.pump, args=(rows.replay(dates), process.stdin), daemon=True).start()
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
                'engine': f'{self.engine.name} {self.engine.version}'.strip(),
                'run_dir': str(self.run_dir),
                'total': len(self.days),
                'processed': self.processed(),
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
