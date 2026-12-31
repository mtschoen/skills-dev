#!/usr/bin/env bash
# Integration test for install-skills.{sh,bat}.
# Builds a synthetic skill (git repo with tracked + untracked files), installs
# it into a throwaway dest, and asserts the top-level allowlist + cleanup +
# working-tree behavior. On Windows (cmd.exe present) also exercises the .bat.
set -uo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/skilltest.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT
FAILED=0

pass() { echo "  PASS: $1"; }
fail() { echo "  FAIL: $1" >&2; FAILED=1; }
assert_exists()    { if [ -e "$2" ];   then pass "$1"; else fail "$1 (missing: $2)"; fi; }
assert_absent()    { if [ ! -e "$2" ]; then pass "$1"; else fail "$1 (present: $2)"; fi; }
assert_contains()  { if grep -q "$3" "$2" 2>/dev/null; then pass "$1"; else fail "$1"; fi; }
assert_tree_matches() {
    if diff -r -q "$2" "$3" >/dev/null; then
        pass "$1"
    else
        fail "$1 (added, deleted, or byte-changed files below $3)"
    fi
}

assert_crlf_drift() {
    local label="$1" source="$2" destination="$3"
    shift 3
    local fixture output status
    fixture="$(mktemp "$WORK/crlf.XXXXXX")" || {
        fail "$label: could not create CRLF fixture"
        return
    }
    echo "[$label] dry run reports CRLF-only drift"
    sed 's/\r$//; s/$/\r/' "$source" > "$fixture"
    if ! diff -q --strip-trailing-cr "$source" "$fixture" >/dev/null; then
        fail "$label: CRLF fixture content differs"
        rm -f "$fixture"
        return
    fi
    if cmp -s "$source" "$fixture"; then
        fail "$label: CRLF fixture is byte-identical to source"
        rm -f "$fixture"
        return
    fi
    pass "$label: CRLF fixture has equivalent text but different bytes"
    if ! cp "$fixture" "$destination"; then
        fail "$label: could not prepare CRLF destination"
        rm -f "$fixture"
        return
    fi
    output="$(GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=core.autocrlf \
        GIT_CONFIG_VALUE_0=true "$@" 2>&1)"
    status=$?
    if [ "$status" -eq 0 ]; then
        pass "$label: CRLF-only dry run exits 0"
    else
        fail "$label: CRLF-only dry run exit $status"
        printf '%s\n' "$output" >&2
    fi
    case "$output" in
        *"update demoskill"*) pass "$label: CRLF-only drift reports an update" ;;
        *) fail "$label: CRLF-only drift did not report an update" ;;
    esac
    case "$output" in
        *"~ SKILL.md (changed)"*) pass "$label: CRLF-only drift appears in preview" ;;
        *) fail "$label: CRLF-only drift missing from preview" ;;
    esac
    if cmp -s "$fixture" "$destination"; then
        pass "$label: CRLF-only dry run preserves destination bytes"
    else
        fail "$label: CRLF-only dry run modified destination"
    fi
    if ! cp "$source" "$destination"; then
        fail "$label: could not restore destination after CRLF test"
    fi
    rm -f "$fixture"
}

# Git Bash/MSYS hands POSIX paths to native Windows programs, which cannot read
# them; cygpath converts. Elsewhere the path is already native.
native_path() {
    if command -v cygpath >/dev/null 2>&1; then cygpath -w "$1"; else printf '%s\n' "$1"; fi
}

# --- build the synthetic skill fixture ------------------------------------
build_fixture() {
    local src="$WORK/src"
    rm -rf "$src"; mkdir -p "$src/demoskill"
    local s="$src/demoskill"
    mkdir -p "$s/scripts/__pycache__" "$s/references" "$s/tests" "$s/hooks"
    printf '%s\n' "---" "name: demoskill" "description: demo" "---" "body" > "$s/SKILL.md"
    echo "print('run')"            > "$s/scripts/run.py"
    echo "cached"                  > "$s/scripts/__pycache__/run.cpython-313.pyc"
    echo "ref"                     > "$s/references/guide.md"
    echo "devtest"                 > "$s/tests/test_demo.py"
    echo "readme"                  > "$s/README.md"
    echo "hookbody"                > "$s/hooks/h.sh"
    # gitignore the cache so it is untracked, like the real skills
    printf '%s\n' "__pycache__/" "*.pyc" > "$s/.gitignore"
    ( cd "$s" && git init -q && git add SKILL.md scripts/run.py references/guide.md \
        tests/test_demo.py README.md hooks/h.sh .gitignore && \
        git -c user.email=t@t -c user.name=t commit -qm init )
    echo "$src"
}

add_debugger_fixture() {
    local src="$1"
    local s="$src/using-a-debugger"
    mkdir -p "$s/scripts"
    printf '%s\n' "---" "name: using-a-debugger" "description: debug" "---" "body" > "$s/SKILL.md"
    cat > "$s/scripts/setup-debuggers.py" <<'PY'
import os
from pathlib import Path

Path(os.environ["DEBUGGER_MARKER"]).write_text("ran", encoding="utf-8")
raise SystemExit(int(os.environ.get("DEBUGGER_SETUP_EXIT", "0")))
PY
    ( cd "$s" && git init -q && git add SKILL.md scripts/setup-debuggers.py && \
        git -c user.email=t@t -c user.name=t commit -qm init )
}

assert_debugger_setup_failure() {
    local label="$1" marker="$WORK/debugger-setup-failed-$1" status
    local stderr="$WORK/debugger-setup-stderr-$1"
    shift
    DEBUGGER_MARKER="$(native_path "$marker")" DEBUGGER_SETUP_EXIT=7 "$@" >/dev/null 2>"$stderr"
    status=$?
    assert_exists "$label: failing debugger setup ran" "$marker"
    if [ "$status" -ne 0 ]; then
        pass "$label: failed debugger setup exits nonzero"
    else
        fail "$label: failed debugger setup exit $status"
    fi
    assert_contains "$label: debugger setup diagnostic goes to stderr" \
        "$stderr" "debugger dependency setup failed"
}

