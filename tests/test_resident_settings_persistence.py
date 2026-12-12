"""Resident buttons share the live settings without creating any Qt widgets."""
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.services import resident_services
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.pages.plugins import PluginsPage
from tests.test_resident_services import FakeGuard, FakeToolsGuard


class ResidentSettingsPersistenceTests(unittest.TestCase):
    services = (
        ("microclient_tools", resident_services.TOOLS_KEY),
        ("microclient_cache", resident_services.CACHE_GUARD_KEY),
    )

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        settings_path = patch.object(storage, "SETTINGS_PATH", self.root / "app_settings.json")
        settings_path.start()
        self.addCleanup(settings_path.stop)
        closer = patch.object(resident_services, "_force_close_client", return_value=0)
        closer.start()
        self.addCleanup(closer.stop)
        self.addCleanup(resident_services.reset_guard, None)
        self.addCleanup(resident_services.reset_tools_guard, None)

    def new_guards(self):
        tools = FakeToolsGuard()
        cache = FakeGuard()
        resident_services.reset_tools_guard(tools)
        resident_services.reset_guard(cache)
        return tools, cache

    def new_page(self, service_id, installed=False):
        self.new_guards()
        key = dict(self.services)[service_id]
        storage.save_app_settings({"unrelated": {"value": "keep"}, key: installed})
        settings = storage.load_app_settings()
        # A disk reload would lose this current-session edit.
        settings["session_edit"] = "keep"
        context = SimpleNamespace(
            settings=settings,
            bound_window=None,
            playback=SimpleNamespace(player=SimpleNamespace()),
            hotkey_playback=SimpleNamespace(player=SimpleNamespace()),
            log=Mock(),
        )
        page = SimpleNamespace(context=context, banner=SimpleNamespace(show_message=Mock()),
                               _reload_external=Mock())
        plugin = SimpleNamespace(name=service_id, resident_service=service_id,
                                 path=self.root, settings=None)
        return page, plugin, resident_services.service(service_id)

    def save_context(self, page):
        AppContext.save_settings(page.context)

    def test_install_survives_context_save_and_fresh_guard_restore(self):
        for service_id, key in self.services:
            with self.subTest(service=service_id):
                page, plugin, service = self.new_page(service_id)
                settings = page.context.settings
                unrelated = settings["unrelated"]
                PluginsPage._toggle_resident(page, plugin, service)
                self.assertTrue(storage.load_app_settings().get(key))
                self.save_context(page)
                self.assertTrue(storage.load_app_settings().get(key),
                                "Context.save_settings erased the just-installed resident flag")
                self.assertIs(page.context.settings, settings)
                self.assertIs(settings["unrelated"], unrelated)
                self.assertEqual(settings["session_edit"], "keep")
                self.assertTrue(settings.get(key))
                self.assertEqual(page.banner.show_message.call_args.args[1], "success")
                self.new_guards()
                fresh = storage.load_app_settings()
                self.assertTrue(service["installed"](fresh))
                self.assertTrue(service["ensure"](plugin, fresh))
                # The close path saves the same settings again.
                self.save_context(page)
                self.assertTrue(storage.load_app_settings().get(key))

    def test_uninstall_survives_context_save_without_restoring_guard(self):
        for service_id, key in self.services:
            with self.subTest(service=service_id):
                page, plugin, service = self.new_page(service_id, installed=True)
                settings = page.context.settings
                unrelated = settings["unrelated"]
                PluginsPage._toggle_resident(page, plugin, service)
                self.assertFalse(storage.load_app_settings().get(key))
                self.save_context(page)
                self.assertFalse(storage.load_app_settings().get(key),
                                 "Context.save_settings revived the uninstalled resident flag")
                self.assertIs(page.context.settings, settings)
                self.assertIs(settings["unrelated"], unrelated)
                self.assertEqual(settings["session_edit"], "keep")
                self.assertFalse(settings.get(key))
                self.assertEqual(page.banner.show_message.call_args.args[1], "info")
                tools, cache = self.new_guards()
                fresh = storage.load_app_settings()
                self.assertFalse(service["installed"](fresh))
                self.assertFalse(service["ensure"](plugin, fresh))
                self.assertEqual(tools.started, 0)
                self.assertEqual(cache.start_calls, 0)

    def test_write_failure_keeps_live_and_stored_flags_and_reports_error(self):
        for service_id, key in self.services:
            for installed in (False, True):
                with self.subTest(service=service_id, installed=installed):
                    page, plugin, service = self.new_page(service_id, installed)
                    settings = page.context.settings
                    original = dict(settings)
                    before = storage.SETTINGS_PATH.read_bytes()
                    with patch.object(storage, "_write_json", side_effect=OSError("disk full")):
                        PluginsPage._toggle_resident(page, plugin, service)
                    self.assertIs(page.context.settings, settings)
                    self.assertEqual(settings, original)
                    self.assertEqual(storage.SETTINGS_PATH.read_bytes(), before)
                    self.assertEqual(page.banner.show_message.call_args.args[1], "error")
                    self.save_context(page)
                    self.assertEqual(bool(storage.load_app_settings().get(key)), installed)

    def test_failed_tools_apply_keeps_flags_and_reports_error(self):
        for installed in (False, True):
            with self.subTest(installed=installed):
                page, plugin, service = self.new_page("microclient_tools", installed)
                tools = resident_services.tools_guard()
                if installed:
                    tools.undone_result = {"proxy_present": True, "reason": "locked"}
                    action = patch.object(tools, "undo_install", return_value=tools.undone_result)
                else:
                    action = patch.object(tools, "apply_install", side_effect=OSError("locked"))
                original = dict(page.context.settings)
                before = storage.SETTINGS_PATH.read_bytes()
                with action:
                    PluginsPage._toggle_resident(page, plugin, service)
                self.assertEqual(page.context.settings, original)
                self.assertEqual(storage.SETTINGS_PATH.read_bytes(), before)
                self.assertEqual(page.banner.show_message.call_args.args[1], "error")

    def test_custom_saver_publishes_to_shared_settings_only_after_success(self):
        for service_id, key in self.services:
            for installed in (False, True):
                with self.subTest(service=service_id, installed=installed):
                    page, plugin, service = self.new_page(service_id, installed)
                    settings = page.context.settings
                    action = service["uninstall" if installed else "install"]
                    original = dict(settings)
                    with self.assertRaisesRegex(OSError, "disk full"):
                        action(plugin, settings, save=Mock(side_effect=OSError("disk full")))
                    self.assertEqual(settings, original)
                    saved = []

                    def save(updated):
                        self.assertEqual(settings, original)
                        storage.save_app_settings(updated)
                        saved.append(updated)

                    result = action(plugin, settings, save=save)
                    self.assertIs(page.context.settings, settings)
                    self.assertEqual(result["installed"], not installed)
                    self.assertEqual(settings[key], not installed)
                    self.assertEqual(storage.load_app_settings()[key], not installed)
                    self.assertEqual(saved, [{**original, key: not installed}])


if __name__ == "__main__":
    unittest.main()
