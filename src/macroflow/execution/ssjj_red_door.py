"""Multi-state red-door recognition, scene entity fusion, and door config validation."""
from __future__ import annotations

from dataclasses import dataclass
from math import dist, isfinite
import time

from .ssjj_challenge_progress import ATTACK_GATE, BOSS_ARRIVAL, DOOR_ACTIVE, DOOR_BREAK, DOOR_INACTIVE, ENEMY_WAVE


RED_DOOR_STATES = ('unknown', 'inactive', 'active', 'attacking', 'broken', 'skipped')
RED_DOOR_STATE_LABELS = {
    'unknown': '待识别',
    'inactive': '未激活',
    'active': '可攻击',
    'attacking': '攻击中',
    'broken': '已击破',
    'skipped': '已忽略',
}
RED_DOOR_MODES = (
    ('auto', '按状态自动处理'),
    ('attack_immediately', '到点直接攻击'),
    ('wait_only', '仅等待开门'),
    ('skip', '忽略并直接通过'),
)
_VALID_MODES = {key for key, _ in RED_DOOR_MODES}


@dataclass(frozen=True, slots=True)
class SceneDoorSnapshot:
    """Optional read-only MoveObjectComponent snapshot of a gate/door entity."""

    entity_id: int
    name: str
    position: tuple[float, float, float]
    hp: float | None = None
    max_hp: float | None = None
    hidden: bool = False


@dataclass(frozen=True, slots=True)
class RedDoorConfig:
    """Per-gate options attached to a minimap node or world coordinate."""

    id: str
    position: tuple[float, float, float]
    node_index: int | None = None
    aim_target: tuple[float, float, float] | None = None
    aim_z_offset: float = 80.0
    mode: str = 'auto'
    clear_mobs_when_inactive: bool = True
    use_weapon_skill: bool = False
    timeout_seconds: float = 120.0
    label: str = ''
    no_mob_attack_delay_seconds: float | None = None

    def to_dict(self) -> dict:
        data = {
            'id': self.id,
            'position': [float(v) for v in self.position],
            'aim_z_offset': float(self.aim_z_offset),
            'mode': self.mode,
            'clear_mobs_when_inactive': self.clear_mobs_when_inactive,
            'use_weapon_skill': self.use_weapon_skill,
            'timeout_seconds': float(self.timeout_seconds),
        }
        if self.node_index is not None:
            data['node_index'] = self.node_index
        if self.aim_target is not None:
            data['aim_target'] = [float(v) for v in self.aim_target]
        if self.label:
            data['label'] = self.label
        if self.no_mob_attack_delay_seconds is not None:
            data['no_mob_attack_delay_seconds'] = float(self.no_mob_attack_delay_seconds)
        return data


@dataclass(frozen=True, slots=True)
class RedDoorObservation:
    """Fused multi-source observation for the active red door."""

    state: str
    hp_ratio: float | None
    wave: int | None
    mobs: int
    bosses: int
    source: str
    sequence: int
    no_mob_elapsed: float = 0.0


def _point3(value, label: str) -> tuple[float, float, float]:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 3
        or not all(type(axis) in (int, float) and isfinite(axis) and abs(axis) < 1e8 for axis in value)
    ):
        raise ValueError(f'{label}需要三个有限坐标。')
    return tuple(round(float(axis), 2) for axis in value)


