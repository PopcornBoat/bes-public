"use strict";

const element = (id) => document.getElementById(id);
const COLORS = ["#14796a", "#315c9d", "#ad4d22", "#835596", "#4c6c1c", "#196f85"];
const FAMILIES = ["Analyse", "Remove", "Restore", "Decoy"];
const HOSTS = ["Global", "Defender", "Enterprise0", "Enterprise1", "Enterprise2",
               "Op_Server0", "User0", "User1", "User2", "User3", "User4"];
const RED = { B_lineAgent: "B-line", RedMeanderAgent: "Meander", SleepAgent: "Sleep" };
const FITNESS = [
  ["generation_best", "Generation best", ""],
  ["population_mean", "Population mean", "6 4"],
  ["population_median", "Population median", "2 3"],
  ["population_worst", "Population worst", "10 5"]
];

let overview = null;
let training = {};
let evaluation = null;
let evaluationID = null;
let busy = false;
let graphRequest = 0;
let graphScope = "";

function add(parent, tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  parent.append(node);
  return node;
}

function svgNode(parent, tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  parent.append(node);
  return node;
}

function text(id, value) { element(id).textContent = value; }

function options(id, pairs, defaultValue) {
  const input = element(id);
  const signature = JSON.stringify(pairs);
  if (input.dataset.options === signature) return;
  input.dataset.options = signature;
  const selected = input.value;
  input.replaceChildren(...pairs.map(([value, label]) => new Option(label, value)));
  if (pairs.some(([value]) => value === selected)) input.value = selected;
  else if (defaultValue !== undefined) input.value = defaultValue;
  input.disabled = !pairs.length;
}

function link(parent, label, path) {
  const anchor = add(parent, "a", label);
  anchor.href = path;
  return anchor;
}

function display(number) {
  return Number.isFinite(number) ? new Intl.NumberFormat("en", {maximumFractionDigits: 4}).format(number) : "—";
}

async function fetchJSON(path) {
  const response = await fetch(path);
  const payload = await response.json().catch(() => null);
  if (!response.ok) throw new Error(payload?.error || ("HTTP " + response.status));
  return payload;
}

function range(minimum, maximum, fixedZero = false) {
  if (minimum === maximum) {
    const wiggle = Math.max(0.01, Math.abs(minimum) * 0.05);
    return [minimum - wiggle, maximum + wiggle];
  }
  const padding = (maximum - minimum) * 0.07;
  return [fixedZero && minimum === 0 ? 0 : minimum - padding,
          fixedZero && maximum === 0 ? 0 : maximum + padding];
}

function ticksBetween(low, high, integer = false) {
  const typical = (high - low) / 4;
  const power = 10 ** Math.floor(Math.log10(typical));
  const step = power * ([1, 2, 2.5, 5, 10].find((n) => n * power >= typical) || 10);
  const interval = integer ? Math.ceil(step) : step;
  const ticks = [];
  for (let n = Math.ceil(low / interval); n * interval <= high; n++) ticks.push(n * interval);
  return ticks;
}

