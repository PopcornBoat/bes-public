"""Render the latest published incumbent on a single dashboard worker."""

from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from html import escape
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock

from tpg_research.visualize_tpg import HOSTS, RESPONSES

AUDITOR = Path(__file__).with_name("tpg_research") / "checkpoint-audit.lisp"


def read_topology(source):
    root = None
    teams = {}
    for line in source.splitlines():
        kind, *fields = line.split("\t")
        if kind == "root":
            root, = fields
        elif kind == "team":
            team, = fields
            teams[team] = []
        elif kind == "learner":
            team, slot, count, target_kind, target = fields
            teams[team].append({"slot": int(slot), "instructions": int(count),
                                "target_kind": target_kind, "target": target})
    if not root or root not in teams:
        raise ValueError("No Root Team in checkpoint export")
    depths = {root: 0}
    queue = deque([root])
    while queue:
        team = queue.popleft()
        for link in teams[team]:
            if link["target_kind"] == "team":
                target = link["target"]
                if target not in teams:
                    raise ValueError(f"Missing reference target {target}")
                if target not in depths:
                    depths[target] = depths[team] + 1
                    queue.append(target)
    if depths.keys() != teams.keys():
        raise ValueError("Checkpoint export contains teams outside the root graph")
    return root, teams, depths


def render_svg(path, root, teams, depths):
    layers = defaultdict(list)
    for team, depth in depths.items():
        layers[depth].append(team)
    actions = sorted({link["target"] for links in teams.values() for link in links
                      if link["target_kind"] == "action"})
    heights = {depth: sum(max(26, 12 * len(teams[team]) + 12) for team in layer)
               for depth, layer in layers.items()}
    height = max(140, max(heights.values()) + 48, len(actions) * 29 + 48)
    action_x = 60 + 150 * len(layers)
    width = action_x + 160
    positions = {}
    for depth, layer in layers.items():
        top = (height - heights[depth]) / 2
        for team in layer:
            size = max(26, 12 * len(teams[team]) + 12)
            positions[team] = (55 + 150 * depth, top + size / 2)
            top += size
    action_y = {action: height / 2 + (i - (len(actions) - 1) / 2) * 29
                for i, action in enumerate(actions)}

    with path.open("w", encoding="utf-8") as out:
        out.write(f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
                  f'viewBox="0 0 {width} {height}" role="img" aria-label="Stored best policy graph">\n'
                  '<defs><marker id="arrow" markerWidth="5" markerHeight="5" refX="5" refY="2.5" '
                  'orient="auto"><path d="M0 0 L5 2.5 L0 5 Z" fill="#8498a2"/></marker></defs>\n'
                  '<rect width="100%" height="100%" fill="white"/>\n')
        learners = []
        for team, links in teams.items():
            x, y = positions[team]
            for i, link in enumerate(links):
                lx, ly = x + 35, y + 12 * (i - (len(links) - 1) / 2)
                target = link["target"]
                if link["target_kind"] == "team":
                    tx, ty = positions[target]
                    tx -= 7
                else:
                    tx, ty = action_x, action_y[target]
                bend = (lx + tx) / 2
                out.write(f'<path d="M{x},{y} L{lx},{ly} M{lx},{ly} '
                          f'C{bend},{ly} {bend},{ty} {tx},{ty}" '
                          'fill="none" stroke="#8498a2" stroke-width=".8" opacity=".66" '
                          'marker-end="url(#arrow)"/>\n')
                learners.append((team, lx, ly, link))
        for team, (x,y) in positions.items():
            radius, color = (9, "#ad4d22") if team == root else (6, "#14796a")
            out.write(f'<circle cx="{x}" cy="{y}" r="{radius}" fill="{color}">'
                      f'<title>{escape(team)}</title></circle>\n')
            if team == root:
                out.write(f'<text x="{x - 12}" y="{y + 4}" text-anchor="end" '
                          'font-family="sans-serif" font-size="11" fill="#132b3a">Root</text>\n')
        for team, x, y, learner in learners:
            label = f"{team}/{learner['slot']} · {learner['instructions']} instructions"
            out.write(f'<rect x="{x - 2.8}" y="{y - 2.8}" width="5.6" height="5.6" '
                      f'fill="#315c9d"><title>{escape(label)}</title></rect>\n')
        for action, y in action_y.items():
            decoded = action
            parts = action.split(":")
            if len(parts) == 2 and all(part.isdecimal() for part in parts):
                host, response = map(int, parts)
                if host < len(HOSTS) and response < len(RESPONSES):
                    decoded = "Monitor" if host == 0 else f"{HOSTS[host]} {RESPONSES[response]}"
            label = decoded if len(decoded) < 25 else decoded[:22] + "…"
            out.write(f'<rect x="{action_x}" y="{y - 10}" width="148" height="20" rx="3" fill="#253e4a">'
                      f'<title>{escape(decoded)}</title></rect>\n'
                      f'<text x="{action_x + 7}" y="{y + 4}" font-family="sans-serif" '
                      f'font-size="10" fill="white">{escape(label)}</text>\n')
        out.write("</svg>\n")
    return width, height


