"""Tests for install-skills.sh.

Covers argument parsing, --help, dry-run, allowlist staging (git-tracked
top-level allowlist + .skillpack), and the existing-only default destination
behavior (default mode installs only to harness dirs that already exist;
explicit flags force-create).

Mock skills are created with conftest.make_skill, which initializes a real git
repo and stages the files - the installer enumerates shippable content via
`git ls-files`, so a bare `.git` marker would stage nothing.
"""

import json
import os
import shlex
import shutil
import stat
import subprocess
import sys

import pytest

from .conftest import make_skill, run_install_script


def home_with(tmp_path, *harness_dirs):
    """env_override pointing HOME at tmp_path, with the named parent harness
    dirs (e.g. ".claude") pre-created so default mode treats them as present."""
    for harness in harness_dirs:
        (tmp_path / harness).mkdir(parents=True, exist_ok=True)
    return {
        "HOME": str(tmp_path),
        "HERMES_HOME": str(tmp_path / "hermes-home"),
        "USERPROFILE": str(tmp_path),
    }


class TestMirrorPreservesCaches:
    """Caches survive reinstalls; unshipped output and stale files do not."""

    def test_caches_survive_but_unshipped_output_is_removed(self, tmp_repo, tmp_path):
        env = home_with(tmp_path, ".claude")
        make_skill(tmp_repo, "keeper", files={"SKILL.md": "# keeper v1\n"})
        result = run_install_script(tmp_repo, "-y", "keeper", env_override=env)
        assert result.returncode == 0
        dest = tmp_path / ".claude" / "skills" / "keeper"
        assert (dest / "SKILL.md").exists()

        (dest / "reports").mkdir()
        (dest / "reports" / "april.md").write_text("spend report\n")
        (dest / "__pycache__").mkdir()
        (dest / "__pycache__" / "x.pyc").write_text("junk\n")
        (dest / "stale.txt").write_text("left by an older install\n")

        # Change the source so the update path (mirror_tree) actually runs.
        # Use a different string length to ensure size-based update detection.
        (tmp_repo / "keeper" / "SKILL.md").write_text("# keeper version two\n")
        subprocess.run(
            ["git", "add", "SKILL.md"],
            cwd=tmp_repo / "keeper",
            check=True,
            capture_output=True,
        )

        result = run_install_script(tmp_repo, "-y", "keeper", env_override=env)
        assert result.returncode == 0
        assert (dest / "SKILL.md").read_text() == "# keeper version two\n"
        assert not (dest / "reports").exists()
        assert (dest / "__pycache__" / "x.pyc").exists()
        assert not (dest / "stale.txt").exists()


class TestHelpAndUsage:
    def test_help_long_flag_shows_usage_and_exits_zero(self, tmp_repo):
        result = run_install_script(tmp_repo, "--help")
        assert result.returncode == 0
        assert "Usage:" in result.stdout
        assert "install-skills.sh" in result.stdout
        assert "-y / --yes" in result.stdout
        assert "-n / --dry-run" in result.stdout

    def test_short_help_flag_shows_usage_and_exits_zero(self, tmp_repo):
        result = run_install_script(tmp_repo, "-h")
        assert result.returncode == 0
        assert "Usage:" in result.stdout

    def test_help_lists_all_destination_flags(self, tmp_repo):
        result = run_install_script(tmp_repo, "--help")
        for flag in [
            "--agents",
            "--claude",
            "--gemini",
            "--hermes",
            "--qwen",
            "--all",
            "--check",
        ]:
            assert flag in result.stdout, f"Flag '{flag}' not in help output"

    def test_help_first_line(self, tmp_repo):
        result = run_install_script(tmp_repo, "-h")
        assert result.returncode == 0
        first = result.stdout.strip().split("\n")[0]
        assert (
            first == "Install skills from this repo into one or more agent config dirs."
        )

    def test_help_documents_existing_only_default(self, tmp_repo):
        result = run_install_script(tmp_repo, "--help")
        assert "ALREADY EXIST" in result.stdout


class TestArgumentErrors:
    def test_unknown_long_flag_exits_two(self, tmp_repo):
        result = run_install_script(tmp_repo, "--bogus-flag")
        assert result.returncode == 2
        assert "unknown flag" in result.stderr

    def test_unknown_short_flag_exits_two(self, tmp_repo):
        result = run_install_script(tmp_repo, "-z")
        assert result.returncode == 2
        assert "unknown flag" in result.stderr

    def test_retired_flags_are_rejected(self, tmp_repo):
        """--pi/--codex were retired for the agents-canonical model."""
        for flag in ("--pi", "--codex"):
            result = run_install_script(tmp_repo, flag)
            assert result.returncode == 2, f"{flag} should now be unknown"
            assert "unknown flag" in result.stderr


class TestDryRun:
    def test_dry_run_short_flag_does_not_create_dest(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "dry-skill")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-n", "dry-skill", env_override=env)
        assert result.returncode == 0
        assert "install dry-skill" in result.stdout
        assert not (tmp_path / ".claude" / "skills" / "dry-skill").exists()

    def test_dry_run_long_flag_does_not_create_dest(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "dry-long")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "--dry-run", "dry-long", env_override=env)
        assert result.returncode == 0
        assert not (tmp_path / ".claude" / "skills" / "dry-long").exists()


def make_writable_and_retry(func, path, _exc_info):
    """Allow the malformed-git fixture to remove Windows read-only git objects."""
    os.chmod(path, stat.S_IWRITE)
    func(path)


