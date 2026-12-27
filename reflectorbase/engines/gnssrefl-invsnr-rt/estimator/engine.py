"""ReflectorBase adapter for ``gnssrefl.invsnr_rt``.

Reads ReflectorBase's standard SNR stream on stdin, feeds it to
``gnssrefl.invsnr_rt.Estimator`` (with ``gnssrefl.invsnr_rt.AutoMaskController``
when no azimuth mask is configured), and writes ReflectorBase's run-directory
outputs (``tide_estimates.jsonl``, ``arc_estimates.jsonl``, ``paths.json``,
``status.jsonl``, ``run_metadata.json``, and ``checkpoint.json.gz``).

    estimator/engine.py <station> --output-dir <run>
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from reflectorbase.runs import atomic_write_json, read_checkpoint
from reflectorbase.timebase import utc_midnight

try:
    import gnssrefl.auto_mask as am
    import gnssrefl.gps as g
    import gnssrefl.invsnr_rt as rt
    from gnssrefl.tracks import AZ_TOL
    from gnssrefl.utils import circular_distance_deg
except ImportError as exc:
    raise SystemExit(
        f'gnssrefl-invsnr-rt engine requires a gnssrefl version with invsnr_rt and auto_mask: {exc}'
    ) from None

NAME = 'gnssrefl-invsnr-rt'
#: Set by ReflectorBase when the masks this engine finds are to be written to the station's invsnr input file.
SAVE_MASK = os.environ.get('REFLECTORBASE_SAVE_AUTO_MASK') == '1'
VERSION = '1.0.0'
OUTPUT_INTERVAL_SEC = 120.0
LAG_SEC = 7200.0


def _day_of(when: float) -> date:
    return datetime.fromtimestamp(when, timezone.utc).date()


def _l2c_l5_sets(day: date) -> tuple[set[int], set[int]]:
    l2c, l5 = g.l2c_l5_list(day.year, day.timetuple().tm_yday)
    return {int(one) for one in l2c}, {int(one) for one in l5}


class TrackBook:
    """Lightweight (satellite, rising, azimuth) -> integer path_id map for the viewer."""

    def __init__(self, paths: list[dict] | None = None):
        self.listed: dict[int, dict] = {int(one['path_id']): dict(one) for one in (paths or ())}
        self.next_id = max(self.listed, default=0) + 1
        self.changed = False

    def find(self, sat: int, rising: bool, azimuth: float, add: bool = True) -> int | None:
        nearest, best = AZ_TOL, None
        for path_id, one in self.listed.items():
            if one['satellite'] == sat and bool(one['rising']) == bool(rising):
                apart = float(circular_distance_deg(azimuth, one['mean_azimuth_deg']))
                if apart <= nearest:
                    nearest, best = apart, path_id
        if best is not None or not add:
            return best
        path_id = self.next_id
        self.next_id += 1
        self.listed[path_id] = {
            'path_id': path_id,
            'satellite': int(sat),
            'rising': bool(rising),
            'mean_azimuth_deg': float(azimuth),
            'arc_count': 0,
        }
        self.changed = True
        return path_id


class Run:
    """ReflectorBase run directory writer and checkpoint manager."""

    def __init__(self, path: Path, station: str, config: dict):
        self.path = Path(path)
        self.station = station
        self.config = config
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / 'checkpoints').mkdir(exist_ok=True)
        self.streams = {
            name: open(self.path / f'{name}.jsonl', 'a', encoding='utf-8')
            for name in ('tide_estimates', 'arc_estimates', 'status')
        }
        self.counts = {name: 0 for name in self.streams}
        self.started = time.time()
        self.cpu_started = time.process_time()
        self.first_day: date | None = None
        self.last_day: date | None = None
        self.tracks = TrackBook()
        try:
            self.tracks = TrackBook(json.loads((self.path / 'paths.json').read_text())['paths'])
        except (OSError, ValueError, KeyError, TypeError):
            pass

    def record(self, stream: str, kind: str, when: float, data: dict) -> None:
        self.counts[stream] += 1
        line = {
            'data': data,
            'event_time_ns': int(round(when * 1e9)),
            'kind': kind,
            'record_id': f'{NAME}:{self.station}:{int(when)}:{kind}:{self.counts[stream]}',
            'schema_version': 1,
        }
        out = self.streams[stream]
        out.write(json.dumps(line, sort_keys=True, separators=(',', ':')) + '\n')
        out.flush()

    def write_tracks(self) -> None:
        if self.tracks.changed:
            atomic_write_json(self.path / 'paths.json', {
                'station': self.station,
                'paths': [self.tracks.listed[key] for key in sorted(self.tracks.listed)],
            })
            self.tracks.changed = False

    def metadata(self, estimator: rt.Estimator, finished: bool = False) -> None:
        def pair(day: date | None):
            return None if day is None else [day.year, day.timetuple().tm_yday]

        atomic_write_json(self.path / 'run_metadata.json', {
            'engine': {'name': NAME, 'version': VERSION, 'title': 'gnssrefl invsnr_rt'},
            'station': self.station,
            'debug': True,
            'start_day': pair(self.first_day),
            'end_day': pair(self.last_day),
            'config': {
                'rhlims': estimator.rhlims,
                'elvlims': estimator.elvlims,
                'azilims': estimator.azilims,
                'knot_space': estimator.spacing / 3600.0,
                'output_interval_sec': OUTPUT_INTERVAL_SEC,
                'lag_sec': LAG_SEC,
                'decimate_sec': rt.DECIMATE_SEC,
            },
            'decimate': rt.DECIMATE_SEC,
            'cpu_sec': time.process_time() - self.cpu_started,
            'wall_clock_sec': time.time() - self.started,
            'finished_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds') if finished else None,
        })

    def checkpoint(self, when: float, estimator: rt.Estimator,
                   auto_mask_ctl: rt.AutoMaskController | None, daily: date | None = None) -> None:
        state = {
            'cursor': {'event_time_ns': int(round(when * 1e9))},
            'engine': NAME,
            'estimator': estimator.state(),
            'auto_mask': None if auto_mask_ctl is None else auto_mask_ctl.state(),
        }
        atomic_write_json(self.path / 'checkpoint.json.gz', state)
        if daily is not None:
            atomic_write_json(
                self.path / 'checkpoints' / f'{daily.year}_{daily.timetuple().tm_yday:03d}.json.gz',
                state,
            )

    def close(self) -> None:
        for out in self.streams.values():
            out.close()


def _load_station_config(station: str) -> tuple[dict, bool]:
    """Load station invsnr config if present; return (config, needs_auto_mask)."""
    config = rt.read_config(station, required=False)
    needs_mask = config is None or am.is_default_mask(config)
    if config is None:
        config = {'station': station, 'rhlims': [0.5, 25.0], 'elvlims': [5.0, 25.0], 'azilims': [0.0, 360.0]}
    config = am.resolve_station_coords(station, config, query_unr=False)
    return config, needs_mask


def _log(text: str) -> None:
    print(f'{datetime.now(timezone.utc):%H:%M:%S} {text}', file=sys.stderr, flush=True)


def run(args: argparse.Namespace) -> int:
    station = args.station.lower()
    config, needs_mask = _load_station_config(station)
    pressure, temperature = rt.refraction_parameters(station, config) if 'lat' in config else (1013.25, 15.0)
    out = Run(args.output_dir, station, config)

    # Restore previous checkpoint when continuing a run
    ckpt_path = args.resume_from if args.resume_from and args.resume_from.is_file() else (args.output_dir / 'checkpoint.json.gz')
    saved_ckpt = None
    cursor = float('-inf')
    if ckpt_path.is_file():
        try:
            saved_ckpt = read_checkpoint(ckpt_path)
            cursor = float(saved_ckpt['cursor']['event_time_ns']) / 1e9
            prev_meta = json.loads((args.output_dir / 'run_metadata.json').read_text())
            if prev_meta.get('start_day'):
                y, d = prev_meta['start_day']
                out.first_day = date(y, 1, 1) + timedelta(days=d - 1)
        except (OSError, ValueError, KeyError, TypeError):
            saved_ckpt = None

    def handle_arc(arc: dict) -> None:
        path_id = out.tracks.find(arc['satellite'], arc['rising'], arc['start_azimuth'], add=True)
        if path_id is None:
            return
        track = out.tracks.listed[path_id]
        track['arc_count'] += 1
        track['mean_azimuth_deg'] = arc['azimuth']
        out.tracks.changed = True
        out.record('arc_estimates', 'arc_estimate', arc['end_time'], {
            'path_id': path_id,
            'satellite': arc['satellite'],
            'frequency': arc['frequency'],
            'median_observation_time_ns': int(round(arc['mid_time'] * 1e9)),
            'reflector_height_m': arc['height'],
            'peak_to_noise': arc['peak_to_noise'],
            'sample_count': arc['sample_count'],
            'elevation_span_deg': arc['elevation_span'],
            'azimuth_deg': arc['azimuth'],
            'accepted': arc['accepted'],
            'reason': 'ok' if arc['accepted'] else 'low peak_to_noise',
        })

    estimator: rt.Estimator | None = None
    auto_mask_ctl: rt.AutoMaskController | None = None
    l2c_day: date | None = None
    current_day: date | None = None
    day_rows = 0
    reached = cursor
    last_ckpt = cursor

    def init_for_day(day: date) -> None:
        nonlocal estimator, auto_mask_ctl, l2c_day
        l2c_sats, l5_sats = _l2c_l5_sets(day)
        l2c_day = day
        estimator = rt.Estimator(
            station, config['rhlims'], config['elvlims'], config['azilims'],
            pressure=pressure, temperature=temperature,
            l2c_sats=l2c_sats, l5_sats=l5_sats,
            provisional=needs_mask, on_arc=handle_arc,
            spacing=3600.0 * float(config.get('knot_space', 3.0)),
        )
        if needs_mask:
            auto_mask_ctl = rt.AutoMaskController(
                station, config, pressure, temperature, l2c_sats, l5_sats, write_config=SAVE_MASK,
            )
        if saved_ckpt is not None:
            if saved_ckpt.get('estimator'):
                estimator.restore(saved_ckpt['estimator'])
            if auto_mask_ctl is not None and saved_ckpt.get('auto_mask'):
                auto_mask_ctl.restore(saved_ckpt['auto_mask'])
        _log(f'{NAME} on {station}: elv={estimator.elvlims}, az={estimator.azilims}, auto_mask={needs_mask}')

    def _track_pairs(items) -> list[list[int]]:
        found = set()
        for sat, rising, az, freq in items:
            path_id = out.tracks.find(sat, rising, az, add=True)
            if path_id is not None:
                found.add((path_id, int(freq)))
        return [list(one) for one in sorted(found)]

    def publish_at(when: float) -> None:
        assert estimator is not None
        out.write_tracks()
        feeding = _track_pairs(estimator.feeding)
        eligible = _track_pairs(estimator.eligible)
        found = estimator.height(when)
        if found is None:
            out.record('tide_estimates', 'tide_estimate_unavailable', when, {
                'reason': 'starting filter',
                'eligible_track_signals': eligible,
            })
        else:
            height, sigma = found
            rate = estimator.rate(when)
            lag_t = when - LAG_SEC
            lag_est = estimator.height(lag_t)
            out.record('tide_estimates', 'tide_estimate', when, {
                'reflector_height_m': height,
                'reflector_height_sigma_m': sigma,
                'reflector_height_rate_m_s': 0.0 if rate is None else rate,
                'lagged': [[lag_t, lag_est[0]]] if lag_est is not None else [],
                'converged': True,
                'nowcast_path_count': len({one[0] for one in feeding}),
                'nowcast_track_signal_count': len(feeding),
                'nowcast_track_signals': feeding,
                'eligible_track_signals': eligible,
            })

    def advance_publishes(until: float) -> None:
        nonlocal reached, current_day, day_rows, last_ckpt
        assert estimator is not None
        if reached == float('-inf'):
            instant = math.floor(until / OUTPUT_INTERVAL_SEC) * OUTPUT_INTERVAL_SEC
            out.first_day = out.first_day or _day_of(instant)
        else:
            instant = (math.floor(reached / OUTPUT_INTERVAL_SEC) + 1) * OUTPUT_INTERVAL_SEC
        if instant > until:
            return
        while instant <= until:
            publish_at(instant)
            reached = instant
            instant += OUTPUT_INTERVAL_SEC
        if reached - last_ckpt >= 3600.0:
            out.checkpoint(reached, estimator, auto_mask_ctl)
            last_ckpt = reached
        if current_day is None:
            current_day = _day_of(reached)
            out.last_day = current_day
            out.metadata(estimator)
        while current_day < _day_of(reached):
            end_ts = utc_midnight(current_day.year, current_day.timetuple().tm_yday) + 86400.0
            out.record('status', 'replay_status', end_ts, {
                'year': current_day.year,
                'day_of_year': current_day.timetuple().tm_yday,
                'processed_epochs': estimator.stream.rows - day_rows,
                'cpu_sec': time.process_time() - out.cpu_started,
                'track_signals': len(out.tracks.listed),
                'live': {
                    'rows_read': estimator.stream.rows,
                    'rows_decimated': estimator.stream.rows_decimated,
                    'decimate_sec': rt.DECIMATE_SEC,
                },
            })
            day_rows = estimator.stream.rows
            out.checkpoint(reached, estimator, auto_mask_ctl, daily=current_day)
            last_ckpt = reached
            current_day += timedelta(days=1)
            out.last_day = current_day
            out.metadata(estimator)

    for line in sys.stdin:
        fields = line.split()
        if not fields:
            continue
        if fields[0] == 'time':
            if estimator is not None and len(fields) >= 2:
                tick = float(fields[1])
                estimator.advance(tick)
                advance_publishes(tick)
            continue
        try:
            when = float(fields[0])
            sat = int(float(fields[1]))
            el = float(fields[2])
            az = float(fields[3])
            rate = float(fields[4])
            sigs = [float(one) for one in fields[5:11]]
        except (ValueError, IndexError):
            continue
        if len(sigs) < 6:
            sigs += [0.0] * (6 - len(sigs))

        day = _day_of(when)
        if estimator is None:
            init_for_day(day)
        elif day != l2c_day:
            l2c_sats, l5_sats = _l2c_l5_sets(day)
            l2c_day = day
            estimator.set_l2c_l5(l2c_sats, l5_sats)
            if auto_mask_ctl is not None and auto_mask_ctl.accumulator is not None:
                auto_mask_ctl.l2c_sats, auto_mask_ctl.l5_sats = l2c_sats, l5_sats
                auto_mask_ctl.accumulator.stream.set_l2c_l5(l2c_sats, l5_sats)

        row = (when, sat, el, az, rate, sigs)
        if auto_mask_ctl is not None and not auto_mask_ctl.done:
            estimator, upgraded = auto_mask_ctl.maybe_upgrade(when, estimator)
            if upgraded is not None:
                _log(f'{NAME} on {station}: auto_mask upgraded ({am.format_mask_summary(upgraded)})')
            auto_mask_ctl.observe(row)

        if when > estimator.newest:
            estimator.advance(when)
            advance_publishes(when - 1e-3)
        if when >= estimator.newest:
            estimator.row(*row)

    if estimator is not None:
        if not math.isinf(estimator.newest):
            estimator.advance(estimator.newest + 1e-3)
            advance_publishes(estimator.newest)
        if reached > float('-inf'):
            out.checkpoint(reached, estimator, auto_mask_ctl)
        out.write_tracks()
        out.metadata(estimator, finished=True)
    out.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description='ReflectorBase adapter for gnssrefl.invsnr_rt')
    parser.add_argument('station')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--resume-from', type=Path, default=None)
    return run(parser.parse_args(argv))


if __name__ == '__main__':
    sys.exit(main())
