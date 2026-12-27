"""Follow stations live: start the processes that do it, watch them, and stop them.

One ``stream2snr`` process joins the NTRIP caster for every streamed station
and appends rows to each one's ``.snr66.rt`` file.  A live session owns one
engine process, which follows its station's file and writes a run directory.
``evidence`` reads health from the files they write; a session adds each
process's pid, exit code and last stderr lines.

The preflight functions find or make what a session needs before it starts: the
station JSON, the caster credentials and a checkpoint to resume from.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from .. import engines, feed
from ..runs import read_checkpoint
from ..viewer.evidence import span_text, stream_path, today_utc
from .stations import MAX_RESOLVABLE_RH_M

#: Default NTRIP caster (Geoscience Australia) when a station entry names none.
#: A GA mountpoint is the nine-character IGS name with a trailing zero.
CASTER = 'ntrip.data.gnss.ga.gov.au'

#: Every band the four constellations carry, in gnssrefl's own numbering, which
#: the station JSON made here lists; ``gnssir_input``'s default is GPS alone.
STATION_FREQUENCIES = (1, 5, 20, 101, 102, 201, 205, 206, 207, 208,
                       301, 302, 305, 306, 307, 308)

#: A checkpoint older than this is not resumed, so a replay of another period
#: in the same runs directory cannot seed a live run.
MAX_RESUME_AGE_DAYS = 30

#: Supervision: stderr kept per child, lines reported, and the stop sequence.
STDERR_LINES = 200
STDERR_SHOWN = 12
LOG_BYTES = 8 * 1024 * 1024
STOP_TIMEOUT_SEC = 30.0
WATCH_INTERVAL_SEC = 1.0
STREAM_READY_SEC = 180.0
STREAM_POLL_SEC = 0.5

#: ``stream2snr`` is restarted for a change of stations once the change has
#: stood this long, so several made together cost one restart.
STREAMS_SETTLE_SEC = 3.0
#: A ``stream2snr`` that exits is not started again sooner than this.
STREAMS_RESTART_SEC = 30.0
#: A station whose file has not grown and which ``stream2snr`` has said nothing
#: about for this long is stalled, and ``stream2snr`` is restarted.
STREAMS_STALL_SEC = 900.0
STREAMS_WATCH_SEC = 1.0

# -- what a session needs before it starts ---------------------------------

def mountpoint_for(igs: str) -> str:
    """The caster's mountpoint: the nine-character IGS name and a trailing zero."""
    return f'{igs.upper()}0'


def run_name(station: str, when: float | None = None) -> str:
    stamp = datetime.fromtimestamp(when if when is not None else time.time(), timezone.utc)
    return f'live_{station.lower()}_{stamp.strftime("%Y%m%dT%H%M%SZ")}'


def live_run_dir(runs_root: Path, station: str, checkpoint: Path) -> Path:
    """Reuse the live run owning ``checkpoint``, or make a new run."""
    checkpoint = Path(checkpoint)
    if checkpoint.name == 'checkpoint.json.gz' \
            and checkpoint.parent.name.startswith(f'live_{station.lower()}_'):
        return checkpoint.parent
    return Path(runs_root) / run_name(station)


def write_station_config(refl_code: Path, station: str,
                         latitude: float, longitude: float) -> Path:
    """Write the station JSON with ``gnssir_input`` from a known position.

    Without a position ``gnssir_input`` asks UNR for one.  The ellipsoidal
    height is nominal: a satellite's elevation angle moves by about a
    ten-thousandth of a degree over the range a station height can take."""
    subprocess.run(
        [sys.executable, '-m', 'gnssrefl.gnssir_input', str(station).lower(),
         '-lat', repr(float(latitude)), '-lon', repr(float(longitude)), '-height', '0',
         '-frlist', *(str(one) for one in STATION_FREQUENCIES)],
        env={**os.environ, 'REFL_CODE': str(refl_code),
             'EXE': str(Path(refl_code) / 'exe'),
             'ORBITS': str(Path(refl_code) / 'orbits')},
        check=True, capture_output=True, text=True,
    )
    return station_config(refl_code, station)