def validate_red_door(item, *, node_count: int | None = None, nodes=()) -> RedDoorConfig:
    """Validate one red-door configuration entry."""
    if not isinstance(item, dict):
        raise ValueError('红门配置条目格式无效。')
    door_id = str(item.get('id') or '').strip()
    if not door_id:
        raise ValueError('红门配置缺少有效的 id。')
    position = _point3(item.get('position'), '红门坐标')
    node_index = item.get('node_index')
    if node_index is not None:
        if type(node_index) is not int or node_index < 0:
            raise ValueError('红门关联节点索引无效。')
        if node_count is not None and node_index >= node_count:
            raise ValueError('红门关联节点索引超出路网范围。')
        if nodes and node_index < len(nodes):
            position = tuple(round(float(axis), 2) for axis in nodes[node_index])
    aim_target_raw = item.get('aim_target')
    aim_target = _point3(aim_target_raw, '红门射击点') if aim_target_raw is not None else None
    aim_z_offset = item.get('aim_z_offset', 80.0)
    if type(aim_z_offset) not in (int, float) or not isfinite(aim_z_offset) or abs(aim_z_offset) > 5000:
        raise ValueError('红门射击高度偏移需在 -5000 到 5000 之间。')
    mode = item.get('mode', 'auto')
    if mode not in _VALID_MODES:
        raise ValueError('红门处理模式无效。')
    clear_mobs = item.get('clear_mobs_when_inactive', True)
    use_skill = item.get('use_weapon_skill', False)
    if type(clear_mobs) is not bool or type(use_skill) is not bool:
        raise ValueError('红门布尔选项格式无效。')
    timeout = item.get('timeout_seconds', 120.0)
    if type(timeout) not in (int, float) or not isfinite(timeout) or not 1 <= timeout <= 3600:
        raise ValueError('红门超时秒数需在 1 到 3600 之间。')
    delay = item.get('no_mob_attack_delay_seconds')
    if delay is not None:
        if type(delay) not in (int, float) or not isfinite(delay) or not 0 <= delay <= 120:
            raise ValueError('无怪后打红门延迟需在 0 到 120 秒之间。')
        delay = float(delay)
    label = str(item.get('label') or '').strip()[:32]
    return RedDoorConfig(
        id=door_id,
        position=position,
        node_index=node_index,
        aim_target=aim_target,
        aim_z_offset=float(aim_z_offset),
        mode=mode,
        clear_mobs_when_inactive=clear_mobs,
        use_weapon_skill=use_skill,
        timeout_seconds=float(timeout),
        label=label,
        no_mob_attack_delay_seconds=delay,
    )


def normalize_red_doors(raw, *, nodes=()) -> tuple[dict, ...]:
    """Validate and deduplicate red-door configuration entries."""
    if raw is None or raw == () or raw == []:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ValueError('红门列表需要数组格式。')
    node_count = len(nodes) if nodes else None
    normalized: list[dict] = []
    seen_ids: set[str] = set()
    for entry in raw:
        config = validate_red_door(entry, node_count=node_count, nodes=nodes)
        if config.id in seen_ids:
            raise ValueError(f'红门编号 {config.id} 重复。')
        seen_ids.add(config.id)
        normalized.append(config.to_dict())
    return tuple(normalized)


def match_red_door_config(
    position: tuple[float, float, float],
    doors: tuple[RedDoorConfig | dict, ...] | list[RedDoorConfig | dict],
    *,
    node_index: int | None = None,
    tolerance: float = 25.0,
) -> RedDoorConfig | None:
    """Resolve the matching RedDoorConfig by node index or rounded coordinate."""
    rounded = tuple(round(float(v), 2) for v in position)
    for raw in doors or ():
        config = raw if isinstance(raw, RedDoorConfig) else validate_red_door(raw)
        if node_index is not None and config.node_index == node_index:
            return config
        if config.position == rounded or dist(config.position, rounded) <= tolerance:
            return config
    return None


