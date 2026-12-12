"""Game-derived selector hierarchy without opening a client or contacting a server."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

from macroflow.execution import ssjj_room_catalog as catalog


ROOT = Path(__file__).resolve().parents[1]


class RoomGroupParentTests(unittest.TestCase):
    def test_all_nine_active_submodes_have_game_parent_names(self):
        expected = {**{mid: (4, '特殊战') for mid in range(41, 47)},
                    **{mid: (5, '个人战') for mid in range(51, 54)}}
        found = {entry.group_id: catalog.room_group_parent('competitive', entry.group_id)
                 for entry in catalog.room_entries('competitive')
                 if catalog.room_group_parent('competitive', entry.group_id) is not None}
        self.assertEqual(found, expected)

    def test_non_submodes_and_virtual_parents_do_not_add_a_selector_level(self):
        for category in ('competitive', 'challenge'):
            for entry in catalog.room_entries(category):
                values = catalog._catalog_data()['normal_modes'][str(entry.group_id)]
                if not values['sub_race_type']:
                    with self.subTest(category=category, group_id=entry.group_id):
                        self.assertIsNone(catalog.room_group_parent(category, entry.group_id))

    def test_rpg_and_invalid_categories_do_not_reuse_normal_mode_ids(self):
        for category in ('adventure', 'activity', 'missing', None):
            self.assertIsNone(catalog.room_group_parent(category, 41))
        for group_id in (None, '41', True, 41.0, 999999):
            self.assertIsNone(catalog.room_group_parent('competitive', group_id))

    def test_parent_is_available_only_in_the_requested_game_channel(self):
        self.assertEqual(catalog.room_group_parent('competitive', 41), (4, '特殊战'))
        self.assertIsNone(catalog.room_group_parent('challenge', 41))

    def test_plain_modes_do_not_rescan_room_entries(self):
        with patch.object(catalog, 'room_entries', side_effect=AssertionError('unnecessary scan')):
            self.assertIsNone(catalog.room_group_parent('competitive', 2))
            self.assertIsNone(catalog.room_group_parent('competitive', 999999))

    def test_parent_label_comes_from_exported_metadata_not_a_local_mapping(self):
        data = {'normal_modes': {'41': {'race_type': 900, 'sub_race_type': 41,
                                      'race_type_label': '资源中的父模式名称'}}}
        with patch.object(catalog, '_catalog_data', return_value=data), \
                patch.object(catalog, 'room_entries', return_value=(SimpleNamespace(group_id=41),)):
            self.assertEqual(catalog.room_group_parent('competitive', 41), (900, '资源中的父模式名称'))

    def test_hierarchy_metadata_does_not_change_normal_room_protocol_values(self):
        entry = next(entry for entry in catalog.room_entries('competitive') if entry.group_id == 41)
        settings = catalog.normal_room_settings(entry, entry.options[0][0], '')
        self.assertEqual((settings.race_type, settings.sub_race_type), (4, 41))
        self.assertEqual(settings.scene_id, entry.map_id)
        self.assertFalse(hasattr(settings, 'race_type_label'))

    def test_snapshot_identifies_the_verified_current_game_configuration(self):
        source = catalog._catalog_data()['source']
        self.assertEqual(source['manifest'], 'res_config_2f877e6a93f80fa5c107abe887cc0bc1.xml')
        self.assertEqual(source['game_data_sha256'],
                         '960916fc79f440a9973f321792fd930c099187884aaad0c2fb81779c911103b1')
        self.assertEqual(source['as_of'], '2026-11-19')


class ModeHierarchyExtractorTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # The CLI imports its sibling reader by name. A stub keeps these pure
        # metadata unit tests independent of optional AMF decoding dependencies.
        spec = spec_from_file_location('room_hierarchy_extractor', ROOT / 'tools/extract_ssjj_quick_room_catalog.py')
        cls.extractor = module_from_spec(spec)
        reader = SimpleNamespace(read_resource=lambda path: None)
        with patch.dict(sys.modules, {'refresh_warehouse_catalog': reader}):
            spec.loader.exec_module(cls.extractor)

    def settings(self, parent_name='原始特殊父名称'):
        rows = [dict(id='1', parentId='0', name='竞技'),
                dict(id='2', parentId='1', name='原始普通名称'),
                dict(id='4', parentId='1', name=parent_name),
                dict(id='41', parentId='4', name='原始子名称'),
                dict(id='9012', parentId='1', name='虚拟父A', virtual='true'),
                dict(id='9013', parentId='1', name='虚拟父B', virtual='true'),
                dict(id='70', parentId='9012', name='真实叶A'),
                dict(id='71', parentId='9013', name='真实叶B'),
                dict(id='99', parentId='99999', name='无父节点模式')]
        modes = {int(row['id']): ET.Element('mode', row) for row in rows}
        data = {'channelRule': {'1': {'mode': '2|41|70|71|99'}, '2': {'mode': ''}},
                'channel_roomRule': {},
                'channel_roomMember': {'1': {'type': '2|41|70|71|99',
                                            'datas': [{'channelType': '1', 'base': 16}]}}}
        return self.extractor.normal_mode_settings(data, modes)

    def test_real_parent_label_and_identity_are_exported_from_xml(self):
        values = self.settings()['41']
        self.assertEqual((values['race_type'], values['sub_race_type'], values['race_type_label']),
                         (4, 41, '原始特殊父名称'))
        self.assertEqual(self.settings('更新后的游戏父名')['41']['race_type_label'], '更新后的游戏父名')

    def test_virtual_parents_do_not_become_protocol_or_selector_parents(self):
        values = self.settings()
        for mode_id, name in ((70, '真实叶A'), (71, '真实叶B')):
            with self.subTest(mode_id=mode_id):
                mode = values[str(mode_id)]
                self.assertEqual((mode['race_type'], mode['sub_race_type'], mode['race_type_label']),
                                 (mode_id, 0, name))

    def test_top_level_and_missing_parent_modes_use_their_own_xml_name(self):
        values = self.settings()
        for mode_id, name in ((2, '原始普通名称'), (99, '无父节点模式')):
            with self.subTest(mode_id=mode_id):
                mode = values[str(mode_id)]
                self.assertEqual((mode['race_type'], mode['sub_race_type'], mode['race_type_label']),
                                 (mode_id, 0, name))
