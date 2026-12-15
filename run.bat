@echo off
setlocal
cd /d "%~dp0"
REM Keep this launcher ASCII with CRLF for Windows cmd code pages.
REM Use windowless Python and release the BAT console immediately.
REM Native Qt Rem client; startup errors are recorded in crash.log.
set "PYTHONPATH=%CD%\.deps;%CD%\src;%PYTHONPATH%"
if "%~1"=="" goto studio
set "MACROFLOW_CLI_PYTHON=python"
if exist "C:\Python313\python.exe" set "MACROFLOW_CLI_PYTHON=C:\Python313\python.exe"
set "PYTHONIOENCODING=utf-8"
if /i "%~1"=="mojin" goto mojin_command
if /i "%~1"=="weekly" goto weekly_command

:cli
"%MACROFLOW_CLI_PYTHON%" -u -m macroflow.cli %*
exit /b %errorlevel%

:weekly_command
set "MACROFLOW_WEEKLY_ARGS="
:weekly_args
shift
if "%~1"=="" goto weekly_run
set MACROFLOW_WEEKLY_ARGS=%MACROFLOW_WEEKLY_ARGS% "%~1"
goto weekly_args
:weekly_run
"%MACROFLOW_CLI_PYTHON%" -u tools/run_participation_weekly.py %MACROFLOW_WEEKLY_ARGS%
exit /b %errorlevel%

:mojin_command
if /i not "%~2"=="run" goto cli
if not "%~3"=="" goto mojin_usage
if not "%3"=="" goto mojin_usage
"%MACROFLOW_CLI_PYTHON%" -u -m macroflow.cli script run "scripts\python\Ãþ½ðÕ½³¡.py" --no-window-binding --save-logs
exit /b %errorlevel%

:mojin_usage
>&2 echo Usage: run.bat mojin run
exit /b 2

:studio
if exist "C:\Python313\pythonw.exe" (
  start "" /b "C:\Python313\pythonw.exe" -m macroflow.ui.app >nul 2>&1
) else (
  start "" /b pythonw -m macroflow.ui.app >nul 2>&1
)
endlocal
exit /b
