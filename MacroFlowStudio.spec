# -*- mode: python ; coding: utf-8 -*-
# 注意：本 spec 包含体积优化逻辑（重复 DLL 去重、排除 pip/networkx/hf_xet），
# PyInstaller 命令行参数模式会覆盖同目录 spec 文件，构建必须走 build.ps1
# （spec 模式）。
#
# 结构说明（v1.87.0 起）：
#   - RapidOCR / ONNX Runtime / 模型留在 exe 同级 rapidocr_ocr/，ocr.py
#     首次使用时才把目录加入 sys.path 并加载。
#   - OCR 外置闭包单独打包；主程序继续收集自己使用的 Pillow/OpenCV。
import os
import sys
from pathlib import Path

import pefile
from PyInstaller.utils.hooks import collect_all, copy_metadata
from comtypes.client import GetModule
from tools.release_protection import (
    RUNNER_PROTECTED_MODULES, builtin_plugin_data, externalize_release_dependencies, freeze_native_modules,
)

native_directory = os.environ.get('MACROFLOW_RELEASE_NATIVE_DIR')
extra_catalogs = [
    (f'macroflow/execution/{name}', str(Path(SPECPATH) / 'src/macroflow/execution' / name), 'DATA')
    for name in ('adventure_sweep_catalog.json', 'forever_land_catalog.json.gz', 'ssjj_pages_profile.json.gz', 'ssjj_camp_next.png', 'ssjj_camp_prev.png',
                 'rift_dispatch_catalog.json', 'role_outfit_catalog.json', 'ssjj_rift_maps.json',
                 'season_weekly_catalog.json', 'ssjj_quick_room_catalog.json', 'ssjj_challenge_courses.json')
]

datas = []
datas += [('src/macroflow/execution/adventure_catalog.json', 'macroflow/execution')]
datas += [('src/macroflow/execution/homeland_catalog.json', 'macroflow/execution')]
datas += [('src/macroflow/execution/warehouse_catalog.json.gz', 'macroflow/execution')]
datas += [('src/macroflow/ui/assets', 'macroflow/ui/assets')]
if native_directory:
    datas += builtin_plugin_data(
        Path(SPECPATH) / 'src/macroflow/builtin_plugins',
        Path(native_directory).parent / 'builtin_plugins',
    )
else:
    datas += [('src/macroflow/builtin_plugins', 'macroflow/builtin_plugins')]
datas += [('src/macroflow/assets/native', 'macroflow/assets/native')]
datas += [('docs/licenses/qt-flowlayout-BSD-3-Clause.txt', 'licenses')]
binaries = []
hiddenimports = []

# pywinauto imports UIA definitions even when using its Win32 backend.
# Generate and freeze the dynamic wrapper so users need no writable Python cache.
GetModule('UIAutomationCore.dll')
hiddenimports += ['comtypes.gen.UIAutomationClient']

# Include package metadata and bundled license notices with the process picker.
for package in ('pywinauto', 'pywin32', 'comtypes', 'psutil', 'websocket-client', 'six'):
    datas += copy_metadata(package)
tmp_ret = collect_all('pynput')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]
tmp_ret = collect_all('cv2')
datas += tmp_ret[0]; binaries += tmp_ret[1]; hiddenimports += tmp_ret[2]

# ---------- OCR 运行期缺失的 stdlib 补齐 ----------
# OCR 外置闭包（tools/ocr_closure_modules.txt）引用、但当前 exe 的
# PYZ/base_library.zip 里没有的 stdlib 模块（如 http.cookies——主程序从不
# import 它，PyInstaller 分析不到），全部作为 hiddenimports 打进新 exe：
# 否则打包版 OCR 首次使用会报 "No module named 'http.cookies'"。
def _ocr_missing_stdlib_hiddenimports():
    from pathlib import Path

    # PyInstaller 6.x 的 spec 执行环境不提供 __file__，用 SPECPATH（spec 所在目录）。
    spec_dir = Path(SPECPATH).resolve()
    closure_file = spec_dir / "tools" / "ocr_closure_modules.txt"
    if not closure_file.is_file():
        return ["http.cookies"]
    closure = set(closure_file.read_text(encoding="utf-8").split())
    # 返回闭包引用的全部 stdlib 模块（幂等，不依赖旧 exe 状态）：主程序
    # 从不 import 它们（如 http.cookies/unittest.mock），PyInstaller 自然
    # 分析不会打包；每次构建都是全新 Analysis，缺失计算必须以闭包为基准
    # 而非旧 exe——否则补丁会随旧 exe 状态交替丢失（657↔741 回归）。
    return sorted(n for n in closure if n.split(".")[0] in sys.stdlib_module_names)


hiddenimports += _ocr_missing_stdlib_hiddenimports()

# ---------- 体积精简（不影响功能）----------
# cv2 视频解码 DLL 与 OpenCV 自带级联分类器数据：软件只用图像匹配
# （模板查找/截图），从不打开视频或做人脸检测。
binaries = [
    (s, d) for s, d in binaries if 'opencv_videoio_ffmpeg' not in os.path.basename(d).lower()
]
datas = [(s, d) for s, d in datas if not d.replace('\\', '/').startswith('cv2/data/')]


