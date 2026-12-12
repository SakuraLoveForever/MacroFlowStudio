"""Python-workflow build workers and completion decisions, independent of Qt."""
from __future__ import annotations

from dataclasses import dataclass
import threading

from macroflow.core.models import Workflow


@dataclass
class WorkflowBuildResult:
    workflow: Workflow | None
    options: dict
    error: str = ''
    cancelled: bool = False
    refresh_preview: bool = False


class PythonWorkflowBuild:
    """Own one build token; accept its completion on the caller's owning thread."""

    def __init__(self, finished, *, loader, timeout: float, thread_factory=threading.Thread):
        self.finished = finished
        self.loader = loader
        self.timeout = timeout
        self.thread_factory = thread_factory
        self.active: threading.Event | None = None

    @property
    def running(self) -> bool:
        return self.active is not None

    def cancel(self) -> bool:
        if self.active is None:
            return False
        self.active.set()
        return True

    def start(self, session, generation: int, options: dict) -> None:
        stop = self.active = threading.Event()

        def build() -> None:
            workflow, error = None, ''
            try:
                workflow = self.loader(session.path, timeout=self.timeout,
                                       stopped=stop.is_set)
            except KeyboardInterrupt:
                stop.set()
            except Exception as exc:
                error = str(exc)
            try:
                self.finished(stop, session, generation, options, workflow, error)
            except RuntimeError:
                pass  # The owning Qt context may already have been destroyed during shutdown.

        worker = self.thread_factory(target=build, name='MacroFlowPythonWorkflow', daemon=True)
        try:
            worker.start()
        except RuntimeError:
            self.active = None
            raise

    def finish(self, stop, session, generation, options, workflow, error, *,
               current_session, current_generation) -> WorkflowBuildResult | None:
        if self.active is not stop:
            return None
        self.active = None
        if stop.is_set() or current_session is not session or generation != current_generation:
            return WorkflowBuildResult(workflow, options, cancelled=True)
        if workflow is None:
            return WorkflowBuildResult(None, options, error=f'无法生成 工作流：{error}')
        start_step_id = options.get('start_step_id')
        if start_step_id is not None:
            start_index = next((index for index, step in enumerate(workflow.steps)
                                if step['step_id'] == start_step_id), None)
            if start_index is None:
                return WorkflowBuildResult(workflow, options, refresh_preview=True,
                    error='选中的工作流步骤已变化，请重新选择起始行。')
            options = dict(options, start_index=start_index)
        return WorkflowBuildResult(workflow, options)
