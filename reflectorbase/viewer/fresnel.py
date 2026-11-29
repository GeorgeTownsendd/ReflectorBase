"""The tracks feeding the estimate and where their first Fresnel zones fall.

Four sources are joined, each stamped with its own age: the last published
record names the ``(track, frequency)`` pairs that fed it, the run's track list
names each track's satellite, the newest SNR row of that satellite gives its
elevation and azimuth, and the published reflector height sizes the zone.  A
satellite is visible while the stream still carries it, and those that fed the
last publish are the active ones.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from ..runs import RunArtifacts

#: A satellite is in the stream until its newest row is older than this.
ELEVATION_STALE_SEC = 121.0

#: A satellite with no row for this long is drawn as waiting.
MISSING_OBS_SEC = 10.0

#: Publish intervals a track that has stopped feeding keeps its outline for.
GRACE_PUBLISHES = 3.0

#: Publishes read back from the published stream to date each track's last feed.
PUBLISH_SCAN = 12

#: Below this elevation a zone runs to the horizon, so it is not drawn.
MIN_ELEVATION_DEG = 0.5

#: Decimal places of the emitted numbers.
PLACES = 7

#: The band a zone is drawn on where the track has it, as every constellation does.
COMMON_BAND = 'L1'

_CATALOGUE: dict[str, tuple[tuple[Any, ...], dict[str, Any]]] = {}


def _round(value: float) -> float:
    return round(float(value), PLACES)


# -- the antenna -----------------------------------------------------------

def shown(path: Path) -> str:
    """A path as the page shows it, from the workspace's data directory down."""
    parts = Path(path).parts
    if 'data' in parts:
        cut = len(parts) - 1 - parts[::-1].index('data')
        return str(Path(*parts[cut:]))
    return Path(path).name


def antenna(refl_code: Path, station: str) -> dict[str, Any]:
    """The antenna's coordinates from the station's own JSON, which carries them at full precision."""
    path = Path(refl_code) / 'input' / station.lower() / f'{station.lower()}.json'
    out: dict[str, Any] = {'source': shown(path), 'lat': None, 'lon': None, 'reason': None}
    try:
        value = json.loads(path.read_text())
    except (OSError, ValueError) as error:
        out['reason'] = (f'no antenna coordinates: {shown(path)} could not be read '
                         f'({type(error).__name__})')
        return out
    try:
        out['lat'] = float(value['lat'])
        out['lon'] = float(value['lon'])
    except (KeyError, TypeError, ValueError):
        out['reason'] = f'{shown(path)} carries no lat/lon so no zone can be placed'
    return out


# -- the track list --------------------------------------------------------

def catalogue(run_path: Path | None) -> dict[str, Any]:
    """Each track's satellite and mean azimuth, from the run's track list."""
    if run_path is None:
        return {'paths': {}, 'source': None,
                'reason': 'no run directory so no track list'}
    run_path = Path(run_path)
    key = str(run_path)
    stamp = _stamp(run_path)
    cached = _CATALOGUE.get(key)
    if cached is not None and cached[0] == stamp:
        return cached[1]
    found = _read_catalogue(run_path)
    _CATALOGUE[key] = (stamp, found)
    return found


def _stamp(run_path: Path) -> tuple[Any, ...]:
    marks: list[Any] = []
    for name in ('paths.json',):
        try:
            stat = (run_path / name).stat()
            marks.append((name, stat.st_mtime_ns, stat.st_size))
        except OSError:
            marks.append((name, None, None))
    return tuple(marks)


def _read_catalogue(run_path: Path) -> dict[str, Any]:
    try:
        document = RunArtifacts(run_path).state('paths')
    except (OSError, ValueError) as error:
        return {'paths': {}, 'source': None,
                'reason': f'{shown(run_path / "paths.json")} could not be read '
                          f'({type(error).__name__})'}
    return {'paths': _index(document.get('paths') or ()), 'source': 'paths.json',
            'reason': None}