function lineChart(target, series, heading, axisLabel, integer = false) {
  target.replaceChildren();
  let xMin = Infinity, xMax = -Infinity, yMin = Infinity, yMax = -Infinity;
  for (const stream of series) {
    for (const point of stream.points) {
      if (!point) continue;
      xMin = Math.min(xMin, point.x);
      xMax = Math.max(xMax, point.x);
      yMin = Math.min(yMin, point.y);
      yMax = Math.max(yMax, point.y);
    }
  }
  if (xMin === Infinity) {
    text(target.id, "Waiting for measurements in the selected view.");
    return;
  }
  const [lo, hi] = range(yMin, yMax);
  const width = Math.max(275, target.clientWidth || 630);
  const left = 60, right = width - 19, top = 16, bottom = 183;
  const x = (value) => xMin === xMax ? (left + right) / 2
             : left + (right - left) * (value - xMin) / (xMax - xMin);
  const y = (value) => bottom - (bottom - top) * (value - lo) / (hi - lo);
  const svg = svgNode(target, "svg", {viewBox: "0 0 " + width + " 231", role: "img", "aria-label": heading});
  for (const value of ticksBetween(lo, hi, integer)) {
    svgNode(svg, "line", {x1:left, x2:right, y1:y(value), y2:y(value), stroke:"#e0e9e9"});
    svgNode(svg, "text", {x:left - 8, y:y(value) + 4, "text-anchor":"end"}, display(value));
  }
  const ticks = xMin === xMax ? [xMin] : ticksBetween(xMin, xMax, true);
  for (const tick of ticks) {
    svgNode(svg, "text", {x:x(tick), y:203, "text-anchor":"middle"},
            axisLabel === "Generation" ? display(Math.round(tick)) : display(Math.round(tick)) + " s");
  }
  svgNode(svg, "text", {x:(left + right) / 2, y:227, "text-anchor":"middle"}, axisLabel);
  const legend = add(target, "div", undefined, "legend");
  for (const stream of series) {
    const commands = [];
    let continuation = false;
    let previous = null;
    for (const point of stream.points) {
      if (!point) { continuation = false; continue; }
      commands.push((continuation ? "L" : "M") + x(point.x).toFixed(2) + " " + y(point.y).toFixed(2));
      previous = point;
      continuation = true;
    }
    if (!previous) continue;
    const path = svgNode(svg, "path", {d:commands.join(" "), fill:"none", stroke:stream.color,
      "stroke-width":2.2, "stroke-dasharray":stream.dash || ""});
    svgNode(path, "title", stream.label + " · latest " + display(previous.y));
    const point = svgNode(svg, "circle", {cx:x(previous.x), cy:y(previous.y), r:3, fill:stream.color});
    svgNode(point, "title", stream.label + " · " + display(previous.y));
    const label = add(legend, "span");
    const sample = add(label, "i");
    if (stream.dash) sample.style.backgroundImage =
      "repeating-linear-gradient(to right, " + stream.color + " 0 4px, transparent 4px 6px)";
    else sample.style.backgroundColor = stream.color;
    add(label, "span", stream.label);
  }
}

function selectTraining() {
  const runs = overview.runs;
  const initial = runs.find((run) => run.status === "running" && run.islands.length)
               || runs.find((run) => run.islands.length);
  options("agent", [...new Set(runs.filter((run) => run.islands.length).map((run) => run.agent))]
    .map((id) => [id, overview.agents[id]?.name || id]), initial?.agent);
  const byAgent = runs.filter((run) => run.agent === element("agent").value && run.islands.length);
  options("stage", [...new Set(byAgent.map((run) => run.stage))].map((value) => [value, value]),
    initial?.agent === element("agent").value ? initial.stage : byAgent[0]?.stage);
  const byStage = byAgent.filter((run) => run.stage === element("stage").value);
  options("run", byStage.map((run) => [run.id, run.id + " · " + run.status]),
    (byStage.find((run) => run.status === "running") || byStage[0])?.id);
  const run = byStage.find((run) => run.id === element("run").value);
  options("island", run ? [["all", "All islands"], ...run.islands.map((name) => [name, name])] : [], "all");
  return run;
}

const actionMetrics = {
  action_t:"Action temperature used", action_next:"Next action temperature", action_updates:"Temperature changes",
  action_delta:"Paired return difference", action_changed:"Concrete action changes", action_outside:"Delivered outside original Top 8",
  action_positive:"Positive trials", action_built:"Conditional graphs built", action_replayed:"Positive greedy replays",
  action_submitted:"Sent to admission", action_admitted:"Evidence anchors", action_promoted:"Official promotions",
  action_steps:"Extra environment steps"
};
for (const [key, name] of Object.entries(actionMetrics))
  add(element("action-metric"), "option", name).value = key;
element("action-metric").addEventListener("change", () =>
  showTraining(overview?.runs.find((run) => run.id === element("run").value)));

const rankMetrics = {
  temperature:"Parent temperature", effective_parents:"Effective scored parents",
  migrants_arrived:"Migrant roots received", migrants_survived:"Migrant roots retained",
  migrants_bred:"Migrant roots used as parents", offspring_change:"Parent–child action disagreement",
  unique_parents:"Distinct parents drawn", family_share:"Largest maternal family · fraction",
  action_distance:"Delivered action disagreement", proposal_distance:"Top-1 disagreement",
  top_share:"Top decile probability", unscored_mass:"Unscored pool probability",
  unscored_share:"Observed unscored fraction", rank_mix:"Rank mixture weight",
  limited_share:"Concentration protection rate", monitor_delta:"Latest paired monitor Δ",
  training_steps:"Population environment steps", monitor_steps:"Monitor steps",
  sampling_ms:"Cumulative sampling time (ms)", probe_ms:"Cumulative probe time (ms)"
};
for (const [value, label] of Object.entries(rankMetrics)) {
  add(element("rank-metric"), "option", label).value = value;
}
element("rank-metric").addEventListener("change", () =>
  showTraining(overview?.runs.find((run) => run.id === element("run").value)));

