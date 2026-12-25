from __future__ import annotations

import importlib.util
import json
import os
import runpy
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

import pytest
import yaml

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

SCRIPT_PATH = Path(__file__).with_name("post-coverage-status.py")
WORKFLOW_PATH = SCRIPT_PATH.parent.parent / ".github" / "workflows" / "lint.yml"
PYPROJECT_PATH = SCRIPT_PATH.parent.parent / "pyproject.toml"
PRE_COMMIT_PATH = SCRIPT_PATH.parent.parent / "hooks" / "pre-commit"
AGENTS_PATH = SCRIPT_PATH.parent.parent / "AGENTS.md"
# Safety net so a hung child fails the test instead of the suite; deliberately
# far above any healthy run so machine load cannot trip it.
SUBPROCESS_HANG_GUARD_SECONDS = 120


@pytest.fixture
def coverage_status_module():
    specification = importlib.util.spec_from_file_location(
        "post_coverage_status", SCRIPT_PATH
    )
    assert specification is not None
    assert specification.loader is not None
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


@pytest.fixture
def post_fakes(monkeypatch: pytest.MonkeyPatch, coverage_status_module):
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://gitea.example.test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    monkeypatch.setenv("GITHUB_RUN_ID", "456")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    urlopen = mock.Mock()
    sleep = mock.Mock()
    monkeypatch.setattr(coverage_status_module.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(time, "sleep", sleep)
    return urlopen, sleep


def test_post_uses_urlopen_default_verified_context(
    post_fakes, coverage_status_module
) -> None:
    urlopen, sleep = post_fakes
    response = mock.Mock()
    urlopen.return_value = response

    coverage_status_module._post("success", "100% line coverage")

    assert urlopen.call_args.kwargs == {"timeout": 10}
    response.read.assert_called_once_with()
    response.close.assert_called_once_with()
    sleep.assert_not_called()


def test_post_constructs_gitea_status_request(
    monkeypatch: pytest.MonkeyPatch, coverage_status_module
) -> None:
    monkeypatch.delenv("GITHUB_API_URL", raising=False)
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://gitea.example.test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    monkeypatch.setenv("GITHUB_RUN_ID", "456")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    urlopen = mock.Mock(return_value=mock.Mock())
    monkeypatch.setattr(coverage_status_module.urllib.request, "urlopen", urlopen)

    coverage_status_module._post("success", "87.35% line coverage")

    request = urlopen.call_args.args[0]
    assert request.full_url == (
        "https://gitea.example.test/api/v1/repos/owner/repository/statuses/abc123"
    )
    assert request.method == "POST"
    assert request.headers == {
        "Authorization": "token secret-token",
        "Content-type": "application/json",
    }
    assert json.loads(request.data) == {
        "context": "pr-crew/coverage",
        "state": "success",
        "description": "87.35% line coverage",
        "target_url": ("https://gitea.example.test/owner/repository/actions/runs/456"),
    }


def test_post_uses_github_api_url_when_set(
    monkeypatch: pytest.MonkeyPatch, coverage_status_module
) -> None:
    """GitHub Actions must not get Gitea's /api/v1 path appended.

    GITHUB_SERVER_URL is https://github.com there, and hard-coding /api/v1
    onto it produced https://github.com/api/v1/... which GitHub answers with
    HTTP 410 Gone, reddening main on every push.
    """
    monkeypatch.setenv("GITHUB_API_URL", "https://api.github.com")
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://github.com")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    monkeypatch.setenv("GITHUB_RUN_ID", "456")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    urlopen = mock.Mock(return_value=mock.Mock())
    monkeypatch.setattr(coverage_status_module.urllib.request, "urlopen", urlopen)

    coverage_status_module._post("success", "87.35% line coverage")

    request = urlopen.call_args.args[0]
    assert request.full_url == (
        "https://api.github.com/repos/owner/repository/statuses/abc123"
    )
    assert "/api/v1/" not in request.full_url


def test_post_propagates_network_failure_after_bounded_retries(
    post_fakes, coverage_status_module
) -> None:
    urlopen, sleep = post_fakes
    error = urllib.error.URLError("offline")
    urlopen.side_effect = error

    with pytest.raises(urllib.error.URLError, match="offline") as caught:
        coverage_status_module._post("error", "coverage measurement failed")

    assert caught.value is error
    assert urlopen.call_count == 3
    assert sleep.call_args_list == [mock.call(1), mock.call(2)]
    assert all(attempt.kwargs == {"timeout": 10} for attempt in urlopen.call_args_list)


def test_post_retries_transient_proxy_failure_issue_108(
    post_fakes, coverage_status_module
) -> None:
    urlopen, sleep = post_fakes
    response = mock.Mock()
    urlopen.side_effect = [
        urllib.error.URLError("Tunnel connection failed: 500 Unable to connect"),
        response,
    ]

    assert coverage_status_module._post("success", "87.35% line coverage") is None

    assert urlopen.call_count == 2
    assert sleep.call_args_list == [mock.call(1)]
    requests = [attempt.args[0] for attempt in urlopen.call_args_list]
    assert all(attempt.kwargs == {"timeout": 10} for attempt in urlopen.call_args_list)
    first_request, second_request = requests
    assert first_request.full_url == second_request.full_url
    assert first_request.method == second_request.method == "POST"
    assert first_request.headers == second_request.headers
    assert first_request.data == second_request.data
    response.read.assert_called_once_with()
    response.close.assert_called_once_with()


def test_post_waits_one_then_two_seconds(post_fakes, coverage_status_module) -> None:
    urlopen, sleep = post_fakes
    response = mock.Mock()
    urlopen.side_effect = [
        urllib.error.URLError("first outage"),
        urllib.error.URLError("second outage"),
        response,
    ]

    coverage_status_module._post("success", "87.35% line coverage")

    assert urlopen.call_count == 3
    assert sleep.call_args_list == [mock.call(1), mock.call(2)]
    response.read.assert_called_once_with()


@pytest.mark.parametrize("status", [408, 429, 500, 502, 503, 504])
def test_post_retries_selected_http_status(
    post_fakes, coverage_status_module, status: int
) -> None:
    urlopen, sleep = post_fakes
    response = mock.Mock()
    error = urllib.error.HTTPError(
        "https://gitea.example.test/status", status, "transient", {}, mock.Mock()
    )
    urlopen.side_effect = [error, response]

    coverage_status_module._post("success", "87.35% line coverage")

    assert urlopen.call_count == 2
    assert sleep.call_args_list == [mock.call(1)]
    response.read.assert_called_once_with()


@pytest.mark.parametrize("status", [400, 401, 403, 404, 422])
def test_post_rejects_permanent_http_status_without_retry(
    post_fakes, coverage_status_module, status: int
) -> None:
    urlopen, sleep = post_fakes
    error = urllib.error.HTTPError(
        "https://gitea.example.test/status", status, "permanent", {}, mock.Mock()
    )
    urlopen.side_effect = error

    with pytest.raises(urllib.error.HTTPError) as caught:
        coverage_status_module._post("success", "87.35% line coverage")

    assert caught.value is error
    assert urlopen.call_count == 1
    assert urlopen.call_args.kwargs == {"timeout": 10}
    sleep.assert_not_called()


@pytest.mark.parametrize(
    "error",
    [TimeoutError("timed out"), ConnectionResetError("reset")],
    ids=["timeout", "connection-reset"],
)
def test_post_exhausts_direct_transport_error(
    post_fakes, coverage_status_module, error: Exception
) -> None:
    urlopen, sleep = post_fakes
    urlopen.side_effect = error

    with pytest.raises(type(error)) as caught:
        coverage_status_module._post("success", "87.35% line coverage")

    assert caught.value is error
    assert urlopen.call_count == 3
    assert sleep.call_args_list == [mock.call(1), mock.call(2)]


def test_post_retries_response_read_timeout(post_fakes, coverage_status_module) -> None:
    urlopen, sleep = post_fakes
    failed_response = mock.Mock()
    failed_response.read.side_effect = TimeoutError("timed out")
    successful_response = mock.Mock()
    urlopen.side_effect = [failed_response, successful_response]

    coverage_status_module._post("success", "87.35% line coverage")

    assert urlopen.call_count == 2
    assert sleep.call_args_list == [mock.call(1)]
    failed_response.close.assert_called_once_with()
    successful_response.close.assert_called_once_with()


def test_post_propagates_unexpected_error(post_fakes, coverage_status_module) -> None:
    urlopen, sleep = post_fakes
    error = ValueError("invalid request")
    urlopen.side_effect = error

    with pytest.raises(ValueError, match="invalid request") as caught:
        coverage_status_module._post("success", "87.35% line coverage")

    assert caught.value is error
    assert urlopen.call_count == 1
    assert urlopen.call_args.kwargs == {"timeout": 10}
    sleep.assert_not_called()


def test_percent_from_coverage_json(tmp_path: Path, coverage_status_module) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 87.346}}))

    assert coverage_status_module._percent_from_coverage_json(str(report_path)) == (
        87.346
    )


