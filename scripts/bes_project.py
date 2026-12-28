"""Create and run a multi-stage BES project on the execution host."""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from collections import deque
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
WORKER = REPO / "scripts/bes-project-worker.lisp"
STAGES = ("offline", "dagger", "online", "extreme", "prune")
DEFAULTS = {
    "population-size": 160, "init-num-learners": 3, "max-num-learners": 32,
    "init-program-size": 100, "max-program-size": 256, "p-add": 0.2,
    "p-del": 0.1, "p-mut": 0.5, "p-act": 0.2, "p-swap": 0.1, "gap": 0.5,
    "p-add-instr": 0.9, "p-del-instr": 0.5, "p-swap-instrs": 1.0,
    "p-mut-constant": 0.5, "p-mut-constant-sign": 0.1,
    "migration-interval": 50, "batch-size": 1000, "online-fitness-episodes": 1,
}


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def save_text(path, content):
    temporary = path.with_name(f".{path.name}.{secrets.token_hex(4)}")
    try:
        temporary.write_text(content, encoding="utf8")
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def save_json(path, contents):
    save_text(path, json.dumps(contents, indent=2) + "\n")


def read_json(path):
    return json.loads(path.read_text(encoding="utf8"))


def slug(name):
    value = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-")
    if not value:
        raise ValueError(f"Name must contain letters or digits: {name!r}")
    return value[:64].rstrip("-")


def project_data(project):
    data = read_json(project / "project.json")
    if data["version"] != 1:
        raise ValueError("Unsupported BES project format")
    return data


@contextmanager
def project_lock(project, filename):
    with (project / filename).open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("Project already has an active operation for this lock") from exc
        yield


def add_agent(project, data, name):
    identifier = slug(name)
    if identifier in data["agents"]:
        raise ValueError(f"Agent ID is already registered: {identifier}")
    data["agents"][identifier] = {"name": name, "prefix": identifier, "archived": False}
    for folder in ("checkpoints", "datasets"):
        (project / folder / identifier).mkdir(parents=True, exist_ok=True)


def create(args):
    name = args.name.strip()
    if not name or name in (".", "..") or Path(name).name != name:
        raise ValueError("Project name must be a single directory name")
    ids = [slug(name) for name in args.agent]
    if len(ids) != len(set(ids)):
        raise ValueError("Agent names must have distinct file-name prefixes")
    project = args.root.expanduser().resolve() / name
    try:
        project.mkdir(parents=True)
    except FileExistsError:
        if (project / "project.json").is_file():
            raise ValueError(f"BES project already exists at {project}. Use Open existing project.") from None
        raise
    data = {"version": 1, "name": name, "created_at": now(), "agents": {}}
    for name in args.agent:
        add_agent(project, data, name)
    for folder in ("metrics", "runs"):
        (project / folder).mkdir()
    save_json(project / "project.json", data)
    save_json(project / "progress.json", {})
    print(project)


def edit_agent(args):
    with project_lock(args.project, ".project.lock"):
        data = project_data(args.project)
        if args.operation == "add":
            if not args.name:
                raise ValueError("Provide the new agent name")
            add_agent(args.project, data, args.name)
        else:
            agent = data["agents"].get(args.agent)
            if agent is None:
                raise ValueError(f"Unknown agent: {args.agent}")
            if args.operation == "rename":
                if not args.name:
                    raise ValueError("Provide the new agent name")
                prefix = slug(args.name)
                if any(key != args.agent and entry["prefix"] == prefix
                       for key, entry in data["agents"].items()):
                    raise ValueError(f"Prefix is already registered: {prefix}")
                agent.update(name=args.name, prefix=prefix)
            else:
                agent["archived"] = args.operation == "archive"
        save_json(args.project / "project.json", data)


