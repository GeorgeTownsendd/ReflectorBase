"""Which signal each column of an SNR file row carries, from gnssrefl's own frequency table."""

from __future__ import annotations

from gnssrefl.gnss_frequencies import CONSTELLATIONS, FREQUENCIES
from gnssrefl.gps import l2c_l5_list as gps_l2c_l5_list

__all__ = ['SNR_SIGNAL_COLUMNS', 'gps_l2c_l5_list', 'snr_column_to_frequency']

#: (column, constellation offset of the satellite number) to gnssrefl frequency code.
#: GPS column 8 holds legacy L2 and L2C alike, and is listed as L2C.
SNR_COLUMN_CONSTELLATION_TO_FREQ = {
    (column, CONSTELLATIONS[constellation]['offset']): code
    for code, (constellation, _label, _wavelength, column) in FREQUENCIES.items()
    if code != 2
}

#: The 1-based columns of an SNR row that hold signal strengths.
SNR_SIGNAL_COLUMNS = tuple(sorted({column for column, _ in SNR_COLUMN_CONSTELLATION_TO_FREQ}))


def snr_column_to_frequency(column, sat, l2c_sats=None, l5_sats=None):
    """The frequency code of a 1-based SNR column for a satellite, or None.

    GPS column 8 is L2C for a satellite in ``l2c_sats`` and legacy L2 otherwise,
    and GPS column 9 is nothing for a satellite missing from ``l5_sats``. A set
    left as None places no such limit.
    """
    column = int(column)
    sat = int(sat)
    offset = (sat // 100) * 100
    if offset == 0:
        if column == 8:
            return 20 if (l2c_sats is None or sat in l2c_sats) else 2
        if column == 9 and l5_sats is not None and sat not in l5_sats:
            return None
    return SNR_COLUMN_CONSTELLATION_TO_FREQ.get((column, offset))
