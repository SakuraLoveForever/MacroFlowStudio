"""One ordered test visit per stage of a single Rift chapter."""

import math
from collections.abc import Mapping

from .adventure_rooms import RoomSession
from .ssjj_rift_catalog import CHAPTERS, CHAPTER_STAGES, DIFFICULTIES


class RiftChapterTestSession(RoomSession):
    def __init__(self, policy, *, test_chapter, **options):
        super().__init__(policy, **options)
        self.test_chapter_name = CHAPTERS[test_chapter]
        self.test_stages = CHAPTER_STAGES[test_chapter]
        self.test_results = []
        self.test_visit = None
        self.test_started = self.test_returned = False
        self.test_unavailable = None
        self.test_wait_deadline = None
        self.room_list_epoch = 0
        self.required_room_list_epoch = 1
        self.join_sync_pending = True

    @property
    def test_stage(self):
        index = len(self.test_results)
        return self.test_stages[index] if index < len(self.test_stages) else None

    @property
    def test_stage_name(self):
        return f'{self.test_chapter_name} · {self.test_stage.name}'

    @property
    def test_progress(self):
        size = len(self.test_stages)
        done = len(self.test_results)
        if done == size:
            counts = ' · '.join(f'{outcome} {self.test_results.count(outcome)}' for outcome in ('成功', '失败', '未测'))
            return f'测试完成 · {self.test_chapter_name} · {counts}'
        if not self.running:
            return f'测试已停止 · {self.test_chapter_name} · 已处理 {done} / {size}'
        return f'测试中 · {done + 1} / {size} · {self.test_stage_name}'

    @property
    def test_data_ready(self):
        return (self.room_list_epoch >= self.required_room_list_epoch and not self.join_sync_pending
                and self.rooms_ready and self.player is not None and self.guild is not None)

    def _require_room_list(self):
        self.required_room_list_epoch = self.room_list_epoch + 1
        self.join_sync_pending = True

    def invalidate(self, reason, *, preserve_account=False):
        with self.lock:
            super().invalidate(reason, preserve_account=preserve_account)
            self._require_room_list()

    def receive(self, message):
        with self.lock:
            rooms = self.rooms
            super().receive(message)
            if message.get('functionName') == 'callbackGetRpgRoomList' and self.rooms is not rooms:
                self.room_list_epoch += 1
            if self.battle_start_target is not None:
                self.record_test_visit(self.battle_start_target, started=True)

    def record_test_visit(self, target, *, started=False):
        if target is None:
            return
        info = self.policy.info(target)
        stage = self.test_stage
        if stage is not None and info is not None and info['level_id'] == stage.map_id:
            if self.test_visit is None:
                self.test_visit = target
            if self.test_visit is target and started:
                self.test_started = True

    def _accept_join(self, now):
        super()._accept_join(now)
        self.record_test_visit(self.joined_room)

    def _ready_for_next_room(self):
        if self.test_visit is not None:
            self.test_started |= self.joined_room is self.test_visit and self.battle_loaded
            self.test_returned = True
        super()._ready_for_next_room()
        self._require_room_list()

    @property
    def test_quota_exhausted(self):
        stage = self.test_stage
        records = self.player.get('challengeNumRecord') if self.player is not None else None
        if stage is None or not isinstance(records, Mapping):
            return False
        used = records.get(str(stage.quota_id))
        if type(used) is int:
            return used >= stage.challenge_limit
        return type(used) is float and math.isfinite(used) and used > stage.challenge_limit - 1

    def _no_room_candidates(self):
        stage = self.test_stage
        if self.test_quota_exhausted:
            self.test_unavailable = '挑战次数已用完'
        else:
            unlocked_by = set(stage.prerequisite_ids).union(self.difficulty_ids)
            completed = self.player.get('completed') or ()
            if stage.prerequisite_ids and unlocked_by.isdisjoint(completed):
                self.test_unavailable = '关卡尚未解锁'
            else:
                self.test_unavailable = '没有符合条件的可用房间'

    def complete_test_stage(self, outcome, reason):
        name = self.test_stage_name
        self.test_results.append(outcome)
        self.test_visit = self.test_unavailable = None
        self.test_started = self.test_returned = False
        self.rejected.clear()
        stage = self.test_stage
        self.difficulty_ids = [tier.difficulty_id for tier in DIFFICULTIES.values() if tier.stage is stage]
        return f'本章测试 · {name} · {outcome} · {reason}'
