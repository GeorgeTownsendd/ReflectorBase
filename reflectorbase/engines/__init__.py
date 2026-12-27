"""The engine this instance runs, as its folder under ``engines/``, or a packaged demo engine, describes it."""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from .. import products, workspace

DEFAULT = 'gnssrefl-invsnr-rt'
#: The engines packaged inside ReflectorBase, each in a folder of its name under ``reflectorbase/engines/``;
#: a folder of the same name under the working folder's ``engines/`` replaces one.
PACKAGED = {folder.name: folder
            for folder in sorted(Path(__file__).resolve().parent.iterdir())
            if folder.is_dir() and (folder / 'engine.json').is_file()}


@dataclass(frozen=True)
class Engine:
    name: str
    title: str
    version: str
    bootstrap_days: int
    history_hours: float
    folder: Path
    run: tuple[str, ...]
    product: str
    #: Whether the engine finds a station's mask itself where none is set, and can be told to keep what it finds.
    auto_mask: bool = False

    @property
    def viewer(self) -> Path | None:
        """The engine's own viewer folder, or None when it brings no ``viewer/index.html``."""
        folder = self.folder / 'viewer'
        return folder if (folder / 'index.html').is_file() else None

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
                'bootstrap_days': self.bootstrap_days, 'product': self.product,
                'default_viewer': products.get(self.product).default_viewer, 'viewer': self.viewer is not None,
                'auto_mask': self.auto_mask}


def _product(manifest: dict[str, object], folder: Path) -> str:
    """The product an engine's manifest names; every engine names one."""
    if not manifest.get('product'):
        raise ValueError(f"{folder / 'engine.json'} names no product; add \"product\": one of {sorted(products.PRODUCTS)}")
    return str(manifest['product'])


@lru_cache(maxsize=None)
def current() -> Engine:
    """The engine named by ``REFLECTORBASE_ENGINE``, or the demo engine."""
    return get(os.environ.get('REFLECTORBASE_ENGINE') or DEFAULT)


def available(product: str | None = None) -> list[Engine]:
    """Every engine that can be run here, the working folder's first and then the packaged ones; those of one
    product when it is named. A folder whose manifest cannot be read is left out."""
    try:
        local = sorted(folder.name for folder in (workspace.root() / 'engines').iterdir()
                       if (folder / 'engine.json').is_file())
    except OSError:
        local = []
    found = []
    for name in dict.fromkeys([*local, *PACKAGED]):
        try:
            engine = get(name)
        except (OSError, ValueError, KeyError):
            continue
        if product is None or engine.product == product:
            found.append(engine)
    return found


def get(name: str) -> Engine:
    """The engine of that name: its folder under the working folder's ``engines/``, or the packaged one."""
    if not name or Path(name).name != name or name.startswith('.'):
        raise KeyError(name)
    folder = workspace.root() / 'engines' / name
    if name in PACKAGED and not folder.is_dir():
        folder = PACKAGED[name]
    manifest = json.loads((folder / 'engine.json').read_text())
    return Engine(str(manifest['name']), str(manifest.get('title') or manifest['name']),
                  str(manifest.get('version') or ''), int(manifest.get('bootstrap_days') or 0),
                  float(manifest.get('history_hours') or 0.0), folder, tuple(manifest['run']),
                  products.get(_product(manifest, folder)).name, bool(manifest.get('auto_mask')))
