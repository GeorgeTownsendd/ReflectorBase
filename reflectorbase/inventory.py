"""Say what data the working folder holds for a station, and what is known of how it was made.

Nothing is written here. The SNR files, the orbits and the station files are
gnssrefl's, and what made a file is read back from the logs that were written
beside it: gnssrefl's translation log, the transcript ReflectorBase keeps of a
download, and the log of ``stream2snr``. Where none of them speaks of a file,
its provenance is unknown, and it is reported as unknown rather than guessed.
"""

from __future__ import annotations

import gzip
import json
import math
import re
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator

#: A station's folder name: four letters or digits, lower case.
STATION = re.compile(r'^[a-z0-9]{4}$')
#: An SNR day file of either kind, compressed or not.
SNR_FILE = re.compile(r'^(?P<station>[a-z0-9]{4})(?P<doy>\d{3})0\.(?P<yy>\d{2})\.snr(?P<type>\d{2})'
                      r'(?P<stream>\.rt)?(?P<gz>\.gz)?$')
#: A long-named SP3 orbit: product, start as year, day of year, hour and minute, then its span.
ORBIT_FILE = re.compile(r'^(?P<product>[A-Z0-9]{10})_(?P<year>\d{4})(?P<doy>\d{3})(?P<hour>\d{2})(?P<minute>\d{2})'
                        r'_(?P<span>\d{2})(?P<unit>[DH])_\d{2}[MS]_ORB\.SP3(?P<gz>\.gz)?$')
#: What each orbit product is, and whether it describes the day it was used for or predicts it.
ORBIT_PRODUCTS = {
    'GFZ0MGXRAP': ('GFZ multi-GNSS rapid', 'rapid', 'computed after the day, from observations'),
    'GBM0MGXRAP': ('GFZ multi-GNSS rapid, under its earlier name', 'rapid', 'computed after the day, from observations'),
    'GFZ0OPSULT': ('GFZ ultra-rapid', 'ultra', 'partly a prediction of the hours after its start'),
    'WUM0MGXNRT': ('Wuhan near-real-time', 'near real time', 'partly a prediction of the hours after its start'),
    'WUM0MGXULT': ('Wuhan ultra-rapid', 'ultra', 'partly a prediction of the hours after its start'),
    'GFZ0MGXFIN': ('GFZ multi-GNSS final', 'final', 'computed after the day, from observations'),
    'COD0MGXFIN': ('CODE multi-GNSS final', 'final', 'computed after the day, from observations'),
}
#: A log written this long before or after a file is taken to describe another making of it.
LOG_MATCH_SEC = 2 * 3600.0
#: The rows of an SNR file read to learn how fast satellites rise through the mask.
SAMPLE_ROWS = 200_000
#: The elevations a mask is taken to span where no station file gives them.
DEFAULT_ELEVATIONS = (5.0, 25.0)
#: The lines of a log served to the page at most.
LOG_LINES = 400


