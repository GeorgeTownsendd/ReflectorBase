"""How an engine is described: its product, its viewer and the stations it can follow."""

import json

from reflectorbase import engines


def test_the_packaged_engines_are_discovered(monkeypatch, tmp_path):
    monkeypatch.setenv('REFLECTORBASE_HOME', str(tmp_path))
    monkeypatch.delenv('REFLECTORBASE_ENGINE', raising=False)
    engines.current.cache_clear()
    assert engines.current().name == 'invsnr_rt'

    found = {}
    for name in ('invsnr_rt', 'soilmoisture-demo'):
        monkeypatch.setenv('REFLECTORBASE_ENGINE', name)
        engines.current.cache_clear()
        found[name] = engines.current()
    engines.current.cache_clear()
    assert found['invsnr_rt'].product == 'water_level' and found['invsnr_rt'].viewer is None
    assert found['invsnr_rt'].bootstrap_days == 7
    assert found['soilmoisture-demo'].product == 'soil_moisture'
    assert found['soilmoisture-demo'].viewer is not None and found['soilmoisture-demo'].describe()['viewer']
    assert 'waterlevel-demo' not in engines.PACKAGED


def test_every_product_has_its_stations():
    for product in ('water_level', 'soil_moisture'):
        stations = json.loads(engines.stations_file(product).read_text())['stations']
        assert stations and all(one['ntrip']['mountpoint'] == one['igs'] + '0' for one in stations)
