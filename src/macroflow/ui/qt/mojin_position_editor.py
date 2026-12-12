"""Edit a navigation target and optionally pick minimap nodes for a walking network."""
from math import dist
from threading import Event, Thread

from PySide6.QtCore import QSignalBlocker, Qt, Signal, Slot
from PySide6.QtGui import QImage
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDoubleSpinBox, QFrame, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QSizePolicy, QVBoxLayout, QWidget,
)

from macroflow.execution.ssjj_handpicked_network import (
    MAX_NETWORK_NODES, build_handpicked_network, normalize_network_nodes,
)
from macroflow.execution.ssjj_navigation import (
    NAVIGATION_AIM_TARGETS, NAVIGATION_ALGORITHMS, NAVIGATION_CORRIDOR_TOLERANCE,
    NAVIGATION_ENGAGE_DISTANCE, rounded_point,
)
from macroflow.execution.ssjj_navigation_categories import (
    navigation_map_categories, navigation_map_groups, navigation_maps_for_category,
)
from macroflow.execution.ssjj_navigation_maps import NAVIGATION_MAPS, load_navigation_minimap, resolve_navigation_surface
from macroflow.execution.ssjj_navigation_planner import load_navigation_graph, navigation_query
from macroflow.execution.ssjj_navigation_slots import (
    ROUTE_SLOT_1, ROUTE_SLOT_2, ROUTE_SLOTS, ROUTE_SLOT_LABELS, load_route_slot, save_route_slot,
)
from macroflow.execution.ssjj_node_route import NodeRoute, directed_node_edges, validate_node_edges
from macroflow.execution.ssjj_red_door import normalize_red_doors
from macroflow.services.actions import validate_action

from .controls import COMBO_CLOSED_TEXT_ROLE, _fit_combo_popup, compact_combo
from .navigation_action_map import NavigationActionMapView
from .navigation_route_editing import delete_route_node, insert_route_node
from .theme import PALETTE
from .widgets import NoticeBanner, standard_button
from .widgets.numeric import numeric_field


_MAP_TERMINAL_HINT = "右键节点设终点，再次右键取消；开启「标注红门」点击地图标记红门"
_MAP_RED_DOOR_HINT = "单击小地图任意位置标注红门；点击已有红门菱形设置无怪后打门延迟"
_MAP_EDIT_HINT = "点节点选中删除；邻近路线插点；端点外延长；拖动节点调整位置"
_MAP_NODE_DRAG_HINT = "松开后检查楼层"
_MAP_PICK_START_HINT = "单击地图设起点"
_MAP_PREVIEW_HINT = "紫色：测试路径  青色：已有路网"
_CHECKED_STYLE = (f"QPushButton:checked {{ background: {PALETTE.accent_soft}; "
                  f"border-color: {PALETTE.accent}; color: {PALETTE.accent}; }}")