def test_percent_from_cobertura_merges_duplicate_lines(
    tmp_path: Path, coverage_status_module
) -> None:
    first_report = tmp_path / "first.xml"
    first_report.write_text(
        """<coverage><packages><package><classes>
        <class filename="source.py"><lines>
        <line number="1" hits="0"/><line number="2" hits="1"/>
        </lines></class>
        </classes></package></packages></coverage>"""
    )
    second_report = tmp_path / "second.xml"
    second_report.write_text(
        """<coverage><packages><package><classes>
        <class filename="source.py"><lines><line number="1" hits="1"/></lines></class>
        <class filename="other.py"><lines><line number="1" hits="0"/></lines></class>
        </classes></package></packages></coverage>"""
    )
    ignored_directory = tmp_path / "bin"
    ignored_directory.mkdir()
    (ignored_directory / "ignored.xml").write_text("<not-coverage>")

    percent = coverage_status_module._percent_from_cobertura(
        [str(tmp_path / "**" / "*.xml")]
    )

    assert percent == pytest.approx(200 / 3)


def test_percent_from_cobertura_requires_matching_report(
    tmp_path: Path, coverage_status_module
) -> None:
    with pytest.raises(FileNotFoundError, match="no Cobertura XML matched"):
        coverage_status_module._percent_from_cobertura(
            [str(tmp_path / "missing-*.xml")]
        )


