"""Job snapshots and single-writer vocabulary storage."""

from collections.abc import Mapping
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile
from threading import RLock
from types import MappingProxyType

from .definition import (
    Definition, DefinitionError, MAX_DEFINITION_BYTES, MAX_EXTERNAL_CHARS,
    compile_definition, normalize, read_json, valid_profile_id,
)


@dataclass(frozen=True)
class Profile:
    definition: Definition | None
    code: str = ""
    message: str = ""


@dataclass(frozen=True)
class Snapshot:
    profiles: Mapping[str, Profile]
    error: str = ""

    def get(self, name):
        if name in self.profiles:
            return self.profiles[name]
        if self.error:
            return Profile(None, "INVALID_DEFINITION", self.error)
        return Profile(None, "DEFINITION_NOT_FOUND", f"Definition not found: {name}")


def _signature(info):
    return info.st_ino, info.st_size, info.st_mtime_ns


def _read_stable(path):
    for _ in range(3):
        with path.open("rb") as stream:
            before = _signature(os.fstat(stream.fileno()))
            content = stream.read(MAX_DEFINITION_BYTES + 1)
            after = _signature(os.fstat(stream.fileno()))
        if before == after == _signature(path.stat()):
            return content
    raise DefinitionError("File changed while reading.")


class DefinitionStore:
    def __init__(self, directory):
        self.directory = Path(directory)
        self._valid = {}
        self._last_read = {}
        self._lock = RLock()

    def snapshot(self):
        with self._lock:
            try:
                paths = sorted(self.directory.iterdir())
            except FileNotFoundError:
                paths = ()
            except OSError as error:
                profiles = {name: Profile(definition, "INVALID_DEFINITION", str(error))
                            for name, definition in self._valid.items()}
                return Snapshot(MappingProxyType(profiles), str(error))

            profiles = {}
            directory = self.directory.resolve()
            for path in paths:
                name = path.stem
                if path.suffix != ".json" or not valid_profile_id(name):
                    continue
                try:
                    if path.is_symlink() or path.resolve().parent != directory:
                        raise DefinitionError("Definition must be a regular file in the definitions directory.")
                    if not path.is_file():
                        continue
                    content = _read_stable(path)
                    if len(content) > MAX_DEFINITION_BYTES:
                        raise DefinitionError("Definition exceeds the 16 MiB limit.")
                    digest = hashlib.sha256(content).hexdigest()
                    cached = self._last_read.get(name)
                    if cached is not None and digest == cached[0]:
                        profile = cached[1]
                    else:
                        try:
                            definition = compile_definition(content, name)
                            self._valid[name] = definition
                            profile = Profile(definition)
                        except DefinitionError as error:
                            profile = Profile(self._valid.get(name), "INVALID_DEFINITION", str(error))
                        self._last_read[name] = (digest, profile)
                except FileNotFoundError:
                    continue
                except (OSError, DefinitionError) as error:
                    profile = Profile(self._valid.get(name), "INVALID_DEFINITION", str(error))
                profiles[name] = profile

            self._valid = {name: value for name, value in self._valid.items() if name in profiles}
            self._last_read = {name: value for name, value in self._last_read.items() if name in profiles}
            return Snapshot(MappingProxyType(profiles))


class JobSnapshots:
    def __init__(self, definitions):
        self.definitions = definitions
        self._active = {}
        self._lock = RLock()

    def start(self, job_id):
        snapshot = self.definitions.snapshot()
        with self._lock:
            self._active[job_id] = snapshot

    def end(self, job_id):
        with self._lock:
            self._active.pop(job_id, None)

    def get(self, job_id):
        with self._lock:
            return self._active.get(job_id)


class VocabularyStore:
    def __init__(self, path):
        self.path = Path(path)
        self._saved = None
        self._pending = set()
        self._lock = RLock()

    def collect(self, text):
        with self._lock:
            if len(text) <= MAX_EXTERNAL_CHARS:
                self._pending.update(normalize(text))
            if not self._pending:
                return
            if self._saved is None:
                try:
                    with self.path.open("rb") as stream:
                        data = read_json(stream.read(MAX_DEFINITION_BYTES + 1))
                    if not isinstance(data, list) or any(not isinstance(item, str) for item in data):
                        raise DefinitionError("Observed vocabulary must be an array of strings.")
                    self._saved = {token for item in data for token in normalize(item)}
                except FileNotFoundError:
                    self._saved = set()
            merged = self._pending | self._saved
            if merged != self._saved:
                content = (json.dumps(sorted(merged), ensure_ascii=False, indent=2) + "\n").encode("utf-8")
                if len(content) > MAX_DEFINITION_BYTES:
                    raise DefinitionError("Observed vocabulary exceeds the 16 MiB limit.")
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with NamedTemporaryFile(dir=self.path.parent, suffix=".tmp", delete=False) as stream:
                    temporary = Path(stream.name)
                    try:
                        stream.write(content)
                        stream.close()
                        temporary.replace(self.path)
                    finally:
                        stream.close()
                        temporary.unlink(missing_ok=True)
                self._saved = merged
            self._pending.clear()
