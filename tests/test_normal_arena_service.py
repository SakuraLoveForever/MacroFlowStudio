"""普通角斗场插件服务：只验证状态、线程与关闭，不接触游戏。"""
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from macroflow.services.normal_arena import NormalArenaService


class FakeClient:
    def __init__(self):
        self.bridge = SimpleNamespace(master_socket='master', session=object(), pid=4242)
        self.user = {'uid': 7, 'raidNumRecord': {'34012': 2}}
        self.stopped = threading.Event()
        self.sweeps = []
        self.closed = False
        self.unknown = False

    def used_raids(self):
        return 2

    def remaining(self):
        return 8

    def current_floor(self):
        return {'id': 34031, 'floor': 3}

    def sweep_auto(self, count=1, *, before_send=None):
        if len(self.sweeps) >= 2:
            raise RuntimeError('额度已用完')
        self.sweeps.append(count)
        return 34011 + 10 * (2 + len(self.sweeps)), count

    def refresh(self, *, reuse=False):
        pass

    def stop(self):
        self.stopped.set()

    def close(self):
        self.closed = True


class NormalArenaServiceTests(unittest.TestCase):
    def service(self):
        service = NormalArenaService()
        service.client = FakeClient()
        return service

    def wait(self, service, seconds=3):
        deadline = time.monotonic() + seconds
        while service.busy() and time.monotonic() < deadline:
            time.sleep(.01)

    def test_snapshot_reports_connection_floor_and_quota(self):
        service = self.service()
        state = service.snapshot()
        self.assertTrue(state['connected'])
        self.assertEqual(state['used'], 2)
        self.assertEqual(state['remaining'], 8)
        self.assertFalse(state['busy'])

    def test_single_sweep_records_one_confirmed_floor(self):
        service = self.service()
        service.sweep(1, limit=1)
        self.wait(service)
        self.assertEqual(service.client.sweeps, [1])
        state = service.snapshot()
        self.assertIn('本次成功 1 次', state['result'])
        self.assertEqual(state['floor']['id'], 34041)

    def test_sweep_clears_a_previous_stop_request(self):
        service = self.service()
        service.stop()
        self.assertTrue(service.client.stopped.is_set())
        service.sweep(1, limit=1)
        self.wait(service)
        self.assertFalse(service.client.stopped.is_set())

    def test_attach_async_fills_the_snapshot(self):
        service = self.service()
        service.attach_async()
        deadline = time.monotonic() + 3
        while service.snapshot()['status'].startswith('等待') and time.monotonic() < deadline:
            time.sleep(.01)
        self.assertIn('已挂接', service.snapshot()['status'])

    def test_background_refresh_finishes_before_sweep_uses_client(self):
        service = self.service()
        entered, release, swept = threading.Event(), threading.Event(), threading.Event()
        def refresh():
            entered.set()
            self.assertTrue(release.wait(2))
        service.client.refresh = refresh
        original = service.client.sweep_auto
        def sweep(count):
            swept.set()
            return original(count)
        service.client.sweep_auto = sweep
        service.attach_async()
        self.assertTrue(entered.wait(2))
        service.sweep(1, limit=1)
        try:
            self.assertFalse(swept.wait(.05))
        finally:
            release.set()
        self.wait(service)
        self.assertTrue(swept.is_set())
        self.assertIn('本次成功 1 次', service.snapshot()['result'])

    def test_stop_is_not_cleared_by_queued_attach_before_queued_sweep(self):
        for reconnect in (False, True):
            with self.subTest(reconnect=reconnect):
                service = self.service()
                queued = []
                class QueuedThread:
                    def __init__(self, *, target, args=(), **kwargs):
                        self.target, self.args, self.alive = target, args, False
                        queued.append(self)
                    def start(self):
                        self.alive = True
                    def is_alive(self):
                        return self.alive
                    def run(self):
                        try:
                            self.target(*self.args)
                        finally:
                            self.alive = False
                with patch('macroflow.services.normal_arena.threading.Thread', QueuedThread):
                    service.attach_async(reconnect=reconnect)
                    service.sweep(1, limit=1)
                    service.stop()
                    for worker in queued:
                        worker.run()
                self.assertEqual(service.client.sweeps, [])
                self.assertTrue(service.client.stopped.is_set())
                self.assertEqual(service.snapshot()['result'], '')
                self.assertIn('停止', service.snapshot()['status'])

    def test_stop_during_reconnect_survives_transport_stop_reset(self):
        service = self.service()
        finished = threading.Event()
        original_close = service.client.close
        def close():
            original_close()
            service.stop()
        service.client.close = close
        service.client.refresh = lambda: finished.set()
        service.attach_async(reconnect=True)
        deadline = time.monotonic() + 2
        while service._attaching and time.monotonic() < deadline:
            time.sleep(.005)
        self.assertFalse(service._attaching)
        self.assertTrue(service.cancelled.is_set())
        self.assertTrue(service.client.stopped.is_set())
        self.assertEqual(service.client.sweeps, [])
        self.assertIn('停止', service.snapshot()['status'])

    def test_reconnect_does_not_close_a_client_used_by_sweep(self):
        service = self.service()
        entered, release = threading.Event(), threading.Event()
        original = service.client.sweep_auto
        def sweep(count):
            entered.set()
            self.assertTrue(release.wait(2))
            return original(count)
        service.client.sweep_auto = sweep
        service.sweep(1, limit=1)
        self.assertTrue(entered.wait(2))
        try:
            service.attach_async(reconnect=True)
            self.assertFalse(service.client.closed)
        finally:
            release.set()
        self.wait(service)
        self.assertIn('本次成功 1 次', service.snapshot()['result'])

    def test_continuous_sweep_finishes_normally_when_quota_is_used(self):
        service = self.service()
        service.client.used_raids = lambda: 9 + len(service.client.sweeps)
        service.client.remaining = lambda: max(0, 10 - service.client.used_raids())
        service.sweep(1)
        self.wait(service)
        self.assertEqual(service.client.sweeps, [1])
        self.assertIn('本次成功 1 次', service.snapshot()['result'])
        self.assertNotIn('未完成', service.snapshot()['status'])

    def test_exhausted_quota_finishes_without_a_sweep(self):
        service = self.service()
        service.client.remaining = lambda: 0
        service.client.used_raids = lambda: 10
        service.sweep(1)
        self.wait(service)
        self.assertEqual(service.client.sweeps, [])
        self.assertIn('今日扫荡次数已用完', service.snapshot()['status'])

    def test_no_progress_or_initialization_chances_finishes_with_precise_status(self):
        service = self.service()
        service.client.remaining = lambda: 0
        service.client.used_raids = lambda: 0
        service.client.current_floor = lambda: None
        service.sweep(1)
        self.wait(service)
        self.assertEqual(service.client.sweeps, [])
        self.assertEqual(service.snapshot()['outcome'], 'completed')
        self.assertIn('今日挑战次数已用完，无可扫荡进度', service.snapshot()['status'])

    def test_new_run_clears_stale_success_when_current_result_is_unknown(self):
        service = self.service()
        service.result = 'previous success'
        service.client.sweep_auto = Mock(side_effect=TimeoutError('结果未知'))
        service.sweep(1)
        self.wait(service)
        self.assertEqual(service.snapshot()['result'], '')
        self.assertIn('结果未知', service.snapshot()['status'])

    def test_close_detaches_the_client(self):
        service = self.service()
        service.sweep(1, limit=1)
        self.wait(service)
        service.close()
        self.assertTrue(service.client.closed)


if __name__ == '__main__':
    unittest.main()
