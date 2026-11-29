"""The engine this instance runs, as its folder under ``engines/`` describes it."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from . import workspace

DEFAULT = 'live-invsnr-demo'


@dataclass(frozen=True)
class Engine:
    name: str
    title: str
    version: str
    bootstrap_days: int
    folder: Path
    live: tuple[str, ...]
    replay: tuple[str, ...]

    def _words(self, words: tuple[str, ...]) -> list[str]:
        return [one.replace('{python}', sys.executable).replace('{engine}', str(self.folder))
                for one in words]

    def live_command(self) -> list[str]:
        """The command that follows one station live, to which the station and options are added."""
        return self._words(self.live)

    def replay_command(self) -> list[str]:
        """The command that replays days of one station, to which the station and options are added."""
        return self._words(self.replay)

    def live_station(self, words: list[str]) -> str | None:
        """The station a process's command line is following live, or None if it is not this engine's."""
        marker = self.live_command()[1:]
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
    manifest = json.loads((folder / 'engine.json').read_text())
    return Engine(str(manifest['name']), str(manifest.get('title') or manifest['name']),
                  str(manifest.get('version') or ''), int(manifest.get('bootstrap_days') or 0),
                  folder, tuple(manifest['live']), tuple(manifest['replay']))