#: The elevations a station's invsnr input file is first written with, in degrees.
DEFAULT_ELEVATIONS = (5.0, 25.0)


def invsnr_config_places(refl_code: Path, station: str) -> list[Path]:
    """Where ``invsnr_input`` writes a station's invsnr input file, then legacy fallback locations."""
    folder, station = Path(refl_code) / 'input', station.lower()
    return [folder / station / 'invsnr' / f'{station}.inv.json',
            folder / station / 'inv' / f'{station}.inv.json',
            folder / station / f'{station}.inv.json', folder / f'{station}.inv.json']


def write_invsnr_config(refl_code: Path, station: str, latitude: float, longitude: float,
                        max_height_m: float) -> None:
    """Write the station's invsnr input file with ``invsnr_input``: default 0-360 azimuths, gnssrefl's
    other defaults, elevations of 5 to 25 degrees, and reflector heights up to ``max_height_m``. The user narrows the azimuths by editing it."""
    subprocess.run(
        [sys.executable, '-m', 'gnssrefl.invsnr_input', str(station).lower(),
         '-lat', repr(float(latitude)), '-lon', repr(float(longitude)), '-height', '0',
         '-h2', repr(float(max_height_m)),
         # invsnr_input stops at 15 degrees unless told; a station is given the 5 to 25 its engines work over
         '-e1', repr(DEFAULT_ELEVATIONS[0]), '-e2', repr(DEFAULT_ELEVATIONS[1])],
        env={**os.environ, 'REFL_CODE': str(refl_code),
             'EXE': str(Path(refl_code) / 'exe'),
             'ORBITS': str(Path(refl_code) / 'orbits')},
        check=True, capture_output=True, text=True,
    )


def ensure_station_files(refl_code: Path, station: str,
                         latitude: float | None, longitude: float | None, invsnr: bool = True) -> None:
    """Write the station's standard files where none is present: its station JSON and, when
    ``invsnr`` is set, its invsnr input file. A file already there, such as one the user has edited, is kept."""
    try:
        station_config(refl_code, station)
    except ValueError:
        if latitude is None or longitude is None:
            raise
        write_station_config(refl_code, station, latitude, longitude)
    if invsnr and latitude is not None and longitude is not None \
            and not any(one.is_file() for one in invsnr_config_places(refl_code, station)):
        write_invsnr_config(refl_code, station, latitude, longitude, MAX_RESOLVABLE_RH_M)


def station_config(refl_code: Path, station: str) -> Path:
    """The station JSON, or a refusal naming what is missing."""
    path = Path(refl_code) / 'input' / station.lower() / f'{station.lower()}.json'
    if not path.is_file():
        raise ValueError(f'no station JSON at {path}; make one with gnssrefl_input '
                         f'before {station} can be streamed')
    return path


def streams_file(refl_code: Path) -> Path:
    """The user's own ``stream2snr`` streams file, which holds each caster's login."""
    return Path(refl_code) / 'input' / 'stream2snr.json'


def caster_entry(refl_code: Path, caster: str = CASTER) -> dict[str, Any]:
    """A caster's entry in the user's streams file, or a refusal naming what is missing."""
    path = streams_file(refl_code)
    try:
        casters = json.loads(path.read_text()).get('casters') or {}
    except OSError:
        raise ValueError(f'no stream2snr streams file at {path}; list {caster} under casters '
                         'there with its user and password') from None
    except ValueError:
        raise ValueError(f'{path} is not valid JSON') from None
    if caster not in casters:
        raise ValueError(f'{path} lists no caster {caster}; add it under casters with its '
                         'user and password')
    return dict(casters[caster])


