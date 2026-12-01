"""The engine this instance runs, as its folder under ``engines/``, or the packaged demo engine, describes it."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import workspace

DEFAULT = 'live-invsnr-demo'
#: The demo engine as it ships inside this package; a folder of the same name under ``engines/`` replaces it.
DEMO = Path(__file__).resolve().parent / 'demo_engine'


@dataclass(frozen=True)
class Engine:
    name: str
    title: str
    version: str
    bootstrap_days: int
    history_hours: float
    folder: Path
    run: tuple[str, ...]

    def run_command(self) -> list[str]:
        """The command that runs the engine on one station, to which the station and options are added."""
        return [one.replace('{python}', sys.executable).replace('{engine}', str(self.folder))
                for one in self.run]

    def environment(self, base: dict[str, str]) -> dict[str, str]:
        """``base`` with the engine's ``estimator/`` folder first on ``PYTHONPATH``, so its packages import
        without being installed."""
        paths = [str(self.folder / 'estimator'), *filter(None, [base.get('PYTHONPATH')])]
        return {**base, 'PYTHONPATH': os.pathsep.join(paths)}

    def station_of(self, words: list[str]) -> str | None:
        """The station a process's command line is running this engine on, or None if it is not this engine's."""
        marker = self.run_command()[1:]
        for start in range(len(words) - len(marker)):
            if words[start:start + len(marker)] == marker:
                return words[start + len(marker)].lower()
        return None

    def describe(self) -> dict[str, object]:
        return {'name': self.name, 'title': self.title, 'version': self.version,
                'bootstrap_days': self.bootstrap_days}


@lru_cache(maxsize=None)
def current() -> Engine:
    """The engine named by ``REFLECTORBASE_ENGINE``, or the demo engine."""
    name = os.environ.get('REFLECTORBASE_ENGINE') or DEFAULT
    folder = workspace.root() / 'engines' / name
    if name == DEFAULT and not folder.is_dir():
        folder = DEMO
    manifest = json.loads((folder / 'engine.json').read_text())
    return Engine(str(manifest['name']), str(manifest.get('title') or manifest['name']),
                  str(manifest.get('version') or ''), int(manifest.get('bootstrap_days') or 0),
                  float(manifest.get('history_hours') or 0.0), folder, tuple(manifest['run']))
