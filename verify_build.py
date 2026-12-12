"""Post-build verification for MacroFlowStudio.exe via CArchiveReader.

Never executes extracted code — only inspects co_names / co_consts.
"""
import argparse
import marshal
import os
from pathlib import Path
import struct
import sys
import zlib

sys.path.insert(0, ".deps")
import pefile  # noqa: E402
from PyInstaller.archive.readers import CArchiveReader  # noqa: E402
from tools.release_protection import (
    EXTERNAL_RELEASE_PACKAGES, PROTECTED_MODULES, RUNNER_PROTECTED_MODULES,
    extension_name, is_external_release_file,
)

parser = argparse.ArgumentParser()
parser.add_argument("exe", nargs="?", default="dist/MacroFlowStudio.exe")
parser.add_argument("--protected", action="store_true")
args = parser.parse_args()
EXE = args.exe
IS_RUNNER = os.path.basename(EXE).lower() == "macroflowrunner.exe"
EXPECT_VERSION = "1.0.0"
EXPECT_SYMBOLS = {'macroflow.execution.python_script': ['run_python_script', 'ScriptContext', '_worker'],
 'macroflow.core.models': ['NEXT_WORKFLOW_STEP_TARGET_ID',
                           'SCRIPT_START_TARGET_ID',
                           'scroll_direction_label',
                           'scroll_clicks'],
 'macroflow.core.bundles': ['export_bundle', 'import_bundle'],
 'macroflow.execution.recovery': ['WorkflowHealth',
                                  'WorkflowSupervisor',
                                  'CaptureUnavailable',
                                  'watchdog_action',
                                  'run_watchdog'],
 'macroflow.core.storage': ['TEMPLATE_REGIONS_PATH',
                            'load_module_objects',
                            'save_module_objects',
                            'registered_module_object',
                            'module_objects_by_category',
                            'update_module_object',
                            'load_template_regions',
                            'save_template_regions',
                            'registered_template_region',
                            'load_module_images_dir',
                            'save_module_images_dir',
                            'module_image_inventory'],
 'macroflow.execution.player': ['on_key_sequence_state',
                                'registered_module_object',
                                '_recognize_module',
                                'on_restart_workflow_request',
                                '_execute_second_match',
                                '_execute_ocr_compare',
                                '_execute_multi_condition_click',
                                '_multi_condition_matches',
                                'AdvanceToNextWorkflowStep',
                                'ocr_match_center',
                                'recognize_region_with_boxes',
                                'matches_expected',
                                'CAPTURE_ERRORS',
                                '_note_capture_failure',
                                '_clear_capture_failure'],
 'macroflow.core.display_power': ['SetThreadExecutionState',
                                  'keep_display_awake',
                                  'allow_display_sleep',
                                  'ES_DISPLAY_REQUIRED',
                                  'ES_CONTINUOUS'],
 'macroflow.core.image_match': ['find_template',
                                'find_template_in_image',
                                'CAPTURE_ERRORS',
                                'CAPTURE_ATTEMPTS'],
 'macroflow.core.ocr': ['recognize_region',
                        'recognize_image',
                        'recognize_image_with_boxes',
                        'recognize_region_with_boxes',
                        'find_expected_match',
                        'matches_expected',
                        'format_ocr_observation',
                        'extract_ocr_integer',
                        'parse_ocr_number_pair',
                        'ocr_match_center',
                        '_get_engine',
                        '_rapidocr_model_paths',
                        'RAPIDOCR_MODEL_FILES'],
 'macroflow.input.input_guard': ['BlockInput',
                                 'WM_MACROFLOW_INPUT',
                                 '_dispatch_input',
                                 '_drain_input_requests'],
 'macroflow.input.wininput': ['set_input_dispatcher',
                              '_send_input_direct',
                              'MACROFLOW_INPUT_TAG',
                              'resolve_window_signature'],
 'macroflow.ui.qt.app': ['MainWindow', 'run'],
 'macroflow.ui.qt.runner': ['RunnerWindow', 'run'],
 'macroflow.ui.qt.context': ['AppContext',
                             'restore_recovery_file',
                             'start_workflow',
                             'start_script'],
 'macroflow.ui.qt.execution_mini': ['ExecutionMiniWindow', 'collapse', 'expand', '_animate_to'],
 'macroflow.services.session': ['ScriptSession', 'WorkflowSession'],
 'macroflow.services.guards': ['GuardService'],
 'macroflow.services.recovery': ['RecoveryService']}