def test_percent_from_cobertura_requires_source_lines(
    tmp_path: Path, coverage_status_module
) -> None:
    report_path = tmp_path / "empty.xml"
    report_path.write_text("<coverage><class filename='source.py'/></coverage>")

    with pytest.raises(ValueError, match="no source lines"):
        coverage_status_module._percent_from_cobertura([str(report_path)])


@pytest.mark.parametrize(
    "percent", [float("nan"), float("inf"), float("-inf"), -0.01, 100.01]
)
def test_main_posts_error_for_invalid_coverage_percent(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coverage_status_module,
    percent: float,
) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": percent}}))
    post = mock.Mock()
    monkeypatch.setattr(coverage_status_module, "_post", post)

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--coverage-json", str(report_path)]
    )

    assert result == 0
    post.assert_called_once_with("error", "coverage measurement failed")


def test_main_posts_rounded_coverage_success(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coverage_status_module, capsys
) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 87.346}}))
    post = mock.Mock()
    monkeypatch.setattr(coverage_status_module, "_post", post)

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--coverage-json", str(report_path)]
    )

    assert result == 0
    post.assert_called_once_with("success", "87.35% line coverage")
    assert capsys.readouterr().out == (
        "posted pr-crew/coverage success: 87.35% line coverage\n"
    )


def test_main_posts_error_when_measurement_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coverage_status_module, capsys
) -> None:
    post = mock.Mock()
    monkeypatch.setattr(coverage_status_module, "_post", post)

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--coverage-json", str(tmp_path / "missing.json")]
    )

    assert result == 0
    post.assert_called_once_with("error", "coverage measurement failed")
    assert "coverage measurement failed:" in capsys.readouterr().err


