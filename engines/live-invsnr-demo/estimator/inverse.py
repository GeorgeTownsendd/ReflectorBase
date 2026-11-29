"""A reflector height curve from a window of SNR data by a B-spline least-squares fit.

This is a small demonstration of the inverse modelling of SNR data introduced
by Strandberg, Hobiger and Haas (2016), following David Purnell's
implementation of it, which gnssrefl (Kristine Larson's GNSS interferometric
reflectometry package) distributes as ``invsnr``.  The reflector height is a
cubic B-spline in time, each satellite arc keeps its own amplitude and phase,
and the spline coefficients are those that best reproduce the detrended SNR of
every arc in the window at once.  It is not gnssrefl's code and leaves out much
of what ``invsnr`` does; use gnssrefl itself for analysis.

Strandberg, J., T. Hobiger and R. Haas (2016), Improving GNSS-R sea level
determination through inverse modeling of SNR data, Radio Science, 51(8),
1286-1296, doi:10.1002/2016RS006057.

Purnell, D., N. Gomez, N. H. Chan, J. Strandberg, D. M. Holland and T. Hobiger
(2020), Quantifying the uncertainty in ground-based GNSS-reflectometry sea
level measurements, IEEE Journal of Selected Topics in Applied Earth
Observations and Remote Sensing, 13, 4419-4428,
doi:10.1109/JSTARS.2020.3010413.

gnssrefl: https://github.com/kristinemlarson/gnssrefl
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
from scipy.interpolate import BSpline
from scipy.optimize import least_squares

#: A satellite's rows this far apart in time belong to different arcs.
ARC_GAP_SEC = 300.0
MIN_ARC_POINTS = 20
MIN_ARC_SPAN_DEG = 6.0
DETREND_DEGREE = 3
HEIGHT_STEP_M = 0.01
#: An arc whose periodogram peak is under this many times its mean is not used.
MIN_PEAK_TO_NOISE = 3.0
#: An arc height further than this from the curve through the others is not used.
MIN_OUTLIER_M = 0.25


@dataclass
class Arc:
    """One satellite pass on one signal, detrended and scaled to unit variance."""

    satellite: int
    frequency: int
    time: np.ndarray
    sin_elevation: np.ndarray
    snr: np.ndarray
    wavenumber: float
    azimuth: float
    elevation_span: float
    height: float = float('nan')
    peak_to_noise: float = 0.0
    amplitude: float = 0.0
    used: bool = False
    reason: str = ''

    @property
    def mid_time(self) -> float:
        return float(np.median(self.time))


@dataclass
class Fit:
    """The fitted curve over a window and the arcs it was fitted to."""

    start: float
    stop: float
    knots: np.ndarray
    coefficients: np.ndarray
    arcs: list[Arc] = field(default_factory=list)
    residual_rms: float = float('nan')
    converged: bool = False
    iterations: int = 0

    def height(self, when: float | np.ndarray) -> np.ndarray:
        """The reflector height in metres at instants inside the window."""
        return BSpline(self.knots, self.coefficients, 3)(np.clip(when, self.start, self.stop))

    @property
    def used(self) -> list[Arc]:
        return [arc for arc in self.arcs if arc.used]


def split_arcs(time, satellite, elevation, azimuth, snr, frequency_of, wavelength_of):
    """Cut rows into arcs: one satellite, one signal, one rising or setting pass.

    ``snr`` is rows by signal columns in dB-Hz with zero where a signal is absent.
    ``frequency_of(column, satellite)`` names the signal in a column, or None.
    """
    arcs = []
    for sat in np.unique(satellite):
        rows = np.flatnonzero(satellite == sat)
        rows = rows[np.argsort(time[rows], kind='stable')]
        if len(rows) < MIN_ARC_POINTS:
            continue
        rising = np.diff(elevation[rows]) > 0
        cut = (np.diff(time[rows]) > ARC_GAP_SEC) | np.r_[False, rising[1:] != rising[:-1]]
        for piece in np.split(rows, np.flatnonzero(cut) + 1):
            for column in range(snr.shape[1]):
                frequency = frequency_of(column, int(sat))
                if frequency is None:
                    continue
                keep = piece[snr[piece, column] > 0]
                if len(keep) < MIN_ARC_POINTS:
                    continue
                span = float(np.ptp(elevation[keep]))
                if span < MIN_ARC_SPAN_DEG:
                    continue
                sin_e = np.sin(np.radians(elevation[keep]))
                volts = 10.0 ** (snr[keep, column] / 20.0)
                detrended = volts - np.polyval(np.polyfit(sin_e, volts, DETREND_DEGREE), sin_e)
                scale = float(np.std(detrended))
                if not np.isfinite(scale) or scale == 0.0:
                    continue
                arcs.append(Arc(int(sat), int(frequency), time[keep].astype(float), sin_e,
                                detrended / scale, 4.0 * np.pi / wavelength_of(frequency, int(sat)),
                                float(np.median(azimuth[keep])), span, amplitude=scale))
    return arcs


def spectral_height(arc: Arc, min_height: float, max_height: float) -> None:
    """Set the arc's height to the peak of its periodogram and score the peak against the mean."""
    heights = np.arange(min_height, max_height + HEIGHT_STEP_M, HEIGHT_STEP_M)
    phase = np.outer(heights * arc.wavenumber, arc.sin_elevation)
    power = np.abs(np.exp(-1j * phase) @ arc.snr) * 2.0 / len(arc.snr)
    peak = int(np.argmax(power))
    arc.height = float(heights[peak])
    arc.peak_to_noise = float(power[peak] / np.mean(power))
    arc.amplitude *= float(power[peak])


