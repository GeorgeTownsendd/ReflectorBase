"""How an engine is described: its product, its viewer and the stations it can follow."""

import json

from reflectorbase import engines


def test_the_demo_engines_are_packaged_with_their_products(monkeypatch, tmp_path):
    monkeypatch.setenv('REFLECTORBASE_HOME', str(tmp_path))
    found = {}
    for name in ('live-invsnr-demo', 'soilmoisture-demo'):
        monkeypatch.setenv('REFLECTORBASE_ENGINE', name)
        engines.current.cache_clear()
        found[name] = engines.current()
    engines.current.cache_clear()
    assert found['live-invsnr-demo'].product == 'water_level' and found['live-invsnr-demo'].viewer is None
    assert found['soilmoisture-demo'].product == 'soil_moisture'
    assert found['soilmoisture-demo'].viewer is not None and found['soilmoisture-demo'].describe()['viewer']


def test_every_product_has_its_stations():
    for product in ('water_level', 'soil_moisture'):
        stations = json.loads(engines.stations_file(product).read_text())['stations']
        assert stations and all(one['ntrip']['mountpoint'] == one['igs'] + '0' for one in stations)
