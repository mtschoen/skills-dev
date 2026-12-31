"""Shared pytest fixtures for skills-dev shell script tests."""

import os
import pathlib
import subprocess

import pytest

# Path to the repository root (where the scripts live)
REPO_ROOT = pathlib.Path(__file__).resolve().parent.parent

# Shell scripts to test
INSTALL_SKILLS_SH = REPO_ROOT / "install-skills.sh"
PUSH_ALL_SH = REPO_ROOT / "scripts" / "push-all.sh"
PULL_ALL_SH = REPO_ROOT / "scripts" / "pull-all.sh"
MANAGE_HOOKS_PY = REPO_ROOT / "scripts" / "manage_hooks.py"
HOOK_DEFINITIONS_PY = REPO_ROOT / "scripts" / "hook_definitions.py"
HOOK_CLAUDE_PY = REPO_ROOT / "scripts" / "hook_claude.py"


@pytest.fixture()
def tmp_repo(tmp_path):
    """Create a temporary directory that mimics the skills-dev repo structure.

    Returns a Path to the repo root with:
      - install-skills.sh at the root
      - scripts/push-all.sh, scripts/pull-all.sh, scripts/manage_hooks.py in scripts/

    """
    repo_root = tmp_path / "skills-repo"
    repo_root.mkdir()

    # Create a .git file in the repo root (simulates a git worktree)
    (repo_root / ".git").write_text("gitdir: .git\n")

    # Copy install-skills.sh to the repo root
    if INSTALL_SKILLS_SH.exists():
        (repo_root / "install-skills.sh").write_text(INSTALL_SKILLS_SH.read_text())

    # Create scripts/ directory and copy push/pull/hooks scripts
    scripts_dir = repo_root / "scripts"
    scripts_dir.mkdir()
    for src in (
        PUSH_ALL_SH,
        PULL_ALL_SH,
        MANAGE_HOOKS_PY,
        HOOK_DEFINITIONS_PY,
        HOOK_CLAUDE_PY,
    ):
        if src.exists():
            (scripts_dir / src.name).write_text(src.read_text())

    return repo_root


def make_skill(repo_root, name, files=None):
    """Create a mock skill submodule the installer will accept.

    The installer enumerates shippable files via `git ls-files`, so each mock
    skill must be a real git repo with its files tracked (a bare `.git` marker
    is not enough). `files` maps relative paths to text contents and defaults to
    a lone SKILL.md. Files are staged (not committed) - `git ls-files` reads the
    index, which is all build_staging needs.

    Returns the skill directory path.
    """
    if files is None:
        files = {"SKILL.md": f"# {name}\n"}
    skill_dir = repo_root / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        target = skill_dir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content)
    subprocess.run(
        ["git", "init", "-q"], cwd=skill_dir, check=True, capture_output=True
    )
    subprocess.run(["git", "add", "-A"], cwd=skill_dir, check=True, capture_output=True)
    return skill_dir


def run_install_script(repo_root, *args, cwd=None, env_override=None):
    """Run install-skills.sh with the given arguments.

    On native Windows, restore an explicit POSIX PATH after Git Bash startup,
    then run the installer in that same shell so the bin/bash.exe wrapper cannot
    displace injected tool directories. Returns the CompletedProcess result.
    """
    cmd = ["bash", str(repo_root / "install-skills.sh"), *args]
    use_windows_path_trampoline = (
        os.name == "nt" and bool(env_override) and "PATH" in env_override
    )
    if use_windows_path_trampoline:
        # Git for Windows' bin/bash.exe launcher rewrites PATH at startup,
        # putting /mingw64/bin and /usr/bin ahead of the inherited value, so
        # shims in a caller-supplied PATH would lose to the real tools. Restore
        # the requested PATH inside bash, then exec the real bash (not the
        # launcher) so it is not rewritten again. Keep the outer bash on the
        # host Windows PATH so $BASH resolves to Git's real /usr/bin/bash
        # alongside msys-2.0.dll. PATH and script arguments are positional
        # parameters, never interpolated into the shell text.
        cmd = [
            "bash",
            "-c",
            'export PATH="$1"; shift; exec "$BASH" "$@"',
            "bash",
            env_override["PATH"],
            *cmd[1:],
        ]
    # Strip coverage instrumentation from child processes so staged hook script
    # copies inside temporary pytest directories are not measured as coverage targets.
    run_env = {
        k: v for k, v in os.environ.items() if not k.startswith(("COV_", "COVERAGE_"))
    }
    if env_override:
        if use_windows_path_trampoline:
            run_env.update({k: v for k, v in env_override.items() if k != "PATH"})
        else:
            run_env.update(env_override)
    return subprocess.run(
        cmd,
        cwd=cwd or str(repo_root),
        capture_output=True,
        text=True,
        env=run_env,
    )


def run_push_script(repo_root, *args):
    """Run scripts/push-all.sh with the given arguments."""
    cmd = ["bash", str(repo_root / "scripts" / "push-all.sh"), *args]
    return subprocess.run(cmd, capture_output=True, text=True)


def run_pull_script(repo_root, *args):
    """Run scripts/pull-all.sh with the given arguments."""
    cmd = ["bash", str(repo_root / "scripts" / "pull-all.sh"), *args]
    return subprocess.run(cmd, capture_output=True, text=True)


@pytest.fixture()
def tmp_git_repo(tmp_path, monkeypatch):
    """Create a temporary git repo with scripts/push-all.sh and scripts/pull-all.sh.

    Unlike tmp_repo, this does NOT create a .git file at the root, making it
    suitable for tests that need to set up their own git structure
    (e.g., submodule traversal tests). Environment-supplied git config is
    disabled so pushes cannot be redirected away from the temporary remotes.

    Returns a Path to the repo root with:
      - scripts/push-all.sh
      - scripts/pull-all.sh

    """
    monkeypatch.setenv("GIT_CONFIG_COUNT", "0")
    repo_root = tmp_path / "git-repo"
    repo_root.mkdir()

    # Create scripts/ directory
    scripts_dir = repo_root / "scripts"
    scripts_dir.mkdir()
    for src in (PUSH_ALL_SH, PULL_ALL_SH):
        if src.exists():
            (scripts_dir / src.name).write_text(src.read_text())

    return repo_root
