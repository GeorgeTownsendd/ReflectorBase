"""Serve the station map and the live viewer, and run the live stations behind them."""

from __future__ import annotations

import argparse
import gzip
import json
import os
import signal
import sys
import threading
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

try:
    import fcntl
except ImportError:
    fcntl = None

from .. import engines, inventory, products, workspace
from datetime import date, datetime, timezone

from ..manage import download, masks, replays, services
from . import replayview

HERE = Path(__file__).resolve().parent
#: What a file of an engine's own viewer is served as, by its suffix; no other file is served.
VIEWER_TYPES = {
    '.html': 'text/html; charset=utf-8',
    '.js': 'text/javascript; charset=utf-8',
    '.css': 'text/css; charset=utf-8',
    '.json': 'application/json; charset=utf-8',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
}
#: A station's own page in PSMSL's GNSS-IR portal, by PSMSL's number for it.
PSMSL_SITE = 'https://psmsl.org/data/gnssir/site.php?id={id}'
DEFAULT_POINTS = 3000
MAX_POINTS = 20000

#: The only files served from ``vendor/``: uPlot 1.6.32 (MIT) and Leaflet 1.9.4 (BSD-2-Clause).
VENDOR = {
    'uPlot.iife.min.js': 'text/javascript; charset=utf-8',
    'uPlot.min.css': 'text/css; charset=utf-8',
    'leaflet.js': 'text/javascript; charset=utf-8',
    'leaflet.css': 'text/css; charset=utf-8',
}


class Application:
    """The stations on the map and the service that manages their streams and engines."""

    def __init__(self) -> None:
        engine = engines.current()
        #: The stations on the map: those an engine of this instance's product can follow.
        self.stations_file = products.get(engine.product).stations
        stations = {item['code']: item for item in
                    json.loads(self.stations_file.read_text())['stations']}
        self.live = services.LiveService(workspace.root(), stations, engine.product)
        self.names = {code: item.get('name', '') for code, item in stations.items()}
        self.positions = {code: (item.get('lat'), item.get('lon')) for code, item in stations.items()}
        #: Each station's name at the archive, without which no day of it can be fetched.
        self.igs = {code: item.get('igs') or '' for code, item in stations.items()}
        #: Each station's page at PSMSL, for those PSMSL lists.
        self.psmsl = {code: PSMSL_SITE.format(id=item['psmsl_id'])
                      for code, item in stations.items() if item.get('psmsl_id')}
        #: gnssrefl's data folder, the run directories and the log of ``stream2snr``, which the data page reads.
        self.refl_code = workspace.root() / 'data' / 'refl_code'
        self.runs_root = workspace.root() / 'data' / 'runs'
        self.stream_log = workspace.root() / 'data' / 'stream2snr.log'
        #: Replays run into a folder of their own, apart from the runs of the live stations.
        self.replays_root = workspace.root() / 'data' / 'replays'
        self.replays = replays.Replays(self.refl_code, self.replays_root)
        #: Any run, of a replay or of a live station, opened in the viewer by its name.
        self.views = replayview.Views(self.refl_code, [self.replays_root, self.runs_root], stations,
                                      workspace.root() / 'data' / 'tide_gauges' / 'live')
        #: The newest discovery of a mask for each station, running or done.
        self.discoveries: dict[str, masks.Discovery] = {}

    def runs(self, station: str) -> dict[str, Any]:
        """Every run held for a station, newest first, each with whether it is running now and how far it has got."""
        found = inventory.all_runs(self.runs_root, self.replays_root, station)
        started = self.replays.status(station)
        session = self.live.sessions.status(station)
        streaming = session.get('run') if session.get('state') in self.live.sessions.BUSY else None
        for run in found:
            told = started.get(run['name'])
            run['running'] = run['name'] == streaming or bool(told and told['state'] in ('waiting', 'running'))
            if told:
                run.update(state=told['state'], processed=told['processed'], total=told['total'], message=told['message'])
            elif run['name'] == streaming:
                run['state'] = 'streaming'
        listed = {run['name'] for run in found}
        # a replay only just started has written nothing yet, and is listed all the same
        for name, told in started.items():
            if name not in listed and told['state'] in ('waiting', 'running', 'failed'):
                found.append({'name': name, 'kind': 'replay', 'engine': told.get('engine', ''), 'first': None, 'last': None,
                              'finished': None, 'modified': None, 'running': told['state'] != 'failed',
                              'state': told['state'], 'processed': told['processed'], 'total': told['total'],
                              'message': told['message']})
        found.sort(key=lambda run: (run['running'], run.get('modified') or '9'), reverse=True)
        return {'runs': found}

    def newest_replay(self) -> str | None:
        """The name of the replay written to last, or None when there is none."""
        try:
            made = list(self.replays_root.glob('*/run_metadata.json'))
            return max(made, key=lambda path: path.stat().st_mtime).parent.name if made else None
        except OSError:
            return None

    def data_stations(self) -> dict[str, Any]:
        """The stations that hold any SNR file, and the instance's own stations whether they do or not."""
        held = inventory.stations(self.refl_code)
        codes = sorted(set(held) | set(self.names))
        return {'stations': [{'code': code, 'name': self.names.get(code, ''), 'days': held.get(code, 0),
                              'listed': code in self.names, 'psmsl': self.psmsl.get(code),
                              'fetchable': bool(self.igs.get(code))} for code in codes]}


