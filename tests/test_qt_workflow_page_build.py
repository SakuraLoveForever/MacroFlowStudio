"""Build WorkflowsPage offscreen with no workflow session yet."""
import os
import subprocess
import sys
import textwrap
import unittest


class WorkflowPageBuildTests(unittest.TestCase):
    def test_page_creates_its_session_after_its_own_widgets(self):
        code = textwrap.dedent('''
            from unittest.mock import Mock
            from PySide6.QtWidgets import QApplication
            from macroflow.services.session import WorkflowSession
            from macroflow.ui.qt.pages.workflows import WorkflowsPage

            app = QApplication([])
            state = {"session": None, "sync_calls": 0}
            context = Mock(settings={}, module_objects={}, library=[], autoroute_catalog=(), workflow_session=None,
                           log_lines=[], scripts=[], start_workflow=Mock())
            context.libraryChanged = Mock()
            context.modulesChanged = Mock()
            context.playbackEvent = Mock()
            context.workflowChanged = Mock()

            # 信号窗口里只允许同步到已经建好的页面；None 表示页面还没存在。
            target = {"page": None}
            build_seen = []

            def emit():
                if target["page"] is not None:
                    target["page"]._sync_from_context()

            def new_workflow(name="x"):
                state["session"] = WorkflowSession.new(name)
                build_seen.append(state["session"])
                emit()
                return state["session"]

            context.new_workflow = new_workflow
            page = WorkflowsPage(context)
            target["page"] = page
            # 换 session 只发生在页面建完之后：构造里就造文档会打到半成品身上。
            assert build_seen == [page.session], build_seen
            assert isinstance(page.session, WorkflowSession)
            # 真实 context 在 new_workflow 里自己登记；这里由 stub 补登记。
            context.workflow_session = state["session"]
            assert page.session is context.workflow_session
            assert page.view.model() is not None

            # 外部换文档：page 跟着换，连不上就说明 _sync_from_context 断了。
            state["session"] = WorkflowSession.new("other")
            context.workflow_session = state["session"]
            emit()
            assert page.session is state["session"], page.session
        ''')
        env = dict(os.environ, QT_QPA_PLATFORM='offscreen')
        result = subprocess.run([sys.executable, '-c', code], env=env,
                                capture_output=True, text=True, timeout=45)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
