"""gnssrefl's own batch soil moisture chain, run once over every row it was fed.

    estimator/engine.py <station> --output-dir <run>

When the rows end, ``gnssir_input``, ``gnssir``, ``vwc_input``, ``phase`` and ``vwc`` are run over them
and each signal's soil moisture is published. Every estimate is made with the whole period in hand,
so the result is not causal, and nothing is published while rows are still arriving.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from reflectorbase.engines import gnssrefl_batch as batch

#: gnssrefl signal codes estimated from: GPS L1, L2C, L5, GLONASS L1, L2 and Galileo E1, E5a, E6, E5b, E5.
SIGNALS = (1, 20, 5, 101, 102, 201, 205, 206, 207, 208)
#: Processes gnssrefl spawns for its per-day steps.
PAR = 4


def commands(station: str, days: batch.Days, position: list[str]) -> list[list[str]]:
    """The gnssrefl commands of the chain, in order: station file, heights, tracks, phases, soil moisture."""
    return [['gnssir_input', station, '-frlist', *map(str, SIGNALS), *position],
            *(['gnssir', station, *one] for one in days.each_year(PAR)),
            ['vwc_input', station, *days.years()],
            *(['phase', station, *one] for one in days.each_year(PAR)),
            ['vwc', station, *days.years(), '-plt', 'F']]


def read_vwc(refl_code: Path, station: str) -> dict[str, list[tuple[float, float]]]:
    """Each signal's (seconds, VWC) series from gnssrefl's soil moisture files, a bin stamped at its middle."""
    series: dict[str, list[tuple[float, float]]] = {}
    for path in sorted((refl_code / 'Files' / station / 'vwc_outputs').glob(f'f*/{station}_vwc_*hr.txt')):
        signal = path.parent.name[1:].split('_', 1)[0]
        hours = int(path.stem.rsplit('_', 1)[1][:-2])
        rows = []
        for line in path.read_text().splitlines():
            if not line.strip() or line.startswith('%'):
                continue
            fields = line.split()
            start = datetime(int(fields[1]), 1, 1, tzinfo=timezone.utc) + timedelta(days=int(fields[2]) - 1)
            if hours < 24:
                # sub-daily files append the hour the bin starts at
                start += timedelta(hours=float(fields[6]))
            rows.append((start.timestamp() + hours * 1800.0, float(fields[3])))
        if rows:
            series[signal] = rows
    return series


def write_estimates(run_dir: Path, series: dict[str, list[tuple[float, float]]]) -> int:
    """Write the series as ``soil_moisture_estimates.jsonl``, one record for each instant; return the records written."""
    instants: dict[float, dict[str, Any]] = {}
    for signal, rows in series.items():
        for when, value in rows:
            instants.setdefault(when, {})[signal] = {'vwc': value}
    with (run_dir / 'soil_moisture_estimates.jsonl').open('w', encoding='utf-8') as out:
        for when in sorted(instants):
            out.write(json.dumps({'kind': 'soil_moisture_estimate', 'event_time_ns': int(when * 1e9),
                                  'data': {'series': instants[when]}}) + '\n')
    return len(instants)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('station')
    parser.add_argument('--output-dir', type=Path, required=True)
    args = parser.parse_args(argv)
    station, run_dir = args.station.lower(), args.output_dir.resolve()
    days, refl_code, position = batch.collect(station, run_dir)
    if not days.spans:
        print('no rows were fed', file=sys.stderr)
        return 0
    for command in commands(station, days, position):
        done = batch.gnssrefl(refl_code, command)
        if done.returncode != 0:
            return done.returncode
    print(f'published {write_estimates(run_dir, read_vwc(refl_code, station))} instants', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
