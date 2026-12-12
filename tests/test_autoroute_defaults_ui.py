from copy import deepcopy
import ast
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.services.autoroute_defaults import get_defaults, save_defaults
from macroflow.ui.qt import action_editor, route_editor, script_properties_dialog, script_picker
from macroflow.ui.qt.pages import scripts, settings as settings_page


class AutorouteDefaultsUiTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temporary_root = storage.BASE_DIR / '.tmp/autoroute-defaults-20261126'
        cls.temporary_root.mkdir(parents=True, exist_ok=True)

    def test_new_navigation_uses_central_defaults_but_existing_edit_keeps_its_values(self):
        settings = {'autoroute_defaults': {'navigation': {'algorithm': 'astar', 'engage_distance': 1234}}}
        seen = []

        def dialog(parent, action, **options):
            seen.append(deepcopy(action))
            return SimpleNamespace(exec=lambda: action_editor.QDialog.Accepted, value=lambda: action)

        fake = SimpleNamespace(model=Mock(), module_objects={}, scripts=[], _insert_action=Mock(),
                               view=Mock(), _commit=Mock())
        fake.model.actions.return_value = []
        with (patch.object(storage, 'load_app_settings', return_value=settings),
              patch.object(action_editor, 'ActionDialog', side_effect=dialog)):
            action_editor.ActionListEditor.add_action(fake, 'ssjj_mojin_navigate')
        self.assertEqual(seen[-1]['engage_distance'], 1234)
        self.assertEqual(seen[-1]['algorithm'], 'astar')
        old = {'type': 'ssjj_mojin_navigate', 'map_id': 47, 'target': [], 'engage_distance': 678,
               'algorithm': 'dijkstra', 'action_id': 'old'}
        fake.view.currentIndex.return_value.row.return_value = 0
        fake.model.action_at.return_value = old
        fake.model.actions.return_value = [old]
        with (patch.object(storage, 'load_app_settings', side_effect=AssertionError('editing loaded defaults')),
              patch.object(action_editor, 'ActionDialog', side_effect=dialog)):
            action_editor.ActionListEditor.edit_selected(fake)
        self.assertEqual(seen[-1], old)

    def test_default_dialog_saves_via_profile_callback_without_writing_route_slot(self):
        action = get_defaults({})['navigation']
        apply = Mock()
        fake = SimpleNamespace(kind='ssjj_mojin_navigate', _collect=Mock(return_value=action),
                               _navigation_defaults_apply=apply, mojin_position=Mock(),
                               banner=Mock(), accept=Mock(), action={})
        fake.mojin_position.preview_active.return_value = False
        action_editor.ActionDialog._save(fake)
        apply.assert_called_once_with(action)
        fake.mojin_position.save_selected_route.assert_not_called()
        fake.accept.assert_called_once_with()

    def test_default_collection_keeps_three_flags_and_callback_rejects_invalid_numbers(self):
        values = get_defaults({})['navigation'] | {'route_slot': 2}
        settings = {}
        fake = SimpleNamespace(
            kind='ssjj_mojin_navigate', action=values, findChildren=lambda kind: [],
            mojin_position=SimpleNamespace(value=lambda: values, saved_route_drafts=lambda: None,
                                           save_selected_route=Mock(), preview_active=lambda: False),
            _navigation_defaults_apply=lambda changed: save_defaults(settings, 'navigation', changed),
            widgets={key: SimpleNamespace(isChecked=lambda: False)
                     for key in ('attack_on_route', 'attack_at_goal', 'use_weapon_skill')},
            failure_check=None, failure_editor=None, delay_spin=None, banner=Mock(), accept=Mock())
        fake._collect = lambda: action_editor.ActionDialog._collect(fake)
        with patch.object(storage, 'update_app_settings', side_effect=lambda settings, updates: settings.update(updates)):
            action_editor.ActionDialog._save(fake)
        saved = get_defaults(settings)['navigation']
        self.assertEqual(saved['route_slot'], 2)
        self.assertFalse(saved['attack_on_route'])
        self.assertFalse(saved['attack_at_goal'])
        self.assertFalse(saved['use_weapon_skill'])
        fake.mojin_position.save_selected_route.assert_not_called()
        fake.accept.assert_called_once()
        fake.accept.reset_mock()
        values['engage_distance'] = -1
        with patch.object(storage, 'update_app_settings') as write:
            action_editor.ActionDialog._save(fake)
        write.assert_not_called()
        fake.accept.assert_not_called()
        fake.banner.show_message.assert_called_once()
        fake._navigation_defaults_apply = None
        values['engage_distance'] = 4321
        with self.assertRaises(ValueError):
            action_editor.ActionDialog._collect(fake)

    def test_recorded_route_new_navigation_and_empty_property_use_defaults_only_when_new(self):
        settings = {'autoroute_defaults': {'navigation': {'engage_distance': 1234, 'algorithm': 'astar'}}}
        fake = SimpleNamespace(duration=0, inputs=[], _input_index=lambda: None, _reload=Mock(), banner=Mock())
        with patch.object(storage, 'load_app_settings', return_value=settings):
            route_editor.RouteEditor._insert(fake, 'ssjj_mojin_navigate', script_action=True)
        self.assertEqual(fake.inputs[0]['engage_distance'], 1234)
        self.assertTrue(fake.inputs[0]['route_script_action'])
        seen = []

        def dialog(parent, action, **options):
            seen.append(action)
            return SimpleNamespace(exec=lambda: action_editor.QDialog.Rejected, deleteLater=Mock())

        property_ = SimpleNamespace(name='NAVIGATION')
        prop_fake = SimpleNamespace(navigation={'NAVIGATION': {'map_id': 47, 'engage_distance': 789}},
                                    module_objects={}, _refresh_navigation=Mock())
        with (patch.object(script_properties_dialog, 'ActionDialog', side_effect=dialog),
              patch.object(storage, 'load_app_settings', side_effect=AssertionError('old property redefaulted'))):
            script_properties_dialog.ScriptPropertiesDialog._choose_navigation(prop_fake, property_)
        self.assertEqual(seen[-1]['engage_distance'], 789)
        prop_fake.navigation['NAVIGATION'] = {}
        with (patch.object(script_properties_dialog, 'ActionDialog', side_effect=dialog),
              patch.object(storage, 'load_app_settings', return_value=settings)):
            script_properties_dialog.ScriptPropertiesDialog._choose_navigation(prop_fake, property_)
        self.assertEqual(seen[-1]['engage_distance'], 1234)

    def test_settings_entries_update_one_central_profile_without_duplicate_navigation_fields(self):
        context = SimpleNamespace(settings={}, module_objects={})
        fake = SimpleNamespace(context=context)
        seen = []

        def properties_dialog(properties, apply, modules, parent, **options):
            seen.extend(property_.name for property_ in properties)
            return SimpleNamespace(exec=lambda: apply({'ROOM_PASSWORD': '444'}), deleteLater=Mock())

        def navigation_dialog(parent, action, **options):
            return SimpleNamespace(exec=lambda: options['navigation_defaults_apply'](
                action | {'engage_distance': 4321}), deleteLater=Mock())

        with (patch.object(storage, 'update_app_settings', side_effect=lambda settings, updates: settings.update(updates)),
              patch.object(script_properties_dialog, 'ScriptPropertiesDialog', side_effect=properties_dialog),
              patch.object(action_editor, 'ActionDialog', side_effect=navigation_dialog)):
            settings_page.SettingsPage._open_autoroute_defaults(fake)
            settings_page.SettingsPage._open_navigation_defaults(fake)
        self.assertEqual(len(seen), 8)
        self.assertNotIn('NAVIGATION', seen)
        self.assertEqual(get_defaults(context.settings)['script']['ROOM_PASSWORD'], '444')
        self.assertEqual(get_defaults(context.settings)['navigation']['engage_distance'], 4321)

    def test_auto_creation_cancel_writes_nothing_then_binds_map_and_loads_complete_new_source(self):
        with TemporaryDirectory(dir=self.temporary_root) as folder:
            destination = Path(folder) / 'new-route.py'
            settings = {'autoroute_defaults': {
                'script': {'ROOM_PASSWORD': '444', 'ROOM_CAMP': 2, 'BOOST_KEY_INTERVAL_MS': 250},
                'navigation': {'map_id': 47, 'node_target': 0, 'target': [1, 2, 3],
                               'network_nodes': [[1, 2, 3]], 'network_edges': [], 'engage_distance': 4321},
            }}
            context = SimpleNamespace(settings=settings, module_objects={}, open_script=Mock(), refresh_library=Mock())
            fake = SimpleNamespace(context=context, _category_dir=lambda category: Path(folder), banner=Mock())
            with (patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=('', '')),
                  patch.object(scripts, 'atomic_write') as write,
                  patch.object(scripts, 'ActionDialog') as dialog):
                self.assertFalse(scripts.ScriptsPage._new_autoroute(fake, '1', 'mainline'))
            write.assert_not_called()
            dialog.assert_not_called()
            context.open_script.assert_not_called()
            self.assertEqual(list(Path(folder).iterdir()), [])
            seen = []

            def navigation_dialog(parent, action, **options):
                seen.append(deepcopy(action))
                return SimpleNamespace(exec=lambda: scripts.QDialog.Accepted, value=lambda: action, deleteLater=Mock())

            with (patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=(str(destination), '')),
                  patch.object(scripts, 'ActionDialog', side_effect=navigation_dialog)):
                self.assertTrue(scripts.ScriptsPage._new_autoroute(fake, '1', 'mainline'))
            self.assertEqual(seen[0]['map_id'], 100001)
            self.assertEqual(seen[0]['network_nodes'], [])
            self.assertEqual(seen[0]['target'], [])
            tree = ast.parse(destination.read_text('utf-8'))
            constants = {node.targets[0].id: ast.literal_eval(node.value) for node in tree.body
                         if isinstance(node, ast.Assign)}
            self.assertEqual(constants['ROOM_PASSWORD'], '444')
            self.assertEqual(constants['ROOM_CAMP'], 2)
            self.assertEqual(constants['BOOST_KEY_INTERVAL_MS'], 250)
            self.assertEqual(constants['NAVIGATION']['engage_distance'], 4321)
            self.assertEqual(constants['NAVIGATION']['map_id'], 100001)
            context.open_script.assert_called_once_with(destination)
            context.refresh_library.assert_called_once_with()
            self.assertEqual(settings['autoroute_defaults']['navigation']['map_id'], 47)

    def test_new_script_blank_contract_and_auto_only_stage_visibility(self):
        fake = SimpleNamespace(context=SimpleNamespace(playback=Mock(running=False), recording=Mock(running=False),
                                                       new_script=Mock()),
                               category_filter=lambda: 'mainline', _confirm_discard=lambda: True,
                               _new_autoroute=Mock(return_value=True), banner=Mock())
        dialog = SimpleNamespace(exec=lambda: scripts.QDialog.Accepted, script_type='mainline',
                                 content_kind='blank', autoroute_mode='1')
        with patch.object(scripts, 'NewScriptDialog', return_value=dialog):
            self.assertTrue(scripts.ScriptsPage.new_script(fake))
            fake.context.new_script.assert_called_once_with(script_type='mainline')
            fake._new_autoroute.assert_not_called()
            dialog.content_kind = 'autoroute'
            self.assertTrue(scripts.ScriptsPage.new_script(fake))
            fake._new_autoroute.assert_called_once_with('1', 'mainline')
        stage = SimpleNamespace(content_kind='autoroute', _stage_row=Mock(), resize=Mock())
        script_picker.NewScriptDialog._content_changed(stage)
        stage._stage_row.setVisible.assert_called_with(True)
        stage.resize.assert_called_with(420, 220)
        stage.content_kind = 'blank'
        script_picker.NewScriptDialog._content_changed(stage)
        stage._stage_row.setVisible.assert_called_with(False)
        stage.resize.assert_called_with(420, 178)

    def test_stage_difficulty_override_is_local_and_new_creation_never_overwrites_old_file(self):
        with TemporaryDirectory(dir=self.temporary_root) as folder:
            context = SimpleNamespace(settings={'autoroute_defaults': {'script': {'ROOM_DIFFICULTY': 'unavailable'}}},
                                      module_objects={}, open_script=Mock())
            fake = SimpleNamespace(context=context, _category_dir=lambda category: Path(folder), banner=Mock())
            chosen = []

            def difficulty_dialog(properties, apply, *args, **options):
                chosen.extend(property_.name for property_ in properties)

                def accept():
                    apply({'ROOM_DIFFICULTY': '普通'})
                    return scripts.QDialog.Accepted

                return SimpleNamespace(exec=accept, deleteLater=Mock())

            with (patch.object(script_properties_dialog, 'ScriptPropertiesDialog', side_effect=difficulty_dialog),
                  patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=('', ''))):
                self.assertFalse(scripts.ScriptsPage._new_autoroute(fake, '1', 'mainline'))
            self.assertEqual(chosen, ['ROOM_DIFFICULTY'])
            self.assertEqual(context.settings['autoroute_defaults']['script']['ROOM_DIFFICULTY'], 'unavailable')
            old_file = Path(folder) / 'old.py'
            old_file.write_text('existing user script', encoding='utf-8')
            context.settings = {}
            with (patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=(str(old_file), '')),
                  patch.object(scripts, 'ActionDialog') as navigation):
                self.assertFalse(scripts.ScriptsPage._new_autoroute(fake, '1', 'mainline'))
            self.assertEqual(old_file.read_text('utf-8'), 'existing user script')
            context.open_script.assert_not_called()
            navigation.assert_not_called()

    def test_empty_custom_slot_template_can_be_completed_and_cancel_creates_no_document(self):
        with TemporaryDirectory(dir=self.temporary_root) as folder:
            destination = Path(folder) / 'custom.py'
            context = SimpleNamespace(settings={'autoroute_defaults': {
                'navigation': {'map_id': 100001, 'route_slot': 2}}}, module_objects={},
                open_script=Mock(), refresh_library=Mock())
            fake = SimpleNamespace(context=context, _category_dir=lambda category: Path(folder), banner=Mock())
            seen = []

            def navigation_dialog(parent, action, **options):
                seen.append(deepcopy(action))
                return SimpleNamespace(exec=lambda: scripts.QDialog.Rejected, deleteLater=Mock())

            with (patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=(str(destination), '')),
                  patch.object(scripts, 'ActionDialog', side_effect=navigation_dialog)):
                self.assertFalse(scripts.ScriptsPage._new_autoroute(fake, '1', 'mainline'))
            self.assertEqual(seen[-1]['route_slot'], 2)
            self.assertEqual(seen[-1]['network_nodes'], [])
            self.assertFalse(destination.exists())
            context.open_script.assert_not_called()

            def completed_dialog(parent, action, **options):
                completed = action | {'network_nodes': [[10, 20, 30]], 'network_edges': []}
                return SimpleNamespace(exec=lambda: scripts.QDialog.Accepted, value=lambda: completed, deleteLater=Mock())

            with (patch.object(scripts.QFileDialog, 'getSaveFileName', return_value=(str(destination), '')),
                  patch.object(scripts, 'ActionDialog', side_effect=completed_dialog)):
                self.assertTrue(scripts.ScriptsPage._new_autoroute(fake, '1', 'mainline'))
            tree = ast.parse(destination.read_text('utf-8'))
            navigation = next(ast.literal_eval(node.value) for node in tree.body
                              if isinstance(node, ast.Assign) and node.targets[0].id == 'NAVIGATION')
            self.assertEqual(navigation['route_slot'], 2)
            self.assertEqual(navigation['network_nodes'], [[10, 20, 30]])
