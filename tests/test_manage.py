"""Tests for multi-caster live config, NOAA gauge fetching, and SNR compression."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone

from reflectorbase.manage import download, gauges, live


def test_streams_config_supports_multiple_casters(tmp_path):
    refl = tmp_path / 'refl_code'
    for code, lat, lon in (('spby', -42.5, 147.9), ('flck', 29.1, -83.0)):
        folder = refl / 'input' / code
        folder.mkdir(parents=True)
        (folder / f'{code}.json').write_text(json.dumps({'lat': lat, 'lon': lon, 'ht': 5.0}))
    (refl / 'input' / 'stream2snr.json').write_text(json.dumps({
        'casters': {
            live.CASTER: {'user': 'ga-user', 'password': 'ga-secret'},
            'ntrip.example.org': {'user': 'us-user', 'password': 'us-secret'},
        }
    }))

    streams = live.Streams(refl, tmp_path / 'stream2snr.log')
    cfg = streams.config({
        'spby': (live.CASTER, 'SPBY00AUS0'),
        'flck': ('ntrip.example.org', 'FLCK00USA0'),
    })

    assert set(cfg['casters']) == {live.CASTER, 'ntrip.example.org'}
    assert cfg['stations']['spby']['caster'] == live.CASTER
    assert cfg['stations']['flck']['caster'] == 'ntrip.example.org'
    assert cfg['stations']['flck']['mountpoint'] == 'FLCK00USA0'


def test_noaa_gauge_listing_readings_and_chunked_fetch_span(tmp_path):
    calls: list[str] = []

    def fake_fetch(url: str):
        calls.append(url)
        if 'stations.json' in url:
            return {'stations': [{'id': '8727520', 'name': 'Cedar Key', 'lat': 29.135, 'lng': -83.0317}]}
        return {'data': [{'t': '2024-06-01 00:00', 'v': '-0.246'}, {'t': '2024-06-01 00:06', 'v': '-0.272'}]}

    noaa = gauges.NOAA(fetch=fake_fetch)
    listed = noaa.listing(tmp_path)
    assert listed == [{'source': 'noaa', 'code': '8727520', 'location': 'Cedar Key', 'lat': 29.135, 'lon': -83.0317}]

    # A 40-day window splits into two <=31-day NOAA chunks.
    datum, rows = gauges.fetch_span(
        'noaa', '8727520', None,
        datetime(2024, 6, 1, tzinfo=timezone.utc),
        datetime(2024, 7, 10, tzinfo=timezone.utc),
        sources=(noaa,),
    )
    assert datum == 'MSL'
    assert rows == [('2024-06-01T00:00:00Z', -0.246), ('2024-06-01T00:06:00Z', -0.272)]
    assert len(calls) == 3  # 1 listing + 2 chunked data requests


def test_compress_snr_gzips_in_place(tmp_path):
    raw = tmp_path / 'ptld0010.24.snr66'
    raw.write_text('1 10.0 180.0 0.0 0.0 40.0 41.0 0.0 0.0 0.0 0.0\n')
    gz = download.compress_snr(raw)
    assert gz == tmp_path / 'ptld0010.24.snr66.gz'
    assert not raw.exists()
    assert gzip.decompress(gz.read_bytes()).decode().startswith('1 10.0 180.0')
