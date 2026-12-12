import base64
from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from macroflow import cli
from macroflow.execution import zeustool_routes
from macroflow.execution.mojin_route import MAX_ROUTE_POINTS, MOJIN_MAP_ID, MOJIN_MAP_VERSION, load_mojin_route
from macroflow.execution.ssjj_battle_replay import save_battle_replay
from macroflow.execution.ssjj_rift_navigation import LocalPlanTimeout, NoCompleteRoute, OffMeshStart
from macroflow.execution.zeustool_routes import import_zeustool_route
from tests.test_zeustool_queue import _mission_bytes


def _graph():
    return {
        "version": 2, "upAxis": "z", "map": "",
        "nodes": [
            {"id": 0, "x": 7342.3, "y": 6994.5, "z": 746.84},
            {"id": 68, "x": 7345.42, "y": 6997.33, "z": 746.84},
        ],
        "edges": [{"a": 0, "b": 68, "dir": 0, "act": 0, "cost": -1}],
        "zones": [],
    }


def _graph_call(graph):
    decoded = graph.encode("utf-8") if isinstance(graph, str) else json.dumps(graph).encode("utf-8")
    mask = b"MiniInject2026"
    encoded = base64.b64encode(bytes(v ^ mask[i % len(mask)] for i, v in enumerate(decoded))).decode("ascii")
    return f'mi_loadGraphStr("{encoded}")'


