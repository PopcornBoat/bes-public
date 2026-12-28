# CAGE2 pipeline

The Python environment, registration module and simulator are external dependencies.
Use a trusted installation of the CAGE2-compatible CybORG evaluator. For training,
the Gymnasium bridge must register the requested environment, implement the
[agreement](../agreements/cage2-v1.ini), supply 52 observation values plus ten
scan-state values and report the executed concrete action. The application checks
the bridge contract before starting the population.

## Training

Use the Python interpreter containing the custom bridge. In a new project,
create an agent for each policy you plan to train. You can start directly with
online evolution for a supported task.

```sh
bash scripts/bes-project new "$HOME/bes-projects" defense --agent bline --agent meander
project="$HOME/bes-projects/defense"
bash scripts/bes-project train "$project" --stage online --agent bline \
  --backend custom --module cage2_bridge --environment Cage2-b_line-100-v0 \
  --obs 62 --actions 36 --python "$VIRTUAL_ENV/bin/python" \
  --cpus 1 --islands 1 --population 8 --generations 1 --preflight-only
```

Remove `--preflight-only` to train. Use `Cage2-meander-100-v0` for the other
expert. The DAgger stage uses a heuristic teacher and mixed rollouts. The online
stage uses environment rewards. Use `--checkpoint FILE` for compatible warm starts.
Parent selection and terminal action exploration have independent controls.
For the optional experiment launchers set `BES_B_LINE_CHECKPOINT` or
`BES_MEANDER_CHECKPOINT` to your own file.

## Assemble a complete agent

Run the CLI in the environment with CybORG installed. The standard bundle needs
three user-supplied graphs. The post-opening classifier must carry the
`:cage2-post-opening-opponent-classifier` protocol, 62 inputs and three atomic outputs
0, 1 and 2 for B-line, Meander and Sleep. It runs once after the fixed opening.
Expert graphs must be stateless, fixed-order, 62-input Semantic-36 policies.
See the [router contract](../scripts/bundle/support/00-post-opening-router.lisp)
and [expert loader](../scripts/bundle/support/01-expert-dispatch.lisp).

```sh
bash scripts/bes-project assemble "$project" candidate \
  --router "$ROUTER" --bline "$BLINE" --meander "$MEANDER"
bundle="$project/checkpoints/bundles/candidate"
bash scripts/bes-search validate "$bundle" --verify-scheduler
bash scripts/bes-search validate "$bundle" "$project/evaluation-smoke" --episodes 2 --seed 1
```

Assembly copies the current ASDF components and evaluator into the project.
Pass `--template DIRECTORY` to reuse a trusted compatible runtime. The default
uses the public Cardiff schedule with ranked Decoy hosts. When the deployment
profile differs from training, the expert loader issues a warning. Evaluate
the entire bundle under the new protocol before comparing performance.
The smoke command checks execution across the three horizons and opponents.
Training or evaluating third-party code should be done in an isolated environment.

## Analyze, compile and optimize

- `bash scripts/bes-search analyze --code "$PWD" --checkpoint "$BLINE" --output "$project/graph" --mode full` renders the stored graph. Supply optional matching trace descriptors for activation views. Graphviz is required.
- `bash scripts/bes-search compile-routes --help` lists options for compiling your own observation-to-ranking catalogue. The compiler rejects incompatible rows, reloads the result and checks the rankings.
- `bash scripts/bes-project tool "$project" intron "$BLINE" --cpus 1` writes a separate pruned copy. Empirical pruning estimates coverage on sampled rollouts. Unvisited branches may still be reachable on other inputs.
- `bash scripts/bes-search extreme-optimize --bundle "$bundle" --output "$project/search" --plan-only` prints the estimated interaction budget. Set `--max-transitions` to bound a run. The search can vary host-local option orders and graph decisions. Holdout roots must be separate from the selection root.
- Use `python scripts/tpg_research/empirical_prune.py --help` to inspect the coverage, smoke and holdout options before starting a pruning run.

All metrics, plots, generated graphs and checkpoint inputs belong to the local project.
The public distribution contains no trained agents or experiment logs.
