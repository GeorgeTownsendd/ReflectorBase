"""Read an engine's run directory into the columns the viewer draws.

A run directory holds what an engine has published for one station: the
nowcast and the lagged estimates in ``tide_estimates.jsonl``, its arcs in
``arc_estimates.jsonl``, a row per day in ``status.jsonl`` and its settings in
``run_metadata.json``.

Every series is held column-oriented in ``array('d')`` and handed out as time
windows thinned to a point budget.  Every instant is unix seconds.  A run may
still be growing: each stream is read forward from a remembered byte offset,
whole lines only.
"""

from __future__ import annotations

import bisect
import csv
from array import array
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..runs import RunArtifacts

#: Version of the ``/api`` documents.
API_SCHEMA_VERSION = 1

NS = 1e9
#: How much of the run a live run started from is drawn ahead of it: the page's widest window.
LEAD_SEC = 2 * 86400.0
#: How far back from the end of that run's streams to read for that span.
LEAD_READ_BYTES = 16 * 1024 * 1024
#: The nowcast skipping longer than this is drawn as a span with nothing published.
SUPPORT_GAP_SEC = 900.0
#: Arcs are sparse, so a window keeps at least this many before thinning them.
ARC_POINTS = 4000
#: The publish interval assumed for a run whose settings name none.
DEFAULT_OUTPUT_INTERVAL_SEC = 120.0


class Legend:
    """Intern strings to small integers so a column stays numeric."""

    def __init__(self) -> None:
        self.values: list[str] = []
        self._index: dict[str, int] = {}

    def code(self, text: str | None) -> float:
        key = '' if text is None else str(text)
        found = self._index.get(key)
        if found is None:
            found = len(self.values)
            self._index[key] = found
            self.values.append(key)
        return float(found)


