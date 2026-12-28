"""Regression tests for BES rank controls and real dashboard records."""
from pathlib import Path
import argparse
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import bes_project as bes
import bes_dashboard as dashboard


class RankProjectTests(unittest.TestCase):
    def args(self, **changes):
        params = dict(islands=4, parent_selection="adaptive-islands", seed=42, role_rotation=0,
                      feedback_window=8, monitor_episodes=8, island_steps=None,
                      environment="CartPole-v1", migration=False, checkpoint=None)
        return argparse.Namespace(**dict(params, **changes))

    def test_roles(self):
        for n, roles in [(1, ["balanced"]), (2, ["cold", "hot"]),
                         (3, ["cold", "balanced", "hot"]),
                         (8, ["cold", "balanced", "hot", "balanced"] * 2)]:
            args = self.args(islands=n)
            self.assertEqual([bes.selection_options(args, i)["role"] for i in range(n)], roles)
        self.assertIsNone(bes.selection_options(self.args(parent_selection="legacy"), 0))
        self.assertEqual(bes.selection_options(self.args(role_rotation=2), 0)["role"], "hot")
        self.assertEqual(bes.selection_options(self.args(environment="Cage2-b_line-100-v0"), 0)["monitor"], 0)

    def test_budget_and_modes(self):
        for mode, options in [("official-guided", {}), ("offline", {}),
                              ("online", {"feedback_window": 1}), ("online", {"monitor_episodes": 1}),
                              ("online", {"island_steps": 10}),
                              ("online", {"island_steps": 500000, "migration": True})]:
            with self.assertRaises(ValueError):
                bes.check_selection(self.args(**options), mode, bes.DEFAULTS)
        for name in bes.SELECTION_MODES:
            bes.check_selection(self.args(parent_selection=name), "online", bes.DEFAULTS)

    def test_join_by_generation_and_partial_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "fitness.csv"
            extra = Path(tmp) / "selection.csv"
            base.write_text("generation,generation_best,historical_best,mode\n"
                            "1,2,3,ONLINE\n2,2,4,ONLINE\n")
            self.assertNotIn("temperature", dashboard.training_series(base)[0])
            extra.write_text("generation,temperature,role,reason\n1,0.12,cold,initial\n2,0.")
            data = dashboard.training_series(base)
            self.assertEqual(data[0]["temperature"], 0.12)
            self.assertNotIn("role", data[1])
            with extra.open("a") as out:
                out.write("10,cold,gain\n")
            self.assertEqual(dashboard.training_series(base)[1]["reason"], "gain")


if __name__ == "__main__":
    unittest.main()
