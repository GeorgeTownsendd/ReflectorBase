"""How an engine is described: its product, its viewer and the stations it can follow."""

import json

import pytest

from reflectorbase import engines, products


def test_the_packaged_engines_are_discovered(monkeypatch, tmp_path):
    monkeypatch.setenv('REFLECTORBASE_HOME', str(tmp_path))
    monkeypatch.delenv('REFLECTORBASE_ENGINE', raising=False)
    engines.current.cache_clear()
    assert engines.current().name == 'gnssrefl-invsnr-rt'

    found = {}
    for name in ('gnssrefl-invsnr-rt', 'soilmoisture-demo'):
        monkeypatch.setenv('REFLECTORBASE_ENGINE', name)
        engines.current.cache_clear()
        found[name] = engines.current()
    engines.current.cache_clear()
    assert found['gnssrefl-invsnr-rt'].product == 'water_level' and found['gnssrefl-invsnr-rt'].viewer is None
    assert found['gnssrefl-invsnr-rt'].bootstrap_days == 7
    assert found['soilmoisture-demo'].product == 'soil_moisture'
    assert found['soilmoisture-demo'].viewer is not None and found['soilmoisture-demo'].describe()['viewer']
    assert 'waterlevel-demo' not in engines.PACKAGED


def test_every_product_has_its_stations():
    for product in ('water_level', 'soil_moisture'):
        stations = json.loads(products.get(product).stations.read_text())['stations']
        assert stations and all(one['ntrip']['mountpoint'] == one['igs'] + '0' for one in stations)


def test_the_batch_gnssrefl_engines_are_packaged():
    for name, product in (('gnssrefl-vwc', 'soil_moisture'), ('gnssrefl-subdaily', 'water_level')):
        manifest = json.loads((engines.PACKAGED[name] / 'engine.json').read_text())
        assert manifest['name'] == name and manifest['product'] == product and manifest['batch'] is True


def test_batch_rows_become_snr_day_files(tmp_path):
    from reflectorbase import feed
    from reflectorbase.engines.gnssrefl_batch import Days
    source = [b' 5 10.0000 200.0000 86390.0 0.001 0.00 40.00 30.00 0.00 0.00 0.00',
              b' 5 10.1000 200.1000 30.0 0.001 0.00 41.00 31.00 0.00 0.00 0.00']
    from datetime import date
    rows = [*feed.stream_rows(source[:1], date(2023, 12, 31)), *feed.stream_rows(source[1:], date(2024, 1, 1))]
    days = Days(tmp_path, 'abcd')
    for _, _, line in rows:
        days.take(line)
    days.close()
    assert days.spans == {2023: (365, 365), 2024: (1, 1)}
    assert days.years() == ['2023', '-year_end', '2024']
    assert days.each_year(2)[1] == ['2024', '1', '-doy_end', '1', '-par', '2']
    written = (tmp_path / '2024' / 'snr' / 'abcd' / 'abcd0010.24.snr66').read_text().split()
    assert written[:4] == ['5', '10.1000', '200.1000', '30.0'] and written[6] == '41.00'
    # a day file made from the rows feeds back as the same rows
    again = list(feed.stream_rows([' '.join(written).encode()], date(2024, 1, 1)))
    assert again[0][2] == rows[1][2]


def test_engine_must_name_its_product(tmp_path, monkeypatch):
    folder = tmp_path / 'engines' / 'bare'
    folder.mkdir(parents=True)
    (folder / 'engine.json').write_text(json.dumps({'name': 'bare', 'run': ['{python}']}))
    monkeypatch.setenv('REFLECTORBASE_HOME', str(tmp_path))
    monkeypatch.setenv('REFLECTORBASE_ENGINE', 'bare')
    engines.current.cache_clear()
    with pytest.raises(ValueError, match='names no product'):
        engines.current()
    engines.current.cache_clear()