class Table:
    """Time-ordered columns of doubles, windowed and decimated on demand."""

    def __init__(self, *names: str) -> None:
        self.time = array('d')
        self.names = names
        self.columns = {name: array('d') for name in names}
        self._break_cache: dict[float, list[float]] = {}

    def append(self, when: float, **values: float) -> None:
        """Add a row at its place in time; arcs arrive as they close, not in order."""
        at = len(self.time) if not self.time or when >= self.time[-1] \
            else bisect.bisect_right(self.time, when)
        self.time.insert(at, when)
        for name, column in self.columns.items():
            value = values.get(name)
            column.insert(at, float('nan') if value is None else float(value))
        if self._break_cache:
            self._break_cache.clear()

    def __len__(self) -> int:
        return len(self.time)

    def span(self) -> tuple[float, float] | None:
        return (self.time[0], self.time[-1]) if self.time else None

    def slice(self, start: float, stop: float) -> tuple[int, int]:
        return bisect.bisect_left(self.time, start), bisect.bisect_right(self.time, stop)

    def window(self, start: float, stop: float, points: int, primary: str | None = None,
               break_sec: float | None = None) -> dict[str, Any]:
        """Return the rows between two instants, thinned to a point budget.

        Thinning keeps, per time bucket, the rows holding the smallest and the
        largest ``primary`` value, so an excursion survives at any zoom.  A row
        of nulls is inserted wherever the series itself skipped more than
        ``break_sec``, so a real hole stays a hole once the rows around it are
        thinned away.
        """
        low, high = self.slice(start, stop)
        rows: list[tuple[float, int | None]] = [(self.time[i], i)
                                                for i in self._thin(low, high, points, primary)]
        if break_sec:
            rows.extend((instant, None) for instant in self.breaks(break_sec)
                        if start <= instant <= stop)
            rows.sort()
        indices = [index for _, index in rows]
        return {
            't': [instant for instant, _ in rows],
            **{name: _clean(self.columns[name], indices) for name in self.names},
            'total': high - low,
            'shown': sum(index is not None for index in indices),
        }

    def breaks(self, break_sec: float) -> list[float]:
        """Return the midpoint of every skip longer than ``break_sec``."""
        cached = self._break_cache.get(break_sec)
        if cached is None:
            cached = [(self.time[i] + self.time[i + 1]) / 2
                      for i in range(len(self.time) - 1)
                      if self.time[i + 1] - self.time[i] > break_sec]
            self._break_cache[break_sec] = cached
        return cached

    def _thin(self, low: int, high: int, points: int, primary: str | None) -> list[int]:
        count = high - low
        if count <= points:
            return list(range(low, high))
        if primary is None or primary not in self.columns:
            step = count / points
            return [low + int(i * step) for i in range(points)]
        values = self.columns[primary]
        buckets = max(1, points // 2)
        keep: list[int] = []
        for bucket in range(buckets):
            first = low + (count * bucket) // buckets
            last = low + (count * (bucket + 1)) // buckets
            if last <= first:
                continue
            low_at = high_at = -1
            for index in range(first, last):
                value = values[index]
                if value != value:  # NaN
                    continue
                if low_at < 0 or value < values[low_at]:
                    low_at = index
                if high_at < 0 or value > values[high_at]:
                    high_at = index
            if low_at < 0:
                keep.append(first)
                continue
            keep.extend(sorted({low_at, high_at}))
        return keep


def _clean(column: array, indices: list[int | None]) -> list[float | None]:
    out: list[float | None] = []
    for index in indices:
        if index is None:
            out.append(None)
            continue
        value = column[index]
        out.append(None if value != value else value)
    return out


def load_gauge(path: Path) -> tuple[array, array]:
    """Return the gauge's instants and metres, sorted by time."""
    rows: list[tuple[float, float]] = []
    with open(path, 'rt', encoding='utf-8') as stream:
        for row in csv.DictReader(stream):
            try:
                value = float(row['value'])
            except (KeyError, TypeError, ValueError):
                continue
            stamp = row.get('timestamp')
            if not stamp:
                continue
            rows.append((_parse_utc(stamp.replace('Z', '+00:00')), value))
    rows.sort()
    times = array('d', (row[0] for row in rows))
    values = array('d', (row[1] for row in rows))
    return times, values


def _parse_utc(text: str) -> float:
    stamp = datetime.fromisoformat(text)
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp.timestamp()


def sample(times: array, values: array, when: float) -> float:
    """Linearly interpolate a sorted series, holding its end values."""
    if not times:
        return float('nan')
    index = bisect.bisect_left(times, when)
    if index <= 0:
        return values[0]
    if index >= len(times):
        return values[-1]
    left, right = times[index - 1], times[index]
    if right == left:
        return values[index]
    weight = (when - left) / (right - left)
    return values[index - 1] + weight * (values[index] - values[index - 1])


@dataclass
class Run:
    """One run directory, held column-oriented and followed as it grows."""

    path: Path
    gauge_path: Path | None = None
    metadata: dict[str, Any] = field(default_factory=dict)
    loaded: bool = False

    def __post_init__(self) -> None:
        self.artifacts = RunArtifacts(self.path)
        self.name = self.path.name
        self._read_metadata()
        self.reasons = Legend()
        self.nowcast = Table('rh')
        self.gap = Table('reason')
        self.lagged = Table('rh')
        self.arcs = Table('rh', 'accepted', 'reason', 'path', 'frequency', 'peak_to_noise')
        self.days: list[dict[str, Any]] = []
        self.lead_path: Path | None = None
        self._lead_pending = False

    # -- loading -----------------------------------------------------------

    def load(self) -> 'Run':
        if self.loaded:
            return self
        self.follow()
        self.loaded = True
        return self

    def set_lead(self, path: Path | None) -> None:
        """Draw the last two days of the run this one started from ahead of it."""
        if path is not None and path != self.lead_path:
            self.lead_path = Path(path)
            self._lead_pending = True

    def _load_lead(self) -> None:
        """Read only the end of the lead run's streams."""
        lead = RunArtifacts(self.lead_path)
        for stream in ('tide', 'arc'):
            path = self.lead_path / lead.STREAMS[stream]
            try:
                size = path.stat().st_size
            except OSError:
                continue
            start = max(0, size - LEAD_READ_BYTES)
            if start:
                with path.open('rb') as source:
                    source.seek(start)
                    newline = source.read(1 << 20).find(b'\n')
                start = start + newline + 1 if newline >= 0 else size
            lead.offsets[str(path)] = start
        tide = list(lead.records('tide'))
        if not tide:
            return
        since = tide[-1]['event_time_ns'] / NS - LEAD_SEC
        self._load_estimates(tide, since)
        self._load_arcs(lead.records('arc'), since)

    def follow(self) -> bool:
        """Read whatever the streams have grown by; True when anything arrived."""
        self._read_metadata()
        before = self.counts()
        if self._lead_pending:
            self._lead_pending = False
            self._load_lead()
        self._load_estimates()
        self._load_arcs()
        self._load_days()
        if before == self.counts():
            return False
        self.__dict__.pop('_offset', None)
        return True

    def counts(self) -> dict[str, int]:
        return {'nowcast': len(self.nowcast), 'unavailable': len(self.gap), 'lagged': len(self.lagged),
                'arcs': len(self.arcs), 'days': len(self.days)}

    def _read_metadata(self) -> None:
        try:
            self.metadata = self.artifacts.metadata()
        except (OSError, ValueError):  # not written yet
            pass
        self.station = str(self.metadata.get('station') or '')

    def _load_estimates(self, records: Any = None, since: float = float('-inf')) -> None:
        for record in self.artifacts.records('tide') if records is None else records:
            data = record['data']
            when = record['event_time_ns'] / NS
            if when < since:
                continue
            if record['kind'] == 'tide_estimate':
                for entry in data.get('lagged') or ():
                    self.lagged.append(float(entry[0]), rh=float(entry[1]))
                self.nowcast.append(when, rh=data.get('reflector_height_m'))
            elif record['kind'] == 'tide_estimate_unavailable':
                self.gap.append(when, reason=self.reasons.code(data.get('reason')))

    def _load_arcs(self, records: Any = None, since: float = float('-inf')) -> None:
        for record in self.artifacts.records('arc') if records is None else records:
            data = record['data']
            when = data.get('median_observation_time_ns') or record['event_time_ns']
            if when / NS < since:
                continue
            self.arcs.append(
                when / NS,
                rh=data.get('reflector_height_m'),
                accepted=1.0 if data.get('accepted') else 0.0,
                reason=self.reasons.code(data.get('reason')),
                path=data.get('path_id'),
                frequency=data.get('frequency'),
                peak_to_noise=data.get('peak_to_noise'),
            )

    def _load_days(self) -> None:
        for record in self.artifacts.records('status'):
            data = record['data']
            self.days.append({'t': record['event_time_ns'] / NS, 'live': data.get('live') or {}})

    # -- description -------------------------------------------------------

    def span(self) -> tuple[float, float]:
        spans = [table.span() for table in (self.nowcast, self.gap, self.lagged, self.arcs)]
        present = [item for item in spans if item]
        if not present:
            return (0.0, 0.0)
        return min(item[0] for item in present), max(item[1] for item in present)

    # -- windows -----------------------------------------------------------

    def break_sec(self) -> float:
        """Return the skip that breaks a published line: 2.5 publish intervals."""
        settings = self.metadata.get('config') or {}
        return float(settings.get('output_interval_sec') or DEFAULT_OUTPUT_INTERVAL_SEC) * 2.5

    def series(self, start: float, stop: float, points: int) -> dict[str, Any]:
        self.load()
        offset = self.offset()
        gap = self.break_sec()
        return {
            'schema_version': API_SCHEMA_VERSION,
            'window': [start, stop],
            'offset_m': offset,
            'break_sec': gap,
            'reasons': self.reasons.values,
            'nowcast': self.nowcast.window(start, stop, points, 'rh', gap),
            'lagged': self.lagged.window(start, stop, points, 'rh', gap),
            'unavailable': self.unavailable(start, stop),
            'arcs': self.arcs.window(start, stop, max(points, ARC_POINTS)),
            'gauge': self._gauge_window(start, stop, points),
        }

    def unavailable(self, start: float, stop: float) -> dict[str, Any]:
        """Return unavailability as spans, so shading survives any thinning."""
        low, high = self.gap.slice(start, stop)
        cadence = self.break_sec()
        spans: list[list[float]] = []
        reasons: list[int] = []
        for index in range(low, high):
            instant = self.gap.time[index]
            reason = int(self.gap.columns['reason'][index])
            if spans and instant - spans[-1][1] <= cadence and reasons[-1] == reason:
                spans[-1][1] = instant
            else:
                spans.append([instant, instant])
                reasons.append(reason)
        silence = int(self.reasons.code('no_publish'))
        publish_cadence = self.break_sec() / 2.5
        for index in range(1, len(self.nowcast)):
            previous = self.nowcast.time[index - 1]
            following = self.nowcast.time[index]
            if (following - previous > SUPPORT_GAP_SEC
                    and previous < stop and following > start):
                spans.append([
                    max(start, previous),
                    min(stop, following - publish_cadence),
                ])
                reasons.append(silence)
        ordered = sorted(zip(spans, reasons), key=lambda item: item[0])
        merged: list[tuple[list[float], int]] = []
        for span, reason in ordered:
            if merged and span[0] <= merged[-1][0][1] + publish_cadence:
                merged[-1][0][1] = max(merged[-1][0][1], span[1])
                if reason == silence:
                    merged[-1] = (merged[-1][0], silence)
            else:
                merged.append((list(span), reason))
        return {
            'spans': [item[0] for item in merged],
            'reason': [item[1] for item in merged],
            # the reason that means nothing was published at all
            'silence_reason': silence,
            'total': high - low + sum(reason == silence for reason in reasons),
            'shown': len(merged),
        }

    def _gauge_window(self, start: float, stop: float, points: int) -> dict[str, Any]:
        table = self._gauge_table()
        if table is None:
            return {'t': [], 'level': [], 'total': 0, 'shown': 0}
        return table.window(start, stop, points, 'level', self.break_sec() * 4)

    def _gauge_table(self) -> Table | None:
        """Hold the gauge in a table too, so it thins and breaks the same way."""
        if not hasattr(self, '_gauge_columns'):
            times, values = self.gauge()
            table = None
            if times:
                table = Table('level')
                table.time = times
                table.columns['level'] = values
            self._gauge_columns = table
        return self._gauge_columns

    def set_gauge(self, path: Path | None) -> None:
        """Read the gauge from ``path``, again if the file has grown since it was read."""
        stamp = None if path is None else path.stat().st_mtime_ns
        if path == self.gauge_path and stamp == getattr(self, '_gauge_stamp', None):
            return
        self.gauge_path = path
        self._gauge_stamp = stamp
        for name in ('_gauge', '_gauge_columns', '_offset'):
            self.__dict__.pop(name, None)

    def gauge(self) -> tuple[array, array]:
        if not hasattr(self, '_gauge'):
            self._gauge = load_gauge(self.gauge_path) if self.gauge_path else (array('d'), array('d'))
        return self._gauge

    def offset(self) -> float | None:
        """The one constant aligning the nowcast to the gauge, in metres.

        It is the median of gauge minus negated reflector height over the whole
        overlap, as ``reflectorbase score`` takes it, so zooming never realigns.
        """
        if hasattr(self, '_offset'):
            return self._offset
        times, values = self.gauge()
        self._offset = None
        if times and len(self.nowcast):
            errors = []
            for index in range(len(self.nowcast)):
                when = self.nowcast.time[index]
                if when < times[0] or when > times[-1]:
                    continue
                height = self.nowcast.columns['rh'][index]
                if height != height:
                    continue
                errors.append(sample(times, values, when) + height)
            if errors:
                errors.sort()
                self._offset = errors[len(errors) // 2]
        return self._offset
