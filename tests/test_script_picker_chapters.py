"""打开脚本对话框的主线章节筛选。"""
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.ui.qt import document_files
from macroflow.ui.qt.script_picker import chapter_choices, script_chapter, script_choices


def item(name, category, kind="script"):
    return SimpleNamespace(kind=kind, name=name, category=category, path=Path(f"{name}.py"))


class ScriptChapterTests(unittest.TestCase):
    def test_names_map_to_the_expected_chapter(self):
        cases = {
            "工业1": "工业", "工业1跑图": "工业", "城市9": "城市",
            "玛雅8（ZeusTool定点攻击段）": "玛雅", "沙漠2": "沙漠",
            "主线海岛魅影随机房间": "海岛", "主线地狱之城随机房间": "地狱",
            "扫荡霓虹1": "霓虹", "扫荡村庄": "村庄", "扫荡采石场": "采石场",
            "新纪主线蹭车队": "新纪", "完全无关的脚本": "其它",
        }
        for name, expected in cases.items():
            self.assertEqual(script_chapter(name), expected, name)

    def test_chapter_choices_follow_keyword_order(self):
        library = [item("城市1", "mainline"), item("工业1", "mainline"),
                   item("扫荡霓虹1", "mainline"), item("随便", "mainline")]
        self.assertEqual(chapter_choices(library, "mainline"), ["工业", "城市", "霓虹", "其它"])

    def test_choices_filter_by_chapter(self):
        library = [item("工业1", "mainline"), item("工业2跑图", "mainline"),
                   item("城市1", "mainline")]
        names = [name for _path, name in script_choices(library, "mainline", chapter="工业")]
        self.assertEqual(names, ["工业1", "工业2跑图"])
        self.assertEqual(len(script_choices(library, "mainline")), 3)


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM"), "需要离屏 Qt")
class ScriptComboWidthTests(unittest.TestCase):
    """下拉列表要容得下最长名字，别把「主线海岛魅影随机房间」截成省略号。"""

    def test_popup_is_wide_enough_for_the_longest_name(self):
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import QApplication, QComboBox

        app = QApplication.instance() or QApplication([])
        from macroflow.ui.qt.script_picker import refresh_script_combo

        choices = [(Path("a.py"), "工业1跑图"), (Path("b.py"), "主线海岛魅影随机房间"),
                   (Path("c.py"), "扫荡采石场")]
        combo = QComboBox()
        refresh_script_combo(combo, choices, 0)
        app.processEvents()
        widest = max(combo.fontMetrics().horizontalAdvance(label) for _path, label in choices)
        self.assertEqual(combo.view().textElideMode(), Qt.TextElideMode.ElideNone)
        self.assertGreaterEqual(combo.view().minimumWidth(), widest + 40)
        # 闭合状态的控件只给有限宽度，不能把工具条挤到换行。
        self.assertLessEqual(combo.minimumWidth(), 132)
        self.assertGreaterEqual(combo.minimumWidth(), 96)


@unittest.skipUnless(os.environ.get("QT_QPA_PLATFORM"), "需要离屏 Qt")
class OpenScriptDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PySide6.QtWidgets import QApplication

        cls.app = QApplication.instance() or QApplication([])

    def test_chapter_combo_is_only_visible_for_mainline(self):
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
        from macroflow.ui.qt.script_picker import OpenScriptDialog

        library = [item("工业1", "mainline"), item("城市1", "mainline"),
                   item("泰坦实验室", "challenge")]
        dialog = OpenScriptDialog(library, "challenge")
        self.assertFalse(dialog.chapter_combo.isVisibleTo(dialog))
        dialog.type_combo.setCurrentIndex(dialog.type_combo.findData("mainline"))
        app.processEvents()
        self.assertTrue(dialog.chapter_combo.isVisibleTo(dialog))
        self.assertEqual([dialog.chapter_combo.itemText(index)
                          for index in range(dialog.chapter_combo.count())],
                         ["全部章节", "工业", "城市"])
        dialog.chapter_combo.setCurrentIndex(dialog.chapter_combo.findData("工业"))
        self.assertEqual([name for _path, name in dialog.choices], ["工业1"])

    def test_autoroute_archive_is_not_a_script_type(self):
        from macroflow.core import storage
        from macroflow.services.library import discover_library
        from macroflow.ui.qt.script_picker import OpenScriptDialog, script_type_combo

        parent = Path('.tmp/autoroute-picker-tests')
        parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=parent) as folder:
            root = Path(folder).resolve()
            sources = root / '自动跑图' / '原件'
            paths = []
            for stage, variant in (('工业10', '工业10'), ('工业2', '工业2'),
                                   ('工业1', '工业1'), ('工业1', '工业1_近路')):
                path = sources / '工业' / stage / f'{variant}.lua'
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text('error("must be opened as text")', encoding='utf8')
                paths.append(path)
            with patch.object(storage, 'SCRIPTS_DIR', root):
                native_types = script_type_combo(include_all=True)
                self.assertEqual(native_types.findText('自动跑图'), -1)
                dialog = OpenScriptDialog([item('城市1', 'mainline'), item('挑战', 'challenge')])
                self.addCleanup(dialog.deleteLater)
                self.assertEqual(dialog.type_combo.findText('自动跑图'), -1)
                self.assertTrue(all(path not in paths for path, _label in dialog.choices))
                dialog.type_combo.setCurrentIndex(dialog.type_combo.findData('mainline'))
                dialog.chapter_combo.setCurrentIndex(dialog.chapter_combo.findData('城市'))
                dialog.type_combo.setCurrentIndex(dialog.type_combo.findData('challenge'))
                self.assertFalse(dialog.chapter_combo.isVisibleTo(dialog))
                self.assertEqual([name for _path, name in dialog.choices], ['挑战'])
                with patch.object(storage, 'BASE_DIR', root), \
                        patch.object(storage, 'WORKFLOWS_DIR', root / 'workflows'):
                    self.assertEqual(discover_library(studio_scripts=True), [])

    def test_archive_is_rejected_by_normal_script_open_without_external_launch(self):
        from PySide6.QtCore import QProcess
        from macroflow.core import storage
        from macroflow.ui.qt.pages.scripts import ScriptsPage

        parent = Path('.tmp/autoroute-picker-tests')
        parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=parent) as folder:
            root = Path(folder).resolve()
            path = root / '自动跑图' / '原件' / '工业' / '工业1' / '工业1.lua'
            path.parent.mkdir(parents=True)
            path.write_text('error("must stay offline")', encoding='utf8')
            session = object()
            context = SimpleNamespace(playback=SimpleNamespace(running=False),
                                      recording=SimpleNamespace(running=False),
                                      script_session=session,
                                      open_script=Mock(side_effect=ValueError('not a runnable script')))
            page = SimpleNamespace(context=context, banner=Mock(), _confirm_discard=Mock(return_value=True))
            with patch.object(storage, 'SCRIPTS_DIR', root), \
                    patch.object(document_files, 'os', SimpleNamespace(
                        environ={**document_files.os.environ, 'SystemRoot': 'D:/Windows'})), \
                    patch.object(QProcess, 'startDetached', return_value=(True, 123)) as launch:
                self.assertFalse(ScriptsPage.open_path(page, path))
            launch.assert_not_called()
            context.open_script.assert_called_once_with(path)
            page._confirm_discard.assert_called_once()
            self.assertIs(context.script_session, session)


if __name__ == "__main__":
    unittest.main()