RUNNER_SYMBOLS = {
    'macroflow.ui.app.runner': ['MacroFlowRunner', 'ExecutionController'],
    'macroflow.ui.app.startup': ['run_application'],
    'macroflow.ui.app.recovery': ['RecoveryMixin'],
}

PYZ_ITEM_MODULE = 0
PYZ_ITEM_PKG = 1
ERRORS = []


def names_of(code):
    yield from code.co_names
    for const in code.co_consts:
        if hasattr(const, "co_names"):
            yield from names_of(const)


def literals_of(code):
    """Recursively yield literal constants (strings / numbers) embedded in code."""
    for const in code.co_consts:
        if isinstance(const, (str, int, float)):
            yield const
        elif isinstance(const, (tuple, list, frozenset)):
            for item in const:
                if isinstance(item, (str, int, float)):
                    yield item
        elif hasattr(const, "co_names"):
            yield from literals_of(const)


def read_pyz(data: bytes) -> dict:
    """Parse an in-memory PYZ archive (mirror of ZlibArchiveReader)."""
    if data[:4] != b"PYZ\0":
        raise ValueError("PYZ magic mismatch")
    toc_offset = struct.unpack("!i", data[8:12])[0]
    return dict(marshal.loads(data[toc_offset:]))


def extract_pyz_entry(data: bytes, entry) -> bytes:
    _typecode, offset, length = entry
    return zlib.decompress(data[offset:offset + length])


archive = CArchiveReader(EXE)
archive_names = {name.replace("\\", "/").lower(): name for name in archive.toc}
external_runtime = IS_RUNNER or args.protected
runtime = Path(EXE).resolve().parent / "_internal"
available_files = set(archive_names)
if external_runtime:
    available_files.update(path.relative_to(runtime).as_posix().lower()
                           for path in runtime.rglob("*") if path.is_file())
image = pefile.PE(EXE, fast_load=True)
if image.OPTIONAL_HEADER.Subsystem != pefile.SUBSYSTEM_TYPE["IMAGE_SUBSYSTEM_WINDOWS_GUI"]:
    ERRORS.append("EXE 不是 Windows GUI 子系统")
image.parse_data_directories([
    pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_IMPORT"],
])
for entry in getattr(image, "DIRECTORY_ENTRY_IMPORT", []):
    if entry.dll.lower() == b"comctl32.dll" and any(
        item.ordinal == 380 for item in entry.imports
    ):
        ERRORS.append("EXE 仍导入 COMCTL32 序数 380")
image.close()
# 其余模块在 PYZ.pyz 里（含主窗口模块 macroflow.ui.app）。
pyz_data = archive.extract("PYZ.pyz")
if isinstance(pyz_data, tuple):
    pyz_data = pyz_data[0]
