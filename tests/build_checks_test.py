"""Static feedback for a wrapped build. Run with python3 tests/build_checks_test.py."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from mwp import build_checks  # noqa: E402


class BuildChecksTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "workspace"
        self.root.mkdir()
        self.page = self.root / "index.html"

    def inspect(self, html):
        self.page.write_text(html)
        return build_checks.inspect_build(self.root)

    def test_entry_page(self):
        self.assertIn("missing", build_checks.inspect_build(self.root)[0])
        self.assertIn("empty", self.inspect("\ufeff\n  ")[0])
        self.assertIn("</script>", self.inspect("<script>let n = 1")[0])
        self.assertIn("</style>", self.inspect("<style>p {")[0])
        self.assertEqual(self.inspect("<!doctype html><p>Hi"), [])  # closing html and body tags are optional

    def test_local_files_and_ignored_references(self):
        (self.root / "assets").mkdir()
        for name in ("app.js", "a b.png", "main.css", "tone.wav"):
            (self.root / "assets" / name).touch()
        self.assertEqual(self.inspect('''
            <base href="./"><script src="assets/app.js?v=3#id"></script>
            <img src="./assets/a%20b.png"><LINK href="assets/sub/../main.css" rel="stylesheet">
            <audio src="assets/tone.wav"></audio><img src="data:image/png;base64,abc">
            <a href="https://example.test/">https://example.test/</a><img src="#icon">
            <template><img src="template.png"></template><noscript><img src="fallback.png"></noscript>
            <!-- <link rel="stylesheet" href="//example.test"> -->
            <script>const text = '<img src="absent.png">';</script>'''), [])

    def test_missing_and_external_resources(self):
        issues = self.inspect('''<script src="private.js"></script>
            <link rel="stylesheet" href="//private.test/main.css">
            <img src="https://private.test/load"><img src="private.png">''')
        self.assertEqual(len(issues), 4, issues)
        self.assertIn("Line 1", issues[0])
        self.assertIn("local file", issues[0])
        self.assertIn("network", issues[1])
        self.assertIn("network", issues[2])
        self.assertNotIn("private", " ".join(issues))

    def test_build_boundary(self):
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "a").write_text("<script>")
        (self.root / "link").symlink_to(outside, target_is_directory=True)
        (self.root / "image").symlink_to(outside / "a")
        for path in ("../outside/a", "%2e%2e/outside/a", "../../a", "/image", "link/a", "image"):
            with self.subTest(path=path):
                self.assertTrue(self.inspect(f'<img src="{path}">'))
        self.page.unlink()
        self.page.symlink_to(outside / "a")
        self.assertIn("missing", build_checks.inspect_build(self.root)[0])
        self.page.unlink()
        os.mkfifo(self.page)
        self.assertIn("missing", build_checks.inspect_build(self.root)[0])
        self.assertIn("workspace", build_checks.inspect_build(self.root / "link")[0])

    def test_malformed_and_oversized_builds(self):
        self.assertTrue(self.inspect('<img src="https://[broken">'))
        self.assertTrue(self.inspect('<img src="a%00b">'))
        self.assertIsInstance(self.inspect("<![***"), list)
        self.page.write_bytes(b"\xff")
        self.assertTrue(build_checks.inspect_build(self.root))
        self.assertIn("limit", self.inspect(" " * (build_checks.MAX_BYTES + 1))[0])
        self.assertIn("limit", self.inspect("<p" + " a" * 40000 + ">")[0])
        self.assertEqual(self.inspect('<img src="data:image/png;base64,' + 'A' * 100000 + '">'), [])
        self.assertEqual(self.inspect("<script>" + "42;" * 40000 + "</script>"), [])
        many = self.inspect('<img src="missing">\n' * 1000)
        self.assertLessEqual(len(many), build_checks.MAX_FINDINGS + 1)
        self.assertIn("limit", many[-1])
        many = self.inspect('<img src="index.html">' * (build_checks.MAX_RESOURCES + 1))
        self.assertIn("limit", many[-1])


if __name__ == "__main__":
    unittest.main()
