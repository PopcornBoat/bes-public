"""Project integration checks using four-step Gymnasium startup probes."""

import csv
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bes_project as project

BRIDGE = """import gymnasium as gym
from gymnasium import spaces
import numpy as np

class ProjectEnvironment(gym.Env):
    observation_space = spaces.Box(-1, 1, (3,), dtype=np.float32)
    action_space = spaces.Discrete(2)

    def __init__(self):
        self.t = 0

    def reset(self, *, seed=None, options=None):
        super().reset(seed=seed)
        self.t = 0
        return self.observation_space.low.copy(), {}

    def step(self, action):
        assert self.action_space.contains(action)
        self.t += 1
        return self.observation_space.high.copy(), 1.0, self.t >= 4, False, {}

gym.register(id="BESProjectSmoke-v0", entry_point=ProjectEnvironment)
"""


class ResourceTests(unittest.TestCase):
    def test_create_expands_home_and_preserves_existing_project(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            with mock.patch.dict(os.environ, {"HOME": directory}):
                result = subprocess.run(
                    [sys.executable, "-B", str(project.REPO / "scripts/bes_project.py"),
                     "new", "~/projects", "cartpole-online", "--agent", "cartpole"],
                    cwd=home, capture_output=True, text=True, check=True,
                )
                expected = home / "projects/cartpole-online"
                self.assertEqual(result.stdout.strip(), str(expected))
                manifest = expected / "project.json"
                original = manifest.read_bytes()
                duplicate = subprocess.run(result.args, cwd=home, capture_output=True, text=True)
                self.assertNotEqual(duplicate.returncode, 0)
                self.assertIn("Use Open existing project", duplicate.stderr)
                self.assertEqual(manifest.read_bytes(), original)
                self.assertFalse((home / "~").exists())

    def test_affinity_partition_and_reserve(self):
        def read_text(path):
            return "max 100000" if path.name == "cpu.max" else ""

        with mock.patch.object(project.os, "sched_getaffinity", return_value=set(range(6))):
            with mock.patch.object(project.Path, "read_text", read_text):
                plan = project.cpu_plan(3, 2)
                self.assertEqual(plan["default"], 3)
                self.assertEqual(plan["islands"], [[0, 1], [2]])
                with self.assertRaisesRegex(ValueError, "effective CPUs"):
                    project.cpu_plan(5)
        with mock.patch.object(project.os, "sched_getaffinity", return_value={0, 1}):
            with mock.patch.object(project.Path, "read_text", read_text):
                self.assertEqual(project.cpu_plan()["maximum"], 0)

    def test_reserved_backend(self):
        args = mock.Mock(backend="lisp")
        with self.assertRaisesRegex(ValueError, "reserved"):
            project.environment(args)


@unittest.skipUnless(os.environ.get("BES_TEST_PYTHON"), "set BES_TEST_PYTHON to a Gymnasium interpreter")
class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        (self.root / "bes_test_bridge.py").write_text(BRIDGE, encoding="utf8")
        self.env = dict(os.environ, PYTHONPATH=str(self.root))
        self.project = self.root / "Project Space"
        self.call("new", str(self.root), self.project.name, "--agent", "Primary Expert", "--agent", "Spare")

    def call(self, *args, ok=True):
        completed = subprocess.run(
            self.command(*args),
            env=self.env, text=True, capture_output=True, timeout=120,
        )
        if (completed.returncode == 0) != ok:
            self.fail(completed.stdout + completed.stderr)
        return completed

    def command(self, *args):
        return [sys.executable, "-B", str(project.REPO / "scripts/bes_project.py"), *args]

    def training_args(self, *args, obs=3):
        return ("train", str(self.project), "--agent", "primary-expert",
                "--backend", "custom", "--module", "bes_test_bridge",
                "--environment", "BESProjectSmoke-v0",
                "--python", os.environ["BES_TEST_PYTHON"], "--obs", str(obs),
                "--actions", "2", "--population", "4", "--cpus", "1", *args)

    def train(self, *args, obs=3, ok=True):
        return self.call(*self.training_args("--generations", "1", *args, obs=obs), ok=ok)

    def latest(self):
        return project.runs(self.project)[0]

    def test_custom_smoke_then_train_and_warm_start(self):
        self.train()
        run = self.latest()
        self.assertTrue((run / "island-0/smoke.ok").is_file())
        self.assertEqual(project.read_json(run / "state.json")["status"], "completed")
        with (run / "island-0/fitness.csv").open() as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(rows[0]["generation"], "1")
        self.assertEqual(float(rows[0]["generation_best"]), 4)
        self.call("resume", str(self.project), run.name, "--preflight-only")
        resume = self.latest()
        self.assertEqual(project.read_json(resume / "config.json")["parent_run"], run.name)
        self.assertIn(":resume-search", (resume / "island-0/request.sexp").read_text())
        self.assertFalse((resume / "island-0/train.log").exists())

    def test_wrong_dimensions_block_training_and_preserve_error_log(self):
        result = self.train(obs=2, ok=False)
        run = self.latest()
        self.assertIn("Startup smoke failed", result.stderr)
        self.assertIn("Expected 2 TPG inputs", result.stderr)
        self.assertEqual(project.read_json(run / "state.json")["status"], "failed")
        self.assertTrue((run / "island-0/smoke.log").is_file())
        self.assertFalse((run / "island-0/train.log").exists())

    def test_rename_preserves_project_identity(self):
        self.call("agent", str(self.project), "rename", "--agent", "primary-expert", "--name", "Renamed")
        self.assertEqual(project.project_data(self.project)["agents"]["primary-expert"]["prefix"], "renamed")
        self.assertTrue((self.project / "checkpoints/primary-expert").is_dir())

    def test_offline_starts_from_project_dataset(self):
        dataset = self.project / "datasets/primary-expert/example.sexp"
        dataset.write_text("(((0 0 0) 0 0 nil nil) ((1 1 1) 1 0 t nil))\n", encoding="utf8")
        self.call("train", str(self.project), "--stage", "offline", "--agent", "primary-expert",
                  "--dataset", str(dataset), "--obs", "3", "--actions", "2", "--population", "4",
                  "--cpus", "1", "--generations", "1")
        run = self.latest()
        self.assertTrue((run / "island-0/smoke.ok").is_file())
        self.assertEqual(project.read_json(run / "state.json")["status"], "completed")

    def test_two_islands_have_distinct_outputs_and_migrate(self):
        if project.cpu_plan()["maximum"] < 2:
            self.skipTest("Two islands require two usable training cores")
        overrides = self.root / "migration.json"
        project.save_json(overrides, {"migration-interval": 1})
        self.call(*self.training_args("--generations", "8", "--islands", "2",
                                     "--cpus", "2", "--migration", "--parameters", str(overrides)))
        run = self.latest()
        self.assertTrue((run / "migration.sexp").is_file())
        logs = [(run / f"island-{index}/train.log").read_text() for index in range(2)]
        self.assertTrue(any("Migrant received from island" in log for log in logs))
        for index in range(2):
            self.assertTrue((run / f"island-{index}/fitness.csv").is_file())
        checkpoints = self.project / "checkpoints/primary-expert/online" / run.name
        self.assertEqual(len(list(checkpoints.glob("island-*/*.lisp"))), 2)

    def test_stop_and_save_leave_a_checkpoint_and_fitness(self):
        with subprocess.Popen(self.command(*self.training_args()), env=self.env,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
            try:
                deadline = time.monotonic() + 30
                while process.poll() is None and time.monotonic() < deadline:
                    runs = project.runs(self.project)
                    if runs:
                        metrics = runs[0] / "island-0/fitness.csv"
                        if metrics.is_file() and len(metrics.read_text().splitlines()) > 1:
                            break
                    time.sleep(0.1)
                else:
                    self.fail("Training did not report a generation")
                self.call("save", str(self.project))
                self.call("stop", str(self.project))
                self.assertEqual(process.wait(30), 0)
                run = self.latest()
                self.assertEqual(project.read_json(run / "state.json")["status"], "stopped")
                checkpoints = self.project / "checkpoints/primary-expert/online" / run.name
                self.assertEqual(len(list(checkpoints.glob("island-0/primary-expert-*.lisp"))), 1)
                marker = (run / "island-0/best-structure.tsv").read_text().split("\t")
                self.assertEqual(marker[0], "1")
                self.assertEqual(len(list(checkpoints.glob("island-0/.bes-view-*.checkpoint"))), 1)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.wait(timeout=30)


if __name__ == "__main__":
    unittest.main()
