"""Read-only dashboard for BES project logs and benchmark artifacts."""

from bisect import bisect_right
from collections import defaultdict
from configparser import ConfigParser
from functools import lru_cache
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import csv
import io
import json
import math
import mimetypes
from pathlib import Path
import re
from statistics import fmean
from urllib.parse import parse_qs, unquote, urlsplit

ASSETS = Path(__file__).with_name("bes_dashboard")
MAX_POINTS = 2000
FITNESS_FIELDS = ("generation", "lisp_universal_time", "generation_best",
                  "historical_best", "population_mean", "population_median", "population_worst",
                  "team_count", "learner_count", "instruction_count", "elapsed_seconds",
                  "promotion_total")
RETURN_BINS = (-100, -50, -30, -20, -10, 0)
REPORT_SECTIONS = (
    ("Scores and paired uncertainty", "index.html#key-results"),
    ("Reference scores and return distributions", "index.html#reference-scores"),
    ("Capability profiles", "index.html#agent-capabilities"),
    ("Delivered actions and opponent events", "index.html#policy-behavior"),
    ("Decision flow", "index.html#tpg-decision-flow"),
    ("Structure and paper figures", "index.html#tpg-expert-graphs"),
    ("Hops, search work and latency", "tpg-decision-hops.html"),
    ("Decision replay", "episode-replay.html"),
    ("Repeated feature reads", "index.html#tpg-leaf-paths"),
    ("Feature sensitivity", "index.html#tpg-feature-analysis"),
    ("Pruned and active structures", "empirical-pruned-structure.html"),
    ("Underlying data", "index.html#underlying-data"),
)


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fingerprint(path):
    stat = path.stat()
    return stat.st_mtime_ns, stat.st_size


def number(value):
    number = float(value)
    if not math.isfinite(number):
        raise ValueError("Nonfinite measurement")
    return number


@lru_cache(maxsize=48)
def fitness_series(path, version):
    # The newest records are sufficient for live scrolling. Preserve the
    # entire stream in the downloadable CSV and ignore an in-flight write.
    with path.open("rb") as source:
        header = source.readline()
        start = max(len(header), version[1] - 1024 * 1024)
        source.seek(start)
        if start > len(header):
            source.readline()
        data = source.read(1024 * 1024)
    data = data[:data.rfind(b"\n") + 1]
    rows = []
    for row in csv.DictReader(io.StringIO((header + data).decode("utf-8"))):
        try:
            item = {key: number(row[key]) for key in FITNESS_FIELDS if row.get(key)}
            if not {"generation", "generation_best", "historical_best"} <= item.keys():
                continue
            item["mode"] = row["mode"].lower()
            item["incumbent_stage"] = (row.get("incumbent_stage") or "").lower()
            rows.append(item)
        except (KeyError, TypeError, ValueError):
            continue
    return rows[-MAX_POINTS:]


@lru_cache(maxsize=48)
def selection_series(path, version):
    with path.open("rb") as source:
        header = source.readline()
        start = max(len(header), version[1] - 1024 * 1024)
        source.seek(start)
        if start > len(header):
            source.readline()
        data = source.read(1024 * 1024)
    data = data[:data.rfind(b"\n") + 1]
    rows = {}
    for row in csv.DictReader(io.StringIO((header + data).decode("utf-8"))):
        try:
            record = {k: v if k in ("role", "reason", "selection", "action_mode", "action_reason") else number(v)
                      for k, v in row.items() if v}
            rows[record.pop("generation")] = record
        except (KeyError, TypeError, ValueError):
            continue
    return rows


def training_series(path):
    data = fitness_series(path, fingerprint(path))
    for name in ("selection.csv", "actions.csv"):
        selection = path.with_name(name)
        if selection.is_file():
            extra = selection_series(selection, fingerprint(selection))
            data = [dict(row, **extra.get(row["generation"], {})) for row in data]
    return data


def visible_runs(project):
    return {state.parent.name: state.parent
            for state in sorted((project / "runs").glob("*/*/state.json"),
                                key=lambda path: path.parent.name, reverse=True)}


def fitness_files(run):
    return {file.parent.name: file for file in sorted(run.glob("island-*/fitness.csv"))}


def read_attachments(project):
    path = project / "dashboard-attachments.json"
    return read_json(path) if path.is_file() else {}


def completion_marker(path):
    for filename in ("complete.json", "DONE"):
        if (path / filename).is_file():
            return path / filename
    raise ValueError("Expected complete.json or DONE in the completed evaluation directory")


