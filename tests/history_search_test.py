"""History's search box: the dashboard sends every finished run, not just the newest 60, so the search can find old
ones, and the page filters History's boxes by the Queue search's rules. No real engine, GPU or browser.
Run: python3 tests/history_search_test.py"""
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
TEMP = tempfile.TemporaryDirectory(prefix="mwp-history-search-")
os.environ["MWP_DATA"] = str(Path(TEMP.name) / "data")
os.environ["MWP_RUN_ROOT"] = str(Path(TEMP.name) / "runs")
sys.path.insert(0, str(ROOT))
from mwp import config, dashboard, queue  # noqa: E402

HTML = (ROOT / "mwp" / "web" / "index.html").read_text()


class HistorySearch(unittest.TestCase):
    def setUp(self):
        config.ensure_dirs()
        queue.DB = config.DATA / (self._testMethodName + ".db")
        self.prompt = config.DATA / "example.md"
        self.prompt.write_text("Make a page.\n")
        fake = patch.object(dashboard, "model_info", side_effect=lambda name, engine: {
            "display": name, "engine": engine, "on_mac": True, "size_gb": 10, "hosted": engine in dashboard.HOSTED})
        fake.start()
        self.addCleanup(fake.stop)

    def test_every_finished_run_reaches_the_page(self):
        ids = []
        for i in range(75):   # more than the 60 History used to send
            job_id, why = queue.add(f"Model {i}", self.prompt, "high", engine="claude")
            self.assertIsNone(why)
            queue.finish(job_id, "failed" if i % 2 else "stopped", detail=f"reason {i}")
            ids.append(job_id)
        sent = [h["job_id"] for h in dashboard.history({}, [])]
        self.assertEqual(sorted(sent), ids)
        self.assertEqual(len(sent), 75)

    def test_the_page_has_the_box_and_filters_history(self):
        self.assertIn('<input id="h-find" type="search" placeholder="Search History"', HTML)
        self.assertIn('<label class="sr" for="h-find">Search History</label>', HTML)
        self.assertIn('<p id="h-none" class="empty" hidden aria-live="polite"></p>', HTML)
        body = re.search(r"function filterHistory\(\) \{.*?\n\}\n", HTML, re.S).group(0)
        for part in ('const q = $("h-find").value, re = queueMatcher(q)', 'querySelectorAll("article.he")', "boxText(b)", "b.hidden = !hit"):
            self.assertIn(part, body)
        self.assertIn(".he[hidden]{display:none}", HTML.replace(".job[hidden],", ""))
        # Each redraw of History filters it again, so a search stays put while runs finish.
        self.assertRegex(HTML, r'put\("hist-list", historyList\(\)\);\n  filterHistory\(\);')
        self.assertIn('$("h-find").addEventListener("keydown"', HTML)


if __name__ == "__main__":
    unittest.main()
