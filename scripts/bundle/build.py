"""Construct a self-contained runtime from the trainer and user-owned graphs."""
import inspect
import re
import shutil
import subprocess
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]


def initialize(staging, env):
    from CybORG import CYBORG_VERSION, CybORG
    from bes_extreme.evaluate import HOSTS, SUPPORT, sha

    simulator = Path(inspect.getfile(CybORG)).resolve().parent
    official = simulator / "Evaluation/evaluation.py"
    code = staging / "code"
    (code / "scripts").mkdir(parents=True)
    (code / "agreements").mkdir()
    (staging / "support").mkdir()
    asd = ROOT / "cl-tpg.asd"
    # Copy only actual ASDF components. Never glob a project directory for Lisp files.
    for name in re.findall(r'\(:file "([a-z0-9-]+)"\)', asd.read_text()):
        shutil.copyfile(ROOT / f"{name}.lisp", code / f"{name}.lisp")
    for name in ("cl-tpg.asd", "agreements/cage2-v1.ini", "LICENSE", "NOTICE.md"):
        shutil.copyfile(ROOT / name, code / name)
    for name in (*SUPPORT, "09-full-validation-agent.lisp"):
        shutil.copyfile(HERE / "support" / name, staging / "support" / name)
    shutil.copyfile(HERE / "full_agent_validation.py", code / "scripts/full_agent_validation.py")
    shutil.copyfile(HERE / "validate.py", staging / "validate.py")
    # Ask the Controller for the public default, in host order.
    expression = """(let ((schedule (cage2-controller-decoy-schedule
                                    (make-cage2-controller :decoy-order-profile :bline-cardiff-global))))
        (loop for i from 1 to 10 do
          (format t "~&ORDERS ~D~{ ~D~}~%" i (loop for (host option) in schedule
                                                  when (= i host) collect option))))"""
    lines = subprocess.check_output(
        ["sbcl", "--noinform", "--non-interactive", "--eval", "(require :asdf)",
         "--eval", "(asdf:load-system :cl-tpg)", "--eval", "(in-package :cl-tpg)",
         "--eval", expression], cwd=ROOT, env=env, text=True).splitlines()
    rows = [list(map(int, s.split()[1:])) for s in lines if s.startswith("ORDERS ")]
    if [r[0] for r in rows] != list(range(1, len(HOSTS)+1)):
        raise ValueError("Could not read the Controller schedule")
    revision = subprocess.run(["git", "-C", str(simulator), "rev-parse", "HEAD"],
                              capture_output=True, text=True)
    return dict(version=CYBORG_VERSION, cyborg_commit=revision.stdout.strip() or "unversioned",
                official_script_sha256=sha(official), controller_sha256=sha(code / "controller.lisp"),
                input_sha256={}, fixed_opening=[51, 116, 55], decoy_resolution="ranked-decoy-hosts",
                table={host: row[1:] for host, row in zip(HOSTS, rows)})
