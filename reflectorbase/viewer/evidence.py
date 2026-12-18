"""Read one station's live state off disk.

Nothing here starts, stops or asks a process anything.  ``stream2snr`` appends
rows to ``$REFL_CODE/<year>/snr/<station>/<station><doy>0.<yy>.snr66.rt`` and
the engine follows that file into a run directory, so the state of both is read
from those files.  A live session adds only what a file cannot say: each
process's state and its last stderr lines.
"""

from __future__ import annotations

import json
import threading
import time
from array import array
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy

from ..timebase import snr_time_utc
from . import fresnel

#: Columns of one ``.snr66`` row: satellite, elevation, azimuth, seconds of day,
#: elevation rate, then S6 S1 S2 S5 S7 S8.
SNR_COLUMNS = 11
SNR_SECONDS = 3
SNR_SATELLITE = 0
SNR_ELEVATION = 1
SNR_AZIMUTH = 2
SNR_ELEVATION_RATE = 4
#: Where the six signal columns start, so a row keeps the SNR it carries.
SNR_SIGNAL_FIRST = 5

#: The shortest span and the smallest azimuth change a trend is reported over.
AZIMUTH_TREND_MIN_SEC = 30.0
AZIMUTH_TREND_MIN_DEG = 0.02

#: Satellite numbers start above these offsets, one per constellation.
CONSTELLATIONS = ((300, 'BeiDou'), (200, 'Galileo'), (100, 'GLONASS'), (0, 'GPS'))

#: How much of a stream or a record file the tail reader takes.
TAIL_BYTES = 256 * 1024

#: More of the SNR file, so a satellite absent for minutes still has a row.
SNR_TAIL_BYTES = 1024 * 1024
#: How long the cache keeps a satellite's rows, and the most of a file it reads at first.
SNR_OCCURRENCE_SEC = 75 * 60
SNR_CACHE_BYTES = 100 * 1024 * 1024
#: The window the row rate is reported over.
RATE_WINDOW_SEC = 60.0

#: A stream with no row for this long has stopped.
STREAM_STALE_SEC = 120.0

#: An engine this far behind the stream that wrote an estimate this recently is reprocessing.
REPROCESSING_BEHIND_SEC = 1800.0
REPROCESSING_WRITTEN_SEC = 60.0

#: What ``stream2snr`` says on stderr when zero rows is not a dead process.
STREAM_SIGNS = (
    ('not writing', 'stream2snr is writing no rows because no real-time orbit covers now'),
    ('reconnecting in', 'stream2snr lost the caster and is reconnecting on its own'),
    ('already running', 'another stream2snr process holds this station, so this one left it alone'),
    ('this station is stopped', 'stream2snr has stopped the station because its caster refused it'),
)


# -- time ------------------------------------------------------------------

def now_utc() -> float:
    """The Unix UTC wall clock."""
    return time.time()


# -- the SNR stream --------------------------------------------------------

def stream_path(refl_code: Path, station: str, year: int, doy: int) -> Path:
    stem = f'{station.lower()}{doy:03d}0.{year % 100:02d}.snr66.rt'
    return Path(refl_code) / str(year) / 'snr' / station.lower() / stem


def today_utc(when: float | None = None) -> date:
    return datetime.fromtimestamp(when if when is not None else time.time(), timezone.utc).date()


def _tail(path: Path, size: int, limit: int = TAIL_BYTES) -> bytes:
    """The last whole lines of a file, never the partial one being written."""
    start = max(0, size - limit)
    with open(path, 'rb') as stream:
        stream.seek(start)
        block = stream.read()
    if start:
        cut = block.find(b'\n')
        block = b'' if cut < 0 else block[cut + 1:]
    end = block.rfind(b'\n')
    return b'' if end < 0 else block[:end]


