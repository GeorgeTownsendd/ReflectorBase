"""Start, follow and stop live stations for the pages."""

from __future__ import annotations

import json
import shutil
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .. import engines
from ..viewer import evidence, rundir
from . import download, gauges, live
from .stations import MAX_RESOLVABLE_RH_M


class LiveService:
    """Bootstrap a station where its engine needs it, and supervise its live session."""

    BOOTSTRAP_DAYS = 60
    #: The range of bootstrap lengths a request may ask for.
    BOOTSTRAP_DAYS_RANGE = (30, 365)
    #: How many days back the newest archive day a bootstrap can expect lies.
    ARCHIVE_LAG_DAYS = 1

    def __init__(self, workspace: Path, stations: dict[str, dict[str, Any]]) -> None:
        self.workspace = workspace
        self.refl_code = workspace / 'data' / 'refl_code'
        self.runs_root = workspace / 'data' / 'runs'
        self.stations = stations
        self.downloads = download.Downloads(self.refl_code, self.runs_root)
        self.sessions = live.LiveSessions(self.refl_code, self.runs_root)
        self.gauges = gauges.LiveGauges(workspace / 'data' / 'tide_gauges' / 'live')
        self.runs: dict[str, rundir.Run] = {}
        self.starting: set[str] = set()
        self.failures: dict[str, str] = {}
        self.lock = threading.Lock()
        self.stopping = threading.Event()
        #: The stations kept streaming until someone stops them, across restarts.
        self.wanted_path = workspace / 'data' / 'live_stations.json'

    #: How often each streaming station's SNR rows are read ahead of a hover.
    WARM_SEC = 10.0

    def warm_forever(self) -> None:
        """Keep each streaming station's recent SNR rows in memory, so a hover reads them from there."""
        while not self.stopping.is_set():
            for status in self.sessions.all():
                if status.get('state') not in self.sessions.BUSY or not status.get('run_dir'):
                    continue
                try:
                    evidence.warm(self.refl_code, status['station'], evidence.now_utc())
                except Exception as error:  # a bad file must not end the warming of the rest
                    print(f"warming {status['station']} failed: {error}", flush=True)
            self.stopping.wait(self.WARM_SEC)

    def station(self, code: str) -> dict[str, Any]:
        station = self.stations.get(code.strip().lower())
        if station is None:
            raise ValueError(f'{code!r} is not a station on the list')
        return station

    def _run(self, station: str) -> rundir.Run | None:
        status = self.sessions.status(station)
        name = str(status.get('run') or '')
        if not name:
            candidates = sorted(path for path in self.runs_root.glob(f'live_{station}_*')
                                if (path / 'run_metadata.json').is_file())
            name = candidates[-1].name if candidates else ''
        if not name:
            return None
        path = self.runs_root / name
        if not (path / 'run_metadata.json').is_file():
            return None
        run = self.runs.get(station)
        if run is None or run.path != path:
            run = rundir.Run(path)
            run.set_lead(self._bootstrap_of(station))
            run.load()
            self.runs[station] = run
        else:
            run.follow()
        self.gauges.ensure(self.stations[station], self._gauge_since())
        run.set_gauge(self.gauges.path(station))
        return run

    def _bootstrap_of(self, station: str) -> Path | None:
        """The station's finished bootstrap, whose end the live page draws ahead of its live run."""
        for run_dir in sorted(self.runs_root.glob(f'bootstrap_{station}_*'), reverse=True):
            try:
                if json.loads((run_dir / 'run_metadata.json').read_text()).get('finished_at_utc'):
                    return run_dir
            except (OSError, ValueError):
                continue
        return None

    def _gauge_since(self) -> datetime:
        """Where a gauge is caught up from: the first day a bootstrap replays."""
        return datetime.now(timezone.utc) - timedelta(
            days=self.BOOTSTRAP_DAYS + self.ARCHIVE_LAG_DAYS)

    def snapshot(self, code: str) -> dict[str, Any]:
        station = self.station(code)['code']
        session = self.sessions.status(station)
        with self.lock:
            starting = station in self.starting
            failure = self.failures.get(station, '')
        if starting:
            job = self.downloads.status(station)
            session = {'state': 'bootstrapping', 'station': station, 'job': job,
                       'message': job.get('message') or ''}
        elif failure and session.get('state') == 'idle':
            session = {'state': 'failed', 'station': station, 'message': failure,
                       'job': self.downloads.status(station)}
        elif session.get('state') == 'idle':
            job = self.downloads.status(station)
            if job.get('state') in ('failed', 'interrupted', 'cancelled'):
                session = {'state': 'failed', 'station': station,
                           'message': job.get('message') or job['state'], 'job': job}
        snapshot = evidence.health(self.refl_code, station, self._run(station), session)
        snapshot['gauge'] = self.gauges.status(station)
        snapshot['checkpoint_available'] = (
            session.get('state') in self.sessions.BUSY
            or self._checkpoint_available(station)
        )
        return snapshot

    def streaming(self) -> dict[str, Any]:
        """The stations streaming or bootstrapping now, which the page lists first."""
        with self.lock:
            codes = set(self.starting)
        codes.update(one['station'] for one in self.sessions.all()
                     if one['state'] in self.sessions.BUSY)
        codes.update(live.streaming_stations(self.runs_root))
        return {'stations': sorted(codes & self.stations.keys())}

    def _checkpoint_available(self, station: str) -> bool:
        if not engines.current().bootstrap_days:
            return True
        try:
            checkpoint = live.checkpoint_for(self.runs_root, station)
        except ValueError:
            return False
        run_dir = checkpoint.parent.parent \
            if checkpoint.parent.name == 'checkpoints' else checkpoint.parent
        if run_dir.name.startswith(f'bootstrap_{station}_'):
            try:
                metadata = json.loads((run_dir / 'run_metadata.json').read_text())
            except (OSError, ValueError):
                return False
            return bool(metadata.get('finished_at_utc'))
        return True

    def window(self, code: str, start: float | None, stop: float | None,
               points: int) -> dict[str, Any]:
        station = self.station(code)['code']
        run = self._run(station)
        if run is None:
            return {'series': None}
        span = run.span()
        start = span[0] if start is None else start
        stop = span[1] if stop is None else stop
        if stop <= start:
            raise ValueError('the window ends before it starts')
        return {'series': run.series(start, stop, points)}

    def samples(self, code: str, satellite: int, frequency: int,
                path_id: int | None) -> dict[str, Any]:
        station = self.station(code)['code']
        run = self._run(station)
        return evidence.track_samples(self.refl_code, station, satellite, frequency,
                                      evidence.now_utc(), run=run, path_id=path_id)

    def start(self, code: str) -> dict[str, Any]:
        station = self.station(code)
        code = station['code']
        with self.lock:
            if code in self.starting:
                raise RuntimeError(f'{code} is already bootstrapping')
            self.failures.pop(code, None)
        self._ensure_station_config(station)
        if not self._checkpoint_available(code):
            raise RuntimeError(f'{code} has no bootstrap checkpoint')
        self.sessions.start(code, station.get('igs') or '')
        self._want(code, True)
        return self.snapshot(code)

    def wanted(self) -> list[str]:
        """The stations to keep streaming, as last saved."""
        try:
            return sorted(set(json.loads(self.wanted_path.read_text())['stations']))
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def _want(self, code: str, on: bool) -> None:
        with self.lock:
            stations = set(self.wanted())
            if (code in stations) == on:
                return
            stations = stations | {code} if on else stations - {code}
            self.wanted_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.wanted_path.with_suffix('.tmp')
            temporary.write_text(json.dumps({'stations': sorted(stations)}, indent=1))
            temporary.replace(self.wanted_path)

    def keep_alive(self) -> dict[str, Any]:
        """Start every wanted station that is neither streaming nor bootstrapping."""
        started: list[str] = []
        failed: dict[str, str] = {}
        # the stream is asked for all of them first, so it starts once for them all
        for code in self.wanted():
            igs = (self.stations.get(code) or {}).get('igs')
            if igs:
                self.sessions.streams.want(code, live.mountpoint_for(igs))
        for code in self.wanted():
            with self.lock:
                busy = code in self.starting
            if busy or self.sessions.status(code).get('state') in self.sessions.BUSY:
                continue
            try:
                self.start(code)
                started.append(code)
            except Exception as error:  # one station failing must not keep the rest down
                failed[code] = f'{type(error).__name__}: {error}'
                with self.lock:
                    self.failures[code] = failed[code]
        return {'wanted': self.wanted(), 'started': started, 'failed': failed}

    def _bootstrap_days(self, days: Any) -> int:
        """The bootstrap length asked for, or the default when none is given."""
        if days is None:
            return self.BOOTSTRAP_DAYS
        low, high = self.BOOTSTRAP_DAYS_RANGE
        try:
            days = int(days)
        except (TypeError, ValueError):
            raise ValueError(f'bootstrap days must be a whole number from {low} to {high}') from None
        if not low <= days <= high:
            raise ValueError(f'bootstrap days must be a whole number from {low} to {high}')
        return days

    def bootstrap(self, code: str, rate: str, days: Any = None) -> dict[str, Any]:
        station = self.station(code)
        code = station['code']
        if rate not in download.RATES:
            raise ValueError(f'bootstrap rate must be one of {", ".join(download.RATES)}')
        days = self._bootstrap_days(days)
        with self.lock:
            if code in self.starting:
                raise RuntimeError(f'{code} is already bootstrapping')
            self.failures.pop(code, None)
        if self._checkpoint_available(code):
            raise RuntimeError(f'{code} already has a bootstrap checkpoint')
        self._ensure_station_config(station)
        self._start_bootstrap(station, rate, days=days)
        return self.snapshot(code)

    def regenerate(self, code: str, rate: str, days: Any = None) -> dict[str, Any]:
        """Rebuild the station's bootstrap with the engine as it is now.

        A streaming session keeps streaming while the days are replayed, and its
        run is replaced once the new bootstrap is done."""
        station = self.station(code)
        code = station['code']
        if rate not in download.RATES:
            raise ValueError(f'bootstrap rate must be one of {", ".join(download.RATES)}')
        days = self._bootstrap_days(days)
        with self.lock:
            if code in self.starting:
                raise RuntimeError(f'{code} is already bootstrapping')
            self.failures.pop(code, None)
        self._ensure_station_config(station)
        for run_dir in self.runs_root.glob(f'bootstrap_{code}_*'):
            shutil.rmtree(run_dir)
        self._start_bootstrap(station, rate, replace_live=True, days=days)
        return self.snapshot(code)

    def _retire_live(self, code: str) -> None:
        """Stop the station's session and remove the live runs it wrote."""
        self.sessions.stop(code)
        deadline = time.monotonic() + live.STOP_TIMEOUT_SEC + 10.0
        while self.sessions.status(code).get('state') in self.sessions.BUSY:
            if time.monotonic() > deadline:
                raise RuntimeError(f'{code} did not stop streaming')
            time.sleep(0.2)
        self.runs.pop(code, None)
        for run_dir in self.runs_root.glob(f'live_{code}_*'):
            shutil.rmtree(run_dir)

    def _ensure_station_config(self, station: dict[str, Any]) -> None:
        code = station['code']
        try:
            live.station_config(self.refl_code, code)
        except ValueError:
            if station.get('lat') is None or station.get('lon') is None:
                raise
            live.write_station_config(self.refl_code, code, station['lat'], station['lon'])
        if station.get('lat') is not None and station.get('lon') is not None \
                and not any(one.is_file() for one in live.invsnr_config_places(self.refl_code, code)):
            live.write_invsnr_config(self.refl_code, code, station['lat'], station['lon'],
                                     MAX_RESOLVABLE_RH_M)

    def _newest_archive_day(self) -> date:
        """The latest day whose archive file a bootstrap can expect to find."""
        return datetime.now(timezone.utc).date() - timedelta(days=self.ARCHIVE_LAG_DAYS)

    def _start_bootstrap(self, station: dict[str, Any], rate: str,
                         replace_live: bool = False, days: int | None = None) -> None:
        stop = self._newest_archive_day()
        start = stop - timedelta(days=(days or self.BOOTSTRAP_DAYS) - 1)
        code = station['code']
        job = self.downloads.bootstrap(code, station.get('igs') or '', start, stop,
                                       stream_after=True,
                                       rate=rate, newest=self._newest_archive_day)
        with self.lock:
            self.starting.add(code)
        threading.Thread(target=self._finish_bootstrap, args=(station, job, replace_live),
                         daemon=True).start()

    def _finish_bootstrap(self, station: dict[str, Any], job: download.Job,
                          replace_live: bool = False) -> None:
        while job.state == 'running':
            time.sleep(0.5)
        code = station['code']
        try:
            if job.state != 'done':
                raise RuntimeError(job.message or f'bootstrap {job.state}')
            if replace_live:
                self._retire_live(code)
            self.sessions.start(code, station.get('igs') or '')
            self._want(code, True)
        except Exception as error:
            with self.lock:
                self.failures[code] = f'{type(error).__name__}: {error}'
        finally:
            with self.lock:
                self.starting.discard(code)

    def stop(self, code: str) -> dict[str, Any]:
        """Stop a station, which also takes it off the stations kept streaming."""
        station = self.station(code)['code']
        self._want(station, False)
        job = self.downloads.status(station)
        if station in self.starting and job.get('station') == station:
            self.downloads.cancel(station)
        return self.sessions.stop(station)

    def stop_all(self) -> None:
        self.stopping.set()
        self.downloads.cancel_all()
        self.sessions.stop_all()
        self.gauges.stop_all()
