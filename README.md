# BES Showcase

**Evolve small programs, then follow a decision from input to action.** This edition
of BES demonstrates Tangled Program Graphs (TPG) with a Common Lisp engine,
a Python environment adapter and a local interactive viewer.

[Quick start](#quick-start) · [Online training](#online-training) · [Inside a decision](#inside-a-decision) · [Source guide](#source-guide)

![A six-bit multiplexer example showing the input, learning curve and actual bids along the winning path](docs/multiplexer.png)

*Example from the built-in toy task. The viewer is generated from a fresh run. All 64 cases are training cases.*

## Quick start

Use Linux or WSL with SBCL 2.2+ and Python 3.10+. On Ubuntu, install the tools with
`sudo apt install sbcl python3 make`. No downloads or external services are needed during the demo.

```sh
make test
python3 demo.py
```

Open **`runs/replay.html`** locally after training.
Choose **Longest path**, then flip a blue address bit. Watch which learner wins,
whether its target is another team, and where the path ends. The two address bits
select one of four data bits. A correct decision returns the selected bit.

```sh
python3 demo.py --seed 7 --population 64 --generations 50 --output runs/second.html
```

The viewer contains the bids collected for all 64 inputs by the final graph.
Changing the input selects the matching trace. It works offline and contains no
network calls. The counters cover the entire reachable graph, while the path
lists only the teams visited for the current input.

## Online training

For a sequential example, install Gymnasium into a virtual environment.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "gymnasium>=1,<2"
python cartpole.py --generations 10 --population 24 --episodes 2
```

Python owns CartPole-v1. A persistent SBCL process evolves the population
and returns one discrete action per observation. Within a generation, every
candidate starts from the same set of episode seeds. These seeds change in
the next generation. The terminal shows training returns and graph sizes.
This example ends after the requested generations and keeps models in memory.

## Inside a decision

1. Every learner in the current team runs a small register program. Registers start at zero.
2. Register zero supplies the bid. The highest bid wins, with ties resolved by learner order.
3. A winner either returns a discrete action or routes the same observation to another team.
4. Several paths can reuse one team. Mutation edits cloned roots and leaves shared targets intact.

The example trainer keeps the top quarter of the population and fills the other
slots with mutated children. It can edit instructions, perturb constants,
change team membership and redirect actions. This compact trainer uses
single-winner routing and discrete actions. It ships without pretrained policies,
external datasets or benchmark claims.

## Source guide

| Component | Entry point |
| --- | --- |
| Register machine | [Instruction encoding](src/instruction.lisp) · [Interpreter](src/program.lisp) |
| Bids and routing | [Learner](src/learner.lisp) · [Graph traversal](src/team.lisp) |
| Evolution | [Parameters](src/config.lisp) · [Mutation](src/mutation.lisp) · [Generation loop](src/evolve.lisp) |
| Examples | [Multiplexer](examples/mux.lisp) · [Online interface](examples/online.lisp) · [CartPole](cartpole.py) |
| Visualization | [Trace collector](demo.py) · [Viewer](web/replay.html) |

To add a task in Lisp, load `load.lisp` in a fresh SBCL process. Pass a function
of `(team generation)` to `cl-tpg:evolve` and set `:observations` and `:actions`.
The function must return a scalar fitness to maximize. Call
`cl-tpg:execute-team` with a simple double-float vector of the configured length.
Its result is a zero-based action ID.

## Distribution

Run `make audit` from a Git checkout after staging changes to check the release
file list. Review diffs and history as well. Local output is ignored by default.
See [NOTICE.md](NOTICE.md) for attribution and [LICENSE](LICENSE) for GPLv3.