def _rows(block: bytes) -> list[tuple[float, int, float, float, float, tuple[float, ...]]]:
    """Seconds of day, satellite, elevation, azimuth, elevation rate and the six
    signal columns of each whole row."""
    rows: list[tuple[float, int, float, float, float, tuple[float, ...]]] = []
    for line in block.split(b'\n'):
        fields = line.split()
        if len(fields) < SNR_COLUMNS:
            continue
        try:
            rows.append((float(fields[SNR_SECONDS]), int(float(fields[SNR_SATELLITE])),
                         float(fields[SNR_ELEVATION]), float(fields[SNR_AZIMUTH]),
                         float(fields[SNR_ELEVATION_RATE]),
                         tuple(float(one) for one in
                               fields[SNR_SIGNAL_FIRST:SNR_COLUMNS])))
        except ValueError:
            continue
    return rows


#: Numbers held per SNR row: seconds, satellite, elevation, azimuth, rate and the signals.
_SNR_WIDTH = 5 + SNR_COLUMNS - SNR_SIGNAL_FIRST


@dataclass
class _CachedSNR:
    identity: tuple[int, int]
    offset: int
    #: Each satellite's rows, flat and _SNR_WIDTH numbers apiece.
    rows: dict[int, array] = field(default_factory=dict)


class _SNRCache:
    """Keep each station's recent parsed SNR rows and ingest only appended bytes."""

    def __init__(self) -> None:
        self.entries: dict[Path, _CachedSNR] = {}
        self.lock = threading.RLock()

    def satellite(self, path: Path, satellite: int) \
            -> list[tuple[float, int, float, float, float, tuple[float, ...]]]:
        with self.lock:
            flat = self.ingest(path).rows.get(int(satellite))
            if flat is None:
                return []
            flat = flat.tolist()
        return [(flat[at], int(flat[at + 1]), flat[at + 2], flat[at + 3], flat[at + 4],
                 tuple(flat[at + 5:at + _SNR_WIDTH]))
                for at in range(0, len(flat), _SNR_WIDTH)]

    def ingest(self, path: Path) -> _CachedSNR:
        """The file's rows held so far, after reading what was appended since."""
        with self.lock:
            stat = path.stat()
            identity = (stat.st_dev, stat.st_ino)
            held = self.entries.get(path)
            if held is None or held.identity != identity or stat.st_size < held.offset:
                block = _tail(path, stat.st_size, SNR_CACHE_BYTES)
                held = _CachedSNR(identity, stat.st_size)
                self._append(held, _rows(block))
                self.entries[path] = held
                while len(self.entries) > 4:
                    del self.entries[next(iter(self.entries))]
            elif stat.st_size > held.offset:
                with path.open('rb') as stream:
                    stream.seek(held.offset)
                    block = stream.read(stat.st_size - held.offset)
                end = block.rfind(b'\n')
                if end >= 0:
                    self._append(held, _rows(block[:end]))
                    held.offset += end + 1
            return held

    @staticmethod
    def _append(held: _CachedSNR, rows: list[tuple[float, int, float, float, float,
                                                   tuple[float, ...]]]) -> None:
        for row in rows:
            flat = held.rows.get(row[1])
            if flat is None:
                flat = held.rows[row[1]] = array('d')
            flat.extend(row[:5])
            flat.extend(row[5])
        if not rows:
            return
        cutoff = rows[-1][0] - SNR_OCCURRENCE_SEC
        for satellite, flat in list(held.rows.items()):
            first = next((at for at in range(0, len(flat), _SNR_WIDTH) if flat[at] >= cutoff),
                         len(flat))
            if first:
                del flat[:first]
            if not flat:
                del held.rows[satellite]


SNR_CACHE = _SNRCache()


@lru_cache(maxsize=4)
def gps_signal_sets(year: int, doy: int) -> tuple[Any, Any]:
    """The GPS satellites transmitting L2C and L5 that day, or None for each when unknown."""
    try:
        from ..snr_columns import gps_l2c_l5_list
        l2c, l5 = gps_l2c_l5_list(int(year), int(doy))
        return frozenset(int(one) for one in l2c), frozenset(int(one) for one in l5)
    except Exception:
        return None, None


