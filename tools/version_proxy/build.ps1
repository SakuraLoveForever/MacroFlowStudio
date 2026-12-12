<#
.SYNOPSIS
  Build the x64 version.dll proxy (forwarder + in-process guard).
.DESCRIPTION
  Requires MinGW-w64 gcc (auto-detects E:\mingw64\bin\gcc.exe).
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

$source = Join-Path $PSScriptRoot 'version_proxy.c'
$deffile = Join-Path $PSScriptRoot 'version_proxy.def'
if (-not $OutDir) { $OutDir = Join-Path $root 'src\macroflow\assets\native' }
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$output = Join-Path $OutDir 'version_proxy.dll'

$arguments = @(
    '-shared', '-O2', '-static-libgcc', '-Wall', '-Wextra', '-Wno-cast-function-type',
    '-o', $output, $source, $deffile,
    '-Wl,--enable-stdcall-fixup',
    '-luser32', '-ladvapi32', '-lkernel32', '-lpsapi'
)
& $Gcc @arguments
if ($LASTEXITCODE -ne 0) { throw "gcc build failed (exit $LASTEXITCODE)" }
Write-Host "built: $output"
Get-Item -LiteralPath $output | Select-Object FullName, Length | Format-List
