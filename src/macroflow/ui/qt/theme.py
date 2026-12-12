"""Compact dark Qt appearance and shared control behavior."""
from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QColor, QFont, QIcon, QPalette
from PySide6.QtWidgets import (QApplication, QAbstractItemView, QCalendarWidget, QComboBox, QAbstractSpinBox,
                              QHeaderView, QLabel, QSpinBox, QDateTimeEdit, QStyle, QWidget)

from macroflow.core.font_scale import DEFAULT_FONT_SCALE, FONT_SCALE_KEY, FONT_SCALES, normalize_font_scale
from .controls import compact_combo, compact_input, isolate_nested_wheel, restrict_integer_input, show_combo_tip


@dataclass(frozen=True, slots=True)
class Palette:
    bg: str = "#090C11"
    sidebar: str = "#10151E"
    surface: str = "#141B26"
    surface_alt: str = "#182130"
    surface_hover: str = "#1C2738"
    surface_active: str = "#213044"
    border: str = "#222E40"
    border_strong: str = "#475B75"
    text: str = "#F1F5F9"
    text_2: str = "#CBD5E1"
    muted: str = "#94A3B8"
    accent: str = "#38BDF8"
    special: str = "#A78BFA"
    accent_strong: str = "#7DD3FC"
    accent_deep: str = "#0EA5E9"
    accent_soft: str = "#122B3B"
    accent_button: str = "#38BDF8"
    on_accent: str = "#061018"
    warm: str = "#FBBF24"
    warm_soft: str = "#2A200E"
    danger: str = "#FB7185"
    danger_soft: str = "#2B141D"
    danger_fill: str = "#4C1D2A"
    success: str = "#34D399"
    success_soft: str = "#0F2922"
    success_fill: str = "#164E3F"
    warning: str = "#FBBF24"
    warning_soft: str = "#2A200E"
    focus: str = "#38BDF8"
    selection: str = "#163044"
    divider: str = "#1A2332"
    text_secondary: str = "#CBD5E1"
    text_disabled: str = "#94A3B8"
    shadow: str = "#05070B"


PALETTE = Palette()
FONT_FAMILY = "Microsoft YaHei UI"
SPACE = 6
CONTROL_HEIGHT = 24


def _asset_roots() -> list[Path]:
    roots: list[Path] = []
    frozen_root = getattr(sys, "_MEIPASS", None)
    if frozen_root:
        roots.extend([
            Path(frozen_root) / "macroflow" / "ui" / "assets",
            Path(frozen_root) / "ui" / "assets",
        ])
    if getattr(sys, "frozen", False):
        roots.append(Path(sys.executable).resolve().parent / "assets")
    roots.append(Path(__file__).resolve().parent.parent / "assets")
    return roots


def asset_path(name: str) -> Path:
    for root in _asset_roots():
        candidate = root / name
        if candidate.is_file():
            return candidate
    # Return the source path even when missing so callers can report it.
    return Path(__file__).resolve().parent.parent / "assets" / name


def app_icon() -> QIcon:
    app = QApplication.instance()
    if not isinstance(app, QApplication):
        return QIcon()
    return app.style().standardIcon(QStyle.SP_ComputerIcon)


def tabler_icon(name: str) -> QIcon:
    """Selected MIT-licensed Tabler outline assets shipped with Studio."""
    return QIcon(str(asset_path(f"tabler/{name}.svg")))


_LABEL_POINT_SIZES = {
    "PageTitle": 12,
    "DialogTitle": 11,
    "CardTitle": 11,
    "SectionTitle": 11,
    "StudioTaskTitle": 14,
    "StudioBrandTitle": 10,
    "StudioNavGroup": 8,
    "StudioMetricValue": 12,
    "StudioPhase": 9,
    "StudioDockStatus": 9,
    "StudioShortcutTitle": 9.5,
    "StudioShortcutSub": 8.5,
    "StudioShortcutBadge": 8.5,
    "StudioLogBox": 8.5,
    "StudioDoorBadge": 8.5,
    "StudioRedDoorSummary": 8.5,
    **dict.fromkeys(("StatusText", "ResidentPluginBadge", "PageSubtitle",
                     "Muted", "Caption", "Hint", "Error", "Success", "Chip", "WarmChip",
                     "DangerChip", "StudioMetricLabel", "CommandPaletteHint", "StudioConnPill"), 9),
}


def _scaled_points(points: float) -> float:
    app = QApplication.instance()
    percent = normalize_font_scale(app.property(FONT_SCALE_KEY) if app is not None else None)
    return points * percent / 100


def app_font(point_size: float = 10.0, weight: QFont.Weight = QFont.Normal) -> QFont:
    font = QFont(FONT_FAMILY)
    font.setPointSizeF(_scaled_points(point_size))
    font.setWeight(QFont.Weight(weight))
    font.setHintingPreference(QFont.PreferFullHinting)
    return font


def _inside_calendar(widget) -> bool:
    while isinstance(widget, QWidget):
        if isinstance(widget, QCalendarWidget):
            return True
        widget = widget.parentWidget()
    return False


