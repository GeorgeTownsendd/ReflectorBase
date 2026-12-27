"""Run gnssrefl's ``auto_mask`` over SNR days on disk, saying how far it has read.

Run as ``python -m reflectorbase.manage.automask <station> <days> <last day>``. It
prints ``files <n>`` once the days are found, ``file`` as each one is opened, and
``result <json>`` at the end: the mask ``discover_mask`` proposes, or ``null``.
Nothing is written.
"""

from __future__ import annotations

import datetime
import json
import sys


def main(argv: list[str]) -> int:
    import gnssrefl.auto_mask as am
    station, days, last = argv[0].lower(), int(argv[1]), datetime.date.fromisoformat(argv[2])
    find, parse = am.find_snr_days, am.parse_snr_lines

    def found(*args, **kwargs):
        held = find(*args, **kwargs)
        print(f'files {len(held)}', flush=True)
        return held

    def rows(*args, **kwargs):
        print('file', flush=True)
        return parse(*args, **kwargs)

    # discover_mask finds its days and reads each file through these two names
    am.find_snr_days, am.parse_snr_lines = found, rows
    result = am.discover_mask(station, ndays=days, end_day=last)
    print('result ' + json.dumps(result), flush=True)
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
