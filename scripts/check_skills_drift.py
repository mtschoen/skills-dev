#!/usr/bin/env python3
"""Fast, read-only, fail-open skills drift check with installer parity."""

from __future__ import annotations

import argparse
import os
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

BASELINE_INCLUDES = frozenset({"SKILL.md", "scripts", "references", "assets"})
IGNORED_DIR_NAMES = frozenset({"__pycache__", ".pytest_cache"})
IGNORED_FILE_SUFFIXES = (".pyc", ".pyo")
DEFAULT_TIMEOUT_SECONDS = 2.0
HARNESS_ORDER = ("agents", "claude", "gemini", "hermes", "qwen")

CheckStatus = Literal["ok", "error", "timeout"]
GitRunner = Callable[[Path, float], bytes]
Clock = Callable[[], float]


@dataclass(frozen=True)
class HarnessDrift:
    harness: str
    dest_root: Path
    drifted_skills: tuple[str, ...]


@dataclass(frozen=True)
class DriftReport:
    status: CheckStatus
    harnesses: tuple[HarnessDrift, ...] = ()
    detail: str = ""

    @property
    def has_drift(self) -> bool:
        return self.status == "ok" and any(h.drifted_skills for h in self.harnesses)


class _DeadlineExceeded(Exception):
    pass


def _raise_os_error(exc: OSError) -> None:
    raise exc


def is_ignored_component(name: str) -> bool:
    return name in IGNORED_DIR_NAMES or name.endswith(IGNORED_FILE_SUFFIXES)


def path_is_ignored(rel_posix: str) -> bool:
    return any(is_ignored_component(p) for p in rel_posix.split("/"))


def resolve_source_root(source_root: Path | None, env: Mapping[str, str]) -> Path:
    if source_root is not None:
        return Path(source_root)
    env_root = env.get("SKILLS_SRC_ROOT")
    return Path(env_root) if env_root else Path(__file__).resolve().parent.parent


def resolve_home(home: Path | None, env: Mapping[str, str], is_windows: bool) -> Path:
    if home is not None:
        return Path(home)
    raw = (env.get("USERPROFILE") or env.get("HOME")) if is_windows else env.get("HOME")
    return Path(raw) if raw else Path.home()


def resolve_hermes_home(home: Path, env: Mapping[str, str], is_windows: bool) -> Path:
    if env.get("HERMES_HOME"):
        return Path(env["HERMES_HOME"])
    if is_windows and env.get("LOCALAPPDATA"):
        return Path(env["LOCALAPPDATA"]) / "hermes"
    return home / ".hermes"


def resolve_destinations(
    harnesses: Sequence[str], *, home: Path, env: Mapping[str, str], is_windows: bool
) -> list[tuple[str, Path]]:
    all_dests = {
        "agents": home / ".agents/skills",
        "claude": home / ".claude/skills",
        "gemini": home / ".gemini/config/skills",
        "hermes": resolve_hermes_home(home, env, is_windows) / "skills",
        "qwen": home / ".qwen/skills",
    }
    if not harnesses:
        return [(n, p) for n, p in all_dests.items() if p.parent.is_dir()]
    expanded = [
        name
        for item in harnesses
        for name in (HARNESS_ORDER if item == "all" else (item,))
    ]
    return [(n, all_dests[n]) for n in dict.fromkeys(expanded) if n in all_dests]


def discover_skills(
    source_root: Path, selected: Sequence[str] = ()
) -> list[tuple[str, Path]]:
    discovered: list[tuple[str, Path]] = []
    seen: set[str] = set()
    for top in sorted(source_root.iterdir(), key=lambda p: p.name):
        if top.name.startswith(".") or not top.is_dir():
            continue
        candidates = (
            [top]
            if (top / "SKILL.md").is_file()
            else [
                c
                for c in sorted(top.iterdir(), key=lambda p: p.name)
                if not c.name.startswith(".")
                and c.is_dir()
                and (c / "SKILL.md").is_file()
            ]
        )
        for skill_dir in candidates:
            if skill_dir.name not in seen:
                seen.add(skill_dir.name)
                discovered.append((skill_dir.name, skill_dir))
    if not selected:
        return discovered
    selected_set = set(selected)
    return [(name, path) for name, path in discovered if name in selected_set]