def test_git_enumeration_failure_is_fatal(tmp_repo, tmp_path):
    skill = make_skill(tmp_repo, "broken")
    handler_keyword = "onexc" if sys.version_info >= (3, 12) else "onerror"
    shutil.rmtree(skill / ".git", **{handler_keyword: make_writable_and_retry})
    (skill / ".git").write_text("gitdir: missing-git-directory\n")
    result = run_install_script(
        tmp_repo,
        "--claude",
        "-y",
        "broken",
        env_override={"HOME": str(tmp_path)},
    )
    assert result.returncode == 1
    assert "could not enumerate tracked files" in result.stderr


def test_comparison_infrastructure_failure_is_fatal(tmp_repo, tmp_path):
    make_skill(tmp_repo, "compare-broken")
    hermes_home = tmp_path / "hermes-home"
    env = {"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)}
    installed = run_install_script(
        tmp_repo, "--hermes", "-y", "compare-broken", env_override=env
    )
    assert installed.returncode == 0

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    invocations = fake_bin / "diff-invocations"
    if os.name == "nt":
        fake_bin_path = subprocess.run(
            ["cygpath", "-u", str(fake_bin)], capture_output=True, check=True, text=True
        ).stdout.strip()
        shell_path = subprocess.run(
            ["bash", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        env["PATH"] = f"{fake_bin_path}:{shell_path}"
    else:
        fake_bin_path = str(fake_bin)
        env["PATH"] = f"{fake_bin}{os.pathsep}{os.environ['PATH']}"

    invocation_path = shlex.quote(f"{fake_bin_path}/diff-invocations")
    fake_diff = fake_bin / "diff"
    fake_diff.write_bytes(
        (
            "#!/usr/bin/env bash\n"
            f"printf 'call\\n' >> {invocation_path}\n"
            f"printf '%s\\n' \"$@\" >> {invocation_path}\n"
            "exit 2\n"
        ).encode()
    )
    fake_diff.chmod(fake_diff.stat().st_mode | stat.S_IXUSR)

    result = run_install_script(
        tmp_repo, "--check", "--hermes", "compare-broken", env_override=env
    )
    assert result.returncode != 0
    assert "could not compare compare-broken" in result.stderr
    diff_args = invocations.read_text().splitlines()
    assert diff_args[0] == "call"
    diff_args = diff_args[1:]
    assert diff_args[:9] == [
        "-rq",
        "-x",
        "__pycache__",
        "-x",
        "*.pyc",
        "-x",
        "*.pyo",
        "-x",
        ".pytest_cache",
    ]
    assert len(diff_args) == 11
    assert diff_args[-2].rsplit("/", 1)[-1].startswith("skillinst.")
    assert diff_args[-1].endswith("/hermes-home/skills/compare-broken")


def test_setup_debuggers_runs_selected_skill_script(tmp_repo, tmp_path):
    make_skill(
        tmp_repo,
        "using-a-debugger",
        files={
            "SKILL.md": "# using-a-debugger\n",
            "scripts/setup-debuggers.py": "# test probe\n",
        },
    )
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_python = fake_bin / "python3"
    fake_python.write_text('#!/usr/bin/env bash\nprintf "debugger setup invoked\\n"\n')
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IXUSR)
    if os.name == "nt":
        fake_bin_path = subprocess.run(
            ["cygpath", "-u", str(fake_bin)], capture_output=True, check=True, text=True
        ).stdout.strip()
        shell_path = subprocess.run(
            ["bash", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        env_path = f"{fake_bin_path}:{shell_path}"
    else:
        env_path = f"{fake_bin}{os.pathsep}{os.environ['PATH']}"
    env = home_with(tmp_path)
    env["PATH"] = env_path

    result = run_install_script(
        tmp_repo,
        "--agents",
        "-y",
        "--setup-debuggers",
        "using-a-debugger",
        env_override=env,
    )
    assert result.returncode == 0
    assert "debugger setup invoked" in result.stdout


def test_check_skips_debugger_setup_on_clean_install(tmp_repo, tmp_path):
    make_skill(
        tmp_repo,
        "using-a-debugger",
        files={
            "SKILL.md": "# using-a-debugger\n",
            "scripts/setup-debuggers.py": "# test probe\n",
        },
    )
    base_env = {"HOME": str(tmp_path)}
    installed = run_install_script(
        tmp_repo,
        "--agents",
        "-y",
        "using-a-debugger",
        env_override=base_env,
    )
    assert installed.returncode == 0

    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    marker = tmp_path / "debugger-setup-ran"
    fake_python = fake_bin / "python3"
    fake_python.write_text(f"#!/usr/bin/env bash\ntouch '{marker}'\n")
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IXUSR)
    if os.name == "nt":
        fake_bin_path = subprocess.run(
            ["cygpath", "-u", str(fake_bin)], capture_output=True, check=True, text=True
        ).stdout.strip()
        shell_path = subprocess.run(
            ["bash", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        env_path = f"{fake_bin_path}:{shell_path}"
    else:
        env_path = f"{fake_bin}{os.pathsep}{os.environ['PATH']}"
    env = {"HOME": str(tmp_path), "PATH": env_path}

    result = run_install_script(
        tmp_repo,
        "--check",
        "--agents",
        "--setup-debuggers",
        "using-a-debugger",
        env_override=env,
    )

    assert result.returncode == 0
    assert not marker.exists()


def test_setup_debuggers_uses_nested_using_a_debugger_path(tmp_repo, tmp_path):
    make_skill(
        tmp_repo,
        "working-method/using-a-debugger",
        files={
            "SKILL.md": "# using-a-debugger\n",
            "scripts/setup-debuggers.py": "print('nested setup running')\n",
        },
    )
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    fake_python = fake_bin / "python3"
    fake_python.write_text(
        "#!/usr/bin/env bash\nprintf 'nested debugger setup invoked\\n'\n"
    )
    fake_python.chmod(fake_python.stat().st_mode | stat.S_IXUSR)
    if os.name == "nt":
        fake_bin_path = subprocess.run(
            ["cygpath", "-u", str(fake_bin)], capture_output=True, check=True, text=True
        ).stdout.strip()
        shell_path = subprocess.run(
            ["bash", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
        env_path = f"{fake_bin_path}:{shell_path}"
    else:
        env_path = f"{fake_bin}{os.pathsep}{os.environ['PATH']}"
    env = home_with(tmp_path)
    env["PATH"] = env_path

    result = run_install_script(
        tmp_repo,
        "--agents",
        "-y",
        "--setup-debuggers",
        "using-a-debugger",
        env_override=env,
    )
    assert result.returncode == 0
    assert "nested debugger setup invoked" in result.stdout


class TestInstallContent:
    def test_yes_installs_skill_md(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "yes-skill")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "yes-skill", env_override=env)
        assert result.returncode == 0
        assert (tmp_path / ".claude" / "skills" / "yes-skill" / "SKILL.md").exists()

    def test_allowlisted_subdir_content_copies(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "withref",
            files={
                "SKILL.md": "# withref\n",
                "references/note.txt": "hello\n",
            },
        )
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "withref", env_override=env)
        assert result.returncode == 0
        dest = tmp_path / ".claude" / "skills" / "withref"
        assert (dest / "SKILL.md").exists()
        assert (dest / "references" / "note.txt").read_text() == "hello\n"


class TestDestinationFlags:
    """Explicit flags target a single harness and force-create it even when
    the harness dir does not already exist (HOME here has no harness dirs)."""

    def test_agents_flag(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "agents-skill")
        result = run_install_script(
            tmp_repo,
            "--agents",
            "-y",
            "agents-skill",
            env_override={"HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (tmp_path / ".agents" / "skills" / "agents-skill" / "SKILL.md").exists()

    def test_claude_flag(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "claude-skill")
        result = run_install_script(
            tmp_repo,
            "--claude",
            "-y",
            "claude-skill",
            env_override={"HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (tmp_path / ".claude" / "skills" / "claude-skill" / "SKILL.md").exists()

    def test_gemini_flag(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "gemini-skill")
        result = run_install_script(
            tmp_repo,
            "--gemini",
            "-y",
            "gemini-skill",
            env_override={"HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (
            tmp_path / ".gemini" / "config" / "skills" / "gemini-skill" / "SKILL.md"
        ).exists()

    def test_qwen_flag(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "qwen-skill")
        result = run_install_script(
            tmp_repo,
            "--qwen",
            "-y",
            "qwen-skill",
            env_override={"HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (tmp_path / ".qwen" / "skills" / "qwen-skill" / "SKILL.md").exists()


class TestExistingOnlyDefault:
    """Default mode (no agent flag) installs only to harness dirs that already
    exist; absent harnesses are skipped, not created."""

    def test_installs_to_each_existing_harness(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "deux")
        env = home_with(
            tmp_path, ".claude", ".gemini/config", ".qwen"
        )  # .agents absent
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        assert (tmp_path / ".claude" / "skills" / "deux" / "SKILL.md").exists()
        assert (
            tmp_path / ".gemini" / "config" / "skills" / "deux" / "SKILL.md"
        ).exists()
        assert (tmp_path / ".qwen" / "skills" / "deux" / "SKILL.md").exists()
        assert not (tmp_path / ".agents").exists()
        assert "skip agents" in result.stdout

    def test_skips_absent_harness(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "solo")
        env = home_with(tmp_path, ".claude")  # only claude present
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        assert (tmp_path / ".claude" / "skills" / "solo" / "SKILL.md").exists()
        assert not (tmp_path / ".gemini").exists()
        assert not (tmp_path / ".agents").exists()
        assert not (tmp_path / ".qwen").exists()

    def test_no_existing_harness_exits_zero_with_message(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "lonely")
        env = {
            "HOME": str(tmp_path),
            "HERMES_HOME": str(tmp_path / "hermes-home"),
        }  # no harness dirs at all
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        assert "No existing skill destinations" in result.stdout
        for harness in (".agents", ".claude", ".gemini", ".qwen"):
            assert not (tmp_path / harness).exists()

    def test_explicit_flag_creates_absent_harness(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "forced")
        env = {"HOME": str(tmp_path)}  # .gemini absent
        result = run_install_script(
            tmp_repo, "--gemini", "-y", "forced", env_override=env
        )
        assert result.returncode == 0
        assert (
            tmp_path / ".gemini" / "config" / "skills" / "forced" / "SKILL.md"
        ).exists()

    def test_all_flag_force_creates_every_harness(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "everywhere")
        env = {"HOME": str(tmp_path)}  # nothing exists
        result = run_install_script(
            tmp_repo, "--all", "-y", "everywhere", env_override=env
        )
        assert result.returncode == 0
        assert (tmp_path / ".agents" / "skills" / "everywhere" / "SKILL.md").exists()
        assert (tmp_path / ".claude" / "skills" / "everywhere" / "SKILL.md").exists()
        assert (
            tmp_path / ".gemini" / "config" / "skills" / "everywhere" / "SKILL.md"
        ).exists()
        assert (tmp_path / ".qwen" / "skills" / "everywhere" / "SKILL.md").exists()


class TestHermesDestination:
    def test_hermes_home_wins_over_localappdata_and_home(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "hermes-precedence")
        hermes_home = tmp_path / "explicit-hermes-home"
        localappdata = tmp_path / "local-app-data"
        result = run_install_script(
            tmp_repo,
            "--hermes",
            "-y",
            "hermes-precedence",
            env_override={
                "HERMES_HOME": str(hermes_home),
                "LOCALAPPDATA": str(localappdata),
                "HOME": str(tmp_path / "home"),
                "OSTYPE": "msys",
            },
        )
        assert result.returncode == 0
        assert (hermes_home / "skills" / "hermes-precedence" / "SKILL.md").exists()
        assert not (localappdata / "hermes").exists()

    def test_msys_uses_localappdata_when_hermes_home_is_absent(
        self, tmp_repo, tmp_path
    ):
        make_skill(tmp_repo, "hermes-localappdata")
        localappdata = tmp_path / "local-app-data"
        result = run_install_script(
            tmp_repo,
            "--hermes",
            "-y",
            "hermes-localappdata",
            env_override={
                "HERMES_HOME": "",
                "LOCALAPPDATA": str(localappdata),
                "HOME": str(tmp_path / "home"),
                "OSTYPE": "msys",
            },
        )
        assert result.returncode == 0
        assert (
            localappdata / "hermes" / "skills" / "hermes-localappdata" / "SKILL.md"
        ).exists()

    def test_hermes_uses_home_fallback_when_other_sources_are_absent(
        self, tmp_repo, tmp_path
    ):
        make_skill(tmp_repo, "hermes-home-fallback")
        home = tmp_path / "home"
        result = run_install_script(
            tmp_repo,
            "--hermes",
            "-y",
            "hermes-home-fallback",
            env_override={"HERMES_HOME": "", "LOCALAPPDATA": "", "HOME": str(home)},
        )
        assert result.returncode == 0
        assert (
            home / ".hermes" / "skills" / "hermes-home-fallback" / "SKILL.md"
        ).exists()

    @pytest.mark.skipif(
        shutil.which("cygpath") is None, reason="cygpath is not available"
    )
    def test_hermes_home_is_normalized_with_cygpath(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "hermes-normalized")
        fake_bin = tmp_path / "fake-bin"
        fake_bin.mkdir()
        raw_home = tmp_path / "un-normalized-hermes-home"
        normalized_home = tmp_path / "normalized-hermes-home"
        real_cygpath = shutil.which("cygpath")
        assert real_cygpath is not None
        real_cygpath_shell = subprocess.run(
            ["cygpath", "-u", real_cygpath], capture_output=True, check=True, text=True
        ).stdout.strip()
        normalized_home_shell = subprocess.run(
            ["cygpath", "-u", str(normalized_home)],
            capture_output=True,
            check=True,
            text=True,
        ).stdout.strip()
        fake_bin_path = subprocess.run(
            ["cygpath", "-u", str(fake_bin)], capture_output=True, check=True, text=True
        ).stdout.strip()
        shell_path = subprocess.run(
            ["bash", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            check=True,
            text=True,
        ).stdout

        invocations = fake_bin / "cygpath-invocations"
        invocation_path = shlex.quote(f"{fake_bin_path}/cygpath-invocations")
        fake_cygpath = fake_bin / "cygpath"
        fake_cygpath.write_bytes(
            (
                "#!/usr/bin/env bash\n"
                f"printf 'call\\n' >> {invocation_path}\n"
                f"printf '%s\\n' \"$@\" >> {invocation_path}\n"
                'if [ "$1" = -u ]; then\n'
                f"    printf '%s\\n' {shlex.quote(normalized_home_shell)}\n"
                "else\n"
                f'    {shlex.quote(real_cygpath_shell)} "$@"\n'
                "fi\n"
            ).encode()
        )
        fake_cygpath.chmod(fake_cygpath.stat().st_mode | stat.S_IXUSR)

        result = run_install_script(
            tmp_repo,
            "--hermes",
            "-y",
            "hermes-normalized",
            env_override={
                "HERMES_HOME": str(raw_home),
                "HOME": str(tmp_path / "home"),
                "PATH": f"{fake_bin_path}:{shell_path}",
            },
        )
        assert result.returncode == 0
        assert (normalized_home / "skills" / "hermes-normalized" / "SKILL.md").exists()
        cygpath_args = invocations.read_text().splitlines()
        assert cygpath_args[:3] == ["call", "-u", str(raw_home)]
        assert cygpath_args[3:5] == ["call", "-w"]
        assert len(cygpath_args) == 6
        assert cygpath_args[5].rstrip("/").endswith("/hermes-normalized")

    def test_hermes_flag_installs_to_override_home(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "hermes-skill")
        hermes_home = tmp_path / "hermes-home"
        result = run_install_script(
            tmp_repo,
            "--hermes",
            "-y",
            "hermes-skill",
            env_override={"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (hermes_home / "skills" / "hermes-skill" / "SKILL.md").exists()

    def test_default_mode_includes_existing_hermes_home(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "hermes-default")
        hermes_home = tmp_path / "hermes-home"
        hermes_home.mkdir()
        result = run_install_script(
            tmp_repo,
            "-y",
            "hermes-default",
            env_override={"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (hermes_home / "skills" / "hermes-default" / "SKILL.md").exists()

    def test_default_mode_skips_missing_hermes_home(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "hermes-absent")
        hermes_home = tmp_path / "hermes-home"
        result = run_install_script(
            tmp_repo,
            "-y",
            "hermes-absent",
            env_override={"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert not hermes_home.exists()

    def test_all_flag_includes_hermes(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "hermes-all")
        hermes_home = tmp_path / "hermes-home"
        result = run_install_script(
            tmp_repo,
            "--all",
            "-y",
            "hermes-all",
            env_override={"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)},
        )
        assert result.returncode == 0
        assert (hermes_home / "skills" / "hermes-all" / "SKILL.md").exists()


class TestCheckMode:
    def test_check_returns_one_for_missing_install(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "missing-check")
        result = run_install_script(
            tmp_repo,
            "--check",
            "--hermes",
            "missing-check",
            env_override={
                "HERMES_HOME": str(tmp_path / "hermes-home"),
                "HOME": str(tmp_path),
            },
        )
        assert result.returncode == 1
        assert "install missing-check" in result.stdout

    def test_check_returns_zero_after_install(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "clean-check")
        hermes_home = tmp_path / "hermes-home"
        env = {"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)}
        installed = run_install_script(
            tmp_repo, "--hermes", "-y", "clean-check", env_override=env
        )
        assert installed.returncode == 0

        result = run_install_script(
            tmp_repo, "--check", "--hermes", "clean-check", env_override=env
        )
        assert result.returncode == 0
        assert "unchanged clean-check (hermes)" in result.stdout

    def test_check_returns_one_for_changed_install(self, tmp_repo, tmp_path):
        skill = make_skill(tmp_repo, "changed-check")
        hermes_home = tmp_path / "hermes-home"
        env = {"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)}
        installed = run_install_script(
            tmp_repo, "--hermes", "-y", "changed-check", env_override=env
        )
        assert installed.returncode == 0
        (skill / "SKILL.md").write_text("# changed-check v2\n")

        result = run_install_script(
            tmp_repo, "--check", "--hermes", "changed-check", env_override=env
        )
        assert result.returncode == 1
        assert "~ SKILL.md (changed)" in result.stdout

    def test_check_does_not_modify_destination(self, tmp_repo, tmp_path):
        skill = make_skill(tmp_repo, "immutable-check")
        hermes_home = tmp_path / "hermes-home"
        env = {"HERMES_HOME": str(hermes_home), "HOME": str(tmp_path)}
        installed = run_install_script(
            tmp_repo, "--hermes", "-y", "immutable-check", env_override=env
        )
        assert installed.returncode == 0
        dest = hermes_home / "skills" / "immutable-check" / "SKILL.md"
        before = dest.read_text()
        (skill / "SKILL.md").write_text("# immutable-check v2\n")

        result = run_install_script(
            tmp_repo, "--check", "--hermes", "immutable-check", env_override=env
        )
        assert result.returncode == 1
        assert dest.read_text() == before


class TestDefaultSelection:
    def test_default_installs_all_skills(self, tmp_repo, tmp_path):
        for name in ("alpha", "beta", "gamma"):
            make_skill(tmp_repo, name)
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        skills = tmp_path / ".claude" / "skills"
        for name in ("alpha", "beta", "gamma"):
            assert (skills / name / "SKILL.md").exists()

    def test_default_installs_two_level_family_skills(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "maintenance/docs-update",
            files={"SKILL.md": "# family docs update\n"},
        )
        make_skill(
            tmp_repo, "maintenance/runbook", files={"SKILL.md": "# family runbook\n"}
        )
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        skills = tmp_path / ".claude" / "skills"
        assert not (skills / "maintenance").exists()
        assert (
            skills / "docs-update" / "SKILL.md"
        ).read_text() == "# family docs update\n"
        assert (skills / "runbook" / "SKILL.md").read_text() == "# family runbook\n"

    def test_default_skips_duplicate_skill_names(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "notes",
            files={"SKILL.md": "# top level notes\n"},
        )
        make_skill(
            tmp_repo,
            "maintenance/notes",
            files={"SKILL.md": "# family notes\n"},
        )
        make_skill(
            tmp_repo,
            "maintenance/runbook",
            files={"SKILL.md": "# family runbook\n"},
        )
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        skills = tmp_path / ".claude" / "skills"
        assert (skills / "notes" / "SKILL.md").read_text() == "# family notes\n"
        assert (skills / "runbook" / "SKILL.md").read_text() == "# family runbook\n"

    def test_skips_dirs_without_skill_md(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "real-skill")
        # A plain directory without a .git marker is not an installable skill.
        non_skill = tmp_repo / "not-a-submodule"
        non_skill.mkdir()
        (non_skill / "SKILL.md").write_text("# not a submodule\n")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        skills = tmp_path / ".claude" / "skills"
        assert (skills / "real-skill" / "SKILL.md").exists()
        assert not (skills / "not-a-submodule").exists()

    def test_skips_skill_without_skill_md(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "real-skill")
        make_skill(tmp_repo, "no-content", files={"README.md": "just a readme\n"})
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", env_override=env)
        assert result.returncode == 0
        assert not (tmp_path / ".claude" / "skills" / "no-content").exists()


class TestAllowlistStaging:
    def test_non_allowlisted_toplevel_is_excluded(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "trim",
            files={
                "SKILL.md": "# trim\n",
                "scripts/run.sh": "echo hi\n",  # allowlisted
                "README.md": "readme\n",  # not allowlisted
                ".gitignore": "*.tmp\n",  # not allowlisted
                "evals/case.md": "eval\n",  # not allowlisted
            },
        )
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "trim", env_override=env)
        assert result.returncode == 0
        dest = tmp_path / ".claude" / "skills" / "trim"
        assert (dest / "SKILL.md").exists()
        assert (dest / "scripts" / "run.sh").exists()
        assert not (dest / "README.md").exists()
        assert not (dest / ".gitignore").exists()
        assert not (dest / "evals").exists()
        assert not (dest / ".git").exists()

    def test_skillpack_extends_allowlist(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "packed",
            files={
                "SKILL.md": "# packed\n",
                "hooks/hook.sh": "echo hook\n",  # shipped via .skillpack
                "extras/data.txt": "x\n",  # not declared -> excluded
                ".skillpack": "hooks\n",
            },
        )
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "packed", env_override=env)
        assert result.returncode == 0
        dest = tmp_path / ".claude" / "skills" / "packed"
        assert (dest / "hooks" / "hook.sh").exists()
        assert not (dest / "extras").exists()
        assert not (dest / ".skillpack").exists()  # manifest itself never ships


class TestSelective:
    def test_single_skill_selection(self, tmp_repo, tmp_path):
        for name in ("alpha", "beta", "gamma"):
            make_skill(tmp_repo, name)
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "beta", env_override=env)
        assert result.returncode == 0
        skills = tmp_path / ".claude" / "skills"
        assert (skills / "beta" / "SKILL.md").exists()
        assert not (skills / "alpha").exists()
        assert not (skills / "gamma").exists()

    def test_multiple_skill_selection(self, tmp_repo, tmp_path):
        for name in ("alpha", "beta", "gamma"):
            make_skill(tmp_repo, name)
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "alpha", "gamma", env_override=env)
        assert result.returncode == 0
        skills = tmp_path / ".claude" / "skills"
        assert (skills / "alpha" / "SKILL.md").exists()
        assert not (skills / "beta").exists()
        assert (skills / "gamma" / "SKILL.md").exists()


class TestOutputMessages:
    def test_dry_run_shows_install_message(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "msg-skill")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-n", "msg-skill", env_override=env)
        assert result.returncode == 0
        assert "install msg-skill" in result.stdout

    def test_unknown_flag_message(self, tmp_repo):
        result = run_install_script(tmp_repo, "--fake")
        assert result.returncode == 2
        assert "unknown flag" in result.stderr


class TestUpdatePreview:
    """The update-an-already-installed-skill preview is rendered git-status
    style (+ new / ~ changed / - removed) with skill-relative paths. The
    clean tree is staged in a temp dir, but that absolute path must never
    leak into the user-facing preview (it reads like a bug otherwise)."""

    def test_update_preview_is_clean_and_symbolic(self, tmp_repo, tmp_path):
        skill = make_skill(
            tmp_repo,
            "evolve",
            files={
                "SKILL.md": "# evolve\nv1\n",
                "references/keep.md": "keep\n",
                "references/gone.md": "remove me\n",
            },
        )
        env = home_with(tmp_path, ".claude")

        # First install for real so the destination exists.
        first = run_install_script(tmp_repo, "-y", "evolve", env_override=env)
        assert first.returncode == 0
        dest = tmp_path / ".claude" / "skills" / "evolve"
        assert (dest / "references" / "gone.md").exists()

        # Evolve the skill: change SKILL.md, add a file, drop gone.md.
        (skill / "SKILL.md").write_text("# evolve\nv2 changed\n")
        (skill / "references" / "added.md").write_text("added\n")
        (skill / "references" / "gone.md").unlink()
        subprocess.run(["git", "add", "-A"], cwd=skill, check=True, capture_output=True)

        # Dry-run shows the diff preview without applying.
        result = run_install_script(tmp_repo, "-n", "evolve", env_override=env)
        assert result.returncode == 0
        out = result.stdout
        assert "~ SKILL.md (changed)" in out
        assert "+ references/added.md (new)" in out
        assert "- references/gone.md (removed, no longer shipped)" in out
        # The keep.md file is unchanged, so it must not appear.
        assert "keep.md" not in out
        # The TEMP staging dir must never leak into the preview.
        assert "skillinst" not in out


class TestHooksOption:
    """--hooks flag triggers hook check/registration via manage_hooks.py."""

    def test_help_lists_hooks_flags(self, tmp_repo):
        result = run_install_script(tmp_repo, "--help")
        assert result.returncode == 0
        assert "--hooks" in result.stdout
        assert "--prune-hooks" in result.stdout

    def test_install_with_hooks_registers_in_claude_settings(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "project-lock",
            files={
                "SKILL.md": "# project-lock\n",
                ".skillpack": "hooks/\n",
                "hooks/pre_tool_use.py": "#!/usr/bin/env python3\nprint('lock')\n",
            },
        )
        env = home_with(tmp_path, ".claude")
        result = run_install_script(
            tmp_repo, "-y", "--claude", "--hooks", "project-lock", env_override=env
        )
        assert result.returncode == 0
        assert "checking hooks" in result.stdout

        dest = tmp_path / ".claude" / "skills" / "project-lock"
        assert (dest / "hooks" / "pre_tool_use.py").exists()

        settings_file = tmp_path / ".claude" / "settings.json"
        assert settings_file.exists()
        settings_data = json.loads(settings_file.read_text(encoding="utf-8"))
        assert "PreToolUse" in settings_data.get("hooks", {})
        assert settings_data.get("env", {}).get("PROJECT_LOCK_ENFORCE") == "warn"

        decisions_file = tmp_path / ".claude" / "skills" / ".hook-decisions.json"
        assert decisions_file.exists()
        decisions = json.loads(decisions_file.read_text(encoding="utf-8"))
        assert (
            decisions.get("decisions", {})
            .get("project-lock/pre_tool_use", {})
            .get("decision")
            == "yes"
        )

    def test_hooks_check_mode_detects_unregistered(self, tmp_repo, tmp_path):
        make_skill(
            tmp_repo,
            "research-first",
            files={
                "SKILL.md": "# research-first\n",
                ".skillpack": "hooks/\n",
                "hooks/prompt-reminder.sh": "#!/usr/bin/env bash\necho rf\n",
            },
        )
        env = home_with(tmp_path, ".claude")
        # Install without hooks first
        run_install_script(
            tmp_repo, "-y", "--claude", "research-first", env_override=env
        )

        # Check with hooks mode -> should report drift (exit 1)
        check_result = run_install_script(
            tmp_repo,
            "--check",
            "--claude",
            "--hooks",
            "research-first",
            env_override=env,
        )
        assert check_result.returncode == 1
        assert "unregistered" in check_result.stdout


def make_debugger_and_hook_skill(repo_root):
    make_skill(
        repo_root,
        "using-a-debugger",
        files={
            "SKILL.md": "# using-a-debugger\n",
            "scripts/setup-debuggers.py": "# test probe\n",
        },
    )


def stub_python_environment(tmp_repo, tmp_path, stubs):
    """Put python stubs ahead of PATH and point every profile variable at tmp_path.

    `stubs` maps a command name to the body of its bash script. Returns the
    environment override and the directory holding the stubs.
    """
    fake_bin = tmp_path / "fake-bin"
    fake_bin.mkdir()
    for name, body in stubs.items():
        stub = fake_bin / name
        stub.write_bytes(f"#!/usr/bin/env bash\n{body}\n".encode())
        stub.chmod(stub.stat().st_mode | stat.S_IXUSR)
    if os.name == "nt":
        fake_bin_path = subprocess.run(
            ["cygpath", "-u", str(fake_bin)], capture_output=True, check=True, text=True
        ).stdout.strip()
        shell_path = subprocess.run(
            ["bash", "-lc", 'printf %s "$PATH"'],
            capture_output=True,
            check=True,
            text=True,
        ).stdout
    else:
        fake_bin_path = str(fake_bin)
        shell_path = os.environ["PATH"]
    env = home_with(tmp_path, ".claude")
    env["APPDATA"] = str(tmp_path / "appdata")
    env["LOCALAPPDATA"] = str(tmp_path / "localappdata")
    env["SKILLS_SRC_ROOT"] = tmp_repo.as_posix()
    env["PATH"] = f"{fake_bin_path}:{shell_path}"
    return env, fake_bin


@pytest.mark.parametrize("flag", ["--setup-debuggers", "--hooks"])
def test_python_older_than_floor_is_reported_before_any_copy(tmp_repo, tmp_path, flag):
    make_debugger_and_hook_skill(tmp_repo)
    marker = tmp_path / "script-ran"
    old_python = f"[ \"$1\" = -c ] && exit 1\ntouch '{marker.as_posix()}'"
    env, _ = stub_python_environment(
        tmp_repo, tmp_path, {"python3": old_python, "python": old_python}
    )

    result = run_install_script(tmp_repo, "-y", "--claude", flag, env_override=env)

    assert result.returncode == 1
    message = result.stderr.strip()
    assert len(message.splitlines()) == 1
    assert message.startswith(f"{flag}: Python 3.9 or newer is required, but ")
    assert "/python3 and " in message
    assert "/python are older or do not run" in message
    assert not marker.exists()
    assert not (tmp_path / ".claude" / "skills").exists()


def test_python_is_tried_when_python3_is_unsuitable(tmp_repo, tmp_path):
    make_debugger_and_hook_skill(tmp_repo)
    good_python = '[ "$1" = -c ] && exit 0\nprintf "stub python ran %s\\n" "$*"'
    env, _ = stub_python_environment(
        tmp_repo, tmp_path, {"python3": "exit 1", "python": good_python}
    )

    result = run_install_script(tmp_repo, "-n", "--claude", "--hooks", env_override=env)

    assert result.returncode == 0
    assert "stub python ran " in result.stdout
    assert "manage_hooks.py" in result.stdout


def build_python_free_path(tools_dir, tool_names):
    """Materialize #!/bin/sh wrapper scripts for tool_names in tools_dir.

    Avoids symlinking MSYS2 executables away from msys-2.0.dll on Windows and
    returns a POSIX PATH string suitable for install-skills.sh.
    """
    tools_dir.mkdir(parents=True, exist_ok=True)
    requested = set(tool_names)
    resolved = {}
    if os.name == "nt":
        probe = (
            'for name in "$@"; do\n'
            '  if [ "$name" = bash ] && [ -n "${BASH:-}" ] && [ -x "$BASH" ]; then\n'
            '    printf \'%s\\t%s\\n\' "$name" "$BASH"\n'
            '  elif p="$(type -P "$name")"; then\n'
            '    printf \'%s\\t%s\\n\' "$name" "$p"\n'
            "  fi\n"
            "done\n"
        )

        def run_stdout(cmd):
            return subprocess.run(
                cmd, capture_output=True, check=True, text=True
            ).stdout

        for line in run_stdout(
            ["bash", "-lc", probe, "bash", *tool_names]
        ).splitlines():
            name, sep, target = line.partition("\t")
            if sep and name in requested and target:
                resolved[name] = target
        path_value = run_stdout(["cygpath", "-u", str(tools_dir)]).strip()
    else:
        for name in tool_names:
            found = shutil.which(name)
            if found:
                resolved[name] = found
        path_value = str(tools_dir)

    for name, target in resolved.items():
        wrapper = tools_dir / name
        wrapper.write_bytes(f'#!/bin/sh\nexec {shlex.quote(target)} "$@"\n'.encode())
        wrapper.chmod(wrapper.stat().st_mode | stat.S_IXUSR)
    return path_value


def test_missing_python_is_reported_with_nonzero_exit(tmp_repo, tmp_path):
    make_debugger_and_hook_skill(tmp_repo)
    tools = tmp_path / "tools-without-python"
    needed = "basename bash cat cp diff dirname find git ls mkdir mktemp rm rsync sed"
    env = home_with(tmp_path, ".claude")
    env["PATH"] = build_python_free_path(tools, needed.split())
    assert (tools / "dirname").is_file()
    assert (tools / "basename").is_file()

    result = run_install_script(tmp_repo, "-y", "--claude", "--hooks", env_override=env)

    assert result.returncode == 1
    assert (
        "--hooks: Python 3.9 or newer is required, but no python3/python is on PATH"
        in result.stderr
    )
    assert not (tmp_path / ".claude" / "skills").exists()


def test_run_install_script_windows_path_trampoline_preserves_host_path(
    tmp_repo, monkeypatch
):
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        captured["env"] = kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "run", fake_run)

    env_override = {"PATH": "/c/tools", "HOME": "/c/home"}
    original = dict(env_override)
    run_install_script(tmp_repo, "-y", "--claude", env_override=env_override)

    assert captured["cmd"][:5] == [
        "bash",
        "-c",
        'export PATH="$1"; shift; exec "$BASH" "$@"',
        "bash",
        "/c/tools",
    ]
    assert captured["cmd"][5] == str(tmp_repo / "install-skills.sh")
    assert captured["env"]["PATH"] == os.environ["PATH"]
    assert captured["env"]["HOME"] == "/c/home"
    assert env_override == original


def test_build_python_free_path_windows_writes_quoted_lf_wrappers(
    tmp_path, monkeypatch
):
    tools = tmp_path / "tools-without-python"
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[:2] == ["bash", "-lc"]:
            stdout = (
                "noise line without tab\n"
                "dirname\t/usr/bin/dirname\n"
                "git\t/c/Program Files/Git/cmd/git\n"
                "bash\t/usr/bin/bash\n"
            )
            return subprocess.CompletedProcess(cmd, 0, stdout=stdout, stderr="")
        if cmd[:2] == ["cygpath", "-u"]:
            return subprocess.CompletedProcess(
                cmd, 0, stdout="/c/tmp/tools-without-python\n", stderr=""
            )
        raise AssertionError(f"Unexpected subprocess call: {cmd}")

    monkeypatch.setattr(os, "name", "nt")
    monkeypatch.setattr(subprocess, "run", fake_run)

    result_path = build_python_free_path(tools, ["dirname", "git", "bash", "rsync"])

    assert result_path == "/c/tmp/tools-without-python"
    assert len(calls) == 2
    assert calls[0][:2] == ["bash", "-lc"]
    assert calls[1] == ["cygpath", "-u", str(tools)]
    for name in ("dirname", "git", "bash"):
        wrapper = tools / name
        assert wrapper.is_file()
        assert not wrapper.is_symlink()
        content = wrapper.read_bytes()
        assert b"\r" not in content
        assert content.startswith(b"#!/bin/sh\n")
    assert (
        tools / "git"
    ).read_bytes() == b"#!/bin/sh\nexec '/c/Program Files/Git/cmd/git' \"$@\"\n"
    assert (
        tools / "dirname"
    ).read_bytes() == b'#!/bin/sh\nexec /usr/bin/dirname "$@"\n'
    assert not (tools / "rsync").exists()


class TestUnknownSkillRejection:
    @pytest.mark.parametrize("mode", ["-y", "-n", "--check"])
    @pytest.mark.parametrize("dest_flags", [["--claude"], []])
    def test_unknown_skill_exits_two_without_writing_or_skip_chatter(
        self, tmp_repo, tmp_path, mode, dest_flags
    ):
        make_skill(tmp_repo, "alpha")
        env = home_with(tmp_path)  # no existing harness dirs
        result = run_install_script(
            tmp_repo, mode, *dest_flags, "no-such-skill", env_override=env
        )
        assert result.returncode == 2
        assert "unknown skill: no-such-skill" in result.stderr
        assert "skip " not in result.stdout
        assert not (tmp_path / ".claude").exists()

    def test_quoted_multi_skill_string_is_rejected(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "alpha")
        make_skill(tmp_repo, "beta")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(
            tmp_repo, "-y", "--claude", "alpha beta", env_override=env
        )
        assert result.returncode == 2
        assert "unknown skill: alpha beta" in result.stderr
        assert not (tmp_path / ".claude" / "skills").exists()

    def test_mixed_valid_and_unknown_skills_reports_all_and_installs_nothing(
        self, tmp_repo, tmp_path
    ):
        make_skill(tmp_repo, "alpha")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(
            tmp_repo,
            "-y",
            "--claude",
            "alpha",
            "bad-one",
            "bad-two",
            env_override=env,
        )
        assert result.returncode == 2
        assert "unknown skill: bad-one" in result.stderr
        assert "unknown skill: bad-two" in result.stderr
        assert not (tmp_path / ".claude" / "skills").exists()

    def test_family_directory_name_is_rejected(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "working-method/alpha")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(
            tmp_repo, "-y", "--claude", "working-method", env_override=env
        )
        assert result.returncode == 2
        assert "unknown skill: working-method" in result.stderr
        assert not (tmp_path / ".claude" / "skills").exists()

    def test_empty_positional_arg_is_rejected(self, tmp_repo, tmp_path):
        make_skill(tmp_repo, "alpha")
        env = home_with(tmp_path, ".claude")
        result = run_install_script(tmp_repo, "-y", "--claude", "", env_override=env)
        assert result.returncode == 2
        assert "unknown skill: " in result.stderr
        assert not (tmp_path / ".claude" / "skills").exists()

    @pytest.mark.parametrize("flag", ["--hooks", "--setup-debuggers"])
    def test_unknown_skill_exits_before_python_and_hook_or_setup_steps(
        self, tmp_repo, tmp_path, flag
    ):
        make_debugger_and_hook_skill(tmp_repo)
        marker = tmp_path / "python-ran"
        stub_body = f"touch '{marker.as_posix()}'\nexit 1"
        env, _ = stub_python_environment(
            tmp_repo, tmp_path, {"python3": stub_body, "python": stub_body}
        )
        result = run_install_script(
            tmp_repo, "-y", "--claude", flag, "no-such-skill", env_override=env
        )
        assert result.returncode == 2
        assert "unknown skill: no-such-skill" in result.stderr
        assert not marker.exists()
        assert not (tmp_path / ".claude" / "skills").exists()
