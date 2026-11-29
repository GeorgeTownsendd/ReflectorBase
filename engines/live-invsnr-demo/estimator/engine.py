"""live-invsnr-demo: a water level from the last hours of SNR, refitted at every publish.

The engine keeps no state.  At each publish it takes the SNR rows of the last
few hours that lie inside the station's elevation and azimuth limits, fits one
reflector height curve to them with ``inverse``, and publishes the curve's
value at that instant (the nowcast) and its value one lag earlier (the lagged
estimate).  The limits come from the station's gnssrefl ``invsnr`` input
file, the JSON that ``invsnr_input`` writes, read as ``invsnr`` reads it.

    estimator/engine.py live   <station> --output-dir <run>
    estimator/engine.py replay <station> <year> <doy> -doy_end <doy> --output-dir <run>
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import signal
import sys
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import inverse  # noqa: E402
from gnssrefl.gnss_frequencies import get_wavelength  # noqa: E402
from reflectorbase.runs import atomic_write_json, read_checkpoint  # noqa: E402
from reflectorbase.snr_columns import SNR_SIGNAL_COLUMNS, snr_column_to_frequency  # noqa: E402
from reflectorbase.timebase import gps_utc_offset, utc_midnight  # noqa: E402

NAME = 'live-invsnr-demo'
VERSION = '0.1.0'
CONSTELLATIONS = {0: 'G', 1: 'R', 2: 'E', 3: 'C'}
#: An arc with no row for this long has ended and is written to the arc stream.
ARC_CLOSED_SEC = inverse.ARC_GAP_SEC
#: A track counts as feeding the estimate while its newest row is this recent.
ACTIVE_SEC = 600.0
#: How much history a live run fits when it starts with none of its own.
BACKFILL_SEC = 24 * 3600.0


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


# -- SNR files ---------------------------------------------------------------

def day_of(when: float) -> date:
    return datetime.fromtimestamp(when, timezone.utc).date()


def day_file(refl_code: Path, station: str, day: date, live: bool) -> Path | None:
    """A day's SNR file: the stream's own while live, the archive's first otherwise."""
    doy = day.timetuple().tm_yday
    stem = Path(refl_code) / str(day.year) / 'snr' / station / f'{station}{doy:03d}0.{day.year % 100:02d}.snr66'
    order = ('.rt', '.rt.gz', '.gz', '') if live else ('.gz', '', '.rt.gz', '.rt')
    for suffix in order:
        path = Path(str(stem) + suffix)
        if path.is_file():
            return path
    return None


class Rows:
    """The recent SNR rows inside the station's limits, read forward from each day file."""

    COLUMNS = 5 + len(SNR_SIGNAL_COLUMNS)

    def __init__(self, refl_code: Path, settings: Settings, live: bool):
        self.refl_code, self.settings, self.live = Path(refl_code), settings, live
        self.offsets: dict[date, tuple[Path, int]] = {}
        self.table = np.empty((0, 1 + self.COLUMNS))
        self.rows_read = 0
        self.newest = float('-inf')

    def read(self, day: date) -> None:
        """Take whatever the day's file has gained since it was last read."""
        path = day_file(self.refl_code, self.settings.station, day, self.live)
        if path is None:
            return
        known_path, offset = self.offsets.get(day, (path, 0))
        if known_path != path:  # a finished day's file was gzipped under a new name
            if known_path.suffix != '.gz' and offset:
                self.offsets[day] = (path, -1)
                return
            offset = 0
        if offset < 0:
            return
        if path.suffix == '.gz':
            with gzip.open(path, 'rb') as source:
                block = source.read()
            consumed = -1
        else:
            with open(path, 'rb') as source:
                source.seek(offset)
                block = source.read()
            block = block[:block.rfind(b'\n') + 1]
            consumed = offset + len(block)
        self.offsets[day] = (path, consumed)
        self._take(block, day)

    def _take(self, block: bytes, day: date) -> None:
        settings = self.settings
        kept = []
        for line in block.split(b'\n'):
            fields = line.split()
            if len(fields) < 7 or fields[0].startswith(b'%'):
                continue
            self.rows_read += 1
            try:
                seconds = float(fields[3])
                elevation = float(fields[1])
            except ValueError:
                continue
            if int(seconds) % settings.decimate_sec:
                continue
            if not settings.min_elevation_deg <= elevation <= settings.max_elevation_deg:
                continue
            kept.append(fields[:self.COLUMNS] + [b'0'] * (self.COLUMNS - len(fields)))
        if not kept:
            return
        try:
            matrix = np.array(kept, dtype=float)
        except ValueError:
            return
        matrix = matrix[self.settings.in_azimuth(matrix[:, 2])]
        doy = day.timetuple().tm_yday
        when = utc_midnight(day.year, doy) + matrix[:, 3] - gps_utc_offset(day.year, doy)
        self.table = np.vstack([self.table, np.column_stack([when, matrix])])
        if len(when):
            self.newest = max(self.newest, float(when.max()))

    def window(self, start: float, stop: float) -> np.ndarray:
        when = self.table[:, 0]
        return self.table[(when > start) & (when <= stop)]

    def forget(self, before: float) -> None:
        self.table = self.table[self.table[:, 0] > before]


