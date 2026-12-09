"""Serialize scan, preview maintenance and classification in one output folder."""
import os
from contextlib import contextmanager
from pathlib import Path


LOCK_NAME = '.filecat-processing.lock'


@contextmanager
def processing_lock(folder):
    path = Path(folder) / LOCK_NAME
    if path.is_symlink():
        raise ValueError('Invalid FileCat processing lock')
    with path.open('a+b') as lock:
        if os.name == 'nt':
            import msvcrt
            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                raise ValueError('Another FileCat processing operation is running') from exc
            try:
                yield
            finally:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise ValueError('Another FileCat processing operation is running') from exc
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

