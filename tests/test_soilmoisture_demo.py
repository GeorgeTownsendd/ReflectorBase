"""The soil moisture demo engine: an arc's phase, and a run from rows to a published series."""

import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'reflectorbase' / 'demo_engines'
                       / 'soilmoisture-demo' / 'estimator'))

import engine as soil  # noqa: E402

ELEVATION = np.linspace(5.0, 25.0, 90)
SINE = np.sin(np.radians(ELEVATION))


def interference(height_m, phase_deg, amplitude=10.0):
    return amplitude * np.sin(4.0 * np.pi * height_m / soil.WAVELENGTH_M * SINE + np.radians(phase_deg))


def test_the_periodogram_finds_the_reflector_height():
    height, peak_to_noise = soil.scan(SINE, interference(1.7, 40.0), soil.Settings('test'))
    assert abs(height - 1.7) < 0.02 and peak_to_noise > 3.0


def test_the_phase_is_found_at_the_fixed_height():
    phase, amplitude = soil.fit_phase(SINE, interference(1.7, 123.0), 1.7)
    assert abs(phase - 123.0) < 1e-6 and abs(amplitude - 10.0) < 1e-6


def rows(day, phase_deg, satellite=7):
    """One rising pass on one day as stream lines, its SNR a trend with the interference upon it."""
    start = day * 86400.0 + 3600.0
    volts = 100.0 + 2.0 * ELEVATION + interference(1.7, phase_deg)
    for step, (elevation, value) in enumerate(zip(ELEVATION, volts)):
        yield (f'{start + 30.0 * step:.3f} {satellite} {elevation:.4f} 200.0000 0.006 '
               f'0.00 40.00 {20.0 * np.log10(value):.2f} 0.00 0.00 0.00')
    yield f'time {start + 30.0 * len(ELEVATION) + 1200.0:.3f}'


def test_a_wetter_pass_reads_wetter(tmp_path):
    settings = soil.Settings('test', track_arcs=10)
    engine = soil.Engine(settings, tmp_path, None)
    # forty dry days, whose phase is the track's dry level, then a day whose phase has fallen ten degrees
    for day in range(40):
        for line in rows(20000 + day, 100.0):
            engine.take(line)
    for line in rows(20040, 90.0):
        engine.take(line)
    engine.finish_run()
    document = json.loads((tmp_path / 'soil_moisture.json').read_text())
    assert document['counts']['tracks_used'] == 1
    assert abs(document['tracks'][0]['height_m'] - 1.7) < 0.02
    # a height a centimetre out moves every phase of the track alike, so it is the fall that is measured
    before, last = [json.loads(line)['data'] for line in (tmp_path / 'soil_arcs.jsonl').read_text().splitlines()][-2:]
    assert abs((last['phase_deg'] - before['phase_deg']) + 10.0) < 0.5
    values = np.array(document['arcs']['vwc'])
    assert abs((values[-1] - np.median(values[:-1])) - 0.148) < 0.01
    assert json.loads((tmp_path / 'run_metadata.json').read_text())['engine']['name'] == 'soilmoisture-demo'


def test_a_run_carries_on_from_its_checkpoint(tmp_path):
    settings = soil.Settings('test', track_arcs=10)
    engine = soil.Engine(settings, tmp_path / 'first', None)
    for day in range(20):
        for line in rows(20000 + day, 100.0):
            engine.take(line)
    engine.finish_run()
    again = soil.Engine(settings, tmp_path / 'second', tmp_path / 'first' / 'checkpoint.json.gz')
    assert len(again.arcs['time']) == 20 and again.tracks[1]['height_m'] == engine.tracks[1]['height_m']
    # rows at or before the cursor are not taken again
    for line in rows(20019, 100.0):
        again.take(line)
    assert len(again.arcs['time']) == 20
