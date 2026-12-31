@echo off
setlocal enabledelayedexpansion
rem An ERRORLEVEL environment variable (inherited or set by a caller) shadows
rem CMD's dynamic !errorlevel!, so every exit-status read below would see that
rem fixed value instead of the real code. Clear it inside this setlocal scope.
set "ERRORLEVEL="

rem Install skills from this repo into one or more agent config dirs.
rem Skill source repositories are authoritative; runtime destinations are generated
rem mirrors and must not be edited directly.
rem
rem Each top-level dir here is a skill submodule with a SKILL.md at its root.
rem The installer ships only GIT-TRACKED files (git ls-files), filtered to a
rem top-level allowlist: SKILL.md + scripts\ + references\ + assets\, plus any
rem extra top-level entries listed in the skill's optional .skillpack manifest.
rem Tracked-only shipping means generated junk (e.g. __pycache__) can't leak
rem from source. Each install mirrors a clean staging tree, so files left by
rem older installs are removed -- EXCEPT content created in the DEST by
rem running installed scripts (__pycache__, *.pyc, .pytest_cache), which is
rem preserved and never reported as drift (see ROBO_EXCL below).
rem
rem Usage: install-skills.bat [-y] [-n] [--check] [--agents] [--claude] [--gemini] [--hermes] [--qwen] [--all] [--setup-debuggers] [--hooks] [--prune-hooks] [skill ...]
rem   -y / --yes         overwrite without prompting
rem   -n / --dry-run     show what would change, don't copy
rem   --check            check for drift without prompting or writing (0 clean, 1 drift, 2 argument error)
rem   --agents           install to %%USERPROFILE%%\.agents\skills
rem   --claude           install to %%USERPROFILE%%\.claude\skills
rem   --gemini           install to %%USERPROFILE%%\.gemini\config\skills
rem   --hermes           install to Hermes home (HERMES_HOME, LOCALAPPDATA\hermes, or USERPROFILE\.hermes)
rem   --qwen             install to %%USERPROFILE%%\.qwen\skills
rem   --all              install to all known agent skill dirs
rem   --setup-debuggers  after install, run using-a-debugger's setup-debuggers.py to
rem                      install the debuggers it drives (netcoredbg/cdb/lldb,
rem                      platform-gated, idempotent); honors -n as the script's --dry-run
rem   --hooks            check and offer to register hooks in harness settings
rem   --prune-hooks      prune dangling hook entries pointing to uninstalled skill files
rem   positional args    limit to specific skill names (default: all)
rem
rem With no agent flag, installs only to harness dirs that ALREADY EXIST on this
rem machine (%USERPROFILE%\.agents, \.claude, \.gemini, \.qwen, Hermes). A destination whose
rem parent dir is absent is skipped, so harnesses you don't use get no phantom
rem dir. Pass explicit --agents/--claude/--gemini/--hermes/--qwen/--all to create a missing one.
rem OpenCode shares %USERPROFILE%\.agents\skills natively, so it needs no duplicate mirror.
rem
rem Test seam: set SKILLS_SRC_ROOT to override the source dir scanned.
rem
rem `call` parses its line a second time, which expands a %%NAME%% and doubles a
rem ^^ written out on it. Paths and skill names therefore reach subroutines as the
rem name of a variable, read there as !%%~1!, and reach external commands as
rem %%%%variable%%%%.

set "REPO_ROOT=%~dp0"
if "%REPO_ROOT:~-1%"=="\" set "REPO_ROOT=%REPO_ROOT:~0,-1%"
set "SRC_ROOT=%REPO_ROOT%"
if defined SKILLS_SRC_ROOT set "SRC_ROOT=%SKILLS_SRC_ROOT%"

set "ASSUME_YES=0"
set "DRY_RUN=0"
set "CHECK_MODE=0"
set "DRIFT_FOUND=0"
set "DEFAULT_MODE=0"
set "SETUP_DEBUGGERS=0"
set "HOOKS_MODE=0"
set "PRUNE_HOOKS=0"
set "SELECTED_COUNT=0"
set "DEST_COUNT=0"
set "ABORT=0"
set "FATAL=0"
set "APPLY_FAILED=0"
set "PYTHON_UNSUITABLE=0"