def test_main_posts_error_when_coverage_step_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coverage_status_module
) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 100}}))
    monkeypatch.setenv("COVERAGE_STEP_OUTCOME", "failure")
    post = mock.Mock()
    monkeypatch.setattr(coverage_status_module, "_post", post)

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--coverage-json", str(report_path)]
    )

    assert result == 0
    post.assert_called_once_with("error", "coverage step failed")


@pytest.mark.parametrize(
    (
        "report_contents",
        "coverage_step_outcome",
        "expected_state",
        "expected_description",
        "expected_stdout",
        "measurement_failure",
    ),
    [
        (
            json.dumps({"totals": {"percent_covered": 87.346}}),
            "success",
            "success",
            "87.35% line coverage",
            "posted pr-crew/coverage success: 87.35% line coverage\n",
            False,
        ),
        (
            None,
            "success",
            "error",
            "coverage measurement failed",
            "",
            True,
        ),
        (
            None,
            "failure",
            "error",
            "coverage step failed",
            "",
            False,
        ),
    ],
    ids=["measured-success", "measurement-error", "failed-step"],
)
def test_main_recovers_transient_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    post_fakes,
    coverage_status_module,
    capsys,
    report_contents: str | None,
    coverage_step_outcome: str,
    expected_state: str,
    expected_description: str,
    expected_stdout: str,
    measurement_failure: bool,
) -> None:
    urlopen, sleep = post_fakes
    report_path = tmp_path / "coverage.json"
    if report_contents is not None:
        report_path.write_text(report_contents)
    monkeypatch.setenv("COVERAGE_STEP_OUTCOME", coverage_step_outcome)
    response = mock.Mock()
    urlopen.side_effect = [urllib.error.URLError("offline"), response]

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--coverage-json", str(report_path)]
    )

    assert result == 0
    assert urlopen.call_count == 2
    assert sleep.call_args_list == [mock.call(1)]
    payload = json.loads(urlopen.call_args.args[0].data)
    assert payload["state"] == expected_state
    assert payload["description"] == expected_description
    captured = capsys.readouterr()
    assert captured.out == expected_stdout
    assert ("coverage measurement failed:" in captured.err) is measurement_failure


@pytest.mark.parametrize(
    (
        "report_contents",
        "coverage_step_outcome",
        "expected_description",
        "measurement_failure",
    ),
    [
        (
            json.dumps({"totals": {"percent_covered": 87.346}}),
            "success",
            "87.35% line coverage",
            False,
        ),
        (None, "success", "coverage measurement failed", True),
        (None, "failure", "coverage step failed", False),
    ],
    ids=["measured-success", "measurement-error", "failed-step"],
)
def test_main_propagates_exhausted_publication(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    post_fakes,
    coverage_status_module,
    capsys,
    report_contents: str | None,
    coverage_step_outcome: str,
    expected_description: str,
    measurement_failure: bool,
) -> None:
    urlopen, sleep = post_fakes
    report_path = tmp_path / "coverage.json"
    if report_contents is not None:
        report_path.write_text(report_contents)
    monkeypatch.setenv("COVERAGE_STEP_OUTCOME", coverage_step_outcome)
    error = urllib.error.URLError("offline")
    urlopen.side_effect = error

    with pytest.raises(urllib.error.URLError, match="offline") as caught:
        coverage_status_module.main(
            ["post-coverage-status.py", "--coverage-json", str(report_path)]
        )

    assert caught.value is error
    assert urlopen.call_count == 3
    assert sleep.call_args_list == [mock.call(1), mock.call(2)]
    expected_state = (
        "error"
        if coverage_step_outcome != "success" or measurement_failure
        else "success"
    )
    payload = json.loads(urlopen.call_args.args[0].data)
    assert payload["state"] == expected_state
    assert payload["description"] == expected_description
    captured = capsys.readouterr()
    assert captured.out == ""
    assert ("coverage measurement failed:" in captured.err) is measurement_failure


def test_main_reads_cobertura_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, coverage_status_module
) -> None:
    report_path = tmp_path / "coverage.xml"
    report_path.write_text(
        """<coverage><class filename="source.py"><lines>
        <line number="1" hits="1"/>
        </lines></class></coverage>"""
    )
    post = mock.Mock()
    monkeypatch.setattr(coverage_status_module, "_post", post)

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--cobertura", str(report_path)]
    )

    assert result == 0
    post.assert_called_once_with("success", "100.0% line coverage")


