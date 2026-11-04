# SPDX-License-Identifier: GPL-3.0-or-later
"""Retained, non-inherited OS ownership lock for one coordinator per storage root."""
import os
from pathlib import Path


class CoordinatorLock:
    def __init__(self, root):
        root = Path(root)
        root.mkdir(parents=True, exist_ok=True)
        self.handle = (root / ".coordinator-lock").open("a+b", buffering=0)
        self.locked = False
        os.set_inheritable(self.handle.fileno(), False)
        try:
            if self.handle.seek(0, os.SEEK_END) == 0:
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
