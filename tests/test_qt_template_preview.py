"""Construct hidden widgets in an isolated offscreen process; never show UI."""
import os
import subprocess
import sys
import textwrap
import unittest
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.core import module_schema as schema
from macroflow.ui.qt.module_editor import ModuleEditorDialog


class EditorPreviewHeadlessTests(unittest.TestCase):
    def owner(self, path, kind):
        owner = SimpleNamespace(module_kind=kind, template_edit=Mock(), recognition_combo=Mock(), banner=Mock(),
                                _current_recognize=lambda: 'image', modules={
                                    'r': schema.new_recognition_module(template=str(path))})
        owner.template_edit.text.return_value = str(path)
        owner.recognition_combo.currentData.return_value = 'r'
        return owner

    def test_deliberate_activation_uses_current_template_for_both_editors(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '模板.png'
            path.write_bytes(b'path validation does not decode')
            for kind in ('recognition', 'action'):
                owner = self.owner(path, kind)
                with patch('macroflow.ui.qt.image_preview.open_template_image') as popup:
                    ModuleEditorDialog._preview_template(owner)
                popup.assert_called_once_with(owner, path)
                owner.banner.show_message.assert_not_called()

    def test_missing_or_corrupt_template_reports_existing_readable_error(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / '模板.png'
            for kind in ('recognition', 'action'):
                owner = self.owner(path, kind)
                with patch('macroflow.ui.qt.image_preview.open_template_image') as popup:
                    ModuleEditorDialog._preview_template(owner)
                popup.assert_not_called()
                self.assertIn('模板图片不存在', owner.banner.show_message.call_args.args[0])
            path.write_bytes(b'corrupt')
            owner = self.owner(path, 'recognition')
            with patch('macroflow.ui.qt.image_preview.open_template_image',
                       side_effect=ValueError('模板图片无法读取，请重新选择有效的图片')):
                ModuleEditorDialog._preview_template(owner)
            self.assertIn('模板图片无法读取', owner.banner.show_message.call_args.args[0])


class TemplatePreviewWidgetTests(unittest.TestCase):
    def test_workflow_module_preview_uses_one_native_pixel_window(self):
        source = textwrap.dedent('''
            import tempfile
            from pathlib import Path
            from unittest.mock import patch
            from PIL import Image
            from PySide6.QtCore import QEvent, Qt
            from PySide6.QtWidgets import QApplication
            from macroflow.core import module_schema as schema
            from macroflow.ui.qt.image_preview import TemplateImageDialog
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog

            app = QApplication([])
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / '结算.png'
                Image.new('RGB', (1200, 960), 'blue').save(path)
                modules = {
                    'image': schema.new_recognition_module(template=str(path)),
                    'text': schema.new_recognition_module(recognize='text'),
                    'missing': schema.new_recognition_module(template=str(path.with_name('missing.png'))),
                    'switch': schema.new_action_module(category='switch', recognition_key='image'),
                    'global': schema.new_action_module(category='workflow_global', recognition_key='image'),
                    'ocr': schema.new_action_module(category='workflow_global', recognition_key='text'),
                    'unavailable': schema.new_action_module(category='workflow_global', recognition_key='missing'),
                }
                for kind, field, key in (('module', 'action', 'switch'), ('global_module', 'config', 'global')):
                    editor = WorkflowStepDialog({'kind': kind, field: {'module_key': key}},
                                                module_objects=modules, scripts=[])
                    prefix = 'module' if kind == 'module' else 'global'
                    button = getattr(editor, prefix + '_preview_button')
                    assert not button.isHidden()
                    with patch.object(TemplateImageDialog, 'show') as show, \\
                         patch.object(TemplateImageDialog, 'raise_'), \\
                         patch.object(TemplateImageDialog, 'activateWindow'):
                        button.click()
                        button.click()
                        assert show.call_count == 2
                    [preview] = [window for window in app.topLevelWidgets()
                                 if isinstance(window, TemplateImageDialog)]
                    assert editor.windowModality() == Qt.WindowModal
                    assert preview is editor._template_image_window
                    assert preview.parentWidget() is None and not preview.isModal()
                    assert preview.windowType() == Qt.Window
                    pixmap = preview.picture.pixmap()
                    assert pixmap.size().toTuple() == (1200, 960)
                    assert pixmap.devicePixelRatio() == preview.devicePixelRatioF() == 2
                    assert preview.picture.size().toTuple() == (600, 480)
                    assert preview.scroll.widget() is preview.picture
                    assert not preview.scroll.widgetResizable()
                    assert not preview.picture.hasScaledContents()
                    assert '1200 × 960' in preview.caption.text()
                    with patch.object(preview, 'devicePixelRatioF', return_value=1):
                        app.sendEvent(preview, QEvent(QEvent.Type.DevicePixelRatioChange))
                    assert preview.picture.pixmap().size().toTuple() == (1200, 960)
                    assert preview.picture.size().toTuple() == (1200, 960)
                    editor.reject()
                    if kind == 'global_module':
                        for hidden_key in ('ocr', 'unavailable'):
                            editor.global_combo.setCurrentIndex(editor.global_combo.findData(hidden_key))
                            assert button.isHidden()
                    preview.deleteLater()
                    app.sendPostedEvents(preview, QEvent.Type.DeferredDelete)
        ''')
        result = subprocess.run([sys.executable, '-c', source], capture_output=True, text=True,
                                encoding='utf-8', timeout=30,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', QT_SCALE_FACTOR='2',
                                         PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_preview_buttons_drafts_and_readable_numeric_editors(self):
        source = textwrap.dedent('''
            import tempfile
            from pathlib import Path
            from unittest.mock import patch
            from PIL import Image
            from PySide6.QtWidgets import QApplication, QWidget, QPushButton
            from macroflow.core import module_schema as schema
            from macroflow.ui.qt.module_editor import ModuleEditorDialog
            from macroflow.ui.qt.image_preview import TemplateImageDialog
            from macroflow.ui.qt.theme import apply_theme
            app = QApplication([])
            apply_theme(app)
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / '关闭.png'
                Image.new('RGB', (96, 32), 'blue').save(path)
                rec = schema.new_recognition_module(name='关闭', template=str(path), region=[1, 2, 300, 200])
                recognition = ModuleEditorDialog(None, rec)
                action = ModuleEditorDialog(None, schema.new_action_module(
                    name='点击', recognition_key='r', start_delay_ms=100), modules={'r': rec})
                assert not action.preview_template_button.isHidden()
                assert action._draft()['start_delay_ms'] == 100
                assert action._draft()['match_interval_ms'] == 100
                for dialog in (recognition, action):
                    dialog.ensurePolished()
                    dialog.layout().activate()
                    for widget in dialog.findChildren(QWidget):
                        if widget.layout(): widget.layout().activate()
                    assert not dialog.isVisible()
                    with patch('macroflow.ui.qt.image_preview.open_template_image') as preview:
                        dialog._preview_template()
                        preview.assert_called_once_with(dialog, path)
                for spin in (action.start_delay_spin, action.match_interval_spin):
                    assert spin.lineEdit().width() >= spin.fontMetrics().horizontalAdvance('100') + 4, spin.lineEdit().geometry()
                preview = TemplateImageDialog(None, path)
                assert preview._image.size().width() == 96
                assert not preview.isVisible()
                for mode in ('text', 'number', 'process'):
                    action.modules['r']['recognize'] = mode
                    action._sync_visibility()
                    assert action.preview_template_button.isHidden()
                action.modules['r']['recognize'] = 'image'
                action._sync_visibility()
                path.unlink()
                with patch('macroflow.ui.qt.image_preview.open_template_image') as preview, patch.object(action.banner, 'show_message') as report:
                    action._preview_template()
                    preview.assert_not_called()
                    assert '模板图片不存在' in report.call_args.args[0]
        ''')
        result = subprocess.run([sys.executable, '-c', source], capture_output=True,
                                text=True, encoding='utf-8', timeout=30,
                                env=dict(os.environ, QT_QPA_PLATFORM='offscreen', PYTHONIOENCODING='utf-8'))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
