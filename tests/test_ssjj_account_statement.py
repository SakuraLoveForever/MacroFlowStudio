"""End-to-end tests for the 多账号直登 (ssjj_account_login) statement across scripts, workflows, DSL, and Qt UI."""
from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core.models import MacroScript, Workflow
from macroflow.execution.adventure_recovery import SERVERS
from macroflow.execution.python_script import ScriptContext
from macroflow.script_code import account_login as script_account_login
from macroflow.script_sidecar import render_legacy_source
from macroflow.services.actions import action_defaults, action_summary, validate_action
from macroflow.services.playback import PlaybackService
from macroflow.services.source_actions import parse_source
from macroflow.services.ssjj_accounts import SSJJAccountVault
from macroflow.services.workflow import workflow_step_label
from macroflow.workflow_code import (
    _restore_workflow_metadata,
    account_login as workflow_account_login,
    render_workflow_source,
)


def _create_cookie_db(path: Path, *, uid: str, nick: str, expires_delta: float = 86400.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    chrome_exp = int((time.time() + expires_delta + 11644473600) * 1000000)
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, expires_utc INTEGER, persistent INTEGER)"
        )
        rows = [
            (".4399.com", "Pauth", f"{uid}|phone_shared|token", chrome_exp, 1),
            (".4399.com", "Uauth", f"u-{uid}", chrome_exp, 1),
            (".4399.com", "Xauth", f"x-{uid}", chrome_exp, 1),
            (".4399.com", "Puser", "18300001111", chrome_exp, 1),
            (".4399.com", "Pnick", nick, chrome_exp, 1),
        ]
        db.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?)", rows)
        db.commit()


def _create_fake_game_dir(root: Path) -> Path:
    from tests.game_entry_fixture import game_dir
    return game_dir(root)


def _make_vault(root: Path, running: list[bool] | None = None) -> tuple[SSJJAccountVault, Path, list[dict]]:
    game_dir = _create_fake_game_dir(root / "game")
    vault = SSJJAccountVault(
        vault_dir=root / "vault",
        cache_dir=root / "cache",
        handytools_dir=root / "ht",
        running_probe=lambda: running[0] if running is not None else False,
    )
    _create_cookie_db(root / "cache" / "Cookies", uid="1001001", nick="Alpha")
    acc1 = vault.capture_current_session(default_server_id=1)
    vault.upsert_account(account_id=acc1["id"], alias="主号Alpha", username="u1", server_id=1)

    _create_cookie_db(root / "cache" / "Cookies", uid="2002002", nick="Beta")
    acc2 = vault.capture_current_session(default_server_id=5)
    vault.upsert_account(account_id=acc2["id"], alias="小号Beta", username="u2", server_id=5)

    vault.set_default_account_id(acc1["id"])
    return vault, game_dir, vault.list_accounts()


