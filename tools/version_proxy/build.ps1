<#
.SYNOPSIS
  Build the x64 version.dll proxy (MinHook inline hooks + forwarder + in-process guard).
.DESCRIPTION
  Requires MinGW-w64 gcc (auto-detects E:\mingw64\bin\gcc.exe) and MinHook sources in .\minhook.
  Output defaults to src\macroflow\assets\native (the shipped copy); pass -OutDir to change it.
#>
param(
    [string]$Gcc = '',
    [string]$OutDir = ''
)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
if (-not $Gcc) {
    $candidates = @(
        (Join-Path $env:ProgramFiles 'mingw64\bin\gcc.exe'),
        'E:\mingw64\bin\gcc.exe',
        'C:\msys64\mingw64\bin\gcc.exe'
    )
    foreach ($path in $candidates) {
        if (Test-Path -LiteralPath $path) { $Gcc = $path; break }
    }
}
if (-not $Gcc -or -not (Test-Path -LiteralPath $Gcc)) { throw 'MinGW gcc not found; pass -Gcc <path>.' }
$toolDir = Split-Path -Parent $Gcc
$windres = Join-Path $toolDir 'windres.exe'
if (-not (Test-Path -LiteralPath $windres)) { throw 'MinGW windres.exe not found next to gcc.' }

$source = Join-Path $PSScriptRoot 'version_proxy.c'
$deffile = Join-Path $PSScriptRoot 'version_proxy.def'
$rcfile = Join-Path $PSScriptRoot 'version_proxy.rc'
$minhook = Join-Path $PSScriptRoot 'minhook'
$minhookSrc = Join-Path $minhook 'src'
$sources = @(
    $source,
    (Join-Path $minhookSrc 'buffer.c'),
    (Join-Path $minhookSrc 'hook.c'),
    (Join-Path $minhookSrc 'trampoline.c'),
    (Join-Path $minhookSrc 'hde\hde32.c'),
    (Join-Path $minhookSrc 'hde\hde64.c')
)
foreach ($file in $sources) { if (-not (Test-Path -LiteralPath $file)) { throw "missing source: $file" } }
if (-not $OutDir) { $OutDir = Join-Path $root 'src\macroflow\assets\native' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$buildDir = Join-Path $root '.tmp\version_proxy\build'
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$resobj = Join-Path $buildDir 'version_proxy.res.o'
$output = Join-Path $OutDir 'version_proxy.dll'

& $windres -i $rcfile -O coff -o $resobj
if ($LASTEXITCODE -ne 0) { throw "windres failed (exit $LASTEXITCODE)" }
$arguments = @(
    '-shared', '-s', '-O2', '-static-libgcc', '-Wall', '-Wextra', '-Wno-cast-function-type',
    '-I', (Join-Path $minhook 'include'), '-I', $minhookSrc,
    '-o', $output
) + $sources + @(
    $resobj, $deffile,
    '-Wl,--enable-stdcall-fixup',
    '-luser32', '-ladvapi32', '-lkernel32'
)
& $Gcc @arguments
if ($LASTEXITCODE -ne 0) { throw "gcc build failed (exit $LASTEXITCODE)" }
Write-Host "built: $output"
Get-Item -LiteralPath $output | Select-Object FullName, Length | Format-List
