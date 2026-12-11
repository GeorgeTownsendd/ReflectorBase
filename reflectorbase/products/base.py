"""What a product is: how its estimates and its reference are read, and how one is judged against the other."""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator, NamedTuple

import numpy as np


class Series(NamedTuple):
    """Values at instants in UTC Unix seconds."""
    times: np.ndarray
    values: np.ndarray
    #: For each value, 1 where the engine said its fit converged, 0 where not, and NaN where it did not say.
    converged: np.ndarray | None = None


class Output(NamedTuple):
    """One named series an engine publishes: each estimate as it was first published, and as it was made final."""
    nowcast: Series
    lagged: Series


#: Everything a run published, by output name.
Estimates = dict[str, Output]


class Column(NamedTuple):
    """One headline measure of a product, as a column of a results table."""
    header: str
    series: str
    measure: str
    places: int


@dataclass(frozen=True)
class Product:
    #: The name an ``engine.json`` and a suite give, such as ``water_level``.
    name: str
    #: What an engine turns rows into and where, in words: ``a water level`` at ``a coastal GNSS station``.
    quantity: str
    site: str
    #: What an estimate is judged against, in words, and the folder of such series under ``data/``.
    reference: str
    reference_folder: str
    #: The packaged engine others are compared with.
    baseline: str
    #: Whether ReflectorBase's default viewer presents the product; an engine of any other brings its own.
    default_viewer: bool
    #: Whether a station is given gnssrefl's ``invsnr`` input file beside its station file.
    invsnr: bool
    #: The name of the one series an engine publishes, or empty when an engine publishes several and names each.
    output: str
    #: The record stream its engines publish estimates in.
    stream: str
    #: The measures a results table shows.
    columns: tuple[Column, ...]
    read_estimates: Callable[[Path], Estimates]
    read_reference: Callable[[Path], Series]
    #: The measures of one series against the reference between two instants.
    score: Callable[[Series, Series, float, float], dict[str, Any]]
    #: What someone writing an engine of the product is told about publishing, beyond the engine contract.
    publishing: str = ''

    @property
    def stations(self) -> Path:
        """The list of stations an engine of the product can follow."""
        return Path(__file__).resolve().parent.parent / 'stations' / f'{self.name}.json'


def parse_utc(text: str) -> float:
    stamp = datetime.fromisoformat(text.strip().replace('Z', '+00:00'))
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def iso(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def read_csv(path: str | Path, *columns: str) -> Series:
    """A reference series from a CSV with a ``timestamp`` column, its value in the first of ``columns`` a row fills.

    Lines that start with ``#`` say where the series comes from and are passed over."""
    times: list[float] = []
    values: list[float] = []
    with open(path, 'rt', encoding='utf-8') as stream:
        for row in csv.DictReader(line for line in stream if line.strip() and not line.lstrip().startswith('#')):
            raw = next((row[name] for name in columns if row.get(name) not in (None, '')), None)
            try:
                value = float(raw)
            except (TypeError, ValueError):
                continue
            if value != value:
                continue
            times.append(parse_utc(row['timestamp']))
            values.append(value)
    order = np.argsort(times)
    return Series(np.asarray(times)[order], np.asarray(values)[order])


def records(path: Path, kind: str) -> Iterator[dict[str, Any]]:
    """The records of one kind in a record stream, in the order they were written."""
    if not path.is_file():
        return
    with path.open('rt', encoding='utf-8') as stream:
        for line in stream:
            if line.strip():
                record = json.loads(line)
                if record.get('kind') == kind:
                    yield record
