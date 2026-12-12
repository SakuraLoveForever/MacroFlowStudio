"""Full-page Management Hub replacing the legacy narrow popup menu."""
from __future__ import annotations

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QButtonGroup,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .theme import PALETTE, tabler_icon
from .widgets.common import LayoutButton, migrated_button
from .widgets.numeric import numeric_field
from .widgets.search import SearchField


_MANAGEMENT_GROUPS: tuple[tuple[str, str, str, tuple[tuple[str, str, str, str], ...]], ...] = (
    (
        "assets",
        "脚本资产",
        "脚本编写、录制与复用资产",
        (
            ("library", "脚本库", "浏览并打开全部脚本", "braces"),
            ("debug", "脚本调试", "单步运行与实时诊断", "activity"),
            ("recording", "脚本录制", "键鼠与轨迹原生录制", "player-play"),
            ("editor", "简易编辑", "可视化动作流编辑", "pencil"),
            ("repository", "脚本仓库", "导入/导出原生脚本包", "folder"),
            ("modules", "动作模块", "可复用识图与连招块", "layout-grid"),
        ),
    ),
    (
        "calibration",
        "空间校准",
        "图像模板与坐标修正",
        (
            ("recognition", "图像识别修正", "框选并校准模板搜索区", "photo"),
            ("coordinates", "坐标修正", "管理与复核采集坐标", "layers-intersect"),
        ),
    ),
    (
        "records",
        "账号档案",
        "生死狙击多账号、预设与运行记录",
        (
            ("accounts", "生死狙击多账号直登", "加密保管多号与一键免密直登", "device-desktop"),
            ("presets", "预设与存档", "管理多任务配置快照", "list-details"),
            ("logs", "脚本运行记录", "查看历史执行与耗时", "history"),
        ),
    ),
    (
        "scheduling",
        "房间定时",
        "房间设置、任务房间与内置延迟启动",
        (
            ("rooms", "房间设置", "配置原生自动建房动作并加入多任务", "home"),
            ("task_rooms", "任务房间设置", "冒险模式房间与后台直连参数", "plug"),
        ),
    ),
)