class MojinPositionEditor(QWidget):
    validChanged = Signal(bool)
    surfaceResolved = Signal(int, object, str)
    mapImageResolved = Signal(int, object, str)
    sourceGraphResolved = Signal(int, object)
    networkResolved = Signal(object, object, str)
    planResolved = Signal(object)

    def __init__(self, action):
        super().__init__()
        body = QVBoxLayout(self)
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(6)
        panels = QHBoxLayout()
        panels.setSpacing(16)
        body.addLayout(panels, 1)

        controls = QWidget()
        controls.setFixedWidth(364)
        self._controls = QVBoxLayout(controls)
        self._controls.setContentsMargins(0, 0, 0, 0)
        self._controls.setSpacing(4)
        panels.addWidget(controls)
        self.map_category_field = QComboBox()
        self.map_category_field.setProperty("_layout_managed", True)
        self.map_category_field.setAccessibleName("地图分类")
        self.map_group_field = QComboBox()
        self.map_group_field.setAccessibleName("模式 / 章节")
        self.map_subgroup_field = QComboBox()
        self.map_subgroup_field.setAccessibleName("子模式")
        for category, label in navigation_map_categories():
            self.map_category_field.addItem(label, category)
            if category is None:
                self.map_category_field.setItemData(self.map_category_field.count() - 1, "全部", COMBO_CLOSED_TEXT_ROLE)
        self.map_field = QComboBox()
        self.map_field.setAccessibleName("地图")
        # Choices are replaced in batches; fit the popup only after the batch is complete.
        self.map_field.setProperty("_popup_width_managed", True)
        saved_map = next((map_id for map_id, _ in NAVIGATION_MAPS if map_id == action.get("map_id")), None)
        self._map_id = saved_map if saved_map is not None else (NAVIGATION_MAPS[0][0] if NAVIGATION_MAPS else None)
        slot = action.get("route_slot", ROUTE_SLOT_1)
        self._route_slot = slot if type(slot) is int and slot in ROUTE_SLOTS else ROUTE_SLOT_1
        self._selected_node = None
        self._slot_drafts = self._read_route_drafts(action.get("route_drafts"))
        self._network_dirty = False
        self._network_nodes = self._saved_edges = None
        self._source_graph = self._terminal = None
        self._network_key = self._network_cancel = self._network_result = None
        self._undo_points = None
        for field in (self.map_category_field, self.map_group_field, self.map_subgroup_field, self.map_field):
            field.setProperty("_layout_managed", True)
            field.currentTextChanged.connect(field.setToolTip)
            field.setToolTip(field.currentText())
            compact_combo(field)
        self.algorithm_field = QComboBox()
        self.algorithm_field.setProperty("_layout_managed", True)
        self.algorithm_field.setFixedWidth(364)
        for algorithm, label in NAVIGATION_ALGORITHMS:
            self.algorithm_field.addItem(label, algorithm)
        self.algorithm_field.setCurrentIndex(max(0, self.algorithm_field.findData(action.get("algorithm", "dijkstra"))))
        selectors = QHBoxLayout()
        selectors.setContentsMargins(0, 0, 0, 0)
        selectors.setSpacing(8)
        self._map_selector_columns = []
        for title, field in (("大类", self.map_category_field), ("模式 / 章节", self.map_group_field),
                             ("子模式", self.map_subgroup_field), ("地图", self.map_field)):
            container = QWidget()
            column = QVBoxLayout(container)
            column.setContentsMargins(0, 0, 0, 0)
            column.setSpacing(6)
            label = QLabel(title)
            label.setBuddy(field)
            column.addWidget(label)
            column.addWidget(field)
            selectors.addWidget(container)
            self._map_selector_columns.append(container)
        self._controls.addLayout(selectors)
        self._add_field("算法", self.algorithm_field)

        coordinates = QWidget()
        row = QHBoxLayout(coordinates)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.axes = []
        saved_route = action if saved_map is not None else {}
        self._red_doors: list[dict] = []
        self._door_popover = None
        self._network_nodes, self._saved_edges, slot_error = self._read_network(saved_route)
        goal = saved_route.get("node_target")
        self._saved_source_target = None
        if type(goal) is int:
            if self._using_source_graph():
                self._terminal = goal
            elif self._network_nodes and 0 <= goal < len(self._network_nodes):
                self._terminal = self._network_nodes[goal]
        elif (self._using_source_graph() and saved_route.get('target')
              and not (saved_route.get("waypoints") or saved_route.get("custom_route"))):
            self._saved_source_target = saved_map, saved_route["target"]
        for axis in "XYZ":
            edit = QLineEdit()
            edit.setReadOnly(True)
            edit.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
            edit.setPlaceholderText("—")
            edit.setAccessibleName(f"末点坐标 {axis}")
            label = QLabel(axis)
            label.setObjectName("Muted")
            label.setBuddy(edit)
            column = QVBoxLayout()
            column.setSpacing(2)
            column.addWidget(label)
            column.addWidget(edit)
            row.addLayout(column, 1)
            self.axes.append(edit)
        self._add_field("末点坐标", coordinates, buddy=self.axes[0])

        terminal_hint = QLabel("终点选填：未选时按节点顺序行走，走完结束")
        terminal_hint.setObjectName("Muted")
        terminal_hint.setFixedHeight(22)
        self._controls.addWidget(terminal_hint)

        self.engage_distance = QLineEdit(str(action.get("engage_distance", NAVIGATION_ENGAGE_DISTANCE)).removesuffix(".0"))
        self.corridor_tolerance = QLineEdit(
            str(action.get("corridor_tolerance", NAVIGATION_CORRIDOR_TOLERANCE)).removesuffix(".0"))
        distances = QHBoxLayout()
        distances.setSpacing(8)
        correction = QHBoxLayout()
        correction.setSpacing(8)
        for title, field in (("接战距离", self.engage_distance),
                             ("横向纠偏范围", self.corridor_tolerance)):
            label = QLabel(title)
            label.setBuddy(field)
            field.setAccessibleName(title)
            field.setProperty("_layout_managed", True)
            field.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            unit = QLabel("单位")
            unit.setObjectName("Muted")
            field_row = QHBoxLayout()
            field_row.setContentsMargins(0, 0, 0, 0)
            field_row.setSpacing(6)
            field_row.addWidget(field, 1)
            field_row.addWidget(unit)
            column = QVBoxLayout()
            column.setSpacing(6)
            column.addWidget(label)
            column.addLayout(field_row)
            (distances if field is self.engage_distance else correction).addLayout(column, 1)
        self._controls.addLayout(distances)
        combat_hint = self.combat_hint = QLabel("活怪进入此距离，立即停步并自瞄，不必走到节点。")
        combat_hint.setObjectName("Muted")
        combat_hint.setWordWrap(True)
        self._controls.addWidget(combat_hint)
        self.target_point = QComboBox()
        self.target_point.setProperty("_layout_managed", True)
        for point, label in NAVIGATION_AIM_TARGETS:
            self.target_point.addItem(label, point)
        self.target_point.setCurrentIndex(self.target_point.findData(action.get("target_point", "feet")))
        target_column = QVBoxLayout()
        target_column.setSpacing(6)
        target_label = QLabel("途中瞄准")
        target_label.setBuddy(self.target_point)
        target_column.addWidget(target_label)
        target_column.addWidget(self.target_point)
        correction.addLayout(target_column, 1)
        self._controls.addLayout(correction)

        self.red_door_delay_field = QLineEdit(
            str(action.get("red_door_no_mob_delay_seconds", 3.0)).removesuffix(".0")
        )
        self.red_door_delay_field.setAccessibleName("无怪后打红门延迟")
        self.red_door_delay_field.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        delay_row = QWidget()
        delay_row_layout = QHBoxLayout(delay_row)
        delay_row_layout.setContentsMargins(0, 0, 0, 0)
        delay_row_layout.setSpacing(6)
        delay_unit = QLabel("秒")
        delay_unit.setObjectName("Muted")
        delay_row_layout.addWidget(self.red_door_delay_field, 1)
        delay_row_layout.addWidget(delay_unit)
        self._add_field("无怪后打红门延迟", delay_row, buddy=self.red_door_delay_field)

        self.map_view = NavigationActionMapView()
        self.map_view.setAccessibleName("导航途经点小地图")
        self.map_view.pointClicked.connect(self._click_map)
        self.map_view.terminalClicked.connect(self._pick_terminal)
        self.map_view.nodeSelected.connect(self._select_network_node)
        self.map_view.redDoorClicked.connect(self._open_red_door_popover)
        self.map_view.redDoorPointClicked.connect(self._click_red_door_map)
        self.map_view.segmentClicked.connect(self._click_segment)
        self.map_view.nodeDropped.connect(self._move_map_node)
        self.map_view.nodeDraggingChanged.connect(self._node_dragging_changed)
        map_layout = QVBoxLayout()
        map_layout.setSpacing(6)
        map_header = QHBoxLayout()
        map_header.setSpacing(7)
        map_header.addWidget(QLabel("小地图"))
        self.point_count = QLabel()
        self.point_count.setObjectName("Muted")
        map_header.addWidget(self.point_count)
        map_header.addStretch(1)
        self.delete_button = standard_button("删除选中点", self._delete_selected_point)
        self.delete_button.setFixedSize(87, 26)
        self.clear_button = standard_button("清空", self._clear_points)
        self.clear_button.setFixedSize(62, 26)
        self.undo_button = standard_button("撤销", self._undo_network_edit)
        self.undo_button.setFixedSize(62, 26)
        map_header.addWidget(self.delete_button)
        map_header.addWidget(self.clear_button)
        map_header.addWidget(self.undo_button)
        map_layout.addLayout(map_header)
        slot_row = QHBoxLayout()
        slot_row.setSpacing(6)
        self.route_slots = QButtonGroup(self)
        for slot in ROUTE_SLOTS:
            button = standard_button(ROUTE_SLOT_LABELS[slot])
            button.setFixedSize(88, 27)
            button.setAutoDefault(False)
            button.setCheckable(True)
            button.setStyleSheet(_CHECKED_STYLE)
            self.route_slots.addButton(button, slot)
            slot_row.addWidget(button)
        self.route_slots.button(self._route_slot).setChecked(True)
        self.route_slots.idClicked.connect(self._switch_route_slot)
        slot_row.addStretch(1)
        map_layout.addLayout(slot_row)
        map_layout.addWidget(self.map_view, 1)
        map_tools = QHBoxLayout()
        map_tools.setSpacing(6)
        self.edit_button = standard_button("开启编辑模式")
        self.edit_button.setFixedSize(102, 26)
        self.edit_button.setAutoDefault(False)
        self.edit_button.setCheckable(True)
        self.edit_button.setEnabled(False)
        self.edit_button.setStyleSheet(_CHECKED_STYLE)
        self.edit_button.toggled.connect(self._edit_mode_changed)
        map_tools.addWidget(self.edit_button)
        self.start_button = standard_button("选择起点", self._start_button_clicked)
        self.start_button.setFixedSize(90, 26)
        self.start_button.setAutoDefault(False)
        self.start_button.setCheckable(True)
        self.start_button.setStyleSheet(_CHECKED_STYLE)
        map_tools.addWidget(self.start_button)
        self.circle_button = standard_button("接战圈")
        self.circle_button.setFixedSize(68, 26)
        self.circle_button.setAutoDefault(False)
        self.circle_button.setCheckable(True)
        self.circle_button.setStyleSheet(_CHECKED_STYLE)
        self.circle_button.toggled.connect(self._refresh_target)
        map_tools.addWidget(self.circle_button)
        self.red_door_button = standard_button("◆ 标注红门")
        self.red_door_button.setObjectName("StudioRedDoorButton")
        self.red_door_button.setFixedSize(92, 26)
        self.red_door_button.setAutoDefault(False)
        self.red_door_button.setCheckable(True)
        self.red_door_button.toggled.connect(self._red_door_mode_changed)
        map_tools.addWidget(self.red_door_button)
        self.red_door_summary = QLabel("红门 0 处")
        self.red_door_summary.setObjectName("StudioRedDoorSummary")
        map_tools.addWidget(self.red_door_summary)
        map_tools.addStretch(1)
        self.map_hint = QLabel(_MAP_TERMINAL_HINT)
        self.map_hint.setWordWrap(True)
        self.map_hint.setObjectName("Muted")
        map_layout.addLayout(map_tools)
        map_layout.addWidget(self.map_hint)
        panels.addLayout(map_layout, 1)

        self.banner = NoticeBanner()
        body.addWidget(self.banner)
        self._revision = 0
        self._map_revision = 0
        self._map_loading = False
        self._source_graph_loading = False
        self._source_graph_revision = None
        self._preview_config = self._preview_attempted = self._preview_cancel = self._preview_start = None
        self._selecting_start = False
        self._pending_lookup = self._lookup_node = self._lookup_segment = self._lookup_red_door_xy = None
        self._lookup_preview_start = self._lookup_red_door = False
        self._looking_up = False
        self._closed = False
        self.map_category_field.currentIndexChanged.connect(self._map_category_changed)
        self.map_group_field.currentIndexChanged.connect(self._map_group_changed)
        self.map_subgroup_field.currentIndexChanged.connect(self._map_subgroup_changed)
        self.map_field.currentIndexChanged.connect(self._map_changed)
        self._map_category_changed(0)
        self.engage_distance.textChanged.connect(self._refresh_target)
        self.corridor_tolerance.textChanged.connect(self._settings_changed)
        self.red_door_delay_field.textChanged.connect(self._settings_changed)
        self.target_point.currentIndexChanged.connect(self._settings_changed)
        self.algorithm_field.currentIndexChanged.connect(self._refresh_target)
        self.surfaceResolved.connect(self._surface_resolved, Qt.QueuedConnection)
        self.mapImageResolved.connect(self._map_image_resolved, Qt.QueuedConnection)
        self.sourceGraphResolved.connect(self._source_graph_resolved, Qt.QueuedConnection)
        self.networkResolved.connect(self._network_resolved, Qt.QueuedConnection)
        self.planResolved.connect(self._plan_resolved, Qt.QueuedConnection)
        self._load_map()
        if slot_error:
            self.banner.show_message(slot_error, "warning")

    def _add_field(self, title, widget, *, buddy=None):
        label = QLabel(title)
        label.setBuddy(widget if buddy is None else buddy)
        self._controls.addWidget(label)
        self._controls.addWidget(widget)

    def set_delay_field(self, field):
        field.setProperty("_layout_managed", True)
        field.setAlignment(Qt.AlignLeft)
        field.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self._add_field("额外延迟（ms）", field)
        self._controls.addStretch(1)

    def align_inputs(self, delay_field):
        # The common dialog preparation changes the minimum field height.
        for field in (self.map_category_field, self.map_group_field, self.map_subgroup_field,
                      self.map_field, self.algorithm_field, *self.axes, self.engage_distance,
                      self.corridor_tolerance, self.target_point, self.red_door_delay_field, delay_field):
            field.setFixedHeight(29)

    def _terminal_point(self):
        if self._using_source_graph():
            if self._source_graph is not None and self._terminal in self._source_graph[0]:
                return rounded_point(self._source_graph[0][self._terminal])
        elif self._terminal in self._editable_nodes():
            return self._terminal
        return None

    def value(self):
        distances = {}
        for name, field in (("engage_distance", self.engage_distance),
                            ("corridor_tolerance", self.corridor_tolerance),
                            ("red_door_no_mob_delay_seconds", getattr(self, "red_door_delay_field", None))):
            if field is None:
                continue
            try:
                distances[name] = float(field.text())
            except ValueError:
                distances[name] = None
        target = self._terminal_point()
        goal = None
        nodes, edges = (), ()
        if self._using_source_graph():
            goal = self._terminal if target is not None else None
        elif self._network_result is not None:
            nodes, edges = self._network_result
            goal = nodes.index(target) if target is not None else None
        elif self._network_nodes:
            nodes = self._network_nodes
        return {"map_id": self._map_id, "target": list(target or ()), "node_target": goal,
                "route_slot": self._route_slot, "network_nodes": [list(point) for point in nodes],
                "network_edges": [dict(edge) if isinstance(edge, dict) else list(edge) for edge in edges],
                "red_doors": [dict(door) for door in getattr(self, "_red_doors", ())],
                "algorithm": self.algorithm_field.currentData(),
                "target_point": self.target_point.currentData(),
                **distances}

    def _network_ready(self):
        return (bool(self._source_graph and self._source_graph[0]) if self._using_source_graph()
                else bool(self._network_result and self._network_result[0]))

    def _using_source_graph(self):
        return self._route_slot == ROUTE_SLOT_1 and self._network_nodes is None

    def valid(self):
        return self._network_ready() and not validate_action({"type": "ssjj_mojin_navigate", **self.value()})

    def _validate(self):
        if self._pending_lookup is not None:
            self._pending_lookup = self._lookup_node = self._lookup_segment = None
            self.map_view.clear_node_move()
        self._refresh_target()

    def _restore_source_terminal(self):
        saved = self._saved_source_target
        if (saved is None or not self._using_source_graph()
                or self._source_graph is None or saved[0] != self._map_id):
            return
        self._saved_source_target = None
        if self._terminal is not None:
            return
        try:
            target = rounded_point(saved[1])
        except (TypeError, ValueError, OverflowError):
            return
        matches = [node for node, point in self._source_graph[0].items() if rounded_point(point) == target]
        if len(matches) == 1:
            self._terminal = matches[0]

    def _refresh_target(self, *_args):
        self._refresh_source_graph()
        self._restore_source_terminal()
        self._refresh_network()
        target = self._terminal_point()
        chart = self.map_view.chart
        for index, edit in enumerate(self.axes):
            edit.setText(f"{target[index]:.2f}" if target is not None else "")
        with QSignalBlocker(self.circle_button):
            self.circle_button.setEnabled(not self._closed and chart is not None)
            if self._closed or chart is None:
                self.circle_button.setChecked(False)
        self.start_button.setEnabled(not self._closed and chart is not None)
        count = (len(self._source_graph[0]) if self._source_graph else 0) if self._using_source_graph() else len(self._editable_nodes())
        self.point_count.setText("查楼层…" if self._pending_lookup is not None else f"{count} 个节点")
        try:
            radius = float(self.engage_distance.text()) if self.circle_button.isChecked() else None
        except ValueError:
            radius = None
        preview_target = target
        if preview_target is None and self.circle_button.isChecked():
            preview_target = self._preview_start
        self.map_view.set_route_preview(preview_target if chart is not None and not self._closed else None,
                                        engage_distance=radius)
        self.map_view.set_red_doors(self._red_doors if chart is not None and not self._closed else ())
        if hasattr(self, "red_door_summary"):
            self.red_door_summary.setText(f"红门 {len(self._red_doors)} 处")
        self.combat_hint.setText("活怪进入此距离，立即停步并自瞄，不必走到节点。")
        self._refresh_edit_controls()
        self._refresh_plan_preview()
        self._settings_changed()

    def _editable_nodes(self):
        if self._network_nodes is not None:
            return self._network_nodes
        if not self._using_source_graph() and self._network_result is not None:
            return self._network_result[0]
        if self._using_source_graph() and self._source_graph:
            return tuple(rounded_point(point) for point in self._source_graph[0].values())
        return ()

    def _editing_network(self):
        return not self.preview_active() and self.edit_button.isEnabled() and self.edit_button.isChecked()

    def preview_active(self):
        return self._selecting_start or self._preview_start is not None

    def can_save(self, *, require_route=True):
        return (not self._closed and not self.preview_active() and not self.map_view.dragging_node
                and self._pending_lookup is None and (not require_route or self.valid()))

    def _refresh_edit_controls(self):
        default_loading = (self._route_slot == ROUTE_SLOT_1 and self._network_nodes is None
                           and self._source_graph is None)
        self.edit_button.setEnabled(not self._closed
                                    and self.map_view.chart is not None and not default_loading and not self.preview_active())
        editing = self._editing_network()
        can_remove = editing and bool(self._editable_nodes())
        self.delete_button.setEnabled(editing and self._selected_node in self._editable_nodes())
        self.clear_button.setEnabled(can_remove)
        self.undo_button.setEnabled(editing and self._undo_points is not None)

    def _settings_changed(self, *_args):
        self.validChanged.emit(self.can_save())

    def _refresh_source_graph(self):
        visible = not self._closed and self._using_source_graph()
        self.map_view.set_source_visible(visible)
        if (self._closed or self.map_view.chart is None or self._source_graph_loading
                or self._source_graph_revision == self._map_revision):
            return

        self._source_graph_loading = True
        revision = self._source_graph_revision = self._map_revision
        map_id, resolved = self._map_id, self.sourceGraphResolved

        def load():
            try:
                graph = load_navigation_graph(map_id)
            except (OSError, RuntimeError, ValueError):
                graph = None
            try:
                resolved.emit(revision, graph)
            except RuntimeError:
                pass  # The editor was destroyed during the offline read.

        Thread(target=load, name="ssjj-navigation-source-graph", daemon=True).start()

    @Slot(int, object)
    def _source_graph_resolved(self, revision, graph):
        self._source_graph_loading = False
        if self._closed:
            return
        if revision != self._map_revision:
            self._refresh_source_graph()
            return
        self._source_graph = graph
        self.map_view.set_source_graph(graph)
        if graph is None and self._using_source_graph():
            self._network_nodes, self._saved_edges = (), ()
        self._refresh_target()

    def _refresh_network(self):
        chart = self.map_view.chart
        enabled = not self._closed and chart is not None and bool(self._network_nodes)
        key = (self._map_revision, self._map_id, self._route_slot, self._network_nodes, self._saved_edges) if enabled else None
        if key != self._network_key:
            self._network_key, self._network_result = key, None
            if self._network_cancel is not None:
                self._network_cancel.set()
            if enabled and self._saved_edges is not None:
                self._show_network((self._network_nodes, self._saved_edges), "")
            else:
                self.map_view.set_network((self._network_nodes or ()) if enabled else (), ())
                if chart is not None:
                    self.map_view.setToolTip("")
        if key is None or self._network_cancel is not None or self._network_result is not None:
            return
        _, map_id, _, nodes, _ = key
        cancel = self._network_cancel = Event()
        resolved = self.networkResolved

        def checkpoint():
            if cancel.is_set():
                raise InterruptedError

        def run():
            error = ""
            try:
                sorted_nodes, links = build_handpicked_network(map_id, nodes, checkpoint)
                indexes = {point: i for i, point in enumerate(nodes)}
                result = nodes, tuple((indexes[sorted_nodes[link.source]], indexes[sorted_nodes[link.target]])
                                      for link in links)
            except (OSError, RuntimeError, ValueError) as exc:
                result, error = (nodes or (), ()), str(exc)
            try:
                resolved.emit(key, result, error)
            except RuntimeError:
                pass

        Thread(target=run, name="ssjj-navigation-network", daemon=True).start()

    @Slot(object, object, str)
    def _network_resolved(self, key, result, error):
        cancelled, self._network_cancel = self._network_cancel.is_set(), None
        if self._closed:
            return
        if not cancelled and key == self._network_key:
            self._show_network(result, error)
        self._refresh_target()

    def _show_network(self, result, error):
        self._network_result = result
        nodes, links = result
        directions = set(directed_node_edges(links))
        segments = ((nodes[a], nodes[b]) for a, b in sorted(directions))
        one_way = ((nodes[a], nodes[b]) for a, b in sorted(directions) if (b, a) not in directions)
        self.map_view.set_network(nodes, segments, one_way=one_way)
        if not error and len(nodes) >= 2 and not links:
            error = "所选节点之间没有可走连线。"
        self.map_view.setToolTip(error)

    def _refresh_plan_preview(self):
        origin, target = self._preview_start, self._terminal_point()
        algorithm = self.algorithm_field.currentData()
        config = None
        if (not self._closed and self.map_view.chart is not None and origin is not None
                and self._network_ready() and algorithm is not None):
            config = self._map_revision, self._route_slot, origin, self._terminal, self._network_result, algorithm
        if config != self._preview_config:
            self._preview_config, self._preview_attempted = config, None
            if self._preview_cancel is not None:
                self._preview_cancel.set()
            self.map_view.set_planned_route(())
        if config is None or self._preview_cancel is not None or config == self._preview_attempted:
            return

        self._preview_attempted = config
        cancel = self._preview_cancel = Event()
        map_id = self._map_id
        action = self.value()
        use_source, source_graph = self._using_source_graph(), self._source_graph
        resolved = self.planResolved

        def checkpoint():
            if cancel.is_set():
                raise InterruptedError

        def plan():
            try:
                with navigation_query(map_id, checkpoint) as query:
                    route = (NodeRoute.source(source_graph, action['node_target'], algorithm=algorithm) if use_source else
                             NodeRoute.from_action(action, use_source=False))
                    if target is not None:
                        points = route.plan(map_id, origin, target, query)
                    else:
                        points = [origin]
                        for node in route.ordered_points(origin, map_id=map_id, query=query):
                            checkpoint()
                            points.extend(route.plan(map_id, points[-1], node, query)[1:])
            except (OSError, RuntimeError, ValueError):
                points = ()
            try:
                resolved.emit(points)
            except RuntimeError:
                pass

        Thread(target=plan, name="ssjj-navigation-preview", daemon=True).start()

    @Slot(object)
    def _plan_resolved(self, points):
        cancel, self._preview_cancel = self._preview_cancel, None
        if not self._closed and not cancel.is_set():
            self.map_view.set_planned_route(points)
            self.map_view.setToolTip("" if points else "起点无法沿已有连线到达所选终点。")
            self.map_hint.setText(_MAP_PREVIEW_HINT if points else '测试规划失败，请检查起点与节点动作。')
        self._refresh_plan_preview()

    def _edit_mode_changed(self, enabled):
        if self.preview_active():
            self.edit_button.setChecked(False)
            self.map_view.set_inserting_points(False)
            self._refresh_edit_controls()
            return
        if enabled and self._using_source_graph() and self._source_graph:
            raw, edges = self._source_graph
            indexes = {node: index for index, node in enumerate(raw)}
            self._network_nodes = tuple(rounded_point(point) for point in raw.values())
            self._saved_edges = tuple(dict(edge, a=indexes[edge['a']], b=indexes[edge['b']]) for edge in edges)
            self._terminal = self._network_nodes[indexes[self._terminal]] if self._terminal in indexes else None
            self._refresh_target()
        editing = enabled and self._editing_network()
        self.edit_button.setText("退出编辑模式" if editing else "开启编辑模式")
        self.map_view.set_inserting_points(editing)
        self.map_hint.setText(_MAP_EDIT_HINT if editing else _MAP_TERMINAL_HINT)
        if not editing and self._pending_lookup is not None and not self._lookup_preview_start:
            self._validate()
        else:
            self._refresh_edit_controls()

    def _set_selecting_start(self, selecting):
        self._selecting_start = selecting
        with QSignalBlocker(self.start_button):
            self.start_button.setChecked(selecting)
        self.start_button.setText("取消选起点" if selecting else
                                  "结束预览" if self._preview_start is not None else "选择起点")
        self.map_view.set_picking_start(selecting)
        self.map_hint.setText('单击地图设置测试起点；预览期间不能保存。' if selecting else
                              _MAP_PREVIEW_HINT if self.preview_active() else _MAP_TERMINAL_HINT)
        self.map_hint.setStyleSheet('color: #C084FC;' if self.preview_active() else '')

    def _start_button_clicked(self):
        if self._selecting_start or self._preview_start is not None:
            self._preview_start = None
            self._set_selecting_start(False)
        else:
            self.edit_button.setChecked(False)
            self._set_selecting_start(True)
        self._validate()

    def _red_door_mode_changed(self, enabled: bool):
        if enabled:
            self.edit_button.setChecked(False)
            self._set_selecting_start(False)
        self.map_view.set_red_door_mode(enabled)
        self.map_hint.setText(_MAP_RED_DOOR_HINT if enabled else _MAP_TERMINAL_HINT)

    def _add_free_red_door(self, point):
        pt = rounded_point(point)
        for door in self._red_doors:
            pos = tuple(round(float(v), 2) for v in door.get("position", ()))
            if len(pos) >= 3 and dist(pos[:2], pt[:2]) <= 6.0 and abs(pos[2] - pt[2]) <= 40.0:
                self._open_red_door_popover(door["id"])
                return
        index = 1
        existing = {d["id"] for d in self._red_doors}
        while f"door-{index}" in existing:
            index += 1
        entry = {
            "id": f"door-{index}",
            "position": list(pt),
            "mode": "auto",
            "clear_mobs_when_inactive": True,
            "use_weapon_skill": False,
            "timeout_seconds": 120.0,
            "no_mob_attack_delay_seconds": 3.0,
        }
        self._red_doors.append(entry)
        self._network_dirty = True
        self._refresh_target()
        self._open_red_door_popover(entry["id"])

    def _open_red_door_popover(self, door_id: str):
        door = next((d for d in self._red_doors if d.get("id") == door_id), None)
        if door is None:
            return
        if self._door_popover is not None:
            self._door_popover.close()
        pop = QFrame(self, Qt.Popup | Qt.FramelessWindowHint)
        pop.setObjectName("StudioRedDoorPopover")
        layout = QVBoxLayout(pop)
        layout.setContentsMargins(14, 12, 14, 12)
        layout.setSpacing(10)
        idx = self._red_doors.index(door) + 1
        header = QLabel(f"◆ 红门 #{idx} · 自动识别并攻击")
        header.setObjectName("CardTitle")
        layout.addWidget(header)
        hint = QLabel("清怪后持续无怪达设定秒数自动开火攻击红门（默认 3 秒 · 仅填写数字）")
        hint.setObjectName("Muted")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        row = QHBoxLayout()
        row.setSpacing(10)
        row.addWidget(QLabel("无怪后打门延迟"))
        delay_spin = QDoubleSpinBox()
        delay_spin.setRange(0.0, 120.0)
        delay_spin.setDecimals(1)
        delay_spin.setSingleStep(0.5)
        raw_delay = door.get("no_mob_attack_delay_seconds")
        delay_spin.setValue(3.0 if raw_delay is None else float(raw_delay))
        row.addStretch(1)
        row.addWidget(numeric_field(delay_spin, "秒"))
        layout.addLayout(row)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        del_btn = standard_button("取消红门")
        del_btn.setObjectName("StudioRedDoorDelete")
        ok_btn = standard_button("确认")
        ok_btn.setObjectName("Primary")
        footer.addWidget(del_btn)
        footer.addWidget(ok_btn, 1)
        layout.addLayout(footer)

        def _confirm():
            val = round(delay_spin.value(), 1)
            door["no_mob_attack_delay_seconds"] = val
            self._network_dirty = True
            pop.close()
            self._refresh_target()

        def _remove():
            self._red_doors = [d for d in self._red_doors if d.get("id") != door_id]
            self._network_dirty = True
            pop.close()
            self._refresh_target()

        ok_btn.clicked.connect(_confirm)
        del_btn.clicked.connect(_remove)
        pop.adjustSize()
        pos = self.map_view.mapToGlobal(self.map_view.rect().center())
        if self.map_view.chart is not None:
            px, py = self.map_view.chart.project(door["position"])
            view_pt = self.map_view.mapFromScene(px, py)
            pos = self.map_view.viewport().mapToGlobal(view_pt)
        pop.move(pos.x() + 12, pos.y() + 12)
        self._door_popover = pop
        pop.show()

    def _pick_terminal(self, node):
        if self.preview_active() or self._closed:
            return
        if self._using_source_graph():
            if self._source_graph is None or type(node) is not int or node not in self._source_graph[0]:
                return
        elif node not in self._editable_nodes():
            return
        self._terminal = None if self._terminal == node else node
        self._validate()

    def _node_dragging_changed(self, dragging):
        self.map_hint.setText(_MAP_NODE_DRAG_HINT if dragging else
                              _MAP_EDIT_HINT if self._editing_network() else _MAP_TERMINAL_HINT)
        self._settings_changed()

    def _load_map(self):
        self._map_revision += 1
        self._source_graph = None
        self.route_slots.button(ROUTE_SLOT_1).setEnabled(True)
        self.edit_button.setChecked(False)
        self.edit_button.setEnabled(False)
        self.map_view.set_chart(None)
        self.map_view.setToolTip("")
        self.map_view.empty_message = "正在加载小地图…"
        self.map_hint.setText("地图加载中，可先编辑左侧参数")
        self._refresh_target()
        if not self._map_loading:
            self._start_map_load()

    def _start_map_load(self):
        self._map_loading = True
        revision, map_id = self._map_revision, self._map_id
        resolved = self.mapImageResolved

        def load():
            try:
                chart, data = load_navigation_minimap(map_id)
                result, error = (chart, QImage.fromData(data)), ""
            except (OSError, RuntimeError, ValueError) as exc:
                result, error = None, str(exc)
            try:
                resolved.emit(revision, result, error)
            except RuntimeError:
                pass  # The editor was destroyed during the offline read.

        Thread(target=load, name="ssjj-navigation-map", daemon=True).start()

    @Slot(int, object, str)
    def _map_image_resolved(self, revision, result, error):
        self._map_loading = False
        if self._closed:
            return
        if revision != self._map_revision:
            self._start_map_load()  # Skip intermediate map choices.
            return
        if result is not None:
            chart, image = result
            try:
                self.map_view.set_chart(chart)
                self.map_view.set_decoded_image(image)
            except ValueError as exc:
                error = str(exc)
        if error:
            self.map_view.set_chart(None)
            self.map_view.empty_message = "小地图不可用"
            self.map_view.setToolTip(error)
            self.map_hint.setText("小地图不可用")
        else:
            self.map_hint.setText(_MAP_TERMINAL_HINT)
        self._refresh_target()

    def _fill_map_groups(self, field, choices, all_label):
        blocked = field.blockSignals(True)
        try:
            field.clear()
            field.addItem(all_label, None)
            field.setItemData(0, "不限", COMBO_CLOSED_TEXT_ROLE)
            field.setItemData(0, all_label, Qt.ToolTipRole)
            for group_id, name in choices:
                field.addItem(name, group_id)
                field.setItemData(field.count() - 1, name, Qt.ToolTipRole)
            field.setCurrentIndex(0)
            field.setEnabled(bool(choices))
            field.setToolTip(field.currentText())
        finally:
            field.blockSignals(blocked)

    def _map_category_changed(self, _index):
        category = self.map_category_field.currentData()
        groups = navigation_map_groups(category) if category is not None else ()
        self._fill_map_groups(self.map_group_field, groups, "全部模式 / 章节")
        self._map_group_changed(0)

    def _map_group_changed(self, _index):
        category = self.map_category_field.currentData()
        parent = self.map_group_field.currentData()
        children = navigation_map_groups(category, parent) if parent is not None else ()
        self._fill_map_groups(self.map_subgroup_field, children, "全部子模式")
        self._map_selector_columns[2].setVisible(bool(children))
        self._map_selector_columns[1].findChild(QLabel).setText("模式" if children else "模式 / 章节")
        widths = (62, 84, 84, 110) if children else (72, 112, 0, 164)
        for container, field, width in zip(self._map_selector_columns,
                (self.map_category_field, self.map_group_field, self.map_subgroup_field, self.map_field),
                widths, strict=True):
            container.setFixedWidth(width)
            field.setFixedWidth(width)
        self._refresh_map_choices()

    def _map_subgroup_changed(self, _index):
        self._refresh_map_choices()

    def _refresh_map_choices(self):
        # Browsing any level must not silently change the saved map or erase its route.
        category = self.map_category_field.currentData()
        group_id = self.map_subgroup_field.currentData()
        if group_id is None:
            group_id = self.map_group_field.currentData()
        choices = (NAVIGATION_MAPS if category is None else
                   navigation_maps_for_category(category, group_id))
        blocked = self.map_field.blockSignals(True)
        try:
            self.map_field.clear()
            for map_id, name in choices:
                label = f"{name}（{map_id}）"
                self.map_field.addItem(label, map_id)
                self.map_field.setItemData(self.map_field.count() - 1, label, Qt.ToolTipRole)
            current_label = next((f"{name}（{map_id}）" for map_id, name in NAVIGATION_MAPS
                                  if map_id == self._map_id), "请选择地图")
            self.map_field.setPlaceholderText(current_label)
            self.map_field.setCurrentIndex(self.map_field.findData(self._map_id))
            self.map_field.setToolTip(self.map_field.currentText() or current_label)
            _fit_combo_popup(self.map_field)
        finally:
            self.map_field.blockSignals(blocked)

    def _map_changed(self, index):
        if index < 0 or self.map_field.currentData() == self._map_id:
            return
        self._remember_slot_draft()
        self._map_id = self.map_field.currentData()
        self._load_map()
        self._restore_route_slot()

    def _read_network(self, action):
        if self._map_id is None:
            return None, None, ""
        try:
            if 'network_nodes' in action:
                points, edges = action['network_nodes'], action.get('network_edges')
                raw_doors = action.get('red_doors', ())
            else:
                points, edges, raw_doors = load_route_slot(self._map_id, self._route_slot, with_edges=True, with_red_doors=True)
            self._red_doors = [dict(d) for d in normalize_red_doors(raw_doors or ())]
            if points and edges is not None:
                nodes, edges = validate_node_edges(points, edges)
                return nodes, edges, ""
            return normalize_network_nodes(points) or None, None, ""
        except (OSError, ValueError) as exc:
            self._red_doors = []
            return None, None, f"无法读取{ROUTE_SLOT_LABELS[self._route_slot]}的寻路网：{exc}"

    def _read_route_drafts(self, saved):
        if not isinstance(saved, dict) or saved.get("map_id") != self._map_id:
            return {}
        records = saved.get("routes")
        if not isinstance(records, dict):
            return {}
        drafts = {}
        for slot in ROUTE_SLOTS:
            record = records.get(str(slot))
            if slot == self._route_slot or not isinstance(record, dict):
                continue
            terminal = record.get("terminal")
            nodes = edges = None
            if record.get('nodes') is not None:
                try:
                    if terminal is not None:
                        terminal, = normalize_network_nodes([terminal])
                    nodes = normalize_network_nodes(record.get("nodes"))
                    if nodes and record.get("edges") is not None:
                        nodes, edges = validate_node_edges(record["nodes"], record["edges"])
                except ValueError:
                    continue
                if terminal is not None and terminal not in nodes:
                    continue
            elif slot != ROUTE_SLOT_1 or terminal is not None and type(terminal) is not int:
                continue
            drafts[self._map_id, slot] = terminal, nodes, edges, False
        return drafts

    def saved_route_drafts(self):
        # The active route is already saved on the action, so only store alternatives.
        records = {}
        for slot in ROUTE_SLOTS:
            draft = self._slot_drafts.get((self._map_id, slot))
            if slot == self._route_slot or draft is None:
                continue
            terminal, nodes, edges, _ = draft
            records[str(slot)] = ({"terminal": terminal} if nodes is None else {
                "terminal": list(terminal) if terminal is not None else None, "nodes": [list(point) for point in nodes],
                "edges": [dict(edge) if isinstance(edge, dict) else list(edge) for edge in edges or ()],
            })
        return {"map_id": self._map_id, "routes": records} if records else None

    def _remember_slot_draft(self):
        terminal, nodes, edges = self._terminal, self._network_nodes, self._saved_edges
        if not self._using_source_graph() and self._network_result:
            nodes, edges = self._network_result
        self._slot_drafts[self._map_id, self._route_slot] = terminal, nodes, edges, self._network_dirty

    def _restore_route_slot(self):
        self._selected_node = None
        self.map_view.set_selected_node(None)
        self.edit_button.setChecked(False)
        self._preview_start = None
        self._set_selecting_start(False)
        with QSignalBlocker(self.circle_button):
            self.circle_button.setChecked(False)
        self.banner.hide()
        self._undo_points = None
        draft = self._slot_drafts.get((self._map_id, self._route_slot))
        error = ""
        if draft is not None:
            self._terminal, self._network_nodes, self._saved_edges, self._network_dirty = draft
        else:
            self._terminal, self._network_dirty = None, False
            self._network_nodes, self._saved_edges, error = self._read_network({})
        self._validate()
        if error:
            self.banner.show_message(error, "warning")

    def _switch_route_slot(self, slot):
        if slot != self._route_slot:
            self._remember_slot_draft()
            self._route_slot = slot
            self._restore_route_slot()

    def save_selected_route(self):
        if self.preview_active():
            raise ValueError('预览测试中不能保存，请先结束预览。')
        if not self._network_ready():
            raise ValueError("编辑的路线至少需要一个节点。")
        if self._network_dirty:
            try:
                if self._network_result is not None:
                    nodes, edges = self._network_result
                elif self._using_source_graph():
                    nodes, edges = (), None
                else:
                    nodes, edges = self._editable_nodes(), self._route_edges()
                save_route_slot(self._map_id, self._route_slot, nodes, edges, red_doors=getattr(self, "_red_doors", ()))
            except OSError as exc:
                raise ValueError(f"无法保存寻路网：{exc}") from exc
            self._network_dirty = False

    def _route_edges(self):
        if self._saved_edges is not None:
            return self._saved_edges
        if self._network_result is not None:
            return self._network_result[1]
        return ()

    def _select_network_node(self, node):
        if self._editing_network() and node in self._editable_nodes():
            self._selected_node = node
            self.map_view.set_selected_node(node)
            self._refresh_edit_controls()

    def _append_network_node(self, point):
        self._insert_network_node(point)

    def _insert_network_node(self, point, segment=None):
        point = rounded_point(point)
        nodes = self._editable_nodes()
        if point in nodes:
            self._select_network_node(point)
            self._refresh_target()
            return
        if len(nodes) >= MAX_NETWORK_NODES:
            self.banner.show_message(f"寻路网最多可选 {MAX_NETWORK_NODES} 个节点。", "warning")
            self._settings_changed()
            return
        try:
            nodes, edges = insert_route_node(nodes, self._route_edges(), point, segment)
        except ValueError as exc:
            self.banner.show_message(str(exc), "warning")
            self._refresh_target()
            return
        self._change_network_nodes(nodes, edges=edges)
        self._select_network_node(point)

    def _change_network_nodes(self, nodes, *, moved=None, edges=None):
        if not self._editing_network():
            return
        self._undo_points = (self._terminal, self._network_nodes, self._saved_edges,
                             self._network_dirty, self._selected_node)
        if edges is None:
            old = self._editable_nodes()
            indexes = {point: index for index, point in enumerate(nodes)}
            remapped = {index: indexes.get(moved[1] if moved is not None and point == moved[0] else point)
                        for index, point in enumerate(old)}
            edges = tuple(dict(edge, a=remapped[edge['a']], b=remapped[edge['b']]) if isinstance(edge, dict)
                          else (remapped[edge[0]], remapped[edge[1]]) for edge in self._route_edges()
                          if all(remapped[i] is not None for i in ((edge['a'], edge['b'])
                                 if isinstance(edge, dict) else edge)))
        self._network_nodes, self._saved_edges, self._network_dirty = nodes, edges, True
        if moved is not None and self._terminal == moved[0]:
            self._terminal = moved[1]
        elif self._terminal not in nodes:
            self._terminal = None
        if moved is not None and self._selected_node == moved[0]:
            self._selected_node = moved[1]
        elif self._selected_node not in nodes:
            self._selected_node = None
        self.map_view.set_selected_node(self._selected_node)
        self._validate()

    def _delete_selected_point(self):
        if not self._editing_network() or self._selected_node not in self._editable_nodes():
            return
        try:
            nodes, edges = delete_route_node(self._editable_nodes(), self._route_edges(), self._selected_node)
        except ValueError as exc:
            self.banner.show_message(str(exc), "warning")
            return
        self._change_network_nodes(nodes, edges=edges)

    def _clear_points(self):
        if self._editable_nodes():
            self._change_network_nodes(())

    def _undo_network_edit(self):
        if not self._editing_network() or self._undo_points is None:
            return
        (self._terminal, self._network_nodes, self._saved_edges, self._network_dirty,
         self._selected_node) = self._undo_points
        self.map_view.set_selected_node(self._selected_node)
        self._undo_points = None
        self._validate()

    def _click_map(self, x, y):
        if self._selecting_start:
            self._look_up_map_point(x, y, preview_start=True)
        elif self._editing_network():
            self._look_up_map_point(x, y, preview_start=False)

    def _click_segment(self, segment, x, y):
        if self._editing_network():
            self._look_up_map_point(x, y, preview_start=False, segment=segment)

    def _click_red_door_map(self, x, y):
        if not self.preview_active() and not self._closed:
            self._look_up_map_point(x, y, preview_start=False, place_red_door=True)

    def _move_map_node(self, node, x, y):
        if (not self._editing_network() or node not in self._editable_nodes()
                or not self._look_up_map_point(x, y, preview_start=False, move_node=node)):
            self.map_view.clear_node_move()

    def _look_up_map_point(self, x, y, *, preview_start, move_node=None, segment=None, place_red_door=False):
        if not preview_start and self.preview_active():
            return False
        if self._closed or self._looking_up or self._pending_lookup is not None or self.map_view.chart is None:
            return False
        chart = self.map_view.chart
        xy = chart.unproject((x, y))
        if xy is None or (not preview_start and not place_red_door and not self.map_view.face_contains(x, y)):
            return False
        map_id = self._map_id
        self._revision += 1
        revision = self._pending_lookup = self._revision
        self._lookup_preview_start = preview_start
        self._lookup_red_door = place_red_door
        self._lookup_red_door_xy = (float(xy[0]), float(xy[1])) if place_red_door else None
        self._lookup_node = move_node
        self._lookup_segment = segment
        self._looking_up = True
        self._refresh_target()

        def lookup():
            try:
                points = resolve_navigation_surface(map_id, xy)
            except (OSError, RuntimeError, ValueError) as exc:
                points, error = (), str(exc)
            else:
                error = ""
            try:
                self.surfaceResolved.emit(revision, points, error)
            except RuntimeError:
                pass  # The editor can close while the offline query runs.

        Thread(target=lookup, name="ssjj-navigation-target", daemon=True).start()
        return True

    def _surface_resolved(self, revision, points, error):
        self._looking_up = False
        if revision != self._pending_lookup or self._closed:
            return
        point = points[0] if points and not error else None
        if point is not None and len(points) > 1:
            labels = [f"{number}. Z {candidate[2]:.2f}" for number, candidate in enumerate(points, 1)]
            choice, ok = QInputDialog.getItem(self, "选择楼层", "该位置有多个可站立的楼层", labels, 0, False)
            if revision != self._pending_lookup or self._closed:
                return
            point = points[labels.index(choice)] if ok else None
        move_node, segment = self._lookup_node, self._lookup_segment
        place_red_door = getattr(self, "_lookup_red_door", False)
        door_xy = getattr(self, "_lookup_red_door_xy", None)
        self._pending_lookup = self._lookup_node = self._lookup_segment = self._lookup_red_door_xy = None
        self._lookup_red_door = False
        self.map_view.clear_node_move()
        if place_red_door:
            if point is None and door_xy is not None:
                nodes = self._editable_nodes()
                fallback_z = (min(nodes, key=lambda n: dist(n[:2], door_xy))[2] if nodes else 0.0)
                point = (door_xy[0], door_xy[1], fallback_z)
            if point is not None:
                self._add_free_red_door(point)
            else:
                self._refresh_target()
        elif point is None:
            if error or not points:
                self.banner.show_message(error or "此处没有可站立的位置。", "warning")
            self._refresh_target()
        elif self._lookup_preview_start and self._selecting_start:
            self._preview_start = rounded_point(point)
            self._set_selecting_start(False)
            self._refresh_target()
        elif self._editing_network():
            if move_node is not None:
                self._replace_network_node(move_node, point)
            elif segment is not None:
                self._insert_network_node(point, segment)
            else:
                self._append_network_node(point)
        else:
            self._refresh_target()

    def _replace_network_node(self, source, destination):
        target = rounded_point(destination)
        nodes = self._editable_nodes()
        if source in nodes and target not in nodes:
            self._change_network_nodes(tuple(target if node == source else node for node in nodes), moved=(source, target))
        else:
            if target != source and target in nodes:
                self.banner.show_message("落点已有节点。", "warning")
            self._refresh_target()

    def finish(self, *_args):
        self._closed = True
        self._pending_lookup = self._lookup_node = self._lookup_segment = None
        self.edit_button.setChecked(False)
        self._preview_start = None
        self._set_selecting_start(False)
        self._refresh_target()
