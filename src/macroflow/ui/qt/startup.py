"""Kinetic Obsidian Glass startup progress overlay, updated per boot stage without stealing focus."""
from __future__ import annotations

import math

from PySide6.QtCore import QEventLoop, QPointF, QRect, QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QLinearGradient, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import QApplication, QWidget

from macroflow.core.display_dpi import enable_per_monitor_dpi_awareness


STARTUP_SIZE = QSize(360, 126)

CONTEXT_STAGES = {
    'directories': '准备数据目录',
    'settings_data': '读取软件设置',
    'module_data': '读取识别与动作模块',
    'library': '扫描脚本与路线',
    'alerts': '准备提示音资源',
}
STAGES = {
    'imports': '加载运行组件',
    **CONTEXT_STAGES,
    'services': '准备后台服务',
    'runtime': '准备界面主题',
    'workbench': '装配工作台框架',
    'scripts': '加载脚本编辑',
    'workflows': '加载工作流',
    'modules': '加载模块管理',
    'plugins': '加载插件',
    'script_workspace': '装配脚本工作区',
    'logs': '加载运行日志',
    'settings': '加载设置',
    'tasks': '加载任务工作台',
    'accounts': '加载账号中心',
    'management': '加载管理中心',
    'management_tools': '加载管理工具',
    'pages': '装配页面导航',
    'tray': '准备系统托盘',
    'wiring': '连接界面事件',
    'geometry': '恢复窗口布局',
    'controls': '同步执行控件',
    'selection': '恢复工作台页面',
    'hotkeys': '准备全局快捷键',
    'shown': '显示主窗口',
    'topmost': '应用窗口显示设置',
    'arguments': '处理启动任务',
    'events': '连接退出清理',
    'ready': '启动完成',
}
RUNNER_STAGES = {
    'imports': STAGES['imports'], 'runtime': STAGES['runtime'],
    **CONTEXT_STAGES, 'services': STAGES['services'],
    'runner_shell': '装配执行窗口框架',
    'runner_library': '加载执行脚本选择',
    'runner_logs': '加载执行日志',
    'runner_mini': '准备执行小窗',
    'wiring': STAGES['wiring'], 'geometry': STAGES['geometry'],
    'runner_state': '同步脚本与绑定窗口',
    'hotkeys': STAGES['hotkeys'], 'interface': '准备执行窗口',
    'shown': '显示执行窗口', 'arguments': STAGES['arguments'],
    'events': STAGES['events'], 'ready': STAGES['ready'],
}


def startup_rect(available: QRect, size: QSize) -> QRect:
    """Centered in the work area; the progress window is the first thing on screen."""
    x = available.x() + (available.width() - size.width()) // 2
    y = available.y() + (available.height() - size.height()) // 2
    return QRect(x, y, size.width(), size.height())


