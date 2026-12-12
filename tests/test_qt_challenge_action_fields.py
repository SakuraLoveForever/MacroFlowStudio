import os
import subprocess
import sys
import textwrap
import unittest


class ChallengeActionFieldsTests(unittest.TestCase):
    def test_room_tabs_filter_noneditable_destinations_and_save_only_applicable_fields(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication, QFormLayout, QLabel, QLineEdit
            from macroflow.execution.ssjj_room_catalog import room_entries
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            original = action_defaults("ssjj_create_and_join_room")
            original["room_password"] = "12"
            dialog = ActionDialog(None, original)
            form = dialog.findChild(QFormLayout)
            body = form.parentWidget()
            tabs = dialog.widgets["channel"]
            destination = dialog.widgets["mode"]
            assert not destination.isEditable()
            group = dialog.widgets["room_group"]
            option = dialog.widgets["difficulty"]
            password = dialog.widgets["room_password"]
            assert [tabs.tabData(i) for i in range(tabs.count())] == [
                "competitive", "adventure", "challenge", "activity",
            ]
            for selector in (group, destination, option):
                assert not selector.isEditable()
                assert selector.lineEdit() is None and selector.completer() is None
            assert not group.isVisibleTo(body)
            assert destination.accessibleName() == "模式"
            assert destination.currentText() == "丧尸围城"
            assert option.isVisibleTo(body) and form.isRowVisible(password)
            assert password.echoMode() == QLineEdit.Normal
            assert password.displayText() == "12" and password.maxLength() == 6
            assert dialog._collect()["room_password"] == "12"
            labels = {x.text() for x in dialog.findChildren(QLabel)}
            assert "入场方式" not in labels

            challenges = room_entries("challenge")
            assert [destination.itemData(i) for i in range(destination.count())] == [entry.key for entry in challenges]
            for key, label in (("17:42", "幽灵变异 · 双塔惊魂"), ("17:46", "幽灵变异 · 异变禁区")):
                destination.setCurrentIndex(destination.findData(key))
                assert destination.currentText() == label
                assert option.accessibleName() == "规则" and option.isEnabled()
                option.setCurrentIndex(option.findData(3))
                saved = dialog._collect()
                assert (saved["channel"], saved["mode"], saved["difficulty"]) == ("challenge", key, 3)
                reopened = ActionDialog(None, saved)
                assert reopened.widgets["mode"].currentData() == key
                assert reopened.widgets["difficulty"].currentData() == 3

            tabs.setCurrentIndex(3)
            assert not group.isVisibleTo(body)
            assert destination.accessibleName() == "活动"
            entry = next(entry for entry in room_entries("activity") if entry.key == "68:10014")
            assert destination.currentData() == entry.key
            assert option.isVisibleTo(body) and not option.isEnabled() and option.currentText() == "固定"
            assert not form.isRowVisible(password)
            saved = dialog._collect()
            assert saved["channel"] == "activity"
            assert saved["mode"] == entry.key and saved["room_password"] == ""
            assert saved["difficulty"] == entry.options[0][0]
            reopened = ActionDialog(None, saved)
            assert reopened.widgets["mode"].currentData() == entry.key
            assert reopened.widgets["difficulty"].currentData() == entry.options[0][0]
            unavailable_activity = ActionDialog(None, {**saved, "mode": "removed-activity"})
            assert unavailable_activity.widgets["mode"].currentData() is None

            destination.setCurrentIndex(-1)
            try:
                dialog._collect()
            except ValueError:
                pass
            else:
                raise AssertionError("a blank selection saved a stale destination")

            tabs.setCurrentIndex(1)
            option = dialog.widgets["difficulty"]
            assert group.isVisibleTo(body)
            assert (group.accessibleName(), destination.accessibleName()) == ("章节", "关卡")
            assert group.currentText() == "工业区"
            stages = room_entries("adventure")
            stage = [entry for entry in stages if entry.accepts_password][-1]
            group.setCurrentIndex(group.findData(stage.group_id))
            expected = [entry for entry in stages if entry.group_id == stage.group_id]
            assert [destination.itemData(i) for i in range(destination.count())] == [entry.key for entry in expected]
            assert [destination.itemText(i) for i in range(destination.count())] == [entry.choice_label for entry in expected]
            destination.setCurrentIndex(destination.findData(stage.key))
            option.setCurrentIndex(option.count() - 1)
            assert form.labelForField(option).text() == "难度"
            status = [x for x in dialog.findChildren(QLabel) if x.text().startswith("内部验证") and not x.isHidden()]
            assert not status
            saved = dialog._collect()
            assert (saved["channel"], saved["mode"], saved["difficulty"]) == ("adventure", stage.key, option.currentData())
            assert "room_group" not in saved
            reopened = ActionDialog(None, saved)
            assert reopened.widgets["room_group"].currentData() == stage.group_id
            assert reopened.widgets["mode"].currentData() == stage.key
            assert reopened.widgets["difficulty"].currentData() == saved["difficulty"]
            assert reopened.widgets["room_password"].displayText() == "12"

            unavailable = ActionDialog(None, {**saved, "mode": "removed-room"})
            missing_group = unavailable.widgets["room_group"]
            assert missing_group.currentIndex() == -1
            assert unavailable.widgets["mode"].currentData() is None
            try:
                unavailable._collect()
            except ValueError:
                pass
            else:
                raise AssertionError("an unavailable saved map was replaced by another room")
            missing_group.setCurrentIndex(missing_group.findData(stage.group_id))
            assert unavailable._collect()["mode"] == expected[0].key

            tabs.setCurrentIndex(0)
            assert (group.accessibleName(), destination.accessibleName()) == ("模式", "地图")
            assert group.currentText() == "爆破战"
            group.setCurrentIndex(1)
            maps = [entry for entry in room_entries("competitive") if entry.group_id == group.currentData()]
            assert [destination.itemData(i) for i in range(destination.count())] == [entry.key for entry in maps]
            assert dialog._collect()["mode"] == maps[0].key

            tabs.setCurrentIndex(2)
            option = dialog.widgets["difficulty"]
            assert not group.isVisibleTo(body)
            assert destination.accessibleName() == "模式"
            assert destination.currentData() == "zombie_siege"
            assert option.isVisibleTo(body) and option.isEnabled() and form.isRowVisible(password)
            assert not dialog.isVisible()
        ''')
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
            timeout=30, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_room_selectors_and_options_keep_the_approved_alignment(self):
        code = textwrap.dedent('''
            from PySide6.QtCore import QPoint, QRect
            from PySide6.QtGui import QValidator
            from PySide6.QtWidgets import QApplication, QFormLayout, QLabel
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            dialog = ActionDialog(None, action_defaults("ssjj_create_and_join_room"))
            form = dialog.findChild(QFormLayout)
            body = form.parentWidget()
            group, destination = (dialog.widgets[key] for key in ("room_group", "mode"))

            def position(field):
                return field.mapTo(body, QPoint())

            def check_row(left, right):
                form.setGeometry(QRect(0, 0, dialog.width() - 32, form.sizeHint().height()))
                for field in (left, right, dialog.delay_spin):
                    holder = field.parentWidget()
                    holder.layout().setGeometry(holder.rect())
                assert position(left).y() == position(right).y()
                assert position(left).x() + left.width() < position(right).x()

            option = dialog.widgets["difficulty"]
            check_row(destination, option)
            assert not group.isVisibleTo(body)
            assert destination.width() > option.width()
            password = dialog.widgets["room_password"]
            assert position(password).x() == position(dialog.delay_spin).x()
            assert position(option).x() + option.width() == position(password).x() + password.width()

            tabs = dialog.widgets["channel"]
            tabs.setCurrentIndex(3)
            check_row(destination, dialog.widgets["difficulty"])
            assert not group.isVisibleTo(body)
            tabs.setCurrentIndex(0)
            check_row(group, destination)
            option = dialog.widgets["difficulty"]
            assert position(option).y() > position(destination).y()
            assert position(option).x() == position(password).x() == position(dialog.delay_spin).x()
            assert dialog.delay_spin.text() == "0"
            validator = dialog.delay_spin.lineEdit().validator()
            assert validator.validate("12", 2)[0] == QValidator.Acceptable
            assert validator.validate("12 ms", 5)[0] == QValidator.Invalid
            assert all(label.text() != "ms" for label in dialog.findChildren(QLabel))
            assert any(label.text() == "额外延迟（ms）" for label in dialog.findChildren(QLabel))
            assert not dialog.isVisible()
        ''')
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
            timeout=30, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_skill_opt_out_is_saved_and_units_stay_outside_number_fields(self):
        code = textwrap.dedent('''
            from PySide6.QtWidgets import QApplication, QLabel, QSpinBox
            from macroflow.services.actions import action_defaults
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.theme import apply_theme

            app = QApplication([])
            apply_theme(app)
            kind = "ssjj_challenge_aim"
            dialog = ActionDialog(None, action_defaults(kind))
            skill = dialog.widgets["use_weapon_skill"]
            assert skill.isChecked()
            skill.setChecked(False)
            saved = dialog._collect()
            assert saved["use_weapon_skill"] is False
            other = ActionDialog(None, saved)
            assert not other.widgets["use_weapon_skill"].isChecked()
            assert dialog.widgets["seconds"].text() == "0"
            assert dialog.delay_spin.text() == "0"
            labels = {label.text() for label in dialog.findChildren(QLabel)}
            assert {"攻击时长（s）", "额外延迟（ms）"} <= labels
            for action in ("ssjj_create_and_join_room", "delay"):
                other = ActionDialog(None, action_defaults(action))
                assert all(field.text().isdecimal() for field in other.findChildren(QSpinBox))
        ''')
        result = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8",
            timeout=30, env=dict(os.environ, QT_QPA_PLATFORM="offscreen", PYTHONIOENCODING="utf-8"),
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
