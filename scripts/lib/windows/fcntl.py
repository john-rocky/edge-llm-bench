"""fcntl.flock for Windows, where Python has no fcntl: `bench` puts this folder on the path of the scripts it starts.

The scripts take whole-file locks only, and a lock ends with its file or its process, as on the other systems. Windows
locks bytes, so the lock is one byte far behind the end of any lock file: what stands in the file stays readable.
"""
import errno
import msvcrt
import os
import time

LOCK_SH, LOCK_EX, LOCK_NB, LOCK_UN = 1, 2, 4, 8  # a shared lock is an exclusive one here
_BYTE = 1 << 30


def flock(file, operation):
    fd = file if isinstance(file, int) else file.fileno()
    here = os.lseek(fd, 0, os.SEEK_CUR)
    try:
        while True:
            os.lseek(fd, _BYTE, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_UNLCK if operation & LOCK_UN else msvcrt.LK_NBLCK, 1)
                return
            except OSError as exc:
                if operation & LOCK_UN:
                    return  # it was not locked
                if exc.errno not in (errno.EACCES, errno.EDEADLK):
                    raise
                if operation & LOCK_NB:
                    raise BlockingIOError(errno.EWOULDBLOCK, "the file is locked by another process") from None
            time.sleep(0.1)
    finally:
        os.lseek(fd, here, os.SEEK_SET)
