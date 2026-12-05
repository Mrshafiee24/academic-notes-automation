"""Exclusive worker lock released by the operating system on process exit."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


class WorkerBusyError(RuntimeError):
    """Another process owns the worker lock."""


@contextmanager
def worker_lock(database: Path) -> Iterator[None]:
    path = database.with_name(database.name + ".worker.lock")
    # Keep the lock file: removing it could allow a second lock on another inode.
    with path.open("a+b") as stream:
        if path.stat().st_size == 0:
            stream.write(b"0")
            stream.flush()
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise WorkerBusyError("Queue worker is already running") from exc
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            try:
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise WorkerBusyError("Queue worker is already running") from exc
            try:
                yield
            finally:
                fcntl.flock(stream.fileno(), fcntl.LOCK_UN)
