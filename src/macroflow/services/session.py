"""Undoable document sessions with no widget or Tk dependency."""
from __future__ import annotations

import copy
import json
from hashlib import sha256
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from macroflow.core import storage
from macroflow.core.modules import validate_executable_module_references
from macroflow.core.models import (
    JUMP_TARGET_KEYS,
    MacroScript,
    Workflow,
    clone_actions_with_new_ids,
    ensure_action_ids,
    ensure_workflow_step_ids,
    new_action_id,
    normalize_foreground_processes,
)
from .actions import validate_action
from .source_buffer import PythonSourceBuffer


HISTORY_LIMIT = 200


class _DocumentHistory:
    """Own detached snapshots transferred by the two Session classes.

    Callers pass fresh snapshot() results and relinquish their mutable contents.
    A popped entry transfers to the restored live model, never to another owner.
    The Session's initial asdict snapshot and row-input copies provide isolation.
    """
    def __init__(self) -> None:
        self._undo: list[dict[str, Any]] = []
        self._redo: list[dict[str, Any]] = []
        self.dirty = False

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    def checkpoint(self, snapshot: dict[str, Any]) -> None:
        self._undo.append(snapshot)
        if len(self._undo) > HISTORY_LIMIT:
            del self._undo[: len(self._undo) - HISTORY_LIMIT]
        self._redo.clear()
        self.dirty = True

    def _take_undo(self, current: dict[str, Any]) -> dict[str, Any]:
        if not self._undo:
            return current
        self._redo.append(current)
        self.dirty = True
        return self._undo.pop()

    def _take_redo(self, current: dict[str, Any]) -> dict[str, Any]:
        if not self._redo:
            return current
        self._undo.append(current)
        self.dirty = True
        return self._redo.pop()

    def mark_saved(self) -> None:
        self.dirty = False

    def remap_script_references(self, replacements: dict[Path, str]) -> None:
        for snapshot in (*self._undo, *self._redo):
            storage.remap_script_references(snapshot, replacements)


