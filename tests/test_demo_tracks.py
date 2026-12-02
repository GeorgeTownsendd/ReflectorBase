"""The demo engine's track list."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'reflectorbase' / 'demo_engines' / 'live-invsnr-demo' / 'estimator'))

from tracks import Tracks  # noqa: E402


def test_a_pass_that_begins_where_another_did_is_on_its_track():
    tracks = Tracks()
    first = tracks.find(5, True, 300.0)
    assert tracks.find(5, True, 303.0) == first
    assert tracks.find(5, True, 359.0) != first


def test_direction_and_satellite_separate_tracks():
    tracks = Tracks()
    first = tracks.find(5, True, 300.0)
    assert tracks.find(5, False, 300.0) != first
    assert tracks.find(6, True, 300.0) != first
    assert len(tracks.listed) == 3


def test_azimuths_either_side_of_north_are_close():
    tracks = Tracks()
    assert tracks.find(205, False, 358.5) == tracks.find(205, False, 1.0)


def test_nothing_is_added_unless_asked():
    tracks = Tracks()
    assert tracks.find(5, True, 300.0, add=False) is None
    assert not tracks.listed and not tracks.changed


def test_a_listed_track_is_found_again():
    tracks = Tracks()
    number = tracks.find(105, True, 40.0)
    again = Tracks(list(tracks.listed.values()))
    assert again.find(105, True, 41.0) == number and not again.changed