assert_unknown_skill() {
    local label="$1" expected="$2" dest_check="$3"
    shift 3
    local stderr="$WORK/unknown-skill-stderr" status
    "$@" >/dev/null 2>"$stderr"
    status=$?
    if [ "$status" -eq 2 ]; then
        pass "$label exits 2"
    else
        fail "$label exit $status (want 2)"
    fi
    assert_contains "$label reports unknown skill on stderr" "$stderr" "$expected"
    assert_absent "$label writes no destination" "$dest_check"
}

add_hook_skill_fixture() {
    local src="$1"
    local s="$src/project-lock"
    mkdir -p "$s/hooks"
    printf '%s\n' "---" "name: project-lock" "description: lock" "---" "body" > "$s/SKILL.md"
    printf '%s\n' "hooks/" > "$s/.skillpack"
    printf '%s\n' "#!/usr/bin/env python3" "print('lock')" > "$s/hooks/pre_tool_use.py"
    ( cd "$s" && git init -q && git add SKILL.md .skillpack hooks/pre_tool_use.py && \
        git -c user.email=t@t -c user.name=t commit -qm init )
}

# --- run the installer + assert the shipped surface -----------------------

assert_install() {
    local label="$1" skills="$2"
    echo "[$label] baseline allowlist + junk exclusion"
    assert_exists "$label: SKILL.md shipped"        "$skills/demoskill/SKILL.md"
    assert_exists "$label: scripts/run.py shipped"  "$skills/demoskill/scripts/run.py"
    assert_exists "$label: references/ shipped"     "$skills/demoskill/references/guide.md"
    assert_absent "$label: __pycache__ NOT shipped" "$skills/demoskill/scripts/__pycache__"
    assert_absent "$label: tests/ NOT shipped"      "$skills/demoskill/tests"
    assert_absent "$label: README.md NOT shipped"   "$skills/demoskill/README.md"
    assert_absent "$label: hooks/ NOT shipped (no manifest)" "$skills/demoskill/hooks"
}

# ===== .sh under test =====
SRC="$(build_fixture)"
HOME_SH="$WORK/home_sh"; mkdir -p "$HOME_SH"
# The installer resolves the harness home twice, and the two halves disagree on
# Windows: install-skills.sh reads $HOME, while the hook step it shells out to
# (scripts/manage_hooks.py) resolves Path.home(), which reads USERPROFILE and
# ignores HOME. Sandboxing only HOME therefore leaves the hook step pointed at
# the developer's real ~/.claude, where it both asserts against the wrong file
# and writes hook registrations. Set both; USERPROFILE is inert on POSIX.
HOME_SH_NATIVE="$(native_path "$HOME_SH")"
HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" bash "$REPO_ROOT/install-skills.sh" -y --claude demoskill >/dev/null
assert_install ".sh" "$HOME_SH/.claude/skills"
assert_crlf_drift ".sh" "$SRC/demoskill/SKILL.md" \
    "$HOME_SH/.claude/skills/demoskill/SKILL.md" \
    env HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" \
    bash "$REPO_ROOT/install-skills.sh" -n --claude demoskill

echo "[.sh] cleanup of prior-install cruft"
mkdir -p "$HOME_SH/.claude/skills/demoskill/reports" \
         "$HOME_SH/.claude/skills/demoskill/scripts/__pycache__"
echo stale > "$HOME_SH/.claude/skills/demoskill/reports/old.txt"
echo stale > "$HOME_SH/.claude/skills/demoskill/scripts/__pycache__/x.pyc"
HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" bash "$REPO_ROOT/install-skills.sh" -y --claude demoskill >/dev/null
assert_absent ".sh: stale reports/ purged"  "$HOME_SH/.claude/skills/demoskill/reports"
assert_exists ".sh: stale __pycache__ preserved" "$HOME_SH/.claude/skills/demoskill/scripts/__pycache__/x.pyc"

echo "[.sh] manifest include (hooks/)"
printf '%s\n' "hooks/" > "$SRC/demoskill/.skillpack"
( cd "$SRC/demoskill" && git add .skillpack && git -c user.email=t@t -c user.name=t commit -qm skillpack )
HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" bash "$REPO_ROOT/install-skills.sh" -y --claude demoskill >/dev/null
assert_exists ".sh: hooks/ shipped via manifest" "$HOME_SH/.claude/skills/demoskill/hooks/h.sh"
assert_absent ".sh: .skillpack NOT shipped"       "$HOME_SH/.claude/skills/demoskill/.skillpack"

echo "[.sh] uncommitted working-tree edit installs"
printf '%s\n' "EDITED-MARKER" >> "$SRC/demoskill/SKILL.md"   # not committed
HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" bash "$REPO_ROOT/install-skills.sh" -y --claude demoskill >/dev/null
assert_contains ".sh: uncommitted edit propagated" "$HOME_SH/.claude/skills/demoskill/SKILL.md" "EDITED-MARKER"

echo "[.sh] a failed apply is reported and exits nonzero"
# A stub rsync that always fails is the injection: it needs no privileges and
# behaves identically everywhere. Making the destination read-only does NOT
# work -- `rsync -a` re-chmods the destination from the source's modes and
# succeeds anyway, so that version of this test passed while proving nothing.
stub_bin="$WORK/stubbin"; mkdir -p "$stub_bin"
printf '%s\n' '#!/usr/bin/env bash' 'exit 1' > "$stub_bin/rsync"
chmod +x "$stub_bin/rsync"
printf '%s\n' "FAILURE-PATH-MARKER" >> "$SRC/demoskill/SKILL.md"
fail_out="$(PATH="$stub_bin:$PATH" HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" \
    SKILLS_SRC_ROOT="$SRC" bash "$REPO_ROOT/install-skills.sh" -y --claude demoskill 2>&1)"
fail_rc=$?
if [ "$fail_rc" -ne 0 ]; then pass ".sh: failed apply exits nonzero"; else fail ".sh: failed apply exit $fail_rc"; fi
case "$fail_out" in
    *"updated."*) fail ".sh: failed apply still claimed 'updated.'" ;;
    *)            pass ".sh: failed apply does not claim 'updated.'" ;;