@dataclass
class ScriptSession:
    script: MacroScript
    path: Path | None = None
    history: _DocumentHistory = field(default_factory=_DocumentHistory, repr=False)
    pending_move: tuple[Path, Path] | None = field(default=None, repr=False)
    _source_revision: tuple[int, int] | None = field(default=None, repr=False)
    _source_buffer: PythonSourceBuffer | None = field(default=None, repr=False)
    _source_snapshot: dict | None = field(default=None, repr=False)

    @classmethod
    def new(cls, name: str = "未命名脚本") -> "ScriptSession":
        script = MacroScript(name=name)
        ensure_action_ids(script.actions)
        return cls(script=script)

    @classmethod
    def load(cls, path: str | Path) -> "ScriptSession":
        resolved = storage.resolve_path(path)
        revision = cls._python_revision(resolved)
        return cls(script=storage.load_script(resolved), path=resolved, _source_revision=revision)

    @staticmethod
    def _python_revision(path: Path) -> tuple[int, int] | None:
        if path.suffix.casefold() != ".py":
            return None
        stat = path.stat()
        return stat.st_mtime_ns, stat.st_size

    @property
    def dirty(self) -> bool:
        return (self.history.dirty or self.pending_move is not None
                or (self._source_buffer is not None and self._source_buffer.dirty))

    @property
    def is_text_source(self) -> bool:
        return self.path is not None and self.path.suffix.casefold() == ".txt"

    @property
    def is_python_logic_source(self) -> bool:
        return storage.is_python_logic_script(self.script, self.path)

    @property
    def uses_source_editor(self) -> bool:
        return self.is_text_source or self.is_python_logic_source

    @property
    def source_path(self) -> Path:
        return (self.path.with_suffix('.py') if self.path is not None
                else storage.SCRIPTS_DIR / f'{self.script.name}.py')

    @property
    def source_buffer(self) -> PythonSourceBuffer | None:
        if (self._source_buffer is not None and not self.is_python_logic_source
                and self._source_snapshot is not None and self._source_snapshot != self.snapshot()):
            from .source_actions import reconcile_model

            buffer = self._source_buffer
            try:
                text, metadata = reconcile_model(buffer.text, self.source_path, buffer.metadata,
                                                 self._source_snapshot, self.snapshot())
            except SyntaxError:
                return buffer
            buffer.text, buffer.metadata = text, metadata
        if self._source_buffer is None:
            if self.path is not None and self.path.suffix.casefold() == '.py':
                self._source_buffer = PythonSourceBuffer.load(self.path)
                from macroflow.script_metadata import plan_call, plan_entry, read_legacy_metadata, script_metadata_path
                import ast

                tree = ast.parse(self._source_buffer.text)
                entry = plan_entry(tree)
                if entry is not None and not plan_call(tree, entry)[1].keywords:
                    metadata = read_legacy_metadata(self.path)
                    if metadata:
                        self._source_buffer.metadata = copy.deepcopy(metadata)
                        self._source_buffer.saved_metadata = copy.deepcopy(metadata)
                        self._source_buffer.metadata_digest = sha256(script_metadata_path(self.path).read_bytes()).hexdigest()
            else:
                from macroflow.script_render import render_action_plan

                text = render_action_plan(self.script, self.source_path).decode('utf-8')
                self._source_buffer = PythonSourceBuffer(text, 'utf-8', '\n', '', text)
        self._source_snapshot = self.snapshot()
        return self._source_buffer

    def source_actions(self):
        from .source_actions import parse_source

        buffer = self.source_buffer
        _, spans = parse_source(buffer.text, self.source_path, metadata=buffer.metadata)
        return spans

    def synchronize_source(self):
        from .source_actions import parse_source

        buffer = self.source_buffer
        plan, _ = parse_source(buffer.text, self.source_path, metadata=buffer.metadata)
        if plan is not None:
            plan.name = self.script.name
            self.script = plan
            self._source_snapshot = self.snapshot()
        return plan

    def replace_source_action(self, span, value):
        validate_executable_module_references(value)
        from .source_actions import _replace_action

        buffer = self.source_buffer
        text, metadata, validated = _replace_action(buffer.text, self.source_path, span, value, metadata=buffer.metadata)
        buffer.text, buffer.metadata = text, metadata
        if validated is None:
            self.synchronize_source()
        else:
            plan = validated[1]
            plan.name = self.script.name
            self.script = plan
            self._source_snapshot = self.snapshot()

    def _save_action_source(self, target):
        from macroflow.script_source import atomic_write
        from macroflow.script_metadata import script_metadata_path

        buffer = self._source_buffer
        original = self.source_path
        plan = self.synchronize_source()
        if plan is None:
            raise ValueError('动作计划须定义 build_script()。')
        errors = self.validation_errors()
        if errors:
            raise ValueError('\n'.join(errors[:8]))
        if target.suffix.casefold() != '.py':
            raise ValueError('脚本源码请另存为 .py。')
        companion = script_metadata_path(target)
        raw = buffer.encoded()
        write_source = True
        if target == self.path:
            write_source = buffer.needs_write(target, raw)
            if buffer.metadata_digest is not None:
                try:
                    current = sha256(companion.read_bytes()).hexdigest()
                except FileNotFoundError:
                    current = None
                if current != buffer.metadata_digest:
                    raise ValueError('源码元数据已在磁盘上变化，请另存为，或重新打开后合并。')
        if target.parent != original.parent:
            from .source_actions import rebase_references

            rebased = rebase_references(buffer.text, original, target, metadata=buffer.metadata)
            raw = rebased.replace('\n', buffer.newline).encode(buffer.encoding)
        metadata = buffer.metadata
        metadata_raw = (json.dumps(metadata, ensure_ascii=False, indent=2, allow_nan=False).encode('utf-8')
                        if metadata is not None else None)
        from .source_actions import parse_source

        parse_source(raw.decode(buffer.encoding), target, metadata=metadata or {})
        target.parent.mkdir(parents=True, exist_ok=True)
        previous = companion.read_bytes() if companion.is_file() else None
        if metadata_raw is not None:
            atomic_write(companion, metadata_raw)
        try:
            if write_source:
                atomic_write(target, raw)
        except BaseException:
            if metadata_raw is not None:
                if previous is None:
                    companion.unlink(missing_ok=True)
                else:
                    atomic_write(companion, previous)
            raise
        self.script = storage.load_script(target, strict=True)
        self._source_snapshot = self.snapshot()
        buffer.mark_saved(raw)
        buffer.saved_metadata = copy.deepcopy(metadata)
        buffer.metadata_digest = sha256(metadata_raw).hexdigest() if metadata_raw is not None else None
        self.mark_saved(target)
        return target

    @property
    def actions(self) -> list[dict[str, Any]]:
        return self.script.actions

    def snapshot(self) -> dict[str, Any]:
        return self.script.to_dict()

    def checkpoint(self) -> None:
        if (self._source_buffer is not None and self._source_buffer.dirty and not self.is_python_logic_source
                and self._source_snapshot == self.snapshot()):
            self.synchronize_source()
        ensure_action_ids(self.script.actions)
        self.history.checkpoint(self.snapshot())

    def _restore(self, data: dict[str, Any]) -> None:
        self.script = MacroScript.from_dict(data)
        ensure_action_ids(self.script.actions)

    def undo(self) -> bool:
        if not self.history.can_undo:
            return False
        self._restore(self.history._take_undo(self.snapshot()))
        return True

    def redo(self) -> bool:
        if not self.history.can_redo:
            return False
        self._restore(self.history._take_redo(self.snapshot()))
        return True

    def mark_saved(self, path: str | Path | None = None) -> None:
        if path is not None:
            self.path = storage.resolve_path(path)
            self._source_revision = self._python_revision(self.path)
        self.history.mark_saved()

    def refresh_python_source(self) -> bool:
        if self.path is None or self.path.suffix.casefold() != ".py" or self.dirty:
            return False
        revision = self._python_revision(self.path)
        if revision == self._source_revision:
            return False
        self.script = storage.load_script(self.path, strict=True)
        self._source_revision = revision
        self._source_buffer = None
        return True

    def add_action(self, action: dict[str, Any], index: int | None = None,
                   *, clone: bool = False) -> int:
        validate_executable_module_references(action)
        self.checkpoint()
        prepared = clone_actions_with_new_ids([action])[0] if clone else copy.deepcopy(action)
        if any(row.get('action_id') == prepared.get('action_id') for row in self.script.actions):
            prepared = clone_actions_with_new_ids([prepared])[0]
        prepared.setdefault("action_id", new_action_id())
        if index is None:
            index = len(self.script.actions)
        index = max(0, min(int(index), len(self.script.actions)))
        self.script.actions.insert(index, prepared)
        return index

    def add_actions(self, actions: Iterable[dict[str, Any]], index: int | None = None) -> int:
        given = clone_actions_with_new_ids(list(actions))
        if not given:
            return len(self.script.actions)
        validate_executable_module_references(given)
        self.checkpoint()
        ensure_action_ids(given)
        index = len(self.script.actions) if index is None else max(0, min(int(index), len(self.script.actions)))
        self.script.actions[index:index] = given
        return index

    def replace_actions(self, actions: Iterable[dict[str, Any]]) -> None:
        """整体替换动作表（整份录制）；留一个检查点，撤销得回来。"""
        given = [copy.deepcopy(action) for action in actions if isinstance(action, dict)]
        if not given:
            return
        validate_executable_module_references(given)
        self.checkpoint()
        ensure_action_ids(given)
        self.script.actions = given

    def update_action(self, index: int, action: dict[str, Any]) -> bool:
        if not 0 <= int(index) < len(self.script.actions):
            return False
        validate_executable_module_references(action)
        self.checkpoint()
        updated = copy.deepcopy(action)
        updated.setdefault("action_id", self.script.actions[index].get("action_id") or new_action_id())
        self.script.actions[index] = updated
        return True

    def remove_indices(self, indices: Iterable[int]) -> int:
        targets = sorted({int(index) for index in indices if 0 <= int(index) < len(self.script.actions)}, reverse=True)
        if not targets:
            return 0
        self.checkpoint()
        for index in targets:
            del self.script.actions[index]
        # Keep dangling IDs so validation reports a deleted target rather than
        # silently falling back to the first script row.
        return len(targets)

    def move_action(self, index: int, delta: int) -> int:
        if not 0 <= index < len(self.script.actions):
            return index
        target = max(0, min(index + int(delta), len(self.script.actions) - 1))
        if target == index:
            return index
        self.checkpoint()
        action = self.script.actions.pop(index)
        self.script.actions.insert(target, action)
        return target

    def move_actions(self, indices: Iterable[int], delta: int) -> list[int]:
        selected = sorted({int(index) for index in indices if 0 <= int(index) < len(self.script.actions)})
        if not selected:
            return []
        self.checkpoint()
        actions = self.script.actions
        moving = [actions[index] for index in selected]
        if delta < 0 and selected[0] == 0:
            return selected
        if delta > 0 and selected[-1] == len(actions) - 1:
            return selected
        for index in reversed(selected):
            actions.pop(index)
        target = max(0, min(selected[0] + int(delta), len(actions)))
        actions[target:target] = moving
        return list(range(target, target + len(moving)))

    def duplicate_indices(self, indices: Iterable[int]) -> list[int]:
        selected = sorted({int(index) for index in indices if 0 <= int(index) < len(self.script.actions)})
        if not selected:
            return []
        originals = [self.script.actions[index] for index in selected]
        insert_at = selected[-1] + 1
        self.add_actions(originals, index=insert_at)
        return list(range(insert_at, insert_at + len(originals)))

    def action_rows(self) -> dict[str, int]:
        return {
            str(action.get("action_id")): index + 1
            for index, action in enumerate(self.script.actions)
            if action.get("action_id")
        }

    def validation_errors(self) -> list[str]:
        ids = {str(action.get("action_id")) for action in self.script.actions if action.get("action_id")}
        errors: list[str] = []
        for index, action in enumerate(self.script.actions, start=1):
            try:
                validate_executable_module_references(action)
            except ValueError as exc:
                errors.append(f"第 {index} 行：{exc}")
            for error in validate_action(action, require_targets=True, action_ids=ids):
                errors.append(f"第 {index} 行：{error}")
        return errors

    def save(self, path: str | Path | None = None) -> Path:
        target = self.path if path is None else (storage.BASE_DIR / Path(path)).resolve()
        if self._source_buffer is not None:
            self.source_buffer
        if (self._source_buffer is not None and not self.is_python_logic_source
                and (self._source_buffer.dirty or target != self.path)):
            return self._save_action_source(target or self.source_path)
        if target != self.path:
            self.refresh_python_source()
        if self.is_python_logic_source:
            if target.suffix.casefold() != ".py":
                raise ValueError("脚本源码只能另存为 .py。")
            buffer = self._source_buffer
            if buffer is not None and buffer.dirty:
                raw = buffer.encoded()
                script = storage.read_python_logic_buffer(target, raw)
                if target == self.path:
                    from macroflow.script_source import atomic_write

                    if buffer.needs_write(target, raw):
                        atomic_write(target, raw)
                else:
                    from macroflow.script_files import copy_logic_source

                    copy_logic_source(self.path, target, contents=raw)
                self.script = script
                buffer.mark_saved(raw)
            elif target != self.path:
                from macroflow.script_files import copy_logic_source

                copy_logic_source(self.path, target)
                self.script = storage.load_script(target, strict=True)
            else:
                self.refresh_python_source()
            self.mark_saved(target)
            return target
        if target is not None and target.suffix.casefold() == ".py" and target == self.path:
            if not self.dirty:
                self.refresh_python_source()
                return target
            if self._source_revision is not None and self._source_revision != self._python_revision(target):
                raise ValueError("脚本已在外部编辑。请另存 Studio 修改，或重新打开脚本。")
        errors = self.validation_errors()
        if errors:
            raise ValueError("\n".join(errors[:8]))
        self.script.name = self.script.name.strip() or "未命名脚本"
        saved = storage.save_script(self.script, target, keep_sidecar=target == self.path)
        if saved.suffix.casefold() == ".py":
            self.script = storage.load_script(saved, strict=True)
        self.mark_saved(saved)
        return saved

    def to_draft(self) -> dict[str, Any]:
        draft = {"kind": "script", "path": str(self.path or ""), "data": self.snapshot()}
        if self._source_revision is not None:
            draft["source_revision"] = list(self._source_revision)
        if self._source_buffer is not None and self._source_buffer.dirty:
            draft["python_buffer"] = self._source_buffer.to_draft()
        return draft

    @classmethod
    def from_draft(cls, raw: dict[str, Any]) -> "ScriptSession":
        data = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(data, dict):
            raise ValueError("草稿格式无效")
        path_text = str(raw.get("path") or "")
        script = MacroScript.from_dict(data)
        if not path_text:
            previous = script.settings.pop("script_type", None)
            if isinstance(previous, str) and previous in storage.SCRIPT_CATEGORY_LABELS:
                script.settings.setdefault("category", previous)
        revision = raw.get("source_revision")
        source_revision = tuple(revision) if isinstance(revision, list) and len(revision) == 2 else None
        session = cls(script=script, path=storage.resolve_path(path_text) if path_text else None,
                      _source_revision=source_revision)
        if "python_buffer" in raw:
            session._source_buffer = PythonSourceBuffer.from_draft(raw["python_buffer"])
        return session


