"""Train the six-bit multiplexer and package a local interactive trace."""
import argparse
import json
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parent
SBCL = ["sbcl", "--noinform", "--no-sysinit", "--no-userinit", "--script"]


def demo(seed, generations, population):
    cmd = SBCL + [str(ROOT / "examples/mux.lisp"), str(seed), str(generations), str(population)]
    text = subprocess.check_output(cmd, text=True)
    history, cases = [], []
    for line in text.splitlines():
        tag, *v = line.split()
        if tag == "GEN":
            history.append([float(x) for x in v])
        elif tag == "CASE":
            if int(v[0]) != len(cases):
                raise ValueError("Cases out of sequence")
            cases.append(dict(label=int(v[1]), path=[]))
        elif tag == "TEAM":
            cases[-1]["path"].append(dict(team=int(v[0]), winner=int(v[1]), bids=[]))
        elif tag == "BID":
            cases[-1]["path"][-1]["bids"].append([int(v[0]), float(v[1]), v[2], int(v[3])])
        elif tag == "OUT":
            cases[-1]["out"] = int(v[0])
        else:
            raise ValueError(f"Unexpected output from Lisp: {line}")
    if len(history) != generations or len(cases) != 64:
        raise ValueError("Incomplete trace")
    if sum(c["out"] == c["label"] for c in cases) != history[-1][1]:
        raise ValueError("Trace disagrees with training score")
    return dict(seed=seed, population=population, history=history, cases=cases)


def render(data, output):
    template = (ROOT / "web/replay.html").read_text(encoding="utf-8")
    page = template.replace("/*RUN_DATA*/null", json.dumps(data, allow_nan=False))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(page, encoding="utf-8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--generations", type=int, default=100)
    parser.add_argument("--population", type=int, default=128)
    parser.add_argument("--output", type=Path, default=Path("runs/replay.html"))
    args = parser.parse_args()
    result = demo(args.seed, args.generations, args.population)
    render(result, args.output)
    _, score, _, teams, learners, instructions, *_ = result["history"][-1]
    print(f"{score:.0f}/64 training cases correct | {teams:.0f} teams | "
          f"{learners:.0f} learners | {instructions:.0f} instructions")
    print(args.output.resolve())
