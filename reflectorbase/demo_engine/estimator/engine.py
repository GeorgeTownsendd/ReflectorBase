"""live-invsnr-demo: a water level from the last hours of SNR, refitted at every publish.

The engine reads its station's SNR rows from standard input, as ReflectorBase
feeds them.  At each publish it takes the rows of the last few hours that lie
inside the station's elevation and azimuth limits, cuts them into arcs with
gnssrefl's ``extract_arcs``, fits one reflector height
curve to them with ``inverse``, and publishes the curve's value at that instant
(the nowcast) and its value one lag earlier (the lagged estimate).  It keeps
nothing between publishes but those rows.  The limits come from the station's
gnssrefl ``invsnr`` input file, the JSON that ``invsnr_input`` writes, read as
``invsnr`` reads it.

    estimator/engine.py <station> --output-dir <run>
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import inverse  # noqa: E402
from gnssrefl.extract_arcs import GAP_TIME_LIMIT as ARC_GAP_SEC  # noqa: E402
from tracks import Tracks  # noqa: E402
from reflectorbase.runs import atomic_write_json, read_checkpoint  # noqa: E402
from reflectorbase.snr_columns import SNR_SIGNAL_COLUMNS, snr_column_to_frequency  # noqa: E402
from reflectorbase.timebase import utc_midnight  # noqa: E402

NAME = 'live-invsnr-demo'
VERSION = '0.2.0'
#: An arc with no row for this long has ended and is written to the arc stream.
ARC_CLOSED_SEC = float(ARC_GAP_SEC)
#: A track counts as feeding the estimate while its newest row is this recent.
ACTIVE_SEC = 600.0

@dataclass
class Settings:
    """What the fit is given: the station's invsnr input file and the window."""

    station: str
    min_height_m: float = 1.0
    max_height_m: float = 8.0
    min_elevation_deg: float = 5.0
    max_elevation_deg: float = 25.0
    min_azimuth_deg: float = 0.0
    max_azimuth_deg: float = 360.0
    min_peak_to_noise: float = 3.0
    knot_spacing_sec: float = 3 * 3600.0
    window_sec: float = 9 * 3600.0
    min_window_sec: float = 3 * 3600.0
    output_interval_sec: float = 300.0
    lag_sec: float = 3600.0
    decimate_sec: int = 30
    source: str = 'defaults'

    @classmethod
    def load(cls, refl_code: Path, station: str) -> 'Settings':
        settings = cls(station)
        folder = Path(refl_code) / 'input'
        # where invsnr_input writes the file, then the two places invsnr reads it from
        places = [folder / station / 'inv' / f'{station}.inv.json',
                  folder / station / f'{station}.inv.json', folder / f'{station}.inv.json']
        path = next((one for one in places if one.is_file()), None)
        if path is None:
            raise SystemExit(f'{NAME} needs the invsnr input file of {station} and found none at {places[0]}: '
                             'make it with gnssrefl invsnr_input giving the azimuths that look over water '
                             '(see docs/engines/live-invsnr-demo.md)')
        document = json.loads(path.read_text())
        settings.source = str(path)
        for key, low, high in (('rhlims', 'min_height_m', 'max_height_m'),
                               ('elvlims', 'min_elevation_deg', 'max_elevation_deg'),
                               ('azilims', 'min_azimuth_deg', 'max_azimuth_deg')):
            if document.get(key):
                setattr(settings, low, float(document[key][0]))
                setattr(settings, high, float(document[key][1]))
        if document.get('pktnlim'):
            settings.min_peak_to_noise = float(document['pktnlim'])
        if document.get('knot_space'):
            settings.knot_spacing_sec = float(document['knot_space']) * 3600.0
        return settings

    def in_azimuth(self, azimuth: np.ndarray) -> np.ndarray:
        """Inside the azimuth limits, which run through north when the first is the larger."""
        low, high = self.min_azimuth_deg % 360.0, self.max_azimuth_deg
        if high - self.min_azimuth_deg >= 360.0:
            return np.ones(len(azimuth), dtype=bool)
        high %= 360.0
        azimuth = azimuth % 360.0
        if low <= high:
            return (azimuth >= low) & (azimuth <= high)
        return (azimuth >= low) | (azimuth <= high)


# -- the rows ----------------------------------------------------------------

def day_of(when: float) -> date:
    return datetime.fromtimestamp(when, timezone.utc).date()


