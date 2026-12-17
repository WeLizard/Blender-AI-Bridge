#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
"""Stage your own hunks of files that another agent is also editing.

    python scripts/stage_own_hunks.py --mine REGEX [--theirs REGEX] [--decide PATH:LINE=mine|theirs ...] [--apply] PATH...

For each PATH the script takes the file at HEAD and the file on disk, lists every hunk between
them and decides whose it is: yours when its changed lines match --mine and not --theirs, the
other agent's when they match --theirs and not --mine. A hunk that matches both or neither is
printed with `?`; name it with --decide PATH:LINE=mine, where LINE is the first number printed
for the hunk. With --apply, and only when every hunk is decided, the file made of HEAD plus your
hunks goes into the index (GIT_INDEX_FILE is honoured). The file on disk is not touched.

Why not `git apply --cached --unidiff-zero`: git puts a hunk that has no context at its line
number in the new file, so an insertion below another agent's uncommitted lines lands that many
lines too low and nothing reports it. This script copies lines by their position in HEAD.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

HEADER = re.compile(rb"(?m)^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def hunks(diff):
    """(old start, old count, new start, new count) of every hunk of a unified diff, numbers as git prints them."""
    return [(int(m.group(1)), int(m.group(2) or 1), int(m.group(3)), int(m.group(4) or 1)) for m in HEADER.finditer(diff)]


def sides(old, new, hunk):
    """The old lines a hunk removes and the new lines it adds."""
    a, b, c, d = hunk
    old_start, new_start = (a - 1 if b else a), (c - 1 if d else c)  # with a count of 0 git names the line before the place
    return old[old_start:old_start + b], new[new_start:new_start + d]


def assemble(old, new, decided):
    """`old` with the hunks marked True replaced by their lines from `new`; `decided` is [(hunk, take_new)] in file order."""
    out, at = [], 0
    for hunk, take_new in decided:
        a, b, _, _ = hunk
        old_start = a - 1 if b else a
        removed, added = sides(old, new, hunk)
        out += old[at:old_start] + (added if take_new else removed)
        at = old_start + b
    return out + old[at:]


def git(*args, data=None):
    return subprocess.run(["git", *args], input=data, capture_output=True, check=True).stdout


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("paths", nargs="+", metavar="PATH")
    parser.add_argument("--mine", required=True, help="regular expression that your changed lines match")
    parser.add_argument("--theirs", help="regular expression that the other agent's changed lines match")
    parser.add_argument("--decide", action="append", default=[], metavar="PATH:LINE=mine|theirs")
    parser.add_argument("--apply", action="store_true", help="write the result to the index")
    options = parser.parse_args()
    mine, theirs = re.compile(options.mine.encode()), re.compile(options.theirs.encode()) if options.theirs else None
    by_hand = {}
    for item in options.decide:
        place, _, verdict = item.rpartition("=")
        path, _, line = place.rpartition(":")
        if verdict not in ("mine", "theirs") or not line.isdigit():
            parser.error(f"--decide {item}: expected PATH:LINE=mine or PATH:LINE=theirs")
        by_hand[(path, int(line))] = verdict
    staged, undecided = [], 0
    for path in options.paths:
        old = git("show", "HEAD:" + path).split(b"\n")
        with open(path, "rb") as handle:
            new = handle.read().split(b"\n")
        decided = []
        for hunk in hunks(git("diff", "HEAD", "-U0", "--", path)):
            removed, added = sides(old, new, hunk)
            changed = b"\n".join(removed + added)
            is_mine, is_theirs = bool(mine.search(changed)), bool(theirs and theirs.search(changed))
            verdict = by_hand.get((path, hunk[0])) or ("mine" if is_mine and not is_theirs else "theirs" if is_theirs and not is_mine else "?")
            undecided += verdict == "?"
            first = (removed + added)[0][:80].decode("utf-8", "replace").rstrip()
            print(f"{verdict:6s} {path}:{hunk[0]}  -{hunk[1]} +{hunk[3]}  {first}")
            decided.append((hunk, verdict == "mine"))
        staged.append((path, b"\n".join(assemble(old, new, decided))))
    if undecided:
        print(f"{undecided} hunk(s) undecided: name each with --decide PATH:LINE=mine|theirs", file=sys.stderr)
        return 1
    if options.apply:
        for path, blob in staged:
            sha = git("hash-object", "-w", "--stdin", "--no-filters", data=blob).decode().strip()
            mode = git("ls-files", "-s", "--", path).decode().split()[0]
            git("update-index", "--cacheinfo", f"{mode},{sha},{path}")
            print(f"staged {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