rem Destination content to preserve across installs: generated junk created in
rem the DEST by running installed scripts (Python caches). Excluding these from
rem robocopy means /MIR won't delete them and the /L preview won't list them as
rem *EXTRA. Applies to every robocopy call below. No skill may SHIP a top-level
rem entry with one of these names (it would be skipped on install). Skills now
rem write generated output OUTSIDE the install tree (e.g. cost-estimator uses
rem ~/.claude/cost-estimator/), so reports\ no longer needs preserving here.
set "ROBO_EXCL=/XD __pycache__ .pytest_cache /XF *.pyc *.pyo"

set "AGENTS_SKILLS=%USERPROFILE%\.agents\skills"
set "CLAUDE_SKILLS=%USERPROFILE%\.claude\skills"
set "GEMINI_SKILLS=%USERPROFILE%\.gemini\config\skills"
set "QWEN_SKILLS=%USERPROFILE%\.qwen\skills"
set "DEBUGGER_SKILL_NAME=using-a-debugger"

:parse_args
if "%~1"=="" goto parse_done
if /i "%~1"=="-y"         (set "ASSUME_YES=1" & shift & goto parse_args)
if /i "%~1"=="--yes"      (set "ASSUME_YES=1" & shift & goto parse_args)
if /i "%~1"=="-n"         (set "DRY_RUN=1"    & shift & goto parse_args)
if /i "%~1"=="--dry-run"  (set "DRY_RUN=1"    & shift & goto parse_args)
if /i "%~1"=="--check"    (set "CHECK_MODE=1" & set "DRY_RUN=1" & set "ASSUME_YES=1" & shift & goto parse_args)
if /i "%~1"=="--agents"   (call :add_dest agents AGENTS_SKILLS & shift & goto parse_args)
if /i "%~1"=="--claude"   (call :add_dest claude CLAUDE_SKILLS & shift & goto parse_args)
if /i "%~1"=="--gemini"   (call :add_dest gemini GEMINI_SKILLS & shift & goto parse_args)
if /i "%~1"=="--hermes"   (call :set_hermes_home & call :add_dest hermes HERMES_SKILLS & shift & goto parse_args)
if /i "%~1"=="--qwen"     (call :add_dest qwen QWEN_SKILLS & shift & goto parse_args)
if /i "%~1"=="--all"      (call :add_all_dests & shift & goto parse_args)
if /i "%~1"=="--setup-debuggers" (set "SETUP_DEBUGGERS=1" & shift & goto parse_args)
if /i "%~1"=="--hooks"        (set "HOOKS_MODE=1" & shift & goto parse_args)
if /i "%~1"=="--prune-hooks"  (set "PRUNE_HOOKS=1" & shift & goto parse_args)
if /i "%~1"=="-h"         goto usage
if /i "%~1"=="--help"     goto usage
set "arg=%~1"
if "!arg:~0,1!"=="-" (
    echo unknown flag: %~1 1>&2
    exit /b 2
)
set /a SELECTED_COUNT+=1
set "SELECTED_!SELECTED_COUNT!=!arg!"
shift
goto parse_args

:parse_done
set "SKILL_COUNT=0"
set "USING_A_DEBUGGER_SOURCE="
call :discover_skills
call :validate_selected
if errorlevel 2 (
    endlocal
    exit /b 2
)

if "%DEST_COUNT%"=="0" (
    set "DEFAULT_MODE=1"
    call :add_all_dests
)
if "!DEFAULT_MODE!"=="1" if "!DEST_COUNT!"=="0" (
    echo No existing skill destinations on this machine. Pass --agents/--claude/--gemini/--hermes/--qwen or --all to bootstrap one.
    endlocal
    exit /b 0
)

set "BASELINE= SKILL.md scripts references assets "

set "FOUND=0"
call :require_python
if "!PYTHON_UNSUITABLE!"=="1" (
    endlocal
    exit /b 1
)
for /l %%I in (1,1,!SKILL_COUNT!) do (
    if "!ABORT!"=="1" if not "!FATAL!"=="1" exit /b 0
    call :maybe_install SKILL_NAME_%%I SKILL_PATH_%%I
    set /a FOUND+=1
)

if "!FOUND!"=="0" (
    echo warning: no installable skills found under %SRC_ROOT%. 1>&2
    echo          are you sure SKILL.md files are present under this tree? 1>&2
    endlocal
    exit /b 1
)

if "!ABORT!"=="1" (
    echo.
    echo aborted by user ^(q^); remaining skills skipped.
)