function showTraining(run) {
  const select = element("island").value;
  const islands = Object.entries(training).filter(([name]) => select === "all" || name === select);
  const axis = element("axis").value;
  const axisLabel = axis === "generation" ? "Generation" : "Elapsed time";
  const present = islands.flatMap(([, series]) => series[0] ? [series[0].lisp_universal_time] : []);
  const base = Math.min(...present);
  const streams = (fields, sample = () => true) => islands.flatMap(([name, points], index) =>
    fields.map(([field, label, dash]) => ({
      label: name + " · " + label, color: COLORS[index % COLORS.length], dash,
      points: points.map((point) => Number.isFinite(point[field]) && sample(point, field) ?
        {x: axis === "generation" ? point.generation :
             point.elapsed_seconds ?? point.lisp_universal_time - base, y:point[field]} : null)
    })));

  text("run-status", run?.status || "");
  text("run-details", run ? [run.environment, run.parent ? "Warm-start parent " + run.parent : "",
    run.error].filter(Boolean).join(" · ") : "Training curves appear after the first generation.");
  const mode = islands.find(([, points]) => points.length)?.[1][0]?.mode;
  const generationScore = mode === "offline" || mode === "official-guided" ? "imitation fitness" : "training fitness";
  const summary = element("summary");
  summary.replaceChildren();
  for (const [name, points] of islands) {
    const last = points.at(-1);
    if (!last) continue;
    const tile = add(summary, "div", undefined, "tile");
    add(tile, "span", name + " · Generation " + display(last.generation));
    add(tile, "strong", display(last.generation_best));
    add(tile, "span", "Best " + generationScore + " · historical " + display(last.historical_best));
  }
  const chosen = FITNESS.filter(([key]) => element("show-" + key).checked);
  lineChart(element("fitness"), streams(chosen), "Per-generation " + generationScore, axisLabel);
  const official = ["official-guided", "official-online"].includes(mode);
  const historical = [["historical_best", "Historical fitness", ""]];
  const ordinary = [["historical_best", "Provisional / imported / legacy", "5 4"]];
  const confirmed = [["historical_best", "Stage-4 incumbent", ""]];
  const history = official ? [
    ...streams(ordinary, (p) => p.incumbent_stage !== "promotion-stage-4"),
    ...streams(confirmed, (p) => p.incumbent_stage === "promotion-stage-4"),
  ] : streams(historical);
  text("historical-note", official ?
    "Incumbent fitness can change protocol at promotion. The confirmed series is the 100-step score." :
    "Incumbent metric recorded by the selected training run.");
  lineChart(element("historical"), history, "Historical fitness", axisLabel);
  const metric = element("complexity").value;
  const complexity = streams([[metric, element("complexity").selectedOptions[0].textContent, ""]]);
  element("complexity-card").hidden = !complexity.some((series) => series.points.some(Boolean));
  if (!element("complexity-card").hidden) lineChart(element("complexity-plot"), complexity, "Population complexity", axisLabel, true);
  const promotions = streams([["promotion_total", "Promotion total", ""]]);
  element("promotion-card").hidden = !promotions.some((series) => series.points.some(Boolean));
  if (!element("promotion-card").hidden) lineChart(element("promotion"), promotions, "Accepted promotion totals", axisLabel);

  const probes = islands.map(([name,rows]) => [name,[...rows].reverse().find(p => p.action_mode)])
    .filter(([,p]) => p);
  element("action-card").hidden = !probes.length;
  if (probes.length) {
    const k = element("action-metric").value;
    lineChart(element("action-plot"), streams([[k,actionMetrics[k],""]]), actionMetrics[k], axisLabel);
    text("action-note", probes[0][1].action_mode + " · Exploration is isolated from population fitness and official evaluation.");
    const cards = element("action-summary");
    cards.replaceChildren();
    for (const [name,p] of probes) {
      const tile = add(cards,"div",undefined,"tile");
      add(tile,"span",name+" · G"+p.generation+" · "+p.action_reason);
      add(tile,"strong","T "+display(p.action_t)+" → "+display(p.action_next)+" · Δ "+display(p.action_delta));
      add(tile,"span",p.action_changed+" changed · "+p.action_outside+" outside Top 8");
      add(tile,"span",p.action_positive+" positive · "+p.action_built+" built · "+p.action_replayed+" replayed");
      add(tile,"span",p.action_submitted+" submitted · "+p.action_admitted+" anchors · "+p.action_promoted+" promoted");
      add(tile,"span",p.action_steps.toLocaleString()+" extra steps");
    }
  }
  const latest = islands.map(([name, series]) => [name, [...series].reverse().find(p => p.selection)])
    .filter(([, p]) => p);
  element("rank-card").hidden = !latest.length;
  if (latest.length) {
    const metric = element("rank-metric");
    for (const opt of metric.options) {
      opt.disabled = !islands.some(([, rows]) => rows.some(p => Number.isFinite(p[opt.value])));
    }
    if (metric.selectedOptions[0]?.disabled) metric.value = "effective_parents";
    if (!latest.some(([, p]) => Number.isFinite(p.temperature)) && metric.value === "temperature")
      metric.value = "effective_parents";
    const key = metric.value;
    lineChart(element("rank-plot"), streams([[key,rankMetrics[key],""]]), rankMetrics[key], axisLabel);
    text("rank-note", latest[0][1].selection +
      " · Latest complete window shown between updates. Blank values indicate unavailable evidence.");
    const cards = element("rank-summary");
    cards.replaceChildren();
    for (const [name,p] of latest) {
      const tile = add(cards, "div", undefined, "tile");
      add(tile, "span", name + " · " + p.role + " · G" + p.generation);
      add(tile, "strong", (p.temperature == null ? "Control" : "T " + display(p.temperature)) + " · " + p.reason);
      add(tile, "span", p.unique_parents + " parents / " + p.draws + " draws · " + p.probe_count + " probes");
      add(tile, "span", (p.training_steps + p.monitor_steps).toLocaleString() + " population + monitor steps");
    }
  }
  const downloads = element("downloads");
  downloads.replaceChildren();
  if (run) for (const [name] of islands) {
    const url = "api/fitness?" + new URLSearchParams({id:run.id, island:name});
    const anchor = link(downloads, name + " fitness CSV", url);
    anchor.download = run.id + "-" + name + ".csv";
    if (probes.some(([id]) => id === name))
      link(downloads, name + " action CSV", url.replace("api/fitness", "api/actions")).download =
        run.id + "-" + name + "-actions.csv";
    if (latest.some(([id]) => id === name)) {
      link(downloads, name + " selection CSV", url.replace("api/fitness", "api/selection")).download =
        run.id + "-" + name + "-selection.csv";
    }
  }
  text("window-note", run ? "The live view shows the most recent 2,000 generations per island. CSV downloads contain the full run." : "");
}