def cpu_plan(cpu_count=None, islands=1):
    available = sorted(os.sched_getaffinity(0))
    quota_candidates = [len(available)]
    # Docker/WSL normally use cgroup v2; also check effective ancestor limits.
    cgroups = Path("/proc/self/cgroup").read_text().splitlines()
    entry = next((line[3:] for line in cgroups if line.startswith("0::")), "/")
    root = Path("/sys/fs/cgroup")
    leaf = root / entry.lstrip("/")
    if not leaf.is_dir():
        leaf = root
    for group in [leaf, *leaf.parents]:
        quota = group / "cpu.max"
        if quota.is_file():
            limit, period = quota.read_text().split()
            if limit != "max":
                quota_candidates.append(int(limit) // int(period))
        if group == root:
            break
    v1 = next((line.split(":", 2)[2] for line in cgroups
               if "cpu" in line.split(":", 2)[1].split(",")), None)
    if v1 is not None:
        for controller in ("cpu", "cpu,cpuacct"):
            base = root / controller
            leaf = base / v1.lstrip("/")
            for group in [leaf, *leaf.parents]:
                quota, period = group / "cpu.cfs_quota_us", group / "cpu.cfs_period_us"
                if quota.is_file() and period.is_file():
                    limit = int(quota.read_text())
                    if limit >= 0:
                        quota_candidates.append(limit // int(period.read_text()))
                if group == base:
                    break
    effective = min(quota_candidates)
    maximum = max(0, effective - 2)
    default = min(maximum, max(1, effective // 2))
    budget = default if cpu_count is None else cpu_count
    result = {"logical_cpus": effective, "default": default, "maximum": maximum,
              "budget": budget, "islands": []}
    if cpu_count is None and not default:
        return result
    if not 1 <= islands <= budget <= maximum:
        raise ValueError(f"Choose 1 <= islands <= CPUs <= {maximum}; "
                         f"execution host exposes {effective} effective CPUs")
    per, extra = divmod(budget, islands)
    start = 0
    for index in range(islands):
        count = per + (index < extra)
        result["islands"].append(available[start:start + count])
        start += count
    return result


def lisp_string(value):
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def lisp_value(value):
    if value is None:
        return "nil"
    if isinstance(value, bool):
        return "t" if value else "nil"
    if isinstance(value, (str, Path)):
        return lisp_string(value)
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float) and 0 <= value <= 1:
        return format(value, ".17e").replace("e", "d")
    raise ValueError(f"Unsupported numeric configuration value {value!r}")


def form(values, keywords=()):
    return "(" + " ".join(f":{key} " + (f":{value}" if key in keywords
                                         else lisp_value(value))
                          for key, value in values.items()) + ")\n"


def environment(args):
    if args.backend == "lisp":
        raise ValueError("Lisp environments are reserved for a future backend")
    if args.obs < 1 or args.actions < 1:
        raise ValueError("Observation and action sizes must be positive integers")
    if args.stage == "offline":
        if not args.dataset or not args.dataset.is_file():
            raise ValueError("Offline requires an existing dataset file")
        return "offline", None, None
    if not args.environment or not args.python:
        raise ValueError("Select the Python interpreter and environment ID before training")
    # Keep the venv symlink path, since Python uses it to discover pyvenv.cfg.
    interpreter = args.python.expanduser().absolute()
    if not interpreter.is_file() or not os.access(interpreter, os.X_OK):
        raise ValueError(f"Python interpreter is missing or not executable: {interpreter}")
    if args.backend == "custom":
        if not args.module or not all(part.isidentifier() for part in args.module.split(".")):
            raise ValueError("Custom environments require an importable Python module name")
    elif args.module or ":" in args.environment:
        raise ValueError("Use Custom Bridge to import an environment registration module")
    cage2 = "Cage2" in args.environment
    if args.stage == "dagger" and not cage2:
        raise ValueError("The maintained DAgger stage requires a CAGE2 teacher profile")
    if cage2 and (args.obs, args.actions) != (62, 36):
        raise ValueError("The maintained CAGE2 profile requires 62 TPG inputs and 36 actions")
    mode = "official-guided" if args.stage == "dagger" else "official-online" if cage2 else "online"
    return mode, interpreter, args.module


SELECTION_MODES = ("legacy", "control", "fixed", "adaptive", "fixed-islands", "adaptive-islands")


def action_options(args, index):
    mode = getattr(args, "action_exploration", "off")
    if mode == "off":
        return None
    return {"mode": mode, "window": args.feedback_window, "seed": args.seed + index}


def selection_options(args, index):
    mode = getattr(args, "parent_selection", "legacy")
    if mode == "legacy":
        return None
    roles = ("balanced",)
    if mode.endswith("-islands") and args.islands > 1:
        roles = {2: ("cold", "hot"), 3: ("cold", "balanced", "hot")}.get(
            args.islands, ("cold", "balanced", "hot", "balanced"))
    role = roles[((index + args.role_rotation) % args.islands) % len(roles)]
    return {"mode": mode, "role": role, "seed": args.seed + index,
            "window": args.feedback_window, "budget": args.island_steps,
            "audit": getattr(args, "audit_offspring", False),
            "monitor": 0 if "Cage2" in args.environment else args.monitor_episodes}


def check_selection(args, mode, parameters):
    selection = getattr(args, "parent_selection", "legacy")
    if selection == "legacy":
        if getattr(args, "island_steps", None):
            raise ValueError("A step budget needs an instrumented selection mode")
        return
    if mode not in ("online", "official-online"):
        raise ValueError("Rank selection requires online training")
    if selection not in SELECTION_MODES or args.feedback_window < 2 or args.monitor_episodes < 0 or args.monitor_episodes == 1:
        raise ValueError("Use window >= 2 and either zero or at least two monitor episodes")
    if args.island_steps:
        if (args.environment != "CartPole-v1" or args.checkpoint or args.migration
                or getattr(args, "parent_run", None) or parameters["online-fitness-episodes"] == 5):
            raise ValueError("Hard budgets support fresh CartPole-v1, fixed episodes, no migration")
        if args.island_steps < 500 * parameters["population-size"] * parameters["online-fitness-episodes"]:
            raise ValueError("Budget cannot reserve a complete initial CartPole generation")


def training_parameters(args):
    parameters = dict(DEFAULTS)
    if args.parameters:
        overrides = read_json(args.parameters)
        if not isinstance(overrides, dict) or not overrides.keys() <= parameters.keys():
            raise ValueError("Parameter JSON must only override the documented training parameters")
        parameters.update(overrides)
    parameters["population-size"] = args.population or parameters["population-size"]
    for key, default in DEFAULTS.items():
        value = parameters[key]
        if isinstance(default, int):
            valid = type(value) is int and value > 0
        else:
            valid = type(value) in (int, float) and 0 <= value <= 1
        if not valid:
            raise ValueError(f"Invalid training parameter {key}: {value!r}")
    if type(parameters["population-size"]) is not int or parameters["population-size"] < 2:
        raise ValueError("Population size must be an integer of at least two")
    return parameters


def make_request(args, mode, destination, index, parameters):
    cage2 = mode in ("official-online", "official-guided")
    leaders = getattr(args, "island_checkpoints", None)
    checkpoint = leaders[index] if leaders else args.checkpoint
    values = {"type": "resume-search" if checkpoint else "start-search",
              "mode": mode, "num-observations": args.obs, "num-actions": args.actions,
              "gym-environment-name": args.environment if mode != "offline" else "none",
              "dataset-name": args.dataset.resolve() if mode == "offline" else "none",
              "checkpoint-directory": str(destination) + "/",
              "instruction-set-profile": "reduced-eq" if cage2 else "full",
              "read-only-register-profile": "cage2-categorical-v1" if cage2 else "disabled",
              "instruction-mutation-mode": "field-local" if cage2 else "legacy",
              "effective-aware-mutation-enabled": "enabled" if cage2 else "disabled",
              "teacher-backend": "heuristic" if cage2 else "model",
              "cage2-decoy-resolution": args.decoy_resolution, "seed": args.seed + index,
              **parameters}
    keywords = {"type", "mode", "instruction-set-profile", "read-only-register-profile",
                "instruction-mutation-mode", "effective-aware-mutation-enabled",
                "teacher-backend", "cage2-decoy-resolution",
                "dataset-name" if mode != "offline" else "gym-environment-name"}
    if checkpoint:
        if not checkpoint.is_file():
            raise ValueError(f"Checkpoint does not exist: {checkpoint}")
        values["best-team-path"] = checkpoint.resolve()
    return form(values, keywords)


def record_metric_index(args, run):
    metrics = [str((run / f"island-{index}" / "fitness.csv").relative_to(args.project))
               for index in range(args.islands)]
    save_json(args.project / "metrics" / f"{run.name}.json",
              {"stage": args.stage, "agent": args.agent, "run": str(run.relative_to(args.project)),
               "fitness_files": metrics})


def process_environment(python=None):
    environment = os.environ.copy()
    if python is not None:
        environment["BES_PROJECT_PYTHON"] = str(python)
        environment["PATH"] = str(python.parent) + os.pathsep + environment["PATH"]
    if "CL_SOURCE_REGISTRY" not in environment:
        dependencies = os.environ.get("BES_ASDF_DEPENDENCIES")
        if dependencies is None:
            quicklisp = Path.home() / "quicklisp"
            dependencies = str(quicklisp / "dists" if (quicklisp / "dists").is_dir() else quicklisp)
        environment["CL_SOURCE_REGISTRY"] = (
            f"(:source-registry (:directory {lisp_string(str(REPO) + '/')}) "
            f"(:tree {lisp_string(dependencies + '/')}) :ignore-inherited-configuration)")
    for name in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"):
        environment[name] = "1"
    return environment


def worker_command(directory, group, agent, args, index, cpus, module, smoke=False):
    settings = directory / ("smoke.sexp" if smoke else "worker.sexp")
    save_text(settings, form({"directory": directory, "group": group, "island": index,
                              "threads": len(cpus) if not smoke else 1,
                              "module": module, "prefix": agent["prefix"],
                              "generation-limit": args.generations, "smoke": smoke,
                              "migration": args.migration and not smoke}))
    exploration = action_options(args, index)
    if exploration:
        encoded = form(exploration, ("mode",)).strip()
        save_text(settings, settings.read_text().strip()[:-1] + " :exploration " + encoded + ")\n")
    selection = selection_options(args, index)
    if selection:
        encoded = form(selection, ("mode", "role")).strip()
        save_text(settings, settings.read_text().strip()[:-1] + " :selection " + encoded + ")\n")
    return ["taskset", "-c", ",".join(map(str, cpus[:1] if smoke else cpus)),
            "sbcl", "--noinform", "--script", str(WORKER),
            str(directory / "request.sexp"), str(settings)]


def start_worker(command, log, python=None):
    with log.open("w", encoding="utf8") as output:
        return subprocess.Popen(command, cwd=log.parent, env=process_environment(python),
                                stdout=output, stderr=subprocess.STDOUT, start_new_session=True)


def stop_worker(process):
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGTERM)
        try:
            process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            process.wait()


def smoke_worker(command, directory, timeout, python):
    log = directory / "smoke.log"
    print(f"Running startup smoke. Log {log}", flush=True)
    process = start_worker(command, log, python)
    try:
        result = process.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"Startup smoke timed out after {timeout}s. Log {log}") from exc
    finally:
        stop_worker(process)
    if result or not (directory / "smoke.ok").is_file():
        with log.open(encoding="utf8", errors="replace") as stream:
            tail = deque(maxlen=8)
            errors = deque(maxlen=4)
            for line in stream:
                tail.append(line)
                if line.startswith(("[BES]", "[BES SEARCH FAILURE]")) or "Error:" in line:
                    errors.append(line)
            print("".join(errors or tail), file=sys.stderr)
        raise ValueError(f"Startup smoke failed. Log {log}")


def enable_migration(run, directories, workers):
    deadline = time.monotonic() + 90
    ports = [folder / "migration.port" for folder in directories]
    while not all(path.is_file() and path.stat().st_size for path in ports):
        if (run / "stop.request").exists():
            return
        if any(process.poll() is not None for process in workers) or time.monotonic() > deadline:
            raise ValueError(f"Island migration listeners did not start. See {run}")
        time.sleep(0.1)
    endpoints = " ".join(f"({index} . {int(path.read_text())})"
                         for index, path in enumerate(ports))
    topology = " ".join(f"({index} {(index + 1) % len(ports)})" for index in range(len(ports)))
    save_text(run / "migration.sexp", f"(:endpoints ({endpoints}) :topology ({topology}))\n")


def update_run(run, state, status, **details):
    state.update(status=status, updated_at=now(), **details)
    save_json(run / "state.json", state)
    progress_path = run.parents[2] / "progress.json"
    progress = read_json(progress_path) if progress_path.is_file() else {}
    progress.setdefault(state["agent"], {})[state["stage"]] = state
    save_json(progress_path, progress)
    print(f"{status} {run}", flush=True)


def input_identity(path):
    if path is None:
        return None
    with path.open("rb") as stream:
        return {"path": str(path.resolve()), "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}


def train_locked(args, data):
    agent = data["agents"].get(args.agent)
    if not agent or agent["archived"]:
        raise ValueError(f"Select an active agent: {args.agent}")
    resources = cpu_plan(args.cpus, args.islands)
    offset = getattr(args, "cpu_offset", 0)
    if offset:
        available = sorted(os.sched_getaffinity(0))
        if offset < 0 or offset + resources["budget"] > len(available):
            raise ValueError("Requested CPU range is outside worker affinity")
        resources["islands"] = [[available[available.index(cpu) + offset] for cpu in group]
                                for group in resources["islands"]]
    if resources["budget"] == 0:
        raise ValueError("Fewer than three effective CPUs are available; cannot reserve two")
    if args.migration and args.islands < 2:
        raise ValueError("Migration requires at least two islands")
    mode, python, module = environment(args)
    if not 0 <= args.seed <= 2**63 - args.islands:
        raise ValueError("Seed and island offsets must fit a nonnegative 63-bit integer")
    parameters = training_parameters(args)
    check_selection(args, mode, parameters)
    if action_options(args, 0) and (mode != "official-online" or args.feedback_window < 2
                                    or parameters["max-program-size"] < 6):
        raise ValueError("Action exploration requires official-online CAGE2, window >= 2 and program limit >= 6")
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "-" + secrets.token_hex(3)
    run = args.project / "runs" / args.stage / run_id
    state = {"id": run_id, "stage": args.stage, "agent": args.agent, "created_at": now(),
             "pid": os.getpid()}
    run.mkdir(parents=True)
    save_json(run / "parameters.json", parameters)
    leaders = getattr(args, "island_checkpoints", None)
    save_json(run / "config.json", {"agent": agent, "mode": mode, "stage": args.stage,
              "seed": args.seed, "observation_size": args.obs, "action_size": args.actions,
              "backend": None if mode == "offline" else args.backend,
              "environment": args.environment, "interpreter": str(python) if python else None,
              "module": module, "resources": resources, "migration": args.migration,
              "exploration": [action_options(args, i) for i in range(args.islands)],
              "selection": [selection_options(args, i) for i in range(args.islands)],
              "role_rotation": getattr(args, "role_rotation", 0),
              "generation_limit": args.generations, "preflight_timeout": args.smoke_timeout,
              "preflight_only": args.preflight_only, "decoy_resolution": args.decoy_resolution,
              "checkpoint": input_identity(args.checkpoint), "dataset": input_identity(args.dataset),
              "parent_run": getattr(args, "parent_run", None),
              "island_checkpoints": [input_identity(path) for path in leaders] if leaders else []})
    workers = []
    def handle_stop_signal(_number, _frame):
        save_text(run / "stop.request", "stop\n")

    previous_signals = {number: signal.signal(number, handle_stop_signal)
                        for number in (signal.SIGTERM, signal.SIGHUP)}
    try:
        directories = []
        for index, cpus in enumerate(resources["islands"]):
            directory = run / f"island-{index}"
            directory.mkdir()
            destination = args.project / "checkpoints" / args.agent / args.stage / run_id / directory.name
            destination.mkdir(parents=True)
            save_text(directory / "request.sexp",
                      make_request(args, mode, destination, index, parameters))
            directories.append(directory)
        update_run(run, state, "preflight")
        first = directories[0]
        try:
            smoke_worker(worker_command(first, run, agent, args, 0, resources["islands"][0],
                                        module, smoke=True), first, args.smoke_timeout, python)
        except ValueError:
            if not (run / "stop.request").exists():
                raise
        if (run / "stop.request").exists():
            update_run(run, state, "stopped")
            return
        if args.preflight_only:
            update_run(run, state, "preflight-passed")
            return
        for index, (directory, cpus) in enumerate(zip(directories, resources["islands"])):
            save_text(directory / "fitness.csv",
                      "generation,mode,lisp_universal_time,generation_best,historical_best,"
                      "population_mean,population_median,population_worst,"
                      "team_count,learner_count,instruction_count,elapsed_seconds,"
                      "incumbent_stage,promotion_total\n")
            command = worker_command(directory, run, agent, args, index, cpus, module)
            workers.append(start_worker(command, directory / "train.log", python))
        record_metric_index(args, run)
        if args.migration:
            enable_migration(run, directories, workers)
        update_run(run, state, "running")
        while any(process.poll() is None for process in workers):
            for directory, process in zip(directories, workers):
                if process.poll() not in (0, None):
                    raise ValueError(f"Training worker failed. Log {directory / 'train.log'}")
            time.sleep(0.2)
        for directory, process in zip(directories, workers):
            if process.returncode:
                raise ValueError(f"Training worker failed. Log {directory / 'train.log'}")
        update_run(run, state, "stopped" if (run / "stop.request").exists() else "completed")
    except (Exception, KeyboardInterrupt) as exc:
        save_text(run / "stop.request", "stop\n")
        for process in workers:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                stop_worker(process)
        update_run(run, state, "failed", error=str(exc))
        raise
    finally:
        for number, handler in previous_signals.items():
            signal.signal(number, handler)


def train(args):
    args.project = args.project.resolve()
    with project_lock(args.project, ".training.lock"):
        train_locked(args, project_data(args.project))


def runs(project):
    return [path.parent for path in sorted((project / "runs").glob("*/*/state.json"),
                                            key=lambda path: path.parent.name, reverse=True)]


def resume(args):
    args.project = args.project.resolve()
    with project_lock(args.project, ".training.lock"):
        source = next((path for path in runs(args.project) if path.name == args.run), None)
        if source is None:
            raise ValueError(f"Unknown run: {args.run}")
        config = read_json(source / "config.json")
        state = read_json(source / "state.json")
        if state["stage"] not in STAGES[:3] or state["status"] not in ("stopped", "completed", "failed"):
            raise ValueError("Choose a finished or stopped training run with saved checkpoints")
        paths = []
        num_islands = len(config["resources"]["islands"])
        for index in range(num_islands):
            directory = args.project / "checkpoints" / state["agent"] / state["stage"] / source.name
            snapshots = list((directory / f"island-{index}").glob("*.lisp"))
            if len(snapshots) != 1:
                raise ValueError(f"Expected one saved checkpoint in {directory / f'island-{index}'}")
            paths.append(snapshots[0])
        dataset = Path(config["dataset"]["path"]) if config["dataset"] else None
        if dataset and input_identity(dataset) != config["dataset"]:
            raise ValueError("The original dataset changed. Start a new run with the intended input.")
        selection = (config.get("selection") or [None])[0] or {}
        if selection.get("budget") and args.generations is None and not config.get("generation_limit"):
            raise ValueError("A new segment after a bounded pilot needs an explicit --generations limit")
        exploration = (config.get("exploration") or [None])[0] or {}
        options = argparse.Namespace(
            action_exploration=exploration.get("mode","off"),
            parent_selection=selection.get("mode", "legacy"), role_rotation=config.get("role_rotation", 0),
            feedback_window=exploration.get("window", selection.get("window", 8)), monitor_episodes=selection.get("monitor", 8),
            island_steps=None, audit_offspring=selection.get("audit", False),
            project=args.project, agent=state["agent"], stage=state["stage"],
            backend=config["backend"], environment=config["environment"], module=config["module"],
            python=Path(config["interpreter"]) if config["interpreter"] else None,
            obs=config["observation_size"], actions=config["action_size"], dataset=dataset,
            checkpoint=None, island_checkpoints=paths, parent_run=source.name,
            cpus=args.cpus or config["resources"]["budget"], islands=num_islands,
            migration=config["migration"], population=None, parameters=source / "parameters.json",
            seed=args.seed if args.seed is not None else secrets.randbits(31),
            generations=args.generations if args.generations is not None else config["generation_limit"],
            decoy_resolution=config["decoy_resolution"], smoke_timeout=config["preflight_timeout"],
            preflight_only=args.preflight_only,
        )
        train_locked(options, project_data(args.project))


def status(args):
    data = project_data(args.project)
    print(data["name"])
    for key, agent in data["agents"].items():
        print(f"  {key}: {agent['name']}" + (" (archived)" if agent["archived"] else ""))
    for run in runs(args.project):
        state = read_json(run / "state.json")
        print(f"{state['stage']:8} {state['agent']:14} {state['status']:16} {run}")
        for path in sorted(run.glob("island-*/fitness.csv")):
            with path.open() as stream:
                row = deque(stream, maxlen=1)
            if row and not row[0].startswith("generation,"):
                generation, mode, _, best, historical, *_ = row[0].strip().split(",")
                print(f"  {path.parent.name} {mode} generation {generation}, "
                      f"best {best}, historical {historical}")
        if "error" in state:
            print(f"  {state['error']}")
        if "artifact" in state:
            print(f"  Artifact {state['artifact']}")


def assemble(args):
    from bes_extreme.evaluate import ROLES, bundle_config, sha

    project = args.project.resolve()
    project_data(project)
    template = args.template.resolve() if args.template else None
    name = slug(args.name)
    destination = project / "checkpoints" / "bundles" / name
    sources = dict(zip(ROLES, (args.router, args.bline, args.meander)))
    for path in sources.values():
        if not path.is_file():
            raise ValueError(f"Checkpoint does not exist: {path}")
    with project_lock(project, ".project.lock"):
        if destination.exists():
            raise ValueError(f"Bundle already exists: {destination}")
        staging = destination.with_name(f".{name}-{secrets.token_hex(4)}")
        staging.mkdir(parents=True)
        if template:
            if staging.is_relative_to(template):
                raise ValueError("The bundle cannot be created inside its template")
            config = bundle_config(template)
            for folder in ("code", "support"):
                shutil.copytree(template / folder, staging / folder,
                                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
            if (template / "validate.py").is_file():
                shutil.copyfile(template / "validate.py", staging / "validate.py")
        else:
            from bundle.build import initialize
            config = initialize(staging, process_environment())
        (staging / "inputs").mkdir()
        config["id"] = name
        config = {k: config[k] for k in ("id", "input_sha256", "table", "version",
                  "cyborg_commit", "official_script_sha256", "controller_sha256",
                  "fixed_opening", "decoy_resolution")}
        for role, source in sources.items():
            file = f"{role}.lisp"
            shutil.copyfile(source, staging / "inputs" / file)
            config["input_sha256"][role] = {"file": file, "sha256": sha(staging / "inputs" / file)}
        save_json(staging / "policy.json", config)
        save_json(staging / "provenance.json", {"template": str(template) if template else None,
                  "inputs": {role: input_identity(path) for role, path in sources.items()},
                  "validation": "pending"})
        bundle_config(staging)
        staging.rename(destination)
    print(destination)


def run_tool(args):
    project = args.project.resolve()
    project_data(project)
    resources = cpu_plan(args.cpus)
    if not resources["budget"]:
        raise ValueError("Fewer than three effective CPUs are available")
    cpus = resources["islands"][0]
    if args.workers > len(cpus):
        raise ValueError("Tool workers must fit in the CPU budget")
    stage = "extreme" if args.kind == "extreme" else "prune"
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f") + "-" + secrets.token_hex(3)
    run = project / "runs" / stage / run_id
    state = {"id": run_id, "stage": stage, "agent": "bundle", "created_at": now(), "pid": os.getpid()}
    output = run / "output"
    if args.kind == "intron":
        if args.plan_only:
            raise ValueError("The offline intron operation writes only a separate checkpoint")
        script = REPO / "scripts/tpg_research/prune_checkpoint.py"
        python = Path(sys.executable)
        if not args.source.is_file():
            raise ValueError("Choose a checkpoint file for instruction pruning")
    else:
        manifest = args.source / "policy.json"
        if not manifest.is_file():
            raise ValueError("Choose a bundle directory containing policy.json")
        if args.python is None and not args.plan_only:
            raise ValueError("Select the Python environment with the pinned CybORG installation")
        python = Path(sys.executable) if args.plan_only else args.python.expanduser().absolute()
        script = REPO / ("scripts/bes_extreme/search.py" if args.kind == "extreme"
                         else "scripts/tpg_research/empirical_prune.py")
    extras = args.tool_arg or []
    reserved = {"--bundle", "--output", "--workers", "--plan-only", "--evaluate-only"}
    if any(not re.fullmatch(r"--[a-z][a-z0-9-]*=.+", arg)
           or any(opt.startswith(arg.split("=", 1)[0]) for opt in reserved) for arg in extras):
        raise ValueError("Pass additional tool options as --flag=value, with project-managed paths and workers")
    command = ["taskset", "-c", ",".join(map(str, cpus)), str(python), "-Bu", str(script)]
    with project_lock(project, ".training.lock"):
        run.mkdir(parents=True)
        save_json(run / "config.json", {"tool": args.kind, "options": extras,
                  "source": str(args.source.resolve()), "resources": resources, "workers": args.workers,
                  "interpreter": str(python), "plan_only": args.plan_only})
        if args.kind == "intron":
            output.mkdir()
            copy = output / args.source.name
            shutil.copyfile(args.source, copy)
            command += [str(copy)]
        else:
            command += ["--bundle", str(args.source.resolve()), "--output", str(output),
                        "--workers", str(args.workers)]
        log = run / "worker.log"
        update_run(run, state, "preflight" if args.plan_only else "running")
        print(f"Tool log {log}", flush=True)
        worker = None
        try:
            if args.kind == "extreme" and not args.plan_only:
                check = start_worker(command + extras + ["--plan-only"], run / "plan.log", python)
                try:
                    if check.wait(timeout=30):
                        raise ValueError(f"Invalid Extreme plan. Log {run / 'plan.log'}")
                finally:
                    stop_worker(check)
                small = [*command[:6], "--bundle", str(args.source.resolve()),
                         "--output", str(run / "smoke"), "--evaluate-only", "--episodes", "2"]
                probe = start_worker(small, run / "smoke.log", python)
                try:
                    if probe.wait(timeout=180):
                        raise ValueError(f"Extreme baseline smoke failed. Log {run / 'smoke.log'}")
                except subprocess.TimeoutExpired as exc:
                    raise ValueError(f"Extreme baseline smoke timed out. Log {run / 'smoke.log'}") from exc
                finally:
                    stop_worker(probe)
            worker = start_worker(command + extras + (["--plan-only"] if args.plan_only else []),
                                  log, python)
            while worker.poll() is None:
                if (run / "stop.request").is_file():
                    stop_worker(worker)
                    update_run(run, state, "stopped")
                    return
                time.sleep(0.2)
            if worker.returncode:
                raise ValueError(f"{args.kind} failed. Log {log}")
            if args.plan_only:
                print(log.read_text(encoding="utf8"))
                update_run(run, state, "preflight-passed")
            else:
                update_run(run, state, "completed", artifact=str(output))
        except (Exception, KeyboardInterrupt) as exc:
            if worker is not None:
                stop_worker(worker)
            update_run(run, state, "failed", error=str(exc))
            raise


def control(args):
    active = next((run for run in runs(args.project) if read_json(run / "state.json")["status"]
                   in ("preflight", "running")), None)
    if active is None:
        raise ValueError("No active training run found")
    if args.command == "stop":
        save_text(active / "stop.request", "stop\n")
    else:
        if read_json(active / "state.json")["status"] != "running":
            raise ValueError("Save is available after the startup check")
        islands = list(active.glob("island-*"))
        if not islands:
            raise ValueError("This stage stores completed evaluations automatically")
        for folder in islands:
            save_text(folder / "save.request", "save\n")
    print(f"{args.command} requested for {active}")


def positive(text):
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("expected a positive integer")
    return value


def open_dashboard(args):
    from bes_dashboard import serve

    project = args.project.resolve()
    project_data(project)
    if not 0 <= args.port <= 65535:
        raise ValueError("Port must be between 0 and 65535")
    serve(project, args.port)


def attach_dashboard_data(args):
    from bes_dashboard import evaluation_payload, read_attachments

    project, source = args.project.resolve(), args.path.resolve()
    project_data(project)
    if args.kind == "report":
        if not (source / "index.html").is_file():
            raise ValueError("Select the portable report directory containing index.html")
    else:
        evaluation_payload(source)
    name = args.name or source.name
    with project_lock(project, ".project.lock"):
        entries = read_attachments(project)
        key = slug(name)
        entry = {"name": name, "path": str(source), "kind": args.kind}
        if key in entries and entries[key] != entry:
            raise ValueError("That dashboard attachment name is already in use")
        entries[key] = entry
        save_json(project / "dashboard-attachments.json", entries)
    print(f"Attached {args.kind} {name}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    create_parser = sub.add_parser("new", help="Create a project")
    create_parser.add_argument("root", type=Path)
    create_parser.add_argument("name")
    create_parser.add_argument("--agent", action="append", required=True)
    create_parser.set_defaults(handler=create)
    agent_parser = sub.add_parser("agent", help="Edit project agents")
    agent_parser.add_argument("project", type=Path)
    agent_parser.add_argument("operation", choices=("add", "rename", "archive", "restore"))
    agent_parser.add_argument("--agent")
    agent_parser.add_argument("--name")
    agent_parser.set_defaults(handler=edit_agent)
    for name, handler in (("status", status), ("stop", control), ("save", control)):
        action = sub.add_parser(name)
        action.add_argument("project", type=Path)
        action.set_defaults(handler=handler)
    sub.add_parser("resources").set_defaults(handler=lambda args: print(json.dumps(cpu_plan(), indent=2)))
    continuation = sub.add_parser("resume", help="Warm-start a new run from each saved island winner")
    continuation.add_argument("project", type=Path)
    continuation.add_argument("run")
    continuation.add_argument("--cpus", type=positive)
    continuation.add_argument("--generations", type=positive)
    continuation.add_argument("--seed", type=int)
    continuation.add_argument("--preflight-only", action="store_true")
    continuation.set_defaults(handler=resume)
    bundle = sub.add_parser("assemble", help="Package existing experts and router for official evaluation")
    bundle.add_argument("project", type=Path)
    bundle.add_argument("name")
    bundle.add_argument("--template", type=Path, help="Optional existing runtime bundle")
    for key in ("router", "bline", "meander"):
        bundle.add_argument(f"--{key}", type=Path, required=True)
    bundle.set_defaults(handler=assemble)
    tool = sub.add_parser("tool", help="Run Extreme or a pruning stage")
    tool.add_argument("project", type=Path)
    tool.add_argument("kind", choices=("extreme", "intron", "empirical"))
    tool.add_argument("source", type=Path)
    tool.add_argument("--python", type=Path)
    tool.add_argument("--cpus", type=positive)
    tool.add_argument("--workers", type=positive, default=1)
    tool.add_argument("--tool-arg", action="append")
    tool.add_argument("--plan-only", action="store_true")
    tool.set_defaults(handler=run_tool)
    dashboard = sub.add_parser("dashboard", help="Open a read-only project dashboard on loopback")
    dashboard.add_argument("project", type=Path)
    dashboard.add_argument("--port", type=int, default=0)
    dashboard.set_defaults(handler=open_dashboard)
    attachment = sub.add_parser("attach", help="Attach a report folder or completed evaluation")
    attachment.add_argument("project", type=Path)
    attachment.add_argument("kind", choices=("report", "evaluation"))
    attachment.add_argument("path", type=Path)
    attachment.add_argument("--name")
    attachment.set_defaults(handler=attach_dashboard_data)
    action = sub.add_parser("train", help="Preflight and then start a training stage")
    action.add_argument("project", type=Path)
    action.add_argument("--stage", choices=STAGES[:3], default="online")
    action.add_argument("--agent", required=True)
    action.add_argument("--backend", choices=("gymnasium", "custom", "lisp"), default="gymnasium")
    action.add_argument("--environment")
    action.add_argument("--module")
    action.add_argument("--python", type=Path)
    action.add_argument("--obs", type=positive, required=True)
    action.add_argument("--actions", type=positive, required=True)
    action.add_argument("--dataset", type=Path)
    action.add_argument("--checkpoint", type=Path)
    action.add_argument("--cpus", type=positive)
    action.add_argument("--cpu-offset", type=int, default=0)
    action.add_argument("--islands", type=positive, default=1)
    action.add_argument("--action-exploration", choices=("off", "control", "rank", "bid", "hybrid"), default="off")
    action.add_argument("--parent-selection", choices=SELECTION_MODES, default="legacy")
    action.add_argument("--role-rotation", type=int, default=0)
    action.add_argument("--audit-offspring", action="store_true")
    action.add_argument("--feedback-window", type=positive, default=8)
    action.add_argument("--monitor-episodes", type=int, default=8)
    action.add_argument("--island-steps", type=positive, help="Hard per-island CartPole pilot budget")
    action.add_argument("--migration", action="store_true")
    action.add_argument("--population", type=positive)
    action.add_argument("--parameters", type=Path)
    action.add_argument("--seed", type=int, default=153)
    action.add_argument("--generations", type=positive)
    action.add_argument("--decoy-resolution", choices=("profile", "ranked-decoy-hosts"), default="profile")
    action.add_argument("--smoke-timeout", type=positive, default=60)
    action.add_argument("--preflight-only", action="store_true")
    action.set_defaults(handler=train)
    args = parser.parse_args()
    try:
        args.handler(args)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        parser.exit(1, f"BES: {exc}\n")


if __name__ == "__main__":
    main()
