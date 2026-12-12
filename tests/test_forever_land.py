import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import ANY, DEFAULT, Mock, patch

from macroflow.execution.adventure_bridge import SendContextChanged
from macroflow.execution.forever_land import ForeverLandClient, load_catalog
from macroflow.services.forever_land import ForeverLandService


def point(key=1, *, owner=0, amount=0, started=0):
    return {'pickId': key, 'pickGCid': owner, 'pickLevel': 1,
            'pickTime': started, 'pickedNum': amount, 'pickName': ''}


class ForeverLandTests(unittest.TestCase):
    def client(self):
        client = ForeverLandClient(timeout=.01)
        client.catalog = {'categories': [{'key': '3:5189', 'label': '超能血清', 'item_type': 3, 'item_id': 5189}],
                          'levels': {'50': 1}, 'points': [
                              {'id': key, 'pickItemType': 3, 'pickItemTid': 5189, 'pickGrade': 1,
                               'pickSpeed': 100, 'pickTotal': 10, 'pickItemNum': 1}
                              for key in (1, 2, 3)]}
        client.bridge = SimpleNamespace(session=object(), master_socket='master', festival_socket='festival',
                                        transport_usable=True, socket_tokens={'festival': 3}, send=Mock())
        client.account_uid = 99
        return client

    def reply(self, client, name, values):
        client.receive({'functionName': name, 'parameters': values})

    def priority_client(self):
        client = self.client()
        for key, label in (('3:5190', '备选材料 A'), ('3:5191', '备选材料 B')):
            client.catalog['categories'].append({'key': key, 'label': label})
        for index, config in enumerate(client.catalog['points']):
            config['pickItemTid'] += index
        return client

    def reselect_fixture(self, *, current=2, occupied=(), now=1_600_000,
                         primary='3:5189', backups=('3:5190', '3:5191')):
        client = self.priority_client()
        state = SimpleNamespace(own=point(current, owner=123, started=1_000_000),
                                occupied=set(occupied), now=now, clock=0, queries=[], picks=[])
        client.clock = lambda: state.clock

        def send(role, name, params, stopped, *, before_post=None, **_):
            if name == 'syncServerTime':
                self.reply(client, 'callBackSyncServerTime', [state.now, 0])
            elif name == 'getForeverLandUserBean':
                self.reply(client, 'callbackGetForeverLandUserBean',
                           [{'level': 50, 'pickTime': state.own['pickTime'], 'pickBean': state.own}])
            elif name == 'getForeverLandPickBeans':
                state.queries.append(params[0])
                beans = [state.own if key == state.own['pickId'] else point(key, owner=999)
                         for key in params[0] if key == state.own['pickId'] or key in state.occupied]
                self.reply(client, 'callbackGetForeverLandPickBeans', [1, beans])
            elif name == 'pickForeverLandItem':
                if not before_post():
                    return False
                state.picks.extend(params)
                old = state.own
                state.own = point(params[0], owner=123, started=state.now)
                self.reply(client, 'callbackPickForeverLandItem', [1, state.own, old])

        client.bridge.send.side_effect = send
        service = ForeverLandService(client=client, clock=lambda: state.clock)
        service.start(primary, fallback_keys=backups, listen=False)
        service.tick()
        state.queries.clear()
        return service, client, state

    def test_reselect_switches_to_higher_priority_only_after_fresh_check(self):
        service, client, state = self.reselect_fixture()
        self.assertEqual(state.picks, [])
        self.assertTrue(service.snapshot()['can_reselect'])
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
            self.assertTrue(service.snapshot()['reselecting'])
            self.assertFalse(service.request_reselect())
        service.tick()
        self.assertEqual(state.queries, [[2], [1], [1]])
        self.assertEqual(state.picks, [1])
        self.assertEqual(client.user['pickBean']['pickId'], 1)
        snapshot = service.snapshot()
        self.assertFalse(snapshot['reselecting'])
        self.assertIn('已切换', snapshot['status'])
        self.assertEqual(len(snapshot['history']), 1)
        self.assertIn('已切换', snapshot['history'][0]['detail'])
        state.clock = 20
        service.tick()
        self.assertEqual(state.picks, [1])

    def test_reselect_queued_during_regular_poll_runs_on_the_next_tick(self):
        service, client, state = self.reselect_fixture()
        original_send = client.bridge.send.side_effect

        def queue_during_poll(role, name, params, stopped, **kwargs):
            if name == 'getForeverLandUserBean':
                self.assertTrue(service.request_reselect())
                client.bridge.send.side_effect = original_send
            return original_send(role, name, params, stopped, **kwargs)

        client.bridge.send.side_effect = queue_during_poll
        state.clock = 15
        with patch.object(service, 'start_listening'):
            service.tick()
        self.assertTrue(service.snapshot()['reselecting'])
        self.assertEqual(state.picks, [])
        service.tick()
        self.assertEqual(state.picks, [1])

    def test_reselect_queued_during_unconfirmed_automatic_pick_is_cancelled(self):
        service, client, state = self.reselect_fixture()
        original_send = client.bridge.send.side_effect
        state.own['pickedNum'] = 10
        state.clock = 15
        queued = []

        def queue_during_pick(role, name, params, stopped, **kwargs):
            if name == 'pickForeverLandItem':
                state.picks.extend(params)
                queued.append(service.request_reselect())
                self.reply(client, 'callbackPickForeverLandItem', [1, point(3, owner=123), None])
                return
            return original_send(role, name, params, stopped, **kwargs)

        client.bridge.send.side_effect = queue_during_pick
        with patch.object(service, 'start_listening'):
            service.tick()
        self.assertEqual(queued, [True])
        snapshot = service.snapshot()
        self.assertTrue(snapshot['unknown'])
        self.assertFalse(snapshot['running'])
        self.assertFalse(snapshot['reselecting'])
        self.assertFalse(snapshot['can_reselect'])
        self.assertIn('采集结果不明', snapshot['status'])
        state.clock = 45
        service.tick()
        self.assertEqual(state.picks, [1])

    def test_reselect_preserves_current_material_when_higher_priority_is_unavailable(self):
        service, client, state = self.reselect_fixture(occupied=(1,))
        client.catalog['points'].append({**client.catalog['points'][1], 'id': 4})
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
        service.tick()
        self.assertEqual(state.queries, [[2], [1]])
        self.assertEqual(state.picks, [])
        self.assertIn('保留当前采集点', service.snapshot()['status'])

    def test_reselect_uses_first_eligible_backup_when_current_material_is_unselected(self):
        service, client, state = self.reselect_fixture(current=3, occupied=(1,), backups=('3:5190', None))
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
        service.tick()
        self.assertEqual(state.picks, [2])
        self.assertEqual(client.user['pickBean']['pickId'], 2)

    def test_reselect_during_cooldown_does_not_switch_when_cooldown_expires(self):
        service, _, state = self.reselect_fixture(now=1_595_000)
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
        service.tick()
        snapshot = service.snapshot()
        self.assertIn('冷却', snapshot['status'])
        self.assertIn('5 秒', snapshot['status'])
        self.assertFalse(snapshot['reselecting'])
        state.now += 20_000
        state.clock = 20
        service.tick()
        self.assertEqual(state.picks, [])

    def test_reselect_pending_request_is_cancelled_by_account_change(self):
        service, client, state = self.reselect_fixture()
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
        self.reply(client, 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 100}}])
        service.tick()
        self.assertEqual(state.picks, [])
        snapshot = service.snapshot()
        self.assertFalse(snapshot['reselecting'])
        self.assertFalse(snapshot['can_reselect'])

    def test_reselect_is_cancelled_if_festival_socket_changes_during_point_check(self):
        service, client, state = self.reselect_fixture()
        original_send = client.bridge.send.side_effect

        def replace_socket(role, name, params, stopped, **kwargs):
            if name == 'getForeverLandPickBeans' and params == [[1]]:
                client.bridge.socket_tokens['festival'] += 1
            return original_send(role, name, params, stopped, **kwargs)

        client.bridge.send.side_effect = replace_socket
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
        service.tick()
        self.assertEqual(state.picks, [])
        self.assertIn('重选已取消', service.snapshot()['status'])

    def test_reselect_with_unmatched_receipt_stops_without_recording_success(self):
        service, client, _ = self.reselect_fixture()
        original_send = client.bridge.send.side_effect

        def reply_for_other_point(role, name, params, stopped, **kwargs):
            if name == 'pickForeverLandItem':
                self.reply(client, 'callbackPickForeverLandItem', [1, point(3, owner=123), None])
                return
            return original_send(role, name, params, stopped, **kwargs)

        client.bridge.send.side_effect = reply_for_other_point
        with patch.object(service, 'start_listening'):
            self.assertTrue(service.request_reselect())
        service.tick()
        snapshot = service.snapshot()
        self.assertTrue(snapshot['unknown'])
        self.assertFalse(snapshot['reselecting'])
        self.assertFalse(snapshot['can_reselect'])
        self.assertEqual([row['kind'] for row in snapshot['history']], ['failed'])

    def test_reselect_pending_request_is_cancelled_by_pause_and_selection_change(self):
        for restart in ('pause', 'selection'):
            with self.subTest(restart=restart):
                service, _, state = self.reselect_fixture()
                with patch.object(service, 'start_listening'):
                    self.assertTrue(service.request_reselect())
                if restart == 'pause':
                    service.pause()
                    self.assertFalse(service.snapshot()['can_reselect'])
                    service.resume()
                else:
                    service.start('3:5191', fallback_keys=('3:5190', None), listen=False)
                service.tick()
                self.assertEqual(state.picks, [])
                self.assertFalse(service.snapshot()['reselecting'])

    def test_reselect_panel_button_dispatches_only_to_existing_listener(self):
        from macroflow.ui.qt.forever_land_dialog import ForeverLandWindow

        panel = SimpleNamespace(service=Mock(), refresh=Mock(), status_label=Mock())
        panel.service.request_reselect.return_value = True
        ForeverLandWindow.request_reselect(panel)
        panel.service.request_reselect.assert_called_once_with()
        panel.refresh.assert_called_once_with()

    def test_priority_uses_first_available_material_and_skips_empty_slot(self):
        for occupied, backups, expected in (
            ([], ('3:5190', '3:5191'), [1]),
            ([1], ('3:5190', '3:5191'), [2]),
            ([1], (None, '3:5191'), [3]),
            ([1, 2], ('3:5190', '3:5191'), [3]),
            ([1, 2, 3], ('3:5190', '3:5191'), []),
        ):
            with self.subTest(occupied=occupied, backups=backups):
                client = self.priority_client()
                picked = []

                def send(role, name, params, stopped, **_):
                    if name == 'syncServerTime':
                        self.reply(client, 'callBackSyncServerTime', [1_000_000, 0])
                    elif name == 'getForeverLandUserBean':
                        self.reply(client, 'callbackGetForeverLandUserBean', [{'level': 50, 'pickTime': 0}])
                    elif name == 'getForeverLandPickBeans':
                        beans = [point(key, owner=999) for key in params[0] if key in occupied]
                        self.reply(client, 'callbackGetForeverLandPickBeans', [1, beans])
                    elif name == 'pickForeverLandItem':
                        picked.extend(params)
                        self.reply(client, 'callbackPickForeverLandItem',
                                   [1, point(params[0], owner=123, started=1_000_000), None])

                client.bridge.send.side_effect = send
                service = ForeverLandService(client=client)
                service.start('3:5189', fallback_keys=backups, listen=False)
                service.tick()
                self.assertEqual(picked, expected)

    def test_candidate_taken_during_recheck_does_not_skip_remaining_primary_points(self):
        client = self.priority_client()
        client.catalog['points'][1]['pickItemTid'] = 5189
        client.user = {'level': 50, 'pickTime': 0, 'pickBean': None}
        client.server_now = lambda: 1_000_000
        client.refresh = Mock(return_value=None)
        queries = []
        picked = []

        def send(role, name, params, stopped, **_):
            if name == 'getForeverLandPickBeans':
                queries.append(params[0])
                beans = [point(1, owner=999)] if params[0] == [1] else []
                self.reply(client, 'callbackGetForeverLandPickBeans', [1, beans])
            elif name == 'pickForeverLandItem':
                picked.extend(params)
                self.reply(client, 'callbackPickForeverLandItem',
                           [1, point(params[0], owner=123, started=1_000_000), None])

        client.bridge.send.side_effect = send
        service = ForeverLandService(client=client)
        service.start('3:5189', listen=False)
        service.tick()
        self.assertEqual(picked, [2])
        self.assertEqual(queries, [[1, 2], [1], [2]])

    def test_poll_detects_another_owner_and_restarts_priority_when_cooldown_ends(self):
        client = self.priority_client()
        clock = [0]
        client.clock = lambda: clock[0]
        own = point(2, owner=123, started=1_000_000)
        current_owner = [own]
        queries = []
        picked = []

        def send(role, name, params, stopped, **_):
            now = 1_580_000 + clock[0] * 1000
            if name == 'syncServerTime':
                self.reply(client, 'callBackSyncServerTime', [now, 0])
            elif name == 'getForeverLandUserBean':
                self.reply(client, 'callbackGetForeverLandUserBean',
                           [{'level': 50, 'pickTime': own['pickTime'],
                             'pickBean': own if clock[0] < 15 else None}])
            elif name == 'getForeverLandPickBeans':
                queries.append(params[0])
                self.reply(client, 'callbackGetForeverLandPickBeans',
                           [1, current_owner if 2 in params[0] else []])
            elif name == 'pickForeverLandItem':
                picked.extend(params)
                self.reply(client, 'callbackPickForeverLandItem',
                           [1, point(params[0], owner=123, started=now), own])

        client.bridge.send.side_effect = send
        service = ForeverLandService(client=client, clock=lambda: clock[0])
        service.start('3:5189', fallback_keys=('3:5190', '3:5191'), listen=False)
        service.tick()
        self.assertIn('正在采集备选 1', service.snapshot()['status'])
        self.assertEqual(queries, [[2]])

        current_owner[0] = point(2, owner=999, started=1_590_000)
        clock[0] = 14
        service.tick()
        self.assertEqual(queries, [[2]])
        clock[0] = 15
        service.tick()
        self.assertIn('已被抢', service.snapshot()['status'])
        self.assertEqual(picked, [])

        clock[0] = 20
        service.tick()
        self.assertEqual(picked, [1])
        self.assertIn('正在采集首选', service.snapshot()['status'])

    def test_native_post_rejects_point_when_fresher_state_reports_another_owner(self):
        client = self.client()
        client.user = {'level': 50, 'pickTime': 0, 'pickBean': None}
        client.server_now = lambda: 1_000_000
        client.refresh = Mock(return_value=None)
        picked = []

        def send(role, name, params, stopped, *, before_post=None, **_):
            if name == 'getForeverLandPickBeans':
                self.reply(client, 'callbackGetForeverLandPickBeans', [1, []])
            elif name == 'pickForeverLandItem':
                self.reply(client, 'callbackGetForeverLandPickBeans', [1, [point(params[0], owner=999)]])
                if not before_post():
                    return False
                picked.extend(params)
                self.reply(client, 'callbackPickForeverLandItem', [1, point(params[0], owner=123), None])

        client.bridge.send.side_effect = send
        service = ForeverLandService(client=client)
        service.start('3:5189', listen=False)
        service.tick()
        self.assertEqual(picked, [])
        self.assertFalse(client.unknown)

    def test_selection_change_before_native_post_cancels_old_point_without_unknown_result(self):
        client = self.priority_client()
        client.user = {'level': 50, 'pickTime': 0, 'pickBean': None}
        client.server_now = lambda: 1_000_000
        client.refresh = Mock(return_value=None)
        service = ForeverLandService(client=client)
        service.start('3:5189', listen=False)
        picked = []

        def send(role, name, params, stopped, *, before_post=None, **_):
            if name == 'getForeverLandPickBeans':
                self.reply(client, 'callbackGetForeverLandPickBeans', [1, []])
            elif name == 'pickForeverLandItem':
                if params == [1]:
                    service.start('3:5190', listen=False)
                if before_post and not before_post():
                    return False
                picked.extend(params)
                self.reply(client, 'callbackPickForeverLandItem',
                           [1, point(params[0], owner=123, started=1_000_000), None])

        client.bridge.send.side_effect = send
        service.tick()
        self.assertEqual(picked, [])
        self.assertFalse(client.unknown)
        service.tick()
        self.assertEqual(picked, [2])

    def test_backup_slots_are_restored_and_clear_with_the_primary(self):
        from macroflow.core import storage
        from macroflow.ui.qt.context import AppContext

        context = SimpleNamespace(settings={})
        with TemporaryDirectory() as folder, patch.object(storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'):
            service = ForeverLandService(client=self.priority_client(), persist_state=lambda state:
                                         AppContext._persist_forever_land_state(context, state))
            service.start('3:5189', fallback_keys=(None, '3:5191'), listen=False)
            saved = storage.load_app_settings()
            restored = ForeverLandService(client=self.priority_client(),
                                          category_key=saved['forever_land_category'],
                                          fallback_keys=saved['forever_land_fallbacks'])
            self.assertEqual(restored.snapshot()['fallback_keys'], (None, '3:5191'))
            with self.assertRaises(ValueError):
                restored.start('3:5189', fallback_keys=('3:5189', None), listen=False)
            service.clear_selection()
            self.assertEqual(storage.load_app_settings()['forever_land_fallbacks'], [None, None])

    def test_catalog_uses_official_filter_names_and_order_for_all_points(self):
        catalog = load_catalog()
        self.assertEqual(len(catalog['categories']), 40)
        self.assertEqual(len(catalog['points']), 3915)
        labels = {row['key']: row['label'] for row in catalog['categories']}
        self.assertEqual(len(labels), 40)
        self.assertEqual(len(set(labels.values())), 40)
        self.assertEqual(list(labels.values())[:4], [
            '资质宝石礼包Lv.1', '武器强化礼包Lv.1', '同步水晶', '同步水晶LV2',
        ])
        self.assertEqual(labels['4:39868'], '资质宝石礼包Lv.1')
        self.assertEqual(labels['3:5036'], '同步水晶')
        self.assertEqual(labels['3:5189'], '超能血清')
        self.assertIn('通用进阶碎片LV2', labels.values())

    def test_unoccupied_selected_material_points_only_no_stealing_or_exhausted_points(self):
        client = self.client()
        client.user = {'level': 50, 'pickTime': 0, 'pickBean': None}
        client.points = {1: point(1, owner=999), 2: point(2, amount=10), 3: point(3)}
        self.assertEqual([row['id'] for row in client.available_points('3:5189')
                          if client.point_available(row)], [3])

    def test_locked_tiers_are_never_candidates(self):
        client = self.client()
        client.user = {'level': 1, 'pickTime': 0, 'pickBean': None}
        client.points = {1: point()}
        self.assertEqual(client.available_points('3:5189'), [])

    def test_existing_gathering_is_preserved_until_finished_or_robbed(self):
        client = self.client()
        own = point(owner=123, started=1_000_000)
        client.user = {'level': 50, 'pickTime': 1_000_000, 'pickBean': own}
        client.points = {1: own}
        self.assertEqual(client.collection_state(1_060_000), ('active', client.catalog['points'][0]))
        self.assertEqual(client.collection_state(10_000_000), ('idle', None))
        client.points[1] = point(owner=999, started=1_000_000)
        self.assertEqual(client.collection_state(1_060_000), ('robbed', None))

    def test_outcome_unknown_stops_without_duplicate_mutation_even_after_new_start(self):
        client = self.client()
        with self.assertRaises(TimeoutError):
            client.pick(1, context=client.mutation_context())
        self.assertTrue(client.unknown)
        with self.assertRaises(RuntimeError):
            client.pick(1, context=client.mutation_context())
        self.assertEqual(client.bridge.send.call_count, 1)

    def test_pick_requires_matching_ack_not_some_other_point(self):
        client = self.client()
        def send(role, name, values, stopped, **_):
            self.assertEqual(role, 'festival')
            self.reply(client, 'callbackPickForeverLandItem', [1, point(2, owner=123), None])
        client.bridge.send.side_effect = send
        with self.assertRaises(TimeoutError):
            client.pick(1, context=client.mutation_context())

    def test_natural_login_discards_previous_account_state_and_inflight_ack(self):
        for login in ('callBackLoginSuccess', 'callBackGetUserDataByLogin'):
            with self.subTest(login=login):
                client = self.client()
                client.user = {'level':50, 'pickTime':0, 'pickBean':None}
                client.points = {1:point(1)}
                generation = client.generation
                def change_account(*_, **__):
                    self.reply(client, login, [{'userId':999}])
                    self.reply(client, 'callbackPickForeverLandItem', [1,point(1,owner=123),None])
                client.bridge.send.side_effect = change_account
                with self.assertRaises(RuntimeError):
                    client.pick(1, context=client.mutation_context())
                self.assertGreater(client.generation,generation)
                self.assertTrue(client.unknown)
                self.assertIsNone(client.user)
                self.assertEqual(client.points,{})
                with self.assertRaises(RuntimeError):
                    client.pick(1, context=client.mutation_context())
                self.assertEqual(client.bridge.send.call_count,1)

    def test_account_change_before_native_send_does_not_leave_an_unknown_pick(self):
        client = self.client()

        def change_account(*_, before_post, **__):
            self.reply(client, 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 100}}])
            return before_post()

        client.bridge.send.side_effect = change_account
        with self.assertRaises(SendContextChanged):
            client.pick(1, context=client.mutation_context())
        self.assertFalse(client.unknown)

    def test_pause_then_stop_can_resume_from_panel_with_one_explicit_click(self):
        from macroflow.ui.qt.forever_land_dialog import ForeverLandWindow
        service = ForeverLandService(client=self.priority_client())
        service.start('3:5189', fallback_keys=('3:5190', None), listen=False)
        service.pause()
        service.stop()
        panel = SimpleNamespace(service=service, refresh=Mock(), status_label=Mock())
        with patch.object(service,'start_listening'):
            ForeverLandWindow.toggle_pause(panel)
        self.assertTrue(service.running)
        self.assertFalse(service.paused)
        self.assertEqual(service.snapshot()['fallback_keys'], ('3:5190', None))

    def test_successful_pick_is_acknowledged_and_updates_current_point(self):
        client = self.client()
        client.user = {'level': 50, 'pickTime': 0, 'pickBean': None}
        client.bridge.send.side_effect = lambda *_, **__: self.reply(
            client, 'callbackPickForeverLandItem', [1, point(1, owner=123, started=1_000_000), None])
        client.pick(1, context=client.mutation_context())
        self.assertEqual(client.user['pickBean']['pickId'], 1)
        self.assertFalse(client.unknown)

    def test_service_does_not_interrupt_active_collection(self):
        client = Mock(account_uid=99, unknown=False, point_page=Mock(return_value=None))
        client.catalog = self.client().catalog
        client.collection_state.return_value = 'active', client.catalog['points'][0]
        client.server_now.return_value = 2_000_000
        client.cooldown_remaining.return_value = 0
        service = ForeverLandService(client=client, clock=lambda: 10)
        service.start('3:5189', listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        client.pick.assert_not_called()
        self.assertIn('正在采集', service.snapshot()['status'])

    def test_service_resumes_after_robbery_but_respects_ten_minute_cooldown(self):
        client = Mock(account_uid=99, unknown=False, point_page=Mock(return_value=None))
        client.catalog = self.client().catalog
        client.collection_state.return_value = 'robbed', None
        client.server_now.return_value = 2_000_000
        client.cooldown_remaining.side_effect = [60, 0]
        client.point_available.return_value = True
        client.available_points.return_value = [client.catalog['points'][2]]
        clock = [10]
        service = ForeverLandService(client=client, clock=lambda: clock[0])
        service.start('3:5189', listen=False)
        service._attach = Mock(return_value=True)
        service.tick()
        client.pick.assert_not_called()
        clock[0] = 80
        service.tick()
        client.pick.assert_called_once_with(3, context=client.mutation_context.return_value,
                                            before_post=ANY, post_scope=service.lock)

    def test_successful_empty_page_response_means_verified_unoccupied_points(self):
        client = self.client()
        client.bridge.send.side_effect = lambda *_: self.reply(
            client, 'callbackGetForeverLandPickBeans', [1, []])
        client.query_points([1, 2])
        self.assertEqual(set(client.points), {1, 2})
        self.assertEqual(client.points[1]['pickGCid'], 0)

    def test_stop_then_immediate_reenable_cannot_revive_an_inflight_mutation(self):
        client = self.client()
        def interrupted(*_, **__):
            client.stop()
            client.stopped.clear()
        client.bridge.send.side_effect = interrupted
        with self.assertRaises(RuntimeError):
            client.pick(1, context=client.mutation_context())
        self.assertTrue(client.unknown)
        self.assertEqual(client.bridge.send.call_count, 1)

    def test_category_change_during_sync_does_not_pick_from_the_old_selection(self):
        client = Mock(account_uid=99, unknown=False, point_page=Mock(return_value=None))
        client.catalog = self.client().catalog
        client.collection_state.return_value = 'idle', None
        client.cooldown_remaining.return_value = 0
        client.available_points.return_value = [{'id': 1}]
        client.point_available.return_value = True
        service = ForeverLandService(client=client, clock=lambda: 10)
        service.start('3:5189', listen=False)
        service._attach = Mock(return_value=True)
        client.query_points.side_effect = lambda *_: service.stop()
        service.tick()
        client.pick.assert_not_called()

    def test_resident_tick_retries_a_failed_clear_without_resuming_collection(self):
        from macroflow.core import storage
        from macroflow.ui.qt.context import AppContext

        client, context = self.client(), SimpleNamespace(settings={})
        clock = [10.0]
        with TemporaryDirectory() as folder, patch.object(storage, 'SETTINGS_PATH', Path(folder) / 'settings.json'), \
                patch.object(storage, 'save_app_settings', wraps=storage.save_app_settings,
                             side_effect=[DEFAULT, OSError('临时写入失败'), DEFAULT]) as save:
            service = ForeverLandService(client=client, clock=lambda: clock[0], persist_state=lambda state:
                                         AppContext._persist_forever_land_state(context, state))
            service.start('3:5189', listen=False)
            service.clear_selection()
            self.assertEqual(storage.load_app_settings()['forever_land_category'], '3:5189')
            self.assertIn('采集记录暂未保存', service.snapshot()['status'])

            service.tick()
            self.assertEqual(save.call_count, 2)
            clock[0] += 10
            service.tick()

            saved = storage.load_app_settings()
            restored = ForeverLandService(category_key=saved['forever_land_category'],
                                          saved_snapshot=saved['forever_land_snapshot'])
            self.assertIsNone(restored.snapshot()['category_key'])
            self.assertFalse(restored.running)
            self.assertNotIn('采集记录暂未保存', service.snapshot()['status'])
            self.assertEqual(save.call_count, 3)
            client.bridge.send.assert_not_called()

    def test_close_saves_a_pending_confirmation_under_its_original_account(self):
        client = self.client()
        client.bridge.close = Mock()
        persist = Mock(side_effect=[None, OSError('临时写入失败'), None])
        service = ForeverLandService(client=client, persist_state=persist)
        service.start('3:5189', listen=False)
        original_scope = service._scope()
        service._confirm(original_scope, '账号 A 正在采集')
        self.assertIn('采集记录暂未保存', service.snapshot()['status'])
        self.reply(client, 'callbackGetClientRpgUserInfo', [{'rpgBean': {'uid': 100}}])
        service.pause()
        service.close()

        self.assertEqual(persist.call_count, 3)
        saved = persist.call_args.args[0]['snapshot']
        self.assertEqual(set(saved['accounts']), {original_scope[2]})
        self.assertEqual(saved['accounts'][original_scope[2]]['status'], '账号 A 正在采集')
        self.assertNotIn('账号 A', service.snapshot()['status'])

    def test_panel_only_uses_method_fakes_and_closing_keeps_resident_collection(self):
        from macroflow.ui.qt.forever_land_dialog import ForeverLandWindow
        panel = SimpleNamespace(service=Mock(), category_combo=Mock(), fallback_combos=(Mock(), Mock()),
                                refresh=Mock(), status_label=Mock(), sync_selection=Mock())
        panel.category_combo.currentData.return_value = '3:5189'
        panel.fallback_combos[0].currentData.return_value = None
        panel.fallback_combos[1].currentData.return_value = '3:5191'
        ForeverLandWindow.apply_selection(panel)
        panel.service.start.assert_called_once_with('3:5189', fallback_keys=(None, '3:5191'))
        panel.service.stop.assert_not_called()
        panel._timer, panel.context = Mock(), SimpleNamespace(forever_land_window=panel)
        ForeverLandWindow.dispose_panel(panel)
        panel.service.stop.assert_not_called()
        self.assertIsNone(panel.context.forever_land_window)


if __name__ == '__main__':
    unittest.main()