# -- the run directory -------------------------------------------------------

class Run:
    """The run directory: append-only record streams, the track list, metadata and a cursor."""

    def __init__(self, path: Path, settings: Settings, live: bool):
        self.path, self.settings, self.live = Path(path), settings, live
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / 'checkpoints').mkdir(exist_ok=True)
        self.streams = {name: open(self.path / f'{name}.jsonl', 'a', encoding='utf-8')
                        for name in ('tide_estimates', 'arc_estimates', 'status')}
        self.counts = {name: 0 for name in self.streams}
        self.started = time.time()
        self.cpu_started = time.process_time()
        self.first_day: date | None = None
        self.last_day: date | None = None
        self.tracks: dict[int, dict] = {}
        try:
            listed = json.loads((self.path / 'paths.json').read_text())['paths']
            self.tracks = {int(one['path_id']): one for one in listed}
        except (OSError, ValueError, KeyError, TypeError):
            pass
        self.cursor = float('-inf')
        self.arcs_written: set[tuple[int, int, int]] = set()
        try:
            state = read_checkpoint(self.path / 'checkpoint.json.gz')
            self.cursor = float(state['cursor']['event_time_ns']) / 1e9
            self.arcs_written = {tuple(one) for one in state.get('arcs_written', ())}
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
            'station': self.settings.station, 'live': self.live, 'debug': True,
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
                 'arcs_written': sorted(self.arcs_written)}
        atomic_write_json(self.path / 'checkpoint.json.gz', state)
        if daily is not None:
            atomic_write_json(self.path / 'checkpoints' / f'{daily.year}_{daily.timetuple().tm_yday:03d}.json.gz', state)

    def write_tracks(self) -> None:
        atomic_write_json(self.path / 'paths.json', {
            'station': self.settings.station,
            'paths': [self.tracks[key] for key in sorted(self.tracks)]})

    def close(self) -> None:
        for out in self.streams.values():
            out.close()


# -- the engine --------------------------------------------------------------

