# 用 Continue 而非 Stop：PowerShell 5.1 在 "Stop" 下会把原生命令
# （python.exe）写在 stderr 的任何输出当作错误并中断脚本，而
# PyInstaller 的日志全走 stderr；错误改由 $LASTEXITCODE 显式检查。
param(
  [switch]$Clean,
  [switch]$Protected
)

$ErrorActionPreference = "Continue"
$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $ProjectDir
$ProjectPython = $null
if ((Test-Path -LiteralPath (Join-Path $ProjectDir ".deps")) -and
    (Test-Path -LiteralPath "C:\Python313\python.exe")) {
  $ProjectPython = "C:\Python313\python.exe"
}
if (-not $ProjectPython) {
  $ProjectPython = (Get-Command python -ErrorAction SilentlyContinue).Source
}
if (-not $ProjectPython) {
  throw "Python executable not found."
}
$ProjectDependencies = Join-Path $ProjectDir ".deps"
$PreviousModulePath = $env:PYTHONPATH
if (Test-Path -LiteralPath $ProjectDependencies) {
  $env:PYTHONPATH = if ($PreviousModulePath) { "$ProjectDependencies;$PreviousModulePath" } else { $ProjectDependencies }
}

# 体积优化（重复 DLL 去重、排除运行时不可达依赖）都在
# MacroFlowStudio.spec 中实现，构建必须走 spec，不要改回命令行参数模式
# （命令行参数模式会用参数覆盖本文件同目录的 spec，导致优化丢失）。
$BuildStamp = Join-Path $ProjectDir "build\MacroFlowStudio.inputs.sha256"
$BuildInputPaths = @(
  (Join-Path $ProjectDir "MacroFlowStudio.spec"),
  (Join-Path $ProjectDir "tools\ocr_closure_modules.txt"),
  (Join-Path $ProjectDir "tools\release_protection.py"),
  (Join-Path $ProjectDir "requirements-release.txt"),
  (Join-Path $ProjectDir "build.ps1")
)
$BuildInputPaths += @(Get-ChildItem -LiteralPath (Join-Path $ProjectDir "src") -File -Recurse |
  Where-Object {
    $_.FullName -notmatch '[\\/]__pycache__([\\/]|$)' -and
    $_.Extension -notin @('.pyc', '.pyo')
  } |
  Sort-Object FullName | Select-Object -ExpandProperty FullName)