def _index(entries: Any) -> dict[int, dict[str, Any]]:
    found: dict[int, dict[str, Any]] = {}
    for entry in entries:
        try:
            path_id = int(entry['path_id'])
            satellite = int(entry['satellite'])
        except (KeyError, TypeError, ValueError):
            continue
        found[path_id] = {
            'satellite': satellite,
            'constellation': entry.get('constellation'),
            'mean_azimuth_deg': entry.get('mean_azimuth_deg'),
            'status': entry.get('status'),
            'direction': entry.get('direction'),
        }
    return found


# -- the geometry ----------------------------------------------------------

def geometry() -> Any:
    """gnssrefl's wavelength table, imported on first use."""
    from gnssrefl.gnss_frequencies import get_wavelength
    return get_wavelength


def first_zone(wavelength_m: float, elevation_deg: float,
               height_m: float) -> tuple[float, float, float]:
    """Semi-major axis, semi-minor axis and centre distance (m) of the first
    Fresnel zone, after the appendix of Larson and Nievinski (2013)."""
    delta = wavelength_m / 2
    elevation = elevation_deg * math.pi / 180
    sin_elev = math.sin(elevation)
    semi_minor = math.sqrt((2 * delta * height_m / sin_elev) + (delta / sin_elev) * (delta / sin_elev))
    return semi_minor / sin_elev, semi_minor, (height_m + delta / sin_elev) / math.tan(elevation)


def trackable(satellite: int) -> bool:
    """Whether the satellite rises and sets, which BeiDou's geostationary and inclined geosynchronous ones do not."""
    try:
        from gnssrefl.gnss_frequencies import BEIDOU_NON_MEO_SATS
    except Exception:
        return True
    return int(satellite) not in BEIDOU_NON_MEO_SATS


def signal_label(frequency: int) -> str:
    """The band a frequency code names, as ``L1`` or ``L2C``."""
    try:
        from gnssrefl.gnss_frequencies import get_signal_label
        return str(get_signal_label(int(frequency)))
    except Exception:
        return str(frequency)


def wavelength(frequency: int, satellite: int) -> float | None:
    try:
        return float(geometry()(int(frequency), int(satellite)))
    except (ValueError, KeyError, TypeError):
        return None


def ring(frequency: int, elevation_deg: float, height_m: float, azimuth_deg: float,
         lat: float, lon: float, satellite: int) -> dict[str, Any] | None:
    """One zone as the axes, offset and bearing the page draws its ellipse from."""
    cycle = wavelength(frequency, satellite)
    if cycle is None:
        return None
    try:
        semi_major, semi_minor, centre = first_zone(cycle, float(elevation_deg), float(height_m))
    except (ValueError, TypeError, ZeroDivisionError):
        return None
    if not all(math.isfinite(item) for item in (semi_major, semi_minor, centre)):
        return None
    return {
        'semi_major_m': _round(semi_major),
        'semi_minor_m': _round(semi_minor),
        'centre_m': _round(centre),
        'far_edge_m': _round(centre + semi_major),
        'azimuth_deg': _round(azimuth_deg),
    }


# -- the join --------------------------------------------------------------

def _keys(record: dict[str, Any] | None,
          name: str = 'nowcast_track_signals') -> set[tuple[int, int]] | None:
    """The ``(track, frequency)`` pairs one published record lists under a name, if it lists any."""
    if record is None:
        return None
    listed = (record.get('data') or {}).get(name)
    if listed is None:
        return None
    found: set[tuple[int, int]] = set()
    for item in listed:
        try:
            found.add((int(item[0]), int(item[1])))
        except (IndexError, TypeError, ValueError):
            continue
    return found


