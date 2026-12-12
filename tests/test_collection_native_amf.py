"""Native extraction stays confined to the cold, hash-bound six-table worker."""
import hashlib
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch
import zlib

from macroflow.execution import collection_catalog as catalog
from tests.test_collection_catalog import tables
from tests.test_collection_resources import resource_bytes


class CollectionNativePipelineTests(unittest.TestCase):
    def resource(self, root, data):
        raw = resource_bytes(data)
        path = root / f'GameData_{hashlib.md5(raw).hexdigest()}.bin'
        path.write_bytes(raw)
        return path

    def worker(self, paths, destination):
        source = {str(path): catalog._verified_resource(path)[1] for path in paths}
        connection = Mock()
        catalog._decode_catalog_worker([str(path) for path in paths], source,
                                       str(destination), connection)
        connection.close.assert_called_once_with()
        return source, connection.send.call_args.args[0]

    def test_cold_worker_uses_native_instead_of_complete_python_decoder(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = tables()
            data['unrelated_table'] = {'private_field': 'not projected'}
            path = self.resource(root, data)
            destination = root / 'catalog.json'
            with patch.object(catalog, 'read_resource', side_effect=AssertionError('complete decoder used')):
                source, error = self.worker([path], destination)
            self.assertIsNone(error)
            payload = json.loads(destination.read_text('utf-8'))
            self.assertEqual(payload['source'], source)
            self.assertEqual(payload['tables'], json.loads(json.dumps(tables())))

    def test_missing_native_reports_build_step_without_slow_fallback_or_output(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            destination = root / 'catalog.json'
            with patch.dict('sys.modules', {'_macroflow_amf': None}), patch.object(
                    catalog, 'read_resource', side_effect=AssertionError('slow fallback used')):
                _, error = self.worker([path], destination)
            self.assertIn('tools/build_native_amf.ps1', error)
            self.assertFalse(destination.exists())

    def test_split_resources_cold_and_warm_keep_cache_v1_and_never_import_native_on_warm(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = tables()
            first = self.resource(root, {name: rows for name, rows in data.items() if name != 'storage_exchange'})
            second = self.resource(root, {'storage_exchange': data['storage_exchange']})
            cold = catalog.load_catalog(paths=[first, second])
            with patch.dict('sys.modules', {'_macroflow_amf': None}), patch.object(
                    catalog, 'read_resource', side_effect=AssertionError('warm decoded AMF')):
                warm = catalog.load_catalog(paths=[first, second])
            self.assertEqual(cold.favorites, warm.favorites)
            self.assertEqual(cold.directories, warm.directories)
            self.assertEqual(cold.classifications, warm.classifications)
            self.assertEqual(cold.source, warm.source)
            cache, = root.glob('collection-catalog-v1-*.json')
            payload = json.loads(cache.read_text('utf-8'))
            self.assertEqual(payload['tables'], json.loads(json.dumps(data)))

    def test_complete_resource_api_still_returns_unselected_tables(self):
        with tempfile.TemporaryDirectory() as folder:
            path = self.resource(Path(folder), {'unrelated_table': {'value': 7}})
            with patch.dict('sys.modules', {'_macroflow_amf': None}):
                data, digest = catalog.read_resource(path)
            self.assertEqual(data['unrelated_table']['value'], 7)
            self.assertEqual(digest, hashlib.sha256(path.read_bytes()).hexdigest())

    def test_hash_valid_invalid_amf_is_reported_without_publishing_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = zlib.compress(zlib.compress(b'\xff'))
            path = root / f'GameData_{hashlib.md5(raw).hexdigest()}.bin'
            path.write_bytes(raw)
            with self.assertRaisesRegex(RuntimeError, 'AMF3'):
                catalog.load_catalog(paths=[path])
            self.assertEqual(list(root.glob('collection-catalog-*')), [])
            self.assertEqual(list(root.glob('*.tmp')), [])

    def test_worker_rejects_source_change_before_native_extraction(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            destination = root / 'catalog.json'
            connection = Mock()
            catalog._decode_catalog_worker([str(path)], {str(path): 'different-digest'},
                                           str(destination), connection)
            self.assertIn('内容已变化', connection.send.call_args.args[0])
            self.assertFalse(destination.exists())
            connection.close.assert_called_once_with()

    def test_missing_table_does_not_publish_incomplete_native_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, {'rpg_favorite': {}})
            with self.assertRaisesRegex(ValueError, '配置表缺失'):
                catalog.load_catalog(paths=[path])
            self.assertEqual(list(root.glob('collection-catalog-*')), [])
            self.assertEqual(list(root.glob('*.tmp')), [])


class NativeAmfValueTests(unittest.TestCase):
    def native(self, payload):
        return json.loads(importlib.import_module('_macroflow_amf').extract_tables(payload, ['t']))

    def test_scalar_types_unicode_and_empty_values(self):
        payload = bytes([10,11,1,3,116,9,15,1,4,255,255,255,255,3,2,5,63,248,0,0,0,0,0,0,6,7,228,184,173,9,1,1,10,1,1,1])
        actual = self.native(payload)
        self.assertEqual(actual, {'t': [-1, True, False, 1.5, '中', [], {}]})
        self.assertIs(type(actual['t'][0]), int)
        self.assertIs(type(actual['t'][3]), float)

    def test_shared_object_string_and_trait_references(self):
        payload = bytes([10,11,1,3,116,9,7,1,10,1,3,120,6,3,122,1,10,4,10,1,2,6,4,1,1])
        self.assertEqual(self.native(payload), {'t': [{'x':'z'}, {'x':'z'}, {'x':'z'}]})

    def test_truncated_invalid_unsupported_and_cyclic_values_raise_valueerror(self):
        payload = bytes([10,11,1,3,116,9,3,1,6,7,228,184,173,1])
        self.assertEqual(self.native(payload), {'t': ['中']})
        invalid = [payload[:index] for index in range(len(payload))]
        invalid += [b'\xff', payload+b'\x00', bytes([10,11,1,3,116,10,126,1]),
                    bytes([10,11,1,3,116,6,3,255,1]), bytes([10,11,1,3,116,0,1]),
                    bytes([10,11,1,3,116,12,3,42,1]), bytes([10,11,1,3,116,10,0,1]),
                    bytes([10,11,1,3,116,5,127,248,0,0,0,0,0,0,1]), bytes([10,3,3,84])]
        for value in invalid:
            with self.subTest(value=value), self.assertRaises(ValueError):
                self.native(value)

    def test_boundary_accepts_bytes_and_string_names_only(self):
        native = importlib.import_module('_macroflow_amf')
        with self.assertRaises(TypeError):
            native.extract_tables('path.bin', ['t'])
        with self.assertRaises(TypeError):
            native.extract_tables(bytes([10,11,1,1]), [3])


if __name__ == '__main__':
    unittest.main()