esac
case "$fail_out" in
    *FAILED*) pass ".sh: failed apply names the destination it could not write" ;;
    *)        fail ".sh: failed apply printed no FAILED line" ;;
esac

echo "[.sh] hook registration with --hooks"
add_hook_skill_fixture "$SRC"
HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" bash "$REPO_ROOT/install-skills.sh" -y --claude --hooks project-lock >/dev/null
assert_exists ".sh: project-lock hook shipped" "$HOME_SH/.claude/skills/project-lock/hooks/pre_tool_use.py"
assert_exists ".sh: claude settings.json created" "$HOME_SH/.claude/settings.json"
assert_contains ".sh: pre_tool_use registered in settings.json" "$HOME_SH/.claude/settings.json" "pre_tool_use.py"
assert_exists ".sh: hook decisions file created" "$HOME_SH/.claude/skills/.hook-decisions.json"
assert_contains ".sh: hook decision recorded" "$HOME_SH/.claude/skills/.hook-decisions.json" "project-lock/pre_tool_use"

echo "[.sh] failed debugger setup"
add_debugger_fixture "$SRC"
assert_debugger_setup_failure ".sh" \
    env HOME="$HOME_SH" USERPROFILE="$HOME_SH_NATIVE" SKILLS_SRC_ROOT="$SRC" \
    bash "$REPO_ROOT/install-skills.sh" -y --claude --setup-debuggers using-a-debugger

echo "[.sh] unknown positional skill names exit 2 without writing"
HOME_SH_UNKNOWN="$WORK/home_sh_unknown"; mkdir -p "$HOME_SH_UNKNOWN"
HOME_SH_UNKNOWN_NATIVE="$(native_path "$HOME_SH_UNKNOWN")"
for mode in -y -n --check; do
    assert_unknown_skill ".sh ($mode unknown)" "unknown skill: no-such-skill" "$HOME_SH_UNKNOWN/.claude" \
        env HOME="$HOME_SH_UNKNOWN" USERPROFILE="$HOME_SH_UNKNOWN_NATIVE" SKILLS_SRC_ROOT="$SRC" \
        bash "$REPO_ROOT/install-skills.sh" "$mode" --claude no-such-skill
done
assert_unknown_skill ".sh (quoted multi-name)" "unknown skill: demoskill project-lock" "$HOME_SH_UNKNOWN/.claude" \
    env HOME="$HOME_SH_UNKNOWN" USERPROFILE="$HOME_SH_UNKNOWN_NATIVE" SKILLS_SRC_ROOT="$SRC" \
    bash "$REPO_ROOT/install-skills.sh" -y --claude "demoskill project-lock"
assert_unknown_skill ".sh (mixed valid and unknown)" "unknown skill: no-such-skill" "$HOME_SH_UNKNOWN/.claude" \
    env HOME="$HOME_SH_UNKNOWN" USERPROFILE="$HOME_SH_UNKNOWN_NATIVE" SKILLS_SRC_ROOT="$SRC" \
    bash "$REPO_ROOT/install-skills.sh" -y --claude demoskill no-such-skill

