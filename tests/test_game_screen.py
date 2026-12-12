"""画面模式：Unity 注册表与 DPI 兼容层一起切换。"""
import unittest

from macroflow.execution import dpi_compat, game_screen


class FakeRegistry:
    def __init__(self, data=None):
        self.data = dict(data or {})

    def get(self, key_path, name):
        return self.data.get((key_path, name))

    def set(self, key_path, name, value):
        self.data[(key_path, name)] = value

    def delete(self, key_path, name):
        return self.data.pop((key_path, name), None) is not None

    def subkeys(self, key_path):
        prefix = key_path + "\\"
        return sorted({key[len(prefix):] for key, _name in self.data
                       if key.startswith(prefix) and "\\" not in key[len(prefix):]})

    def set_dword(self, key_path, name, value):
        self.data[(key_path, name)] = int(value)


KEY = game_screen.WOODUAN_ROOT + "\\生死狙击微端"


class DisplayModeTests(unittest.TestCase):
    def registry(self, native=0):
        return FakeRegistry({
            (KEY, game_screen.NATIVE_SUFFIX): native,
            (KEY, game_screen.WIDTH_SUFFIX): 1260,
            (KEY, game_screen.HEIGHT_SUFFIX): 840,
            (KEY, game_screen.FULLSCREEN_SUFFIX): 1,
        })

    def test_reads_the_current_mode(self):
        self.assertEqual(game_screen.read_screen_mode(self.registry(0))["mode"], "stretch")
        self.assertEqual(game_screen.read_screen_mode(self.registry(1))["mode"], "native")

    def test_switch_to_native_clears_dpi_layer(self):
        registry = self.registry(0)
        calls = []
        result = game_screen.apply_screen_mode(
            "native", exes=["C:/c/MicroClient.exe"], registry=registry,
            dpi_apply=lambda exe: calls.append(("apply", exe)) or {"ok": True},
            dpi_remove=lambda exe: calls.append(("remove", exe)) or {"changed": True})
        self.assertTrue(result["ok"])
        self.assertEqual(registry.get(KEY, game_screen.NATIVE_SUFFIX), 1)
        self.assertEqual(calls[0][0], "remove")

    def test_switch_to_stretch_sets_size_and_dpi_layer(self):
        registry = self.registry(1)
        calls = []
        game_screen.apply_screen_mode(
            "stretch", exes=["C:/c/MicroClient.exe"], registry=registry,
            dpi_apply=lambda exe: calls.append(("apply", exe)) or {"ok": True},
            dpi_remove=lambda exe: calls.append(("remove", exe)) or {"changed": True})
        self.assertEqual(registry.get(KEY, game_screen.NATIVE_SUFFIX), 0)
        self.assertEqual(registry.get(KEY, game_screen.WIDTH_SUFFIX), 1260)
        self.assertEqual(registry.get(KEY, game_screen.HEIGHT_SUFFIX), 840)
        self.assertEqual(registry.get(KEY, game_screen.FULLSCREEN_SUFFIX), 1)
        self.assertEqual(calls[0][0], "apply")

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(ValueError):
            game_screen.apply_screen_mode("weird", registry=self.registry())


if __name__ == "__main__":
    unittest.main()
