"""Tiny JSON store: atomic writes, a lock against overlapping runs, bounded history."""
from __future__ import annotations

import json
import os
import time
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None  # type: ignore
try:
    import msvcrt
except ImportError:  # POSIX
    msvcrt = None  # type: ignore


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, name: str) -> Path:
        return self.root / name

    def read(self, name: str, default: Any) -> Any:
        p = self.path(name)
        if not p.exists():
            return default
        try:
            return json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            bad = p.with_suffix(p.suffix + ".corrupt")
            try:
                os.replace(p, bad)
            except OSError:
                pass
            return default

    def write(self, name: str, data: Any) -> None:
        p = self.path(name)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=p.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w") as fh:
                json.dump(data, fh, indent=1, sort_keys=True)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    @contextmanager
    def lock(self, timeout: float = 0.0, name: str = ".lock"):
        """Exclusive run lock (POSIX flock / Windows msvcrt).

        timeout=0 fails fast (scheduled runs skip when another run is active); a positive timeout polls, which is what
        short UI actions (tracking a trade) use so they do not fail just because a scan is in progress.
        """
        path = self.path(name)
        fh = open(path, "a+")
        locked = False
        try:
            try:
                if os.path.getsize(path) == 0:
                    fh.write("0")
                    fh.flush()
            except OSError:
                pass
            fh.seek(0)
            deadline = time.monotonic() + max(0.0, timeout)
            while True:
                try:
                    if fcntl:
                        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    elif msvcrt:
                        msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    locked = True
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise RuntimeError("Another run holds the lock; skipping this run.") from None
                    time.sleep(0.25)
            yield
        finally:
            if locked:
                try:
                    if fcntl:
                        fcntl.flock(fh, fcntl.LOCK_UN)
                    elif msvcrt:
                        fh.seek(0)
                        msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
                except OSError:
                    pass
            fh.close()
