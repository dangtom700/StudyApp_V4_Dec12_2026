"""One writing stage at a time.

Two pipelines, or a pipeline and a stage started by hand, would otherwise run
side by side: at best one fails with "database is locked"; at worst two
exports move the same notes through their temporary names at once (the
owner's text rides along), two compress runs delete each other's temporary
files, and two dedupe/hash runs move the same downloads.

The lock is an OS lock on the first byte of `<db>.lock`, next to the
database. The OS drops it when the process ends, however it ends, so a
killed run leaves nothing stale to clean up. The holder's pid and command are
written after the locked byte, where a refused process can read them.
"""
from __future__ import annotations

import os
import sys
from contextlib import contextmanager
from pathlib import Path

_INFO_AT = 16       # holder info starts here, past the locked byte


class Busy(RuntimeError):
    """Another writing stage holds the lock."""


def lock_path(db_path: Path) -> Path:
    db_path = Path(db_path)
    return db_path.with_name(db_path.name + ".lock")


def _try_lock(fd: int) -> bool:
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        if sys.platform == "win32":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass                # closing the file releases it anyway


@contextmanager
def stage_lock(db_path: Path, command: str):
    """Hold the lock for the duration, or raise Busy saying who has it."""
    path = lock_path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        if not _try_lock(fd):
            os.lseek(fd, _INFO_AT, os.SEEK_SET)
            holder = os.read(fd, 1000).decode("utf-8", "replace").strip() or "unknown"
            raise Busy(f"another studyapp stage is running ({holder}); wait for it to finish. "
                       f"Lock file: {path}")
        os.lseek(fd, _INFO_AT, os.SEEK_SET)
        os.ftruncate(fd, _INFO_AT)
        os.write(fd, f"pid {os.getpid()}: studyapp {command}".encode("utf-8"))
        try:
            yield
        finally:
            _unlock(fd)
    finally:
        os.close(fd)
