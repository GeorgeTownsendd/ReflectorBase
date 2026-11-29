import gzip
import threading
from datetime import date, datetime, timezone

import pytest

from reflectorbase import feed

DAY = date(2026, 3, 10)
NEXT = date(2026, 3, 11)
LEAP = 18


def midnight(day):
    return datetime(day.year, day.month, day.day, tzinfo=timezone.utc).timestamp()


def row(satellite, seconds, s1=40.0):
    """One line of an SNR file: satellite, elevation, azimuth, second of the GPS day, rate, signals."""
    return f'{satellite:3d} {10.5:9.4f} {200.25:9.4f} {seconds:9.1f} {0.004:9.6f}   0.00 {s1:6.2f}  38.25   0.00   0.00   0.00\n'


def snr_path(root, day, suffix):
    year, doy = feed.day_pair(day)
    folder = root / str(year) / 'snr' / 'abcd'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f'abcd{doy:03d}0.{year % 100:02d}.snr66{suffix}'


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.setattr(feed, 'gps_utc_offset', lambda year, doy: LEAP)
    return tmp_path


def times(lines):
    return [float(line.split()[0]) for line in lines if not line.startswith('time')]


def follow(feeder, rounds=1):
    """What the follower sends over a number of reads of the files, without waiting."""
    stop = threading.Event()
    lines = []
    reads = 0
    read = feeder._read

    def counted(day, live):
        nonlocal reads
        reads += 1
        if reads > 3 * rounds:
            stop.set()
        return read(day, live)

    feeder._read = counted
    for line in feeder.follow(stop, poll_sec=0.0):
        lines.append(line)
    feeder._read = read
    return lines


def test_a_row_carries_utc_time_and_the_six_signals(root):
    snr_path(root, DAY, '').write_text(row(5, 3600.0))
    lines = list(feed.Feed(root, 'abcd').replay([DAY]))
    assert len(lines) == 1
    fields = lines[0].split()
    assert float(fields[0]) == midnight(DAY) + 3600.0 - LEAP
    assert fields[1:5] == ['5', '10.5000', '200.2500', '0.004000']
    assert [float(one) for one in fields[5:]] == [0.0, 40.0, 38.25, 0.0, 0.0, 0.0]


def test_a_short_row_is_padded_with_absent_signals(root):
    snr_path(root, DAY, '').write_text('  5   10.5000  200.2500    3600.0  0.004000   0.00  40.00\n')
    fields = next(iter(feed.Feed(root, 'abcd').replay([DAY]))).split()
    assert len(fields) == 11 and fields[7:] == ['0', '0', '0', '0']


def test_days_are_sent_in_order_and_gzipped_days_are_read(root):
    with gzip.open(snr_path(root, DAY, '.gz'), 'wt') as out:
        out.write(row(5, 30.0) + row(7, 30.0) + row(5, 60.0))
    snr_path(root, NEXT, '').write_text(row(5, 30.0))
    sent = times(feed.Feed(root, 'abcd').replay([DAY, NEXT]))
    assert sent == sorted(sent) and len(sent) == 4
    assert sent[-1] == midnight(NEXT) + 30.0 - LEAP


def test_rows_out_of_order_or_repeated_are_dropped(root):
    snr_path(root, DAY, '').write_text(
        row(5, 60.0) + row(7, 60.0) + row(5, 60.0) + row(9, 30.0) + row(5, 90.0))
    lines = list(feed.Feed(root, 'abcd').replay([DAY]))
    assert [(line.split()[1], float(line.split()[0]) - midnight(DAY) + LEAP) for line in lines] == [
        ('5', 60.0), ('7', 60.0), ('5', 90.0)]


def test_nothing_at_or_before_the_start_is_sent_except_the_rest_of_its_instant(root):
    snr_path(root, DAY, '').write_text(row(5, 30.0) + row(5, 60.0) + row(7, 60.0) + row(5, 90.0))
    since = midnight(DAY) + 60.0 - LEAP
    sent = times(feed.Feed(root, 'abcd', since).replay([DAY]))
    assert sent == [since, since, since + 30.0]


def test_a_followed_file_holds_its_newest_instant_until_a_later_one_arrives(root, monkeypatch):
    monkeypatch.setattr(feed.time, 'time', lambda: midnight(DAY) + 7200.0)
    path = snr_path(root, DAY, '.rt')
    path.write_text(row(5, 30.0) + row(7, 30.0) + row(5, 60.0))
    feeder = feed.Feed(root, 'abcd', midnight(DAY) - 1.0)
    first = follow(feeder)
    assert [line.split()[1] for line in first] == ['5', '7']
    with open(path, 'a') as out:
        out.write(row(7, 60.0) + row(5, 90.0))
    second = follow(feeder)
    assert [(line.split()[1], float(line.split()[0]) - midnight(DAY) + LEAP) for line in second] == [
        ('5', 60.0), ('7', 60.0)]


def test_a_line_still_being_written_waits_for_its_end(root, monkeypatch):
    monkeypatch.setattr(feed.time, 'time', lambda: midnight(DAY) + 7200.0)
    path = snr_path(root, DAY, '.rt')
    whole = row(5, 30.0) + row(5, 60.0)
    path.write_text(whole + row(5, 90.0)[:20])
    feeder = feed.Feed(root, 'abcd', midnight(DAY) - 1.0)
    assert len(follow(feeder)) == 1
    path.write_text(whole + row(5, 90.0) + row(5, 120.0))
    assert times(follow(feeder)) == [midnight(DAY) + 60.0 - LEAP, midnight(DAY) + 90.0 - LEAP]


def test_a_day_gzipped_at_its_end_is_not_sent_again(root, monkeypatch):
    monkeypatch.setattr(feed.time, 'time', lambda: midnight(DAY) + 7200.0)
    path = snr_path(root, DAY, '.rt')
    text = row(5, 30.0) + row(5, 60.0) + row(5, 90.0)
    path.write_text(text)
    feeder = feed.Feed(root, 'abcd', midnight(DAY) - 1.0)
    assert len(follow(feeder)) == 2
    path.unlink()
    with gzip.open(snr_path(root, DAY, '.rt.gz'), 'wt') as out:
        out.write(text)
    snr_path(root, NEXT, '.rt').write_text(row(5, 30.0) + row(5, 60.0))
    monkeypatch.setattr(feed.time, 'time', lambda: midnight(NEXT) + 7200.0)
    later = times(follow(feeder))
    assert later == [midnight(DAY) + 90.0 - LEAP, midnight(NEXT) + 30.0 - LEAP]


def test_a_quiet_stream_gets_a_tick(root, monkeypatch):
    monkeypatch.setattr(feed, 'TICK_SEC', 0.0)
    monkeypatch.setattr(feed.time, 'time', lambda: midnight(DAY) + 7200.0)
    feeder = feed.Feed(root, 'abcd', midnight(DAY) - 1.0)
    lines = follow(feeder)
    assert lines and all(line == f'time {midnight(DAY) + 7200.0:.3f}' for line in lines)