if "!SETUP_DEBUGGERS!"=="1" if "!CHECK_MODE!"=="0" if not "!ABORT!"=="1" if not "!FATAL!"=="1" if not "!APPLY_FAILED!"=="1" call :setup_debuggers
if "!HOOKS_MODE!"=="1" if not "!ABORT!"=="1" if not "!FATAL!"=="1" if not "!APPLY_FAILED!"=="1" call :manage_hooks
if "!PRUNE_HOOKS!"=="1" if not "!ABORT!"=="1" if not "!FATAL!"=="1" if not "!APPLY_FAILED!"=="1" call :manage_hooks

if "!FATAL!"=="1" (
    endlocal
    exit /b 1
)
if "!APPLY_FAILED!"=="1" (
    echo.
    echo one or more skills failed to install; see the errors above. 1>&2
    endlocal
    exit /b 1
)
if "!CHECK_MODE!"=="1" if "!DRIFT_FOUND!"=="1" (
    endlocal
    exit /b 1
)
endlocal
exit /b 0

:require_python
rem Find Python before any skill is copied, so a run that cannot finish its
rem requested steps installs nothing. The conditions match the steps that run
rem setup-debuggers.py and manage_hooks.py after the copy.
set "setup_script="
if defined USING_A_DEBUGGER_SOURCE set "setup_script=!USING_A_DEBUGGER_SOURCE!\scripts\setup-debuggers.py"
set "hooks_script=%REPO_ROOT%\scripts\manage_hooks.py"
if not exist "!hooks_script!" set "hooks_script=%SRC_ROOT%\scripts\manage_hooks.py"
if "!SETUP_DEBUGGERS!"=="1" if "!CHECK_MODE!"=="0" if exist "!setup_script!" (
    call :is_selected DEBUGGER_SKILL_NAME
    if not errorlevel 1 call :find_python --setup-debuggers
)
set "HOOKS_REQUESTED=0"
if "!HOOKS_MODE!"=="1" set "HOOKS_REQUESTED=1"
if "!PRUNE_HOOKS!"=="1" set "HOOKS_REQUESTED=1"
if "!HOOKS_REQUESTED!"=="1" if exist "!hooks_script!" call :find_python --hooks
exit /b 0

:setup_debuggers
rem Install the debuggers using-a-debugger drives. Deps are machine-global, so
rem this runs once from the source tree regardless of destination count. Opt-in
rem via --setup-debuggers so a routine skill copy never triggers an install.
call :is_selected DEBUGGER_SKILL_NAME
if errorlevel 1 (
    echo.
    echo --setup-debuggers: skipped ^(using-a-debugger not in the selected skills^)
    exit /b 0
)
if not exist "!setup_script!" (
    echo.
    echo --setup-debuggers: skipped ^(!setup_script! not found^) 1>&2
    exit /b 0
)
echo.
echo running debugger dependency setup ^(!setup_script!^)
rem PYBIN is python or py and stays unquoted: a batch shim found on PATH by a
rem quoted name takes the current directory for %%~dp0. The script path is named
rem as %%%%variable%%%% so that `call`, which parses its line a second time, does
rem not expand a %% or double a ^^ inside the path.
if "!DRY_RUN!"=="1" (
    call !PYBIN! "%%setup_script%%" --dry-run || call :debugger_setup_failed
) else (
    call !PYBIN! "%%setup_script%%" || call :debugger_setup_failed
)
exit /b 0

:debugger_setup_failed
echo debugger dependency setup failed. 1>&2
set "APPLY_FAILED=1"
exit /b 0

