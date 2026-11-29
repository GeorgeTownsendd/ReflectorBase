"""Convert the GPS times of SNR files to Unix UTC."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from functools import lru_cache

from gnssrefl import gps

NANOSECONDS = 1_000_000_000


@lru_cache(maxsize=32)
def gps_utc_offset(year: int, day_of_year: int) -> int:
    """Return GPS minus UTC in seconds for one UTC day."""
    return int(gps.read_leapsecond_file(gps.ydoy2mjd(year, day_of_year)))


def utc_midnight(year: int, day_of_year: int) -> float:
    """Return the Unix UTC second at the start of a year/day pair."""
    instant = datetime(year, 1, 1, tzinfo=timezone.utc) + timedelta(
        days=day_of_year - 1
    )
    return instant.timestamp()


def snr_time_utc(year: int, day_of_year: int, gps_seconds_of_day: float) -> float:
    """Convert an SNR row's GPS seconds-of-day to Unix UTC seconds."""
    return (
        utc_midnight(year, day_of_year)
        + float(gps_seconds_of_day)
        - gps_utc_offset(year, day_of_year)
    )


def snr_time_utc_ns(year: int, day_of_year: int, gps_seconds_of_day: float) -> int:
    """Convert an SNR row's GPS seconds-of-day to Unix UTC nanoseconds."""
    midnight_ns = int(utc_midnight(year, day_of_year)) * NANOSECONDS
    elapsed_ns = int(round(
        (float(gps_seconds_of_day) - gps_utc_offset(year, day_of_year))
        * NANOSECONDS
    ))
    return midnight_ns + elapsed_ns
