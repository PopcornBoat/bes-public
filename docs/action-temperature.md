# CAGE2 action exploration

In BES choose Online → Custom → Cage2-b_line-100-v0 or Cage2-meander-100-v0 → Action exploration. Use cage2_bridge, 62 inputs, 36 semantic actions. Choose the separate parent selector and a feedback window. The default off leaves normal training unchanged.

| Arm | Action exploration | Parent selection |
| --- | --- | --- |
| A | control, deterministic paired replay | control |
| B | rank | control |
| C | bid | control |
| D | hybrid | control |
| E | hybrid | adaptive-islands |

Control uses the original parent pool with instrumentation. B samples a feasible first proposal by softmax over negative zero-based ranks. C samples one local winner per visited team with cost 5 × (max bid − bid) / max(range, 1e−9) and retains the remaining local order. Ties can explore. This generates a new Top 8 and can expose previously omitted actions. D and E apply B to C's resulting ranking. The existing Controller always resolves the final list, including the configured Decoy schedule and Restore restriction.

## From a paired probe to a deployable graph

Each generation and island probes the frozen incumbent on one fresh seed, with one uniformly drawn post-opening step. The policy is greedy before and after that step. Baseline and trial share seed, input, mask and ranking at the intervention. The bridge verifies delivery. A repeats the greedy rollout. The sampler has its own RNG. Population fitness, admission, racing, validation and deployment always execute the unmodified deterministic decision procedure.

After each complete action window the mean paired gain and its sample standard error control temperature. A gain over one SE cools by 0.85, clear harm or only losses and ties cools by 0.75, all ties heat by 1.25, and mixed uncertain feedback heats by 1.05. Bounds are 0.35–4, initial T is 1.5. These are experimental tuning choices. Parent temperature in E has independent feedback. Fresh experimental warm starts pair the training stream by search seed plus island index. The imported official racing and promotion cursors remain intact. Probe seed namespace 9 is separate. When resuming, use a fresh search seed to avoid repeating probes.

A positive delivered change proposes a native conditional learner on a deep copy. Two current categorical inputs are selected greedily for low activation on other baseline frames. A terminal insertion falls back to root if the team is full. The generated graph must win Top 1 and reproduce the concrete action, then replay greedily from the start with the same first concrete change and positive full return. This is a discovery check on the same seed. A single best pending graph per incumbent version can join the next regular admission batch under the action-temperature lane. Standard independent tournaments, evidence anchors and promotion requirements apply. No online lookup, temperature or additional policy input is saved. A changed incumbent invalidates pending proposals. Stopping preserves the usual best checkpoint and resets pending work and temperatures on resume.