def evaluation_catalogue(project, runs, attachments):
    records = {key: {"path": Path(entry["path"]), "name": entry["name"], "run": None}
               for key, entry in attachments.items() if entry["kind"] == "evaluation"}
    patterns = ("output/jobs/*/evaluation/complete.json", "output/validation/*/*/DONE",
                "output/discovery/complete/*/DONE")
    for run_id, path in runs.items():
        for pattern in patterns:
            for marker in path.glob(pattern):
                relative = marker.parent.relative_to(path / "output")
                if any(".previous-" in part or ".interrupted-" in part for part in relative.parts):
                    continue
                key = f"{run_id}/{relative.as_posix()}"
                records[key] = {"path": marker.parent, "name": relative.as_posix(), "run": run_id}
    return records


def report_entries(attachments):
    entries = []
    for key, entry in attachments.items():
        if entry["kind"] != "report":
            continue
        root = Path(entry["path"])
        if not (root / "index.html").is_file():
            entries.append({"name": entry["name"], "url": None, "sections": []})
            continue
        # The current BES benchmark uses these named sections. A different
        # portable report is still accessible through its own index.
        index = (root / "index.html").read_text(encoding="utf-8")
        sections = []
        for label, url in REPORT_SECTIONS:
            file, _, fragment = url.partition("#")
            if (fragment and re.search(r'id=["\']' + re.escape(fragment) + r'["\']', index)
                    or not fragment and (root / file).is_file()):
                sections.append({"name": label, "url": f"reports/{key}/{url}"})
        entries.append({"name": entry["name"], "url": f"reports/{key}/index.html",
                        "sections": sections})
    return entries


def concrete_labels(request):
    if not request.get("bundle"):
        return {}
    contract = Path(request["bundle"]) / "code/agreements/cage2-v1.ini"
    config = ConfigParser()
    if not config.read(contract, encoding="utf-8"):
        return {}
    action_ids = config["action_ids"]
    labels = {action_ids["monitor"]: "Monitor"}
    for target in config["targets"].values():
        host, index = target.split(",")
        if int(index) < 0:
            continue
        for family in ("Analyse", "Remove", "Restore"):
            labels[str(int(action_ids[family.lower() + "_base"]) + int(index))] = family + " " + host
        for entry in config["decoys"].values():
            decoy, base = entry.split(",")
            labels[str(int(base) + int(index))] = decoy + " · " + host
    return labels


@lru_cache(maxsize=16)
def evaluation_summary(path, _versions):
    marker = completion_marker(path)
    evidence = read_json(marker) if marker.suffix == ".json" else {}
    request = evidence.get("request", {})
    checksums = evidence.get("files_sha256", {})
    for filename in ("results.json", "episodes.tsv"):
        if filename in checksums:
            with (path / filename).open("rb") as stream:
                if file_digest(stream, "sha256").hexdigest() != checksums[filename]:
                    raise ValueError(f"Evaluation checksum mismatch for {filename}")
    results = read_json(path / "results.json")
    grouped = defaultdict(dict)
    with (path / "episodes.tsv").open(encoding="utf-8", newline="") as stream:
        for row in csv.DictReader(stream, delimiter="\t"):
            key, episode = f"{int(row['horizon'])}-{row['red']}", int(row["episode"])
            if episode < 0 or episode in grouped[key]:
                raise ValueError(f"Invalid or duplicate episode in {key}")
            grouped[key][episode] = number(row["reward"])
    if grouped.keys() != results["cells"].keys() or not grouped:
        raise ValueError("Episode cells differ from completed evaluation")
    cells = []
    for key, cell in results["cells"].items():
        values = sorted(grouped[key].values())
        n = len(values)
        count = cell.get("episodes", request.get("episodes", results.get("count_per_cell")))
        mean = fmean(values)
        if n != count or not math.isclose(mean, number(cell["mean"]), abs_tol=0.000051):
            raise ValueError(f"Episode count or mean differs from completed evaluation in {key}")
        counts = [0] * (len(RETURN_BINS) + 1)
        for score in values:
            counts[bisect_right(RETURN_BINS, score)] += 1
        horizon, red = key.split("-", 1)
        cells.append({"key": key, "horizon": int(horizon), "red": red, "n": n, "mean": mean,
                      "worst": values[0], "cvar10": fmean(values[:math.ceil(n / 10)]),
                      "below_minus100": sum(score < -100 for score in values),
                      "counts": counts, "proposals": cell.get("top1", {}).get("native_top1"),
                      "effective": cell.get("top1", {}).get("effective_top1"),
                      "concrete": cell.get("concrete_counts"),
                      "post_opening_steps": cell.get("post_opening_steps")})
    total = sum(cell["mean"] for cell in cells)
    if not math.isclose(total, number(results["total"]), abs_tol=0.0005):
        raise ValueError("Cell means do not reconcile with the reported total")
    return {"root": request.get("root", results.get("root")), "total": total,
            "protocol": results.get("protocol", "complete" if request else "unspecified"),
            "cells": cells, "edges": RETURN_BINS, "action_labels": concrete_labels(request)}


def evaluation_payload(path):
    marker = completion_marker(path)
    files = (marker, path / "results.json", path / "episodes.tsv")
    return evaluation_summary(path, tuple(fingerprint(file) for file in files))