:manage_hooks
if not exist "!hooks_script!" (
    echo.
    echo --hooks: skipped ^(!hooks_script! not found^) 1>&2
    exit /b 0
)
echo.
set "HOOK_ARGS="
if "!ASSUME_YES!"=="1" set "HOOK_ARGS=!HOOK_ARGS! -y"
if "!DRY_RUN!"=="1" set "HOOK_ARGS=!HOOK_ARGS! -n"
if "!CHECK_MODE!"=="1" set "HOOK_ARGS=!HOOK_ARGS! --check"
if "!PRUNE_HOOKS!"=="1" set "HOOK_ARGS=!HOOK_ARGS! --prune"
for /l %%I in (1,1,%DEST_COUNT%) do (
    if /i "!DEST_%%I_NAME!"=="claude" set "HOOK_ARGS=!HOOK_ARGS! --claude"
    if /i "!DEST_%%I_NAME!"=="gemini" set "HOOK_ARGS=!HOOK_ARGS! --gemini"
    if /i "!DEST_%%I_NAME!"=="hermes" set "HOOK_ARGS=!HOOK_ARGS! --hermes"
    if /i "!DEST_%%I_NAME!"=="agents" set "HOOK_ARGS=!HOOK_ARGS! --agents"
)
for /l %%I in (1,1,!SELECTED_COUNT!) do set "HOOK_ARGS=!HOOK_ARGS! "!SELECTED_%%I!""
call !PYBIN! "%%hooks_script%%" %%HOOK_ARGS%%
if errorlevel 1 (
    if "!CHECK_MODE!"=="1" (
        set "DRIFT_FOUND=1"
    ) else (
        set "APPLY_FAILED=1"
    )
)
exit /b 0

:find_python
rem Set PYBIN to the first of python and py on PATH that is Python 3.9 or newer.
rem Otherwise say what was tried, labelled with the calling flag (%~1), and
rem record the failure.
set "PYBIN="
set "PY_TRIED="
set "PY_PROBLEM=no python/py is on PATH"
call :probe_python python
if not defined PYBIN call :probe_python py
if defined PYBIN exit /b 0
echo.
echo %~1: Python 3.9 or newer is required, but !PY_PROBLEM!; install it from python.org and re-run. 1>&2
set "PYTHON_UNSUITABLE=1"
exit /b 1

:probe_python
where %~1 >nul 2>nul || exit /b 0
call %~1 -c "import sys; raise SystemExit(sys.version_info < (3, 9))" >nul 2>nul && (
    set "PYBIN=%~1"
    exit /b 0
)
if defined PY_TRIED (
    set "PY_PROBLEM=!PY_TRIED! and %~1 are older or do not run"
) else (
    set "PY_TRIED=%~1"
    set "PY_PROBLEM=%~1 is older or does not run"
)
exit /b 0

:discover_skills
rem Discover one-level and one-level-deep skill directories that contain SKILL.md.
set "SKILL_COUNT=0"
for /d %%D in ("%SRC_ROOT%\*") do (
    set "top_name=%%~nxD"
    set "top_src=%%~fD"
    if not "!ABORT!"=="1" if not "!FATAL!"=="1" (
        if exist "!top_src!\SKILL.md" (
            call :add_discovered_skill top_name top_src
        ) else (
            for /d %%C in ("%%~fD\*") do (
                if not "!ABORT!"=="1" if not "!FATAL!"=="1" (
                    if exist "%%~fC\SKILL.md" (
                        set "child_name=%%~nxC"
                        set "child_src=%%~fC"
                        call :add_discovered_skill child_name child_src
                    )
                )
            )
        )
    )
)
exit /b 0

:add_discovered_skill
set "added_name=!%~1!"
set "added_source=!%~2!"
for /l %%I in (1,1,!SKILL_COUNT!) do (
    if /i "!SKILL_NAME_%%I!"=="!added_name!" exit /b 0
)
set /a SKILL_COUNT+=1
set "SKILL_NAME_!SKILL_COUNT!=!added_name!"
set "SKILL_PATH_!SKILL_COUNT!=!added_source!"
if /i "!added_name!"=="using-a-debugger" set "USING_A_DEBUGGER_SOURCE=!added_source!"
exit /b 0

:add_dest
rem %~1 = agent name; %~2 = name of the variable holding its skills dir
set "added_destination=!%~2!"
for /l %%I in (1,1,%DEST_COUNT%) do (
    if /i "!DEST_%%I_NAME!"=="%~1" if /i "!DEST_%%I_PATH!"=="!added_destination!" exit /b 0
)
set /a DEST_COUNT+=1
set "DEST_%DEST_COUNT%_NAME=%~1"
set "DEST_%DEST_COUNT%_PATH=!added_destination!"
exit /b 0

:add_all_dests
call :maybe_add_one agents AGENTS_SKILLS
call :maybe_add_one claude CLAUDE_SKILLS
call :maybe_add_one gemini GEMINI_SKILLS
call :set_hermes_home
call :maybe_add_one hermes HERMES_SKILLS
call :maybe_add_one qwen QWEN_SKILLS
exit /b 0

