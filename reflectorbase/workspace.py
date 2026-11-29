"""Where a ReflectorBase instance keeps its data and its engines."""

from __future__ import annotations

import os
from pathlib import Path


def root() -> Path:
    """The folder holding ``data/`` and ``engines/``: ``REFLECTORBASE_HOME``, or the checkout this package is in."""
    home = os.environ.get('REFLECTORBASE_HOME')
    return Path(home).resolve() if home else Path(__file__).resolve().parent.parent
