from pathlib import Path
import re
import unittest


RECIPE = Path(__file__).resolve().parents[1] / "tools" / "windows-installer.iss"


class WindowsInstallerTests(unittest.TestCase):
    def test_wizard_installs_to_a_selectable_directory_without_launching_the_app(self):
        recipe = RECIPE.read_text(encoding="utf-8-sig")
        self.assertIn("PrivilegesRequired=lowest", recipe)
        self.assertIn("MinVersion=10.0.17763", recipe)
        self.assertIn("DisableDirPage=no", recipe)
        self.assertIn("Tasks: desktopicon", recipe)
        for unsafe_section in ("[Run]", "[InstallDelete]", "[UninstallDelete]"):
            self.assertNotIn(unsafe_section, recipe)

    def test_paths_longer_than_the_runtime_can_install_fail_before_download(self):
        recipe = RECIPE.read_text(encoding="utf-8-sig")
        self.assertIn("Length(WizardDirValue) <= 90", recipe)
        preflight = recipe.split("function PrepareToInstall", 1)[1]
        self.assertLess(preflight.index("if not InstallPathFits"), preflight.index("DownloadPage.Download"))

    def test_each_external_runtime_is_hash_verified_before_extraction(self):
        recipe = RECIPE.read_text(encoding="utf-8-sig")
        downloads = re.findall(
            r"DownloadPage\.Add\(\s*'https://files\.pythonhosted\.org/[^']+\.whl',\s*"
            r"'([^']+\.zip)',\s*'([0-9a-f]{64})'\)", recipe,
        )
        expected = {
            "pyside6-essentials-6.12.0.zip": "c9a95102aa23c1f86516a30d5a9be37552d324eee7e567eb7508973f1218cb42",
            "shiboken6-6.12.0.zip": "a1906cb8116869178c64b6bab52623bbc8b4ceed7b30bfc3c9aa0f6e67f6438e",
            "pynput-1.8.2.zip": "8cc38cf13a6ab2749cb375678be8a0fd705d7ce49c8001ff5db4007a723bbef1",
        }
        self.assertEqual(dict(downloads), expected)
        preflight = recipe.split("function PrepareToInstall", 1)[1]
        self.assertIn("DownloadPage.Download", preflight)
        self.assertIn("Result := 'Required runtime download failed.", preflight)
        for name in expected:
            self.assertRegex(recipe, rf'Source: "{{tmp}}\\{re.escape(name)}"; '
                                    r'DestDir: "{app}\\_internal";[^\n]+extractarchive')
