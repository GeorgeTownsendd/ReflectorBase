"""Fetch a station's SNR files for a range of days, and optionally process them.

``gnssrefl.rinex2snr_cl`` runs in a subprocess one day at a time, so the page can
watch the range advance and stations can download independently.  Success is the
SNR file appearing rather than anything the command printed.  Geoscience
Australia serves these stations as RINEX 3, which gnssrefl selects on the
nine-character IGS name rather than the four-character code.

A bootstrap is the same job with a second phase: once the range is on disk it is
replayed through the engine, which ``bootstrap.py`` runs as a subprocess.
Stations have independent jobs and subprocesses; stopping one does not stop the
others.
"""

from __future__ import annotations

import fcntl
import ftplib
import gzip
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import bootstrap, live, open_url


#: The most days one job may cover; each day is a download.
MAX_DAYS = 400

#: Geoscience Australia serves the RINEX. GFZ's multi-GNSS rapid orbit carries
#: GPS, GLONASS, Galileo, BeiDou and QZSS and publishes a day behind, but drops
#: the odd day, so Wuhan's near-real-time orbit follows it for that day alone.
ARCHIVE = 'ga'
ORBITS = ('gnss', 'wum2')
ORBIT = ORBITS[0]

#: CDDIS rehosts both orbits and serves them in seconds, so the cache is filled
#: from there before gnssrefl, whose own downloads can stall without end.
CDDIS_HOST = 'gdc.cddis.eosdis.nasa.gov'
CDDIS_ANONYMOUS_PASSWD = 'anonymous@example.com'
GPS_EPOCH = date(1980, 1, 6)
#: The longest one read on an orbit download may wait before the attempt fails.
ORBIT_READ_TIMEOUT_SEC = 60
ORBIT_TRIES = 3
#: How long a caller waits for another to finish downloading the same orbit.
ORBIT_LOCK_WAIT_SEC = 600

#: Wuhan's near-real-time orbit spans two days from the day before the one asked
#: for, and gnssrefl uses that naming from this date on.
WUM_NRT_FROM = date(2024, 7, 5)
SAMPLE_RATE = 30
SNR_TYPE = 66
RATES = {'low': 30, 'high': 1}
NOAA_CORS = 'https://noaa-cors-pds.s3.amazonaws.com/rinex'


def day_range(start: date, stop: date) -> list[tuple[int, int]]:
    """Every (year, day of year) from one date to another, both included."""
    if stop < start:
        raise ValueError('the range ends before it starts')
    days = (stop - start).days + 1
    if days > MAX_DAYS:
        raise ValueError(f'{days} days is more than the {MAX_DAYS} a job may cover')
    return [((start + timedelta(days=step)).year, (start + timedelta(days=step)).timetuple().tm_yday)
            for step in range(days)]


def snr_path(refl_code: Path, station: str, year: int, doy: int) -> Path | None:
    """The SNR file for one day, gzipped or not, or None if it is not there."""
    stem = f'{station.lower()}{doy:03d}0.{year % 100:02d}.snr{SNR_TYPE}'
    directory = refl_code / str(year) / 'snr' / station.lower()
    for candidate in (directory / stem, directory / f'{stem}.gz'):
        if candidate.is_file():
            return candidate
    return None


def snr_sample_interval(path: Path) -> float | None:
    """The seconds between the first two distinct epochs of an SNR file, or None."""
    opener = gzip.open if path.suffix == '.gz' else open
    first = None
    with opener(path, 'rt') as stream:
        for line in stream:
            fields = line.split()
            if len(fields) < 4:
                continue
            try:
                epoch = float(fields[3])
            except ValueError:
                continue
            if first is None:
                first = epoch
            elif epoch != first:
                return epoch - first
    return None


def snr_has_rate(path: Path, rate: str) -> bool:
    """Return whether an existing SNR day has the selected bootstrap cadence."""
    try:
        interval = snr_sample_interval(path)
    except (OSError, EOFError):
        return False
    return interval is not None and abs(interval - RATES[rate]) < 0.1


def use_environment(refl_code: Path) -> None:
    """Point gnssrefl at this instance's data, if nothing else has."""
    for name, value in (('REFL_CODE', refl_code), ('EXE', refl_code / 'exe'),
                        ('ORBITS', refl_code / 'orbits')):
        os.environ.setdefault(name, str(value))