def find_git_root(skill_dir: Path, stop_root: Path) -> Path | None:
    """Walk up to stop_root inclusive for the nearest .git file or directory."""
    current = skill_dir
    while True:
        if (current / ".git").exists():
            return current
        if current == stop_root or current.parent == current:
            return None
        current = current.parent


def parse_skillpack(skill_dir: Path) -> set[str]:
    manifest = skill_dir / ".skillpack"
    if not manifest.is_file():
        return set()
    entries = (
        "".join(line.split("#", 1)[0].split()).rstrip("/")
        for line in manifest.read_text(encoding="utf-8").splitlines()
    )
    return {e for e in entries if e}


def default_git_runner(repo_root: Path, timeout: float) -> bytes:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "ls-files", "-z"],
        capture_output=True,
        check=False,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise subprocess.CalledProcessError(
            proc.returncode, proc.args, output=proc.stdout, stderr=proc.stderr
        )
    return proc.stdout


def _partition_tracked_paths(
    raw_output: bytes, git_root: Path, group: Sequence[tuple[str, Path]]
) -> dict[str, list[str]]:
    rel_to_skill = {d.relative_to(git_root).as_posix(): name for name, d in group}
    by_skill: dict[str, list[str]] = {name: [] for name, _ in group}
    root_skill = rel_to_skill.get(".")
    for chunk in raw_output.split(b"\x00"):
        if not chunk:
            continue
        rel_path = chunk.decode("utf-8", errors="surrogateescape").replace("\\", "/")
        if root_skill is not None:
            by_skill[root_skill].append(rel_path)
            continue
        parts = rel_path.split("/")
        if len(parts) >= 2 and parts[0] in rel_to_skill:
            by_skill[rel_to_skill[parts[0]]].append("/".join(parts[1:]))
        elif len(parts) >= 3 and f"{parts[0]}/{parts[1]}" in rel_to_skill:
            by_skill[rel_to_skill[f"{parts[0]}/{parts[1]}"]].append("/".join(parts[2:]))
    return by_skill


def _collect_shippable_skills(
    discovered: Sequence[tuple[str, Path]],
    source_root: Path,
    git_runner: GitRunner,
    clock: Clock,
    deadline: float,
) -> list[tuple[str, Path, tuple[str, ...]]]:
    groups: dict[Path, list[tuple[str, Path]]] = {}
    for name, skill_dir in discovered:
        git_root = find_git_root(skill_dir, source_root)
        if git_root is not None:
            groups.setdefault(git_root, []).append((name, skill_dir))

    tracked_by_skill: dict[str, list[str]] = {}
    for git_root, group in groups.items():
        remaining = deadline - clock()
        if remaining <= 0:
            raise _DeadlineExceeded
        tracked_by_skill.update(
            _partition_tracked_paths(git_runner(git_root, remaining), git_root, group)
        )

    shippable: list[tuple[str, Path, tuple[str, ...]]] = []
    for name, skill_dir in discovered:
        tracked = tracked_by_skill.get(name)
        if not tracked:
            continue
        if clock() >= deadline:
            raise _DeadlineExceeded
        includes = BASELINE_INCLUDES | parse_skillpack(skill_dir)
        files = sorted(
            {
                rel
                for rel in tracked
                if rel.split("/", 1)[0] in includes
                and not path_is_ignored(rel)
                and (skill_dir / rel).is_file()
            }
        )
        if files:
            shippable.append((name, skill_dir, tuple(files)))
    return shippable


