"""Score a run's nowcast and lagged estimates against a co-located tide gauge.

Usage::

    reflectorbase score RUN_DIR GAUGE_CSV [START] [END]
        [--band LOW_MIN HIGH_MIN --window START END ...]

``RUN_DIR`` is a run directory; ``GAUGE_CSV`` carries an ISO-8601
``timestamp`` column and a metres ``value`` column.  ``START`` and ``END`` are
UTC instants such as ``2025-07-24T00:00``; the window is clipped to the
gauge's coverage.  Water level is the negated reflector height about one
constant, the median offset from the gauge over the window; no scale, lag or
outlier treatment is applied.

The nowcast and the lagged estimates are both read from
``tide_estimates.jsonl``.  A ``--band`` adds, for each ``--window``, the
correlation and amplitude ratio of the two series band-passed between the two
periods, for judging how a series follows an oscillation such as a harbour
seiche.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from .runs import RunArtifacts

EXCURSION_M = 0.25
EXCURSION_MIN_SAMPLES = 3
HOLE_SEC = 900.0
GRID_SEC = 60.0
_MISSING = object()


def parse_utc(text: str) -> float:
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def load_gauge(path: str | Path) -> tuple[np.ndarray, np.ndarray]:
    times: list[float] = []
    values: list[float] = []
    with open(path, 'rt', encoding='utf-8') as stream:
        for row in csv.DictReader(stream):
            try:
                value = float(row['value'])
            except (KeyError, ValueError):
                continue
            times.append(parse_utc(row['timestamp'].replace('Z', '+00:00')))
            values.append(value)
    order = np.argsort(times)
    return np.asarray(times)[order], np.asarray(values)[order]


def load_nowcast(run_dir: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """Return (seconds, water level) of the published nowcast."""

    times: list[float] = []
    levels: list[float] = []
    for record in read_published(run_dir):
        times.append(record['event_time_ns'] / 1e9)
        levels.append(-float(record['data']['reflector_height_m']))
    return np.asarray(times), np.asarray(levels)


def read_published(run_dir: str | Path):
    for record in RunArtifacts(run_dir).records('tide'):
        if record.get('kind') == 'tide_estimate':
            yield record


def load_lagged(run_dir: str | Path) -> tuple[np.ndarray, np.ndarray]:
    """Return (seconds, water level) of the lagged estimates, in record order.

    A record's ``lagged`` lists every output instant that became final at that
    publish.
    """

    times: list[float] = []
    levels: list[float] = []
    for record in read_published(run_dir):
        lagged = record['data'].get('lagged')
        if lagged:
            for instant, height in lagged:
                times.append(float(instant))
                levels.append(-float(height))
    return np.asarray(times), np.asarray(levels)


def count_unconverged(run_dir: str | Path, start: float, stop: float) -> tuple[int, int]:
    limited = total = 0
    for record in read_published(run_dir):
        converged = record['data'].get('converged', _MISSING)
        if converged is _MISSING:
            continue
        instant = record['event_time_ns'] / 1e9
        if start <= instant <= stop:
            total += 1
            limited += not converged
    return limited, total


def excursion_hours(times: np.ndarray, error: np.ndarray) -> float:
    """Hours spent in runs of at least three samples more than 25 cm off."""

    bad = np.abs(error) > EXCURSION_M
    hours = 0.0
    start = None
    for index, flag in enumerate(bad):
        if flag and start is None:
            start = index
        if (not flag or index == len(bad) - 1) and start is not None:
            end = index if flag else index - 1
            if end - start + 1 >= EXCURSION_MIN_SAMPLES:
                hours += (times[end] - times[start]) / 3600.0
            start = None
    return hours


def score_series(
    times: np.ndarray,
    levels: np.ndarray,
    gauge_times: np.ndarray,
    gauge_levels: np.ndarray,
    start: float,
    stop: float,
) -> dict[str, float]:
    inside = (times >= start) & (times <= stop)
    times = times[inside]
    levels = levels[inside]
    if not len(times):
        raise ValueError('no estimates inside the window')
    gauge = np.interp(times, gauge_times, gauge_levels)
    error = levels - gauge
    error -= np.median(error)
    absolute = np.abs(error)
    gaps = np.diff(times)
    return {
        'count': int(len(times)),
        'rmse_cm': float(np.sqrt(np.mean(error ** 2)) * 100),
        'median_cm': float(np.median(absolute) * 100),
        'p95_cm': float(np.percentile(absolute, 95) * 100),
        'p99_cm': float(np.percentile(absolute, 99) * 100),
        'over_25cm_pct': float(100 * np.mean(absolute > EXCURSION_M)),
        'excursion_hours': excursion_hours(times, error),
        'hole_hours': float(gaps[gaps > HOLE_SEC].sum() / 3600.0),
        'best_lag_min': best_lag_minutes(times, levels, gauge_times, gauge_levels),
    }


def best_lag_minutes(times, levels, gauge_times, gauge_levels) -> float:
    """Return the gauge shift, in minutes, that best matches the series."""
    grid = np.arange(times.min(), times.max(), 300.0)
    series = np.interp(grid, times, levels)
    series = (series - series.mean()) / (series.std() or 1.0)
    best = (0.0, -2.0)
    for shift in range(-240, 241, 5):
        gauge = np.interp(grid - shift * 60.0, gauge_times, gauge_levels)
        gauge = (gauge - gauge.mean()) / (gauge.std() or 1.0)
        value = float(np.corrcoef(series, gauge)[0, 1])
        if value > best[1]:
            best = (float(shift), value)
    return best[0]


def band_pass(grid: np.ndarray, values: np.ndarray, low_min: float, high_min: float) -> np.ndarray:
    """Difference of two Gaussian smoothers, passing periods between the two."""

    def smooth(sigma_sec: float) -> np.ndarray:
        kernel_t = np.arange(-4 * sigma_sec, 4 * sigma_sec + 1, GRID_SEC)
        kernel = np.exp(-0.5 * (kernel_t / sigma_sec) ** 2)
        kernel /= kernel.sum()
        finite = np.isfinite(values)
        numerator = np.convolve(np.where(finite, values, 0.0), kernel, 'same')
        weight = np.convolve(finite.astype(float), kernel, 'same')
        out = numerator / np.maximum(weight, 1e-9)
        out[weight < 0.5] = np.nan
        return out

    # Sigmas of 0.13 of the short period and 0.4 of the long one keep the band and drop the tide.
    return smooth(low_min * 60.0 * 0.13) - smooth(high_min * 60.0 * 0.4)


def score_band(times, levels, gauge_times, gauge_levels, start, stop, low_min, high_min) -> dict[str, float]:
    grid = np.arange(start - 3600.0, stop + 3600.0, GRID_SEC)
    series = np.interp(grid, times, levels)
    index = np.searchsorted(times, grid)
    gap = times[np.minimum(index, len(times) - 1)] - times[np.maximum(index - 1, 0)]
    series[gap > HOLE_SEC] = np.nan
    series_band = band_pass(grid, series, low_min, high_min)
    gauge_band = band_pass(grid, np.interp(grid, gauge_times, gauge_levels), low_min, high_min)
    inside = (grid >= start) & (grid < stop) & np.isfinite(series_band) & np.isfinite(gauge_band)
    if inside.sum() < 10:
        raise ValueError('too few band samples inside the window')
    a = series_band[inside]
    b = gauge_band[inside]
    return {
        'corr': float(np.corrcoef(a, b)[0, 1]),
        'amplitude_ratio': float(a.std() / (b.std() or 1.0)),
        'gauge_band_rms_cm': float(b.std() * 100),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='reflectorbase score', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run_dir', type=Path)
    parser.add_argument('gauge_csv', type=Path)
    parser.add_argument('start', nargs='?', default=None, help='UTC instant, e.g. 2025-07-24T00:00')
    parser.add_argument('end', nargs='?', default=None)
    parser.add_argument('--band', nargs=2, type=float, metavar=('LOW_MIN', 'HIGH_MIN'), default=None,
                        help='periods in minutes bounding the oscillation band to score')
    parser.add_argument('--window', nargs=2, action='append', metavar=('START', 'END'), default=[],
                        help='UTC window for the band score; repeatable')
    parser.add_argument('--json', action='store_true', help='emit the scores as JSON')
    args = parser.parse_args(argv)

    gauge_times, gauge_levels = load_gauge(args.gauge_csv)
    nowcast_times, nowcast_levels = load_nowcast(args.run_dir)
    start = max(gauge_times.min(), nowcast_times.min(), parse_utc(args.start) if args.start else -np.inf)
    stop = min(gauge_times.max(), nowcast_times.max(), parse_utc(args.end) if args.end else np.inf)
    report = {
        'run': str(args.run_dir),
        'window_utc': [
            datetime.fromtimestamp(start, timezone.utc).isoformat(timespec='minutes'),
            datetime.fromtimestamp(stop, timezone.utc).isoformat(timespec='minutes'),
        ],
        'nowcast': score_series(nowcast_times, nowcast_levels, gauge_times, gauge_levels, start, stop),
    }
    limited, total = count_unconverged(args.run_dir, start, stop)
    if total:
        report['nowcast']['unconverged'] = limited
        report['nowcast']['publishes'] = total
    lagged_times, lagged_levels = load_lagged(args.run_dir)
    if len(lagged_times):
        report['lagged'] = score_series(lagged_times, lagged_levels, gauge_times, gauge_levels, start, stop)
    if args.band:
        report['band'] = {}
        for window_start, window_end in args.window:
            key = f'{window_start}/{window_end}'
            report['band'][key] = {
                'nowcast': score_band(nowcast_times, nowcast_levels, gauge_times, gauge_levels,
                                   parse_utc(window_start), parse_utc(window_end), *args.band),
            }
            if len(lagged_times):
                report['band'][key]['lagged'] = score_band(
                    lagged_times, lagged_levels, gauge_times, gauge_levels,
                    parse_utc(window_start), parse_utc(window_end), *args.band,
                )
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(f"{report['run']}  {report['window_utc'][0]} -> {report['window_utc'][1]} UTC")
    for name in ('nowcast', 'lagged'):
        if name not in report:
            continue
        s = report[name]
        print(
            f"  {name:4s}  n={s['count']:6d}  RMSE {s['rmse_cm']:5.1f} cm  median {s['median_cm']:4.1f}  "
            f"p95 {s['p95_cm']:5.1f}  p99 {s['p99_cm']:5.1f}  >25cm {s['over_25cm_pct']:4.1f}%  "
            f"excursions {s['excursion_hours']:5.1f} h  holes {s['hole_hours']:5.1f} h  "
            f"lag {s['best_lag_min']:+.0f} min"
            + (f"  unconverged {s['unconverged']}/{s['publishes']}" if 'unconverged' in s else '')
        )
    for key, scores in report.get('band', {}).items():
        for name, s in scores.items():
            print(f"  band {args.band[0]:.0f}-{args.band[1]:.0f} min {key} {name:4s}: corr {s['corr']:.2f}  "
                  f"amplitude {s['amplitude_ratio']:.2f}  (gauge {s['gauge_band_rms_cm']:.1f} cm rms)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
