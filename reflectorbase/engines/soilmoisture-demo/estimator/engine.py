"""soilmoisture-demo: a soil moisture value for every GPS L2C arc as it ends, and a curve through them.

The engine reads its station's SNR rows from standard input, as ReflectorBase
feeds them.  It is a small streaming copy of gnssrefl's ``vwc_input``, ``phase``
and ``vwc``, without their vegetation correction or their levelling:

1. rows are cut into arcs, one GPS satellite rising or setting on L2C;
2. an arc is placed on a track, the passes of that satellite that cross the
   same azimuth, and its reflector height is found from its periodogram;
3. once a track has enough arcs, the median of their heights becomes its fixed
   height, and every arc of it gives the phase of a sine at that height;
4. a track's phases are zeroed on its driest fifth and turned into volumetric
   water content at 1.48 percent per degree above the driest the soil gets;
5. a smoothing spline through every arc's value is the published series.

Steps 4 and 5 are done again over every arc held each time the engine
publishes, so the whole series moves as the driest fifth is learned.

    estimator/engine.py <station> --output-dir <run> [--resume-from <checkpoint>]
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import time
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from scipy.interpolate import make_smoothing_spline
from scipy.signal import lombscargle

from reflectorbase.runs import atomic_write_json, read_checkpoint

NAME = 'soilmoisture-demo'
VERSION = '0.1.0'
PRODUCT = 'soil_moisture'
#: GPS L2, metres.
WAVELENGTH_M = 299792458.0 / 1227.6e6
#: The S2 column of a stream row, which gnssrefl fills with L2C alone.
S2 = 7


@dataclass
class Settings:
    """What gnssrefl's soil moisture commands take as defaults, and the engine's own few choices."""

    station: str
    min_elevation_deg: float = 5.0
    max_elevation_deg: float = 25.0
    #: An arc must reach within this of both elevation limits.
    elevation_slack_deg: float = 2.0
    min_arc_points: int = 20
    #: A satellite silent for this long has ended its arc.
    arc_gap_sec: float = 600.0
    #: One row is kept for each satellite in this many seconds, so a 1 Hz stream is fitted as the archive is.
    sample_sec: float = 30.0
    detrend_order: int = 4
    min_height_m: float = 0.5
    max_height_m: float = 6.0
    height_step_m: float = 0.01
    min_peak_to_noise: float = 3.0
    #: Passes of one satellite within this azimuth of each other are one track.
    track_azimuth_deg: float = 5.0
    #: Arcs a track needs before its height is fixed.
    track_arcs: int = 30
    #: The fraction of a track's phases taken as its dry level.
    dry_fraction: float = 0.2
    #: Volumetric water content of the soil at its driest, and percent of it per degree of phase.
    dry_vwc: float = 0.05
    percent_per_degree: float = 1.48
    #: Phases this far below or above a track's dry level are not soil moisture.
    min_phase_deg: float = -20.0
    max_phase_deg: float = 60.0
    #: A track whose values scatter this far about the curve is left out of it.
    max_track_scatter: float = 0.10
    #: The smoothing spline's penalty with time in days; larger is smoother.
    smoothing: float = 0.5
    #: The curve's driest, as this percentile of it at the arcs, is the driest the soil gets.
    level_percentile: float = 2.0
    #: An estimate of now is drawn through the arcs of this long.
    nowcast_window_sec: float = 21 * 86400.0
    #: The curve is not drawn farther than this from an arc.
    max_bridge_sec: float = 36 * 3600.0
    series_step_sec: float = 3600.0
    #: Seconds of stream time between publishes; an arc ending is published at the next one.
    output_interval_sec: float = 3600.0


def day_of(when: float) -> date:
    return datetime.fromtimestamp(when, timezone.utc).date()


def pair(day: date | None) -> list[int] | None:
    return None if day is None else [day.year, day.timetuple().tm_yday]


def wrap(degrees: np.ndarray) -> np.ndarray:
    """Angles brought into -180 to 180."""
    return (np.asarray(degrees) + 180.0) % 360.0 - 180.0


# -- one arc -----------------------------------------------------------------

def detrend(elevation: np.ndarray, snr_db: np.ndarray, order: int) -> np.ndarray:
    """SNR in volts with the direct signal's trend against elevation removed, as gnssrefl does."""
    volts = 10.0 ** (snr_db / 20.0)
    return volts - np.polyval(np.polyfit(elevation, volts, order), elevation)


