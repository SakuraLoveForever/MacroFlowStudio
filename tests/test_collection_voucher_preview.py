"""Offline import/preview boundary; no game or current account reads."""
import copy
import json
import tempfile
from pathlib import Path
import unittest
from macroflow.core.collection_voucher_preview import CollectionVoucherPreview, load_snapshot


def fixture():
    return {'format': 'macroflow.collection-vouchers.v1',
            'account': 'sample-account', 'captured_at': 1800000000,
            'recipe_source': 'user supplied current recipe table',
            'inventory_source': 'user supplied inventory export',
            'recipes': [dict(favorite_id=1, name='A专家凭证', recipe_id=10,
                target_tid=101, input_tid=100, input_amount=10, input_name='通用碎片',
                chapter_id=2, chapter='示例章', chapter_order=1, tier_id=1,
                tier='专家凭证', tier_order=1, order=1, starts_at=0,
                ends_at=4100000000, root_tid=100)],
            'amounts': {'100': 10}, 'active': [], 'pending': None}


class CollectionVoucherPreviewTests(unittest.TestCase):
    def test_new_plugin_does_not_use_historical_catalog_or_claim_live_verification(self):
        model = CollectionVoucherPreview(clock=lambda: 1800000010)
        state = model.snapshot()
        self.assertFalse(state['loaded'])
        self.assertFalse(state['can_execute'])
        self.assertIn('未导入', state['status'])
        self.assertEqual(state['rows'], [])

    def test_imported_snapshot_preview_is_read_only_and_labels_source_and_age(self):
        data = fixture(); before = copy.deepcopy(data)
        model = CollectionVoucherPreview(clock=lambda: 1800000010)
        model.import_data(data)
        state = model.snapshot()
        self.assertEqual(data, before)
        self.assertEqual(state['action']['kind'], 'compose')
        self.assertEqual(state['age_seconds'], 10)
        self.assertFalse(state['can_execute'])
        self.assertIn('未核实', state['status'])
        self.assertIn('sample-account', state['provenance'])
        self.assertIn(data['recipe_source'], state['provenance'])
        self.assertEqual(state['rows'][0][:2], ('示例章 · 专家凭证', '0 / 1'))

    def test_existing_voucher_activation_and_pending_confirmation_boundary(self):
        data = fixture(); data['amounts'] = {'101': 1}
        model = CollectionVoucherPreview(clock=lambda: 1800000010)
        model.import_data(data)
        self.assertEqual(model.snapshot()['action']['kind'], 'activate')
        data['pending'] = {'kind': 'compose', 'recipe_id': 10}
        model.import_data(data)
        self.assertIsNone(model.snapshot()['action'])
        self.assertIn('未确认', model.snapshot()['next_step'])

    def test_file_import_validates_before_replacing_current_snapshot(self):
        model = CollectionVoucherPreview(clock=lambda: 1800000010)
        model.import_data(fixture())
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'export.json'; path.write_text('{bad', encoding='utf8')
            with self.assertRaises(ValueError): model.import_file(path)
        self.assertEqual(model.snapshot()['account'], 'sample-account')

    def test_invalid_counts_sources_recipe_ids_and_graphs_rejected(self):
        cases = []
        for key, value in [('amounts', {'100': -1}), ('amounts', {'100': True}),
                           ('account', ''), ('captured_at', float('nan')), ('captured_at', 1e100),
                           ('recipe_source', ''), ('recipes', [])]:
            data = fixture(); data[key] = value; cases.append(data)
        data = fixture(); data['recipes'] *= 2; cases.append(data)
        data = fixture(); data['recipes'][0]['input_amount'] = 0; cases.append(data)
        data = fixture(); data['recipes'][0]['root_tid'] = 999; cases.append(data)
        for data in cases:
            with self.subTest(data=data):
                with self.assertRaises(ValueError): load_snapshot(data)

    def test_later_input_mutation_does_not_change_loaded_preview(self):
        data = fixture(); model = CollectionVoucherPreview(clock=lambda: 1800000010)
        model.import_data(data); data['amounts']['100'] = 0
        self.assertEqual(model.snapshot()['action']['kind'], 'compose')
        state = model.snapshot(); state['action']['recipe']['input_amount'] = 999
        self.assertEqual(model.snapshot()['action']['recipe']['input_amount'], 10)


if __name__ == '__main__': unittest.main()
