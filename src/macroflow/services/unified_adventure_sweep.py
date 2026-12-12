"""Sequential orchestration of adventure sweep scopes; transports remain in their services."""
from __future__ import annotations

import threading


class UnifiedAdventureSweep:
    """Run existing adventure scopes, then arena, with one cancellation boundary."""

    def __init__(self, adventure, arena, *, selection=None, persist_selection=None,
                 thread_factory=threading.Thread, busy_provider=None):
        self.adventure, self.arena = adventure, arena
        self.persist_selection = persist_selection
        self.arena_enabled = selection is not None and selection['normal_arena'] is True
        self.thread_factory, self.busy_provider = thread_factory, busy_provider
        self.lock = threading.RLock()
        self.cancelled = threading.Event()
        self.closed = threading.Event()
        self.worker = None
        self._arena_phase = False
        self._pending = None
        self._status = ''
        self._selection = (
            dict(selection['enabled']), tuple(selection['mainline_level_ids']),
            tuple(selection['endless_zone_modes'])) if selection is not None else None

    @property
    def running(self):
        return (self._arena_phase or self._pending is not None) and not self.cancelled.is_set() or self.adventure.running

    @property
    def busy(self):
        return self._arena_phase or self._pending is not None or self.adventure.busy

    def start(self, enabled, *, normal_arena=False, **options):
        with self.lock:
            if self.closed.is_set():
                raise RuntimeError('扫荡插件已关闭')
            if self.running or self.busy or self.arena.snapshot()['busy']:
                raise RuntimeError('扫荡请求正在收尾，请稍后再开始')
            other = any(enabled.values()) or bool(options.get('mainline_level_ids')) or bool(options.get('endless_zone_modes'))
            if not normal_arena and not other:
                raise ValueError('请选择扫荡范围')
            scope = {'enabled': {key: enabled.get(key) is True for key in ('trial', 'forbidden')},
                     'mainline_level_ids': list(options.get('mainline_level_ids', ())),
                     'endless_zone_modes': list(options.get('endless_zone_modes', ())),
                     'normal_arena': bool(normal_arena)}
            if self.persist_selection is not None:
                self.persist_selection(scope)
            self.arena_enabled = bool(normal_arena)
            self._selection = (dict(enabled), tuple(options.get('mainline_level_ids', ())),
                               tuple(options.get('endless_zone_modes', ())))
            self.cancelled.clear()
            self._status = ''
            if not normal_arena:
                return self.adventure.start(enabled, **options)
            self._pending = 'adventure' if other else 'arena'
            self._arena_phase = False
            self._status = ''
            try:
                if other:
                    self.adventure.start(enabled, **options)
                else:
                    self.advance()
                self.worker = self.thread_factory(target=self._watch_arena, name='MacroFlowSweepSequence', daemon=True)
                self.worker.start()
            except Exception:
                self.arena.stop()
                self.adventure.stop()
                self._arena_phase = False
                self._pending = None
                self.worker = None
                raise

    def advance(self):
        """Start the queued arena only after confirmed adventure completion."""
        with self.lock:
            if self._pending == 'adventure':
                state = self.adventure.snapshot()
                if state['running'] or state['busy']:
                    return
                if self.cancelled.is_set() or self.closed.is_set():
                    self._pending = None
                    return
                if state['outcome'] != 'completed':
                    self._pending = None
                    self._status = state['status']
                    return
                self._pending = 'arena'
            if self._pending == 'arena':
                if self.cancelled.is_set() or self.closed.is_set():
                    self._pending = None
                    return
                if self.busy_provider is not None and self.busy_provider():
                    self._status = '普通角斗场：等待脚本、工作流或录制结束'
                    return
                self._pending = None
                try:
                    self.arena.sweep(1)
                    self._arena_phase = True
                except Exception as exc:
                    self._status = f'普通角斗场未启动：{exc}'
                    return
            if not self._arena_phase:
                return
            state = self.arena.snapshot()
            if state['busy']:
                return
            self._arena_phase = False
            self._status = ('扫荡已停止；后续所选范围未启动' if self.cancelled.is_set()
                            else state['result'] or state['status'])

    def _watch_arena(self):
        while not self.closed.is_set():
            self.advance()
            if not self._arena_phase and self._pending is None:
                return
            self.closed.wait(.1)

    def stop(self):
        with self.lock:
            self.cancelled.set()
            self._pending = None
            self.arena.stop()
            self.adventure.stop()
            self._status = '扫荡已停止；后续所选范围未启动'

    def request_refresh(self):
        if self._arena_phase:
            self.arena.attach_async()
        else:
            self.adventure.request_refresh()
            if not self.running:
                self.arena.attach_async()

    def snapshot(self):
        state = self.adventure.snapshot()
        arena = self.arena.snapshot()
        if self._selection is not None:
            enabled, levels, modes = self._selection
            state['enabled'] = enabled
            state['mainline_level_ids'] = list(levels)
            state['endless_zone_modes'] = modes
        state['enabled'] = {**state['enabled'], 'normal_arena': self.arena_enabled}
        state['running'], state['busy'] = self.running, self.busy
        state['arena'] = arena
        if self._arena_phase:
            state['status'] = f"普通角斗场：{arena['status']}"
        elif self._status and not self.adventure.running:
            state['status'] = self._status
        return state

    def close(self):
        self.closed.set()
        self.stop()
        self.adventure.close()