def scan(sine: np.ndarray, volts: np.ndarray, settings: Settings) -> tuple[float, float]:
    """The reflector height of the periodogram's peak, and the peak over the mean."""
    heights = np.arange(settings.min_height_m, settings.max_height_m, settings.height_step_m)
    power = lombscargle(sine, volts - volts.mean(), 4.0 * np.pi * heights / WAVELENGTH_M)
    amplitude = np.sqrt(4.0 * np.maximum(power, 0.0) / len(sine))
    peak = int(np.argmax(amplitude))
    noise = float(amplitude.mean())
    return float(heights[peak]), float(amplitude[peak] / noise) if noise > 0 else 0.0


def fit_phase(sine: np.ndarray, volts: np.ndarray, height_m: float) -> tuple[float, float]:
    """The phase in degrees and the amplitude of ``a sin(4 pi h sin(e) / wavelength + phase)`` at a fixed height."""
    angle = 4.0 * np.pi * height_m / WAVELENGTH_M * sine
    (in_phase, quadrature), *_ = np.linalg.lstsq(
        np.column_stack([np.sin(angle), np.cos(angle)]), volts, rcond=None)
    return float(np.degrees(np.arctan2(quadrature, in_phase)) % 360.0), float(np.hypot(in_phase, quadrature))


# -- the engine --------------------------------------------------------------

