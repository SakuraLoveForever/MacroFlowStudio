import hashlib
import unittest
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, DEFAULT, Mock, patch

from tests import test_forever_land as fixtures
from macroflow.core import storage
from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.services.forever_land import ForeverLandService
from macroflow.ui.qt.context import AppContext


class ForeverLandPageTests(unittest.TestCase):
    def client(self):
        client = fixtures.ForeverLandTests().client()
        base = client.catalog['points'][0]
        client.catalog['points'] = [
            {**base, 'id': key, 'pickItemTid': 5189 if key == 9 else 999}
            for key in range(1, 18)]
        client.user = {'level': 50, 'pickTime': 0, 'pickBean': None}
        return client

    def test_page_uses_full_current_grade_list_not_selected_material_list(self):
        client = self.client()
        client.catalog['points'].insert(0, {**client.catalog['points'][0], 'id': 100, 'pickGrade': 2})
        self.assertEqual(client.point_page(1), (1, 3))
        self.assertEqual(client.point_page(8), (1, 3))
        self.assertEqual(client.point_page(9), (2, 3))
        self.assertEqual(client.point_page(17), (3, 3))
        self.assertIsNone(client.point_page(100))
        self.assertIsNone(client.point_page(9999))

    def test_unknown_user_has_no_fabricated_page(self):
        client = self.client()
        client.user = None
        self.assertIsNone(client.point_page(9))

    def test_existing_collection_status_reports_its_actual_page(self):
        client = self.client()
        own = fixtures.point(9, owner=123, started=1_000_000)
        client.user.update(pickBean=own, pickTime=1_000_000)
        client.points[9] = own
        client.refresh = Mock(return_value=None)
        client.server_now = lambda: 1_060_000
        service = ForeverLandService(client=client, clock=lambda: 0)
        service.start('3:5189', listen=False)
        service._attach = lambda: True
        service.tick()
        self.assertIn('当前采集：第 2 / 3 页', service.snapshot()['status'])

    def test_new_account_does_not_query_previous_festival_connection(self):
        client = self.client()
        client.refresh = Mock(return_value=None)
        client.server_now = lambda: 1_060_000
        own = fixtures.point(9, owner=123, started=1_000_000)
        client.user.update(pickBean=own, pickTime=1_000_000)
        client.points[9] = own
        service = ForeverLandService(client=client, clock=lambda: 0)
        service.start('3:5189', listen=False)
        service.tick()
        self.assertEqual(client.refresh.call_count, 1)

        client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                        'parameters': [{'rpgBean': {'uid': 100}}]})
        service.next_poll = 0
        service.tick()
        self.assertEqual(client.refresh.call_count, 1)

    def test_read_only_transport_fence_reconnects_without_manual_resume(self):
        client = self.client()
        replacement = client.bridge
        replacement.connect = Mock()
        client.refresh = Mock(return_value=None)
        old = AdventureBridge(client, require_unity=False)
        old.session, old.master_socket = SimpleNamespace(detach=Mock()), 'master'
        old._uncertain_script = old.script = object()
        client.bridge = old

        def read_account(*_):
            client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                            'parameters': [{'rpgBean': {'uid': 99}}]})

        replacement.send.side_effect = read_account
        service = ForeverLandService(client=client, clock=lambda: 0, category_key='3:5189')
        client.stop()  # Native-send failure stops this bridge, not the resident loop.
        with patch('macroflow.services.forever_land.lobby_pid', return_value=7), patch(
                'macroflow.services.forever_land.AdventureBridge', return_value=replacement):
            service.tick()
            self.assertIsNone(client.bridge)
            self.assertTrue(service.running)
            service.next_poll = 0
            service.tick()
        replacement.connect.assert_called_once_with(7)
        client.refresh.assert_called_once()

    def test_confirmed_new_collection_stores_page_in_history(self):
        client = self.client()
        client.refresh = Mock(return_value=None)
        client.server_now = lambda: 1_060_000
        client.points[9] = fixtures.point(9)
        client.query_points = Mock()
        client.pick = Mock()
        persist = Mock()
        service = ForeverLandService(client=client, clock=lambda: 0, persist_state=persist)
        service.start('3:5189', listen=False)
        service._attach = lambda: True
        service.tick()
        client.pick.assert_called_once_with(9, context=client.mutation_context(),
                                            before_post=ANY, post_scope=service.lock)
        self.assertIn('当前采集：第 2 / 3 页', service.snapshot()['status'])
        self.assertIn('第 2 / 3 页', service.snapshot()['history'][0]['detail'])
        saved = persist.call_args.args[0]
        restored = ForeverLandService(category_key=saved['category_key'], saved_snapshot=saved['snapshot'])
        self.assertEqual(restored.snapshot()['history'], service.snapshot()['history'])

    def test_confirmed_collection_survives_restart_and_offline_retry(self):
        client = self.client()
        client.account_uid = None
        own = fixtures.point(9, owner=123, started=1_000_000)
        # Simulate the same master and festival callbacks that reach the client.
        replies = {
            'getClientRpgUserInfo': ('callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 99}}]),
            'syncServerTime': ('callBackSyncServerTime', [1_060_000, 0]),
            'getForeverLandUserBean': ('callbackGetForeverLandUserBean',
                                       [{'level': 50, 'pickTime': 1_000_000, 'pickBean': own}]),
            'getForeverLandPickBeans': ('callbackGetForeverLandPickBeans', [1, [own]]),
        }
        def send(role, name, params, stopped):
            event, payload = replies[name]
            client.receive({'functionName': event, 'parameters': payload})

        client.bridge.send.side_effect = send
        context = SimpleNamespace(settings={})
        confirmed_at = 1_794_154_800
        latest_at = confirmed_at + 60
        latest_prefix = f'{datetime.fromtimestamp(latest_at):%m-%d %H:%M} · '
        with TemporaryDirectory() as folder, patch.object(storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'):
            persist = Mock(wraps=lambda state: AppContext._persist_forever_land_state(context, state))
            service = ForeverLandService(client=client, clock=lambda: 0, persist_state=persist)
            service.start('3:5189', listen=False)
            with patch('macroflow.services.forever_land.time.time', return_value=confirmed_at):
                service.tick()
            service.next_poll = 0
            with patch('macroflow.services.forever_land.time.time', return_value=latest_at):
                service.tick()
            self.assertEqual(persist.call_count, 2)  # selection + first confirmed status

            client.bridge.transport_usable = False
            client.bridge.close = Mock()
            service.next_poll = 0
            with patch('macroflow.services.forever_land.time.time', return_value=latest_at + 60):
                service.tick()
            with self.subTest('disconnect uses the latest successful poll'):
                sync_status = service.snapshot()['status'].splitlines()[1]
                self.assertTrue(sync_status.startswith(latest_prefix), sync_status)

            service.close()
            saved = storage.load_app_settings()
            self.assertIn('forever_land_snapshot', saved)

            restored = ForeverLandService(category_key=saved['forever_land_category'],
                                          saved_snapshot=saved['forever_land_snapshot'])
            cached_status, sync_status = restored.snapshot()['status'].splitlines()
            self.assertTrue(cached_status.startswith('上次确认：'))
            self.assertIn('第 2 / 3 页', cached_status)
            with self.subTest('normal close saves the latest successful poll'):
                self.assertTrue(sync_status.startswith(latest_prefix), sync_status)
            with patch('macroflow.services.forever_land.lobby_pid', return_value=None):
                restored.tick()
            self.assertIn('第 2 / 3 页', restored.snapshot()['status'])
            self.assertIsNone(restored.client.user)  # cache only informs display

            restored.client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                     'parameters': [{'rpgBean': {'uid': 100}}]})
            self.assertNotIn('第 2 / 3 页', restored.snapshot()['status'])
            client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                            'parameters': [{'rpgBean': {'uid': 100}}]})
            self.assertNotIn('第 2 / 3 页', service.snapshot()['status'])

    def test_clear_selection_retries_a_failed_settings_write(self):
        context = SimpleNamespace(settings={})
        with TemporaryDirectory() as folder, patch.object(
            storage, 'SETTINGS_PATH', Path(folder) / 'settings.json',
        ), patch.object(storage, 'save_app_settings', wraps=storage.save_app_settings,
                        side_effect=[OSError('临时写入失败'), DEFAULT]):
            service = ForeverLandService(client=self.client(), persist_state=lambda state:
                                         AppContext._persist_forever_land_state(context, state))
            service.start('3:5189', listen=False)
            self.assertIn('采集记录暂未保存', service.snapshot()['status'])

            service.clear_selection()

            self.assertIsNone(context.settings['forever_land_category'])
            self.assertIsNone(storage.load_app_settings()['forever_land_category'])
            self.assertNotIn('采集记录暂未保存', service.snapshot()['status'])

    def test_natural_login_uses_only_that_accounts_cached_status_until_profile_sync(self):
        client = self.client()
        first, second = (hashlib.sha256(str(uid).encode()).hexdigest() for uid in (99, 100))
        saved = {'last_account': first, 'accounts': {
            first: {'status': 'A 的采集状态', 'history': [{'at': 1, 'kind': 'started', 'detail': 'A 的采集记录'}]},
            second: {'status': 'B 的采集状态', 'history': [{'at': 2, 'kind': 'started', 'detail': 'B 的采集记录'}]},
        }}
        persist = Mock()
        service = ForeverLandService(client=client, saved_snapshot=saved, persist_state=persist)
        self.assertIn('A 的采集状态', service.snapshot()['status'])

        client.receive({'functionName': 'callBackGetUserDataByLogin',
                        'parameters': [{'loginRet': 1, 'userId': 100}]})
        client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                        'parameters': [{'rpgBean': {'uid': 99}}]})
        snapshot = service.snapshot()
        self.assertNotIn('A 的采集状态', snapshot['status'])
        self.assertEqual(snapshot['status'].splitlines(), ['上次确认：B 的采集状态', service.status])
        self.assertEqual([event['detail'] for event in snapshot['history']], ['B 的采集记录'])
        self.assertIsNone(client.mutation_context()[1])

        client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                        'parameters': [{'rpgBean': {'uid': 100}}]})
        self.assertEqual(client.mutation_context()[1], 100)
        self.assertIn('B 的采集状态', service.snapshot()['status'])

        client.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{}]})
        self.assertNotIn('上次确认：', service.snapshot()['status'])
        self.assertEqual(service.snapshot()['history'], [])
        persist.assert_not_called()

    def test_reconnect_keeps_the_latest_observed_accounts_cache_without_authorizing_picks(self):
        first, second, third = (hashlib.sha256(str(uid).encode()).hexdigest() for uid in (99, 100, 101))
        saved = {'last_account': first, 'accounts': {
            key: {'status': f'{name} 的采集状态', 'history': [{'at': 1, 'kind': 'started', 'detail': name}]}
            for key, name in ((first, 'A'), (second, 'B'), (third, 'C'))
        }}
        for profile_synced in (False, True):
            with self.subTest(profile_synced=profile_synced):
                client = self.client()
                persist = Mock()
                service = ForeverLandService(client=client, saved_snapshot=saved, persist_state=persist)
                client.receive({'functionName': 'callBackLoginSuccess', 'parameters': [{'userId': 100}]})
                if profile_synced:
                    client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                    'parameters': [{'rpgBean': {'uid': 100}}]})
                    client.invalidate('大厅连接已断开')
                else:
                    client.receive({'functionName': 'callbackGetClientRpgUserInfo', 'parameters': [{}]})

                snapshot = service.snapshot()
                self.assertIn('B 的采集状态', snapshot['status'])
                self.assertEqual([event['detail'] for event in snapshot['history']], ['B'])
                self.assertIsNone(client.mutation_context()[1])
                with self.assertRaises(SendContextChanged):
                    client.pick(9, context=client.mutation_context())
                client.bridge.send.assert_not_called()
                client.receive({'functionName': 'callbackGetClientRpgUserInfo',
                                'parameters': [{'rpgBean': {'uid': 101}}]})
                self.assertIn('C 的采集状态', service.snapshot()['status'])
                self.assertEqual(client.mutation_context()[1], 101)
                persist.assert_not_called()