class Rows:
    """The recent rows inside the station's limits, thinned to one epoch per interval."""

    #: time, satellite, elevation, azimuth, elevation rate and the signal columns
    WIDTH = 5 + len(SNR_SIGNAL_COLUMNS)

    def __init__(self, settings: Settings):
        self.settings = settings
        self.table = np.empty((0, self.WIDTH))
        self.fresh: list[list[float]] = []
        self.rows_read = 0
        self.rows_kept = 0
        self.newest = float('-inf')
        self.first = float('inf')
        #: The epoch being kept and the interval it is in.
        self.epoch = float('-inf')
        self.interval = -1

    def take(self, fields: list[str]) -> float:
        """Take one stream row and return its time; rows outside the limits or between kept epochs are dropped."""
        when = float(fields[0])
        self.rows_read += 1
        self.newest = max(self.newest, when)
        self.first = min(self.first, when)
        if when != self.epoch:
            interval = int(when // self.settings.decimate_sec)
            if interval == self.interval:
                return when
            self.epoch, self.interval = when, interval
        elevation = float(fields[2])
        if not self.settings.min_elevation_deg <= elevation <= self.settings.max_elevation_deg:
            return when
        row = [float(one) for one in fields[:self.WIDTH]]
        if self.settings.in_azimuth(np.array([row[3]]))[0]:
            self.fresh.append(row)
            self.rows_kept += 1
        return when

    def window(self, start: float, stop: float) -> np.ndarray:
        if self.fresh:
            self.table = np.vstack([self.table, np.array(self.fresh)])
            self.fresh = []
        when = self.table[:, 0]
        return self.table[(when > start) & (when <= stop)]

    def forget(self, before: float) -> None:
        self.table = self.table[self.table[:, 0] > before]


# -- the run directory -------------------------------------------------------

class Run:
    """The run directory: append-only record streams, the track list, metadata and a cursor."""

    def __init__(self, path: Path, settings: Settings):
        self.path, self.settings = Path(path), settings
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / 'checkpoints').mkdir(exist_ok=True)
        self.streams = {name: open(self.path / f'{name}.jsonl', 'a', encoding='utf-8')
                        for name in ('tide_estimates', 'arc_estimates', 'status')}
        self.counts = {name: 0 for name in self.streams}
        self.started = time.time()
        self.cpu_started = time.process_time()
        self.first_day: date | None = None
        self.last_day: date | None = None
        self.tracks = Tracks()
        try:
            self.tracks = Tracks(json.loads((self.path / 'paths.json').read_text())['paths'])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.cursor = float('-inf')
        #: The end of the newest arc written for each satellite and signal.
        self.arcs_written: dict[tuple[int, int], float] = {}
        try:
            state = read_checkpoint(self.path / 'checkpoint.json.gz')
            self.cursor = float(state['cursor']['event_time_ns']) / 1e9
            self.arcs_written = {(int(sat), int(freq)): float(end) for sat, freq, end in state.get('arcs_written', ())}
            previous = json.loads((self.path / 'run_metadata.json').read_text())
            self.first_day = date(previous['start_day'][0], 1, 1) + timedelta(days=previous['start_day'][1] - 1)
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def record(self, stream: str, kind: str, when: float, data: dict) -> None:
        self.counts[stream] += 1
        line = {'data': data, 'event_time_ns': int(round(when * 1e9)), 'kind': kind,
                'record_id': f'{NAME}:{self.settings.station}:{int(when)}:{kind}:{self.counts[stream]}',
                'schema_version': 1}
        out = self.streams[stream]
        out.write(json.dumps(line, sort_keys=True, separators=(',', ':')) + '\n')
        out.flush()

    def metadata(self, finished: bool = False) -> None:
        def pair(day: date | None):
            return None if day is None else [day.year, day.timetuple().tm_yday]
        atomic_write_json(self.path / 'run_metadata.json', {
            'engine': {'name': NAME, 'version': VERSION,
                       'title': 'live-invsnr-demo'},
            'station': self.settings.station, 'debug': True,
            'start_day': pair(self.first_day), 'end_day': pair(self.last_day),
            'config': {**asdict(self.settings), 'inverse_min_paths': 3},
            'decimate': self.settings.decimate_sec,
            'cpu_sec': time.process_time() - self.cpu_started,
            'wall_clock_sec': time.time() - self.started,
            'finished_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds') if finished else None,
        })

    def checkpoint(self, when: float, daily: date | None = None) -> None:
        self.cursor = when
        state = {'cursor': {'event_time_ns': int(round(when * 1e9))}, 'engine': NAME,
                 'arcs_written': sorted([*key, end] for key, end in self.arcs_written.items())}
        atomic_write_json(self.path / 'checkpoint.json.gz', state)
        if daily is not None:
            atomic_write_json(self.path / 'checkpoints' / f'{daily.year}_{daily.timetuple().tm_yday:03d}.json.gz', state)

    def write_tracks(self) -> None:
        """Write the track list if it has changed."""
        if self.tracks.changed:
            atomic_write_json(self.path / 'paths.json', {
                'station': self.settings.station,
                'paths': [self.tracks.listed[key] for key in sorted(self.tracks.listed)]})
            self.tracks.changed = False

    def close(self) -> None:
        for out in self.streams.values():
            out.close()