def current_revision(project, run, island):
    state = json.loads((run / "state.json").read_text(encoding="utf-8"))
    folder = project / "checkpoints" / state["agent"] / state["stage"] / run.name / island
    marker = run / island / "best-structure.tsv"
    if marker.is_file():
        revision, generation, fitness, stage = marker.read_text(encoding="utf-8").strip().split("\t")
        version = int(revision)
        if version < 1:
            raise ValueError("Invalid best checkpoint revision")
        return ({"revision": str(version), "generation": int(generation), "fitness": float(fitness),
                 "kind": "initial incumbent" if version == 1 else "new best", "stage": stage.lower()},
                folder / f".bes-view-{version}.checkpoint")
    if state["status"] not in ("completed", "stopped", "failed"):
        return None
    # Legacy runs can preview their last saved best once. They have no
    # event stream with which to identify intermediate promotions.
    snapshots = list(folder.glob("*.lisp"))
    return ({"revision": "saved", "kind": "saved best"}, snapshots[0]) if len(snapshots) == 1 else None


def load_ready(folder):
    path = folder / "ready.json"
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def render_revision(folder, revision, checkpoint):
    from bes_project import process_environment, save_json

    folder.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=folder) as temporary:
        directory = Path(temporary)
        # Copy from a stable checkpoint descriptor. A new best can retire
        # the old snapshot while the renderer is working.
        snapshot = directory / "best.lisp"
        with checkpoint.open("rb") as source, snapshot.open("wb") as output:
            shutil.copyfileobj(source, output)
        p = subprocess.run(["nice", "-n", "10", "sbcl", "--noinform", "--script",
                            str(AUDITOR), "structure", str(snapshot)],
                           env=process_environment(), capture_output=True, text=True, timeout=60)
        if p.returncode:
            raise ValueError("Checkpoint export failed: " + p.stderr.strip()[:400])
        root, teams, depths = read_topology(p.stdout)
        previous = load_ready(folder)
        version = revision["revision"]
        width, height = render_svg(directory / "graph.svg", root, teams, depths)
        save_json(directory / "graph.json", {"root": root, "teams": teams, "depths": depths})
        for suffix in ("svg", "json"):
            (directory / f"graph.{suffix}").replace(folder / f"graph-{version}.{suffix}")
        ready = {**revision, "root": root, "teams": len(teams), "width": width, "height": height,
                 "learners": sum(len(links) for links in teams.values()),
                 "instructions": sum(link["instructions"] for links in teams.values() for link in links)}
        save_json(folder / "ready.json", ready)
        if previous and previous["revision"] != version:
            for suffix in ("svg", "json"):
                (folder / f"graph-{previous['revision']}.{suffix}").unlink(missing_ok=True)
        return ready


class BestGraph:
    def __init__(self, project):
        self.project = project
        self.lock = Lock()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="best-graph")
        self.job = None
        self.failures = {}

    def status(self, run, island):
        folder = run / island / "best-graph"
        current = current_revision(self.project, run, island)
        with self.lock:
            if self.job and self.job[1].done():
                identity, future = self.job
                self.job = None
                try:
                    future.result()
                except FileNotFoundError:
                    # A newer publication retired the scheduled checkpoint.
                    pass
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    self.failures[identity] = str(exc)
            ready = load_ready(folder)
            if current is None:
                return {"state": "waiting", "ready": ready}
            revision, checkpoint = current
            identity = (folder, revision["revision"])
            if ready and ready["revision"] == revision["revision"]:
                return {"state": "ready", "ready": ready}
            if identity in self.failures:
                return {"state": "failed", "ready": ready, "error": self.failures[identity]}
            if not self.job:
                self.job = (identity, self.executor.submit(render_revision, folder, revision, checkpoint))
            return {"state": "rendering", "ready": ready, "requested": revision}

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