def panel(
    refl_code: Path,
    station: str,
    run_path: Path | None,
    records: list[dict[str, Any]],
    satellites: dict[int, dict[str, Any]],
    now: float,
    *,
    epoch: float | None = None,
    output_interval_sec: float = 120.0,
    last_published: tuple[float, float] | None = None,
    visible_band: tuple[float, float] = (5.0, 25.0),
) -> dict[str, Any]:
    """Everything the tracks table and the map draw, and every instant it is drawn from."""
    grace_sec = GRACE_PUBLISHES * float(output_interval_sec)
    where = antenna(Path(refl_code), station)
    try:
        geometry()
        geometry_error = None
    except Exception as error:
        geometry_error = f'gnssrefl is not importable ({error}) so no zone is sized'
    catalog = catalogue(run_path)
    last = records[-1] if records else None
    current = _keys(last)
    # the pairs the engine would feed on, whether or not they fed the last publish
    eligible = _keys(last, 'eligible_track_signals') or set()
    publish_t = None if last is None else float(last['event_time_ns']) / 1e9
    data = (last or {}).get('data') or {}
    out: dict[str, Any] = {
        'schema_version': 1,
        'station': station,
        'antenna': where,
        'catalogue': {'source': catalog['source'], 'reason': catalog['reason'],
                      'count': len(catalog['paths'])},
        'elevation_stale_sec': ELEVATION_STALE_SEC,
        'grace_sec': grace_sec,
        'output_interval_sec': float(output_interval_sec),
        'publish': None if last is None else {
            't': publish_t,
            'age_sec': now - publish_t,
            'kind': last.get('kind'),
            'reason': data.get('reason'),
            'names_tracks': current is not None,
            'stale': now - publish_t > grace_sec,
        },
        'height': None,
        'tracks': [],
        'visible': [],
        'counts': {'active': 0, 'visible': 0, 'drawn': 0, 'undrawn': 0},
        'reason': None,
    }

    height_m = None
    if last is not None and last.get('kind') == 'tide_estimate':
        height_m = data.get('reflector_height_m')
    if height_m is not None:
        out['height'] = {'m': float(height_m), 't': publish_t,
                         'age_sec': now - publish_t, 'fallback': False}
    elif last_published is not None:
        when, value = last_published
        out['height'] = {'m': float(value), 't': float(when),
                         'age_sec': now - float(when), 'fallback': True}
        height_m = float(value)

    out['epoch'] = None if epoch is None else {'t': epoch, 'age_sec': now - epoch}

    if geometry_error is not None:
        out['reason'] = geometry_error
        height_m = None
    elif last is None:
        out['reason'] = 'nothing has been published yet so no track is known to be active'
    elif current is None:
        out['reason'] = ('the last published record names no track signals so nothing '
                         'says which tracks are active')
    elif height_m is None:
        out['reason'] = 'no reflector height has ever been published so no zone can be sized'
    elif where['lat'] is None:
        out['reason'] = where['reason']

    # the publishes before the last one date each track's last feed
    last_fed: dict[tuple[int, int], float] = {}
    for record in records[:-1]:
        when = float(record['event_time_ns']) / 1e9
        for key in _keys(record) or ():
            last_fed[key] = when

    wanted: dict[int, dict[str, Any]] = {}
    for key in sorted((current or set()) | set(last_fed)):
        path_id, frequency = key
        fresh = current is not None and key in current
        if not fresh:
            fed = last_fed.get(key)
            if fed is None or publish_t is None or publish_t - fed > grace_sec:
                continue
        entry = wanted.setdefault(path_id, {'frequencies': [], 'fresh': False, 'last_fed': None})
        entry['frequencies'].append(frequency)
        entry['fresh'] = entry['fresh'] or fresh
        if not fresh:
            fed = last_fed.get(key)
            entry['last_fed'] = fed if entry['last_fed'] is None else max(entry['last_fed'], fed)

    drawn_satellites: set[int] = set()
    for path_id, entry in sorted(wanted.items()):
        known = catalog['paths'].get(path_id)
        satellite = None if known is None else known['satellite']
        seen = None if satellite is None else satellites.get(satellite)
        # a track whose satellite is absent from the stream is not listed
        if satellite is not None and (seen is None or now - seen['t'] > ELEVATION_STALE_SEC):
            continue
        # nor one that has left the elevation band
        if seen is not None and not visible_band[0] <= seen['elevation_deg'] <= visible_band[1]:
            continue
        track = _track(path_id, entry, catalog['paths'], satellites, height_m,
                       where, now, publish_t, eligible)
        out['tracks'].append(track)
        if track['state'] == 'active':
            out['counts']['active'] += 1
        if track['zone'] is not None:
            out['counts']['drawn'] += 1
            if track['satellite'] is not None:
                drawn_satellites.add(track['satellite'])
        else:
            out['counts']['undrawn'] += 1

    on_path = {known['satellite']: path_id for path_id, known in sorted(catalog['paths'].items())}
    # a satellite with a path for each direction is shown on the one it is travelling
    heading = {(known['satellite'], known['direction'] == 'rising'): path_id
               for path_id, known in sorted(catalog['paths'].items()) if known.get('direction')}
    for satellite, seen in sorted(satellites.items()):
        if satellite in drawn_satellites or epoch is None \
                or epoch - seen['t'] > ELEVATION_STALE_SEC:
            continue
        if not visible_band[0] <= seen['elevation_deg'] <= visible_band[1]:
            continue
        if not trackable(satellite):
            continue
        frequencies = sorted(seen.get('signals') or ())
        hover_zone = _visible_zone(satellite, frequencies, seen, height_m, where, now)
        out['visible'].append({
            'satellite': satellite,
            'path_id': heading.get((satellite, seen.get('rising')), on_path.get(satellite)),
            'constellation': _constellation(satellite),
            'elevation_deg': _round(seen['elevation_deg']),
            'azimuth_deg': _round(seen['azimuth_deg']),
            'rising': seen.get('rising'),
            'azimuth_trend': seen.get('azimuth_trend'),
            'elevation_rate_deg_s': seen.get('elevation_rate_deg_s'),
            'azimuth_rate_deg_s': seen.get('azimuth_rate_deg_s'),
            'sampled_t': seen.get('t'),
            'elevation_age_sec': now - seen['t'],
            'waiting': now - seen['t'] > MISSING_OBS_SEC,
            'bands': [{'frequency': one, 'label': signal_label(one), 'included': False,
                       'eligible': (on_path.get(satellite), one) in eligible}
                      for one in frequencies],
            'hover_zone': hover_zone,
        })
    out['counts']['visible'] = len(out['tracks']) + len(out['visible'])
    return out


