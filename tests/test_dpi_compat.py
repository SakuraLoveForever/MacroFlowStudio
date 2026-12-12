"""DPI 兼容层：脏标记合并/移除、注册表写入可回滚，全部用假注册表验证。"""
import unittest

from macroflow.execution import dpi_compat


class FakeRegistry:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key_path, name):
        return self.data.get((key_path, name))

    def set(self, key_path, name, value):
        self.data[(key_path, name)] = value

    def delete(self, key_path, name):
        return self.data.pop((key_path, name), None) is not None


class FlagTests(unittest.TestCase):
    def test_merge_keeps_existing_tokens(self):
        self.assertEqual(dpi_compat.merge_flags("~ RUNASADMIN", dpi_compat.DPI_UNAWARE),
                         "~ RUNASADMIN DPIUNAWARE")
        self.assertEqual(dpi_compat.merge_flags("~ DPIUNAWARE", dpi_compat.DPI_UNAWARE),
                         "~ DPIUNAWARE")

    def test_remove_returns_empty_when_last_flag(self):
        self.assertEqual(dpi_compat.remove_flag("~ DPIUNAWARE", dpi_compat.DPI_UNAWARE), "")
        self.assertEqual(dpi_compat.remove_flag("~ DPIUNAWARE RUNASADMIN", dpi_compat.DPI_UNAWARE),
                         "~ RUNASADMIN")

    def test_paths_are_normalized(self):
        self.assertEqual(dpi_compat.normalize_path(r"  C:\a\MicroClient.exe\ "), r"C:\a\MicroClient.exe")


class ApplyTests(unittest.TestCase):
    def setUp(self):
        self.registry = FakeRegistry()

    def test_apply_writes_layers_value(self):
        result = dpi_compat.apply_dpi_compat(r"C:\Wooduan\MicroClient64\MicroClient.exe",
                                             registry=self.registry)
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        stored = self.registry.data[(dpi_compat.LAYERS_KEY, r"C:\Wooduan\MicroClient64\MicroClient.exe")]
        self.assertEqual(stored, "~ DPIUNAWARE")

    def test_apply_is_idempotent(self):
        exe = r"C:\w\MicroClient.exe"
        dpi_compat.apply_dpi_compat(exe, registry=self.registry)
        second = dpi_compat.apply_dpi_compat(exe, registry=self.registry)
        self.assertFalse(second["changed"])

    def test_remove_restores_previous_flags(self):
        exe = r"C:\w\MicroClient.exe"
        self.registry.data[(dpi_compat.LAYERS_KEY, exe)] = "~ RUNASADMIN DPIUNAWARE"
        result = dpi_compat.remove_dpi_compat(exe, registry=self.registry)
        self.assertTrue(result["changed"])
        self.assertEqual(self.registry.data[(dpi_compat.LAYERS_KEY, exe)], "~ RUNASADMIN")

    def test_remove_deletes_key_when_nothing_left(self):
        exe = r"C:\w\MicroClient.exe"
        self.registry.data[(dpi_compat.LAYERS_KEY, exe)] = "~ DPIUNAWARE"
        dpi_compat.remove_dpi_compat(exe, registry=self.registry)
        self.assertNotIn((dpi_compat.LAYERS_KEY, exe), self.registry.data)

    def test_missing_entry_is_a_no_op(self):
        result = dpi_compat.remove_dpi_compat(r"C:\w\MicroClient.exe", registry=self.registry)
        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])

    def test_empty_path_is_rejected(self):
        self.assertFalse(dpi_compat.apply_dpi_compat("", registry=self.registry)["ok"])
        self.assertFalse(dpi_compat.remove_dpi_compat(None, registry=self.registry)["ok"])

    def test_status_reports_the_stored_value(self):
        exe = r"C:\w\MicroClient.exe"
        self.assertFalse(dpi_compat.dpi_compat_status(exe, registry=self.registry)["enabled"])
        dpi_compat.apply_dpi_compat(exe, registry=self.registry)
        status = dpi_compat.dpi_compat_status(exe, registry=self.registry)
        self.assertTrue(status["enabled"])
        self.assertIn("DPI", status["value"])


    def test_status_only_counts_our_dpi_flags(self):
        exe = r"C:\w\WDlauncher.exe"
        self.registry.data[(dpi_compat.LAYERS_KEY, exe)] = "~ PERPROCESSSYSTEMDPIFORCEOFF"
        status = dpi_compat.dpi_compat_status(exe, registry=self.registry)
        self.assertFalse(status["enabled"])
        self.assertEqual(status["other_tokens"], ["PERPROCESSSYSTEMDPIFORCEOFF"])
        dpi_compat.apply_dpi_compat(exe, registry=self.registry)
        status = dpi_compat.dpi_compat_status(exe, registry=self.registry)
        self.assertTrue(status["enabled"])
        self.assertTrue(status["dpi_unaware"])
        self.assertEqual(status["other_tokens"], ["PERPROCESSSYSTEMDPIFORCEOFF"])


if __name__ == "__main__":
    unittest.main()
