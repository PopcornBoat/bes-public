"""Review the Git index before publishing trainer source."""
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def main():
    allowed = set(git("show", ":tools/public-files.txt").decode().splitlines())
    seen = set()
    errors = []
    blocked = re.compile(
        r"(?i)-----BEGIN [A-Z ]*PRIVATE KEY|gh[pousr]_[0-9a-z]{25,}|github_pat_[0-9a-z_]{30,}|"
        r"/(?:home|Users)/[^/\s]+/|[a-z]:[\\/]Users[\\/]|https?://[^/\s]+:[^/\s]+@|"
        r"^\s*\(:checkpoint-version\s+\d+|^\s*#S\(TEAM\s|^\s*\(:id\s+.[A-Z]+-\d+-\d+",
        re.MULTILINE,
    )
    for record in git("ls-files", "--stage", "-z").decode().split("\0"):
        if not record:
            continue
        header, path = record.split("\t", 1)
        mode, oid, stage = header.split()
        if path not in allowed or mode not in ("100644", "100755") or stage != "0":
            errors.append(f"Unreviewed path or index mode {path!r}")
            continue
        data = git("cat-file", "blob", oid)
        if b"\0" in data or len(data) > 512000 or blocked.search(data.decode("utf-8")):
            errors.append(f"Inspect staged content in {path}")
        seen.add(path)
    if allowed - seen:
        errors.append(f"Missing files {sorted(allowed - seen)}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"Checked {len(seen)} source paths. Review staged changes and history separately.")


if __name__ == "__main__":
    main()
