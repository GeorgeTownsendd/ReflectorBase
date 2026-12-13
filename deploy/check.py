"""Say whether every station on a server's live list is running or bootstrapping without a fault.

usage: check.py <working folder> [server address]

Prints one line for each station and exits 1 if any is not healthy."""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path


def state_of(server: str, station: str) -> tuple[bool, str]:
    """Whether the station is healthy, and its state with any faults the server reports."""
    try:
        with urllib.request.urlopen(f'{server}/api/live/{station}', timeout=60) as reply:
            snapshot = json.load(reply)
    except (OSError, ValueError) as error:
        return False, f'no answer: {error}'
    state = (snapshot.get('session') or {}).get('state', 'unknown')
    faults = [note['text'] for note in snapshot.get('notes') or [] if note.get('level') == 'bad']
    return state in ('running', 'bootstrapping') and not faults, '; '.join([state, *faults])


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__, file=sys.stderr)
        return 2
    server = argv[1] if len(argv) > 1 else 'http://127.0.0.1:8001'
    wanted = Path(argv[0]) / 'data' / 'live_stations.json'
    try:
        stations = json.loads(wanted.read_text())['stations']
    except (OSError, ValueError, KeyError):
        stations = []
    healthy = True
    for station in stations:
        ok, text = state_of(server, station)
        healthy = healthy and ok
        print(f"{station}: {'ok' if ok else 'FAULT'}: {text}")
    if not stations:
        print('no stations are on the live list')
    return 0 if healthy else 1


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
