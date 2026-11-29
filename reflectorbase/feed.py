"""Feed an engine its station's SNR rows as a stream, in time order.

An engine reads lines on its standard input and nothing else.  A row line is

    <utc> <satellite> <elevation> <azimuth> <elevation rate> <S6> <S1> <S2> <S5> <S7> <S8>

with the time in Unix seconds, angles in degrees, the rate in degrees per
second and the signal strengths in dB-Hz, zero where a signal is absent.  A
tick line is ``time <utc>``, sent while no row arrives.  Rows never go back in
time, and the input ends when there is no more to feed.
"""

from __future__ import annotations

import gzip
import io
import threading
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import IO, Iterable, Iterator

from .timebase import gps_utc_offset, utc_midnight

#: The signal columns of an SNR row, after its first five.
SIGNALS = 6
#: A tick is sent after this long with no row.
TICK_SEC = 30.0
#: How often a growing file is read.
POLL_SEC = 1.0


def day_of(when: float) -> date:
    return datetime.fromtimestamp(when, timezone.utc).date()


def day_pair(day: date) -> tuple[int, int]:
    return day.year, day.timetuple().tm_yday


def day_file(refl_code: Path, station: str, day: date, live: bool) -> Path | None:
    """A day's SNR file: the stream's own first while live, the archive's first otherwise."""
    year, doy = day_pair(day)
    stem = Path(refl_code) / str(year) / 'snr' / station / f'{station}{doy:03d}0.{year % 100:02d}.snr66'
    for suffix in (('.rt', '.rt.gz', '.gz', '') if live else ('.gz', '', '.rt.gz', '.rt')):
        path = Path(str(stem) + suffix)
        if path.is_file():
            return path
    return None


def stream_rows(lines: Iterable[bytes], day: date) -> Iterator[tuple[float, int, str]]:
    """The rows of an SNR file's lines as (time, satellite, stream line)."""
    year, doy = day_pair(day)
    midnight = utc_midnight(year, doy) - gps_utc_offset(year, doy)
    for line in lines:
        fields = line.split()
        if len(fields) < 6 or fields[0].startswith(b'%'):
            continue
        try:
            when = midnight + float(fields[3])
            satellite = int(float(fields[0]))
        except ValueError:
            continue
        signals = fields[5:5 + SIGNALS] + [b'0'] * (5 + SIGNALS - len(fields))
        body = b' '.join([fields[0], fields[1], fields[2], fields[4], *signals]).decode('ascii', 'replace')
        yield when, satellite, f'{when:.3f} {body}'


class Feed:
    """One station's rows after an instant, read forward from its day files."""

    def __init__(self, refl_code: Path, station: str, since: float = float('-inf')):
        self.refl_code, self.station = Path(refl_code), station.lower()
        #: The newest time sent, and the satellites sent at it.
        self.last = float(since)
        self.sent: set[int] = set()
        #: Where each day's file has been read to; -1 once it is finished.
        self.offsets: dict[date, tuple[Path, int]] = {}
        #: The newest epoch read, held until a later one shows it is whole.
        self.held: list[tuple[float, int, str]] = []

    def _read(self, day: date, live: bool) -> Iterator[tuple[float, int, str]]:
        """What the day's file has gained since it was last read."""
        path = day_file(self.refl_code, self.station, day, live)
        if path is None:
            return
        known, offset = self.offsets.get(day, (path, 0))
        if known != path:  # the day's stream file was gzipped under a new name
            if known.suffix != '.gz' and offset:
                self.offsets[day] = (path, -1)
                return
            offset = 0
        if offset < 0:
            return
        if path.suffix == '.gz':
            self.offsets[day] = (path, -1)
            with gzip.open(path, 'rb') as source:
                yield from stream_rows(source, day)
            return
        with open(path, 'rb') as source:
            source.seek(offset)
            block = source.read()
        block = block[:block.rfind(b'\n') + 1]  # whole lines only
        self.offsets[day] = (path, offset + len(block))
        yield from stream_rows(io.BytesIO(block), day)

    def _send(self, rows: Iterable[tuple[float, int, str]]) -> Iterator[str]:
        """The rows not yet sent: none earlier than the last, none twice."""
        for when, satellite, line in rows:
            if when < self.last or (when == self.last and satellite in self.sent):
                continue
            if when > self.last:
                self.last, self.sent = when, set()
            self.sent.add(satellite)
            yield line

    def _whole(self, rows: Iterable[tuple[float, int, str]]) -> Iterator[tuple[float, int, str]]:
        """Rows up to but not including the newest epoch, which is held until a later one arrives."""
        for row in rows:
            if self.held and row[0] != self.held[0][0]:
                yield from self.held
                self.held = []
            self.held.append(row)

    def replay(self, days: Iterable[date]) -> Iterator[str]:
        """Every row of finished days, in order."""
        for day in days:
            yield from self._send(self._read(day, live=False))

    def follow(self, stop: threading.Event, poll_sec: float = POLL_SEC) -> Iterator[str]:
        """The rows on disk and then those the stream writes, until ``stop`` is set.

        The newest epoch is held back until a later one arrives, so every epoch
        sent is whole."""
        today = day_of(time.time())
        first = today - timedelta(days=1) if self.last == float('-inf') else day_of(self.last)
        days = [first + timedelta(days=step) for step in range((today - first).days + 2)]
        quiet_since = time.monotonic()
        while not stop.is_set():
            sent = False
            for day in days:
                for line in self._send(self._whole(self._read(day, live=True))):
                    sent = True
                    yield line
                if stop.is_set():
                    return
            if sent:
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since >= TICK_SEC:
                quiet_since = time.monotonic()
                yield f'time {time.time():.3f}'
            today = day_of(time.time())
            days = [today + timedelta(days=step) for step in (-1, 0, 1)]
            stop.wait(poll_sec)


def pump(lines: Iterable[str], out: IO[str]) -> None:
    """Write stream lines to an engine's input and close it when they end or the engine has gone."""
    try:
        for line in lines:
            out.write(line + '\n')
        out.flush()
    except (BrokenPipeError, OSError, ValueError):
        pass
    finally:
        try:
            out.close()
        except (BrokenPipeError, OSError):
            pass
