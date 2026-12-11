"""The products an engine can estimate, and judging a run of any of them against its reference.

A product is one module here. It says how its engines' estimates are read from a run directory, how its
reference is read, and what the error between them means; everything else is written once over those."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from . import soil_moisture, water_level
from .base import UNNAMED, Column, Estimates, Output, Product, Series, iso, parse_utc

PRODUCTS = {one.name: one for one in (water_level.PRODUCT, soil_moisture.PRODUCT)}
#: The product of an engine whose ``engine.json`` names none.


def get(name: str) -> Product:
    try:
        return PRODUCTS[name]
    except KeyError:
        raise ValueError(f"no product {name!r}: there is {', '.join(sorted(PRODUCTS))}") from None


def of_run(run_dir: str | Path) -> Product:
    """The product a run directory holds estimates of."""
    for product in PRODUCTS.values():
        if (Path(run_dir) / product.stream).is_file():
            return product
    raise ValueError(f'{run_dir} holds no estimates of any product')


def first_estimate(estimates: Estimates) -> float | None:
    """The instant of the first estimate a run published."""
    firsts = [float(output.nowcast.times.min()) for output in estimates.values() if len(output.nowcast.times)]
    return min(firsts) if firsts else None


def window(series: Series, reference: Series, start: float | None, stop: float | None) -> tuple[float, float]:
    """The part of a period that both a series and its reference reach."""
    start, stop = float('-inf') if start is None else start, float('inf') if stop is None else stop
    if not ((series.times >= start) & (series.times <= stop)).any():
        raise ValueError('no estimates inside the window')
    first = max(float(reference.times.min()), float(series.times.min()), start)
    last = min(float(reference.times.max()), float(series.times.max()), stop)
    if last <= first:
        raise ValueError('the reference does not reach the estimates inside the window')
    return first, last


def judge(product: Product, estimates: Estimates, reference: Series,
          start: float | None = None, stop: float | None = None) -> dict[str, Any]:
    """Each output's measures against the reference over a period: ``{output: {window_utc, nowcast, lagged}}``.

    An output that cannot be scored has an ``error`` in place of its measures."""
    if not estimates:
        raise ValueError('the run published no estimates')
    if not len(reference.times):
        raise ValueError('the reference has no samples')
    outputs: dict[str, Any] = {}
    for name, output in estimates.items():
        try:
            if not len(output.nowcast.times):
                raise ValueError('no nowcast estimates for output')
            first, last = window(output.nowcast, reference, start, stop)
            entry: dict[str, Any] = {'window_utc': [iso(first), iso(last)],
                                     'nowcast': product.score(output.nowcast, reference, first, last)}
            if len(output.lagged.times):
                entry['lagged'] = product.score(output.lagged, reference, first, last)
            outputs[name] = entry
        except (ValueError, KeyError) as error:
            outputs[name] = {'error': str(error)}
    return outputs


def judge_run(product: Product, run_dir: str | Path, reference: str | Path,
              start: float | None = None, stop: float | None = None) -> dict[str, Any]:
    """``judge`` for a run directory and a reference file."""
    return judge(product, product.read_estimates(Path(run_dir)), product.read_reference(Path(reference)), start, stop)
