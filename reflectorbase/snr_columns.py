"""Which signal each column of an SNR file row carries."""

from __future__ import annotations

from gnssrefl.gps import l2c_l5_list as gps_l2c_l5_list

__all__ = ['SNR_SIGNAL_COLUMNS', 'gps_l2c_l5_list', 'snr_column_to_frequency']

#: The 1-based columns of an SNR row that hold signal strengths.
SNR_SIGNAL_COLUMNS = (6, 7, 8, 9, 10, 11)

#: (column, constellation offset of the satellite number) to gnssrefl frequency code.
SNR_COLUMN_CONSTELLATION_TO_FREQ = {
    (6, 200): 206, (6, 300): 306,
    (7, 0): 1, (7, 100): 101, (7, 200): 201, (7, 300): 301,
    (8, 0): 20, (8, 100): 102, (8, 300): 302,
    (9, 0): 5, (9, 200): 205, (9, 300): 305,
    (10, 200): 207, (10, 300): 307,
    (11, 200): 208, (11, 300): 308,
}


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
