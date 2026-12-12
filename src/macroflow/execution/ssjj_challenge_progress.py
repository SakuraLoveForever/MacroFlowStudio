"""Read challenge messages and retain progress for one verified battle room."""

from dataclasses import dataclass


# TowerDefenseMessageType in the installed SSJJ.Contract and the client HUD.
ATTACK_GATE = 2
ENEMY_WAVE = 5
BOSS_ARRIVAL = 31
DOOR_INACTIVE = 46
DOOR_ACTIVE = 47
DOOR_BREAK = 48
_EVENTS = {ATTACK_GATE: 'attack_gate', ENEMY_WAVE: 'wave', BOSS_ARRIVAL: 'boss',
           DOOR_INACTIVE: 'door_inactive', DOOR_ACTIVE: 'door_active', DOOR_BREAK: 'door_break'}


@dataclass(frozen=True)
class ChallengeMessage:
    component: int
    data: int
    kind: int
    wave: int | None


@dataclass(frozen=True)
class ChallengeObservation:
    sequence: int
    wave: int | None
    door_state: str
    boss_ready: bool
    event: str | None
    message_identity: ChallengeMessage | None
    wave_sequence: int = 0


def read_challenge_message(reader):
    """Read the latest published message twice, preserving its nullable wave."""
    def sample(entities, check):
        for entity in entities:
            for component in reader.components(entity):
                if reader.classname(reader.classof(component)) != 'PveMessageComponent':
                    continue
                slot = reader.field(component, 'PveMessageData')
                data = reader.ptr(slot)
                if not data:
                    check((entity,))
                    return None

                def values():
                    return (reader.nullable(data, '_type', '<i', required=False),
                            reader.nullable(data, '_wave', '<i', required=False))

                first = values()
                second = values()
                check((entity,))
                if reader.ptr(slot) != data or first != second:
                    raise RuntimeError('挑战消息在读取期间发生变化')
                kind, wave = first
                return None if kind is None else ChallengeMessage(component, data, kind, wave)
        check()
        return None

    return reader._read_rift_context('message', sample)


class ChallengeProgress:
    """Observe fresh transitions while the caller verifies the same room.

    Door messages contain no door identifier. The caller must bind each gate
    task to its selected station and verify the door passage independently.
    Polling can only observe messages retained by the client's latest-message
    component. An event replaced between polls cannot authorize a transition.
    """

    def __init__(self, reader, map_id, room_identity):
        self.reader, self.map_id, self.room_identity = reader, map_id, room_identity
        self._primed = self._invalid = self._door_armed = False
        self._message = None
        self._sequence = 0
        self._wave_sequence = 0
        self._wave = None
        self._door_state = 'unknown'
        self._boss_ready = False

    def _invalidate(self):
        self._invalid = True
        self._wave = None
        self._wave_sequence = 0
        self._door_state = 'unknown'
        self._boss_ready = False

    def sample(self, room_identity):
        if self._invalid:
            raise RuntimeError('挑战进度读取器已失效，请绑定新对局')
        if room_identity != self.room_identity:
            self._invalidate()
            raise RuntimeError('挑战对局已变化，停止沿用原对局进度')
        map_id, message = read_challenge_message(self.reader)
        if map_id != self.map_id:
            self._invalidate()
            raise RuntimeError('挑战地图已变化，停止沿用原对局进度')
        event = None
        if message is not None:
            if type(message.wave) is int and message.wave > 0:
                self._wave = max(self._wave or 0, message.wave)
            if self._primed and message != self._message:
                self._sequence += 1
                event = _EVENTS.get(message.kind)
                if (message.kind in (ENEMY_WAVE, BOSS_ARRIVAL) and type(message.wave) is int
                        and message.wave > 0 and message.wave == self._wave):
                    self._wave_sequence = self._sequence
                self._boss_ready |= message.kind == BOSS_ARRIVAL
                if self._door_armed:
                    if message.kind == DOOR_INACTIVE:
                        self._door_state = 'inactive'
                    elif message.kind in (DOOR_ACTIVE, ATTACK_GATE):
                        self._door_state = 'active'
                    elif message.kind == DOOR_BREAK and self._door_state == 'active':
                        self._door_state = 'broken'
            self._message = message
        self._primed = True
        return ChallengeObservation(self._sequence, self._wave, self._door_state,
                                    self._boss_ready, event, self._message, self._wave_sequence)

    def begin_door(self, *, accept_current_active=False):
        """Establish a fresh barrier before waiting for this station's gate."""
        self.sample(self.room_identity)
        self._door_armed = True
        self._door_state = (
            'active'
            if accept_current_active and self._message is not None
            and self._message.kind in (DOOR_ACTIVE, ATTACK_GATE)
            else 'unknown'
        )
        return self._sequence
