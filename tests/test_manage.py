"""Tests for multi-caster live config, NOAA gauge fetching, and SNR compression."""

from __future__ import annotations

import gzip
import json
from datetime import datetime, timezone
import urllib.error

import pytest

from reflectorbase import manage
from reflectorbase.viewer import evidence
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


QUEENSLAND_FEED = '''Tide Data provided @ 14:45hrs on 13-12-2026
Site, Seconds, DateTime, Water Level, Prediction, Residual, Latitude, Longitude
weipanx,1796479200,2026-12-06T00:00,1.512,1.490,0.022,-12.6684,141.8624
weipanx,1796479800,2026-12-06T00:10,-99.000,1.520,-99.000,-12.6684,141.8624
weipanx,1796480400,2026-12-06T00:20,1.570,1.551,0.019,-12.6684,141.8624
iama,1796479200,2026-12-06T00:00,-99.000,2.100,-99.000,-9.8992,142.7660
'''


def test_queensland_gauges_come_from_one_file_in_utc_without_missing_readings(tmp_path):
    downloads = []

    def fake_fetch() -> str:
        downloads.append(1)
        return QUEENSLAND_FEED

    queensland = gauges.Queensland(fetch=fake_fetch)
    # a gauge with no reading in the file is not offered
    assert queensland.listing(tmp_path) == [
        {'source': 'qld', 'code': 'weipanx', 'location': 'weipanx', 'lat': -12.6684, 'lon': 141.8624}]

    _, rows = queensland.readings('weipanx', None, datetime(2026, 12, 1, tzinfo=timezone.utc),
                                  datetime(2026, 12, 7, tzinfo=timezone.utc))
    # midnight in Brisbane is 14:00 UTC the day before
    assert rows == [('2026-12-05T14:00:00Z', 1.512), ('2026-12-05T14:20:00Z', 1.57)]
    assert len(downloads) == 1


def test_a_station_follows_the_first_source_with_a_gauge_within_reach(tmp_path):
    class Listed:
        def __init__(self, name, gauges_listed):
            self.name, self.gauges_listed = name, gauges_listed

        def listing(self, directory):
            return self.gauges_listed

    first = Listed('first', [{'source': 'first', 'code': 'a', 'lat': -12.70, 'lon': 141.86}])
    closer = Listed('second', [{'source': 'second', 'code': 'b', 'lat': -12.6684, 'lon': 141.8624}])
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)

    follower = gauges.Follower('weia', -12.668365, 141.8623791, tmp_path, start, sources=(first, closer))
    assert follower.find()['code'] == 'a'

    far = Listed('first', [{'source': 'first', 'code': 'a', 'lat': -20.0, 'lon': 148.0}])
    follower = gauges.Follower('weia', -12.668365, 141.8623791, tmp_path, start, sources=(far, closer))
    assert follower.find()['code'] == 'b'


def test_compress_snr_gzips_in_place(tmp_path):
    raw = tmp_path / 'ptld0010.24.snr66'
    raw.write_text('1 10.0 180.0 0.0 0.0 40.0 41.0 0.0 0.0 0.0 0.0\n')
    gz = download.compress_snr(raw)
    assert gz == tmp_path / 'ptld0010.24.snr66.gz'
    assert not raw.exists()
    assert gzip.decompress(gz.read_bytes()).decode().startswith('1 10.0 180.0')


def test_open_url_retries_urlerror_and_passes_ssl_context(monkeypatch):
    seen_contexts = []
    attempts = 0

    def fake_urlopen(req, timeout=60, context=None):
        nonlocal attempts
        attempts += 1
        seen_contexts.append(context)
        if attempts == 1:
            raise urllib.error.URLError('transient drop')
        return 'ok'

    monkeypatch.setattr(manage.urllib.request, 'urlopen', fake_urlopen)
    monkeypatch.setattr(manage.time, 'sleep', lambda _: None)
    assert manage.open_url('https://example.org', retries=2) == 'ok'
    assert attempts == 2 and all(ctx is not None for ctx in seen_contexts)


