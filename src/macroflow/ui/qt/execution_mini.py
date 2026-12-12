"""Frameless execution HUD with corner placement, edge hiding and pause.

Only visible, overflowing text rows scroll. Idle edge tabs have no animation loop.
"""
from __future__ import annotations

import re

from PySide6.QtCore import (
    QAbstractAnimation, QEasingCurve, QElapsedTimer, QEvent, QRect, QSignalBlocker, Qt, QTimer, QVariantAnimation,
)
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import (
    QApplication, QFrame, QHBoxLayout, QLabel, QLayout, QPushButton, QSizePolicy, QVBoxLayout, QWidget,
)

from macroflow.input import wininput
from macroflow.input.wininput import (
    make_window_no_activate, set_rounded_window,
)
from macroflow.services.actions import trace_action_text
from macroflow.ui.edge_geometry import hidden_rect
from macroflow.ui.qt.theme import PALETTE

WIDTH = 288
HEIGHT = 76
RECORDING_HEIGHT = 92
FRAME_BORDER = 1
COLLAPSE_DELAY_MS = 650
BADGE_SIZE = 32
MINI_CORNER_KEY = "execution_mini_corner"
MINI_CORNER_LEFT = "bottom_left"
MINI_CORNER_RIGHT = "bottom_right"

CONTAINER_QSS = f"""
QFrame#ExecutionMini {{
    background: {PALETTE.surface};
    border: {FRAME_BORDER}px solid {PALETTE.border_strong};
}}
QLabel#MiniClock {{ color: {PALETTE.text_2}; }}
QFrame#MiniSeparator {{ background: {PALETTE.border}; }}
QLabel#MiniStep {{ color: {PALETTE.text}; }}
QLabel#MiniBadge {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border_strong};
    color: {PALETTE.text};
    font-weight: 600;
}}
QPushButton#MiniPause {{
    background: {PALETTE.accent_soft};
    color: {PALETTE.accent};
    border: 1px solid {PALETTE.accent_deep};
    padding: 0 4px;
    min-height: 0;
}}
QPushButton#MiniPause:disabled {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.muted};
    border-color: {PALETTE.border};
}}
QPushButton#MiniClose {{
    background: transparent;
    color: {PALETTE.muted};
    border: none;
    padding: 0;
    min-height: 0;
}}
QPushButton#MiniClose:hover {{ color: {PALETTE.danger}; }}
"""


def _playback_screen(playback):
    player = getattr(playback, "player", None)
    if not getattr(player, "execution_display", None):
        return None
    try:
        area = wininput.get_display_rect(player._execution_display_device())
    except RuntimeError:
        return None
    if area is None:
        return None
    # Qt scales the monitor size on Windows but keeps its native desktop origin.
    origin = (area["left"], area["top"])
    return next((screen for screen in QApplication.screens()
                 if screen.geometry().getRect()[:2] == origin), None)


class _ScrollingLine(QWidget):
    """Clip a native label without changing its font, alignment, or color."""

    def __init__(self) -> None:
        super().__init__()
        self.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        self.label = QLabel(self)
        self.label.setTextFormat(Qt.PlainText)
        self.label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.label.setAttribute(Qt.WA_TransparentForMouseEvents)
        self._scroll_enabled = True
        self._scroll_distance = 0
        self._full_text = ""
        self._animation = QVariantAnimation(self)
        self._animation.setLoopCount(-1)
        self._animation.valueChanged.connect(lambda x: self.label.move(x, 0))
        self.installEventFilter(self)
        self.label.installEventFilter(self)

    def set_line(self, text: str, full_text: str = "") -> None:
        self._full_text = full_text or text
        line = " ".join(text.split())
        if line != self.label.text():
            self._stop_scroll()
            self.label.setText(line)
        self._sync_scroll()

    def set_scroll_enabled(self, enabled: bool) -> None:
        if enabled != self._scroll_enabled:
            self._scroll_enabled = enabled
            self._sync_scroll()

    def eventFilter(self, obj, event) -> bool:
        kind = event.type()
        if obj is self:
            if kind == QEvent.Hide:
                self._stop_scroll()
            elif kind in (QEvent.Show, QEvent.Resize):
                self._sync_scroll()
        elif kind in (QEvent.FontChange, QEvent.StyleChange, QEvent.DevicePixelRatioChange):
            self._sync_scroll()
        return False

    def _stop_scroll(self) -> None:
        self._animation.stop()
        self._animation.setCurrentTime(0)
        self._scroll_distance = 0
        self.label.move(0, 0)

    def _sync_scroll(self) -> None:
        width = self.width()
        text = self.label.text()
        metrics = self.label.fontMetrics()
        text_width = max(metrics.horizontalAdvance(text), metrics.boundingRect(text).right() + 1)
        hint = self._full_text if text_width > width or " ".join(self._full_text.split()) != text else ""
        self.setToolTip(hint)
        self.label.resize(max(width, text_width), self.height())
        distance = max(0, text_width - width) if self.isVisible() and self._scroll_enabled else 0
        if distance == self._scroll_distance:
            return
        self._stop_scroll()
        if distance:
            # Hold the first and last view long enough to read, then repeat from the start.
            start_hold, end_hold = 700, 1300
            duration = start_hold + distance * 20 + end_hold
            self._scroll_distance = distance
            self._animation.setDuration(duration)
            self._animation.setKeyValues([
                (0.0, 0), (start_hold / duration, 0),
                (1.0 - end_hold / duration, -distance), (1.0, -distance),
            ])
            self._animation.start()