def _constellation(satellite: int) -> str:
    """A satellite's constellation, from the numbering of SNR files."""
    return ('BeiDou' if satellite > 300 else 'Galileo' if satellite > 200
            else 'GLONASS' if satellite > 100 else 'GPS')


def _visible_zone(satellite: int, frequencies: list[int], seen: dict[str, Any],
                  height_m: float | None, where: dict[str, Any], now: float) -> dict[str, Any] | None:
    """The zone of a visible satellite that is not active, which the page draws on hover."""
    if (now - seen['t'] > ELEVATION_STALE_SEC or seen['elevation_deg'] < MIN_ELEVATION_DEG
            or height_m is None or where['lat'] is None):
        return None
    chosen = _band(frequencies, satellite)
    if chosen is None:
        return None
    frequency, metres, _why = chosen
    drawn = ring(frequency, seen['elevation_deg'], height_m, seen['azimuth_deg'],
                 where['lat'], where['lon'], satellite)
    if drawn is None:
        return None
    return {**drawn, 'wavelength_m': _round(metres), 'signal': signal_label(frequency)}


def _track(path_id: int, entry: dict[str, Any], catalog: dict[int, dict[str, Any]],
           satellites: dict[int, dict[str, Any]], height_m: float | None,
           where: dict[str, Any], now: float, publish_t: float | None,
           eligible: set[tuple[int, int]]) -> dict[str, Any]:
    """One track's row: its state, the geometry it was drawn from and its zone."""
    known = catalog.get(path_id)
    satellite = None if known is None else known['satellite']
    seen = None if satellite is None else satellites.get(satellite)
    state = 'active' if entry['fresh'] else 'visible'
    # when the track last fed a publish
    fed_at = publish_t if entry['fresh'] else entry['last_fed']
    # every band the newest row carries, and any that fed without being in it
    active = set(entry['frequencies'])
    carried = set((seen or {}).get('signals') or ())
    track: dict[str, Any] = {
        'path_id': path_id,
        'satellite': satellite,
        'constellation': None if known is None else known['constellation'],
        'frequencies': sorted(entry['frequencies']),
        'signals': [signal_label(one) for one in sorted(entry['frequencies'])],
        'state': state,
        'waiting': seen is not None and now - seen['t'] > MISSING_OBS_SEC,
        'last_fed_age_sec': (None if entry['last_fed'] is None or publish_t is None
                             else publish_t - entry['last_fed']),
        'last_contribution_sec': None if fed_at is None else now - fed_at,
        'bands': [{'frequency': one, 'label': signal_label(one),
                   'included': one in active, 'eligible': (path_id, one) in eligible}
                  for one in sorted(carried | active)],
        'elevation_deg': None,
        'azimuth_deg': None,
        'elevation_rate_deg_s': None,
        'azimuth_rate_deg_s': None,
        'sampled_t': None,
        'rising': None,
        'azimuth_trend': None,
        'elevation_age_sec': None,
        'frequency': None,
        'band': None,
        'zone': None,
        'note': None,
    }
    if known is None:
        track['note'] = 'the track list names no satellite for this track'
        return track
    age = now - seen['t']
    track['elevation_deg'] = _round(seen['elevation_deg'])
    track['azimuth_deg'] = _round(seen['azimuth_deg'])
    track['rising'] = seen.get('rising')
    track['azimuth_trend'] = seen.get('azimuth_trend')
    track['elevation_rate_deg_s'] = seen.get('elevation_rate_deg_s')
    track['azimuth_rate_deg_s'] = seen.get('azimuth_rate_deg_s')
    track['sampled_t'] = seen.get('t')
    track['elevation_age_sec'] = age
    if age > ELEVATION_STALE_SEC:
        track['note'] = (f'its newest SNR row is {age:.0f} s old, past the '
                         f'{ELEVATION_STALE_SEC:.0f} s this panel will draw')
        return track
    if seen['elevation_deg'] < MIN_ELEVATION_DEG:
        track['note'] = f'{seen["elevation_deg"]:.1f}° is too low for a bounded zone'
        return track
    if height_m is None or where['lat'] is None:
        track['note'] = 'no reflector height or no antenna position'
        return track
    chosen = _band(track['frequencies'], satellite)
    if chosen is None:
        track['note'] = 'no frequency of this track has a wavelength the zone can use'
        return track
    frequency, metres, why = chosen
    drawn = ring(frequency, seen['elevation_deg'], height_m, seen['azimuth_deg'],
                 where['lat'], where['lon'], satellite)
    if drawn is None:
        track['note'] = f'{signal_label(frequency)} gives no bounded zone at this geometry'
        return track
    track['frequency'] = frequency
    track['band'] = why
    track['zone'] = {**drawn, 'wavelength_m': _round(metres), 'signal': signal_label(frequency)}
    return track


def _band(frequencies: list[int], satellite: int) -> tuple[int, float, str] | None:
    """The band a track's zone is drawn on: L1 where it has it, else its longest wavelength."""
    usable = [(one, wavelength(one, satellite)) for one in frequencies]
    usable = [(one, metres) for one, metres in usable if metres is not None]
    if not usable:
        return None
    for one, metres in usable:
        if signal_label(one) == COMMON_BAND:
            return one, metres, COMMON_BAND
    one, metres = max(usable, key=lambda item: item[1])
    return one, metres, 'longest'