def test_entry_point_executes_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 91.5}}))
    monkeypatch.setenv("GITHUB_SERVER_URL", "https://gitea.example.test")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    monkeypatch.setenv("GITHUB_SHA", "abc123")
    monkeypatch.setenv("GITHUB_TOKEN", "secret-token")
    monkeypatch.setattr(
        sys,
        "argv",
        ["post-coverage-status.py", "--coverage-json", str(report_path)],
    )
    urlopen = mock.Mock(return_value=mock.Mock())
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(SystemExit) as exit_information:
        runpy.run_path(str(SCRIPT_PATH), run_name="__main__")

    assert exit_information.value.code == 0
    request = urlopen.call_args.args[0]
    assert json.loads(request.data)["description"] == "91.5% line coverage"


def test_help_entry_point_returns_promptly() -> None:
    completed_process = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--help"],
        capture_output=True,
        check=False,
        text=True,
        timeout=SUBPROCESS_HANG_GUARD_SECONDS,
    )

    assert completed_process.returncode == 0
    assert "--coverage-json" in completed_process.stdout


def test_failed_step_entry_point_posts_error_in_bounded_subprocess(
    tmp_path: Path,
) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 100}}))
    captured_request_path = tmp_path / "captured-request.json"
    shim_directory = tmp_path / "python-shim"
    shim_directory.mkdir()
    (shim_directory / "sitecustomize.py").write_text(
        """import os
import urllib.request


class Response:
    def read(self):
        return b""

    def close(self):
        pass


def capture_urlopen(request, *, timeout):
    assert timeout == 10
    with open(os.environ["CAPTURED_REQUEST_PATH"], "wb") as captured_request:
        captured_request.write(request.data)
    return Response()


urllib.request.urlopen = capture_urlopen
"""
    )
    environment = os.environ.copy()
    environment.update(
        {
            "CAPTURED_REQUEST_PATH": str(captured_request_path),
            "COVERAGE_STEP_OUTCOME": "failure",
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_SERVER_URL": "https://gitea.example.test",
            "GITHUB_SHA": "abc123",
            "GITHUB_TOKEN": "secret-token",
            "PYTHONPATH": str(shim_directory),
        }
    )

    completed_process = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--coverage-json", str(report_path)],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=SUBPROCESS_HANG_GUARD_SECONDS,
    )

    assert completed_process.returncode == 0
    assert "coverage step did not succeed: failure" in completed_process.stderr
    assert json.loads(captured_request_path.read_text())["state"] == "error"


def test_exhausted_publication_entry_point_fails(tmp_path: Path) -> None:
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 100}}))
    publication_record_path = tmp_path / "publication-record.json"
    shim_directory = tmp_path / "python-shim"
    shim_directory.mkdir()
    (shim_directory / "sitecustomize.py").write_text(
        """import json
import os
import time
import urllib.error
import urllib.request

attempts = 0
delays = []


def record_attempts():
    with open(os.environ["PUBLICATION_RECORD_PATH"], "w") as record_file:
        json.dump({"attempts": attempts, "delays": delays}, record_file)


def fail_urlopen(request, *, timeout):
    assert timeout == 10
    global attempts
    attempts += 1
    record_attempts()
    raise urllib.error.URLError("offline")


def record_delay(delay):
    delays.append(delay)
    record_attempts()


urllib.request.urlopen = fail_urlopen
time.sleep = record_delay
"""
    )
    environment = os.environ.copy()
    environment.update(
        {
            "COVERAGE_STEP_OUTCOME": "success",
            "GITHUB_REPOSITORY": "owner/repository",
            "GITHUB_SERVER_URL": "https://gitea.example.test",
            "GITHUB_SHA": "abc123",
            "GITHUB_TOKEN": "secret-token",
            "PUBLICATION_RECORD_PATH": str(publication_record_path),
            "PYTHONPATH": str(shim_directory),
        }
    )

    completed_process = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--coverage-json", str(report_path)],
        capture_output=True,
        check=False,
        env=environment,
        text=True,
        timeout=SUBPROCESS_HANG_GUARD_SECONDS,
    )

    assert completed_process.returncode != 0
    assert json.loads(publication_record_path.read_text()) == {
        "attempts": 3,
        "delays": [1, 2],
    }
    assert "URLError: <urlopen error offline>" in completed_process.stderr
    assert "posted pr-crew/coverage success" not in completed_process.stdout