class ManagementHubPage(QScrollArea):
    """Bento-grid Management Hub with category pills, search filter, and inline delay launch."""

    toolSelected = Signal(str)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("ManagementHub")
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        body = QWidget()
        body.setObjectName("PageRoot")
        self.setWidget(body)
        root = QVBoxLayout(body)
        root.setContentsMargins(18, 14, 18, 14)
        root.setSpacing(12)

        # Header + search
        header = QHBoxLayout()
        header.setSpacing(12)
        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        title_label = QLabel("管理中心")
        title_label.setObjectName("PageTitle")
        subtitle = QLabel("按场景分组的全局治理入口，点击卡片直接打开工具，顶部保留一键返回。")
        subtitle.setObjectName("Muted")
        title_col.addWidget(title_label)
        title_col.addWidget(subtitle)
        header.addLayout(title_col, 1)

        self.search_field = SearchField()
        self.search_field.setFixedWidth(260)
        self.search_field.setPlaceholderText("快速筛选管理工具…")
        self.search_field.setAccessibleName("快速筛选管理工具")
        self.search_field.textChanged.connect(self._apply_filters)
        header.addWidget(self.search_field, 0, Qt.AlignVCenter)
        root.addLayout(header)

        # Category filter capsules
        filter_row = QHBoxLayout()
        filter_row.setSpacing(8)
        self.filter_group = QButtonGroup(self)
        self.filter_group.setExclusive(True)
        self.filter_buttons: dict[str, QPushButton] = {}
        categories = (
            ("all", "全部 · 14"),
            ("assets", "脚本资产 · 6"),
            ("calibration", "空间校准 · 2"),
            ("records", "账号档案 · 3"),
            ("scheduling", "房间定时 · 3"),
        )
        for cat_key, cat_label in categories:
            btn = QPushButton(cat_label)
            btn.setObjectName("StudioFilterPill")
            btn.setCheckable(True)
            btn.setAutoDefault(False)
            btn.setCursor(Qt.PointingHandCursor)
            self.filter_group.addButton(btn)
            self.filter_buttons[cat_key] = btn
            btn.clicked.connect(lambda _checked=False, k=cat_key: self._select_category(k))
            filter_row.addWidget(btn)
        filter_row.addStretch(1)
        self._active_category = "all"
        self.filter_buttons["all"].setChecked(True)
        root.addLayout(filter_row)

        # Bento layout: row 0 = left(assets) + right(calibration over records); row 1 = bottom(scheduling)
        top_grid = QGridLayout()
        top_grid.setSpacing(12)
        top_grid.setColumnStretch(0, 1)
        top_grid.setColumnStretch(1, 1)

        self.group_cards: dict[str, QFrame] = {}
        self.tile_buttons: dict[str, QPushButton] = {}
        self._tile_meta: dict[str, tuple[str, str, str]] = {}

        assets_card = self._build_group_card(*_MANAGEMENT_GROUPS[0], columns=2)
        calibration_card = self._build_group_card(*_MANAGEMENT_GROUPS[1], columns=2)
        records_card = self._build_group_card(*_MANAGEMENT_GROUPS[2], columns=2)

        right_stack = QVBoxLayout()
        right_stack.setSpacing(12)
        right_stack.addWidget(calibration_card, 1)
        right_stack.addWidget(records_card, 1)

        top_grid.addWidget(assets_card, 0, 0)
        top_grid.addLayout(right_stack, 0, 1)
        root.addLayout(top_grid)

        sched_card = self._build_scheduling_card(*_MANAGEMENT_GROUPS[3])
        root.addWidget(sched_card)
        root.addStretch(1)

    def _build_tile(self, key: str, title: str, desc: str, icon_name: str, group_key: str) -> QPushButton:
        btn = LayoutButton(min_height=64)
        btn.setObjectName("StudioHubTile")
        btn.setCursor(Qt.PointingHandCursor)
        btn.setAccessibleName(title)
        btn.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
        row = QHBoxLayout(btn)
        row.setContentsMargins(12, 10, 12, 10)
        row.setSpacing(10)

        icon_box = QLabel()
        icon_box.setPixmap(tabler_icon(icon_name).pixmap(16, 16))
        icon_box.setFixedSize(28, 28)
        icon_box.setAlignment(Qt.AlignCenter)
        icon_box.setObjectName("StudioBrandBadge")
        icon_box.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(icon_box, 0, Qt.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(4)
        t_lbl = QLabel(title)
        t_lbl.setObjectName("CardTitle")
        t_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        t_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        d_lbl = QLabel(desc)
        d_lbl.setObjectName("Muted")
        d_lbl.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Minimum)
        d_lbl.setAttribute(Qt.WA_TransparentForMouseEvents)
        text_col.addWidget(t_lbl)
        text_col.addWidget(d_lbl)
        row.addLayout(text_col, 1)

        arrow = QLabel("›")
        arrow.setObjectName("Muted")
        arrow.setAttribute(Qt.WA_TransparentForMouseEvents)
        row.addWidget(arrow, 0, Qt.AlignVCenter)

        btn.clicked.connect(lambda _checked=False, k=key: self.toolSelected.emit(k))
        self.tile_buttons[key] = btn
        self._tile_meta[key] = (group_key, title, desc)
        return btn

    def _build_group_header(self, badge: str, title: str) -> QHBoxLayout:
        head = QHBoxLayout()
        head.setSpacing(8)
        b_lbl = QLabel(badge)
        b_lbl.setObjectName("StudioHubBadge")
        t_lbl = QLabel(title)
        t_lbl.setObjectName("CardTitle")
        head.addWidget(b_lbl)
        head.addWidget(t_lbl, 1)
        return head

    def _build_group_card(
        self,
        group_key: str,
        badge: str,
        title: str,
        items: tuple[tuple[str, str, str, str], ...],
        *,
        columns: int,
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("StudioHubCard")
        col = QVBoxLayout(card)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(10)
        col.addLayout(self._build_group_header(badge, title))
        grid = QGridLayout()
        grid.setSpacing(8)
        for idx, (key, name, desc, icon_name) in enumerate(items):
            tile = self._build_tile(key, name, desc, icon_name, group_key)
            grid.addWidget(tile, idx // columns, idx % columns)
        for c in range(columns):
            grid.setColumnStretch(c, 1)
        col.addLayout(grid)
        col.addStretch(1)
        self.group_cards[group_key] = card
        return card

    def _build_scheduling_card(
        self,
        group_key: str,
        badge: str,
        title: str,
        items: tuple[tuple[str, str, str, str], ...],
    ) -> QFrame:
        card = QFrame()
        card.setObjectName("StudioHubCard")
        col = QVBoxLayout(card)
        col.setContentsMargins(14, 12, 14, 12)
        col.setSpacing(10)
        col.addLayout(self._build_group_header(badge, title))

        row = QHBoxLayout()
        row.setSpacing(10)
        for key, name, desc, icon_name in items:
            row.addWidget(self._build_tile(key, name, desc, icon_name, group_key), 1)

        # Inline delay launch pure-numeric card
        delay_tile = QFrame()
        delay_tile.setObjectName("StudioParamBox")
        delay_col = QVBoxLayout(delay_tile)
        delay_col.setContentsMargins(12, 10, 12, 10)
        delay_col.setSpacing(6)
        delay_title = QLabel("延迟启动（当前工作流）")
        delay_title.setObjectName("CardTitle")
        self.delay_status = QLabel("等待期间可随时取消；按 F12 同样生效")
        self.delay_status.setObjectName("Muted")
        self.delay_status.setWordWrap(True)

        spin_row = QHBoxLayout()
        spin_row.setSpacing(8)
        spin_row.addWidget(QLabel("等待时长"))
        self.delay_seconds = QSpinBox()
        self.delay_seconds.setRange(1, 86400)
        self.delay_seconds.setValue(30)
        self.delay_seconds.setAccessibleName("延迟启动等待秒数")
        spin_row.addWidget(numeric_field(self.delay_seconds, "秒"))
        spin_row.addStretch(1)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self.schedule_button = migrated_button("开始等待", primary=True)
        self.schedule_button.setAccessibleName("开始等待启动当前工作流")
        self.cancel_schedule_button = migrated_button("取消等待")
        self.cancel_schedule_button.setAccessibleName("取消等待启动")
        btn_row.addWidget(self.schedule_button)
        btn_row.addWidget(self.cancel_schedule_button)
        btn_row.addStretch(1)

        delay_col.addWidget(delay_title)
        delay_col.addLayout(spin_row)
        delay_col.addLayout(btn_row)
        delay_col.addWidget(self.delay_status)
        self.delay_card = delay_tile
        row.addWidget(delay_tile, 1)

        col.addLayout(row)
        self.group_cards[group_key] = card
        return card

    def _select_category(self, category: str) -> None:
        self._active_category = category
        self._apply_filters()

    def _apply_filters(self, *_args) -> None:
        query = self.search_field.text().strip().casefold()
        active = self._active_category
        visible_in_group: dict[str, int] = {k: 0 for k in self.group_cards}
        for key, btn in self.tile_buttons.items():
            group_key, name, desc = self._tile_meta[key]
            matches_cat = active in ("all", group_key)
            matches_query = (not query) or (query in name.casefold() or query in desc.casefold())
            visible = matches_cat and matches_query
            btn.setVisible(visible)
            if visible:
                visible_in_group[group_key] += 1
        delay_match = (active in ("all", "scheduling")) and (not query or "延迟" in query or "定时" in query)
        self.delay_card.setVisible(delay_match)
        if delay_match:
            visible_in_group["scheduling"] += 1
        for gkey, card in self.group_cards.items():
            card.setVisible(visible_in_group[gkey] > 0)