class SSJJAccountStatementCoreTests(unittest.TestCase):
    def test_resolve_account_and_launch_server_override(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault, game_dir, accounts = _make_vault(root)
            acc1, acc2 = accounts[0], accounts[1]

            self.assertEqual(vault.resolve_account("")["id"], acc1["id"])
            self.assertEqual(vault.resolve_account(acc2["id"])["id"], acc2["id"])
            self.assertEqual(vault.resolve_account("2002002")["id"], acc2["id"])
            self.assertEqual(vault.resolve_account("小号beta")["id"], acc2["id"])
            with self.assertRaises(KeyError):
                vault.resolve_account("不存在的账号")

            launched = []

            def fake_popen(args, cwd=None, env=None, creationflags=0):
                launched.append((args, cwd))
                return SimpleNamespace(pid=4321)

            res = vault.launch_account(acc1["id"], game_dir, server_id=5, popen=fake_popen)
            self.assertEqual(res["server_id"], 5)
            self.assertIn("atonce=5", res["url"])
            self.assertEqual(vault.list_accounts()[0]["server_id"], 1)
            self.assertEqual(len(launched), 1)

    def test_validate_action_and_summary(self):
        default_act = action_defaults("ssjj_account_login")
        self.assertEqual(validate_action(default_act), [])
        with patch("macroflow.services.ssjj_accounts.SSJJAccountVault.list_accounts", return_value=[]):
            kind, detail, delay = action_summary(default_act)
        self.assertEqual(kind, "多账号直登")
        self.assertEqual(detail, "默认账号 · 账号默认区服")
        self.assertEqual(delay, "0 ms")

        custom = {
            **default_act,
            "account_id": "acc_demo",
            "account_alias": "月夜主号",
            "server_id": 5,
            "close_existing": False,
            "wait_for_lobby": False,
        }
        self.assertEqual(validate_action(custom), [])
        with patch("macroflow.services.ssjj_accounts.SSJJAccountVault.list_accounts", return_value=[]):
            _, detail2, _ = action_summary(custom)
        self.assertIn("月夜主号", detail2)
        self.assertIn(SERVERS[5], detail2)
        self.assertIn("不关闭旧微端", detail2)
        self.assertIn("仅启动不等待", detail2)

        bad_server = {**default_act, "server_id": 9999}
        self.assertTrue(validate_action(bad_server))
        bad_bool = {**default_act, "wait_for_lobby": "yes"}
        self.assertTrue(validate_action(bad_bool))

    def test_execute_in_script_and_workflow_with_playback_service(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            running = [False]
            vault, game_dir, accounts = _make_vault(root, running=running)
            acc2 = accounts[1]
            running[0] = True

            # Capture vault dir BEFORE creating PlaybackService because _make_vault was safe; make sure
            # _execute_ssjj_account_login uses our isolated vault instead of AppData.
            launched = []
            lobby_calls = []

            def fake_popen(args, cwd=None, env=None, creationflags=0):
                launched.append(list(args))
                return SimpleNamespace(pid=7788)

            def fake_close_app(player_self, act):
                running[0] = False

            def fake_enter_game_server(server_id, **kwargs):
                lobby_calls.append((server_id, kwargs))

            events = []
            with patch("macroflow.core.storage.load_app_settings", return_value={}):
                playback = PlaybackService(on_event=events.append)
            playback.player.execution_display = None
            self.addCleanup(playback.shutdown)

            script = MacroScript(name="账号切换脚本", actions=[
                {
                    **action_defaults("ssjj_account_login"),
                    "account_id": acc2["id"],
                    "account_alias": acc2["alias"],
                    "server_id": 1,
                    "game_dir": str(game_dir),
                    "close_existing": True,
                    "wait_for_lobby": True,
                }
            ])

            with (
                patch("macroflow.services.ssjj_accounts.SSJJAccountVault", return_value=vault),
                patch("macroflow.execution.player.apps.close_targets", return_value=[]),
                patch("macroflow.execution.player.apps.subprocess.Popen", side_effect=fake_popen),
                patch.object(playback.player, "_execute_close_app", side_effect=lambda act: fake_close_app(playback.player, act)) as close_spy,
                patch("macroflow.execution.game_server.enter_game_server", side_effect=fake_enter_game_server),
            ):
                playback.start_script(script, activate_target=False)
                self.assertTrue(playback.wait(5))

            finished = next(e for e in reversed(events) if e["kind"] == "finished")
            self.assertTrue(finished["ok"], finished)
            close_spy.assert_called_once()
            self.assertEqual(len(launched), 1)
            self.assertEqual(len(lobby_calls), 1)
            self.assertEqual(lobby_calls[0][0], 1)
            self.assertTrue(lobby_calls[0][1]["existing_client_only"])

            # Workflow execution with wait_for_lobby=False (no enter_game_server call)
            events.clear()
            launched.clear()
            lobby_calls.clear()
            running[0] = False
            step = {
                "kind": "script",
                "script": "",
                "repeats": 1,
                "enabled": True,
                "action": {
                    **action_defaults("ssjj_account_login"),
                    "account_id": "",
                    "server_id": 0,
                    "wait_for_lobby": False,
                    "game_dir": str(game_dir),
                },
            }
            self.assertIn("多账号直登", workflow_step_label(step))
            wf = Workflow(name="账号工作流", steps=[step])
            with (
                patch("macroflow.services.ssjj_accounts.SSJJAccountVault", return_value=vault),
                patch("macroflow.execution.player.apps.close_targets", return_value=[]),
                patch("macroflow.execution.player.apps.subprocess.Popen", side_effect=fake_popen),
                patch("macroflow.execution.game_server.enter_game_server", side_effect=fake_enter_game_server),
            ):
                playback.start_workflow(wf, activate_target=False, include_global_modules=False, include_script_globals=False)
                self.assertTrue(playback.wait(5))

            wf_done = next(e for e in reversed(events) if e["kind"] == "finished")
            self.assertTrue(wf_done["ok"], wf_done)
            self.assertEqual(len(launched), 1)
            self.assertEqual(lobby_calls, [])

    def test_python_dsl_roundtrips_for_script_and_workflow(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # 1. Script declarative DSL roundtrip
            act = script_account_login("主号Alpha", server_id=5, wait_for_lobby=False)
            self.assertEqual(act["type"], "ssjj_account_login")
            self.assertEqual(act["account_id"], "主号Alpha")
            self.assertEqual(act["server_id"], 5)
            self.assertFalse(act["wait_for_lobby"])

            script_path = root / "login_plan.py"
            raw_script = MacroScript(name="login_plan", actions=[act])
            source_bytes, meta_bytes = render_legacy_source(raw_script, script_path)
            source_text = source_bytes.decode("utf-8")
            self.assertIn("account_login(", source_text)
            parsed_script, spans = parse_source(source_text, script_path, metadata=json.loads(meta_bytes))
            self.assertEqual(len(spans), 1)
            self.assertEqual(parsed_script.actions[0]["type"], "ssjj_account_login")
            self.assertEqual(parsed_script.actions[0]["account_id"], "主号Alpha")
            self.assertEqual(parsed_script.actions[0]["server_id"], 5)
            self.assertFalse(parsed_script.actions[0]["wait_for_lobby"])

            # 2. Imperative ScriptContext parsing & call forwarding
            called = []

            class FakeConn:
                def send(self, payload):
                    called.append(payload)

                def recv(self):
                    return True, None

            ctx = ScriptContext(FakeConn(), root)
            ctx.account_login("小号Beta", server_id=1, clear_page_cache=False)
            self.assertEqual(called[0][0], "action")
            self.assertEqual(called[0][1]["action"]["type"], "ssjj_account_login")
            self.assertEqual(called[0][1]["action"]["account_id"], "小号Beta")
            self.assertEqual(called[0][1]["action"]["server_id"], 1)
            self.assertFalse(called[0][1]["action"]["clear_page_cache"])

            imp_path = root / "imperative_login.py"
            imp_src = textwrap.dedent('''
                def main(ctx):
                    ctx.account_login('主号Alpha', server_id=5)
            ''')
            _, imp_spans = parse_source(imp_src, imp_path)
            self.assertEqual(len(imp_spans), 1)
            self.assertEqual(imp_spans[0].action["type"], "ssjj_account_login")
            self.assertEqual(imp_spans[0].action["account_id"], "主号Alpha")

            # 3. Workflow Python DSL roundtrip
            wf_step = workflow_account_login("acc_1234", server_id=5, wait_for_lobby=True)
            self.assertEqual(wf_step["kind"], "script")
            self.assertEqual(wf_step["action"]["type"], "ssjj_account_login")
            wf_path = root / "login_wf.py"
            wf = Workflow(name="login_wf", steps=[wf_step])
            wf_bytes, wf_meta_bytes = render_workflow_source(wf, wf_path)
            wf_path.write_bytes(wf_bytes)
            wf_path.with_name(wf_path.name + ".meta").write_bytes(wf_meta_bytes)
            rebuilt = {"steps": [wf_step]}
            _restore_workflow_metadata(rebuilt, wf_path)
            self.assertEqual(rebuilt["steps"][0]["action"]["account_id"], "acc_1234")


class SSJJAccountStatementQtTests(unittest.TestCase):
    def _run_qt(self, body: str) -> None:
        setup = '''
            import os
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from unittest.mock import Mock, patch
            from PySide6.QtCore import Qt
            from PySide6.QtWidgets import QApplication
            from macroflow.services.actions import action_defaults
            from macroflow.services.session import WorkflowSession
            from macroflow.services.ssjj_accounts import SSJJAccountVault
            from macroflow.ui.qt.action_editor import ActionDialog
            from macroflow.ui.qt.pages.workflows import WorkflowsPage
            from macroflow.ui.qt.theme import apply_theme
            from macroflow.ui.qt.workflow_editor import WorkflowStepDialog
        '''
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-c", textwrap.dedent(setup) + textwrap.dedent(body)],
            cwd=root,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "MACROFLOW_DISABLE_FEISHU": "1", "PYTHONIOENCODING": "utf-8"},
            capture_output=True, text=True, encoding="utf-8", timeout=45,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_qt_action_dialog_workflow_add_form_and_step_dialog(self):
        self._run_qt('''
            fake_accounts = [
                {
                    "id": "acc_one", "alias": "主号一区", "nick": "主号", "uid": "1234567890",
                    "server_id": 1, "server_name": "双线一区", "session": {"valid": True},
                },
                {
                    "id": "acc_two", "alias": "小号二区", "nick": "小号", "uid": "9876543210",
                    "server_id": 5, "server_name": "双线二区", "session": {"valid": False},
                },
            ]
            app = QApplication([])
            apply_theme(app, 100)
            with patch.object(SSJJAccountVault, "list_accounts", return_value=fake_accounts):
                dialog = ActionDialog(None, action_defaults("ssjj_account_login"))
                try:
                    account_combo = dialog.widgets["account_id"]
                    server_combo = dialog.widgets["server_id"]
                    assert account_combo.count() == 3
                    idx = account_combo.findData("acc_two")
                    assert idx >= 0
                    account_combo.setCurrentIndex(idx)
                    sidx = server_combo.findData(5)
                    assert sidx >= 0
                    server_combo.setCurrentIndex(sidx)
                    collected = dialog._collect()
                    assert collected["type"] == "ssjj_account_login"
                    assert collected["account_id"] == "acc_two"
                    assert collected["account_alias"] == "小号二区"
                    assert collected["server_id"] == 5
                finally:
                    dialog.reject()
                    dialog.deleteLater()

                session = WorkflowSession.new("login_wf")
                ctx = Mock(
                    settings={}, library=[], autoroute_catalog=(), module_objects={},
                    workflow_session=session, python_workflow_building=False,
                    playback=Mock(running=False, paused=False), recording=Mock(running=False),
                )
                page = WorkflowsPage(ctx, embedded=True)
                page.setAttribute(Qt.WA_DontShowOnScreen, True)
                try:
                    kind_idx = page.queue_kind.findData("account_login")
                    assert kind_idx >= 0
                    page.queue_kind.setCurrentIndex(kind_idx)
                    assert page.queue_choice.count() == 3
                    assert page.queue_choice_label.text() == "账号"
                    # First add default account (data="")
                    assert page.queue_choice.currentData() == ""
                    assert page.queue_add_button.isEnabled()
                    page.queue_add_button.click()
                    # Then add explicit account acc_two
                    page.queue_choice.setCurrentIndex(page.queue_choice.findData("acc_two"))
                    page.queue_add_button.click()
                    assert len(session.steps) == 2
                    assert session.steps[1]["action"]["account_id"] == "acc_two"
                    assert session.steps[1]["action"]["account_alias"] == "小号二区"
                    assert page.model.data(page.model.index(1, 1)) == "账号直登"
                    assert "小号二区" in str(page.model.data(page.model.index(1, 2)))

                    step_dlg = WorkflowStepDialog(session.steps[1], module_objects={}, scripts=[])
                    try:
                        assert step_dlg.kind_combo.currentData() == "account_login"
                        assert step_dlg.stack.currentIndex() == 4
                        step_dlg.account_server_combo.setCurrentIndex(step_dlg.account_server_combo.findData(5))
                        updated = step_dlg.step()
                        assert updated["kind"] == "script"
                        assert updated["action"]["type"] == "ssjj_account_login"
                        assert updated["action"]["server_id"] == 5
                    finally:
                        step_dlg.reject()
                        step_dlg.deleteLater()

                    # Keep global_module stack index == 3 intact
                    g_dlg = WorkflowStepDialog({"kind": "global_module"}, module_objects={}, scripts=[])
                    try:
                        assert g_dlg.stack.currentIndex() == 3
                    finally:
                        g_dlg.reject()
                        g_dlg.deleteLater()
                finally:
                    page.hide()
                    page.setParent(None)
                    page.deleteLater()
                    app.processEvents()
        ''')

    def test_workflow_step_dialog_account_login_never_overlaps_in_narrow_drawer(self):
        self._run_qt('''
            from PySide6.QtCore import QPoint
            from PySide6.QtWidgets import QFormLayout, QLayout
            from macroflow.ui.qt.workflow_editor import new_account_login_step

            fake_accounts = [
                {
                    "id": "acc_one", "alias": "缘来の暖", "nick": "主号", "uid": "617115739",
                    "server_id": 1, "server_name": "双线一区", "session": {"valid": True},
                },
            ]
            app = QApplication([])
            with patch.object(SSJJAccountVault, "list_accounts", return_value=fake_accounts):
                step = new_account_login_step("acc_one", account_alias="缘来の暖", server_id=1)
                for scale in (100, 125):
                    apply_theme(app, scale)
                    dlg = WorkflowStepDialog(step, module_objects={}, scripts=[])
                    dlg.setAttribute(Qt.WA_DontShowOnScreen, True)
                    # Mirror exec_editor() drawer setup at 350x620
                    dlg.setProperty("editor_drawer", True)
                    dlg.setMinimumSize(0, 0)
                    dlg.layout().setSizeConstraint(QLayout.SetNoConstraint)
                    dlg.layout().setContentsMargins(14, 12, 14, 10)
                    for form in dlg.findChildren(QFormLayout):
                        form.setRowWrapPolicy(QFormLayout.WrapAllRows)
                        form.setVerticalSpacing(6)
                    try:
                        dlg.resize(350, 620)
                        dlg.show()
                        app.processEvents()
                        dlg.resize(350, 620)
                        app.processEvents()

                        controls = [
                            dlg.account_login_combo,
                            dlg.account_server_combo,
                            dlg.account_close_check,
                            dlg.account_cache_check,
                            dlg.account_wait_check,
                            dlg.account_game_dir_edit,
                            dlg.enabled_check,
                        ]
                        prev_bottom = -1
                        for widget in controls:
                            top = widget.mapTo(dlg, QPoint(0, 0)).y()
                            bottom = top + widget.height()
                            assert widget.height() >= max(14, widget.minimumSizeHint().height()), (scale, widget, widget.height())
                            assert top >= prev_bottom, (scale, widget, prev_bottom, top, bottom)
                            prev_bottom = bottom
                        dir_bottom = dlg.account_game_dir_edit.mapTo(dlg.stack, QPoint(0, dlg.account_game_dir_edit.height())).y()
                        assert dir_bottom <= dlg.stack.height(), (scale, dir_bottom, dlg.stack.height())
                    finally:
                        dlg.hide()
                        dlg.setParent(None)
                        dlg.deleteLater()
                        app.processEvents()
        ''')

    def test_workflow_add_form_inserts_below_selected_row_and_appends_when_unselected(self):
        self._run_qt('''
            from PySide6.QtWidgets import QDialog
            import macroflow.ui.qt.pages.workflows as wf_mod

            fake_accounts = [
                {
                    "id": "acc_one", "alias": "主号", "nick": "主号", "uid": "111111111",
                    "server_id": 1, "server_name": "双线一区", "session": {"valid": True},
                },
            ]
            app = QApplication([])
            apply_theme(app, 100)
            session = WorkflowSession.new("insert_order")
            for name in ("step_A.py", "step_B.py", "step_C.py"):
                session.add_step({"kind": "script", "script": name})
            ctx = Mock(
                settings={}, library=[], autoroute_catalog=(), module_objects={},
                workflow_session=session, python_workflow_building=False,
                playback=Mock(running=False, paused=False), recording=Mock(running=False),
            )
            with patch.object(SSJJAccountVault, "list_accounts", return_value=fake_accounts):
                page = WorkflowsPage(ctx, embedded=True)
                try:
                    page.queue_kind.setCurrentIndex(page.queue_kind.findData("account_login"))
                    page.queue_choice.setCurrentIndex(page.queue_choice.findData("acc_one"))

                    # Select row 0 (step_A.py) -> adding must insert right below it at index 1
                    page.view.selectRow(0)
                    page.queue_add_button.click()
                    assert len(session.steps) == 4
                    assert [s.get("script") or s.get("action", {}).get("type") for s in session.steps] == [
                        "step_A.py", "ssjj_account_login", "step_B.py", "step_C.py"
                    ]
                    assert page._selected_rows() == [1]

                    # Selecting row 2 (step_B.py) and using _queue_configure inserts right below step_B at index 3
                    page.view.selectRow(2)
                    page.queue_choice.setCurrentIndex(page.queue_choice.findData(""))
                    with patch.object(wf_mod, "exec_editor", return_value=QDialog.Accepted):
                        page.queue_config_button.click()
                    assert len(session.steps) == 5
                    assert [s.get("script") or s.get("action", {}).get("account_id") for s in session.steps] == [
                        "step_A.py", "acc_one", "step_B.py", "", "step_C.py"
                    ]
                    assert page._selected_rows() == [3]

                    # With no selection -> appends at the end
                    page.view.clearSelection()
                    page.queue_choice.setCurrentIndex(page.queue_choice.findData("acc_one"))
                    page.queue_add_button.click()
                    assert len(session.steps) == 6
                    assert session.steps[-1]["action"]["account_id"] == "acc_one"
                    assert page._selected_rows() == [5]
                finally:
                    page.hide()
                    page.setParent(None)
                    page.deleteLater()
                    app.processEvents()
        ''')


if __name__ == "__main__":
    unittest.main()
