# Build the Windows x64 / CPython 3.13 cold catalog decoder from source.
$ErrorActionPreference = 'Stop'
Set-StrictMode -Version Latest

$root = Split-Path -Parent $PSScriptRoot
$build = Join-Path $root '.tmp/native-amf-build'
$manifest = Join-Path $root 'src/native/amf_tables/Cargo.toml'
$dependencies = Join-Path $root '.deps'
New-Item -ItemType Directory -Force $build, "$build/tmp", $dependencies | Out-Null

$settings = @{
    CARGO_HOME = "$build/cargo-home"
    CARGO_TARGET_DIR = "$build/target"
    PYO3_PYTHON = 'C:/Python313/python.exe'
    PYO3_BUILD_EXTENSION_MODULE = '1'
    TMP = "$build/tmp"
    TEMP = "$build/tmp"
}
$previous = @{}
foreach ($name in $settings.Keys) {
    $previous[$name] = [Environment]::GetEnvironmentVariable($name, 'Process')
    [Environment]::SetEnvironmentVariable($name, $settings[$name], 'Process')
}
try {
    & cargo build --release --locked --manifest-path $manifest
    if ($LASTEXITCODE -ne 0) { throw "Native AMF build failed (exit $LASTEXITCODE)" }
    Copy-Item -LiteralPath "$build/target/release/_macroflow_amf.dll" -Destination "$dependencies/_macroflow_amf.pyd" -Force
    Write-Output "Built and deployed $dependencies/_macroflow_amf.pyd for C:/Python313/python.exe"
} finally {
    foreach ($name in $settings.Keys) {
        [Environment]::SetEnvironmentVariable($name, $previous[$name], 'Process')
    }
}