class Handler(BaseHTTPRequestHandler):
    server_version = 'ReflectorBase'
    protocol_version = 'HTTP/1.1'
    application: Application

    def log_message(self, fmt: str, *args: Any) -> None:
        pass

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = unquote(parsed.path)
        query = parse_qs(parsed.query)
        try:
            if route in ('/', '/live', '/live.html'):
                return self.send_file(HERE / 'live.html', 'text/html; charset=utf-8')
            if route == '/replay':
                # the newest replay there is, or the page replays are made from when there is none
                newest = self.application.newest_replay()
                self.send_response(302)
                self.send_header('Location', f'/live?run={newest}' if newest else '/data')
                self.send_header('Content-Length', '0')
                self.end_headers()
                return
            if route in ('/data', '/data.html'):
                return self.send_file(HERE / 'data.html', 'text/html; charset=utf-8')
            if route == '/api/data':
                return self.send_json(self.application.data_stations())
            if route.startswith('/api/data/'):
                return self.data_route(route[len('/api/data/'):], query)
            if route in ('/stations', '/stations.html'):
                return self.send_file(HERE / 'stations.html', 'text/html; charset=utf-8')
            if route in ('/favicon.svg', '/favicon.ico'):
                return self.send_file(HERE / 'favicon.svg', 'image/svg+xml')
            if route.startswith('/vendor/'):
                name = route[len('/vendor/'):]
                if name not in VENDOR:
                    return self.send_error(404, 'not a vendored file')
                return self.send_file(HERE / 'vendor' / name, VENDOR[name])
            if route == '/api/engine':
                return self.send_json(engines.current().describe())
            if route == '/api/engines':
                # the engines a replay can be run through: those of this instance's product
                mine = engines.current()
                return self.send_json({'engines': [
                    {**one.describe(), 'current': one.name == mine.name} for one in engines.available(mine.product)]})
            if route.startswith('/engine/'):
                return self.engine_file(route[len('/engine/'):])
            if route == '/api/stations':
                return self.send_file(self.application.stations_file, 'application/json; charset=utf-8')
            if route == '/api/streaming':
                return self.send_json(self.application.live.streaming())
            if route.startswith('/api/live/'):
                return self.live_route(route[len('/api/live/'):], query)
            if route.startswith('/api/replay/'):
                return self.replay_route(route[len('/api/replay/'):], query)
            self.send_error(404, 'no such route')
        except KeyError as error:
            self.send_error(404, f'not found: {error}')
        except ValueError as error:
            self.send_error(400, str(error))
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            self.send_error(500, 'server error')

    def do_POST(self) -> None:
        route = unquote(urlparse(self.path).path)
        try:
            body = self.read_body()
            if route == '/api/live-keep':
                return self.send_json(self.application.live.keep_alive())
            if route.startswith('/api/data/'):
                return self.data_action(route[len('/api/data/'):], body)
            if route.startswith('/api/live/'):
                station, _, action = route[len('/api/live/'):].partition('/')
                if action == 'start':
                    return self.send_json(self.application.live.start(station))
                if action == 'bootstrap':
                    return self.send_json(self.application.live.bootstrap(
                        station, str(body.get('rate') or 'low'), body.get('days')))
                if action == 'regenerate':
                    return self.send_json(self.application.live.regenerate(
                        station, str(body.get('rate') or 'low'), body.get('days')))
                if action == 'stop':
                    return self.send_json(self.application.live.stop(station))
            self.send_error(404, 'no such route')
        except KeyError as error:
            self.send_error(404, f'not found: {error}')
        except ValueError as error:
            self.send_error(400, str(error))
        except RuntimeError as error:
            self.send_error(409, str(error))
        except BrokenPipeError:
            pass
        except Exception:
            traceback.print_exc()
            self.send_error(500, 'server error')

    def read_body(self) -> dict[str, Any]:
        length = int(self.headers.get('Content-Length') or 0)
        if length <= 0:
            return {}
        if length > 64 * 1024:
            raise ValueError('request body too large')
        payload = json.loads(self.rfile.read(length).decode('utf-8'))
        if not isinstance(payload, dict):
            raise ValueError('expected a JSON object')
        return payload

    def live_route(self, tail: str, query: dict[str, list[str]]) -> None:
        station, _, action = tail.partition('/')
        if action == '':
            return self.send_json(self.application.live.snapshot(station))
        if action == 'window':
            start, stop, points = self.window(query)
            return self.send_json(self.application.live.window(station, start, stop, points))
        if action.startswith('run/'):
            return self.send_file(self.application.live.run_file(station, action[len('run/'):]),
                                  'application/json; charset=utf-8')
        if action == 'reference':
            return self.send_file(self.application.live.reference_file(station),
                                  'text/csv; charset=utf-8')
        if action == 'samples':
            try:
                satellite = int(query.get('satellite', [''])[0])
                frequency = int(query.get('frequency', [''])[0])
            except ValueError:
                raise ValueError('satellite and frequency must both be whole numbers')
            path = query.get('path', [''])[0]
            path_id = int(path) if path.lstrip('-').isdigit() else None
            return self.send_json(self.application.live.samples(
                station, satellite, frequency, path_id))
        self.send_error(404, 'no such route')

    def data_route(self, tail: str, query: dict[str, list[str]]) -> None:
        """What is held for one station, or one of the logs that says how a day of it was made."""
        station, _, action = tail.partition('/')
        application = self.application
        if action == '':
            told = inventory.inventory(application.refl_code, application.runs_root, station,
                                       application.stream_log, application.replays_root)
            if told['position'] is None and None not in application.positions.get(told['station'], (None, None)):
                latitude, longitude = application.positions[told['station']]
                told['position'] = {'lat': latitude, 'lon': longitude, 'from': 'station list'}
            return self.send_json(told)
        if action == 'download':
            return self.send_json(application.live.downloads.status(station.lower()))
        if action == 'replays':
            if not inventory.STATION.match(station.lower()):
                raise ValueError('a station is four letters or digits')
            return self.send_json(application.runs(station.lower()))
        if action == 'automask':
            held = application.discoveries.get(station.lower())
            if held is None:
                raise KeyError('no mask has been discovered for this station')
            return self.send_json(held.status())
        if action == 'log':
            try:
                year, doy = int(query.get('year', [''])[0]), int(query.get('doy', [''])[0])
            except ValueError:
                raise ValueError('year and doy must both be whole numbers')
            if not (1980 <= year <= 2200 and 1 <= doy <= 366):
                raise ValueError('no such day')
            text = inventory.log_text(application.refl_code, station, query.get('kind', [''])[0],
                                      year, doy, application.stream_log)
            return self.send_body(text.encode('utf-8'), 'text/plain; charset=utf-8')
        self.send_error(404, 'no such route')

    def replay_route(self, tail: str, query: dict[str, list[str]]) -> None:
        """One run as the live page reads a station: its health, or a window of its series."""
        name, _, action = tail.partition('/')
        application = self.application
        if action == '':
            return self.send_json(application.views.snapshot(name, application.replays.one(name)))
        if action == 'window':
            start, stop, points = self.window(query)
            return self.send_json(application.views.window(name, start, stop, points))
        self.send_error(404, 'no such route')

    def data_action(self, tail: str, body: dict[str, Any]) -> None:
        """Write a station's mask, or ask gnssrefl what mask its SNR days suggest."""
        station, _, action = tail.partition('/')
        station = station.lower()
        application = self.application
        if not inventory.STATION.match(station):
            raise ValueError('a station is four letters or digits')
        if action == 'mask':
            latitude, longitude = application.positions.get(station, (None, None))
            return self.send_json({'invsnr': masks.write(application.refl_code, station, body, latitude, longitude)})
        if action == 'download':
            return self.send_json(self.download_days(station, body))
        if action == 'replay':
            if body.get('cancel'):
                return self.send_json(application.replays.cancel(str(body['cancel'])))
            try:
                days = [date.fromisoformat(str(one)) for one in body.get('days') or []]
            except ValueError:
                raise ValueError('days are written as 2026-12-31') from None
            try:
                settle = int(body.get('bootstrap_days') or 0)
            except (TypeError, ValueError):
                raise ValueError('the days for bootstrap are a whole number') from None
            return self.send_json(application.replays.start(station, days, str(body.get('engine') or '') or None, settle))
        if action == 'automask':
            try:
                start, stop = date.fromisoformat(str(body.get('start'))), date.fromisoformat(str(body.get('stop')))
            except ValueError:
                raise ValueError('start and stop are days written as 2026-12-31') from None
            held = application.discoveries.get(station)
            if held is not None and held.status()['state'] == 'running':
                raise RuntimeError(f'a mask is already being discovered for {station}')
            application.discoveries[station] = masks.Discovery(application.refl_code, station, start, stop)
            return self.send_json(application.discoveries[station].status())
        self.send_error(404, 'no such route')

    def download_days(self, station: str, body: dict[str, Any]) -> dict[str, Any]:
        """Fetch the days named from the archive, or stop the fetch under way.

        A day that already holds an SNR file is left as it is: nothing is replaced here."""
        downloads = self.application.live.downloads
        if body.get('cancel'):
            return downloads.cancel(station)
        igs = self.application.igs.get(station)
        if not igs:
            raise ValueError(f'{station} is not one of this instance\'s stations, so its archive name is not known')
        try:
            days = sorted({date.fromisoformat(str(one)) for one in body.get('days') or []})
        except ValueError:
            raise ValueError('days are written as 2026-12-31') from None
        if not days:
            raise ValueError('no day was chosen')
        if days[-1] > datetime.now(timezone.utc).date():
            raise ValueError('a day that has not come yet cannot be fetched')
        rate = str(body.get('rate') or 'low')
        if rate not in download.RATES:
            raise ValueError(f'rate is one of {", ".join(download.RATES)}')
        return downloads.start(station, igs, days[0], days[-1], rate=rate, days=days).status()

    def engine_file(self, name: str) -> None:
        """Serve one file of the engine's own viewer, from inside its ``viewer/`` folder only."""
        folder = engines.current().viewer
        if folder is None:
            return self.send_error(404, 'this engine has no viewer of its own')
        path = (folder / (name or 'index.html')).resolve()
        if folder.resolve() not in path.parents or path.suffix not in VIEWER_TYPES:
            return self.send_error(404, 'not a viewer file')
        self.send_file(path, VIEWER_TYPES[path.suffix])

    @staticmethod
    def window(query: dict[str, list[str]]) -> tuple[float | None, float | None, int]:
        start_text = query.get('from', [''])[0]
        stop_text = query.get('to', [''])[0]
        start = float(start_text) if start_text else None
        stop = float(stop_text) if stop_text else None
        points = min(MAX_POINTS, max(50, int(query.get('points', [DEFAULT_POINTS])[0])))
        return start, stop, points

    def send_json(self, payload: Any) -> None:
        body = json.dumps(payload, allow_nan=False, default=_plain).encode('utf-8')
        self.send_body(body, 'application/json; charset=utf-8')

    def send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            return self.send_error(404, f'missing {path.name}')
        self.send_body(path.read_bytes(), content_type)

    def send_body(self, body: bytes, content_type: str) -> None:
        headers = [('Content-Type', content_type), ('Cache-Control', 'no-store')]
        if 'gzip' in self.headers.get('Accept-Encoding', '') and len(body) > 4096:
            body = gzip.compress(body, 5)
            headers.append(('Content-Encoding', 'gzip'))
        self.send_response(200)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _plain(value: Any) -> Any:
    if isinstance(value, Path):
        return str(value)
    raise TypeError(f'{type(value).__name__} is not JSON')


