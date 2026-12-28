"""Check live log accounting and benchmark attachment boundaries."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bes_dashboard as dashboard
from bes_best_graph import current_revision, read_topology, render_svg


class DashboardTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)

    def write(self, name, contents):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents, encoding="utf-8")
        return path

    def test_fitness_only_reads_completed_rows(self):
        log = self.write("fitness.csv", "generation,mode,lisp_universal_time,generation_best,"
                         "historical_best,population_mean,team_count,incumbent_stage\n"
                         "1,OFFICIAL-GUIDED,4000000000,0.5,-24,0.3,12,IMPORTED-INCUMBENT\n"
                         "2,OFFICIAL-GUIDED,4000000001,0.6,-20,0.5")
        rows = dashboard.fitness_series(log, dashboard.fingerprint(log))
        self.assertEqual([row["generation"] for row in rows], [1])
        self.assertEqual(rows[0]["incumbent_stage"], "imported-incumbent")
        with log.open("a", encoding="utf-8") as stream:
            stream.write(",14,PROMOTION-STAGE-4\n")
        rows = dashboard.fitness_series(log, dashboard.fingerprint(log))
        self.assertEqual([row["team_count"] for row in rows], [12, 14])
        self.assertEqual(rows[-1]["historical_best"], -20)

    def test_completed_evaluation_checks_counts_hashes_and_strict_tail(self):
        episodes = self.write("episodes.tsv", "horizon\tred\tepisode\treward\n"
                              "100\tB_lineAgent\t0\t-101\n100\tB_lineAgent\t1\t-100\n")
        result = self.write("results.json", json.dumps(
            {"total": -100.5, "cells": {"100-B_lineAgent": {"episodes": 2, "mean": -100.5}}}))
        marker = {"request": {"root": 153, "episodes": 2}, "files_sha256": {
            item.name: hashlib.sha256(item.read_bytes()).hexdigest() for item in (episodes, result)}}
        self.write("complete.json", json.dumps(marker))
        payload = dashboard.evaluation_payload(self.root)
        self.assertEqual(payload["root"], 153)
        self.assertEqual(payload["total"], -100.5)
        self.assertEqual(payload["cells"][0]["below_minus100"], 1)
        self.assertEqual(payload["cells"][0]["counts"][:2], [1, 1])
        episodes.write_text("changed")
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            dashboard.evaluation_payload(self.root)

    def test_reports_use_existing_assets_and_stay_within_directory(self):
        self.write("report/index.html", '<h2 id="key-results">Score</h2>')
        self.write("report/tpg-decision-hops.html", "<h1>Hops</h1>")
        self.write("private.txt", "outside")
        report = {"kind": "report", "path": str(self.root / "report"), "name": "Benchmark"}
        entries = dashboard.report_entries({"archive": report})
        self.assertEqual([section["url"] for section in entries[0]["sections"]],
                         ["reports/archive/index.html#key-results",
                          "reports/archive/tpg-decision-hops.html"])
        with self.assertRaises(FileNotFoundError):
            dashboard.safe_file(self.root / "report", "../private.txt")

    def test_graph_retains_shared_team_and_semantic_terminal(self):
        root, teams, depths = read_topology(
            "root\tA\nteam\tA\nlearner\tA\t0\t2\tteam\tB\n"
            "learner\tA\t1\t3\tteam\tB\nteam\tB\nlearner\tB\t0\t1\taction\t2:2\n")
        self.assertEqual(depths, {"A": 0, "B": 1})
        path = self.root / "best.svg"
        render_svg(path, root, teams, depths)
        svg = path.read_text(encoding="utf-8")
        self.assertEqual(svg.count("<title>B</title>"), 1)
        self.assertIn("Enterprise0 Restore", svg)

    def test_checkpoint_revision_comes_from_promotion_marker(self):
        run = self.root / "runs/online/example"
        self.write("runs/online/example/state.json",
                   json.dumps({"status": "running", "agent": "expert", "stage": "online"}))
        self.assertIsNone(current_revision(self.root, run, "island-0"))
        self.write("runs/online/example/island-0/best-structure.tsv", "2\t12\t-14.5\tPROMOTION-STAGE-4\n")
        event, file = current_revision(self.root, run, "island-0")
        self.assertEqual(event["generation"], 12)
        self.assertEqual(event["revision"], "2")
        self.assertEqual(file.name, ".bes-view-2.checkpoint")


if __name__ == "__main__":
    unittest.main()