def wum_nrt_name(day: date) -> str | None:
    """The near-real-time orbit gnssrefl looks for to convert this day, or None
    when the day predates that naming."""
    if day < WUM_NRT_FROM:
        return None
    before = day - timedelta(days=1)
    return (f'WUM0MGXNRT_{before.year:04d}{before.timetuple().tm_yday:03d}0000'
            '_02D_05M_ORB.SP3')


def gfz_rapid_name(day: date) -> str:
    """GFZ's multi-GNSS rapid orbit for one day, as gnssrefl looks for it in the cache."""
    return f'GFZ0MGXRAP_{day.year:04d}{day.timetuple().tm_yday:03d}0000_01D_05M_ORB.SP3'


def orbit_place(refl_code: Path, orbit: str, day: date) -> tuple[Path, str] | None:
    """Where gnssrefl looks for the orbit that converts this day, and its path on
    CDDIS; None for a day the product does not cover."""
    if orbit == 'gnss':
        name, epoch = gfz_rapid_name(day), day
    elif orbit == 'wum2':
        name, epoch = wum_nrt_name(day), day - timedelta(days=1)
        if name is None:
            return None
    else:
        return None
    week = (epoch - GPS_EPOCH).days // 7
    cached = refl_code / 'orbits' / f'{epoch.year:04d}' / 'sp3' / name
    return cached, f'/gnss/products/{week}/{name}.gz'


def fetch_orbit_file(remote: str, out: Path) -> None:
    """Copy one gzipped product from CDDIS; a read that waits too long raises."""
    ftps = ftplib.FTP_TLS(host=CDDIS_HOST, timeout=ORBIT_READ_TIMEOUT_SEC)
    try:
        ftps.login(user='anonymous', passwd=CDDIS_ANONYMOUS_PASSWD)
        ftps.prot_p()
        with open(out, 'wb') as stream:
            ftps.retrbinary(f'RETR {remote}', stream.write)
    finally:
        try:
            ftps.close()
        except Exception:
            pass


def _download_orbit(remote: str, cached: Path) -> bool:
    """One attempt: fetch, unpack and check beside the cache, then move it in whole."""
    handle = tempfile.NamedTemporaryFile(dir=cached.parent, prefix=cached.name + '.',
                                         suffix='.gz.tmp', delete=False)
    packed = Path(handle.name)
    handle.close()
    unpacked = packed.with_suffix('.sp3tmp')
    try:
        fetch_orbit_file(remote, packed)
        with gzip.open(packed, 'rb') as source, open(unpacked, 'wb') as out:
            shutil.copyfileobj(source, out)
        with open(unpacked, 'rb') as check:
            if check.read(1) != b'#':
                return False
        os.replace(unpacked, cached)
        return True
    except Exception:
        return False
    finally:
        packed.unlink(missing_ok=True)
        unpacked.unlink(missing_ok=True)


def ensure_orbit(refl_code: Path, orbit: str, day: date) -> Path | None:
    """The cached orbit that converts this day, fetched once if it is not there.

    One thread or process downloads it while any other asking for the same file
    waits on its lock and then finds it in the cache.  Each read on the
    connection is timed, so a stalled transfer fails and is tried again rather
    than hanging.  None when it could not be had, which leaves gnssrefl to try.
    """
    place = orbit_place(refl_code, orbit, day)
    if place is None:
        return None
    cached, remote = place
    if cached.is_file():
        return cached
    cached.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + ORBIT_LOCK_WAIT_SEC
    with open(cached.with_name(cached.name + '.lock'), 'a') as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if cached.is_file():
                    return cached
                if time.monotonic() > deadline:
                    return None
                time.sleep(0.5)
        try:
            for _ in range(ORBIT_TRIES):
                if cached.is_file() or _download_orbit(remote, cached):
                    return cached
            return None
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


#: The programs gnssrefl needs to turn an archive's RINEX into SNR files.
TOOLS = ('CRX2RNX', 'gfzrnx')


#: Where gnssrefl publishes the gfzrnx program, and the Hatanaka source it compiles CRX2RNX from.
GNSSREFL_PROGRAMS = 'https://kristinemlarson.github.io/gnssrefl/'
CRX2RNX_SOURCE = 'https://raw.githubusercontent.com/kristinemlarson/gnssrefl/master/docs/crx2rnx.c'
INSTALL_HELP = 'https://gnssrefl.readthedocs.io/en/latest/pages/README_install.html'


def _fetch_program(url: str, target: Path) -> None:
    """Download one program to ``target`` and make it executable; a failure leaves nothing."""
    temporary = target.with_name(target.name + '.tmp')
    try:
        with open_url(url, timeout=120) as response, temporary.open('wb') as out:
            shutil.copyfileobj(response, out)
        temporary.chmod(0o755)
        temporary.replace(target)
    except OSError:
        temporary.unlink(missing_ok=True)