:set_hermes_home
if defined HERMES_HOME (
    set "HERMES_SKILLS=%HERMES_HOME%\skills"
) else if defined LOCALAPPDATA (
    set "HERMES_SKILLS=%LOCALAPPDATA%\hermes\skills"
) else (
    set "HERMES_SKILLS=%USERPROFILE%\.hermes\skills"
)
exit /b 0

:maybe_add_one
rem In default mode (no explicit flag), skip a destination whose parent harness
rem dir (e.g. %USERPROFILE%\.gemini) is absent, so unused harnesses get no
rem phantom skills dir. Explicit flags reach :add_dest directly and create.
if "!DEFAULT_MODE!"=="1" (
    call :parent_dir %~2 _PARENT
    if not exist "!_PARENT!\" (
        echo skip %~1 ^(harness dir !_PARENT! not present; pass --%~1 or --all to create^)
        exit /b 0
    )
)
call :add_dest %~1 %~2
exit /b 0

:parent_dir
rem %~1 = name of the variable holding a full path; sets the variable named by
rem %~2 to its parent dir (no trailing slash)
for %%P in ("!%~1!") do set "_pd=%%~dpP"
if "!_pd:~-1!"=="\" set "_pd=!_pd:~0,-1!"
set "%~2=!_pd!"
exit /b 0

:maybe_install
rem %~1 and %~2 = names of the variables holding the skill's name and source dir
set "install_name=!%~1!"
set "install_source=!%~2!"
call :is_selected install_name
if errorlevel 1 exit /b 0
for /l %%I in (1,1,%DEST_COUNT%) do (
    if not "!ABORT!"=="1" if not "!FATAL!"=="1" call :install_skill install_name install_source DEST_%%I_NAME DEST_%%I_PATH
)
exit /b 0

:validate_selected
if "!SELECTED_COUNT!"=="0" exit /b 0
set "UNKNOWN_SKILL=0"
for /l %%S in (1,1,!SELECTED_COUNT!) do (
    set "matched=0"
    for /l %%I in (1,1,!SKILL_COUNT!) do (
        if /i "!SKILL_NAME_%%I!"=="!SELECTED_%%S!" set "matched=1"
    )
    if "!matched!"=="0" (
        echo unknown skill: !SELECTED_%%S! 1>&2
        set "UNKNOWN_SKILL=1"
    )
)
if "!UNKNOWN_SKILL!"=="1" exit /b 2
exit /b 0

:is_selected
rem %~1 = name of the variable holding the skill name
if "!SELECTED_COUNT!"=="0" exit /b 0
for /l %%S in (1,1,!SELECTED_COUNT!) do (
    if /i "!SELECTED_%%S!"=="!%~1!" exit /b 0
)
exit /b 1

:install_skill
set "n=!%~1!"
set "src=!%~2!"
set "agent=!%~3!"
set "dest_root=!%~4!"

if not exist "!src!\SKILL.md" (
    echo skip !n! ^(no SKILL.md^)
    exit /b 0
)

set "dest=!dest_root!\!n!"
set "staging=%TEMP%\skillinst-!agent!-!n!-%RANDOM%%RANDOM%"
if exist "!staging!" rmdir /s /q "!staging!"
mkdir "!staging!"
call :build_staging src staging
if errorlevel 1 (
    echo staging failed for !n! ^(!agent!^); destination was not changed. 1>&2
    if exist "!staging!" rmdir /s /q "!staging!"
    set "FATAL=1"
    exit /b 1
)

if not exist "!dest!" (
    echo install !n! -^> !dest! ^(!agent!^)
    if "!CHECK_MODE!"=="1" set "DRIFT_FOUND=1"
    if "!DRY_RUN!"=="1" ( rmdir /s /q "!staging!" & exit /b 0 )
    if not exist "!dest_root!" mkdir "!dest_root!"
    robocopy "!staging!" "!dest!" /MIR !ROBO_EXCL! /NJH /NJS /NDL /NP /NS /NC /NFL >nul
    set "rc=!errorlevel!"
    rmdir /s /q "!staging!"
    if !rc! geq 8 (
        echo   FAILED to install !n! at !dest! ^(robocopy exit !rc!^) 1>&2
        set "APPLY_FAILED=1"
        exit /b 1
    )
    exit /b 0
)