def signal_columns() -> tuple[Any, Any] | None:
    """The SNR column table and its resolver, or None without them."""
    try:
        from ..snr_columns import SNR_SIGNAL_COLUMNS, snr_column_to_frequency
    except Exception:
        return None
    return SNR_SIGNAL_COLUMNS, snr_column_to_frequency


def row_signals(satellite: int, values: tuple[float, ...],
                sets: tuple[Any, Any]) -> list[int]:
    """The frequency codes one row actually carries, a zero column carrying none."""
    table = signal_columns()
    if table is None:
        return []
    columns, resolve = table
    found: list[int] = []
    for column, snr in zip(columns, values):
        if not snr > 0:
            continue
        frequency = resolve(column, satellite, sets[0], sets[1])
        if frequency is not None:
            found.append(int(frequency))
    return sorted(found)


def azimuth_trend(earliest: tuple[float, float] | None,
                  newest: dict[str, Any]) -> int | None:
    """+1 where the azimuth is increasing over the tail, -1 falling, None if unclear."""
    if earliest is None:
        return None
    seconds, azimuth = earliest
    span = newest['sec_of_day'] - seconds
    if span < AZIMUTH_TREND_MIN_SEC:
        return None
    # the difference wrapped into (-180, 180], so a pass through north still reads
    moved = (newest['azimuth_deg'] - azimuth + 180.0) % 360.0 - 180.0
    if abs(moved) < AZIMUTH_TREND_MIN_DEG:
        return None
    return 1 if moved > 0 else -1


def azimuth_rate(earliest: tuple[float, float] | None,
                 newest: dict[str, Any]) -> float | None:
    """Degrees of azimuth per second over the tail, or None over too short a span."""
    if earliest is None:
        return None
    seconds, azimuth = earliest
    span = newest['sec_of_day'] - seconds
    if span < AZIMUTH_TREND_MIN_SEC:
        return None
    moved = (newest['azimuth_deg'] - azimuth + 180.0) % 360.0 - 180.0
    return moved / span


def constellation(satellite: int) -> str:
    for offset, name in CONSTELLATIONS:
        if satellite > offset:
            return name
    return 'unknown'


