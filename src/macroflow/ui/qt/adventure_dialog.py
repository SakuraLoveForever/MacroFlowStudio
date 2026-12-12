"""Adventure room farm window.

The farm loop itself lives in macroflow.execution.adventure_plugin; this window
only collects the persisted settings, starts the loop and renders its snapshot.
Closing the window stops its standalone loop and returns to the adventure hall.
F12 stops automation and returns normally to the lobby. F7 shows or hides
the active background desktop.
"""
from __future__ import annotations

import threading

from PySide6.QtCore import Qt, QTimer, Signal
from PySide6.QtWidgets import (
    QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QTabWidget, QVBoxLayout, QWidget,
)

from macroflow.execution.adventure_plugin import (
    current_adventure_config, load_chapter_sort, load_selection, save_adventure_workflow_config,
)
from macroflow.execution.adventure_rooms import load_catalog
from macroflow.services.plugin_settings import get_plugin_settings
from macroflow.ui.qt.widgets.common import (
    AdaptiveCards, Card, NoticeBanner, danger_button, muted, primary_button,
    standard_button,
)
from macroflow.ui.qt.workflow_editor import AdventureRoomFields
from .widgets.plugin_dialog import fit_plugin_dialog, plugin_page
from .widgets.flow import FlowLayout
from .adventure_settings import AdventureDesktopFields, AdventureRoomRules, adventure_number
from .theme import PALETTE


def known_chapter_ids() -> list[int]:
    try:
        chapters = list(load_catalog().get("chapters") or [])
    except (OSError, ValueError, KeyError, TypeError):
        return []
    keys: list[int] = []
    for chapter in chapters:
        try:
            key = int(chapter.get("id"))
        except (TypeError, ValueError):
            continue
        if key not in keys:
            keys.append(key)
    return keys


def _status_value(role='') -> QLabel:
    label = QLabel()
    if role:
        label.setObjectName(role)
    label.setTextFormat(Qt.PlainText)
    label.setWordWrap(True)
    return label