def apply_role_font(widget: QWidget) -> None:
    """Set the widget's font size without repolishing its stylesheet."""
    if not isinstance(widget, QWidget) or widget.property("_theme_fixed_font"):
        return
    if isinstance(widget, QHeaderView):
        points = 8 if _inside_calendar(widget) else 9
    elif isinstance(widget, QLabel):
        points = _LABEL_POINT_SIZES.get(widget.objectName(), 10)
    else:
        points = 10
    size = _scaled_points(points)
    font = widget.font()
    if font.pointSizeF() != size:
        font.setPointSizeF(size)
        widget.setFont(font)


class _ComboWheelGuard(QObject):
    """Polish editors and keep nested scrolling under the pointer."""

    def eventFilter(self, obj, event) -> bool:  # noqa: N802 - Qt override
        if event.type() in (QEvent.Type.Polish, QEvent.Type.Show):
            apply_role_font(obj)
        if (event.type() == QEvent.Type.Polish and isinstance(obj, QAbstractItemView)
                and obj.property('studio_smooth_scroll') is not False):
            obj.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
            obj.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
        # Keep calendar browsing explicit; wheel input must not change the month.
        # Qt still owns the year editor's navigation-bar geometry.
        if event.type() in (QEvent.Type.Wheel, QEvent.Type.Polish) and _inside_calendar(obj):
            if event.type() == QEvent.Type.Wheel:
                event.accept()
                return True
            return False
        if event.type() == QEvent.Type.Wheel and isinstance(obj, (QComboBox, QAbstractSpinBox)):
            event.ignore()
            return True
        if event.type() == QEvent.Type.Wheel and isolate_nested_wheel(obj, event):
            return True
        if event.type() == QEvent.Type.Polish and isinstance(obj, QComboBox):
            compact_combo(obj)
        if event.type() == QEvent.Type.ToolTip and isinstance(obj, QComboBox):
            show_combo_tip(obj, event)
            return True
        if event.type() == QEvent.Type.Polish and isinstance(obj, QAbstractSpinBox):
            if isinstance(obj, QSpinBox):
                restrict_integer_input(obj)
            if hasattr(obj, 'setSpecialValueText') and not isinstance(obj, QDateTimeEdit):
                obj.setSpecialValueText('')
            if hasattr(obj, 'setPrefix') and hasattr(obj, 'setSuffix') and not isinstance(obj, QDateTimeEdit):
                obj.setPrefix('')
                obj.setSuffix('')
            # Plugin fields own their horizontal buttons and bounded geometry.
            if (obj.property('_plugin_stepper') is True
                    or obj.property('_layout_managed') is True):
                return False
            # NoButtons collapses the editor to one pixel with Qt styled frames.
            # Keep native editor geometry and hide the step controls in QSS.
            obj.setButtonSymbols(QAbstractSpinBox.UpDownArrows)
            if hasattr(obj, 'setSingleStep'):
                obj.setSingleStep(1)
            if isinstance(obj, QDateTimeEdit):
                obj.setAlignment(Qt.AlignCenter)
            else:
                obj.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            compact_input(obj)
        return False


def install_combo_wheel_guard(app: QApplication) -> _ComboWheelGuard:
    guard = _ComboWheelGuard(app)
    app.installEventFilter(guard)
    return guard


def apply_font_scale(app: QApplication, percent: int) -> None:
    """Update fonts without invalidating Qt's application-wide style caches."""
    percent = normalize_font_scale(percent)
    app.setProperty(FONT_SCALE_KEY, percent)
    app.setFont(app_font(10))
    for widget in app.allWidgets():
        apply_role_font(widget)


def apply_theme(app: QApplication, font_scale: int = DEFAULT_FONT_SCALE) -> None:
    app.styleHints().setColorScheme(Qt.ColorScheme.Dark)
    app.setAttribute(Qt.AA_DontUseNativeDialogs, False)
    if app.styleSheet() != STYLESHEET:
        # Fluent controls keep a reference to the application's style.
        if app.style().objectName() != "fusion":
            app.setStyle("Fusion")
        app.setStyleSheet(STYLESHEET)
    apply_font_scale(app, font_scale)
    app.setWindowIcon(app_icon())
    palette = QPalette()
    palette.setColor(QPalette.Window, QColor(PALETTE.bg))
    palette.setColor(QPalette.WindowText, QColor(PALETTE.text))
    palette.setColor(QPalette.Base, QColor(PALETTE.surface))
    palette.setColor(QPalette.AlternateBase, QColor(PALETTE.surface_alt))
    palette.setColor(QPalette.ToolTipBase, QColor(PALETTE.surface_alt))
    palette.setColor(QPalette.ToolTipText, QColor(PALETTE.text))
    palette.setColor(QPalette.Text, QColor(PALETTE.text))
    palette.setColor(QPalette.Button, QColor(PALETTE.surface_alt))
    palette.setColor(QPalette.ButtonText, QColor(PALETTE.text))
    palette.setColor(QPalette.BrightText, QColor("#FFFFFF"))
    palette.setColor(QPalette.Link, QColor(PALETTE.accent))
    palette.setColor(QPalette.Highlight, QColor(PALETTE.selection))
    palette.setColor(QPalette.HighlightedText, QColor(PALETTE.text))
    palette.setColor(QPalette.PlaceholderText, QColor(PALETTE.muted))
    palette.setColor(QPalette.Disabled, QPalette.Text, QColor(PALETTE.muted))
    palette.setColor(QPalette.Disabled, QPalette.ButtonText, QColor(PALETTE.muted))
    palette.setColor(QPalette.Disabled, QPalette.WindowText, QColor(PALETTE.muted))
    app.setPalette(palette)
    install_combo_wheel_guard(app)


