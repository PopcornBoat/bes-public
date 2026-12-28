"""Audit and summarize the bounded CartPole pilot. No simulator required."""
import argparse
import csv
import hashlib
import itertools
import json
from pathlib import Path
from statistics import mean

MODES = ["control", "fixed", "adaptive", "fixed-islands", "adaptive-islands"]


def rows(path):
    with path.open(encoding="utf8", newline="") as source:
        return list(csv.DictReader(source))


def audit(batches):
    data = {}
    paired = {}
    for batch in batches:
        manifest = json.loads((batch / "plan.json").read_text())
        if manifest["smoke"]:
            raise ValueError("Smoke data cannot enter the pilot comparison")
        for result in batch.glob("slot-*/runs/online/*/result.json"):
            run = result.parent
            record = json.loads(result.read_text())
            config = json.loads((run / "config.json").read_text())
            state = json.loads((run / "state.json").read_text())
            arm = config["selection"][0]["mode"]
            seed = config["selection"][0]["seed"]
            assert state["status"] == "completed" and (seed, arm) not in data
            test = rows(run / "independent.csv")
            choice = [[r for r in test if r["stage"] == "choice" and int(r["island"]) == i]
                      for i in range(4)]
            holdout = [r for r in test if r["stage"] == "holdout"]
            assert len(holdout) == 100 and all(len(group) == 20 for group in choice)
            assert len(set(tuple(r["seed"] for r in group) for group in choice)) == 1
            assert len(set(r["seed"] for r in test)) == 120
            assert all(float(r["return"]) == int(r["steps"]) for r in test)
            winner = max(range(4), key=lambda i: mean(float(r["return"]) for r in choice[i]))
            assert winner == record["winner"] and all(int(r["island"]) == winner for r in holdout)
            graph, = (run.parents[2] / "checkpoints" / state["agent"] / "online" /
                      run.name / f"island-{winner}").glob("*.lisp")
            assert hashlib.sha256(graph.read_bytes()).hexdigest() == record["sha256"]
            score = mean(float(r["return"]) for r in holdout)
            assert abs(record["holdout_mean"] - score) < 1e-8
            initial, selection, trained, monitors = [], [], [], []
            ceiling = 0
            for i in range(4):
                folder = run / f"island-{i}"
                line = rows(folder / "selection.csv")
                f = rows(folder / "fitness.csv")
                initial.append(tuple(f[0][k] for k in ("generation_best", "population_mean",
                                                       "population_median", "population_worst")))
                assert len(line) == len(f) and len(line) == int(f[-1]["generation"])
                t, m = int(line[-1]["training_steps"]), int(line[-1]["monitor_steps"])
                assert t + m == record["per_island_steps"][i] <= 500000
                trained.append(t)
                monitors.append(m)
                selection += line
                ceiling += int(float(f[-1]["historical_best"]) >= 500)
            key = (initial, [r["seed"] for r in test])
            assert paired.setdefault(seed, key) == key
            assert sum(trained) + sum(monitors) == record["train_monitor_steps"]
            assert sum(int(r["steps"]) for r in test) == record["choice_holdout_steps"]
            data[seed, arm] = dict(seed=seed, arm=arm, host=batch.parent.name,
                score=score, winner=winner, training=sum(trained), monitoring=sum(monitors),
                testing=record["choice_holdout_steps"], generations=len(selection),
                ceiling_islands=ceiling, mean_ess=mean(float(x["effective_parents"]) for x in selection),
                no_rank_fraction=mean(float(x["rank_mix"]) == 0 for x in selection),
                choice_mean=mean(float(r["return"]) for r in choice[winner]),
                holdout_min=min(float(r["return"]) for r in holdout), graph_hash=record["sha256"])
    if not paired or len(data) != 5 * len(paired):
        raise ValueError("Require five complete arms for each independent root")
    return [data[s, m] for s in sorted(paired) for m in MODES]


def summarize(data):
    scores = {m: [r["score"] for r in data if r["arm"] == m] for m in MODES}
    for m, values in scores.items():
        group = [r for r in data if r["arm"] == m]
        print(m, values, round(mean(values), 3), "ESS", round(mean(r["mean_ess"] for r in group), 2),
              "no rank", round(mean(r["no_rank_fraction"] for r in group), 3),
              "choice", round(mean(r["choice_mean"] for r in group), 2))
    # Exact enumeration of the empirical bootstrap for small paired pilots.
    for a,b in ((4,0), (4,3), (4,2), (2,1), (3,1), (1,0)):
        ds = [round(x-y, 8) for x,y in zip(scores[MODES[a]],scores[MODES[b]])]
        ci = None
        if 2 <= len(ds) <= 6:
            boot = sorted(sum(p)/len(ds) for p in itertools.product(ds, repeat=len(ds)))
            ci = [round(boot[int(len(boot)*q)], 3) for q in (0.025, 0.975)]
        print(MODES[a], "-", MODES[b], round(mean(ds), 3), ci, ds)
    for field in ("training", "monitoring", "testing"):
        print(field, sum(r[field] for r in data))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("batches", type=Path, nargs="+")
    parser.add_argument("--csv", type=Path)
    args = parser.parse_args()
    records = audit(args.batches)
    summarize(records)
    if args.csv:
        with args.csv.open("w", encoding="utf8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=list(records[0]))
            writer.writeheader()
            writer.writerows(records)
