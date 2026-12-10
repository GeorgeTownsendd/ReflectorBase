"""What the batch gnssrefl engines share: the rows fed written back as SNR day files, and gnssrefl's commands run over them.

A batch engine publishes only once its rows have ended, with the whole period in hand, so its estimates are not causal."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import IO

from ..feed import day_of, day_pair
from ..timebase import gps_utc_offset, utc_midnight


class Days:
    """The rows fed, written as gnssrefl SNR day files."""

    def __init__(self, refl_code: Path, station: str):
        self.refl_code, self.station = Path(refl_code), station
        self.midnight = self.next_midnight = 0.0
        self.out: IO[str] | None = None
        #: Each year fed, with the first and last day of year it holds.
        self.spans: dict[int, tuple[int, int]] = {}
        self.last: date | None = None

    def _open(self, when: float) -> None:
        """Start the file of the GPS day that holds ``when``."""
        self.close()
        for day in (day_of(when) + timedelta(days=step) for step in (1, 0, -1)):
            year, doy = day_pair(day)
            midnight = utc_midnight(year, doy) - gps_utc_offset(year, doy)
            if midnight <= when:
                break
        self.midnight, self.next_midnight, self.last = midnight, midnight + 86400.0, day
        folder = self.refl_code / str(year) / 'snr' / self.station
        folder.mkdir(parents=True, exist_ok=True)
        self.out = open(folder / f'{self.station}{doy:03d}0.{year % 100:02d}.snr66', 'a')
        first, last = self.spans.get(year, (doy, doy))
        self.spans[year] = (min(first, doy), max(last, doy))

    def take(self, line: str) -> None:
        """Write one stream row, ``<time> <sat> <elev> <az> <edot> <signals...>``, as an SNR file row."""
        fields = line.split()
        when = float(fields[0])
        if not self.midnight <= when < self.next_midnight:
            self._open(when)
        self.out.write(f"{fields[1]} {fields[2]} {fields[3]} {when - self.midnight:.1f} {' '.join(fields[4:])}\n")

    def close(self) -> None:
        if self.out is not None:
            self.out.close()
            self.out = None

    def each_year(self, par: int) -> list[list[str]]:
        """The year, day range and process count a per-day gnssrefl command takes, for each year fed."""
        return [[str(year), str(a), '-doy_end', str(b), '-par', str(par)] for year, (a, b) in sorted(self.spans.items())]

    def years(self) -> list[str]:
        """The first year fed and, when there is more than one, ``-year_end`` and the last."""
        first, last = min(self.spans), max(self.spans)
        return [str(first)] if first == last else [str(first), '-year_end', str(last)]


def collect(station: str, run_dir: Path) -> tuple[Days, Path, list[str]]:
    """Read every row on standard input into a gnssrefl data folder inside the run directory.

    Returns the days written, the folder, and the station's position as ``gnssir_input`` options."""
    refl_code = Path(run_dir) / 'refl_code'
    (refl_code / 'input').mkdir(parents=True, exist_ok=True)
    (refl_code / 'Files').mkdir(exist_ok=True)
    position: list[str] = []
    given = Path(os.environ['REFL_CODE']) if os.environ.get('REFL_CODE') else None
    if given is not None:
        for shared in ('exe', 'orbits'):
            if (given / shared).exists() and not (refl_code / shared).exists():
                (refl_code / shared).symlink_to((given / shared).resolve())
        for entry in (given / 'input').glob('gpt_*.pickle'):
            if not (refl_code / 'input' / entry.name).exists():
                (refl_code / 'input' / entry.name).symlink_to(entry.resolve())
        path = given / 'input' / station / f'{station}.json'
        known = json.loads(path.read_text()) if path.is_file() else {}
        if known.get('lat') is not None and known.get('lon') is not None:
            position = ['-lat', str(known['lat']), '-lon', str(known['lon']), '-height', str(known.get('ht') or 0.0)]
    for shared in ('exe', 'orbits'):
        # gnssir's parallel workers stall when the folder ORBITS names does not exist
        if not (refl_code / shared).exists():
            (refl_code / shared).mkdir()
    days = Days(refl_code, station)
    for line in sys.stdin:
        try:
            days.take(line)
        except (ValueError, IndexError):
            continue
    days.close()
    return days, refl_code, position


def gnssrefl(refl_code: Path, command: list[str], capture: bool = False) -> subprocess.CompletedProcess:
    """Run one gnssrefl command on the run's data folder, its output going to the engine's log unless captured."""
    environment = {**os.environ, 'REFL_CODE': str(refl_code), 'EXE': str(refl_code / 'exe'),
                   'ORBITS': str(refl_code / 'orbits'), 'MPLBACKEND': 'Agg'}
    print(f"=== {' '.join(command)}", flush=True)
    return subprocess.run([str(Path(sys.executable).parent / command[0]), *command[1:]], env=environment,
                          cwd=refl_code, stdin=subprocess.DEVNULL, text=True,
                          stdout=subprocess.PIPE if capture else sys.stdout,
                          stderr=None if capture else subprocess.STDOUT)
