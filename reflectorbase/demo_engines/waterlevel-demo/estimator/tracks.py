"""The station's tracks: the passes of one satellite, rising or setting, that begin at one azimuth.

A pass is matched to a track by where it begins, which is known from its first
row, so a pass still in progress is already on its track.  The tolerance is the
one gnssrefl's ``tracks`` matches arcs with.
"""

from __future__ import annotations

from gnssrefl.tracks import AZ_TOL

CONSTELLATIONS = {0: 'G', 1: 'R', 2: 'E', 3: 'C'}


class Tracks:
    """Tracks by number, as the run directory's ``paths.json`` lists them."""

    def __init__(self, listed: list[dict] | None = None):
        self.listed = {int(one['path_id']): one for one in listed or ()}
        self.changed = False

    def find(self, satellite: int, rising: bool, azimuth: float, add: bool = True) -> int | None:
        """The track of a pass that begins at ``azimuth``, added when there is none and ``add`` is set."""
        direction = 'rising' if rising else 'setting'
        best, nearest = None, AZ_TOL
        for number, one in self.listed.items():
            if one['satellite'] != satellite or one.get('direction') != direction:
                continue
            apart = abs((azimuth - one['start_azimuth_deg'] + 180.0) % 360.0 - 180.0)
            if apart <= nearest:
                best, nearest = number, apart
        if best is None and add:
            best = max(self.listed, default=0) + 1
            self.listed[best] = {
                'path_id': best, 'satellite': int(satellite),
                'constellation': CONSTELLATIONS.get(satellite // 100, '?'), 'direction': direction,
                'start_azimuth_deg': float(azimuth), 'mean_azimuth_deg': float(azimuth),
                'status': 'in limits', 'active': True, 'arc_count': 0}
            self.changed = True
        return best
