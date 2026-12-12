"""Approved collection plugin UI; hidden widgets and local fixture data only."""
import unittest
from unittest.mock import patch
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication, QPushButton
from macroflow.core.collection_voucher_preview import CollectionVoucherPreview
from macroflow.ui.qt.collection_vouchers_dialog import CollectionVouchersWindow, open_collection_vouchers_window
from tests.test_collection_voucher_preview import fixture


def context_fixture(**kwargs):
    service = unittest.mock.Mock()
    service.snapshot.return_value = dict(primary=[], directories=[], rows=[], active_count=0,total=0,
        scope_active=0,scope_total=0,composed=0,activated=0,status='等待同步实时藏品',account=None,
        live=False,busy=False,loaded=False,logs=[])
    service.busy.return_value=False
    return SimpleNamespace(collection_vouchers_service=service, **kwargs)


class CollectionVouchersUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_dialog_starts_with_native_online_controls_and_separate_offline_preview(self):
        context = context_fixture()
        with patch('macroflow.ui.qt.collection_vouchers_dialog.fit_plugin_dialog'):
            dialog = CollectionVouchersWindow(context)
        self.addCleanup(dialog.deleteLater)
        self.assertIn('等待同步', dialog.status_label.text())
        self.assertIn('未导入', dialog.preview_status.text())
        self.assertTrue(dialog.refresh_button.isEnabled())
        self.assertFalse(dialog.start_button.isEnabled())
        self.assertEqual(dialog.progress_table.rowCount(), 0)
        texts = [button.text() for button in dialog.findChildren(QPushButton)]
        self.assertIn('开始自动合成激活', texts)
        self.assertNotIn('自动激活', texts)
        self.assertIn('导入快照', texts)
        self.assertFalse(dialog.isVisible())

    def test_file_import_updates_preview_and_does_not_mutate_game_state(self):
        import json
        import tempfile
        from pathlib import Path
        context = context_fixture(collection_vouchers_preview=CollectionVoucherPreview(clock=lambda: 1800000010))
        with patch('macroflow.ui.qt.collection_vouchers_dialog.fit_plugin_dialog'):
            dialog = CollectionVouchersWindow(context)
        self.addCleanup(dialog.deleteLater)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'snapshot.json'; path.write_text(json.dumps(fixture()), encoding='utf8')
            with patch('macroflow.ui.qt.collection_vouchers_dialog.QFileDialog.getOpenFileName', return_value=(str(path), '')):
                dialog._import_snapshot()
        self.assertEqual(dialog.preview_table.rowCount(), 1)
        context.collection_vouchers_service.start.assert_not_called()
        self.assertEqual(dialog.tabs.currentIndex(), 0)
        self.assertIn('并未发送', dialog.next_step.text())
        self.assertIn('未核实', dialog.preview_status.text())
        self.assertIn('sample-account', dialog.provenance.text())
        self.assertTrue(dialog.refresh_button.isEnabled())

    def test_plugin_dispatch_uses_collection_window(self):
        from macroflow.ui.qt.pages.plugins import PluginsPage
        context = context_fixture()
        page = SimpleNamespace(context=context)
        with patch('macroflow.ui.qt.collection_vouchers_dialog.open_collection_vouchers_window') as open_panel:
            PluginsPage._open_resident_plugin(page, 'collection_vouchers')
        open_panel.assert_called_once_with(context, page)

    def test_open_entry_reuses_window_and_model(self):
        window = SimpleNamespace(refresh=unittest.mock.Mock(), show=unittest.mock.Mock(),
                                 raise_=unittest.mock.Mock(), activateWindow=unittest.mock.Mock())
        context = context_fixture(collection_vouchers_window=window)
        self.assertIs(open_collection_vouchers_window(context), window)
        window.refresh.assert_called_once()


if __name__ == '__main__': unittest.main()