def _is_skill_drifted(
    skill_dir: Path,
    shippable_files: tuple[str, ...],
    dest_dir: Path,
    clock: Clock,
    deadline: float,
) -> bool:
    if clock() >= deadline:
        raise _DeadlineExceeded
    if not dest_dir.is_dir():
        return True

    expected_files = set(shippable_files)
    expected_dirs = {
        "/".join(parts[:i])
        for rel in shippable_files
        for parts in (rel.split("/"),)
        for i in range(1, len(parts))
    }
    dest_files: set[str] = set()

    for root, dirnames, filenames in os.walk(
        dest_dir, topdown=True, onerror=_raise_os_error, followlinks=False
    ):
        if clock() >= deadline:
            raise _DeadlineExceeded
        root_path = Path(root)
        rel_dir = (
            "" if root_path == dest_dir else root_path.relative_to(dest_dir).as_posix()
        )
        dirnames[:] = [d for d in dirnames if not is_ignored_component(d)]
        for dirname in dirnames:
            if (f"{rel_dir}/{dirname}" if rel_dir else dirname) not in expected_dirs:
                return True
        for filename in filenames:
            if is_ignored_component(filename):
                continue
            file_rel = f"{rel_dir}/{filename}" if rel_dir else filename
            if file_rel not in expected_files:
                return True
            dest_files.add(file_rel)

    if len(dest_files) != len(expected_files):
        return True

    for rel_posix in shippable_files:
        if clock() >= deadline:
            raise _DeadlineExceeded
        src_file, dst_file = skill_dir / rel_posix, dest_dir / rel_posix
        if (
            src_file.stat().st_size != dst_file.stat().st_size
            or src_file.read_bytes() != dst_file.read_bytes()
        ):
            return True
    return False


def check_drift(
    *,
    source_root: Path | None = None,
    harnesses: Sequence[str] = (),
    skills: Sequence[str] = (),
    timeout: float = DEFAULT_TIMEOUT_SECONDS,
    git_runner: GitRunner = default_git_runner,
    clock: Clock = time.monotonic,
    home: Path | None = None,
    env: Mapping[str, str] | None = None,
    is_windows: bool | None = None,
) -> DriftReport:
    """Check installed skill mirrors against the checkout, failing open on errors."""
    if timeout <= 0:
        return DriftReport("timeout", detail="non-positive timeout")

    active_env = os.environ if env is None else env
    windows = (os.name == "nt") if is_windows is None else is_windows
    deadline = clock() + timeout

    try:
        resolved_source = resolve_source_root(source_root, active_env)
        if not resolved_source.is_dir():
            return DriftReport("error", detail="source root missing")

        destinations = resolve_destinations(
            harnesses,
            home=resolve_home(home, active_env, windows),
            env=active_env,
            is_windows=windows,
        )
        if not destinations:
            return DriftReport("ok")

        discovered = discover_skills(resolved_source, skills)
        if not discovered:
            return DriftReport("ok")

        shippable = _collect_shippable_skills(
            discovered, resolved_source, git_runner, clock, deadline
        )
        if not shippable:
            return DriftReport("ok")

        results = tuple(
            HarnessDrift(
                harness_name,
                dest_root,
                tuple(
                    name
                    for name, skill_dir, files in shippable
                    if _is_skill_drifted(
                        skill_dir, files, dest_root / name, clock, deadline
                    )
                ),
            )
            for harness_name, dest_root in destinations
        )
        return DriftReport("ok", harnesses=results)
    except (_DeadlineExceeded, subprocess.TimeoutExpired):
        return DriftReport("timeout", detail="drift check timed out")
    except (OSError, subprocess.SubprocessError) as exc:
        return DriftReport("error", detail=str(exc))


def format_warning(report: DriftReport) -> str | None:
    """Format a single-line warning when drift exists, else return None."""
    if report.status != "ok":
        return None
    drifted = [entry for entry in report.harnesses if entry.drifted_skills]
    if not drifted:
        return None
    if len(drifted) == 1:
        entry = drifted[0]
        count = len(entry.drifted_skills)
        noun = "skill" if count == 1 else "skills"
        return (
            f"skills-dev: {count} installed {noun} drifted ({entry.harness}) "
            "- run install-skills to update"
        )
    summary = ", ".join(f"{e.harness}: {len(e.drifted_skills)}" for e in drifted)
    return f"skills-dev: installed skills drifted ({summary}) - run install-skills to update"


def _build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Fast read-only skills drift check.")
    for h in (*HARNESS_ORDER, "all"):
        p.add_argument(f"--{h}", dest="harnesses", action="append_const", const=h)
    p.add_argument("--source-root", type=Path, default=None)
    p.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    p.add_argument("--exit-code", action="store_true")
    p.add_argument("skills", nargs="*")
    return p


def main(argv: Sequence[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    report = check_drift(
        source_root=args.source_root,
        harnesses=args.harnesses or (),
        skills=args.skills,
        timeout=args.timeout,
    )
    warning = format_warning(report)
    if warning is not None:
        print(warning)
        return 1 if args.exit_code else 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