def project_overview(project):
    runs = visible_runs(project)
    attachments = read_attachments(project)
    rows = []
    for key, path in runs.items():
        state = read_json(path / "state.json")
        config = read_json(path / "config.json") if (path / "config.json").is_file() else {}
        rows.append({"id": key, "agent": state["agent"], "stage": state["stage"],
                     "status": state["status"], "error": state.get("error"),
                     "islands": list(fitness_files(path)), "parent": config.get("parent_run"),
                     "environment": config.get("environment"), "tool": config.get("tool")})
    catalogue = evaluation_catalogue(project, runs, attachments)
    info = read_json(project / "project.json")
    return {"project": info["name"], "agents": info["agents"], "runs": rows,
            "reports": report_entries(attachments),
            "evaluations": [{"id": key, "name": record["name"], "run": record["run"]}
                            for key, record in catalogue.items()]}


def safe_file(root, suffix):
    root = root.resolve()
    target = (root / suffix).resolve()
    if not target.is_relative_to(root) or not target.is_file():
        raise FileNotFoundError(suffix)
    return target


def serve(project, port):
    from bes_best_graph import BestGraph, load_ready

    graphs = BestGraph(project)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            # This service is a local browser view of a private project.
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return
            request = urlsplit(self.path)
            arguments = parse_qs(request.query)
            def arg(key):
                return arguments[key][0]

            try:
                if request.path == "/api/project":
                    self.json_response(project_overview(project))
                elif request.path in ("/api/best-graph", "/api/best-graph-file"):
                    run = visible_runs(project)[arg("id")]
                    island = arg("island")
                    if island not in fitness_files(run):
                        raise FileNotFoundError(island)
                    if request.path == "/api/best-graph":
                        self.json_response(graphs.status(run, island))
                    else:
                        folder = run / island / "best-graph"
                        ready = load_ready(folder)
                        if ready is None or ready["revision"] != arg("revision"):
                            raise FileNotFoundError("The requested graph was superseded.")
                        suffix = {"svg": "svg", "json": "json"}[arg("format")]
                        self.file_response(safe_file(folder, f"graph-{ready['revision']}.{suffix}"))
                elif request.path in ("/api/run", "/api/fitness", "/api/selection", "/api/actions"):
                    run = visible_runs(project)[arg("id")]
                    files = fitness_files(run)
                    if request.path == "/api/actions":
                        self.file_response(files[arg("island")].with_name("actions.csv"))
                    elif request.path == "/api/selection":
                        self.file_response(files[arg("island")].with_name("selection.csv"))
                    elif request.path == "/api/fitness":
                        self.file_response(files[arg("island")])
                    else:
                        self.json_response({name: training_series(file)
                                            for name, file in files.items()})
                elif request.path in ("/api/evaluation", "/api/evaluation-data"):
                    records = evaluation_catalogue(project, visible_runs(project),
                                                   read_attachments(project))
                    record = records[arg("id")]
                    summary = evaluation_payload(record["path"])
                    if request.path == "/api/evaluation-data":
                        filename = {"episodes": "episodes.tsv", "results": "results.json"}[arg("file")]
                        self.file_response(safe_file(record["path"], filename))
                    else:
                        self.json_response(summary)
                elif request.path.startswith("/reports/"):
                    _, _, key, suffix = request.path.split("/", 3)
                    entry = read_attachments(project)[key]
                    if entry["kind"] != "report":
                        raise FileNotFoundError(key)
                    self.file_response(safe_file(Path(entry["path"]), unquote(suffix)))
                else:
                    names = {"/": "index.html", "/dashboard.js": "dashboard.js",
                             "/dashboard.css": "dashboard.css"}
                    self.file_response(safe_file(ASSETS, names[request.path]))
            except (BrokenPipeError, ConnectionResetError):
                return
            except (FileNotFoundError, KeyError):
                self.send_error(404)
            except (OSError, ValueError) as error:
                self.json_response({"error": str(error)}, 422)

        def respond(self, mime, length, status=200):
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()

        def json_response(self, content, status=200):
            data = json.dumps(content, allow_nan=False).encode("utf-8")
            self.respond("application/json; charset=utf-8", len(data), status)
            self.wfile.write(data)

        def file_response(self, file):
            mime = mimetypes.guess_type(file.name)[0] or "application/octet-stream"
            with file.open("rb") as stream:
                # Read only the bytes accounted for in Content-Length, even
                # if the fitness log grows while it is being downloaded.
                remaining = stream.seek(0, 2)
                stream.seek(0)
                self.respond(mime, remaining)
                while remaining:
                    chunk = stream.read(min(remaining, 64 * 1024))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def log_message(self, fmt, *args):
            # Polling and loading report assets should not flood the trainer log.
            pass

    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        print(f"BES_DASHBOARD_URL http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            graphs.close()