class Demo:
    def __init__(self, rows: Rows, run: Run, settings: Settings):
        self.rows, self.run, self.settings = rows, run, settings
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
        if covered >= settings.min_window_sec and when - float(table[-1, 0]) < 3 * settings.output_interval_sec:
            arcs = inverse.split_arcs(table[:, 0], table[:, 1], table[:, 2], table[:, 3], table[:, 6:],
                                      self._frequency, get_wavelength)
            fit = inverse.fit_window(arcs, when - settings.window_sec, when,
                                     knot_spacing=settings.knot_spacing_sec,
                                     min_height=settings.min_height_m, max_height=settings.max_height_m,
                                     min_peak_to_noise=settings.min_peak_to_noise)
            reason = 'too few usable arcs'
            self._write_arcs(arcs, when)
        elif covered >= settings.min_window_sec:
            reason = 'no recent SNR'
        eligible = self._eligible(table, when)
        if fit is None:
            self.run.record('tide_estimates', 'tide_estimate_unavailable', when, {
                'reason': reason, 'eligible_track_signals': eligible})
        else:
            used = fit.used
            active = sorted({(arc.satellite, arc.frequency) for arc in used
                             if when - float(arc.time[-1]) < ACTIVE_SEC})
            height = float(fit.height(when))
            behind = when - settings.lag_sec
            self.run.record('tide_estimates', 'tide_estimate', when, {
                'reflector_height_m': height,
                'reflector_height_rate_m_s': (height - float(fit.height(when - 60.0))) / 60.0,
                'lagged': [[behind, float(fit.height(behind))]],
                'converged': fit.converged, 'iterations': fit.iterations,
                'residual_rms': fit.residual_rms,
                'arc_count': len(fit.arcs), 'used_arc_count': len(used),
                'path_count': len({arc.satellite for arc in used}),
                'track_signal_count': len({(arc.satellite, arc.frequency) for arc in used}),
                'nowcast_path_count': len({one[0] for one in active}),
                'nowcast_track_signal_count': len(active),
                'nowcast_track_signals': [list(one) for one in active],
                'eligible_track_signals': eligible,
            })
        self.publishes += 1
        self.run.checkpoint(when)

    def _eligible(self, table: np.ndarray, when: float) -> list[list[int]]:
        """The (satellite, frequency) pairs inside the station's limits now, which feed once their arc is long enough."""
        recent = table[table[:, 0] > when - ACTIVE_SEC]
        found = set()
        for satellite in np.unique(recent[:, 1]).astype(int):
            rows = recent[recent[:, 1] == satellite]
            for column in range(len(SNR_SIGNAL_COLUMNS)):
                frequency = self._frequency(column, int(satellite))
                if frequency is not None and (rows[:, 6 + column] > 0).any():
                    found.add((int(satellite), int(frequency)))
        if self._list_tracks({one[0]: float(np.median(recent[recent[:, 1] == one[0], 3])) for one in found}):
            self.run.write_tracks()
        return [list(one) for one in sorted(found)]

    def _list_tracks(self, azimuths: dict[int, float]) -> bool:
        """Add each satellite not yet in the track list; True if any was added."""
        added = False
        for satellite, azimuth in azimuths.items():
            if satellite not in self.run.tracks:
                self.run.tracks[satellite] = {
                    'path_id': satellite, 'satellite': satellite,
                    'constellation': CONSTELLATIONS.get(satellite // 100, '?'),
                    'mean_azimuth_deg': azimuth, 'status': 'in limits', 'active': True,
                    'arc_count': 0}
                added = True
        return added

    def _write_arcs(self, arcs: list, when: float) -> None:
        """Write each arc once, when it has ended, and keep the list of tracks it belongs to."""
        changed = False
        for arc in arcs:
            changed = self._list_tracks({arc.satellite: arc.azimuth}) or changed
            last = float(arc.time[-1])
            key = (arc.satellite, arc.frequency, int(last))
            if when - last < ARC_CLOSED_SEC or key in self.run.arcs_written:
                continue
            self.run.arcs_written.add(key)
            self.run.record('arc_estimates', 'arc_estimate', last, {
                'path_id': arc.satellite, 'satellite': arc.satellite, 'frequency': arc.frequency,
                'median_observation_time_ns': int(arc.mid_time * 1e9),
                'reflector_height_m': arc.height, 'peak_to_noise': arc.peak_to_noise,
                'amplitude': arc.amplitude, 'sample_count': len(arc.time),
                'elevation_span_deg': arc.elevation_span, 'azimuth_deg': arc.azimuth,
                'accepted': bool(arc.used), 'reason': arc.reason or 'not fitted'})
            self.run.tracks[arc.satellite]['arc_count'] += 1
        horizon = when - 2 * self.settings.window_sec
        self.run.arcs_written = {one for one in self.run.arcs_written if one[2] > horizon}
        if changed:
            self.run.write_tracks()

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

    def close_day(self, day: date, live_counters: dict | None = None) -> None:
        end = utc_midnight(day.year, day.timetuple().tm_yday) + 86400.0
        self.run.record('status', 'replay_status', end, {
            'year': day.year, 'day_of_year': day.timetuple().tm_yday,
            'processed_epochs': self.rows.rows_read - self.day_rows,
            'cpu_sec': time.process_time() - self.run.cpu_started,
            'track_signals': len(self.run.tracks), 'live': live_counters or {}})
        self.day_rows = self.rows.rows_read
        self.run.checkpoint(self.run.cursor, daily=day)


def _log(text: str) -> None:
    print(f'{datetime.now(timezone.utc):%H:%M:%S} {text}', file=sys.stderr, flush=True)


def replay(args: argparse.Namespace, refl_code: Path, settings: Settings) -> int:
    first = date(args.year, 1, 1) + timedelta(days=args.doy_start - 1)
    year_end = args.year_end or args.year
    last = date(year_end, 1, 1) + timedelta(days=(args.doy_end or args.doy_start) - 1)
    rows = Rows(refl_code, settings, live=False)
    run = Run(args.output_dir, settings, live=False)
    demo = Demo(rows, run, settings)
    run.first_day = run.first_day or first
    reached = max(run.cursor, utc_midnight(first.year, first.timetuple().tm_yday))
    day = max(first, day_of(reached))
    while day <= last:
        if day_file(refl_code, settings.station, day, live=False) is None and not args.allow_missing:
            _log(f'no SNR file for {day}')
            return 2
        rows.read(day)
        run.last_day = day
        run.metadata()
        end = utc_midnight(day.year, day.timetuple().tm_yday) + 86400.0
        reached = demo.advance(reached, min(end, max(rows.newest, reached)) if day == last else end)
        reached = max(reached, end if day < last else reached)
        demo.close_day(day)
        _log(f'{day} done, {demo.publishes} publishes')
        day += timedelta(days=1)
    run.metadata(finished=True)
    run.close()
    return 0


def live(args: argparse.Namespace, refl_code: Path, settings: Settings) -> int:
    rows = Rows(refl_code, settings, live=True)
    run = Run(args.output_dir, settings, live=True)
    demo = Demo(rows, run, settings)
    stopping = []
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, lambda *_: stopping.append(True))
    today = day_of(time.time())
    for back in range(int(np.ceil((BACKFILL_SEC + settings.window_sec) / 86400.0)), -1, -1):
        rows.read(today - timedelta(days=back))
    newest = rows.newest if np.isfinite(rows.newest) else time.time()
    reached = max(run.cursor, newest - BACKFILL_SEC)
    run.first_day = run.first_day or day_of(reached)
    run.last_day = day_of(newest)
    run.metadata()
    _log(f'{NAME} on {settings.station}: limits from {settings.source}, fitting from '
         f'{datetime.fromtimestamp(reached, timezone.utc):%Y-%m-%d %H:%M} UTC')
    started = time.monotonic()
    current = day_of(reached)
    while not stopping:
        today = day_of(time.time())
        rows.read(today - timedelta(days=1))
        rows.read(today)
        rows.read(today + timedelta(days=1))
        if np.isfinite(rows.newest):
            reached = demo.advance(reached, rows.newest)
            while current < day_of(reached):
                run.last_day = current + timedelta(days=1)
                demo.close_day(current, {'rows_read': rows.rows_read, 'decimate_sec': settings.decimate_sec})
                current += timedelta(days=1)
                run.metadata()
        if args.max_runtime_sec and time.monotonic() - started > args.max_runtime_sec:
            break
        time.sleep(args.poll_sec)
    run.metadata(finished=True)
    run.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    modes = parser.add_subparsers(dest='mode', required=True)
    for name in ('live', 'replay'):
        mode = modes.add_parser(name)
        mode.add_argument('station')
        if name == 'replay':
            mode.add_argument('year', type=int)
            mode.add_argument('doy_start', type=int)
            mode.add_argument('-doy_end', '--doy-end', type=int)
            mode.add_argument('-year_end', '--year-end', type=int)
            mode.add_argument('--allow-missing', action='store_true')
            mode.add_argument('--resume', action='store_true')
            mode.add_argument('--latitude', type=float)
            mode.add_argument('--longitude', type=float)
        else:
            mode.add_argument('--resume-from', type=Path)
            mode.add_argument('--poll-sec', type=float, default=5.0)
            mode.add_argument('--max-runtime-sec', type=float)
        mode.add_argument('--output-dir', type=Path, required=True)
        mode.add_argument('--decimate-sec', type=int)
        mode.add_argument('--debug', action=argparse.BooleanOptionalAction, default=True)
    args = parser.parse_args(argv)
    refl_code = Path(os.environ['REFL_CODE'])
    settings = Settings.load(refl_code, args.station.lower())
    if args.decimate_sec:
        settings.decimate_sec = args.decimate_sec
    return (live if args.mode == 'live' else replay)(args, refl_code, settings)


if __name__ == '__main__':
    sys.exit(main())