function bars(target, rows, heading, fullLabel = (row) => display(row.value)) {
  target.replaceChildren();
  if (!rows.length) {
    text(target.id, "No measurements available.");
    return;
  }
  const width = Math.max(275, target.clientWidth || 630);
  const left = Math.min(width * 0.44, Math.max(105, ...rows.map((row) => row.label.length * 7.1 + 13)));
  const right = width - 113, rowHeight = 23;
  const svg = svgNode(target, "svg", {viewBox:"0 0 " + width + " " + (rows.length * rowHeight + 9),
    role:"img", "aria-label":heading});
  const low = Math.min(0, ...rows.map((row) => row.value));
  const high = Math.max(0, ...rows.map((row) => row.value));
  const x = (value) => left + (right - left) * (value - low) / (high - low || 1);
  rows.forEach((row, index) => {
    const y = index * rowHeight + 7;
    const characters = Math.floor((left - 8) / 7.1);
    const label = svgNode(svg, "text", {x:left - 7, y:y + 12, "text-anchor":"end"},
      row.label.length > characters ? row.label.slice(0, characters - 1) + "…" : row.label);
    svgNode(label, "title", row.label);
    const block = svgNode(svg, "rect", {x:Math.min(x(0),x(row.value)), y, height:16,
      width:Math.max(Math.abs(x(row.value)-x(0)), row.value ? 1 : 0), rx:2, fill:row.color || COLORS[0]});
    svgNode(block, "title", row.label + " · " + fullLabel(row));
    svgNode(svg, "text", {x:right + 7, y:y + 12}, fullLabel(row));
  });
}

