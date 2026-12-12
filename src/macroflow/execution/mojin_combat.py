"""Per-battle combat settings and action cooldowns for Python scripts."""

import math
from threading import RLock, Timer

from macroflow.script_code import key_code

from .ssjj_navigation import NAVIGATION_ENGAGE_DISTANCE


def _number(value, label, *, minimum=0):
    if type(value) not in (int, float) or not minimum <= value < math.inf:
        raise ValueError(f'{label}须为不小于 {minimum} 的有限数字')
    return value


def _distance(value, label):
    value = _number(value, label)
    if value == 0:
        raise ValueError(f'{label}须大于 0')
    return value


def _sequence(actions):
    return tuple((key if key is None or key in ('mouse:left', 'mouse:right', 'mouse:middle') else key_code(key),
                  _number(hold_ms, '按键保持时长') / 1000)
                 for key, hold_ms in actions)


class MojinCombat:
    def __init__(self, *, log, travel_distance=NAVIGATION_ENGAGE_DISTANCE, station_distance=None,
                 clear_wait=0, auto_attack=True, auto_fire=True, show_aim=False,
                 normal_actions=(), normal_cooldown=10, boss_actions=(), boss_cooldown=10):
        if any(type(flag) is not bool for flag in (auto_attack, auto_fire, show_aim)):
            raise ValueError('自动攻击、自动开火和瞄准显示须填写 True 或 False')
        self.travel_distance = _distance(travel_distance, '赶路索敌距离')
        self.station_distance = (None if station_distance is None else _distance(station_distance, '驻点索敌距离'))
        self.clear_wait = _number(clear_wait, '清怪等待时间')
        self.auto_attack = auto_attack
        self.auto_fire = auto_fire
        self.show_aim = show_aim
        self._log = log
        self._last_target = None
        self._actions = (_sequence(normal_actions), _sequence(boss_actions))
        self._cooldowns = (_number(normal_cooldown, '小怪动作冷却'), _number(boss_cooldown, 'Boss 动作冷却'))
        self._ready_at = [-math.inf, -math.inf]
        self._action_target = None
        self._action_steps = None
        self._action_next = None
        self._action_until = 0
        self._action_key = None
        self._action_send = None
        self._action_timer = None
        self._action_error = None
        self._action_lock = RLock()
        self.actions_blocked = False

    def enemies(self, frame, *, travelling):
        distance = self.travel_distance if travelling else self.station_distance
        return tuple(enemy for enemy in frame.enemies
                     if not getattr(enemy, 'dead', False) and enemy.feet is not None
                     and (distance is None or math.dist(frame.position, enemy.feet) < distance))

    def report_target(self, enemy, position, *, travelling):
        if not self.show_aim:
            return
        target = None if enemy is None else (travelling, enemy.identity)
        previous = self._last_target
        if target == previous:
            return
        self._last_target = target
        if enemy is None:
            phase = '赶路' if previous[0] else '驻点'
            self._log(f'{phase}瞄准目标已清空。')
        else:
            phase = '赶路' if travelling else '驻点'
            kind = 'Boss' if enemy.boss else '小怪'
            self._log(f'{phase}瞄准目标：{kind} {enemy.identity}，距离 {math.dist(position, enemy.feet):.0f}。')

    def actions_ready(self, enemy, now):
        kind = bool(enemy.boss)
        return bool(self._actions[kind]) and now >= self._ready_at[kind]

    def can_interrupt(self, enemy, *, aligned, now):
        return ((self.auto_fire and (self.auto_attack or aligned)) or self.actions_ready(enemy, now)
                or (self.actions_active and self._action_target == enemy.identity))

    @property
    def actions_active(self):
        return self._action_steps is not None

    def _release_action_key(self, expected_timer=None):
        with self._action_lock:
            if expected_timer is not None and self._action_timer is not expected_timer:
                return
            timer, self._action_timer = self._action_timer, None
            if timer is not None:
                timer.cancel()
            key, self._action_key = self._action_key, None
            if key is not None:
                try:
                    self._action_send(key, False)
                except Exception as error:
                    self._action_error = error

    def cancel_actions(self):
        with self._action_lock:
            self._release_action_key()
            self._action_steps = self._action_target = None
            self._action_next = None
            if self._action_error is not None:
                raise self._action_error

    def tick_actions(self, enemy, now, send_key, *, timed_release=True, allow_mouse=True):
        """Advance a key sequence without stopping enemy sampling or turning."""
        with self._action_lock:
            if self.actions_blocked:
                return False
            if self._action_error is not None:
                raise self._action_error
            target = None if enemy is None else enemy.identity
            if self._action_target != target:
                self.cancel_actions()
            if self._action_steps is None:
                if enemy is None or not self.actions_ready(enemy, now):
                    return False
                kind = bool(enemy.boss)
                self._ready_at[kind] = now + self._cooldowns[kind]
                self._action_steps = iter(self._actions[kind])
                self._action_target, self._action_send = target, send_key
                self._action_until = now
            if now < self._action_until:
                return True
            self._release_action_key()
            if self._action_error is not None:
                raise self._action_error
            step = self._action_next or next(self._action_steps, None)
            if step is None:
                self.cancel_actions()
                return False
            key, seconds = step
            if isinstance(key, str) and key.startswith('mouse:') and not allow_mouse:
                self._action_next = step
                return True
            self._action_next = None
            self._action_until = now + seconds
            self._action_key = key
            if key is not None:
                send_key(key, True)
            if timed_release and key is not None:
                # OS keys lack the native collector's short input lease.
                timer = Timer(seconds, lambda: self._release_action_key(timer))
                self._action_timer = timer
                timer.daemon = True
                timer.start()
            return True
