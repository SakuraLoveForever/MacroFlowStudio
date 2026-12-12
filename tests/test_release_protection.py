from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest

from tools.release_protection import (
    PROTECTED_MODULES, extension_name, externalize_release_dependencies, freeze_native_modules,
)


class ReleaseProtectionTests(unittest.TestCase):
    def test_replaces_protected_bytecode_and_retains_other_modules(self):
        pure = [(module, f"{module}.py", "PYMODULE") for module in PROTECTED_MODULES]
        other = ("macroflow.core.models", "models.py", "PYMODULE")
        analysis = SimpleNamespace(pure=[*pure, other], binaries=[])
        with TemporaryDirectory() as temp:
            native = Path(temp)
            for module in PROTECTED_MODULES:
                path = native / extension_name(module)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch()

            freeze_native_modules(analysis, native)

        self.assertEqual(analysis.pure, [other])
        self.assertEqual(
            [entry[0] for entry in analysis.binaries],
            [extension_name(module) for module in PROTECTED_MODULES],
        )

    def test_missing_extension_aborts_without_partial_replacement(self):
        pure = [(module, f"{module}.py", "PYMODULE") for module in PROTECTED_MODULES]
        analysis = SimpleNamespace(pure=pure[:], binaries=[])
        with TemporaryDirectory() as temp, self.assertRaisesRegex(RuntimeError, "缺少原生模块"):
            freeze_native_modules(analysis, Path(temp))
        self.assertEqual(analysis.pure, pure)
        self.assertEqual(analysis.binaries, [])

    def test_release_leaves_external_wheel_modules_and_aliased_dlls_to_the_user(self):
        other = ("macroflow.input.recorder", "recorder.py", "PYMODULE")
        analysis = SimpleNamespace(
            pure=[("pynput", "pynput/__init__.py", "PYMODULE"),
                  ("PySide6.support", "support.py", "PYMODULE"), other],
            datas=[(r"pynput-1.8.2.dist-info\licenses\COPYING.LGPL", "license", "DATA"),
                   ("macroflow/ui/assets/rem-portrait.png", "image.png", "DATA")],
            binaries=[("Qt6Core.dll", "Qt6Core.dll", "BINARY"),
                      ("libEGL.dll", r"site-packages\PySide6\libEGL.dll", "BINARY"),
                      ("icuuc.dll", r"host-tools\icuuc.dll", "BINARY"),
                      ("icudt78.dll", r"host-tools\icudt78.dll", "BINARY"),
                      ("shiboken6.abi3.dll", "shiboken6.abi3.dll", "BINARY"),
                      ("python313.dll", "python313.dll", "BINARY")],
        )
        externalize_release_dependencies(analysis)
        self.assertEqual(analysis.pure, [other])
        self.assertEqual(analysis.datas, [("macroflow/ui/assets/rem-portrait.png", "image.png", "DATA")])
        self.assertEqual(analysis.binaries, [("python313.dll", "python313.dll", "BINARY")])
