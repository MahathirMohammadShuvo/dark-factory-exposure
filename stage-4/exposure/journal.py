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
import zlib

FORMAT = "exposure-journal"
# Stages 1 and 2 wrote version 1 (no history), stage 3 version 2; the lines are the same.
VERSION = 3
# The longest a response waits for the disk. A written line already survives a kill of the
# container (the operating system holds it); the fsync guards against losing the machine,
# and a disk that stalls for hundreds of milliseconds must not take a request past its 1 s.
PATIENCE = 0.1


def encode(header: dict, *texts: str) -> str:
    """The line of an entry: its header, then the body and response texts it keeps."""
    return "\t".join((json.dumps(header, separators=(",", ":"), allow_nan=False),) + texts)


def decode(line: str) -> tuple[dict, list[str]]:
    """The header of a line and the texts after it."""
    header, *texts = line.split("\t")
    return json.loads(header), texts


def _new_seal(version: int):
    """The digest a document of `version` starts from, so that the version is sealed too."""
    return hashlib.sha256() if version == 1 else hashlib.sha256(b"version %d\n" % version)


def _add(seal, lines: list[str]) -> None:
    """Extend the running digest of a journal by `lines`."""
    for line in lines:
        seal.update(line.encode("ascii"))
        seal.update(b"\n")


_HEAD = '{"format":"%s","version":%d,"entries":[' % (FORMAT, VERSION)
_TAIL = '],"digest":"%s"}'


def export_document(quoted: list[str], digest: str) -> str:
    """The text of `GET /_test/export`, from the lines already encoded as JSON strings."""
    return _HEAD + ",".join(quoted) + _TAIL % digest


class _Gzipped:
    """The export document compressed as its entries arrive, so that an export has nothing
    left to compress: at full volume that alone took most of a request's 1 s."""

    def __init__(self, quoted: list[str]):
        self._stream = zlib.compressobj(1, zlib.DEFLATED, 31)       # 31: the gzip format
        self._parts = [self._stream.compress((_HEAD + ",".join(quoted)).encode("ascii"))]
        self._empty = not quoted

    def add(self, quoted: str) -> None:
        text = quoted if self._empty else "," + quoted
        self._empty = False
        part = self._stream.compress(text.encode("ascii"))
        if part:
            self._parts.append(part)

    def document(self, digest: str) -> bytes:
        """The whole document as it stands, gzipped. The stream itself stays open."""
        rest = self._stream.copy()
        end = rest.compress((_TAIL % digest).encode("ascii")) + rest.flush()
        self._parts = [b"".join(self._parts)]
        return self._parts[0] + end


def read_document(document: dict) -> tuple[list[str], int]:
    """The journal lines of an export document, and its version. ValueError if neither this
    service nor an earlier stage's made it."""
    if set(document) != {"format", "version", "entries", "digest"}:
        raise ValueError("not an export document")
    version = document["version"]
    if document["format"] != FORMAT or type(version) is not int \
            or not 1 <= version <= VERSION:
        raise ValueError("unknown export format")
    lines = document["entries"]
    if not isinstance(lines, list) or not all(isinstance(line, str) for line in lines):
        raise ValueError("bad entries")
    if any("\n" in line for line in lines):
        raise ValueError("an entry is one line")
    seal = _new_seal(version)
    _add(seal, lines)                             # non-ASCII is a ValueError too
    if document["digest"] != seal.hexdigest():
        raise ValueError("digest mismatch")
    return lines, version


class Journal:
    """An append-only file of entries, flushed to disk by a thread of its own.

    `append` and `replace` must be called by one writer at a time (the caller holds its
    state lock). `sync` may be called from any thread: it wakes the flusher and returns once
    everything up to the given position is on disk, or after `PATIENCE` if the disk is slow.
    Writes that arrive while a flush runs share the next one.
    """

    def __init__(self, path: str):
        self.path = path
        self._keep(self._load(path))
        self._fd = self._open(path)
        self._written = 0
        self._synced = 0
        self._syncing = False
        self._closed = False
        self._failure: OSError | None = None
        self._cond = threading.Condition()
        self._flusher = threading.Thread(target=self._flush_writes, daemon=True)
        self._flusher.start()

    @property
    def lines(self) -> list[str]:
        """A copy of the entries."""
        return list(self._lines)

    def _keep(self, lines: list[str]) -> None:
        # Each line is encoded and digested as it arrives, not when an export is asked for:
        # an export has 1 s (§2), a restart and an import have far longer.
        self._lines = list(lines)
        self._quoted = [json.dumps(line) for line in lines]
        self._seal = _new_seal(VERSION)
        _add(self._seal, lines)
        self._gzipped = _Gzipped(self._quoted)

    def snapshot(self) -> tuple[list[str], str]:
        """What `export_document` needs, as of now. Cheap: nothing is encoded here."""
        return list(self._quoted), self._seal.copy().hexdigest()

    def gzipped(self) -> bytes:
        """The export document as of now, gzipped. Call it as `snapshot`: between writes."""
        return self._gzipped.document(self._seal.copy().hexdigest())

    @property
    def position(self) -> int:
        """Grows with every write; pass it to `sync`."""
        return self._written

    def append(self, line: str) -> None:
        """Write one entry. It is durable only after `sync(position)`."""
        self._write(self._fd, (line + "\n").encode("ascii"))
        self._lines.append(line)
        quoted = json.dumps(line)
        self._quoted.append(quoted)
        self._gzipped.add(quoted)
        _add(self._seal, [line])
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
        """Wait, at most `PATIENCE`, until the writes up to `position` are on disk."""
        with self._cond:
            if self._synced < position:
                self._cond.notify_all()
                self._cond.wait_for(lambda: self._synced >= position or self._failure,
                                    PATIENCE)
            if self._failure:          # after a failed fsync nothing can be promised
                raise OSError("the journal cannot be flushed") from self._failure

    def _flush_writes(self) -> None:
        with self._cond:
            while not self._closed:
                if self._synced >= self._written or self._failure:
                    self._cond.wait()
                    continue
                self._syncing = True
                target, fd = self._written, self._fd
                self._cond.release()
                failure = None
                try:
                    _flush(fd)
                except OSError as error:
                    failure = error
                finally:
                    self._cond.acquire()
                    self._syncing = False
                if failure:
                    self._failure = failure
                else:
                    self._synced = max(self._synced, target)
                self._cond.notify_all()

    def close(self) -> None:
        """Flush what is left and release the file."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()
        self._flusher.join()
        _flush(self._fd)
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
