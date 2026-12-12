import hashlib
import os
from pathlib import Path
import struct
import sys
import unittest

from macroflow.execution.native_plugin import NativePluginError, ZeusLegacyPlugin


_REAL_PLUGIN_SHA256 = "6bd372ac1b7dc00af372c8cc5e719dcb9f7cc0835afce7ca487ca2300af1b314"


@unittest.skipUnless(os.name == "nt", "ZeusTool legacy DLLs require Windows")
class ZeusLegacyPluginTests(unittest.TestCase):
    def test_requires_x86_before_loading_dll(self):
        if struct.calcsize("P") == 4:
            self.skipTest("requires a 64-bit parent Python")

        with self.assertRaisesRegex(NativePluginError, "32 位"):
            with ZeusLegacyPlugin("no-such-plugin.dll", python32=sys.executable):
                self.fail("64-bit worker accepted a ZeusTool plugin")

    def test_calls_real_x86_plugin_in_a_child(self):
        python32 = os.environ.get("MACROFLOW_ZEUS_TEST_PYTHON32")
        sample_path = os.environ.get("MACROFLOW_ZEUS_TEST_DLL")
        if not (python32 and sample_path):
            self.skipTest("set MACROFLOW_ZEUS_TEST_PYTHON32 and MACROFLOW_ZEUS_TEST_DLL")

        sample = Path(sample_path)
        self.assertEqual(hashlib.sha256(sample.read_bytes()).hexdigest(), _REAL_PLUGIN_SHA256)
        with ZeusLegacyPlugin(sample, python32=python32) as plugin:
            worker = plugin._process
            self.assertNotEqual(worker.pid, os.getpid())
            self.assertEqual(plugin.metadata(), ("傻居时间显示", "94ae10c5e332f13624f4e15fbd9990c4"))
            self.assertEqual(plugin.status(), 0)
            self.assertEqual(plugin.set_enabled(True), 1)
            self.assertEqual(plugin.status(), 1)
            plugin.set_work_info((1, 2, 3, 4, 5, 0xFFFFFFFF), "本地验收")
            self.assertEqual(plugin.set_enabled(False), 0)
            self.assertEqual(plugin.status(), 0)
        self.assertEqual(worker.returncode, 0)