class ExecutionMiniWindow(QWidget):
    _active_phase = "执行中"

    def __init__(self, context, parent: QWidget | None = None) -> None:
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus,
        )
        self.context = context
        self._screen_owner = parent
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.NoFocus)
        self.setStyleSheet(CONTAINER_QSS)
        self._anchor: QRect | None = None
        self._tab: QRect | None = None
        self._collapsed = False
        self._clock = QElapsedTimer()
        self._recording = False
        self._paused = False
        self._run_scope = (None, None)
        self._recovery: dict | None = None
        self._step_progress = ""
        self._content = dict(title="", step="", detail="", tooltip="")

        self.container = QFrame(self)
        self.container.setObjectName("ExecutionMini")
        outer = self._outer = QVBoxLayout(self.container)
        outer.setSizeConstraint(QLayout.SetNoConstraint)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.title_label = QLabel()
        self.title_label.setObjectName("MiniTitle")
        header.addWidget(self.title_label)
        header.addStretch(1)
        self.clock_label = QLabel("00:00")
        self.clock_label.setObjectName("MiniClock")
        header.addWidget(self.clock_label)
        self.pause_button = QPushButton("暂停")
        self.pause_button.setObjectName("MiniPause")
        self.pause_button.setFixedSize(42, 22)
        self.pause_button.setCursor(Qt.PointingHandCursor)
        self.pause_button.clicked.connect(self.context.toggle_pause)
        header.addWidget(self.pause_button)
        self.close_button = QPushButton("×")
        self.close_button.setObjectName("MiniClose")
        self.close_button.setCursor(Qt.PointingHandCursor)
        self.close_button.setToolTip("隐藏执行小窗")
        self.close_button.setAccessibleName("隐藏执行小窗")
        self.close_button.setFixedSize(22, 22)
        self.close_button.clicked.connect(self.hide)
        header.addWidget(self.close_button)
        outer.addLayout(header)

        separator = QFrame()
        separator.setObjectName("MiniSeparator")
        separator.setFixedHeight(1)
        outer.addWidget(separator)
        self.step_label = _ScrollingLine()
        self.step_label.label.setObjectName("MiniStep")
        outer.addWidget(self.step_label)
        self.action_label = _ScrollingLine()
        outer.addWidget(self.action_label)
        self._apply_density()

        self.badge = QLabel("执行", self)
        self.badge.setObjectName("MiniBadge")
        self.badge.setAlignment(Qt.AlignCenter)
        self.badge.setToolTip("移到这里展开执行小窗")
        self.badge.setAccessibleName("展开执行小窗")
        self.badge.hide()

        self._clock_timer = QTimer(self)
        self._clock_timer.setInterval(500)
        self._clock_timer.timeout.connect(self._tick_clock)
        self._collapse_timer = QTimer(self)
        self._collapse_timer.setSingleShot(True)
        self._collapse_timer.setInterval(COLLAPSE_DELAY_MS)
        self._collapse_timer.timeout.connect(self.collapse)
        self._transition = QVariantAnimation(self)
        self._transition.setDuration(180)
        self._transition.setEasingCurve(QEasingCurve.OutCubic)
        self._transition.valueChanged.connect(self._place)
        self._transition.finished.connect(self._finish_transition)

        self._display_timer = QTimer(self)
        self._display_timer.setSingleShot(True)
        self._display_timer.timeout.connect(self._reflow_for_display)
        app = QApplication.instance()
        app.screenAdded.connect(self._watch_screen)
        app.screenRemoved.connect(self._schedule_display_reflow)
        for screen in app.screens():
            self._watch_screen(screen)

    def _watch_screen(self, screen) -> None:
        screen.geometryChanged.connect(self._schedule_display_reflow)
        screen.availableGeometryChanged.connect(self._schedule_display_reflow)
        screen.logicalDotsPerInchChanged.connect(self._schedule_display_reflow)
        self._schedule_display_reflow()

    def _schedule_display_reflow(self, *_args) -> None:
        # Wait for Qt to finish updating the screens and their logical geometry.
        self._display_timer.start(0)

    def _reflow_for_display(self) -> None:
        if not self.isVisible() or self._anchor is None:
            return
        self._transition.stop()
        self._collapse_timer.stop()
        self._anchor = self._corner_rect()
        self._tab = self._edge_tab(self._anchor.x(), self._anchor.y())
        if self._collapsed and self._tab is not None:
            self._finish_transition()
            return
        self._set_collapsed(False)
        self.badge.hide()
        self.container.setGeometry(0, 0, WIDTH, self._expanded_height())
        self.container.show()
        self._place(self._anchor)
        self._clock_timer.setInterval(500)
        if self._tab is not None and not self.underMouse():
            self._collapse_timer.start()

    def _check_display_geometry(self) -> None:
        # Repair late screen changes and apply corner changes to a visible HUD.
        if self._anchor is None or self._transition.state() != QAbstractAnimation.Stopped:
            return
        anchor = self._corner_rect()
        visible_rect = QRect(*self._badge_rect()) if self._collapsed else anchor
        if self._anchor != anchor or self.geometry() != visible_rect:
            self._reflow_for_display()

    # ---- geometry helpers ---------------------------------------------
    def _expanded_height(self) -> int:
        return RECORDING_HEIGHT if self._recording else HEIGHT

    def _work_area(self) -> dict[str, int]:
        screen = self._screen_owner.screen() if self._screen_owner is not None else QApplication.primaryScreen()
        if not self._recording:
            screen = _playback_screen(self.context.playback) or screen
        area = screen.availableGeometry()
        return dict(left=area.x(), top=area.y(), width=area.width(), height=area.height())

    def _corner_rect(self) -> QRect:
        area = self._work_area()
        height = self._expanded_height()
        x = area["left"]
        if self.context.settings.get(MINI_CORNER_KEY) != MINI_CORNER_LEFT:
            x += max(0, area["width"] - WIDTH)
        y = area["top"] + max(0, area["height"] - height)
        return QRect(x, y, WIDTH, height)

    def _place(self, rect: QRect) -> None:
        # Qt positions use logical pixels, including mixed DPI screens.
        self.setGeometry(rect)
        if self._transition.state() == QAbstractAnimation.Stopped:
            set_rounded_window(int(self.winId()), 1)

    # ---- lifecycle ----------------------------------------------------
    def show_for(self, title: str, status: str = "", action: str = "", *,
                 workflow_id: int | None = None, workflow_run: int | None = None) -> None:
        key = 'mini_window_enabled' if self._recording else 'execution_mini_enabled'
        if not self.context.settings.get(key, True):
            self.hide()
            return
        self._run_scope = (workflow_id, workflow_run)
        self._recovery = None
        self._step_progress = ""
        self._content = dict(title=title, step="", detail=action or status, tooltip="")
        self.set_paused(bool(self.context.playback.paused))
        self._transition.stop()
        self._set_collapsed(False)
        self._collapse_timer.stop()
        self._anchor = self._corner_rect()
        self._tab = self._edge_tab(self._anchor.x(), self._anchor.y())
        self.container.setGeometry(0, 0, WIDTH, self._expanded_height())
        self.container.show()
        self.badge.hide()
        if not self.isVisible():
            self.setGeometry(self._anchor)
            self.show()
            make_window_no_activate(int(self.winId()))
        self._place(self._anchor)
        self._clock.start()
        self._clock_timer.setInterval(500)
        self._clock_timer.start()
        self._tick_clock()
        if self._tab is not None and not self.underMouse():
            self._collapse_timer.start()

    def hideEvent(self, event) -> None:
        self._clock_timer.stop()
        self._collapse_timer.stop()
        self._transition.stop()
        super().hideEvent(event)

    def shutdown(self) -> None:
        self._collapse_timer.stop()
        self._clock_timer.stop()
        self.hide()

    def _edge_tab(self, x: int, y: int) -> QRect | None:
        if not self.context.settings.get("execution_mini_edge_hide", False):
            return None
        tab = hidden_rect((x, y, WIDTH, self._expanded_height()), self._work_area())
        return QRect(*tab) if tab else None

    def _badge_rect(self) -> tuple[int, int, int, int]:
        """Keep the collapsed control inside the work area."""
        area = self._work_area()
        tab = self._tab
        size = min(BADGE_SIZE, int(area["width"]), int(area["height"]))
        x = int(tab.center().x()) - size // 2
        y = int(tab.center().y()) - size // 2
        return (
            max(int(area["left"]), min(x, int(area["left"]) + int(area["width"]) - size)),
            max(int(area["top"]), min(y, int(area["top"]) + int(area["height"]) - size)),
            size, size,
        )

    # ---- edge hide ----------------------------------------------------
    def _set_collapsed(self, collapsed: bool) -> None:
        self._collapsed = collapsed
        self.step_label.set_scroll_enabled(not collapsed)
        self.action_label.set_scroll_enabled(not collapsed)

    def enterEvent(self, event) -> None:
        self._collapse_timer.stop()
        if self._collapsed:
            self.expand()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self._anchor is not None:
            self._tab = self._edge_tab(self._anchor.x(), self._anchor.y())
        if self._tab is not None:
            self._collapse_timer.start()
        super().leaveEvent(event)

    def collapse(self) -> None:
        if (not self.context.settings.get("execution_mini_edge_hide", False)
                or self._collapsed or self._tab is None):
            return
        self._set_collapsed(True)
        self._clock_timer.setInterval(100)
        self._animate_to(QRect(*self._badge_rect()))

    def expand(self) -> None:
        if not self._collapsed:
            return
        self._set_collapsed(False)
        self._clock_timer.setInterval(500)
        self._collapse_timer.stop()
        self.badge.hide()
        self.container.setGeometry(0, 0, WIDTH, self._expanded_height())
        self.container.show()
        self._animate_to(self._anchor)
        make_window_no_activate(int(self.winId()))

    def _animate_to(self, rect: QRect) -> None:
        self._transition.stop()
        with QSignalBlocker(self._transition):
            self._transition.setStartValue(self.geometry())
            self._transition.setEndValue(rect)
            self._transition.setCurrentTime(0)
        # A collapsed native region would otherwise clip the expanding window.
        wininput.user32.SetWindowRgn(int(self.winId()), None, False)
        self._transition.start()

    def _finish_transition(self) -> None:
        if self._collapsed and self._tab is not None:
            self.container.hide()
            x, y, w, h = self._badge_rect()
            self.setGeometry(x, y, w, h)
            self.badge.setGeometry(0, 0, w, h)
            self.badge.show()
        set_rounded_window(int(self.winId()), 1)

    # ---- content ------------------------------------------------------
    def set_paused(self, paused: bool) -> None:
        self._paused = paused
        self.pause_button.setText("继续" if paused else "暂停")
        self._refresh_content()

    def set_recording(self, recording: bool) -> None:
        """Recording has no pause; hide the button instead of faking one."""
        if recording != self._recording:
            self._recording = recording
            self._apply_density()
            self._reflow_for_display()
        self.pause_button.setVisible(not recording)
        self.pause_button.setText("暂停")

    def _apply_density(self) -> None:
        if self._recording:
            self._outer.setContentsMargins(12, 8, 12, 8)
            self._outer.setSpacing(5)
            line_height = 18
        else:
            self._outer.setContentsMargins(7, 4, 7, 4)
            self._outer.setSpacing(1)
            line_height = 20
        self.step_label.setFixedHeight(line_height)
        self.action_label.setFixedHeight(line_height)

    def update_step(self, text: str) -> None:
        self._content["step"] = text
        self._content["detail"] = self._content["tooltip"] = ""
        self._refresh_content()

    def update_action(self, text: str, *, full_text: str = "") -> None:
        self._content["detail"] = text
        self._content["tooltip"] = full_text
        self._refresh_content()

    def update_playback(self, event: dict) -> None:
        kind = event.get("kind")
        scope = (event.get("workflow_id"), event.get("workflow_run"))
        if scope != (None, None) and scope != self._run_scope:
            return
        if kind == "workflow_step":
            row, total = event["row"], event["total"]
            _prefix, _, verbose_name = str(event.get("text") or "").partition(" · ")
            name = str(event.get("name") or verbose_name)
            self._step_progress = f"工作流 {row}/{total} · {verbose_name or name}"
            step = f"{row}/{total} · {name}"
            clear_recovery = self._recovery and not self._recovery.get("handoff")
            if clear_recovery:
                self._recovery = None
            if clear_recovery or step != self._content["step"]:
                self.update_step(step)
        elif kind in ("progress", "status"):
            text = str(event.get("text") or "")
            if kind == "status" and re.fullmatch(r"动作 \d+/\d+", text):
                return
            if text and text != self._step_progress:
                self.update_action(str(event.get("hud_text") or text), full_text=text)
        elif kind == "action_started" and self._run_scope == (None, None):
            script = str(event.get("script") or "")
            if script:
                self._content["step"] = script
            row, total = int(event.get("index", 0)) + 1, int(event.get("total", 0))
            position = f"{row}/{total}" if total else f"第 {row} 行"
            action = f"{position} · {trace_action_text(event)}"
            self.update_action(action, full_text=f"{script} · {action}" if script else action)
        elif kind == "paused":
            self.set_paused(bool(event.get("paused")))
        elif kind == "workflow_recovery" and scope != (None, None):
            phase = event.get("phase", "recovering")
            handoff_pending = self._recovery and self._recovery.get("handoff")
            if handoff_pending and phase != "failed" and not event.get("handoff"):
                return
            if phase == "running":
                self._recovery = None
                detail = str(event.get("detail") or "")
                if detail:
                    self.update_action(detail)
                else:
                    self._refresh_content()
            elif phase in ("recovering", "failed"):
                self._recovery = event
                self._refresh_content()

    def _refresh_content(self) -> None:
        detail, tooltip = self._content["detail"], self._content["tooltip"]
        if self._recording:
            phase, color = "录制中", PALETTE.danger
        elif self._recovery:
            failed = self._recovery.get("phase") == "failed"
            phase, color = ("执行失败", PALETTE.danger) if failed else ("恢复中", PALETTE.warning)
            detail = str(self._recovery.get("detail") or phase)
            hint = str(self._recovery.get("hint") or "")
            tooltip = f"{detail}\n{hint}" if hint else detail
        elif self._paused:
            phase, color = "已暂停", PALETTE.warning
        else:
            phase, color = self._active_phase, PALETTE.success
        phase_text = f"● {phase}"
        if self.title_label.text() != phase_text:
            self.title_label.setText(phase_text)
            self.title_label.setStyleSheet(f"color: {color};")
            self.action_label.label.setStyleSheet(f"color: {color if self._recovery else PALETTE.muted};")
            self.pause_button.setEnabled(self._recovery is None)
        self.step_label.set_line(self._content["step"] or self._content["title"])
        self.action_label.set_line(detail, tooltip)

    def _tick_clock(self) -> None:
        if not self.isVisible():
            self._clock_timer.stop()
            return
        key = 'mini_window_enabled' if self._recording else 'execution_mini_enabled'
        if not self.context.settings.get(key, True):
            self.hide()
            return
        self._check_display_geometry()
        if not self.context.settings.get("execution_mini_edge_hide", False):
            self._collapse_timer.stop()
            if self._collapsed:
                self.expand()
            self._tab = None
        if self._collapsed:
            if self._tab is not None and self._tab.adjusted(-12, -12, 12, 12).contains(QCursor.pos()):
                self.expand()
            return
        seconds = max(0, self._clock.elapsed() // 1000) if self._clock.isValid() else 0
        self.clock_label.setText(f"{seconds // 60:02d}:{seconds % 60:02d}")
