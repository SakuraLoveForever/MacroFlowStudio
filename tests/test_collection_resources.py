"""Current lobby resource manifest selects a hash-addressed cache, not IE leftovers."""
import hashlib
import io
import json
from pathlib import Path
import tempfile
import multiprocessing
import threading
import time
import unittest
import zlib
from unittest.mock import Mock,patch
from macroflow.execution.collection_catalog import load_catalog
from tests.test_collection_catalog import tables


def resource_bytes(data):
    import pyamf
    body = bytearray(zlib.compress(zlib.compress(pyamf.encode(data, encoding=pyamf.AMF3).getvalue())))
    for index, offset in enumerate(range(91, len(body), 1024)):
        body[offset] ^= b'3.1415'[5 - index % 6]
    return bytes(body)


def slow_resource_worker(paths, source, destination, connection):
    Path(destination).write_text('decoding', encoding='utf-8')
    time.sleep(30)

class CollectionResourceTests(unittest.TestCase):
    def fixture(self,folder):
        root=Path(folder);(root/'Lobby').mkdir()
        data=resource_bytes(tables());other=resource_bytes({})
        names=[f'GameData_{hashlib.md5(data).hexdigest()}.bin',f'GameDataOther_{hashlib.md5(other).hexdigest()}.bin']
        xml=('<root>'+''.join(f'<{tag} url="template/{name}" md5="{hashlib.md5(body).hexdigest()}" size="{len(body)}"/>' for tag,name,body in zip(('gameDataBin','gameDataOtherBin'),names,(data,other)))+'</root>').encode()
        config=f'res_config_{hashlib.md5(xml).hexdigest()}.xml'
        (root/'Lobby/paras.dat').write_text(json.dumps(dict(resurl='http://cdn.4399ssjj.com/s1/',resConfigFileName=config)),encoding='utf-8')
        resources={f'https://cdn.4399ssjj.com/s1/config/{config}':xml,**{f'https://cdn.4399ssjj.com/s1/template/{name}':body for name,body in zip(names,(data,other))}}
        fetch=Mock(side_effect=lambda url,**kw:io.BytesIO(resources[url]))
        return root,resources,fetch,names

    def test_default_load_binds_lobby_manifest_and_reuses_validated_hash_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root,res,fetch,names=self.fixture(folder)
            with patch('psutil.Process',return_value=Mock(exe=lambda:str(root/'Lobby/hall.exe'))):
                catalog=load_catalog(pid=123,cache_dir=root/'cache',opener=fetch)
                self.assertEqual(len(catalog.favorites),4);self.assertEqual(fetch.call_count,3)
                load_catalog(pid=123,cache_dir=root/'cache',opener=fetch)
                self.assertEqual(fetch.call_count,3)
                self.assertTrue(all((root/'cache'/name).exists() for name in names))
                self.assertTrue(all(k.startswith('https://') for k in res))

    def test_download_hash_failure_is_not_cached_or_used(self):
        with tempfile.TemporaryDirectory() as folder:
            root,res,fetch,names=self.fixture(folder)
            data_url=next(k for k in res if k.endswith(names[0]));res[data_url]=b'wrong body'
            with patch('psutil.Process',return_value=Mock(exe=lambda:str(root/'Lobby/hall.exe'))):
                with self.assertRaises(ValueError):load_catalog(pid=123,cache_dir=root/'cache',opener=fetch)
            self.assertFalse((root/'cache'/names[0]).exists())

    def test_corrupt_existing_cache_is_rejected_instead_of_using_older_data(self):
        with tempfile.TemporaryDirectory() as folder:
            root,res,fetch,names=self.fixture(folder);(root/'cache').mkdir();(root/'cache'/names[0]).write_bytes(b'bad')
            with patch('psutil.Process',return_value=Mock(exe=lambda:str(root/'Lobby/hall.exe'))):
                with self.assertRaises(ValueError):load_catalog(pid=123,cache_dir=root/'cache',opener=fetch)
            self.assertEqual(fetch.call_count,1)