function semanticLabel(key) {
  const parts = key.split(":").map(Number);
  return parts.length === 2 && HOSTS[parts[0]] && FAMILIES[parts[1]] ?
    HOSTS[parts[0]] + " " + FAMILIES[parts[1]] : key;
}

function showCounts(category, source, formatter) {
  const entries = Object.entries(source || {});
  const n = entries.reduce((total, [, count]) => total + count, 0);
  const data = entries.sort((a, b) => b[1] - a[1]).slice(0, 10)
    .map(([key, count]) => ({label:formatter(key), value:count / n, count}));
  bars(element(category), data, category, (row) =>
    display(row.count) + " · " + (row.value * 100).toFixed(1) + "%");
  if (n) add(element(category), "p", "Top " + data.length + " · " + display(n) + " recorded entries");
}

function showEvaluation() {
  const selected = evaluation?.cells.find((cell) => cell.key === element("cell").value);
  element("evaluation-data").hidden = !selected;
  if (!selected) {
    text("evaluation-note", "Completed official tool evaluations appear here after verification.");
    return;
  }
  const red = (key) => RED[key] || key;
  text("evaluation-note", "Root " + (evaluation.root ?? "unknown") + " · " + evaluation.protocol +
    " · Sum of cell means " + display(evaluation.total));
  bars(element("cell-scores"), evaluation.cells.map((cell) => ({
    label:red(cell.red) + " · " + cell.horizon, value:cell.mean,
    color:cell.key === selected.key ? COLORS[1] : COLORS[0],
  })), "Mean return by opponent and horizon");
  const edges = evaluation.edges;
  bars(element("distribution"), selected.counts.map((count, index) => ({
    label:index === 0 ? "< " + edges[0] : index === edges.length ? "≥ " + edges.at(-1)
      : "[" + edges[index - 1] + ", " + edges[index] + ")",
    value:count, share:count / selected.n
  })), "Distribution of episode returns", (row) =>
    display(row.value) + " · " + (row.share * 100).toFixed(1) + "%");
  text("tail", "n = " + selected.n + " · Worst " + display(selected.worst) +
    " · Worst-decile mean " + display(selected.cvar10) + " · Return < −100: " + selected.below_minus100);
  element("action-charts").hidden = ![selected.proposals, selected.effective, selected.concrete].some(Boolean);
  if (!element("action-charts").hidden) {
    showCounts("proposals", selected.proposals, semanticLabel);
    showCounts("effective", selected.effective, semanticLabel);
    showCounts("concrete", selected.concrete, (id) => evaluation.action_labels?.[id] || "Action #" + id);
  }
  const downloads = element("evaluation-downloads");
  downloads.replaceChildren();
  for (const [file, label, filename] of [["episodes", "Episode returns TSV", "episodes.tsv"],
                                         ["results", "Evaluation summary JSON", "results.json"]]) {
    const url = "api/evaluation-data?" + new URLSearchParams({id:evaluationID, file});
    link(downloads, label, url).download = filename;
  }
}

function showReports() {
  const target = element("report-list");
  target.replaceChildren();
  if (!overview.reports.length) {
    add(target, "p", "Attach a portable benchmark report from the BES project menu to see its figures.");
    return;
  }
  for (const report of overview.reports) {
    const card = add(target, "article");
    const heading = add(card, "h3");
    if (report.url) link(heading, report.name, report.url);
    else heading.textContent = report.name + " · report unavailable";
    const sections = add(card, "div");
    for (const section of report.sections) link(sections, section.name, section.url);
  }
}

function resizeBestGraph() {
  const image = element("graph-image");
  const width = image.naturalWidth;
  const height = image.naturalHeight;
  if (!width || !height) return;
  const fit = Math.min(width, image.parentElement.clientWidth, 460 * width / height);
  image.style.width = fit * Number(element("graph-zoom").value) + "px";
}

