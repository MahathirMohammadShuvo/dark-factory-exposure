"""The write-ahead journal: the durable record from which the whole state is rebuilt.

The journal holds one JSON object per line: the last reset, then every response recorded
for retries since (spec §12). Replaying the lines gives the state, so the same lines are
also the state-transfer document (§13).
"""
from __future__ import annotations

import hashlib
import json
import os
import threading

FORMAT = "exposure-journal"
VERSION = 1


def encode(entry: dict) -> str:
    """An entry in its canonical one-line form (ASCII, sorted keys)."""
    return json.dumps(entry, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(lines: list[str]) -> str:
    seal = hashlib.sha256()
    for line in lines:
        seal.update(line.encode("ascii"))
        seal.update(b"\n")
    return seal.hexdigest()


def export_document(lines: list[str]) -> str:
    """The text of `GET /_test/export` for a journal."""
    return '{"format":"%s","version":%d,"entries":[%s],"digest":"%s"}' % (
        FORMAT, VERSION, ",".join(lines), _digest(lines))


def read_document(document: dict) -> list[str]:
    """The journal lines of an export document. ValueError if the service did not make it."""
    if set(document) != {"format", "version", "entries", "digest"}:
        raise ValueError("not an export document")
    if document["format"] != FORMAT or type(document["version"]) is not int \
            or document["version"] != VERSION:
        raise ValueError("unknown export format")
    entries = document["entries"]
    if not isinstance(entries, list) or not all(isinstance(e, dict) for e in entries):
        raise ValueError("bad entries")
    lines = [encode(entry) for entry in entries]
    if document["digest"] != _digest(lines):
        raise ValueError("digest mismatch")
    return lines


class Journal:
    """An append-only file of entries with group commit.

    `append` and `replace` must be called by one writer at a time (the caller holds its
    state lock). `sync` may be called from any thread: it returns once everything up to
    the given position is on disk, and concurrent callers share one fsync.
    """

    def __init__(self, path: str):
        self.path = path
        self._lines = self._load(path)
        self._fd = self._open(path)
        self._written = 0
        self._synced = 0
        self._syncing = False
        self._cond = threading.Condition()

    @property
    def lines(self) -> list[str]:
        """A copy of the entries."""
        return list(self._lines)

    @property
    def position(self) -> int:
        """Grows with every write; pass it to `sync`."""
        return self._written

    def append(self, line: str) -> None:
        """Write one entry. It is durable only after `sync(position)`."""
        self._write(self._fd, (line + "\n").encode("ascii"))
        self._lines.append(line)
        with self._cond:
            self._written += 1

    def replace(self, lines: list[str]) -> None:
        """Make `lines` the whole journal, atomically and durably."""
        temporary = self.path + ".new"
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | _BINARY, 0o600)
        try:
            self._write(fd, "".join(line + "\n" for line in lines).encode("ascii"))
            os.fsync(fd)
        finally:
            os.close(fd)
        with self._cond:
            while self._syncing:
                self._cond.wait()
            os.close(self._fd)
            try:
                os.replace(temporary, self.path)
                _sync_directory(self.path)
                self._lines = list(lines)
                self._written += 1
                self._synced = self._written
            finally:
                self._fd = self._open(self.path)
                self._cond.notify_all()

    def sync(self, position: int) -> None:
        """Wait until the writes up to `position` are on disk."""
        with self._cond:
            while self._synced < position:
                if self._syncing:
                    self._cond.wait()
                    continue
                self._syncing = True
                target, fd = self._written, self._fd
                self._cond.release()
                done = False
                try:
                    _flush(fd)
                    done = True
                finally:
                    self._cond.acquire()
                    self._syncing = False
                    if done:
                        self._synced = max(self._synced, target)
                    self._cond.notify_all()

    def close(self) -> None:
        """Release the file."""
        os.close(self._fd)

    @staticmethod
    def _open(path: str) -> int:
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | _BINARY, 0o600)
        _sync_directory(path)
        return fd

    @staticmethod
    def _write(fd: int, data: bytes) -> None:
        view = memoryview(data)
        while view:
            view = view[os.write(fd, view):]

    @staticmethod
    def _load(path: str) -> list[str]:
        """Read the entries, cutting off a last write that a crash left incomplete."""
        try:
            with open(path, "rb") as file:
                data = file.read()
        except FileNotFoundError:
            return []
        lines: list[str] = []
        good = 0
        for raw in data.split(b"\n")[:-1]:       # what follows the last newline is torn
            try:
                line = raw.decode("ascii")
                if not isinstance(json.loads(line), dict):
                    break
            except ValueError:
                break
            lines.append(line)
            good += len(raw) + 1
        if good < len(data):
            with open(path, "r+b") as file:
                file.truncate(good)
                file.flush()
                os.fsync(file.fileno())
        return lines


_BINARY = getattr(os, "O_BINARY", 0)     # Windows only: no newline translation
_flush = getattr(os, "fdatasync", os.fsync)


def _sync_directory(path: str) -> None:
    """Make a file's directory entry durable, where the platform can."""
    if os.name != "posix":
        return
    fd = os.open(os.path.dirname(os.path.abspath(path)), os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
