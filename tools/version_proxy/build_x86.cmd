@echo off
rem Build the 32-bit (x86) version.dll proxy with MSVC BuildTools.
rem The game's current client is x64; this artifact covers older/32-bit MicroClient installs.
setlocal
set "ROOT=%~dp0..\.."
set "VCVARS="
for %%P in (
  "C:\Program Files (x86)\Microsoft Visual Studio\18\BuildTools\VC\Auxiliary\Build\vcvars32.bat"
  "C:\Program Files (x86)\Microsoft Visual Studio\2022\BuildTools\VC\Auxiliary\Build\vcvars32.bat"
  "C:\Program Files (x86)\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars32.bat"
  "C:\Program Files\Microsoft Visual Studio\2022\Community\VC\Auxiliary\Build\vcvars32.bat"
) do if not defined VCVARS if exist %%~P set "VCVARS=%%~P"
if not defined VCVARS (echo vcvars32.bat not found & exit /b 1)
call "%VCVARS%" >nul
if errorlevel 1 exit /b 2
set "BUILD=%ROOT%\.tmp\version_proxy\x86build"
set "OUT=%ROOT%\src\macroflow\assets\native"
set "TOOLS=%ROOT%\tools\version_proxy"
if not exist "%BUILD%" mkdir "%BUILD%"
if not exist "%OUT%" mkdir "%OUT%"
cd /d "%BUILD%"
rc /nologo /fo version_proxy.res "%TOOLS%\version_proxy.rc"
if errorlevel 1 exit /b 3
cl /nologo /LD /O2 /MT /utf-8 /D_CRT_SECURE_NO_WARNINGS /D_WIN32_WINNT=0x0601 ^
  /I "%TOOLS%\minhook\include" /I "%TOOLS%\minhook\src" ^
  /Fe:"%OUT%\version_proxy_x86.dll" ^
  "%TOOLS%\version_proxy.c" "%TOOLS%\minhook\src\buffer.c" "%TOOLS%\minhook\src\hook.c" ^
  "%TOOLS%\minhook\src\trampoline.c" "%TOOLS%\minhook\src\hde\hde32.c" "%TOOLS%\minhook\src\hde\hde64.c" ^
  version_proxy.res /link /DEF:"%TOOLS%\version_proxy.def" /IMPLIB:"%BUILD%\version_proxy_x86.lib" user32.lib advapi32.lib kernel32.lib
exit /b %errorlevel%