def stream_health(refl_code: Path, station: str, now: float) -> dict[str, Any]:
    """What the ``.rt`` file itself says: its last complete epoch, and its rate.

    The last row may belong to an epoch still being appended, so the last
    *closed* epoch is the last seconds-of-day a later row has moved past.
    """
    day = today_utc(now)
    expected = stream_path(refl_code, station, day.year, day.timetuple().tm_yday)
    chosen, rolled = expected, False
    if not expected.is_file():
        before = day - timedelta(days=1)
        earlier = stream_path(refl_code, station, before.year, before.timetuple().tm_yday)
        if earlier.is_file():
            chosen, rolled, day = earlier, True, before
    out: dict[str, Any] = {
        'path': str(chosen), 'expected_path': str(expected), 'rolled_over': rolled,
        'year': day.year, 'doy': day.timetuple().tm_yday, 'exists': chosen.is_file(),
        'size': 0, 'mtime': None, 'mtime_age_sec': None,
        'last_epoch_sec_of_day': None, 'last_row_sec_of_day': None, 'last_epoch': None,
        'lag_sec': None, 'rows_last_minute': 0, 'rows_per_sec': 0.0,
        'rate_window_sec': RATE_WINDOW_SEC, 'tail_span_sec': None,
        'tail_rows': 0, 'constellations': {}, 'satellites': {},
    }
    if not out['exists']:
        return out
    stat = chosen.stat()
    out['size'] = stat.st_size
    out['mtime'] = stat.st_mtime
    out['mtime_age_sec'] = max(0.0, time.time() - stat.st_mtime)
    rows = _rows(_tail(chosen, stat.st_size, SNR_TAIL_BYTES))
    out['tail_rows'] = len(rows)
    if not rows:
        return out
    last = rows[-1][0]
    closed = next((row[0] for row in reversed(rows) if row[0] != last), None)
    epoch = last if closed is None else closed
    out['last_row_sec_of_day'] = last
    out['last_epoch_sec_of_day'] = epoch
    out['last_epoch'] = snr_time_utc(day.year, day.timetuple().tm_yday, epoch)
    out['lag_sec'] = now - out['last_epoch']
    out['tail_span_sec'] = last - rows[0][0]
    # the minute before now, not before the last row, so a file nothing writes reports no rate
    recent = [row for row in rows
              if now - snr_time_utc(day.year, day.timetuple().tm_yday, row[0]) < RATE_WINDOW_SEC]
    out['rows_last_minute'] = len(recent)
    out['rows_per_sec'] = len(recent) / RATE_WINDOW_SEC
    seen: dict[str, int] = {}
    for _, satellite, _elevation, _azimuth, _rate, _signals in recent:
        name = constellation(satellite)
        seen[name] = seen.get(name, 0) + 1
    out['constellations'] = dict(sorted(seen.items()))
    # the newest row of each satellite
    latest: dict[int, dict[str, Any]] = {}
    first: dict[int, tuple[float, float]] = {}
    sets = gps_signal_sets(day.year, day.timetuple().tm_yday)
    for seconds, satellite, elevation, azimuth, rate, signals in rows:
        first.setdefault(satellite, (seconds, azimuth))
        latest[satellite] = {
            'sec_of_day': seconds,
            't': snr_time_utc(day.year, day.timetuple().tm_yday, seconds),
            'age_sec': now - snr_time_utc(day.year, day.timetuple().tm_yday, seconds),
            'elevation_deg': elevation, 'azimuth_deg': azimuth,
            'elevation_rate_deg_s': rate,
            'rising': None if rate == 0 else rate > 0,
            'snr': signals,
        }
    for satellite, entry in latest.items():
        entry['azimuth_trend'] = azimuth_trend(first.get(satellite), entry)
        entry['azimuth_rate_deg_s'] = azimuth_rate(first.get(satellite), entry)
        entry['signals'] = row_signals(satellite, entry.pop('snr'), sets)
    out['satellites'] = latest
    return out


def snr_file(refl_code: Path, station: str, now: float) -> tuple[Path, date] | None:
    """Today's SNR file, or yesterday's while today's has not been started."""
    day = today_utc(now)
    for one in (day, day - timedelta(days=1)):
        path = stream_path(refl_code, station, one.year, one.timetuple().tm_yday)
        if path.is_file():
            return path, one
    return None


def warm(refl_code: Path, station: str, now: float) -> None:
    """Read the station's new SNR rows, so a hover finds them in memory."""
    found = snr_file(refl_code, station, now)
    if found is not None:
        SNR_CACHE.ingest(found[0])


#: A pass is detrended by a polynomial of this degree in sin(elevation), once it has this many rows.
DETREND_DEGREE = 3
DETREND_POINTS = 20
#: The arcs of a track the hover lists.
RECENT_ARCS = 10
#: A satellite's rows this far apart belong to different passes.
PASS_GAP_SEC = 300.0


def _newest_pass(rows: list[tuple[float, float, float, float]]) -> list[tuple[float, float, float]]:
    """The rows of the pass the last row belongs to: no long gap, and rising or setting throughout."""
    kept: list[tuple[float, float, float]] = []
    for seconds, elevation, rate, value in reversed(rows):
        if kept and (kept[-1][0] - seconds > PASS_GAP_SEC or rate * rows[-1][2] < 0):
            break
        kept.append((seconds, elevation, value))
    kept.reverse()
    return kept