class StartupProgress(QWidget):
    def __init__(self, stages=STAGES):
        # Native hit testing must pass through while this thread loads the UI.
        super().__init__(
            None,
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus
            | Qt.WindowTransparentForInput,
        )
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setFixedSize(STARTUP_SIZE)
        self.setFont(QFont('Microsoft YaHei UI', 9))
        self.setAccessibleName('MacroFlow 启动进度')
        self.completed = set()
        self.stages = stages
        self.stage_text = '正在启动 MacroFlow'
        self.percent = 0
        self._orbit_deg = 45.0
        self._shimmer_pos = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        screen = QApplication.primaryScreen()
        if screen is not None:
            self.setGeometry(startup_rect(screen.availableGeometry(), self.size()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._timer.isActive():
            self._timer.start()

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._timer.stop()
        super().closeEvent(event)

    def _tick(self) -> None:
        self._orbit_deg = (self._orbit_deg + 4.2) % 360.0
        self._shimmer_pos = (self._shimmer_pos + 0.022) % 1.35
        self.update()

    def complete(self, stage):
        if stage in self.completed:
            return
        if stage == 'ready' and self.completed != set(self.stages) - {'ready'}:
            raise ValueError('启动工作尚未全部完成')
        self.stage_text = self.stages[stage]
        self.completed.add(stage)
        self.percent = round(len(self.completed) * 100 / len(self.stages))
        self.setAccessibleDescription(f'{self.stage_text}，{self.percent}%')
        self.update()
        self.raise_()
        QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        display_pct = max(0.0, min(100.0, float(self.percent)))
        done_ready = 'ready' in self.completed and self.completed == set(self.stages)

        card = QRectF(2.0, 2.0, self.width() - 4.0, self.height() - 4.0)

        # Obsidian glass gradient body
        bg_grad = QLinearGradient(card.topLeft(), card.bottomRight())
        bg_grad.setColorAt(0.0, QColor('#161E2A'))
        bg_grad.setColorAt(1.0, QColor('#0D1117'))
        painter.setPen(Qt.NoPen)
        painter.setBrush(bg_grad)
        painter.drawRoundedRect(card, 16.0, 16.0)

        # Subtle outer obsidian border + top specular rim
        rim = QColor('#6BE2B5') if done_ready else QColor('#6AD4E8')
        rim.setAlpha(140 if done_ready else 92)
        painter.setPen(QPen(rim, 1.1))
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(card, 16.0, 16.0)

        top_rim = QLinearGradient(card.left() + 26, card.top(), card.right() - 26, card.top())
        top_rim.setColorAt(0.0, QColor(106, 212, 232, 0))
        top_rim.setColorAt(0.45, QColor(106, 212, 232, 195))
        top_rim.setColorAt(0.75, QColor(217, 184, 122, 150))
        top_rim.setColorAt(1.0, QColor(217, 184, 122, 0))
        painter.setPen(QPen(top_rim, 1.2))
        painter.drawLine(QPointF(card.left() + 26, card.top() + 0.6), QPointF(card.right() - 26, card.top() + 0.6))

        # Left 64x64 kinetic orbital loader
        cx, cy = 48.0, self.height() / 2.0
        outer_r = 26.0
        orbit_rect = QRectF(cx - outer_r, cy - outer_r, outer_r * 2.0, outer_r * 2.0)

        painter.setPen(QPen(QColor('#1E2A3B'), 3.2))
        painter.drawEllipse(orbit_rect)

        arc_grad = QLinearGradient(orbit_rect.topLeft(), orbit_rect.bottomRight())
        arc_grad.setColorAt(0.0, QColor('#6AD4E8'))
        arc_grad.setColorAt(0.55, QColor('#6BE2B5'))
        arc_grad.setColorAt(1.0, QColor('#D9B87A'))
        arc_pen = QPen(arc_grad, 3.6)
        arc_pen.setCapStyle(Qt.RoundCap)
        painter.setPen(arc_pen)
        painter.drawArc(orbit_rect, 90 * 16, -round(display_pct * 360.0 * 16.0 / 100.0))

        # Dashed inner orbital track
        inner_r = 18.5
        inner_pen = QPen(QColor(106, 212, 232, 60), 1.0, Qt.DashLine)
        painter.setPen(inner_pen)
        painter.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

        # Orbiting kinetic light dot
        rad = math.radians(getattr(self, '_orbit_deg', 45.0) - 90.0)
        dot_x = cx + inner_r * math.cos(rad)
        dot_y = cy + inner_r * math.sin(rad)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(106, 212, 232, 70))
        painter.drawEllipse(QPointF(dot_x, dot_y), 5.0, 5.0)
        painter.setBrush(QColor('#EAF0F8'))
        painter.drawEllipse(QPointF(dot_x, dot_y), 2.5, 2.5)

        # Center MacroFlow pulse waveform emblem
        pulse = QPainterPath()
        pulse.moveTo(cx - 12.0, cy + 1.0)
        pulse.lineTo(cx - 7.0, cy + 1.0)
        pulse.lineTo(cx - 3.5, cy - 7.5)
        pulse.lineTo(cx + 1.0, cy + 8.0)
        pulse.lineTo(cx + 4.5, cy - 3.0)
        pulse.lineTo(cx + 7.5, cy + 1.0)
        pulse.lineTo(cx + 12.0, cy + 1.0)
        pulse_pen = QPen(QColor('#6BE2B5' if done_ready else '#6AD4E8'), 2.1, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pulse_pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(pulse)

        # Right information stack
        left_x = 96.0
        right_margin = 18.0
        col_w = self.width() - left_x - right_margin

        brand_font = QFont('Microsoft YaHei UI', 10, QFont.Bold)
        painter.setFont(brand_font)
        painter.setPen(QColor('#EAF0F8'))
        painter.drawText(QRectF(left_x, 22.0, col_w - 56.0, 22.0), Qt.AlignLeft | Qt.AlignVCenter, 'MacroFlow Studio')

        pct_font = QFont('Cascadia Code', 11, QFont.Bold)
        painter.setFont(pct_font)
        painter.setPen(QColor('#6BE2B5' if done_ready else '#6AD4E8'))
        painter.drawText(QRectF(left_x, 21.0, col_w, 22.0), Qt.AlignRight | Qt.AlignVCenter, f'{round(display_pct)}%')

        stage_font = QFont('Microsoft YaHei UI', 9)
        painter.setFont(stage_font)
        painter.setPen(QColor('#9FB0C4'))
        elided = painter.fontMetrics().elidedText(self.stage_text, Qt.ElideRight, round(col_w))
        painter.drawText(QRectF(left_x, 47.0, col_w, 20.0), Qt.AlignLeft | Qt.AlignVCenter, elided)

        # Slim 4px progress track with gradient fill + specular shimmer
        bar_rect = QRectF(left_x, 74.0, col_w, 4.0)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor('#1B2432'))
        painter.drawRoundedRect(bar_rect, 2.0, 2.0)

        fill_w = max(4.0 if display_pct > 0 else 0.0, col_w * display_pct / 100.0)
        if fill_w > 0:
            fill_rect = QRectF(left_x, 74.0, fill_w, 4.0)
            bar_grad = QLinearGradient(fill_rect.topLeft(), fill_rect.topRight())
            bar_grad.setColorAt(0.0, QColor('#6AD4E8'))
            bar_grad.setColorAt(0.7, QColor('#6BE2B5'))
            bar_grad.setColorAt(1.0, QColor('#D9B87A'))
            painter.setBrush(bar_grad)
            painter.drawRoundedRect(fill_rect, 2.0, 2.0)

            shimmer_x = left_x + col_w * (getattr(self, '_shimmer_pos', 0.35) - 0.15)
            shimmer_w = 38.0
            shimmer_grad = QLinearGradient(shimmer_x, 0.0, shimmer_x + shimmer_w, 0.0)
            shimmer_grad.setColorAt(0.0, QColor(255, 255, 255, 0))
            shimmer_grad.setColorAt(0.5, QColor(255, 255, 255, 190))
            shimmer_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            painter.save()
            clip = QPainterPath()
            clip.addRoundedRect(fill_rect, 2.0, 2.0)
            painter.setClipPath(clip)
            painter.setBrush(shimmer_grad)
            painter.drawRect(QRectF(shimmer_x, 74.0, shimmer_w, 4.0))
            painter.restore()

        # Keep the original visual slots; each now summarizes several real
        # milestones. Reserve the last slot for the fully ready state.
        total_stages = max(1, len(self.stages))
        dot_slots = 5 if self.stages is RUNNER_STAGES else 10
        done_count = (dot_slots if done_ready else
                      min(dot_slots - 1, len(self.completed) * dot_slots // total_stages))
        dot_y = 92.0
        step = 12.0
        for idx in range(dot_slots):
            dot_cx = left_x + 3.0 + idx * step
            if idx < done_count:
                painter.setBrush(QColor('#6BE2B5'))
                painter.drawEllipse(QPointF(dot_cx, dot_y), 2.8, 2.8)
            elif idx == done_count and not done_ready:
                painter.setBrush(QColor(106, 212, 232, 85))
                painter.drawEllipse(QPointF(dot_cx, dot_y), 4.6, 4.6)
                painter.setBrush(QColor('#6AD4E8'))
                painter.drawEllipse(QPointF(dot_cx, dot_y), 3.0, 3.0)
            else:
                painter.setBrush(QColor('#263244'))
                painter.drawEllipse(QPointF(dot_cx, dot_y), 2.6, 2.6)

        painter.end()


def begin_startup(args):
    from macroflow.core.client_mode import is_runner

    enable_per_monitor_dpi_awareness()
    app = QApplication.instance()
    if app is not None and not isinstance(app, QApplication):
        raise RuntimeError('启动进度需要 QApplication，不能复用 QCoreApplication')
    if app is None:
        app = QApplication(args)
    app.setQuitOnLastWindowClosed(False)
    progress = StartupProgress(RUNNER_STAGES if is_runner(args) else STAGES)
    progress.show()
    QApplication.processEvents(QEventLoop.ExcludeUserInputEvents)
    return app, progress
