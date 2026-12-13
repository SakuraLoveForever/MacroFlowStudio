"""Background weapon/skill cooldown data contracts and scheduler."""
from __future__ import annotations

from dataclasses import dataclass
from math import isfinite

from macroflow.script_code import key_code


@dataclass(frozen=True, slots=True)
class SkillCooldown:
    """Normalized cooldown snapshot for one skill or weapon skill slot."""

    skill_type: int
    kind: int
    skill_id: int
    cd_ms: int
    current_cd_ms: int
    mp: int = 0
    need_mp: int = 0
    energy: int = 0
    silent: bool = False

    @property
    def ready(self) -> bool:
        return (
            not self.silent
            and self.current_cd_ms <= 0
            and (self.need_mp <= 0 or self.mp >= self.need_mp)
        )


@dataclass(frozen=True, slots=True)
class WeaponSlotCooldown:
    """Charge/cooldown telemetry read from a live WeaponEntity."""

    slot: int
    weapon_id: int
    power: int = 0
    max_power: int = 0
    rpg_max_power: int = 0
    power2: int = 0
    max_power2: int = 0
    special_mode: bool = False
    active: bool = False

    @property
    def charge_ready(self) -> bool | None:
        if self.rpg_max_power > 0:
            return self.power >= self.rpg_max_power
        if self.max_power > 0:
            return self.power >= self.max_power
        return None


@dataclass(frozen=True, slots=True)
class WeaponSkillCooldown:
    """A skill whose source explicitly identifies its equipped weapon and key."""

    slot: int
    weapon_id: int
    key: str
    cooldown: SkillCooldown


@dataclass(frozen=True, slots=True)
class WeaponCooldownSnapshot:
    """Consistent frame of player weapon slots and active skill cooldowns."""

    map_id: int
    client_time: int
    current_slot: int | None = None
    current_mp: int | None = None
    total_mp: int | None = None
    skills: tuple[SkillCooldown, ...] = ()
    weapon_slots: dict[int, WeaponSlotCooldown] | None = None
    weapon_skills: tuple[WeaponSkillCooldown, ...] = ()


@dataclass(frozen=True, slots=True)
class BoostStep:
    """One parsed step inside a background weapon-boost combo."""

    weapon_slot: int | None
    key: str
    vk: int
    hold_ms: int = 0
    skill_type: int | None = None


def parse_boost_steps(keys: str, *, return_weapon: str = '1') -> tuple[BoostStep, ...]:
    """Parse compact boost strings (e.g. '3e', '2v4v2e3e4e') into slot-tagged steps."""
    cleaned = ''.join(str(keys or '').split())
    if not cleaned:
        return ()
    steps: list[BoostStep] = []
    current_slot: int | None = None
    for char in cleaned:
        if char in '123456':
            current_slot = int(char)
        steps.append(BoostStep(weapon_slot=current_slot, key=char, vk=key_code(char)))
    if return_weapon:
        slot = int(return_weapon) if return_weapon in '123456' else None
        steps.append(BoostStep(weapon_slot=slot, key=return_weapon, vk=key_code(return_weapon)))
    return tuple(steps)


def slot_skill_cooldown(
    snapshot: WeaponCooldownSnapshot | None,
    slot: int | None,
    *,
    key: str = 'e',
    skill_type: int | None = None,
) -> SkillCooldown | None:
    """Read one uniquely bound skill, never infer a key from charge or global CDs."""
    if snapshot is None or slot is None or not snapshot.weapon_slots:
        return None
    weapon = snapshot.weapon_slots.get(slot)
    if weapon is None or weapon.slot != slot or weapon.weapon_id <= 0:
        return None
    matches = [item.cooldown for item in snapshot.weapon_skills
               if (item.slot, item.weapon_id, item.key) == (slot, weapon.weapon_id, key)]
    if len(matches) != 1:
        return None
    result = matches[0]
    return result if skill_type is None or result.skill_type == skill_type else None


def slot_skill_remaining_ms(snapshot, slot, *, key='e', skill_type=None) -> int | None:
    skill = slot_skill_cooldown(snapshot, slot, key=key, skill_type=skill_type)
    return max(0, skill.current_cd_ms) if skill is not None else None


def slot_skill_ready(snapshot, slot, *, key='e', skill_type=None) -> bool | None:
    skill = slot_skill_cooldown(snapshot, slot, key=key, skill_type=skill_type)
    return skill.ready if skill is not None else None


