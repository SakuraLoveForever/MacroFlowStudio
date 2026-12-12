"""The Python-workflow fixture must not leak or destroy Qt's shared event loop."""
import unittest

from PySide6.QtCore import QCoreApplication, QObject, Qt, Signal

from tests import test_qt_python_workflow as workflow_tests


class QueuedReceiver(QObject):
    ready = Signal()


class CoreApplicationLifecycleTests(unittest.TestCase):
    def fixture(self):
        case = workflow_tests.StudioPythonWorkflowTests('test_python_source_and_json_save_cannot_overwrite_source')
        result = unittest.TestResult()
        case.run(result)
        self.assertEqual((result.testsRun, result.errors, result.failures, result.skipped),
                         (1, [], [], []))

    def test_owned_core_is_released_before_later_test_modules(self):
        self.assertIsNone(QCoreApplication.instance())
        self.fixture()
        self.assertIsNone(QCoreApplication.instance())

    def test_existing_core_survives_and_queued_delivery_still_runs(self):
        self.assertIsNone(QCoreApplication.instance())
        app = QCoreApplication([])
        self.addCleanup(app.shutdown)
        self.fixture()
        self.assertIs(QCoreApplication.instance(), app)
        receiver = QueuedReceiver()
        received = []
        receiver.ready.connect(lambda: received.append('delivered'), Qt.QueuedConnection)
        receiver.ready.emit()
        self.assertEqual(received, [])
        app.processEvents()
        self.assertEqual(received, ['delivered'])
