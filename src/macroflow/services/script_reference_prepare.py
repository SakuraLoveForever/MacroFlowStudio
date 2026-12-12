"""Read-only preparation of disk reference edits; owner applies real writes."""
from dataclasses import dataclass
import json
from pathlib import Path

from macroflow.core import storage
from macroflow.script_files import prepare_action_plan_reference_remap, remap_action_plan_references
from macroflow.script_source import atomic_write


@dataclass(frozen=True)
class ReferenceEdit:
    path: Path
    original: bytes | None = None
    replacement: object = None
    error: Exception | None = None


def prepare_reference_remap(source, saved, library, workflow_path, *, cancelled=lambda: False):
    replacements = {source.resolve(): storage.display_path(saved)}
    paths = {item.path for item in library if item.kind in {'script', 'workflow'}}
    paths.add(saved)
    if workflow_path is not None:
        paths.add(workflow_path)
    edits = []
    for path in sorted(paths):
        if cancelled():
            raise InterruptedError()
        if path == source:
            continue
        if path == saved:
            # Saving creates/replaces this document after preparation.
            edits.append(ReferenceEdit(path))
            continue
        try:
            if path.suffix.casefold() == '.json':
                try:
                    raw = path.read_bytes()
                    document = json.loads(raw.decode('utf-8'))
                except (FileNotFoundError, ValueError):
                    continue
                if storage.remap_script_references(document, replacements):
                    edits.append(ReferenceEdit(path, raw, document))
            elif path.suffix.casefold() == '.py':
                original, rewritten, _ = prepare_action_plan_reference_remap(path, replacements)
                if rewritten is not None:
                    edits.append(ReferenceEdit(path, original, rewritten))
        except Exception as exc:
            edits.append(ReferenceEdit(path, error=exc))
            break
    return tuple(edits)


def apply_reference_edit(edit, source, saved):
    replacements = {source.resolve(): storage.display_path(saved)}
    if edit.error is not None:
        raise edit.error
    if edit.path == saved:
        if saved.suffix.casefold() == '.json':
            storage.remap_script_references_in_file(saved, replacements)
        elif saved.suffix.casefold() == '.py':
            remap_action_plan_references(saved, replacements)
        return
    if edit.path.read_bytes() != edit.original:
        raise ValueError(f'引用文档已变化，请重新保存：{edit.path}')
    if edit.path.suffix.casefold() == '.json':
        storage._write_json(edit.path, edit.replacement)
    else:
        atomic_write(edit.path, edit.replacement)


def apply_reference_remap(edits, source, saved):
    replacements = {source.resolve(): storage.display_path(saved)}
    for edit in edits:
        apply_reference_edit(edit, source, saved)
    storage.remap_module_script_references(replacements)
    return replacements


class ReferencePreparation:
    """One read-only, cancellable preparation. Completion is accepted on owner."""
    def __init__(self, finished, *, thread_factory=None):
        import threading
        self.finished = finished
        self.thread_factory = thread_factory or threading.Thread
        self.active = None
        self.closed = False
        self.committing = False
        self.generation = 0
        self.request = None

    @property
    def running(self):
        return self.active is not None or self.committing

    def invalidate(self):
        self.generation += 1

    def start(self, request, prepare):
        import threading
        if self.closed or self.active is not None:
            return False
        stop = self.active = threading.Event()
        self.request = request
        def run():
            plan, error = None, None
            try:
                plan = prepare(stop.is_set)
            except InterruptedError:
                stop.set()
            except Exception as exc:
                error = exc
            try:
                self.finished(stop, plan, error)
            except RuntimeError:
                pass  # Receiver destroyed during shutdown.
        try:
            self.thread_factory(target=run, name='MacroFlowReferencePrepare', daemon=True).start()
        except Exception:
            self.active = self.request = None
            raise
        return True

    def finish(self, stop):
        if self.closed or self.active is not stop:
            return None
        request, self.request = self.request, None
        self.active = None
        return request

    def cancel(self):
        if self.committing or self.active is None or self.active.is_set():
            return False
        self.active.set()
        return True

    def close(self):
        self.closed = True
        if self.active is not None:
            self.active.set()
        self.committing = False
        self.request = None
        self.active = None
