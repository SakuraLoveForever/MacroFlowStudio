"""Test the request-only catalog workflow against a local HTTP/1.1 server."""

import builtins
from contextlib import contextmanager, redirect_stderr, redirect_stdout
from hashlib import md5
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.util import resolve_name
import io
import json
from pathlib import Path
import ssl
import tempfile
from threading import Thread
import unittest
from unittest.mock import patch
import zlib

from macroflow import cli
from macroflow.core import storage
from macroflow.execution import lobby_artifact_essence as catalog


def _catalog_body():
    body = bytearray(zlib.compress('''<groups><group><btnIndex>神器精华免费领</btnIndex>
        <isTabShow>2</isTabShow><activity>17|28|17</activity></group></groups>'''.encode()))
    if len(body) > 91:
        body[91] ^= ord('5')
    return bytes(body)


@contextmanager
def _fixture(*, close=False, failure=None):
    body = b'bad compressed data' if failure == 'decode_catalog' else _catalog_body()
    digest = md5(body).hexdigest()
    manifest = f'<config><activityListXML url="config/activityList_{digest}.xml"/></config>'.encode()
    if failure == 'parse_manifest':
        manifest = b'<config>'
    version = md5(manifest).hexdigest()
    files = {f'/res_config_{version}.xml': manifest, f'/activityList_{digest}.xml': body}
    requests = []

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        wbufsize = -1

        def do_GET(self):
            requests.append((self.path, self.client_address))
            payload = files[self.path]
            status = 200
            if self.path.startswith('/activityList_'):
                if failure in ('http', 'truncated_http'):
                    status = 503
                elif failure == 'integrity':
                    payload = b'incorrect bytes'
            truncated = status == 503 and failure == 'truncated_http'
            if truncated:
                payload = b'x'
            self.send_response(status)
            self.send_header('Content-Length', '100' if truncated else str(len(payload)))
            if close or truncated:
                self.send_header('Connection', 'close')
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_args):
            pass

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        worker = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.01}, daemon=True)
        worker.start()
        try:
            with patch.object(catalog, 'CDN', f'http://127.0.0.1:{server.server_port}/'):
                yield version, requests
        finally:
            server.shutdown()
            worker.join()