class Engine:
    """Arcs in progress, the tracks, every finished arc's phase, and the run directory they are written to."""

    #: Seconds between writes of the whole-file documents while publishes come faster than that.
    DOCUMENT_SEC = 20.0
    #: The columns kept of every finished arc on a track.
    ARC_COLUMNS = ('time', 'track', 'height', 'peak_to_noise', 'phase', 'amplitude')

    def __init__(self, settings: Settings, path: Path, resume_from: Path | None):
        self.settings = settings
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / 'checkpoints').mkdir(exist_ok=True)
        self.started, self.cpu_started = time.time(), time.process_time()
        #: Rows of each satellite's arc in progress: time, elevation, azimuth, SNR.
        self.open: dict[int, list[tuple[float, float, float, float]]] = {}
        self.tracks: dict[int, dict] = {}
        #: Finished arcs, a list for each column; phase is NaN until the arc's track has its height.
        self.arcs: dict[str, list[float]] = {name: [] for name in self.ARC_COLUMNS}
        #: The samples of arcs whose track is still gathering, by track.
        self.gathering: dict[int, list[tuple[int, list[float], list[float]]]] = {}
        self.cursor = float('-inf')
        self.newest = float('-inf')
        self.first_day: date | None = None
        self.last_day: date | None = None
        self.published = float('-inf')
        self.pending = False
        #: When the whole-file documents were last written, by the clock on the wall.
        self.documents_written = 0.0
        self.rows_read = self.rows_kept = 0
        #: Each track's dry level as a phase, and its scatter about the curve; both from the last solve.
        self.dry: dict[int, float] = {}
        self.scatter: dict[int, float] = {}
        #: The tracks left out of the curve, and what is added to every value to level it.
        self.left_out: set[int] = set()
        self.level = 0.0
        state = self._saved(resume_from)
        if state:
            self._restore(state)
        self.streams = {name: open(self.path / f'{name}.jsonl', 'a', encoding='utf-8')
                        for name in ('soil_arcs', 'soil_moisture_estimates')}

    # -- rows ----------------------------------------------------------------

    def take(self, line: str) -> None:
        """Take one stream line: a row is added to its satellite's arc, and time moving on ends arcs and publishes."""
        head = line.split(' ', 3)
        if head[0] == 'time':
            return self.advance(float(head[1]))
        when = float(head[0])
        self.rows_read += 1
        if when <= self.cursor:
            return
        if when > self.newest:
            self.advance(when)
        if len(head[1]) > 2:  # not GPS
            return
        settings = self.settings
        elevation = float(head[2])
        if not settings.min_elevation_deg <= elevation <= settings.max_elevation_deg:
            return
        rest = head[3].split()
        snr = float(rest[S2 - 3])
        if snr <= 0.0:
            return
        satellite = int(head[1])
        rows = self.open.setdefault(satellite, [])
        if rows and when - rows[-1][0] < settings.sample_sec - 0.5:
            return
        rows.append((when, elevation, float(rest[0]), snr))
        self.rows_kept += 1

    def advance(self, when: float) -> None:
        """Move time on to ``when``: end the arcs that have gone quiet, close days and publish what is due."""
        self.newest = when
        if self.first_day is None:
            self.first_day = self.last_day = day_of(when)
            self.metadata()
        for satellite in [one for one, rows in self.open.items()
                          if when - rows[-1][0] > self.settings.arc_gap_sec]:
            self.close(satellite)
        while self.last_day < day_of(when):
            self.close_day(self.last_day)
        if self.pending and when - self.published >= self.settings.output_interval_sec:
            self.publish(when)

    # -- arcs ----------------------------------------------------------------

    def close(self, satellite: int) -> None:
        """End a satellite's arc, as two where it rose and set inside the elevation limits."""
        rows = np.array(self.open.pop(satellite))
        top = int(np.argmax(rows[:, 1]))
        pieces = [rows] if top in (0, len(rows) - 1) else [rows[:top + 1], rows[top:]]
        for piece in pieces:
            self.finish(satellite, piece)

    def finish(self, satellite: int, rows: np.ndarray) -> None:
        """Measure one arc, place it on its track and write what it gave."""
        settings = self.settings
        when, elevation, azimuth, snr = rows.T
        rising = bool(elevation[-1] > elevation[0])
        low = int(np.argmin(elevation))
        middle = float(np.median(when))
        record = {'satellite': satellite, 'frequency': 20, 'direction': 'rising' if rising else 'setting',
                  'azimuth_deg': round(float(azimuth[low]), 2), 'sample_count': len(when),
                  'median_observation_time_ns': int(middle * 1e9)}

        def write(accepted: bool, reason: str = '', **more) -> None:
            self.record('soil_arcs', 'soil_arc', float(when[-1]),
                        {**record, **more, 'accepted': accepted, 'reason': reason})

        if len(when) < settings.min_arc_points:
            return write(False, 'too few points')
        if elevation.min() > settings.min_elevation_deg + settings.elevation_slack_deg \
                or elevation.max() < settings.max_elevation_deg - settings.elevation_slack_deg:
            return write(False, 'does not span the elevation limits')
        sine = np.sin(np.radians(elevation))
        volts = detrend(elevation, snr, settings.detrend_order)
        height, peak_to_noise = scan(sine, volts, settings)
        record.update(reflector_height_m=round(height, 3), peak_to_noise=round(peak_to_noise, 2))
        if peak_to_noise < settings.min_peak_to_noise:
            return write(False, 'weak peak')
        number = self.track_of(satellite, rising, float(azimuth[low]))
        track = self.tracks[number]
        track['arc_count'] += 1
        track['mean_azimuth_deg'] += 0.1 * float(wrap(azimuth[low] - track['mean_azimuth_deg']))
        record['path_id'] = number
        index = len(self.arcs['time'])
        phase = amplitude = float('nan')
        if track['height_m'] is not None:
            phase, amplitude = fit_phase(sine, volts, track['height_m'])
        for name, value in zip(self.ARC_COLUMNS, (middle, number, height, peak_to_noise, phase, amplitude)):
            self.arcs[name].append(value)
        if track['height_m'] is None:
            # the arc's samples are kept until its track has a height to fit them at
            held = self.gathering.setdefault(number, [])
            held.append((index, sine.round(6).tolist(), volts.round(3).tolist()))
            if len(held) >= settings.track_arcs:
                self.fix_height(number)
                phase, amplitude = self.arcs['phase'][index], self.arcs['amplitude'][index]
        self.pending = True
        if np.isnan(phase):
            return write(True, 'track height not yet fixed')
        dry = self.dry.get(number)
        vwc = None if dry is None else self.vwc_of(-float(wrap(phase - dry))) + self.level
        write(True, phase_deg=round(phase, 2), amplitude=round(amplitude, 3),
              apriori_height_m=track['height_m'], vwc=None if vwc is None else round(vwc, 4))

    def track_of(self, satellite: int, rising: bool, azimuth: float) -> int:
        """The track of a pass that crosses its lowest elevation at ``azimuth``, added when there is none."""
        direction = 'rising' if rising else 'setting'
        best, nearest = None, self.settings.track_azimuth_deg
        for number, one in self.tracks.items():
            if one['satellite'] != satellite or one['direction'] != direction:
                continue
            apart = abs(float(wrap(azimuth - one['mean_azimuth_deg'])))
            if apart <= nearest:
                best, nearest = number, apart
        if best is None:
            best = max(self.tracks, default=0) + 1
            self.tracks[best] = {'path_id': best, 'satellite': satellite, 'constellation': 'G',
                                 'direction': direction, 'start_azimuth_deg': round(azimuth, 2),
                                 'mean_azimuth_deg': azimuth, 'arc_count': 0, 'height_m': None,
                                 'height_std_m': None, 'status': 'gathering'}
        return best

    def fix_height(self, number: int) -> None:
        """Fix a track's height at the median of its arcs' heights and give those arcs their phases."""
        track, held = self.tracks[number], self.gathering.pop(number)
        heights = np.array([self.arcs['height'][index] for index, _, _ in held])
        track['height_m'] = round(float(np.median(heights)), 3)
        track['height_std_m'] = round(float(heights.std()), 3)
        track['status'] = 'fixed'
        for index, sine, volts in held:
            phase, amplitude = fit_phase(np.array(sine), np.array(volts), track['height_m'])
            self.arcs['phase'][index], self.arcs['amplitude'][index] = phase, amplitude

    # -- soil moisture ---------------------------------------------------------

    def vwc_of(self, above_dry_deg: float | np.ndarray):
        """Volumetric water content, as a fraction, of a phase above its track's dry level."""
        return self.settings.dry_vwc + self.settings.percent_per_degree / 100.0 * above_dry_deg

    def solve(self, whole: bool) -> dict:
        """Every arc's soil moisture from its track's phases as they stand, and the curve through them.

        A ``whole`` solve draws the curve through every arc held, and from it decides which tracks to
        leave out and where the driest level lies.  Any other solve draws it through the last weeks
        alone, which is all an estimate of now needs."""
        settings = self.settings
        when, track, phase = (np.array(self.arcs[name]) for name in ('time', 'track', 'phase'))
        vwc = np.full(len(when), np.nan)
        self.dry = {}
        for number in np.unique(track[np.isfinite(phase)]).astype(int):
            mine = np.flatnonzero((track == number) & np.isfinite(phase))
            if len(mine) < settings.track_arcs:
                continue
            centre = np.degrees(np.angle(np.exp(1j * np.radians(phase[mine])).mean()))
            # the phase falls as the soil wets, so it is turned over to rise with it
            wet = -wrap(phase[mine] - centre)
            lowest = np.sort(wet)[:max(1, int(round(settings.dry_fraction * len(wet))))]
            dry = float(np.median(lowest))
            above = wet - dry
            kept = (above > settings.min_phase_deg) & (above < settings.max_phase_deg)
            vwc[mine[kept]] = self.vwc_of(above[kept])
            #: the phase of the track's dry level, which a new arc's phase is measured from
            self.dry[int(number)] = float((centre - dry) % 360.0)
        if not whole:
            vwc[np.isin(track, sorted(self.left_out))] = np.nan
            recent = when > self.newest - settings.nowcast_window_sec
            curve = self.curve(when[recent], vwc[recent])
        else:
            curve = self.curve(when, vwc)
            if curve is not None:
                # a track that does not follow the others is left out and the curve drawn again
                for number in self.dry:
                    mine = (track == number) & np.isfinite(vwc)
                    if mine.sum() >= 5:
                        self.scatter[number] = float(np.sqrt(np.mean((vwc[mine] - curve(when[mine])) ** 2)))
                self.left_out = {number for number, value in self.scatter.items()
                                 if number in self.dry and value > settings.max_track_scatter}
                if self.left_out:
                    vwc[np.isin(track, sorted(self.left_out))] = np.nan
                    curve = self.curve(when, vwc)
                # a track's dry level is the middle of its driest arcs, so the curve never comes down
                # to it; the whole series is moved so that the curve's own driest is the driest soil
                good = np.isfinite(vwc)
                self.level = settings.dry_vwc - float(np.percentile(curve(when[good]), settings.level_percentile))
            for number, one in self.tracks.items():
                one['scatter'] = None if number not in self.scatter else round(self.scatter[number], 4)
                if one['height_m'] is not None:
                    one['status'] = ('gathering phases' if number not in self.dry else
                                     'left out' if number in self.left_out else 'used')
        level = self.level
        return {'time': when, 'track': track, 'vwc': vwc + level,
                'curve': None if curve is None else (lambda instants: curve(instants) + level)}

    def curve(self, when: np.ndarray, vwc: np.ndarray):
        """A smoothing spline of soil moisture against time through the arcs, or None with too few of them."""
        good = np.isfinite(vwc)
        if good.sum() < 10:
            return None
        order = np.argsort(when[good], kind='stable')
        x, y = when[good][order] / 86400.0, vwc[good][order]
        for _ in range(2):
            # arcs that end in the same second are averaged, as the spline needs rising times
            unique, inverse = np.unique(x, return_inverse=True)
            mean = np.bincount(inverse, y) / np.bincount(inverse)
            if len(unique) < 5:
                return None
            spline = make_smoothing_spline(unique, mean, lam=self.settings.smoothing)
            residual = y - spline(x)
            spread = 1.4826 * np.median(np.abs(residual - np.median(residual)))
            keep = np.abs(residual) <= 3.0 * max(spread, 1e-4)
            if keep.all():
                break
            x, y = x[keep], y[keep]
        return lambda instants: spline(np.asarray(instants) / 86400.0)

    def publish(self, when: float, whole: bool = False) -> None:
        """Work the series out again and write it.

        The estimate is recorded at every publish.  The series over every arc held, the whole-file
        documents and the checkpoint are written when ``whole`` is set or some seconds have passed,
        which a replay's publishes do not wait for."""
        settings = self.settings
        whole = whole or time.time() - self.documents_written >= self.DOCUMENT_SEC
        solved = self.solve(whole)
        self.published, self.pending = when, False
        times, vwc, curve = solved['time'], solved['vwc'], solved['curve']
        good = np.isfinite(vwc)
        used = [one for one in self.tracks.values() if one['status'] == 'used']
        nowcast = None
        if curve is not None:
            last = float(times[good].max())
            nowcast = {'time': last, 'vwc': round(float(np.clip(curve(last), 0.0, 0.6)), 4),
                       'arcs_last_day': int((times[good] > last - 86400.0).sum())}
            self.record('soil_moisture_estimates', 'soil_moisture_estimate', when, {
                'signal': '20', 'vwc': nowcast['vwc'], 'estimate_time': nowcast['time'],
                'arcs_last_day': nowcast['arcs_last_day'], 'tracks_used': len(used)})
        else:
            self.record('soil_moisture_estimates', 'soil_moisture_estimate_unavailable', when, {
                'reason': f'no track has its {settings.track_arcs} arcs yet'})
        if not whole:
            return
        self.documents_written = time.time()
        series_t: list[int] = []
        series_v: list[float | None] = []
        if curve is not None:
            first = float(times[good].min())
            grid = np.arange(np.ceil(first / settings.series_step_sec) * settings.series_step_sec,
                             last, settings.series_step_sec)
            grid = np.append(grid, last)
            placed = np.sort(times[good])
            after = np.searchsorted(placed, grid).clip(1, len(placed) - 1)
            bridged = (placed[after] - placed[after - 1] > settings.max_bridge_sec) \
                & (grid > placed[after - 1]) & (grid < placed[after])
            values = np.clip(curve(grid), 0.0, 0.6)
            series_t = [round(float(one)) for one in grid]
            series_v = [None if gap else round(float(one), 4) for one, gap in zip(values, bridged)]
        listed = [self.tracks[key] for key in sorted(self.tracks)]
        atomic_write_json(self.path / 'paths.json', {'station': settings.station, 'paths': listed})
        atomic_write_json(self.path / 'soil_moisture.json', {
            'station': settings.station, 'engine': {'name': NAME, 'version': VERSION},
            'published_time': when, 'nowcast': nowcast,
            'counts': {'arcs': int(len(times)), 'arcs_with_vwc': int(good.sum()),
                       'tracks': len(self.tracks), 'tracks_used': len(used)},
            'dry_vwc': settings.dry_vwc, 'level': round(self.level, 4),
            'series': {'time': series_t, 'vwc': series_v},
            'arcs': {'time': [round(float(one)) for one in times[good]],
                     'vwc': [round(float(one), 4) for one in vwc[good]],
                     'track': [int(one) for one in solved['track'][good]]},
            'tracks': listed})
        self.checkpoint(when)

    # -- the run directory -----------------------------------------------------

    def record(self, stream: str, kind: str, when: float, data: dict) -> None:
        out = self.streams[stream]
        out.write(json.dumps({'kind': kind, 'event_time_ns': int(round(when * 1e9)), 'data': data},
                             sort_keys=True, separators=(',', ':')) + '\n')
        out.flush()

    def metadata(self, finished: bool = False) -> None:
        atomic_write_json(self.path / 'run_metadata.json', {
            'engine': {'name': NAME, 'version': VERSION, 'product': PRODUCT},
            'station': self.settings.station,
            'start_day': pair(self.first_day), 'end_day': pair(self.last_day),
            'config': asdict(self.settings),
            'rows_read': self.rows_read, 'rows_kept': self.rows_kept,
            'cpu_sec': time.process_time() - self.cpu_started, 'wall_clock_sec': time.time() - self.started,
            'finished_at_utc': datetime.now(timezone.utc).isoformat(timespec='seconds') if finished else None,
        })

    def close_day(self, day: date) -> None:
        """Publish at the end of a UTC day and write its checkpoint, by which a bootstrap's progress is counted."""
        end = datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp() + 86400.0
        self.publish(end, whole=True)
        # the day's own file holds only the cursor: the whole state is in checkpoint.json.gz beside it
        atomic_write_json(self.path / 'checkpoints' / f'{day.year}_{day.timetuple().tm_yday:03d}.json.gz',
                          {'cursor': {'event_time_ns': int(round(end * 1e9))}, 'state_in': 'checkpoint.json.gz'})
        self.last_day = day + timedelta(days=1)
        self.metadata()

    def checkpoint(self, when: float) -> None:
        self.cursor = max(self.cursor, when)
        atomic_write_json(self.path / 'checkpoint.json.gz', {
            'cursor': {'event_time_ns': int(round(self.cursor * 1e9))},
            'engine': NAME, 'version': VERSION,
            'first_day': pair(self.first_day), 'last_day': pair(self.last_day),
            'published': self.published, 'pending': self.pending,
            'tracks': list(self.tracks.values()),
            'arcs': {name: [None if one != one else round(one, 4) for one in column]
                     for name, column in self.arcs.items()},
            'gathering': {str(number): held for number, held in self.gathering.items()},
            'open': {str(satellite): rows for satellite, rows in self.open.items()},
        })

    def _saved(self, resume_from: Path | None) -> dict | None:
        """The state to carry on from: this run's own checkpoint, else the one named to resume from."""
        places = [self.path / 'checkpoint.json.gz']
        if resume_from is not None:
            # a day's checkpoint holds only a cursor, and the state is in the run's checkpoint beside it
            places += [resume_from, resume_from.parent.parent / 'checkpoint.json.gz']
        for place in places:
            try:
                state = read_checkpoint(place)
            except (OSError, ValueError):
                continue
            if 'arcs' in state:
                return state
        if resume_from is not None:
            raise SystemExit(f'{NAME} found no state to resume from at {resume_from}')
        return None

    def _restore(self, state: dict) -> None:
        self.cursor = self.newest = float(state['cursor']['event_time_ns']) / 1e9
        day = lambda one: None if one is None else date(one[0], 1, 1) + timedelta(days=one[1] - 1)
        self.first_day, self.last_day = day(state['first_day']), day(state['last_day'])
        self.published, self.pending = float(state['published']), bool(state['pending'])
        self.tracks = {int(one['path_id']): one for one in state['tracks']}
        self.arcs = {name: [float('nan') if one is None else float(one) for one in state['arcs'][name]]
                     for name in self.ARC_COLUMNS}
        self.gathering = {int(number): [(int(index), sine, volts) for index, sine, volts in held]
                          for number, held in state['gathering'].items()}
        self.open = {int(satellite): [tuple(row) for row in rows] for satellite, rows in state['open'].items()}
        self.solve(whole=True)

    def finish_run(self) -> None:
        """Write what is held when the input ends or the engine is stopped."""
        if self.newest > float('-inf'):
            self.publish(self.newest, whole=True)
        self.metadata(finished=True)
        for out in self.streams.values():
            out.close()


class Stopped(Exception):
    """Raised in the reading loop when the engine is asked to stop."""


def _stop(*_: object) -> None:
    raise Stopped


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('station')
    parser.add_argument('--output-dir', type=Path, required=True)
    parser.add_argument('--resume-from', type=Path)
    args = parser.parse_args(argv)
    engine = Engine(Settings(args.station.lower()), args.output_dir, args.resume_from)
    print(f'{NAME} {VERSION} on {args.station.lower()}: {len(engine.arcs["time"])} arcs held',
          file=sys.stderr, flush=True)
    signal.signal(signal.SIGTERM, _stop)
    try:
        for line in sys.stdin:
            try:
                engine.take(line)
            except (ValueError, IndexError):
                continue
    except Stopped:
        pass
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    engine.finish_run()
    return 0


if __name__ == '__main__':
    sys.exit(main())
