"""Where a ReflectorBase instance keeps its data and its engines."""

from __future__ import annotations

import os
from pathlib import Path

CHECKOUT = Path(__file__).resolve().parent.parent


def root() -> Path:
    """The folder holding ``data/`` and ``engines/``: ``REFLECTORBASE_HOME``, else the source checkout this
    package runs from, else ``~/reflectorbase``."""
    home = os.environ.get('REFLECTORBASE_HOME')
    if home:
        return Path(home).expanduser().resolve()
    if (CHECKOUT / 'pyproject.toml').is_file() and (CHECKOUT / 'reflectorbase').is_dir():
        return CHECKOUT
    return Path.home() / 'reflectorbase'
