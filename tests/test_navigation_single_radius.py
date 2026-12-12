"""One authored radius controls route interruption and the editor's engagement circle."""
import ast
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.services import autoroute_defaults as defaults
from macroflow.services.actions import validate_action
from macroflow.ui.qt import action_editor, mojin_position_editor
from tests.test_navigation_start_preview import fake_editor


class NavigationSingleRadiusTests(TestCase):
    def action(self):
        return dict(type='ssjj_mojin_navigate', map_id=47, target=[],
                    algorithm='dijkstra', engage_distance=1000, aim_distance=8000)

    def test_short_script_methods_have_no_second_distance_parameter(self):
        import inspect
        from macroflow.execution.python_script import ScriptContext
        for method in (ScriptContext.navigate, ScriptContext.navigate_mojin):
            self.assertIn('engage_distance', inspect.signature(method).parameters)
            self.assertNotIn('aim_distance', inspect.signature(method).parameters)

    def test_editor_exports_only_the_existing_engage_radius(self):
        editor = fake_editor()
        editor.engage_distance = SimpleNamespace(text=lambda: '1000')
        editor.aim_distance = SimpleNamespace(text=lambda: 'not-a-number')
        values = mojin_position_editor.MojinPositionEditor.value(editor)
        self.assertEqual(values['engage_distance'], 1000)
        self.assertEqual(values['corridor_tolerance'], 65)
        self.assertEqual(values['target_point'], 'feet')
        self.assertNotIn('aim_distance', values)

    def test_editor_declares_one_combat_distance_and_clear_explanation(self):
        source = Path(mojin_position_editor.__file__).read_text(encoding='utf-8')
        tree = ast.parse(source)
        fields = [node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)
                  and isinstance(node.value, ast.Name) and node.value.id == 'self']
        self.assertNotIn('aim_distance', fields)
        self.assertIn('接战距离', source)
        self.assertIn('活怪进入此距离，立即停步并自瞄，不必走到节点。', source)

    def test_obsolete_aim_value_no_longer_blocks_the_route_validator(self):
        for obsolete in (0, -1, None, 'old', float('inf')):
            with self.subTest(obsolete=obsolete):
                self.assertEqual(validate_action(self.action() | {'aim_distance': obsolete}), [])
        for value in (0, -1, None, 'old', True):
            with self.subTest(value=value):
                self.assertTrue(any('接战距离' in e for e in
                                    validate_action(self.action() | {'engage_distance': value})))

    def test_default_merge_drops_obsolete_value_without_mutating_saved_settings(self):
        settings = {'autoroute_defaults': {'navigation': self.action()}}
        before = deepcopy(settings)
        values = defaults.get_defaults(settings)['navigation']
        self.assertEqual(values['engage_distance'], 1000)
        self.assertNotIn('aim_distance', values)
        self.assertEqual(settings, before)

    def test_save_discards_obsolete_input_and_keeps_original_radius(self):
        settings = {'unrelated': 7}
        with patch.object(storage, 'update_app_settings', side_effect=lambda target, update: target.update(update)):
            defaults.save_defaults(settings, 'navigation', self.action())
        saved = settings['autoroute_defaults']['navigation']
        self.assertEqual(saved['engage_distance'], 1000)
        self.assertNotIn('aim_distance', saved)
        self.assertEqual(settings['unrelated'], 7)

    def test_generated_script_exports_no_second_distance(self):
        values = defaults.get_defaults({})['script']
        nav = defaults.new_navigation_action({}) | {'map_id': 100001, 'engage_distance': 1000, 'aim_distance': 8000}
        original = deepcopy(nav)
        source = defaults.render_autoroute_source('1', values, nav)
        tree = ast.parse(source)
        action = next(ast.literal_eval(n.value) for n in tree.body
                      if isinstance(n, ast.Assign) and n.targets[0].id == 'NAVIGATION')
        self.assertEqual(action['engage_distance'], 1000)
        self.assertNotIn('aim_distance', action)
        self.assertEqual(nav, original)

    def test_existing_action_collection_removes_only_the_obsolete_navigation_value(self):
        old = self.action() | {'custom_marker': 17}
        edited = {key: value for key, value in old.items()
                  if key not in ('type', 'aim_distance', 'custom_marker')}
        fake = SimpleNamespace(
            action=old, kind='ssjj_mojin_navigate', findChildren=lambda _kind: [],
            mojin_position=SimpleNamespace(value=lambda: edited, saved_route_drafts=lambda: None),
            _navigation_defaults_apply=None, widgets={}, failure_check=None,
            failure_editor=None, delay_spin=None,
        )
        result = action_editor.ActionDialog._collect(fake)
        self.assertEqual(result['engage_distance'], 1000)
        self.assertEqual(result['custom_marker'], 17)
        self.assertNotIn('aim_distance', result)
        self.assertEqual(old['aim_distance'], 8000)

    def test_engagement_circle_reads_the_same_single_radius(self):
        from contextlib import nullcontext
        from tests.test_engage_circle_toggle import range_editor
        editor = range_editor(checked=True)
        editor.engage_distance = SimpleNamespace(text=lambda: '1000')
        with patch.object(mojin_position_editor, 'QSignalBlocker', side_effect=lambda _: nullcontext()):
            editor._refresh_target()
        self.assertEqual(editor.map_view._route_preview[1], 1000)
        self.assertEqual(editor.value()['engage_distance'], 1000)
