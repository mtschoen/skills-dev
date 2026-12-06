from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).with_name("classify_changes.py")
PIN_PATH = ".aislop/fork-commit"


def load_module():
    spec = importlib.util.spec_from_file_location("classify_changes", SCRIPT_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(repository: Path, *arguments: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repository), *arguments],
        capture_output=True,
        text=True,
        check=True,
        env={
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@example.invalid",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@example.invalid",
            "PATH": __import__("os").environ["PATH"],
            "HOME": str(repository),
        },
    )
    return result.stdout


def write_commit(repository: Path, path: str, content: str) -> None:
    target = repository / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content)
    git(repository, "add", path)
    git(repository, "commit", "-q", "-m", f"change {path}")


@pytest.fixture
def repository(tmp_path):
    """A clone whose origin/main exists, with one shared root commit."""
    origin = tmp_path / "origin"
    origin.mkdir()
    git(origin, "init", "-q", "-b", "main")
    write_commit(origin, PIN_PATH, "a" * 40 + "\n")
    write_commit(origin, "README.md", "readme\n")
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", str(origin), str(clone)], check=True, capture_output=True
    )
    git(clone, "checkout", "-q", "-b", "bump")
    return origin, clone


def advance_origin(origin: Path, clone: Path, path: str) -> None:
    write_commit(origin, path, "moved on\n")
    git(clone, "fetch", "-q", "origin", "main")


def test_pin_only_diff_is_pin_only(repository):
    _origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    module = load_module()
    assert module.classify("pull_request", "main", clone) is True


def test_pin_plus_another_path_runs_everything(repository):
    _origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    write_commit(clone, "scripts/other.py", "x = 1\n")
    module = load_module()
    assert module.classify("pull_request", "main", clone) is False


def test_branch_behind_base_ignores_base_side_paths(repository):
    origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    advance_origin(origin, clone, "docs/new.md")
    module = load_module()
    assert module.classify("pull_request", "main", clone) is True


def test_branch_behind_base_still_sees_its_own_extra_path(repository):
    origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    write_commit(clone, "README.md", "edited\n")
    advance_origin(origin, clone, "docs/new.md")
    module = load_module()
    assert module.classify("pull_request", "main", clone) is False


def test_push_to_default_branch_runs_everything(repository):
    _origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    module = load_module()
    assert module.classify("push", "", clone) is False
    assert module.classify("push", "main", clone) is False


def test_empty_diff_runs_everything(repository):
    _origin, clone = repository
    module = load_module()
    assert module.classify("pull_request", "main", clone) is False


def test_unfetchable_base_fails_open(repository):
    _origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    module = load_module()
    assert module.classify("pull_request", "no-such-branch", clone) is False


def test_similar_paths_are_not_the_pin(repository):
    _origin, clone = repository
    write_commit(clone, ".aislop/config.yml", "x: 1\n")
    module = load_module()
    assert module.classify("pull_request", "main", clone) is False


def test_main_writes_the_output(repository, tmp_path, monkeypatch):
    _origin, clone = repository
    write_commit(clone, PIN_PATH, "b" * 40 + "\n")
    output = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_BASE_REF", "main")
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))
    monkeypatch.chdir(clone)
    assert load_module().main() == 0
    assert output.read_text() == "pin_only=true\n"


def test_workflow_gates_every_job_except_aislop_and_changes():
    import yaml

    workflow = yaml.safe_load(
        SCRIPT_PATH.parent.parent.joinpath(".github/workflows/lint.yml").read_text()
    )
    jobs = workflow["jobs"]
    assert "needs" not in jobs["aislop"]
    assert "if" not in jobs["aislop"]
    assert "needs" not in jobs["changes"]
    gated = set(jobs) - {"aislop", "changes"}
    assert len(gated) == 6
    for name in gated:
        assert jobs[name]["needs"] == "changes", name
        assert jobs[name]["if"].startswith("!cancelled() && "), name
        assert "needs.changes.outputs.pin_only != 'true'" in jobs[name]["if"], name
    assert "vars.WINDOWS_CI != 'off'" in jobs["install-test-windows"]["if"]
