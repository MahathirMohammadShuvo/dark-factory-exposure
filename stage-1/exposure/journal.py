"""The write-ahead journal: the durable record from which the whole state is rebuilt.

The journal holds one line per entry: the last reset, then every response recorded for
retries since (spec §12). Replaying the lines gives the state, so the same lines are also
the state-transfer document (§13).

A line is up to three JSON texts separated by tabs (compact ASCII JSON holds no raw tab or
newline): the header, the request body and the response. They stay apart so that replay
reads only what it needs and nothing is escaped or encoded twice.
"""
from __future__ import annotations

import hashlib
import json
import os
import threading

FORMAT = "exposure-journal"
VERSION = 1


def encode(header: dict, *texts: str) -> str:
    """The line of an entry: its header, then the body and response texts it keeps."""
    return "\t".join((json.dumps(header, separators=(",", ":"), allow_nan=False),) + texts)


def decode(line: str) -> tuple[dict, list[str]]:
    """The header of a line and the texts after it."""
    header, *texts = line.split("\t")
    return json.loads(header), texts


def _add(seal, lines: list[str]) -> None:
    """Extend the running digest of a journal by `lines`."""
    for line in lines:
        seal.update(line.encode("ascii"))
        seal.update(b"\n")


def export_document(quoted: list[str], digest: str) -> str:
    """The text of `GET /_test/export`, from the lines already encoded as JSON strings."""
    return '{"format":"%s","version":%d,"entries":[%s],"digest":"%s"}' % (
        FORMAT, VERSION, ",".join(quoted), digest)


def read_document(document: dict) -> list[str]:
    """The journal lines of an export document. ValueError if the service did not make it."""
    if set(document) != {"format", "version", "entries", "digest"}:
        raise ValueError("not an export document")
    if document["format"] != FORMAT or type(document["version"]) is not int \
            or document["version"] != VERSION:
        raise ValueError("unknown export format")
    lines = document["entries"]
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise ValueError("bad entries")
    if any("\n" in line for line in lines):
        raise ValueError("an entry is one line")
    seal = hashlib.sha256()
    _add(seal, lines)                             # non-ASCII is a ValueError too
    if document["digest"] != seal.hexdigest():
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
        self._keep(self._load(path))
        self._fd = self._open(path)
        self._written = 0
        self._synced = 0
        self._syncing = False
        self._cond = threading.Condition()

    @property
    def lines(self) -> list[str]:
        """A copy of the entries."""
        return list(self._lines)

    def _keep(self, lines: list[str]) -> None:
        self._lines = list(lines)
        self._quoted: list[str] = []        # lines as JSON strings, filled in by `snapshot`
        self._seal = hashlib.sha256()       # over the lines quoted so far

    def snapshot(self) -> tuple[list[str], str]:
        """What `export_document` needs, as of now. Each line is encoded and digested once,
        by the first snapshot to include it, so writes, restarts and imports do not pay."""
        fresh = self._lines[len(self._quoted):]
        self._quoted.extend(map(json.dumps, fresh))
        _add(self._seal, fresh)
        return list(self._quoted), self._seal.copy().hexdigest()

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
                self._keep(lines)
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
            if not (raw.startswith(b"{") and raw.isascii()):
                break                            # not a line that was ever written
            lines.append(raw.decode("ascii"))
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