class ZeusToolRouteImportTests(unittest.TestCase):
    _MOJIN_TASK = {"st": "其他", "sm": "摸金选挑战", "sh": "挑战", "ss": "[自动跑图]摸金-挑战难度_"}

    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.source = Path(temporary) / "摸金-挑战难度.txt"
        self.output = Path(temporary) / "route.json"
        self.planner = Mock(geometry="geometry")
        self.open_planner = self.enterContext(patch(
            "tools.ssjj_mojin_dodge.DodgePlanner.open", return_value=self.planner,
        ))

    def _write(self, graph=None, *, goals="mi_setGraphGoalNode(68)", encoding="utf-8", prefix=""):
        self.source.write_text(
            f"{prefix}{_graph_call(_graph() if graph is None else graph)}\n{goals}\n",
            encoding=encoding,
        )

    def _queue(self, *rows):
        root = self.source.parent
        routes = root / "自动跑图" / "匿名"
        routes.mkdir(parents=True)
        self.source = routes / self.source.name
        self._write()
        queue = root / "队列.ls2"
        queue.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8-sig")
        (root / "mission.dat").write_bytes(_mission_bytes({
            "其他": {"摸金选挑战": {"挑战": {"eid": 100021, "aid": 68, "mode": 2}}},
            "冒险": {"工业区01": {"专家": {"eid": 1016, "aid": 1}}},
        }))
        return queue

    def _cli_import(self, source, *options):
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            code = cli.main(["mojin", "import-route", str(source), *options])
        return code, stdout.getvalue(), stderr.getvalue()

    def _replay(self, samples, *, map_id=MOJIN_MAP_ID):
        path = self.output.with_name("replay.json")
        save_battle_replay(path, dict(map_id=map_id, battle_id="0123456789abcdef" * 2, replay=samples))
        return path

    def test_cli_queue_import_reads_only_selected_route_and_preserves_source_files(self):
        queue = self._queue(self._MOJIN_TASK | {"ss": "[自动跑图]其他_"},
                            self._MOJIN_TASK | {"pwd": "SECRET_PASSWORD"})
        ignored = self.source.with_name("其他.txt")
        ignored.write_text('error("SECRET_SCRIPT")', encoding="utf-8")
        original = {p: p.read_bytes() for p in (queue, queue.with_name("mission.dat"), self.source, ignored)}
        goal, first = [7345.42, 6997.33, 746.56], [7342.3, 6994.5, 746.56]
        self.planner.worker.request.side_effect = [
            {"candidates": [goal]}, {"candidates": [goal]}, {"candidates": [first]},
            {"target": first, "points": [goal, first]},
        ]

        with patch.object(zeustool_routes, "_source_text", wraps=zeustool_routes._source_text) as read:
            result, preview, errors = self._cli_import(queue, "--row", "2")
            self.assertEqual((result, errors), (0, ""))
            self.assertFalse(self.output.exists())
            read.assert_called_once_with(self.source.resolve())
            read.reset_mock()
            result, imported, errors = self._cli_import(queue, "--row", "2", "--node", "68", "--node", "0",
                                                        "--output", str(self.output))
            self.assertEqual((result, errors), (0, ""))
            read.assert_called_once_with(self.source.resolve())

        self.assertNotIn("SECRET_", preview + imported)
        self.assertEqual(json.loads(preview), {
            "map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION,
            "graph": {"nodes": 2, "edges": 1, "zones": 0}, "node_ids": [68], "points": [goal],
            "queue_row": 2, "source_route": "自动跑图/匿名/摸金-挑战难度.txt",
        })
        self.assertEqual(json.loads(imported)["node_ids"], [68, 0])
        self.assertEqual(load_mojin_route(self.output), (tuple(goal), tuple(first)))
        self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_cli_queue_import_requires_an_explicit_valid_row(self):
        queue = self._queue(self._MOJIN_TASK)
        for source, options in ((queue, ()), (queue, ("--row", "0")), (queue, ("--row", "2")),
                                (self.source, ("--row", "1"))):
            with self.subTest(source=source, options=options):
                result, output, errors = self._cli_import(source, *options)
                self.assertEqual((result, output), (2, ""))
                self.assertIn("--row", errors)
        self.open_planner.assert_not_called()

    def test_cli_queue_import_refuses_unresolved_rooms_and_route_references(self):
        queue = self._queue(
            None,
            self._MOJIN_TASK | {"sh": "SECRET_UNKNOWN_MISSION"},
            self._MOJIN_TASK | {"st": "冒险", "sm": "工业区01", "sh": "专家"},
            self._MOJIN_TASK | {"ss": "[自动跑图]../SECRET_TRAVERSAL_"},
            self._MOJIN_TASK | {"ss": "[自动跑图]SECRET_MISSING_"},
            self._MOJIN_TASK,
        )
        (self.source.parent.parent / self.source.name).touch()
        self.output.write_text("旧路线", encoding="utf-8")

        with patch.object(zeustool_routes, "_source_text") as read:
            for row, diagnostic in enumerate(("队列", "关卡", "109000", "引用", "找不到", "重名"), 1):
                with self.subTest(row=row):
                    result, output, errors = self._cli_import(queue, "--row", str(row), "--output", str(self.output))
                    self.assertEqual((result, output), (2, ""))
                    self.assertIn(diagnostic, errors)
                    self.assertNotIn("SECRET_", errors)
            read.assert_not_called()
        self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")
        self.open_planner.assert_not_called()

    def test_cli_queue_import_refuses_output_aliases_before_geometry(self):
        queue = self._queue(self._MOJIN_TASK)
        for source in (queue, queue.with_name("mission.dat"), self.source):
            snapshot = source.read_bytes()
            with self.subTest(source=source):
                self.output.hardlink_to(source)
                try:
                    result, output, errors = self._cli_import(queue, "--row", "1", "--output", str(self.output))
                    self.assertEqual((result, output), (2, ""))
                    self.assertIn("不能覆盖", errors)
                    self.assertTrue(self.output.samefile(source))
                    self.assertEqual(source.read_bytes(), snapshot)
                finally:
                    self.output.unlink()
        self.open_planner.assert_not_called()

    def test_cli_queue_import_keeps_existing_destination_after_geometry_rejects(self):
        queue = self._queue(self._MOJIN_TASK)
        self.output.write_text("旧路线", encoding="utf-8")
        self.planner.worker.request.return_value = {"candidates": []}

        result, output, errors = self._cli_import(queue, "--row", "1", "--output", str(self.output))

        self.assertEqual((result, output), (2, ""))
        self.assertIn("没有唯一的同层落点", errors)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")
        self.planner.close.assert_called_once_with()

    def test_default_goal_previews_validated_landing_without_saving(self):
        self._write(encoding="gb18030", prefix="-- 摸金路线\n")
        self.planner.worker.request.return_value = {"candidates": [[7345.42, 6997.33, 746.56]]}
        with patch("macroflow.execution.zeustool_routes.save_mojin_route") as save:
            result = import_zeustool_route(self.source)

        self.assertEqual(result, {
            "map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION,
            "graph": {"nodes": 2, "edges": 1, "zones": 0},
            "node_ids": (68,), "points": [(7345.42, 6997.33, 746.56)],
        })
        save.assert_not_called()
        self.planner.close.assert_called_once_with()

    def test_profile_summarizes_mixed_route_with_an_alternative_declared_map(self):
        self._write(_graph() | {"map": "47"}, prefix=(
            "-- mi_loadGraphStr('ignored')\nmi_clearPath()\nmi_addPoint(1, 2, 3, 0)\nmi_startPath()\n"
            "mi_addPoint(computed, 2, 3, 0)\nlocal text = [[mi_setGraphGoalNode(0)]]\n"
        ))

        self.assertEqual(zeustool_routes.profile_zeustool_route(self.source), {
            "status": "read", "kind": "mixed", "coordinate_segments": 1, "coordinate_points": 1,
            "unmatched_point_references": 1, "graph": {
                "status": "valid", "declared_map_id": 47, "nodes": 2, "edges": 1, "zones": 0, "goal_node": 68,
            },
        })
        with self.assertRaisesRegex(ValueError, "109000"):
            import_zeustool_route(self.source)
        self.open_planner.assert_not_called()

    def test_profile_distinguishes_invalid_graphs_from_unresolved_goals(self):
        for goals in ("", "mi_setGraphGoalNode(node)", "mi_setGraphGoalNode(1)",
                      "mi_setGraphGoalNode(0)\nmi_setGraphGoalNode(68)"):
            with self.subTest(goals=goals):
                self._write(goals=goals)
                graph = zeustool_routes.profile_zeustool_route(self.source)["graph"]
                self.assertEqual(graph, {"status": "valid", "declared_map_id": None, "nodes": 2,
                                         "edges": 1, "zones": 0, "goal_node": None})
        for map_id in (None, True, 0, -1, 2147483648, 47.0, "４７", "+47", "0", "SECRET"):
            with self.subTest(map_id=map_id):
                self._write(_graph() | {"map": map_id})
                self.assertEqual(zeustool_routes.profile_zeustool_route(self.source)["graph"], {"status": "invalid"})
        invalid_edge = _graph()
        invalid_edge["edges"][0]["b"] = 123
        for source in (_graph_call(invalid_edge), "mi_loadGraphStr(SECRET)", "mi_loadGraphStr('broken')"):
            with self.subTest(source=source):
                self.source.write_text(source, encoding="utf-8")
                self.assertEqual(zeustool_routes.profile_zeustool_route(self.source)["graph"], {"status": "invalid"})
        self.open_planner.assert_not_called()

    def test_profile_reports_unreadable_and_invalid_sources_without_fragments(self):
        self.assertEqual(zeustool_routes.profile_zeustool_route(self.source), {"status": "unreadable"})
        for invalid in (b'mi_loadGraphStr("SECRET', b"\xff\xfe\x01", b" " * (1024 * 1024 + 1)):
            with self.subTest(size=len(invalid)):
                self.source.write_bytes(invalid)
                self.assertEqual(zeustool_routes.profile_zeustool_route(self.source), {"status": "invalid_source"})
        self.open_planner.assert_not_called()

    def test_cli_uses_ordered_node_selection_and_writes_native_json(self):
        self._write(goals="mi_setGraphGoalNode(variable)")
        second = [7345.42, 6997.33, 746.56]
        first = [7342.3, 6994.5, 746.56]
        self.planner.worker.request.side_effect = [
            {"candidates": [second]}, {"candidates": [first]},
            {"target": first, "points": [second, first]},
        ]
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli.main(["mojin", "import-route", str(self.source), "--node", "68", "--node", "0",
                             "--output", str(self.output)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue())["node_ids"], [68, 0])
        self.assertEqual(load_mojin_route(self.output), (tuple(second), tuple(first)))
        requests = self.planner.worker.request.call_args_list
        self.assertEqual(requests[-1].args[0], {
            "start": tuple(second), "exits": (tuple(first),), "groundedStart": True,
            "geometryFolder": "geometry",
        })

    def test_graph_route_honors_xy_fallback_explicit_zero_and_parallel_edges(self):
        positions = {0: (1000, 1000, 740), 9: (1003, 1000, 790),
                     10: (1004, 1000, 740), 68: (1006, 1000, 740)}
        graph = _graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": a, "b": b, "dir": 0, "act": action, "cost": cost} for a, b, action, cost in (
                (0, 68, 6, 0), (0, 68, 0, 8), (0, 9, 0, -1), (9, 68, 0, 0),
                (9, 68, 0, 100), (0, 10, 0, 2), (10, 68, 0, 2),
            )],
        }
        self._write(graph)

        expected_ids = (0, 9, 68)
        expected_points = [positions[node] for node in expected_ids]
        with patch.object(zeustool_routes, "_check_map_points", return_value=expected_points) as check:
            route = import_zeustool_route(self.source, start_node=0)
        self.assertEqual(route["node_ids"], expected_ids)
        self.assertEqual(route["points"], expected_points)
        check.assert_called_once_with(expected_ids, expected_points)

    def test_cli_expands_ordered_graph_waypoints_and_validates_each_leg(self):
        queue = self._queue(self._MOJIN_TASK)
        node_ids = (0, 3, 4, 5, 68)
        points = [[7340 + i, 6994.5, 746.56] for i in range(len(node_ids))]
        graph = _graph() | {
            "nodes": [{"id": node, "x": point[0], "y": point[1], "z": 746.84}
                      for node, point in zip(node_ids, points)],
            "edges": [{"a": a, "b": b, "dir": 1, "act": 0, "cost": -1}
                      for a, b in zip(node_ids, node_ids[1:])] + [{"a": 0, "b": 68, "dir": 1, "act": 0, "cost": 0}],
        }
        self._write(graph, goals="mi_setGraphGoalNode(variable)")
        self.planner.worker.request.side_effect = [
            *({"candidates": [point]} for point in points),
            *({"target": end, "points": [start, end]} for start, end in zip(points, points[1:])),
        ]

        code, preview, errors = self._cli_import(queue, "--row", "1", "--from-node", "0", "--node", "4",
                                                 "--node", "4", "--node", "68", "--output", str(self.output))
        self.assertEqual((code, errors), (0, ""))
        route = json.loads(preview)
        self.assertEqual(route["queue_row"], 1)
        self.assertEqual(route["node_ids"], list(node_ids))
        self.assertEqual(route["points"], points)
        self.assertEqual(load_mojin_route(self.output), tuple(map(tuple, points)))
        requests = [call.args[0] for call in self.planner.worker.request.call_args_list]
        self.assertEqual([request["routePoint"] for request in requests[:5]], [tuple(p[:2]) for p in points])
        self.assertEqual([(request["start"], request["exits"][0]) for request in requests[5:]],
                         [(tuple(a), tuple(b)) for a, b in zip(points, points[1:])])

    def _compact_fixture(self, positions, *, origin=None):
        ids = tuple(positions)
        self._write(_graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": a, "b": b, "dir": 1, "act": 0, "cost": -1}
                      for a, b in zip(ids, ids[1:])],
        })
        landings = {point[:2]: [point] for point in positions.values()}
        if origin is not None:
            landings[origin[:2]] = [origin]
        return landings

    def test_compact_cli_omits_only_validated_straight_points_and_preserves_waypoints(self):
        ids = (0, 3, 4, 5, 6, 7, 68)
        points = [(1100, 1100, 746), (1150, 1101, 746), (1200, 1100, 746), (1250, 1100, 747),
                  (1300, 1100, 746), (1300, 1150, 746), (1300, 1200, 746)]
        positions = dict(zip(ids, points))
        origin = (1095, 1100, 746)
        landings = self._compact_fixture(positions, origin=origin)
        planned = []

        def query(options, *_args, **_kwargs):
            self.assertFalse(self.output.exists())
            if "routePoint" in options:
                return {"candidates": landings[options["routePoint"]]}
            start, (end,) = options["start"], options["exits"]
            planned.append((start, end))
            return {"target": list(end), "points": [(x, y, z + 3.8) for x, y, z in (start, end)]}

        self.planner.worker.request.side_effect = query
        code, preview, errors = self._cli_import(self.source, "--from-position", "1095", "1100", "746",
                                                 "--node", "4", "--node", "4", "--node", "68", "--compact",
                                                 "--output", str(self.output))
        self.assertEqual((code, errors), (0, ""))
        route = json.loads(preview)
        self.assertEqual(route["source_node_ids"], list(ids))
        self.assertEqual(route["node_ids"], [0, 4, 6, 68])
        self.assertEqual(route["start_position"], list(origin))
        self.assertEqual(load_mojin_route(self.output), tuple(positions[i] for i in (0, 4, 6, 68)))
        self.assertEqual(planned, [(origin, points[0]), *zip(points, points[1:]),
                                   (positions[0], positions[4]), (positions[4], positions[6]),
                                   (positions[6], positions[68])])

    def test_compact_keeps_route_if_shortcut_is_blocked_bends_or_backtracks(self):
        start, middle, goal = (1100, 1100, 746), (1200, 1100, 746), (1300, 1100, 746)
        landings = self._compact_fixture({0: start, 3: middle, 68: goal})
        for scenario, shortcut, error in (
            ("blocked", NoCompleteRoute("没有完整路径"), False),
            ("bend", [start, (1200, 1103, 746), goal], False),
            ("backtracking", [start, (1220, 1100, 746), (1210, 1100, 746), goal], False),
            ("invalid start", [(1097, 1100, 746), middle, goal], True),
            ("end outside corridor", [start, middle, (1303, 1100, 746)], False),
            ("timeout", LocalPlanTimeout("查询超时"), True),
            ("malformed", [], True),
        ):
            with self.subTest(scenario=scenario):
                self.output.write_text("旧路线", encoding="utf-8")

                def query(options, *_args, **_kwargs):
                    self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")
                    if "routePoint" in options:
                        return {"candidates": landings[options["routePoint"]]}
                    first, (end,) = options["start"], options["exits"]
                    if (first, end) != (start, goal):
                        return {"target": list(end), "points": [first, end]}
                    if isinstance(shortcut, Exception):
                        raise shortcut
                    return {"target": list(end), "points": shortcut}

                self.planner.worker.request.side_effect = query
                if error:
                    with self.assertRaises(ValueError):
                        import_zeustool_route(self.source, start_node=0, compact=True, output=self.output)
                    self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")
                else:
                    route = import_zeustool_route(self.source, start_node=0, compact=True, output=self.output)
                    self.assertEqual(route["node_ids"], (0, 3, 68))
                    self.assertEqual(load_mojin_route(self.output), (start, middle, goal))

    def test_compact_keeps_source_height_changes_reversals_and_long_legs(self):
        start = (1100, 1100, 746)
        for middle, goal in (
            ((1200, 1100, 749), (1300, 1100, 746)),
            ((1350, 1100, 746), (1300, 1100, 746)),
            ((1650, 1100, 746), (2200, 1100, 746)),
        ):
            with self.subTest(middle=middle, goal=goal):
                landings = self._compact_fixture({0: start, 3: middle, 68: goal})
                self.planner.worker.request.side_effect = [
                    *({"candidates": points} for points in landings.values()),
                    {"target": list(middle), "points": [start, middle]},
                    {"target": list(goal), "points": [middle, goal]},
                ]
                route = import_zeustool_route(self.source, start_node=0, compact=True)
                self.assertEqual(route["node_ids"], (0, 3, 68))

    def test_compact_requires_graph_planning_mode(self):
        self._write()
        code, preview, errors = self._cli_import(self.source, "--compact", "--node", "68")
        self.assertEqual((code, preview), (2, ""))
        self.assertIn("--from-node", errors)
        self.assertIn("--from-position", errors)
        self.open_planner.assert_not_called()

    def test_graph_route_rejects_reversed_action_only_and_unknown_endpoints_before_geometry(self):
        for direction, action, start, goal, diagnostic in (
            (1, 0, 68, 0, "68.*0"), (0, 6, 0, 68, "0.*68"),
            (0, 0, 99, 68, "99"), (0, 0, 0, 99, "99"), (0, 0, -1, 68, "起点"),
        ):
            with self.subTest(direction=direction, action=action, start=start, goal=goal):
                graph = _graph()
                graph["edges"][0].update(dir=direction, act=action)
                self._write(graph)
                with self.assertRaisesRegex(ValueError, diagnostic):
                    import_zeustool_route(self.source, start_node=start, node_ids=(goal,), output=self.output)
        self.open_planner.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_graph_route_rejects_too_many_expanded_points_before_opening_geometry(self):
        graph = _graph() | {
            "nodes": [{"id": i, "x": 7340 + i, "y": 6990, "z": 746.84} for i in range(MAX_ROUTE_POINTS + 1)],
            "edges": [{"a": i, "b": i + 1, "dir": 1, "act": 0, "cost": 1} for i in range(MAX_ROUTE_POINTS)],
        }
        self._write(graph, goals=f"mi_setGraphGoalNode({MAX_ROUTE_POINTS})")

        with self.assertRaisesRegex(ValueError, str(MAX_ROUTE_POINTS)):
            import_zeustool_route(self.source, start_node=0)
        self.open_planner.assert_not_called()

    def test_graph_route_replans_around_an_intermediate_node_without_a_unique_landing(self):
        positions = {0: (7342.3, 6994.5, 746.56), 9: (7343, 6994.5, 746.56),
                     10: (7344, 6994.5, 746.56), 68: (7345.42, 6997.33, 746.56)}
        graph = _graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": a, "b": b, "dir": 1, "act": 0, "cost": cost}
                      for a, b, cost in ((0, 9, 1), (9, 68, 1), (0, 10, 2), (10, 68, 2))],
        }
        self._write(graph)
        before = "旧路线"
        self.output.write_text(before, encoding="utf-8")
        by_location = {point[:2]: [point] for node, point in positions.items() if node != 9}

        def query(options, *_args, **_kwargs):
            self.assertEqual(self.output.read_text(encoding="utf-8"), before)
            if "routePoint" in options:
                return {"candidates": by_location.get(options["routePoint"], [])}
            end, = options["exits"]
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        route = import_zeustool_route(self.source, start_node=0, output=self.output)

        self.assertEqual(route["node_ids"], (0, 10, 68))
        self.assertEqual(load_mojin_route(self.output), tuple(positions[node] for node in route["node_ids"]))
        attempts = [call.args[0] for call in self.planner.worker.request.call_args_list]
        self.assertEqual(sum(attempt.get("routePoint") == positions[9][:2] for attempt in attempts), 1)

        self.planner.reset_mock()
        self.output.write_text(before, encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "节点 9.*没有唯一的同层落点"):
            import_zeustool_route(self.source, start_node=0, node_ids=(9, 68), output=self.output)
        self.assertEqual(self.output.read_text(encoding="utf-8"), before)
        self.planner.close.assert_called_once_with()

    def test_graph_route_replans_around_blocked_leg_and_keeps_reverse_direction(self):
        positions = {0: (7342.3, 6994.5, 746.56), 9: (7343, 6994.5, 746.56),
                     68: (7345.42, 6997.33, 746.56)}
        self._write(_graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": a, "b": b, "dir": direction, "act": 0, "cost": cost}
                      for a, b, direction, cost in ((0, 68, 0, 1), (0, 68, 1, 2), (0, 9, 1, 3), (9, 68, 1, 1))],
        })
        by_location = {point[:2]: [point] for point in positions.values()}
        before = b"old route"
        legs = []

        def query(options, *_args, **_kwargs):
            self.assertEqual(self.output.read_bytes(), before)
            if "routePoint" in options:
                return {"candidates": by_location[options["routePoint"]]}
            start, end = options["start"], options["exits"][0]
            legs.append((start, end))
            if (start, end) == (positions[0], positions[68]):
                if isinstance(failure, Exception):
                    raise failure
                return failure
            return {"target": list(end), "points": [start, end]}

        self.planner.worker.request.side_effect = query
        blocked = (positions[0], positions[68])
        for failure in (LocalPlanTimeout("查询超时"), {"target": list(positions[68]), "points": []}):
            with self.subTest(failure=failure):
                legs.clear()
                self.output.write_bytes(before)
                with self.assertRaises((RuntimeError, ValueError)):
                    import_zeustool_route(self.source, start_node=0, node_ids=(68, 0), output=self.output)
                self.assertEqual(legs, [blocked])
                self.assertEqual(self.output.read_bytes(), before)

        failure = NoCompleteRoute("没有完整路径")
        legs.clear()
        route = import_zeustool_route(self.source, start_node=0, node_ids=(68, 0), output=self.output)
        self.assertEqual(route["node_ids"], (0, 9, 68, 0))
        self.assertEqual(legs, [blocked, (positions[0], positions[9]), (positions[9], positions[68]),
                                (positions[68], positions[0])])
        self.assertEqual(load_mojin_route(self.output), tuple(positions[node] for node in route["node_ids"]))

    def test_coordinate_start_tries_next_entry_when_a_graph_leg_disconnects_first(self):
        origin = (7340, 6994.5, 746.56)
        first = (7342.3, 6994.5, 746.56)
        goal = (7345.42, 6997.33, 746.56)
        self._write()
        by_location = {point[:2]: [point] for point in (origin, first, goal)}
        legs = []

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": by_location[options["routePoint"]]}
            start, end = options["start"], options["exits"][0]
            legs.append((start, end))
            if (start, end) == (first, goal):
                raise NoCompleteRoute("没有完整路径")
            return {"target": list(end), "points": [start, end]}

        self.planner.worker.request.side_effect = query
        route = import_zeustool_route(self.source, start_position=origin, output=self.output)
        self.assertEqual(route["start_position"], origin)
        self.assertEqual(route["node_ids"], (68,))
        self.assertEqual(legs, [(origin, first), (first, goal), (origin, goal)])
        self.assertEqual(load_mojin_route(self.output), (goal,))

        before = self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, "从节点 0 到 68.*步行路线"):
            import_zeustool_route(self.source, start_node=0, output=self.output)
        with self.assertRaisesRegex(ValueError, "节点 0 到 68.*步行路线校验失败"):
            import_zeustool_route(self.source, node_ids=(0, 68), output=self.output)
        self.assertEqual(self.output.read_bytes(), before)

    def test_cli_coordinate_start_uses_xyz_and_source_order_and_validates_connector(self):
        origin = (7340, 6990, 746.56)
        positions = {0: (7340, 6990, 786.56), 7: (7344, 6990, 746.56),
                     5: (7336, 6990, 746.56), 68: (7351, 6990, 746.56)}
        self._write(_graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": node, "b": 68, "dir": 1, "act": 0, "cost": 1} for node in (0, 7, 5)],
        })

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": [point for point in (origin, *positions.values())
                                       if point[:2] == options["routePoint"]]}
            end, = options["exits"]
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        code, preview, errors = self._cli_import(self.source, "--from-position", "7340", "6990", "746.84",
                                                 "--output", str(self.output))
        self.assertEqual((code, errors), (0, ""))
        route = json.loads(preview)
        self.assertEqual(route["node_ids"], [7, 68])
        self.assertEqual(route["start_position"], list(origin))
        self.assertEqual(route["points"], [list(positions[7]), list(positions[68])])
        self.assertEqual(load_mojin_route(self.output), (positions[7], positions[68]))
        requests = [call.args[0] for call in self.planner.worker.request.call_args_list if "start" in call.args[0]]
        self.assertEqual([(item["start"], item["exits"][0]) for item in requests],
                         [(origin, positions[7]), (positions[7], positions[68])])
        self.planner.close.assert_called_once_with()

    def test_coordinate_start_skips_unreachable_candidate_nodes_and_keeps_mandatory_failures(self):
        origin = (7340, 6990, 746.56)
        positions = {node: (7340 + delta, 6990, 746.56) for delta, node in enumerate((1, 2, 3, 4, 68), 1)}
        self._write(_graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": node, "b": 68, "dir": 1, "act": 0, "cost": 1} for node in (2, 3, 4)],
        })
        by_location = {value[:2]: [value] for node, value in positions.items() if node != 2}
        by_location[origin[:2]] = [origin]
        self.output.write_text("旧路线", encoding="utf-8")

        def query(options, *_args, **_kwargs):
            self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")
            if "routePoint" in options:
                return {"candidates": by_location.get(options["routePoint"], [])}
            end, = options["exits"]
            if options["start"] == origin and end == positions[3]:
                raise NoCompleteRoute("没有完整路径")
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        route = import_zeustool_route(self.source, start_position=origin, output=self.output)
        self.assertEqual(route["node_ids"], (4, 68))
        self.assertNotIn(positions[1][:2], [call.args[0].get("routePoint")
                                            for call in self.planner.worker.request.call_args_list])
        self.assertEqual(load_mojin_route(self.output), (positions[4], positions[68]))
        self.planner.close.assert_called_once_with()

        self.output.write_text("旧路线", encoding="utf-8")
        del by_location[positions[68][:2]]
        with self.assertRaisesRegex(ValueError, "节点 68.*没有唯一的同层落点"):
            import_zeustool_route(self.source, start_position=origin, output=self.output)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")

    def test_coordinate_start_does_not_skip_worker_timeout_or_bad_connector_data(self):
        origin = (7340, 6994.5, 746.56)
        first = (7342.3, 6994.5, 746.56)
        last = (7345.42, 6997.33, 746.56)
        self._write()
        for failure in (LocalPlanTimeout("查询超时"), {"target": list(first), "points": []}):
            with self.subTest(failure=failure):
                self.planner.reset_mock()

                def query(options, *_args, **_kwargs):
                    if "routePoint" in options:
                        return {"candidates": [point for point in (origin, first, last)
                                               if point[:2] == options["routePoint"]]}
                    self.assertEqual((options["start"], options["exits"][0]), (origin, first))
                    if isinstance(failure, Exception):
                        raise failure
                    return failure

                self.planner.worker.request.side_effect = query
                with self.assertRaises((RuntimeError, ValueError)):
                    import_zeustool_route(self.source, start_position=origin, output=self.output)
                self.assertFalse(self.output.exists())
                self.planner.close.assert_called_once_with()

    def test_coordinate_start_rejects_invalid_input_and_conflicting_cli_arguments(self):
        self._write()
        for other in ((7340, 6990), (7340, 6990, float("nan")), (0, 6990, 746.56), (7340, 6990, False)):
            with self.subTest(position=other), self.assertRaises(ValueError):
                import_zeustool_route(self.source, start_position=other)
        with self.assertRaises(ValueError):
            import_zeustool_route(self.source, start_node=0, start_position=(7340, 6990, 746.56))
        with self.assertRaises(SystemExit) as caught:
            self._cli_import(self.source, "--from-node", "0", "--from-position", "7340", "6990", "746.56")
        self.assertEqual(caught.exception.code, 2)
        self.open_planner.assert_not_called()

    def test_replay_start_uses_actual_samples_and_keeps_latest_at_an_equal_time(self):
        self._write()
        first, last = (7342.3, 6994.5, 746.56), (7345.42, 6997.33, 746.56)
        earlier, tied = (7342.5, 6994.5, 746.56), (7343, 6994.5, 746.56)
        replay = self._replay(((0, first, 2, False), (.25, earlier, 4, False),
                               (.25, tied, 6, False), (2, last, 8, True)))

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": [point for point in (first, earlier, tied, last)
                                       if point[:2] == options["routePoint"]]}
            end, = options["exits"]
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        for entered, elapsed, position in ((.24, 0, first), (.25, .25, tied), (1.25, .25, tied),
                                           (2, 2, last), (None, 2, last)):
            with self.subTest(entered=entered):
                result = import_zeustool_route(self.source, replay_path=replay, replay_time=entered)
                self.assertEqual((result["replay_sample_time"], result["start_position"]), (elapsed, position))
                self.assertEqual(result["points"][-1], last)
                self.assertNotIn("replay", result)
                self.assertNotIn("battle_id", result)

    def test_cli_replay_origin_combines_with_queue_coordinate_goal_and_compact_export(self):
        queue = self._queue(self._MOJIN_TASK)
        first, last = (7342.3, 6994.5, 746.56), (7345.42, 6997.33, 746.56)
        origin, target = (7341.5, 6994.5, 746.56), (7346.5, 6998.5, 746.56)
        replay = self._replay(((0, first, 2, False), (1, (*origin[:2], 746.84), 4, True)))
        inputs = {path: path.read_bytes() for path in (queue, queue.with_name("mission.dat"), self.source, replay)}

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": [point for point in (origin, first, last, target)
                                       if point[:2] == options["routePoint"]]}
            end, = options["exits"]
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        code, out, errors = self._cli_import(queue, "--row", "1", "--from-replay", str(replay), "--replay-time", "1",
                                            "--to-position", *map(str, target), "--node", "68", "--compact",
                                            "--output", str(self.output))
        self.assertEqual((code, errors), (0, ""))
        result = json.loads(out)
        self.assertEqual(result["queue_row"], 1)
        self.assertEqual(result["replay_sample_time"], 1)
        self.assertEqual(result["start_position"], list(origin))
        self.assertEqual(result["target_position"], list(target))
        self.assertEqual(result["source_node_ids"], [0, 68])
        self.assertEqual(result["node_ids"], [0, 68, None])
        self.assertEqual(load_mojin_route(self.output), (first, last, target))
        self.assertEqual(set(json.loads(self.output.read_text(encoding="utf-8"))), {"map_id", "map_version", "points"})
        self.assertEqual({path: path.read_bytes() for path in inputs}, inputs)
        self.assertNotIn("0123456789abcdef", out)

    def test_replay_start_rejects_bad_inputs_and_cli_conflicts_before_geometry(self):
        self._write()
        point = (7342.3, 6994.5, 746.56)
        samples = ((0, point, 0, False), (1, point, 0, True))
        replay = self._replay(samples)
        for flags in (("--from-node", "0"), ("--from-position", *map(str, point))):
            with self.subTest(flags=flags), self.assertRaises(SystemExit) as caught:
                self._cli_import(self.source, "--from-replay", str(replay), *flags)
            self.assertEqual(caught.exception.code, 2)

        self.output.write_text("旧路线", encoding="utf-8")
        invalid = self.output.with_name("invalid.json")
        invalid.write_text("{", encoding="utf-8")
        for options in ({"replay_time": 0}, {"replay_path": invalid}, {"replay_path": invalid.with_suffix(".missing")},
                        {"replay_path": replay, "start_node": 0}, {"replay_path": replay, "start_position": point},
                        *({"replay_path": replay, "replay_time": time}
                          for time in (-.1, 1.1, True, "0", float("inf"), float("nan")))):
            with self.subTest(options=options), self.assertRaises(ValueError):
                import_zeustool_route(self.source, output=self.output, **options)
        replay = self._replay(samples, map_id=47)
        with self.assertRaisesRegex(ValueError, "109000"):
            import_zeustool_route(self.source, replay_path=replay, output=self.output)
        self.assertEqual(self.output.read_text(encoding="utf-8"), "旧路线")
        self.open_planner.assert_not_called()

    def test_replay_start_protects_the_archive_and_its_hard_link_before_geometry(self):
        self._write()
        replay = self._replay(((0, (7342.3, 6994.5, 746.56), 0, False),))
        before = replay.read_bytes()
        self.output.hardlink_to(replay)
        for output in (replay, self.output):
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, "不能覆盖.*回放"):
                import_zeustool_route(self.source, replay_path=replay, output=output)
        self.assertTrue(self.output.samefile(replay))
        self.assertEqual(replay.read_bytes(), before)
        self.open_planner.assert_not_called()

    def test_coordinate_destination_skips_invalid_unreachable_and_unwalkable_graph_exits(self):
        target = (1200, 1200, 746.56)
        positions = {0: (1100, 1200, 746.56), 5: (1201, 1200, 746.56),
                     6: (1202, 1200, 746.56), 7: (1203, 1200, 746.56),
                     8: (1204, 1200, 746.56), 9: (1196, 1200, 746.56),
                     10: (1200, 1200, 766.56)}
        self._write(_graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point))) for node, point in positions.items()],
            "edges": [{"a": 0, "b": node, "dir": 1, "act": 0, "cost": 1}
                      for node in (6, 7, 8, 9, 10)],
        }, goals="mi_setGraphGoalNode(unknown)")
        directions = []

        def query(options, *_args, **_kwargs):
            self.assertFalse(self.output.exists())
            if "routePoint" in options:
                return {"candidates": [pt for pt in (target, *positions.values())
                                       if pt[:2] == options["routePoint"] and pt != positions[6]]}
            start, (end,) = options["start"], options["exits"]
            directions.append((start, end))
            self.assertNotEqual(start, target)
            if (start, end) == (positions[7], target):
                raise NoCompleteRoute("没有完整路径")
            return {"target": list(end), "points": [start, end]}

        self.planner.worker.request.side_effect = query
        code, preview, errors = self._cli_import(self.source, "--from-node", "0", "--to-position",
                                                "1200", "1200", "746.84", "--output", str(self.output))
        self.assertEqual((code, errors), (0, ""))
        result = json.loads(preview)
        self.assertEqual(result["node_ids"], [0, 8, None])
        self.assertEqual(result["target_position"], list(target))
        self.assertEqual(result["points"], list(map(list, (positions[0], positions[8], target))))
        self.assertEqual(load_mojin_route(self.output), (positions[0], positions[8], target))
        self.assertEqual(directions, [(positions[0], positions[7]), (positions[7], target),
                                      (positions[0], positions[8]), (positions[8], target)])
        self.assertEqual(self.planner.worker.request.call_args_list[0].args[0]["routePoint"], target[:2])
        self.planner.close.assert_called_once_with()

    def test_coordinate_endpoints_change_exit_if_no_valid_entry_can_reach_it(self):
        start = (1100, 1200, 746.56)
        target = (1200, 1200, 746.56)
        isolated = (1199, 1200, 746.56)
        reachable = (1198, 1200, 746.56)
        self._write(_graph() | {
            "nodes": [dict(zip(("id", "x", "y", "z"), (node, *point)))
                      for node, point in enumerate((start, isolated, reachable))],
            "edges": [{"a": 0, "b": 2, "dir": 1, "act": 0, "cost": 1}],
        }, goals="")
        legs = []

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": [point for point in (start, target, isolated, reachable)
                                       if point[:2] == options["routePoint"]]}
            first, (last,) = options["start"], options["exits"]
            legs.append((first, last))
            if (first, last) == (start, isolated):
                raise NoCompleteRoute("没有完整路径")
            return {"target": list(last), "points": [first, last]}

        self.planner.worker.request.side_effect = query
        route = import_zeustool_route(self.source, start_position=start, target_position=target)
        self.assertEqual(legs, [(start, isolated), (start, reachable), (reachable, target)])
        self.assertEqual(route["node_ids"], (0, 2, None))
        self.assertEqual((route["start_position"], route["target_position"]), (start, target))
        self.planner.close.assert_called_once_with()

    def test_coordinate_destination_preserves_waypoints_and_compacts_only_the_graph_path(self):
        origin = (1095, 1100, 746.56)
        target = (1350, 1100, 746.56)
        positions = {0: (1100, 1100, 746.56), 3: (1150, 1100, 746.56),
                     4: (1200, 1100, 746.56), 5: (1250, 1100, 746.56), 68: (1300, 1100, 746.56)}
        landings = self._compact_fixture(positions, origin=origin)
        landings[target[:2]] = [target]

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": landings[options["routePoint"]]}
            end, = options["exits"]
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        route = import_zeustool_route(self.source, start_position=origin, node_ids=(4,),
                                      target_position=target, compact=True, output=self.output)
        self.assertEqual(route["node_ids"], (0, 4, 68, None))
        self.assertEqual(route["source_node_ids"], tuple(positions))
        self.assertEqual((route["start_position"], route["target_position"]), (origin, target))
        self.assertEqual(load_mojin_route(self.output), (positions[0], positions[4], positions[68], target))

        duplicate = import_zeustool_route(self.source, start_node=68, target_position=positions[68])
        self.assertEqual(duplicate["node_ids"], (68,))
        self.assertEqual(duplicate["points"], [positions[68]])

        landings[positions[4][:2]] = []
        before = self.output.read_bytes()
        with self.assertRaisesRegex(ValueError, "节点 4.*没有唯一的同层落点"):
            import_zeustool_route(self.source, start_position=origin, node_ids=(4,),
                                  target_position=target, output=self.output)
        self.assertEqual(self.output.read_bytes(), before)

    def test_coordinate_destination_refuses_bad_inputs_and_does_not_retry_worker_errors(self):
        first, last, goal = (1100, 1100, 746), (1200, 1100, 746), (1201, 1100, 746)
        landings = self._compact_fixture({0: first, 68: last})
        landings[goal[:2]] = [goal]
        for options in ({"target_position": goal}, {"start_node": 0, "target_position": goal[:2]},
                        {"start_node": 0, "target_position": (0, 1100, 746)},
                        {"start_node": 0, "target_position": (1201, 1100, float("nan"))}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                import_zeustool_route(self.source, **options)
        self.open_planner.assert_not_called()
        self.output.write_text("原路线", encoding="utf-8")

        for failure in (LocalPlanTimeout("查询超时"), {"target": list(goal), "points": []}):
            with self.subTest(failure=failure):
                legs = []

                def query(options, *_args, **_kwargs):
                    if "routePoint" in options:
                        return {"candidates": landings[options["routePoint"]]}
                    end, = options["exits"]
                    legs.append((options["start"], end))
                    if end == goal:
                        if isinstance(failure, Exception):
                            raise failure
                        return failure
                    return {"target": list(end), "points": [options["start"], end]}

                self.planner.worker.request.side_effect = query
                with self.assertRaisesRegex(ValueError, "输入终点.*步行路线校验失败"):
                    import_zeustool_route(self.source, start_node=0, target_position=goal, output=self.output)
                self.assertEqual(legs, [(first, last), (last, goal)])
                self.assertEqual(self.output.read_text(encoding="utf-8"), "原路线")

    def test_coordinate_destination_enforces_export_limit_in_preview(self):
        positions = {node: (1100 + node * 2, 1100, 746) for node in range(MAX_ROUTE_POINTS)}
        target = (1230, 1100, 746)
        landings = self._compact_fixture(positions)
        landings[target[:2]] = [target]

        def query(options, *_args, **_kwargs):
            if "routePoint" in options:
                return {"candidates": landings[options["routePoint"]]}
            end, = options["exits"]
            return {"target": list(end), "points": [options["start"], end]}

        self.planner.worker.request.side_effect = query
        with self.assertRaisesRegex(ValueError, f"最多可保存 {MAX_ROUTE_POINTS} 个点"):
            import_zeustool_route(self.source, start_node=0, target_position=target)
        route = import_zeustool_route(self.source, start_node=0, target_position=target, compact=True)
        self.assertEqual(route["node_ids"], (0, MAX_ROUTE_POINTS - 1, None))

    def test_ignores_lua_comments_and_multiline_string_lookalikes(self):
        call = _graph_call(_graph())
        goal = "mi_setGraphGoalNode(0)"
        prefix = f"--[=[\n{call}\n{goal}\n]=]\nlocal note = [[\n{call}\n{goal}\n]]\n"
        self._write(goals="mi_setGraphGoalNode(68); -- 实际目标", prefix=prefix)
        self.planner.worker.request.return_value = {"candidates": [[7345.42, 6997.33, 746.56]]}
        self.assertEqual(import_zeustool_route(self.source)["node_ids"], (68,))

    def test_rejects_unverified_shape_conflicting_goals_and_unknown_nodes_before_geometry(self):
        duplicate_node = _graph()
        duplicate_node["nodes"].append(duplicate_node["nodes"][0])
        invalid_coordinate = _graph()
        invalid_coordinate["nodes"][0]["z"] = False
        wrong_map = _graph()
        wrong_map["map"] = 47
        invalid_edge = _graph()
        invalid_edge["edges"][0]["a"] = 99
        duplicate_field = json.dumps(_graph()).replace('"version": 2', '"version": 2, "version": 2')
        for data, goals, requested in (
            (duplicate_node, "", (0,)), (invalid_coordinate, "", (0,)),
            (wrong_map, "", (0,)), (invalid_edge, "", (0,)), (duplicate_field, "", (0,)),
            (_graph(), "mi_setGraphGoalNode(0)\nmi_setGraphGoalNode(68)", ()),
            (_graph(), "mi_setGraphGoalNode(0)\nmi_setGraphGoalNode(variable)", ()),
            (_graph(), "mi_setGraphGoalNode(0)\nif option then mi_setGraphGoalNode(68) end", ()),
            (_graph(), "", (99,)), (_graph(), "", (False,)),
        ):
            with self.subTest(data=data, goals=goals, requested=requested):
                self._write(data, goals=goals)
                with self.assertRaises(ValueError):
                    import_zeustool_route(self.source, node_ids=requested, output=self.output)
        self.open_planner.assert_not_called()
        self.assertFalse(self.output.exists())

    def test_rejects_multiple_graphs_and_source_replacement(self):
        for prefix in (_graph_call(_graph()) + "\n", "local second = mi_loadGraphStr(variable)\n"):
            self._write(prefix=prefix)
            with self.assertRaisesRegex(ValueError, "mi_loadGraphStr"):
                import_zeustool_route(self.source)
        renamed = self.source.rename(self.output)
        original = renamed.read_bytes()
        with self.assertRaisesRegex(ValueError, "不能覆盖"):
            import_zeustool_route(renamed, output=renamed)
        self.assertEqual(renamed.read_bytes(), original)
        self.open_planner.assert_not_called()

    def test_comment_between_api_identifier_and_arguments_cannot_hide_an_alternate(self):
        self.planner.worker.request.return_value = {"candidates": [[7345.42, 6997.33, 746.56]]}
        for prefix, goals, diagnostic in (
            ("", "mi_setGraphGoalNode(68)\nif cond then mi_setGraphGoalNode --[[alternate]] (0) end",
             "没有唯一的字面量目标节点"),
            ("local other = mi_loadGraphStr --[[alternate]] (data)\n", "mi_setGraphGoalNode(68)",
             "mi_loadGraphStr"),
        ):
            with self.subTest(prefix=prefix, goals=goals):
                self._write(prefix=prefix, goals=goals)
                with self.assertRaisesRegex(ValueError, diagnostic):
                    import_zeustool_route(self.source)
        self.open_planner.assert_not_called()

    def test_refuses_wrong_or_ambiguous_floor_without_saving(self):
        self._write()
        candidates = (
            [[7345.42, 6997.33, 700]],
            [[7345.42, 6997.33, 740], [7345.42, 6997.33, 750]],
        )
        for floors in candidates:
            with self.subTest(floors=floors):
                self.planner.worker.request.return_value = {"candidates": floors}
                with self.assertRaisesRegex(ValueError, "没有唯一的同层落点"):
                    import_zeustool_route(self.source, output=self.output)
        self.assertFalse(self.output.exists())
        self.assertEqual(self.planner.close.call_count, 2)

    def test_incomplete_leg_preserves_old_output_and_surfaces_cli_error(self):
        self._write()
        before = "旧路线"
        self.output.write_text(before, encoding="utf-8")
        self.planner.worker.request.side_effect = [
            {"candidates": [[7342.3, 6994.5, 746.56]]},
            {"candidates": [[7345.42, 6997.33, 746.56]]},
            RuntimeError("blocked"),
        ]
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            code = cli.main(["mojin", "import-route", str(self.source), "--node", "0", "--node", "68",
                             "--output", str(self.output)])
        self.assertEqual(code, 2)
        self.assertIn("摸金节点 0 到 68", stderr.getvalue())
        self.assertEqual(self.output.read_text(encoding="utf-8"), before)
        self.planner.close.assert_called_once_with()


class ZeusToolCoordinateInspectionTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(TemporaryDirectory())
        self.source = Path(temporary) / "坐标路线.txt"
        self.check_map = self.enterContext(patch("macroflow.execution.zeustool_routes._check_map_points"))

    def _inspect(self, *options):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            code = cli.main(["script", "inspect-zeustool-route", str(self.source), *options])
        self.assertEqual(code, 0)
        return json.loads(stdout.getvalue())

    def test_preview_emits_ordered_points_and_physical_lines_without_accessing_geometry(self):
        text = (
            '-- 坐标路线\r\n'
            'local note = [=[\r\n'
            'mi_clearPath()\r\nmi_addPoint(1, 2, 3, 0)\r\nmi_startPath()\r\n]=]\r\n'
            'mi_clearPath( );\r'
            ' --[[ mi_addPoint(9, 9, 9, 9)\r\n]]\r\n'
            'mi_addPoint(\f +.5, -2.5e2, 3., 7); -- 第一处\r\n'
            '\r\n'
            'mi_addPoint(4, 5, 6, 2147483647)\r\n'
            'mi_startPath();\r\n'
            'local note2 = "mi_addPoint(7, 8, 9, 0)"\r\n'
            'mi_clearPath()\r\nmi_addPoint(10, 20, 30, 0)\r\nmi_startPath()'
        )
        expected = {
            "segments": [
                {"clear_line": 7, "start_line": 13, "points": [
                    {"line": 10, "position": [0.5, -250.0, 3.0], "flag": 7},
                    {"line": 12, "position": [4.0, 5.0, 6.0], "flag": 2147483647},
                ]},
                {"clear_line": 15, "start_line": 17, "points": [
                    {"line": 16, "position": [10.0, 20.0, 30.0], "flag": 0},
                ]},
            ],
            "unmatched_point_references": 0,
        }
        for encoding in ("utf-8-sig", "utf-16", "gb18030"):
            with self.subTest(encoding=encoding):
                original = text.encode(encoding)
                self.source.write_bytes(original)
                self.assertEqual(self._inspect(), expected)
                self.assertEqual(self.source.read_bytes(), original)
        self.check_map.assert_not_called()

    def test_invalid_or_interrupted_blocks_only_contribute_to_unmatched_count(self):
        point = "mi_addPoint(1, 2, 3, 0)"
        invalid = (
            "mi_addPoint(x, 2, 3, 0)", "mi_addPoint(1e999, 2, 3, 0)",
            "mi_addPoint(100000000, 2, 3, 0)", "mi_addPoint(1, 2, 3, 2147483648)",
            "mi_addPoint(1, 2, 3, 00000000000)", "mi_addPoint(１, 2, 3, 0)",
            "if condition then mi_addPoint(1, 2, 3, 0) end", "mi_addPoint --[[ note ]] (x, 2, 3, 0)",
        )
        blocks = [f"mi_clearPath()\n{point}\n{statement}\n{point}\nmi_startPath()" for statement in invalid]
        blocks += [f"mi_clearPath()\n{point}\nother_statement()\n{point}\nmi_startPath()",
                   f"mi_clearPath()\n{point}\nmi_startPath(1)", f"mi_clearPath()\n{point}"]
        self.source.write_text("\n".join(blocks), encoding="utf-8")

        self.assertEqual(self._inspect(), {
            "segments": [], "unmatched_point_references": 3 * len(invalid) + 4,
        })
        self.check_map.assert_not_called()

    def test_graph_only_script_has_no_coordinate_segments(self):
        self.source.write_text(f"{_graph_call(_graph())}\nmi_setGraphGoalNode(68)", encoding="utf-8")

        self.assertEqual(self._inspect(), {"segments": [], "unmatched_point_references": 0})
        self.check_map.assert_not_called()

    def test_inspection_preserves_action_flags_and_skips_geometry_for_them(self):
        self.source.write_text(
            "mi_clearPath()\nmi_addPoint(1, 2, 3, 9)\nmi_addPoint(4, 5, 6, 0)\n"
            "mi_addPoint(7, 8, 9, 4)\nmi_addPoint(7, 8, 9, 9)\nmi_startPath()",
            encoding="utf-8",
        )

        self.assertEqual(self._inspect("--check-mojin", "1")["mojin_check"], {
            "segment": 1, "map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION,
            "status": "requires_actions", "flags": [4, 9],
        })
        self.check_map.assert_not_called()

    def test_mojin_check_uses_selected_segment_and_reports_success_or_rejection(self):
        first, second = (7342.3, 6994.5, 746.84), (7345.42, 6997.33, 746.84)
        snapped = [(7342.3, 6994.5, 746.56), (7345.42, 6997.33, 746.56)]
        self.source.write_text(
            "mi_clearPath()\nmi_addPoint(0, 0, 0, 8)\nmi_startPath()\n"
            f"mi_clearPath()\nmi_addPoint({first[0]}, {first[1]}, {first[2]}, 0)\n"
            f"mi_addPoint({second[0]}, {second[1]}, {second[2]}, 0)\nmi_startPath()",
            encoding="utf-8",
        )
        self.check_map.return_value = snapped
        metadata = {"segment": 2, "map_id": MOJIN_MAP_ID, "map_version": MOJIN_MAP_VERSION}

        self.assertEqual(self._inspect("--check-mojin", "2")["mojin_check"],
                         {**metadata, "status": "walkable", "points": [list(p) for p in snapped]})
        self.check_map.assert_called_once_with((5, 6), [first, second])

        self.check_map.side_effect = ValueError("摸金地图上没有唯一的同层落点。")
        self.assertEqual(self._inspect("--check-mojin", "2")["mojin_check"],
                         {**metadata, "status": "rejected", "reason": "摸金地图上没有唯一的同层落点。"})

    def test_map_check_reports_each_leg_and_source_markers_across_segments(self):
        self.source.write_text(
            "mi_clearPath()\nmi_addPoint(1, 2, 3, 0)\nmi_addPoint(4, 5, 6, 6)\n"
            "mi_addPoint(7, 8, 9, 0)\nmi_addPoint(10, 11, 12, 5)\nmi_startPath()\n"
            "mi_clearPath()\nmi_addPoint(13, 14, 15, 6)\nmi_addPoint(16, 17, 18, 0)\n"
            "mi_addPoint(19, 20, 21, 5)\nmi_startPath()",
            encoding="utf-8",
        )
        original = self.source.read_bytes()
        with patch("macroflow.execution.ssjj_navigation_planner.navigation_query") as open_query, \
                patch("macroflow.execution.ssjj_navigation_planner._checked_leg") as check_leg:
            check_leg.side_effect = [
                [(1, 2, 3), (4, 5, 6)], NoCompleteRoute("门后路线不连通"),
                [(7, 8, 9), (8, 9, 10), (10, 11, 12)], OffMeshStart("起点不在可走地面"),
                ValueError("路段坐标无效"),
            ]
            report = self._inspect("--check-map", "100001")["map_check"]

        self.assertEqual(report, {
            "map_id": 100001, "scope": "static_geometry", "segments": [
                {"segment": 1, "point_count": 4, "door_markers": [2], "terminal_markers": [4],
                 "legs": [
                     {"from": 1, "to": 2, "status": "reachable", "path_point_count": 2},
                     {"from": 2, "to": 3, "status": "blocked", "reason": "门后路线不连通"},
                     {"from": 3, "to": 4, "status": "reachable", "path_point_count": 3},
                 ]},
                {"segment": 2, "point_count": 3, "door_markers": [1], "terminal_markers": [3],
                 "legs": [
                     {"from": 1, "to": 2, "status": "blocked", "reason": "起点不在可走地面"},
                     {"from": 2, "to": 3, "status": "blocked", "reason": "路段坐标无效"},
                 ]},
            ],
        })
        self.assertEqual(check_leg.call_count, 5)
        self.assertEqual(check_leg.call_args_list[0].args,
                         (open_query.return_value.__enter__.return_value, 100001,
                          (1.0, 2.0, 3.0), (4.0, 5.0, 6.0)))
        self.assertEqual(check_leg.call_args_list[2].args[2:], ((7.0, 8.0, 9.0), (10.0, 11.0, 12.0)))
        open_query.assert_called_once()
        self.assertEqual(open_query.call_args.args[0], 100001)
        open_query.return_value.__exit__.assert_called_once()
        self.assertEqual(self.source.read_bytes(), original)
        self.check_map.assert_not_called()

    def test_map_check_resource_failure_and_conflicting_options_have_no_json_output(self):
        self.source.write_text(
            "mi_clearPath()\nmi_addPoint(1, 2, 3, 0)\nmi_addPoint(4, 5, 6, 5)\nmi_startPath()",
            encoding="utf-8",
        )
        with patch("macroflow.execution.ssjj_navigation_planner.navigation_query") as open_query:
            open_query.side_effect = RuntimeError("地图导航资源不可用")
            for options, message in ((["--check-map", "100001"], "地图导航资源不可用"),
                                     (["--check-map", "0"], "地图编号")):
                stdout, stderr = io.StringIO(), io.StringIO()
                with self.subTest(options=options), redirect_stdout(stdout), redirect_stderr(stderr):
                    code = cli.main(["script", "inspect-zeustool-route", str(self.source), *options])
                self.assertEqual(code, 2)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn(message, stderr.getvalue())
            open_query.assert_called_once()
            stderr = io.StringIO()
            with redirect_stderr(stderr), self.assertRaises(SystemExit) as rejected:
                cli.main(["script", "inspect-zeustool-route", str(self.source),
                          "--check-map", "100001", "--check-mojin", "1"])
            self.assertEqual(rejected.exception.code, 2)
            self.assertIn("--check-map", stderr.getvalue())
            open_query.assert_called_once()

    def test_check_index_resource_and_source_limit_errors_have_no_json_output(self):
        self.source.write_text("mi_clearPath()\nmi_addPoint(1, 2, 3, 0)\nmi_startPath()", encoding="utf-8")
        self.check_map.side_effect = RuntimeError("摸金导航资源不可用。")
        for requested, message in (("0", "段"), ("2", "段"), ("1", "摸金导航资源不可用。")):
            stdout, stderr = io.StringIO(), io.StringIO()
            with self.subTest(requested=requested), redirect_stdout(stdout), redirect_stderr(stderr):
                code = cli.main(["script", "inspect-zeustool-route", str(self.source), "--check-mojin", requested])
                self.assertEqual(code, 2)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn(message, stderr.getvalue())
        self.check_map.assert_called_once_with((2,), [(1.0, 2.0, 3.0)])

        self.source.write_bytes(b" " * (1024 * 1024 + 1))
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            self.assertEqual(cli.main(["script", "inspect-zeustool-route", str(self.source)]), 2)
        self.assertIn("1 MiB", stderr.getvalue())