pyz_toc = read_pyz(pyz_data)
if args.protected:
    protected_modules = RUNNER_PROTECTED_MODULES if IS_RUNNER else PROTECTED_MODULES
    for module in protected_modules:
        if module in pyz_toc:
            ERRORS.append(f"保护模块仍包含 Python 字节码：{module}")
        name = extension_name(module)
        try:
            native_bytes = (runtime / name).read_bytes()
            with pefile.PE(data=native_bytes, fast_load=True) as native:
                native.parse_data_directories([pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_EXPORT"]])
                exports = getattr(native, "DIRECTORY_ENTRY_EXPORT", None)
                expected = f"PyInit_{module.rsplit('.', 1)[-1]}".encode("ascii")
                if (native.FILE_HEADER.Machine != pefile.MACHINE_TYPE["IMAGE_FILE_MACHINE_AMD64"]
                        or not native.is_dll()
                        or exports is None or not any(symbol.name == expected for symbol in exports.symbols)):
                    raise ValueError("缺少 x64 Python 扩展入口")
        except (KeyError, OSError, ValueError, pefile.PEFormatError) as error:
            ERRORS.append(f"原生保护模块 {module} 校验失败：{error}")
if not IS_RUNNER:
    for module in ("macroflow.ui.qt.screen", "macroflow.input.pointer_tools", "psutil"):
        if module not in pyz_toc:
            ERRORS.append(f"缺少进程选取依赖 {module}")
    for suffix in ("win32gui.pyd", "pywintypes313.dll"):
        if not any(name.endswith(suffix) for name in available_files):
            ERRORS.append(f"缺少进程选取原生组件 {suffix}")
if "pypinyin" not in pyz_toc:
    ERRORS.append("缺少拼音排序依赖 pypinyin")
# OCR 推理栈外置：exe 不应包含旧 Paddle 或 RapidOCR / ONNX Runtime。
for ocr_module in ("paddle", "paddleocr", "paddlex", "rapidocr", "onnxruntime"):
    if ocr_module in pyz_toc:
        ERRORS.append(f"OCR 引擎未外置：exe 仍包含 {ocr_module}")
    for entry in archive.toc:
        normalized_entry = entry.replace("\\", "/").replace(".", "/").lower()
        if normalized_entry == ocr_module or normalized_entry.startswith(ocr_module + "/"):
            ERRORS.append(f"OCR 引擎未外置：exe 归档仍包含 {entry}")
exe_dir = os.path.dirname(os.path.abspath(EXE))
ocr_root = os.path.join(exe_dir, "rapidocr_ocr")
if not os.path.isdir(ocr_root):
    ERRORS.append(f"缺少外置 OCR 组件目录 {ocr_root}")
else:
    required_ocr_files = {
        "rapidocr/__init__.py": "RapidOCR 包",
        "onnxruntime/__init__.py": "ONNX Runtime 包",
        "onnxruntime/capi/onnxruntime.dll": "ONNX Runtime CPU DLL",
        "onnxruntime/capi/onnxruntime_providers_shared.dll": "ONNX Runtime CPU provider DLL",
        "rapidocr/models/PP-OCRv6_det_small.onnx": "PP-OCRv6 检测模型",
        "rapidocr/models/ch_ppocr_mobile_v2.0_cls_mobile.onnx": "文字方向分类模型",
        "rapidocr/models/PP-OCRv6_rec_small.onnx": "PP-OCRv6 识别模型",
        "rapidocr-3.9.2.dist-info/METADATA": "RapidOCR 版本元数据",
        "onnxruntime-1.24.2.dist-info/METADATA": "ONNX Runtime 版本元数据",
        "RapidOCR-LICENSE.txt": "RapidOCR 许可证",
        "THIRD_PARTY_DEPENDENCIES.txt": "OCR 依赖清单",
        "OCR_EXTERNAL_MODULES.txt": "离线 smoke 外置模块清单",
        "onnxruntime/LICENSE": "ONNX Runtime 许可证",
        "onnxruntime/ThirdPartyNotices.txt": "ONNX Runtime 第三方许可证",
    }
    for rel, desc in required_ocr_files.items():
        if not os.path.isfile(os.path.join(ocr_root, rel)):
            ERRORS.append(f"缺少 {desc}（{rel}）")
    state_extensions = [
        name for name in os.listdir(os.path.join(ocr_root, "onnxruntime", "capi"))
        if name.startswith("onnxruntime_pybind11_state") and name.endswith(".pyd")
    ] if os.path.isdir(os.path.join(ocr_root, "onnxruntime", "capi")) else []
    if not state_extensions:
        ERRORS.append("缺少 ONNX Runtime Python CPU 扩展")


def unmarshal(obj):
    return marshal.loads(obj) if isinstance(obj, bytes) else obj


def module_code(module):
    raw = extract_pyz_entry(pyz_data, pyz_toc[module])
    return marshal.loads(raw)


def module_codes(module):
    """取一个模块的代码对象；模块是包时连同全部子模块一起取。

    macroflow.ui.app 与 macroflow.ui.dialogs 都是按功能拆开的包（app：mixin +
    constants / base / summaries / startup；dialogs：base / helpers / segments /
    module_objects / actions / recognition / app_dialogs），符号与常量散在各子
    模块里，所以按包校验时要取并集。
    """
    names = [key for key in pyz_toc if key == module or key.startswith(module + ".")]
    if module not in names:
        names.append(module)
    return [module_code(key) for key in names if key in pyz_toc]


# Studio uses Qt. The standalone Runner still has a separate Tk entry.
ENTRY_NAME = "runner_main" if IS_RUNNER else "__main__"
entry_names = set(names_of(unmarshal(archive.extract(ENTRY_NAME))))
expected_entry = ({"MacroFlowRunner", "run_application", "macroflow.ui.app.runner"} if IS_RUNNER
                  else {"main", "macroflow.ui.qt"})
if not expected_entry.issubset(entry_names):
    ERRORS.append(f"Entry {ENTRY_NAME} does not dispatch to the expected client")
qt_files = ("Qt6Core.dll", "Qt6Gui.dll", "Qt6Widgets.dll", "platforms/qwindows.dll")
if args.protected and not IS_RUNNER:
    shipped_wheels = sorted(name for name in pyz_toc
                           if name.split(".", 1)[0].casefold() in EXTERNAL_RELEASE_PACKAGES)
    shipped_files = sorted(name for name in available_files if is_external_release_file(name))
    if shipped_wheels or shipped_files:
        ERRORS.append(f"公开包仍包含用户另装依赖：{(shipped_wheels + shipped_files)[:10]}")
    source_suffixes = {".py", ".pyw", ".pyi", ".pyx", ".c", ".cpp", ".js", ".mjs"}
    app_sources = sorted(name for name in available_files if name.startswith("macroflow/")
                         and Path(name).suffix in source_suffixes)
    if app_sources:
        ERRORS.append(f"公开包包含独立的 MacroFlow 源码文件：{app_sources[:10]}")
    if "pyi_rth_pyside6" not in archive_names:
        ERRORS.append("缺少 PySide6 的 Windows wheel 布局启动钩子")
    qt_files = ()
client_files = ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "_tcl_data/init.tcl", "_tk_data/tk.tcl") if IS_RUNNER else qt_files
qt_control_assets = () if IS_RUNNER else tuple(
    f"macroflow/ui/assets/{name}" for name in ("check.svg", "partial-check.svg", "down.svg"))
for suffix in (*client_files, *qt_control_assets):
    if not any(name.endswith(suffix.lower()) for name in available_files):
        ERRORS.append(f"Missing client runtime or resource: {suffix}")
builtin_entry = "main.pyc" if args.protected else "main.py"
for asset in ("macroflow/assets/native/version_proxy.dll",
              "macroflow/builtin_plugins/microclient_tools/plugin.json",
              f"macroflow/builtin_plugins/microclient_tools/{builtin_entry}",
              "macroflow/builtin_plugins/microclient_tools/config.json",
              "macroflow/builtin_plugins/microclient_cache/plugin.json",
              f"macroflow/builtin_plugins/microclient_cache/{builtin_entry}"):
    if asset not in available_files:
        ERRORS.append(f"缺少内置插件或代理资源：{asset}")
for catalog in ("adventure_catalog.json", "adventure_sweep_catalog.json",
                "forever_land_catalog.json.gz", "homeland_catalog.json",
                "rift_dispatch_catalog.json", "role_outfit_catalog.json", "season_weekly_catalog.json",
                "warehouse_catalog.json.gz"):
    if f"macroflow/execution/{catalog}" not in available_files:
        ERRORS.append(f"缺少运行所需目录数据：{catalog}")

# 版本号随主窗口包一起校验。
if EXPECT_VERSION not in {
        lit for code in module_codes("macroflow.ui.app") for lit in literals_of(code)}:
    ERRORS.append(f"macroflow.ui.app 缺少 APP_VERSION 常量 {EXPECT_VERSION}")

expected_symbols = EXPECT_SYMBOLS
if IS_RUNNER:
    expected_symbols = {module: symbols for module, symbols in EXPECT_SYMBOLS.items()
                        if not module.startswith("macroflow.ui.qt.") and module != "macroflow.services.recovery"}
    expected_symbols.update(RUNNER_SYMBOLS)
for module, symbols in expected_symbols.items():
    names = [name for code in module_codes(module) for name in names_of(code)]
    for symbol in symbols:
        if symbol not in names:
            ERRORS.append(f"{module} 缺少符号 {symbol}")

EXPECTED_LITERALS = {'macroflow.core.storage': ['modified_at',
                            'workflow_global',
                            'script_global',
                            'number',
                            'workflow_templates.migrated.json',
                            'wait_text_absent',
                            'ocr_offset_up',
                            'ocr_offset_down',
                            'ocr_offset_left',
                            'ocr_offset_right'],
 'macroflow.execution.player': ['key_sequence',
                                'expected_number',
                                'number',
                                'wait_text_absent',
                                'ocr_offset_up',
                                'ocr_offset_down',
                                'ocr_offset_left',
                                'ocr_offset_right'],
 'macroflow.ui.qt.theme': ['check.svg', 'partial-check.svg', 'down.svg']}
for module, expected_literals in EXPECTED_LITERALS.items():
    if IS_RUNNER and module == "macroflow.ui.qt.theme":
        continue
    literals = {lit for code in module_codes(module) for lit in literals_of(code)}
    for expected in expected_literals:
        if expected not in literals:
            ERRORS.append(f"{module} 缺少分类常量 {expected}")
if ERRORS:
    print("验证失败：")
    for error in ERRORS:
        print(" -", error)
    sys.exit(1)
print(f"OK：版本 {EXPECT_VERSION}，GUI 子系统、序数 380、所有符号与游戏级输入锁检查通过")
if args.protected:
    print("OK：原生保护模块通过检查：" + ", ".join(protected_modules))
