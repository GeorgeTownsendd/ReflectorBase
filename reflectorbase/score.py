"""Score a run's nowcast and lagged estimates against a reference series.

Usage::

    reflectorbase score RUN_DIR REFERENCE_CSV [START] [END]
        [--product NAME] [--band LOW_MIN HIGH_MIN --window START END ...]

``RUN_DIR`` is a run directory and ``REFERENCE_CSV`` the series its estimates are judged against: a tide
gauge for a water level, an in-situ probe for soil moisture.  The product is the one the run directory
holds estimates of unless ``--product`` names it.  ``START`` and ``END`` are UTC instants such as
``2025-07-24T00:00``; the window is clipped to what the estimates and the reference both reach.  What the
measures are and how the error is taken is the product's, in ``reflectorbase/products/``.

A ``--band`` adds, for each ``--window``, the correlation and amplitude ratio of each series band-passed
between the two periods, for judging how it follows an oscillation such as a harbour seiche.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

import numpy as np

from . import products
from .products import Series, parse_utc

HOLE_SEC = 900.0
GRID_SEC = 60.0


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


def score_band(series: Series, reference: Series, start: float, stop: float,
               low_min: float, high_min: float) -> dict[str, float]:
    """How a series follows its reference between two periods of oscillation, over a window."""
    times, levels = series.times, series.values
    grid = np.arange(start - 3600.0, stop + 3600.0, GRID_SEC)
    sampled = np.interp(grid, times, levels)
    index = np.searchsorted(times, grid)
    gap = times[np.minimum(index, len(times) - 1)] - times[np.maximum(index - 1, 0)]
    sampled[gap > HOLE_SEC] = np.nan
    series_band = band_pass(grid, sampled, low_min, high_min)
    reference_band = band_pass(grid, np.interp(grid, reference.times, reference.values), low_min, high_min)
    inside = (grid >= start) & (grid < stop) & np.isfinite(series_band) & np.isfinite(reference_band)
    if inside.sum() < 10:
        raise ValueError('too few band samples inside the window')
    a = series_band[inside]
    b = reference_band[inside]
    return {
        'corr': float(np.corrcoef(a, b)[0, 1]),
        'amplitude_ratio': float(a.std() / (b.std() or 1.0)),
        'gauge_band_rms_cm': float(b.std() * 100),
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='reflectorbase score', description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('run_dir', type=Path)
    parser.add_argument('reference_csv', type=Path)
    parser.add_argument('start', nargs='?', default=None, help='UTC instant, e.g. 2025-07-24T00:00')
    parser.add_argument('end', nargs='?', default=None)
    parser.add_argument('--product', choices=sorted(products.PRODUCTS), default=None,
                        help='what the run estimates (default: what its run directory holds)')
    parser.add_argument('--band', nargs=2, type=float, metavar=('LOW_MIN', 'HIGH_MIN'), default=None,
                        help='periods in minutes bounding the oscillation band to score')
    parser.add_argument('--window', nargs=2, action='append', metavar=('START', 'END'), default=[],
                        help='UTC window for the band score; repeatable')
    parser.add_argument('--json', action='store_true', help='emit the scores as JSON')
    args = parser.parse_args(argv)

    product = products.get(args.product) if args.product else products.of_run(args.run_dir)
    estimates = product.read_estimates(args.run_dir)
    reference = product.read_reference(args.reference_csv)
    report: dict[str, Any] = {
        'run': str(args.run_dir), 'product': product.name,
        'outputs': products.judge(product, estimates, reference,
                                  parse_utc(args.start) if args.start else None,
                                  parse_utc(args.end) if args.end else None),
    }
    if args.band:
        for name, output in estimates.items():
            bands = report['outputs'][name].setdefault('band', {})
            for window_start, window_end in args.window:
                bands[f'{window_start}/{window_end}'] = {
                    which: score_band(series, reference, parse_utc(window_start), parse_utc(window_end), *args.band)
                    for which, series in (('nowcast', output.nowcast), ('lagged', output.lagged)) if len(series.times)}
    if args.json:
        print(json.dumps(report, indent=2))
        return 0
    print(f"{report['run']}  {product.name}")
    for name, entry in report['outputs'].items():
        if 'error' in entry:
            print(f"  {name}: {entry['error']}")
            continue
        print(f"  {name}  {entry['window_utc'][0]} -> {entry['window_utc'][1]}")
        for which in ('nowcast', 'lagged'):
            if which in entry:
                print(f'    {which:7s} ' + '  '.join(
                    f'{key} {value:.4g}' if isinstance(value, float) else f'{key} {value}'
                    for key, value in entry[which].items()))
        for key, scores in entry.get('band', {}).items():
            for which, s in scores.items():
                print(f"    band {args.band[0]:.0f}-{args.band[1]:.0f} min {key} {which}: corr {s['corr']:.2f}  "
                      f"amplitude {s['amplitude_ratio']:.2f}  (reference {s['gauge_band_rms_cm']:.1f} cm rms)")
    return 0


if __name__ == '__main__':
    sys.exit(main())
