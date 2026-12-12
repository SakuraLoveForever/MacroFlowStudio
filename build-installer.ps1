param(
    [Parameter(Mandatory)][string]$Compiler,
    [Parameter(Mandatory)][ValidatePattern('^[0-9a-fA-F]{64}$')][string]$PayloadSha256,
    [string]$Payload = (Join-Path $PSScriptRoot "MacroFlowStudio_protected_win64.zip")
)

$ErrorActionPreference = "Stop"
$CompilerPath = (Resolve-Path -LiteralPath $Compiler).Path
$PayloadPath = (Resolve-Path -LiteralPath $Payload).Path
$ActualHash = (Get-FileHash -LiteralPath $PayloadPath -Algorithm SHA256).Hash
if ($ActualHash -ne $PayloadSha256) {
    throw "Protected ZIP SHA-256 mismatch: expected $PayloadSha256, got $ActualHash"
}

Push-Location $PSScriptRoot
try {
    $VersionLine = Select-String -LiteralPath "src/macroflow/ui/app/constants.py" -Pattern '^APP_VERSION = "(\d+\.\d+\.\d+)"$'
    if (-not $VersionLine) {
        throw "APP_VERSION is missing or invalid."
    }
    $Version = $VersionLine.Matches[0].Groups[1].Value
    $Scratch = Join-Path $PSScriptRoot ".tmp/closed-release/installer-$([guid]::NewGuid().ToString('N'))"
    $Stage = Join-Path $Scratch "payload"
    $Output = Join-Path $Scratch "output"
    New-Item -ItemType Directory -Path $Output -Force | Out-Null
    Expand-Archive -LiteralPath $PayloadPath -DestinationPath $Stage

    $ProjectPython = if ((Test-Path -LiteralPath .deps) -and
                         (Test-Path -LiteralPath "C:\Python313\python.exe")) {
        "C:\Python313\python.exe"
    } else {
        (Get-Command python).Source
    }
    & $ProjectPython verify_build.py (Join-Path $Stage "MacroFlowStudio.exe") --protected
    if ($LASTEXITCODE -ne 0) {
        throw "Protected payload verification failed."
    }

    $Guide = Join-Path $PSScriptRoot "docs/windows-release-guide.md"
    $Notices = Join-Path $PSScriptRoot "docs/licenses/third-party-windows.md"
    $CompilerArgs = @(
        "/DAppVersion=$Version",
        "/DInstallerPayload=$Stage",
        "/DInstallerGuide=$Guide",
        "/DInstallerNotices=$Notices",
        "/O$Output",
        (Join-Path $PSScriptRoot "tools/windows-installer.iss")
    )
    & $CompilerPath @CompilerArgs
    if ($LASTEXITCODE -ne 0) {
        throw "Installer compilation failed with exit code $LASTEXITCODE."
    }
    $Installer = "MacroFlowStudio_Setup_{0}_win64.exe" -f $Version
    $Destination = Join-Path $PSScriptRoot "dist/$Installer"
    Copy-Item -LiteralPath (Join-Path $Output $Installer) -Destination $Destination -Force
    Get-FileHash -LiteralPath $Destination -Algorithm SHA256
} finally {
    Pop-Location
}
