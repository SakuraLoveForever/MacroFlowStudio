"""Read-only execution previews, separate from document discovery."""
from functools import cache
from pathlib import Path

from macroflow.core import storage


def execution_preview(
    kind: str, path: str | Path, module_objects: dict | None = None,
) -> list[tuple[str, str, str, str]]:
    """Rows the Runner shows before running: (行, 类型, 内容, 执行前等待)."""
    from macroflow.services.actions import action_row_index, action_summary

    if kind == "workflow":
        from macroflow.services.workflow import workflow_step_label

        resolved = storage.resolve_path(path)
        if resolved.suffix.casefold() == ".py":
            storage.validate_python_workflow_source(resolved)
            return [("—", "工作流", resolved.name, "运行时生成步骤")]
        workflow = storage.load_workflow(resolved)
        return [
            (str(index + 1), workflow_step_label(step, module_objects or {}), "", "")
            for index, step in enumerate(workflow.steps or [])
        ]
    script = storage.load_script(storage.resolve_path(path))
    actions = list(script.actions or [])
    rows = action_row_index(actions)

    # Read inside action_summary's row error boundary; cache successful reads only.
    @cache
    def module_snapshot():
        return storage.load_module_objects()

    class ModuleNames:
        def get(self, key):
            return module_snapshot().get(key) if key else None

    module_names = ModuleNames()
    preview: list[tuple[str, str, str, str]] = []
    for index, action in enumerate(actions):
        label, detail, delay = action_summary(action, action_rows=rows, module_objects=module_names)
        preview.append((str(index + 1), label, detail, delay))
    return preview
