import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Lock
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from macroflow.core import storage
from macroflow.execution.core_upgrade import _UpgradeRefused
from macroflow.execution.rift_dispatch_client import DispatchRefused
from macroflow.services.rift_dispatch import RiftDispatchService
from macroflow.services.season_weekly import SeasonWeeklyService
from macroflow.services.warehouse import WarehouseService
from macroflow.services.workshop import WorkshopService


SECRET = 'private-account-payload'


class BackgroundDiagnosticsTests(unittest.TestCase):
    def setUp(self):
        root = Path('.tmp/background-diagnostics-tests')
        root.mkdir(parents=True, exist_ok=True)
        self.root = Path(self.enterContext(TemporaryDirectory(dir=root)))
        self.enterContext(patch.object(storage, 'BASE_DIR', self.root))

    def reports(self):
        folder = self.root / 'logs' / 'execution-failures'
        reports = []
        for path in folder.glob('*.json'):
            raw = path.read_text(encoding='utf-8')
            self.assertNotIn(SECRET, raw)
            report = json.loads(raw)
            self.assertEqual(report['format'], 'execution-failure')
            self.assertEqual(report['run_id'], path.stem)
            reports.append(report)
        return reports

    def test_warehouse_terminal_failure_preserves_error_and_saves_source(self):
        warehouse = WarehouseService.__new__(WarehouseService)
        warehouse.claim_busy = Event()
        warehouse.claim_busy.set()
        warehouse.stop_event = Event()
        error = OSError(SECRET)
        warehouse.inventory = Mock()
        warehouse.inventory.open_all.side_effect = error

        with self.assertRaises(OSError) as result:
            warehouse._execute_batch(1, 2)

        self.assertIs(result.exception, error)
        self.assertFalse(warehouse.claim_busy.is_set())
        report, = self.reports()
        self.assertEqual(report['execution_kind'], 'warehouse')
        self.assertEqual(report['events'], [])
        self.assertEqual(report['failure']['error_type'], 'OSError')
        self.assertEqual(Path(report['failure']['file']).name, 'warehouse.py')
        self.assertEqual(report['failure']['function'], '_execute_batch')

    def test_season_retry_stays_unrecorded_and_terminal_failure_saves_once(self):
        service = SeasonWeeklyService.__new__(SeasonWeeklyService)
        service.lock = Lock()
        service.running = True
        service.busy = False
        service.closed = Event()
        service.generation = 1
        service.clock = Mock(return_value=10)
        service.client = SimpleNamespace(unknown=False, phase='idle')
        service._attach = Mock(side_effect=(OSError(SECRET), ValueError(SECRET)))
        service.stop = Mock()
        service._record = Mock()

        service.tick()
        self.assertEqual(service.next_refresh, 15)
        self.assertFalse(service.busy)
        self.assertEqual(self.reports(), [])
        service.stop.assert_not_called()

        service.tick()
        self.assertFalse(service.busy)
        service.stop.assert_called_once_with()
        report, = self.reports()
        self.assertEqual(report['execution_kind'], 'season_weekly')
        self.assertEqual(report['failure']['error_type'], 'ValueError')

    def test_diagnostic_write_failure_and_cancellation_do_not_propagate(self):
        from macroflow.services.background_diagnostics import report_background_failure

        with patch.object(storage, '_write_json', side_effect=PermissionError(SECRET)) as writer:
            try:
                raise RuntimeError(SECRET)
            except RuntimeError as error:
                report_background_failure('warehouse', error)
            writer.assert_called_once()

        with patch.object(storage, '_write_json') as writer:
            try:
                raise InterruptedError(SECRET)
            except InterruptedError as error:
                report_background_failure('warehouse', error)
            writer.assert_not_called()

    def test_rift_only_records_an_unconfirmed_operation(self):
        service = RiftDispatchService.__new__(RiftDispatchService)
        service.running = True
        service.closed = Event()
        context = (1, 2)
        service.client = SimpleNamespace(
            stopped=Event(), mutation_context=Mock(return_value=context), server_now=Mock(return_value=1000),
            bridge=SimpleNamespace(pid=42), claim=Mock(side_effect=(DispatchRefused(SECRET), TimeoutError(SECRET))),
        )
        service._save = Mock()
        account = {}

        with self.assertRaises(DispatchRefused):
            service._operate(account, 'claim', 5, context=context)
        self.assertIsNone(account['pending'])
        self.assertEqual(self.reports(), [])

        with self.assertRaises(TimeoutError):
            service._operate(account, 'claim', 5, context=context)
        self.assertEqual(account['pending']['id'], 5)
        report, = self.reports()
        self.assertEqual(report['execution_kind'], 'rift_dispatch')
        self.assertEqual(report['failure']['error_type'], 'TimeoutError')

    def test_workshop_core_explicit_refusal_stays_unrecorded(self):
        service = WorkshopService.__new__(WorkshopService)
        service._lock = Lock()
        service._stopping = False
        client = Mock()
        client.run.side_effect = _UpgradeRefused(SECRET), OSError(SECRET)

        service._run_core(client, 1, object())
        self.assertEqual(self.reports(), [])
        service._run_core(client, 1, object())

        self.assertIsNone(service._client)
        self.assertIsNone(service._worker)
        report, = self.reports()
        self.assertEqual(report['execution_kind'], 'workshop')
        self.assertEqual(report['failure']['error_type'], 'OSError')
