# Adaptive rank selection in BES

Choose **Online → Gymnasium or Custom → Parent selection** in `bash scripts/bes-project`.
Selection is local to a training worker. Checkpoint execution, learner bids,
Controller resolution, mutation and official promotion retain their current interfaces.
A checkpoint carries no sampling temperature.

| Menu and CLI | Probability | Roles | Feedback changes T |
|---|---|---|---|
| legacy | existing parent pool | none | no |
| control (A) | existing parent pool | balanced | no |
| fixed (B) | rank | balanced | no |
| adaptive (C) | rank | balanced | yes |
| fixed-islands (D) | rank | heterogeneous | no |
| adaptive-islands (E) | rank | heterogeneous | yes |

Legacy remains the default. A–E use the same instrumented evaluation protocol.
Gym dispatches the same episode seeds to each candidate in a generation.
Training, feedback and the pilot's two post-training sets have disjoint seed ranges.
The original Gym mode draws a new seed for each rollout, so compare E to A.
CAGE2 retains its official streams and uses completed official candidate outcomes.
Offline search and DAgger do not accept these controls.

## Run a project

Use an installed BES runtime with SBCL, the project dependencies and a Gymnasium Python.
The example assumes at least six available CPUs.

```bash
bash scripts/bes-project new "$HOME" rank-demo --agent cart
bash scripts/bes-project train "$HOME/rank-demo" --agent cart \
  --environment CartPole-v1 --python "$BES_PYTHON_VENV/bin/python" \
  --obs 4 --actions 2 --islands 4 --cpus 4 --population 32 \
  --parent-selection adaptive-islands --feedback-window 8 \
  --monitor-episodes 8 --generations 50 --audit-offspring
bash scripts/bes-project dashboard "$HOME/rank-demo"
```

Run the dashboard in a second terminal. `--migration` enables the existing directed ring.
The project worker checks the sender's outgoing arc. The previous test of the receiver's
outgoing arc silently rejected directed rings with more than two members.
`--role-rotation` rotates role assignment across replicates. A single island is balanced,
two use cold/hot, three use cold/balanced/hot, larger groups repeat cold/balanced/hot/balanced.
Initial T and allowed bands are 0.12 [0.07, 0.20], 0.38 [0.24, 0.60], 1.25 [0.72, 2.40].

## Interpretation

After ordinary survivor selection, score ties receive a common midpoint rank on [0,1].
Rebuild the root list on every draw. Roots without current scores retain their original
absolute probability, including newborn roots. Within the scored pool, blend the prior
probability q with normalized weights proportional to q × exp(−rank/T). Evidence-anchor
multiplicity enters once through q. Limit the mixture to 90% and reduce it when needed
to keep effective parent count at least min(0.30 × scored count, ESS(q)).
The top-decile measure splits ties at the live boundary. The adaptive controller never
changes survival eligibility or uses an annealing schedule.

Every complete window triggers at most one update. A gain divides T by 1.2, a stall
multiplies by 1.2, a stall with low diversity multiplies by 1.5, a gain with low diversity
holds T, and isolated low diversity multiplies by 1.15 once per low episode.
A stall requires three completed non-winning comparisons. Missing results do not count.
Gym compares the last generation champion to a frozen monitoring graph on paired fresh
episodes. Improvement must exceed one standard error. Set `--monitor-episodes 0` to disable
that comparison. A perfect pair of CartPole-v1 batches holds T. The monitor does not
select the saved best. Official-online accepts feedback from current-version paired
rejections and positive final promotions. Its feedback does not run extra official races.

For discrete stateless policies, the first 64 eligible decision inputs, up to four per
rollout, form an island-local probe bank. At half and full windows sample up to 24
survivors, minimum eight. Compare pairwise action disagreement. CAGE2 replays the
pre-action Controller snapshot and logs Top-1 separately. The median of the first
three complete windows sets the local diversity baseline. Two consecutive values
at or below max(0.01, 0.4 × baseline) mark low diversity. A value at or above
max(0.02, 0.65 × baseline) clears it. Missing probes stay missing. Recurrent and
shared multi-agent observations skip this probe. Probe distances depend on the bank
and do not measure return or causal effect.

## Monitoring and recovery

Each island keeps `selection.csv`, `temperature-events.jsonl`, and an atomically
published `selection-state.json`. The live chart joins completed records by generation.
The reason is the most recent feedback condition, including on fixed controls.
The scored ESS, actual distinct parents, top-decile mass, unscored fraction, largest
maternal family, migration counts and action disagreement have different denominators.
Migration metrics track arrival, survival of the current selection and immediate parent use.
Optional offspring audit compares the first four parent–child pairs per window
on the stored bank without environment interaction. Missing observations stay blank.
Population and monitor step counts exclude startup probes, CAGE2 reference evaluation,
asynchronous racing, validation, and post-training tests.

Resume reconstructs a population from the saved best and resets feedback.
For instrumented Gym the old training return belongs to a previous rotating batch.
The new segment re-evaluates the loaded graph on its new shared batch. The original
run stays intact. Fixed-reference and official protection checks remain in place.
Resuming a step-bounded pilot requires a separate explicit generation limit.