$BuildInputLines = foreach ($InputPath in $BuildInputPaths) {
  if (-not (Test-Path -LiteralPath $InputPath)) {
    throw "构建输入缺失：$InputPath"
  }
  $RelativePath = $InputPath.Substring($ProjectDir.Length).TrimStart('\')
  $ContentHash = (Get-FileHash -LiteralPath $InputPath -Algorithm SHA256).Hash
  "$RelativePath`t$ContentHash"
}
$BuildInputLines = @($BuildInputLines) + "Protected=$($Protected.IsPresent)"
$HashProvider = [Security.Cryptography.SHA256]::Create()
try {
  $BuildInputHash = [BitConverter]::ToString(
    $HashProvider.ComputeHash([Text.Encoding]::UTF8.GetBytes(($BuildInputLines -join "`n")))
  ).Replace("-", "")
} finally {
  $HashProvider.Dispose()
}
$ExistingBuildHash = if (Test-Path -LiteralPath $BuildStamp) {
  (Get-Content -LiteralPath $BuildStamp -Raw).Trim()
} else {
  ""
}
$CanReuseExecutable = (-not $Clean) -and (-not $Protected) -and
  (Test-Path -LiteralPath (Join-Path $ProjectDir "dist\MacroFlowStudio.exe")) -and
  (Test-Path -LiteralPath (Join-Path $ProjectDir "dist\MacroFlowRunner\MacroFlowRunner.exe")) -and
  ($ExistingBuildHash -eq $BuildInputHash)

if ($CanReuseExecutable) {
  Write-Host "PyInstaller skipped: source/spec unchanged (use .\build.ps1 -Clean to force rebuild)."
} else {
  $PreviousNativeDirectory = $env:MACROFLOW_RELEASE_NATIVE_DIR
  $PreviousBuildPath = $env:PATH
  try {
    $env:MACROFLOW_RELEASE_NATIVE_DIR = $null
    if ($Protected) {
      $NativeDirectory = Join-Path $ProjectDir ".tmp\closed-release\native"
      & $ProjectPython -m tools.release_protection $NativeDirectory
      if ($LASTEXITCODE -ne 0) {
        throw "原生保护模块编译失败。请先安装 requirements-release.txt 和 MSVC。"
      }
      $env:MACROFLOW_RELEASE_NATIVE_DIR = $NativeDirectory
      # Limit binary dependency lookup to Windows and the selected Python runtime.
      # PyInstaller adds the package-specific DLL directories from its hooks.
      $env:PATH = @((Split-Path -Parent $ProjectPython),
                    (Join-Path $env:SystemRoot "System32"), $env:SystemRoot) -join [IO.Path]::PathSeparator
    }
    $PyInstallerArgs = @("--noconfirm")
    if ($Clean) {
      $PyInstallerArgs += "--clean"
    }
    $PyInstallerArgs += "MacroFlowStudio.spec"
    & $ProjectPython -m PyInstaller @PyInstallerArgs
  } finally {
    $env:PATH = $PreviousBuildPath
    $env:MACROFLOW_RELEASE_NATIVE_DIR = $PreviousNativeDirectory
    $env:PYTHONPATH = $PreviousModulePath
  }

  if ($LASTEXITCODE -ne 0) {
    throw "PyInstaller failed with exit code $LASTEXITCODE"
  }
  if ($Protected) {
    $StudioStage = Join-Path $ProjectDir "dist\_studio_protected_build"
    $StudioRuntime = Join-Path $ProjectDir "dist\_internal"
    if (Test-Path -LiteralPath $StudioRuntime) {
      $RuntimeItem = Get-Item -LiteralPath $StudioRuntime -Force
      $DistItem = Get-Item -LiteralPath (Split-Path -Parent $StudioRuntime) -Force
      if ($RuntimeItem.FullName -ne [IO.Path]::GetFullPath($StudioRuntime) -or
          ($RuntimeItem.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
          ($DistItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
        throw "Unsafe Studio runtime path: $StudioRuntime"
      }
      Remove-Item -LiteralPath $StudioRuntime -Recurse -Force -ErrorAction Stop
    }
    Copy-Item -LiteralPath (Join-Path $StudioStage "MacroFlowStudio.exe") `
      -Destination (Join-Path $ProjectDir "dist\MacroFlowStudio.exe") -Force -ErrorAction Stop
    Copy-Item -LiteralPath (Join-Path $StudioStage "_internal") `
      -Destination $StudioRuntime -Recurse -Force -ErrorAction Stop
  }
  $RunnerStage = Join-Path $ProjectDir "dist\_runner_build"
  $RunnerDir = Join-Path $ProjectDir "dist\MacroFlowRunner"
  New-Item -ItemType Directory -Force -Path $RunnerDir | Out-Null
  # Only replace managed runtime files; scripts, imports, settings and logs stay.
  $RunnerRuntime = Join-Path $RunnerDir "_internal"
  $ResolvedRuntime = [IO.Path]::GetFullPath($RunnerRuntime)
  if ($ResolvedRuntime -ne [IO.Path]::GetFullPath((Join-Path $ProjectDir "dist\MacroFlowRunner\_internal"))) {
    throw "Unsafe runner runtime path: $ResolvedRuntime"
  }
  if (Test-Path -LiteralPath $RunnerRuntime) {
    Remove-Item -LiteralPath $RunnerRuntime -Recurse -Force
  }
  Copy-Item -LiteralPath (Join-Path $RunnerStage "MacroFlowRunner.exe") -Destination $RunnerDir -Force
  Copy-Item -LiteralPath (Join-Path $RunnerStage "_internal") -Destination $RunnerDir -Recurse -Force
  New-Item -ItemType Directory -Force -Path (Split-Path -Parent $BuildStamp) | Out-Null
  Set-Content -LiteralPath $BuildStamp -Value $BuildInputHash -NoNewline -Encoding ASCII
}

# Keep the release notes beside the packaged executable in sync with this build.
Copy-Item -LiteralPath (Join-Path $ProjectDir "README.md") `
  -Destination (Join-Path $ProjectDir "dist\README.md") -Force
if (-not (Test-Path -LiteralPath (Join-Path $ProjectDir "dist\README.md"))) {
  throw "Failed to copy README.md to dist\README.md"
}
Copy-Item -LiteralPath (Join-Path $ProjectDir "CHANGELOG.md") `
  -Destination (Join-Path $ProjectDir "dist\CHANGELOG.md") -Force
if (-not (Test-Path -LiteralPath (Join-Path $ProjectDir "dist\CHANGELOG.md"))) {
  throw "Failed to copy CHANGELOG.md to dist\CHANGELOG.md"
}

# RapidOCR、ONNX Runtime CPU、wheel 内模型及未由 exe 提供的传递依赖
# 都由依赖元数据计算后同步到单独目录。该脚本只重建 dist\rapidocr_ocr。
& $ProjectPython (Join-Path $ProjectDir "tools\ocr_deps_setup.py")
if ($LASTEXITCODE -ne 0) {
  throw "RapidOCR 组件准备失败（exit code $LASTEXITCODE）"
}

$OcrTarget = Join-Path $ProjectDir "dist\rapidocr_ocr"
$OcrMarkers = @(
  "rapidocr\__init__.py",
  "onnxruntime\__init__.py",
  "onnxruntime\capi\onnxruntime.dll",
  "onnxruntime\capi\onnxruntime_providers_shared.dll",
  "rapidocr\models\PP-OCRv6_det_small.onnx",
  "rapidocr\models\ch_ppocr_mobile_v2.0_cls_mobile.onnx",
  "rapidocr\models\PP-OCRv6_rec_small.onnx",
  "RapidOCR-LICENSE.txt",
  "THIRD_PARTY_DEPENDENCIES.txt",
  "OCR_EXTERNAL_MODULES.txt"
)
foreach ($Marker in $OcrMarkers) {
  $MarkerPath = Join-Path $OcrTarget $Marker
  if (-not (Test-Path -LiteralPath $MarkerPath)) {
    throw "RapidOCR 组件不完整：$MarkerPath"
  }
}
if (-not (Get-ChildItem -LiteralPath (Join-Path $OcrTarget "onnxruntime\capi") `
    -Filter "onnxruntime_pybind11_state*.pyd" -File -ErrorAction SilentlyContinue)) {
  throw "RapidOCR 组件缺少 ONNX Runtime Python CPU 扩展"
}

Write-Host "Build complete: $ProjectDir\dist\MacroFlowStudio.exe (+ rapidocr_ocr/ 外置 OCR 组件)"

$RunnerDir = Join-Path $ProjectDir "dist\MacroFlowRunner"
$RunnerOcr = Join-Path $RunnerDir "rapidocr_ocr"
if ([IO.Path]::GetFullPath($RunnerOcr) -ne [IO.Path]::GetFullPath((Join-Path $ProjectDir "dist\MacroFlowRunner\rapidocr_ocr"))) {
  throw "Unsafe runner OCR path: $RunnerOcr"
}
if (Test-Path -LiteralPath $RunnerOcr) {
  Remove-Item -LiteralPath $RunnerOcr -Recurse -Force
}
Copy-Item -LiteralPath $OcrTarget -Destination $RunnerDir -Recurse -Force
foreach ($Marker in $OcrMarkers) {
  if (-not (Test-Path -LiteralPath (Join-Path $RunnerOcr $Marker))) {
    throw "Runner OCR component missing: $Marker"
  }
}
Copy-Item -LiteralPath (Join-Path $ProjectDir "README.md") -Destination $RunnerDir -Force
Copy-Item -LiteralPath (Join-Path $ProjectDir "CHANGELOG.md") -Destination $RunnerDir -Force
Write-Host "Runner complete: $RunnerDir\MacroFlowRunner.exe (+ _internal/ + rapidocr_ocr/)"

foreach ($ClientDir in @((Join-Path $ProjectDir "dist"), $RunnerDir)) {
  New-Item -ItemType Directory -Force -Path (Join-Path $ClientDir "docs") | Out-Null
  Copy-Item -LiteralPath (Join-Path $ProjectDir "docs\python-scripts.md") -Destination (Join-Path $ClientDir "docs") -Force
}
