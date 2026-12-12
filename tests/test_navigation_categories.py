from types import SimpleNamespace
import unittest
from unittest.mock import patch

from macroflow.execution import ssjj_navigation_categories as categories
from macroflow.execution.ssjj_navigation_resources import navigation_map_choices
from macroflow.execution.ssjj_room_catalog import ROOM_CHANNELS, room_entries


class NavigationCategoryTests(unittest.TestCase):
    def test_categories_are_the_game_lobby_channels_not_mission_tasks(self):
        self.assertEqual(categories.navigation_map_categories(),
                         ((None, "全部地图"), ("competitive", "竞技"), ("adventure", "冒险"),
                          ("challenge", "挑战"), ("activity", "活动")))

    def test_default_and_none_return_entire_navigation_catalogue_unchanged(self):
        self.assertIs(categories.navigation_maps_for_category(), navigation_map_choices())
        self.assertIs(categories.navigation_maps_for_category(None), navigation_map_choices())
        self.assertIn((47, "丧尸围城"), categories.navigation_maps_for_category())

    def test_each_game_channel_retains_every_map_in_game_order(self):
        canonical = dict(navigation_map_choices())
        for key, _ in ROOM_CHANNELS:
            with self.subTest(category=key):
                expected = dict.fromkeys(entry.map_id for entry in room_entries(key)
                                         if entry.map_id is not None)
                self.assertTrue(set(expected).issubset(canonical))
                self.assertEqual(categories.navigation_maps_for_category(key),
                                 tuple((mid, canonical[mid]) for mid in expected))

    def test_competitive_maps_are_present_without_zeus_mission_membership(self):
        maps = dict(categories.navigation_maps_for_category("competitive"))
        self.assertGreater(len(maps), 100)
        self.assertIn(921, maps)
        self.assertIn("沙漠", maps[921])

    def test_challenge_contains_all_game_challenge_maps(self):
        maps = dict(categories.navigation_maps_for_category("challenge"))
        self.assertTrue({47, 62, 83, 100, 119, 108200, 42, 46}.issubset(maps))
        self.assertEqual(maps[47], "丧尸围城")
        self.assertEqual(maps[62], "泰坦实验室")
        self.assertNotIn(109000, maps)

    def test_unknown_or_obsolete_task_categories_are_empty(self):
        for category in ("不存在", "工业", "海岛", "其他"):
            with self.subTest(category=category):
                self.assertEqual(categories.navigation_maps_for_category(category), ())

    def test_duplicates_rules_missing_resources_and_none_do_not_invent_maps(self):
        entries = tuple(SimpleNamespace(map_id=mid) for mid in (62, 47, 62, None, 999999))
        maps = ((47, "现有地图名称"), (62, "游戏名称"))
        with patch.object(categories, "room_entries", return_value=entries), \
                patch.object(categories, "navigation_map_choices", return_value=maps):
            self.assertEqual(categories.navigation_maps_for_category("challenge"),
                             ((62, "游戏名称"), (47, "现有地图名称")))

    def test_the_same_map_can_belong_to_several_game_channels(self):
        entries = (SimpleNamespace(map_id=47),)
        with patch.object(categories, "room_entries", return_value=entries), \
                patch.object(categories, "navigation_map_choices", return_value=((47, "地图"),)):
            self.assertEqual(categories.navigation_maps_for_category("challenge"),
                             categories.navigation_maps_for_category("competitive"))

    def test_extra_local_maps_stay_in_all_without_guessing_a_channel(self):
        maps = navigation_map_choices() + ((999999, "新增本地地图"),)
        with patch.object(categories, "navigation_map_choices", return_value=maps):
            self.assertIs(categories.navigation_maps_for_category(), maps)
            for key, _ in ROOM_CHANNELS:
                self.assertNotIn(999999, dict(categories.navigation_maps_for_category(key)))

    def test_adventure_chapter_and_map_match_the_game_names(self):
        self.assertIn((1, "工业区"), categories.navigation_map_groups("adventure"))
        maps = categories.navigation_maps_for_category("adventure", 1)
        self.assertEqual(maps[0], (100001, "工业区01"))
        self.assertEqual(len(maps), 11)
        self.assertIn((101000, "双子大厦"), maps)
        self.assertEqual(categories.navigation_map_groups("adventure", 1), ())

    def test_real_parent_modes_replace_their_leaves_at_the_root(self):
        groups = dict(categories.navigation_map_groups("competitive"))
        self.assertEqual(groups[4], "特殊战")
        self.assertEqual(groups[5], "个人战")
        self.assertEqual(groups[2], "爆破战")
        for leaf in (41, 42, 43, 44, 45, 46, 51, 52, 53):
            self.assertNotIn(leaf, groups)
        self.assertNotIn(9012, groups)
        self.assertNotIn(9013, groups)

    def test_real_submodes_are_in_game_order_and_not_invented_for_chapters(self):
        self.assertEqual(categories.navigation_map_groups("competitive", 4),
                         ((41, "特殊刀战"), (42, "狙战"), (43, "手枪战"),
                          (44, "手雷战"), (45, "霰弹战"), (46, "手枪爆头")))
        self.assertEqual(categories.navigation_map_groups("competitive", 5),
                         ((51, "普通"), (52, "个人刀战"), (53, "狙击战")))
        self.assertEqual(categories.navigation_map_groups("competitive", 2), ())
        self.assertEqual(categories.navigation_map_groups("activity", 68), ())

    def test_map_membership_is_filtered_before_deduplication(self):
        for group in (2, 3, 44):
            with self.subTest(group=group):
                maps = categories.navigation_maps_for_category("competitive", group)
                self.assertIn((921, "沙漠2025"), maps)
                expected = dict.fromkeys(e.map_id for e in room_entries("competitive")
                                         if e.group_id == group)
                self.assertEqual(tuple(mid for mid, _ in maps), tuple(expected))
        self.assertNotEqual(categories.navigation_maps_for_category("competitive", 2),
                            categories.navigation_maps_for_category("competitive", 3))

    def test_parent_mode_includes_children_in_original_map_order(self):
        expected = dict.fromkeys(e.map_id for e in room_entries("competitive")
                                 if e.group_id in (41, 42, 43, 44, 45, 46))
        maps = categories.navigation_maps_for_category("competitive", 4)
        self.assertEqual(tuple(mid for mid, _ in maps), tuple(expected))
        self.assertEqual(len(maps), len(set(mid for mid, _ in maps)))

    def test_challenge_shared_maps_remain_in_their_mode_in_each_channel(self):
        for category in ("challenge", "competitive"):
            with self.subTest(category=category):
                self.assertIn((17, "幽灵变异"), categories.navigation_map_groups(category))
                self.assertEqual(set(dict(categories.navigation_maps_for_category(category, 17))), {42, 46})

    def test_every_game_map_is_reachable_through_its_full_selector_path(self):
        for category, _ in ROOM_CHANNELS:
            with self.subTest(category=category):
                reached = set()
                for group_id, label in categories.navigation_map_groups(category):
                    self.assertIs(type(group_id), int)
                    self.assertTrue(label.strip())
                    children = categories.navigation_map_groups(category, group_id)
                    for leaf, _ in children or ((group_id, label),):
                        maps = categories.navigation_maps_for_category(category, leaf)
                        self.assertTrue(maps)
                        expected = dict.fromkeys(e.map_id for e in room_entries(category)
                                                 if e.group_id == leaf)
                        self.assertEqual(tuple(mid for mid, _ in maps), tuple(expected))
                        reached.update(mid for mid, _ in maps)
                self.assertEqual(reached, set(dict(categories.navigation_maps_for_category(category))))

    def test_unknown_group_never_falls_back_to_unfiltered_maps(self):
        for category in (None, "competitive", "adventure", "不存在"):
            with self.subTest(category=category):
                self.assertEqual(categories.navigation_maps_for_category(category, 999999), ())
        self.assertEqual(categories.navigation_map_groups(None), ())
        self.assertEqual(categories.navigation_map_groups("不存在"), ())

    def test_updated_game_entries_are_read_without_a_second_static_category_index(self):
        entries = [(SimpleNamespace(map_id=47),), (SimpleNamespace(map_id=62),)]
        with patch.object(categories, "room_entries", side_effect=entries), \
                patch.object(categories, "navigation_map_choices", return_value=((47, "A"), (62, "B"))):
            self.assertEqual(categories.navigation_maps_for_category("challenge"), ((47, "A"),))
            self.assertEqual(categories.navigation_maps_for_category("challenge"), ((62, "B"),))