@dataclass
class WorkflowSession:
    workflow: Workflow
    path: Path | None = None
    history: _DocumentHistory = field(default_factory=_DocumentHistory, repr=False)

    @classmethod
    def new(cls, name: str = "未命名工作流") -> "WorkflowSession":
        workflow = Workflow(name=name)
        ensure_workflow_step_ids(workflow.steps)
        return cls(workflow=workflow)

    @classmethod
    def load(cls, path: str | Path) -> "WorkflowSession":
        resolved = storage.resolve_path(path)
        if resolved.suffix.casefold() == ".py":
            storage.validate_python_workflow_source(resolved)
            return cls(workflow=Workflow(name=resolved.stem), path=resolved)
        return cls(workflow=storage.load_workflow(resolved), path=resolved)

    @property
    def is_python_source(self) -> bool:
        return self.path is not None and self.path.suffix.casefold() == ".py"

    @property
    def dirty(self) -> bool:
        return self.history.dirty

    @property
    def steps(self) -> list[dict[str, Any]]:
        return self.workflow.steps

    def snapshot(self) -> dict[str, Any]:
        return self.workflow.to_dict()

    def checkpoint(self) -> None:
        if self.is_python_source:
            raise ValueError("请在 Python 源文件中修改工作流。")
        ensure_workflow_step_ids(self.workflow.steps)
        self.history.checkpoint(self.snapshot())

    def _restore(self, data: dict[str, Any]) -> None:
        self.workflow = Workflow.from_dict(data)
        ensure_workflow_step_ids(self.workflow.steps)

    def undo(self) -> bool:
        if not self.history.can_undo:
            return False
        self._restore(self.history._take_undo(self.snapshot()))
        return True

    def redo(self) -> bool:
        if not self.history.can_redo:
            return False
        self._restore(self.history._take_redo(self.snapshot()))
        return True

    def mark_saved(self, path: str | Path | None = None) -> None:
        if path is not None:
            self.path = storage.resolve_path(path)
        self.history.mark_saved()

    def add_step(self, step: dict[str, Any], index: int | None = None) -> int:
        self.checkpoint()
        prepared = copy.deepcopy(step)
        prepared.setdefault("step_id", new_action_id())
        prepared.setdefault("repeats", 1)
        prepared.setdefault("original_repeats", prepared["repeats"])
        prepared.setdefault("before_ms", 0)
        prepared.setdefault("repeat_interval_ms", 1000)
        prepared.setdefault("unlimited", False)
        prepared.setdefault("enabled", True)
        if index is None:
            index = len(self.workflow.steps)
        index = max(0, min(int(index), len(self.workflow.steps)))
        self.workflow.steps.insert(index, prepared)
        return index

    def update_step(self, index: int, step: dict[str, Any]) -> bool:
        if not 0 <= int(index) < len(self.workflow.steps):
            return False
        self.checkpoint()
        previous = self.workflow.steps[index]
        updated = copy.deepcopy(step)
        updated.setdefault("step_id", previous.get("step_id") or new_action_id())
        self.workflow.steps[index] = updated
        return True

    def remove_indices(self, indices: Iterable[int]) -> int:
        targets = sorted({int(index) for index in indices if 0 <= int(index) < len(self.workflow.steps)}, reverse=True)
        if not targets:
            return 0
        self.checkpoint()
        for index in targets:
            del self.workflow.steps[index]
        return len(targets)

    def move_step(self, index: int, delta: int) -> int:
        if not 0 <= index < len(self.workflow.steps):
            return index
        target = max(0, min(index + int(delta), len(self.workflow.steps) - 1))
        if target == index:
            return index
        self.checkpoint()
        step = self.workflow.steps.pop(index)
        self.workflow.steps.insert(target, step)
        return target

    def move_steps(self, indices: Iterable[int], delta: int) -> list[int]:
        selected = sorted({int(index) for index in indices if 0 <= int(index) < len(self.workflow.steps)})
        if not selected:
            return []
        steps = self.workflow.steps
        if delta < 0 and selected[0] == 0:
            return selected
        if delta > 0 and selected[-1] == len(steps) - 1:
            return selected
        self.checkpoint()
        moving = [steps[index] for index in selected]
        for index in reversed(selected):
            steps.pop(index)
        target = max(0, min(selected[0] + int(delta), len(steps)))
        steps[target:target] = moving
        return list(range(target, target + len(moving)))

    def move_steps_to(self, indices: Iterable[int], target: int) -> list[int]:
        """Move one contiguous block so its first row lands on ``target``."""
        selected = sorted({int(index) for index in indices if 0 <= int(index) < len(self.workflow.steps)})
        if not selected:
            return []
        if selected != list(range(selected[0], selected[-1] + 1)):
            raise ValueError("请选择连续的多行工作流任务后再移动。")
        steps = self.workflow.steps
        goal = max(0, min(int(target), len(steps) - len(selected)))
        if goal == selected[0]:
            return selected
        self.checkpoint()
        moving = [steps[index] for index in selected]
        for index in reversed(selected):
            steps.pop(index)
        steps[goal:goal] = moving
        return list(range(goal, goal + len(moving)))

    def duplicate_index(self, index: int) -> int:
        if not 0 <= index < len(self.workflow.steps):
            return index
        step = copy.deepcopy(self.workflow.steps[index])
        step["step_id"] = new_action_id()
        return self.add_step(step, index=index + 1)

    def save(self, path: str | Path | None = None) -> Path:
        if self.is_python_source:
            raise ValueError("请在 Python 源文件中修改工作流。")
        self.workflow.name = self.workflow.name.strip() or "未命名工作流"
        self.workflow.foreground_minimize_processes = normalize_foreground_processes(
            self.workflow.foreground_minimize_processes
        )
        target = storage.resolve_path(path) if path is not None else self.path
        saved = storage.save_workflow(self.workflow, target)
        self.mark_saved(saved)
        return saved

    def to_draft(self) -> dict[str, Any]:
        return {"kind": "workflow", "path": str(self.path or ""), "data": self.snapshot()}

    @classmethod
    def from_draft(cls, raw: dict[str, Any]) -> "WorkflowSession":
        data = raw.get("data") if isinstance(raw, dict) else None
        if not isinstance(data, dict):
            raise ValueError("草稿格式无效")
        path_text = str(raw.get("path") or "")
        path = storage.resolve_path(path_text) if path_text else None
        if path is not None and path.suffix.casefold() == ".py":
            raise ValueError("工作流不使用编辑器草稿。")
        return cls(workflow=Workflow.from_dict(data), path=path)