def recent_arcs(run, path_id: int, frequency: int) -> list[dict[str, Any]]:
    """The last arcs the engine wrote for one track signal, oldest first."""
    arcs = run.arcs
    found: list[dict[str, Any]] = []
    for index in range(len(arcs) - 1, -1, -1):
        if arcs.columns['path'][index] != path_id or arcs.columns['frequency'][index] != frequency:
            continue
        height = arcs.columns['rh'][index]
        strength = arcs.columns['peak_to_noise'][index]
        found.append({
            't': arcs.time[index],
            'accepted': arcs.columns['accepted'][index] > 0,
            'reason': run.reasons.values[int(arcs.columns['reason'][index])],
            'height_m': None if height != height else height,
            'peak_to_noise': None if strength != strength else strength,
        })
        if len(found) == RECENT_ARCS:
            break
    found.reverse()
    return found


def track_samples(refl_code: Path, station: str, satellite: int, frequency: int,
                  now: float, *, run=None, path_id: int | None = None) -> dict[str, Any]:
    """One band of one satellite's newest pass as detrended SNR against sin(elevation), oldest first."""
    settings = {} if run is None else run.metadata.get('config') or {}
    low = float(settings.get('min_elevation_deg', 5.0))
    high = float(settings.get('max_elevation_deg', 25.0))
    out: dict[str, Any] = {
        'satellite': int(satellite), 'frequency': int(frequency),
        'band': fresnel.signal_label(frequency), 'detrended': [],
        'span_sec': None, 'reason': None, 'detrend_reason': None,
        'elevation_band_deg': [low, high],
        'history': None,
    }
    if run is not None and path_id is not None:
        out['history'] = {'recent_arcs': recent_arcs(run, int(path_id), int(frequency))}
    found = snr_file(refl_code, station, now)
    if found is None:
        day = today_utc(now)
        out['reason'] = ('no SNR file at '
                         f'{stream_path(refl_code, station, day.year, day.timetuple().tm_yday)}')
        return out
    chosen, day = found
    table = signal_columns()
    if table is None:
        out['reason'] = 'no SNR column table'
        return out
    columns, resolve = table
    sets = gps_signal_sets(day.year, day.timetuple().tm_yday)
    index = next((position for position, column in enumerate(columns)
                  if resolve(column, satellite, sets[0], sets[1]) == int(frequency)), None)
    if index is None:
        out['reason'] = f"satellite {satellite} carries no column for {out['band']} in this file"
        return out
    rows = [(seconds, elevation, rate, values[index])
            for seconds, _one, elevation, _azimuth, rate, values in SNR_CACHE.satellite(chosen, satellite)
            if values[index] > 0 and low <= elevation <= high]
    passed = _newest_pass(rows)
    if not passed:
        out['reason'] = f"no recent row carries {out['band']} for satellite {satellite}"
        return out
    out['span_sec'] = passed[-1][0] - passed[0][0]
    if len(passed) < DETREND_POINTS:
        out['detrend_reason'] = 'this pass is too short to detrend yet'
        return out
    # detrended in volts, by a polynomial fitted to the pass itself
    sines = numpy.sin(numpy.radians([one[1] for one in passed]))
    volts = 10.0 ** (numpy.array([one[2] for one in passed]) / 20.0)
    trend = numpy.polyval(numpy.polyfit(sines, volts, DETREND_DEGREE), sines)
    out['detrended'] = [[round(float(sine), 5), round(float(value), 3)]
                        for sine, value in zip(sines, volts - trend)]
    return out


# -- the run ---------------------------------------------------------------

def last_records(path: Path, count: int = 1) -> list[dict[str, Any]]:
    """The last whole JSON lines of a stream, oldest first."""
    if not path.is_file():
        return []
    block = _tail(path, path.stat().st_size)
    found: list[dict[str, Any]] = []
    for line in reversed(block.split(b'\n')):
        if not line.strip():
            continue
        try:
            found.append(json.loads(line))
        except ValueError:
            break
        if len(found) >= count:
            break
    found.reverse()
    return found


def last_record(path: Path) -> dict[str, Any] | None:
    """The last whole JSON line of a stream, or None when there is not one yet."""
    found = last_records(path, 1)
    return found[-1] if found else None