def test_workflow_covers_and_lints_publisher() -> None:
    workflow = WORKFLOW_PATH.read_text()

    assert "pytest tests/ scripts/ ci/ --cov=scripts --cov=ci" in workflow
    assert "ruff check scripts/ tests/ ci/" in workflow
    assert "ruff format --check scripts/ tests/ ci/" in workflow


def test_local_ruff_gate_and_documentation_include_publisher() -> None:
    pre_commit = PRE_COMMIT_PATH.read_text()
    agents = AGENTS_PATH.read_text()

    assert '"${RUFF[@]}" check scripts/ tests/ ci/' in pre_commit
    assert '"${RUFF[@]}" format --check scripts/ tests/ ci/' in pre_commit
    assert "ruff check scripts/ tests/ ci/" in pre_commit
    assert "ruff format --check scripts/ tests/ ci/" in pre_commit
    assert "ruff check scripts/ tests/ ci/" in agents
    assert "ruff format --check scripts/ tests/ ci/" in agents


def test_pre_commit_hook_reads_the_pin_file_and_never_runs_unpinned_ruff() -> None:
    pre_commit = PRE_COMMIT_PATH.read_text()

    assert 'pin_file="$repo_root/ci/ruff-version"' in pre_commit
    assert 'RUFF=(uvx "ruff@$pinned")' in pre_commit
    # Every non-uvx selection compares the reported version to the pin.
    assert "RUFF=(ruff)" in pre_commit
    assert 'ruff --version 2>/dev/null)" = "ruff $pinned"' in pre_commit
    assert 'python -m ruff --version 2>/dev/null)" = "ruff $pinned"' in pre_commit
    assert "command -v ruff >/dev/null 2>&1; then" not in pre_commit


def test_pre_commit_hook_fails_when_only_a_wrong_version_is_available(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    (repo / "ci").mkdir(parents=True)
    (repo / "ci" / "ruff-version").write_text("1.2.3\n")
    bin_directory = tmp_path / "bin"
    bin_directory.mkdir()
    for tool in ("bash", "git", "tr"):
        (bin_directory / tool).symlink_to(shutil.which(tool))
    fake_ruff = bin_directory / "ruff"
    fake_ruff.write_text("#!/bin/sh\necho 'ruff 0.0.1'\n")
    fake_ruff.chmod(0o755)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)

    path_entries = [str(bin_directory)]
    if os.name == "nt":
        path_entries.extend(
            str(Path(shutil.which(tool)).parent) for tool in ("bash", "git", "tr")
        )

    result = subprocess.run(
        [str(bin_directory / "bash"), str(PRE_COMMIT_PATH)],
        cwd=repo,
        env={"PATH": os.pathsep.join(path_entries)},
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "ruff 1.2.3" in result.stderr
    assert "uv tool install ruff==1.2.3" in result.stderr
    assert "pip install ruff==1.2.3" in result.stderr


def test_workflow_passes_coverage_step_outcome_to_publisher() -> None:
    workflow = WORKFLOW_PATH.read_text()

    assert "id: coverage" in workflow
    assert "COVERAGE_STEP_OUTCOME: ${{ steps.coverage.outcome }}" in workflow


def test_coverage_configuration_omits_test_modules() -> None:
    configuration = tomllib.loads(PYPROJECT_PATH.read_text())

    assert configuration["tool"]["coverage"]["run"]["omit"] == [
        "scripts/test_*.py",
        "ci/test_*.py",
    ]


def _write_event_payload(tmp_path: Path, payload: object) -> Path:
    event_path = tmp_path / "event.json"
    event_path.write_text(json.dumps(payload))
    return event_path


@pytest.mark.parametrize(
    ("event_name", "base_repo", "payload", "expected"),
    [
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
            True,
        ),
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": {"repo": None}}},
            True,
        ),
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": "owner/repository"}}}},
            False,
        ),
        (
            "pull_request",
            "Owner/Repository",
            {"pull_request": {"head": {"repo": {"full_name": "owner/repository"}}}},
            False,
        ),
        (
            "push",
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
            False,
        ),
        (
            "workflow_dispatch",
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
            False,
        ),
        (
            None,
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
            False,
        ),
        (
            "pull_request",
            "",
            {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
            False,
        ),
        ("pull_request", "owner/repository", ["not-a-dict"], False),
        ("pull_request", "owner/repository", {"pull_request": "not-a-dict"}, False),
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": "not-a-dict"}},
            False,
        ),
        ("pull_request", "owner/repository", {"pull_request": {"head": {}}}, False),
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": {"repo": "not-a-dict"}}},
            False,
        ),
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": ""}}}},
            False,
        ),
        (
            "pull_request",
            "owner/repository",
            {"pull_request": {"head": {"repo": {"full_name": 123}}}},
            False,
        ),
    ],
    ids=[
        "fork-pr",
        "deleted-fork-pr",
        "same-repo-exact",
        "same-repo-case-variant",
        "push-event",
        "workflow-dispatch-event",
        "unset-event",
        "empty-base-repo",
        "non-dict-payload",
        "non-dict-pull-request",
        "non-dict-head",
        "missing-repo-key",
        "non-dict-repo",
        "empty-repo-full-name",
        "non-str-repo-full-name",
    ],
)
def test_is_fork_pull_request_decision_table(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coverage_status_module,
    event_name: str | None,
    base_repo: str,
    payload: object,
    expected: bool,
) -> None:
    if event_name is None:
        monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    else:
        monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    monkeypatch.setenv("GITHUB_REPOSITORY", base_repo)
    event_path = _write_event_payload(tmp_path, payload)
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))

    assert coverage_status_module._is_fork_pull_request() is expected


