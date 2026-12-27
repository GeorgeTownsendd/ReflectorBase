"""Run the engine over days of SNR already on disk, each run into a folder of its own.

A replay is the engine fed a chosen set of days and nothing after them. Its run
directories are kept apart from those of the live stations, under
``data/replays``, so a replay is never taken for a station being streamed and
is never what a stream resumes from.
"""

from __future__ import annotations

import json
import threading
import time
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from .. import engines, feed
from . import bootstrap, live

#: The file a replay keeps of the station files it was started with.
CONFIG_FILE = 'replay_config.json'


class Replays:
    """The replays this server has started, at most one running for each station."""

    def __init__(self, refl_code: Path, root: Path):
        self.refl_code = Path(refl_code)
        self.root = Path(root)
        self.held: dict[str, bootstrap.Processing] = {}
        self.lock = threading.Lock()

    def start(self, station: str, days: list[date], engine: str | None = None,
              bootstrap_days: int = 0) -> dict[str, Any]:
        """Start an engine over the days named that hold an SNR file, and say what was started.

        The engine is this instance's own unless another of the same product is named."""
        station = station.lower()
        chosen = engines.current()
        if engine and engine != chosen.name:
            try:
                chosen = engines.get(engine)
            except (OSError, ValueError, KeyError):
                raise ValueError(f'no engine named {engine!r} can be run here') from None
            if chosen.product != engines.current().product:
                raise ValueError(f'{chosen.name} estimates {chosen.product}, which is not what this instance\'s stations are for')
        held = sorted({day for day in days if feed.day_file(self.refl_code, station, day, False) is not None})
        if not held:
            raise ValueError('none of those days holds an SNR file')
        if not 0 <= bootstrap_days < len(held):
            raise ValueError(f'the bootstrap is from 0 to {len(held) - 1} of the {len(held)} days, so that a day is left to output')
        with self.lock:
            if any(one.station == station and one.state in ('waiting', 'running') for one in self.held.values()):
                raise RuntimeError(f'a replay of {station} is already running')
            name = f'replay_{station}_{held[0].isoformat()}_{held[-1].isoformat()}'
            if (self.root / name).exists():
                # the same days replayed again are a run of their own, named for when it was started
                name += '_' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
            processing = bootstrap.Processing(self.root / name, station, self.refl_code, chosen)
            processing.days = [(day.year, day.timetuple().tm_yday) for day in held]
            self.held[name] = processing
        # The station files are read now, as the engine is about to read them, and kept in the run once it exists.
        used = self.config(station, chosen, held)
        # the first days settle the engine: they are run like the rest and left out when the run is scored
        used['bootstrap_days'] = bootstrap_days
        used['output_from'] = held[bootstrap_days].isoformat()
        threading.Thread(target=processing.run, args=(list(processing.days),), daemon=True).start()
        threading.Thread(target=self._keep_config, args=(processing.run_dir, used), daemon=True).start()
        return processing.status()

    def config(self, station: str, engine: engines.Engine, days: list[date]) -> dict[str, Any]:
        """The station's gnssrefl files as they stand: its invsnr input file and its station file."""
        files: dict[str, Any] = {}
        places = [*live.invsnr_config_places(self.refl_code, station)[:1],
                  self.refl_code / 'input' / station / f'{station}.json']
        found = next((one for one in live.invsnr_config_places(self.refl_code, station) if one.is_file()), None)
        if found is not None:
            places[0] = found
        for path in places:
            try:
                files[str(path.relative_to(self.refl_code))] = json.loads(path.read_text())
            except (OSError, ValueError):
                continue
        return {'station': station, 'engine': {'name': engine.name, 'title': engine.title, 'version': engine.version},
                'started_utc': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                'days': [day.isoformat() for day in days], 'files': files}

    @staticmethod
    def _keep_config(run_dir: Path, used: dict[str, Any]) -> None:
        """Write what the replay was started with into its run directory, which the engine makes as it starts."""
        for _ in range(240):
            if run_dir.is_dir():
                try:
                    (run_dir / CONFIG_FILE).write_text(json.dumps(used, indent=1) + '\n')
                except OSError:
                    pass
                return
            time.sleep(0.5)

    def status(self, station: str) -> dict[str, dict[str, Any]]:
        """Each replay of a station started since the server did, by its run's name."""
        station = station.lower()
        with self.lock:
            mine = {name: one for name, one in self.held.items() if one.station == station}
        return {name: one.status() for name, one in mine.items()}

    def one(self, name: str) -> dict[str, Any] | None:
        """How one replay stands, if this server started it."""
        with self.lock:
            processing = self.held.get(name)
        return None if processing is None else processing.status()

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