async function showBestGraph(run) {
  const request = ++graphRequest;
  element("best-structure").hidden = !run?.islands.length;
  if (!run?.islands.length) return;
  const picked = element("island").value;
  const islands = picked === "all" ? run.islands : [picked];
  options("graph-island", islands.map((name) => [name, name]), islands[0]);
  const island = element("graph-island").value;
  const scope = run.id + "/" + island;
  if (scope !== graphScope) {
    graphScope = scope;
    element("graph-content").hidden = true;
    element("graph-image").removeAttribute("src");
    element("graph-zoom").value = "1";
  }
  const query = new URLSearchParams({id:run.id, island});
  try {
    const result = await fetchJSON("api/best-graph?" + query);
    if (request !== graphRequest) return;
    const ready = result.ready;
    const status = {waiting:"Waiting for the best checkpoint to be saved.",
                    rendering:"Rendering the latest best checkpoint…",
                    failed:"Unable to render the newest best. " + (result.error || "")};
    const details = ready ? [ready.kind + (ready.generation ? " at generation " + ready.generation : ""),
      ready.stage && ready.stage !== "best" ? ready.stage : "",
      ready.fitness == null ? "" : "fitness " + display(ready.fitness),
      display(ready.teams) + " Teams", display(ready.learners) + " Learners",
      display(ready.instructions) + " stored instructions"].filter(Boolean).join(" · ") : "";
    text("graph-note", [details, status[result.state]].filter(Boolean).join(" · "));
    if (ready) {
      query.set("revision", ready.revision);
      const url = "api/best-graph-file?" + query;
      const image = element("graph-image");
      const svg = url + "&format=svg";
      element("graph-content").hidden = false;
      if (image.getAttribute("src") !== svg) image.src = svg;
      element("graph-open").href = svg;
      element("graph-json").href = url + "&format=json";
    }
  } catch (error) {
    if (request === graphRequest) text("graph-note", error.message);
  }
}

async function refresh() {
  if (busy) return;
  busy = true;
  try {
    overview = await fetchJSON("api/project");
    text("project", overview.project);
    document.title = overview.project + " · BES Trainer";
    const run = selectTraining();
    training = run ? await fetchJSON("api/run?" + new URLSearchParams({id:run.id})) : {};
    showTraining(run);
    void showBestGraph(run);
    options("evaluations", overview.evaluations.map((record) => [record.id, record.name]));
    const id = element("evaluations").value;
    if (id !== evaluationID) {
      evaluation = null;
      showEvaluation();
      evaluation = id ? await fetchJSON("api/evaluation?" + new URLSearchParams({id})) : null;
      evaluationID = id;
      options("cell", (evaluation?.cells || []).map((cell) =>
        [cell.key, (RED[cell.red] || cell.red) + " · " + cell.horizon + " steps"]),
        evaluation?.cells.find((cell) => cell.horizon === 100 && cell.red === "B_lineAgent")?.key);
    }
    showEvaluation();
    showReports();
    text("connection", element("live").checked ? "Updated " + new Date().toLocaleTimeString() : "Live refresh paused");
  } catch (error) {
    text("connection", error.message);
  } finally {
    busy = false;
  }
}

for (const [key, label] of FITNESS) {
  const choice = add(element("fitness-choices"), "label");
  const box = add(choice, "input");
  box.id = "show-" + key;
  box.type = "checkbox";
  box.checked = key !== "population_median";
  box.addEventListener("change", () => showTraining(overview?.runs.find((run) => run.id === element("run").value)));
  choice.append(label);
}
for (const name of ["agent", "stage", "run", "evaluations", "live"]) {
  element(name).addEventListener("change", refresh);
}
for (const name of ["axis", "island", "complexity"]) {
  element(name).addEventListener("change", () => showTraining(overview?.runs.find((run) => run.id === element("run").value)));
}
for (const name of ["graph-island", "island"]) {
  element(name).addEventListener("change", () =>
    showBestGraph(overview?.runs.find((run) => run.id === element("run").value)));
}
element("graph-image").addEventListener("load", resizeBestGraph);
element("graph-zoom").addEventListener("input", resizeBestGraph);
element("cell").addEventListener("change", showEvaluation);
window.addEventListener("resize", () => {
  showTraining(overview?.runs.find((run) => run.id === element("run").value));
  showEvaluation();
  resizeBestGraph();
});
refresh();
setInterval(() => { if (element("live").checked) refresh(); }, 2500);
