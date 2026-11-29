"""Read and write the run directory an engine keeps for one station."""

from __future__ import annotations

import gzip
import json
import os
import tempfile
from pathlib import Path
from typing import Any, Iterator, Mapping


def atomic_write_json(path: Path, value: Mapping[str, Any]) -> None:
    """Replace a JSON file in one step, so a reader never sees half of it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix=f'.{path.name}.', suffix='.tmp', dir=path.parent)
    try:
        opener = gzip.open if path.suffix == '.gz' else open
        os.close(descriptor)
        with opener(temporary, 'wt', encoding='utf-8') as stream:
            json.dump(value, stream, sort_keys=True, separators=(',', ':'))
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise


def read_checkpoint(path: Path) -> dict[str, Any]:
    """An engine's checkpoint, of which the viewer reads only ``cursor``."""
    with gzip.open(path, 'rt', encoding='utf-8') as stream:
        return json.load(stream)


#: The record streams of a run directory, by the name the reader knows them under.
STREAMS = {
    'tide': 'tide_estimates.jsonl',
    'arc': 'arc_estimates.jsonl',
    'status': 'status.jsonl',
}
#: The whole-file documents of a run directory.
STATES = {'paths': 'paths.json'}


class RunArtifacts:
    """Read a run directory, following its record streams as they grow."""

    STREAMS = STREAMS
    STATES = STATES

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.offsets: dict[str, int] = {}

    def metadata(self) -> dict[str, Any]:
        return json.loads((self.path / 'run_metadata.json').read_text(encoding='utf-8'))

    def records(self, stream: str) -> Iterator[dict[str, Any]]:
        """Yield the records one stream has gained since it was last read, whole lines only."""
        try:
            filename = self.STREAMS[stream]
        except KeyError as error:
            raise ValueError(f'unknown stream {stream!r}') from error
        path = self.path / filename
        if not path.is_file():
            return
        key = str(path)
        start = self.offsets.get(key, 0)
        size = path.stat().st_size
        if size < start:
            raise ValueError(f'stream was truncated: {path}')
        if size == start:
            return
        with path.open('rb') as source:
            source.seek(start)
            block = source.read(size - start)
        end = block.rfind(b'\n')
        if end < 0:
            return
        self.offsets[key] = start + end + 1
        for line in block[:end].split(b'\n'):
            if line.strip():
                yield json.loads(line)

    def state(self, name: str) -> dict[str, Any]:
        try:
            filename = self.STATES[name]
        except KeyError as error:
            raise ValueError(f'unknown document {name!r}') from error
        return json.loads((self.path / filename).read_text(encoding='utf-8'))

    def checkpoint(self) -> dict[str, Any]:
        return read_checkpoint(self.path / 'checkpoint.json.gz')

    def archived_checkpoints(self) -> list[Path]:
        return sorted((self.path / 'checkpoints').glob('*.json.gz'))
