# SPDX-License-Identifier: GPL-3.0-or-later
"""Main-thread child admission shared by candidate and render/export owners."""
GUARDS = {}


def register(owner, callback):
    GUARDS[owner] = callback


def blocker(owner):
    for name, callback in tuple(GUARDS.items()):
        if name != owner:
            reason = callback()
            if reason:
                return reason
    return None
