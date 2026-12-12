"""A running guard must use the saved module definition, including enable state."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.core.module_schema import new_action_module, new_recognition_module
from macroflow.services.guards import GuardService


class LiveGuardTests(unittest.TestCase):
    def test_removed_repository_cannot_fire_a_cached_restart_action(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path):
                storage.save_module_objects({'g': new_action_module(
                    category='special', start_delay_ms=0,
                    on_success_actions=[{'type': 'restart_workflow'}],
                )})
                service = GuardService(clock=lambda: 10)
                service.register_workflow(SimpleNamespace(steps=[
                    {'kind': 'global_module', 'config': {'module_key': 'g'}}]))
                path.unlink()
                self.assertIsNone(service.poll())
                self.assertFalse(service.guards[0].obj['enabled'])

    def test_recognition_replacement_disables_an_executable_guard_but_keeps_triggers(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path):
                storage.save_module_objects({'g': new_action_module(category='special')})
                service = GuardService(clock=lambda: 10)
                service.register_workflow(SimpleNamespace(steps=[
                    {'kind': 'global_module', 'config': {'module_key': 'g'}}]))
                service.register_trigger({'module_key': 'g'}, replay={'actions': [{'type': 'delay'}]})
                storage.save_module_objects({'g': new_recognition_module(
                    recognize='process', process_name='game.exe')})
                service._recognition = Mock(return_value=(True, None, ''))

                self.assertEqual(service.poll()['actions'], [{'type': 'delay'}])
                self.assertFalse(service.guards[0].obj['enabled'])
                self.assertTrue(service.guards[1].obj['enabled'])
                self.assertEqual(service._recognition.call_count, 1)

    def test_unrelated_save_does_not_reset_runtime_observation_or_cooldown(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            path.write_text('first', encoding='utf-8')
            modules = {'g': new_action_module(category='special')}
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch('macroflow.services.guards.load_module_objects', side_effect=lambda: modules):
                service = GuardService(clock=lambda: 10)
                service.register_workflow(SimpleNamespace(steps=[
                    {'kind': 'global_module', 'config': {'module_key': 'g'}}]))
                guard = service.guards[0]
                guard.obj['last_observation'] = '识别文字：完成'
                guard.cooldown_until = 999
                path.write_text('unrelated save', encoding='utf-8')
                service.poll()
                self.assertEqual(guard.cooldown_until, 999)
                self.assertEqual(guard.obj['last_observation'], '识别文字：完成')

    def test_initially_disabled_module_can_be_enabled_during_execution(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            path.write_text('first', encoding='utf-8')
            modules = {'g': new_action_module(category='special', enabled=False)}
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch('macroflow.services.guards.load_module_objects', side_effect=lambda: modules):
                service = GuardService(clock=lambda: 10)
                service.register_workflow(SimpleNamespace(steps=[
                    {'kind': 'global_module', 'config': {'module_key': 'g'}}]))
                modules['g']['enabled'] = True
                path.write_text('enabled version', encoding='utf-8')
                service.poll()
                self.assertEqual(len(service.guards), 1)
                self.assertTrue(service.guards[0].obj.get('enabled', True))

    def test_saved_guard_parameters_apply_without_resetting_unchanged_timers(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            path.write_text('first', encoding='utf-8')
            modules = {'g': new_action_module(name='first', recognition_key='r'),
                       'r': new_recognition_module(recognize='process', process_name='old.exe')}
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch('macroflow.services.guards.load_module_objects', side_effect=lambda: modules), \
                    patch('macroflow.services.guards.running_process_names', return_value=set()):
                service = GuardService(clock=lambda: 10)
                service.register_workflow(SimpleNamespace(steps=[
                    {'kind': 'global_module', 'config': {'module_key': 'g'}}]))
                service.poll()
                guard = service.guards[0]
                before = guard.missing_since
                service._next_sweep = 0
                service.poll()
                self.assertEqual(guard.missing_since, before)
                modules['r']['process_name'] = 'new.exe'
                path.write_text('second version', encoding='utf-8')
                service._next_sweep = 0
                service.poll()
                self.assertEqual(guard.obj['process_name'], 'new.exe')

    def test_disabling_a_registered_guard_takes_effect_on_the_next_poll(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'modules.json'
            path.write_text('first', encoding='utf-8')
            modules = {'g': new_action_module(category='special')}
            with patch.object(storage, 'TEMPLATE_REGIONS_PATH', path), \
                    patch('macroflow.services.guards.load_module_objects', side_effect=lambda: modules):
                service = GuardService(clock=lambda: 10)
                service.register_workflow(SimpleNamespace(steps=[
                    {'kind': 'global_module', 'config': {'module_key': 'g'}}]))
                service.poll()
                modules['g']['enabled'] = False
                path.write_text('second version', encoding='utf-8')
                service._next_sweep = 0
                self.assertIsNone(service.poll())
                self.assertFalse(service.guards[0].obj.get('enabled', True))


if __name__ == '__main__':
    unittest.main()