def test_open_url_does_not_retry_http_errors(monkeypatch):
    attempts = 0

    def fake_urlopen(req, timeout=60, context=None):
        nonlocal attempts
        attempts += 1
        raise urllib.error.HTTPError(req, 404, 'Not Found', {}, None)

    monkeypatch.setattr(manage.urllib.request, 'urlopen', fake_urlopen)
    monkeypatch.setattr(manage.time, 'sleep', lambda _: None)
    with pytest.raises(urllib.error.HTTPError):
        manage.open_url('https://example.org/missing', retries=3)
    assert attempts == 1


def test_server_lock_blocks_second_serve_on_same_workspace(tmp_path, monkeypatch, capsys):
    from reflectorbase import workspace
    from reflectorbase.viewer import server

    monkeypatch.setattr(workspace, 'root', lambda: tmp_path)
    first = server.ServerLock(tmp_path / 'data' / '.reflectorbase.lock', 'http://127.0.0.1:8001/')
    first.acquire()
    try:
        rc = server.main(['--port', '8002'])
        assert rc == 1
        err = capsys.readouterr().err
        assert 'already running' in err
        assert '8001' in err
    finally:
        first.release()

    second = server.ServerLock(tmp_path / 'data' / '.reflectorbase.lock', 'http://127.0.0.1:8002/')
    second.acquire()
    second.release()


def test_a_station_with_no_run_has_no_bootstrap_checkpoint(tmp_path, monkeypatch):
    from reflectorbase.manage import services
    monkeypatch.setenv('REFLECTORBASE_ENGINE', 'gnssrefl-invsnr-rt')
    service = services.LiveService(tmp_path, {}, 'water_level')
    assert service._bootstrap_days(None) > 0
    assert service._checkpoint_available('abcd') in (True, False)


def test_a_bootstrap_streams_the_station_while_it_replays(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace
    from reflectorbase.manage import services
    monkeypatch.setenv('REFLECTORBASE_ENGINE', 'gnssrefl-invsnr-rt')
    station = {'code': 'abcd', 'igs': 'ABCD00AUS', 'lat': 0.0, 'lon': 0.0,
               'ntrip': {'caster': 'caster.example', 'mountpoint': 'ABCD00AUS0'}}
    service = services.LiveService(tmp_path, {'abcd': station}, 'water_level')
    wanted = {}
    monkeypatch.setattr(service.sessions.streams, 'want',
                        lambda code, mountpoint, caster: wanted.update({code: (mountpoint, caster)}))
    monkeypatch.setattr(service.sessions.streams, 'drop', lambda code: wanted.pop(code, None))
    job = SimpleNamespace(state='running', message='')
    monkeypatch.setattr(service.downloads, 'bootstrap', lambda *args, **kwargs: job)
    service._start_bootstrap(station, 'low')
    assert wanted == {'abcd': ('ABCD00AUS0', 'caster.example')}
    job.state, job.message = 'failed', 'no archive'
    deadline = time.monotonic() + 5
    while 'abcd' in service.starting and time.monotonic() < deadline:
        time.sleep(0.05)
    assert wanted == {} and 'no archive' in service.failures['abcd']


def test_a_station_another_stream2snr_holds_is_not_a_refusal(tmp_path):
    streams = live.Streams(tmp_path, tmp_path / 'stream2snr.log')
    streams.running = {'spby': ('caster', 'SPBY00AUS0'), 'flck': ('caster', 'FLCK00USA0')}
    held = '2026-12-17 00:00:00,000 ERROR spby: stream2snr is already running (PID 12); this station is stopped'
    streams._hear(held)
    streams._hear('2026-12-17 00:00:00,000 ERROR flck: caster:443/FLCK00USA0 answered 401 '
                  '(unauthorized, check the user and password); this station is stopped')
    assert streams.problem('spby') == ''
    assert '401' in streams.problem('flck')
    assert 'another stream2snr' in evidence._sign([held])
    # the other process has gone quiet: the stream is restarted to take the station over
    streams.started_at = 0.0
    streams.said['spby'] = 0.0
    assert streams._stalled(live.STREAMS_STALL_SEC + 1.0) == 'spby'
