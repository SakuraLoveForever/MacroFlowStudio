from contextlib import redirect_stderr, redirect_stdout
import io
import json
from pathlib import Path
import stat
import struct
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zlib

from macroflow import cli
from macroflow.execution import zeustool_routes
from macroflow.execution.zeustool_queue import inspect_zeustool_queue


def _mission_bytes(data, *, size=None, crc=None, trailer=b""):
    raw = json.dumps(data, ensure_ascii=False).encode() if isinstance(data, dict) else data
    header = struct.pack("<4sII", b"MSJ1", len(raw) if size is None else size,
                         zlib.crc32(raw) if crc is None else crc)
    mask = b"msj2026#"
    packed = header + zlib.compress(raw) + trailer
    return bytes(value ^ mask[index % len(mask)] for index, value in enumerate(packed))


class ZeusToolQueueTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.queue = root / "队列.ls2"
        self.mission = root / "mission.dat"
        self.routes = root / "自动跑图"
        self.routes.mkdir()
        self.missions = {
            "工业": {"工业1": {
                "专家4": {"eid": 1016, "aid": 2},
                "未知倍率": {"eid": 1016, "aid": 999999},
                "本体": {"eid": 1016, "aid": 0},
            }},
            "玩具": {"玩具1": {"已解锁": {"eid": 1000916, "aid": 34}}},
            "裂隙": {"星际漫游-能源核心": {
                "普通": {"eid": 1260011, "aid": 1},
                "高阶": {"eid": 1260111, "aid": 10002},
                "不明倍率": {"eid": 1260111, "aid": 1},
            }},
            "其他": {"摸金选挑战": {"挑战": {"eid": 100021, "aid": 68, "mode": 2}}},
        }
        self.mission.write_bytes(_mission_bytes(self.missions))
        self.route = self.routes / "Run_One.txt"
        self.route.write_text('error("must not run")', encoding="utf-8")

    def _rows(self, *changes):
        default = {"st": "工业", "sm": "工业1", "sh": "专家4", "ss": "[自动跑图]run_one_"}
        rows = [default | row if isinstance(row, dict) else row for row in changes or ({},)]
        self.queue.write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8-sig")

    def test_cli_resolves_each_exact_id_in_order_without_exporting_credentials(self):
        self._rows(
            {"pwd": "SECRET_PASSWORD", "account": "SECRET_ACCOUNT", "ur": 50, "sr": "0/50[3s]", "to": 0},
            {"st": "裂隙", "sm": "星际漫游-能源核心", "sh": "高阶", "sr": "待执行"},
            {"st": "其他", "sm": "摸金选挑战", "sh": "挑战"},
            {"sm": "SECRET_UNKNOWN_LABEL", "ss": "[自动跑图]missing_", "sr": "SECRET_UNKNOWN_STATUS"},
        )
        before = {f: f.read_bytes() for f in (self.queue, self.mission, self.route)}
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["workflow", "inspect-zeustool", str(self.queue)])

        self.assertEqual(code, 0)
        self.assertNotIn("SECRET_", out.getvalue())
        result = json.loads(out.getvalue())
        self.assertEqual(result["row_count"], 4)
        self.assertEqual(result["summary"], {
            "exact_adventure": 1, "known_rift": 1, "source_only": 1, "unresolved": 1,
        })
        self.assertEqual(result["room_reference_summary"], {"matched": 3, "ambiguous": 0, "missing": 0})
        rows = result["rows"]
        self.assertEqual([row["row"] for row in rows], [1, 2, 3, 4])
        self.assertEqual(rows[0]["difficulty_id"], 1016)
        self.assertEqual(rows[0]["multiple_id"], 2)
        self.assertEqual(rows[0]["macroflow"]["level_id"], 1)
        self.assertEqual(rows[0]["route"], {"status": "matched", "asset": "Run_One.txt"})
        self.assertEqual(rows[0]["room_reference"], {
            "status": "matched", "channel": "adventure", "key": "1", "map_id": 100001,
            "group": "工业区", "level": "工业区01", "difficulty": "专家", "multiplier_status": "listed",
        })
        self.assertEqual(rows[1]["macroflow"]["map_id"], 126001)
        self.assertEqual(rows[1]["macroflow"]["rank"], 2)
        self.assertEqual(rows[2]["reason"], "difficulty_not_in_macroflow")
        self.assertEqual(rows[2]["multiple_id"], 68)
        self.assertEqual(rows[2]["room_reference"], {
            "status": "matched", "channel": "activity", "key": "68:10014", "map_id": 109000,
            "group": "摸金战场2026", "level": "摸金战场2026", "difficulty": "摸金战场2026",
        })
        self.assertEqual(rows[3]["reason"], "mission_not_found")
        self.assertEqual(rows[3]["route"], {"status": "missing"})
        self.assertNotIn("room_reference", rows[3])
        self.assertEqual(rows[0]["source_schedule"], {
            "planned_runs": 50, "timeout_value": 0,
            "saved_progress": {"status": "snapshot", "displayed_runs": 0, "total_runs": 50,
                               "displayed_seconds": 3, "matches_planned_runs": True},
        })
        self.assertEqual(rows[1]["source_schedule"]["saved_progress"], {"status": "pending"})
        self.assertEqual(rows[2]["source_schedule"], {
            "planned_runs": None, "timeout_value": None, "saved_progress": {"status": "missing"},
        })
        self.assertEqual(rows[3]["source_schedule"]["saved_progress"], {"status": "unrecognized"})
        self.assertEqual({f: f.read_bytes() for f in before}, before)
        self.assertEqual(set(self.queue.parent.iterdir()), {self.queue, self.mission, self.routes})

    def test_cli_reads_exact_route_faction_from_gb18030_settings_without_exporting_credentials(self):
        self._rows({"uf": 1}, {"ss": "[自动跑图]RUN_ONE_", "uf": 0}, {"ss": "[自动跑图]other_"},
                   {"ss": "[自动跑图]no_own_"})
        settings = self.queue.with_name("ssjj_scs.ini")
        settings.write_text("[DEFAULT]\n阵营=1\npwd=SECRET_DEFAULT_PASSWORD\n"
                            "[SETTINGS]\naccount=SECRET_ACCOUNT\npwd=SECRET_PASSWORD\n"
                            "[[自动跑图]run_one_]\n阵营=1\n"
                            "[[自动跑图]run_one_]\n阵营=0\npwd=SECRET_ROUTE_PASSWORD\n"
                            "[[自动跑图]other_]\n阵营=1\n"
                            "[[自动跑图]no_own_]\n装备=0\n", encoding="gb18030")
        before = {path: path.read_bytes() for path in (self.queue, self.mission, settings, self.route)}
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["workflow", "inspect-zeustool", str(self.queue)])

        self.assertEqual(code, 0)
        self.assertNotIn("SECRET_", out.getvalue())
        rows = json.loads(out.getvalue())["rows"]
        self.assertEqual(rows[0]["source_route_faction_code"], 0)
        self.assertNotIn("source_route_faction_code", rows[1])
        self.assertEqual(rows[2]["source_route_faction_code"], 1)
        self.assertNotIn("source_route_faction_code", rows[3])
        self.assertEqual({path: path.read_bytes() for path in before}, before)

    def test_unusable_optional_route_faction_settings_keep_the_queue_preview(self):
        self._rows({"uf": 1})
        expected = inspect_zeustool_queue(self.queue)
        settings = self.queue.with_name("ssjj_scs.ini")
        for contents in (b"\xff", b"invalid settings", b"x" * (1024 * 1024 + 1),
                         "[[自动跑图]other_]\n阵营=1\n".encode("gb18030"),
                         *(f"[[自动跑图]run_one_]\n阵营={code}\n".encode("gb18030")
                           for code in ("-1", "2147483648", "1.0", "SECRET_UNKNOWN"))):
            with self.subTest(contents=contents[:45]):
                settings.write_bytes(contents)
                self.assertEqual(inspect_zeustool_queue(self.queue), expected)

    def test_cli_leaves_ambiguous_room_difficulties_unselected_and_excludes_rule_ids(self):
        self._rows({}, {"sh": "未知倍率"}, {"st": "裂隙", "sm": "星际漫游-能源核心", "sh": "高阶"})
        shared = SimpleNamespace(key="overlap", options=((1016, "相同难度编号"),))
        rule = SimpleNamespace(key="rule", options=((1260111, "相同规则编号"),))
        entries = {"adventure": (shared,), "activity": (shared,), "competitive": (rule,), "challenge": (rule,)}
        out = io.StringIO()
        with (patch("macroflow.execution.ssjj_room_catalog.room_entries", side_effect=entries.__getitem__),
              redirect_stdout(out)):
            code = cli.main(["workflow", "inspect-zeustool", str(self.queue)])

        self.assertEqual(code, 0)
        result = json.loads(out.getvalue())
        self.assertEqual(result["room_reference_summary"], {"matched": 0, "ambiguous": 2, "missing": 1})
        self.assertEqual([row["room_reference"] for row in result["rows"]], [
            {"status": "ambiguous", "matches": 2}, {"status": "ambiguous", "matches": 2}, {"status": "missing"},
        ])
        self.assertEqual([row["status"] for row in result["rows"]], ["exact_adventure", "source_only", "known_rift"])

    def test_progress_disagreement_does_not_hide_the_snapshot(self):
        max_value = 0x7fffffff
        self._rows({"ur": 0, "sr": "01/05[0s]", "to": 55},
                   {"ur": True, "sr": "5/5[7s]", "to": True},
                   {"ur": max_value, "sr": f"{max_value}/{max_value}[{max_value}s]", "to": max_value})
        rows = inspect_zeustool_queue(self.queue)["rows"]

        self.assertEqual([row["source_schedule"] for row in rows], [
            {"planned_runs": 0, "timeout_value": 55,
             "saved_progress": {"status": "snapshot", "displayed_runs": 1, "total_runs": 5,
                                "displayed_seconds": 0, "matches_planned_runs": False}},
            {"planned_runs": None, "timeout_value": None,
             "saved_progress": {"status": "snapshot", "displayed_runs": 5, "total_runs": 5,
                                "displayed_seconds": 7, "matches_planned_runs": None}},
            {"planned_runs": max_value, "timeout_value": max_value,
             "saved_progress": {"status": "snapshot", "displayed_runs": max_value, "total_runs": max_value,
                                "displayed_seconds": max_value, "matches_planned_runs": True}},
        ])

    def test_invalid_source_schedule_values_are_not_coerced_or_displayed(self):
        invalid_ints = (-1, 0x80000000, 1.0, "5", None, [])
        invalid_statuses = (None, False, [], " 待执行", "0/1[3 s]", "0/1[3s]\n", "１/２[3s]",
                            "0/0[3s]", "2/1[3s]", "0/2147483648[3s]", "0/1[2147483648s]",
                            "00000000000/1[3s]")
        self._rows(*({"ur": value, "to": value} for value in invalid_ints),
                   *({"sr": value} for value in invalid_statuses))
        rows = inspect_zeustool_queue(self.queue)["rows"]

        for row in rows:
            with self.subTest(row=row["row"]):
                expected = "missing" if row["row"] <= len(invalid_ints) else "unrecognized"
                self.assertEqual(row["source_schedule"], {
                    "planned_runs": None, "timeout_value": None, "saved_progress": {"status": expected},
                })

    def test_adventure_unlock_and_base_multipliers_are_distinct_from_unknown_multiplier(self):
        self._rows({"st": "玩具", "sm": "玩具1", "sh": "已解锁"}, {"sh": "本体"}, {"sh": "未知倍率"},
                   {"st": "裂隙", "sm": "星际漫游-能源核心", "sh": "不明倍率"})
        result = inspect_zeustool_queue(self.queue)

        self.assertEqual([row["status"] for row in result["rows"]],
                         ["exact_adventure", "exact_adventure", "source_only", "source_only"])
        self.assertEqual([row["multiple_id"] for row in result["rows"]], [34, 0, 999999, 1])
        self.assertEqual([row["reason"] for row in result["rows"][2:]], ["multiplier_not_in_macroflow"] * 2)
        # The MacroFlow unlock table is independent of the client's configured multiplier list.
        self.assertEqual([row["room_reference"].get("multiplier_status") for row in result["rows"]],
                         ["not_listed", None, "not_listed", None])

    def test_adventure_multiplier_reference_uses_the_source_difficulty_binding(self):
        self.missions["试炼"] = {"暴乱监狱": {
            "专七": {"eid": 10016, "aid": 1001603},
            "其他关卡专七": {"eid": 10016, "aid": 1002603},
            "基础": {"eid": 10016, "aid": 1},
        }}
        self.mission.write_bytes(_mission_bytes(self.missions))
        self._rows(*({"st": "试炼", "sm": "暴乱监狱", "sh": option} for option in self.missions["试炼"]["暴乱监狱"]))

        result = inspect_zeustool_queue(self.queue)

        self.assertEqual(result["summary"], {"exact_adventure": 0, "known_rift": 0, "source_only": 3, "unresolved": 0})
        self.assertEqual(result["room_reference_summary"], {"matched": 3, "ambiguous": 0, "missing": 0})
        self.assertEqual([row["room_reference"].get("multiplier_status") for row in result["rows"]],
                         ["listed", "not_listed", None])

    def test_malformed_rows_are_reported_without_using_inexact_mission_labels(self):
        self._rows(None, {"sm": ["工业1"]}, {"sh": " 专家4"})
        result = inspect_zeustool_queue(self.queue)

        self.assertEqual([row["reason"] for row in result["rows"]],
                         ["invalid_queue_row", "invalid_mission_selector", "mission_not_found"])
        self.assertEqual(result["summary"]["unresolved"], 3)
        self.assertEqual(result["room_reference_summary"], {"matched": 0, "ambiguous": 0, "missing": 0})
        self.assertFalse(any("room_reference" in row for row in result["rows"]))
        self.assertNotIn("source_schedule", result["rows"][0])
        self.assertIn("source_schedule", result["rows"][1])

    def test_checks_exact_route_names_and_reports_ambiguous_and_invalid_references(self):
        nested = self.routes / "sub"
        nested.mkdir()
        (nested / "RUN_ONE.TXT").touch()
        (nested / "prefix Run_One.txt").touch()
        self._rows({}, {"ss": "[自动跑图]Run_OneX_"}, {"ss": "[自动跑图]../Run_One_"},
                   {"ss": "[自动跑图]C:Run_One_"}, {"ss": "[自动跑图]Run_One"})
        rows = inspect_zeustool_queue(self.queue)["rows"]

        self.assertEqual([row["route"]["status"] for row in rows],
                         ["ambiguous", "missing", "invalid_reference", "invalid_reference", "invalid_reference"])
        self.assertEqual(rows[0]["route"]["matches"], 2)
        self.assertEqual(sum(row["status"] == "exact_adventure" for row in rows), 5)

    def test_skips_route_directory_and_file_reparse_points(self):
        linked_folder = self.routes / "outside"
        linked_folder.mkdir()
        (linked_folder / self.route.name).touch()
        linked_file = self.routes / "other.txt"
        linked_file.touch()
        self._rows({}, {"ss": "[自动跑图]other_"})
        real_lstat = Path.lstat

        def lstat(path):
            info = real_lstat(path)
            if path in (linked_folder, linked_file):
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info

        with patch.object(Path, "lstat", autospec=True, side_effect=lstat):
            rows = inspect_zeustool_queue(self.queue)["rows"]

        self.assertEqual([row["route"]["status"] for row in rows], ["matched", "missing"])

    def test_route_profiles_are_opt_in_and_shared_by_rows_for_the_same_file(self):
        nested = self.routes / "本地"
        nested.mkdir()
        self.route = self.route.rename(nested / self.route.name)
        self.route.write_text('error("SECRET_TEXT")\nmi_clearPath()\nmi_addPoint(1, 2, 3, 0)\nmi_startPath()\n',
                              encoding="utf-8")
        self._rows({}, {"ss": "[自动跑图]RUN_ONE_"})
        command = ["workflow", "inspect-zeustool", str(self.queue)]
        with patch.object(zeustool_routes, "_source_text", wraps=zeustool_routes._source_text) as read_script:
            default, enabled = io.StringIO(), io.StringIO()
            with redirect_stdout(default):
                self.assertEqual(cli.main(command), 0)
            read_script.assert_not_called()
            with redirect_stdout(enabled):
                self.assertEqual(cli.main(command + ["--inspect-routes"]), 0)
            read_script.assert_called_once_with(self.route.resolve())

        result = json.loads(enabled.getvalue())
        self.assertNotIn("SECRET_TEXT", enabled.getvalue())
        for row in result["rows"]:
            self.assertEqual(row["route"].pop("relative_path"), "自动跑图/本地/Run_One.txt")
            self.assertEqual(row["route"].pop("profile"), {
                "status": "read", "kind": "coordinates", "coordinate_segments": 1,
                "coordinate_points": 1, "unmatched_point_references": 0,
            })
        self.assertEqual(result, json.loads(default.getvalue()))

    def test_profile_reads_neither_ambiguous_nor_linked_route_assets(self):
        nested = self.routes / "sub"
        nested.mkdir()
        (nested / self.route.name).touch()
        linked = self.routes / "linked.txt"
        linked.touch()
        self._rows({}, {"ss": "[自动跑图]linked_"}, {"ss": "[自动跑图]../linked_"})
        real_lstat = Path.lstat

        def lstat(path):
            info = real_lstat(path)
            if path == linked:
                return SimpleNamespace(st_mode=info.st_mode, st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info

        with (patch.object(Path, "lstat", autospec=True, side_effect=lstat),
              patch.object(zeustool_routes, "_source_text") as read_script):
            result = inspect_zeustool_queue(self.queue, inspect_routes=True)
        read_script.assert_not_called()
        self.assertEqual([row["route"] for row in result["rows"]], [
            {"status": "ambiguous", "matches": 2}, {"status": "missing"}, {"status": "invalid_reference"},
        ])

    def test_profile_rechecks_indexed_file_before_reading_it(self):
        self._rows({})
        real_lstat = Path.lstat
        file_checks = 0

        def lstat(path):
            nonlocal file_checks
            info = real_lstat(path)
            if path == self.route:
                file_checks += 1
                if file_checks > 1:
                    return SimpleNamespace(st_mode=info.st_mode,
                                           st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info

        with (patch.object(Path, "lstat", autospec=True, side_effect=lstat),
              patch.object(zeustool_routes, "_source_text") as read_script):
            result = inspect_zeustool_queue(self.queue, inspect_routes=True)
        read_script.assert_not_called()
        self.assertEqual(result["rows"][0]["route"], {
            "status": "matched", "asset": "Run_One.txt", "relative_path": "自动跑图/Run_One.txt",
            "profile": {"status": "unreadable"},
        })

    def test_mojin_import_rechecks_route_after_indexing_and_refuses_a_reparse_point(self):
        self._rows({"st": "其他", "sm": "摸金选挑战", "sh": "挑战"})
        real_lstat = Path.lstat
        file_checks = 0

        def lstat(path):
            nonlocal file_checks
            info = real_lstat(path)
            if path == self.route:
                file_checks += 1
                if file_checks > 1:
                    return SimpleNamespace(st_mode=info.st_mode,
                                           st_file_attributes=stat.FILE_ATTRIBUTE_REPARSE_POINT)
            return info

        stderr, stdout = io.StringIO(), io.StringIO()
        with (patch.object(Path, "lstat", autospec=True, side_effect=lstat),
              patch.object(zeustool_routes, "_source_text") as read_script,
              redirect_stdout(stdout), redirect_stderr(stderr)):
            code = cli.main(["mojin", "import-route", str(self.queue), "--row", "1"])

        self.assertEqual((code, stdout.getvalue()), (2, ""))
        self.assertIn("无法安全读取", stderr.getvalue())
        read_script.assert_not_called()

    def test_rejects_non_arrays_invalid_json_and_duplicate_row_fields(self):
        for text in ('{}', '[', '[{"sm":"one","sm":"two"}]', '[{"ur": NaN}]'):
            with self.subTest(text=text):
                self.queue.write_text(text, encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "ZeusTool 队列"):
                    inspect_zeustool_queue(self.queue)

    def test_rejects_invalid_mission_size_crc_and_trailing_stream(self):
        self._rows()
        for value in (b"too short", _mission_bytes(self.missions, size=0),
                      _mission_bytes(self.missions, size=4 * 1024 * 1024 + 1),
                      _mission_bytes(self.missions, size=2), _mission_bytes(self.missions, crc=0),
                      _mission_bytes(self.missions, trailer=b"extra"),
                      _mission_bytes(self.missions)[:-1], _mission_bytes(self.missions)[::-1]):
            with self.subTest(size=len(value)):
                self.mission.write_bytes(value)
                with self.assertRaisesRegex(ValueError, "mission.dat"):
                    inspect_zeustool_queue(self.queue)

    def test_rejects_duplicate_and_invalid_mission_fields(self):
        self._rows()
        for raw in (b'{"a":{},"a":{}}', b'{"a":{"b":{"c":{"eid":true,"aid":0}}}}',
                    b'{"a":{"b":{"c":{"eid":1}}}}'):
            with self.subTest(raw=raw):
                self.mission.write_bytes(_mission_bytes(raw))
                with self.assertRaisesRegex(ValueError, "mission.dat"):
                    inspect_zeustool_queue(self.queue)

    def test_cli_bounds_sources_and_reports_missing_catalog(self):
        self.queue.write_bytes(b" " * (1024 * 1024 + 1))
        with self.assertRaisesRegex(ValueError, "读取限制"):
            inspect_zeustool_queue(self.queue)
        self.queue.write_text(json.dumps([{}] * 4097), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "超过 4096 条"):
            inspect_zeustool_queue(self.queue)
        self._rows()
        self.mission.unlink()
        err = io.StringIO()
        with redirect_stderr(err):
            code = cli.main(["workflow", "inspect-zeustool", str(self.queue)])
        self.assertEqual(code, 2)
        self.assertIn("mission.dat", err.getvalue())
