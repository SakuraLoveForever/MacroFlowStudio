from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from threading import Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.execution.workshop_power import PendingPower, PowerRefused, PowerState, PowerUnavailable, PowerUncertain
from macroflow.services import workshop
from macroflow.services.workshop import WorkshopService


class HeldClient:
    def __init__(self, warehouse):
        self.warehouse = warehouse
        self.stopped = Event()
        self.entered = Event()
        self.resume = Event()
        self.login = object()
        self.calls = []
        self.error = None

    def login_context(self):
        return self.login

    def run(self, core_type, *, progress, expected_login):
        self.calls.append((core_type, expected_login))
        self.entered.set()
        if not self.resume.wait(2):
            raise RuntimeError('test did not release the upgrade')
        if self.error is not None:
            raise self.error
        if self.stopped.is_set():
            raise InterruptedError('已停止核心升级')
        progress(object())
        return 1

    def stop(self):
        self.stopped.set()


class WorkshopTests(unittest.TestCase):
    def setUp(self):
        self.warehouse = object()
        self.client = HeldClient(self.warehouse)
        factory = patch('macroflow.services.workshop.CoreUpgradeClient', return_value=self.client)
        self.factory = factory.start()
        self.addCleanup(factory.stop)
        self.addCleanup(self.client.resume.set)
        self.service = WorkshopService(self.warehouse)
        self.addCleanup(self.service.close)

    def finish(self):
        worker = self.service._worker
        self.client.resume.set()
        worker.join(2)
        self.assertFalse(worker.is_alive(), 'workshop worker did not exit')
        self.assertFalse(self.service.snapshot()['busy'])

    def test_idle_does_not_start_and_only_one_selected_core_can_run(self):
        self.assertFalse(self.service.snapshot()['busy'])
        self.factory.assert_not_called()
        with self.assertRaises(ValueError):
            self.service.start_core(True)
        self.factory.assert_not_called()

        self.service.start_core(3)
        self.assertTrue(self.client.entered.wait(2))
        self.assertEqual(self.service.snapshot()['core_type'], 3)
        with self.assertRaisesRegex(RuntimeError, '正在'):
            self.service.start_core(4)
        self.assertEqual(self.client.calls, [(3, self.client.login)])
        self.factory.assert_called_once_with(self.warehouse)

        self.finish()
        self.assertIn('已确认 1 次', self.service.snapshot()['status'])

    def test_stop_keeps_the_slot_until_worker_exits(self):
        self.service.start_core(2)
        self.assertTrue(self.client.entered.wait(2))
        self.service.stop_core()
        self.assertTrue(self.client.stopped.is_set())
        state = self.service.snapshot()
        self.assertTrue(state['stopping'])
        self.assertTrue(state['busy'])
        with self.assertRaisesRegex(RuntimeError, '正在'):
            self.service.start_core(1)

        self.finish()
        self.assertEqual(self.service.snapshot()['status'], '已停止核心升级')

    def test_disconnected_upgrade_ends_and_does_not_restart(self):
        self.client.error = InterruptedError('大厅连接已断开')
        self.service.start_core(4)
        self.finish()
        self.assertEqual(self.service.snapshot()['status'], '大厅连接已断开')
        self.factory.assert_called_once_with(self.warehouse)

    def test_explicit_restart_uses_a_fresh_client_after_cancellation(self):
        self.service.start_core(1)
        self.assertTrue(self.client.entered.wait(2))
        self.service.stop_core()
        self.finish()

        next_client = HeldClient(self.warehouse)
        self.factory.return_value = next_client
        self.addCleanup(next_client.resume.set)
        self.service.start_core(3)
        self.assertTrue(next_client.entered.wait(2))
        self.assertEqual(next_client.calls, [(3, next_client.login)])
        self.assertFalse(next_client.stopped.is_set())
        self.client = next_client
        self.finish()

    def test_close_cancels_current_worker_and_rejects_future_runs(self):
        self.service.start_core(1)
        self.assertTrue(self.client.entered.wait(2))
        self.service.close()
        self.assertTrue(self.client.stopped.is_set())
        self.assertTrue(self.service.snapshot()['closed'])
        with self.assertRaisesRegex(RuntimeError, '已关闭'):
            self.service.start_core(1)

        self.finish()
        self.factory.assert_called_once_with(self.warehouse)


