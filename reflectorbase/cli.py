"""The ``reflectorbase`` command."""

from __future__ import annotations

import importlib
import sys

COMMANDS = {
    'serve': ('reflectorbase.viewer.server', 'serve the viewer and manage the live stations'),
    'stations': ('reflectorbase.manage.stations', 'remake the list of stations on the map'),
    'score': ('reflectorbase.score', 'score a run directory against a reference series'),
}


def usage() -> str:
    lines = ['usage: reflectorbase <command> [options]', '', 'commands:']
    lines += [f'  {name:<10}{what}' for name, (_, what) in COMMANDS.items()]
    lines += ['', 'reflectorbase <command> -h shows the options of a command']
    return '\n'.join(lines)


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if not argv or argv[0] in ('-h', '--help'):
        print(usage())
        return 0
    if argv[0] not in COMMANDS:
        print(f'reflectorbase: no command {argv[0]!r}\n\n{usage()}', file=sys.stderr)
        return 2
    return importlib.import_module(COMMANDS[argv[0]][0]).main(argv[1:])


if __name__ == '__main__':
    sys.exit(main())
