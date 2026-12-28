"""Run one matched CAGE2 action experiment per slot, with an aggregate dashboard."""
import argparse
import os
from pathlib import Path
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

import bes_project as bes
from rank_pilot import cage_parameters, index_runs, report

ARMS = {
    "a-control": ("control", "control"),
    "b-rank": ("rank", "control"),
    "c-bid": ("bid", "control"),
    "d-hybrid": ("hybrid", "control"),
    "e-hybrid-parents": ("hybrid", "adaptive-islands"),
}


def slot(args, index, name, count, offset):
    exploration, parents = ARMS[name]
    base = args.output
    project = base / f"slot-{index}"
    tool = [sys.executable, "-B", str(Path(__file__).with_name("bes_project.py"))]
    report(base, status="starting", slot=index, agent=name)
    try:
        subprocess.run(tool + ["new", str(base), project.name, "--agent", name], check=True)
        cmd = tool + ["train", str(project), "--agent", name,
                      "--python", sys.executable, "--seed", str(args.seed),
                      "--population", str(args.population), "--islands", str(args.islands),
                      "--cpus", str(count), "--cpu-offset", str(offset),
                      "--parent-selection", parents, "--action-exploration", exploration,
                      "--generations", str(args.generations), "--feedback-window", str(args.window),
                      "--parameters", str(base / "params.json"), "--smoke-timeout", "300",
                      *cage_parameters(args.task)]
        subprocess.run(cmd, check=True)
        run = bes.runs(project)[0]
        status = bes.read_json(run / "state.json")["status"]
        if status == "completed":
            for i in range(args.islands):
                log = run / f"island-{i}" / "actions.csv"
                if len(log.read_text().splitlines()) != args.generations + 1:
                    raise ValueError(f"Missing action telemetry in {log}")
        report(base, status=status, slot=index, agent=name, run=run.name)
    except Exception as exc:
        report(base, status="failed", slot=index, agent=name, error=str(exc))
        raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("--task", required=True, choices=["b_line", "meander"])
    parser.add_argument("--generations", type=bes.positive, default=2000)
    parser.add_argument("--islands", type=bes.positive, default=3)
    parser.add_argument("--population", type=bes.positive, default=32)
    parser.add_argument("--episodes", type=bes.positive, default=2)
    parser.add_argument("--window", type=bes.positive, default=8)
    parser.add_argument("--seed", type=int, default=73241)
    parser.add_argument("--arms", nargs="+", choices=tuple(ARMS), default=list(ARMS),
                        help="Start only these arms in a fresh batch, retaining original slot IDs.")
    args = parser.parse_args()
    if len(set(args.arms)) != len(args.arms):
        parser.error("Duplicate arm")
    selected = [(i, name) for i, name in enumerate(ARMS) if name in args.arms]
    arms = {name: ARMS[name] for _, name in selected}
    affinity = sorted(os.sched_getaffinity(0))
    n, rem = divmod(len(affinity), len(arms))
    if n < args.islands:
        parser.error("Require one allowed CPU per island per selected arm")
    args.output = base = args.output.resolve()
    base.mkdir(parents=True, exist_ok=False)
    bes.save_json(base / "params.json", {"online-fitness-episodes": args.episodes})
    bes.save_json(base / "plan.json", dict(vars(args), output=str(base), arms=arms, affinity=affinity))
    view = base / "overview"
    (view / "runs" / "online").mkdir(parents=True)
    (view / "checkpoints").mkdir()
    bes.save_json(view / "project.json", dict(version=1, name=f"BES · {args.task} action temperature",
                   agents={name: {"name": name.upper()} for name in arms}))
    with (base / "compile.log").open("w") as log:
        subprocess.run(["sbcl", "--noinform", "--non-interactive", "--eval", "(require :asdf)",
                        "--eval", "(asdf:load-system :cl-tpg)"], check=True,
                       stdout=log, stderr=subprocess.STDOUT,
                       env=bes.process_environment(Path(sys.executable)))
    stop = threading.Event()
    with ThreadPoolExecutor(len(arms) + 1) as pool:
        watcher = pool.submit(index_runs, base, stop)
        jobs = [pool.submit(slot, args, slot_id, name, n + int(i < rem), n*i + min(i, rem))
                for i, (slot_id, name) in enumerate(selected)]
        try:
            for job in jobs:
                job.result()
        finally:
            stop.set()
            watcher.result()
            index_runs(base, stop)
    report(base, status="batch-ended")


if __name__ == "__main__":
    main()
