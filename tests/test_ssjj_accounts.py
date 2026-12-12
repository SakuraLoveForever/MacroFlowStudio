"""Real end-to-end tests for SSJJ DPAPI multi-account vault, direct launch, and DPI text fit."""
from __future__ import annotations

import contextlib
from hashlib import file_digest
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import textwrap
import time
import unittest
from unittest.mock import patch

from macroflow.services.ssjj_accounts import (
    SSJJAccountVault,
    inspect_cookie_db,
    protect_secret,
    unprotect_secret,
)


def _create_mock_cookie_db(path: Path, *, uid: str, nick: str, pauth: str, expires_delta: float = 86400.0) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    chrome_exp = int((time.time() + expires_delta + 11644473600) * 1000000)
    with contextlib.closing(sqlite3.connect(path)) as db:
        db.execute(
            "CREATE TABLE cookies (host_key TEXT, name TEXT, value TEXT, expires_utc INTEGER, persistent INTEGER)"
        )
        rows = [
            (".4399.com", "Pauth", pauth, chrome_exp, 1),
            (".4399.com", "Uauth", f"u-{uid}", chrome_exp, 1),
            (".4399.com", "Xauth", f"x-{uid}", chrome_exp, 1),
            (".4399.com", "Puser", uid, chrome_exp, 1),
            (".4399.com", "Pnick", nick, chrome_exp, 1),
        ]
        db.executemany("INSERT INTO cookies VALUES (?, ?, ?, ?, ?)", rows)
        db.commit()


def _create_fake_game_dir(root: Path) -> Path:
    from tests.game_entry_fixture import game_dir
    return game_dir(root)


