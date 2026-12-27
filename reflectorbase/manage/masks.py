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
import threading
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


class Discovery:
    """One run of gnssrefl's ``auto_mask`` over the SNR days on disk between two dates, followed as it reads.

    It proposes a mask and writes nothing."""

    def __init__(self, refl_code: Path, station: str, start: date, stop: date):
        self.station = station.lower()
        self.start, self.stop = start, stop
        days = (stop - start).days + 1
        if days < 1:
            raise ValueError('the range ends before it starts')
        if days > DISCOVER_DAYS:
            raise ValueError(f'{days} days is more than the {DISCOVER_DAYS} a mask is discovered from')
        self.state = 'running'
        self.total: int | None = None
        self.opened = 0
        self.result: dict[str, Any] | None = None
        self.message = ''
        self.lock = threading.Lock()
        self.process = subprocess.Popen(
            [sys.executable, '-u', '-m', 'reflectorbase.manage.automask', self.station, str(days), stop.isoformat()],
            env=live.environment(refl_code), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        threading.Thread(target=self._follow, daemon=True).start()
        self.timer = threading.Timer(DISCOVER_TIMEOUT_SEC, self.process.kill)
        self.timer.daemon = True
        self.timer.start()

    def _follow(self) -> None:
        proposal: Any = None
        told = False
        for line in self.process.stdout:
            word, _, rest = line.strip().partition(' ')
            with self.lock:
                if word == 'files' and rest.isdigit():
                    self.total = int(rest)
                elif word == 'file':
                    self.opened += 1
            if word == 'result':
                try:
                    proposal, told = json.loads(rest), True
                except ValueError:
                    pass
        errors = [line.strip() for line in self.process.stderr.read().splitlines() if line.strip()]
        code = self.process.wait()
        self.timer.cancel()
        with self.lock:
            try:
                if code != 0 or not told:
                    raise RuntimeError(errors[-1] if errors else 'auto_mask stopped before it found a mask')
                if proposal is None:
                    raise RuntimeError('auto_mask could not tell a mask from these days: it needs at least 18 hours '
                                       'of rows with a tide in them')
                self.result = {**checked(proposal), 'auto_mask': proposal.get('auto_mask') or {}}
                self.state = 'done'
            except (RuntimeError, ValueError) as error:
                self.state, self.message = 'failed', str(error)

    def status(self) -> dict[str, Any]:
        """How far the reading has got: the files found, the files finished, and the proposal once there is one."""
        with self.lock:
            return {'state': self.state, 'station': self.station,
                    'start': self.start.isoformat(), 'stop': self.stop.isoformat(),
                    'files': self.total,
                    # a file is finished when the next is opened; the last is finished when the fit is done
                    'read': self.total if self.state == 'done' else max(0, self.opened - 1),
                    'fitting': self.total is not None and self.opened >= self.total and self.state == 'running',
                    'result': self.result, 'message': self.message}
