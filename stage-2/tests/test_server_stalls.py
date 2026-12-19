"""A response does not wait for a stalled disk longer than the journal's patience."""
import threading
import time

import pytest

from exposure import journal as journal_module
from exposure.journal import Journal


@pytest.fixture
def disk(monkeypatch):
    """A disk whose flush blocks until `release` is set; records the file size flushed."""
    class Disk:
        release = threading.Event()
        flushes = []

    def flush(fd):
        assert Disk.release.wait(10)
        Disk.flushes.append(fd)

    monkeypatch.setattr(journal_module, "_flush", flush)
    yield Disk
    Disk.release.set()


def timed(work):
    began = time.monotonic()
    work()
    return time.monotonic() - began


def test_S1_R9_a_stalled_disk_delays_a_response_only_by_the_patience(tmp_path, disk):
    path = tmp_path / "journal"
    journal = Journal(str(path))
    journal.append("{1}")
    assert journal_module.PATIENCE <= timed(lambda: journal.sync(journal.position)) < 1.0
    # The line is with the operating system already: a kill of the process keeps it.
    assert path.read_bytes() == b"{1}\n"
    journal.append("{2}")                       # writing goes on during the stall
    assert timed(lambda: journal.sync(journal.position)) < 1.0
    disk.release.set()
    assert timed(lambda: journal.sync(journal.position)) < journal_module.PATIENCE * 5
    assert disk.flushes
    journal.close()
    assert Journal(str(path)).lines == ["{1}", "{2}"]


def test_S1_R9_a_quick_disk_is_flushed_before_the_response(tmp_path, disk):
    disk.release.set()
    journal = Journal(str(tmp_path / "journal"))
    for number in range(20):
        journal.append("{%d}" % number)
        before = len(disk.flushes)
        journal.sync(journal.position)
        assert len(disk.flushes) > before       # returned because the flush had happened
    journal.close()


def test_S1_R9_a_failed_flush_is_not_passed_over(tmp_path, monkeypatch):
    def fail(fd):
        raise OSError("disk gone")

    journal = Journal(str(tmp_path / "journal"))
    monkeypatch.setattr(journal_module, "_flush", fail)
    journal.append("{1}")
    with pytest.raises(OSError):
        journal.sync(journal.position)
    monkeypatch.undo()
    with pytest.raises(OSError):
        journal.sync(journal.position)
    journal.close()
