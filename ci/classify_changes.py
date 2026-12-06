"""Detect a pull request that changes only the aislop pin.

Writes `pin_only=true|false` to $GITHUB_OUTPUT. The decision comes from the
changed paths alone, computed against the merge base with the pull request's
base branch (three-dot diff), so a branch that is behind its base does not see
the base's newer paths as its own. Anything unexpected (not a pull request, an
unfetchable base, a git failure, an empty diff) answers false so every job runs.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

PIN_PATH = ".aislop/fork-commit"


def run_git(repository: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        check=False,
    )


def classify(event_name: str, base_ref: str, repository: Path) -> bool:
    """Return True only for a pull request whose sole changed path is the pin."""
    if event_name != "pull_request" or not base_ref:
        return False
    if run_git(repository, "fetch", "--no-tags", "origin", base_ref).returncode:
        return False
    changed = run_git(repository, "diff", "--name-only", "FETCH_HEAD...HEAD")
    if changed.returncode:
        return False
    return changed.stdout.splitlines() == [PIN_PATH]


def main() -> int:
    pin_only = classify(
        os.environ.get("GITHUB_EVENT_NAME", ""),
        os.environ.get("GITHUB_BASE_REF", ""),
        Path.cwd(),
    )
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        output.write(f"pin_only={str(pin_only).lower()}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