def _checkpoints_written(run_dir: Path) -> float:
    """When a run's newest checkpoint file was written, or 0 when it has none."""
    paths = [run_dir / 'checkpoint.json.gz', *sorted((run_dir / 'checkpoints').glob('*.json.gz'))[-1:]]
    times = []
    for path in paths:
        try:
            times.append(path.stat().st_mtime)
        except OSError:
            continue
    return max(times, default=0.0)


def _cursor_reach(end_day: Any) -> float | None:
    """The latest instant a run's checkpoint can hold: a day past the last day its metadata names."""
    try:
        year, doy = (int(one) for one in end_day)
        day = date(year, 1, 1) + timedelta(days=doy - 1)
    except (TypeError, ValueError, OverflowError):
        return None
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 2 * 86400.0


def checkpoint_for(runs_root: Path, station: str, run: str | None = None) -> Path:
    """The newest recent root or daily checkpoint for one station."""
    roots = [Path(runs_root) / run] if run else sorted(Path(runs_root).glob('*'))
    oldest = time.time() - MAX_RESUME_AGE_DAYS * 86400.0
    best: tuple[float, Path] | None = None
    # A checkpoint's cursor is no later than its file, so the newest files are read first.
    for written, candidate in sorted(((_checkpoints_written(one), one) for one in roots),
                                     key=lambda item: item[0], reverse=True):
        if written < (oldest if best is None else best[0]):
            break
        metadata = candidate / 'run_metadata.json'
        if not metadata.is_file():
            continue
        try:
            document = json.loads(metadata.read_text())
        except (OSError, ValueError):
            continue
        if str(document.get('station') or '').lower() != station.lower():
            continue
        # a run that names another engine is not this engine's to resume; one that names none is from before runs did
        written_by = (document.get('engine') or {}).get('name') if isinstance(document.get('engine'), dict) else None
        if written_by and written_by != engines.current().name:
            continue
        reach = _cursor_reach(document.get('end_day'))
        if reach is not None and reach < (oldest if best is None else best[0]):
            continue
        root = candidate / 'checkpoint.json.gz'
        root_usable = False
        if root.is_file():
            try:
                instant = float(read_checkpoint(root)['cursor']['event_time_ns']) / 1e9
            except (OSError, ValueError, KeyError, TypeError):
                pass
            else:
                root_usable = instant >= oldest
                if instant >= oldest and (best is None or instant > best[0]):
                    best = (instant, root)
        if root_usable:
            continue
        daily = sorted((candidate / 'checkpoints').glob('*.json.gz'))
        for path in daily[-1:]:
            try:
                instant = float(read_checkpoint(path)['cursor']['event_time_ns']) / 1e9
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if instant < oldest:
                continue
            if best is None or instant > best[0]:
                best = (instant, path)
    if best is None:
        where = f'{runs_root}/{run}' if run else str(runs_root)
        raise ValueError(f'no checkpoint for {station} under {where} from the last '
                         f'{MAX_RESUME_AGE_DAYS} days; bootstrap the station before streaming it')
    return best[1]


#: Set to ``1`` in an engine's environment when the masks it finds are to be written to the station's files.
SAVE_MASK = 'REFLECTORBASE_SAVE_AUTO_MASK'


def environment(refl_code: Path) -> dict[str, str]:
    """A child process's environment: gnssrefl's directories and single-threaded BLAS."""
    refl_code = Path(refl_code)
    return {**os.environ,
            'REFL_CODE': str(refl_code), 'EXE': str(refl_code / 'exe'),
            'ORBITS': str(refl_code / 'orbits'),
            'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '1', 'MKL_NUM_THREADS': '1',
            'PYTHONUNBUFFERED': '1'}


# -- supervision -----------------------------------------------------------

