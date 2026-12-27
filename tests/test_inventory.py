"""What the working folder holds for a station, and what its logs say made it."""

import gzip
import json
import os
import time
from pathlib import Path

from reflectorbase import inventory

ROW = '{sat:3d} {elev:9.4f} {azim:9.4f} {sec:9.1f} {rate:9.6f}   0.00  40.00   0.00   0.00   0.00   0.00\n'


def write_snr(path: Path, interval: float, rows: int = 20) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = ''.join(ROW.format(sat=1 + step % 2, elev=10.0 + step // 2, azim=90.0, sec=(step // 2) * interval, rate=0.008)
                   for step in range(rows))
    if path.suffix == '.gz':
        with gzip.open(path, 'wt') as out:
            out.write(text)
    else:
        path.write_text(text)


def test_days_are_listed_by_kind_with_their_sampling(tmp_path: Path) -> None:
    snr = tmp_path / '2026' / 'snr' / 'abcd'
    write_snr(snr / 'abcd0010.26.snr66.gz', 30.0)
    write_snr(snr / 'abcd0010.26.snr66.rt.gz', 1.0)
    write_snr(snr / 'abcd0020.26.snr66.rt', 1.0)
    write_snr(tmp_path / '2026' / 'snr' / 'ABCD' / 'abcd0030.26.snr66', 30.0)

    told = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')

    assert [day['date'] for day in told['days']] == ['2026-01-01', '2026-01-02']
    first, second = told['days']
    assert first['archive']['interval_sec'] == 30.0 and first['stream']['interval_sec'] == 1.0
    assert 'archive' not in second and second['stream']['compressed'] is False
    assert told['sampling']['intervals_sec'] == [1.0, 30.0]
    assert inventory.stations(tmp_path) == {'abcd': 2}


def test_a_file_no_log_speaks_of_has_unknown_provenance(tmp_path: Path) -> None:
    write_snr(tmp_path / '2026' / 'snr' / 'abcd' / 'abcd0010.26.snr66.gz', 30.0)
    write_snr(tmp_path / '2026' / 'snr' / 'abcd' / 'abcd0010.26.snr66.rt.gz', 1.0)

    day = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd', tmp_path / 'stream2snr.log')['days'][0]

    assert day['archive']['provenance'] == {'known': False, 'logs': []}
    assert day['stream']['provenance']['known'] is False


def test_gnssrefls_log_names_the_orbit_and_archive_of_a_day_made_beside_it(tmp_path: Path) -> None:
    path = tmp_path / '2026' / 'snr' / 'abcd' / 'abcd0010.26.snr66.gz'
    write_snr(path, 30.0)
    log = inventory.translation_log(tmp_path, 'abcd', 2026, 1)
    log.parent.mkdir(parents=True)
    log.write_text('Looking for lowrate RINEX 3 filesProcessing RINEX 3 file directly: ABCD00AUS_R_20260010000_01D_30S_MO.rnx \n'
                   'Receiver rate: low   \nDecimation rate:   0 \nArchive : ga         \nOrbit option : gnss       \n'
                   'Orbit type sp3  \nFile name /somewhere/orbits/2026/sp3/GFZ0MGXRAP_20260010000_01D_05M_ORB.SP3 \n')

    told = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')['days'][0]['archive']['provenance']

    assert told['known'] and told['logs'] == ['translation']
    assert (told['archive'], told['rate'], told['orbit_option']) == ('ga', 'low', 'gnss')
    assert told['rinex'] == 'ABCD00AUS_R_20260010000_01D_30S_MO.rnx'
    assert told['orbit']['kind'] == 'rapid' and told['orbit']['on_disk'] is False


def test_a_log_written_at_another_time_does_not_speak_for_the_file(tmp_path: Path) -> None:
    path = tmp_path / '2026' / 'snr' / 'abcd' / 'abcd0010.26.snr66.gz'
    write_snr(path, 30.0)
    log = inventory.translation_log(tmp_path, 'abcd', 2026, 1)
    log.parent.mkdir(parents=True)
    log.write_text('Archive : ga\n')
    long_ago = time.time() - 30 * 86400
    os.utime(log, (long_ago, long_ago))

    told = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')['days'][0]['archive']['provenance']

    assert told['known'] is False and 'archive' not in told and 'another time' in told['note']


def test_the_stream_log_names_the_caster_and_the_orbit_in_use(tmp_path: Path) -> None:
    path = tmp_path / '2026' / 'snr' / 'abcd' / 'abcd0010.26.snr66.rt'
    write_snr(path, 1.0)
    start = time.mktime((2026, 1, 1, 12, 0, 0, 0, 0, -1))
    os.utime(path, (start + 3600, start + 3600))
    stamp = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(start))
    (tmp_path / 'stream2snr.log').write_text(
        f'{stamp},000 INFO abcd: connecting to caster.example:443/ABCD00AUS0\n'
        f'{stamp},100 INFO using orbit WUM0MGXNRT_20253650000_02D_05M_ORB.SP3 with 20.0 h left\n'
        f'{stamp},200 INFO abcd: writing {path}\n')

    told = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd', tmp_path / 'stream2snr.log')['days'][0]['stream']['provenance']

    assert told['known'] and told['source'] == 'caster.example:443/ABCD00AUS0'
    assert [one['product'] for one in told['orbits']] == ['WUM0MGXNRT']
    assert told['orbits'][0]['kind'] == 'near real time'