# -- the engine --------------------------------------------------------------

class Demo:
    def __init__(self, rows: Rows, run: Run, settings: Settings):
        self.rows, self.run, self.settings = rows, run, settings
        #: Each arc's spectral scan, kept so an unchanged arc is not scanned at every publish.
        self.scans: dict[tuple, tuple[float, float, float]] = {}
        self.day_rows = 0
        self.publishes = 0

    @staticmethod
    def _frequency(column: int, satellite: int) -> int | None:
        return snr_column_to_frequency(SNR_SIGNAL_COLUMNS[column], satellite)

    def publish(self, when: float) -> None:
        """Fit the window that ends at ``when`` and write what it gives."""
        settings = self.settings
        table = self.rows.window(when - settings.window_sec, when)
        covered = 0.0 if not len(table) else when - float(table[0, 0])
        fit = None
        reason = 'collecting SNR'
        arcs = inverse.split_arcs(table, settings.min_elevation_deg, settings.max_elevation_deg)
        # an arc cut short by the start of the window does not begin where its track does
        whole_after = max(when - settings.window_sec, self.rows.first) + ARC_GAP_SEC
        for arc in arcs:
            arc.track = self.run.tracks.find(arc.satellite, arc.rising, arc.start_azimuth,
                                             add=float(arc.time[0]) > whole_after)
        if covered >= settings.min_window_sec and when - float(table[-1, 0]) < 3 * settings.output_interval_sec:
            fit = inverse.fit_window(arcs, when - settings.window_sec, when,
                                     knot_spacing=settings.knot_spacing_sec,
                                     min_height=settings.min_height_m, max_height=settings.max_height_m,
                                     min_peak_to_noise=settings.min_peak_to_noise, seen=self.scans)
            oldest = when - 2 * settings.window_sec
            self.scans = {key: scan for key, scan in self.scans.items() if key[4] > oldest}
            reason = 'too few usable arcs'
            self._write_arcs(arcs, when)
        elif covered >= settings.min_window_sec:
            reason = 'no recent SNR'
        eligible = self._eligible(table, arcs, when)
        self.run.write_tracks()
        if fit is None:
            self.run.record('tide_estimates', 'tide_estimate_unavailable', when, {
                'reason': reason, 'eligible_track_signals': eligible})
        else:
            used = fit.used
            active = sorted({(arc.track, arc.frequency) for arc in used
                             if arc.track is not None and when - float(arc.time[-1]) < ACTIVE_SEC})
            height = float(fit.height(when))
            behind = when - settings.lag_sec
            self.run.record('tide_estimates', 'tide_estimate', when, {
                'reflector_height_m': height,
                'reflector_height_rate_m_s': (height - float(fit.height(when - 60.0))) / 60.0,
                'lagged': [[behind, float(fit.height(behind))]],
                'converged': fit.converged, 'iterations': fit.iterations,
                'residual_rms': fit.residual_rms,
                'arc_count': len(fit.arcs), 'used_arc_count': len(used),
                'path_count': len({arc.track for arc in used}),
                'track_signal_count': len({(arc.track, arc.frequency) for arc in used}),
                'nowcast_path_count': len({one[0] for one in active}),
                'nowcast_track_signal_count': len(active),
                'nowcast_track_signals': [list(one) for one in active],
                'eligible_track_signals': eligible,
            })
        self.publishes += 1
        self.run.checkpoint(when)

    def _eligible(self, table: np.ndarray, arcs: list, when: float) -> list[list[int]]:
        """The (track, frequency) pairs inside the station's limits now, which feed once their arc is long enough."""
        recent = table[table[:, 0] > when - ACTIVE_SEC]
        underway = {arc.satellite: arc.track for arc in arcs if when - float(arc.time[-1]) < ACTIVE_SEC}
        found = set()
        for satellite in np.unique(recent[:, 1]).astype(int):
            rows = recent[recent[:, 1] == satellite]
            track = underway.get(satellite)
            if track is None:
                # a pass too short to be an arc yet: it began where its direction or its rows last broke
                rising = rows[-1, 4] > 0
                breaks = np.flatnonzero((np.diff(rows[:, 0]) > ARC_GAP_SEC)
                                        | ((rows[1:, 4] > 0) != rising))
                first = rows[breaks[-1] + 1 if len(breaks) else 0]
                track = self.run.tracks.find(int(satellite), bool(rising), float(first[3]),
                                             add=first[0] > self.rows.first + ARC_GAP_SEC)
            if track is None:
                continue
            for column in range(len(SNR_SIGNAL_COLUMNS)):
                frequency = self._frequency(column, int(satellite))
                if frequency is not None and (rows[:, 5 + column] > 0).any():
                    found.add((track, int(frequency)))
        return [list(one) for one in sorted(found)]

    def _write_arcs(self, arcs: list, when: float) -> None:
        """Write each arc once, when it has ended."""
        for arc in sorted(arcs, key=lambda one: one.time[-1]):
            last = float(arc.time[-1])
            key = (arc.satellite, arc.frequency)
            # a later pass can move an ended arc's last row, so an arc is new only if it ends after the last written
            if arc.track is None or when - last < ARC_CLOSED_SEC \
                    or last <= self.run.arcs_written.get(key, float('-inf')) + ARC_CLOSED_SEC:
                continue
            self.run.arcs_written[key] = last
            self.run.record('arc_estimates', 'arc_estimate', last, {
                'path_id': arc.track, 'satellite': arc.satellite, 'frequency': arc.frequency,
                'median_observation_time_ns': int(arc.mid_time * 1e9),
                'reflector_height_m': arc.height, 'peak_to_noise': arc.peak_to_noise,
                'amplitude': arc.amplitude, 'sample_count': len(arc.time),
                'elevation_span_deg': arc.elevation_span, 'azimuth_deg': arc.azimuth,
                'accepted': bool(arc.used), 'reason': arc.reason or 'not fitted'})
            track = self.run.tracks.listed[arc.track]
            track['arc_count'] += 1
            track['mean_azimuth_deg'] = arc.azimuth
            self.run.tracks.changed = True

    def advance(self, start: float, stop: float) -> float:
        """Publish at every output instant after ``start`` up to ``stop``; return the last."""
        step = self.settings.output_interval_sec
        when = (np.floor(start / step) + 1) * step
        last = start
        while when <= stop:
            self.publish(float(when))
            last = float(when)
            when += step
        self.rows.forget(last - self.settings.window_sec - step)
        return last

    def close_day(self, day: date) -> None:
        end = utc_midnight(day.year, day.timetuple().tm_yday) + 86400.0
        self.run.record('status', 'replay_status', end, {
            'year': day.year, 'day_of_year': day.timetuple().tm_yday,
            'processed_epochs': self.rows.rows_read - self.day_rows,
            'cpu_sec': time.process_time() - self.run.cpu_started,
            'track_signals': len(self.run.tracks.listed),
            'live': {'rows_read': self.rows.rows_read,
                     'rows_decimated': self.rows.rows_read - self.rows.rows_kept,
                     'decimate_sec': self.settings.decimate_sec}})
        self.day_rows = self.rows.rows_read
        self.run.checkpoint(self.run.cursor, daily=day)


