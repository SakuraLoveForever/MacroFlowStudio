"""Track progress and report confirmed results across adventure sweep modes."""
from collections import Counter
from collections.abc import Mapping
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import threading
import time

from macroflow.execution.adventure_bridge import AdventureBridge, SendContextChanged
from macroflow.execution.adventure_sweep import AdventureSweepClient, ENDLESS_ZONE_MODES
from macroflow.execution.lobby_rewards import lobby_pid
from macroflow.services.background_diagnostics import report_background_failure


class AdventureSweepService:
    def __init__(self, *, client=None, warehouse=None, state=None, persist_state=None,
                 clock=time.monotonic, busy_provider=None, on_log=None):
        self.client = client if client is not None else AdventureSweepClient()
        self.warehouse, self.persist_state = warehouse, persist_state
        self.clock, self.busy_provider = clock, busy_provider
        self.on_log = on_log
        self.lock = threading.RLock()
        self.closed = threading.Event()
        self.refresh_requested = threading.Event()
        self.listener = None
        self.running = self.busy = False
        self.outcome = 'idle'
        state = state if isinstance(state, dict) else {}
        self.enabled = {key: state.get('enabled', {}).get(key, True) is True
                        for key in ('trial', 'forbidden')}
        self._mainline_levels = {level['id']: level for level in self.client.catalog.get('mainline', ())}
        selected = state.get('mainline_level_ids')
        self.mainline_level_ids = self._selected_mainline(selected) if isinstance(selected, list) else None
        self._endless_zone_modes = ()
        self.progress = copy.deepcopy(state.get('progress', {})) if isinstance(state.get('progress'), dict) else {}
        self.current_key = None
        self._quick_targets = {}
        self._stock_ceiling = {}
        self._mainline_done = set()
        self._reuse_snapshot = False
        self.rows = []
        self.next_poll = 0
        self.status = '逐关扫荡：先扫免费次数，勇者试炼再按 MAX 快速扫荡'
        self.member_status = '等待同步冒险会员状态'

    def _log(self, text):
        if self.on_log is not None:
            try:
                self.on_log(f'[冒险火力扫荡] {text}')
            except Exception as exc:
                report_background_failure('adventure_sweep_log', exc)

    def _set_status(self, text, *, log=True):
        changed = self.status != text
        self.status = text
        if log and changed:
            self._log(text)

    def state(self):
        with self.lock:
            state = {'enabled': dict(self.enabled), 'progress': copy.deepcopy(self.progress)}
            if self.mainline_level_ids is not None:
                state['mainline_level_ids'] = list(self.mainline_level_ids)
            return state

    def _selected_mainline(self, ids):
        return tuple(dict.fromkeys(level for level in ids if type(level) is int and level in self._mainline_levels))

    def _save(self):
        if self.persist_state is not None:
            try:
                self.persist_state(self.state())
            except Exception as exc:
                self.running = False
                self.outcome = 'error'
                self._set_status(f'保存扫荡进度失败，已停止：{exc}')
                raise

    def start(self, enabled, *, mainline_level_ids=(), endless_zone_modes=(), listen=True):
        if self.closed.is_set():
            raise RuntimeError('扫荡插件已关闭')
        enabled = {key: enabled.get(key) is True for key in ('trial', 'forbidden')}
        mainline_level_ids = self._selected_mainline(mainline_level_ids)
        endless_zone_modes = tuple(endless_zone_modes)
        if any(not isinstance(mode, str) or mode not in ENDLESS_ZONE_MODES for mode in endless_zone_modes):
            raise ValueError('无尽战区模式无效')
        endless_zone_modes = tuple(dict.fromkeys(endless_zone_modes))
        if endless_zone_modes and self.persist_state is None:
            raise RuntimeError('无尽战区扫荡需要保存待确认进度')
        if not any(enabled.values()) and not mainline_level_ids and not endless_zone_modes:
            raise ValueError('请选择扫荡范围，勾选主线时至少选择一关')
        with self.lock:
            if self.busy:
                raise RuntimeError('扫荡请求正在收尾，请稍后再开始')
            self.enabled = enabled
            self.mainline_level_ids = mainline_level_ids
            self._endless_zone_modes = endless_zone_modes
            self._mainline_done.clear()
            self._quick_targets.clear()
            self._reuse_snapshot = False
            self._save()
            self.running = True
            self.outcome = 'running'
            self.client.stopped.clear()
            self.next_poll = 0
            self.status = '正在同步全部已解锁关卡'
            scope = [name for key, name in (('trial', '勇者试炼'), ('forbidden', '禁区')) if enabled[key]]
            if mainline_level_ids:
                scope.append(f'主线（{len(mainline_level_ids)} 关）')
            scope.extend(ENDLESS_ZONE_MODES[mode]['name'] for mode in endless_zone_modes)
            self._log(f"开始扫荡：{'、'.join(scope)}；正在同步状态")
        if listen:
            self.start_listening()

    def start_listening(self):
        with self.lock:
            if self.listener is None and not self.closed.is_set():
                self.listener = threading.Thread(target=self._listen, name='MacroFlowAdventureSweep', daemon=True)
                self.listener.start()

    def stop(self):
        with self.lock:
            was_running = self.running
            self.running = False
            self.outcome = 'stopped'
            self.client.stop()
            self._set_status('扫荡已停止；已确认进度已保存', log=was_running)

    def request_refresh(self):
        self.next_poll = 0
        self.refresh_requested.set()
        self.start_listening()

    def _attach(self):
        bridge = self.client.bridge
        if bridge is not None and (bridge.session is None or self.client.stopped.is_set()):
            self.client.close()
            bridge = None
        if bridge is None:
            self.client.stopped.clear()
            pid = lobby_pid()
            if pid is None:
                self._set_status('等待游戏大厅登录', log=self.running)
                return False
            bridge = self.client.bridge = AdventureBridge(self.client, require_unity=False)
            try:
                bridge.connect(pid)
            except Exception:
                self.client.bridge = None
                bridge.close()
                raise
        if bridge.master_socket is None:
            bridge.probe_master(self.client.stopped)
            self._set_status('等待识别游戏大厅账号连接', log=self.running)
            return False
        return True

    def _inventory_items(self, *, account_uid=None):
        warehouse = self.warehouse
        if warehouse is None or warehouse.bridge.pid != self.client.bridge.pid:
            return None
        snapshot = warehouse.inventory.snapshot()
        if not snapshot['ready'] or (account_uid is not None and snapshot.get('account_uid') != account_uid):
            return None
        if not self._stock_ceiling:
            return snapshot['items']
        # Keep confirmed debits visible until the separate warehouse listener catches up.
        stale, items = {}, []
        for item in snapshot['items']:
            limit = self._stock_ceiling.get(item['id'])
            if limit is not None and item['amount'] > limit:
                stale[item['id']] = limit
                item = {**item, 'amount': limit}
            items.append(item)
        self._stock_ceiling = stale
        return items

    def _stock(self, tid):
        items = self._inventory_items()
        return None if items is None else sum(row['amount'] for row in items
                                              if row['type'] == 3 and row['tid'] == tid)

    def _available_item(self, tid, *, account_uid=None):
        items = self._inventory_items(account_uid=account_uid)
        return next((dict(row) for row in items or []
                     if row['type'] == 3 and row['tid'] == tid and row['amount'] > 0), None)

    def _root(self):
        user = self.client.user
        day = datetime.fromtimestamp(self.client.server_now() / 1000,
                                     timezone(timedelta(hours=8))).date().isoformat()
        account = hashlib.sha256(str(user['uid']).encode()).hexdigest()
        key = account + ':' + day
        if self.current_key != key:
            self.progress = {k: v for k, v in self.progress.items()
                             if k.endswith(':' + day) or self._endless_pending(v)}
            self.current_key = key
            self._quick_targets.clear()
            self._stock_ceiling.clear()
            self._mainline_done.clear()
            self.client.unknown = False
        return self.progress.setdefault(key, {'rows': {}, 'pending': None})

    def _eligible(self):
        user, completed = self.client.user, self.client.completed
        result = []
        for level in self.client.catalog['levels']:
            if not self.enabled[level['group']]:
                continue
            diff = next((row for row in level['options'] if user['lv'] >= row['limit_lv']
                         and (row['id'] in completed or not row['pre']
                              or any(key in completed for key in row['pre']))), None)
            if diff is not None:
                result.append((level, diff))
        return result

    def _mutation(self, root, pending, action, confirmed):
        root['pending'] = pending
        try:
            self._save()  # A crash or cancellation must leave an explicit non-replay marker.
        except Exception:
            root['pending'] = None  # No action was attempted.
            raise
        if self.closed.is_set() or not self.running:
            root['pending'] = None
            self._save()
            raise InterruptedError('扫荡已停止')
        try:
            action()
        except InterruptedError:
            if not self.client.unknown:
                root['pending'] = None
                self._save()
            raise
        confirmed()
        root['pending'] = None
        self._save()
        return True

    def _quota(self, diff):
        used = self.client.user['challengeNumRecord'].get(str(diff['quota_type']), 0)
        return max(0, diff['quota_max'] - used)

    def _used_raids(self, diff):
        return self.client.user['raidNumRecord'].get(str(diff['raid_type']), 0)

    def _raids_remaining(self, diff, saved):
        return max(0, diff['raid_max'] - max(self._used_raids(diff), saved['free'] + saved['quick']))

    @staticmethod
    def _saved_row(root, stage):
        return root['rows'].setdefault(stage, {'free': 0, 'quick': 0, 'free_closed': False})

    def _pending_stage(self, pending):
        if isinstance(pending, dict):
            return pending.get('stage'), pending
        if isinstance(pending, str):
            label, _, amount = pending.rpartition(' × ')
            name, _, field = label.rpartition(' ')
            for level in self.client.catalog['levels']:
                if pending == f"恢复 {level['name']} 挑战次数":
                    return str(level['id']), {'field': 'restore'}
                if name == level['name'] and field in ('free', 'quick') and amount.isdecimal():
                    return str(level['id']), {'field': field, 'count': int(amount)}
        return None, None

    def _reconcile_pending(self, root, member):
        pending = root['pending']
        deferred = root.get('deferred', {})
        recovered = None
        if pending == '使用1天会员卡' or self._endless_pending(root) == 'endless_zone_member':
            if not member:
                return False
            recovered = '已核实上次操作：1 天冒险会员已生效'
        elif isinstance(pending, dict) and pending.get('field') == 'mainline':
            if not self._reconcile_mainline(root, pending):
                return False
        elif self._endless_pending(root) == 'endless_zone':
            counts = self._reconcile_endless_zone(pending)
            if counts is None:
                return False
            diff = ENDLESS_ZONE_MODES[pending['mode']]
            recovered = f"已核实上次操作：{diff['name']}累计扫荡 {counts[1]}/{diff['raid_max']} 次"
        elif pending:
            stage, operation = self._pending_stage(pending)
            if not any(stage == str(level['id']) for level in self.client.catalog['levels']):
                return False
            deferred[stage] = operation

        changed = bool(pending)
        for level in self.client.catalog['levels']:
            stage = str(level['id'])
            if stage not in deferred:
                continue
            operation = deferred[stage]
            saved = self._saved_row(root, stage)
            # All difficulties of a stage share the daily raid and challenge counters.
            diff = level['options'][0]
            field = operation.get('field') if isinstance(operation, dict) else None
            if field == 'restore':
                if not self._quota(diff):
                    continue
                saved['free_closed'] = True
                item_id, stock_after = operation.get('item_id'), operation.get('stock_after')
                if isinstance(item_id, str) and type(stock_after) is int and stock_after >= 0:
                    self._stock_ceiling[item_id] = stock_after
            elif field in ('free', 'quick'):
                count, raid_before = operation.get('count'), operation.get('raid_before', 0)
                if type(count) is not int or not 0 < count <= diff['quota_max']:
                    continue
                if type(raid_before) is not int or raid_before < 0:
                    continue
                before = max(raid_before, saved['free'] + saved['quick'])
                if self._used_raids(diff) < before + count:
                    continue
                saved[field] += count
            else:
                continue
            del deferred[stage]
            changed = True

        if changed:
            root['pending'] = None
            if deferred:
                root['deferred'] = deferred
            else:
                root.pop('deferred', None)
            self.client.unknown = False
            self._save()
            if recovered:
                self._log(recovered)
        return True

    @staticmethod
    def _endless_pending(root):
        pending = root.get('pending') if isinstance(root, dict) else None
        field = pending.get('field') if isinstance(pending, dict) else None
        return field if field in ('endless_zone', 'endless_zone_member') else None

    def _endless_zone_counters(self, diff):
        user = self.client.user or {}
        challenge, raids = user.get('challengeNumRecord'), user.get('raidNumRecord')
        if not isinstance(challenge, Mapping) or not isinstance(raids, Mapping):
            return None
        # The native quota getters interpret a missing mode key in a valid map as zero.
        counts = challenge.get(str(diff['quota_type']), 0), raids.get(str(diff['raid_type']), 0)
        return counts if all(type(count) is int and count >= 0 for count in counts) else None

    def _endless_zone_availability(self, diff):
        user = self.client.user or {}
        waves = user.get('endless_zone_waves', {})
        wave = waves.get(str(diff['quota_type'])) if isinstance(waves, Mapping) else None
        if user.get('lv', 0) < diff['limit_lv']:
            return None, '未达到等级要求'
        if type(wave) is not int or wave <= 0:
            return None, '尚未同步有效波次进度'
        counts = self._endless_zone_counters(diff)
        if counts is None:
            return None, '次数数据尚未同步'
        if counts[0] >= diff['quota_max'] or counts[1] >= diff['raid_max']:
            return None, f"次数已用完（挑战 {counts[0]}/{diff['quota_max']}，扫荡 {counts[1]}/{diff['raid_max']}）"
        return counts, ''

    def _reconcile_endless_zone(self, pending):
        mode = pending.get('mode')
        diff = ENDLESS_ZONE_MODES.get(mode) if isinstance(mode, str) else None
        if diff is None:
            return None
        challenge_before, raid_before = pending.get('challenge_before'), pending.get('raid_before')
        counts = self._endless_zone_counters(diff)
        if (counts is not None and type(challenge_before) is int and type(raid_before) is int
                and 0 <= challenge_before < diff['quota_max'] and 0 <= raid_before < diff['raid_max']
                and counts[0] > challenge_before and counts[1] > raid_before):
            return counts
        return None

    def _activate_member(self, root, context, *, before_send=None):
        account_uid = context[1] if before_send is not None else None
        item = self._available_item(self.client.catalog['membership_tid'], account_uid=account_uid)
        if item is None:
            self._set_status('等待仓库同步或冒险会员卡（1天）；不会使用其他时长卡')
            return False

        def verify_member():
            self.client.refresh()
            if before_send is not None and self.client.mutation_context() != context:
                raise RuntimeError('会员卡结果尚未在原账号连接确认')
            if self.client.user['vipExpireTimestamp'] <= self.client.server_now() / 1000:
                raise RuntimeError('会员卡使用已回应，但会员生效尚未确认')
            root['member_used'] = True

        pending = '使用1天会员卡'
        item_options = {}
        if before_send is not None:
            pending = {'field': 'endless_zone_member'}

            def validate_item():
                current = self._available_item(self.client.catalog['membership_tid'], account_uid=account_uid)
                if current is None or current['id'] != item['id']:
                    raise SendContextChanged('仓库 1 天会员卡已变化，本次未使用')
                return before_send()

            item_options['before_send'] = validate_item
        self._set_status('冒险会员未生效，准备使用 1 天冒险会员卡 × 1')
        progressed = self._mutation(root, pending,
            lambda: self.client.use_item(item['id'], 1, context=context, **item_options), verify_member)
        self.member_status = '冒险会员：已生效 · 本轮已使用 1 天卡 × 1'
        self._set_status('已确认 1 天冒险会员生效，接着扫荡')
        return progressed

    def _run_endless_zone(self, root, context, member):
        account = self.current_key.split(':', 1)[0]
        if any(key != self.current_key and key.startswith(account + ':') and self._endless_pending(entry)
               for key, entry in self.progress.items()):
            self.running = False
            self.outcome = 'error'
            self._set_status('此前无尽战区操作结果未确认；未重复使用道具或扫荡')
            return False
        unavailable = []
        for mode in self._endless_zone_modes:
            diff = ENDLESS_ZONE_MODES[mode]
            counts, reason = self._endless_zone_availability(diff)
            if counts is not None:
                break
            unavailable.append(f"{diff['name']}：{reason}")
        else:
            self.running = False
            self.outcome = 'completed'
            self._set_status('所选无尽战区无可扫荡次数或未同步有效进度；' + '；'.join(unavailable))
            return False

        def validate():
            user = self.client.user
            if (user is None or (user['vipExpireTimestamp'] > self.client.server_now() / 1000) != member
                    or self._endless_zone_availability(diff)[0] != counts):
                raise SendContextChanged('无尽战区会员或扫荡条件已变化，本次请求尚未发送')
            return True

        if not member:
            return self._activate_member(root, context, before_send=validate)
        pending = {'field': 'endless_zone', 'mode': mode, 'challenge_before': counts[0], 'raid_before': counts[1]}

        confirmed_counts = None

        def confirm():
            nonlocal confirmed_counts
            self.client.refresh()
            if self.client.mutation_context() == context:
                confirmed_counts = self._reconcile_endless_zone(pending)
            if confirmed_counts is None:
                raise RuntimeError('无尽战区扫荡次数变化尚未确认')

        self._set_status(f"{diff['name']}：正在扫荡 1 次（已扫 {counts[1]}/{diff['raid_max']}）")
        progressed = self._mutation(root, pending,
            lambda: self.client.raid(diff, 1, context=context, before_send=validate), confirm)
        self._set_status(f"{diff['name']}：会员扫荡 1 次已确认（累计 {confirmed_counts[1]}/{diff['raid_max']}）")
        return progressed

    def _mainline_stock(self, root, *, settle=False):
        warehouse = self.warehouse
        if warehouse is None or warehouse.bridge.pid != self.client.bridge.pid:
            return None
        snapshot = warehouse.inventory.snapshot(include_stock_observations=True)
        if not snapshot['ready'] or snapshot.get('account_uid') != self.client.user['uid']:
            return None
        stock = Counter()
        for item in snapshot['items']:
            if item['type'] == 3:
                stock[str(item['tid'])] += item['amount']
        # A raid can consume multiple stacks. Wait for a newer complete login or
        # an authoritative total at or below the expected post-raid balance.
        caps = root.get('mainline_stock_caps', {})
        observations = snapshot.get('stock_observations', {})
        for key, (limit, after) in list(caps.items()):
            if snapshot.get('stock_snapshot_at', 0) > after or any(
                    seen > after and amount <= limit for seen, amount in observations.get(key, ())):
                if settle:
                    del caps[key]
            else:
                stock[key] = min(stock[key], limit)
        return stock

    def _mainline_rows(self, root):
        active = None
        if not self.mainline_level_ids:
            return active
        stock = self._mainline_stock(root, settle=True)
        points = self.client.user.get('normalActionPoint')
        pending = root['pending']
        pending_stage = (pending.get('stage') if isinstance(pending, dict) and pending.get('field') == 'mainline'
                         else None)
        for level_id in self.mainline_level_ids:
            level = self._mainline_levels[level_id]
            diff = level['options'][0]
            saved = self._saved_row(root, str(level_id))
            remaining = self._raids_remaining(diff, saved)
            used = diff['raid_max'] - remaining
            target, count, complete = used, 0, False
            if pending_stage == str(level_id):
                status, target = '扫荡结果待服务器确认', None
            elif diff['id'] not in self.client.completed or self.client.user['lv'] < diff['limit_lv']:
                status = '专家难度未通关或等级不足'
            elif level_id in self._mainline_done:
                status, complete = '已完成本关 MAX', True
            elif not remaining:
                status, complete = '已达本关扫荡上限', True
            elif stock is None:
                status, target = '等待同步本账号库存', None
            elif points is None:
                status, target = '等待同步体力', None
            elif stock[str(diff['ticket_tid'])] < diff['ticket_cost']:
                status = '专家扫荡卡不足'
            elif diff['entry_tid'] and not stock[str(diff['entry_tid'])]:
                status = '本关入场卡不足'
            elif points < diff['action_cost']:
                status = '体力不足'
            else:
                count = min(remaining, stock[str(diff['ticket_tid'])] // diff['ticket_cost'],
                            points // diff['action_cost'])
                if diff['entry_tid']:
                    count = min(count, stock[str(diff['entry_tid'])])
                target += count
                status = f'等待扫荡 MAX {count} 次'
            row = {**level, 'difficulty': 6, 'free': 0, 'quick': used,
                   'quick_target': target, 'target': target if target is not None else used,
                   'complete': complete, 'status': status}
            self.rows.append(row)
            if active is None and (count or target is None):
                active = row, diff, count, stock
        return active

    def _confirm_mainline(self, root, stage, count, stock_after, requested_at):
        self._saved_row(root, stage)['quick'] += count
        root.setdefault('mainline_stock_caps', {}).update(
            {key: [amount, requested_at] for key, amount in stock_after.items()})
        self._mainline_done.add(int(stage))

    def _reconcile_mainline(self, root, pending):
        stage, count = pending.get('stage'), pending.get('count')
        if not isinstance(stage, str) or not stage.isdecimal():
            return False
        level = self._mainline_levels.get(int(stage))
        if level is None or type(count) is not int:
            return False
        diff = level['options'][0]
        before, stock_after = pending.get('raid_before'), pending.get('stock_after')
        requested_at = pending.get('requested_at')
        keys = {str(tid) for tid in (diff['ticket_tid'], diff['entry_tid']) if tid}
        if (type(before) is not int or not 0 <= before < before + count <= diff['raid_max']
                or not isinstance(stock_after, dict) or keys != stock_after.keys()
                or any(type(value) is not int or value < 0 for value in stock_after.values())
                or type(requested_at) is not int or requested_at <= 0
                or self._used_raids(diff) < before + count):
            return False
        self._confirm_mainline(root, stage, count, stock_after, requested_at)
        return True

    def _run_mainline(self, root, action, context):
        row, diff, count, stock = action
        name = row['name']
        if not count:
            self._set_status(f"{name}：{row['status']}")
            return False
        stage = str(row['id'])
        raid_before = self._used_raids(diff)
        costs = {str(diff['ticket_tid']): count * diff['ticket_cost']}
        if diff['entry_tid']:
            costs[str(diff['entry_tid'])] = count
        stock_after = {key: stock[key] - amount for key, amount in costs.items()}
        requested_at = time.time_ns()
        pending = {'stage': stage, 'field': 'mainline', 'count': count, 'requested_at': requested_at,
                   'raid_before': raid_before, 'stock_after': stock_after}

        def validate():
            latest = self._mainline_stock(root)
            user = self.client.user
            if (latest is None or any(latest[key] != stock[key] for key in costs)
                    or user.get('normalActionPoint', 0) < count * diff['action_cost']
                    or diff['id'] not in self.client.completed or user['lv'] < diff['limit_lv']
                    or self._used_raids(diff) != raid_before):
                raise SendContextChanged('主线扫荡条件已变化，本次请求尚未发送')
            return True

        def confirmed():
            self._confirm_mainline(root, stage, count, stock_after, requested_at)
            row['quick'] += count
            row['complete'] = True
            row['status'] = '已完成本关 MAX'

        self._set_status(f'{name}：正在扫荡专家 MAX {count} 次')
        progressed = self._mutation(root, pending,
            lambda: self.client.raid(diff, count, context=context, before_send=validate), confirmed)
        self._set_status(f'{name}：专家扫荡 MAX {count} 次已确认')
        return progressed

    def tick(self):
        with self.lock:
            if (self.closed.is_set() or (not self.running and not self.refresh_requested.is_set())
                    or self.busy or self.clock() < self.next_poll):
                return
            self.busy = True
        progressed = False
        force_fresh = False
        try:
            if self.busy_provider is not None and self.busy_provider():
                self._set_status('等待脚本、工作流或录制结束后自动扫荡', log=self.running)
                return
            if not self._attach():
                return
            fresh = not self._reuse_snapshot or self.refresh_requested.is_set()
            if not fresh:
                self.client.refresh(reuse=True)
            else:
                self.client.refresh()
            self.refresh_requested.clear()
            context = self.client.mutation_context()
            root = self._root()
            stages = self._eligible()
            member = self.client.user['vipExpireTimestamp'] > self.client.server_now() / 1000
            if (fresh or root['pending']) and not self._reconcile_pending(root, member):
                self.running = False
                self.outcome = 'error'
                self.rows = [row for row in self.rows if row['group'] != 'mainline']
                self._mainline_rows(root)
                self._set_status('上次操作结果未确认，今日进度已保留；未重复使用道具或扫荡')
                return
            self.rows = []
            active = None
            deferred_names = []
            for level, diff in stages:
                stage = str(level['id'])
                saved = self._saved_row(root, stage)
                deferred = stage in root.get('deferred', {})
                if deferred:
                    deferred_names.append(level['name'])
                available = self._quota(diff)
                raids_remaining = self._raids_remaining(diff, saved)
                free_remaining = (0 if saved['free_closed'] else
                                  min(3 - saved['free'], available, raids_remaining))
                quick_limit = 0
                if level['group'] == 'trial':
                    quick_limit = None
                    selected = self._quick_targets.get(level['id'])
                    if not deferred and not free_remaining and (active is None or selected is not None):
                        stock = self._stock(level['sandglass_tid'])
                        if stock is not None or selected is not None or not raids_remaining:
                            # The game's MAX uses the quota left after free raids have settled.
                            extra = raids_remaining if stock is None else min(raids_remaining, available + stock)
                            quick_limit = saved['quick'] + extra
                            if selected is not None:
                                quick_limit = min(selected, quick_limit)
                            if self.running and member:
                                self._quick_targets[level['id']] = quick_limit
                if (not deferred and not free_remaining and saved['free'] < 3 and not saved['free_closed']
                        and active is None and self.running and member):
                    saved['free_closed'] = True
                    if quick_limit is None:
                        self._save()
                complete = (not deferred and not free_remaining and quick_limit is not None
                            and saved['quick'] >= quick_limit)
                row = {**level, 'difficulty': diff['kind'], 'free': saved['free'],
                    'quick': saved['quick'], 'quick_target': quick_limit,
                    'target': saved['free'] + free_remaining + (quick_limit or 0),
                    'complete': complete,
                    'status': ('已完成' if saved['free'] >= 3 else '免费额度已用完') if complete else '等待'}
                if deferred:
                    row['status'] = '结果待确认，本轮跳过'
                self.rows.append(row)
                if active is None and not complete and not deferred:
                    active = (row, diff, saved, free_remaining, available)
            mainline_action = self._mainline_rows(root)
            if not stages and not self.mainline_level_ids and not self._endless_zone_modes:
                self._set_status('尚无可扫荡的已解锁关卡，等待同步', log=self.running)
                return
            self.member_status = ('冒险会员：已生效' + (' · 今日已使用 1 天卡 × 1' if root.get('member_used') else '')
                                  if member else '冒险会员：未生效')
            if not self.running:
                self.status = '已同步全部已解锁关卡，点击开始扫荡'
                return
            if active is None:
                if self.mainline_level_ids and not fresh:
                    # Recompute from a fresh profile even if the cached budget was too small to act.
                    force_fresh = True
                    progressed = True
                    return progressed
                if mainline_action is not None:
                    force_fresh = True
                    progressed = self._run_mainline(root, mainline_action, context)
                    return progressed
                if self._endless_zone_modes:
                    force_fresh = True
                    progressed = self._run_endless_zone(root, context, member) if fresh else True
                    return progressed
                self.running = False
                self.outcome = 'error' if deferred_names else 'completed'
                blocked = [row for row in self.rows if row['group'] == 'mainline' and not row['complete']]
                if deferred_names:
                    summary = f"其余关卡已处理，结果待确认的关卡已跳过：{'、'.join(deferred_names)}"
                elif self.mainline_level_ids:
                    summary = ('所选关卡已处理，未扫荡原因见关卡状态' if blocked
                               else '所选关卡扫荡完成，今日已确认进度已保存')
                else:
                    summary = '全部已解锁关卡扫荡完成；今日已确认进度已保存'
                self._save()
                for row in blocked:
                    self._log(f"主线跳过 {row['name']}：{row['status']}")
                self._set_status(summary)
                return
            if not member:
                progressed = self._activate_member(root, context)
                return progressed
            row, diff, saved, free_count, available = active
            name = row['name']
            if free_count:
                field, count = 'free', free_count
            else:
                field, target = 'quick', row['quick_target']
                if target is None:
                    self._set_status(f'{name}：等待本关仓库同步后选择 MAX')
                    return
                count = min(target - saved['quick'], available)
                if not count:
                    item = self._available_item(row['sandglass_tid'])
                    if item is None:
                        self._set_status(f'{name}：等待本关沙漏库存同步')
                        return
                    amount = min(target - saved['quick'], diff['quota_max'], item['amount'])
                    stock_after = item['amount'] - amount
                    def remember_debit():
                        self._stock_ceiling[item['id']] = stock_after
                    pending = {'stage': str(row['id']), 'field': 'restore',
                               'item_id': item['id'], 'stock_after': stock_after}
                    self._set_status(f'{name}：准备恢复挑战次数 × {amount}')
                    progressed = self._mutation(root, pending,
                        lambda: self.client.use_item(item['id'], amount, context=context,
                                                     quota_type=diff['quota_type']), remember_debit)
                    self._set_status(f"{name}：已确认恢复挑战次数，快速扫荡 MAX {saved['quick']}/{target}，继续")
                    return progressed
            def confirmed():
                saved[field] += count
                row[field] = saved[field]
                row['status'] = '进行中'
            pending = {'stage': str(row['id']), 'field': field, 'count': count,
                       'raid_before': self._used_raids(diff)}
            kind = '会员免费' if free_count else '快速'
            self._set_status(f'{name}：正在{kind}扫荡 {count} 次')
            progressed = self._mutation(root, pending,
                                        lambda: self.client.raid(diff, count, context=context), confirmed)
            self._set_status(f'{name}：{kind}扫荡 {count} 次已确认')
            return progressed
        except Exception as exc:
            root = self.progress.get(self.current_key, {})
            if self.running and root.get('pending'):
                self._set_status(f'操作尚未确认，正在核对扫荡状态：{exc}')
            elif self.running and self.client.unknown:
                self.running = False
                self.outcome = 'error'
                self._set_status(f'操作尚未确认，已停止且未重发：{exc}')
                report_background_failure('adventure_sweep', exc)
            elif self.running:
                self._set_status(f'等待重新同步扫荡状态：{exc}')
        finally:
            with self.lock:
                self.busy = False
                self._reuse_snapshot = progressed and not force_fresh
                self.next_poll = self.clock() if progressed else self.clock() + 1

    def _listen(self):
        while not self.closed.is_set():
            if not self.tick():
                self.closed.wait(.2)

    def snapshot(self):
        with self.lock:
            return {'running': self.running, 'busy': self.busy, 'outcome': self.outcome, 'enabled': dict(self.enabled),
                    'mainline_level_ids': None if self.mainline_level_ids is None else list(self.mainline_level_ids),
                    'endless_zone_modes': self._endless_zone_modes,
                    'status': self.status, 'member_status': self.member_status,
                    'rows': [dict(row) for row in self.rows]}

    def close(self):
        self.closed.set()
        self.stop()
        threading.Thread(target=self.client.close, name='MacroFlowSweepDetach', daemon=True).start()
