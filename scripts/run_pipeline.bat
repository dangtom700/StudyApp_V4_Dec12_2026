@echo off
rem ===========================================================================
rem  StudyApp V4 pipeline: runs the stages below in order, each only if it is
rem  switched on. Every stage is incremental (it skips work whose inputs have
rem  not changed), so a full run on an unchanged library takes a few minutes.
rem
rem  Retracted papers are kept out first: `add` starts by removing retracted
rem  documents from the library and deleting retracted new downloads, so every
rem  later stage of the run sees the library without them (seconds; Crossref
rem  is asked only about DOIs it wasn't asked before). A run without the
rem  articles and books stages skips that check: `studyapp retracted` runs it alone.
rem
rem  Typical costs when there IS work: new articles change the keywords, so
rem  vocab rebuilds, profiles follow (~3 min), tag retags the library
rem  (~21 min) and define rescans every page (~25 min). New books alone: the
rem  same without vocab. define runs after tag and fts: nothing but the
rem  concept pages (export) needs it, so `-define` gives a quicker run whose
rem  definitions catch up on a later one.
rem
rem  Usage (run from anywhere; see --help for everything):
rem    scripts\run_pipeline.bat                       stages switched on below
rem    scripts\run_pipeline.bat -books +evalbooks     toggle stages for this run
rem    scripts\run_pipeline.bat -all +fts +export     only these stages
rem    scripts\run_pipeline.bat --force define        redo one stage from scratch
rem    scripts\run_pipeline.bat --dry-run             what `add` would do; change nothing
rem
rem  Do not run it while another writing stage (ingest, define, tag...) runs.
rem ===========================================================================
setlocal EnableExtensions EnableDelayedExpansion
rem The repo root, before `shift` moves %0 away from the script.
set "REPO=%~dp0.."

rem ---- stage defaults: 1 = run, 0 = skip -------------------------------------
set "RUN_ARTICLES=1"   & rem add articles: retractions (library and new downloads), then dedupe, compress, hash, ingest, enrich, vectors for ..\articles
set "RUN_BOOKS=1"      & rem add books: the same for ..\books (skipped with a warning if the book drive is missing)
set "RUN_VOCAB=1"      & rem M1 concepts from article keywords
set "RUN_PROFILES=1"   & rem M2 concept profiles + Wikipedia concepts (~3 min; what tag needs)
set "RUN_TAG=1"        & rem M3 concept tags per chunk and document
set "RUN_RELATED=1"    & rem M4 recommendation candidates per document, stored (~5 min when inputs changed)
set "RUN_FTS=1"        & rem M4 full-text search index
set "RUN_DEFINE=1"     & rem M2 mined definitions + Wikipedia leads (~25 min when the profiles changed)
set "RUN_EXPORT=1"     & rem M4 Obsidian vault
set "RUN_PROMPTS=1"    & rem reading lists for the prompts in the vault (notes\prompts\prompts), ~2 min
set "RUN_CROSSREF=1"   & rem look up the papers you cite but lack on Crossref, and which were retracted (cached; asks only new DOIs), then learn the DOIs of those you downloaded (offline too)
set "RUN_REPORTS=1"    & rem report notes in the vault (notes\reports): coverage, acquisitions (retracted papers left out), trends, reading queue
set "RUN_EVALBOOKS=0"  & rem fuel-cell book check (a few seconds)
set "RUN_EVAL=0"       & rem article hold-out P@5 / R@10 (minutes)
set "RUN_REVIEW=1"     & rem print the review queue of doubtful tags
set "RUN_STATS=1"      & rem corpus counts at the end

rem ---- options ---------------------------------------------------------------
set "ENV=StudyAppV4"   & rem conda environment
set "JOBS=10"          & rem worker processes for add, define, tag, eval (12 logical cores here)
set "OFFLINE=0"        & rem 1: define asks Wikipedia nothing (cached pages still used), crossref and add's retraction check ask Crossref nothing
set "EXPORT_OUT="      & rem empty: <STUDYAPP_ROOT>\notes
set "EXPORT_ARTICLES=1"& rem 0: export books and concepts only
set "EXPORT_RELATED=25" & rem N recommended documents per note (read from the related stage: seconds)
set "EXPORT_PRUNE=1"   & rem 1: delete notes no longer generated that you did not write in
set "DRY_RUN=0"
set "KEEP_GOING=0"     & rem 1: carry on after a failed stage
set "LOG=1"            & rem 1: write stage output to logs\pipeline_<time>.log instead of the screen

set "STAGES=articles books vocab profiles tag related fts define export prompts crossref reports evalbooks eval review stats"
for %%S in (%STAGES%) do set "FORCE_%%S=0"

rem ---- arguments -------------------------------------------------------------
:parse
if "%~1"=="" goto :parsed
set "ARG=%~1"
if /i "!ARG!"=="--help" goto :usage
if /i "!ARG!"=="-h" goto :usage
if "!ARG!"=="/?" goto :usage
if /i "!ARG!"=="--dry-run"    ( set "DRY_RUN=1"       & shift & goto :parse )
if /i "!ARG!"=="--offline"    ( set "OFFLINE=1"       & shift & goto :parse )
if /i "!ARG!"=="--prune"      ( set "EXPORT_PRUNE=1"  & shift & goto :parse )
if /i "!ARG!"=="--no-articles" ( set "EXPORT_ARTICLES=0" & shift & goto :parse )
if /i "!ARG!"=="--keep-going" ( set "KEEP_GOING=1"    & shift & goto :parse )
if /i "!ARG!"=="--log"        ( set "LOG=1"           & shift & goto :parse )
if /i "!ARG!"=="--jobs"       ( call :need_value "%~1" "%~2"
                                if errorlevel 1 goto :bad_args
                                set "JOBS=%~2"        & shift & shift & goto :parse )
if /i "!ARG!"=="--env"        ( call :need_value "%~1" "%~2"
                                if errorlevel 1 goto :bad_args
                                set "ENV=%~2"         & shift & shift & goto :parse )
if /i "!ARG!"=="--out"        ( call :need_value "%~1" "%~2"
                                if errorlevel 1 goto :bad_args
                                set "EXPORT_OUT=%~2"  & shift & shift & goto :parse )
if /i "!ARG!"=="--related"    ( call :need_value "%~1" "%~2"
                                if errorlevel 1 goto :bad_args
                                set "EXPORT_RELATED=%~2" & shift & shift & goto :parse )
if /i "!ARG!"=="--force" (
    call :need_value "%~1" "%~2"
    if errorlevel 1 goto :bad_args
    call :set_stage "%~2" 1 FORCE
    if errorlevel 1 goto :bad_args
    call :set_stage "%~2" 1 RUN
    shift & shift & goto :parse
)
if "!ARG:~0,2!"=="--" ( echo unknown option "!ARG!" - see --help & exit /b 2 )
if "!ARG:~0,1!"=="+" (
    call :set_stage "!ARG:~1!" 1 RUN
    if errorlevel 1 goto :bad_args
    shift & goto :parse
)
if "!ARG:~0,1!"=="-" (
    call :set_stage "!ARG:~1!" 0 RUN
    if errorlevel 1 goto :bad_args
    shift & goto :parse
)
echo unknown argument "!ARG!" - see --help
exit /b 2

:no_conda
echo conda not found - open an Anaconda prompt or add conda to PATH
exit /b 1

:bad_args
rem A top-level `exit /b` after a `call`: inside the calling block, cmd /c would report exit code 0.
exit /b 2

:parsed
rem ---- environment -------------------------------------------------------------
cd /d "%REPO%" || exit /b 1
if not exist "studyapp\cli.py" ( echo run_pipeline.bat must sit in the repo's scripts folder & exit /b 1 )

rem Called unquoted when on PATH: a quoted "conda" resolves to Library\bin\conda.bat, which fails.
set "CONDA=conda"
where conda >nul 2>&1
if errorlevel 1 (
    set "CONDA="
    for %%C in ("%USERPROFILE%\miniconda3" "%USERPROFILE%\anaconda3" "%ProgramData%\miniconda3") do (
        if exist "%%~C\condabin\conda.bat" set CONDA="%%~C\condabin\conda.bat"
    )
)
if not defined CONDA goto :no_conda

rem The book drive: BOOK_ARCHIVE_DIR in .env, else D:\ (studyapp's default).
set "ARCHIVE=D:\"
if exist ".env" (
    for /f "usebackq eol=# tokens=1,* delims==" %%A in (".env") do (
        if /i "%%~A"=="BOOK_ARCHIVE_DIR" set "ARCHIVE=%%~B"
    )
)
if "!ARCHIVE:~-1!"=="\" set "ARCHIVE=!ARCHIVE:~0,-1!"
if "!ARCHIVE:~-1!"=="/" set "ARCHIVE=!ARCHIVE:~0,-1!"

set "LOGFILE="
if "%LOG%"=="1" (
    if not exist logs mkdir logs
    for /f %%T in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "LOGFILE=%CD%\logs\pipeline_%%T.log"
    echo writing stage output to !LOGFILE!
)

set "PLAN="
for %%S in (%STAGES%) do if "!RUN_%%S!"=="1" set "PLAN=!PLAN! %%S"
if "%DRY_RUN%"=="1" set "PLAN= (dry run) add only"
if not defined PLAN ( echo every stage is switched off - nothing to do & exit /b 0 )
echo StudyApp pipeline:!PLAN!
echo started %date% %time:~0,8%

rem ---- run -----------------------------------------------------------------------
set "FAILED_STAGES="
set "DONE_STAGES="
for %%S in (%STAGES%) do (
    if "!RUN_%%S!"=="1" (
        set "SKIP=0"
        if "%DRY_RUN%"=="1" if /i not "%%S"=="articles" if /i not "%%S"=="books" set "SKIP=1"
        if "!SKIP!"=="0" (
            call :stage_%%S
            if errorlevel 1 (
                set "FAILED_STAGES=!FAILED_STAGES! %%S"
                if not "%KEEP_GOING%"=="1" goto :summary
            ) else (
                set "DONE_STAGES=!DONE_STAGES! %%S"
            )
        )
    )
)

:summary
echo.
echo finished %date% %time:~0,8%
if defined DONE_STAGES echo   done:  !DONE_STAGES!
if defined FAILED_STAGES goto :failed
exit /b 0

:failed
echo   FAILED:!FAILED_STAGES!
if not "%KEEP_GOING%"=="1" echo   later stages were not run; fix the failure and rerun - finished work is not redone
if defined LOGFILE echo   log: !LOGFILE!
exit /b 1

rem ---- stages ----------------------------------------------------------------------
:stage_articles
set "CMD=add articles --jobs %JOBS%"
if "%DRY_RUN%"=="1" set "CMD=!CMD! --dry-run"
if "%OFFLINE%"=="1" set "CMD=!CMD! --offline"
call :run "add articles"
exit /b !errorlevel!

:stage_books
if not exist "!ARCHIVE!\" (
    echo.
    echo [warning] book drive %ARCHIVE% not found - skipping "add books". Connect it and rerun with -all +books
    exit /b 0
)
set "CMD=add books --jobs %JOBS%"
if "%DRY_RUN%"=="1" set "CMD=!CMD! --dry-run"
if "%OFFLINE%"=="1" set "CMD=!CMD! --offline"
call :run "add books"
exit /b !errorlevel!

:stage_vocab
set "CMD=vocab"
if "%FORCE_VOCAB%"=="1" set "CMD=!CMD! --force"
call :run "M1 vocabulary"
exit /b !errorlevel!

:stage_profiles
set "CMD=profiles"
if "%FORCE_PROFILES%"=="1" set "CMD=!CMD! --force"
call :run "M2 concept profiles"
exit /b !errorlevel!

:stage_define
set "CMD=define --jobs %JOBS%"
if "%OFFLINE%"=="1" set "CMD=!CMD! --offline"
if "%FORCE_DEFINE%"=="1" set "CMD=!CMD! --force"
call :run "M2 definitions"
exit /b !errorlevel!

:stage_tag
set "CMD=tag --jobs %JOBS%"
if "%FORCE_TAG%"=="1" set "CMD=!CMD! --force"
call :run "M3 tagging"
exit /b !errorlevel!

:stage_related
set "CMD=related"
if "%FORCE_RELATED%"=="1" set "CMD=!CMD! --force"
call :run "M4 related documents"
exit /b !errorlevel!

:stage_fts
set "CMD=fts"
if "%FORCE_FTS%"=="1" set "CMD=!CMD! --force"
call :run "M4 search index"
exit /b !errorlevel!

:stage_prompts
set "CMD=prompts"
if defined EXPORT_OUT set "CMD=!CMD! --vault "%EXPORT_OUT%""
call :run "reading lists"
exit /b !errorlevel!

:stage_crossref
set "CMD=crossref"
if "%OFFLINE%"=="1" set "CMD=!CMD! --offline"
if "%FORCE_CROSSREF%"=="1" set "CMD=!CMD! --force"
call :run "Crossref records of missing papers"
exit /b !errorlevel!

:stage_reports
set "CMD=reports"
if defined EXPORT_OUT set "CMD=!CMD! --vault "%EXPORT_OUT%""
call :run "report notes"
exit /b !errorlevel!

:stage_export
set "CMD=export"
if defined EXPORT_OUT set "CMD=!CMD! --out "%EXPORT_OUT%""
if "%EXPORT_ARTICLES%"=="0" set "CMD=!CMD! --no-articles"
if not "%EXPORT_RELATED%"=="0" set "CMD=!CMD! --related %EXPORT_RELATED%"
if "%EXPORT_PRUNE%"=="1" set "CMD=!CMD! --prune"
call :run "M4 Obsidian export"
exit /b !errorlevel!

:stage_evalbooks
set "CMD=eval --books"
call :run "fuel-cell book check"
exit /b !errorlevel!

:stage_eval
set "CMD=eval --jobs %JOBS%"
call :run "article hold-out"
exit /b !errorlevel!

:stage_review
set "CMD=review --top 30"
call :run "review queue"
exit /b !errorlevel!

:stage_stats
set "CMD=stats"
call :run "corpus counts"
exit /b !errorlevel!

rem ---- helpers ------------------------------------------------------------------------
:run
echo.
echo [!time:~0,8!] === %~1: studyapp !CMD!
if defined LOGFILE (
    >>"!LOGFILE!" echo [%date% !time:~0,8!] studyapp !CMD!
    call !CONDA! run -n %ENV% --no-capture-output studyapp !CMD! >>"!LOGFILE!" 2>&1
) else (
    call !CONDA! run -n %ENV% --no-capture-output studyapp !CMD!
)
set "RC=!errorlevel!"
if not "!RC!"=="0" (
    echo [!time:~0,8!] FAILED: %~1 - studyapp exited with code !RC!
    exit /b !RC!
)
echo [!time:~0,8!] done: %~1
exit /b 0

:set_stage
rem %1 stage name or "all", %2 value, %3 RUN or FORCE
if /i "%~1"=="all" (
    for %%S in (%STAGES%) do set "%~3_%%S=%~2"
    exit /b 0
)
for %%S in (%STAGES%) do if /i "%%S"=="%~1" ( set "%~3_%%S=%~2" & exit /b 0 )
echo unknown stage "%~1". Stages: %STAGES%, all
exit /b 1

:need_value
if "%~2"=="" ( echo %~1 needs a value - see --help & exit /b 1 )
exit /b 0

:usage
echo StudyApp V4 pipeline - runs the switched-on stages in order, stops at the first failure.
echo.
echo   scripts\run_pipeline.bat [+stage] [-stage] [options]
echo.
echo Stages, in run order (default in brackets; edit the RUN_ lines at the top to change defaults):
echo   articles   [%RUN_ARTICLES%]  add articles: retracted papers out of the library and of ..\articles,
echo                   then the new downloads in ..\articles, dedupe to vectors
echo   books      [%RUN_BOOKS%]  add books: the same for ..\books; needs the book drive
echo   vocab      [%RUN_VOCAB%]  M1 concepts from article keywords
echo   profiles   [%RUN_PROFILES%]  M2 concept profiles, ~3 min; what tag needs
echo   tag        [%RUN_TAG%]  M3 concept tags, ~21 min when inputs changed
echo   related    [%RUN_RELATED%]  M4 stored recommendations, ~5 min when inputs changed
echo   fts        [%RUN_FTS%]  M4 full-text search index
echo   define     [%RUN_DEFINE%]  M2 definitions for concept pages, ~25 min when the profiles changed
echo   export     [%RUN_EXPORT%]  M4 Obsidian vault
echo   prompts    [%RUN_PROMPTS%]  reading lists for the prompts in the vault, ~2 min
echo   crossref   [%RUN_CROSSREF%]  Crossref records of the papers you cite but lack, and their retractions (online, cached);
echo                   learns DOIs of downloads
echo   reports    [%RUN_REPORTS%]  report notes in the vault: coverage, acquisitions, trends, reading queue
echo   evalbooks  [%RUN_EVALBOOKS%]  fuel-cell book check
echo   eval       [%RUN_EVAL%]  article hold-out P@5 / R@10, minutes
echo   review     [%RUN_REVIEW%]  print the review queue
echo   stats      [%RUN_STATS%]  corpus counts
echo.
echo   +stage / -stage    switch a stage on / off for this run; +all / -all for every stage
echo                      e.g.  -all +fts +export      only the search index and the vault
echo.
echo Options:
echo   --force STAGE      redo STAGE from scratch, repeatable: vocab, profiles, tag, related, fts, define, crossref
echo   --dry-run          run only the add stages, as a dry run: list what would happen (retracted papers
echo                      to remove included), change nothing
echo   --offline          define asks Wikipedia nothing; crossref and add's retraction check ask Crossref nothing
echo   --jobs N           worker processes, default %JOBS%
echo   --out DIR          export to DIR instead of STUDYAPP_ROOT\notes
echo   --no-articles      export books and concepts only
echo   --related N        export N recommended documents per note, from the related stage
echo   --prune            export deletes notes no longer generated, unless you wrote in them
echo   --keep-going       run later stages even after one fails
echo   --log              stage output to logs\pipeline_TIME.log instead of the screen
echo   --env NAME         conda environment, default %ENV%
exit /b 0
