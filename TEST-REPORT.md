# skills-dev - Test Report

`2026-11-06T01:20:42Z`

| Field | Value |
|-------|-------|
| **Status** | PASS |
| **Mode** | best-effort |
| **Tests** | 328 total (328 passed, 0 failed, 0 skipped) |
| **Git** | b45ac08 (pr-crew/direct-issue-24651-f5eb9f39) |
| **Coverage** | 1162/1193 statements (97.40%), 31 uncovered, 0 exclusion annotations; baseline held |
| **Lint** | 0 findings across ruff, shellcheck, markdownlint-cli2, and aislop; 0 per-case suppressions, 0 documented exceptions |

## Coverage

| Module | Statements | Covered | Percent |
|--------|------------|---------|---------|
| ci/post-coverage-status.py | 68 | 68 | 100.00% |
| scripts/check_config_drift.py | 59 | 54 | 91.53% |
| scripts/check_config_drift_checks.py | 144 | 140 | 97.22% |
| scripts/check_config_drift_rules.py | 186 | 179 | 96.24% |
| scripts/hook-timing.py | 59 | 59 | 100.00% |
| scripts/hook_claude.py | 240 | 238 | 99.17% |
| scripts/hook_definitions.py | 107 | 107 | 100.00% |
| scripts/manage_hooks.py | 103 | 101 | 98.06% |
| scripts/validate_skills.py | 227 | 216 | 95.15% |

## Lint

| Tool | Findings | Errors | Warnings |
|------|----------|--------|----------|
| ruff check and format | 0 | 0 | 0 |
| shellcheck | 0 | 0 | 0 |
| markdownlint-cli2 | 0 | 0 | 0 |
| aislop (score 100) | 0 | 0 | 0 |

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
uv run --no-sync pytest tests/test_validate_skills.py
aislop ci .
```
