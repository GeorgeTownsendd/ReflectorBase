"""Water level: the negated reflector height, judged against a tide gauge about one constant.

The constant is the median offset from the gauge over the period, since an antenna's height above the
gauge's datum is not known; no scale, lag or outlier treatment is applied."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .base import Column, Estimates, Output, Product, Series, read_csv, records

STREAM = 'tide_estimates.jsonl'
EXCURSION_M = 0.25
EXCURSION_MIN_SAMPLES = 3
HOLE_SEC = 900.0


def read_estimates(run_dir: Path) -> Estimates:
    """The nowcast and the lagged estimates of ``tide_estimates.jsonl``, as water levels in metres.

    A record's ``lagged`` lists every output instant that became final at that publish."""
    now_t: list[float] = []
    now_v: list[float] = []
    converged: list[float] = []
    lag_t: list[float] = []
    lag_v: list[float] = []
    for record in records(Path(run_dir) / STREAM, 'tide_estimate'):
        data = record['data']
        now_t.append(record['event_time_ns'] / 1e9)
        now_v.append(-float(data['reflector_height_m']))
        converged.append(float(bool(data['converged'])) if 'converged' in data else np.nan)
        for instant, height in data.get('lagged') or ():
            lag_t.append(float(instant))
            lag_v.append(-float(height))
    if not now_t:
        return {}
    return {PRODUCT.output: Output(Series(np.asarray(now_t), np.asarray(now_v), np.asarray(converged)),
                                   Series(np.asarray(lag_t), np.asarray(lag_v)))}


def read_reference(path: Path) -> Series:
    """A tide gauge series: a CSV with an ISO-8601 ``timestamp`` column and a ``value`` column in metres."""
    return read_csv(path, 'value')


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


def best_lag_minutes(times: np.ndarray, levels: np.ndarray, gauge: Series) -> float:
    """The gauge shift, in minutes, that best matches the series."""
    grid = np.arange(times.min(), times.max(), 300.0)
    series = np.interp(grid, times, levels)
    series = (series - series.mean()) / (series.std() or 1.0)
    best = (0.0, -2.0)
    for shift in range(-240, 241, 5):
        shifted = np.interp(grid - shift * 60.0, gauge.times, gauge.values)
        shifted = (shifted - shifted.mean()) / (shifted.std() or 1.0)
        value = float(np.corrcoef(series, shifted)[0, 1])
        if value > best[1]:
            best = (float(shift), value)
    return best[0]


def score(series: Series, gauge: Series, start: float, stop: float) -> dict[str, Any]:
    inside = (series.times >= start) & (series.times <= stop)
    times, levels = series.times[inside], series.values[inside]
    if not len(times):
        raise ValueError('no estimates inside the window')
    error = levels - np.interp(times, gauge.times, gauge.values)
    error -= np.median(error)
    absolute = np.abs(error)
    gaps = np.diff(times)
    measures: dict[str, Any] = {
        'count': int(len(times)),
        'rmse_cm': float(np.sqrt(np.mean(error ** 2)) * 100),
        'median_cm': float(np.median(absolute) * 100),
        'p95_cm': float(np.percentile(absolute, 95) * 100),
        'p99_cm': float(np.percentile(absolute, 99) * 100),
        'over_25cm_pct': float(100 * np.mean(absolute > EXCURSION_M)),
        'excursion_hours': excursion_hours(times, error),
        'hole_hours': float(gaps[gaps > HOLE_SEC].sum() / 3600.0),
        'best_lag_min': best_lag_minutes(times, levels, gauge),
    }
    if series.converged is not None:
        said = series.converged[inside]
        said = said[np.isfinite(said)]
        if len(said):
            measures['unconverged'] = int((said == 0).sum())
            measures['publishes'] = int(len(said))
    return measures


PRODUCT = Product(
    name='water_level',
    quantity='a water level',
    site='a coastal GNSS station',
    reference='tide gauge',
    reference_folder='tide_gauges',
    baseline='gnssrefl-invsnr-rt',
    default_viewer=True,
    invsnr=True,
    output='water_level',
    stream=STREAM,
    columns=(Column('nowcast RMSE cm', 'nowcast', 'rmse_cm', 1), Column('nowcast p95 cm', 'nowcast', 'p95_cm', 1),
             Column('lagged RMSE cm', 'lagged', 'rmse_cm', 1), Column('lagged p95 cm', 'lagged', 'p95_cm', 1)),
    read_estimates=read_estimates,
    read_reference=read_reference,
    score=score,
)
