#!/usr/bin/env python3
"""Run BES with the installed CAGE2 evaluator."""
from collections import Counter
import csv
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys
import time

REPO = Path(__file__).resolve().parents[1]
VENV = Path(sys.prefix)
RED = ("B_lineAgent", "RedMeanderAgent", "SleepAgent")
HORIZONS = (30, 50, 100)
SEED = 153
EPISODES = 1000
INPUT_KEYS = ("router", "b_line", "meander")
LABELS = {"b-line": "bline", "bline": "bline", "meander": "meander", "sleep": "sleep", "opening": "opening"}

def read(path):
    return json.loads(path.read_text())

def save(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")

def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()

def table(path):
    with path.open(newline="") as f:
        yield from csv.DictReader(f, delimiter="\t")

def spec(**kwargs):
    raise RuntimeError("Load this worker through the bundle evaluator.")


class BESAgent:
    def __init__(self, protocol, folder, *, allow_shadow=False):
        dependencies = os.environ.get("BES_ASDF_DEPENDENCIES")
        library = f'(:tree "{dependencies}/") ' if dependencies else ""
        env = dict(os.environ, CL_SOURCE_REGISTRY=
                   f'(:source-registry (:directory "{REPO}/") {library}:ignore-inherited-configuration)')
        env["PATH"] = str(VENV / "bin") + os.pathsep + env["PATH"]
        command = ["sbcl", "--dynamic-space-size", "1536", "--noinform", "--non-interactive",
                   "--eval", "(require :asdf)", "--eval", "(asdf:load-system :cl-tpg)"]
        for path in protocol["bes_code"]:
            command.extend(("--load", path))
        args = " ".join(json.dumps(protocol["bes_inputs"][key]["path"]) for key in INPUT_KEYS)
        if allow_shadow or protocol.get("manual_patch"):
            raise ValueError("Graph-only validation accepts no policy overrides")
        command.extend(("--eval", f"(cl-tpg::full-validation-agent-server {args})"))
        self.log = (folder / "bes-agent.log").open("w")
        self.process = subprocess.Popen(command, text=True, bufsize=1, cwd=REPO,
                                        env=env, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE, stderr=self.log)
        try:
            assert self.receive() == "ready"
            self.end_episode()
        except BaseException:
            self.close()
            raise

    def receive(self):
        for line in self.process.stdout:
            if line.startswith("AGENT "):
                return line[6:].strip()
            self.log.write(line)
            self.log.flush()
        raise RuntimeError(f"BES agent exited with code {self.process.poll()}. See {self.log.name}")

    def send(self, line):
        self.process.stdin.write(line + "\n")
        self.process.stdin.flush()
        return self.receive()

    def get_action(self, obs, action_space):
        concrete, route, top, effective = self.send("obs " + "".join(str(int(x)) for x in obs)).split()
        self.info = LABELS[route], top, effective
        return int(concrete)

    def commit(self, action):
        assert self.send(f"commit {action}") == "ok"

    def end_episode(self):
        assert self.send("reset") == "ok"

    def close(self):
        if self.process.poll() is None:
            try:
                self.process.stdin.write("quit\n")
                self.process.stdin.flush()
                self.process.wait(timeout=8)
            except (BrokenPipeError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait()
        self.log.close()

def materialize(protocol, arm, count, folder):
    script = Path(protocol["official_source"]).read_text()
    def replace(old, new):
        nonlocal script
        assert script.count(old) == 1, old
        script = script.replace(old, new)
    replace("MAX_EPS = 100", f"MAX_EPS = {count}")
    replace("commit_hash = get_git_revision_hash()", f"commit_hash = {protocol['cyborg_commit']!r}")
    replace("name = input('Name: ')", 'name = "Local evaluation"')
    replace('team = input("Team: ")', f"team = {arm!r}")
    replace('name_of_agent = input("Name of technique: ")', f"name_of_agent = {arm!r}")
    replace("from CybORG.Agents.SimpleAgents.BlueLoadAgent import BlueLoadAgent\n", "")
    replace("agent = BlueLoadAgent()", "agent = injected_agent")
    line = next(x for x in script.splitlines() if x.strip().startswith("file_name = "))
    replace(line, f"    file_name = {str(folder / 'official-evaluation.txt')!r}")
    seed_root = protocol["seed_root"]
    replace("    for num_steps in [30, 50, 100]:",
            f"    import random\n    random.seed({seed_root})\n    for num_steps in [30, 50, 100]:")
    replace("                    r.append(rew)",
            "                    r.append(rew)\n"
            "                    record_action(num_steps, red_agent.__name__, i, j, action, rew)")
    replace("                total_reward.append(sum(r))",
            "                total_reward.append(sum(r))\n"
            "                record_episode(num_steps, red_agent.__name__, i, total_reward[-1])")
    path = folder / "evaluation.py"
    path.write_text(script)
    return path

def worker(arm, folder, count, *, seed_root=SEED):
    import runpy
    from contextlib import ExitStack
    if arm != "bes" or count < 1:
        raise ValueError("Expected BES and a positive episode count")
    protocol = spec(seed_root=seed_root)
    folder.mkdir(parents=True, exist_ok=False)
    save(folder / "manifest.json", protocol)
    display_name = arm
    path = materialize(protocol, display_name, count, folder)
    start = time.monotonic()
    with ExitStack() as stack:
        agent = BESAgent(protocol, folder)
        stack.callback(agent.close)
        trace = stack.enter_context((folder/"actions.tsv").open("w", newline=""))
        episodes = stack.enter_context((folder/"episodes.tsv").open("w", newline=""))
        tw, ew = (csv.writer(f, delimiter="\t") for f in (trace, episodes))
        tw.writerow(("horizon","red","episode","step","concrete","reward","route","native_top1","effective_top1"))
        ew.writerow(("horizon","red","episode","reward"))
        def record_action(h, red, i, step, action, reward):
            action = int(action)
            route, top, effective = agent.info
            agent.commit(action)
            if step < 3:
                assert action == (51,116,55)[step] and route == "opening"
            tw.writerow((h, red, i, step, action, reward, route, top, effective))
        def record_episode(h, red, i, score):
            ew.writerow((h,red,i,score))
            if i == 0 or (i+1) % 50 == 0 or i+1 == count:
                trace.flush()
                episodes.flush()
                print(f"PROGRESS {display_name} {red} {h} steps {i+1}/{count} episodes", flush=True)
        runpy.run_path(str(path),run_name="__main__",init_globals=dict(
                injected_agent=agent,record_action=record_action,record_episode=record_episode))
    result = summarize(folder, count)
    result["elapsed_seconds"] = time.monotonic()-start
    save(folder/"results.json",result)
    (folder/"DONE").write_text("DONE\n")
    print(f"DONE {display_name} total={result['total']:.6f} actions={result['steps']}",flush=True)

def summarize(folder, count):
    from itertools import product
    scores = {}
    for row in table(folder/"episodes.tsv"):
        key = (int(row["horizon"]), row["red"], int(row["episode"]))
        assert key not in scores
        scores[key] = float(row["reward"])
    assert set(scores) == set(product(HORIZONS, RED, range(count)))
    actual, routes, counts, trace_scores, idx = (Counter() for _ in range(5))
    for row in table(folder/"actions.tsv"):
        key = (int(row["horizon"]),row["red"],int(row["episode"]))
        step = int(row["step"])
        assert key in scores and step == idx[key] and step < key[0]
        idx[key] += 1
        trace_scores[key] += float(row["reward"])
        if step < 3:
            continue
        group = key[:2]
        actual[group, int(row["concrete"])] += 1
        if step == 3:
            routes[group, row["route"]] += 1
        for kind in ("native_top1","effective_top1"):
            if row[kind] != "-":
                counts[group, kind, row[kind]] += 1
    assert all(idx[k] == k[0] and math.isclose(s,trace_scores[k],abs_tol=1e-8) for k,s in scores.items())
    cells = {}
    for h,r in product(HORIZONS,RED):
        values = [scores[h,r,i] for i in range(count)]
        tail_size = max(1,math.ceil(.1*count))
        cells[f"{h}-{r}"] = dict(mean=statistics.mean(values),
            std=statistics.stdev(values) if count > 1 else 0.0,worst=min(values),
            cvar10=statistics.mean(sorted(values)[:tail_size]),below_minus100=sum(x < -100 for x in values),
            episodes=count,post_opening_steps=(h-3)*count,
            concrete_counts={str(a):n for ((hh,rr),a),n in actual.items() if (hh,rr)==(h,r)},
            routes={route:n for ((hh,rr),route),n in routes.items() if (hh,rr)==(h,r)},
            top1={kind:{a:n for ((hh,rr),k,a),n in counts.items() if (hh,rr,k)==(h,r,kind)}
                  for kind in ("native_top1","effective_top1")})
    return dict(cells=cells,total=sum(c["mean"] for c in cells.values()),steps=sum(idx.values()))