def _compile_crx2rnx(target: Path) -> None:
    """Compile CRX2RNX from the source gnssrefl keeps, when there is a C compiler."""
    compiler = shutil.which('gcc') or shutil.which('cc')
    if compiler is None:
        return
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / 'crx2rnx.c'
        _fetch_program(CRX2RNX_SOURCE, source)
        built = Path(folder) / 'CRX2RNX'
        if source.is_file():
            subprocess.run([compiler, '-ansi', '-O2', str(source), '-o', str(built)],
                           capture_output=True, timeout=300)
        if built.is_file():
            shutil.copy2(built, target)


def ensure_tools(refl_code: Path) -> None:
    """Install gnssrefl's conversion programs into ``EXE`` when they are not there.

    gnssrefl's own installer is tried first. It stops at the first program it
    cannot download, so whatever is still missing is then fetched or compiled
    here. Raises RuntimeError naming the programs that could not be installed."""
    exe = Path(refl_code) / 'exe'

    def missing() -> list[str]:
        return [name for name in TOOLS if not (exe / name).is_file()]

    if not missing():
        return
    exe.mkdir(parents=True, exist_ok=True)
    system = 'linux64'
    if sys.platform == 'darwin':
        system = 'mac-newchip' if platform.machine() == 'arm64' else 'macos'
    try:
        # the installer downloads into the folder it is run in
        with tempfile.TemporaryDirectory() as folder:
            subprocess.run([sys.executable, '-m', 'gnssrefl.installexe_cl', system], cwd=folder,
                           env=live.environment(refl_code), capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        pass
    if 'CRX2RNX' in missing():
        _compile_crx2rnx(exe / 'CRX2RNX')
    if 'gfzrnx' in missing():
        name = 'gfzrnx_osxarm64' if system == 'mac-newchip' else f'gfzrnx.{system}.e'
        _fetch_program(GNSSREFL_PROGRAMS + name, exe / 'gfzrnx')
    if missing():
        raise RuntimeError(
            f'could not install {" and ".join(missing())}, which gnssrefl needs to read the archive. '
            f'Put {"it" if len(missing()) == 1 else "them"} in {exe} (CRX2RNX is compiled, so a C '
            f'compiler such as gcc must be installed). See {INSTALL_HELP}')


def compress_snr(path: Path) -> Path:
    """Gzip an uncompressed SNR file in place and return the compressed path."""
    if path.suffix == '.gz':
        return path
    target = Path(f'{path}.gz')
    with path.open('rb') as src, gzip.open(target, 'wb', compresslevel=6) as dst:
        shutil.copyfileobj(src, dst)
    path.unlink()
    return target


def fetch_noaa_cors(station: str, year: int, doy: int, refl_code: Path, *,
                    orbit: str = ORBIT, timeout: int = 1800) -> None:
    """Download one RINEX file from NOAA's public CORS S3 bucket and convert it with gnssrefl."""
    sta = station.lower()
    yy = f'{year % 100:02d}'
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        local: Path | None = None
        for ext in (f'{yy}o.gz', f'{yy}d.gz'):
            name = f'{sta}{doy:03d}0.{ext}'
            url = f'{NOAA_CORS}/{year}/{doy:03d}/{sta}/{name}'
            try:
                with open_url(url, timeout=60) as resp:
                    raw = work / name[:-3]
                    with gzip.GzipFile(fileobj=resp) as src, raw.open('wb') as dst:
                        shutil.copyfileobj(src, dst)
                    local = raw
                    break
            except OSError:
                continue
        if local is None:
            return
        subprocess.run(
            [sys.executable, '-m', 'gnssrefl.rinex2snr_cl', sta, str(year), str(doy),
             '-nolook', 'True', '-orb', orbit, '-snr', str(SNR_TYPE)],
            cwd=work, env=live.environment(refl_code), stdin=subprocess.DEVNULL,
            capture_output=True, text=True, timeout=timeout)


def ensure_day(refl_code: Path, station: str, day: date, *, igs: str = '',
               archive: str = ARCHIVE, orbit: str = ORBIT, rate: str = 'low',
               compress: bool = True, timeout: int = 1800) -> Path | None:
    """Ensure one day's SNR file is on disk, fetching via gnssrefl when absent."""
    year, doy = day.year, day.timetuple().tm_yday
    existing = snr_path(refl_code, station, year, doy)
    if existing is not None:
        return existing
    if archive == 'none':
        return None
    ensure_tools(refl_code)
    ensure_orbit(refl_code, orbit, day)
    if archive == 'noaa-cors':
        fetch_noaa_cors(station, year, doy, refl_code, orbit=orbit, timeout=timeout)
    else:
        targets = [igs] if igs else []
        if not targets or targets[0].lower() != station.lower():
            targets.append(station)
        for target in targets:
            subprocess.run(
                [sys.executable, '-m', 'gnssrefl.rinex2snr_cl', target, str(year), str(doy),
                 '-archive', archive, '-orb', orbit, '-rate', rate,
                 '-samplerate', str(RATES[rate]), '-snr', str(SNR_TYPE)],
                env=live.environment(refl_code), stdin=subprocess.DEVNULL,
                capture_output=True, text=True, timeout=timeout)
            if snr_path(refl_code, station, year, doy) is not None:
                break
    found = snr_path(refl_code, station, year, doy)
    if found is None:
        return None
    return compress_snr(found) if compress else found


def fetch_day(job: 'Job', year: int, doy: int, orbit: str = ORBIT) -> str:
    """Run one isolated, single-core RINEX conversion and return its output."""
    command = [sys.executable, '-m', 'gnssrefl.rinex2snr_cl', job.igs,
               str(year), str(doy), '-archive', job.archive, '-orb', orbit,
               '-rate', job.rate, '-samplerate', str(RATES[job.rate]),
               '-snr', str(SNR_TYPE), '-par', '1', '-timeout', '120']
    if job.overwrite:
        command += ['-overwrite', 'T']
    log_dir = job.refl_code / 'logs/downloads' / job.station
    work_dir = log_dir / 'work' / f'{year}_{doy:03d}'
    work_dir.mkdir(parents=True, exist_ok=True)
    process = subprocess.Popen(command, cwd=work_dir, env=live.environment(job.refl_code),
                               stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    with job.lock:
        job.process = process
    if job.cancelled.is_set():
        process.terminate()
    try:
        output, _ = process.communicate(timeout=600)
    except subprocess.TimeoutExpired:
        process.kill()
        output, _ = process.communicate()
        output += '\nDownload/conversion exceeded ten minutes and was stopped.\n'
    return output


def failures_path(refl_code: Path, station: str) -> Path:
    """The file that names the days of a station no archive file could be made for."""
    return Path(refl_code) / 'logs' / 'downloads' / station.lower() / 'failed.json'


def read_failures(refl_code: Path, station: str) -> dict[str, dict[str, Any]]:
    """The days whose download failed, by date, each with when it was tried, at what rate and what was said."""
    try:
        days = json.loads(failures_path(refl_code, station).read_text()).get('days')
    except (OSError, ValueError, AttributeError):
        return {}
    return days if isinstance(days, dict) else {}


def note_failure(refl_code: Path, station: str, day: date, rate: str | None, note: str = '') -> None:
    """Record that a day's download failed, or with no ``rate`` that the day has since been made."""
    days = read_failures(refl_code, station)
    if rate is None:
        if days.pop(day.isoformat(), None) is None:
            return
    else:
        days[day.isoformat()] = {'tried': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'),
                                 'rate': rate, 'note': note}
    path = failures_path(refl_code, station)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps({'days': dict(sorted(days.items()))}, indent=1) + '\n')
    temporary.replace(path)


class Job:
    """One station's range of days, fetched in the background."""

    def __init__(self, station: str, igs: str, start: date, stop: date, refl_code: Path,
                 processing: bootstrap.Processing | None = None, stream_after: bool = False,
                 rate: str = 'low', overwrite: bool = False, archive: str = ARCHIVE,
                 newest: Callable[[], date] | None = None, days: list[date] | None = None):
        self.station = station.lower()
        self.igs = igs
        self.start = start
        self.stop = stop
        self.refl_code = refl_code
        self.processing = processing
        self.stream_after = stream_after
        if rate not in RATES:
            raise ValueError(f'bootstrap rate must be one of {", ".join(RATES)}')
        self.rate = rate
        self.overwrite = bool(overwrite)
        self.archive = archive
        self.newest = newest
        # every day of the range, or only the days named, which need not follow one another
        if days is not None and len(days) > MAX_DAYS:
            raise ValueError(f'{len(days)} days is more than the {MAX_DAYS} a job may cover')
        self.days = [{'year': year, 'doy': doy, 'state': 'waiting'}
                     for year, doy in (day_range(start, stop) if days is None else
                                       [(one.year, one.timetuple().tm_yday) for one in sorted(set(days))])]
        self.phase = 'downloading'
        self.state = 'running'
        self.message = ''
        self.started_utc = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        self.cancelled = threading.Event()
        self.lock = threading.Lock()
        self.process: subprocess.Popen[str] | None = None

    # -- running -----------------------------------------------------------

    def run(self) -> None:
        try:
            self.save_status()
            self._run()
        finally:
            self.save_status()

    def save_status(self) -> None:
        directory = self.refl_code / 'logs/downloads' / self.station
        directory.mkdir(parents=True, exist_ok=True)
        temporary = directory / 'status.tmp'
        temporary.write_text(json.dumps(self.status()))
        temporary.replace(directory / 'status.json')

    def _run(self) -> None:
        try:
            ensure_tools(self.refl_code)
            for day in self.days:
                if self.cancelled.is_set():
                    break
                self._fetch(day)
                self.save_status()
            if self.processing is not None and not self.cancelled.is_set():
                downloaded = self.downloaded()
                if self.rate == 'high' and not downloaded:
                    with self.lock:
                        self.state = 'failed'
                        self.message = 'high rate coverage not found for bootstrap period'
                    return
                with self.lock:
                    self.phase = 'processing'
                self.processing.run(downloaded)
                self._catch_up()
        except Exception as error:  # a job must never take the server down
            with self.lock:
                self.state = 'failed'
                self.message = f'{type(error).__name__}: {error}'
            return
        with self.lock:
            if self.processing is not None and self.processing.state != 'waiting':
                self.state = self.processing.state
                self.message = self.processing.message
            elif self.cancelled.is_set():
                self.state = 'cancelled'
            else:
                self.state = 'done'

    def _catch_up(self) -> None:
        """Fetch and replay the days the archive gained while the run was processed.

        A day at the end that was not yet published is asked for again, and the
        loop goes round once more if the date turned while it worked."""
        while (self.newest is not None and self.processing is not None
               and self.processing.state == 'done' and not self.cancelled.is_set()):
            newest = self.newest()
            done = self.downloaded()
            if not done:
                return
            last = done[-1]
            with self.lock:
                retry = [day for day in self.days
                         if day['state'] == 'missing' and (day['year'], day['doy']) > last]
                fresh = [{'year': year, 'doy': doy, 'state': 'waiting'}
                         for year, doy in (day_range(self.stop + timedelta(days=1), newest)
                                           if newest > self.stop else [])]
                if not retry and not fresh:
                    return
                for day in retry:
                    day['state'] = 'waiting'
                self.days.extend(fresh)
                self.stop = max(self.stop, newest)
                self.phase = 'catching up'
            for day in [*retry, *fresh]:
                if self.cancelled.is_set():
                    return
                self._fetch(day)
                self.save_status()
            arrived = [pair for pair in self.downloaded() if pair > last]
            if not arrived:
                return
            self.processing.extend(arrived)
            if not fresh:
                return

    def downloaded(self) -> list[tuple[int, int]]:
        """The days whose SNR file is on disk, whether it was fetched or already there."""
        with self.lock:
            return [(day['year'], day['doy']) for day in self.days
                    if day['state'] in ('present', 'made')]

    def _fetch(self, day: dict[str, Any]) -> None:
        year, doy = day['year'], day['doy']
        existing = snr_path(self.refl_code, self.station, year, doy)
        if existing is not None and (
            not self.overwrite or snr_has_rate(existing, self.rate)
        ):
            with self.lock:
                day['state'] = 'present'
            return
        with self.lock:
            day['state'] = 'fetching'
        when = date(year, 1, 1) + timedelta(days=doy - 1)
        transcript: list[str] = []
        used = None
        try:
            for orbit in ORBITS:
                ensure_orbit(self.refl_code, orbit, when)
                transcript.append(f'=== orbit {orbit} ===')
                try:
                    transcript.append(fetch_day(self, year, doy, orbit))
                except OSError as error:
                    transcript.append(f'{type(error).__name__}: {error}')
                if snr_path(self.refl_code, self.station, year, doy) is not None:
                    used = orbit
                    break
                if self.cancelled.is_set():
                    break
        finally:
            with self.lock:
                self.process = None
        output = '\n'.join(transcript)
        log_dir = self.refl_code / 'logs/downloads' / self.station
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f'{year}_{doy:03d}.log').write_text(output)
        lines = [line.strip() for line in output.splitlines() if line.strip()]
        with self.lock:
            day['state'] = 'made' if used else 'missing'
            if not used:
                day['note'] = (lines[-1] if lines else 'no SNR file was written')[:200]
            elif used != ORBITS[0]:
                day['note'] = f'orbit {used}'
        # A day that could not be made is written down, so it can be seen and tried again; one that
        # was stopped half way is not a failure, and one made at last is no longer one.
        if used:
            note_failure(self.refl_code, self.station, when, None)
        elif not self.cancelled.is_set():
            note_failure(self.refl_code, self.station, when, self.rate, day.get('note', ''))

    def cancel(self) -> None:
        """Stop before the next day, terminate the running conversion and cancel the replay."""
        self.cancelled.set()
        with self.lock:
            process = self.process
        if process is not None and process.poll() is None:
            process.terminate()
        if self.processing is not None:
            self.processing.cancel()

    # -- reporting ---------------------------------------------------------

    def status(self) -> dict[str, Any]:
        with self.lock:
            counts: dict[str, int] = {}
            for day in self.days:
                counts[day['state']] = counts.get(day['state'], 0) + 1
            settled = sum(counts.get(state, 0) for state in ('present', 'made', 'missing'))
            return {
                'state': self.state,
                'phase': self.phase,
                'station': self.station,
                'igs': self.igs,
                'start': self.start.isoformat(),
                'stop': self.stop.isoformat(),
                'started_utc': self.started_utc,
                'total': len(self.days),
                'settled': settled,
                'counts': counts,
                'message': self.message,
                'archive': self.archive,
                'orbit': ORBIT,
                'rate': self.rate,
                'sample_rate_sec': RATES[self.rate],
                'stream_after': self.stream_after,
                'days': [dict(day) for day in self.days],
                'processing': self.processing.status() if self.processing else None,
            }


