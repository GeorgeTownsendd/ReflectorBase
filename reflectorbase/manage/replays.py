"""Run the engine over days of SNR already on disk, each run into a folder of its own.

A replay is the engine fed a chosen set of days and nothing after them. Its run
directories are kept apart from those of the live stations, under
``data/replays``, so a replay is never taken for a station being streamed and
is never what a stream resumes from.
"""

from __future__ import annotations

import threading
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .. import feed
from . import bootstrap


class Replays:
    """The replays this server has started, at most one running for each station."""

    def __init__(self, refl_code: Path, root: Path):
        self.refl_code = Path(refl_code)
        self.root = Path(root)
        self.held: dict[str, bootstrap.Processing] = {}
        self.lock = threading.Lock()

    def start(self, station: str, days: list[date]) -> dict[str, Any]:
        """Start the engine over the days named that hold an SNR file, and say what was started."""
        station = station.lower()
        held = sorted({day for day in days if feed.day_file(self.refl_code, station, day, False) is not None})
        if not held:
            raise ValueError('none of those days holds an SNR file')
        with self.lock:
            if any(one.station == station and one.state in ('waiting', 'running') for one in self.held.values()):
                raise RuntimeError(f'a replay of {station} is already running')
            name = f'replay_{station}_{held[0].isoformat()}_{held[-1].isoformat()}'
            if (self.root / name).exists():
                # the same days replayed again are a run of their own, named for when it was started
                name += '_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            processing = bootstrap.Processing(self.root / name, station, self.refl_code)
            processing.days = [(day.year, day.timetuple().tm_yday) for day in held]
            self.held[name] = processing
        threading.Thread(target=processing.run, args=(list(processing.days),), daemon=True).start()
        return processing.status()

    def status(self, station: str) -> dict[str, dict[str, Any]]:
        """Each replay of a station started since the server did, by its run's name."""
        station = station.lower()
        with self.lock:
            mine = {name: one for name, one in self.held.items() if one.station == station}
        return {name: one.status() for name, one in mine.items()}

    def cancel(self, name: str) -> dict[str, Any]:
        with self.lock:
            processing = self.held.get(name)
        if processing is None:
            raise KeyError(name)
        processing.cancel()
        return processing.status()

    def stop_all(self) -> None:
        with self.lock:
            running = list(self.held.values())
        for processing in running:
            processing.cancel()
