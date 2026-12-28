"""CartPole A–E study or short CAGE2 A/C/E calibration. One project per slot."""
import argparse
import csv
import hashlib
import json
import os
from pathlib import Path
import statistics
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
import bes_project as bes

ARMS = ("control", "fixed", "adaptive", "fixed-islands", "adaptive-islands")
ROOTS = (13201, 25403, 37607, 49811, 62017)
SCRIPT = Path(__file__).resolve().parent
LOCK = threading.Lock()


def report(folder, **record):
    line = json.dumps(record, sort_keys=True)
    with LOCK:
        with (folder / "progress.jsonl").open("a") as out:
            print(line, file=out)
        print(line, flush=True)


def evaluate(folder, run, agent, seed, cpu, smoke):
    paths = []
    totals = []
    for i in range(4):
        island = f"island-{i}"
        best, = (folder / "checkpoints" / agent / "online" / run.name / island).glob("*.lisp")
        paths.append(best)
        with (run / island / "selection.csv").open() as source:
            rows = list(csv.DictReader(source))
        last = rows[-1]
        total = int(last["training_steps"]) + int(last["monitor_steps"])
        if not 0 < total <= 500000 or int(last["generation"]) != len(rows):
            raise ValueError(f"Invalid population step accounting for {run}/{island}")
        totals.append(total)
        if not any(row["action_distance"] for row in rows):
            raise ValueError(f"No action feedback for {run}/{island}")
    output = run / "independent.csv"
    n, k = (2, 3) if smoke else (20, 100)
    with (run / "evaluation.log").open("w") as log:
        subprocess.run(["taskset", "-c", str(cpu), "sbcl", "--noinform", "--script",
                        SCRIPT / "rank-cartpole-test.lisp", output, str(seed), str(n), str(k), *paths],
                       stdout=log, stderr=subprocess.STDOUT, check=True,
                       env=bes.process_environment(Path(sys.executable)))
    with output.open() as source:
        results = list(csv.DictReader(source))
    holdout = [r for r in results if r["stage"] == "holdout"]
    assert len(results) == 4 * n + k and len(holdout) == k
    winner = int(holdout[0]["island"])
    summary = dict(holdout_mean=statistics.mean(float(r["return"]) for r in holdout),
                   winner=winner, sha256=hashlib.sha256(paths[winner].read_bytes()).hexdigest(),
                   per_island_steps=totals, train_monitor_steps=sum(totals),
                   choice_holdout_steps=sum(int(r["steps"]) for r in results))
    bes.save_json(run / "result.json", summary)
    return summary


def cage_parameters(task):
    key = "BES_" + task.upper() + "_CHECKPOINT"
    if not os.environ.get(key):
        raise ValueError(f"Set {key} to your own compatible checkpoint")
    path = Path(os.environ[key]).expanduser().resolve(strict=True)
    return ["--backend", "custom", "--module", "cage2_bridge", "--environment",
            f"Cage2-{task}-100-v0", "--obs", "62", "--actions", "36",
            "--checkpoint", str(path), "--decoy-resolution", "profile"]


def cage_summary(run):
    counts = []
    for i in range(4):
        folder = run / f"island-{i}"
        with (folder / "selection.csv").open() as source:
            rows = list(csv.DictReader(source))
        last = rows[-1]
        if len(rows) != 8 or not last["action_distance"]:
            raise ValueError(f"Incomplete calibration for {folder}")
        counts.append(int(last["training_steps"]))
        text = (folder / "train.log").read_text(errors="replace")
        if "Official-guided evaluator failed" in text or "cycle failed" in text:
            raise ValueError(f"Check official worker log in {folder}")
    summary = dict(population_steps=sum(counts), per_island_steps=counts,
                   protocol="Calibration only. Excludes racing and background discovery.")
    bes.save_json(run / "calibration.json", summary)
    return summary