def knot_vector(start: float, stop: float, spacing: float) -> np.ndarray:
    """Clamped cubic knots from start to stop, spaced as near to ``spacing`` as divides the window."""
    intervals = max(1, int(round((stop - start) / spacing)))
    inner = np.linspace(start, stop, intervals + 1)
    return np.r_[[start] * 3, inner, [stop] * 3]


def _basis(knots: np.ndarray, when: np.ndarray) -> np.ndarray:
    return BSpline.design_matrix(np.clip(when, knots[0], knots[-1]), knots, 3).toarray()


def _through_heights(basis: np.ndarray, heights: np.ndarray) -> np.ndarray:
    """Coefficients of the curve through arc heights, at their median where no arc reaches."""
    centre = float(np.median(heights))
    return centre + np.linalg.lstsq(basis, heights - centre, rcond=1e-6)[0]


def remembered_height(arc: Arc, min_height: float, max_height: float,
                      seen: dict[tuple, tuple[float, float, float]]) -> None:
    """Set the arc's height as ``spectral_height`` does, from ``seen`` when the same arc was scanned before."""
    key = (arc.satellite, arc.frequency, len(arc.time), float(arc.time[0]), float(arc.time[-1]),
           min_height, max_height)
    found = seen.get(key)
    if found is None:
        spectral_height(arc, min_height, max_height)
        seen[key] = (arc.height, arc.peak_to_noise, arc.amplitude)
    else:
        arc.height, arc.peak_to_noise, arc.amplitude = found


def fit_window(arcs: list[Arc], start: float, stop: float, *, knot_spacing: float,
               min_height: float, max_height: float,
               min_peak_to_noise: float = MIN_PEAK_TO_NOISE,
               seen: dict[tuple, tuple[float, float, float]] | None = None) -> Fit | None:
    """Fit one height curve to every usable arc in the window, or None if too few are usable.

    ``seen`` keeps each arc's spectral scan between calls, so an arc that has
    not changed since the last window is not scanned again."""
    knots = knot_vector(start, stop, knot_spacing)
    seen = {} if seen is None else seen
    for arc in arcs:
        remembered_height(arc, min_height, max_height, seen)
        on_edge = min(arc.height - min_height, max_height - arc.height) < 2 * HEIGHT_STEP_M
        arc.reason = ('weak peak' if arc.peak_to_noise < min_peak_to_noise
                      else 'height at limit' if on_edge else '')
    good = [arc for arc in arcs if not arc.reason]
    for _ in range(3):  # drop arcs that disagree with the curve through the rest
        if len(good) < 3:
            return None
        middle = _basis(knots, np.array([arc.mid_time for arc in good]))
        heights = np.array([arc.height for arc in good])
        misfit = np.abs(heights - middle @ _through_heights(middle, heights))
        limit = max(MIN_OUTLIER_M, 3.0 * 1.4826 * float(np.median(misfit)))
        if not (misfit > limit).any():
            break
        for arc, off in zip(good, misfit > limit):
            if off:
                arc.reason = 'far from the other arcs'
        good = [arc for arc in good if not arc.reason]
    first = np.clip(_through_heights(middle, heights), min_height + HEIGHT_STEP_M, max_height - HEIGHT_STEP_M)
    # every point of every arc in one array, with the arc each belongs to
    basis = np.vstack([_basis(knots, arc.time) for arc in good])
    snr = np.concatenate([arc.snr for arc in good])
    scale = np.concatenate([arc.wavenumber * arc.sin_elevation for arc in good])
    owner = np.repeat(np.arange(len(good)), [len(arc.time) for arc in good])
    count = len(good)

    def residuals(coefficients: np.ndarray) -> np.ndarray:
        """What is left of each arc once its own best amplitude and phase are taken off."""
        phase = scale * (basis @ coefficients)
        cos, sin = np.cos(phase), np.sin(phase)
        cc = np.bincount(owner, cos * cos, count)
        ss = np.bincount(owner, sin * sin, count)
        cs = np.bincount(owner, cos * sin, count)
        yc = np.bincount(owner, snr * cos, count)
        ys = np.bincount(owner, snr * sin, count)
        determinant = cc * ss - cs * cs
        sound = determinant > 1e-10 * cc * ss
        safe = np.where(sound, determinant, 1.0)
        along_cos = np.where(sound, (yc * ss - ys * cs) / safe,
                             np.where(cc >= ss, yc / np.maximum(cc, 1e-300), 0.0))
        along_sin = np.where(sound, (ys * cc - yc * cs) / safe,
                             np.where(cc >= ss, 0.0, ys / np.maximum(ss, 1e-300)))
        return snr - along_cos[owner] * cos - along_sin[owner] * sin

    solved = least_squares(residuals, first, loss='soft_l1', f_scale=1.0, max_nfev=40,
                           bounds=(min_height, max_height))
    for arc in good:
        arc.used, arc.reason = True, 'used'
    return Fit(start, stop, knots, solved.x, arcs, float(np.sqrt(np.mean(solved.fun ** 2))),
               bool(solved.success), int(solved.nfev))