def script_category_directory(settings: dict | None, category: str) -> Path:
    """Resolve the folder a script category saves into."""
    for key, setting_key, default in storage.SCRIPT_CATEGORY_DIRS:
        if key == category:
            root = str((settings or {}).get(setting_key) or default).strip().strip('"')
            return storage.BASE_DIR / Path(root or default)
    return Path(storage.SCRIPTS_DIR)


def script_session_category(session: ScriptSession, settings: dict | None) -> str:
    """Honor an edited category until save, and otherwise prefer the current folder."""
    pending = session.script.settings.get("category")
    if (session.dirty or session.path is None) and isinstance(pending, str) and pending in storage.SCRIPT_CATEGORY_LABELS:
        return pending
    return storage.script_category_for_path(session.path, settings, session.script)


def script_save_target(path: Path | None, name: str, folder: Path,
                       *, force_new: bool = False) -> tuple[Path, Path | None]:
    """Return (target, moved_from) for a script save, renaming/moving like the Tk UI."""
    clean = str(name or "").strip() or "未命名脚本"
    folder = Path(folder)
    if path is None or Path(path).suffix.casefold() == ".txt":
        return storage.available_script_path(clean, folder, suffix=".py"), None
    if Path(path).suffix.casefold() == ".py":
        return (storage.available_script_path(clean, folder, suffix=".py") if force_new else Path(path)), None
    # 目录来自设置，可能是相对路径（scripts/关卡），而 session.path 在打开时已
    # 解析成绝对路径；直接比会判成「换了目录」而另存一份。
    current = Path(path) if path is not None else None
    if current is not None and not force_new and current.parent == folder.resolve():
        if current.stem == storage.safe_name(clean, "script"):
            return current, None
        try:
            saved = json.loads(current.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, dict) and saved.get("name") == clean:
            return current, None
    return storage.available_script_path(clean, folder), current


def workflow_save_target(path: Path | None, name: str,
                         *, force_new: bool = False) -> tuple[Path, Path | None]:
    """Return (target, moved_from) for a workflow save, never overwriting another file."""
    clean = str(name or "").strip() or "未命名工作流"
    folder = Path(storage.WORKFLOWS_DIR)
    stem = storage.safe_name(clean, "workflow")
    current = Path(path) if path is not None else None
    if current is not None and not force_new:
        if current.stem == stem and current.parent == folder:
            return current, None
        # A collision suffix or Save As filename can differ from the document name.
        try:
            saved = json.loads(current.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        if isinstance(saved, dict) and str(saved.get("name", "未命名工作流")).strip() == clean:
            return current, None
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{stem}.json"
    number = 2
    while target.exists():
        target = folder / f"{stem} ({number}).json"
        number += 1
    return target, current