set "tmpout=%TEMP%\install-skills-!agent!-!n!.txt"
set "preview=%TEMP%\install-skills-preview-!agent!-!n!.txt"
rem Include every source-side metadata class; :fmt_line decides by byte content.
robocopy "!staging!" "!dest!" /MIR /L !ROBO_EXCL! /IS /IT /IM /NJH /NJS /NDL /NP /NS /FP > "!tmpout!"
set "rc=!errorlevel!"

if !rc! geq 8 (
    echo robocopy /L failed for !n! ^(!agent!, exit !rc!^) 1>&2
    del "!tmpout!" 2>nul
    del "!preview!" 2>nul
    rmdir /s /q "!staging!"
    set "FATAL=1"
    exit /b 0
)

set "COMPARE_FOUND=0"
set "COMPARE_FAILED=0"
set /a "ROBO_EXTRA=rc & 2"
del "!preview!" 2>nul
for /f "usebackq delims=" %%L in ("!tmpout!") do (
    set "raw_line=%%L"
    call :fmt_line staging dest raw_line >> "!preview!"
)
del "!tmpout!" 2>nul
if not "!ROBO_EXTRA!"=="0" set "COMPARE_FOUND=1"

if "!COMPARE_FAILED!"=="1" (
    echo could not compare !n! at !dest! 1>&2
    del "!preview!" 2>nul
    rmdir /s /q "!staging!"
    set "FATAL=1"
    exit /b 0
)

if "!COMPARE_FOUND!"=="0" (
    echo unchanged !n! ^(!agent!^)
    del "!preview!" 2>nul
    rmdir /s /q "!staging!"
    exit /b 0
)

echo.
echo update !n! -^> !dest! ^(!agent!^)
if exist "!preview!" type "!preview!"
del "!preview!" 2>nul

if "!CHECK_MODE!"=="1" set "DRIFT_FOUND=1"

if "!DRY_RUN!"=="1" (
    echo   ^(dry-run; not applying^)
    rmdir /s /q "!staging!"
    exit /b 0
)

set "confirm_question=overwrite !dest!?"
call :confirm confirm_question
if errorlevel 1 (
    echo   skipped.
    rmdir /s /q "!staging!"
    exit /b 0
)
if not exist "!dest_root!" mkdir "!dest_root!"
robocopy "!staging!" "!dest!" /MIR !ROBO_EXCL! /IS /IT /IM /NJH /NJS /NDL /NP /NS /NC /NFL >nul
set "rc=!errorlevel!"
rmdir /s /q "!staging!"
if !rc! geq 8 (
    echo   FAILED to update !n! at !dest! - it may be partially written ^(robocopy exit !rc!^) 1>&2
    set "APPLY_FAILED=1"
    exit /b 1
)
echo   updated.
exit /b 0

:fmt_line
rem %1, %2, %3 = names of the variables holding the staging dir, the dest dir
rem and one raw robocopy /L line. Emit a
rem git-status-style line (+ new / ~ changed / - removed) with the absolute
rem prefix stripped to a skill-relative path. Robocopy /FP prints the staging
rem (TEMP) path for source-side classes and the dest path for *EXTRA File
rem (dest-only -> would be removed by /MIR). Stripping the prefix keeps the
rem TEMP staging dir out of the user-facing preview.
rem Robocopy classifies files by metadata, so verify source-side candidates by
rem byte-exact content before reporting them, matching the shell installer.
set "_st=!%~1!"
set "_de=!%~2!"
set "_ln=!%~3!"
set "_rel="
set "_sym="
set "_note="
set "_after=!_ln:*%_st%\=!"
if not "!_after!"=="!_ln!" (
    set "_rel=!_after!"
    if not exist "!_de!\!_rel!" (
        set "_sym=+"
        set "_note=new"
    ) else (
        rem The installer mirrors bytes, so the comparison must be byte-exact.
        rem core.autocrlf=true (the Git for Windows default) makes git diff
        rem normalize line endings and report a CRLF-vs-LF destination as
        rem identical, so drift would never be re-synced. Pin it off here.
        rem `call` because git may resolve to a git.cmd shim, and a batch file
        rem invoking another batch file without `call` transfers control away
        rem and never returns - this script would exit mid-run.
        set "_staged_file=!_st!\!_rel!"
        set "_dest_file=!_de!\!_rel!"
        call git -c core.autocrlf=false diff --no-index --quiet --no-ext-diff --no-textconv -- "%%_staged_file%%" "%%_dest_file%%" >nul 2>nul
        set "_compare_rc=!errorlevel!"
        if "!_compare_rc!"=="0" exit /b 0
        if not "!_compare_rc!"=="1" (
            set "COMPARE_FAILED=1"
            exit /b 0
        )
        set "_sym=~"
        set "_note=changed"
    )
) else (
    set "_after=!_ln:*%_de%\=!"
    if not "!_after!"=="!_ln!" (set "_rel=!_after!" & set "_sym=-" & set "_note=removed, no longer shipped")
)
if defined _rel (
    set "COMPARE_FOUND=1"
    echo   !_sym! !_rel! ^(!_note!^)
)
exit /b 0