class Child:
    """One supervised subprocess and the tail of what it said on stderr, all of
    which is also appended to ``log`` when one is given."""

    def __init__(self, name: str, command: list[str], env: dict[str, str],
                 log: Path | None = None, heard: Callable[[str], None] | None = None,
                 fed: bool = False):
        self.name = name
        #: Whether the process is given a pipe to read its input from.
        self.fed = fed
        self.command = command
        self.env = env
        self.log = log
        self.heard = heard
        self.process: subprocess.Popen | None = None
        self.started_at = 0.0
        self.lines: deque[str] = deque(maxlen=STDERR_LINES)
        self.lock = threading.Lock()

    def start(self) -> None:
        self.process = subprocess.Popen(
            self.command, env=self.env, stdout=subprocess.DEVNULL,
            stdin=subprocess.PIPE if self.fed else None,
            stderr=subprocess.PIPE, text=True, bufsize=1)
        self.started_at = time.time()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in self.process.stderr:
            with self.lock:
                self.lines.append(line.rstrip()[:300])
            self._keep(line)
            if self.heard is not None:
                self.heard(line)

    def _keep(self, line: str) -> None:
        """Append to the log, moving it aside to ``.1`` past ``LOG_BYTES``."""
        if self.log is None:
            return
        try:
            self.log.parent.mkdir(parents=True, exist_ok=True)
            if self.log.is_file() and self.log.stat().st_size > LOG_BYTES:
                self.log.replace(self.log.with_name(self.log.name + '.1'))
            with open(self.log, 'a') as out:
                out.write(line if line.endswith('\n') else line + '\n')
        except OSError:
            pass

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def stop(self) -> None:
        """Terminate, wait ``STOP_TIMEOUT_SEC``, then kill."""
        process = self.process
        if process is None or process.poll() is not None:
            return
        process.terminate()
        try:
            process.wait(timeout=STOP_TIMEOUT_SEC)
        except subprocess.TimeoutExpired:
            process.kill()

    def tail(self) -> str:
        with self.lock:
            return self.lines[-1] if self.lines else ''

    def status(self, keep: Callable[[str], bool] | None = None) -> dict[str, Any]:
        """What the process is doing and its last lines, or the last that ``keep`` passes."""
        process = self.process
        with self.lock:
            recent = [one for one in self.lines if keep is None or keep(one)][-STDERR_SHOWN:]
        if process is None:
            return {'name': self.name, 'started': False, 'running': False,
                    'command': self.command, 'stderr': recent}
        code = process.poll()
        return {'name': self.name, 'started': True, 'pid': process.pid,
                'running': code is None, 'returncode': code,
                'uptime_sec': time.time() - self.started_at,
                'command': self.command, 'stderr': recent}