class CollectionDerivedCacheTests(unittest.TestCase):
    def resource(self, root, data):
        raw = resource_bytes(data)
        path = root / f'GameData_{hashlib.md5(raw).hexdigest()}.bin'
        path.write_bytes(raw)
        return path

    def test_hot_catalog_reuses_six_table_cache_without_decoding_or_account_state(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = tables()
            data['unrelated_table'] = {'uid': 987654}
            path = self.resource(root, data)
            cold = load_catalog(paths=[path])
            self.assertEqual(len(cold.favorites), 4)
            with patch('macroflow.execution.collection_catalog.read_resource', side_effect=AssertionError('hot cache decoded AMF')):
                hot = load_catalog(paths=[path])
            self.assertEqual(hot.source, {str(path.resolve()): hashlib.sha256(path.read_bytes()).hexdigest()})
            self.assertEqual(hot.by_id[1]['recipe']['inputs'], [(3, 900, 5)])
            stored = json.loads(next(root.glob('collection-catalog-*.json')).read_text('utf-8'))
            self.assertEqual(set(stored['tables']), set(tables()))
            self.assertNotIn('active', stored)
            self.assertNotIn('uid', stored)

    def test_new_source_hash_gets_new_recipe_and_corrupt_source_never_uses_hot_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            load_catalog(paths=[path])
            data = tables()
            data['storage_exchange']['1']['inputItems'][0]['amount'] = 9
            changed = self.resource(root, data)
            self.assertEqual(load_catalog(paths=[changed]).by_id[1]['recipe']['inputs'], [(3, 900, 9)])
            path.write_bytes(b'corrupt')
            with self.assertRaisesRegex(ValueError, '哈希'):
                load_catalog(paths=[path])

    def test_invalid_derived_source_is_rejected_without_old_resource_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            load_catalog(paths=[path])
            cache = next(root.glob('collection-catalog-*.json'))
            data = json.loads(cache.read_text('utf-8'))
            data['source'] = {'other-resource': 'other-digest'}
            cache.write_text(json.dumps(data), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, '来源'):
                load_catalog(paths=[path])

    def test_cancelled_decode_terminates_child_and_removes_unpublished_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            stopped, children, errors = threading.Event(), [], []
            spawn = multiprocessing.get_context('spawn')
            native_process = spawn.Process
            def process(**kwargs):
                kwargs['target'] = slow_resource_worker
                child = native_process(**kwargs)
                children.append(child)
                return child
            def load():
                try:
                    load_catalog(paths=[path], stopped=stopped)
                except BaseException as error:
                    errors.append(error)
            with patch.object(spawn, 'Process', side_effect=process), patch(
                    'macroflow.execution.collection_catalog.multiprocessing.get_context', return_value=spawn):
                worker = threading.Thread(target=load)
                worker.start()
                try:
                    deadline = time.monotonic() + 5
                    while time.monotonic() < deadline and worker.is_alive():
                        if any(candidate.stat().st_size for candidate in root.glob('*.tmp')):
                            break
                        time.sleep(.01)
                    self.assertTrue(children, 'decoder child was not started')
                finally:
                    stopped.set()
                    worker.join(3)
            self.assertFalse(worker.is_alive())
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], InterruptedError)
            self.assertEqual(list(root.glob('collection-catalog-*')), [])
            self.assertEqual(list(root.glob('*.tmp')), [])
            self.assertEqual(multiprocessing.active_children(), [])

    def test_child_decode_failure_is_reported_without_publishing_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            raw = b'valid hash but not a resource'
            path = root / f'GameData_{hashlib.md5(raw).hexdigest()}.bin'
            path.write_bytes(raw)
            with self.assertRaisesRegex(RuntimeError, '解析'):
                load_catalog(paths=[path])
            self.assertEqual(list(root.glob('collection-catalog-*')), [])
            self.assertEqual(list(root.glob('*.tmp')), [])

    def test_stop_during_hot_cache_read_does_not_publish_catalog(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            load_catalog(paths=[path])
            stopped = threading.Event()
            native_read = Path.read_text
            def read(candidate, *args, **kwargs):
                result = native_read(candidate, *args, **kwargs)
                if candidate.name.startswith('collection-catalog-'):
                    stopped.set()
                return result
            with patch.object(Path, 'read_text', read):
                with self.assertRaises(InterruptedError):
                    load_catalog(paths=[path], stopped=stopped)

    def test_native_abort_is_retried_once_and_can_publish_valid_catalog(self):
        from macroflow.execution import collection_catalog as module
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            native_decode = module._decode_catalog_process
            calls = []
            def decode(*args):
                calls.append(args)
                return -1073740791 if len(calls) == 1 else native_decode(*args)
            with patch.object(module, '_decode_catalog_process', side_effect=decode), patch.object(module.time, 'sleep'):
                result = load_catalog(paths=[path])
            self.assertIn(1, result.by_id)
            self.assertEqual(len(calls), 2)
            self.assertEqual(len(list(root.glob('collection-catalog-*'))), 1)
            self.assertEqual(list(root.glob('*.tmp')), [])

    def test_repeated_native_abort_reports_status_without_publishing(self):
        from macroflow.execution import collection_catalog as module
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            with patch.object(module, '_decode_catalog_process', return_value=3221226505) as decode, patch.object(module.time, 'sleep'):
                with self.assertRaisesRegex(RuntimeError, '0xC0000409.*内存'):
                    load_catalog(paths=[path])
            self.assertEqual(decode.call_count, 2)
            self.assertEqual(list(root.glob('collection-catalog-*')), [])
            self.assertEqual(list(root.glob('*.tmp')), [])

    def test_unrelated_exit_and_normal_decode_error_are_not_retried(self):
        from macroflow.execution import collection_catalog as module
        for result in (7, RuntimeError('藏品资源解析失败：ValueError: invalid AMF3')):
            with self.subTest(result=result), tempfile.TemporaryDirectory() as folder:
                root = Path(folder)
                path = self.resource(root, tables())
                options = {'side_effect': result} if isinstance(result, Exception) else {'return_value': result}
                with patch.object(module, '_decode_catalog_process', **options) as decode:
                    with self.assertRaises(RuntimeError):
                        load_catalog(paths=[path])
                self.assertEqual(decode.call_count, 1)
                self.assertEqual(list(root.glob('collection-catalog-*')), [])
                self.assertEqual(list(root.glob('*.tmp')), [])

    def test_stop_during_abort_backoff_prevents_second_child(self):
        from macroflow.execution import collection_catalog as module
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            path = self.resource(root, tables())
            stopped = threading.Event()
            with patch.object(module, '_decode_catalog_process', return_value=-1073740791) as decode, patch.object(stopped, 'wait', side_effect=lambda timeout: stopped.set()):
                with self.assertRaises(InterruptedError):
                    load_catalog(paths=[path], stopped=stopped)
            self.assertEqual(decode.call_count, 1)
            self.assertEqual(list(root.glob('collection-catalog-*')), [])
            self.assertEqual(list(root.glob('*.tmp')), [])

    def test_pipe_eof_captures_joined_exit_status_and_closes_process(self):
        from macroflow.execution import collection_catalog as module
        context = Mock()
        parent, child, process = Mock(), Mock(), Mock()
        context.Pipe.return_value = parent, child
        context.Process.return_value = process
        parent.recv.side_effect = EOFError
        process.is_alive.return_value = False
        process.exitcode = -1073740791
        with patch.object(module.multiprocessing, 'get_context', return_value=context):
            result = module._decode_catalog_process([], {}, 'unused', None)
        self.assertEqual(result, -1073740791)
        process.join.assert_called()
        process.close.assert_called_once_with()
        parent.close.assert_called_once_with()
