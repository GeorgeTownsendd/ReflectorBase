"""Soil moisture: volumetric water content, judged against an in-situ probe as it stands and with its bias removed.

An engine may publish any number of named series, each judged on its own. A series of one signal is named by
its gnssrefl code (``20`` for GPS L2C, ``5`` for GPS L5, ``205`` for Galileo E5a) and a fused one by any other
name, such as ``combined``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from .base import Column, Estimates, Output, Product, Series, read_csv, records

STREAM = 'soil_moisture_estimates.jsonl'
HOLE_SEC = 12 * 3600.0
#: An estimate is judged only where the reference samples either side of it are no further apart than this.
REFERENCE_GAP_SEC = 7200.0


def _order(name: str) -> tuple[int, int | str]:
    """Signal codes first, by number, then other names by letter."""
    return (0, int(name)) if name.isdigit() else (1, name)


def read_estimates(run_dir: Path) -> Estimates:
    """Every named series of ``soil_moisture_estimates.jsonl``.

    A record holds one series, named by ``signal``, ``frequency`` or ``output`` beside its ``vwc`` and
    ``lagged``, or several under ``series``, each a value or its own ``{"vwc": ..., "lagged": ...}``."""
    now: dict[str, tuple[list[float], list[float]]] = {}
    lag: dict[str, tuple[list[float], list[float]]] = {}

    def take(name: str, when: float, entry: dict[str, Any]) -> None:
        (now_t, now_v), (lag_t, lag_v) = now.setdefault(name, ([], [])), lag.setdefault(name, ([], []))
        if entry.get('vwc') is not None:
            now_t.append(when)
            now_v.append(float(entry['vwc']))
        for instant, value in entry.get('lagged') or ():
            lag_t.append(float(instant))
            lag_v.append(float(value))

    for record in records(Path(run_dir) / STREAM, 'soil_moisture_estimate'):
        when = record['event_time_ns'] / 1e9
        data = record.get('data') or {}
        if isinstance(data.get('series'), dict):
            for key, entry in data['series'].items():
                if str(key).strip() and entry is not None:
                    take(str(key).strip(), when, entry if isinstance(entry, dict) else {'vwc': entry})
        elif data.get('vwc') is not None or data.get('lagged'):
            tag = next((data[key] for key in ('signal', 'frequency', 'output') if data.get(key) is not None), None)
            if tag is None or not str(tag).strip():
                raise ValueError('a soil moisture estimate names no output: give it a "signal" or an "output"')
            take(str(tag).strip(), when, data)
    return {name: Output(Series(np.asarray(now[name][0]), np.asarray(now[name][1])),
                         Series(np.asarray(lag[name][0]), np.asarray(lag[name][1])))
            for name in sorted(now, key=_order)}


def read_reference(path: Path) -> Series:
    """An in-situ series: a CSV with a ``timestamp`` column and ``soil_moisture_m3m3``, or ``value``."""
    return read_csv(path, 'soil_moisture_m3m3', 'value')


def best_lag_hours(times: np.ndarray, values: np.ndarray, reference: Series) -> float | None:
    """The reference shift, in hours, that best correlates with the series."""
    grid = np.arange(times.min(), times.max(), 3600.0)
    if len(grid) < 24:
        return None
    series = np.interp(grid, times, values)
    if series.std() == 0:
        return None
    series = (series - series.mean()) / series.std()
    best: tuple[float | None, float] = (None, -2.0)
    for shift in range(-48, 49):
        shifted = np.interp(grid - shift * 3600.0, reference.times, reference.values)
        if shifted.std() == 0:
            continue
        value = float(np.corrcoef(series, (shifted - shifted.mean()) / shifted.std())[0, 1])
        if value > best[1]:
            best = (float(shift), value)
    return best[0]


def score(series: Series, reference: Series, start: float, stop: float) -> dict[str, Any]:
    order = np.argsort(series.times, kind='stable')
    times, values = series.times[order], series.values[order]
    inside = (times >= start) & (times <= stop) & np.isfinite(values)
    times, values = times[inside], values[inside]
    if not len(times):
        raise ValueError('no estimates inside the window')
    right = np.searchsorted(reference.times, times)
    between = np.flatnonzero((right > 0) & (right < len(reference.times)))
    if not len(between):
        raise ValueError('no reference samples overlap the estimates')
    keep = between[reference.times[right[between]] - reference.times[right[between] - 1] <= REFERENCE_GAP_SEC]
    if not len(keep):
        raise ValueError('no reference samples without gaps overlap the estimates')
    judged_t, judged_v = times[keep], values[keep]
    truth = np.interp(judged_t, reference.times, reference.values)
    error = judged_v - truth
    unbiased = np.abs(error - float(np.mean(error)))
    gaps = np.diff(times)
    related = len(judged_v) >= 2 and judged_v.std() > 0 and truth.std() > 0
    return {
        'count': int(len(judged_v)),
        'ubrmse': float(np.sqrt(np.mean(unbiased ** 2))),
        'rmse': float(np.sqrt(np.mean(error ** 2))),
        'bias': float(np.mean(error)),
        'median_ub': float(np.median(unbiased)),
        'p95_ub': float(np.percentile(unbiased, 95)),
        'corr': float(np.corrcoef(judged_v, truth)[0, 1]) if related else None,
        'hole_hours': float(gaps[gaps > HOLE_SEC].sum() / 3600.0),
        'best_lag_hours': best_lag_hours(judged_t, judged_v, reference),
    }


PRODUCT = Product(
    name='soil_moisture',
    quantity='volumetric soil moisture',
    site='a GNSS station',
    reference='in-situ soil moisture probe',
    reference_folder='reference/soil_moisture',
    baseline='gnssrefl-vwc',
    default_viewer=False,
    invsnr=False,
    output='',
    stream=STREAM,
    columns=(Column('nowcast ubRMSE', 'nowcast', 'ubrmse', 4), Column('nowcast RMSE', 'nowcast', 'rmse', 4),
             Column('bias', 'nowcast', 'bias', 4), Column('r', 'nowcast', 'corr', 3),
             Column('lagged ubRMSE', 'lagged', 'ubrmse', 4)),
    read_estimates=read_estimates,
    read_reference=read_reference,
    score=score,
    publishing=(
        'Publish any number of estimate timeseries, each under a name, in `soil_moisture_estimates.jsonl` '
        '(`kind: "soil_moisture_estimate"`). Each output is scored separately. Use `gnssrefl` '
        'signal codes for per-signal series (e.g. `"20"` for GPS L2C, `"5"` for GPS L5, '
        '`"205"` for Galileo E5a) and any custom name (e.g. `"combined"`) for fused outputs, '
        'via `data["signal"]` + `data["vwc"]` or `data["series"] = {"20": ..., "combined": ...}`.'),
)