class Streams:
    """The one ``stream2snr`` process that writes every streamed station's SNR file.

    It streams the stations asked for and not since dropped.  ``stream2snr``
    reads them from its streams file once, as it starts, so a change of stations
    is a rewrite of that file and a restart."""

    ORBIT = re.compile(r'using orbit (\S+) ')

    def __init__(self, refl_code: Path, log: Path, *, caster: str = CASTER):
        self.refl_code = Path(refl_code)
        #: The streams file written for the process, beside the log and apart from the user's own.
        self.path = Path(log).with_name('stream2snr_live.json')
        self.log = Path(log)
        self.caster = caster
        #: Station to (caster, mountpoint): those asked for, those the running
        #: process has and those the last start was made for.
        self.wanted: dict[str, tuple[str, str]] = {}
        self.running: dict[str, tuple[str, str]] = {}
        self.attempted: dict[str, tuple[str, str]] = {}
        self.changed_at = 0.0
        self.started_at = float('-inf')
        self.child: Child | None = None
        self.orbit: str | None = None
        self.error = ''
        #: When ``stream2snr`` last named each station, the stations it says it
        #: is not writing for want of an orbit, and those their caster refused.
        self.said: dict[str, float] = {}
        self.paused: set[str] = set()
        self.refused: dict[str, str] = {}
        self.lock = threading.RLock()
        self.stopping = threading.Event()
        self.thread: threading.Thread | None = None

    def want(self, station: str, mountpoint: str, caster: str | None = None) -> None:
        """Stream a station from now on."""
        target = (caster or self.caster, mountpoint)
        with self.lock:
            if self.wanted.get(station) != target:
                self.wanted[station] = target
                self.changed_at = time.monotonic()
            if self.thread is None and not self.stopping.is_set():
                self.thread = threading.Thread(target=self._watch, daemon=True)
                self.thread.start()

    def drop(self, station: str) -> None:
        """Stop streaming a station."""
        with self.lock:
            if self.wanted.pop(station, None) is not None:
                self.changed_at = time.monotonic()

    def problem(self, station: str) -> str:
        """Why the station cannot be streamed, or nothing while it can."""
        with self.lock:
            return self.refused.get(station) or self.error

    def config(self, wanted: dict[str, tuple[str, str]]) -> dict[str, Any]:
        """The streams file for these stations: each caster as the user's file gives it and each station's position."""
        casters: dict[str, dict[str, Any]] = {}
        stations: dict[str, dict[str, Any]] = {}
        for station, (caster, mountpoint) in sorted(wanted.items()):
            if caster not in casters:
                casters[caster] = caster_entry(self.refl_code, caster)
            position = json.loads(station_config(self.refl_code, station).read_text())
            stations[station] = {'caster': caster, 'mountpoint': mountpoint,
                                 'lat': position['lat'], 'lon': position['lon'],
                                 'ht': position.get('ht', 0.0)}
        return {'casters': casters, 'stations': stations}

    def _write(self, wanted: dict[str, tuple[str, str]]) -> None:
        """Write the streams file, which holds the caster password, readable by its owner alone."""
        body = json.dumps(self.config(wanted), indent=1)
        temporary = self.path.with_suffix('.tmp')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as out:
            out.write(body)
        temporary.replace(self.path)

    def _hear(self, line: str) -> None:
        found = self.ORBIT.search(line)
        with self.lock:
            if found:
                self.orbit = found.group(1)
            for station in self.running:
                if f' {station}: ' not in line:
                    continue
                self.said[station] = time.monotonic()
                if 'already running' in line:
                    # another stream2snr holds the station and writes the same SNR file, which
                    # the engine goes on following; _stalled takes over if that file goes quiet
                    continue
                if 'this station is stopped' in line:
                    self.refused[station] = line.split(f' {station}: ', 1)[1].strip()
                elif 'not writing' in line:
                    self.paused.add(station)
                elif 'writing again' in line:
                    self.paused.discard(station)

    def _stalled(self, now: float) -> str:
        """A station ``stream2snr`` has neither written nor mentioned for too long, if any."""
        if now - self.started_at < STREAMS_STALL_SEC:
            return ''
        day = today_utc()
        for station in self.running:
            if station in self.refused or station in self.paused:
                continue
            if now - self.said.get(station, self.started_at) < STREAMS_STALL_SEC:
                continue
            try:
                age = time.time() - stream_path(self.refl_code, station, day.year,
                                                day.timetuple().tm_yday).stat().st_mtime
            except OSError:
                age = float('inf')
            if age > STREAMS_STALL_SEC:
                return station
        return ''

    def sync(self, now: float | None = None) -> None:
        """Start, restart or stop ``stream2snr`` so it streams the stations wanted."""
        now = time.monotonic() if now is None else now
        with self.lock:
            if self.stopping.is_set():
                return
            wanted = dict(self.wanted)
            alive = self.child is not None and self.child.alive()
            if not wanted:
                if alive:
                    self.child.stop()
                self.running, self.attempted = {}, {}
                return
            if alive and wanted == self.running:
                stalled = self._stalled(now)
                if not stalled:
                    return
                self.child._keep(f'restarting stream2snr because {stalled} has stalled')
            elif alive or wanted != self.attempted:
                if now - self.changed_at < STREAMS_SETTLE_SEC:
                    return
            elif now - self.started_at < STREAMS_RESTART_SEC:
                return
            self._start(wanted, now)

    def _start(self, wanted: dict[str, tuple[str, str]], now: float) -> None:
        if self.child is not None:
            self.child.stop()
        self.attempted, self.started_at = wanted, now
        self.running, self.said, self.paused, self.refused = {}, {}, set(), {}
        try:
            self._write(wanted)
        except (OSError, ValueError, KeyError) as error:
            self.error = f'no streams file could be written: {type(error).__name__}: {error}'
            return
        self.error = ''
        self.child = Child('stream2snr', [sys.executable, '-m', 'gnssrefl.stream2snr_cl',
                                          '-streams', str(self.path)],
                           environment(self.refl_code), log=self.log, heard=self._hear)
        self.running = wanted
        self.child.start()

    def _watch(self) -> None:
        while not self.stopping.wait(STREAMS_WATCH_SEC):
            try:
                self.sync()
            except Exception as error:  # the watch must outlive one bad pass
                self.error = f'{type(error).__name__}: {error}'

    def status(self, station: str) -> dict[str, Any]:
        """The process as one station sees it: its own lines and those naming no station."""
        with self.lock:
            child, error = self.child, self.error
            others = [f' {one}: ' for one in self.running if one != station]
        if child is None:
            return {'name': 'stream2snr', 'started': False, 'running': False,
                    'command': [], 'stderr': [error] if error else []}
        return child.status(lambda line: not any(one in line for one in others))

    def stop(self) -> None:
        self.stopping.set()
        with self.lock:
            if self.child is not None:
                self.child.stop()


