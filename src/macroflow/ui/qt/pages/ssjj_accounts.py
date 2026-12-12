"""SSJJ Multi-Account Vault & Direct Server Login page."""
from __future__ import annotations

import subprocess
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QBoxLayout,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from macroflow.execution.adventure_recovery import SERVERS
from macroflow.execution.background_policy import private_desktop_enabled
from macroflow.execution.workspace_instance import current_workspace
from macroflow.services.ssjj_accounts import SSJJAccountVault, mask_uid
from ..theme import tabler_icon
from ..widgets.common import migrated_button, standard_button
from ..widgets.dialog import confirmation_dialog
from ..widgets.flow import FlowLayout


class SSJJAccountsPage(QScrollArea):
    """Store multiple encrypted SSJJ/4399 accounts and launch direct into target servers."""

    def __init__(
        self,
        context,
        parent: QWidget | None = None,
        *,
        vault: SSJJAccountVault | None = None,
        popen=subprocess.Popen,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.vault = vault or SSJJAccountVault()
        self._popen = popen
        self._editing_id: str | None = None
        self._accounts: list[dict] = []
        self.account_cards: dict[str, dict] = {}

        self.setObjectName("SSJJAccountsPage")
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        body = QWidget()
        body.setObjectName("PageRoot")
        self.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(14, 12, 14, 12)
        root.setSpacing(10)
        self._stacked: bool | None = None

        # Header
        header = QHBoxLayout()
        header.setSpacing(10)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_lbl = QLabel("生死狙击 · 多账号直登中心")
        title_lbl.setObjectName("PageTitle")
        sub_lbl = QLabel("本地 Windows DPAPI 加密保管多个 4399 账号密码 + 微端会话快照，切换大号小号免重输直接进区服")
        sub_lbl.setObjectName("Muted")
        sub_lbl.setWordWrap(True)
        sub_lbl.setMinimumWidth(60)
        title_col.addWidget(title_lbl)
        title_col.addWidget(sub_lbl)
        header.addLayout(title_col, 1)

        self.add_account_button = migrated_button("＋ 新增账号", primary=True)
        self.add_account_button.clicked.connect(self.reset_editor)
        header.addWidget(self.add_account_button, 0, Qt.AlignVCenter)
        root.addLayout(header)

        # Client Environment & Capture Strip (responsive two-section box)
        env_card = QFrame()
        env_card.setObjectName("StudioHubCard")
        self._env_layout = QBoxLayout(QBoxLayout.LeftToRight, env_card)
        self._env_layout.setContentsMargins(12, 9, 12, 9)
        self._env_layout.setSpacing(8)
        env_left = QHBoxLayout()
        env_left.setSpacing(8)
        self.client_badge = QLabel("未检测微端")
        self.client_badge.setObjectName("WarmChip")
        self.client_path_label = QLabel()
        self.client_path_label.setObjectName("Muted")
        self.client_path_label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        self.client_path_label.setMinimumWidth(40)
        env_left.addWidget(self.client_badge)
        env_left.addWidget(self.client_path_label, 1)

        env_right = FlowLayout(spacing=6)
        self.change_dir_button = standard_button("导入入口")
        entry_menu = QMenu(self.change_dir_button)
        entry_menu.addAction('选择程序或快捷方式…', self._choose_game_file)
        entry_menu.addAction('选择游戏安装文件夹…', self._choose_game_dir)
        self.change_dir_button.setMenu(entry_menu)
        self.preflight_button = standard_button('启动前检查', self._check_game_entry)
        self.capture_current_button = standard_button(
            "采集当前微端登录态", lambda _c=False: self._capture_current(),
        )
        self.capture_current_button.setIcon(tabler_icon("download"))
        self.clear_cache_check = QCheckBox("启动前清页面缓存")
        self.clear_cache_check.setChecked(True)
        self.clear_cache_check.setToolTip("清理 data_*/index/GPUCache 避免 114 页面失败，登录 Cookie 完整保留")
        env_right.addWidget(self.clear_cache_check)
        env_right.addWidget(self.change_dir_button)
        env_right.addWidget(self.preflight_button)
        env_right.addWidget(self.capture_current_button)
        self._env_layout.addLayout(env_left, 1)
        self._env_layout.addLayout(env_right, 0)
        root.addWidget(env_card)

        self.status_banner = QLabel("提示：点击账号卡片「直接登录」即可免密切换缓存并拉起选定区服。")
        self.status_banner.setObjectName("StudioHintBanner")
        self.status_banner.setWordWrap(True)
        self.status_banner.setMinimumWidth(60)
        root.addWidget(self.status_banner)

        # Main 2-column body: Account List (left 3) + Account Details Editor (right 2)
        self._split_layout = QBoxLayout(QBoxLayout.LeftToRight)
        self._split_layout.setSpacing(10)

        list_holder = QWidget()
        self._list_layout = QVBoxLayout(list_holder)
        self._list_layout.setContentsMargins(0, 0, 0, 0)
        self._list_layout.setSpacing(10)
        self._split_layout.addWidget(list_holder, 3)

        # Right Editor Card
        editor_card = QFrame()
        editor_card.setObjectName("StudioHubCard")
        editor_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        self._editor_card = editor_card
        ed = QVBoxLayout(editor_card)
        ed.setContentsMargins(12, 10, 12, 12)
        ed.setSpacing(6)

        ed_head = QHBoxLayout()
        self.editor_title = QLabel("新增生死狙击账号")
        self.editor_title.setObjectName("CardTitle")
        self.editor_title.setMinimumWidth(60)
        dpapi_pill = QLabel("DPAPI 本机加密")
        dpapi_pill.setObjectName("Chip")
        ed_head.addWidget(self.editor_title, 1)
        ed_head.addWidget(dpapi_pill)
        ed.addLayout(ed_head)

        ed.addWidget(self._field_label("账号备注名"))
        self.alias_edit = QLineEdit()
        self.alias_edit.setMinimumWidth(60)
        self.alias_edit.setPlaceholderText("例如：主号 · 暗夜突袭")
        ed.addWidget(self.alias_edit)

        ed.addWidget(self._field_label("4399 账号 / 手机号（可选）"))
        self.username_edit = QLineEdit()
        self.username_edit.setMinimumWidth(60)
        self.username_edit.setPlaceholderText("用于首次登录或缓存失效时快捷复制")
        ed.addWidget(self.username_edit)

        ed.addWidget(self._field_label("登录密码（仅本机 DPAPI 密文保存，可选）"))
        pw_row = QHBoxLayout()
        pw_row.setSpacing(4)
        self.password_edit = QLineEdit()
        self.password_edit.setMinimumWidth(60)
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.password_edit.setPlaceholderText("输入密码后加密存储")
        self.toggle_pw_button = standard_button("显示", self._toggle_password_echo)
        self.toggle_pw_button.setMinimumWidth(0)
        self.copy_pw_edit_button = standard_button("复制", self._copy_editing_password)
        self.copy_pw_edit_button.setMinimumWidth(0)
        pw_row.addWidget(self.password_edit, 1)
        pw_row.addWidget(self.toggle_pw_button)
        pw_row.addWidget(self.copy_pw_edit_button)
        ed.addLayout(pw_row)

        ed.addWidget(self._field_label("默认直登区服"))
        self.server_combo = QComboBox()
        self.server_combo.setMinimumWidth(60)
        self._populate_servers(self.server_combo, 1)
        ed.addWidget(self.server_combo)

        guide = QLabel(
            "已有 4399 会话可点「直接登录」免密进区；首次或过期请开微端并复制账密登录后点「采集当前微端登录态」。"
        )
        guide.setObjectName("Muted")
        guide.setWordWrap(True)
        guide.setMinimumWidth(60)
        guide.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        ed.addWidget(guide)

        ed_actions = QHBoxLayout()
        ed_actions.setSpacing(6)
        self.save_account_button = migrated_button("保存账号信息", primary=True)
        self.save_account_button.clicked.connect(self._save_editor)
        self.reset_account_button = standard_button("清空 / 新建", self.reset_editor)
        ed_actions.addWidget(self.save_account_button, 1)
        ed_actions.addWidget(self.reset_account_button)
        ed.addLayout(ed_actions)

        self._split_layout.addWidget(editor_card, 2)
        root.addLayout(self._split_layout, 1)

        self._refresh_game_dir()
        self.refresh_accounts()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_responsive_layout()

    def _apply_responsive_layout(self) -> None:
        vw = self.viewport().width()
        stacked = vw < 760
        if stacked == self._stacked:
            return
        self._stacked = stacked
        self._env_layout.setDirection(QBoxLayout.TopToBottom if stacked else QBoxLayout.LeftToRight)
        self._split_layout.setDirection(QBoxLayout.TopToBottom if stacked else QBoxLayout.LeftToRight)
        self._split_layout.setStretch(0, 0 if stacked else 3)
        self._split_layout.setStretch(1, 0 if stacked else 2)

    @staticmethod
    def _field_label(text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setObjectName("Muted")
        return lbl

    @staticmethod
    def _populate_servers(combo: QComboBox, selected_id: int) -> None:
        combo.clear()
        for sid, name in SERVERS.items():
            combo.addItem(f"{name} ({sid})", sid)
        idx = combo.findData(int(selected_id))
        combo.setCurrentIndex(max(0, idx))

    def _game_dir(self) -> Path | None:
        settings = getattr(self.context, "settings", {}) or {}
        configured = settings.get("ssjj_game_dir")
        return self.vault.detect_game_dir(configured)

    def _refresh_game_dir(self) -> None:
        detected = self._game_dir()
        if detected is not None:
            exe = detected / "MicroClient64" / "MicroClient.exe"
            self.client_badge.setObjectName("Chip")
            self.client_badge.setText("已定位微端")
            self.client_path_label.setText(str(exe))
        else:
            self.client_badge.setObjectName("WarmChip")
            self.client_badge.setText("未定位微端")
            self.client_path_label.setText("请点击「导入入口」通过文件选择器选择程序、快捷方式或游戏文件夹")
        self.client_badge.style().unpolish(self.client_badge)
        self.client_badge.style().polish(self.client_badge)

    def _set_banner(self, text: str, level: str = "info") -> None:
        self.status_banner.setText(text)
        notice = getattr(self.context, "noticeRequested", None)
        if notice is not None and level != "silent":
            try:
                notice.emit(text, "生死狙击多账号", 4000)
            except Exception:
                pass

    def _choose_game_dir(self) -> None:
        current = self._game_dir()
        chosen = QFileDialog.getExistingDirectory(
            self, "选择生死狙击客户端根目录", str(current or Path.home()),
        )
        if not chosen:
            return
        self._show_entry_check(chosen, importing=True)

    def _choose_game_file(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self, '选择生死狙击程序或桌面快捷方式', str(self._game_dir() or Path.home()),
            '游戏程序或快捷方式 (*.exe *.lnk)',
        )
        if chosen:
            self._show_entry_check(chosen, importing=True)

    def _check_game_entry(self) -> None:
        source = self.context.settings.get('ssjj_game_dir') or self._game_dir()
        if not source:
            self._set_banner('尚未选择游戏入口，请先点击「导入入口」。')
            return
        self._show_entry_check(source, importing=False)

    def _show_entry_check(self, source, *, importing) -> None:
        from ..game_entry import GameEntryDialog
        if getattr(self, '_entry_dialog', None) is not None:
            self._entry_dialog.raise_()
            self._entry_dialog.activateWindow()
            return
        dialog = self._entry_dialog = GameEntryDialog(
            self, source, running_probe=self.vault._running_probe,
            on_apply=self._apply_game_entry if importing else None,
        )
        dialog.finished.connect(lambda: setattr(self, '_entry_dialog', None))
        dialog.open()

    def _apply_game_entry(self, result) -> None:
        from macroflow.services.game_entry import save_entry_settings
        save_entry_settings(self.context.settings, result, self.context.save_settings)
        self._refresh_game_dir()
        self._set_banner(f'已保存微端目录：{result.root}；尚未启动游戏。')

    def _toggle_password_echo(self) -> None:
        showing = self.password_edit.echoMode() == QLineEdit.Normal
        self.password_edit.setEchoMode(QLineEdit.Password if showing else QLineEdit.Normal)
        self.toggle_pw_button.setText("显示" if showing else "隐藏")

    def _copy_text(self, value: str, label: str) -> None:
        if not value:
            self._set_banner(f"该账号未保存{label}。", "silent")
            return
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText(value)
        self._set_banner(f"已复制{label}到剪贴板。", "silent")

    def _copy_editing_password(self) -> None:
        typed = self.password_edit.text()
        if typed:
            self._copy_text(typed, "密码")
            return
        if self._editing_id:
            try:
                secret = self.vault.decrypt_password(self._editing_id)
                self._copy_text(secret, "密码")
                return
            except Exception as exc:
                self._set_banner(f"读取密码失败：{exc}")
                return
        self._set_banner("当前没有可复制的密码。", "silent")

    def reset_editor(self) -> None:
        self._editing_id = None
        self.editor_title.setText("新增生死狙击账号")
        self.alias_edit.clear()
        self.username_edit.clear()
        self.password_edit.clear()
        self.password_edit.setPlaceholderText("输入密码后加密存储")
        self.password_edit.setEchoMode(QLineEdit.Password)
        self.toggle_pw_button.setText("显示")
        self._populate_servers(self.server_combo, 1)

    def _edit_account(self, account_id: str) -> None:
        acc = next((a for a in self._accounts if a["id"] == account_id), None)
        if acc is None:
            return
        self._editing_id = account_id
        self.editor_title.setText(f"编辑账号 · {acc['alias']}")
        self.alias_edit.setText(acc["alias"])
        self.username_edit.setText(acc["username"])
        self.password_edit.clear()
        self.password_edit.setPlaceholderText(
            "已 DPAPI 加密保存（留空则保留原密码）" if acc["has_password"] else "输入密码后加密存储"
        )
        self._populate_servers(self.server_combo, acc["server_id"])

    def _save_editor(self) -> None:
        alias = self.alias_edit.text().strip()
        username = self.username_edit.text().strip()
        pw = self.password_edit.text()
        server_id = int(self.server_combo.currentData() or 1)
        try:
            saved = self.vault.upsert_account(
                account_id=self._editing_id,
                alias=alias,
                username=username,
                password=pw if pw else None,
                server_id=server_id,
                keep_existing_password=True,
            )
        except Exception as exc:
            self._set_banner(f"保存失败：{exc}")
            return
        self.refresh_accounts()
        self._edit_account(saved["id"])
        self._set_banner(f"已安全保存账号「{saved['alias']}」（密文存储，无明文落盘）。")

    def _capture_current(self, *, account_id: str | None = None) -> None:
        try:
            acc = self.vault.capture_current_session(
                account_id=account_id,
                default_server_id=int(self.server_combo.currentData() or 1),
            )
        except Exception as exc:
            self._set_banner(f"采集登录态失败：{exc}")
            return
        self.refresh_accounts()
        self._edit_account(acc["id"])
        self._set_banner(f"已采集当前微端登录态到「{acc['alias']}」（UID {mask_uid(acc['uid'])}），下次可直接免密登录。")

    def _toggle_default_account(self, account_id: str, currently_default: bool) -> None:
        try:
            new_id = "" if currently_default else account_id
            self.vault.set_default_account_id(new_id)
        except Exception as exc:
            self._set_banner(f"设置默认重启账号失败：{exc}")
            return
        self.refresh_accounts()
        if new_id:
            acc = next((a for a in self._accounts if a["id"] == new_id), None)
            name = acc["alias"] if acc else new_id
            self._set_banner(f"已将「{name}」设为自动重启/选服默认账号。", "silent")
        else:
            self._set_banner("已切回自动模式：重启时默认使用最近一次登录的账号。", "silent")

    def _change_card_server(self, account_id: str, server_id: int) -> None:
        acc = next((a for a in self._accounts if a["id"] == account_id), None)
        if acc is None:
            return
        try:
            self.vault.upsert_account(
                account_id=account_id,
                alias=acc["alias"],
                username=acc["username"],
                server_id=server_id,
                keep_existing_password=True,
            )
            self._set_banner(f"「{acc['alias']}」默认区服已更新为 {SERVERS[server_id]}。", "silent")
        except Exception as exc:
            self._set_banner(f"更新区服失败：{exc}")

    def _launch_account(self, account_id: str) -> None:
        game_dir = self._game_dir()
        if game_dir is None:
            self._set_banner("未找到 MicroClient64\\MicroClient.exe，请先点击「导入入口」选择客户端。")
            return
        popen = self._popen
        using_private = False
        if self._popen is subprocess.Popen:
            workspace = current_workspace()
            desktop = (
                workspace.desktop if workspace is not None
                else (self.context.ensure_private_desktop()
                      if private_desktop_enabled(self.context.settings) else None)
            )
            if desktop is not None:
                using_private = True

                def popen(args, cwd=None, env=None, creationflags=0):
                    proc = desktop.start(list(args), cwd=cwd, env=env)
                    pid = proc.pid
                    proc.handle.Close()
                    return SimpleNamespace(pid=pid)

        try:
            result = self.vault.launch_account(
                account_id,
                game_dir,
                clear_page_cache=self.clear_cache_check.isChecked(),
                popen=popen,
            )
        except Exception as exc:
            self._set_banner(f"启动失败：{exc}")
            return
        self.refresh_accounts()
        message = result["message"]
        if using_private:
            message = f"{message}（已在私有桌面启动，按 F7 可查看）"
        self._set_banner(message)

    def _delete_account(self, account_id: str) -> None:
        acc = next((a for a in self._accounts if a["id"] == account_id), None)
        if acc is None:
            return
        dlg = confirmation_dialog(
            self,
            f"删除账号「{acc['alias']}」？",
            "将移除保存的加密凭据与该账号的会话快照，不影响微端当前文件。",
            confirm_text="确认删除",
        )
        confirmed = dlg.exec() == dlg.Accepted
        dlg.deleteLater()
        if not confirmed:
            return
        self.vault.delete_account(account_id)
        if self._editing_id == account_id:
            self.reset_editor()
        self.refresh_accounts()
        self._set_banner(f"已删除账号「{acc['alias']}」。")

    def refresh_accounts(self) -> None:
        while self._list_layout.count():
            item = self._list_layout.takeAt(0)
            if item.widget() is not None:
                item.widget().deleteLater()
        self.account_cards.clear()
        self._accounts = self.vault.list_accounts()

        if not self._accounts:
            empty = QFrame()
            empty.setObjectName("StudioAccountCard")
            col = QVBoxLayout(empty)
            col.setContentsMargins(18, 22, 18, 22)
            col.setSpacing(6)
            t = QLabel("尚未保存生死狙击账号")
            t.setObjectName("CardTitle")
            d = QLabel("可在右侧表单输入账号密码保存，或微端登录后点上方「采集当前微端登录态」一键录入。")
            d.setObjectName("Muted")
            d.setWordWrap(True)
            col.addWidget(t)
            col.addWidget(d)
            self._list_layout.addWidget(empty)
            self._list_layout.addStretch(1)
            return

        for idx, acc in enumerate(self._accounts):
            aid = acc["id"]
            sess = acc["session"]
            valid = bool(sess.get("valid"))

            card = QFrame()
            card.setObjectName("StudioAccountCard")
            card.setProperty("active", idx == 0)
            col = QVBoxLayout(card)
            col.setContentsMargins(14, 11, 14, 11)
            col.setSpacing(8)

            top = QHBoxLayout()
            top.setSpacing(6)
            info_col = QVBoxLayout()
            info_col.setSpacing(2)
            name_lbl = QLabel(acc["alias"] or acc["username"] or aid)
            name_lbl.setObjectName("CardTitle")
            name_lbl.setWordWrap(True)
            name_lbl.setMinimumWidth(60)
            sub_parts = []
            if acc["uid"]:
                sub_parts.append(f"UID {mask_uid(acc['uid'])}")
            if acc["username"]:
                sub_parts.append(f"账号 {acc['username']}")
            if acc["last_login_at"]:
                sub_parts.append(f"最近直登 {acc['last_login_at'][:16].replace('T', ' ')}")
            sub_lbl = QLabel(" · ".join(sub_parts) or "等待绑定会话或补充 4399 账号")
            sub_lbl.setObjectName("Muted")
            sub_lbl.setWordWrap(True)
            sub_lbl.setMinimumWidth(60)
            info_col.addWidget(name_lbl)
            info_col.addWidget(sub_lbl)
            top.addLayout(info_col, 1)

            is_default = bool(acc.get("is_default"))
            status_chip = QLabel("免密直登" if valid else "待采集")
            status_chip.setObjectName("Chip" if valid else "WarmChip")
            status_chip.setToolTip(
                "4399 会话有效 · 点击「直接登录」即可免密进区" if valid
                else f"需微端登录采集会话：{sess.get('reason') or ''}"
            )
            top.addWidget(status_chip, 0, Qt.AlignTop)

            if is_default:
                default_chip = QLabel("默认")
                default_chip.setObjectName("Chip")
                default_chip.setToolTip("自动重启或后台选服时默认使用此账号")
                top.addWidget(default_chip, 0, Qt.AlignTop)

            if acc["has_password"]:
                dpapi_chip = QLabel("DPAPI")
                dpapi_chip.setObjectName("Chip")
                dpapi_chip.setToolTip("登录密码已通过当前 Windows 用户的 DPAPI 加密保管")
                top.addWidget(dpapi_chip, 0, Qt.AlignTop)
            col.addLayout(top)

            primary_actions = QHBoxLayout()
            primary_actions.setSpacing(6)
            srv_combo = QComboBox()
            srv_combo.setMinimumWidth(110)
            self._populate_servers(srv_combo, acc["server_id"])
            srv_combo.currentIndexChanged.connect(
                lambda _i, k=aid, cb=srv_combo: self._change_card_server(k, int(cb.currentData() or 1))
            )
            login_btn = migrated_button("直接登录" if valid else "打开微端登录", primary=valid)
            login_btn.clicked.connect(lambda _c=False, k=aid: self._launch_account(k))
            default_btn = standard_button(
                "取消默认" if is_default else "设为默认",
                lambda _c=False, k=aid, cur=is_default: self._toggle_default_account(k, cur),
            )
            primary_actions.addWidget(srv_combo)
            primary_actions.addWidget(login_btn)
            primary_actions.addWidget(default_btn)
            primary_actions.addStretch(1)
            col.addLayout(primary_actions)

            secondary_actions = QHBoxLayout()
            secondary_actions.setSpacing(6)
            copy_user_btn = standard_button("复制账号", lambda _c=False, k=aid: self._copy_acc_username(k))
            copy_pass_btn = standard_button("复制密码", lambda _c=False, k=aid: self._copy_acc_password(k))
            capture_btn = standard_button("采集会话", lambda _c=False, k=aid: self._capture_current(account_id=k))
            edit_btn = standard_button("编辑", lambda _c=False, k=aid: self._edit_account(k))
            del_btn = standard_button("删除", lambda _c=False, k=aid: self._delete_account(k))

            copy_user_btn.setEnabled(bool(acc["username"]))
            copy_pass_btn.setEnabled(bool(acc["has_password"]))

            secondary_actions.addWidget(copy_user_btn)
            secondary_actions.addWidget(copy_pass_btn)
            secondary_actions.addWidget(capture_btn)
            secondary_actions.addWidget(edit_btn)
            secondary_actions.addWidget(del_btn)
            secondary_actions.addStretch(1)
            col.addLayout(secondary_actions)

            self._list_layout.addWidget(card)
            self.account_cards[aid] = {
                "frame": card,
                "server_combo": srv_combo,
                "login_button": login_btn,
                "default_button": default_btn,
                "copy_user_button": copy_user_btn,
                "copy_pass_button": copy_pass_btn,
                "capture_button": capture_btn,
                "edit_button": edit_btn,
                "delete_button": del_btn,
            }
        self._list_layout.addStretch(1)

    def _copy_acc_username(self, account_id: str) -> None:
        acc = next((a for a in self._accounts if a["id"] == account_id), None)
        self._copy_text(acc["username"] if acc else "", "账号")

    def _copy_acc_password(self, account_id: str) -> None:
        try:
            secret = self.vault.decrypt_password(account_id)
        except Exception as exc:
            self._set_banner(f"解密失败：{exc}")
            return
        self._copy_text(secret, "密码")
