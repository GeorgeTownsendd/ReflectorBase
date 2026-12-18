"""End-to-end test of the thin invsnr_rt ReflectorBase adapter engine."""

import json
import math
import os
import subprocess
import sys
from pathlib import Path

import numpy as np

from reflectorbase import engines
from reflectorbase.runs import read_checkpoint


def _synthetic_stream_lines(t0: float, duration_sec: float, dt: float = 30.0) -> list[str]:
    import gnssrefl.gnss_frequencies as gf

    wn_l1 = 2.0 * math.pi / gf.get_wavelength(1, 1)
    wn_l2 = 2.0 * math.pi / gf.get_wavelength(20, 1)
    w_m2 = 2.0 * math.pi / (12.4206 * 3600.0)

    passes = []
    for idx in range(int(duration_sec / 900.0) + 4):
        start_t = t0 + idx * 900.0 - 900.0
        dur = 2100.0
        sat = 1 + (idx % 10)
        rising = (idx % 2 == 0)
        az = float(100.0 + ((idx * 37) % 140))
        passes.append((start_t, dur, sat, rising, az))

    lines = []
    t = t0
    while t <= t0 + duration_sec:
        h = 6.0 + 0.8 * math.cos(w_m2 * (t - t0))
        for start_t, dur, sat, rising, az in passes:
            if not (start_t <= t <= start_t + dur):
                continue
            frac = (t - start_t) / dur
            el = (5.0 + 20.0 * frac) if rising else (25.0 - 20.0 * frac)
            rate = (20.0 / dur) if rising else (-20.0 / dur)
            sin_e = math.sin(math.radians(el))
            direct = 400.0 * (0.65 + 0.025 * el - 0.0002 * el * el)
            s1 = 20.0 * math.log10(max(direct + 45.0 * math.sin(2.0 * h * wn_l1 * sin_e + 0.5), 1.0))
            s2 = 20.0 * math.log10(max(direct + 35.0 * math.sin(2.0 * h * wn_l2 * sin_e - 0.3), 1.0))
            lines.append(f'{t:.3f} {sat} {el:.4f} {az:.4f} {rate:.6f} 0.0 {s1:.2f} {s2:.2f} 0.0 0.0 0.0\n')
        t += dt
    return lines


def test_invsnr_rt_adapter_runs_and_resumes(tmp_path, monkeypatch):
    monkeypatch.setenv('REFLECTORBASE_HOME', str(tmp_path))
    monkeypatch.setenv('REFLECTORBASE_ENGINE', 'gnssrefl-invsnr-rt')
    engines.current.cache_clear()
    eng = engines.current()
    engines.current.cache_clear()

    refl_code = tmp_path / 'refl_code'
    cfg_dir = refl_code / 'input' / 'abcd' / 'invsnr'
    cfg_dir.mkdir(parents=True)
    (cfg_dir / 'abcd.inv.json').write_text(json.dumps({
        'station': 'abcd',
        'lat': -42.5,
        'lon': 147.9,
        'ht': 5.0,
        'rhlims': [2.0, 10.0],
        'elvlims': [5.0, 25.0],
        'azilims': [90.0, 250.0],
    }))

    t0 = 1_748_736_000.0  # 2025-06-01T00:00:00Z
    lines = _synthetic_stream_lines(t0, duration_sec=6 * 3600.0, dt=30.0)
    mid = len(lines) // 2
    run_dir = tmp_path / 'run'
    env = {**eng.environment(os.environ), 'REFL_CODE': str(refl_code)}
    cmd = [*eng.run_command(), 'abcd', '--output-dir', str(run_dir)]

    # First half: runs and writes checkpoint
    done1 = subprocess.run(cmd, input=''.join(lines[:mid]), env=env, text=True, capture_output=True, check=True)
    assert done1.returncode == 0
    assert (run_dir / 'checkpoint.json.gz').is_file()
    assert (run_dir / 'run_metadata.json').is_file()

    # Second half: resumes from checkpoint and produces converged estimates + arcs
    done2 = subprocess.run(cmd, input=''.join(lines[mid:]), env=env, text=True, capture_output=True, check=True)
    assert done2.returncode == 0

    meta = json.loads((run_dir / 'run_metadata.json').read_text())
    assert meta['engine']['name'] == 'gnssrefl-invsnr-rt'
    assert meta['finished_at_utc'] is not None

    records = [json.loads(ln) for ln in (run_dir / 'tide_estimates.jsonl').read_text().splitlines() if ln.strip()]
    estimates = [r for r in records if r['kind'] == 'tide_estimate']
    assert len(estimates) > 20
    assert any(r['data']['lagged'] for r in estimates)

    arcs = [json.loads(ln) for ln in (run_dir / 'arc_estimates.jsonl').read_text().splitlines() if ln.strip()]
    assert len(arcs) > 5
    paths = json.loads((run_dir / 'paths.json').read_text())['paths']
    assert len(paths) > 0


def test_invsnr_rt_adapter_takes_two_azimuth_regions_and_knot_space(tmp_path, monkeypatch):
    monkeypatch.setenv('REFLECTORBASE_HOME', str(tmp_path))
    monkeypatch.setenv('REFLECTORBASE_ENGINE', 'gnssrefl-invsnr-rt')
    engines.current.cache_clear()
    eng = engines.current()
    engines.current.cache_clear()

    refl_code = tmp_path / 'refl_code'
    cfg_dir = refl_code / 'input' / 'abcd' / 'invsnr'
    cfg_dir.mkdir(parents=True)
    (cfg_dir / 'abcd.inv.json').write_text(json.dumps({
        'station': 'abcd', 'lat': -42.5, 'lon': 147.9, 'ht': 5.0,
        'rhlims': [2.0, 10.0], 'elvlims': [5.0, 25.0],
        'azilims': [90.0, 140.0, 190.0, 250.0], 'knot_space': 2.0,
    }))
    run_dir = tmp_path / 'run'
    lines = _synthetic_stream_lines(1_748_736_000.0, duration_sec=6 * 3600.0)
    subprocess.run([*eng.run_command(), 'abcd', '--output-dir', str(run_dir)], input=''.join(lines),
                   env={**eng.environment(os.environ), 'REFL_CODE': str(refl_code)},
                   text=True, capture_output=True, check=True)

    meta = json.loads((run_dir / 'run_metadata.json').read_text())
    assert meta['config']['azilims'] == [90.0, 140.0, 190.0, 250.0]
    azimuths = [json.loads(ln)['data']['azimuth_deg']
                for ln in (run_dir / 'arc_estimates.jsonl').read_text().splitlines()]
    assert any(89.999 <= one <= 140.001 for one in azimuths)
    assert any(189.999 <= one <= 250.001 for one in azimuths)
    assert not any(140.001 < one < 189.999 for one in azimuths)
    assert read_checkpoint(run_dir / 'checkpoint.json.gz')['estimator']['filter']['spacing'] == 7200.0
