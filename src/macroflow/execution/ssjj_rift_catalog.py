"""Dimensional Rift chapters, stages and eligible lobby difficulties."""
from collections.abc import Iterable, Mapping
from dataclasses import dataclass


CHAPTER_ID = 12600
DRAGON_CHAPTER_ID = 12110
CHALLENGE_LIMIT = 10
DEFAULT_STAY_MINUTES = 15
CHAPTERS = {CHAPTER_ID: '星际漫游', DRAGON_CHAPTER_ID: '龙岭迷窟'}


@dataclass(frozen=True)
class RiftStage:
    map_id: int
    difficulty_id: int
    name: str
    prerequisite_ids: tuple[int, ...] = ()
    chapter_id: int = CHAPTER_ID
    challenge_limit: int = CHALLENGE_LIMIT

    @property
    def quota_id(self) -> int:
        return self.map_id


@dataclass(frozen=True)
class RiftDifficulty:
    stage: RiftStage
    rank: int

    @property
    def difficulty_id(self) -> int:
        return self.stage.difficulty_id + 100 * (self.rank - 1)

    @property
    def multiple_id(self) -> int:
        return 1 if self.rank == 1 else 10000 + self.rank


# GameData_fc3a566809fd5eff4bd0fb0c36cf07be.bin, rpg_map_client[12600],
# rpg_map_level_client and rpg_map_level_difficulty_client.
# Keep each chapter in its rpg_map_client.levels order. Base quotas match map IDs.
CHAPTER_STAGES = {
    CHAPTER_ID: (
        RiftStage(126001, 1260011, '能源核心'),
        RiftStage(126002, 1260021, '通讯室', (1260011,)),
        RiftStage(126003, 1260031, '货仓', (1260021,)),
        RiftStage(126004, 1260041, '中控室', (1260031,)),
        RiftStage(126005, 1260051, '机库', (1260041,)),
        RiftStage(126006, 1260061, '舰长室', (1260041,)),
    ),
    DRAGON_CHAPTER_ID: (
        RiftStage(121106, 1211061, '龙岭迷窟1', (), DRAGON_CHAPTER_ID, 5),
        RiftStage(121101, 1211011, '龙岭迷窟2', (1211061, 1211066), DRAGON_CHAPTER_ID, 5),
        RiftStage(121107, 1211071, '龙岭迷窟3', (1211011, 1211016), DRAGON_CHAPTER_ID, 5),
        RiftStage(121105, 1211051, '龙岭迷窟4', (1211071, 1211076), DRAGON_CHAPTER_ID, 5),
        RiftStage(121104, 1211041, '龙岭迷窟5', (1211051, 1211056), DRAGON_CHAPTER_ID, 5),
        RiftStage(121103, 1211031, '龙岭迷窟6', (1211041, 1211046), DRAGON_CHAPTER_ID, 5),
    ),
}
STAGES = tuple(stage for stages in CHAPTER_STAGES.values() for stage in stages)
STAGE_PRIORITY = {stage.map_id: index for index, stage in enumerate(STAGES)}
DRAGON_MAP_IDS = frozenset(stage.map_id for stage in CHAPTER_STAGES[DRAGON_CHAPTER_ID])

# Every stage lists ten difficulty IDs, with a stride of 100. All tiers of a
# stage use the same scene and challengeNumType. Higher tiers have their own
# durabilityType, equal to that tier's difficulty ID.
DIFFICULTIES = {
    tier.difficulty_id: tier
    for stage in STAGES
    for rank in (range(10, 0, -1) if stage.chapter_id == CHAPTER_ID else (1,))
    for tier in (RiftDifficulty(stage, rank),)
}


def select_stages(difficulty_ids: Iterable[int] | None = None) -> tuple[RiftStage, ...]:
    """Validate a base-difficulty selection, then return it in game stage order."""
    if difficulty_ids is None:
        return STAGES
    try:
        ids = tuple(difficulty_ids)
    except TypeError:
        raise ValueError('次元裂隙关卡设置需要关卡 ID 列表') from None
    if not ids:
        raise ValueError('至少选择一个次元裂隙关卡')
    if any(type(difficulty_id) is not int for difficulty_id in ids):
        raise ValueError('次元裂隙关卡 ID 必须为整数')
    wanted = set(ids)
    selected = tuple(stage for stage in STAGES if stage.difficulty_id in wanted)
    if len(selected) != len(wanted):
        raise ValueError('次元裂隙设置包含无效关卡 ID')
    return selected


def _chapter_options(preferences):
    saved = preferences.get('chapters') if isinstance(preferences, Mapping) else None
    saved = saved if isinstance(saved, Mapping) else {}
    for chapter_id in CHAPTERS:
        options = saved.get(str(chapter_id))
        yield chapter_id, options if isinstance(options, Mapping) else {}


def rift_chapter_selection(preferences):
    result = {}
    for chapter_id, options in _chapter_options(preferences):
        stages = CHAPTER_STAGES[chapter_id]
        chosen = options.get('difficulty_ids')
        if isinstance(chosen, list):
            chosen = {value for value in chosen if type(value) is int}
        else:
            chosen = {stage.difficulty_id for stage in stages}
        result[chapter_id] = (options.get('enabled') is not False,
                              [stage.difficulty_id for stage in stages if stage.difficulty_id in chosen])
    return result


def rift_chapter_minutes(preferences):
    result = {}
    for chapter_id, options in _chapter_options(preferences):
        minutes = options.get('stay_minutes')
        result[chapter_id] = minutes if type(minutes) is int and 1 <= minutes <= 60 else DEFAULT_STAY_MINUTES
    return result


def rift_run_selection(preferences):
    selected = [difficulty for enabled, ids in rift_chapter_selection(preferences).values() if enabled
                for difficulty in ids]
    if not selected:
        raise ValueError('请启用至少一个章节并勾选关卡')
    return selected, rift_chapter_minutes(preferences)
