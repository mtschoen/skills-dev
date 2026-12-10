#!/usr/bin/env python3
"""Post the pr-crew/coverage commit status from CI (stdlib only).

Computes line-coverage percent and POSTs it as a commit status
(context=pr-crew/coverage) on $GITHUB_SHA using the auto $GITHUB_TOKEN.
Works on both GitHub Actions and Gitea Actions: the API root comes from
GITHUB_API_URL, which each forge sets to its own base. The posting job needs
`permissions: statuses: write` on GitHub, where the default token is read-only.

Percent source:
  default                -> pytest-cov coverage.json ['totals']['percent_covered']
  --cobertura "<glob>"   -> merge Cobertura XML line hits across matched files
                            (a line counts covered if any report shows hits>0)

Set COVERAGE_STEP_OUTCOME to the coverage step's outcome. Any non-success or
measurement failure posts state=error (pr-crew then reads the gate as
'unreadable', not silently missing) and still exits 0 so an `if: always()` step
does not double-fail the job. Publication makes up to three attempts with a
10-second timeout per request and short backoff. HTTP 403 on a fork pull
request (where GitHub provides a read-only token) is logged to stderr and exits
0 without failing the job; HTTP 403 on trusted runs, all other permanent HTTP
errors, and transport failures that exhaust the retry budget still raise.
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ElementTree
from contextlib import closing

POST_TIMEOUT_SECONDS = 10
POST_RETRY_DELAYS_SECONDS = (1, 2)
RETRYABLE_HTTP_STATUS_CODES = (408, 429, 500, 502, 503, 504)
PERMISSION_DENIED_HTTP_STATUS_CODE = 403


def _percent_from_coverage_json(path: str) -> float:
    with open(path) as handle:
        return float(json.load(handle)["totals"]["percent_covered"])


def _is_build_output(path: str) -> bool:
    """True for a path inside a bin/ or obj/ directory, on any platform."""
    normalized = path.replace("\\", "/")
    return "/bin/" in normalized or "/obj/" in normalized


def _percent_from_cobertura(patterns: list[str]) -> float:
    # glob returns native separators, so a bare "/bin/" test silently matches
    # nothing on Windows and build output gets parsed as a coverage report.
    paths = [
        path
        for pattern in patterns
        for path in glob.glob(pattern, recursive=True)
        if not _is_build_output(path)
    ]
    if not paths:
        raise FileNotFoundError("no Cobertura XML matched")
    lines: dict[tuple[str, str], bool] = {}
    for path in paths:
        for class_node in ElementTree.parse(path).getroot().iter("class"):
            filename = class_node.get("filename", "")
            for line_node in class_node.iter("line"):
                key = (filename, line_node.get("number", ""))
                lines[key] = (
                    lines.get(key, False) or int(line_node.get("hits", "0")) > 0
                )
    if not lines:
        raise ValueError("no source lines in Cobertura XML")
    return 100.0 * sum(1 for covered in lines.values() if covered) / len(lines)


def _api_root() -> str:
    """Base URL for the statuses API, on either forge.

    Both GitHub Actions and Gitea Actions export GITHUB_API_URL already pointing
    at their own API root (https://api.github.com and <gitea>/api/v1
    respectively), so preferring it makes this script forge-agnostic. The
    fallback derives Gitea's layout from GITHUB_SERVER_URL for older runners
    that do not set GITHUB_API_URL. Hard-coding /api/v1 against GITHUB_SERVER_URL
    is what made this fail on GitHub with HTTP 410 Gone.
    """
    api_url = os.environ.get("GITHUB_API_URL")
    if api_url:
        return api_url.rstrip("/")
    return f"{os.environ['GITHUB_SERVER_URL'].rstrip('/')}/api/v1"


def _post(state: str, description: str) -> None:
    """Publish with three bounded attempts, then preserve publication failure.

    Each request has a 10-second timeout. Retry transport failures and HTTP 408,
    429, 500, 502, 503 and 504 with waits of 1 then 2 seconds. Permanent HTTP
    errors raise immediately. Successful error-status publication returns
    normally; exhaustion re-raises the final publication exception.
    """
    server = os.environ["GITHUB_SERVER_URL"]
    repository = os.environ["GITHUB_REPOSITORY"]
    sha = os.environ["GITHUB_SHA"]
    run_id = os.environ.get("GITHUB_RUN_ID", "")
    body = json.dumps(
        {
            "context": "pr-crew/coverage",
            "state": state,
            "description": description,
            "target_url": f"{server}/{repository}/actions/runs/{run_id}",
        }
    ).encode()
    request = urllib.request.Request(
        f"{_api_root()}/repos/{repository}/statuses/{sha}",
        data=body,
        method="POST",
        headers={
            "Authorization": f"token {os.environ['GITHUB_TOKEN']}",
            "Content-Type": "application/json",
        },
    )
    for attempt in range(len(POST_RETRY_DELAYS_SECONDS) + 1):
        try:
            with closing(
                urllib.request.urlopen(request, timeout=POST_TIMEOUT_SECONDS)
            ) as response:
                response.read()
            return
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            if isinstance(error, urllib.error.HTTPError):
                error.close()
                if error.code not in RETRYABLE_HTTP_STATUS_CODES:
                    raise
            if attempt == len(POST_RETRY_DELAYS_SECONDS):
                raise
            delay = POST_RETRY_DELAYS_SECONDS[attempt]
            print(
                f"coverage status publication attempt {attempt + 1} failed: "
                f"{error}; retrying in {delay}s",
                file=sys.stderr,
            )
            time.sleep(delay)


def _is_fork_pull_request() -> bool:
    """Return True only when the Actions event payload proves a fork PR."""
    if os.environ.get("GITHUB_EVENT_NAME") != "pull_request":
        return False
    event_path = os.environ.get("GITHUB_EVENT_PATH")
    base_repository = os.environ.get("GITHUB_REPOSITORY")
    if not event_path or not base_repository:
        return False
    try:
        with open(event_path, encoding="utf-8") as handle:
            payload = json.load(handle)
    except (OSError, ValueError):
        return False
    if not isinstance(payload, dict):
        return False
    pull_request = payload.get("pull_request")
    if not isinstance(pull_request, dict):
        return False
    head = pull_request.get("head")
    if not isinstance(head, dict) or "repo" not in head:
        return False
    head_repo = head["repo"]
    if head_repo is None:
        return True
    if not isinstance(head_repo, dict):
        return False
    head_full_name = head_repo.get("full_name")
    if not isinstance(head_full_name, str) or not head_full_name:
        return False
    return head_full_name.casefold() != base_repository.casefold()


def _is_fork_permission_denial(error: BaseException) -> bool:
    return (
        isinstance(error, urllib.error.HTTPError)
        and error.code == PERMISSION_DENIED_HTTP_STATUS_CODE
        and _is_fork_pull_request()
    )


def _publish(state: str, description: str) -> bool:
    """Publish status, skipping HTTP 403 only on verified fork pull requests."""
    try:
        _post(state, description)
    except urllib.error.HTTPError as error:
        if not _is_fork_permission_denial(error):
            raise
        print(
            f"skipping pr-crew/coverage status write on fork PR "
            f"(HTTP {error.code}): {description}",
            file=sys.stderr,
        )
        return False
    return True


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--coverage-json", default="coverage.json")
    parser.add_argument("--cobertura", nargs="+")
    arguments = parser.parse_args(argv[1:])
    coverage_step_outcome = os.environ.get("COVERAGE_STEP_OUTCOME", "success")
    if coverage_step_outcome != "success":
        print(
            f"coverage step did not succeed: {coverage_step_outcome}", file=sys.stderr
        )
        _publish("error", "coverage step failed")
        return 0
    try:
        if arguments.cobertura:
            percent = _percent_from_cobertura(arguments.cobertura)
        else:
            percent = _percent_from_coverage_json(arguments.coverage_json)
        if not math.isfinite(percent) or not 0 <= percent <= 100:
            raise ValueError(f"coverage percent out of range: {percent}")
    except Exception as error:  # measurement failed -> post error, exit 0
        print(f"coverage measurement failed: {error}", file=sys.stderr)
        _publish("error", "coverage measurement failed")
        return 0
    percent = round(percent, 2)
    description = f"{percent}% line coverage"
    if _publish("success", description):
        print(f"posted pr-crew/coverage success: {description}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
