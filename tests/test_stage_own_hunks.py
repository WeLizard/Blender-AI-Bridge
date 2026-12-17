"""scripts/stage_own_hunks.py: HEAD plus one agent's hunks, with the other agent's lines above them left out."""
import importlib.util
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "stage_own_hunks.py"
spec = importlib.util.spec_from_file_location("stage_own_hunks", SCRIPT)
stage = importlib.util.module_from_spec(spec)
spec.loader.exec_module(stage)

OLD = [b"one", b"two", b"three", b"four\r", b"five", b"six", b""]
# Another agent added two lines after "one" and removed "six"; this agent added a line after "three" and rewrote "five".
NEW = [b"one", b"theirs a", b"theirs b", b"two", b"three", b"mine added", b"four\r", b"mine five", b""]
DIFF = b"""--- a/file
+++ b/file
@@ -1,0 +2,2 @@ one
+theirs a
+theirs b
@@ -3,0 +6 @@ three
+mine added
@@ -5 +8 @@ four
-five
+mine five
@@ -6 +8,0 @@ five
-six
"""


class StageOwnHunksTests(unittest.TestCase):
    def test_hunk_headers_are_read_with_their_defaults(self):
        self.assertEqual(stage.hunks(DIFF), [(1, 0, 2, 2), (3, 0, 6, 1), (5, 1, 8, 1), (6, 1, 8, 0)])

    def test_sides_of_an_insertion_a_change_and_a_removal(self):
        found = [stage.sides(OLD, NEW, hunk) for hunk in stage.hunks(DIFF)]
        self.assertEqual(found, [([], [b"theirs a", b"theirs b"]), ([], [b"mine added"]), ([b"five"], [b"mine five"]), ([b"six"], [])])

    def test_own_insertion_stays_at_its_place_in_head(self):
        first, second, third, fourth = stage.hunks(DIFF)
        result = stage.assemble(OLD, NEW, [(first, False), (second, True), (third, True), (fourth, False)])
        # "mine added" follows "three", not the line two places lower where the other agent's lines pushed it on disk.
        self.assertEqual(result, [b"one", b"two", b"three", b"mine added", b"four\r", b"mine five", b"six", b""])

    def test_taking_every_hunk_gives_the_file_on_disk_and_none_gives_head(self):
        found = stage.hunks(DIFF)
        self.assertEqual(stage.assemble(OLD, NEW, [(hunk, True) for hunk in found]), NEW)
        self.assertEqual(stage.assemble(OLD, NEW, [(hunk, False) for hunk in found]), OLD)


if __name__ == "__main__":
    unittest.main()