class HeldPowerClient:
    def __init__(self, *results):
        self.results = list(results)
        self.entered = Event()
        self.closed = Event()
        self.stopped = Event()
        self.count = 0
        self.process_identity = None

    def run_one(self):
        self.count += 1
        if self.results:
            result = self.results.pop(0)
            if isinstance(result, Exception):
                raise result
            return result
        self.entered.set()
        if not self.stopped.wait(2):
            raise AssertionError('test did not stop the power worker')
        raise InterruptedError('已停止超能强化')

    def stop(self):
        self.stopped.set()

    def close(self):
        self.closed.set()


class WorkshopPowerWorkerTests(unittest.TestCase):
    def setUp(self):
        appdata = TemporaryDirectory()
        self.addCleanup(appdata.cleanup)
        environment = patch.object(workshop, 'os', SimpleNamespace(
            environ={**workshop.os.environ, 'LOCALAPPDATA': appdata.name}))
        environment.start()
        self.addCleanup(environment.stop)
        self.day_file = Path(appdata.name) / 'MacroFlowStudio' / 'workshop-power-day.txt'
        self.now = datetime(2026, 11, 17, 10)
        clock = patch('macroflow.services.workshop.datetime', wraps=datetime)
        clock.start().now.side_effect = lambda: self.now
        self.addCleanup(clock.stop)
        for method, value in (('CreateMutex', Mock()), ('WaitForSingleObject', 0), ('ReleaseMutex', None)):
            mutex = patch(f'win32event.{method}', return_value=value)
            mutex.start()
            self.addCleanup(mutex.stop)

    def make_service(self, client, *, on_power_status=None, lobby_ready=True):
        patcher = patch('macroflow.services.workshop.WorkshopPowerClient', return_value=client)
        factory = patcher.start()
        self.addCleanup(patcher.stop)
        warehouse = SimpleNamespace(bridge=SimpleNamespace(session=object() if lobby_ready else None))
        service = WorkshopService(warehouse, on_power_status=on_power_status)
        wait = service._power_stop.wait
        timer = patch.object(service._power_stop, 'wait', side_effect=lambda seconds: wait(min(seconds, .01)))
        timer.start()
        self.addCleanup(timer.stop)
        self.addCleanup(self.close_service, service)
        return service, factory

    def close_service(self, service):
        service.close()
        if service._power_worker is not None:
            service._power_worker.join(2)
            self.assertFalse(service._power_worker.is_alive())

    def test_resident_power_checks_once_and_closes_its_connection(self):
        client = HeldPowerClient(SimpleNamespace(after=SimpleNamespace(stage=9, level=2)))
        service, factory = self.make_service(client)
        factory.assert_not_called()
        service.start_power()
        service.start_power()
        self.assertTrue(client.closed.wait(2), 'power worker kept its connection open')
        self.assertFalse(client.entered.wait(.05), 'power worker checked again on the same day')
        factory.assert_called_once_with()
        self.assertEqual(client.count, 1)
        self.assertEqual(service.power_snapshot(), ('今日已确认 9 阶 2 级', False))
        service._power_stop.wait.assert_any_call(14 * 3600)

    def test_unavailable_check_consumes_the_day_across_service_restarts(self):
        log = Mock()
        client = HeldPowerClient(PowerUnavailable('银币不足'))
        service, _ = self.make_service(client, on_power_status=log)
        service.start_power()
        self.assertTrue(client.closed.wait(2))
        self.close_service(service)
        self.assertEqual(self.day_file.read_text('ascii'), '2026-11-17')
        self.assertEqual(client.count, 1)
        log.assert_called_once_with('银币不足')

        next_day = HeldPowerClient(PowerUnavailable('超能强化已满级'))
        restarted, factory = self.make_service(next_day)
        restarted.start_power()
        self.assertFalse(next_day.closed.wait(.05))
        factory.assert_not_called()
        self.now += timedelta(days=1)
        self.assertTrue(next_day.closed.wait(2))
        self.assertEqual(self.day_file.read_text('ascii'), '2026-11-18')
        self.assertEqual(next_day.count, 1)

    def test_no_lobby_does_not_consume_the_check(self):
        client = HeldPowerClient(PowerUnavailable('超能强化已满级'))
        service, factory = self.make_service(client, lobby_ready=False)
        service.start_power()
        self.assertFalse(client.closed.wait(.05))
        factory.assert_not_called()
        self.assertFalse(self.day_file.exists())
        service.warehouse.bridge.session = object()
        self.assertTrue(client.closed.wait(2))
        self.assertEqual(self.day_file.read_text('ascii'), '2026-11-17')
        self.assertEqual(client.count, 1)

    def test_server_error_uses_the_daily_check(self):
        client = HeldPowerClient(RuntimeError('服务端查询失败'))
        service, factory = self.make_service(client)
        service.start_power()
        self.assertTrue(client.closed.wait(2))
        self.assertFalse(client.entered.wait(.05))
        factory.assert_called_once_with()
        self.assertEqual(client.count, 1)
        self.assertEqual(service.power_snapshot(), ('服务端查询失败', False))
        self.assertEqual(self.day_file.read_text('ascii'), '2026-11-17')

    def test_uncertain_or_definite_refusal_stops_automatic_follow_up(self):
        for error in (PowerRefused('服务器拒绝'), PowerUncertain('升级结果待确认')):
            with self.subTest(error=error):
                self.day_file.unlink(missing_ok=True)
                client = HeldPowerClient(error)
                service, factory = self.make_service(client)
                service.start_power()
                self.assertTrue(client.closed.wait(2), 'power worker did not retire its client')
                service.start_power()
                service.stop_power()
                service._power_worker.join(.05)
                self.assertEqual(client.count, 1)
                self.assertEqual(service.power_snapshot(), (str(error), False))
                factory.assert_called_once_with()
                self.assertTrue(service._power_worker.is_alive())
                self.close_service(service)

    def test_refusal_waits_for_exact_old_lobby_exit_then_resumes_under_same_mutex(self):
        first = HeldPowerClient(PowerRefused('服务器拒绝'))
        first.process_identity = (20, 100.0)
        second = HeldPowerClient()
        log = Mock()
        service, factory = self.make_service(first, on_power_status=log)
        factory.side_effect = [first, second]
        process = Mock()
        process.create_time.return_value = 100.0
        with (patch('macroflow.services.workshop.Process', return_value=process) as lookup,
              patch('win32event.ReleaseMutex') as release):
            service.start_power()
            try:
                self.assertTrue(first.closed.wait(2))
                self.assertFalse(second.entered.wait(.05))
                lookup.assert_not_called()
                self.now += timedelta(days=1)
                self.assertFalse(second.entered.wait(.05))
                process.create_time.return_value = 101.0
                self.assertTrue(second.entered.wait(2))
                log.assert_any_call('旧游戏大厅已退出，等待新大厅登录后恢复超能强化')
                self.assertEqual(first.count, 1)
                self.assertEqual(factory.call_count, 2)
                lookup.assert_called_with(20)
                release.assert_not_called()
            finally:
                self.close_service(service)
            release.assert_called_once()

    def test_failed_detach_retries_only_after_exact_old_lobby_exits(self):
        first = HeldPowerClient(RuntimeError('大厅连接变化'))
        first.process_identity = (20, 100.0)
        first.close = Mock(side_effect=[Exception('原生分离失败'), None])
        second = HeldPowerClient()
        service, factory = self.make_service(first)
        factory.side_effect = [first, second]
        process = Mock()
        process.create_time.return_value = 100.0
        with patch('macroflow.services.workshop.Process', return_value=process):
            service.start_power()
            try:
                self.assertFalse(second.entered.wait(.05))
                first.close.assert_called_once_with()
                process.create_time.return_value = 101.0
                self.now += timedelta(days=1)
                self.assertTrue(second.entered.wait(2))
                self.assertEqual(first.close.call_count, 2)
            finally:
                self.close_service(service)

    def test_ambiguous_write_requires_read_only_proof_before_new_lobby_runs(self):
        pending = PendingPower(PowerState(1, 108, 9, 2, 0, 10000), 5000, False)
        for can_confirm in (False, True):
            with self.subTest(can_confirm=can_confirm):
                self.day_file.unlink(missing_ok=True)
                first = HeldPowerClient(PowerUncertain('结果待确认', pending=pending))
                first.process_identity = (20, 100.0)
                second = HeldPowerClient()
                second.reconcile = Mock(side_effect=None if can_confirm else PowerUncertain('新大厅无法核对'))
                service, factory = self.make_service(first)
                factory.side_effect = [first, second]
                with (patch('macroflow.services.workshop._lobby_exited', return_value=True),
                      patch('win32event.ReleaseMutex') as release):
                    service.start_power()
                    try:
                        self.assertTrue(first.closed.wait(2))
                        second.reconcile.assert_not_called()
                        self.now += timedelta(days=1)
                        if can_confirm:
                            self.assertTrue(second.entered.wait(2))
                        else:
                            self.assertTrue(second.closed.wait(2))
                            self.assertFalse(second.entered.is_set())
                            self.assertEqual(service.power_snapshot(), ('新大厅无法核对', False))
                        second.reconcile.assert_called_once_with(pending)
                        self.assertEqual(second.count, int(can_confirm))
                        release.assert_not_called()
                    finally:
                        self.close_service(service)
                    release.assert_called_once()

    def test_f12_during_refusal_fence_does_not_restart_after_exit(self):
        client = HeldPowerClient(PowerRefused('服务器拒绝'))
        client.process_identity = (20, 100.0)
        log = Mock()
        service, factory = self.make_service(client, on_power_status=log)
        with (patch('macroflow.services.workshop._lobby_exited', return_value=False) as exited,
              patch('win32event.ReleaseMutex') as release):
            service.start_power()
            try:
                self.assertTrue(client.closed.wait(2))
                service.stop_power()
                exited.return_value = True
                self.now += timedelta(days=1)
                service._power_worker.join(.05)
                factory.assert_called_once_with()
                release.assert_not_called()
                self.assertIn('服务器拒绝', [call.args[0] for call in log.call_args_list])
                self.assertIn('F12', log.call_args.args[0])
            finally:
                self.close_service(service)

    def test_close_before_start_rejects_resident_worker(self):
        service, factory = self.make_service(HeldPowerClient())
        service.close()
        with self.assertRaisesRegex(RuntimeError, '已关闭'):
            service.start_power()
        factory.assert_not_called()

    def test_contended_resident_never_creates_game_client(self):
        service, factory = self.make_service(HeldPowerClient())
        mutex = Mock()
        with (patch('win32event.CreateMutex', return_value=mutex) as create,
              patch('win32event.WaitForSingleObject', return_value=258) as wait,
              patch('win32event.ReleaseMutex') as release):
            service.start_power()
            service._power_worker.join(2)
        self.assertFalse(service._power_worker.is_alive())
        create.assert_called_once_with(None, False, r'Local\MacroFlowWorkshopPower')
        wait.assert_called_once_with(mutex, 0)
        release.assert_not_called()
        mutex.Close.assert_called_once_with()
        factory.assert_not_called()
        self.assertIn('其他窗口', service.power_snapshot()[0])

    def test_f12_keeps_manual_entry_and_releases_mutex_after_detach(self):
        client = HeldPowerClient()
        service, _ = self.make_service(client)
        mutex = Mock()
        threads = []
        close_started, allow_detach = Event(), Event()

        def acquire(*_args):
            threads.append(get_ident())
            return 0

        def close_client():
            close_started.set()
            if not allow_detach.wait(2):
                raise RuntimeError('test did not allow detach')
            client.closed.set()

        with (patch('win32event.CreateMutex', return_value=mutex),
              patch('win32event.WaitForSingleObject', side_effect=acquire),
              patch('win32event.ReleaseMutex', side_effect=lambda _mutex: threads.append(get_ident())) as release,
              patch.object(client, 'close', side_effect=close_client)):
            service.start_power()
            self.assertTrue(client.entered.wait(2))
            try:
                service.stop_power()
                self.assertTrue(close_started.wait(2))
                self.assertFalse(service.snapshot()['closed'])
                self.assertIn('F12', service.power_snapshot()[0])
                release.assert_not_called()
            finally:
                allow_detach.set()
                service._power_worker.join(2)
        self.assertFalse(service._power_worker.is_alive())
        self.assertEqual(len(threads), 2)
        self.assertEqual(threads[0], threads[1])
        release.assert_called_once_with(mutex)
        mutex.Close.assert_called_once_with()
        self.assertTrue(client.closed.is_set())

    def test_detach_failure_holds_mutex_until_service_shutdown(self):
        class NativeDetachError(Exception):
            pass

        for initial in (PowerUncertain('升级结果待确认'), RuntimeError('大厅连接变化')):
            with self.subTest(initial=initial):
                self.day_file.unlink(missing_ok=True)
                client = HeldPowerClient(initial)
                service, factory = self.make_service(client)
                detached = Event()

                def fail_close():
                    detached.set()
                    raise NativeDetachError('旧大厅会话分离尚未确认')

                with (patch('win32event.CreateMutex', return_value=Mock()),
                      patch('win32event.WaitForSingleObject', return_value=0),
                      patch('win32event.ReleaseMutex') as release,
                      patch.object(client, 'close', side_effect=fail_close) as detach):
                    service.start_power()
                    try:
                        self.assertTrue(detached.wait(2))
                        service._power_worker.join(.05)
                        self.assertTrue(service._power_worker.is_alive())
                        release.assert_not_called()
                        status = service.power_snapshot()[0]
                        self.assertIn(str(initial), status)
                        self.assertIn('旧大厅会话分离尚未确认', status)
                    finally:
                        self.close_service(service)
                    release.assert_called_once()
                    detach.assert_called_once()
                    factory.assert_called_once_with()
