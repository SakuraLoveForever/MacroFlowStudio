"""Offline chapter and stage selection for classic mainline sweeps."""
from collections.abc import Iterable
from dataclasses import dataclass

from macroflow.execution.adventure_rooms import load_catalog


@dataclass(frozen=True, slots=True)
class MainlineStage:
    id: int
    name: str
    difficulty_id: int


@dataclass(frozen=True, slots=True)
class MainlineChapter:
    id: int
    name: str
    stages: tuple[MainlineStage, ...]


class MainlineSelection:
    def __init__(self, catalog=None, *, selected_level_ids: Iterable[int] = ()):
        catalog = load_catalog() if catalog is None else catalog
        experts = {
            (difficulty['chapter_id'], difficulty['level_id']): difficulty
            for difficulty in catalog['difficulties'].values()
            if difficulty['difficulty_type'] == 6
        }
        chapters = []
        for chapter in catalog['chapters']:
            if chapter['map_type'] != 1:
                continue
            chapter_id = chapter['id']
            stages = []
            for level_id in dict.fromkeys(chapter['level_ids']):
                difficulty = experts.get((chapter_id, level_id))
                if difficulty is not None:
                    stages.append(MainlineStage(level_id, difficulty['name'], difficulty['id']))
            if stages:
                chapters.append(MainlineChapter(chapter_id, chapter['name'], tuple(stages)))
        self.chapters = tuple(chapters)
        self._stage_keys = {
            chapter.id: {(chapter.id, stage.id) for stage in chapter.stages}
            for chapter in self.chapters
        }
        restored = set(selected_level_ids)
        self._selected = {key for keys in self._stage_keys.values() for key in keys if key[1] in restored}

    def set_chapter(self, chapter_id: int, checked: bool) -> None:
        keys = self._stage_keys.get(chapter_id, ())
        if checked:
            self._selected.update(keys)
        else:
            self._selected.difference_update(keys)

    def set_stage(self, chapter_id: int, level_id: int, checked: bool) -> None:
        key = (chapter_id, level_id)
        if key not in self._stage_keys.get(chapter_id, ()):
            return
        if checked:
            self._selected.add(key)
        else:
            self._selected.discard(key)

    def is_stage_selected(self, chapter_id: int, level_id: int) -> bool:
        return (chapter_id, level_id) in self._selected

    def chapter_count(self, chapter_id: int) -> tuple[int, int]:
        keys = self._stage_keys.get(chapter_id, ())
        return len(self._selected.intersection(keys)), len(keys)

    def selected_level_ids(self) -> tuple[int, ...]:
        return tuple(stage.id for chapter in self.chapters for stage in chapter.stages
                     if self.is_stage_selected(chapter.id, stage.id))