def make_server(host: str, port: int) -> ThreadingHTTPServer:
    handler = type('BoundHandler', (Handler,), {'application': Application()})
    return ThreadingHTTPServer((host, port), handler)


class Shutdown:
    """Stop the live stations once when the server stops, however many signals arrive."""

    def __init__(self, application: Any) -> None:
        self.application = application
        self.asked = False
        self.stopped = False

    def ask(self, *_: Any) -> None:
        """Leave ``serve_forever`` on the first signal and ignore the rest."""
        if self.asked:
            return
        self.asked = True
        raise KeyboardInterrupt

    def run(self) -> None:
        """Stop every live session, so no engine outlives the server that started it."""
        if self.stopped:
            return
        self.stopped = True
        self.application.live.stop_all()
        replays = getattr(self.application, 'replays', None)
        if replays is not None:
            replays.stop_all()


class ServerLock:
    """Exclusive lock on a workspace's data folder so two servers cannot share it."""

    def __init__(self, path: Path, label: str = '') -> None:
        self.path = Path(path)
        self.label = label
        self._fh: Any = None

    def acquire(self) -> 'ServerLock':
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fh = open(self.path, 'a+', encoding='utf-8')
        try:
            if fcntl is not None:
                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            fh.seek(0)
            holder = fh.read().strip()
            fh.close()
            who = f' ({holder})' if holder else ''
            raise RuntimeError(f'ReflectorBase is already running on {self.path.parent}{who}') from None
        except Exception:
            fh.close()
            raise
        fh.seek(0)
        fh.truncate()
        info = f'PID {os.getpid()}' + (f' {self.label}' if self.label else '')
        fh.write(f'{info}\n')
        fh.flush()
        self._fh = fh
        return self

    def release(self) -> None:
        if self._fh is not None:
            try:
                if fcntl is not None:
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            finally:
                self._fh.close()
                self._fh = None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog='reflectorbase serve', description=__doc__)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8001)
    args = parser.parse_args(argv)

    root = workspace.root()
    lock = ServerLock(root / 'data' / '.reflectorbase.lock', f'http://{args.host}:{args.port}/')
    try:
        lock.acquire()
    except RuntimeError as error:
        print(f'reflectorbase serve: {error}', file=sys.stderr)
        return 1

    try:
        download.use_environment(root / 'data' / 'refl_code')
        server = make_server(args.host, args.port)
        engine = engines.current()
        print(f'ReflectorBase on http://{args.host}:{args.port}/  engine: {engine.title} {engine.version}  '
              f'working folder: {root}', flush=True)
        application = server.RequestHandlerClass.application
        threading.Thread(target=application.live.warm_forever, daemon=True).start()
        # the stations streaming when the server last stopped stream again
        threading.Thread(target=application.live.keep_alive, daemon=True).start()
        stop = Shutdown(application)
        signal.signal(signal.SIGTERM, stop.ask)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print()
        finally:
            stop.run()
    finally:
        lock.release()
    return 0


if __name__ == '__main__':
    sys.exit(main())