class AdventureRoomWindow(QDialog):
    _quota_read_finished = Signal(object, object, str)

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_DeleteOnClose)
        self.context = context
        self._dismissed = False
        self._quota_rows = None
        self._quota_query = None
        self._quota_read_finished.connect(self._quota_query_finished, Qt.ConnectionType.QueuedConnection)
        self.setWindowTitle("冒险自动进房")
        known = known_chapter_ids()
        (_, selected, minutes, peer_level, auto_restart, stall_seconds, _server_id,
         private_desktop, hide_after_battle, peer_vip_enabled, min_peer_vip, peer_level_enabled,
         difficulty_ids) = (
            load_selection(known)
        )
        layout = QVBoxLayout(self)
        self.banner = NoticeBanner()
        layout.addWidget(self.banner)
        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)

        self.fields = AdventureRoomFields({
            "chapters": selected,
            'chapter_sort': load_chapter_sort(),
            'difficulty_ids': difficulty_ids,
        })
        self.fields.layout().setSpacing(8)
        self.fields.chapter_list.setMinimumHeight(112)
        self.fields.chapter_list.setMaximumHeight(16777215)
        self.fields.layout().setStretchFactor(self.fields.chapter_list, 1)
        chapters = Card('关卡选择', '设置关卡与房间条件，后台寻找符合条件的房间。')
        self.quota_button = standard_button('查询剩余关卡', self.query_quotas)
        chapters.add_header_action(self.quota_button)
        chapters.add(self.fields, 1)
        plugin_page(self.tabs, '进房设置', spacing=12).addWidget(chapters, 1)

        advanced_page = plugin_page(self.tabs, '高级设置', spacing=12)
        rules = Card('进房条件')
        rules.body_layout.setContentsMargins(12, 8, 12, 8)
        self.room_rules = AdventureRoomRules({
            "stay_minutes": minutes,
            "min_peer_level": peer_level,
            'peer_level_enabled': peer_level_enabled,
            'peer_vip_enabled': peer_vip_enabled,
            'min_peer_vip': min_peer_vip,
        })
        rules.add(self.room_rules)
        advanced_page.addWidget(rules)

        client = Card('客户端恢复')
        client.body_layout.setContentsMargins(12, 6, 12, 6)
        client_fields = QGridLayout()
        client_fields.setColumnStretch(0, 1)
        client_fields.setHorizontalSpacing(8)
        self.auto_restart = QCheckBox("客户端卡死时自动重启")
        self.auto_restart.setToolTip('自动重启不限次数，登录失效时会停止并提示。')
        self.auto_restart.setChecked(bool(auto_restart))
        self.stall_seconds = adventure_number(20, 1800, int(stall_seconds))
        self.stall_seconds.setAccessibleDescription('单位：秒')
        stall_label = muted('判定时长')
        stall_label.setBuddy(self.stall_seconds)
        client_fields.addWidget(stall_label, 0, 0)
        client_fields.addWidget(self.stall_seconds, 0, 1)
        client_fields.addWidget(muted('秒'), 0, 2)
        client.add(self.auto_restart)
        client.add(client_fields)

        desktop = Card('后台显示')
        desktop.body_layout.setContentsMargins(12, 6, 12, 6)
        self.desktop_fields = AdventureDesktopFields({
            'private_desktop': private_desktop, 'hide_after_battle': hide_after_battle,
        })
        desktop.add(self.desktop_fields)
        server_hint = muted('沿用当前大厅区服。')
        server_hint.setToolTip('冷启动区服由独立「后台选服进入游戏」设置。')
        desktop.add(server_hint)
        advanced_page.addWidget(AdaptiveCards([client, desktop], minimum_column_width=270))
        advanced_page.addStretch(1)
        self._build_status_page()

        buttons = FlowLayout()
        buttons.setSpacing(8)
        self.start_button = primary_button("开始进房", self.start)
        self.stop_button = danger_button("停止（F12）", self.stop)
        self.display_button = primary_button("切换到私有桌面", self.toggle_display)
        self.display_button.setMinimumSize(148, 32)
        self.display_button.setToolTip("也可按 F6 切换")
        close_button = standard_button("关闭窗口", self.close)
        buttons.addWidget(self.start_button)
        buttons.addWidget(self.stop_button)
        buttons.addWidget(self.display_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        self._timer = QTimer(self)
        self._timer.setInterval(500)
        self._timer.timeout.connect(self.refresh)
        self._saved_form = self._form_config()
        self._timer.start()
        self.fields.chapter_list.itemChanged.connect(
            lambda _item, column: self._save_live_settings() if column == 0 else None)
        for field in (self.room_rules.stay_minutes_spin, self.room_rules.peer_level_spin,
                      self.room_rules.peer_vip_spin, self.stall_seconds):
            field.valueChanged.connect(self._save_live_settings)
        for field in (self.room_rules.peer_level_enabled, self.room_rules.peer_vip_enabled,
                      self.auto_restart, self.desktop_fields.hide_after_battle):
            field.toggled.connect(self._save_live_settings)
        self.fields.chapter_sort_combo.currentIndexChanged.connect(self._save_live_settings)
        self.desktop_fields.mode_combo.currentIndexChanged.connect(self._save_live_settings)
        self.refresh()
        fit_plugin_dialog(self, width=648, height=443)
        layout.setSpacing(8)

    def _build_status_page(self) -> None:
        page = plugin_page(self.tabs, '运行状态', spacing=12)
        task = Card('当前任务')
        self.status = _status_value('CardTitle')
        self.task_detail = _status_value('Hint')
        task.add(self.status)
        task.add(self.task_detail)
        page.addWidget(task)

        metrics = QHBoxLayout()
        metrics.setSpacing(8)
        self.channel_status = _status_value('CardTitle')
        self.room_count = _status_value('CardTitle')
        self.restart_count = _status_value('CardTitle')
        for label, value in (('冒险频道', self.channel_status), ('同步房间', self.room_count),
                             ('客户端重启', self.restart_count)):
            metric = Card()
            metric.add(muted(label))
            metric.add(value)
            metrics.addWidget(metric, 1)
        page.addLayout(metrics)

        client = Card('客户端状态')
        self.lobby_status = _status_value()
        self.display_status = _status_value()
        client_fields = QGridLayout()
        client_fields.setHorizontalSpacing(24)
        client_fields.setVerticalSpacing(5)
        client_fields.setColumnStretch(1, 1)
        client_fields.addWidget(muted('大厅页面'), 0, 0)
        client_fields.addWidget(self.lobby_status, 0, 1)
        client_fields.addWidget(muted('战斗端'), 1, 0)
        client_fields.addWidget(self.display_status, 1, 1)
        client.add(client_fields)
        self.client_notes = _status_value('Hint')
        client.add(self.client_notes)
        page.addWidget(client)

    @property
    def plugin(self):
        active = getattr(getattr(self.context, 'playback', None), '_adventure_plugin', None)
        if active is not None:
            return active
        plugin = self.context.adventure_plugin
        return plugin if plugin is not getattr(self.context, 'rift_plugin', None) else None

    def _form_config(self) -> dict:
        settings = self.fields.config()
        settings.update(self.room_rules.config(), **self.desktop_fields.config(),
                        auto_restart=self.auto_restart.isChecked(),
                        stall_seconds=self.stall_seconds.value())
        return settings

    def _persist(self) -> tuple[list[int], dict]:
        form = self._form_config()
        changes = {key: value for key, value in form.items() if value != self._saved_form[key]}
        # These fields describe one selection and must be saved together.
        if 'chapters' in changes or 'difficulty_ids' in changes:
            changes.update(chapters=form['chapters'], difficulty_ids=form['difficulty_ids'])
        if changes:
            settings = save_adventure_workflow_config(changes)
            self._saved_form = form
        else:
            settings = current_adventure_config()
        chapters = settings.pop('chapters')
        return chapters, settings

    def _save_live_settings(self, *_):
        try:
            self._persist()
        except (OSError, ValueError) as exc:
            self.banner.show_message(f'保存冒险设置失败：{exc}', 'danger')

    def start(self) -> None:
        if self._quota_query is not None:
            self.banner.show_message('正在查询剩余关卡，请稍后开始进房。', 'info')
            return
        try:
            chapters, settings = self._persist()
            if not chapters or settings['difficulty_ids'] == []:
                self.banner.show_message('请至少勾选一个冒险关卡。', 'warning')
                return
            settings['server_id'] = get_plugin_settings('game_server')['server_id']
        except (OSError, ValueError) as exc:
            self.banner.show_message(f"保存设置失败：{exc}", "danger")
            return
        try:
            self.context.start_standalone_adventure(chapters, prefer_current_server=True, **settings)
        except (RuntimeError, ValueError) as exc:
            self.banner.show_message(str(exc), "danger")
            self.status.setText(str(exc))
            return
        self.banner.show_message("自动进房已开始；关闭窗口或按 F12 停止并正常返回大厅。", "success")
        self._quota_rows = None
        self.refresh()

    def query_quotas(self) -> None:
        if self._quota_query is not None:
            return
        self._quota_query = stopped = threading.Event()
        self._quota_rows = []
        self.fields.reset_level_quotas()
        self.banner.show_message('正在后台查询各关剩余挑战次数…', 'info')
        self.refresh()
        threading.Thread(target=self._query_quotas_worker, args=(stopped,),
                         name='MacroFlowAdventureQuotas', daemon=True).start()

    def _query_quotas_worker(self, stopped) -> None:
        rows, error = None, ''
        try:
            rows = self.context.query_adventure_quotas(stopped)
        except Exception as exc:
            error = str(exc)
        try:
            self._quota_read_finished.emit(stopped, rows, error)
        except RuntimeError:
            pass  # The dialog may have been deleted while the query detached.

    def _quota_query_finished(self, stopped, rows, error) -> None:
        if self._dismissed or self._quota_query is not stopped:
            return
        self._quota_query = None
        if error:
            self.banner.show_message(f'查询剩余关卡失败：{error}', 'warning')
        else:
            self._quota_rows = rows
            self.banner.show_message('已更新各关剩余挑战次数。', 'success')
        self.refresh()

    def stop(self) -> None:
        plugin = self.plugin
        if plugin is None:
            return
        try:
            active = getattr(getattr(self.context, 'playback', None), '_adventure_plugin', None)
            if plugin is active:
                self.context.stop()
            else:
                plugin.stop()
        except Exception as exc:
            self.banner.show_message(f"停止失败：{exc}", "danger")
            return
        self.context._append_log("冒险自动进房已停止。")
        self.refresh()

    def toggle_display(self) -> None:
        plugin = self.plugin
        desktop = plugin.display_desktop if plugin is not None else None
        if desktop is None:
            self.banner.show_message("私有桌面尚未就绪。", "warning")
            return
        threading.Thread(
            target=self._toggle_display_worker, args=(plugin, desktop),
            name="MacroFlowAdventureDesktop", daemon=True,
        ).start()

    def _toggle_display_worker(self, plugin, desktop) -> None:
        try:
            if self.plugin is not plugin:
                return
            message = plugin.toggle_game_desktop(expected_desktop=desktop, target_visible=True)
            if message:
                self.context._append_log(message)
        except Exception as exc:
            self.context._append_log(f"切换游戏桌面失败：{exc}")

    def refresh(self) -> None:
        plugin = self.plugin
        try:
            state = plugin.snapshot() if plugin is not None else {}
        except Exception as exc:
            self.status.setText(f"读取状态失败：{exc}")
            return
        running = bool(state.get("running"))
        if running:
            self._quota_rows = None
        quotas = (self._quota_rows if not running and self._quota_rows is not None
                  else state.get('level_quotas', []))
        self.fields.update_level_quotas(quotas)
        querying = self._quota_query is not None
        self.quota_button.setText('查询中…' if querying else '查询剩余关卡')
        self.quota_button.setEnabled(not running and not querying and not state.get('restoring_lobby'))
        self.start_button.setEnabled(not running and not querying and not state.get('restoring_lobby'))
        self.stop_button.setEnabled(running)
        self.display_button.setEnabled(bool(state.get('game_desktop') and not state.get('game_visible')))
        self._refresh_status(state, running)

    def _refresh_status(self, state, running) -> None:
        status = str(state.get('status') or '就绪')
        if wave_progress := state.get('wave_progress'):
            status = f'{status} · {wave_progress}'
        self.status.setText(status)
        connected = bool(state.get('connected'))
        self.channel_status.setText('已连接' if connected else '识别连接中' if state.get('pid') is not None else '未连接')
        channel_style = f'color: {PALETTE.success};' if connected else ''
        if self.channel_status.styleSheet() != channel_style:
            self.channel_status.setStyleSheet(channel_style)
        self.room_count.setText(f"{state.get('room_count', 0)} 间")
        self.restart_count.setText(f"{state.get('restart_count', 0)} 次")
        self.lobby_status.setText(str(state.get('page_label') or '等待游戏大厅启动'))

        task_detail = []
        remaining = state.get("remaining_seconds")
        if running and remaining is not None:
            minutes, seconds = divmod(int(remaining), 60)
            task_detail.append(f'本房剩余 {minutes:02}:{seconds:02} 后自动返回')
        if state.get('paused'):
            task_detail.append('自动进房已暂停，继续脚本后恢复')
        self.task_detail.setText('\n'.join(task_detail))
        self.task_detail.setVisible(bool(task_detail))

        display = '尚未启动'
        if running:
            private = bool(state.get('private_desktop'))
            mode = '私有桌面' if private else '原生桌面'
            if state.get("game_visible"):
                display = f'{mode} · 窗口已显示，按 F7 隐藏'
            elif state.get("game_desktop"):
                display = f'{mode} · 后台运行，按 F7 显示'
            elif private:
                display = '私有桌面 · 等待 Unity 战斗就绪'
            else:
                display = '原生桌面 · 游戏窗口已显示'
        self.display_status.setText(display)

        client_notes = []
        settlement = state.get("settlement")
        if settlement and str(settlement) not in status:
            client_notes.append(str(settlement))
        if state.get("recovery_error"):
            client_notes.append(f"自动重启不可用：{state['recovery_error']}")
        if state.get("login_cache_status"):
            client_notes.append(str(state['login_cache_status']))
        self.client_notes.setText('\n'.join(client_notes))
        self.client_notes.setVisible(bool(client_notes))

    def _finish_dismissal(self) -> None:
        if self._dismissed:
            return
        self._dismissed = True
        try:
            self._persist()
        except (OSError, ValueError) as exc:
            self.context._append_log(f'保存冒险设置失败：{exc}')
        self.dispose_panel()
        if getattr(self.context, 'adventure_window', None) is self:
            self.context.adventure_window = None

    def closeEvent(self, event) -> None:
        super().closeEvent(event)
        if event.isAccepted():
            self._finish_dismissal()

    def done(self, result: int) -> None:
        self._finish_dismissal()
        super().done(result)

    def dispose_panel(self):
        self._timer.stop()
        if query := getattr(self, '_quota_query', None):
            query.set()
        active = getattr(getattr(self.context, 'playback', None), '_adventure_plugin', None)
        if active is None or self.plugin is not active:
            self.stop()

    def showEvent(self, event) -> None:
        self._timer.start()
        self.refresh()
        super().showEvent(event)


def open_adventure_window(context, parent: QWidget | None = None) -> AdventureRoomWindow:
    window = getattr(context, "adventure_window", None)
    if window is None:
        window = AdventureRoomWindow(context, parent)
        context.adventure_window = window
    window.show()
    window.raise_()
    window.activateWindow()
    return window