class Downloads:
    """Independent bootstrap jobs, at most one for each station."""

    def __init__(self, refl_code: Path, runs_root: Path | None = None):
        self.refl_code = refl_code
        self.runs_root = Path(runs_root) if runs_root is not None else refl_code.parent / 'runs'
        self.jobs: dict[str, Job] = {}
        self.lock = threading.Lock()
        use_environment(refl_code)

    def start(self, station: str, igs: str, start: date, stop: date,
              processing: bootstrap.Processing | None = None, stream_after: bool = False,
              rate: str = 'low', overwrite: bool = False,
              newest: Callable[[], date] | None = None, days: list[date] | None = None) -> Job:
        with self.lock:
            station = station.lower()
            held = self.jobs.get(station)
            if held is not None and held.state == 'running':
                raise RuntimeError(f'{station} is already {held.phase}')
            job = Job(station, igs, start, stop, self.refl_code, processing,
                      stream_after, rate, overwrite, newest=newest, days=days)
            self.jobs[station] = job
        threading.Thread(target=job.run, daemon=True).start()
        return job

    def bootstrap(self, station: str, igs: str, start: date, stop: date,
                  stream_after: bool = False,
                  rate: str = 'low', newest: Callable[[], date] | None = None,
                  env: dict[str, str] | None = None) -> Job:
        """Download the range, then replay it into a run directory named for it.

        ``stream_after`` records that the live service will stream when this finishes.
        ``newest`` names the latest day worth holding, so days published while the
        range was processed are replayed onto the run before it is handed on.
        """
        run_dir = self.runs_root / bootstrap.run_name(station, start, stop)
        bootstrap.refuse_existing(run_dir)
        return self.start(station, igs, start, stop,
                          bootstrap.Processing(run_dir, station, self.refl_code, env=env),
                          stream_after, rate, True, newest)

    def status(self, station: str = '') -> dict[str, Any]:
        job = self.jobs.get(station.lower()) if station else None
        if job is not None:
            return job.status()
        path = self.refl_code / 'logs/downloads' / station.lower() / 'status.json'
        if station and path.is_file():
            saved = json.loads(path.read_text())
            if saved['state'] == 'running':
                saved.update(state='interrupted', message='Server stopped during bootstrap; retry to reuse downloaded days.')
            return saved
        return {'state': 'idle'}

    def cancel(self, station: str) -> dict[str, Any]:
        station = station.lower()
        job = self.jobs.get(station)
        if job is not None:
            job.cancel()
        return self.status(station)

    def cancel_all(self) -> None:
        for job in list(self.jobs.values()):
            job.cancel()
