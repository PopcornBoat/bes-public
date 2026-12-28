"""Check the Git index, including forced additions, before packaging."""
import hashlib
from pathlib import Path
import re
import subprocess

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = set("""
.gitattributes .gitignore LICENSE Makefile NOTICE.md README.md bes-showcase.asd
cartpole.py demo.py docs/multiplexer.png examples/mux.lisp examples/online.lisp
load.lisp src/config.lisp src/evolve.lisp src/helpers.lisp src/instruction.lisp
src/learner.lisp src/mutation.lisp src/program.lisp src/team.lisp
tests/core.lisp tests/test_demo.py tools/check_export.py web/replay.html
""".split())
PREVIEW = "b8f764e30175f592c315b2e5172e7da11e533b8bbc7a5c005d6cbed42268df67"
SENSITIVE = re.compile(
    r"(?i)(?:-----BEGIN [A-Z ]*PRIVATE KEY|gh[pousr]_[0-9a-z]{25,}|"
    r"github_pat_[0-9a-z_]{30,}|/(?:home|Users)/[^/\s]+/|[a-z]:[\\/]Users[\\/]|"
    r"https?://[^/\s]+:[^/\s]+@|:instructions\s+\(#\(|#S\(TEAM\s|:already[-]serialized)"
)


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    seen = set()
    for record in git("ls-files", "--stage", "-z").decode().split("\0"):
        if not record:
            continue
        header, path = record.split("\t", 1)
        mode, oid, stage = header.split()
        if path not in ALLOWED or mode != "100644" or stage != "0":
            raise SystemExit(f"Unreviewed file or index mode in {path!r}")
        data = git("cat-file", "blob", oid)
        if path == "docs/multiplexer.png":
            if hashlib.sha256(data).hexdigest() != PREVIEW:
                raise SystemExit("Preview changed. Review the new image before release.")
        elif len(data) > 64000 or b"\0" in data or SENSITIVE.search(data.decode()):
            raise SystemExit(f"Inspect content in {path}")
        seen.add(path)
    if ALLOWED - seen:
        raise SystemExit(f"Missing required files {sorted(ALLOWED - seen)}")
    print(f"OK | {len(seen)} reviewed paths in the index")


if __name__ == "__main__":
    main()
