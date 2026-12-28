"""Write a separate checkpoint with instructions outside the bid slice removed."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


HERE = Path(__file__).resolve().parent


def source_registry(code):
    configured = os.environ.get("BES_ASDF_DEPENDENCIES")
    dependency_trees = [Path(configured)] if configured else [
        Path.home() / "quicklisp/local-projects",
        Path.home() / "quicklisp/dists/quicklisp/software",
    ]

    def directory(path):
        return json.dumps(path.resolve().as_posix().rstrip("/") + "/", ensure_ascii=False)

    trees = " ".join(f"(:tree {directory(path)})" for path in dependency_trees if path.is_dir())
    return f"(:source-registry (:directory {directory(code)}) {trees} :ignore-inherited-configuration)"


def prune(checkpoint, code):
    if not checkpoint.is_file():
        raise ValueError(f"Missing checkpoint: {checkpoint}")
    if not (code / "cl-tpg.asd").is_file():
        raise ValueError(f"Missing cl-tpg.asd in: {code}")

    basename = checkpoint.stem + "-pruned"
    output = checkpoint.with_name(basename + ".lisp")
    table = checkpoint.with_name(basename + "-instructions.tsv")
    for destination in (output, table):
        if destination.exists() or destination.is_symlink():
            raise FileExistsError(f"Output already exists: {destination}")

    with tempfile.TemporaryDirectory(prefix=".bes-prune-", dir=checkpoint.parent) as temp:
        draft = Path(temp) / output.name
        audit = Path(temp) / table.name
        env = {**os.environ, "CL_SOURCE_REGISTRY": source_registry(code)}
        subprocess.run(
            ["sbcl", "--script", str(HERE / "checkpoint-audit.lisp"),
             "prune", str(checkpoint), str(draft), str(audit)],
            env=env, check=True,
        )
        os.link(audit, table)
        try:
            os.link(draft, output)
        except OSError:
            table.unlink()
            raise
    return output, table


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("--code", type=Path, default=HERE.parents[1],
                        help="BES source directory matching the checkpoint")
    args = parser.parse_args()
    try:
        output, table = prune(args.checkpoint.absolute(), args.code.resolve())
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Prune failed: {error}\n")
    print(f"Pruned checkpoint: {output}\nInstruction audit: {table}")


if __name__ == "__main__":
    main()
