import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

ROOT = Path(__file__).resolve().parents[1]
# Read from the pin file so an automated pin bump does not break this suite.
PIN = (ROOT / ".aislop/fork-commit").read_text(encoding="ascii").strip()


def test_pin_is_exact_and_not_ignored():
    assert re.fullmatch(r"[0-9a-f]{40}", PIN)
    assert (ROOT / ".aislop/fork-commit").read_bytes() == (PIN + "\n").encode()
    result = subprocess.run(
        ["git", "check-ignore", "--no-index", "-q", ".aislop/fork-commit"],
        cwd=ROOT,
        check=False,
    )
    assert result.returncode == 1


@pytest.mark.parametrize(
    ("content", "valid"),
    [
        (PIN + "\n", True),
        (" \t" + PIN + "\r\n", True),
        (None, False),
        ("", False),
        (PIN[:8], False),
        (PIN.upper(), False),
        ("g" * 40, False),
        (PIN + "\nINJECTED=true\n", False),
        (PIN + "\n" + PIN, False),
        (PIN[:20] + " " + PIN[20:], False),
    ],
)
def test_pin_validation(tmp_path, content, valid):
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    step = next(
        step
        for step in workflow["jobs"]["aislop"]["steps"]
        if step.get("name") == "Read aislop fork pin"
    )
    assert step["shell"] == "bash"
    (tmp_path / ".aislop").mkdir()
    if content is not None:
        (tmp_path / ".aislop/fork-commit").write_text(content)
    environment_file = tmp_path / "github-env"
    environment_file.touch()
    result = subprocess.run(
        ["bash", "--noprofile", "--norc", "-e", "-o", "pipefail", "-c", step["run"]],
        cwd=tmp_path,
        env={**os.environ, "GITHUB_ENV": str(environment_file)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is valid, result.stderr
    expected = f"AISLOP_FORK_COMMIT={PIN}\n" if valid else ""
    assert environment_file.read_text() == expected


def test_install_and_gate_contract():
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    job = workflow["jobs"]["aislop"]
    steps = job["steps"]
    names = [step.get("name") for step in steps]
    assert names.index("Read aislop fork pin") < names.index(
        "Install the aislop fork build"
    )
    install = next(
        step for step in steps if step.get("name") == "Install the aislop fork build"
    )
    body = install["run"]
    assert '"$GITHUB_SERVER_URL/schoen/aislop.git"' in body
    assert '"$GITHUB_SERVER_URL" == "https://github.com"' in body
    assert "https://github.com/mtschoen/aislop.git" in body
    assert 'git clone "$repository" "$RUNNER_TEMP/aislop"' in body
    assert 'git -C "$RUNNER_TEMP/aislop" checkout "$AISLOP_FORK_COMMIT"' in body
    assert "npx" not in body
    assert (
        'pnpm --dir "$RUNNER_TEMP/aislop" --store-dir "$PNPM_STORE_DIR" '
        "install --prefer-offline --frozen-lockfile"
    ) in body
    assert "node -p 'require(process.argv[1]).packageManager'" in body
    for obsolete in ("npm install", "npm pack", "aislop-*.tgz"):
        assert obsolete not in body
    gate = steps[-1]
    assert gate["run"] == 'node "$RUNNER_TEMP/aislop/dist/cli.js" ci .'
    assert not gate.get("continue-on-error", False)
    assert not job.get("continue-on-error", False)
    configuration = yaml.safe_load((ROOT / ".aislop/config.yml").read_text())
    assert configuration["ci"]["failBelow"] == 100


@pytest.mark.parametrize("job_name", ["validate-skills", "coverage"])
def test_python_jobs_install_from_the_lock(job_name):
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    runs = [step.get("run", "") for step in workflow["jobs"][job_name]["steps"]]
    assert "uv sync --locked" in runs
    assert not any("pip install" in run for run in runs)
    assert not any(
        "setup-python" in step.get("uses", "")
        for step in workflow["jobs"][job_name]["steps"]
    )


@pytest.mark.parametrize("job_name", ["ruff", "aislop"])
def test_ruff_is_the_baked_one_at_the_pin_file(job_name):
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    steps = workflow["jobs"][job_name]["steps"]
    require = next(step for step in steps if "baked ruff" in step.get("name", ""))
    assert require["shell"] == "bash"
    assert 'expected="ruff $(< ci/ruff-version)"' in require["run"]
    assert not any("pip install" in step.get("run", "") for step in steps)


def test_dev_group_carries_the_ci_test_tools():
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert sorted(pyproject["dependency-groups"]["dev"]) == [
        "pytest-cov==6.2.1",
        "pytest==8.3.4",
        "pyyaml==6.0.3",
        "skills-ref==0.1.1; python_version >= '3.11'",
    ]
    workflow = yaml.safe_load((ROOT / ".github/workflows/lint.yml").read_text())
    assert not any(
        "apt-get" in step.get("run", "")
        for step in workflow["jobs"]["shellcheck"]["steps"]
    )