def test_the_mask_prefers_the_invsnr_file_and_sets_the_sampling_a_height_needs(tmp_path: Path) -> None:
    write_snr(tmp_path / '2026' / 'snr' / 'abcd' / 'abcd0010.26.snr66', 30.0)
    folder = tmp_path / 'input' / 'abcd'
    (folder / 'invsnr').mkdir(parents=True)
    (folder / 'abcd.json').write_text(json.dumps({'e1': 5, 'e2': 20, 'azval2': [0, 360], 'minH': 1, 'maxH': 12}))
    (folder / 'invsnr' / 'abcd.inv.json').write_text(json.dumps({'elvlims': [5, 25], 'rhlims': [1, 8]}))

    told = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')

    assert told['mask']['elevations'] == [5, 25] and told['mask']['elevations_from'] == 'invsnr'
    assert told['mask']['azimuths'] == [0, 360] and told['mask']['azimuths_from'] == 'gnssir'
    nyquist = told['sampling']['nyquist']
    shortest = nyquist['by_height'][0]['max_interval_sec'][0]
    # a reflector at the height the interval allows is sampled exactly twice a cycle
    assert abs(shortest['wavelength_m'] / (4 * 8 * nyquist['sine_rate_per_sec']) - shortest['interval_sec']) < 1e-9
    at_30 = nyquist['by_interval'][0]['max_height_m'][0]
    assert abs(at_30['height_m'] * 4 * 30.0 * nyquist['sine_rate_per_sec'] - at_30['wavelength_m']) < 1e-9


def test_only_a_stations_own_logs_are_served(tmp_path: Path) -> None:
    import pytest
    with pytest.raises(ValueError):
        inventory.log_text(tmp_path, '../x', 'translation', 2026, 1)
    with pytest.raises(ValueError):
        inventory.log_text(tmp_path, 'abcd', 'secrets', 2026, 1)
    with pytest.raises(KeyError):
        inventory.log_text(tmp_path, 'abcd', 'translation', 2026, 1)


def test_a_mask_is_written_into_the_invsnr_file_and_the_rest_of_it_is_kept(tmp_path: Path) -> None:
    import pytest
    from reflectorbase.manage import masks
    path = tmp_path / 'input' / 'abcd' / 'invsnr' / 'abcd.inv.json'
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({'station': 'abcd', 'lat': -42.5, 'rhlims': [1, 8], 'elvlims': [5, 25],
                                'azilims': [0, 360], 'knot_space': 3, 'auto_mask': {'files': 7}}))

    masks.write(tmp_path, 'abcd', {'elvlims': [5, 20], 'azilims': [240, 80, 200, 230]})

    kept = json.loads(path.read_text())
    assert kept['elvlims'] == [5.0, 20.0] and kept['azilims'] == [240.0, 80.0, 200.0, 230.0]
    assert kept['rhlims'] == [1, 8] and kept['knot_space'] == 3 and kept['lat'] == -42.5
    # a mask set by hand is no longer the one auto_mask found
    assert 'auto_mask' not in kept
    assert inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')['mask']['azimuths'] == [240.0, 80.0, 200.0, 230.0]

    for wrong in ({'elvlims': [25, 5], 'azilims': [0, 360]}, {'elvlims': [5, 25], 'azilims': [0, 90, 180]},
                  {'elvlims': [5, 25], 'azilims': [90, 90]}, {'elvlims': [5, 95], 'azilims': [0, 360]}):
        with pytest.raises(ValueError):
            masks.write(tmp_path, 'abcd', wrong)
    assert json.loads(path.read_text()) == kept


def test_a_station_with_no_invsnr_file_and_no_position_is_refused_a_mask(tmp_path: Path) -> None:
    import pytest
    from reflectorbase.manage import masks
    with pytest.raises(RuntimeError):
        masks.write(tmp_path, 'abcd', {'elvlims': [5, 25], 'azilims': [0, 360]})


def test_a_day_whose_download_failed_is_written_down_until_it_is_made(tmp_path: Path) -> None:
    from datetime import date
    from reflectorbase.manage import download

    download.note_failure(tmp_path, 'abcd', date(2025, 12, 5), 'low', 'File was not found')
    download.note_failure(tmp_path, 'abcd', date(2025, 12, 6), 'low', 'File was not found')

    told = inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')
    assert [(one['date'], one['rate'], one['note']) for one in told['failed']] == [
        ('2025-12-05', 'low', 'File was not found'), ('2025-12-06', 'low', 'File was not found')]

    # a day that has a file is not shown as failed, and one made at last is taken off the list
    write_snr(tmp_path / '2025' / 'snr' / 'abcd' / 'abcd3390.25.snr66.gz', 30.0)
    assert [one['date'] for one in inventory.inventory(tmp_path, tmp_path / 'runs', 'abcd')['failed']] == ['2025-12-06']
    download.note_failure(tmp_path, 'abcd', date(2025, 12, 6), None)
    assert download.read_failures(tmp_path, 'abcd') == {'2025-12-05': download.read_failures(tmp_path, 'abcd')['2025-12-05']}


def test_a_run_made_from_a_range_covers_the_days_it_is_named_for(tmp_path: Path) -> None:
    for folder, name in (('runs', 'bootstrap_abcd_2026-12-20_2026-12-26'), ('replays', 'replay_abcd_2026-12-24_2026-12-25')):
        run = tmp_path / folder / name
        run.mkdir(parents=True)
        # the engine dates its first publish to the evening before
        (run / 'run_metadata.json').write_text(json.dumps(
            {'station': 'abcd', 'engine': {'name': 'x', 'version': '1'}, 'start_day': [2026, 353], 'end_day': [2026, 360]}))

    told = inventory.all_runs(tmp_path / 'runs', tmp_path / 'replays', 'abcd')

    assert [(one['kind'], one['first'], one['last']) for one in told] == [
        ('bootstrap', '2026-12-20', '2026-12-26'), ('replay', '2026-12-24', '2026-12-25')]
