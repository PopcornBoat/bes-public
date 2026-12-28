"""Pinned CAGE2 rollout worker for BES empirical pruning."""
import argparse
from collections import Counter
from contextlib import closing
import csv
from hashlib import file_digest, sha256
import importlib.util
import inspect
import json
import os
from pathlib import Path
import random
import statistics
import sys


HORIZONS = (30, 50, 100)
ROLES = {"bline": ("b_line", ":bline-cardiff-global", ":b-line"),
         "meander": ("meander", ":meander-cardiff-global", ":meander")}
REDS = {"bline": "B_lineAgent", "meander": "RedMeanderAgent", "sleep": "SleepAgent"}
PROTOCOLS = {"complete": tuple(REDS), **{role: (role,) for role in ROLES}}
SUPPORT = ("standalone-runtime", "00-post-opening-router", "01-expert-dispatch", "09-full-validation-agent")


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def publish(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    tmp.replace(path)


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def bundle_manifest(bundle):
    config = read(bundle / "policy.json")
    if (config["fixed_opening"] != [51,116,55] or config["decoy_resolution"] != "ranked-decoy-hosts"):
        raise ValueError("Empirical pruning requires the frozen fixed-opening, ranked-host Controller")
    items = config["input_sha256"]
    if set(items) != {"router", *(key for key, _, _ in ROLES.values())}:
        raise ValueError("The bundle must contain the router and both experts")
    for item in items.values():
        name = item["file"]
        if Path(name).name != name or digest(bundle/"inputs"/name) != item["sha256"]:
            raise ValueError(f"Invalid checkpoint filename or SHA-256: {name}")
    if digest(bundle/"code/controller.lisp") != config["controller_sha256"]:
        raise ValueError("The Controller differs from the bundle manifest")
    return config


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f"Incompatible frozen BES implementation; missing unique trace anchor {old!r}")
    return source.replace(old, new)


def make_agent(args, config):
    spec = importlib.util.spec_from_file_location(
        "bes_frozen_empirical", args.bundle/"code/scripts/full_agent_validation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.VENV = Path(sys.prefix)
    versions = [args.bundle/"support"/f"{f}.lisp" for f in SUPPORT]
    if args.coverage:
        text = versions[-1].read_text()
        text = replace_once(text, '(reply "~D ~(~A~) ~A ~A"', '(reply "~D ~(~A~) ~A ~A ~A"')
        text = replace_once(text, "(or route :opening) label label)))))",
                            """(or route :opening) label label
                            (map 'string (lambda (v) (digit-char (truncate v))) input))))))""")
        traced = args.output/"server-coverage.lisp"
        traced.write_text(text)
        versions[-1] = traced
    if args.protocol != "complete":
        label = ROLES[args.protocol][2]
        direct = args.output/"direct-selection.lisp"
        direct.write_text(f"""(in-package :cl-tpg)
(defun post-opening-route (router controller policy-observation)
  (declare (ignore router policy-observation))
  (when (>= (cage2-controller-step controller) +post-opening-router-decision+) {label}))
""")
        versions.append(direct)
    manifest = {"bes_inputs": {role: {"path": str(args.bundle/"inputs"/entry["file"]), **entry}
                              for role,entry in config["input_sha256"].items()},
                "bes_code": {str(path): digest(path) for path in versions}}
    return module.BESAgent(manifest,args.output), module.LABELS


def installed_environment(config):
    from CybORG import CYBORG_VERSION, CybORG
    root = Path(inspect.getfile(CybORG)).resolve().parent
    files = ("Evaluation/evaluation.py","Shared/Scenarios/Scenario2.yaml",
             "Agents/Wrappers/ChallengeWrapper.py","Agents/Wrappers/BlueTableWrapper.py")
    hashes = {k:digest(root/k) for k in files}
    if CYBORG_VERSION != config["version"] or hashes[files[0]] != config["official_script_sha256"]:
        raise ValueError("Installed CybORG or official evaluator does not match the frozen bundle")
    return hashes, root/files[1]


def evaluate(args):
    from CybORG import CybORG
    from CybORG.Agents import B_lineAgent, RedMeanderAgent, SleepAgent
    from CybORG.Agents.Wrappers import ChallengeWrapper

    config = bundle_manifest(args.bundle)
    environment, scenario = installed_environment(config)
    args.output.mkdir(exist_ok=False,parents=True)
    observed, routes, cells = Counter(), Counter(), {}
    active_red = {"bline": B_lineAgent, "meander": RedMeanderAgent, "sleep": SleepAgent}
    agent, labels = make_agent(args,config)
    with closing(agent), (args.output/"episodes.tsv").open("w",newline="") as stream:
        writer = csv.writer(stream,delimiter="\t")
        writer.writerow(("horizon","red","episode","reward","trajectory_sha256"))
        random.seed(args.root)
        for horizon in HORIZONS:
            for key in PROTOCOLS[args.protocol]:
                opponent = active_red[key]
                env = ChallengeWrapper(env=CybORG(str(scenario),"sim",agents={"Red":opponent}), agent_name="Blue")
                obs = env.reset()
                env.get_action_space("Blue")
                scores = []
                for episode in range(args.episodes):
                    returns, trajectory = [], sha256()
                    for step in range(horizon):
                        raw = "".join(str(int(v)) for v in obs)
                        parts = agent.send("obs " + raw).split()
                        action = int(parts[0])
                        obs, reward, _, _ = env.step(action)
                        agent.commit(action)
                        reward = float(reward)
                        returns.append(reward)
                        trajectory.update(f"{step}|{action}|{reward.hex()}|{raw}\n".encode("ascii"))
                        if args.coverage:
                            route, top, input62 = labels[parts[1]], parts[2], parts[4]
                            routes[route] += 1
                            if route in ROLES:
                                if len(input62) != 62 or ":" not in top:
                                    raise ValueError("Incomplete frozen expert inference trace")
                                observed[route,input62,top] += 1
                    agent.end_episode()
                    total = sum(returns)
                    scores.append(total)
                    writer.writerow((horizon,opponent.__name__,episode,total,trajectory.hexdigest()))
                    obs = env.reset()
                    if episode == 0 or (episode+1)%50==0 or episode+1==args.episodes:
                        stream.flush()
                        print(f"{args.protocol} root={args.root} {opponent.__name__} {horizon} "
                              f"{episode+1}/{args.episodes}",flush=True)
                cells[f"{horizon}-{opponent.__name__}"] = {"mean":statistics.mean(scores)}
    if args.coverage:
        with (args.output/"coverage.tsv").open("w",newline="") as stream:
            writer = csv.writer(stream,delimiter="\t")
            writer.writerow(("role","obs62","top1","hits"))
            writer.writerows((*key,count) for key,count in sorted(observed.items()))
    publish(args.output/"results.json",dict(root=args.root,protocol=args.protocol,count_per_cell=args.episodes,
            trace=args.coverage, routes=routes, environment=environment, controller=config["controller_sha256"],
            graphs=config["input_sha256"], cells=cells,total=sum(v["mean"] for v in cells.values()),
            steps=args.episodes*len(PROTOCOLS[args.protocol])*sum(HORIZONS)))
    (args.output/"DONE").write_text("DONE\n")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle",type=Path)
    parser.add_argument("output",type=Path)
    parser.add_argument("root",type=int)
    parser.add_argument("protocol",choices=PROTOCOLS)
    parser.add_argument("episodes",type=int)
    parser.add_argument("--coverage",action="store_true")
    evaluate(parser.parse_args())
