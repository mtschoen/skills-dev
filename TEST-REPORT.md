# skills-dev - Test Report

`2026-11-08T07:53:03Z`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | best-effort |
| **Tests** | 352 total (352 passed, 0 failed, 0 skipped) |
| **Git** | 53b7682 (pr-crew/direct-issue-24751-8df350ba, merged 2a64606, working tree) |
| **Coverage** | 1182/1213 statements (97.444%), 31 uncovered, 0 exclusion annotations; baseline held |
| **Lint** | 0 findings across ruff, shellcheck, markdownlint-cli2, and aislop; 0 per-case suppressions, 0 documented exceptions |

## Coverage

| Module | Statements | Covered | Uncovered | Percent |
|--------|------------|---------|-----------|---------|
| ci/post-coverage-status.py | 88 | 88 | 0 | 100.00% |
| scripts/check_config_drift.py | 59 | 54 | 5 | 91.53% |
| scripts/check_config_drift_checks.py | 144 | 140 | 4 | 97.22% |
| scripts/check_config_drift_rules.py | 186 | 179 | 7 | 96.24% |
| scripts/hook-timing.py | 59 | 59 | 0 | 100.00% |
| scripts/hook_claude.py | 240 | 238 | 2 | 99.17% |
| scripts/hook_definitions.py | 107 | 107 | 0 | 100.00% |
| scripts/manage_hooks.py | 103 | 101 | 2 | 98.06% |
| scripts/validate_skills.py | 227 | 216 | 11 | 95.15% |
| **Total** | **1213** | **1182** | **31** | **97.444%** |

## Lint

| Tool | Findings | Errors | Warnings |
|------|----------|--------|----------|
| ruff 0.17.1 check | 0 | 0 | 0 |
| ruff 0.17.1 format | 0 | 0 | 0 |
| shellcheck 0.11.0 | 0 | 0 | 0 |
| markdownlint-cli2 0.23.3 | 0 | 0 | 0 |
| aislop 0.16.0 | 0 (100/100) | 0 | 0 |

## Platform verification

| Environment | Result |
|-------------|--------|
| Native Windows, CPython 3.14.6, Git wrapper first | 2 focused shim tests passed; 54 installer tests passed |
| Native Windows, CPython 3.14.6, full suite | 352 passed |
| Native Windows shell integration | ALL TESTS PASSED (`.sh` and `.bat`) |
| Skill and configuration validation | 27 skills valid; 3 submodule configurations matched; 35 tests passed |

## Commands

```bash
uv sync --locked
uv run --no-sync python -m pytest tests/test_install_skills.py::test_comparison_infrastructure_failure_is_fatal tests/test_install_skills.py::TestHermesDestination::test_hermes_home_is_normalized_with_cygpath -q
uv run --no-sync python -m pytest tests/test_install_skills.py -q
uv run --no-sync pytest tests/ scripts/ ci/ --cov=scripts --cov=ci --cov-report=term-missing --cov-report=json:coverage.json
uvx "ruff@$(< ci/ruff-version)" check scripts/ tests/ ci/
uvx "ruff@$(< ci/ruff-version)" format --check scripts/ tests/ ci/
shellcheck scripts/*.sh install-skills.sh tests/test-install.sh
bash tests/test-install.sh
markdownlint-cli2 "*.md" "docs/**/*.md" "*/*.md" "*/references/**/*.md" "!node_modules" "!docs/superpowers/plans/**" "!docs/superpowers/specs/**" "!.llm-harness/**"
uv run --no-sync python scripts/validate_skills.py
uv run --no-sync python scripts/check_config_drift.py
uv run --no-sync pytest tests/test_validate_skills.py
aislop scan .
aislop scan --staged
aislop ci .
```