@pytest.mark.parametrize(
    "setup_mode",
    ["missing-event-path", "missing-event-file", "invalid-json", "missing-base-repo"],
)
def test_is_fork_pull_request_fails_closed_on_missing_or_invalid_inputs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    coverage_status_module,
    setup_mode: str,
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/repository")
    if setup_mode == "missing-event-path":
        monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    elif setup_mode == "missing-event-file":
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(tmp_path / "does-not-exist.json"))
    elif setup_mode == "invalid-json":
        event_path = tmp_path / "broken.json"
        event_path.write_text("{not valid json")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    elif setup_mode == "missing-base-repo":
        monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
        event_path = _write_event_payload(
            tmp_path,
            {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
        )
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))

    assert coverage_status_module._is_fork_pull_request() is False


@pytest.mark.parametrize(
    (
        "report_contents",
        "coverage_step_outcome",
        "expected_description",
        "measurement_failure",
    ),
    [
        (
            json.dumps({"totals": {"percent_covered": 87.346}}),
            "success",
            "87.35% line coverage",
            False,
        ),
        (None, "success", "coverage measurement failed", True),
        (None, "failure", "coverage step failed", False),
    ],
    ids=["measured-success", "measurement-error", "failed-step"],
)
def test_main_skips_http_403_on_fork_pull_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    post_fakes,
    coverage_status_module,
    capsys,
    report_contents: str | None,
    coverage_step_outcome: str,
    expected_description: str,
    measurement_failure: bool,
) -> None:
    urlopen, sleep = post_fakes
    report_path = tmp_path / "coverage.json"
    if report_contents is not None:
        report_path.write_text(report_contents)
    event_path = _write_event_payload(
        tmp_path,
        {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("COVERAGE_STEP_OUTCOME", coverage_step_outcome)
    urlopen.side_effect = urllib.error.HTTPError(
        "https://api.github.com/repos/owner/repository/statuses/abc123",
        403,
        "Forbidden",
        {},
        mock.Mock(),
    )

    result = coverage_status_module.main(
        ["post-coverage-status.py", "--coverage-json", str(report_path)]
    )

    assert result == 0
    assert urlopen.call_count == 1
    sleep.assert_not_called()
    captured = capsys.readouterr()
    assert "posted pr-crew/coverage success" not in captured.out
    assert captured.out == ""
    assert "403" in captured.err
    assert expected_description in captured.err
    assert ("coverage measurement failed:" in captured.err) is measurement_failure


@pytest.mark.parametrize("status", [400, 401, 404, 422])
def test_main_raises_non_403_permanent_http_errors_on_fork_pull_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    post_fakes,
    coverage_status_module,
    status: int,
) -> None:
    urlopen, sleep = post_fakes
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 87.346}}))
    event_path = _write_event_payload(
        tmp_path,
        {"pull_request": {"head": {"repo": {"full_name": "forker/repository"}}}},
    )
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    monkeypatch.setenv("COVERAGE_STEP_OUTCOME", "success")
    error = urllib.error.HTTPError(
        "https://api.github.com/repos/owner/repository/statuses/abc123",
        status,
        "permanent",
        {},
        mock.Mock(),
    )
    urlopen.side_effect = error

    with pytest.raises(urllib.error.HTTPError) as caught:
        coverage_status_module.main(
            ["post-coverage-status.py", "--coverage-json", str(report_path)]
        )

    assert caught.value is error
    assert urlopen.call_count == 1
    sleep.assert_not_called()


