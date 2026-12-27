"""Read, write and discover a station's mask: the elevations, azimuths and heights its rows are kept within.

The mask lives in gnssrefl's ``invsnr`` input file and nowhere else, in the
form ``invsnr_rt`` reads: ``elvlims`` and ``rhlims`` as one pair each, and
``azilims`` as one or two pairs of azimuths, a pair that runs backwards
passing through north. Discovering a mask is gnssrefl's ``auto_mask``, run
over SNR days already on disk; it proposes and writes nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date
from pathlib import Path
from typing import Any

from . import live

#: The most days one discovery may read, and how long it may take.
DISCOVER_DAYS = 31
DISCOVER_TIMEOUT_SEC = 900


def place(refl_code: Path, station: str) -> Path:
    """The station's invsnr input file: the one already there, or where ``invsnr_input`` would write it."""
    places = live.invsnr_config_places(refl_code, station)
    return next((one for one in places if one.is_file()), places[0])


def _pair(value: Any, name: str, low: float, high: float) -> list[float]:
    try:
        first, second = (float(one) for one in value)
    except (TypeError, ValueError):
        raise ValueError(f'{name} is a pair of numbers') from None
    if not (low <= first < second <= high):
        raise ValueError(f'{name} runs from a lower number to a higher one, within {low:g} and {high:g}')
    return [first, second]


def checked(mask: dict[str, Any]) -> dict[str, list[float]]:
    """A mask as ``invsnr_rt`` takes it, or a refusal that says what is wrong with it."""
    try:
        azimuths = [float(one) for one in mask.get('azilims') or []]
    except (TypeError, ValueError):
        raise ValueError('azilims is a list of numbers') from None
    if len(azimuths) not in (2, 4):
        raise ValueError('azilims holds one azimuth region or two')
    if any(not 0 <= one <= 360 for one in azimuths):
        raise ValueError('an azimuth is between 0 and 360')
    if any(first == second for first, second in zip(azimuths[0::2], azimuths[1::2])):
        raise ValueError('an azimuth region begins and ends at different azimuths')
    told = {'elvlims': _pair(mask.get('elvlims'), 'elvlims', 0.0, 90.0), 'azilims': azimuths}
    if mask.get('rhlims') is not None:
        told['rhlims'] = _pair(mask['rhlims'], 'rhlims', 0.0, 1000.0)
    return told


def write(refl_code: Path, station: str, mask: dict[str, Any],
          latitude: float | None = None, longitude: float | None = None) -> dict[str, Any]:
    """Put a mask in the station's invsnr input file, keeping everything else the file holds.

    A station with no such file is given gnssrefl's own first, which needs its position. A mask
    that ``auto_mask`` proposed keeps the note of how it was found; one set by hand drops it."""
    station = station.lower()
    told = checked(mask)
    path = place(refl_code, station)
    if not path.is_file():
        if latitude is None or longitude is None:
            raise RuntimeError(f'{station} has no invsnr input file and no position to make one from')
        live.write_invsnr_config(refl_code, station, latitude, longitude, live.MAX_RESOLVABLE_RH_M)
        path = place(refl_code, station)
    config = json.loads(path.read_text())
    if not isinstance(config, dict):
        raise RuntimeError(f'{path} is not an invsnr input file')
    config.update(told)
    if isinstance(mask.get('auto_mask'), dict):
        config['auto_mask'] = mask['auto_mask']
    else:
        config.pop('auto_mask', None)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(config, indent=2) + '\n')
    os.replace(temporary, path)
    return config


def discover(refl_code: Path, station: str, start: date, stop: date) -> dict[str, Any]:
    """The mask gnssrefl's ``auto_mask`` proposes from the SNR days on disk between two dates."""
    station = station.lower()
    days = (stop - start).days + 1
    if days < 1:
        raise ValueError('the range ends before it starts')
    if days > DISCOVER_DAYS:
        raise ValueError(f'{days} days is more than the {DISCOVER_DAYS} a mask is discovered from')
    try:
        done = subprocess.run(
            [sys.executable, '-m', 'gnssrefl.auto_mask', station, '-days', str(days), '-to', stop.isoformat(), '-json'],
            env=live.environment(refl_code), capture_output=True, text=True, timeout=DISCOVER_TIMEOUT_SEC)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f'auto_mask did not finish within {DISCOVER_TIMEOUT_SEC // 60} minutes') from None
    begins = done.stdout.find('{')
    if done.returncode != 0 or begins < 0:
        said = [line.strip() for line in (done.stdout + done.stderr).splitlines() if line.strip()]
        raise RuntimeError(said[-1] if said else 'auto_mask found no mask')
    found = json.loads(done.stdout[begins:])
    return {**checked(found), 'auto_mask': found.get('auto_mask') or {}}