class Session:
    """One station followed live: the engine over the file ``stream2snr`` writes."""

    def __init__(self, station: str, igs: str, run_dir: Path, resume_from: Path | None,
                 refl_code: Path, streams: Streams, *,
                 mountpoint: str | None = None, caster: str | None = None,
                 env: dict[str, str] | None = None):
        self.station = station.lower()
        self.igs = igs
        self.mountpoint = mountpoint or mountpoint_for(igs)
        self.caster = caster or streams.caster
        self.run_dir = Path(run_dir)
        self.resume_from = None if resume_from is None else Path(resume_from)
        self.refl_code = Path(refl_code)
        self.streams = streams
        self.state = 'starting'
        self.message = ''
        self.started_at = time.time()
        self.started_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.engine = Child('engine', self._engine_command(),
                            {**engines.current().environment(environment(self.refl_code)), **(env or {})},
                            log=self.run_dir / 'engine.log', fed=True)

    # -- the command -------------------------------------------------------

    def _engine_command(self) -> list[str]:
        argv = [*engines.current().run_command(), self.station, '--output-dir', str(self.run_dir)]
        if self.resume_from is not None:
            argv += ['--resume-from', str(self.resume_from)]
        return argv

    def _feed_from(self) -> float:
        """Where the engine's rows start: its cursor, or now, less the history it asks for."""
        cursor = time.time()
        if self.resume_from is not None:
            try:
                cursor = float(read_checkpoint(self.resume_from)['cursor']['event_time_ns']) / 1e9
            except (OSError, ValueError, KeyError, TypeError):
                pass
        return cursor - engines.current().history_hours * 3600.0

    def snr_path(self) -> Path:
        day = today_utc()
        return stream_path(self.refl_code, self.station, day.year, day.timetuple().tm_yday)

    # -- running -----------------------------------------------------------

    def run(self) -> None:
        try:
            self._run()
        except Exception as error:  # a session must never take the server down
            self._settle('failed', f'{type(error).__name__}: {error}')
        finally:
            self.engine.stop()
            # a station that fails keeps its stream, so the engine started
            # for it next finds every row written meanwhile
            if self.cancelled.is_set():
                self.streams.drop(self.station)

    def _run(self) -> None:
        self.streams.want(self.station, self.mountpoint, self.caster)
        if not self._wait_for_stream():
            return
        self.engine.start()
        rows = feed.Feed(self.refl_code, self.station, self._feed_from())
        threading.Thread(target=feed.pump, daemon=True,
                         args=(rows.follow(self.cancelled), self.engine.process.stdin)).start()
        with self.lock:
            self.state = 'running'
        while not self.cancelled.wait(WATCH_INTERVAL_SEC):
            if not self.engine.alive():
                code = self.engine.process.returncode
                return self._settle('stopped' if code == 0 else 'failed',
                                    f'the engine exited {code}: {self.engine.tail()}')
            problem = self.streams.problem(self.station)
            if problem:
                return self._settle('failed', f'stream2snr: {problem}')
        self._settle('stopped', f'stopped after {span_text(time.time() - self.started_at)}')

    def _wait_for_stream(self) -> bool:
        """Wait for the SNR file: stream2snr opens it once it has an orbit."""
        deadline = time.time() + STREAM_READY_SEC
        while time.time() < deadline:
            if self.cancelled.is_set():
                self._settle('stopped', 'stopped before the stream opened')
                return False
            problem = self.streams.problem(self.station)
            if problem:
                self._settle('failed', f'stream2snr: {problem}')
                return False
            if self.snr_path().exists():
                return True
            time.sleep(STREAM_POLL_SEC)
        self._settle('failed', f'stream2snr opened no SNR file within {STREAM_READY_SEC:.0f} s')
        return False

    def cancel(self) -> None:
        """Stop the engine; its station leaves the stream once it has gone."""
        self.cancelled.set()
        with self.lock:
            if self.state in ('starting', 'running'):
                self.state = 'stopping'
        self.engine.stop()

    def _settle(self, state: str, message: str) -> None:
        with self.lock:
            self.state = state
            self.message = message

    def status(self) -> dict[str, Any]:
        with self.lock:
            state, message = self.state, self.message
        return {
            'state': state, 'message': message, 'station': self.station, 'igs': self.igs,
            'mountpoint': self.mountpoint, 'caster': self.caster,
            'run': self.run_dir.name, 'run_dir': str(self.run_dir),
            'resume_from': None if self.resume_from is None else str(self.resume_from), 'sp3': self.streams.orbit,
            'started_utc': self.started_utc, 'snr_path': str(self.snr_path()),
            'children': {'stream2snr': self.streams.status(self.station),
                         'engine': self.engine.status()},
        }