STYLESHEET = f"""
QWidget {{
    color: {PALETTE.text};
    font-family: "{FONT_FAMILY}";
}}
QMainWindow, QDialog {{
    background: {PALETTE.bg};
}}
QWidget#AppRoot, QWidget#PageRoot, QScrollArea#ManagementHub {{
    background: {PALETTE.bg};
    border: none;
}}
QFrame#StudioTopShelf {{
    background: {PALETTE.sidebar};
    border-bottom: 1px solid {PALETTE.border};
}}
QFrame#StudioNavigation {{
    background: {PALETTE.sidebar};
    border-right: 1px solid {PALETTE.border};
}}
QFrame#StudioDock {{
    background: {PALETTE.sidebar};
    border-top: 1px solid {PALETTE.border};
}}
QProgressBar#StudioDockProgress {{
    border: none;
    border-radius: 0px;
    background: transparent;
    min-height: 2px;
    max-height: 2px;
    padding: 0;
}}
QProgressBar#StudioDockProgress::chunk {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {PALETTE.accent}, stop:0.6 {PALETTE.success}, stop:1 {PALETTE.warm});
}}
QLabel#StudioBrandBadge {{
    background: {PALETTE.accent_soft};
    border: 1px solid {PALETTE.accent_deep};
    border-radius: 7px;
    padding: 2px;
}}
QLabel#StudioBrandTitle {{
    color: {PALETTE.text};
    font-weight: 700;
    letter-spacing: 1px;
}}
QLabel#StudioBreadcrumbSep {{
    color: {PALETTE.muted};
}}
QLabel#StudioNavGroup {{
    color: {PALETTE.muted};
    font-weight: 600;
    padding: 8px 10px 2px 10px;
}}
QFrame#StudioNavDivider {{
    background: {PALETTE.divider};
    max-height: 1px;
    min-height: 1px;
    border: none;
    margin: 4px 6px;
}}
QPushButton#ConsoleNavigation {{
    background: transparent;
    border: 1px solid transparent;
    border-radius: 8px;
    color: {PALETTE.text_secondary};
    padding: 5px 10px;
    text-align: left;
    font-weight: 500;
}}
QPushButton#ConsoleNavigation:hover {{
    background: {PALETTE.surface_hover};
    color: {PALETTE.text};
}}
QPushButton#ConsoleNavigation:checked {{
    background: {PALETTE.accent_soft};
    color: {PALETTE.accent};
    font-weight: 600;
}}
QPushButton#ConsoleNavigation:focus {{ border-color: {PALETTE.focus}; }}
QScrollArea#TaskWorkbench QPushButton, QScrollArea#TaskWorkbench QComboBox,
QScrollArea#TaskWorkbench QAbstractSpinBox {{ min-height: 24px; }}
QFrame#StudioRunStrip {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 9px;
}}
QFrame#StudioMetricTile {{
    background: {PALETTE.bg};
    border: 1px solid {PALETTE.border};
    border-radius: 9px;
    min-height: 56px;
}}
QLabel#StudioMetricLabel {{
    color: {PALETTE.muted};
}}
QLabel#StudioMetricValue {{
    color: {PALETTE.text};
    font-weight: 700;
}}
QLabel#StudioRunDetail {{ color: {PALETTE.text_2}; }}
QProgressBar#StudioRunProgress {{
    border: none;
    border-radius: 2px;
    background: {PALETTE.bg};
    min-height: 4px;
    max-height: 4px;
    padding: 0;
}}
QProgressBar#StudioRunProgress::chunk {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {PALETTE.accent}, stop:1 {PALETTE.success});
    border-radius: 2px;
}}
QLabel#StudioDockStatus {{
    color: {PALETTE.text_2};
}}
QDialog#StudioCommandPalette {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.accent_deep};
    border-radius: 12px;
}}
QLabel#CommandPaletteHint {{
    color: {PALETTE.muted};
    padding: 2px 4px;
}}
QWidget#StudioTaskToolbar QComboBox {{
    border-radius: 7px;
    padding-left: 6px;
    padding-right: 6px;
}}
QWidget#StudioTaskToolbar QComboBox::drop-down {{
    width: 16px;
}}
QFrame#Card {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 12px;
}}
QFrame#StudioTablePanel {{ background: transparent; border: none; }}
QFrame#CardHeader {{
    background: transparent;
    border: none;
    border-bottom: 1px solid {PALETTE.divider};
}}
QFrame#Inset {{
    background: {PALETTE.surface_alt};
    border: 1px solid {PALETTE.border};
}}
QFrame#Divider {{
    background: {PALETTE.border};
    max-height: 1px;
    min-height: 1px;
    border: none;
}}
QLabel {{
    background: transparent;
}}
QLabel#StudioTaskTitle {{
    font-weight: 600;
}}
QLabel#StudioPhase {{
    padding: 2px 9px;
    border-radius: 8px;
    background: {PALETTE.surface_alt};
    color: {PALETTE.text_2};
}}
QLabel#StudioPhase[phase="running"] {{
    background: {PALETTE.accent_soft};
    color: {PALETTE.accent};
}}
QLabel#StudioPhase[phase="paused"], QLabel#StudioPhase[phase="recovering"],
QLabel#StudioPhase[phase="stopping"] {{
    background: {PALETTE.warning_soft};
    color: {PALETTE.warning};
}}
QLabel#StudioPhase[phase="completed"] {{
    background: {PALETTE.success_soft};
    color: {PALETTE.success};
}}
QLabel#StudioPhase[phase="recording"], QLabel#StudioPhase[phase="failed"] {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
}}
QLabel#BindingTitle {{
    font-weight: 600;
    color: {PALETTE.text_2};
    padding-right: 2px;
}}
QLabel#StatusText {{
    color: {PALETTE.text_2};
}}
QLabel#PageTitle {{
    font-weight: 700;
    color: {PALETTE.text};
}}
QDialog[secondary_ui="true"] QLabel#DialogTitle {{
    font-weight: 600;
    color: {PALETTE.text};
}}
QLabel#MiniTitle, QLabel#MiniStep {{
    font-weight: 700;
}}
QDialog QLabel#PageTitle {{
    font-weight: 600;
}}
QLabel#PageSubtitle, QLabel#Muted {{
    color: {PALETTE.muted};
}}
QLabel#CardTitle {{
    font-weight: 600;
    color: {PALETTE.text};
}}
QLabel#SectionTitle {{
    font-weight: 600;
    color: {PALETTE.accent};
}}
QLabel#Caption {{
    color: {PALETTE.text_2};
}}
QLabel#Hint {{
    color: {PALETTE.muted};
}}
QLabel#Error {{
    color: {PALETTE.danger};
}}
QLabel#Success {{
    color: {PALETTE.success};
}}
QLabel#Chip {{
    background: {PALETTE.accent_soft};
    color: {PALETTE.accent};
    border: 1px solid {PALETTE.accent_deep};
    border-radius: 10px;
    padding: 2px 9px;
}}
QLabel#WarmChip {{
    background: {PALETTE.warm_soft};
    color: {PALETTE.warm};
    border: 1px solid #4A3D24;
    border-radius: 10px;
    padding: 2px 9px;
}}
QLabel#DangerChip {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
    border: 1px solid {PALETTE.danger};
    border-radius: 10px;
    padding: 2px 9px;
}}
QPushButton {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border};
    padding: 2px 10px;
    min-height: 18px;
    border-radius: 7px;
}}
QPushButton:hover {{
    background: {PALETTE.surface_hover};
    border-color: {PALETTE.border_strong};
}}
QPushButton:pressed {{
    background: {PALETTE.surface_active};
}}
QPushButton:focus {{
    border-color: {PALETTE.focus};
}}
QPushButton:disabled {{
    background: {PALETTE.surface};
    color: {PALETTE.muted};
    border-color: {PALETTE.border};
}}
QPushButton#Primary {{
    background: {PALETTE.accent_button};
    color: {PALETTE.on_accent};
    border: 1px solid {PALETTE.accent_button};
    font-weight: 600;
}}
QPushButton#Primary:hover {{
    background: {PALETTE.accent_strong};
    border-color: {PALETTE.accent};
}}
QPushButton#Primary:pressed {{
    background: {PALETTE.accent_deep};
}}
QPushButton#Primary:disabled {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.muted};
    border-color: {PALETTE.border};
}}
QPushButton#Danger {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
    border-color: {PALETTE.danger};
}}
QPushButton#Danger:hover {{
    background: {PALETTE.danger_fill};
}}
QPushButton#Ghost {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    color: {PALETTE.text_2};
}}
QPushButton#Ghost:hover {{
    background: {PALETTE.surface_alt};
    border-color: {PALETTE.border};
    color: {PALETTE.text};
}}
QWidget#FontScaleControl QPushButton#Ghost {{
    padding: 0;
    min-height: 0;
}}
QWidget#FontScaleControl QPushButton#Ghost:focus {{
    border-color: {PALETTE.focus};
}}
QWidget#FontScaleControl QPushButton#Ghost:disabled {{
    color: {PALETTE.muted};
}}
QPushButton#GhostDanger {{
    background: {PALETTE.danger_soft};
    border: 1px solid {PALETTE.danger};
    color: {PALETTE.danger};
}}
QPushButton#GhostDanger:hover {{
    background: {PALETTE.danger_soft};
    border-color: {PALETTE.danger};
}}
QToolButton#BindingTitle:focus {{
    border-color: {PALETTE.focus};
}}
QToolButton#BindingTitle {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    padding: 2px 5px;
}}
QToolButton {{
    background: transparent;
    border: 1px solid transparent;
    padding: 4px;
}}
QToolButton:hover {{
    background: {PALETTE.surface_alt};
    border-color: {PALETTE.border};
}}
QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox, QDoubleSpinBox, QDateEdit,
QTimeEdit, QComboBox {{
    background: {PALETTE.bg};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border};
    padding: 2px 7px;
    selection-background-color: {PALETTE.selection};
    min-height: 18px;
    border-radius: 7px;
}}
QLineEdit:hover, QTextEdit:hover, QPlainTextEdit:hover, QAbstractSpinBox:hover,
QDoubleSpinBox:hover, QComboBox:hover {{
    border-color: {PALETTE.border_strong};
}}
QLineEdit:focus, QTextEdit:focus, QPlainTextEdit:focus, QAbstractSpinBox:focus,
QDoubleSpinBox:focus, QComboBox:focus {{
    border-color: {PALETTE.focus};
}}
QLineEdit:disabled, QTextEdit:disabled, QPlainTextEdit:disabled,
QAbstractSpinBox:disabled, QDoubleSpinBox:disabled, QComboBox:disabled {{
    color: {PALETTE.muted};
    background: {PALETTE.surface_alt};
}}
QLineEdit[error="true"], QComboBox[error="true"], QAbstractSpinBox[error="true"] {{
    border-color: {PALETTE.danger};
}}
QComboBox {{combobox-popup: 0;}}
QComboBox::drop-down {{
    border: none;
    width: 24px;
}}
QComboBox::down-arrow {{
    image: url("{asset_path('down.svg').as_posix()}");
    width: 10px;
    height: 6px;
}}
QComboBox QAbstractItemView {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border_strong};
    selection-background-color: {PALETTE.selection};
    selection-color: {PALETTE.text};
    padding: 4px;
}}
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button,
QDoubleSpinBox::up-button, QDoubleSpinBox::down-button {{
    width: 0;
    height: 0;
    border: none;
    padding: 0;
    margin: 0;
}}
QAbstractSpinBox::up-arrow, QAbstractSpinBox::down-arrow,
QDoubleSpinBox::up-arrow, QDoubleSpinBox::down-arrow {{
    image: none;
    width: 0;
    height: 0;
}}
QCheckBox, QRadioButton {{
    spacing: 5px;
    color: {PALETTE.text};
}}
QCheckBox#PageOption {{
    spacing: 8px;
    min-width: 28px;
    min-height: 22px;
    margin-left: 1px;
    color: white;
    outline: none;
}}
QCheckBox#PageOption:disabled {{ color: rgba(255, 255, 255, 0.36); }}
QCheckBox#PageOption::indicator {{
    width: 18px;
    height: 18px;
    border-radius: 4.5px;
    border: 1px solid transparent;
    background: transparent;
    image: none;
}}
QCheckBox[statusControl="true"] {{
    padding: 3px 5px;
}}
QCheckBox[statusControl="true"]:checked {{
    background: {PALETTE.success_fill};
    color: {PALETTE.text};
}}
QCheckBox[statusControl="true"]:unchecked {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
}}
QCheckBox::indicator, QRadioButton::indicator,
QListView::indicator, QTreeView::indicator, QTableView::indicator {{
    width: 12px;
    height: 12px;
    border: 1px solid {PALETTE.border_strong};
    background: {PALETTE.surface_alt};
}}
QRadioButton::indicator {{
    border-radius: 7px;
}}
QCheckBox::indicator:hover, QRadioButton::indicator:hover,
QCheckBox::indicator:focus, QRadioButton::indicator:focus {{
    border-color: {PALETTE.focus};
}}
QCheckBox::indicator:disabled, QRadioButton::indicator:disabled {{
    background: {PALETTE.surface_alt};
    border-color: {PALETTE.border};
}}
QRadioButton::indicator:checked, QListView::indicator:checked,
QTreeView::indicator:checked, QTableView::indicator:checked, QCheckBox::indicator:checked {{
    background: {PALETTE.accent_button};
    border-color: {PALETTE.accent_button};
    image: url("{asset_path('check.svg').as_posix()}");
}}
QCheckBox::indicator:checked:disabled, QRadioButton::indicator:checked:disabled {{
    background: {PALETTE.border};
    border-color: {PALETTE.border_strong};
}}
QCheckBox::indicator:indeterminate, QListView::indicator:indeterminate,
QTreeView::indicator:indeterminate, QTableView::indicator:indeterminate {{
    background: {PALETTE.accent_soft};
    border: 1px solid {PALETTE.accent};
    image: url("{asset_path('partial-check.svg').as_posix()}");
}}
QTableView, QTreeView, QListView {{
    background: {PALETTE.surface};
    alternate-background-color: {PALETTE.surface_alt};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border};
    selection-background-color: {PALETTE.selection};
    selection-color: {PALETTE.text};
    gridline-color: {PALETTE.border};
}}
/* 只给 item 设 padding：一旦写 border，Qt 会为 item 生成完整样式盒，
   模型通过 BackgroundRole 给的底色就画不出来了（状态列的绿/红格）。 */
QTableView::item, QTreeView::item, QListView::item {{
    padding: 2px 5px;
}}
QTableView::item:selected, QTreeView::item:selected, QListView::item:selected {{
    background: {PALETTE.selection};
    color: {PALETTE.text};
}}
/* Only the migrated workflow/log tables keep their original local surfaces. */
QTableView#StudioTable {{
    background: transparent;
    outline: none;
    border: 1px solid rgba(255, 255, 255, 21);
    selection-background-color: transparent;
    alternate-background-color: transparent;
}}
QTableView#StudioTable::item {{
    background: transparent;
    border: 0px;
    height: 35px;
}}
QTableView#StudioTable::indicator {{
    width: 19px;
    height: 19px;
    border: none;
    background: transparent;
    image: none;
}}
QTableView#StudioTable QHeaderView {{ background: transparent; }}
QTableView#StudioTable QHeaderView::section {{
    background: transparent;
    color: rgb(203, 203, 203);
    border: 1px solid rgba(255, 255, 255, 21);
    padding-left: 5px;
    padding-right: 5px;
    font-size: 13px;
    font-weight: 400;
}}
QTableView#StudioTable QHeaderView::section:horizontal {{
    border-top: none;
    border-left: none;
    border-right: none;
    height: 23px;
}}
QTableView#StudioTable QHeaderView::section:vertical {{ border-top: none; }}
QTableView#StudioTable QHeaderView::section:checked {{ background: transparent; }}
QTableView#StudioTable QTableCornerButton::section {{
    background: transparent;
    border: 1px solid rgba(255, 255, 255, 21);
}}
QTableView#StudioTable QTableCornerButton::section:pressed {{ background: rgba(255, 255, 255, 16); }}
/* QCalendarWidget reuses QTableView. The generic cell padding leaves too
   little room for weekday names and dates, so Qt elides them as "...". */
QCalendarWidget QTableView::item {{
    padding: 0px;
}}
QCalendarWidget QHeaderView::section {{
    padding: 0px;
    min-width: 0px;
    font-weight: 400;
}}
QCalendarWidget QToolButton {{
    min-height: 26px;
    padding: 2px 4px;
    border: none;
}}
QCalendarWidget QWidget#qt_calendar_navigationbar {{
    background: {PALETTE.surface_alt};
}}
QCalendarWidget QSpinBox#qt_calendar_yearedit {{
    min-height: 0px;
    padding: 0px 22px 0px 4px;
    border: 1px solid {PALETTE.focus};
    background: {PALETTE.surface};
    color: {PALETTE.text};
}}
QCalendarWidget QSpinBox#qt_calendar_yearedit QLineEdit {{
    min-height: 0px;
    padding: 0px;
    border: none;
    border-radius: 0px;
    background: transparent;
}}
QHeaderView::section {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.text_2};
    border: none;
    border-right: 1px solid {PALETTE.border};
    border-bottom: 1px solid {PALETTE.border};
    padding: 3px 5px;
    font-weight: 600;
}}
QTableCornerButton::section {{
    background: {PALETTE.surface_alt};
    border: none;
}}
QScrollBar:vertical {{
    background: transparent;
    width: 8px;
    margin: 2px;
}}
QScrollBar::handle:vertical {{
    background: {PALETTE.border_strong};
    border-radius: 4px;
    min-height: 28px;
}}
QScrollBar::handle:vertical:hover {{
    background: {PALETTE.accent_deep};
}}
QScrollBar:horizontal {{
    background: transparent;
    height: 8px;
    margin: 2px;
}}
QScrollBar::handle:horizontal {{
    background: {PALETTE.border_strong};
    border-radius: 4px;
    min-width: 28px;
}}
QScrollBar::add-line, QScrollBar::sub-line {{
    width: 0;
    height: 0;
    border: none;
    background: none;
}}
QScrollBar::add-page, QScrollBar::sub-page {{
    background: none;
}}
QTabWidget::pane {{
    border: 1px solid {PALETTE.border};
    background: {PALETTE.surface};
    top: -1px;
}}
QTabBar::tab {{
    background: transparent;
    color: {PALETTE.muted};
    border: none;
    border-bottom: 2px solid transparent;
    padding: 3px 7px;
}}
QTabBar::tab:hover {{
    color: {PALETTE.text};
}}
QTabBar::tab:selected {{
    color: {PALETTE.accent};
    border-bottom-color: {PALETTE.accent};
    font-weight: 600;
}}
QTabBar#WorkflowSections {{ background: transparent; border: none; }}
QTabBar#WorkflowSections::tab {{
    padding: 5px 12px;
    background: transparent;
    border: none;
    color: white;
    font-weight: 400;
}}
QTabBar#WorkflowSections::tab:hover {{ color: white; }}
QTabBar#WorkflowSections::tab:selected {{ color: white; }}
QTabBar#WorkflowSections::tab:selected:hover {{ color: rgba(255, 255, 255, 0.63); }}
QTabBar#WorkflowSections::tab:selected:pressed {{ color: rgba(255, 255, 255, 0.53); }}
QTabBar#WorkflowSections::tab:!selected:pressed {{ color: rgba(255, 255, 255, 0.75); }}
QGroupBox {{
    background: transparent;
    border: 1px solid {PALETTE.border};
    margin-top: 9px;
    padding: 7px 5px 4px;
    font-weight: 600;
}}
QGroupBox::title {{
    subcontrol-origin: margin;
    left: 12px;
    padding: 0 6px;
    color: {PALETTE.accent};
}}
QScrollArea {{
    border: none;
    background: transparent;
}}
QScrollArea > QWidget > QWidget {{
    background: transparent;
}}
QMenu {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border_strong};
    border-radius: 9px;
    padding: 6px;
}}
QMenu::item {{
    padding: 4px 16px 4px 8px;
    border-radius: 6px;
}}
QMenu::item:selected {{
    background: {PALETTE.selection};
}}
QMenu::separator {{
    height: 1px;
    background: {PALETTE.divider};
    margin: 5px 8px;
}}
QToolTip {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border_strong};
    border-radius: 6px;
    padding: 4px 7px;
}}
QStatusBar {{
    background: {PALETTE.sidebar};
    color: {PALETTE.text_2};
    border-top: 1px solid {PALETTE.border};
    min-height: 22px;
}}
QStatusBar::item {{
    border: none;
}}
QProgressBar {{
    background: {PALETTE.surface_alt};
    border: 1px solid {PALETTE.border};
    text-align: center;
    color: {PALETTE.text};
    min-height: 12px;
    max-height: 12px;
}}
QProgressBar::chunk {{
    background: {PALETTE.accent_strong};
}}
QSplitter::handle {{
    background: {PALETTE.border};
    width: 1px;
    height: 1px;
}}
QDialogButtonBox QPushButton {{
    min-width: 60px;
}}
QFrame#DialogSeparator {{
    background: {PALETTE.border};
    border: none;
}}
QDialog QPushButton, QDialog QLineEdit, QDialog QComboBox,
QDialog QAbstractSpinBox {{
    padding-top: 2px;
    padding-bottom: 2px;
    min-height: 18px;
}}
QFrame#CompactNumberField {{
    background: {PALETTE.surface_alt};
    border: 1px solid {PALETTE.border_strong};
}}
QWidget#PluginSettings QFrame#CompactNumberField:disabled {{
    background: {PALETTE.surface};
    border-color: {PALETTE.border};
}}
QFrame#CompactNumberField QSpinBox {{
    background: transparent;
    border: none;
    border-radius: 0;
    padding: 0 4px;
    min-height: 22px;
    max-height: 22px;
}}
QLineEdit#CompactNumberEditor {{
    background: transparent;
    border: none;
    padding: 0 4px;
    min-height: 22px;
    max-height: 22px;
}}
QLineEdit#CompactNumberEditor:focus {{
    background: {PALETTE.surface_hover};
}}
QFrame#CompactNumberField QSpinBox:focus {{
    background: {PALETTE.surface_hover};
}}
QToolButton#Help {{
    border: none;
    background: transparent;
    color: {PALETTE.text_2};
    font-weight: 700;
    padding: 0;
}}
QToolButton#Help:hover {{
    color: {PALETTE.accent};
}}
QAbstractSpinBox > QLineEdit, QComboBox > QLineEdit {{
    border: none;
    border-radius: 0;
    padding: 0;
    min-height: 0;
    background: transparent;
}}
QListWidget {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    padding: 4px;
}}
QListWidget::item {{
    padding: 3px 5px;
}}
QListWidget::item:hover {{
    background: {PALETTE.surface_hover};
}}
QListWidget::item:selected {{
    background: {PALETTE.selection};
    color: {PALETTE.text};
}}
QTableView#EventLog {{
    background: {PALETTE.bg};
    border: 1px solid {PALETTE.border};
    padding: 2px 5px;
    font-family: "{FONT_FAMILY}";
    color: {PALETTE.text_2};
}}
QPushButton#StudioCommandPill {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 8px;
    color: {PALETTE.text_2};
    padding: 4px 12px;
    text-align: left;
}}
QPushButton#StudioCommandPill:hover {{
    background: {PALETTE.surface_alt};
    border-color: {PALETTE.border_strong};
    color: {PALETTE.text};
}}
QLabel#StudioConnPill {{
    background: {PALETTE.surface};
    color: {PALETTE.muted};
    border: 1px solid {PALETTE.border};
    border-radius: 999px;
    padding: 3px 10px;
}}
QLabel#StudioConnPill[connected="true"] {{
    background: {PALETTE.success_soft};
    color: {PALETTE.success};
    border-color: {PALETTE.success_fill};
}}
QPushButton#StudioRunButton {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {PALETTE.accent}, stop:1 {PALETTE.warm});
    color: {PALETTE.on_accent};
    border: 1px solid {PALETTE.accent_strong};
    border-radius: 8px;
    font-weight: 700;
    padding: 4px 14px;
}}
QPushButton#StudioRunButton:hover {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {PALETTE.accent_strong}, stop:1 #E7CCA0);
}}
QPushButton#StudioRunButton:disabled {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.muted};
    border-color: {PALETTE.border};
}}
QPushButton#StudioAccentButton {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {PALETTE.accent_soft}, stop:1 {PALETTE.surface_alt});
    color: {PALETTE.accent_strong};
    border: 1px solid {PALETTE.accent_deep};
    border-radius: 8px;
    font-weight: 600;
    padding: 4px 10px;
}}
QPushButton#StudioAccentButton:hover {{
    background: {PALETTE.selection};
    border-color: {PALETTE.accent};
}}
QFrame#StudioTargetBar {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 10px;
}}
QLabel#StudioHintBanner {{
    background: {PALETTE.success_soft};
    color: {PALETTE.text_2};
    border: 1px solid {PALETTE.success_fill};
    border-radius: 8px;
    padding: 6px 10px;
}}
QScrollArea#TaskWorkbench QPushButton#StudioShortcutCard, QPushButton#StudioShortcutCard {{
    background: {PALETTE.surface_alt};
    border: 1px solid {PALETTE.border};
    border-radius: 9px;
    padding: 0px;
    min-height: 56px;
    text-align: left;
}}
QPushButton#StudioShortcutCard:hover {{
    background: {PALETTE.surface_hover};
    border-color: {PALETTE.accent_deep};
}}
QPushButton#StudioShortcutCard[hot="true"] {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
        stop:0 {PALETTE.accent_soft}, stop:1 {PALETTE.surface_alt});
    border-color: {PALETTE.accent_deep};
}}
QLabel#StudioShortcutTitle {{
    color: {PALETTE.text};
    font-weight: 700;
}}
QLabel#StudioShortcutSub {{
    color: {PALETTE.muted};
}}
QLabel#StudioShortcutBadge {{
    color: {PALETTE.accent};
    font-weight: 600;
}}
QLabel#StudioLogBox {{
    background: {PALETTE.bg};
    color: {PALETTE.text_2};
    border: 1px solid {PALETTE.border};
    border-radius: 8px;
    padding: 6px 8px;
}}
QFrame#StudioDoorHudCard {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.danger_fill};
    border-radius: 9px;
}}
QProgressBar#StudioDoorHpBar {{
    background: {PALETTE.bg};
    border: none;
    border-radius: 3px;
    min-height: 5px;
    max-height: 5px;
}}
QProgressBar#StudioDoorHpBar::chunk {{
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
        stop:0 {PALETTE.danger}, stop:1 {PALETTE.warning});
    border-radius: 3px;
}}
QLabel#StudioDoorBadge {{
    background: {PALETTE.success_soft};
    color: {PALETTE.success};
    border: 1px solid {PALETTE.success_fill};
    border-radius: 6px;
    padding: 2px 7px;
}}
QFrame#StudioCdPanel {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 9px;
}}
QFrame#StudioCdRow {{
    background: {PALETTE.surface_alt};
    border: 1px solid {PALETTE.divider};
    border-radius: 6px;
}}
QPushButton#StudioRedDoorButton {{
    background: {PALETTE.surface_alt};
    color: {PALETTE.text};
    border: 1px solid {PALETTE.border};
    border-radius: 7px;
}}
QPushButton#StudioRedDoorButton:checked {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
    border: 1px solid {PALETTE.danger};
    font-weight: 600;
}}
QLabel#StudioRedDoorSummary {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
    border: 1px solid {PALETTE.danger_fill};
    border-radius: 999px;
    padding: 2px 9px;
}}
QFrame#StudioRedDoorPopover {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.danger};
    border-radius: 12px;
}}
QPushButton#StudioRedDoorDelete {{
    background: {PALETTE.danger_soft};
    color: {PALETTE.danger};
    border: 1px solid {PALETTE.danger_fill};
    border-radius: 8px;
}}
QPushButton#StudioRedDoorDelete:hover {{
    background: {PALETTE.danger_fill};
}}
QFrame#StudioHubCard, QFrame#StudioParamBox, QFrame#StudioPluginCard {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 12px;
}}
QFrame#StudioParamBox {{
    background: {PALETTE.sidebar};
    border: 1px solid {PALETTE.divider};
    border-radius: 10px;
}}
QPushButton#StudioHubTile {{
    background: {PALETTE.sidebar};
    border: 1px solid {PALETTE.divider};
    border-radius: 9px;
    padding: 0px;
    min-height: 64px;
    text-align: left;
}}
QPushButton#StudioHubTile:hover {{
    background: {PALETTE.surface_hover};
    border-color: {PALETTE.accent};
}}
QScrollArea#SSJJAccountsPage {{
    background: transparent;
    border: none;
}}
QFrame#StudioAccountCard {{
    background: {PALETTE.surface};
    border: 1px solid {PALETTE.border};
    border-radius: 11px;
}}
QFrame#StudioAccountCard[active="true"] {{
    border-color: {PALETTE.accent_deep};
}}
QLabel#StudioHubBadge {{
    background: {PALETTE.accent_soft};
    color: {PALETTE.accent};
    border: 1px solid {PALETTE.accent_deep};
    border-radius: 999px;
    padding: 2px 9px;
    font-weight: 600;
}}
QPushButton#StudioFilterPill, QPushButton#StudioSegmentBtn {{
    background: {PALETTE.surface};
    color: {PALETTE.text_2};
    border: 1px solid {PALETTE.border};
    border-radius: 999px;
    padding: 4px 12px;
}}
QPushButton#StudioSegmentBtn {{
    border-radius: 7px;
    padding: 4px 6px;
}}
QPushButton#StudioFilterPill:hover, QPushButton#StudioSegmentBtn:hover {{
    background: {PALETTE.surface_hover};
    color: {PALETTE.text};
}}
QPushButton#StudioFilterPill:checked, QPushButton#StudioSegmentBtn:checked {{
    background: {PALETTE.accent_soft};
    color: {PALETTE.accent};
    border-color: {PALETTE.accent};
    font-weight: 600;
}}
"""