@pytest.mark.parametrize(
    ("event_name", "event_mode"),
    [
        ("push", "none"),
        ("workflow_dispatch", "none"),
        ("pull_request", "same-repo"),
        ("pull_request", "missing-event-path"),
        ("pull_request", "invalid-event-json"),
    ],
    ids=[
        "push",
        "workflow-dispatch",
        "same-repo-pr",
        "pr-missing-event-path",
        "pr-invalid-event-json",
    ],
)
def test_main_raises_http_403_on_trusted_runs(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    post_fakes,
    coverage_status_module,
    capsys,
    event_name: str,
    event_mode: str,
) -> None:
    urlopen, sleep = post_fakes
    report_path = tmp_path / "coverage.json"
    report_path.write_text(json.dumps({"totals": {"percent_covered": 87.346}}))
    monkeypatch.setenv("GITHUB_EVENT_NAME", event_name)
    monkeypatch.setenv("COVERAGE_STEP_OUTCOME", "success")
    if event_mode == "same-repo":
        event_path = _write_event_payload(
            tmp_path,
            {"pull_request": {"head": {"repo": {"full_name": "owner/repository"}}}},
        )
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    elif event_mode == "invalid-event-json":
        event_path = tmp_path / "broken.json"
        event_path.write_text("{broken")
        monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_path))
    error = urllib.error.HTTPError(
        "https://api.github.com/repos/owner/repository/statuses/abc123",
        403,
        "Forbidden",
        {},
        mock.Mock(),
    )
    urlopen.side_effect = error

    with pytest.raises(urllib.error.HTTPError) as caught:
        coverage_status_module.main(
            ["post-coverage-status.py", "--coverage-json", str(report_path)]
        )

    assert caught.value is error
    assert urlopen.call_count == 1
    sleep.assert_not_called()
    assert "posted pr-crew/coverage success" not in capsys.readouterr().out


def test_workflow_gates_coverage_status_post_on_fork_pull_requests() -> None:
    workflow = yaml.safe_load(WORKFLOW_PATH.read_text())
    triggers = workflow.get(True, workflow.get("on"))
    assert isinstance(triggers, dict)
    assert "pull_request_target" not in triggers

    coverage_job = workflow["jobs"]["coverage"]
    assert coverage_job["permissions"] == {
        "contents": "write",
        "statuses": "write",
    }

    steps_by_name = {
        step["name"]: step for step in coverage_job["steps"] if "name" in step
    }
    test_step = steps_by_name["Run full test suite with coverage"]
    assert "if" not in test_step
    assert "--cov-report=term-missing" in test_step["run"]

    post_step = steps_by_name["Post coverage status"]
    assert post_step["if"] == (
        "always() && (github.event_name != 'pull_request' || "
        "github.event.pull_request.head.repo.full_name == github.repository)"
    )
