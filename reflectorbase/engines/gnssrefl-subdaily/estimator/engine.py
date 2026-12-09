"""gnssrefl's own batch water level chain, run once over every row it was fed.

    estimator/engine.py <station> --output-dir <run>

When the rows end, ``auto_mask`` finds the water's azimuths, elevation angles and reflector heights from
the newest days, ``gnssir_input`` and ``gnssir`` estimate a height for each arc inside that mask, and
``subdaily`` fits its spline through them, which is published. Every estimate is made with the whole
period in hand, so the result is not causal, and nothing is published while rows are still arriving.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gnssrefl.auto_mask import to_gnssir_azlist, to_gnssir_rhlims
from reflectorbase.engines import gnssrefl_batch as batch

#: Newest days ``auto_mask`` scans for the mask, gnssrefl's default.
MASK_DAYS = 7
#: Processes gnssrefl spawns for its per-day steps.
PAR = 4
#: Seconds between the Modified Julian Date epoch and the Unix epoch.
MJD_UNIX = 40587 * 86400.0


def mask_options(mask: dict) -> list[str]:
    """An ``auto_mask`` result as the ``gnssir_input`` options that keep ``gnssir`` to the water."""
    low, high = to_gnssir_rhlims(mask['rhlims'])
    return ['-e1', str(mask['elvlims'][0]), '-e2', str(mask['elvlims'][1]), '-h1', str(low), '-h2', str(high),
            '-azlist2', *map(str, to_gnssir_azlist(mask['azilims']))]


def read_spline(refl_code: Path, station: str) -> list[tuple[float, float]]:
    """The (seconds, reflector height) instants of ``subdaily``'s final spline fit, in time order."""
    heights: dict[float, float] = {}
    for path in sorted((refl_code / 'Files' / station).rglob(f'{station}*_spline_out.txt')):
        for line in path.read_text().splitlines():
            if not line.strip() or line.startswith('%'):
                continue
            fields = line.split()
            heights[round(float(fields[0]) * 86400.0 - MJD_UNIX, 3)] = float(fields[1])
    return sorted(heights.items())


def write_estimates(run_dir: Path, heights: list[tuple[float, float]]) -> int:
    """Write the heights as ``tide_estimates.jsonl``, one record for each instant; return the records written."""
    with (run_dir / 'tide_estimates.jsonl').open('w', encoding='utf-8') as out:
        for when, height in heights:
            out.write(json.dumps({'kind': 'tide_estimate', 'event_time_ns': int(when * 1e9),
                                  'data': {'reflector_height_m': height}}) + '\n')
    return len(heights)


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
    found = batch.gnssrefl(refl_code, ['auto_mask', station, '-days', str(MASK_DAYS), '-json'], capture=True)
    if found.returncode != 0:
        print(found.stdout, flush=True)
        return found.returncode
    mask = json.loads(found.stdout[found.stdout.index('{'):])
    print(json.dumps({key: mask[key] for key in ('rhlims', 'elvlims', 'azilims')}), flush=True)
    for command in (['gnssir_input', station, *position, *mask_options(mask)],
                    *(['gnssir', station, *one] for one in days.each_year(PAR)),
                    ['subdaily', station, *days.years(), '-plt', 'F']):
        done = batch.gnssrefl(refl_code, command)
        if done.returncode != 0:
            return done.returncode
    print(f'published {write_estimates(run_dir, read_spline(refl_code, station))} instants', flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main())