def _stamp(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _day(year: int, doy: int) -> date:
    return date(year, 1, 1) + timedelta(days=doy - 1)


class Cache:
    """What was read from a file, kept until the file changes."""

    def __init__(self) -> None:
        self.held: dict[tuple[str, str], tuple[tuple[int, int], Any]] = {}
        self.lock = threading.Lock()

    def get(self, kind: str, path: Path, read: Any) -> Any:
        try:
            stat = path.stat()
        except OSError:
            return None
        key, mark = (kind, str(path)), (stat.st_size, stat.st_mtime_ns)
        with self.lock:
            held = self.held.get(key)
        if held is not None and held[0] == mark:
            return held[1]
        value = read(path)
        with self.lock:
            self.held[key] = (mark, value)
        return value


CACHE = Cache()


# ------------------------------------------------------------------ SNR files

def _rows(path: Path) -> Iterator[list[str]]:
    opener = gzip.open if path.suffix == '.gz' else open
    with opener(path, 'rt', errors='replace') as stream:
        for line in stream:
            fields = line.split()
            if len(fields) >= 5:
                yield fields


def sample_interval(path: Path) -> float | None:
    """The seconds between the first two distinct epochs of an SNR file, or None."""
    first = None
    try:
        for fields in _rows(path):
            try:
                epoch = float(fields[3])
            except ValueError:
                continue
            if first is None:
                first = epoch
            elif epoch != first:
                return round(epoch - first, 3)
    except (OSError, EOFError):
        return None
    return None


def snr_files(refl_code: Path, station: str) -> dict[tuple[int, int], dict[str, Path]]:
    """Every SNR day file of a station, by (year, day of year) and then by kind.

    The kinds are ``archive``, a day made from an archived RINEX file, and
    ``stream``, a day written by ``stream2snr`` as the rows arrived."""
    found: dict[tuple[int, int], dict[str, Path]] = {}
    for year_dir in sorted(refl_code.glob('[12][0-9][0-9][0-9]')):
        folder = year_dir / 'snr' / station
        if not folder.is_dir():
            continue
        year = int(year_dir.name)
        for path in sorted(folder.iterdir()):
            named = SNR_FILE.match(path.name)
            if not named or named['station'] != station or int(named['yy']) != year % 100:
                continue
            kind = 'stream' if named['stream'] else 'archive'
            kinds = found.setdefault((year, int(named['doy'])), {})
            # an uncompressed file is the one being written, so it stands for the day
            if kind not in kinds or not named['gz']:
                kinds[kind] = path
    return found


def stations(refl_code: Path) -> dict[str, int]:
    """The stations with any SNR file, and how many days each holds."""
    counts: dict[str, set[tuple[int, int]]] = {}
    for year_dir in refl_code.glob('[12][0-9][0-9][0-9]'):
        snr = year_dir / 'snr'
        if not snr.is_dir():
            continue
        for folder in snr.iterdir():
            if not STATION.match(folder.name) or not folder.is_dir():
                continue
            for path in folder.iterdir():
                named = SNR_FILE.match(path.name)
                if named and named['station'] == folder.name:
                    counts.setdefault(folder.name, set()).add((int(year_dir.name), int(named['doy'])))
    return {station: len(days) for station, days in sorted(counts.items())}


# ----------------------------------------------------------------------- logs

def translation_log(refl_code: Path, station: str, year: int, doy: int) -> Path:
    """gnssrefl's own log of making one day's SNR file from RINEX."""
    return refl_code / 'logs' / station / str(year) / f'{doy:03d}_translation.txt.gen'


def download_log(refl_code: Path, station: str, year: int, doy: int) -> Path:
    """The transcript ReflectorBase keeps of fetching one day."""
    return refl_code / 'logs' / 'downloads' / station / f'{year}_{doy:03d}.log'


TRANSLATION_KEYS = {
    'Receiver rate': 'rate',
    'Decimation rate': 'decimation',
    'Archive': 'archive',
    'Orbit option': 'orbit_option',
}


def read_translation(path: Path) -> dict[str, Any]:
    """The settings gnssrefl's translation log names: the RINEX file, its archive, its rate and the orbit."""
    told: dict[str, Any] = {}
    try:
        with open(path, errors='replace') as stream:
            for number, line in enumerate(stream):
                if number > 60:
                    break
                rinex = re.search(r'Processing RINEX \d file directly:\s*(\S+)', line)
                if rinex:
                    told['rinex'] = rinex[1]
                orbit = re.match(r'File name\s+(\S+)', line)
                if orbit:
                    told['orbit'] = Path(orbit[1]).name
                key, _, value = line.partition(':')
                name = TRANSLATION_KEYS.get(key.strip())
                if name and value.strip():
                    told.setdefault(name, value.strip())
    except OSError:
        return {}
    return told


def read_download(path: Path) -> dict[str, Any]:
    """What a download transcript adds: the gnssrefl version and the orbit option that made the file."""
    told: dict[str, Any] = {}
    try:
        text = path.read_text(errors='replace')
    except OSError:
        return {}
    version = re.search(r'gnssrefl version:\s*(\S+)', text)
    if version:
        told['gnssrefl'] = version[1]
    options = re.findall(r'^=== orbit (\S+) ===$', text, re.M)
    if options:
        told['orbit_option'] = options[-1]
        if len(options) > 1:
            told['orbit_tried'] = options
    rinex = re.findall(r'Successful download:\s*(\S+)', text)
    if rinex:
        told['rinex_downloaded'] = rinex[-1]
    return told


STREAM_LINE = re.compile(r'^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \w+ (.*)$')


def read_stream_log(path: Path) -> dict[str, Any]:
    """What ``stream2snr`` said it wrote and which orbit it was using when.

    Its lines carry local time, which is turned to UTC as this machine reckons it."""
    files: dict[str, dict[str, Any]] = {}
    orbits: list[tuple[float, str]] = []
    mounts: dict[str, str] = {}
    for one in (path.with_name(path.name + '.1'), path):
        try:
            lines = one.read_text(errors='replace').splitlines()
        except OSError:
            continue
        for line in lines:
            found = STREAM_LINE.match(line)
            if not found:
                continue
            try:
                when = time.mktime(time.strptime(found[1], '%Y-%m-%d %H:%M:%S'))
            except (ValueError, OverflowError):
                continue
            said = found[2]
            orbit = re.match(r'using orbit (\S+)', said)
            if orbit:
                if not orbits or orbits[-1][1] != orbit[1]:
                    orbits.append((when, orbit[1]))
                continue
            joined = re.match(r'(\w{4}): connecting to (\S+)', said)
            if joined:
                mounts[joined[1]] = joined[2]
                continue
            wrote = re.match(r'(\w{4}): writing (\S+)', said)
            if wrote:
                entry = files.setdefault(Path(wrote[2]).name, {'opened': [], 'source': mounts.get(wrote[1])})
                entry['opened'].append(when)
                entry['source'] = mounts.get(wrote[1]) or entry['source']
    return {'files': files, 'orbits': orbits}


def _orbits_during(orbits: list[tuple[float, str]], start: float, stop: float) -> list[str]:
    """The orbits in use at any time between two instants, in the order they were taken up."""
    used: list[str] = []
    for index, (when, name) in enumerate(orbits):
        until = orbits[index + 1][0] if index + 1 < len(orbits) else float('inf')
        if when < stop and until > start and name not in used:
            used.append(name)
    return used


# --------------------------------------------------------------------- orbits

def describe_orbit(name: str) -> dict[str, Any]:
    """What an orbit file's name says of it: its product, when it starts and how long it runs."""
    named = ORBIT_FILE.match(name)
    if not named:
        return {'file': name, 'product': None, 'title': 'unrecognised orbit file', 'kind': 'unknown', 'note': ''}
    title, kind, note = ORBIT_PRODUCTS.get(named['product'], (named['product'], 'unknown', ''))
    start = datetime.combine(_day(int(named['year']), int(named['doy'])), datetime.min.time(), timezone.utc)
    start += timedelta(hours=int(named['hour']), minutes=int(named['minute']))
    hours = int(named['span']) * (24 if named['unit'] == 'D' else 1)
    return {'file': name, 'product': named['product'], 'title': title, 'kind': kind, 'note': note,
            'start': start.strftime('%Y-%m-%dT%H:%MZ'), 'hours': hours}


def orbit_files(refl_code: Path) -> dict[str, int]:
    """Every SP3 orbit in gnssrefl's cache, with its size."""
    held: dict[str, int] = {}
    for path in (refl_code / 'orbits').glob('[12][0-9][0-9][0-9]/sp3/*'):
        if ORBIT_FILE.match(path.name):
            try:
                held[path.name.removesuffix('.gz')] = path.stat().st_size
            except OSError:
                pass
    return held


def orbit_summary(held: dict[str, int]) -> list[dict[str, Any]]:
    """The orbits on disk by product: how many, the days they start on and their size."""
    products: dict[str, dict[str, Any]] = {}
    for name, size in held.items():
        told = describe_orbit(name)
        entry = products.setdefault(told['product'], {
            'product': told['product'], 'title': told['title'], 'kind': told['kind'], 'note': told['note'],
            'files': 0, 'bytes': 0, 'first': told['start'], 'last': told['start']})
        entry['files'] += 1
        entry['bytes'] += size
        entry['first'] = min(entry['first'], told['start'])
        entry['last'] = max(entry['last'], told['start'])
    return sorted(products.values(), key=lambda one: -one['files'])


# ------------------------------------------------------------------- sampling

def wavelengths() -> list[dict[str, Any]]:
    """The carrier wavelengths gnssrefl lists, shortest first, each once."""
    from gnssrefl.gnss_frequencies import FREQUENCIES
    seen: dict[float, list[str]] = {}
    for _code, (constellation, label, wavelength, _column) in FREQUENCIES.items():
        if wavelength:
            seen.setdefault(round(wavelength, 5), []).append(f'{constellation} {label}')
    return [{'wavelength_m': length, 'signals': names} for length, names in sorted(seen.items())]


def sine_rate(path: Path, elevations: tuple[float, float]) -> dict[str, Any] | None:
    """How fast the sine of elevation changes within a mask, read from an SNR file's own rows.

    That rate, a height and a wavelength set how fast the SNR oscillates, and so
    the sampling it takes to follow it."""
    low, high = elevations
    fastest, rows = 0.0, 0
    try:
        for fields in _rows(path):
            rows += 1
            if rows > SAMPLE_ROWS:
                break
            try:
                elevation, rate = float(fields[1]), float(fields[4])
            except ValueError:
                continue
            if low <= elevation <= high:
                fastest = max(fastest, abs(math.radians(rate)) * math.cos(math.radians(elevation)))
    except (OSError, EOFError):
        return None
    if fastest <= 0:
        return None
    return {'per_sec': fastest, 'rows': min(rows, SAMPLE_ROWS), 'file': path.name}


def nyquist(rate_per_sec: float, intervals: list[float], heights: list[float]) -> dict[str, Any]:
    """The tallest reflector each sampling interval can follow, and the slowest sampling each height needs.

    An SNR oscillation from a reflector ``H`` below the antenna has frequency
    ``2 H / wavelength`` in the sine of elevation, so it is sampled twice a cycle
    when ``H`` is no more than ``wavelength / (4 dt d(sin e)/dt)``."""
    bands = wavelengths()
    return {
        'sine_rate_per_sec': rate_per_sec,
        'by_interval': [{'interval_sec': dt,
                         'max_height_m': [{**band, 'height_m': band['wavelength_m'] / (4 * dt * rate_per_sec)}
                                          for band in bands]}
                        for dt in intervals],
        'by_height': [{'height_m': height,
                       'max_interval_sec': [{**band, 'interval_sec': band['wavelength_m'] / (4 * height * rate_per_sec)}
                                            for band in bands]}
                      for height in heights],
    }


# -------------------------------------------------------------------- configs

def _read_json(path: Path) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


#: The keys of gnssrefl's station file that set which rows are used.
GNSSIR_KEYS = ('lat', 'lon', 'ht', 'e1', 'e2', 'ellist', 'azval2', 'minH', 'maxH', 'NReg', 'PkNoise',
               'reqAmp', 'freqs', 'ediff', 'delTmax', 'desiredP', 'polyV', 'refraction', 'refr_model')


def configuration(refl_code: Path, station: str) -> dict[str, Any]:
    """The station's gnssrefl files that say which rows are used: the station file and the invsnr input."""
    folder = refl_code / 'input' / station
    told: dict[str, Any] = {'gnssir': None, 'invsnr': None}
    path = folder / f'{station}.json'
    gnssir = _read_json(path)
    if gnssir is not None:
        told['gnssir'] = {'file': str(path.relative_to(refl_code)), 'modified': _stamp(path.stat().st_mtime),
                          'values': {key: gnssir[key] for key in GNSSIR_KEYS if key in gnssir}}
    for sub in ('invsnr', 'inv'):
        path = folder / sub / f'{station}.inv.json'
        invsnr = _read_json(path)
        if invsnr is not None:
            told['invsnr'] = {'file': str(path.relative_to(refl_code)), 'modified': _stamp(path.stat().st_mtime),
                              'values': invsnr}
            break
    return told


def mask_of(config: dict[str, Any]) -> dict[str, Any]:
    """The elevations, azimuths and heights the station's files ask for, and which file each came from."""
    invsnr = (config.get('invsnr') or {}).get('values') or {}
    gnssir = (config.get('gnssir') or {}).get('values') or {}
    mask: dict[str, Any] = {}
    if invsnr.get('elvlims'):
        mask['elevations'], mask['elevations_from'] = list(invsnr['elvlims'])[:2], 'invsnr'
    elif gnssir.get('e1') is not None and gnssir.get('e2') is not None:
        mask['elevations'], mask['elevations_from'] = [gnssir['e1'], gnssir['e2']], 'gnssir'
    if invsnr.get('azilims'):
        mask['azimuths'], mask['azimuths_from'] = list(invsnr['azilims']), 'invsnr'
    elif gnssir.get('azval2'):
        mask['azimuths'], mask['azimuths_from'] = list(gnssir['azval2']), 'gnssir'
    if invsnr.get('rhlims'):
        mask['heights'], mask['heights_from'] = list(invsnr['rhlims'])[:2], 'invsnr'
    elif gnssir.get('minH') is not None and gnssir.get('maxH') is not None:
        mask['heights'], mask['heights_from'] = [gnssir['minH'], gnssir['maxH']], 'gnssir'
    for name in ('invsnr', 'gnssir'):
        if config.get(name):
            mask['file'] = config[name]['file']
            break
    return mask


def position_of(config: dict[str, Any]) -> dict[str, Any] | None:
    """Where the antenna is, as the station's own files have it."""
    for name in ('invsnr', 'gnssir'):
        values = (config.get(name) or {}).get('values') or {}
        try:
            latitude, longitude = float(values['lat']), float(values['lon'])
        except (KeyError, TypeError, ValueError):
            continue
        if latitude or longitude:
            return {'lat': latitude, 'lon': longitude, 'from': name}
    return None


# ----------------------------------------------------------------------- runs

def _first_record_day(path: Path) -> date | None:
    """The UTC day of the first record of a run's record stream, or None."""
    try:
        with open(path, errors='replace') as stream:
            record = json.loads(stream.readline())
        return datetime.fromtimestamp(record['event_time_ns'] / 1e9, timezone.utc).date()
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _run_days(path: Path, metadata: dict[str, Any]) -> tuple[str | None, str | None]:
    """The first and last day a run holds estimates for, as far as its own files say."""
    def told(pair: Any) -> date | None:
        try:
            return _day(int(pair[0]), int(pair[1]))
        except (TypeError, ValueError, IndexError):
            return None
    # A run made from a range of days is named for them, and the name is what it was given: an engine
    # may date its first publish a moment before the first day's midnight.
    named = re.search(r'_(\d{4}-\d\d-\d\d)_(\d{4}-\d\d-\d\d)(?:_|$)', path.name)
    if named and named[1] <= named[2]:
        return named[1], named[2]
    last = told(metadata.get('end_day'))
    first = told(metadata.get('start_day'))
    if first is None:
        # a run that follows a stream names no first day, so its first record stands for it
        first = next((day for day in (_first_record_day(path / name) for name in
                                      ('tide_estimates.jsonl', 'arc_estimates.jsonl', 'status.jsonl')) if day), None)
    if first is None or last is None or last < first:
        return None, None
    return first.isoformat(), last.isoformat()


def runs(runs_root: Path, station: str) -> list[dict[str, Any]]:
    """The run directories engines have written for the station, and the days each one covers."""
    found = []
    for path in sorted(runs_root.glob(f'*_{station}_*')):
        metadata = _read_json(path / 'run_metadata.json')
        if metadata is None or str(metadata.get('station', '')).lower() != station:
            continue
        engine = metadata.get('engine') or {}
        first, last = _run_days(path, metadata)
        found.append({
            'first': first, 'last': last,
            'name': path.name,
            'kind': path.name.split('_', 1)[0],
            'engine': ' '.join(str(engine[key]) for key in ('name', 'version') if engine.get(key)),
            'start_day': metadata.get('start_day'), 'end_day': metadata.get('end_day'),
            'finished': metadata.get('finished_at_utc'),
            'modified': _stamp((path / 'run_metadata.json').stat().st_mtime),
        })
    return found


def all_runs(runs_root: Path, replays_root: Path | None, station: str) -> list[dict[str, Any]]:
    """The runs of the live stations and the replays kept apart from them, as one list."""
    found = runs(runs_root, station)
    if replays_root is not None:
        found += runs(replays_root, station)
    return found


# ------------------------------------------------------------------ inventory

def _file(path: Path, refl_code: Path) -> dict[str, Any]:
    stat = path.stat()
    return {'file': path.name, 'path': str(path.relative_to(refl_code)), 'bytes': stat.st_size,
            'written': _stamp(stat.st_mtime), 'compressed': path.suffix == '.gz',
            'interval_sec': CACHE.get('interval', path, sample_interval)}


def _archive_provenance(refl_code: Path, station: str, year: int, doy: int, path: Path,
                        held: dict[str, int]) -> dict[str, Any]:
    """What the logs say made an archive day, or that nothing says."""
    written = path.stat().st_mtime
    told: dict[str, Any] = {}
    logs = []
    translation = translation_log(refl_code, station, year, doy)
    if translation.is_file():
        if abs(translation.stat().st_mtime - written) <= LOG_MATCH_SEC:
            told.update(CACHE.get('translation', translation, read_translation) or {})
            logs.append('translation')
        else:
            told['note'] = ('gnssrefl\'s log for this day was written at another time than the file, '
                            'so it describes another making of it')
    download = download_log(refl_code, station, year, doy)
    if download.is_file() and abs(download.stat().st_mtime - written) <= LOG_MATCH_SEC:
        for key, value in (CACHE.get('download', download, read_download) or {}).items():
            told.setdefault(key, value)
        logs.append('download')
    told['known'] = bool(logs)
    told['logs'] = logs
    if told.get('orbit'):
        told['orbit'] = {**describe_orbit(told['orbit']), 'on_disk': told['orbit'] in held}
    return told


def _stream_provenance(path: Path, year: int, doy: int, log: dict[str, Any], held: dict[str, int]) -> dict[str, Any]:
    """What the stream log says of a stream day: who it came from and the orbits in use while it was written."""
    name = path.name.removesuffix('.gz')
    entry = log['files'].get(name)
    if entry is None:
        return {'known': False, 'logs': [],
                'note': 'the stream log does not mention this file, so it was written elsewhere or the log has been cut'}
    start = datetime.combine(_day(year, doy), datetime.min.time(), timezone.utc).timestamp()
    opened = max(start, min(entry['opened']))
    until = min(start + 86400.0, path.stat().st_mtime if not path.suffix == '.gz' else start + 86400.0)
    orbits = [{**describe_orbit(one), 'on_disk': one in held}
              for one in _orbits_during(log['orbits'], opened, max(until, opened + 1.0))]
    return {'known': True, 'logs': ['stream'], 'source': entry.get('source'),
            'opened': [_stamp(when) for when in entry['opened']], 'orbits': orbits}


def _failures(refl_code: Path, station: str) -> dict[str, Any]:
    """The days a download was tried for and no file could be made, as the download jobs wrote them down."""
    try:
        days = json.loads((refl_code / 'logs' / 'downloads' / station / 'failed.json').read_text()).get('days')
    except (OSError, ValueError, AttributeError):
        return {}
    return days if isinstance(days, dict) else {}


def inventory(refl_code: Path, runs_root: Path, station: str, stream_log: Path | None = None,
              replays_root: Path | None = None) -> dict[str, Any]:
    """Everything held for one station: its days of SNR and what made them, its orbits, its mask and its runs."""
    station = station.lower()
    if not STATION.match(station):
        raise ValueError('a station is four letters or digits')
    held = orbit_files(refl_code)
    log = read_stream_log(stream_log) if stream_log is not None else {'files': {}, 'orbits': []}
    days = []
    intervals: set[float] = set()
    newest: Path | None = None
    for (year, doy), kinds in sorted(snr_files(refl_code, station).items()):
        entry: dict[str, Any] = {'date': _day(year, doy).isoformat(), 'year': year, 'doy': doy}
        for kind, path in kinds.items():
            try:
                described = _file(path, refl_code)
                described['provenance'] = (
                    _archive_provenance(refl_code, station, year, doy, path, held) if kind == 'archive'
                    else _stream_provenance(path, year, doy, log, held))
            except OSError:
                continue
            entry[kind] = described
            if described['interval_sec']:
                intervals.add(described['interval_sec'])
            # a whole day at the archive's rate says more of the sky than the first rows of a stream day
            if kind == 'archive' or newest is None or '.rt' in newest.name:
                newest = path
        if len(entry) > 3:
            days.append(entry)
    held_days = {day['date'] for day in days}
    failed = [{'date': when, **told} for when, told in sorted(_failures(refl_code, station).items())
              if when not in held_days and isinstance(told, dict)]
    config = configuration(refl_code, station)
    mask = mask_of(config)
    sampling: dict[str, Any] = {'intervals_sec': sorted(intervals), 'nyquist': None}
    if newest is not None:
        elevations = tuple(mask.get('elevations') or DEFAULT_ELEVATIONS)
        rate = CACHE.get(f'sine {elevations}', newest, lambda path: sine_rate(path, elevations))
        if rate:
            heights = [mask['heights'][1]] if mask.get('heights') else []
            sampling['nyquist'] = {**nyquist(rate['per_sec'], sorted(intervals), heights),
                                   'elevations': list(elevations), 'elevations_assumed': 'elevations' not in mask,
                                   'read_from': rate['file'], 'rows_read': rate['rows']}
    return {
        'station': station,
        'generated': _stamp(time.time()),
        'days': days,
        'failed': failed,
        'configuration': config,
        'mask': mask,
        'position': position_of(config),
        'sampling': sampling,
        'orbits': orbit_summary(held),
        'runs': all_runs(runs_root, replays_root, station),
    }


def log_text(refl_code: Path, station: str, kind: str, year: int, doy: int,
             stream_log: Path | None = None) -> str:
    """One log as text: gnssrefl's translation log, a download transcript, or the stream log's lines for a station."""
    station = station.lower()
    if not STATION.match(station):
        raise ValueError('a station is four letters or digits')
    if kind == 'stream':
        if stream_log is None:
            raise KeyError('stream log')
        day = _day(year, doy)
        wanted = []
        for one in (stream_log.with_name(stream_log.name + '.1'), stream_log):
            try:
                lines = one.read_text(errors='replace').splitlines()
            except OSError:
                continue
            for line in lines:
                found = STREAM_LINE.match(line)
                if not found or not (found[2].startswith(f'{station}:') or found[2].startswith('using orbit')):
                    continue
                try:
                    when = time.mktime(time.strptime(found[1], '%Y-%m-%d %H:%M:%S'))
                except (ValueError, OverflowError):
                    continue
                if datetime.fromtimestamp(when, timezone.utc).date() == day:
                    wanted.append(line)
        if not wanted:
            raise KeyError('stream log lines for that day')
        return '\n'.join(wanted[-LOG_LINES:]) + '\n'
    if kind == 'translation':
        path = translation_log(refl_code, station, year, doy)
    elif kind == 'download':
        path = download_log(refl_code, station, year, doy)
    else:
        raise ValueError('a log is one of translation, download and stream')
    try:
        lines = path.read_text(errors='replace').splitlines()
    except OSError:
        raise KeyError(f'{kind} log') from None
    if len(lines) > LOG_LINES:
        lines = lines[:LOG_LINES] + [f'... {len(lines) - LOG_LINES} more lines']
    return '\n'.join(lines) + '\n'