def _engine_commands() -> list[tuple[int, list[str]]]:
    """The pid and command line of each live engine process on this machine."""
    try:
        entries = list(Path('/proc').iterdir())
    except OSError:  # not a Linux process table, so nothing can be said
        return []
    found: list[tuple[int, list[str]]] = []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            argv = entry.joinpath('cmdline').read_bytes().split(b'\0')
        except OSError:  # it exited while we were looking
            continue
        words = [one.decode('utf-8', 'replace') for one in argv if one]
        if engines.current().station_of(words) is not None:
            found.append((int(entry.name), words))
    return found


def streaming_pids(station: str, runs_root: Path) -> list[int]:
    """Engines already running this station into these runs, whoever started them.

    Read from the process table rather than this server's sessions, because a
    child can outlive the server that started it and two engines over one run
    directory interleave their writes and duplicate records.  An engine writing
    somewhere else, such as a benchmark's, is not counted."""
    code = station.lower()
    inside = str(Path(runs_root).resolve()) + '/'
    return sorted(pid for pid, words in _engine_commands()
                  if code in words and any(one.startswith(inside) for one in words))


def streaming_stations(runs_root: Path) -> set[str]:
    """The stations an engine is streaming into these runs, whoever started it."""
    inside = str(Path(runs_root).resolve()) + '/'
    found: set[str] = set()
    for _, words in _engine_commands():
        if any(one.startswith(inside) for one in words):
            found.add(engines.current().station_of(words))
    return found