class RedDoorRecognizer:
    """Multi-state red-door state machine fusing challenge HUD events & scene probes."""

    def __init__(self, progress, *, read_doors=None, clock=time.monotonic):
        self.progress = progress
        self._read_doors = read_doors
        self._clock = clock
        self._armed_barrier: int | None = None
        self._last_door_entity_id: int | None = None
        self._saw_damage = False
        self._confirmed_broken = False
        self._last_state = 'unknown'
        self._no_mob_since: float | None = None

    def arm(self, *, accept_current_active: bool = True) -> int:
        barrier = self.progress.begin_door(accept_current_active=accept_current_active)
        self._armed_barrier = barrier
        self._last_door_entity_id = None
        self._saw_damage = False
        self._confirmed_broken = False
        self._no_mob_since = None
        if accept_current_active and getattr(self.progress, '_door_state', 'unknown') == 'active':
            self._last_state = 'active'
        else:
            self._last_state = 'unknown'
        return barrier

    def _probe_scene_door(self, config: RedDoorConfig | None) -> SceneDoorSnapshot | None:
        self._scene_probe_available = False
        if self._read_doors is None or config is None:
            return None
        anchor = config.aim_target or config.position
        try:
            result = self._read_doors(anchor)
            if result is None:
                return None
            _, doors = result
            self._scene_probe_available = True
        except Exception:
            return None
        if not doors:
            return None
        if self._last_door_entity_id is not None:
            for door in doors:
                if door.entity_id == self._last_door_entity_id:
                    return door
            # A populated proximity result without our bound entity does not
            # prove its disappearance. In particular, never substitute another
            # door's hidden/zero-HP state for this armed door's evidence.
            self._scene_probe_available = False
            return None
        # Establish identity from a living local door, not a hidden remnant of
        # an earlier gate. Destruction evidence is usable only after binding.
        candidates = sorted((door for door in doors if not door.hidden
                             and (door.hp is None or door.hp > 0)),
                            key=lambda item: dist(item.position, anchor))
        # Scene queries may include other doors. Only the configured station's
        # local entity can supplement its event history.
        return candidates[0] if candidates and dist(candidates[0].position, anchor) <= 90 else None

    def observe(
        self,
        room_identity,
        *,
        mobs: int = 0,
        bosses: int = 0,
        config: RedDoorConfig | None = None,
        attacking_now: bool = False,
    ) -> RedDoorObservation:
        if self._armed_barrier is None:
            self.arm(accept_current_active=True)
        obs = self.progress.sample(room_identity)
        msg = getattr(obs, 'message_identity', None)
        seq = getattr(obs, 'sequence', 0)
        hp_ratio: float | None = None
        source = 'pve_message'
        state = getattr(obs, 'door_state', 'unknown')
        # Progress has already checked this room/map. A paired break is final
        # for this arm, even if delayed scene objects still report partial HP.
        self._confirmed_broken |= state == 'broken'

        # Reconcile raw event transitions even if an intermediate ENEMY_WAVE replaced HUD text.
        if msg is not None and seq >= (self._armed_barrier or 0):
            if msg.kind in (DOOR_ACTIVE, ATTACK_GATE):
                state = 'active'
            elif msg.kind == DOOR_INACTIVE:
                state = 'inactive'
            # A raw break without an armed active-to-break transition is not
            # passage evidence. ChallengeProgress owns that pairing.

        if state == 'active' and attacking_now:
            state = 'attacking'

        scene_door = None if self._confirmed_broken else self._probe_scene_door(config)
        if scene_door is not None:
            self._last_door_entity_id = scene_door.entity_id
            source = 'hybrid'
            if scene_door.max_hp and scene_door.max_hp > 0 and scene_door.hp is not None:
                hp_ratio = max(0.0, min(1.0, float(scene_door.hp) / float(scene_door.max_hp)))
            if scene_door.hidden or (scene_door.hp is not None and scene_door.hp <= 0):
                if state in ('active', 'attacking') or self._saw_damage:
                    state = 'broken'
            else:
                if hp_ratio is not None and 0.0 < hp_ratio < 0.999:
                    self._saw_damage = True
                    state = 'attacking'
        elif (not self._confirmed_broken and self._scene_probe_available and self._last_door_entity_id is not None
              and self._saw_damage and state in ('active', 'attacking')):
            # Damaged door entity vanished from live sceneObject table.
            state = 'broken'

        self._confirmed_broken |= state == 'broken'
        if self._confirmed_broken:
            state = 'broken'

        if config is not None and config.mode == 'skip':
            state = 'skipped'

        if mobs > 0 or bosses > 0:
            self._no_mob_since = None
            no_mob_elapsed = 0.0
        else:
            now = float(self._clock())
            if self._no_mob_since is None:
                self._no_mob_since = now
            no_mob_elapsed = max(0.0, now - self._no_mob_since)

        self._last_state = state
        return RedDoorObservation(
            state=state,
            hp_ratio=hp_ratio,
            wave=obs.wave,
            mobs=int(mobs),
            bosses=int(bosses),
            source=source,
            sequence=seq,
            no_mob_elapsed=no_mob_elapsed,
        )

    @staticmethod
    def decide_action(
        config: RedDoorConfig | None,
        obs: RedDoorObservation,
        *,
        default_no_mob_delay: float = 0.0,
    ) -> str:
        """Choose execution behavior ('pass', 'attack_door', 'clear_mobs', 'wait')."""
        if config is not None and config.mode == 'skip':
            return 'pass'
        mode = config.mode if config is not None else 'auto'
        clear_mobs = config.clear_mobs_when_inactive if config is not None else True
        if (mode != 'attack_immediately' and (obs.mobs or obs.bosses)
                and (clear_mobs or (mode == 'auto' and obs.state not in ('unknown', 'inactive')))):
            return 'clear_mobs'
        if obs.state in ('broken', 'skipped'):
            return 'pass'
        if mode == 'wait_only':
            return 'clear_mobs' if (clear_mobs and (obs.mobs or obs.bosses)) else 'wait'
        if mode == 'attack_immediately':
            return 'attack_door'
        delay = (
            config.no_mob_attack_delay_seconds
            if config is not None and config.no_mob_attack_delay_seconds is not None
            else max(0.0, float(default_no_mob_delay))
        )
        if obs.state in ('active', 'attacking'):
            if delay > 0 and obs.no_mob_elapsed < delay:
                return 'wait'
            return 'attack_door'
        return 'clear_mobs' if (clear_mobs and (obs.mobs or obs.bosses)) else 'wait'
