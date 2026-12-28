# BES · Multi-Stage TPG Trainer

BES evolves **Tangled Program Graphs** for discrete decision problems.
Train from a dataset or environment rewards, distribute a population across islands,
inspect the best graph during training and evaluate a pruned copy.

[Project guide](docs/project-trainer.md) · [Parent selection](docs/adaptive-rank-islands.md) · [Action exploration](docs/action-temperature.md) · [CAGE2 and optimization](docs/cage2.md)

```mermaid
flowchart LR
    Data[Labelled data] --> Offline[Offline]
    Offline --> D[DAgger]
    D --> O[Online evolution]
    Env[Gymnasium or custom environment] --> O
    O --> G[Best policy graph]
    G --> E[Optional bundle optimization]
    E --> P[Prune a copy]
    G --> P
    P --> V[Evaluate and compare]
```

Each learner runs a register program and bids for control within a team. The winning
learner selects an action or redirects execution to another team. A shared subgraph
can serve multiple routes. The CAGE2 adapter also supports ranked semantic proposals
and a stateful Controller that resolves them into concrete actions.

## Install

Use Linux or WSL, Python 3.11 or newer, SBCL, and a Quicklisp installation.
The core system is defined in [cl-tpg.asd](cl-tpg.asd). Install its Lisp dependencies
once. Adjust the Quicklisp path if necessary.

```bash
sudo apt install sbcl python3-venv git util-linux emacs graphviz tmux
python3 -m venv .venv
source .venv/bin/activate
python -m pip install numpy gymnasium
sbcl --no-userinit --non-interactive --load "$HOME/quicklisp/setup.lisp" \
  --eval '(ql:quickload (list :usocket :alexandria :bordeaux-threads :lparallel :py4cl2))'
bash scripts/bes-doctor
```

For nonstandard installations, set `BES_ASDF_DEPENDENCIES` to the directory tree
containing the Lisp dependencies and `BES_PYTHON_VENV` to the virtual environment.
Use a fresh shell without an unrelated `CL_SOURCE_REGISTRY`. The optional CAGE
environments require separately installed simulators and registration modules.

## Open the trainer

```bash
bash scripts/bes-project
```

In Emacs, use **C-c C-c** to open the project menu. Choose a parent directory,
project name and agent names. Select a stage, set the environment and resources,
then start training. The trainer checks the pipeline with a short startup run
before launching the requested work. The same operations are available from the CLI.

### Train directly on CartPole

```bash
source .venv/bin/activate
bash scripts/bes-project new "$HOME/bes-projects" balance --agent cartpole
project="$HOME/bes-projects/balance"
bash scripts/bes-project train "$project" --stage online --agent cartpole \
  --backend gymnasium --environment CartPole-v1 --python "$VIRTUAL_ENV/bin/python" \
  --obs 4 --actions 2 --cpus 1 --islands 1 --population 32 --generations 50
```

In a second terminal, open the printed local URL.

```bash
bash scripts/bes-project dashboard "$HOME/bes-projects/balance"
```

The [dashboard](scripts/bes_dashboard.py) reads island fitness, promotion events,
population structure and selection telemetry. It refreshes the graph when a new best
is saved. The project owns its datasets, logs, checkpoints and metrics. Resume
starts a new population from saved best graphs. It does not reconstruct an
interrupted population or its random streams.

### Train from observations and labels

```bash
bash scripts/bes-project new "$HOME/bes-projects" logic --agent xor
project="$HOME/bes-projects/logic"
printf '%s\n' '(((0 0) 0 0 nil nil) ((0 1) 1 0 nil nil) ((1 0) 1 0 nil nil) ((1 1) 0 0 t nil))' > "$project/datasets/xor/train.lisp"
bash scripts/bes-project train "$project" --stage offline --agent xor \
  --dataset "$project/datasets/xor/train.lisp" --obs 2 --actions 2 \
  --cpus 1 --islands 1 --population 16 --generations 10
```

Each row has an observation list, an action, a reward, a termination flag and a
truncation flag. See [dataset.lisp](dataset.lisp) for the semantic stream format.

## System map

| Component | Implementation |
| --- | --- |
| Bid programs and routing | [Instructions](instruction.lisp), [programs](program.lisp), [learners](learner.lisp), [teams](team.lisp) |
| Search | [Evolution loop](main.lisp), [mutation](mutation.lisp), [migration](migration.lisp), [selection](rank-selection.lisp) |
| Imitation and DAgger | [Teacher](teacher.lisp), [evaluation](official-guided.lisp), [admission](official-admission.lisp) |
| Online learning | [Gym interface](gym.lisp), [action exploration](action-temperature.lisp), [specialist generation](active-specialist-online.lisp) |
| Policy execution | [Actions](action.lisp), [Controller](controller.lisp), [checkpoint I/O](checkpoint.lisp) |
| Post-training | [Extreme optimization](scripts/bes_extreme/search.py), [route compilation](scripts/tpg_compilation/compile.py), [effective code](effective-code.lisp), [empirical pruning](scripts/tpg_research/empirical_prune.py) |
| Operator tools | [Emacs](emacs/tpg-project.el), [project manager](scripts/bes_project.py), [graph analysis](scripts/tpg_research/visualize_tpg.py) |

## Tests and distribution

```bash
bash scripts/bes-test --core
BES_TEST_PYTHON="$VIRTUAL_ENV/bin/python" python -m unittest discover -s tests
python -m unittest discover -s scripts/tpg_research
```

The last suite enables its Lisp integration case when `CL_SOURCE_REGISTRY` is set
to the current source and dependencies. Use trusted project inputs and bundles.
Keep runtime files outside this checkout. The repository distributes the trainer,
tests and tools. Supply your own datasets, simulator installations, graphs,
and evaluation records. See [NOTICE](NOTICE.md) and [GPLv3](LICENSE).
