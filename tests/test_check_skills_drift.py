"""Unit and installer-parity tests for scripts/check_skills_drift.py."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import check_skills_drift as drift

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT_PATH = REPO_ROOT / "scripts" / "check_skills_drift.py"
INSTALL_SH = REPO_ROOT / "install-skills.sh"
INSTALL_BAT = REPO_ROOT / "install-skills.bat"


def _write_bytes(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _make_fake_skill_tree(
    root: Path,
    rel_skill_dir: str,
    files: dict[str, bytes],
    *,
    git_root_rel: str | None = None,
) -> Path:
    """Create a synthetic skill directory with a .git marker (no git subprocess)."""
    skill_dir = root / rel_skill_dir
    skill_dir.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        _write_bytes(skill_dir / rel, content)
    if git_root_rel is not None:
        git_dir = root / git_root_rel
        git_dir.mkdir(parents=True, exist_ok=True)
        (git_dir / ".git").write_text("gitdir: .git\n", encoding="utf-8")
    return skill_dir


def _mirror_files(dest_skill: Path, files: dict[str, bytes]) -> None:
    dest_skill.mkdir(parents=True, exist_ok=True)
    for rel, content in files.items():
        _write_bytes(dest_skill / rel, content)


def _static_git_runner(
    mapping: dict[Path, list[str]],
) -> tuple[drift.GitRunner, list[Path]]:
    """Return a fake git_runner backed by a repo_root -> tracked-paths map."""
    calls: list[Path] = []

    def runner(repo_root: Path, timeout: float) -> bytes:
        assert timeout > 0
        calls.append(repo_root)
        paths = mapping[repo_root]
        return b"\x00".join(p.encode("utf-8") for p in paths) + (
            b"\x00" if paths else b""
        )

    return runner, calls


def _find_bash() -> str | None:
    """Locate Git Bash on Windows (avoiding WSL WindowsApps shim) or bash on POSIX."""
    if os.name == "nt":
        git_exe = shutil.which("git")
        if git_exe:
            candidate = Path(git_exe).resolve().parent.parent / "bin" / "bash.exe"
            if candidate.is_file():
                return str(candidate)
        default_git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if default_git_bash.is_file():
            return str(default_git_bash)
    return shutil.which("bash")


def _isolated_env(home: Path, **extra: str) -> dict[str, str]:
    """Build a clean environment dict with live home and git overrides stripped."""
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(
            ("COV_", "COVERAGE_", "GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")
        )
    }
    env["GIT_CONFIG_COUNT"] = "0"
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env.pop("HERMES_HOME", None)
    env.pop("LOCALAPPDATA", None)
    env.pop("SKILLS_SRC_ROOT", None)
    env.update(extra)
    return env


def test_clean_mirror_and_ignored_caches(tmp_path: Path) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    shipped = {
        "SKILL.md": b"---\nname: alpha\n---\nbody\n",
        "scripts/run.py": b"print('ok')\n",
        "references/ref.md": b"ref\n",
        "assets/data.bin": b"\x00\x01\x02",
    }
    extra_unshipped = {
        "README.md": b"dev readme\n",
        "evals/case.json": b"{}\n",
        "scripts/untracked.py": b"untracked\n",
    }
    skill_dir = _make_fake_skill_tree(
        src, "fam/alpha", {**shipped, **extra_unshipped}, git_root_rel="fam"
    )
    dest_skill = home / ".claude" / "skills" / "alpha"
    _mirror_files(dest_skill, shipped)
    # Preserved destination caches must not trigger drift.
    _write_bytes(
        dest_skill / "scripts" / "__pycache__" / "run.cpython-312.pyc", b"\x00"
    )
    _write_bytes(dest_skill / "scripts" / "orphan.pyc", b"\x00")
    _write_bytes(dest_skill / "scripts" / "orphan.pyo", b"\x00")
    _write_bytes(dest_skill / ".pytest_cache" / "README.md", b"cache")
    _write_bytes(dest_skill / "__pycache__" / "top.pyc", b"\x00")

    tracked = [
        "alpha/SKILL.md",
        "alpha/scripts/run.py",
        "alpha/references/ref.md",
        "alpha/assets/data.bin",
        "alpha/README.md",
        "alpha/evals/case.json",
    ]
    runner, calls = _static_git_runner({src / "fam": tracked})
    report = drift.check_drift(
        source_root=src,
        home=home,
        env={"HOME": str(home)},
        git_runner=runner,
        is_windows=False,
    )
    assert skill_dir.is_dir()
    assert calls == [src / "fam"]
    assert report.status == "ok"
    assert not report.has_drift
    assert drift.format_warning(report) is None


@pytest.mark.parametrize(
    ("mutator_name", "dest_files"),
    [
        ("diff_length", {"SKILL.md": b"changed longer\n"}),
        ("same_length_byte_diff", {"SKILL.md": b"hello!\n"}),
        ("crlf_vs_lf", {"SKILL.md": b"hello\r\n"}),
        ("missing_file", {}),
        ("extra_file", {"SKILL.md": b"hello\n", "scripts/stale.py": b"old\n"}),
        ("extra_empty_dir", {"SKILL.md": b"hello\n"}),
    ],
)
def test_drift_detection_variants_and_read_only(
    tmp_path: Path, mutator_name: str, dest_files: dict[str, bytes]
) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    _make_fake_skill_tree(
        src, "fam/alpha", {"SKILL.md": b"hello\n"}, git_root_rel="fam"
    )
    dest_skill = home / ".claude" / "skills" / "alpha"
    _mirror_files(dest_skill, dest_files)
    if mutator_name == "extra_empty_dir":
        (dest_skill / "scripts").mkdir(parents=True, exist_ok=True)
    before_bytes = {
        p.relative_to(dest_skill).as_posix(): p.read_bytes()
        for p in dest_skill.rglob("*")
        if p.is_file()
    }

    runner, _ = _static_git_runner({src / "fam": ["alpha/SKILL.md"]})
    report = drift.check_drift(
        source_root=src,
        harnesses=["claude"],
        home=home,
        env={},
        git_runner=runner,
    )
    assert report.status == "ok"
    assert report.has_drift
    assert report.harnesses[0].drifted_skills == ("alpha",)

    # Strictly read-only: destination contents remain identical.
    after_bytes = {
        p.relative_to(dest_skill).as_posix(): p.read_bytes()
        for p in dest_skill.rglob("*")
        if p.is_file()
    }
    assert after_bytes == before_bytes


def test_missing_installed_skill_directory_is_drift(tmp_path: Path) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    _make_fake_skill_tree(src, "alpha", {"SKILL.md": b"hi\n"}, git_root_rel="alpha")
    runner, _ = _static_git_runner({src / "alpha": ["SKILL.md"]})

    report = drift.check_drift(
        source_root=src, home=home, env={}, git_runner=runner, is_windows=False
    )
    assert report.has_drift
    assert report.harnesses[0].drifted_skills == ("alpha",)


def test_skillpack_parsing_tracked_deleted_and_uncommitted_edit(tmp_path: Path) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    skill_files = {
        "SKILL.md": b"v2-uncommitted\n",
        ".skillpack": b"# comment\n  hooks/  # inline comment\n\n  REPORT_TEMPLATE.md \n",
        "hooks/guard.py": b"guard\n",
        "REPORT_TEMPLATE.md": b"tpl\n",
    }
    _make_fake_skill_tree(src, "fam/wrap", skill_files, git_root_rel="fam")
    # Mirror matches everything except SKILL.md (uncommitted edit) and omits .skillpack
    # and deleted.py (tracked in git index but deleted in working tree).
    dest_skill = home / ".claude" / "skills" / "wrap"
    _mirror_files(
        dest_skill,
        {
            "SKILL.md": b"v2-uncommitted\n",
            "hooks/guard.py": b"guard\n",
            "REPORT_TEMPLATE.md": b"tpl\n",
        },
    )
    tracked = [
        "wrap/SKILL.md",
        "wrap/.skillpack",
        "wrap/hooks/guard.py",
        "wrap/REPORT_TEMPLATE.md",
        "wrap/scripts/deleted.py",
    ]
    runner, _ = _static_git_runner({src / "fam": tracked})

    # Clean when dest matches working tree and excludes .skillpack + deleted.py.
    clean_report = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=runner
    )
    assert not clean_report.has_drift

    # Uncommitted edit to tracked file in working tree is detected immediately.
    _write_bytes(src / "fam" / "wrap" / "SKILL.md", b"v3-edited\n")
    drifted_report = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=runner
    )
    assert drifted_report.has_drift

    # Restoring SKILL.md and mutating .skillpack-shipped file is detected.
    _write_bytes(src / "fam" / "wrap" / "SKILL.md", b"v2-uncommitted\n")
    _write_bytes(dest_skill / "REPORT_TEMPLATE.md", b"old\n")
    extra_drifted = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=runner
    )
    assert extra_drifted.has_drift


def test_discovery_dedup_non_git_zero_shippable_and_batched_git(tmp_path: Path) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    (src / ".hidden" / "ignored").mkdir(parents=True)
    _write_bytes(src / ".hidden" / "ignored" / "SKILL.md", b"hidden\n")
    (src / "plain-file.txt").write_text("x", encoding="utf-8")

    # 1-level skill "alpha" + 2-level duplicate "alpha" (first-seen wins).
    _make_fake_skill_tree(src, "alpha", {"SKILL.md": b"top\n"}, git_root_rel="alpha")
    _make_fake_skill_tree(
        src, "fam1/alpha", {"SKILL.md": b"dup\n"}, git_root_rel="fam1"
    )
    # Two skills sharing one family repo (must batch into 1 git call).
    _make_fake_skill_tree(src, "fam1/beta", {"SKILL.md": b"b\n"}, git_root_rel="fam1")
    _make_fake_skill_tree(src, "fam1/gamma", {"SKILL.md": b"g\n"}, git_root_rel="fam1")
    # Non-git skill (skipped).
    _make_fake_skill_tree(src, "nogit", {"SKILL.md": b"ng\n"}, git_root_rel=None)
    # Skill with 0 shippable tracked files (only README.md tracked -> skipped).
    _make_fake_skill_tree(
        src,
        "fam1/empty",
        {"SKILL.md": b"untracked\n", "README.md": b"doc\n"},
        git_root_rel="fam1",
    )
    # Two-level skill under root-level git repo (tests depth-2 partitioning).
    (src / ".git").write_text("gitdir: .git\n", encoding="utf-8")
    _make_fake_skill_tree(src, "fam2/delta", {"SKILL.md": b"d\n"}, git_root_rel=None)

    _mirror_files(home / ".claude" / "skills" / "alpha", {"SKILL.md": b"top\n"})
    _mirror_files(home / ".claude" / "skills" / "beta", {"SKILL.md": b"b\n"})
    _mirror_files(home / ".claude" / "skills" / "gamma", {"SKILL.md": b"g\n"})
    _mirror_files(home / ".claude" / "skills" / "delta", {"SKILL.md": b"d\n"})

    runner, calls = _static_git_runner(
        {
            src / "alpha": ["SKILL.md"],
            src / "fam1": ["beta/SKILL.md", "gamma/SKILL.md", "empty/README.md"],
            src: ["fam2/delta/SKILL.md", "nogit/README.md"],
        }
    )
    report = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=runner
    )
    assert report.status == "ok"
    assert not report.has_drift
    # Exactly one git ls-files call per unique git worktree root.
    assert len(calls) == 3
    assert set(calls) == {src / "alpha", src / "fam1", src}


def test_discovery_skips_skill_with_no_git_ancestor_and_empty_selection(
    tmp_path: Path,
) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    _make_fake_skill_tree(src, "nogit", {"SKILL.md": b"x\n"}, git_root_rel=None)
    runner, calls = _static_git_runner({})

    report = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=runner
    )
    assert report.status == "ok"
    assert not report.has_drift
    assert calls == []

    # Positional filter matching no skills returns clean ok.
    filtered = drift.check_drift(
        source_root=src,
        harnesses=["claude"],
        skills=["nonexistent"],
        home=home,
        env={},
        git_runner=runner,
    )
    assert filtered.status == "ok"
    assert not filtered.has_drift


def test_destination_resolution_and_hermes_precedence(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / ".claude").mkdir(parents=True)
    (home / ".qwen").mkdir(parents=True)

    # Default mode selects only existing parent harness dirs.
    default_dests = drift.resolve_destinations((), home=home, env={}, is_windows=False)
    assert [name for name, _ in default_dests] == ["claude", "qwen"]

    # Explicit flags include missing harnesses and deduplicate preserving order.
    explicit = drift.resolve_destinations(
        ["qwen", "claude", "qwen", "all"], home=home, env={}, is_windows=False
    )
    assert [name for name, _ in explicit] == [
        "qwen",
        "claude",
        "agents",
        "gemini",
        "hermes",
    ]

    # Hermes precedence: HERMES_HOME > LOCALAPPDATA/hermes (Windows) > home/.hermes.
    hermes_custom = tmp_path / "custom-hermes"
    local_app = tmp_path / "local-app"
    assert (
        drift.resolve_hermes_home(
            home,
            {"HERMES_HOME": str(hermes_custom), "LOCALAPPDATA": str(local_app)},
            is_windows=True,
        )
        == hermes_custom
    )
    assert (
        drift.resolve_hermes_home(
            home, {"LOCALAPPDATA": str(local_app)}, is_windows=True
        )
        == local_app / "hermes"
    )
    assert (
        drift.resolve_hermes_home(
            home, {"LOCALAPPDATA": str(local_app)}, is_windows=False
        )
        == home / ".hermes"
    )
    assert drift.resolve_hermes_home(home, {}, is_windows=True) == home / ".hermes"

    # Home resolution helper covers explicit, Windows USERPROFILE, and POSIX HOME.
    assert drift.resolve_home(None, {"USERPROFILE": str(home)}, True) == home
    assert drift.resolve_home(None, {"HOME": str(home)}, False) == home
    assert (
        drift.resolve_source_root(None, {"SKILLS_SRC_ROOT": str(tmp_path)}) == tmp_path
    )
    assert drift.resolve_source_root(None, {}) == REPO_ROOT


def test_no_existing_destinations_is_clean(tmp_path: Path) -> None:
    src = tmp_path / "src"
    home = tmp_path / "empty-home"
    home.mkdir()
    _make_fake_skill_tree(src, "alpha", {"SKILL.md": b"hi\n"}, git_root_rel="alpha")
    runner, calls = _static_git_runner({src / "alpha": ["SKILL.md"]})

    report = drift.check_drift(
        source_root=src, home=home, env={}, git_runner=runner, is_windows=False
    )
    assert report.status == "ok"
    assert not report.has_drift
    assert calls == []


def test_fail_open_errors_and_timeouts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "src"
    home = tmp_path / "home"
    _make_fake_skill_tree(src, "alpha", {"SKILL.md": b"hi\n"}, git_root_rel="alpha")
    _mirror_files(home / ".claude" / "skills" / "alpha", {"SKILL.md": b"hi\n"})

    # 1. Missing source checkout.
    r_missing = drift.check_drift(
        source_root=tmp_path / "does-not-exist", harnesses=["claude"], home=home, env={}
    )
    assert r_missing.status == "error"
    assert drift.format_warning(r_missing) is None

    # 2. Missing git binary (FileNotFoundError).
    def missing_git(repo_root: Path, timeout: float) -> bytes:
        raise FileNotFoundError("git")

    r_no_git = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=missing_git
    )
    assert r_no_git.status == "error"

    # 3. Non-zero git exit (CalledProcessError).
    def failing_git(repo_root: Path, timeout: float) -> bytes:
        raise subprocess.CalledProcessError(128, ["git", "ls-files"])

    r_git_fail = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=failing_git
    )
    assert r_git_fail.status == "error"

    # 4. subprocess.TimeoutExpired.
    def timeout_git(repo_root: Path, timeout: float) -> bytes:
        raise subprocess.TimeoutExpired(["git", "ls-files"], timeout)

    r_git_timeout = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=timeout_git
    )
    assert r_git_timeout.status == "timeout"

    # 5. Non-positive timeout fails open immediately.
    r_zero = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, timeout=0.0
    )
    assert r_zero.status == "timeout"

    # 6. Mid-walk deadline expiry via fake clock.
    ticks = iter([0.0, 0.1, 0.2, 5.0, 5.0, 5.0])
    runner, _ = _static_git_runner({src / "alpha": ["SKILL.md"]})
    r_walk_timeout = drift.check_drift(
        source_root=src,
        harnesses=["claude"],
        home=home,
        env={},
        timeout=1.0,
        git_runner=runner,
        clock=lambda: next(ticks, 5.0),
    )
    assert r_walk_timeout.status == "timeout"

    # 7. PermissionError reading destination file and os.walk onerror propagation.
    def fail_read_bytes(self: Path) -> bytes:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", fail_read_bytes)
    r_perm = drift.check_drift(
        source_root=src, harnesses=["claude"], home=home, env={}, git_runner=runner
    )
    assert r_perm.status == "error"
    monkeypatch.undo()

    with pytest.raises(PermissionError):
        drift._raise_os_error(PermissionError("walk denied"))

    # 8. Deadline expiry before git_runner.
    early_ticks = iter([0.0, 5.0])
    r_early = drift.check_drift(
        source_root=src,
        harnesses=["claude"],
        home=home,
        env={},
        timeout=1.0,
        git_runner=runner,
        clock=lambda: next(early_ticks, 5.0),
    )
    assert r_early.status == "timeout"

    # 9. CLI fail-open prints nothing to stdout or stderr and exits 0 even with --exit-code.
    rc = drift.main(
        ["--source-root", str(tmp_path / "does-not-exist"), "--claude", "--exit-code"]
    )
    captured = capsys.readouterr()
    assert rc == 0
    assert captured.out == ""
    assert captured.err == ""


def test_formatting_exit_codes_and_unknown_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    single = drift.DriftReport(
        "ok",
        harnesses=(drift.HarnessDrift("claude", tmp_path, ("wrap",)),),
    )
    line_single = drift.format_warning(single)
    assert line_single is not None
    assert "\n" not in line_single
    assert "1 installed skill drifted (claude)" in line_single
    assert "install-skills" in line_single

    plural = drift.DriftReport(
        "ok",
        harnesses=(drift.HarnessDrift("claude", tmp_path, ("wrap", "smoke-test")),),
    )
    line_plural = drift.format_warning(plural)
    assert line_plural is not None
    assert "2 installed skills drifted (claude)" in line_plural

    multi = drift.DriftReport(
        "ok",
        harnesses=(
            drift.HarnessDrift("agents", tmp_path, ("wrap",)),
            drift.HarnessDrift("claude", tmp_path, ("wrap", "smoke-test")),
            drift.HarnessDrift("qwen", tmp_path, ()),
        ),
    )
    line_multi = drift.format_warning(multi)
    assert line_multi is not None
    assert "\n" not in line_multi
    assert "(agents: 1, claude: 2)" in line_multi
    assert "qwen" not in line_multi
    assert "install-skills" in line_multi

    # CLI exit codes: 0 by default on drift, 1 with --exit-code, 2 on unknown flag.
    monkeypatch.setattr(drift, "check_drift", lambda **_: single)
    assert drift.main(["--claude"]) == 0
    assert capsys.readouterr().out.strip() == line_single
    assert drift.main(["--claude", "--exit-code"]) == 1
    assert capsys.readouterr().out.strip() == line_single

    with pytest.raises(SystemExit) as exc_info:
        drift.main(["--no-such-flag"])
    assert exc_info.value.code == 2


def test_default_git_runner_nonzero_raises(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError):
        drift.default_git_runner(tmp_path, timeout=2.0)


def test_cli_subprocess_contract(tmp_path: Path) -> None:
    """Real-process CLI contract: proves __main__, SKILLS_SRC_ROOT, one-line stdout, exit 0."""
    src = tmp_path / "src"
    home = tmp_path / "home"
    skill_dir = src / "fam" / "alpha"
    _write_bytes(skill_dir / "SKILL.md", b"# alpha\n")
    env = _isolated_env(home, SKILLS_SRC_ROOT=str(src))
    subprocess.run(
        ["git", "init", "-q"], cwd=src / "fam", check=True, capture_output=True, env=env
    )
    subprocess.run(
        ["git", "add", "-A"], cwd=src / "fam", check=True, capture_output=True, env=env
    )
    (home / ".claude").mkdir(parents=True)

    proc = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--claude"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0
    assert proc.stderr == ""
    lines = proc.stdout.splitlines()
    assert len(lines) == 1
    assert "1 installed skill drifted (claude)" in lines[0]
    assert "install-skills" in lines[0]


def test_installer_parity_contract(tmp_path: Path) -> None:
    """Parity contract against install-skills.sh --check (and install-skills.bat on Windows)."""
    src = tmp_path / "src"
    home = tmp_path / "home"
    fam = src / "fam"
    skill = fam / "alpha"
    _write_bytes(skill / "SKILL.md", b"# alpha\nline2\n")
    _write_bytes(skill / "scripts" / "tool.py", b"print('hi')\n")
    _write_bytes(skill / ".skillpack", b"EXTRA.txt\n")
    _write_bytes(skill / "EXTRA.txt", b"extra\n")
    _write_bytes(skill / "README.md", b"dev-only\n")

    env = _isolated_env(home, SKILLS_SRC_ROOT=str(src))
    subprocess.run(
        ["git", "init", "-q"], cwd=fam, check=True, capture_output=True, env=env
    )
    subprocess.run(
        ["git", "add", "-A"], cwd=fam, check=True, capture_output=True, env=env
    )
    # Untracked file must be ignored by both installers and check_skills_drift.
    _write_bytes(skill / "scripts" / "untracked.py", b"junk\n")

    bash_bin = _find_bash()

    def run_sh_check(extra_env: dict[str, str] | None = None) -> int:
        assert bash_bin is not None
        run_env = dict(env)
        if extra_env:
            run_env.update(extra_env)
        res = subprocess.run(
            [bash_bin, str(INSTALL_SH), "--check", "--claude"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=run_env,
            check=False,
        )
        return res.returncode

    def run_bat_check(extra_env: dict[str, str] | None = None) -> int:
        run_env = dict(env)
        if extra_env:
            run_env.update(extra_env)
        res = subprocess.run(
            ["cmd", "/c", str(INSTALL_BAT), "--check", "--claude"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            env=run_env,
            check=False,
        )
        return res.returncode

    def assert_parity(
        expected_drifted: bool, *, autocrlf: bool = False, check_bat: bool = True
    ) -> None:
        extra_env = (
            {
                "GIT_CONFIG_COUNT": "1",
                "GIT_CONFIG_KEY_0": "core.autocrlf",
                "GIT_CONFIG_VALUE_0": "true",
            }
            if autocrlf
            else None
        )
        report = drift.check_drift(
            source_root=src, harnesses=["claude"], home=home, env=env
        )
        assert report.status == "ok"
        assert report.has_drift is expected_drifted

        expected_rc = 1 if expected_drifted else 0
        if bash_bin is not None:
            assert run_sh_check(extra_env) == expected_rc
        if check_bat and os.name == "nt":
            assert run_bat_check(extra_env) == expected_rc

    dest_skill = home / ".claude" / "skills" / "alpha"

    # 1. Missing installed skill -> drifted.
    assert_parity(True)

    # 2. Clean mirror -> clean on both .sh and .bat.
    _mirror_files(
        dest_skill,
        {
            "SKILL.md": b"# alpha\nline2\n",
            "scripts/tool.py": b"print('hi')\n",
            "EXTRA.txt": b"extra\n",
        },
    )
    assert_parity(False)

    # 3. Clean mirror + ignored destination caches -> clean (check_skills_drift
    #    and install-skills.sh ignore __pycache__/.pytest_cache; robocopy /XD
    #    still sets exit bit 2 in install-skills.bat, so skip .bat for this step).
    _write_bytes(dest_skill / "scripts" / "__pycache__" / "tool.pyc", b"\x00")
    _write_bytes(dest_skill / ".pytest_cache" / "state", b"x")
    assert_parity(False, check_bat=False)
    shutil.rmtree(dest_skill / "scripts" / "__pycache__")
    shutil.rmtree(dest_skill / ".pytest_cache")

    # 4. Changed file -> drifted.
    _write_bytes(dest_skill / "scripts" / "tool.py", b"print('bye')\n")
    assert_parity(True)
    _write_bytes(dest_skill / "scripts" / "tool.py", b"print('hi')\n")

    # 5. CRLF-only drift with core.autocrlf=true -> drifted.
    _write_bytes(dest_skill / "SKILL.md", b"# alpha\r\nline2\r\n")
    assert_parity(True, autocrlf=True)
    _write_bytes(dest_skill / "SKILL.md", b"# alpha\nline2\n")

    # 6. Extra removed file in destination -> drifted.
    _write_bytes(dest_skill / "obsolete.txt", b"old\n")
    assert_parity(True)
    (dest_skill / "obsolete.txt").unlink()

    # 7. .skillpack extra file changed -> drifted.
    _write_bytes(dest_skill / "EXTRA.txt", b"stale\n")
    assert_parity(True)
