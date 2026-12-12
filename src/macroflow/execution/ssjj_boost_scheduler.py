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
class WeaponCooldownSnapshot:
    """Consistent frame of player weapon slots and active skill cooldowns."""

    map_id: int
    client_time: int
    current_slot: int | None = None
    current_mp: int | None = None
    total_mp: int | None = None
    skills: tuple[SkillCooldown, ...] = ()
    weapon_slots: dict[int, WeaponSlotCooldown] | None = None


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


def slot_skill_ready(
    snapshot: WeaponCooldownSnapshot | None,
    slot: int | None,
    *,
    skill_type: int | None = None,
) -> bool | None:
    """Return True/False when real telemetry covers the slot/skill, or None if unknown."""
    if snapshot is None:
        return None
    skills = snapshot.skills or ()
    if skill_type is not None:
        matched = [item for item in skills if item.skill_type == skill_type]
        if matched:
            return all(item.ready for item in matched)
    if slot is not None and snapshot.weapon_slots and slot in snapshot.weapon_slots:
        charge = snapshot.weapon_slots[slot].charge_ready
        if charge is not None:
            return charge
    if slot is not None:
        slot_skills = [item for item in skills if item.skill_type == slot or (item.kind == 6 and item.skill_type == slot)]
        if slot_skills:
            return all(item.ready for item in slot_skills)
    # PvE global weapon skills (SkillInfoData kind 10/11 or TD types 106/107)
    weapon_skills = [
        item for item in skills
        if item.kind in (10, 11) or item.skill_type in (106, 107)
    ]
    if weapon_skills:
        if len(weapon_skills) == 1:
            return weapon_skills[0].ready
        return all(item.ready for item in weapon_skills)
    return None


def _skill_on_cooldown(snapshot: WeaponCooldownSnapshot | None, steps: tuple[BoostStep, ...]) -> bool:
    if snapshot is None:
        return False
    for step in steps:
        if step.skill_type is not None:
            if any(s.skill_type == step.skill_type and (s.current_cd_ms > 0 or s.silent) for s in snapshot.skills):
                return True
    slots = {step.weapon_slot for step in steps if step.weapon_slot is not None and step.key not in '123456'}
    if slots and snapshot.weapon_slots:
        for slot in slots:
            entry = snapshot.weapon_slots.get(slot)
            if entry is not None and entry.charge_ready is False:
                return True
    return any(
        (s.kind in (10, 11) or s.skill_type in (106, 107)) and s.current_cd_ms > 0
        for s in snapshot.skills
    )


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
        self._has_telemetry = False
        self._cycle_completed_at: float | None = None
        self._observed_cooldown_since_fire = False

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
            return self.last_snapshot
        if isinstance(snapshot, WeaponCooldownSnapshot):
            self.last_snapshot = snapshot
            self._has_telemetry = True
            if self._cycle_completed_at is not None and _skill_on_cooldown(snapshot, self.steps):
                self._observed_cooldown_since_fire = True
        return self.last_snapshot

    def ready_steps(self, now: float, *, fallback_ready_at: float) -> tuple[BoostStep, ...]:
        """Return steps to execute now, or () if still waiting."""
        if not self.steps:
            return ()
        snapshot = self._poll_snapshot(now)
        skill_steps = tuple(step for step in self.steps if step.key not in '123456')
        if snapshot is not None and skill_steps:
            tracked_statuses = [
                (step, slot_skill_ready(snapshot, step.weapon_slot, skill_type=step.skill_type))
                for step in skill_steps
            ]
            known = [(step, status) for step, status in tracked_statuses if status is not None]
            if known:
                if self._cycle_completed_at is not None:
                    elapsed = now - self._cycle_completed_at
                    if not self._observed_cooldown_since_fire and elapsed < self.min_retrigger_seconds:
                        return ()
                ready_slots = {step.weapon_slot for step, status in known if status is True}
                unknown_slots = {step.weapon_slot for step, status in tracked_statuses if status is None}
                if not ready_slots and not unknown_slots:
                    return ()
                if not ready_slots and unknown_slots and now < fallback_ready_at:
                    return ()
                allowed_slots = ready_slots | (unknown_slots if now >= fallback_ready_at else set())
                selected = tuple(
                    step for step in self.steps[:-1]
                    if step.weapon_slot is None or step.weapon_slot in allowed_slots
                )
                if not selected:
                    return ()
                # Ensure the trailing return_weapon step stays attached when returning to primary.
                if self.return_weapon and selected[-1].key != self.return_weapon:
                    return (*selected, self.steps[-1])
                return selected
        if now >= fallback_ready_at:
            return self.steps
        return ()

    def on_cycle_complete(self, now: float) -> float:
        """Record completion and return the fallback ready-at timestamp."""
        self._cycle_completed_at = now
        self._observed_cooldown_since_fire = False
        return now + self.fallback_cooldown_seconds
