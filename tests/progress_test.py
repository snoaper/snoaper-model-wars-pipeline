"""Offline watchdog workspace checks. Run with python3 tests/progress_test.py."""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from mwp import progress


class ProgressTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "workspace"
        self.frames = self.root / "work" / "final"
        self.frames.mkdir(parents=True)

    def test_waiting_for_renderer(self):
        staged = self.root / "input.txt"
        staged.write_text("staged")
        future = time.time() + 86400
        os.utime(staged, (future, future))
        poll = progress.WorkspaceProgress(self.root)
        self.assertEqual(poll(), 0)
        frame = self.frames / "0001.png"
        frame.write_bytes(b"first")
        first = poll()
        self.assertGreater(first, 0)
        self.assertEqual(poll(), first)
        frame.write_bytes(b"final")  # same file and byte count
        os.utime(frame, (1, 1))
        second = poll()
        self.assertGreater(second, first)
        os.utime(frame, (future, future))
        last = poll()
        self.assertGreater(last, second)
        self.assertLessEqual(last, time.time())
        frame.unlink()
        self.assertEqual(poll(), last)

    def test_no_links_or_special_files(self):
        poll = progress.WorkspaceProgress(self.root)
        outside = self.root.parent / "outside"
        outside.mkdir()
        target = outside / "frame"
        target.write_text("unrelated")
        (self.frames / "loop").symlink_to(self.root)
        (self.frames / "folder").symlink_to(outside)
        (self.frames / "file").symlink_to(target)
        os.mkfifo(self.root / "pipe")
        self.assertEqual(poll(), 0)
        self.root.rename(self.root.parent / "saved")
        self.assertEqual(poll(), 0)
        self.root.symlink_to(outside)
        self.assertEqual(poll(), 0)

    def test_directory_replaced_during_scan(self):
        poll = progress.WorkspaceProgress(self.root)
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "new").write_text("unrelated")
        real_open = os.open

        def swap(path, *args, **kwargs):
            if path == "final":
                self.frames.rmdir()
                self.frames.symlink_to(outside)
            return real_open(path, *args, **kwargs)

        with patch.object(os, "open", swap):
            self.assertEqual(poll(), 0)
        self.assertTrue(self.frames.is_symlink())

    def test_bounded_scan(self):
        poll = progress.WorkspaceProgress(self.root)
        (self.frames / "new").write_text("frame")
        with patch.object(progress, "_MAX_DEPTH", 1):
            self.assertEqual(poll(), 0)
        with patch.object(progress, "_MAX_ENTRIES", 2):
            self.assertEqual(poll(), 0)
        self.assertGreater(poll(), 0)


if __name__ == "__main__":
    unittest.main()
