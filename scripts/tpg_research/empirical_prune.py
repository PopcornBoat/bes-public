"""Sample, empirically prune and validate a frozen BES policy using three protocols."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import csv
import fcntl
import gzip
import hashlib
import json
from pathlib import Path
import random
import re
import shutil
import statistics
import subprocess
import sys
import time
import os


from empirical_prune_worker import (HORIZONS, PROTOCOLS, REDS, ROLES, SUPPORT,
                                    bundle_manifest, digest, publish as atomic, read, replace_once)

HERE = Path(__file__).resolve().parent
SMOKE_EPISODES_PER_CELL = 2

def sample_seeds(random_seed, n, excluded):
    rng = random.Random(random_seed)
    result, seen = [], set(excluded)
    while len(result) < n:
        candidate = rng.randrange(1, 2**31)
        if candidate not in seen:
            seen.add(candidate)
            result.append(candidate)
    return result


def interaction_budget(args):
    return dict(discovery_transitions=(args.roots*args.discovery_episodes + args.validation_episodes)*900,
                additional_validation_transitions=(2*args.holdout_roots+1)*args.validation_episodes*540,
                smoke_transitions=SMOKE_EPISODES_PER_CELL*(3*540+2*180))


def plan(args):
    forbid = set(args.exclude_root)
    discovery = sample_seeds(args.rng_root, args.roots, {args.official_root})
    holdout = sample_seeds(args.holdout_rng_root, args.holdout_roots,
                           {*forbid, *discovery, args.official_root})
    return dict(rng_root=args.rng_root, holdout_rng_root=args.holdout_rng_root,
                official_root=args.official_root, discovery_roots=discovery, holdout_roots=holdout,
                discovery_episodes=args.discovery_episodes, validation_episodes=args.validation_episodes,
                **interaction_budget(args),
                protocol_horizons=HORIZONS, protocols=PROTOCOLS)


def run_worker(args, root, protocol, count, bundle, folder, coverage=False):
    expected_graphs = {k: v["sha256"] for k, v in read(bundle / "policy.json")["input_sha256"].items()}
    log = folder.with_suffix(".log")
    folder.parent.mkdir(parents=True, exist_ok=True)
    command = [sys.executable, "-Bu", str(HERE/"empirical_prune_worker.py"),
               str(bundle), str(folder), str(root), protocol, str(count)]
    if coverage:
        command.append("--coverage")
    env = {**os.environ, "BES_ASDF_DEPENDENCIES": str(args.deps).rstrip("/"),
           "PYTHONHASHSEED": "0", "OMP_NUM_THREADS": "1",
           "OPENBLAS_NUM_THREADS": "1", "MKL_NUM_THREADS": "1"}
    for attempt in (1, 2):
        if (folder / "DONE").is_file():
            break
        if folder.exists():
            folder.rename(folder.with_name(f"{folder.name}.interrupted-{time.time_ns()}"))
        with log.open("a") as stream:
            result = subprocess.run(command, stdout=stream, stderr=subprocess.STDOUT, env=env)
        if result.returncode == 0:
            break
        if attempt == 2:
            result.check_returncode()
        print(f"RETRY root={root} protocol={protocol} log={log}", flush=True)
    assert (folder / "DONE").is_file()
    result = read(folder / "results.json")
    expected_cells = {f"{h}-{red}" for h in HORIZONS for red in (REDS[r] for r in PROTOCOLS[protocol])}
    assert result["root"] == root and result["count_per_cell"] == count and set(result["cells"]) == expected_cells
    assert result["steps"] == count * len(PROTOCOLS[protocol]) * sum(HORIZONS)
    assert result["trace"] == coverage and result["protocol"] == protocol
    assert result["controller"] == read(bundle / "policy.json")["controller_sha256"]
    assert {k:v["sha256"] for k,v in result["graphs"].items()} == expected_graphs
    if coverage:
        assert (folder / "coverage.tsv").is_file()
    assert result["environment"] == args.environment
    return result


def make_path_tracer(bundle, dest):
    text = (bundle/"code/team.lisp").read_text()
    begin = text.index("(defun execute-team-semantic-ranked")
    end = text.index("(defun execute-team-on-dataset", begin)
    source = text[begin:end]
    edits = (
        ("(record-terminal (entry)", "(record-terminal (entry path)"),
        ("(push semantic results)", "(push path *empirical-paths*)\n               (push semantic results)"),
        ("(traverse (current visited depth preferred-path-p)",
         "(traverse (current visited depth preferred-path-p selected)"),
        ("(record-terminal entry)", "(record-terminal entry (reverse (cons learner selected)))"),
        ("(zerop local-rank))))))))))",
         "(zerop local-rank))\n                                       (cons learner selected)))))))))"),
        ("(traverse team nil 0 t)", "(traverse team nil 0 t nil)"),
    )
    for old, new in edits:
        source = replace_once(source,old,new)
    dest.write_text("(in-package :cl-tpg)\n(defvar *empirical-paths* nil)\n"+source)
    return dest


def native(args, role, checkpoint, inputs, target, log):
    profile = ROLES[role][1]
    cmd = ["sbcl","--dynamic-space-size","1536","--noinform","--non-interactive",
           "--eval","(require :asdf)","--eval","(asdf:load-system :cl-tpg)"]
    support = [args.bundle/"support"/f"{name}.lisp" for name in SUPPORT]
    for path in (*support,args.ranker,HERE/"empirical-prune.lisp"):
        cmd += ["--load",str(path)]
    paths = [json.dumps(str(p),ensure_ascii=False) for p in (checkpoint,inputs,target)]
    expression = f"(cl-tpg::empirical-prune-coverage {paths[0]} {profile} {paths[1]} {paths[2]})"
    code = json.dumps(str(args.bundle/"code") + "/",ensure_ascii=False)
    deps = json.dumps(str(args.deps).rstrip("/")+"/",ensure_ascii=False)
    env = {**os.environ,"CL_SOURCE_REGISTRY":
           f"(:source-registry (:directory {code}) (:tree {deps}) :ignore-inherited-configuration)"}
    with log.open("w") as stdout,log.with_suffix(".stderr.log").open("w") as stderr:
        result = subprocess.run(cmd+["--eval",expression],env=env,stdout=stdout,stderr=stderr)
    if result.returncode:
        raise RuntimeError(f"Native {role} pruning failed. See {log.with_suffix('.stderr.log')}")


def merge_protocol_coverage(jobs):
    observations = {role: defaultdict(Counter) for role in ROLES}
    for root, protocol, count, folder in jobs:
        hits = Counter()
        with (folder / "coverage.tsv").open(newline="") as stream:
            for row in csv.DictReader(stream, delimiter="\t"):
                role, obs, action, n = (row[k] for k in ("role","obs62","top1","hits"))
                assert role in ROLES and re.fullmatch(r"[01]{52}[012]{10}", obs)
                assert re.fullmatch(r"\d+:[0-3]", action) and int(n) > 0
                observations[role][obs][protocol, root, action] += int(n)
                hits[role] += int(n)
        route_counts = read(folder / "results.json")["routes"]
        assert sum(route_counts.values()) == count * sum(HORIZONS) * len(PROTOCOLS[protocol])
        assert hits == Counter({r:route_counts[r] for r in ROLES if route_counts.get(r,0)})
        if protocol != "complete":
            assert hits == {protocol:count*sum(h-3 for h in HORIZONS)}
    return observations


def prune_role(args, role, observed, policy, folder, candidate):
    folder.mkdir(parents=True, exist_ok=True)
    key, _, _ = ROLES[role]
    source = args.bundle / "inputs" / policy["input_sha256"][key]["file"]
    assert digest(source) == policy["input_sha256"][key]["sha256"]
    cases = folder / "input62.txt"
    cases.write_text("".join(obs + "\n" for obs in sorted(observed)))
    filename = source.stem + "-coverage-pruned.lisp"
    target = candidate / "inputs" / filename
    original_log = folder/"rank-paths.log"
    native(args,role,source,cases,target,original_log)
    paths = defaultdict(list)
    by_protocol = defaultdict(set)
    for row in original_log.read_text().splitlines():
        if row.startswith("TRACE "):
            _, obs, rank, action, path = row.split()
            assert obs in observed and int(rank) == len(paths[obs]) + 1
            if rank == "1":
                assert {action} == {pair[2] for pair in observed[obs]}
            nodes = path.split(";")
            paths[obs].append(action)
            for protocol, _, _ in observed[obs]:
                by_protocol[protocol].update(nodes)
    assert paths.keys() == observed.keys() and all(0 < len(v) <= 8 for v in paths.values())
    keep = set().union(*by_protocol.values())
    keep_file = folder / "kept-learners.txt"
    keep_file.write_text("".join(item + "\n" for item in sorted(keep)))
    native_lines = original_log.read_text().splitlines()
    mark, *counts = next(line for line in native_lines if line.startswith("EMPIRICAL-PRUNE ")).split()
    team0, slot0, instr0, team1, slot1, instr1 = map(int, counts)
    assert {line.split()[1] for line in native_lines if line.startswith("KEEP ")} == keep
    assert slot1 == len(keep) and digest(source) == policy["input_sha256"][key]["sha256"]
    assert f"RANKING-PARITY {len(observed)}" in native_lines
    with (folder / "coverage-provenance.tsv").open("w", newline="") as stream:
        tsv = csv.writer(stream, delimiter="\t")
        tsv.writerow(("obs62", "protocol", "root", "native_top1", "hits"))
        tsv.writerows((obs, *row, n) for obs, counts in sorted(observed.items()) for row, n in sorted(counts.items()))
    complexity = {"Teams": [team0, team1], "Learners": [slot0, slot1], "Graph arcs": [slot0*2, slot1*2],
                  "Instructions": [instr0, instr1], "Serialized bytes": [source.stat().st_size, target.stat().st_size]}
    data = dict(distinct_obs62=len(observed), ordered_top8_mismatches=0,
                covered_learners_by_protocol={k:len(v) for k,v in sorted(by_protocol.items())},
                only_by_protocol={k:len(v-set().union(*(w for r,w in by_protocol.items() if r!=k)))
                                  for k,v in sorted(by_protocol.items())},
                expert_steps_by_protocol={k: sum(n for t in observed.values() for (p,_,_),n in t.items() if p==k)
                                          for k in by_protocol},
                complexity=complexity, original_sha256=digest(source), pruned_sha256=digest(target), file=filename)
    atomic(folder / "summary.json", data)
    print(f"PRUNED {role} teams={team0}->{team1} learners={slot0}->{slot1} "
          f"ordered_top8_exact={len(observed)} distinct_inputs", flush=True)
    return key, data


def episode_table(path):
    with path.open(newline="") as stream:
        rows = {}
        for row in csv.DictReader(stream, delimiter="\t"):
            key = (int(row["horizon"]), row["red"], int(row["episode"]))
            assert key not in rows
            rows[key] = float(row["reward"]), row["trajectory_sha256"]
    return rows


def pair(root, original, pruned, destination, count):
    before, after = (episode_table(job / "episodes.tsv") for job in (original, pruned))
    assert before.keys() == after.keys() == {(h, red, ep) for h in HORIZONS
        for red in (REDS[r] for r in PROTOCOLS["complete"]) for ep in range(count)}
    old, new = read(original / "results.json"), read(pruned / "results.json")
    assert old["environment"] == new["environment"]
    cells = defaultdict(lambda:[[], []])
    score_changed = trajectory_changed = 0
    with gzip.open(destination, "wt", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        for key, (x, x_hash) in before.items():
            y, y_hash = after[key]
            cells[key[:2]][0].append(x)
            cells[key[:2]][1].append(y)
            score_changed += x != y
            trajectory_changed += x_hash != y_hash
            writer.writerow((root, *key, x, y, int(x_hash == y_hash)))
    records = [dict(root=root, agent=arm, horizon=h, red=red, score=statistics.mean(s))
               for (h,red), values in cells.items() for arm,s in zip(("original","pruned"),values)]
    for row in records:
        ref = old if row["agent"] == "original" else new
        assert row["score"] == ref["cells"][f'{row["horizon"]}-{row["red"]}']["mean"]
    tails = {}
    for red in (REDS["bline"], REDS["meander"]):
        baseline, candidate = cells[100,red]
        tail_size = (len(baseline)+9)//10
        tails[red] = {arm: dict(worst=min(scores),
                               worst_10pct_mean=statistics.mean(sorted(scores)[:tail_size]),
                               below_minus_100=sum(score < -100 for score in scores))
                      for arm,scores in zip(("original","pruned"),(baseline,candidate))}
        tails[red]["new_below_minus_100"] = sum(x >= -100 > y for x,y in zip(baseline,candidate))
        tails[red]["avoided_below_minus_100"] = sum(y >= -100 > x for x,y in zip(baseline,candidate))
    return dict(root=root, episodes=len(before), transitions=new["steps"], score_changes=score_changed,
                trajectory_changes=trajectory_changed, cells=records, original_total=old["total"],
                pruned_total=new["total"], tails_100step=tails)


def execute(args):
    original = args.bundle
    proposed = plan(args)
    from empirical_prune_worker import installed_environment
    args.environment, _ = installed_environment(bundle_manifest(original))
    identity = {**proposed,"bundle":str(original),"policy_sha256":digest(original/"policy.json"),
                "environment":args.environment,
                "implementation":{p.name:digest(p) for p in (Path(__file__),HERE/"empirical-prune.lisp",
                                                              HERE/"empirical_prune_worker.py")},
                "core_and_runtime":{str(p.relative_to(original)):digest(p)
                    for p in sorted(original.rglob("*")) if p.is_file() and p.suffix in {".py",".lisp",".asd"}}}
    plan_file = args.out / "manifest.json"
    if plan_file.exists() and read(plan_file) != json.loads(json.dumps(identity)):
        raise ValueError("This output belongs to a different bundle, runtime or seed plan")
    atomic(plan_file, identity)
    args.ranker = make_path_tracer(original,args.out/"ranker-coverage.lisp")
    expected_root = proposed["official_root"]
    count = proposed["validation_episodes"]
    print(f"PLAN root_rng={args.rng_root} random_roots={args.roots} official_root={expected_root} "
          f"discovery_steps={proposed['discovery_transitions']} "
          f"validation_steps={proposed['additional_validation_transitions']} workers={args.workers}", flush=True)

    count_smoke = SMOKE_EPISODES_PER_CELL
    baseline = args.out/"smoke/original"
    traced = args.out/"smoke/coverage"
    run_worker(args,expected_root,"complete",count_smoke,original,baseline)
    run_worker(args,expected_root,"complete",count_smoke,original,traced,True)
    assert episode_table(baseline/"episodes.tsv") == episode_table(traced/"episodes.tsv")
    for role in ROLES:
        run_worker(args,expected_root,role,count_smoke,original,args.out/"smoke"/role,True)
    print("SMOKE PASS complete coverage parity and both expert protocols",flush=True)
    jobs = [(root,protocol, count if root==expected_root else args.discovery_episodes,
             args.out / "discovery" / protocol / str(root))
            for root in [expected_root, *proposed["discovery_roots"]] for protocol in PROTOCOLS]
    seen = Counter()
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_worker,args,root,protocol,eps,original,folder,True):(root,protocol)
                   for root,protocol,eps,folder in jobs}
        for future in as_completed(futures):
            future.result()
            root, protocol = futures[future]
            seen[protocol] += 1
            n_done = seen.total()
            atomic(args.out / "status.json", dict(phase="coverage",finished=n_done,total=len(jobs),by_protocol=seen))
            if n_done % 5 == 0 or root == expected_root or n_done == len(jobs):
                print(f"COVERAGE {n_done}/{len(jobs)} latest={protocol}/{root} {dict(seen)}", flush=True)
    atomic(args.out / "status.json", dict(phase="pruning"))
    policy = read(original / "policy.json")
    staged = args.out / "pruned-bundle.staged"
    candidate = args.out / "pruned-bundle"
    archive = args.out / "report-data"
    archive.mkdir(exist_ok=True)
    if not candidate.exists():
        if staged.exists():
            staged.rename(staged.with_name(f"{staged.name}.interrupted-{time.time_ns()}"))
        shutil.copytree(original, staged)
        observed = merge_protocol_coverage(jobs)
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(prune_role,args,role,observed[role],policy,archive/role,staged) for role in ROLES]
            for future in as_completed(futures):
                key, record = future.result()
                policy["input_sha256"][key] = {"file":record["file"],"sha256":record["pruned_sha256"]}
                # The original copies stay in the input bundle only.
                (staged / "inputs" / read(original/"policy.json")["input_sha256"][key]["file"]).unlink()
        atomic(staged / "policy.json", policy)
        staged.rename(candidate)
    digest_pruned = {key: read(archive / role / "summary.json") for role,(key,_,_) in ROLES.items()}
    atomic(archive / "plan.json", proposed)
    atomic(archive / "complexity.json", digest_pruned)
    (args.out / "PRUNED").write_text("DONE\n")
    assert {k:v for k,v in read(candidate / "policy.json").items() if k != "input_sha256"} == {
        k:v for k,v in read(original/"policy.json").items() if k != "input_sha256"}
    run_worker(args,expected_root,"complete",count_smoke,candidate,args.out/"smoke/pruned")
    paired = {}
    scheduled = [(expected_root, "pruned")]
    for seed in proposed["holdout_roots"]:
        scheduled.extend(((seed, "original"), (seed, "pruned")))
    validation = args.out / "validation"
    validation.mkdir(exist_ok=True)
    folders = {expected_root: {"original": args.out / "discovery/complete" / str(expected_root)}}
    for root, arm in scheduled:
        folders.setdefault(root,{})[arm] = validation / arm / str(root)
    available = {expected_root: {"original"}}
    n_done = 0
    atomic(args.out/"status.json",dict(phase="validation",finished=0,total=len(scheduled),paired=[]))
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(run_worker,args,r,"complete",count,
                   candidate if arm=="pruned" else original,folders[r][arm]): (r,arm) for r,arm in scheduled}
        for future in as_completed(futures):
            future.result()
            r, arm = futures[future]
            n_done += 1
            available.setdefault(r,set()).add(arm)
            if available[r] == {"original","pruned"}:
                data = pair(r, folders[r]["original"], folders[r]["pruned"], validation / f"paired-{r}.tsv.gz", count)
                paired[r] = data
                atomic(validation / f"paired-{r}.json", data)
                print(f"PAIRED root={r} original={data['original_total']:.4f} pruned={data['pruned_total']:.4f} "
                      f"reward_changes={data['score_changes']} trajectory_changes={data['trajectory_changes']}", flush=True)
            atomic(args.out / "status.json", dict(phase="validation", finished=n_done, total=len(scheduled),
                                                  paired=list(paired)))
            print(f"VALIDATION {n_done}/{len(scheduled)} latest={arm}/{r}", flush=True)

    roots = [expected_root, *proposed["holdout_roots"]]
    assert paired.keys() == set(roots)
    with (archive / "root-cells.csv").open("w", newline="") as stream:
        writer = csv.DictWriter(stream,fieldnames=list(paired[expected_root]["cells"][0]))
        writer.writeheader()
        writer.writerows(cell for r in roots for cell in paired[r]["cells"])
    with gzip.open(archive / "paired-episodes.tsv.gz","wt",newline="") as stream:
        stream.write("root\thorizon\tred\tepisode\toriginal\tpruned\ttrajectory_match\n")
        for r in roots:
            with gzip.open(validation / f"paired-{r}.tsv.gz","rt") as data:
                shutil.copyfileobj(data,stream)
    holdout_deltas = [paired[r]["pruned_total"]-paired[r]["original_total"] for r in roots[1:]]
    holdout_summary = dict(mean_delta=statistics.mean(holdout_deltas),
                           improved=sum(d > 0 for d in holdout_deltas),
                           tied=sum(d == 0 for d in holdout_deltas),
                           declined=sum(d < 0 for d in holdout_deltas))
    atomic(archive / "summary.json",dict(plan=proposed, complexity=digest_pruned,
                                        holdout_summary=holdout_summary,
                                        paired_roots=[{k:v for k,v in paired[r].items() if k!="cells"} for r in roots]))
    print(f"HOLDOUT roots={len(holdout_deltas)} mean_delta={holdout_summary['mean_delta']:+.4f} "
          f"improved/tied/declined={holdout_summary['improved']}/{holdout_summary['tied']}/"
          f"{holdout_summary['declined']}", flush=True)
    atomic(args.out / "status.json",dict(phase="done",total=len(scheduled),paired=roots))
    (args.out / "DONE").write_text("DONE\n")
    print("DONE discovery, pruning and fresh validation", flush=True)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--bundle",type=Path,required=True,help="Frozen bundle containing policy.json")
    p.add_argument("--output",dest="out",type=Path,required=True)
    p.add_argument("--deps",type=Path,default=Path(os.environ.get("BES_ASDF_DEPENDENCIES",Path.home()/"quicklisp")))
    p.add_argument("--exclude-root",type=int,action="append",default=[],help="Previously used root to exclude from holdouts")
    p.add_argument("--rng-root",type=int,default=42)
    p.add_argument("--official-root",type=int,default=153)
    p.add_argument("--roots",type=int,default=100)
    p.add_argument("--discovery-episodes",type=int,default=16)
    p.add_argument("--validation-episodes",type=int,default=1000)
    p.add_argument("--holdout-rng-root",type=int,default=4242)
    p.add_argument("--holdout-roots",type=int,default=20)
    p.add_argument("--workers",type=int,default=4)
    p.add_argument("--max-transitions",type=int,help="Reject a plan above this interaction budget")
    p.add_argument("--plan-only",action="store_true")
    a = p.parse_args()
    if any(n < 1 for n in (a.roots,a.holdout_roots,a.workers)) or min(a.discovery_episodes,a.validation_episodes) < 2:
        p.error("Both episode counts must be at least two, and root and worker counts must be positive")
    bound = sum(interaction_budget(a).values())
    if a.max_transitions is not None and bound > a.max_transitions:
        p.error(f"Planned {bound:,} transitions exceed --max-transitions")
    a.bundle, a.out, a.deps = a.bundle.resolve(), a.out.resolve(), a.deps.resolve()
    if a.out == a.bundle or a.out.is_relative_to(a.bundle) or a.bundle.is_relative_to(a.out):
        p.error("The output and frozen bundle must be separate directories")
    if not all(0 <= v < 2**31 for v in (a.official_root,a.rng_root,a.holdout_rng_root,*a.exclude_root)):
        p.error("Seed roots must be integers between 0 and 2147483647")
    if a.plan_only:
        print(json.dumps(plan(a),indent=2))
        return
    if not a.deps.is_dir():
        p.error(f"Missing ASDF dependency tree: {a.deps}")
    a.out.mkdir(parents=True,exist_ok=True)
    if not (a.out/"manifest.json").is_file() and any(p.name != ".lock" for p in a.out.iterdir()):
        p.error("Choose an empty output directory or resume an existing empirical prune run")
    with (a.out/".lock").open("a") as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        execute(a)


if __name__ == "__main__":
    main()