:build_staging
set "bs_src=!%~1!"
set "bs_staging=!%~2!"
set "bs_listing=!bs_staging!\.tracked-files.txt"
rem include set = baseline + .skillpack extras (space-delimited, trimmed)
set "INCLSET=%BASELINE%"
if exist "!bs_src!\.skillpack" (
    for /f "usebackq eol=# tokens=* delims=" %%E in ("!bs_src!\.skillpack") do (
        set "e=%%E"
        set "e=!e: =!"
        if "!e:~-1!"=="/" set "e=!e:~0,-1!"
        if not "!e!"=="" set "INCLSET=!INCLSET!!e! "
    )
)
rem Capture enumeration first: for /f does not expose the command's exit code.
rem `call` guards the same git.cmd-shim control transfer described above; without
rem it a shim would end this script before the exit-code check below ever runs.
call git -C "%%bs_src%%" ls-files > "!bs_listing!"
set "bs_rc=!errorlevel!"
if not "!bs_rc!"=="0" (
    echo git ls-files failed for !bs_src! ^(exit !bs_rc!^) 1>&2
    del "!bs_listing!" 2>nul
    rmdir /s /q "!bs_staging!"
    exit /b 1
)
rem copy each tracked file whose top-level component is in the include set
for /f "usebackq delims=" %%F in ("!bs_listing!") do (
    set "rel=%%F"
    for /f "tokens=1 delims=/" %%T in ("%%F") do set "top=%%T"
    set "hit="
    for %%I in (!INCLSET!) do if /i "%%I"=="!top!" set "hit=1"
    if defined hit (
        set "relwin=!rel:/=\!"
        if exist "!bs_src!\!relwin!" (
            for %%P in ("!bs_staging!\!relwin!") do if not exist "%%~dpP" mkdir "%%~dpP"
            copy /y "!bs_src!\!relwin!" "!bs_staging!\!relwin!" >nul
        )
    )
)
del "!bs_listing!" 2>nul
exit /b 0

:confirm
if "!ASSUME_YES!"=="1" exit /b 0
set "reply=__NOPROMPT__"
set /p "reply=!%~1! [y/N/q=quit] "
if "!reply!"=="__NOPROMPT__" (
    echo   ^(no tty; skipping. re-run with -y to overwrite.^) 1>&2
    exit /b 1
)
if /i "!reply!"=="q" (set "ABORT=1" & exit /b 1)
if /i "!reply!"=="y" exit /b 0
exit /b 1

:usage
echo Install skills from this repo into one or more agent config dirs.
echo.
echo Usage: install-skills.bat [-y] [-n] [--check] [--agents] [--claude] [--gemini] [--hermes] [--qwen] [--all] [--setup-debuggers] [--hooks] [--prune-hooks] [skill ...]
echo   -y / --yes         overwrite without prompting
echo   -n / --dry-run     show what would change, don't copy
echo   --check            check for drift without prompting or writing ^(0 clean, 1 drift, 2 argument error^)
echo   --agents           install to %%USERPROFILE%%\.agents\skills
echo   --claude           install to %%USERPROFILE%%\.claude\skills
echo   --gemini           install to %%USERPROFILE%%\.gemini\config\skills
echo   --hermes           install to Hermes home ^(HERMES_HOME, LOCALAPPDATA\hermes, or USERPROFILE\.hermes^)
echo   --qwen             install to %%USERPROFILE%%\.qwen\skills
echo   --all              install to all known agent skill dirs
echo   --setup-debuggers  after install, run using-a-debugger's setup-debuggers.py
echo   --hooks            check and offer to register hooks in harness settings
echo   --prune-hooks      prune dangling hook entries pointing to uninstalled skill files
echo   positional args    limit to specific skill names ^(default: all^)
exit /b 0
