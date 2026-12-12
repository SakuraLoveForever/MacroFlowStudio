from unittest import TestCase

from macroflow.execution.ssjj_challenge_actions import (
    CREATE_AND_JOIN_ROOM, ROOM_CHANNELS, execution_blocker, room_action_error, room_entries,
)
from macroflow.execution.ssjj_room_catalog import room_entry
from macroflow.services.actions import action_defaults, action_summary


class RoomCatalogTests(TestCase):
    def test_all_four_categories_have_unique_selectable_destinations(self):
        for channel, _label in ROOM_CHANNELS:
            with self.subTest(channel=channel):
                entries = room_entries(channel)
                self.assertTrue(entries)
                self.assertEqual(len(entries), len({entry.key for entry in entries}))
                self.assertEqual(len(entries), len({entry.label for entry in entries}))
                self.assertTrue(all(entry.options for entry in entries))
                for entry in entries:
                    self.assertEqual(len(entry.options), len({label for _, label in entry.options}), entry.label)
        self.assertEqual({channel for channel, _ in ROOM_CHANNELS},
                         {'competitive', 'adventure', 'challenge', 'activity'})

    def test_known_challenge_maps_and_mojin_matching_are_in_the_catalog(self):
        choices = {entry.key: entry for entry in room_entries('challenge')}
        self.assertEqual(choices['zombie_siege'].options, ((1, '普通'), (2, '困难'), (3, '噩梦')))
        self.assertEqual({choices[key].map_id for key in ('1002:62', '1003:83', '1004:100', '1005:119', '1100:108200')},
                         {62, 83, 100, 119, 108200})
        mojin = next(entry for entry in room_entries('activity') if entry.map_id == 109000)
        self.assertFalse(mojin.accepts_password)
        self.assertIn('摸金战场', mojin.label)
        self.assertFalse(any('冒险VIP' in entry.label for entry in room_entries('activity')))

    def test_native_mode_and_chapter_groups_keep_the_original_room_identity(self):
        for channel, key, group_id, group_label, choice_label, combined_label in (
            ('competitive', '2:921', 2, '爆破战', '沙漠2025', '爆破战 · 沙漠2025'),
            ('adventure', '1', 1, '工业区', '工业区01', '工业区 · 工业区01'),
            ('challenge', 'zombie_siege', 1001, '丧尸围城', '丧尸围城', '丧尸围城'),
        ):
            with self.subTest(channel=channel, key=key):
                entry = room_entry(channel, key)
                self.assertEqual((entry.key, entry.label), (key, combined_label))
                self.assertEqual((entry.group_id, entry.group_label, entry.choice_label),
                                 (group_id, group_label, choice_label))

    def test_same_named_trial_tower_stages_share_one_chapter_with_distinct_choices(self):
        entries = [entry for entry in room_entries('adventure') if entry.group_id == 14000]
        self.assertEqual({entry.key for entry in entries}, {str(key) for key in range(1000001, 1000015)})
        self.assertEqual({entry.group_label for entry in entries}, {'试炼之塔'})
        self.assertEqual(len({entry.choice_label for entry in entries}), 14)
        self.assertTrue(all(entry.choice_label.startswith('试炼之塔') for entry in entries))

    def test_native_pages_agree_on_one_chapter_choice(self):
        entries = [entry for entry in room_entries('adventure') if entry.group_id == 1]
        self.assertEqual({entry.key for entry in entries}, {str(key) for key in range(1, 12)})
        self.assertEqual({entry.group_label for entry in entries}, {'工业区'})
        self.assertEqual(room_entry('adventure', '11').choice_label, '双子大厦')

    def test_festival_views_keep_native_categories_and_event_identity(self):
        entries = room_entries('activity')
        self.assertTrue(all(entry.group_id == int(entry.key.partition(':')[0]) for entry in entries))
        mojin = room_entry('activity', '68:10014')
        self.assertEqual((mojin.group_id, mojin.group_label, mojin.choice_label),
                         (68, '摸金战场2026', '摸金战场2026'))
        self.assertEqual({entry.group_id for entry in entries}, {68})
        neon = [entry for entry in room_entries('adventure') if entry.group_id == 66]
        self.assertEqual(len(neon), 29)
        self.assertEqual({entry.group_label for entry in neon}, {'霓虹之夜'})
        self.assertEqual(len({entry.choice_label for entry in neon}), len(neon))
        self.assertTrue(all(entry.transport == 'festival' and not entry.accepts_password for entry in neon))
        self.assertIs(room_entry('activity', '66:134001'), room_entry('adventure', '66:134001'))
        self.assertIsNone(room_entry('competitive', '66:134001'))

    def test_each_group_has_one_name_and_unique_choice_labels(self):
        for channel, _label in ROOM_CHANNELS:
            with self.subTest(channel=channel):
                entries = room_entries(channel)
                self.assertEqual(len({entry.group_id for entry in entries}),
                                 len({(entry.group_id, entry.group_label) for entry in entries}))
                self.assertEqual(len({entry.group_id for entry in entries}), len({entry.group_label for entry in entries}))
                self.assertEqual(len(entries), len({(entry.group_id, entry.choice_label) for entry in entries}))
                self.assertTrue(all(entry.group_label.strip() and entry.choice_label.strip() for entry in entries))

    def test_validation_checks_category_destination_and_real_option_membership(self):
        normal = action_defaults(CREATE_AND_JOIN_ROOM)
        self.assertFalse(room_action_error(normal))
        self.assertTrue(room_action_error({**normal, 'channel': 'adventure'}))
        self.assertTrue(room_action_error({**normal, 'difficulty': 99}))
        adventure = room_entries('adventure')[0]
        action = {**normal, 'channel': 'adventure', 'mode': adventure.key,
                  'difficulty': adventure.options[0][0]}
        self.assertFalse(room_action_error(action))
        self.assertIn(adventure.label, action_summary(action)[1])
        self.assertEqual(execution_blocker(CREATE_AND_JOIN_ROOM, action=action), '')

    def test_difficulty_labels_use_the_named_game_configuration(self):
        adventure = {key: label for entry in room_entries('adventure') for key, label in entry.options}
        activity = {key: label for category in ('adventure', 'activity') for entry in room_entries(category)
                    if entry.transport == 'festival' for key, label in entry.options}
        self.assertEqual(adventure[1000919], '飞升')
        self.assertEqual(adventure[1000917], '大师')
        self.assertEqual(adventure[4105], '剧情')
        self.assertIn('大师', activity[1340017])
