"""Follow a public tide gauge beside a live station.

A gauge source lists its gauges and serves a gauge's readings between two
instants.  A station follows the gauge its entry names, or else the nearest
that the first source with one within reach lists, matched on this machine so a
request names only the gauge.  A follower appends what the gauge has published since its last row to a
CSV the run reader already understands, in the gauge's own datum.
"""

from __future__ import annotations

import csv
import json
import math
import threading
import time
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from . import open_url

SERVICE = 'https://www.ioc-sealevelmonitoring.org/service.php'
#: The farthest a gauge may be from its station and still be matched to it.
MATCH_KM = 5.0
#: The facility refreshes a station every few minutes.
POLL_SEC = 300.0
#: The service answers a bounded span, so a long catch-up is asked in pieces.
CHUNK_DAYS = 7
STATION_LIST_MAX_AGE_SEC = 7 * 86400.0
TIMEOUT_SEC = 60.0


def fetch_json(query: dict[str, str]) -> Any:
    """One request to the facility's service, decoded."""
    request = urllib.request.Request(
        f'{SERVICE}?{urllib.parse.urlencode(query)}', headers={'User-Agent': 'curl'})
    with open_url(request, timeout=TIMEOUT_SEC) as response:
        return json.loads(response.read().decode('utf-8'))


def distance_km(lat_a: float, lon_a: float, lat_b: float, lon_b: float) -> float:
    half = math.sin(math.radians(lat_b - lat_a) / 2) ** 2 + (
        math.cos(math.radians(lat_a)) * math.cos(math.radians(lat_b))
        * math.sin(math.radians(lon_b - lon_a) / 2) ** 2)
    return 12742.0 * math.asin(math.sqrt(half))


def nearest(listing: list[dict[str, Any]], latitude: float, longitude: float,
            within_km: float = MATCH_KM) -> dict[str, Any] | None:
    """The closest listed gauge within reach, or none."""
    best: tuple[float, dict[str, Any]] | None = None
    for gauge in listing:
        try:
            away = distance_km(latitude, longitude, float(gauge['lat']), float(gauge['lon']))
        except (KeyError, TypeError, ValueError):
            continue
        if away <= within_km and (best is None or away < best[0]):
            best = (away, gauge)
    if best is None:
        return None
    return {**best[1], 'distance_km': round(best[0], 2)}


def rows_of(payload: Any, sensor: str | None) -> tuple[str | None, list[tuple[str, float]]]:
    """The chosen sensor's rows as (ISO instant, metres); the busiest sensor when none is chosen."""
    records = [row for row in payload if isinstance(row, dict)
               and row.get('slevel') is not None and row.get('stime')]
    if sensor is None and records:
        sensor = Counter(str(row.get('sensor')) for row in records).most_common(1)[0][0]
    rows = []
    for row in records:
        if str(row.get('sensor')) != sensor:
            continue
        rows.append((str(row['stime']).strip().replace(' ', 'T') + 'Z', float(row['slevel'])))
    return sensor, sorted(set(rows))


class IOC:
    """IOC's Sea Level Station Monitoring Facility, which relays national networks'
    gauges in near real time and answers by station code."""

    name = 'ioc'
    title = 'IOC Sea Level Station Monitoring Facility'
    url = 'https://www.ioc-sealevelmonitoring.org'

    def __init__(self, fetch: Callable[[dict[str, str]], Any] = fetch_json):
        self.fetch = fetch

    def listing(self, directory: Path) -> list[dict[str, Any]]:
        """Every gauge the facility lists, kept on disk so a restart does not ask again."""
        cached = Path(directory) / 'ioc_stations.json'
        if cached.is_file() and time.time() - cached.stat().st_mtime < STATION_LIST_MAX_AGE_SEC:
            rows = json.loads(cached.read_text())
        else:
            rows = self.fetch({'query': 'stationlist', 'showall': 'all'})
            cached.parent.mkdir(parents=True, exist_ok=True)
            temporary = cached.with_suffix('.tmp')
            temporary.write_text(json.dumps(rows))
            temporary.replace(cached)
        return [{'source': self.name, 'code': str(row['Code']),
                 'location': str(row.get('Location') or ''),
                 'lat': row.get('Lat'), 'lon': row.get('Lon')}
                for row in rows if row.get('Code')]

    def readings(self, code: str, sensor: str | None, start: datetime,
                 stop: datetime) -> tuple[str | None, list[tuple[str, float]]]:
        """One sensor's readings in the span, the busiest sensor when none is named yet."""
        payload = self.fetch({
            'query': 'data', 'code': code, 'format': 'json',
            'timestart': start.strftime('%Y-%m-%dT%H:%M'),
            'timestop': stop.strftime('%Y-%m-%dT%H:%M'),
        })
        return rows_of(payload, sensor)


