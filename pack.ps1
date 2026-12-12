# ============================================================
# MacroFlow Studio — 最新安装包打包脚本
# 用法：.\pack.ps1
# 前置：已运行 .\build.ps1 产出 dist\MacroFlowStudio.exe
# 产出：MacroFlowStudio_latest_win64.zip
#   （exe + 外置 OCR 组件 rapidocr_ocr/ + README.md + CHANGELOG.md，
#     与 vX.Y.Z 发布包结构一致；不含个人数据：脚本/工作流/截图/日志）
# 规则：每次重新构建 exe 后必须重新打包，保持 zip 与最新 exe 同步。
# ============================================================
param([switch]$Protected)

$ErrorActionPreference = "Stop"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir

$Exe = Join-Path $ProjectDir "dist\MacroFlowStudio.exe"
if (-not (Test-Path -LiteralPath $Exe)) {
    throw "缺少构建产物：$Exe（请先运行 .\build.ps1）"
}

$Zip = Join-Path $ProjectDir "MacroFlowStudio_latest_win64.zip"
$Stage = Join-Path $ProjectDir "dist"

if ($Protected) {
    $ProjectPython = if ((Test-Path -LiteralPath .deps) -and
                         (Test-Path -LiteralPath "C:\Python313\python.exe")) {
        "C:\Python313\python.exe"
    } else {
        (Get-Command python).Source
    }
    & $ProjectPython (Join-Path $ProjectDir "verify_build.py") $Exe --protected
    if ($LASTEXITCODE -ne 0) {
        throw "公开发布包需要先通过 .\build.ps1 -Protected 和产物校验。"
    }
    $PublicItems = @(
        $Exe,
        (Join-Path $Stage "_internal"),
        (Join-Path $Stage "rapidocr_ocr"),
        (Join-Path $ProjectDir "docs\windows-release-guide.md"),
        (Join-Path $ProjectDir "docs\licenses\qt-flowlayout-BSD-3-Clause.txt"),
        (Join-Path $ProjectDir "docs\licenses\LGPL-3.0.txt"),
        (Join-Path $ProjectDir "docs\licenses\GPL-3.0.txt"),
        (Join-Path $ProjectDir "docs\licenses\third-party-windows.md")
    )
    $PublicZip = Join-Path $ProjectDir "MacroFlowStudio_protected_win64.zip"
    Compress-Archive -LiteralPath $PublicItems -DestinationPath $PublicZip `
        -CompressionLevel Optimal -Force
    Write-Host "公开发布包：$PublicZip"
    return
}

$Items = @(
    (Join-Path $Stage "MacroFlowStudio.exe"),
    (Join-Path $Stage "rapidocr_ocr"),
    (Join-Path $Stage "README.md"),
    (Join-Path $Stage "CHANGELOG.md"),
    (Join-Path $Stage "docs")
)
foreach ($Item in $Items) {
    if (-not (Test-Path -LiteralPath $Item)) {
        throw "打包内容缺失：$Item"
    }
}

$RunnerDir = Join-Path $Stage "MacroFlowRunner"
$RunnerItems = @(
    (Join-Path $RunnerDir "MacroFlowRunner.exe"),
    (Join-Path $RunnerDir "_internal"),
    (Join-Path $RunnerDir "rapidocr_ocr"),
    (Join-Path $Stage "README.md"),
    (Join-Path $Stage "CHANGELOG.md"),
    (Join-Path $RunnerDir "docs")
)
foreach ($Item in $RunnerItems) {
    if (-not (Test-Path -LiteralPath $Item)) { throw "执行端打包内容缺失：$Item" }
}
Compress-Archive -LiteralPath $RunnerItems `
    -DestinationPath (Join-Path $ProjectDir "MacroFlowRunner_latest_win64.zip") `
    -CompressionLevel Optimal -Force

# -Force 覆盖旧包；多 Path 条目保持 zip 根目录结构（exe/文档在根，rapidocr_ocr/ 为目录）
Compress-Archive -LiteralPath $Items -DestinationPath $Zip -CompressionLevel Optimal -Force

Write-Host "打包完成：$Zip"

