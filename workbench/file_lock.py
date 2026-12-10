"""One OS-owned lock per production directory or cached generation."""
import os
import time
from contextlib import contextmanager
from pathlib import Path


@contextmanager
def file_lock(path, *, wait=True):
    path=Path(path)
    path.parent.mkdir(parents=True,exist_ok=True)
    with path.open('a+b') as stream:
        if os.name=='nt':
            import msvcrt
            if stream.seek(0,os.SEEK_END)==0:
                stream.write(b'0')
                stream.flush()
            while True:
                stream.seek(0)
                try:
                    msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
                    break
                except OSError as exc:
                    if not wait:
                        raise BlockingIOError(str(path)) from exc
                    if exc.errno not in (11,13,36):
                        raise
                    time.sleep(.12)
            try:
                yield
            finally:
                stream.seek(0)
                msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            fcntl.flock(stream,fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield
