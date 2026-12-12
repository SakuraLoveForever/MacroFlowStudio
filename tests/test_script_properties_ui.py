"""Property form behavior with fake controls and real source buffers, without GUI."""
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch
from contextlib import ExitStack

from PySide6.QtWidgets import QDialog

from macroflow.services.script_properties import ScriptProperty, read_script_properties
from macroflow.services.session import ScriptSession
from macroflow.services.library_refresh import LibraryRefresh
from macroflow.services.library import LibraryItem
from macroflow.ui.qt.context import AppContext
from macroflow.ui.qt.script_editor_window import ScriptEditorWindow
from macroflow.ui.qt.script_properties_dialog import ScriptPropertiesDialog
from macroflow.ui.qt import script_properties_dialog


SOURCE = '''ROOM_PASSWORD = "132"
BOOST_KEYS = "2v4v2e3e4e"
BOOST_PAIR_INTERVAL_MS = 100
NAVIGATION = {}
SCRIPT_PROPERTIES = {
    'ROOM_PASSWORD': {'label': '房间密码'},
    'BOOST_KEYS': {'label': '加成连招'},
    'BOOST_PAIR_INTERVAL_MS': {'label': '每两键间隔（ms）'},
    'NAVIGATION': {'label': '小地图寻路节点', 'editor': 'navigation'},
}
raise RuntimeError('must never execute on property edit')
def main(ctx):
    pass
'''


class ScriptPropertiesUiTests(unittest.TestCase):
    def test_choice_fields_follow_the_form_width_and_body_remains_scrollable(self):
        form = Mock()
        properties = [ScriptProperty('difficulty', '难度', 1011, {'普通': 1011, '困难': 1012})]
        with ExitStack() as stack:
            stack.enter_context(patch.object(script_properties_dialog, 'super', return_value=Mock(), create=True))
            controls = {name: stack.enter_context(patch.object(script_properties_dialog, name))
                        for name in ('QVBoxLayout', 'QFormLayout', 'QWidget', 'QComboBox', 'QScrollArea',
                                     'QHBoxLayout', 'NoticeBanner', 'muted', 'ghost_button', 'primary_button')}
            ScriptPropertiesDialog.__init__(form, properties, Mock(), {})
            field = controls['QComboBox'].return_value
            field.setProperty.assert_called_once_with('_layout_managed', True)
            self.assertIs(form.fields['difficulty'], field)
            field.addItem.assert_any_call('普通', 1011)
            field.addItem.assert_any_call('困难', 1012)
            scroll = controls['QScrollArea'].return_value
            scroll.setWidgetResizable.assert_called_once_with(True)
            scroll.setWidget.assert_called_once_with(controls['QWidget'].return_value)
            form.setSizeGripEnabled.assert_called_once_with(True)

    def test_form_values_preserve_empty_password_types_and_navigation_draft(self):
        properties = [ScriptProperty('password', '密码', ''), ScriptProperty('enabled', '开关', True),
                      ScriptProperty('interval', '间隔', 100), ScriptProperty('ratio', '比例', 1.5),
                      ScriptProperty('difficulty', '难度', 1011, {'普通': 1011, '困难': 1012}),
                      ScriptProperty('route', '路线', {}, editor='navigation')]
        route = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [3, 4]}
        form = SimpleNamespace(properties=properties, navigation={'route': route}, fields={
            'password': Mock(text=Mock(return_value='')),
            'enabled': Mock(isChecked=Mock(return_value=False)),
            'interval': Mock(text=Mock(return_value='42')),
            'ratio': Mock(text=Mock(return_value='2.25')),
            'difficulty': Mock(currentData=Mock(return_value=1012)),
            'route': Mock(),
        })
        values = ScriptPropertiesDialog.values(form)
        self.assertEqual(values, dict(password='', enabled=False, interval=42, ratio=2.25,
                                      difficulty=1012, route=route))
        self.assertIsNot(values['route'], route)
        form.fields['interval'].text.return_value = 'bad'
        with self.assertRaisesRegex(ValueError, '间隔'):
            ScriptPropertiesDialog.values(form)

    def test_navigation_uses_existing_action_dialog_and_cancel_keeps_the_draft(self):
        property_ = ScriptProperty('NAVIGATION', '小地图寻路节点', {}, editor='navigation')
        complete = {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [8, 9],
                    'algorithm': 'dijkstra', 'custom_route': [[2, 3], [8, 9]]}
        form = SimpleNamespace(navigation={'NAVIGATION': {}}, module_objects={}, _refresh_navigation=Mock())
        with (patch('macroflow.ui.qt.script_properties_dialog.ActionDialog') as dialog,
              patch('macroflow.ui.qt.script_properties_dialog.new_navigation_action',
                    return_value={'type':'ssjj_mojin_navigate','map_id':100001,'attack_at_goal':False})):
            dialog.return_value.exec.return_value = QDialog.Rejected
            ScriptPropertiesDialog._choose_navigation(form, property_)
            self.assertEqual(form.navigation['NAVIGATION'], {})
            self.assertEqual(dialog.call_args.args[1]['type'], 'ssjj_mojin_navigate')
            self.assertEqual(dialog.call_args.args[1]['map_id'], 100001)
            self.assertIs(dialog.call_args.args[1]['attack_at_goal'], False)
            dialog.return_value.exec.return_value = QDialog.Accepted
            dialog.return_value.value.return_value = complete
            ScriptPropertiesDialog._choose_navigation(form, property_)
        self.assertEqual(form.navigation['NAVIGATION'], complete)
        form._refresh_navigation.assert_called_once_with('NAVIGATION')

    def test_apply_updates_the_existing_buffer_and_saves_python_only(self):
        parent = Path('.tmp/script-editor-window-20261126')
        parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=parent) as folder:
            path = Path(folder).resolve() / 'properties.py'
            path.write_text(SOURCE, encoding='utf8')
            session = ScriptSession.load(path)
            buffer = session.source_buffer
            workflow, active = object(), object()
            context = SimpleNamespace(script_session=active, workflow_session=workflow,
                                      scriptChanged=Mock(), refresh_library=Mock(),
                                      recording=SimpleNamespace(running=False), settings={}, save_settings=Mock(),
                                      library=[LibraryItem('script', path, 'properties')])
            context.save_script = AppContext.save_script.__get__(context)
            def request(path=None, *, document=None, completed, failed, receiver=None):
                try:
                    saved = context.save_script(path, document=document)
                except Exception as exc:
                    failed(exc)
                    return False
                completed(saved)
                return True
            context.request_save_script = request
            context.reject_script_reference_commit = lambda: False
            context.reject_pending_script_save = lambda: False
            context._library_refresh = LibraryRefresh(Mock())
            context.libraryRefreshChanged = Mock()
            window = SimpleNamespace(session=session, context=context, python_editor=Mock(),
                                     refresh=Mock(), banner=Mock())
            window.save = lambda: ScriptEditorWindow.save(window)
            with patch('macroflow.ui.qt.script_editor_window.storage.archive_overwritten_script'):
                self.assertTrue(ScriptEditorWindow._apply_properties(window, {
                    'ROOM_PASSWORD': '', 'BOOST_KEYS': '2v4v', 'BOOST_PAIR_INTERVAL_MS': 40,
                    'NAVIGATION': {'type': 'ssjj_mojin_navigate', 'map_id': 100001, 'target': [3, 4]},
                }))
            self.assertIs(session.source_buffer, buffer)
            self.assertFalse(session.dirty)
            values = {property_.name: property_.value for property_ in read_script_properties(path.read_text(encoding='utf8'))}
            self.assertEqual(values['ROOM_PASSWORD'], '')
            self.assertEqual(values['BOOST_PAIR_INTERVAL_MS'], 40)
            self.assertEqual(values['NAVIGATION']['target'], [3, 4])
            self.assertEqual([item.name for item in path.parent.iterdir()], ['properties.py'])
            self.assertIs(context.workflow_session, workflow)
            self.assertIs(context.script_session, active)

    def test_failed_save_restores_the_source_that_preceded_property_changes(self):
        session = ScriptSession.new('属性')
        session.source_buffer.text = SOURCE
        previous = session.source_buffer.text
        window = SimpleNamespace(context=SimpleNamespace(reject_script_reference_commit=lambda:False, reject_pending_script_save=lambda:False),
                                 session=session, python_editor=Mock(), save=Mock(return_value=False))
        self.assertFalse(ScriptEditorWindow._apply_properties(window, {'ROOM_PASSWORD': '999'}))
        self.assertEqual(session.source_buffer.text, previous)

    def test_cancel_or_invalid_apply_does_not_call_save_or_accept(self):
        form = SimpleNamespace(_save_context=None, _pending_save=False, values=Mock(side_effect=ValueError('bad value')),
                               _apply=Mock(), accept=Mock(), banner=Mock())
        ScriptPropertiesDialog._save(form)
        form._apply.assert_not_called()
        form.accept.assert_not_called()
        form.banner.show_message.assert_called_once()

    def test_workflow_properties_reuses_the_source_window_without_showing_it(self):
        window = Mock()
        context = object()
        with patch.object(AppContext, 'script_editor_for_reference', return_value=window) as resolve:
            AppContext.edit_script_properties(context, 'route.py', None)
        resolve.assert_called_once_with(context, 'route.py', None)
        window.open_properties.assert_called_once()
        window.show.assert_not_called()


if __name__ == '__main__':
    unittest.main()


class PropertySavePendingTests(unittest.TestCase):
    def test_pending_is_not_reported_as_failure_or_accepted(self):
        form=SimpleNamespace(_apply=Mock(return_value=None),values=lambda:{},accept=Mock(),banner=Mock(),
                             _save_context=SimpleNamespace(script_save_running=False),_pending_save=False,
                             _waiting_other_save=False,editor_body=Mock(),save_button=Mock())
        ScriptPropertiesDialog._save(form)
        form.accept.assert_not_called()
        self.assertTrue(form._pending_save)
        self.assertEqual(form.banner.show_message.call_args.args[1],'info')
    def test_real_completion_accepts_only_its_pending_form(self):
        form=SimpleNamespace(_pending_save=True,_waiting_other_save=False,editor_body=Mock(),save_button=Mock(),
                             accept=Mock(),banner=Mock())
        ScriptPropertiesDialog._save_finished(form,True,'saved','success')
        form.accept.assert_called_once();self.assertFalse(form._pending_save)
    def test_cancelled_completion_restores_form_without_error_or_accept(self):
        form=SimpleNamespace(_pending_save=True,_waiting_other_save=False,editor_body=Mock(),save_button=Mock(),
                             accept=Mock(),banner=Mock())
        ScriptPropertiesDialog._save_finished(form,False,'cancelled','info')
        form.accept.assert_not_called();self.assertFalse(form._pending_save)
        form.banner.show_message.assert_called_once_with('cancelled','info',6000)