# ===== .bat under test (Windows only) =====
if command -v cmd.exe >/dev/null 2>&1; then
    # MSYS_NO_PATHCONV=1: stop Git Bash from rewriting cmd.exe's "/c" switch
    # into "C:/" (which silently drops to an interactive shell, running nothing).
    SRC2="$(build_fixture)"
    HOME_BAT="$WORK/home_bat"; mkdir -p "$HOME_BAT"
    SRC2_WIN="$(cygpath -w "$SRC2")"; HOME_BAT_WIN="$(cygpath -w "$HOME_BAT")"
    USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude demoskill >/dev/null
    assert_install ".bat" "$HOME_BAT/.claude/skills"

    echo "[.bat] content-identical check ignores metadata drift"
    touch -t 203001010101 "$SRC2/demoskill/SKILL.md"
    bat_metadata_out="$(USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" --check --claude demoskill 2>&1)"
    bat_metadata_rc=$?
    if [ "$bat_metadata_rc" -eq 0 ]; then pass ".bat: metadata-only check exits 0"; else fail ".bat: metadata-only check exit $bat_metadata_rc"; fi
    case "$bat_metadata_out" in
        *"unchanged demoskill (claude)"*) pass ".bat: metadata-only drift reports unchanged" ;;
        *) fail ".bat: metadata-only drift did not report unchanged" ;;
    esac
    case "$bat_metadata_out" in
        *"update demoskill"*) fail ".bat: metadata-only drift reported an update" ;;
        *) pass ".bat: metadata-only drift reports no update" ;;
    esac

    echo "[.bat] dry run catches equal-size content drift with matched mtime"
    bat_equal_source="$SRC2/demoskill/references/guide.md"
    bat_equal_dest="$HOME_BAT/.claude/skills/demoskill/references/guide.md"
    printf '%s\n' "alt" > "$bat_equal_dest"
    touch -r "$bat_equal_source" "$bat_equal_dest"
    bat_equal_out="$(USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -n --claude demoskill 2>&1)"
    bat_equal_rc=$?
    if [ "$bat_equal_rc" -eq 0 ]; then pass ".bat: equal-metadata dry run exits 0"; else fail ".bat: equal-metadata dry run exit $bat_equal_rc"; fi
    case "$bat_equal_out" in
        *"update demoskill"*) pass ".bat: equal-metadata content drift reports an update" ;;
        *) fail ".bat: equal-metadata content drift did not report an update" ;;
    esac
    case "$bat_equal_out" in
        *"~ references\\guide.md (changed)"*) pass ".bat: equal-metadata content drift appears in preview" ;;
        *) fail ".bat: equal-metadata content drift missing from preview" ;;
    esac
    bat_equal_apply_out="$(USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude demoskill 2>&1)"
    bat_equal_apply_rc=$?
    if [ "$bat_equal_apply_rc" -eq 0 ]; then pass ".bat: equal-metadata apply exits 0"; else fail ".bat: equal-metadata apply exit $bat_equal_apply_rc"; fi
    case "$bat_equal_apply_out" in
        *"updated."*) pass ".bat: equal-metadata apply reports success" ;;
        *) fail ".bat: equal-metadata apply did not report success" ;;
    esac
    if diff -q "$bat_equal_source" "$bat_equal_dest" >/dev/null; then
        pass ".bat: equal-metadata apply replaces stale bytes"
    else
        fail ".bat: equal-metadata apply left stale bytes"
    fi

    assert_crlf_drift ".bat" "$SRC2/demoskill/SKILL.md" \
        "$HOME_BAT/.claude/skills/demoskill/SKILL.md" \
        env HOME="$HOME_BAT" USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" \
        MSYS_NO_PATHCONV=1 cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" \
        -n --claude demoskill

    echo "[.bat] dry run retains structural drift"
    mkdir -p "$HOME_BAT/.claude/skills/demoskill/empty-stale"
    bat_empty_dir_out="$(USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -n --claude demoskill 2>&1)"
    bat_empty_dir_rc=$?
    if [ "$bat_empty_dir_rc" -eq 0 ]; then pass ".bat: structural dry run exits 0"; else fail ".bat: structural dry run exit $bat_empty_dir_rc"; fi
    case "$bat_empty_dir_out" in
        *"update demoskill"*) pass ".bat: extra empty directory reports an update" ;;
        *) fail ".bat: extra empty directory did not report an update" ;;
    esac
    rmdir "$HOME_BAT/.claude/skills/demoskill/empty-stale"

    echo "[.bat] dry run preserves content drift preview"
    printf '%s\n' "BATCH-CONTENT-DRIFT" >> "$SRC2/demoskill/SKILL.md"
    printf '%s\n' "added" > "$SRC2/demoskill/references/added.md"
    ( cd "$SRC2/demoskill" && git add SKILL.md references/added.md )
    printf '%s\n' "stale" > "$HOME_BAT/.claude/skills/demoskill/references/stale.md"
    bat_preview_out="$(USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -n --claude demoskill 2>&1)"
    bat_preview_rc=$?
    if [ "$bat_preview_rc" -eq 0 ]; then pass ".bat: content drift dry run exits 0"; else fail ".bat: content drift dry run exit $bat_preview_rc"; fi
    case "$bat_preview_out" in
        *"~ SKILL.md (changed)"*) pass ".bat: changed file remains in preview" ;;
        *) fail ".bat: changed file missing from preview" ;;
    esac
    case "$bat_preview_out" in
        *"+ references\\added.md (new)"*) pass ".bat: new file remains in preview" ;;
        *) fail ".bat: new file missing from preview" ;;
    esac
    case "$bat_preview_out" in
        *"- references\\stale.md (removed, no longer shipped)"*) pass ".bat: removed file remains in preview" ;;
        *) fail ".bat: removed file missing from preview" ;;
    esac

    echo "[.bat] cleanup of prior-install cruft"
    mkdir -p "$HOME_BAT/.claude/skills/demoskill/reports"
    echo stale > "$HOME_BAT/.claude/skills/demoskill/reports/old.txt"
    USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude demoskill >/dev/null
    assert_absent ".bat: stale reports/ purged" "$HOME_BAT/.claude/skills/demoskill/reports"

    echo "[.bat] comparison infrastructure failure is fatal"
    stub_git="$WORK/stub_git"; mkdir -p "$stub_git"
    real_git_win="$(cygpath -w "$(command -v git)")"
    # Match `diff` in any position: the installer prefixes global flags
    # (`-c core.autocrlf=false`), so keying on %~1 alone silently stops
    # intercepting and the real git runs, making this test vacuous.
    printf '%s\r\n' '@echo off' 'for %%A in (%*) do if /i "%%~A"=="diff" exit /b 2' \
        "\"$real_git_win\" %*" 'exit /b %errorlevel%' > "$stub_git/git.cmd"
    touch -t 203101010101 "$SRC2/demoskill/SKILL.md"
    bat_compare_failure_out="$(PATH="$stub_git:$PATH" USERPROFILE="$HOME_BAT_WIN" \
        SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" --check --claude demoskill 2>&1)"
    bat_compare_failure_rc=$?
    if [ "$bat_compare_failure_rc" -ne 0 ]; then pass ".bat: comparison failure exits nonzero"; else fail ".bat: comparison failure exit $bat_compare_failure_rc"; fi
    case "$bat_compare_failure_out" in
        *"could not compare demoskill"*) pass ".bat: comparison failure is reported" ;;
        *) fail ".bat: comparison failure was not reported" ;;
    esac

    echo "[.bat] robocopy failure is reported despite an inherited ERRORLEVEL"
    # A literal ERRORLEVEL environment variable shadows cmd's dynamic
    # !errorlevel!, so every robocopy status read would see 0. A destination
    # that is a file makes robocopy fail with exit 16 without retrying (a
    # locked or denied file would retry for days), so the installer must exit
    # nonzero and report neither "unchanged" nor "updated.".
    HOME_COPY_FAIL="$WORK/home_copy_fail"
    mkdir -p "$HOME_COPY_FAIL/.claude/skills"
    printf '%s\n' "not a directory" > "$HOME_COPY_FAIL/.claude/skills/demoskill"
    bat_copy_failure_out="$(env ERRORLEVEL=0 USERPROFILE="$(cygpath -w "$HOME_COPY_FAIL")" \
        SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude demoskill 2>&1)"
    bat_copy_failure_rc=$?
    if [ "$bat_copy_failure_rc" -ne 0 ]; then pass ".bat: copy failure with ERRORLEVEL=0 exits nonzero"; else fail ".bat: copy failure with ERRORLEVEL=0 exit $bat_copy_failure_rc"; fi
    case "$bat_copy_failure_out" in
        *"unchanged demoskill"* | *"updated."*) fail ".bat: copy failure with ERRORLEVEL=0 reported success" ;;
        *) pass ".bat: copy failure with ERRORLEVEL=0 reports no success" ;;
    esac
    case "$bat_copy_failure_out" in
        *"robocopy /L failed for demoskill"*) pass ".bat: copy failure with ERRORLEVEL=0 is diagnosed" ;;
        *) fail ".bat: copy failure with ERRORLEVEL=0 was not diagnosed" ;;
    esac

    echo "[.bat] Hermes install and read-only check"
    HOME_HERMES="$WORK/home_hermes"; mkdir -p "$HOME_HERMES"
    HOME_HERMES_WIN="$(cygpath -w "$HOME_HERMES")"
    USERPROFILE="$HOME_HERMES_WIN" HERMES_HOME="$HOME_HERMES_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --hermes demoskill >/dev/null
    bat_install_rc=$?
    if [ "$bat_install_rc" -eq 0 ]; then pass ".bat: --hermes installs cleanly"; else fail ".bat: --hermes install exit $bat_install_rc"; fi
    assert_install ".bat Hermes" "$HOME_HERMES/skills"

    echo "[.bat] Qwen install and check"
    HOME_QWEN="$WORK/home_qwen"; mkdir -p "$HOME_QWEN"
    HOME_QWEN_WIN="$(cygpath -w "$HOME_QWEN")"
    USERPROFILE="$HOME_QWEN_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --qwen demoskill >/dev/null
    bat_qwen_rc=$?
    if [ "$bat_qwen_rc" -eq 0 ]; then pass ".bat: --qwen installs cleanly"; else fail ".bat: --qwen install exit $bat_qwen_rc"; fi
    assert_install ".bat Qwen" "$HOME_QWEN/.qwen/skills"

    echo "[.bat] source enumeration failure preserves installed destination"
    failure_snapshot="$WORK/demoskill-before-source-failure"
    cp -a "$HOME_HERMES/skills/demoskill" "$failure_snapshot"
    mv "$SRC2/demoskill/.git/HEAD" "$SRC2/demoskill/.git/HEAD.broken"
    USERPROFILE="$HOME_HERMES_WIN" HERMES_HOME="$HOME_HERMES_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --hermes demoskill >/dev/null 2>&1
    bat_source_failure_rc=$?
    if [ "$bat_source_failure_rc" -ne 0 ]; then pass ".bat: source enumeration failure is fatal"; else fail ".bat: source enumeration failure exit $bat_source_failure_rc"; fi
    assert_tree_matches ".bat: source enumeration failure preserves complete destination tree" \
        "$failure_snapshot" "$HOME_HERMES/skills/demoskill"
    mv "$SRC2/demoskill/.git/HEAD.broken" "$SRC2/demoskill/.git/HEAD"

    echo "[.bat] fatal staging failure skips debugger setup"
    add_debugger_fixture "$SRC2"
    DEBUGGER_MARKER="$WORK/debugger-setup-ran"
    DEBUGGER_MARKER_WIN="$(cygpath -w "$DEBUGGER_MARKER")"
    DEBUGGER_MARKER="$DEBUGGER_MARKER_WIN" \
        USERPROFILE="$HOME_HERMES_WIN" HERMES_HOME="$HOME_HERMES_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --hermes --setup-debuggers demoskill using-a-debugger >/dev/null
    bat_debugger_fixture_rc=$?
    if [ "$bat_debugger_fixture_rc" -eq 0 ]; then pass ".bat: debugger fixture installs cleanly"; else fail ".bat: debugger fixture install exit $bat_debugger_fixture_rc"; fi
    assert_exists ".bat: normal install runs debugger setup" "$DEBUGGER_MARKER"
    rm -f "$WORK/debugger-setup-ran"
    mv "$SRC2/demoskill/.git/HEAD" "$SRC2/demoskill/.git/HEAD.broken"
    DEBUGGER_MARKER="$DEBUGGER_MARKER_WIN" \
        USERPROFILE="$HOME_HERMES_WIN" HERMES_HOME="$HOME_HERMES_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --hermes --setup-debuggers demoskill using-a-debugger >/dev/null 2>&1
    bat_fatal_debugger_rc=$?
    mv "$SRC2/demoskill/.git/HEAD.broken" "$SRC2/demoskill/.git/HEAD"
    if [ "$bat_fatal_debugger_rc" -ne 0 ]; then pass ".bat: fatal source failure exits nonzero with debugger setup requested"; else fail ".bat: fatal source failure exit $bat_fatal_debugger_rc"; fi
    assert_absent ".bat: fatal source failure skips debugger setup" "$DEBUGGER_MARKER"

    echo "[.bat] failed debugger setup"
    assert_debugger_setup_failure ".bat" \
        env ERRORLEVEL=0 USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude --setup-debuggers using-a-debugger

    USERPROFILE="$HOME_HERMES_WIN" HERMES_HOME="$HOME_HERMES_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" --check --hermes demoskill >/dev/null
    bat_clean_check_rc=$?
    if [ "$bat_clean_check_rc" -eq 0 ]; then pass ".bat: clean Hermes check exits 0"; else fail ".bat: clean Hermes check exit $bat_clean_check_rc"; fi

    before_check="$(cat "$HOME_HERMES/skills/demoskill/SKILL.md")"
    printf '%s\n' "BATCH-CHECK-DRIFT" >> "$SRC2/demoskill/SKILL.md"
    USERPROFILE="$HOME_HERMES_WIN" HERMES_HOME="$HOME_HERMES_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" --check --hermes demoskill >/dev/null
    bat_drift_check_rc=$?
    if [ "$bat_drift_check_rc" -eq 1 ]; then pass ".bat: drifted Hermes check exits 1"; else fail ".bat: drifted Hermes check exit $bat_drift_check_rc"; fi
    if [ "$(cat "$HOME_HERMES/skills/demoskill/SKILL.md")" = "$before_check" ]; then
        pass ".bat: drifted Hermes check does not write"
    else
        fail ".bat: drifted Hermes check modified destination"
    fi

    echo "[.bat] hook registration with --hooks"
    add_hook_skill_fixture "$SRC2"
    USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude --hooks project-lock >/dev/null
    assert_exists ".bat: project-lock hook shipped" "$HOME_BAT/.claude/skills/project-lock/hooks/pre_tool_use.py"
    assert_exists ".bat: claude settings.json created" "$HOME_BAT/.claude/settings.json"
    assert_contains ".bat: pre_tool_use registered in settings.json" "$HOME_BAT/.claude/settings.json" "pre_tool_use.py"
    assert_exists ".bat: hook decisions file created" "$HOME_BAT/.claude/skills/.hook-decisions.json"
    assert_contains ".bat: hook decision recorded" "$HOME_BAT/.claude/skills/.hook-decisions.json" "project-lock/pre_tool_use"

    echo "[.bat] missing or old Python is reported and exits nonzero"
    # PATH holds only a git shim, System32 and the python stub under test, so no
    # real interpreter can answer. -n keeps the run from writing any skill.
    python_tools="$WORK/python_tools"; old_python="$WORK/old_python"
    mkdir -p "$python_tools" "$old_python"
    printf '%s\r\n' '@echo off' "\"$real_git_win\" %*" 'exit /b %errorlevel%' > "$python_tools/git.cmd"
    # The stub fails the version probe (-c) and records any other use of it.
    printf '%s\r\n' '@echo off' 'if "%~1"=="-c" exit /b 1' \
        "echo ran>\"$(cygpath -w "$old_python")\\script-ran\"" > "$old_python/python.bat"
    system32="$(cygpath -S)"
    assert_python_problem() {
        local label="$1" path="$2" problem="$3" status flag expected=""
        PATH="$path" USERPROFILE="$HOME_BAT_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
            "$system32/cmd.exe" /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" \
            -n --claude --setup-debuggers --hooks using-a-debugger >/dev/null 2>"$WORK/python-stderr"
        status=$?
        if [ "$status" -eq 1 ]; then pass "$label exits 1"; else fail "$label exit $status"; fi
        for flag in --setup-debuggers --hooks; do
            expected+="$flag: Python 3.9 or newer is required, but $problem; install it from python.org and re-run."$'\n'
        done
        if [ "$(sed 's/[[:space:]]*$//' "$WORK/python-stderr")" = "${expected%$'\n'}" ]; then
            pass "$label prints one line per flag"
        else
            fail "$label stderr: $(cat "$WORK/python-stderr")"
        fi
    }
    assert_python_problem ".bat: missing Python" "$python_tools:$system32" \
        "no python/py is on PATH"
    assert_python_problem ".bat: old Python" "$old_python:$python_tools:$system32" \
        "python is older or does not run"
    assert_absent ".bat: old Python runs no script" "$old_python/script-ran"

    echo "[.bat] an unusable Python is reported before any skill is copied"
    # Both candidates fail the probe, so this run without -n must stop first.
    old_both="$WORK/old_both"; HOME_EARLY="$WORK/home_early"
    mkdir -p "$old_both" "$HOME_EARLY"
    cp "$old_python/python.bat" "$old_both/python.bat"
    cp "$old_python/python.bat" "$old_both/py.bat"
    HOME_EARLY_WIN="$(cygpath -w "$HOME_EARLY")"
    PATH="$old_both:$python_tools:$system32" HOME="$HOME_EARLY" USERPROFILE="$HOME_EARLY_WIN" \
        APPDATA="$HOME_EARLY_WIN" LOCALAPPDATA="$HOME_EARLY_WIN" HERMES_HOME="$HOME_EARLY_WIN" \
        SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        "$system32/cmd.exe" /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" \
        -y --claude --hooks demoskill >/dev/null 2>"$WORK/python-stderr"
    bat_early_rc=$?
    if [ "$bat_early_rc" -eq 1 ]; then pass ".bat: unusable Python exits 1"; else fail ".bat: unusable Python exit $bat_early_rc"; fi
    assert_absent ".bat: unusable Python copies no skill" "$HOME_EARLY/.claude"
    expected="--hooks: Python 3.9 or newer is required, but python and py are older or do not run; install it from python.org and re-run."
    if [ "$(sed 's/[[:space:]]*$//' "$WORK/python-stderr")" = "$expected" ]; then
        pass ".bat: unusable Python names both candidates on one line"
    else
        fail ".bat: unusable Python stderr: $(cat "$WORK/python-stderr")"
    fi

    echo "[.bat] py is tried when python is unusable"
    good_py="$WORK/good_py"; mkdir -p "$good_py"
    printf '%s\r\n' '@echo off' 'if "%~1"=="-c" exit /b 0' \
        "echo %*>\"$(cygpath -w "$good_py")\\script-arguments\"" > "$good_py/py.bat"
    PATH="$old_python:$good_py:$python_tools:$system32" HOME="$HOME_EARLY" USERPROFILE="$HOME_EARLY_WIN" \
        APPDATA="$HOME_EARLY_WIN" LOCALAPPDATA="$HOME_EARLY_WIN" HERMES_HOME="$HOME_EARLY_WIN" \
        SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        "$system32/cmd.exe" /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" \
        -n --claude --hooks demoskill >/dev/null 2>"$WORK/python-stderr"
    bat_fallback_rc=$?
    if [ "$bat_fallback_rc" -eq 0 ]; then pass ".bat: py fallback exits 0"; else fail ".bat: py fallback exit $bat_fallback_rc: $(cat "$WORK/python-stderr")"; fi
    assert_contains ".bat: py runs the hook script" "$good_py/script-arguments" "manage_hooks.py"

    echo "[.bat] a batch shim interpreter returns to the installer"
    # A batch file started without `call` (a pyenv-win python.bat) does not return
    # to the lines after it, so its exit code goes untested. Every run here is -n
    # or --check.
    good_shim="$WORK/good_shim"; failing_shim="$WORK/failing_shim"; HOME_SHIM="$WORK/home_shim"
    mkdir -p "$good_shim" "$failing_shim" "$HOME_SHIM"
    HOME_SHIM_WIN="$(cygpath -w "$HOME_SHIM")"
    write_python_shim() {
        printf '%s\r\n' '@echo off' 'if "%~1"=="-c" exit /b 0' \
            ">>\"$(cygpath -w "$1")\\invocations\" echo %*" "exit /b $2" > "$1/python.bat"
    }
    write_python_shim "$good_shim" 0
    write_python_shim "$failing_shim" 7
    run_with_shim() {
        local shim="$1"
        shift
        rm -f "$shim/invocations"
        PATH="$shim:$python_tools:$system32" HOME="$HOME_SHIM" USERPROFILE="$HOME_SHIM_WIN" \
            APPDATA="$HOME_SHIM_WIN" LOCALAPPDATA="$HOME_SHIM_WIN" HERMES_HOME="$HOME_SHIM_WIN" \
            SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
            "$system32/cmd.exe" /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" "$@" \
            >"$WORK/shim-stdout" 2>"$WORK/shim-stderr"
        shim_rc=$?
    }
    assert_invocations() {
        local count
        count="$(grep -c . "$2/invocations" 2>/dev/null)"
        if [ "$count" = "$3" ]; then pass "$1"; else fail "$1 (got ${count:-0}, want $3)"; fi
    }
    # Setup, then hooks, then prune: each later one needs the earlier to return.
    run_with_shim "$good_shim" -n --claude --setup-debuggers --hooks --prune-hooks using-a-debugger
    if [ "$shim_rc" -eq 0 ]; then pass ".bat: shim dry run exits 0"; else fail ".bat: shim dry run exit $shim_rc"; fi
    assert_invocations ".bat: every step after a shim still runs" "$good_shim" 3
    # Drift is the installer's own exit status; the shim itself exits 0.
    run_with_shim "$good_shim" --check --claude --hooks demoskill
    assert_invocations ".bat: check mode runs the hook shim" "$good_shim" 1
    if [ "$shim_rc" -eq 1 ]; then pass ".bat: drift exit survives the shim"; else fail ".bat: drift check after shim exit $shim_rc"; fi
    for flag in --setup-debuggers --hooks; do
        run_with_shim "$failing_shim" -n --claude "$flag" using-a-debugger
        assert_invocations ".bat: failing shim ran for $flag" "$failing_shim" 1
        if [ "$shim_rc" -eq 1 ]; then pass ".bat: failing shim $flag exits 1"; else fail ".bat: failing shim $flag exit $shim_rc"; fi
        assert_contains ".bat: failing shim $flag reaches the failure summary" \
            "$WORK/shim-stderr" "one or more skills failed to install"
    done
    # Pre-install demoskill cleanly in a separate home so only the hook step can report drift.
    HOME_SHIM_CLEAN="$WORK/home_shim_clean"; mkdir -p "$HOME_SHIM_CLEAN"
    HOME_SHIM_CLEAN_WIN="$(cygpath -w "$HOME_SHIM_CLEAN")"
    USERPROFILE="$HOME_SHIM_CLEAN_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude demoskill >/dev/null
    rm -f "$failing_shim/invocations"
    PATH="$failing_shim:$python_tools:$system32" HOME="$HOME_SHIM_CLEAN" USERPROFILE="$HOME_SHIM_CLEAN_WIN" \
        APPDATA="$HOME_SHIM_CLEAN_WIN" LOCALAPPDATA="$HOME_SHIM_CLEAN_WIN" HERMES_HOME="$HOME_SHIM_CLEAN_WIN" \
        SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        "$system32/cmd.exe" /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" --check --claude --hooks demoskill \
        >"$WORK/shim-stdout" 2>"$WORK/shim-stderr"
    shim_rc=$?
    assert_invocations ".bat: check mode runs the failing shim" "$failing_shim" 1
    assert_contains ".bat: clean skill stays unchanged before failing hook shim" \
        "$WORK/shim-stdout" "unchanged demoskill (claude)"
    if [ "$shim_rc" -eq 1 ]; then pass ".bat: hook drift from a shim exits 1"; else fail ".bat: hook drift from a shim exit $shim_rc"; fi
    assert_absent ".bat: shim runs write no profile" "$HOME_SHIM/.claude"

    echo "[.bat] Python gets its own folder and the script path as written"
    # Found on PATH by a quoted name, a batch shim takes the current directory
    # for %~dp0. `call` also expands %NAME% and doubles ^ in a path written out
    # on its line. The stub records both; every run here is -n.
    echo_shim="$WORK/echo_shim"; odd_root="$WORK/odd^%OS%"
    mkdir -p "$echo_shim" "$odd_root/scripts"
    cp "$REPO_ROOT/install-skills.bat" "$odd_root/install-skills.bat"
    : > "$odd_root/scripts/manage_hooks.py"
    cp -a "$SRC2/demoskill" "$odd_root/demoskill"
    echo_shim_win="$(cygpath -w "$echo_shim")"
    # Delayed expansion is inherited from the installer, so the stub turns it
    # off while it reads %~1.
    printf '%s\r\n' '@echo off' 'setlocal disabledelayedexpansion' \
        ">>\"$echo_shim_win\\folders\" echo %~dp0" 'if "%~1"=="-c" exit /b 0' \
        'set "script=%~1"' 'setlocal enabledelayedexpansion' \
        ">>\"$echo_shim_win\\scripts\" echo !script!" > "$echo_shim/python.bat"
    run_with_shim "$echo_shim" -n --claude --setup-debuggers --hooks using-a-debugger
    # Two version probes, the setup script and the hook script.
    if [ "$(tr -d '\r' < "$echo_shim/folders")" = "$(for _ in 1 2 3 4; do printf '%s\\\n' "$echo_shim_win"; done)" ]; then
        pass ".bat: a shim on PATH sees its own folder"
    else
        fail ".bat: shim folders: $(cat "$echo_shim/folders")"
    fi
    rm -f "$echo_shim/scripts"
    odd_root_win="$(cygpath -w "$odd_root")"
    # The name is relative because `cmd /c` would expand %OS% in a full path.
    (
        cd "$odd_root" || exit 1
        PATH="$echo_shim:$python_tools:$system32" HOME="$HOME_SHIM" USERPROFILE="$HOME_SHIM_WIN" \
            APPDATA="$HOME_SHIM_WIN" LOCALAPPDATA="$HOME_SHIM_WIN" HERMES_HOME="$HOME_SHIM_WIN" \
            SKILLS_SRC_ROOT="$odd_root_win" MSYS_NO_PATHCONV=1 \
            "$system32/cmd.exe" /c '.\install-skills.bat' -n --claude --hooks demoskill \
            >"$WORK/shim-stdout" 2>"$WORK/shim-stderr"
    )
    odd_rc=$?
    if [ "$odd_rc" -eq 0 ]; then pass ".bat: odd source folder dry run exits 0"; else fail ".bat: odd source folder exit $odd_rc: $(cat "$WORK/shim-stderr")"; fi
    # %~dp0 spells the folder in long names; TMPDIR may hold 8.3 short ones.
    expected="$(cygpath -wl "$odd_root")\\scripts\\manage_hooks.py"
    if [ "$(tr -d '\r' < "$echo_shim/scripts" 2>/dev/null)" = "$expected" ]; then
        pass ".bat: script path with %OS% and ^ reaches Python unchanged"
    else
        fail ".bat: script path: $(cat "$echo_shim/scripts" 2>/dev/null) (expected $expected)"
    fi
    assert_absent ".bat: echo shim runs write no profile" "$HOME_SHIM/.claude"

    echo "[.bat] folders holding %OS% and ^ are read as written"
    # `call` parses its line a second time, so a path written out on that line
    # has %NAME% expanded and ^ doubled. The source folder, one skill folder
    # name and the profile folder all hold both.
    odd_source="$WORK/source^%OS%"; HOME_ODD="$WORK/home^%OS%"; odd_name="name^%OS%"
    mkdir -p "$odd_source/family" "$HOME_ODD"
    cp -a "$SRC2/demoskill" "$odd_source/demoskill"
    cp -a "$SRC2/demoskill" "$odd_source/family/$odd_name"
    HOME_ODD_WIN="$(cygpath -wl "$HOME_ODD")"
    run_with_odd_folders() {
        HOME="$HOME_ODD" USERPROFILE="$HOME_ODD_WIN" APPDATA="$HOME_ODD_WIN" \
            LOCALAPPDATA="$HOME_ODD_WIN" HERMES_HOME="$HOME_ODD_WIN" \
            SKILLS_SRC_ROOT="$(cygpath -wl "$odd_source")" MSYS_NO_PATHCONV=1 \
            cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" "$@" 2>&1
    }
    odd_skills="$HOME_ODD/.claude/skills"
    odd_out="$(run_with_odd_folders -n --claude)"
    odd_rc=$?
    if [ "$odd_rc" -eq 0 ]; then pass ".bat: odd folders dry run exits 0"; else fail ".bat: odd folders dry run exit $odd_rc: $odd_out"; fi
    for skill in demoskill "$odd_name"; do
        expected="install $skill -> $HOME_ODD_WIN\\.claude\\skills\\$skill (claude)"
        if grep -qxF -- "$expected" <<< "${odd_out//$'\r'/}"; then
            pass ".bat: odd folders dry run finds $skill"
        else
            fail ".bat: odd folders dry run missed $skill: $odd_out (expected $expected)"
        fi
    done
    assert_absent ".bat: odd folders dry run writes nothing" "$odd_skills"
    odd_out="$(run_with_odd_folders -y --claude)"
    odd_rc=$?
    if [ "$odd_rc" -eq 0 ]; then pass ".bat: odd folders install exits 0"; else fail ".bat: odd folders install exit $odd_rc: $odd_out"; fi
    assert_tree_matches ".bat: odd source folder installs scripts" \
        "$odd_source/demoskill/scripts/run.py" "$odd_skills/demoskill/scripts/run.py"
    assert_tree_matches ".bat: odd skill name installs its skill file" \
        "$odd_source/family/$odd_name/SKILL.md" "$odd_skills/$odd_name/SKILL.md"

    echo "[.bat] an update keeps %OS% and ^ through the preview and the prompt"
    printf '%s\n' "ODD-DRIFT" >> "$odd_source/family/$odd_name/SKILL.md"
    printf '%s\n' "stale" > "$odd_skills/$odd_name/references/stale.md"
    odd_out="$(printf 'y\r\n' | run_with_odd_folders --claude)"
    odd_rc=$?
    if [ "$odd_rc" -eq 0 ]; then pass ".bat: odd folders update exits 0"; else fail ".bat: odd folders update exit $odd_rc: $odd_out"; fi
    for expected in "~ SKILL.md (changed)" "- references\\stale.md (removed, no longer shipped)" \
        "overwrite $HOME_ODD_WIN\\.claude\\skills\\$odd_name? [y/N/q=quit]" "updated."; do
        if grep -qF -- "$expected" <<< "$odd_out"; then
            pass ".bat: odd folders update prints $expected"
        else
            fail ".bat: odd folders update lacks $expected: $odd_out"
        fi
    done
    assert_tree_matches ".bat: odd folders update replaces stale bytes" \
        "$odd_source/family/$odd_name/SKILL.md" "$odd_skills/$odd_name/SKILL.md"

    echo "[.bat] unknown positional skill names exit 2 without writing"
    HOME_BAT_UNKNOWN="$WORK/home_bat_unknown"; mkdir -p "$HOME_BAT_UNKNOWN"
    HOME_BAT_UNKNOWN_WIN="$(cygpath -w "$HOME_BAT_UNKNOWN")"
    for mode in -y -n --check; do
        assert_unknown_skill ".bat ($mode unknown)" "unknown skill: no-such-skill" "$HOME_BAT_UNKNOWN/.claude" \
            env USERPROFILE="$HOME_BAT_UNKNOWN_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
            cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" "$mode" --claude no-such-skill
    done
    assert_unknown_skill ".bat (quoted multi-name)" "unknown skill: demoskill project-lock" "$HOME_BAT_UNKNOWN/.claude" \
        env USERPROFILE="$HOME_BAT_UNKNOWN_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude "demoskill project-lock"
    assert_unknown_skill ".bat (mixed valid and unknown)" "unknown skill: no-such-skill" "$HOME_BAT_UNKNOWN/.claude" \
        env USERPROFILE="$HOME_BAT_UNKNOWN_WIN" SKILLS_SRC_ROOT="$SRC2_WIN" MSYS_NO_PATHCONV=1 \
        cmd.exe /c "$(cygpath -w "$REPO_ROOT/install-skills.bat")" -y --claude demoskill no-such-skill
else
    echo "[.bat] skipped (no cmd.exe on this platform)"
fi

echo
if [ "$FAILED" = 0 ]; then echo "ALL TESTS PASSED"; else echo "TESTS FAILED"; fi
exit "$FAILED"