a = Analysis(
    ['src/macroflow/ui/app/__main__.py'],
    pathex=[str(Path(SPECPATH).resolve() / 'src')],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'pip', 'networkx', 'hf_xet',
        # OCR 推理栈外置：RapidOCR 与 ONNX Runtime 从 exe 同级目录按需加载。
        'paddle', 'paddleocr', 'paddlex',
        'rapidocr', 'onnxruntime',
    ],
    noarchive=False,
    optimize=0,
)

# 依赖分析器把 numpy.libs 里的 DLL 又在根目录复制了一份（内容完全相同）。
# numpy 在导入时 add_dll_directory 指向包内目录，根目录副本是冗余，
# 删除（已在构建前逐一比对 sha256 确认相同）。
def _drop_root_duplicates(bins):
    subdir_basenames = set()
    for dest, _source, _typecode in bins:
        norm = dest.replace('\\', '/')
        if '/' in norm:
            subdir_basenames.add(norm.rsplit('/', 1)[-1])
    kept = []
    for dest, source, typecode in bins:
        norm = dest.replace('\\', '/')
        if '/' in norm or norm not in subdir_basenames:
            kept.append((dest, source, typecode))
    return kept


a.binaries = _drop_root_duplicates(a.binaries)
a.datas += extra_catalogs
if native_directory:
    freeze_native_modules(a, Path(native_directory))
    externalize_release_dependencies(a)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [] if native_directory else a.binaries,
    [] if native_directory else a.datas,
    [],
    exclude_binaries=bool(native_directory),
    name='MacroFlowStudio',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    # PyInstaller 的 Windows GUI bootloader 会静态导入 COMCTL32 序数 380
    # (LoadIconMetric)。若 Windows 激活上下文暂时退回 Common Controls v5，
    # 程序会在进入 Python 前直接报“找不到序数 380”。改用无该导入的 console
    # bootloader，再把最终 PE 子系统改回 GUI；运行时仍不会出现控制台窗口。
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    uac_admin=True,
)


def _open_rw_with_retry(path, attempts=10, delay=0.5):
    """以读写方式打开 exe，短暂重试。

    杀毒软件会对刚写出的 exe 做实时扫描，构建尾声立即以写模式打开会偶发
    PermissionError；重试几次等扫描释放文件，避免整次构建白跑。
    """
    import time
    last_error = None
    for _ in range(attempts):
        try:
            return open(path, "r+b")
        except OSError as exc:
            last_error = exc
            time.sleep(delay)
    raise last_error


def _set_windows_gui_subsystem(path):
    image = pefile.PE(path, fast_load=True)
    subsystem_offset = image.OPTIONAL_HEADER.get_field_absolute_offset("Subsystem")
    checksum_offset = image.OPTIONAL_HEADER.get_field_absolute_offset("CheckSum")
    image.close()
    with _open_rw_with_retry(path) as stream:
        stream.seek(subsystem_offset)
        stream.write((2).to_bytes(2, "little"))
        stream.seek(checksum_offset)
        stream.write((0).to_bytes(4, "little"))
    image = pefile.PE(path, fast_load=True)
    checksum = image.generate_checksum()
    image.close()
    with _open_rw_with_retry(path) as stream:
        stream.seek(checksum_offset)
        stream.write(checksum.to_bytes(4, "little"))


_set_windows_gui_subsystem(exe.name)
if native_directory:
    studio_collect = COLLECT(
        exe, a.binaries, a.datas, strip=False, upx=True,
        name='_studio_protected_build',
    )

# The execution client uses an unpacked runtime: no onefile extraction on start.
# Collect into a build-only folder so subsequent builds never erase user imports.
runner_analysis = Analysis(
    ['src/macroflow/ui/app/runner_main.py'],
    pathex=[str(Path(SPECPATH).resolve() / 'src')],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'pip', 'networkx', 'hf_xet',
        # OCR 推理栈外置：RapidOCR 与 ONNX Runtime 从 exe 同级目录按需加载。
        'paddle', 'paddleocr', 'paddlex',
        'rapidocr', 'onnxruntime',
    ],
    noarchive=False,
    optimize=0,
)

runner_analysis.binaries = _drop_root_duplicates(runner_analysis.binaries)
runner_analysis.datas += extra_catalogs
if native_directory:
    freeze_native_modules(runner_analysis, Path(native_directory), RUNNER_PROTECTED_MODULES)
runner_pyz = PYZ(runner_analysis.pure)
runner_exe = EXE(
    runner_pyz, runner_analysis.scripts, [], exclude_binaries=True,
    name='MacroFlowRunner', debug=False, bootloader_ignore_signals=False,
    strip=False, upx=True, console=True, disable_windowed_traceback=False,
    uac_admin=True,
)
_set_windows_gui_subsystem(runner_exe.name)
runner_collect = COLLECT(
    runner_exe, runner_analysis.binaries, runner_analysis.datas, strip=False, upx=True,
    name='_runner_build',
)