def slot(args, index, tasks, affinity):
    name = f"slot-{index}"
    project = args.output / name
    tool = [sys.executable, "-B", str(SCRIPT / "bes_project.py")]
    command = tool + ["new", str(args.output), name]
    for rep, arm in tasks:
        command.extend(["--agent", f"r{rep}-{arm}"])
    subprocess.run(command, check=True)
    for rep, arm in tasks:
        if (args.output / "stop").exists():
            break
        agent = f"r{rep}-{arm}"
        seed = ROOTS[rep]
        info = dict(slot=index, agent=agent, seed=seed, arm=arm)
        report(args.output, status="starting", **info)
        try:
            command = tool + ["train", str(project), "--agent", agent, "--python", sys.executable,
                              "--population", "32", "--cpus", "4",
                              "--islands", "4", "--cpu-offset", str(index * 4),
                              "--seed", str(seed), "--role-rotation", str(rep),
                              "--parent-selection", arm, "--parameters", str(args.output / "params.json"),
                              "--smoke-timeout", "180"]
            if args.task == "cartpole":
                command.extend(["--environment", "CartPole-v1", "--obs", "4", "--actions", "2",
                                "--island-steps", "500000"])
            else:
                command.extend(cage_parameters(args.task))
                command.extend(["--generations", "8"])
            if args.smoke:
                command.extend(["--generations", "4", "--feedback-window", "2",
                                "--monitor-episodes", "2"])
            subprocess.run(command, check=True)
            run = bes.runs(project)[0]
            status = bes.read_json(run / "state.json")["status"]
            if status == "stopped":
                report(args.output, status="stopped", **info)
                return
            if status != "completed":
                raise RuntimeError(status)
            summary = (evaluate(project, run, agent, seed, affinity[index * 4], args.smoke)
                       if args.task == "cartpole" else cage_summary(run))
            report(args.output, status="completed", run=run.name, **info, **summary)
        except Exception as exc:
            report(args.output, status="failed", error=str(exc), **info)
            (args.output / "stop").touch()
            raise


def index_runs(output, stop):
    """Mirror project runs into a single read-only dashboard namespace."""
    view = output / "overview"
    while True:
        for state in output.glob("slot-*/runs/online/*/state.json"):
            run = state.parent
            agent = bes.read_json(state)["agent"]
            checkpoint = view / "checkpoints" / agent
            if not checkpoint.is_symlink():
                checkpoint.symlink_to(os.path.relpath(run.parents[2] / "checkpoints" / agent,
                                                       checkpoint.parent), target_is_directory=True)
            link = view / "runs" / "online" / run.name
            if not link.is_symlink():
                link.symlink_to(os.path.relpath(run, link.parent), target_is_directory=True)
        if stop.is_set():
            return
        stop.wait(2)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--slots", type=int, required=True)
    parser.add_argument("--roots", nargs="+", type=int, choices=range(len(ROOTS)), required=True)
    parser.add_argument("--smoke", action="store_true")
    parser.add_argument("--task", default="cartpole", choices=("cartpole", "b_line", "meander"))
    args = parser.parse_args()
    args.output = args.output.resolve()
    affinity = sorted(os.sched_getaffinity(0))
    if args.smoke and args.task != "cartpole":
        parser.error("Use the project --preflight-only check for CAGE2")
    arms = ARMS if args.task == "cartpole" else ("control", "adaptive", "adaptive-islands")
    tasks = [(rep, arms[(i+rep) % len(arms)]) for rep in args.roots for i in range(len(arms))]
    if len(set(args.roots)) != len(args.roots) or not 1 <= args.slots <= min(len(tasks), len(affinity)//4):
        parser.error("Require four available CPUs per slot and unique repetitions")
    args.output.mkdir(parents=True, exist_ok=False)
    bes.save_json(args.output / "params.json", {"online-fitness-episodes": 2 if args.task == "cartpole" else 1})
    bes.save_json(args.output / "plan.json", dict(affinity=affinity, slots=args.slots,
                  tasks=tasks, seeds=ROOTS, smoke=args.smoke, task=args.task))
    view = args.output / "overview"
    (view / "runs" / "online").mkdir(parents=True)
    (view / "checkpoints").mkdir()
    bes.save_json(view / "project.json", dict(version=1, name=f"BES · {args.task} rank pilot",
                  agents={f"r{rep}-{arm}": {"name": f"{ROOTS[rep]} · {arm}"} for rep, arm in tasks}))
    # Prevent competing ASDF processes from rebuilding the same FASLs.
    with (args.output / "compile.log").open("w") as log:
        subprocess.run(["sbcl", "--noinform", "--non-interactive", "--eval", "(require :asdf)",
                        "--eval", "(asdf:load-system :cl-tpg)"], check=True,
                       stdout=log, stderr=subprocess.STDOUT,
                       env=bes.process_environment(Path(sys.executable)))
    stop = threading.Event()
    with ThreadPoolExecutor(args.slots + 1) as pool:
        watcher = pool.submit(index_runs, args.output, stop)
        jobs = [pool.submit(slot, args, i, tasks[i::args.slots], affinity)
                for i in range(args.slots)]
        try:
            for job in jobs:
                job.result()
        finally:
            stop.set()
            watcher.result()
            index_runs(args.output, stop)
    report(args.output, status="batch-complete", jobs=len(tasks))


if __name__ == "__main__":
    main()
