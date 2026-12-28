# Multi-Stage TPG Trainer

Open the trainer with `bash scripts/bes-project` on Linux or WSL, or load
`emacs/tpg.el` in Emacs and run `M-x bes-trainer`. Use `C-c C-c` to create or
open a project, view results, manage agents and select stages. The legacy island
dashboard can open the trainer with its `j` menu entry.

## Projects and stages

Each project has `project.json`, `progress.json`, agent-specific `datasets/` and `checkpoints/`
directories, `runs/<stage>/<id>/` for configurations and logs, and `metrics/`
for indexes into the per-island fitness CSV files. Agents have stable directory
IDs. Renaming an agent updates the display name and filename prefix for new
checkpoints. Archiving an agent preserves its data and results.

1. **Offline** takes a dataset file. Store it under the project's
   `datasets/<agent>/` or pass an existing path. The Semantic-36 loader uses a
   sibling validation dataset with the existing naming convention.
2. **DAgger** uses the maintained CAGE2 heuristic and official-guided training
   profile. Choose the B-line or Meander registered environment.
3. **Online** uses environment reward. For Python, choose a built-in Gymnasium
   environment or provide a module that registers a custom Gymnasium ID in the
   chosen interpreter. The Lisp environment menu is reserved. Ordinary
   environments expose a flat numeric observation and a zero-based Gymnasium
   Discrete action space. The existing shared-policy bridge accepts flat
   numeric rows and a homogeneous zero-based MultiDiscrete action space.
   CAGE2 uses its Semantic-36 resolver, 62 policy inputs, and maintained
   teacher-free specialist search. There is no PPO or heuristic teacher in
   this mode.
4. **Assemble complete policy** packages existing B-line, Meander and router
   checkpoints using the local CAGE2 runtime or an optional pinned bundle template. The new manifest records
   graph hashes. Validate the bundle under the official evaluator before using
   its score as a result. **Extreme** previews the search budget and runs the
   maintained closed-loop optimizer from an assembled bundle.
5. **Prune** offers Intron Pruning on a saved copy and Empirical Branch Pruning
   on a complete bundle. Empirical Branch Pruning runs the coverage-parity
   smoke before collecting three-protocol path coverage and evaluating the
   pruned copy on independent roots. A tool output is a candidate artifact.
   Its result does not replace a training checkpoint or an existing release.

**Continue project** starts a new run from each island's saved best checkpoint.
It preserves the parent run ID, reuses the recorded settings and rebuilds the
population, using a fresh seed by default. A router is an ordinary agent and is
optional for projects. The complete CAGE2 bundle needs a router for opponent
dispatch. A fresh run produces its own results for the configured protocol.

## Training startup and monitoring

The trainer resolves compute availability on the execution host, including
CPU affinity and Linux cgroup quotas. The default is half of effective logical
CPUs, rounded down, with at least two left outside the trainer's budget.
Each island runs in its own SBCL process on a disjoint CPU affinity set. A
local migration ring is optional. These islands are on the same execution host.
Run the project command on the host where the environments and dependencies
are installed.

Before a training run, a separate process loads BES and the selected Python
interpreter, constructs the requested environment or loads the offline data,
and evaluates one policy. An environment rollout is capped at four steps;
the CAGE2 check crosses the fixed opening and exercises a policy decision.
DAgger also checks teacher row collection. The probe checks configured dimensions
and the action contract, writes `island-0/smoke.log`, and exits. Its
checkpoint and score are unused by training. A pass starts the requested
training automatically. A failure records the startup log and sends no
training work to any island.

Each island writes `train.log`, `fitness.csv`, and its own checkpoint directory.
**Save best checkpoints** requests a save at the next completed generation.
**Stop and save** requests graceful cancellation and saves each available
best Team. `project status` can be run after reopening the project. It
reports the latest training and historical-best fitness separately, by
stage and island. Official full validation remains separately labelled.

## Live dashboard and benchmark figures

Use `d` in the project menu or run `bash scripts/bes-project dashboard PROJECT`.
The trainer opens a read-only dashboard on a local port. For an SSH checkout,
forward the displayed port to the local browser. Filter by agent, stage, run
and island and choose generation or elapsed time. The browser polls every
2.5 seconds while live refresh is enabled. Fitness, historical fitness,
population structure and accepted promotion totals have separate panels.
Older logs still provide their existing fitness columns. Download the full
CSV from any island.

**Best policy structure** opens the selected island's latest saved incumbent.
After the initial best is published, only a changed best triggers another
render. Saving the same best or updating generation fitness leaves the SVG in
place. The dashboard renders in a separate worker and keeps the last image
visible while a new version is prepared. Rapid promotions can coalesce into
the newest available graph. This view shows stored connections from the
serialized Root Team, with JSON and SVG downloads. Use the benchmark replay
for observed execution paths. Older runs can show their last saved graph.

Completed Extreme or empirical-pruning evaluations are discovered from the
project output. The dashboard verifies episode counts and cell means before
drawing score, return distribution, tail-risk and available action summaries.
Results retain their own root, protocol and horizon. Use `f` or
`bash scripts/bes-project attach PROJECT evaluation DIRECTORY` to add a
completed evaluation folder with a completion marker and episode data.

Attach a portable benchmark report with `f` or
`bash scripts/bes-project attach PROJECT report DIRECTORY`. The dashboard
serves the chosen folder with its existing relative assets and links to its
score, capability, action, feature, structure, replay, hops and latency views
where present. These figures retain the report's original cohort and
denominators. The training generation log supplies fitness and recorded
population structure. Decision-level figures use the archived evaluation
or report data. Attaching a report creates a reference and leaves its plots
and data in the report folder.

## CLI example

```bash
bash scripts/bes-project new /path/to/work demo --agent cartpole
bash scripts/bes-project train /path/to/work/demo --agent cartpole \
  --backend gymnasium --environment CartPole-v1 --python /path/to/venv/bin/python \
  --obs 4 --actions 2 --cpus 1 --islands 1 --population 4 --generations 1
bash scripts/bes-project status /path/to/work/demo
```

For a custom bridge use `--backend custom --module package_name` and the
registered `--environment` ID. Use `--preflight-only` for a probe without
training. The same interface is available through `scripts/bes-search project`.
Use `--parameters FILE.json` to override population and mutation settings by
name. Every run writes `parameters.json` with the resolved keys and values.
For example, `{"population-size": 160, "migration-interval": 25}`.

Use the installed ASDF dependencies or set `BES_ASDF_DEPENDENCIES`. The
orchestrator requires Python 3.11 or later, SBCL and Linux CPU affinity tools.
The selected environment's Python installation may be a separate virtualenv.
