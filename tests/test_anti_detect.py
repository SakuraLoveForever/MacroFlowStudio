"""反检测层的后台测试：代理 DLL 校验/安装/解除/守卫配置/抖动，全部不加载 DLL。"""
import random
import struct
import tempfile
import unittest
from pathlib import Path

from macroflow.execution import anti_detect


def fake_proxy(exports=anti_detect.VERSION_DLL_EXPORTS, machine=0x8664, dll=True):
    """Minimal PE image: MZ + PE\0\0 + machine/characteristics + NUL-terminated export names."""
    header = bytearray(0x200)
    header[0:2] = b"MZ"
    struct.pack_into("<I", header, 0x3C, 0x80)
    header[0x80:0x84] = b"PE\0\0"
    struct.pack_into("<H", header, 0x84, machine)
    struct.pack_into("<H", header, 0x80 + 22, 0x2000 if dll else 0x0100)
    body = b"".join(name.encode() + b"\x00" for name in exports)
    return bytes(header) + body + b"guard code placeholder"


class VerifyProxyTests(unittest.TestCase):
    def test_good_proxy_has_every_export(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "version.dll"
            path.write_bytes(fake_proxy())
            result = anti_detect.verify_proxy_dll(path)
        self.assertTrue(result["ok"])
        self.assertTrue(result["x64"])
        self.assertTrue(result["dll"])
        self.assertEqual(result["missing_exports"], [])
        self.assertEqual(len(result["sha256"]), 64)

    def test_missing_export_is_reported(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "version.dll"
            path.write_bytes(fake_proxy(anti_detect.VERSION_DLL_EXPORTS[:-1]))
            result = anti_detect.verify_proxy_dll(path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["missing_exports"], ["VerQueryValueW"])

    def test_x86_image_is_accepted_as_the_32_bit_proxy(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "version.dll"
            path.write_bytes(fake_proxy(machine=0x014C))
            result = anti_detect.verify_proxy_dll(path)
        self.assertTrue(result["ok"])
        self.assertTrue(result["x86"])
        self.assertFalse(result["x64"])
        self.assertEqual(result["arch"], "x86")

    def test_other_machines_are_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "version.dll"
            path.write_bytes(fake_proxy(machine=0xAA64))
            result = anti_detect.verify_proxy_dll(path)
        self.assertFalse(result["ok"])
        self.assertEqual(result["arch"], "")

    def test_exe_instead_of_dll_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "version.dll"
            path.write_bytes(fake_proxy(dll=False))
            result = anti_detect.verify_proxy_dll(path)
        self.assertFalse(result["ok"])
        self.assertFalse(result["dll"])

    def test_non_pe_and_missing_files_are_rejected(self):
        self.assertFalse(anti_detect.verify_proxy_dll(None)["ok"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "version.dll"
            path.write_bytes(b"not a pe at all")
            self.assertIn("MZ", anti_detect.verify_proxy_dll(path)["reason"])
            self.assertFalse(anti_detect.verify_proxy_dll(Path(folder) / "absent.dll")["ok"])


class InstallProxyTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.client = Path(self.folder.name) / "MicroClient64"
        self.client.mkdir()
        self.origin = self.client / "version.dll"
        self.origin.write_bytes(b"original system proxy bytes")
        self.source = Path(self.folder.name) / "built" / "version.dll"
        self.source.parent.mkdir()
        self.source.write_bytes(fake_proxy())

    def test_install_backs_up_the_original_and_reports_installed(self):
        result = anti_detect.install_proxy(self.client, self.source)
        self.assertTrue(result["ok"])
        self.assertTrue(result["backup"].endswith("version.dll.orig"))
        self.assertEqual((self.client / "version.dll.orig").read_bytes(), b"original system proxy bytes")
        self.assertEqual((self.client / "version.dll").read_bytes(), fake_proxy())
        self.assertTrue(result["status"]["installed"])

    def test_second_install_keeps_the_first_backup(self):
        anti_detect.install_proxy(self.client, self.source)
        anti_detect.install_proxy(self.client, self.source)
        self.assertEqual((self.client / "version.dll.orig").read_bytes(), b"original system proxy bytes")

    def test_install_rejects_an_unverified_dll(self):
        self.source.write_bytes(b"junk")
        result = anti_detect.install_proxy(self.client, self.source)
        self.assertFalse(result["ok"])
        self.assertEqual((self.client / "version.dll").read_bytes(), b"original system proxy bytes")

    def test_install_without_directory_is_rejected(self):
        self.assertFalse(anti_detect.install_proxy(None, self.source)["ok"])

    def test_uninstall_restores_the_original_file(self):
        anti_detect.install_proxy(self.client, self.source)
        result = anti_detect.uninstall_proxy(self.client)
        self.assertTrue(result["ok"])
        self.assertTrue(result["restored"])
        self.assertEqual((self.client / "version.dll").read_bytes(), b"original system proxy bytes")
        self.assertFalse((self.client / "version.dll.orig").exists())

    def test_uninstall_without_backup_only_removes_the_proxy(self):
        anti_detect.install_proxy(self.client, self.source)
        (self.client / "version.dll.orig").unlink()
        result = anti_detect.uninstall_proxy(self.client)
        self.assertTrue(result["ok"])
        self.assertTrue(result["removed"])
        self.assertFalse(result["restored"])
        self.assertFalse((self.client / "version.dll").exists())

    def test_status_of_empty_and_missing_directories(self):
        empty = Path(self.folder.name) / "empty"
        empty.mkdir()
        self.assertFalse(anti_detect.proxy_status(empty)["installed"])
        self.assertFalse(anti_detect.proxy_status(empty)["present"])
        self.assertFalse(anti_detect.proxy_status(Path(self.folder.name) / "nope")["installed"])


class GuardIniTests(unittest.TestCase):
    def test_defaults_are_written_in_a_stable_order(self):
        with tempfile.TemporaryDirectory() as folder:
            path = anti_detect.write_guard_ini(folder)
            text = Path(path).read_text(encoding="utf-8")
        self.assertTrue(text.startswith("[guard]\n"))
        for key in anti_detect.GUARD_DEFAULTS:
            self.assertIn(f"{key}=", text)
        self.assertIn("skip_timer_ms=6000", text)
        self.assertIn("hide_scaling=1", text)
        self.assertIn("hide_chat=1", text)
        self.assertIn("dpi=96", text)

    def test_unknown_keys_are_dropped_and_numbers_clamped(self):
        with tempfile.TemporaryDirectory() as folder:
            path = anti_detect.write_guard_ini(folder, {
                "block_exit": 0, "skip_timer_ms": -5, "keepalive_ms": 1, "bogus": "x"})
            text = Path(path).read_text(encoding="utf-8")
        self.assertIn("block_exit=0", text)
        self.assertIn("skip_timer_ms=0", text)
        self.assertIn("keepalive_ms=200", text)
        self.assertNotIn("bogus", text)

    def test_scaling_override_values_are_clamped(self):
        with tempfile.TemporaryDirectory() as folder:
            path = anti_detect.write_guard_ini(folder, {"hide_scaling": 0, "hide_chat": 0, "dpi": 9999})
            text = Path(path).read_text(encoding="utf-8")
        self.assertIn("hide_scaling=0", text)
        self.assertIn("hide_chat=0", text)
        self.assertIn("dpi=480", text)

    def test_writing_without_directory_raises(self):
        with self.assertRaises(ValueError):
            anti_detect.write_guard_ini(None)


class GuardStealthDefaultsTests(unittest.TestCase):
    def test_logging_is_off_by_default_and_module_cloak_is_on(self):
        self.assertEqual(anti_detect.GUARD_DEFAULTS["verbose"], 0)
        self.assertEqual(anti_detect.GUARD_DEFAULTS["hide_module"], 1)
        with tempfile.TemporaryDirectory() as folder:
            text = Path(anti_detect.write_guard_ini(folder)).read_text(encoding="utf-8")
        self.assertIn("verbose=0", text)
        self.assertIn("hide_module=1", text)


class JitterTests(unittest.TestCase):
    def test_zero_ratio_returns_the_base(self):
        self.assertEqual(anti_detect.jitter_ms(1000, 0), 1000.0)

    def test_seeded_spread_stays_inside_the_ratio(self):
        rng = random.Random(7)
        for _ in range(50):
            value = anti_detect.jitter_ms(1000, 0.3, rng)
            self.assertGreaterEqual(value, 700.0)
            self.assertLessEqual(value, 1300.0)

    def test_negative_and_invalid_bases_raise(self):
        with self.assertRaises(ValueError):
            anti_detect.jitter_ms(-1)
        with self.assertRaises(ValueError):
            anti_detect.jitter_ms("x")


BUILT_PROXY = Path(__file__).resolve().parent.parent / ".tmp" / "version_proxy" / "build" / "version.dll"


class BuiltProxyTests(unittest.TestCase):
    @unittest.skipUnless(BUILT_PROXY.is_file(), "version.dll 代理尚未构建（tools/version_proxy/build.ps1）")
    def test_built_tool_output_verifies_as_a_proxy(self):
        result = anti_detect.verify_proxy_dll(BUILT_PROXY)
        self.assertTrue(result["ok"], result.get("missing_exports"))
        self.assertTrue(result["x64"])


class ShippedProxyTests(unittest.TestCase):
    def test_shipped_x64_and_x86_proxies_verify_with_their_architecture(self):
        native = Path(__file__).resolve().parent.parent / "src" / "macroflow" / "assets" / "native"
        for name, arch in (("version_proxy.dll", "x64"), ("version_proxy_x86.dll", "x86")):
            with self.subTest(name=name):
                path = native / name
                self.assertTrue(path.is_file(), name)
                result = anti_detect.verify_proxy_dll(path)
                self.assertTrue(result["ok"], result.get("missing_exports"))
                self.assertEqual(result["arch"], arch)
                self.assertEqual(result["missing_exports"], [])


if __name__ == '__main__':
    unittest.main()