class ArtifactCatalogCliTests(unittest.TestCase):
    def run_catalog(self, version, *options):
        output, trace = io.StringIO(), io.StringIO()
        original_import = builtins.__import__

        def import_without_desktop(name, globals=None, locals=None, fromlist=(), level=0):
            target = resolve_name('.' * level + name, globals['__package__']) if level else name
            if target.startswith(('macroflow.services.playback', 'macroflow.ui.qt', 'macroflow.execution.player')):
                self.fail(f'request-only command imported {target}')
            return original_import(name, globals, locals, fromlist, level)

        with (redirect_stdout(output), redirect_stderr(trace),
              patch.object(builtins, '__import__', import_without_desktop),
              patch('multiprocessing.get_context', side_effect=AssertionError('child process requested'))):
            status = cli.main(['workflow', 'artifact-catalog', version, *options])
        return status, output.getvalue(), [json.loads(line) for line in trace.getvalue().splitlines()]

    def test_fetch_reuses_connection_and_preserves_result(self):
        with _fixture() as (version, requests):
            status, result, trace = self.run_catalog(version)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(result), {'version': version, 'candidate_ids': [28, 17]})
        self.assertEqual([entry['step'] for entry in trace], [
            'download_manifest', 'parse_manifest', 'download_catalog', 'decode_catalog',
        ])
        self.assertEqual(len(requests), 2)
        self.assertEqual(requests[0][1], requests[1][1])
        self.assertTrue(all(entry['ok'] and entry['elapsed_ms'] >= 0 for entry in trace))

    def test_fetch_reconnects_when_manifest_response_closes_connection(self):
        with _fixture(close=True) as (version, requests):
            status, result, _trace = self.run_catalog(version)
        self.assertEqual(status, 0)
        self.assertEqual(json.loads(result)['candidate_ids'], [28, 17])
        self.assertEqual(len(requests), 2)
        self.assertNotEqual(requests[0][1], requests[1][1])

    def test_tls_context_is_reused_with_certificate_and_hostname_verification(self):
        catalog._tls_context.cache_clear()
        self.addCleanup(catalog._tls_context.cache_clear)
        with patch.object(ssl, 'create_default_context', wraps=ssl.create_default_context) as create:
            context = catalog._tls_context()
            self.assertIs(context, catalog._tls_context())
        create.assert_called_once_with()
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(context.check_hostname)

    def test_tls_setup_failure_reports_download_manifest(self):
        with patch.object(catalog, 'HTTPSConnection', side_effect=ssl.SSLError('TLS setup failed')):
            status, output, trace = self.run_catalog('0' * 32)
        self.assertEqual(status, 1)
        self.assertEqual(output, '')
        self.assertEqual(len(trace), 1)
        self.assertEqual(trace[0]['step'], 'download_manifest')
        self.assertEqual(trace[0]['error_type'], 'SSLError')
        self.assertIn('TLS setup failed', trace[0]['error'])

    def test_shared_catalog_cache_keeps_existing_results(self):
        catalog._load_artifact_candidates.cache_clear()
        self.addCleanup(catalog._load_artifact_candidates.cache_clear)
        with _fixture() as (version, requests):
            self.assertEqual(catalog._load_artifact_candidates(version), (28, 17))
            self.assertEqual(catalog._load_artifact_candidates(version), (28, 17))
        self.assertEqual(len(requests), 2)

    def test_failed_step_contains_actual_source_location(self):
        for failure, step, error_type, function, message, request_count in (
            ('http', 'download_catalog', 'HTTPException', '_load_resource', 'HTTP 503', 2),
            ('integrity', 'download_catalog', 'ValueError', '_load_resource', '校验失败', 2),
            ('parse_manifest', 'parse_manifest', 'ParseError', 'fetch_artifact_candidates', '', 1),
            ('decode_catalog', 'decode_catalog', 'error', 'fetch_artifact_candidates', '', 2),
        ):
            with self.subTest(failure=failure), _fixture(failure=failure) as (version, requests):
                status, output, trace = self.run_catalog(version)
                location = trace[-1]
                self.assertEqual(status, 1)
                self.assertEqual(output, '')
                self.assertEqual(len(requests), request_count)
                self.assertEqual(location['step'], step)
                self.assertFalse(location['ok'])
                self.assertEqual(location['error_type'], error_type)
                self.assertIn(message, location['error'])
                self.assertEqual(location['function'], function)
                self.assertEqual(Path(location['file']).resolve(), Path(catalog.__file__).resolve())
                source = Path(location['file']).read_text(encoding='utf-8').splitlines()
                expected_source = {'http': 'response.status', 'integrity': '校验失败',
                                   'parse_manifest': 'ET.fromstring', 'decode_catalog': 'zlib.decompress'}[failure]
                self.assertIn(expected_source, source[location['line'] - 1])

    def test_save_logs_records_failed_step(self):
        work = Path('.tmp/cli-artifact-catalog/tests')
        work.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=work) as directory, patch.object(storage, 'BASE_DIR', Path(directory)):
            with _fixture(failure='http') as (version, _requests):
                status, _output, trace = self.run_catalog(version, '--save-logs')
            self.assertEqual(status, 1)
            logs = list((Path(directory) / 'logs' / 'artifact-catalog').glob('*.jsonl'))
            self.assertEqual(len(logs), 1)
            self.assertEqual(logs[0].stem, trace[-1]['run_id'])
            self.assertEqual([json.loads(line) for line in logs[0].read_text(encoding='utf-8').splitlines()], trace)

    def test_http_status_survives_truncated_error_body(self):
        with _fixture(failure='truncated_http') as (version, _requests):
            status, output, trace = self.run_catalog(version)
        self.assertEqual(status, 1)
        self.assertEqual(output, '')
        self.assertEqual(trace[-1]['step'], 'download_catalog')
        self.assertEqual(trace[-1]['error'], 'HTTP 503')

    def test_invalid_version_is_rejected_before_requests(self):
        with _fixture() as (_version, requests), redirect_stderr(io.StringIO()) as error:
            with self.assertRaises(SystemExit) as exc:
                cli.main(['workflow', 'artifact-catalog', '../invalid'])
        self.assertEqual(exc.exception.code, 2)
        self.assertIn('32 位', error.getvalue())
        self.assertEqual(requests, [])
