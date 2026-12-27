"""Show one finished or running run directory as the live page shows a station.

The live page reads a station's health and a window of its series. This gives
it the same two things for a run named in its address, with one difference:
the instant called now is the last the run has reached, not the clock's. A run
still being made therefore draws itself forward as the engine goes, and one
that is done stands still. The tide gauge is fetched once for the days the run
covers and kept beside it.
"""

from __future__ import annotations

import csv
import json
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from ..manage import gauges
from . import evidence, fresnel, rundir

#: A run directory's name: no path may be made of it.
NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_.:-]*$')
#: The gauge is fetched this far either side of the run, so the offset between them has room to settle.
GAUGE_MARGIN = timedelta(hours=1)


class Views:
    """The runs opened in the viewer, each read once and followed while it grows."""

    def __init__(self, refl_code: Path, roots: list[Path], stations: dict[str, dict[str, Any]], gauge_listing: Path):
        self.refl_code = Path(refl_code)
        self.roots = [Path(one) for one in roots]
        self.stations = stations
        self.gauge_listing = Path(gauge_listing)
        self.runs: dict[str, rundir.Run] = {}
        self.gauges: dict[str, dict[str, Any]] = {}
        self.lock = threading.Lock()

    def path(self, name: str) -> Path:
        """The run directory of that name, in whichever folder of runs holds it."""
        if not NAME.match(name):
            raise KeyError(name)
        for root in self.roots:
            if (root / name / 'run_metadata.json').is_file():
                return root / name
        raise KeyError(name)

    def run(self, name: str) -> rundir.Run:
        path = self.path(name)
        with self.lock:
            run = self.runs.get(name)
            if run is None or run.path != path:
                run = rundir.Run(path)
                run.load()
                self.runs[name] = run
            else:
                run.follow()
        told = self._gauge(name, run)
        if told.get('file'):
            run.set_gauge(Path(told['file']))
        return run

    # -- the gauge ---------------------------------------------------------

    def _gauge(self, name: str, run: rundir.Run) -> dict[str, Any]:
        """The gauge beside the run: read if it was fetched before, and otherwise fetched once the run is done."""
        with self.lock:
            told = self.gauges.get(name)
            if told is not None:
                return told
            note, rows = run.path / 'gauge.json', run.path / 'gauge.csv'
            if note.is_file():
                try:
                    told = json.loads(note.read_text())
                    told['file'] = str(rows) if rows.is_file() else None
                    self.gauges[name] = told
                    return told
                except ValueError:
                    pass
            span = self._planned(run)
            # a run still being made, of days nobody wrote down, has not reached its last day, so its gauge waits
            if span is None and not run.metadata.get('finished_at_utc'):
                return {'state': 'searching', 'message': ''}
            told = self.gauges[name] = {'state': 'searching', 'message': ''}
        threading.Thread(target=self._fetch_gauge, args=(name, run.path, run.station, span or run.span()),
                         daemon=True).start()
        return told

    @staticmethod
    def _planned(run: rundir.Run) -> tuple[float, float] | None:
        """The days a replay was started on, from the record it keeps, so its gauge can be had before it is done."""
        try:
            days = json.loads((run.path / 'replay_config.json').read_text())['days']
            first = datetime.fromisoformat(days[0]).replace(tzinfo=timezone.utc)
            last = datetime.fromisoformat(days[-1]).replace(tzinfo=timezone.utc) + timedelta(days=1)
        except (OSError, ValueError, KeyError, IndexError, TypeError):
            return None
        return first.timestamp(), last.timestamp()

    def _fetch_gauge(self, name: str, path: Path, station: str, span: tuple[float, float]) -> None:
        entry = self.stations.get(station) or {}
        told: dict[str, Any]
        try:
            if entry.get('lat') is None or entry.get('lon') is None:
                raise LookupError('the station has no position to find a gauge by')
            finder = gauges.Follower(station, entry['lat'], entry['lon'], self.gauge_listing,
                                     datetime.now(timezone.utc), chosen=entry.get('gauge'))
            found = finder.find()
            if found is None:
                told = {'state': 'none', 'message': ''}
            else:
                start = datetime.fromtimestamp(span[0], timezone.utc) - GAUGE_MARGIN
                stop = datetime.fromtimestamp(span[1], timezone.utc) + GAUGE_MARGIN
                sensor, rows = gauges.fetch_span(found['source'], found['code'], None, start, stop)
                source = finder.sources.get(found['source'])
                told = {'state': 'following' if rows else 'none', 'message': '', **found, 'sensor': sensor,
                        'source_title': getattr(source, 'title', None), 'source_url': getattr(source, 'url', None),
                        'rows': len(rows)}
                if rows:
                    with open(path / 'gauge.csv', 'w', newline='') as out:
                        writer = csv.writer(out)
                        writer.writerow(['timestamp', 'value'])
                        writer.writerows((stamp, f'{value:.4f}') for stamp, value in rows)
                    stamps = [datetime.fromisoformat(stamp.replace('Z', '+00:00')).timestamp() for stamp, _ in (rows[0], rows[-1])]
                    told.update(first=stamps[0], last=stamps[1], last_value=rows[-1][1])
            (path / 'gauge.json').write_text(json.dumps(told))
            told['file'] = str(path / 'gauge.csv') if told['state'] == 'following' else None
        except Exception as error:  # a gauge that cannot be had must not keep the run from being shown
            told = {'state': 'failed', 'message': f'{type(error).__name__}: {error}'}
        with self.lock:
            self.gauges[name] = told

    # -- what the page reads -----------------------------------------------

    def snapshot(self, name: str, replay: dict[str, Any] | None = None) -> dict[str, Any]:
        """A run's health in the shape the live page reads a station's, with now as the last instant it reached."""
        run = self.run(name)
        span = run.span()
        now = span[1] if len(run.nowcast) or len(run.gap) else time.time()
        records = evidence.last_records(run.path / 'tide_estimates.jsonl', fresnel.PUBLISH_SCAN)
        described = evidence.run_health(run, now, {'last_epoch': None}, records)
        config = run.metadata.get('config') or {}
        band = (float(config.get('min_elevation_deg', 5.0)), float(config.get('max_elevation_deg', 25.0)))
        running = bool(replay and replay.get('state') in ('waiting', 'running'))
        try:
            panel = fresnel.panel(self.refl_code, run.station, run.path, records, {}, now,
                                  output_interval_sec=described.get('output_interval_sec') or 120.0,
                                  last_published=evidence.last_published(run), visible_band=band)
        except Exception as error:  # the plots do not need the zones
            panel = {'height': None, 'reason': f'{type(error).__name__}: {error}'}
        with self.lock:
            gauge = {key: value for key, value in (self.gauges.get(name) or {'state': 'searching'}).items() if key != 'file'}
        try:
            # the station files a replay was started with, which it keeps beside its estimates
            config = json.loads((run.path / 'replay_config.json').read_text())
        except (OSError, ValueError):
            config = None
        return {
            'schema_version': 1, 'now': now, 'station': run.station, 'stream_stale_sec': evidence.STREAM_STALE_SEC,
            'stream': None, 'run': described,
            'session': {'state': 'running' if running else 'idle', 'station': run.station, 'message': ''},
            'notes': [], 'fresnel': panel, 'gauge': gauge, 'reference': None, 'checkpoint_available': True,
            'config': config,
            'replay': {'name': name, 'running': running,
                       'finished': run.metadata.get('finished_at_utc'),
                       'processed': (replay or {}).get('processed'), 'total': (replay or {}).get('total'),
                       'state': (replay or {}).get('state'), 'message': (replay or {}).get('message') or ''},
        }

    def window(self, name: str, start: float | None, stop: float | None, points: int) -> dict[str, Any]:
        run = self.run(name)
        span = run.span()
        start = span[0] if start is None else start
        stop = span[1] if stop is None else stop
        if stop <= start:
            raise ValueError('the window ends before it starts')
        return {'series': run.series(start, stop, points)}