def _log(text: str) -> None:
    print(f'{datetime.now(timezone.utc):%H:%M:%S} {text}', file=sys.stderr, flush=True)


def run(args: argparse.Namespace, settings: Settings) -> int:
    """Read stream lines from standard input until it ends, publishing as time passes."""
    rows = Rows(settings)
    out = Run(args.output_dir, settings)
    demo = Demo(rows, out, settings)
    step = settings.output_interval_sec
    #: The last instant published; nothing at or before it is published again.
    reached = out.cursor
    current: date | None = None
    _log(f'{NAME} on {settings.station}: limits from {settings.source}')

    def advance(until: float) -> None:
        nonlocal reached, current
        if reached == float('-inf'):
            if not np.isfinite(rows.first):
                return
            # with no run to continue, the first publish has a whole window behind it
            reached = rows.first + settings.window_sec - step
            out.first_day = out.first_day or day_of(reached)
        reached = demo.advance(reached, until)
        if current is None:
            current = day_of(reached)
            out.last_day = current
            out.metadata()
        while current < day_of(reached):
            demo.close_day(current)
            current += timedelta(days=1)
            out.last_day = current
            out.metadata()

    for line in sys.stdin:
        fields = line.split()
        if not fields:
            continue
        if fields[0] == 'time':
            # no rows are arriving: publish that there is no estimate
            if float(fields[1]) - rows.newest > 3 * step:
                advance(float(fields[1]))
            continue
        try:
            when = rows.take(fields)
        except (ValueError, IndexError):
            continue
        if reached == float('-inf') or when >= (np.floor(reached / step) + 1) * step:
            advance(when)
    out.metadata(finished=True)
    out.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('station')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--resume-from', type=Path,
                        help='accepted and unused: the engine keeps its cursor in its own run directory')
    args = parser.parse_args(argv)
    settings = Settings.load(Path(os.environ['REFL_CODE']), args.station.lower())
    return run(args, settings)


if __name__ == '__main__':
    sys.exit(main())