def follower_counters(run) -> dict[str, Any]:
    """The engine's own count of the rows it read and kept, from the run's status."""
    for day in reversed(run.days):
        live = day.get('live')
        if live:
            read = live.get('rows_read') or 0
            dropped = live.get('rows_decimated') or 0
            return {**live, 'rows_kept': read - dropped}
    return {}


def run_health(run, now: float, stream: dict[str, Any],
               records: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """How far the engine has got, read from the run directory it writes."""
    config = run.metadata.get('config') or {}
    interval = float(config.get('output_interval_sec') or 120.0)
    tide = run.path / 'tide_estimates.jsonl'
    if records is None:
        records = last_records(tide, 1)
    record = records[-1] if records else None
    data = (record or {}).get('data') or {}
    seen = [table.time[-1] for table in (run.nowcast, run.gap) if len(table)]
    seen += [day['t'] for day in run.days[-1:]]
    cursor = max(seen, default=None)
    publish = run.nowcast.time[-1] if len(run.nowcast) else None
    out: dict[str, Any] = {
        'name': run.name, 'path': str(run.path), 'station': run.station,
        'span': list(run.span()), 'counts': run.counts(),
        'output_interval_sec': interval,
        'finished_at_utc': run.metadata.get('finished_at_utc'),
        'tide_mtime': tide.stat().st_mtime if tide.is_file() else None,
        'last_publish': publish,
        'publish_age_sec': None if publish is None else now - publish,
        'publish_intervals_late': None if publish is None else (now - publish) / interval,
        'cursor': cursor,
        'cursor_age_sec': None if cursor is None else now - cursor,
        'cursor_behind_stream_sec': (None if cursor is None or stream['last_epoch'] is None
                                     else stream['last_epoch'] - cursor),
        'last_kind': (record or {}).get('kind'),
        'last_reason': data.get('reason'),
        'follower': follower_counters(run),
    }
    out['tide_mtime_age_sec'] = (None if out['tide_mtime'] is None
                                 else max(0.0, time.time() - out['tide_mtime']))
    return out


# -- what the files say ----------------------------------------------------

def span_text(seconds: float | None) -> str:
    if seconds is None:
        return 'never'
    if seconds >= 86400:
        return f'{seconds / 86400:.1f} d'
    if seconds >= 3600:
        return f'{seconds / 3600:.1f} h'
    if seconds >= 60:
        return f'{seconds / 60:.0f} min'
    return f'{seconds:.0f} s'


def _sign(lines: list[str]) -> str | None:
    for line in reversed(lines):
        for needle, meaning in STREAM_SIGNS:
            if needle in line:
                return meaning
    return None


def diagnose(stream: dict[str, Any], run: dict[str, Any] | None,
             session: dict[str, Any], publishes: bool = True) -> list[dict[str, str]]:
    """Say what state the stream and the run are in, as notes for the page.

    The run is read as the default viewer's water level files; ``publishes`` is unset for an
    engine that writes other files, of which only its own viewer can speak."""
    notes: list[dict[str, str]] = []

    def say(level: str, text: str) -> None:
        notes.append({'level': level, 'text': text})

    children = session.get('children') or {}
    for key, child in children.items():
        if child.get('started') and not child.get('running'):
            tail = (child.get('stderr') or [''])[-1]
            say('bad', f'{key} exited {child.get("returncode")}: {tail}'.strip())
    stderr = (children.get('stream2snr') or {}).get('stderr') or []

    if not stream['exists']:
        say('bad', f'no SNR stream: {stream["path"]} has never been written')
    elif stream['size'] == 0 or stream['last_epoch'] is None:
        say('bad', 'the SNR file is there but holds no rows')
    elif stream['mtime_age_sec'] > STREAM_STALE_SEC:
        say('bad', f'no SNR rows for {span_text(stream["mtime_age_sec"])}; '
                   f'the last epoch is {span_text(stream["lag_sec"])} old')
        meaning = _sign(stderr)
        if meaning:
            say('bad', meaning)
        elif children.get('stream2snr', {}).get('running'):
            say('warn', 'stream2snr is alive and silent, so nothing says why the rows stopped')
    else:
        seen = ', '.join(stream['constellations']) or 'nothing'
        say('ok', f'{stream["rows_per_sec"]:.1f} SNR rows/s over the last minute, from {seen}')
        if stream['rolled_over']:
            say('warn', "the newest SNR file is yesterday's; the UTC day has rolled over")

    if not publishes:
        return notes
    if run is None:
        say('warn', 'no run directory for this station yet, so there is nothing to draw')
        return notes

    follower = run.get('follower') or {}
    read, kept = follower.get('rows_read'), follower.get('rows_kept')
    if read and kept == 0:
        say('bad', f'every one of {read} SNR rows was thinned away: the stream\'s cadence '
                   f'does not divide the {follower.get("decimate_sec", "chosen")} s interval')
    elif read and kept is not None and kept < read / 100:
        say('warn', f'only {kept} of {read} SNR rows survived thinning, which is fewer '
                    f'than the interval implies')
    if run['cursor'] is None:
        say('warn', f'{run["name"]} holds no records yet')
    behind = run['cursor_behind_stream_sec']
    written = run['tide_mtime_age_sec']
    # far behind the stream and still writing: the engine is working through earlier data
    reprocessing = (behind is not None and behind > REPROCESSING_BEHIND_SEC
                    and written is not None and written < REPROCESSING_WRITTEN_SEC)
    if reprocessing:
        say('warn', f'reprocessing earlier data: {span_text(behind)} left before the engine reaches the stream')
    elif behind is not None and behind > 2 * run['output_interval_sec']:
        say('warn', f'the engine is {span_text(behind)} behind the last SNR row')
    late = run['publish_intervals_late']
    if run['last_publish'] is None:
        say('warn', 'nothing has been published yet')
    elif late is not None and late > 2.5 and not reprocessing:
        say('bad', f'nothing published for {span_text(run["publish_age_sec"])}; '
                   f'the file was last written {span_text(run["tide_mtime_age_sec"])} ago')
    if run['last_kind'] == 'tide_estimate_unavailable':
        say('warn', f'no estimate: {run["last_reason"]}')
    return notes


def last_published(run) -> tuple[float, float] | None:
    """The newest published reflector height and the instant it was published."""
    heights = run.nowcast.columns['rh']
    for index in range(len(run.nowcast) - 1, -1, -1):
        if heights[index] == heights[index]:  # not NaN
            return run.nowcast.time[index], heights[index]
    return None


def health(refl_code: Path, station: str, run, session: dict[str, Any] | None,
           default_viewer: bool = True) -> dict[str, Any]:
    """Everything the live page shows about one station."""
    now = now_utc()
    stream = stream_health(Path(refl_code), station, now)
    records: list[dict[str, Any]] = []
    described = None
    if run is not None:
        records = last_records(run.path / 'tide_estimates.jsonl', fresnel.PUBLISH_SCAN)
        described = run_health(run, now, stream, records)
    supervised = session or {'state': 'idle'}
    config = {} if run is None else run.metadata.get('config', {})
    band = [config.get('min_elevation_deg', 5.0),
            config.get('max_elevation_deg', 25.0)]
    return {
        'schema_version': 1,
        'now': now,
        'station': station,
        'stream_stale_sec': STREAM_STALE_SEC,
        'stream': stream,
        'run': described,
        'session': supervised,
        'notes': diagnose(stream, described, supervised, publishes=default_viewer),
        'fresnel': fresnel.panel(
            Path(refl_code), station, None if run is None else run.path, records,
            stream['satellites'], now,
            epoch=stream['last_epoch'],
            output_interval_sec=(described or {}).get('output_interval_sec') or 120.0,
            last_published=None if run is None else last_published(run),
            visible_band=(float(band[0]), float(band[1]))),
    }
