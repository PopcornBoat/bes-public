import tempfile
import unittest
from pathlib import Path

from demo import demo, render


class ReplayTest(unittest.TestCase):
    def test_full_truth_table(self):
        result = demo(42, 10, 24)
        self.assertEqual(result, demo(42, 10, 24))
        scores = [row[1] for row in result["history"]]
        self.assertEqual(scores, sorted(scores))
        for n, case in enumerate(result["cases"]):
            self.assertEqual(case["label"], (n >> (3 - (n >> 4))) & 1)
            path = case["path"]
            self.assertEqual(len(path), len({hop["team"] for hop in path}))
            for i, hop in enumerate(path):
                winners = [b for b in hop["bids"] if b[0] == hop["winner"]]
                self.assertEqual(len(winners), 1)
                _, value, kind, target = winners[0]
                self.assertEqual(value, max(b[1] for b in hop["bids"]))
                if i + 1 == len(path):
                    self.assertEqual((kind, target), ("ATOMIC", case["out"]))
                else:
                    self.assertEqual((kind, target), ("REFERENCE", path[i+1]["team"]))
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "nested/replay.html"
            render(result, output)
            page = output.read_text(encoding="utf-8")
            self.assertNotIn("/*RUN_DATA*/", page)
            self.assertIn('"history":', page)