class CooldownBoostScheduler:
    """Schedule buff combos from live background weapon CDs with clean fallback."""

    def __init__(
        self,
        keys: str,
        key_interval_ms: int | float = 200,
        fallback_cooldown_seconds: int | float = 20,
        *,
        cooldown_driven: bool = True,
        return_weapon: str = '1',
        poll_interval_seconds: float = 0.1,
        min_retrigger_seconds: float = 1.5,
        read_cooldowns=None,
        log=None,
    ):
        if type(fallback_cooldown_seconds) not in (int, float) or not isfinite(fallback_cooldown_seconds) or fallback_cooldown_seconds < 0:
            raise ValueError('整套加成循环间隔须为不小于0的有限数字')
        self.keys = str(keys or '')
        self.key_interval_ms = key_interval_ms
        self.fallback_cooldown_seconds = float(fallback_cooldown_seconds)
        self.cooldown_driven = bool(cooldown_driven)
        self.return_weapon = return_weapon
        self.poll_interval_seconds = max(0.02, float(poll_interval_seconds))
        self.min_retrigger_seconds = max(0.2, float(min_retrigger_seconds))
        self._read_cooldowns = read_cooldowns
        self._log = log
        self.steps = parse_boost_steps(self.keys, return_weapon=return_weapon)
        self.last_snapshot: WeaponCooldownSnapshot | None = None
        self._last_poll_at = -float('inf')
        self._completed: dict[tuple, float] = {}
        self._observed_cooldown: set[tuple] = set()
        self._selected: set[tuple] = set()

    @property
    def enabled(self) -> bool:
        return bool(self.steps)

    def _poll_snapshot(self, now: float) -> WeaponCooldownSnapshot | None:
        if not self.cooldown_driven or self._read_cooldowns is None:
            return None
        if now - self._last_poll_at < self.poll_interval_seconds:
            return self.last_snapshot
        self._last_poll_at = now
        try:
            snapshot = self._read_cooldowns()
        except Exception:
            snapshot = None
        self.last_snapshot = snapshot if isinstance(snapshot, WeaponCooldownSnapshot) else None
        if self.last_snapshot is not None:
            for step in self.steps:
                skill = slot_skill_cooldown(snapshot, step.weapon_slot, key=step.key, skill_type=step.skill_type)
                if skill is not None and skill.current_cd_ms > 0:
                    identity = self._identity(snapshot, step, skill)
                    if identity in self._completed:
                        self._observed_cooldown.add(identity)
        return self.last_snapshot

    @staticmethod
    def _identity(snapshot, step, skill):
        return (snapshot.map_id, step.weapon_slot, snapshot.weapon_slots[step.weapon_slot].weapon_id,
                step.key, skill.skill_id)

    def ready_steps(self, now: float, *, fallback_ready_at: float) -> tuple[BoostStep, ...]:
        """Return steps to execute now, or () if still waiting."""
        if not self.steps:
            return ()
        if not self.cooldown_driven or all(step.key in '123456' for step in self.steps):
            return self.steps if now >= fallback_ready_at else ()
        snapshot = self._poll_snapshot(now)
        self._selected = set()
        if snapshot is None:
            return self.steps if now >= fallback_ready_at else ()
        selected = []
        switch = None
        switch_pending = False
        for step in self.steps:
            if step.key in '123456':
                switch = step
                switch_pending = True
                continue
            skill = slot_skill_cooldown(snapshot, step.weapon_slot, key=step.key, skill_type=step.skill_type)
            if skill is None and now < fallback_ready_at:
                continue
            if skill is not None and not skill.ready:
                continue
            # Charge can veto a release; a full charge alone does not identify its skill.
            weapon = (snapshot.weapon_slots or {}).get(step.weapon_slot)
            if weapon is not None and weapon.charge_ready is False:
                continue
            identity = self._identity(snapshot, step, skill) if skill is not None else None
            if identity is not None:
                completed = self._completed.get(identity)
                if (completed is not None and identity not in self._observed_cooldown
                        and now - completed < self.min_retrigger_seconds):
                    continue
            if switch_pending and switch is not None:
                selected.append(switch)
                switch_pending = False
            selected.append(step)
            if identity is not None:
                self._selected.add(identity)
        if selected and self.return_weapon and selected[-1].key != self.return_weapon:
            selected.append(self.steps[-1])
        return tuple(selected)

    def on_cycle_complete(self, now: float) -> float:
        """Record completion and return the fallback ready-at timestamp."""
        for identity in self._selected:
            self._completed[identity] = now
            self._observed_cooldown.discard(identity)
        return now + self.fallback_cooldown_seconds
