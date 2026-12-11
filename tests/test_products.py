"""Reading and judging each product's estimates on small synthetic series."""

import json
from datetime import datetime, timezone

import numpy as np
import pytest

from reflectorbase import products, score


def utc(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


def stamp(when: float) -> str:
    return datetime.fromtimestamp(when, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


START, STOP = utc('2024-01-02T00:00'), utc('2024-01-06T00:00')


def test_every_product_has_stations_and_names_a_packaged_baseline():
    from reflectorbase import engines
    for product in products.PRODUCTS.values():
        assert product.stations.is_file() and product.baseline in engines.PACKAGED
    assert products.get('water_level').default_viewer and not products.get('soil_moisture').default_viewer
    with pytest.raises(ValueError, match='no product'):
        products.get('snow_depth')


def soil_run(tmp_path, bias: float, noise: float = 0.0):
    hours = np.arange(START - 86400.0, STOP + 86400.0, 3600.0)
    truth = 0.2 + 0.05 * np.sin(hours / 40000.0)
    with open(tmp_path / 'ref.csv', 'w') as out:
        out.write('# a comment\ntimestamp,soil_moisture_m3m3\n')
        for when, value in zip(hours, truth):
            out.write(f'{stamp(when)},{value}\n')
    wobble = noise * np.where(np.arange(len(hours)) % 2, 1.0, -1.0)
    with open(tmp_path / 'soil_moisture_estimates.jsonl', 'w') as out:
        for when, value, off in zip(hours, truth, wobble):
            out.write(json.dumps({'kind': 'soil_moisture_estimate', 'event_time_ns': int(when * 1e9),
                                  'data': {'series': {'20': value + bias + off, 'combined': {'vwc': value}}}}) + '\n')


def test_soil_moisture_recovers_bias_and_unbiased_error(tmp_path):
    soil_run(tmp_path, bias=0.03, noise=0.01)
    product = products.of_run(tmp_path)
    assert product.name == 'soil_moisture'
    outputs = products.judge_run(product, tmp_path, tmp_path / 'ref.csv', START, STOP)
    assert list(outputs) == ['20', 'combined']
    assert outputs['20']['nowcast']['bias'] == pytest.approx(0.03, abs=1e-3)
    assert outputs['20']['nowcast']['ubrmse'] == pytest.approx(0.01, abs=1e-3)
    assert outputs['combined']['nowcast']['rmse'] == pytest.approx(0.0, abs=1e-9)
    assert outputs['20']['window_utc'] == ['2024-01-02T00:00:00Z', '2024-01-06T00:00:00Z']


def test_a_run_without_estimates_cannot_be_judged(tmp_path):
    soil_run(tmp_path, bias=0.0)
    (tmp_path / 'soil_moisture_estimates.jsonl').write_text('')
    with pytest.raises(ValueError, match='no estimates'):
        products.judge_run(products.get('soil_moisture'), tmp_path, tmp_path / 'ref.csv', START, STOP)


def test_a_soil_moisture_estimate_must_name_its_output(tmp_path):
    soil_run(tmp_path, bias=0.0)
    (tmp_path / 'soil_moisture_estimates.jsonl').write_text(json.dumps({
        'kind': 'soil_moisture_estimate', 'event_time_ns': int(START * 1e9), 'data': {'vwc': 0.2}}) + '\n')
    with pytest.raises(ValueError, match='names no output'):
        products.get('soil_moisture').read_estimates(tmp_path)


def test_estimates_outside_the_period_are_named_as_the_missing_side(tmp_path):
    soil_run(tmp_path, bias=0.0)
    outputs = products.judge_run(products.get('soil_moisture'), tmp_path, tmp_path / 'ref.csv', STOP + 86400.0, STOP + 172800.0)
    assert {entry['error'] for entry in outputs.values()} == {'no estimates inside the window'}


def water_run(tmp_path, offset: float):
    minutes = np.arange(START - 3600.0, STOP + 3600.0, 600.0)
    tide = np.sin(minutes / 7000.0)
    with open(tmp_path / 'gauge.csv', 'w') as out:
        out.write('timestamp,value\n')
        for when, level in zip(minutes, tide):
            out.write(f'{stamp(when)},{level}\n')
    with open(tmp_path / 'tide_estimates.jsonl', 'w') as out:
        for index, (when, level) in enumerate(zip(minutes, tide)):
            out.write(json.dumps({'kind': 'tide_estimate', 'event_time_ns': int(when * 1e9), 'data': {
                'reflector_height_m': offset - level, 'converged': bool(index % 4),
                'lagged': [[when - 600.0, offset - np.sin((when - 600.0) / 7000.0)]]}}) + '\n')
        out.write(json.dumps({'kind': 'tide_estimate_unavailable', 'event_time_ns': int(STOP * 1e9),
                              'data': {'reason': 'none'}}) + '\n')


def test_water_level_is_the_negated_height_about_its_median_offset(tmp_path):
    water_run(tmp_path, offset=5.0)
    product = products.of_run(tmp_path)
    assert product.name == 'water_level'
    estimates = product.read_estimates(tmp_path)
    assert list(estimates) == ['water_level']
    assert products.first_estimate(estimates) == START - 3600.0
    entry = products.judge_run(product, tmp_path, tmp_path / 'gauge.csv', START, STOP)['water_level']
    assert entry['nowcast']['rmse_cm'] == pytest.approx(0.0, abs=1e-6)
    assert entry['lagged']['rmse_cm'] == pytest.approx(0.0, abs=1e-6)
    assert entry['nowcast']['publishes'] == entry['nowcast']['count']
    assert entry['nowcast']['unconverged'] == pytest.approx(entry['nowcast']['count'] / 4, abs=1)


def test_score_command_names_the_product_it_found(tmp_path, capsys):
    water_run(tmp_path, offset=2.0)
    assert score.main([str(tmp_path), str(tmp_path / 'gauge.csv'), '--json',
                       '--band', '20', '120', '--window', stamp(START), stamp(STOP)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['product'] == 'water_level'
    band = report['outputs']['water_level']['band'][f'{stamp(START)}/{stamp(STOP)}']
    assert set(band) == {'nowcast', 'lagged'} and 'corr' in band['nowcast']