class NOAA:
    """NOAA CO-OPS tides and currents API, which serves US coastal water levels
    with no login required."""

    name = 'noaa'
    title = 'NOAA Center for Operational Oceanographic Products and Services'
    url = 'https://tidesandcurrents.noaa.gov'
    API = 'https://api.tidesandcurrents.noaa.gov/api/prod/datagetter'
    STATIONS_API = 'https://api.tidesandcurrents.noaa.gov/mdapi/prod/webapi/stations.json?type=waterlevels'
    DEFAULT_DATUM = 'MSL'
    CHUNK_DAYS = 31

    def __init__(self, fetch: Callable[[str], Any] | None = None):
        self._fetch = fetch or self._get_json

    @staticmethod
    def _get_json(url: str) -> Any:
        request = urllib.request.Request(url, headers={'User-Agent': 'reflectorbase'})
        with open_url(request, timeout=TIMEOUT_SEC) as response:
            return json.loads(response.read().decode('utf-8'))

    def listing(self, directory: Path) -> list[dict[str, Any]]:
        """Every water-level station NOAA lists, cached on disk for a week."""
        cached = Path(directory) / 'noaa_stations.json'
        if cached.is_file() and time.time() - cached.stat().st_mtime < STATION_LIST_MAX_AGE_SEC:
            payload = json.loads(cached.read_text())
        else:
            payload = self._fetch(self.STATIONS_API)
            cached.parent.mkdir(parents=True, exist_ok=True)
            temporary = cached.with_suffix('.tmp')
            temporary.write_text(json.dumps(payload))
            temporary.replace(cached)
        return [{'source': self.name, 'code': str(row['id']),
                 'location': str(row.get('name') or ''),
                 'lat': row.get('lat'), 'lon': row.get('lng')}
                for row in (payload.get('stations') or ()) if row.get('id')]

    def readings(self, code: str, sensor: str | None, start: datetime,
                 stop: datetime) -> tuple[str | None, list[tuple[str, float]]]:
        """Water levels for one station over up to 31 days; ``sensor`` names the datum."""
        datum = sensor or self.DEFAULT_DATUM
        query = urllib.parse.urlencode({
            'begin_date': start.strftime('%Y%m%d %H:%M'),
            'end_date': stop.strftime('%Y%m%d %H:%M'),
            'station': str(code),
            'product': 'water_level',
            'datum': datum,
            'time_zone': 'gmt',
            'units': 'metric',
            'format': 'json',
        })
        payload = self._fetch(f'{self.API}?{query}')
        rows = []
        for entry in payload.get('data') or ():
            stamp, val = entry.get('t'), entry.get('v')
            if not stamp or val in (None, ''):
                continue
            rows.append((str(stamp).strip().replace(' ', 'T') + ':00Z', float(val)))
        return datum, sorted(set(rows))


