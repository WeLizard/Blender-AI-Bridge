# SPDX-License-Identifier: GPL-3.0-or-later
"""Retained, non-inherited OS ownership lock for one coordinator per storage root."""
import os
from pathlib import Path


class CoordinatorLock:
    def __init__(self, root, *, create=True):
        root = Path(root)
        if create:
            root.mkdir(parents=True, exist_ok=True)
        path = root / ".coordinator-lock"
        if root.is_symlink() or path.is_symlink():
            raise ValueError("SLOT_LOCK_REPLACED")
        expected = None if create else path.stat()
        self.handle = path.open("a+b" if create else "r+b", buffering=0)
        actual = os.fstat(self.handle.fileno())
        if expected is not None and (not actual.st_ino or (actual.st_dev, actual.st_ino) != (expected.st_dev, expected.st_ino)):
            self.handle.close()
            raise ValueError("SLOT_LOCK_REPLACED")
        self.locked = False
        os.set_inheritable(self.handle.fileno(), False)
        try:
            if self.handle.seek(0, os.SEEK_END) == 0:
                if not create:
                    raise OSError("SLOT_LOCK_UNARMED")
                self.handle.write(b"0")
            self.handle.seek(0)
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.locked = True
        except OSError as exc:
            self.handle.close()
            raise ValueError(
                "SLOT_COORDINATOR_BUSY: storage is owned by another live coordinator"
            ) from exc

    def close(self):
        if self.handle.closed:
            return
        try:
            if self.locked:
                self.handle.seek(0)
                if os.name == "nt":
                    import msvcrt

                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(self.handle.fileno(), fcntl.LOCK_UN)
                self.locked = False
        finally:
            self.handle.close()
