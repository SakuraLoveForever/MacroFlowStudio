"""Advanced settings fields for the Adventure window."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QCheckBox, QComboBox, QGridLayout, QLabel, QSpinBox, QVBoxLayout, QWidget

from macroflow.execution.adventure_rooms import MAX_VIP_LEVEL
from .widgets.common import muted


def adventure_number(minimum, maximum, value):
    spin = QSpinBox()
    spin.setRange(minimum, maximum)
    spin.setValue(value)
    spin.setAlignment(Qt.AlignRight)
    spin.setFixedHeight(32)
    spin.setProperty('_layout_managed', True)
    return spin


class AdventureRoomRules(QWidget):
    """Room stay and teammate thresholds kept together in Advanced."""

    def __init__(self, config, parent=None):
        super().__init__(parent)
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(7)
        layout.setColumnStretch(0, 1)
        try:
            minutes = int(float(config.get('stay_minutes', 7)))
        except (TypeError, ValueError, OverflowError):
            minutes = 7
        try:
            level = int(config.get('min_peer_level', 60))
        except (TypeError, ValueError, OverflowError):
            level = 60

        self.stay_minutes_spin = adventure_number(1, 10080, minutes)
        self.stay_minutes_spin.setAccessibleDescription('单位：分钟')
        stay_label = QLabel('房间最长停留')
        stay_label.setBuddy(self.stay_minutes_spin)
        layout.addWidget(stay_label, 0, 0)
        layout.addWidget(self.stay_minutes_spin, 0, 1)
        layout.addWidget(muted('分钟'), 0, 2)

        self.peer_level_enabled = QCheckBox('队友最高等级至少')
        self.peer_level_enabled.setChecked(config.get('peer_level_enabled', True) is True)
        self.peer_level_spin = adventure_number(1, 10000, level)
        self.peer_level_spin.setAccessibleName('队友最高等级至少')
        self.peer_level_spin.setAccessibleDescription('单位：级')
        self.peer_level_spin.setEnabled(self.peer_level_enabled.isChecked())
        self.peer_level_enabled.toggled.connect(self.peer_level_spin.setEnabled)
        layout.addWidget(self.peer_level_enabled, 1, 0)
        layout.addWidget(self.peer_level_spin, 1, 1)
        layout.addWidget(muted('级'), 1, 2)

        self.peer_vip_enabled = QCheckBox('队友最高 VIP 至少')
        self.peer_vip_enabled.setToolTip('仅统计其他玩家，不计自己')
        self.peer_vip_enabled.setChecked(config.get('peer_vip_enabled', True) is True)
        self.peer_vip_spin = adventure_number(7, MAX_VIP_LEVEL, int(config.get('min_peer_vip', 7)))
        self.peer_vip_spin.setAccessibleName('队友最高 VIP 至少')
        self.peer_vip_spin.setEnabled(self.peer_vip_enabled.isChecked())
        self.peer_vip_enabled.toggled.connect(self.peer_vip_spin.setEnabled)
        layout.addWidget(self.peer_vip_enabled, 2, 0)
        layout.addWidget(self.peer_vip_spin, 2, 1)

    def config(self):
        return {
            'stay_minutes': self.stay_minutes_spin.value(),
            'min_peer_level': self.peer_level_spin.value(),
            'peer_level_enabled': self.peer_level_enabled.isChecked(),
            'peer_vip_enabled': self.peer_vip_enabled.isChecked(),
            'min_peer_vip': self.peer_vip_spin.value(),
        }


class AdventureDesktopFields(QWidget):
    def __init__(self, config=None, parent=None):
        super().__init__(parent)
        config = config or {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        row = QGridLayout()
        row.setColumnStretch(0, 1)
        row.setHorizontalSpacing(8)
        self.mode_combo = QComboBox()
        self.mode_combo.addItem('原生桌面', False)
        self.mode_combo.addItem('私有桌面', True)
        self.mode_combo.setFixedWidth(150)
        self.mode_combo.setProperty('_fixed_content_width', True)
        self.mode_combo.setToolTip('下次启动生效')
        label = QLabel('桌面模式')
        label.setBuddy(self.mode_combo)
        row.addWidget(label, 0, 0)
        row.addWidget(self.mode_combo, 0, 1)
        layout.addLayout(row)

        self.hide_after_battle = QCheckBox('进房与战斗加载时最小化')
        self.hide_after_battle.setToolTip('加入房间及战斗加载时自动隐藏游戏窗口（最小化）')
        self.hide_after_battle.setChecked(config.get('hide_after_battle') is True)
        layout.addWidget(self.hide_after_battle)
        self.private_hint = muted('Unity 战斗端在私有桌面运行，大厅留在当前桌面。')
        layout.addWidget(self.private_hint)

        self.mode_combo.setCurrentIndex(1 if config.get('private_desktop') is True else 0)
        self.mode_combo.currentIndexChanged.connect(self._sync_mode)
        self._sync_mode()

    def _sync_mode(self):
        private = self.mode_combo.currentData() is True
        self.hide_after_battle.setVisible(not private)
        self.private_hint.setVisible(private)

    def config(self):
        return {'private_desktop': self.mode_combo.currentData() is True,
                'hide_after_battle': self.hide_after_battle.isChecked()}
