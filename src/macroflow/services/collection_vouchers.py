"""Application-owned collection automation; dialogs only select scope and poll state."""
from __future__ import annotations

import copy
from collections import deque
from datetime import datetime
import json
import os
from pathlib import Path
import threading

from macroflow.core.storage import _write_json
from macroflow.execution.collection_vouchers import CollectionRestartRequired, CollectionVerificationRequired, CollectionVouchersClient


class CollectionVouchersService:
    def __init__(self, *, warehouse, state=None, persist_state=None, busy_provider=None,
                 on_log=None, client=None, thread_factory=threading.Thread, state_path=None):
        if state is None and persist_state is None:
            path = Path(state_path) if state_path is not None else Path(os.environ['LOCALAPPDATA']) / 'MacroFlowStudio/collection-automation.json'
            path.parent.mkdir(parents=True, exist_ok=True)
            state = json.loads(path.read_text('utf-8')) if path.exists() else {}
            persist_state = lambda value: _write_json(path, value)
        self.warehouse, self.persist_state = warehouse, persist_state
        self.busy_provider, self.on_log, self.thread_factory = busy_provider, on_log, thread_factory
        self.lock = threading.RLock()
        self.operation_lock = threading.RLock()
        self.closed = threading.Event()
        self.worker = None
        self.running = False
        supplied_state = state is not None
        state = state if isinstance(state, dict) else {}
        self._operation = copy.deepcopy(state.get('operation') if supplied_state or client is None else client.operation)
        self._blocked = copy.deepcopy(state.get('blocked', []) if supplied_state or client is None else client.blocked)
        self.composed = int(state.get('composed', 0))
        self.activated = int(state.get('activated', 0))
        self.directory = int(state.get('directory', 0))
        self.classification = 0
        self.outcome = 'idle'
        self.status = '等待同步游戏原生藏品目录、已激活列表与实时库存'
        self.logs = deque(maxlen=500)
        self.log_sequence = 0
        self._operation_labels = {}
        self.client = client if client is not None else CollectionVouchersClient(warehouse, operation=self._operation, blocked=self._blocked)
        self.client.operation = copy.deepcopy(self._operation)
        self.client.blocked = copy.deepcopy(self._blocked)
        self.client.persist_operation = self._journal
        self.client.on_confirm = self._confirmed
        self.client.on_reject = self._rejected
        self.client.on_unapplied = self._unapplied

    def state(self):
        with self.lock:
            return dict(operation=copy.deepcopy(self._operation), blocked=copy.deepcopy(self._blocked),
                        composed=self.composed, activated=self.activated, directory=self.directory)

    def _save(self):
        if self.persist_state is not None:
            self.persist_state(self.state())

    def _journal(self, operation):
        with self.lock:
            # A receiver's delayed callback must serialize the latest client state,
            # not resurrect its earlier copy after the worker confirmed the result.
            catalog = self.client.catalog
            for pending in self.client.pending_operations():
                if catalog is not None and pending['favorite_id'] in catalog.by_id:
                    label = ' / '.join(part for part in (catalog.directory_path(pending['favorite_id']),
                                                       pending['name']) if part)
                    self._operation_labels.setdefault(pending['id'], label)
            self._operation = copy.deepcopy(self.client.operation)
            current = self._operation['id'] if self._operation is not None else None
            self._blocked = copy.deepcopy([row for row in self.client.blocked if row['id'] != current])
            self._save()

    def _log(self, text):
        text = ' '.join(text.splitlines())
        with self.lock:
            self.status = text
            self.log_sequence += 1
            self.logs.append(dict(sequence=self.log_sequence,
                                  text=f'[{datetime.now().strftime("%H:%M:%S")}] {text}'))
        if self.on_log is not None:
            self.on_log(f'[藏品大全] {text}')

    def _operation_label(self, operation):
        if operation.get('directory_path'):
            return ' / '.join(part for part in (operation['directory_path'], operation['name']) if part)
        if operation['id'] in self._operation_labels:
            return self._operation_labels[operation['id']]
        catalog = self.client.catalog
        path = (catalog.directory_path(operation['favorite_id'])
                if catalog is not None and operation['favorite_id'] in catalog.by_id else '')
        return ' / '.join(part for part in (path, operation['name']) if part)

    def _log_result(self, text):
        with self.lock:
            details = []
            for operation in self.client.pending_operations():
                verb = '合成' if operation['kind'] == 'compose' else '激活'
                details.append(f'{verb}未确认：{self._operation_label(operation)} ×{operation["count"]}')
            self._log('；'.join([*details, text]))
            pending_ids = {operation['id'] for operation in self.client.pending_operations()}
            self._operation_labels = {key: label for key, label in self._operation_labels.items() if key in pending_ids}

    def _rejected(self, operation):
        with self.lock:
            verb = '合成' if operation['kind'] == 'compose' else '激活'
            self._log(f'{verb}失败：{self._operation_label(operation)} ×{operation["count"]}；'
                      f'返回码 {operation["ack"]}；该笔未计成功')
            self._operation_labels.pop(operation['id'], None)

    def _unapplied(self, operation):
        with self.lock:
            self._log(f'合成待确认已解除：{self._operation_label(operation)} ×{operation["count"]}；'
                      '新登录实时材料和产物均未变化，该笔未计成功；请再次明确开始')
            self._operation_labels.pop(operation['id'], None)

    def _confirmed(self, operation):
        with self.lock:
            if operation['kind'] == 'compose':
                self.composed += operation['count']
                verb = '合成'
            else:
                self.activated += 1
                verb = '激活'
            self._save()
            self._log(f'{verb}已确认：{self._operation_label(operation)} ×{operation["count"]}')
            self._operation_labels.pop(operation['id'], None)

    def busy(self):
        return self.worker is not None and self.worker.is_alive()

    def _launch(self, target):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('藏品插件已关闭')
            if self.busy():
                raise RuntimeError('藏品请求正在执行或收尾')
            self.client.stopped.clear()
            worker = self.thread_factory(target=target, name='MacroFlowCollections', daemon=True)
            self.worker = worker
            try:
                worker.start()
            except RuntimeError:
                self.worker = None
                raise

    def refresh(self, *, rearm=True):
        """Synchronous read entry used by the background worker and headless verification."""
        if self.closed.is_set():
            raise RuntimeError('藏品插件已关闭')
        with self.operation_lock:
            if rearm:
                self.client.stopped.clear()
            rejection_seq = self.client.rejection_seq
            unapplied_seq = self.client.unapplied_seq
            self.client.refresh()
            if self.client.rejection_seq != rejection_seq:
                self.outcome = 'error'
            elif self.client.unapplied_seq != unapplied_seq:
                self.outcome = 'awaiting_restart'
            elif self.client.verification['required']:
                self._log_result('等待游戏内完成二级密码验证；原操作继续保留，未重复发送')
            elif self.client.pending_operations():
                self._log_result(f'仍有 {len(self.client.pending_operations())} 项操作未确认；已刷新，重叠材料组保持暂停')
            else:
                self._log('已同步游戏原生目录、已激活列表与仓库状态')
            return self.snapshot()

    def request_refresh(self):
        def run():
            try:
                self.refresh(rearm=False)
            except Exception as exc:
                self.outcome = 'error'
                self._log_result(f'藏品同步未完成：{exc}')
        self._launch(run)

    def start(self, *, directory=0, classification=0, max_requests=None):
        if self.busy_provider is not None and self.busy_provider():
            raise RuntimeError('请先停止正在执行的脚本、工作流或录制')
        if self.warehouse.busy():
            raise RuntimeError('实时仓库正在执行其他操作，请稍后开始藏品处理')
        with self.lock:
            if self.busy():
                raise RuntimeError('藏品请求正在执行或收尾')
            self.directory, self.classification = directory, classification
            self._save()
        def run():
            self.running = True
            self.outcome = 'running'
            self._log('正在核对实时库存，已有成品优先激活，再逐步合成')
            rejection_seq = self.client.rejection_seq
            try:
                with self.operation_lock:
                    count = self.client.run(directory=directory, classification=classification,
                                            max_requests=max_requests)
                self.outcome = 'partial' if self.client.pending_operations() else 'completed'
                if self.client.pending_operations():
                    self._log_result(f'本次确认 {count} 项操作；仍有 {len(self.client.pending_operations())} 项未确认，相关材料组已跳过')
                else:
                    self._log(f'本次确认 {count} 项操作；所选范围已完成或暂无可执行材料')
            except CollectionRestartRequired as exc:
                self.outcome = 'awaiting_restart'
                self._log_result(str(exc))
            except CollectionVerificationRequired as exc:
                self.outcome = 'waiting_verification'
                self._log_result(str(exc))
            except InterruptedError:
                self.outcome = 'stopped'
                self._log_result('藏品自动合成激活已停止')
            except Exception as exc:
                self.outcome = 'error'
                if self.client.rejection_seq == rejection_seq:
                    self._log_result(f'藏品处理未完成：{exc}')
            finally:
                self.running = False
        self._launch(run)

    def stop(self):
        self.client.stop()
        self.running = False
        self._log_result('已请求停止藏品自动合成激活')

    def snapshot(self, *, directory=None):
        with self.lock:
            logs = [dict(row) for row in self.logs]
        catalog, active = self.client.catalog, self.client.active
        directory = self.directory if directory is None else directory
        result = dict(logs=logs, status=self.status, outcome=self.outcome, running=self.running, busy=self.busy(),
                      loaded=catalog is not None and self.client.ready, active_count=0, total=0,
                      scope_active=0, scope_total=0, rows=[], primary=[], secondary=[],
                      directories=[], account=self.client.uid, refreshed_at=self.client.refreshed_at,
                      composed=self.composed, activated=self.activated, last_rejection=copy.deepcopy(self.client.last_rejection), pending=copy.deepcopy(self._operation), blocked=copy.deepcopy(self._blocked), verification=dict(self.client.verification),
                      live=bool(self.warehouse.inventory.live), directory=directory)
        if catalog is None:
            return result
        selected = catalog.select(directory=directory)
        result['total'] = len(catalog.favorites)
        result['active_count'] = sum(r['id'] in active for r in catalog.favorites)
        result['scope_total'] = len(selected)
        result['scope_active'] = sum(r['id'] in active for r in selected)
        counts = {}
        for row in catalog.directories:
            entries = catalog.select(directory=row['id'])
            counts[row['id']] = (sum(r['id'] in active for r in entries), len(entries))
            if row['id'] != 1 and entries:
                result['directories'].append(dict(row, active=counts[row['id']][0], total=len(entries)))
        result['primary'] = [r for r in result['directories'] if r.get('parentDirectory') == 1]
        children = [r for r in result['directories'] if r.get('parentDirectory') == (directory or 1)]
        blocked_items = self.client.blocked_items()
        if children:
            result['rows'] = [(r['name'], f'{r["active"]} / {r["total"]}',
                               '完成' if r['active'] == r['total'] else '含待确认材料组'
                               if blocked_items and any(catalog.dependencies(item) & blocked_items for item in catalog.select(directory=r['id']))
                               else '待处理') for r in children]
        else:
            result['rows'] = [(r['name'], '1 / 1' if r['id'] in active else '0 / 1',
                               '已激活' if r['id'] in active else '材料组有未确认操作'
                               if blocked_items and catalog.dependencies(r) & blocked_items else '等待材料与前阶核对') for r in selected]
        return result

    def close(self):
        self.closed.set()
        self.stop()
        worker = self.worker
        if worker is not None and worker.is_alive() and worker is not threading.current_thread():
            worker.join(timeout=5)
        self.client.close()