class SSJJAccountVaultTests(unittest.TestCase):
    def test_windows_dpapi_roundtrip_and_no_plaintext_on_disk(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            vault = SSJJAccountVault(
                vault_dir=root / "vault",
                cache_dir=root / "cache",
                handytools_dir=root / "ht",
                running_probe=lambda: False,
            )
            secret = "P@ssw0rd!中文#99"
            token = protect_secret(secret)
            self.assertTrue(token.startswith("dpapi:"))
            self.assertEqual(unprotect_secret(token), secret)

            acc = vault.upsert_account(alias="主号测试", username="ssjj_user_01", password=secret, server_id=12)
            self.assertTrue(acc["has_password"])
            self.assertEqual(acc["server_id"], 12)
            raw_text = vault.index_path.read_text(encoding="utf-8")
            self.assertNotIn(secret, raw_text)
            self.assertIn("dpapi:", raw_text)
            self.assertEqual(vault.decrypt_password(acc["id"]), secret)

            # Updating server without providing password keeps existing encrypted password
            updated = vault.upsert_account(
                account_id=acc["id"], alias="主号测试", username="ssjj_user_01", server_id=1,
            )
            self.assertEqual(updated["server_id"], 1)
            self.assertEqual(vault.decrypt_password(acc["id"]), secret)

    def test_capture_switch_rollback_cache_clear_and_launch(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "Microclient_64"
            game_dir = _create_fake_game_dir(root / "SSJJ-4399")
            running = [False]
            vault = SSJJAccountVault(
                vault_dir=root / "vault",
                cache_dir=cache_dir,
                handytools_dir=root / "ht",
                running_probe=lambda: running[0],
            )

            # Account A session active in cache_dir
            _create_mock_cookie_db(cache_dir / "Cookies", uid="13800001111", nick="玩家A", pauth="tok-A")
            (cache_dir / "Local Storage").mkdir(parents=True, exist_ok=True)
            (cache_dir / "Local Storage" / "a.ldb").write_text("state-A", encoding="utf-8")
            (cache_dir / "data_0").write_bytes(b"stale-page-cache")
            (cache_dir / "GPUCache").mkdir()

            acc_a = vault.capture_current_session(default_server_id=1)
            self.assertEqual(acc_a["uid"], "13800001111")
            self.assertTrue(acc_a["session"]["valid"])

            # Account B session active -> capture as B
            _create_mock_cookie_db(cache_dir / "Cookies", uid="13900002222", nick="玩家B", pauth="tok-B")
            (cache_dir / "Local Storage" / "a.ldb").write_text("state-B", encoding="utf-8")
            acc_b = vault.capture_current_session(default_server_id=2)
            self.assertEqual(acc_b["uid"], "13900002222")

            # Running client refuses launch/capture
            running[0] = True
            with self.assertRaises(RuntimeError):
                vault.launch_account(acc_a["id"], game_dir)
            with self.assertRaises(RuntimeError):
                vault.capture_current_session()
            running[0] = False

            # Launch Account A while cache currently holds Account B -> switches cache to A + clears data_0/GPUCache
            spawned = []

            class _Proc:
                pid = 4242

            res_a = vault.launch_account(
                acc_a["id"],
                game_dir,
                clear_page_cache=True,
                popen=lambda args, **kw: spawned.append((args, kw)) or _Proc(),
            )
            self.assertEqual(res_a["mode"], "direct_session")
            self.assertEqual(res_a["pid"], 4242)
            self.assertEqual(res_a["url"], "https://my.4399.com/yxssjj/wd?atonce=1")
            self.assertEqual(spawned[0][0][1], "https://my.4399.com/yxssjj/wd?atonce=1")
            self.assertEqual(spawned[0][1]["env"].get("SSJJ_PLATFORM"), "4399")
            self.assertFalse((cache_dir / "data_0").exists())
            self.assertFalse((cache_dir / "GPUCache").exists())
            self.assertEqual(inspect_cookie_db(cache_dir / "Cookies")["uid"], "13800001111")
            self.assertEqual((cache_dir / "Local Storage" / "a.ldb").read_text(encoding="utf-8"), "state-A")
            self.assertTrue(any(vault.rollback_dir.iterdir()))

            # Uncaptured Account C launches in clean manual_login mode (old cookies removed)
            acc_c = vault.upsert_account(alias="小号C", username="alt_c", password="pw_c", server_id=3)
            res_c = vault.launch_account(
                acc_c["id"],
                game_dir,
                popen=lambda args, **kw: spawned.append((args, kw)) or _Proc(),
            )
            self.assertEqual(res_c["mode"], "manual_login")
            self.assertEqual(spawned[-1][0][1], "https://my.4399.com/yxssjj/wd?atonce=3")
            self.assertFalse((cache_dir / "Cookies").exists())

    def test_import_handytools_backups_readonly_and_expiry(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            ht_dir = root / "HandyTools"
            backup = ht_dir / "backups" / "20261209-100000-000001-abcdef12"
            backup.mkdir(parents=True)
            _create_mock_cookie_db(backup / "Cookies", uid="15512345678", nick="旧号", pauth="tok-ht")
            (backup / "Local Storage").mkdir()
            (backup / "Local Storage" / "k.txt").write_text("v", encoding="utf-8")
            info = inspect_cookie_db(backup / "Cookies")
            manifest = {"files": {}, "directories": ["Local Storage"]}
            for p in sorted(backup.rglob("*")):
                if p.is_file():
                    with p.open("rb") as fh:
                        manifest["files"][p.relative_to(backup).as_posix()] = file_digest(fh, "sha256").hexdigest()
            (backup / "metadata.json").write_text(
                json.dumps({"format": 2, "created": "2026-12-09T10:00:00+08:00", "fingerprint": info["fingerprint"], "manifest": manifest}),
                encoding="utf-8",
            )
            # Also add an expired backup to verify skipping
            expired = ht_dir / "backups" / "20261208-090000-000001-12345678"
            expired.mkdir(parents=True)
            _create_mock_cookie_db(expired / "Cookies", uid="16600000000", nick="过期", pauth="tok-exp", expires_delta=-100)

            vault = SSJJAccountVault(vault_dir=root / "vault", cache_dir=root / "cache", handytools_dir=ht_dir, running_probe=lambda: False)
            res = vault.import_handytools_backups()
            self.assertEqual(res["imported"], 1)
            self.assertEqual(res["skipped"], 1)
            self.assertEqual(res["accounts"][0]["uid"], "15512345678")
            self.assertTrue((backup / "metadata.json").is_file())

    def test_same_phone_multiple_accounts_separated_by_pauth_uid(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "Microclient_64"
            vault = SSJJAccountVault(vault_dir=root / "vault", cache_dir=cache_dir, running_probe=lambda: False)
            _create_mock_cookie_db(
                cache_dir / "Cookies",
                uid="18300000269",
                nick="上杉绘梨衣x路明非",
                pauth="3406844606|1000|aaa",
            )
            acc1 = vault.capture_current_session()
            _create_mock_cookie_db(
                cache_dir / "Cookies",
                uid="18300000269",
                nick="864923710c",
                pauth="3830641014|2000|bbb",
            )
            acc2 = vault.capture_current_session()
            accounts = vault.list_accounts()
            self.assertEqual(len(accounts), 2)
            self.assertEqual({a["id"] for a in accounts}, {acc1["id"], acc2["id"]})
            self.assertEqual({a["uid"] for a in accounts}, {"3406844606", "3830641014"})
            self.assertEqual({a["nick"] for a in accounts}, {"上杉绘梨衣x路明非", "864923710c"})

    def test_cache_guard_triggers_auto_backup_on_client_exit(self):
        from macroflow.execution.cache_guard import CacheGuard

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache_dir = root / "Microclient_64"
            _create_mock_cookie_db(
                cache_dir / "Cookies", uid="18300000269", nick="自动备份号", pauth="3406844606|100|zzz",
            )
            (cache_dir / "data_0").write_bytes(b"cache")
            vault = SSJJAccountVault(vault_dir=root / "vault", cache_dir=cache_dir, running_probe=lambda: False)
            states = iter([True, False])

            def probe():
                try:
                    return next(states)
                except StopIteration:
                    guard_obj._stop.set()
                    return False

            guard_obj = CacheGuard(
                profile=cache_dir,
                running_probe=probe,
                sleep=lambda _s: None,
                settle_seconds=0.0,
                poll_seconds=0.01,
                on_after_clean=vault.backup_current_if_changed,
            )
            guard_obj._loop()
            self.assertFalse((cache_dir / "data_0").exists())
            self.assertEqual(len(vault.list_accounts()), 1)
            self.assertTrue(vault.list_accounts()[0]["session"]["valid"])


class SSJJUIGeometryAndPageTests(unittest.TestCase):
    def _run_qt(self, body: str) -> None:
        root = Path(__file__).resolve().parents[1]
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", "-c", textwrap.dedent(body)],
            cwd=root,
            env={**os.environ, "QT_QPA_PLATFORM": "offscreen", "MACROFLOW_DISABLE_FEISHU": "1", "PYTHONIOENCODING": "utf-8"},
            capture_output=True, text=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)

    def test_management_hub_and_workbench_labels_never_compress_at_100_and_125_scale(self):
        self._run_qt('''
            from collections import deque
            from types import SimpleNamespace
            from unittest.mock import Mock
            from PySide6.QtCore import QRect
            from PySide6.QtWidgets import QApplication, QFrame, QLabel, QWidget
            from macroflow.ui.qt.management_hub import ManagementHubPage
            from macroflow.ui.qt.task_workbench import TaskWorkbench
            from macroflow.ui.qt.theme import FONT_SCALE_KEY, apply_theme

            class _Owner(QWidget):
                workflows_page = SimpleNamespace(can_run=True, open_path=lambda *_a: False)
                def _pick_target_window(self): return None
                def _on_workbench_topmost(self, *_a): return None
                def select_page(self, *_a): return None
                def open_server_shortcut(self, *_a): return None
                def _can_change_task(self): return True

            for scale in (100, 125):
                app = QApplication.instance() or QApplication([])
                app.setProperty(FONT_SCALE_KEY, scale)
                apply_theme(app, font_scale=scale)

                hub = ManagementHubPage()
                hub.resize(900, 620)
                hub.show()
                app.processEvents()
                for key, tile in hub.tile_buttons.items():
                    labels = tile.findChildren(QLabel)
                    text_labels = [l for l in labels if l.text().strip() and l.text() != '›']
                    assert len(text_labels) == 2, (scale, key, [l.text() for l in labels])
                    for lbl in text_labels:
                        fm_h = lbl.fontMetrics().height()
                        assert lbl.height() >= fm_h - 1, (scale, key, lbl.text(), lbl.height(), fm_h)
                        assert tile.rect().contains(lbl.geometry()), (scale, key, lbl.text(), tile.rect(), lbl.geometry())
                    top, bottom = sorted(text_labels, key=lambda l: l.geometry().y())
                    # Ensure top & bottom lines never vertically overlap
                    top_bottom = top.mapTo(tile, top.rect().bottomLeft()).y()
                    bot_top = bottom.mapTo(tile, bottom.rect().topLeft()).y()
                    assert top_bottom < bot_top, (scale, key, top_bottom, bot_top)
                hub.close()

                ctx = Mock(
                    settings={}, library=[], autoroute_catalog=(), bound_window=None, bound_title='',
                    library_refresh_running=False, library_refresh_cancelling=False,
                    workflow_session=None, log_lines=deque(),
                )
                owner = _Owner()
                owner.resize(1080, 660)
                wb = TaskWorkbench(ctx, owner)
                wb.setParent(None)
                wb.resize(880, 640)
                wb.show()
                app.processEvents()
                for key, btn in wb.shortcut_buttons.items():
                    assert 56 <= btn.height() <= 140, (scale, key, btn.height())
                    t_lbl, s_lbl = [l for l in btn.findChildren(QLabel) if l.objectName() in ('StudioShortcutTitle', 'StudioShortcutSub')]
                    assert t_lbl.height() >= t_lbl.fontMetrics().height() - 1, (scale, key, t_lbl.height(), t_lbl.fontMetrics().height())
                    assert s_lbl.height() >= s_lbl.fontMetrics().height() - 1, (scale, key, s_lbl.height(), s_lbl.fontMetrics().height())
                    assert t_lbl.mapTo(btn, t_lbl.rect().bottomLeft()).y() < s_lbl.mapTo(btn, s_lbl.rect().topLeft()).y()
                for metric_tile in wb.findChildren(QFrame, 'StudioMetricTile'):
                    assert 56 <= metric_tile.height() <= 140, (scale, metric_tile.height())
                    m_lbl, m_val = [l for l in metric_tile.findChildren(QLabel)]
                    assert m_lbl.height() >= m_lbl.fontMetrics().height() - 1
                    assert m_val.height() >= m_val.fontMetrics().height() - 1
                    assert m_lbl.geometry().bottom() < m_val.geometry().top()
                wb.close()
        ''')

    def test_ssjj_accounts_page_end_to_end(self):
        self._run_qt('''
            from pathlib import Path
            import sqlite3
            from tempfile import TemporaryDirectory
            import time
            from types import SimpleNamespace
            from unittest.mock import patch
            from PySide6.QtWidgets import QApplication
            from macroflow.services.ssjj_accounts import SSJJAccountVault
            from macroflow.ui.qt.pages.ssjj_accounts import SSJJAccountsPage
            from macroflow.ui.qt.theme import apply_theme
            from tests.test_ssjj_accounts import _create_fake_game_dir, _create_mock_cookie_db

            app = QApplication([])
            apply_theme(app)
            with TemporaryDirectory() as tmp:
                root = Path(tmp)
                game_dir = _create_fake_game_dir(root / "SSJJ-4399")
                cache_dir = root / "Microclient_64"
                _create_mock_cookie_db(cache_dir / "Cookies", uid="13811112222", nick="老号", pauth="tok-ui")

                vault = SSJJAccountVault(vault_dir=root / "vault", cache_dir=cache_dir, handytools_dir=root / "ht", running_probe=lambda: False)
                launched = []
                ctx = SimpleNamespace(settings={"ssjj_game_dir": str(game_dir)}, save_settings=lambda: None, noticeRequested=None)
                page = SSJJAccountsPage(ctx, vault=vault, popen=lambda args, **kw: launched.append(args) or SimpleNamespace(pid=9001))
                page.resize(920, 620)
                page.show()
                app.processEvents()

                # Top capture button must capture active session without treating clicked(bool) as account_id
                page.capture_current_button.click()
                assert "失败" not in page.status_banner.text(), page.status_banner.text()
                assert len(page.account_cards) == 1
                captured_aid = next(iter(page.account_cards))
                assert page.account_cards[captured_aid]["login_button"].text() == "直接登录"

                # Reset to add a second account via UI editor
                page.reset_editor()
                page.alias_edit.setText("UI主号")
                page.username_edit.setText("ui_master")
                page.password_edit.setText("MySecret#88")
                idx = page.server_combo.findData(2)
                page.server_combo.setCurrentIndex(idx)
                page.save_account_button.click()
                assert len(page.account_cards) == 2
                aid = page._editing_id

                # Copy encrypted password onto clipboard via UI button
                page.account_cards[aid]["copy_pass_button"].click()
                assert QApplication.clipboard().text() == "MySecret#88"

                # Capture session from cache into this account, then launch direct
                page.account_cards[aid]["capture_button"].click()
                assert page.account_cards[aid]["login_button"].text() == "直接登录"
                page.account_cards[aid]["login_button"].click()
                assert launched and launched[0][1] == "https://my.4399.com/yxssjj/wd?atonce=2"

                # Delete both via mocked confirmation_dialog
                with patch("macroflow.ui.qt.pages.ssjj_accounts.confirmation_dialog") as dlg:
                    dlg.return_value.Accepted = 1
                    dlg.return_value.exec.return_value = 1
                    page.account_cards[aid]["delete_button"].click()
                    page.account_cards[captured_aid]["delete_button"].click()
                assert len(page.account_cards) == 0
                page.close()
        ''')

    def test_ssjj_accounts_page_never_clips_horizontally_at_1080_and_820(self):
        self._run_qt('''
            from pathlib import Path
            from tempfile import TemporaryDirectory
            from types import SimpleNamespace
            from PySide6.QtWidgets import QApplication
            from macroflow.services.ssjj_accounts import SSJJAccountVault
            from macroflow.ui.qt.pages.ssjj_accounts import SSJJAccountsPage
            from macroflow.ui.qt.theme import FONT_SCALE_KEY, apply_theme
            from tests.test_ssjj_accounts import _create_fake_game_dir, _create_mock_cookie_db

            app = QApplication([])
            for scale in (100, 125):
                app.setProperty(FONT_SCALE_KEY, scale)
                apply_theme(app, font_scale=scale)
                with TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    game_dir = _create_fake_game_dir(root / "SSJJ-4399")
                    cache_dir = root / "Microclient_64"
                    vault = SSJJAccountVault(vault_dir=root / "vault", cache_dir=cache_dir, running_probe=lambda: False)
                    _create_mock_cookie_db(cache_dir / "Cookies", uid="18300000269", nick="上杉绘梨衣x路明非", pauth="3406844606|10|a")
                    a1 = vault.capture_current_session()
                    vault.upsert_account(account_id=a1["id"], alias=a1["alias"], username="18350100269", password="pw1", server_id=1)
                    vault.set_default_account_id(a1["id"])
                    _create_mock_cookie_db(cache_dir / "Cookies", uid="18300000269", nick="864923710c", pauth="3830641014|20|b")
                    vault.capture_current_session()

                    ctx = SimpleNamespace(settings={"ssjj_game_dir": str(game_dir)}, save_settings=lambda: None, noticeRequested=None)
                    page = SSJJAccountsPage(ctx, vault=vault)
                    for width, height in ((900, 560), (640, 420)):
                        page.resize(width, height)
                        page.show()
                        app.processEvents()
                        vw = page.viewport().width()
                        assert page.widget().width() <= vw, (scale, width, page.widget().width(), vw)
                        controls = [
                            page.add_account_button, page.capture_current_button,
                            page.save_account_button, page.reset_account_button, page.copy_pw_edit_button,
                        ]
                        for card_map in page.account_cards.values():
                            controls.extend(
                                w for k, w in card_map.items() if k != "frame"
                            )
                        for ctrl in controls:
                            right_x = ctrl.mapTo(page.viewport(), ctrl.rect().topRight()).x()
                            assert right_x <= vw, (scale, width, ctrl.objectName() or type(ctrl).__name__, right_x, vw)
                    page.hide()
                    page.setParent(None)
                    page.deleteLater()
                    app.processEvents()
        ''')