class Queensland:
    """The Queensland Government's storm tide gauges, published as one file that
    holds every gauge's last seven days at ten-minute steps."""

    name = 'qld'
    title = 'Queensland Government Coastal Data System'
    url = 'https://www.data.qld.gov.au/dataset/coastal-data-system-near-real-time-storm-tide-data'
    FEED = 'https://apps.des.qld.gov.au/data-sets/storm-tides/tide-7dayopdata.csv'
    #: The file is the same for every gauge, so one download serves all of them for this long.
    FEED_MAX_AGE_SEC = 240.0
    #: What the file writes for a reading the gauge did not make.
    MISSING_BELOW = -90.0

    def __init__(self, fetch: Callable[[], str] | None = None):
        self._fetch = fetch or self._get_text
        self._lock = threading.Lock()
        self._fetched_at = 0.0
        self._sites: dict[str, dict[str, Any]] = {}

    def _get_text(self) -> str:
        request = urllib.request.Request(self.FEED, headers={'User-Agent': 'reflectorbase'})
        with open_url(request, timeout=TIMEOUT_SEC) as response:
            return response.read().decode('utf-8', 'replace')

    def _feed(self) -> dict[str, dict[str, Any]]:
        """Each gauge's position and readings, from a download no older than a few minutes."""
        with self._lock:
            if self._sites and time.monotonic() - self._fetched_at < self.FEED_MAX_AGE_SEC:
                return self._sites
            sites: dict[str, dict[str, Any]] = {}
            # two heading lines, then: site, epoch seconds, local time, level, prediction, residual, lat, lon
            for line in self._fetch().splitlines()[2:]:
                fields = [field.strip() for field in line.split(',')]
                try:
                    site, seconds, level = fields[0], int(fields[1]), float(fields[3])
                    latitude, longitude = float(fields[6]), float(fields[7])
                except (IndexError, ValueError):
                    continue
                entry = sites.setdefault(site, {'lat': latitude, 'lon': longitude, 'rows': {}})
                if level > self.MISSING_BELOW:
                    # a gauge's week can be written twice over
                    entry['rows'].setdefault(seconds, level)
            self._sites, self._fetched_at = sites, time.monotonic()
            return sites

    def listing(self, directory: Path) -> list[dict[str, Any]]:
        """Every gauge in the file that has made a reading in its seven days."""
        return [{'source': self.name, 'code': site, 'location': site,
                 'lat': entry['lat'], 'lon': entry['lon']}
                for site, entry in self._feed().items() if entry['rows']]

    def readings(self, code: str, sensor: str | None, start: datetime,
                 stop: datetime) -> tuple[str | None, list[tuple[str, float]]]:
        """The gauge's readings in the span, as far back as the file still holds them."""
        entry = self._feed().get(code) or {'rows': {}}
        rows = [(datetime.fromtimestamp(seconds, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ'), level)
                for seconds, level in sorted(entry['rows'].items())
                if start.timestamp() <= seconds <= stop.timestamp()]
        return sensor, rows


#: The sources a station's gauge is looked for in, the first that has one within reach being used.
SOURCES: tuple[Any, ...] = (IOC(), NOAA(), Queensland())


def fetch_span(source_name: str, code: str, sensor: str | None,
               start: datetime, stop: datetime,
               sources: tuple[Any, ...] = SOURCES) -> tuple[str | None, list[tuple[str, float]]]:
    """Fetch a gauge's readings over an arbitrary span, chunked to its source's limit."""
    by_name = {one.name: one for one in sources}
    if source_name not in by_name:
        raise ValueError(f'unknown gauge source {source_name!r}')
    source = by_name[source_name]
    step = timedelta(days=getattr(source, 'CHUNK_DAYS', CHUNK_DAYS))
    chosen = sensor
    rows: list[tuple[str, float]] = []
    cursor = start
    while cursor <= stop:
        chunk_end = min(stop, cursor + step - timedelta(minutes=1))
        chosen, chunk = source.readings(code, chosen, cursor, chunk_end)
        rows.extend(chunk)
        cursor = chunk_end + timedelta(minutes=1)
    return chosen, sorted(set(rows))


class Follower:
    """One station's gauge, caught up from ``since`` and then kept current.

    ``chosen`` is the station entry's own choice: a ``{source, code}`` naming its
    gauge, ``False`` for none, or ``None`` to take the nearest within reach."""

    def __init__(self, station: str, latitude: float, longitude: float, directory: Path,
                 since: datetime, sources: tuple[Any, ...] = SOURCES,
                 chosen: dict[str, str] | bool | None = None):
        self.station = station.lower()
        self.latitude = float(latitude)
        self.longitude = float(longitude)
        self.directory = Path(directory)
        self.path = self.directory / f'{self.station}_gauge.csv'
        self.since = since
        self.sources = {source.name: source for source in sources}
        self.chosen = chosen
        self.state = 'searching'
        self.message = ''
        self.gauge: dict[str, Any] | None = None
        self.sensor: str | None = None
        self.rows = 0
        self.first: datetime | None = None
        self.last: datetime | None = None
        self.last_value: float | None = None
        self.stopped = threading.Event()
        self.lock = threading.Lock()

    # -- finding the gauge -------------------------------------------------

    def find(self) -> dict[str, Any] | None:
        """The gauge this station follows: the one its entry names, or the nearest."""
        if self.chosen is False:
            return None
        if self.chosen:
            source = self.sources[self.chosen['source']]
            listed = {gauge['code']: gauge for gauge in source.listing(self.directory)}
            gauge = listed.get(self.chosen['code']) or {
                'source': source.name, 'code': self.chosen['code'], 'location': ''}
            try:
                away = round(distance_km(self.latitude, self.longitude,
                                         float(gauge['lat']), float(gauge['lon'])), 2)
            except (KeyError, TypeError, ValueError):
                away = None
            return {**gauge, 'distance_km': away}
        for source in self.sources.values():
            try:
                found = nearest(source.listing(self.directory), self.latitude, self.longitude)
            except Exception:  # one unreachable directory must not hide the other sources
                continue
            if found is not None:
                return found
        return None

    def _resume(self) -> None:
        """Pick up the file a previous follower left, if it is this gauge's."""
        note = self.path.with_suffix('.json')
        if not (self.path.is_file() and note.is_file()):
            return
        saved = json.loads(note.read_text())
        if (saved.get('source', 'ioc'), saved.get('code')) != (self.gauge['source'],
                                                               self.gauge['code']):
            self.path.unlink()
            return
        self.sensor = saved.get('sensor')
        with self.path.open(newline='') as stream:
            rows = [(row['timestamp'], row['value']) for row in csv.DictReader(stream)]
        self.rows = len(rows)
        if rows:
            self.first = datetime.fromisoformat(rows[0][0].replace('Z', '+00:00'))
            self.last = datetime.fromisoformat(rows[-1][0].replace('Z', '+00:00'))
            self.last_value = float(rows[-1][1])

    # -- following ---------------------------------------------------------

    def step(self, now: datetime | None = None) -> int:
        """Append what the gauge has published since the last row; the rows added."""
        now = now or datetime.now(timezone.utc)
        added = 0
        start = self.last or self.since
        while start < now and not self.stopped.is_set():
            stop = min(start + timedelta(days=CHUNK_DAYS), now)
            source = self.sources[self.gauge['source']]
            sensor, rows = source.readings(self.gauge['code'], self.sensor, start, stop)
            fresh = [(stamp, value) for stamp, value in rows
                     if self.last is None
                     or datetime.fromisoformat(stamp.replace('Z', '+00:00')) > self.last]
            if fresh:
                self._append(fresh, sensor)
                added += len(fresh)
            start = stop
        return added

    def _append(self, rows: list[tuple[str, float]], sensor: str | None) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        new = not self.path.is_file()
        with self.path.open('a', newline='') as stream:
            writer = csv.writer(stream)
            if new:
                writer.writerow(['timestamp', 'value'])
            writer.writerows((stamp, f'{value:.4f}') for stamp, value in rows)
        with self.lock:
            self.sensor = sensor
            self.rows += len(rows)
            if self.first is None:
                self.first = datetime.fromisoformat(rows[0][0].replace('Z', '+00:00'))
            self.last = datetime.fromisoformat(rows[-1][0].replace('Z', '+00:00'))
            self.last_value = float(rows[-1][1])
        self.path.with_suffix('.json').write_text(json.dumps({**self.gauge, 'sensor': sensor}))

    def run(self) -> None:
        try:
            self.gauge = self.find()
            if self.gauge is None:
                with self.lock:
                    self.state = 'none'
                return
            self._resume()
        except Exception as error:  # a gauge must never take the server down
            with self.lock:
                self.state, self.message = 'failed', f'{type(error).__name__}: {error}'
            return
        with self.lock:
            self.state = 'following'
        while not self.stopped.is_set():
            try:
                self.step()
                with self.lock:
                    self.message = ''
            except Exception as error:  # the next poll tries again
                with self.lock:
                    self.message = f'{type(error).__name__}: {error}'
            self.stopped.wait(POLL_SEC)

    def status(self) -> dict[str, Any]:
        source = self.sources.get((self.gauge or {}).get('source'))
        with self.lock:
            return {'state': self.state, 'message': self.message, **(self.gauge or {}),
                    'source_title': None if source is None else source.title,
                    'source_url': None if source is None else source.url,
                    'sensor': self.sensor, 'rows': self.rows,
                    'first': None if self.first is None else self.first.timestamp(),
                    'last': None if self.last is None else self.last.timestamp(),
                    'last_value': self.last_value}


class LiveGauges:
    """The gauge followers, one for each station that has been asked about."""

    def __init__(self, directory: Path):
        self.directory = Path(directory)
        self.followers: dict[str, Follower] = {}
        self.lock = threading.Lock()

    def ensure(self, station: dict[str, Any], since: datetime) -> None:
        """Start following the station's gauge, once, if the station has a position."""
        code = station['code']
        if station.get('lat') is None or station.get('lon') is None:
            return
        with self.lock:
            if code in self.followers:
                return
            follower = Follower(code, station['lat'], station['lon'], self.directory, since,
                                chosen=station.get('gauge'))
            self.followers[code] = follower
        threading.Thread(target=follower.run, daemon=True).start()

    def path(self, station: str) -> Path | None:
        """The gauge file, once it holds a row."""
        follower = self.followers.get(station)
        if follower is None or not follower.rows:
            return None
        return follower.path

    def status(self, station: str) -> dict[str, Any]:
        follower = self.followers.get(station)
        return {'state': 'idle'} if follower is None else follower.status()

    def stop_all(self) -> None:
        for follower in list(self.followers.values()):
            follower.stopped.set()