class LiveSessions:
    """The live sessions, one per station.

    Each is an engine over its own SNR file and its own run directory, and one
    ``stream2snr`` process writes the files of them all.  A station streams
    once at a time, because two engines must not write the same run."""

    BUSY = ('starting', 'running', 'stopping')

    def __init__(self, refl_code: Path, runs_root: Path):
        self.refl_code = Path(refl_code)
        self.runs_root = Path(runs_root)
        self.streams = Streams(self.refl_code, self.refl_code.parent / 'stream2snr.log')
        self.sessions: dict[str, Session] = {}
        self.lock = threading.Lock()

    def start(self, station: str, igs: str, *, run: str | None = None,
              mountpoint: str | None = None, caster: str | None = None,
              env: dict[str, str] | None = None) -> Session:
        station = station.lower()
        with self.lock:
            held = self.sessions.get(station)
            if held is not None and held.state in self.BUSY:
                raise RuntimeError(f'{station} is already streaming')
            stray = streaming_pids(station, self.runs_root)
            if stray:
                raise RuntimeError(
                    f'{station} is already being streamed by pid '
                    + ', '.join(str(one) for one in stray)
                    + ', which this server does not own; stop it first, or two '
                    'engines will write one run directory'
                )
            target_mountpoint = mountpoint or (mountpoint_for(igs) if igs else '')
            if not target_mountpoint:
                raise ValueError(f'{station} has no mountpoint or IGS name')
            target_caster = caster or self.streams.caster
            station_config(self.refl_code, station)
            caster_entry(self.refl_code, target_caster)
            try:
                resume = checkpoint_for(self.runs_root, station, run)
            except ValueError:
                if engines.current().bootstrap_days:
                    raise
                resume = None  # the engine needs no bootstrap, so it starts from the SNR on disk
            run_dir = (Path(self.runs_root) / run_name(station) if resume is None
                       else live_run_dir(self.runs_root, station, resume))
            session = Session(station, igs, run_dir, resume,
                              self.refl_code, self.streams,
                              mountpoint=target_mountpoint, caster=target_caster, env=env)
            self.sessions[station] = session
        threading.Thread(target=session.run, daemon=True).start()
        return session

    def held(self, station: str = '') -> Session | None:
        """The named station's session, or the only one when none is named."""
        if station:
            return self.sessions.get(station.lower())
        busy = [one for one in self.sessions.values() if one.state in self.BUSY]
        if len(busy) == 1:
            return busy[0]
        return None if busy else next(iter(self.sessions.values()), None)

    def status(self, station: str = '') -> dict[str, Any]:
        session = self.held(station)
        if session is not None:
            return session.status()
        return {'state': 'idle', 'station': station.lower()} if station else {'state': 'idle'}

    def all(self) -> list[dict[str, Any]]:
        """Every session this server has started, newest first."""
        return [one.status() for one in reversed(list(self.sessions.values()))]

    def stop_all(self, timeout_sec: float = 20.0) -> None:
        """Cancel every session and wait for it, so none outlives the server.

        A session that fails to stop does not keep the rest from being
        stopped.  An orphaned engine would keep writing its run directory, and
        the next server would start a second one over it."""
        for session in list(self.sessions.values()):
            if session.state in self.BUSY:
                try:
                    session.cancel()
                except Exception:  # the next one still has to be stopped
                    pass
        deadline = time.monotonic() + float(timeout_sec)
        while time.monotonic() < deadline:
            if not any(one.state in self.BUSY for one in self.sessions.values()):
                break
            time.sleep(0.2)
        self.streams.stop()

    def stop(self, station: str = '') -> dict[str, Any]:
        session = self.held(station)
        if session is not None:
            session.cancel()
        return self.status(station)
