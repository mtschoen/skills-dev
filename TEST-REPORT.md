# skills-dev - Test Report

`2026-12-06T20:20:04Z`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | best-effort |
| **Tests** | 368 total (367 passed, 0 failed, 1 skipped - Windows `cygpath` test on Linux) |
| **Git** | 898e062 (pr-crew/direct-issue-31769-8215bc85, base `main` 898e062, working tree) |
| **Coverage** | 1213/1243 statements (97.586%), 30 uncovered, 0 exclusion annotations; baseline held |
| **Lint** | 0 findings across ruff, shellcheck, markdownlint-cli2, and aislop; 1 per-case suppression (`install-skills.sh:107` SC2254 for glob matching), 0 documented exceptions |

## Coverage

| Module | Statements | Covered | Uncovered | Percent |
|--------|------------|---------|-----------|---------|
| ci/classify_changes.py | 23 | 21 | 2 | 91.30% |
| ci/post-coverage-status.py | 88 | 88 | 0 | 100.00% |
| scripts/check_config_drift.py | 59 | 54 | 5 | 91.53% |
| scripts/check_config_drift_checks.py | 144 | 140 | 4 | 97.22% |
| scripts/check_config_drift_rules.py | 193 | 188 | 5 | 97.41% |
| scripts/hook-timing.py | 59 | 59 | 0 | 100.00% |
| scripts/hook_claude.py | 240 | 239 | 1 | 99.58% |
| scripts/hook_definitions.py | 107 | 107 | 0 | 100.00% |
| scripts/manage_hooks.py | 103 | 101 | 2 | 98.06% |
| scripts/validate_skills.py | 227 | 216 | 11 | 95.15% |
| **Total** | **1243** | **1213** | **30** | **97.586%** |

## Lint

| Tool | Findings | Errors | Warnings |
|------|----------|--------|----------|
| ruff 0.17.1 check | 0 | 0 | 0 |
| ruff 0.17.1 format | 0 | 0 | 0 |
| shellcheck 0.10.0 | 0 | 0 | 0 |
| markdownlint-cli2 0.23.3 | 0 | 0 | 0 |
| aislop 0.16.0 | 0 (100/100) | 0 | 0 |

## Platform verification

| Environment | Result |
|-------------|--------|
| Linux, CPython 3.14.6, full suite | 367 passed, 1 skipped (`test_hermes_home_is_normalized_with_cygpath`, Windows-only) |
| Linux shell integration (`tests/test-install.sh`) | ALL TESTS PASSED (`.sh` passed; `.bat` skipped without `cmd.exe`) |
| Skill and configuration validation | 27 skills valid; 3 submodule configurations matched; ruff pin `0.17.1` consistent; no em-dash bytes |

## Commands

```bash
uv sync --locked
uv run --no-sync pytest tests/ scripts/ ci/ --cov=scripts --cov=ci --cov-report=term-missing --cov-report=json:coverage.json
uvx "ruff@$(< ci/ruff-version)" check scripts/ tests/ ci/
uvx "ruff@$(< ci/ruff-version)" format --check scripts/ tests/ ci/
shellcheck scripts/*.sh install-skills.sh tests/test-install.sh
bash tests/test-install.sh
markdownlint-cli2 "*.md" "docs/**/*.md" "*/*.md" "*/references/**/*.md" "!node_modules" "!docs/superpowers/plans/**" "!docs/superpowers/specs/**" "!.llm-harness/**"
uv run --no-sync python scripts/validate_skills.py
uv run --no-sync python scripts/check_config_drift.py
aislop ci .
```
