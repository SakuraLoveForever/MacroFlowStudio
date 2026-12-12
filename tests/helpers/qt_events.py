"""Wait for queued results in hidden Qt widget tests."""
from time import monotonic, sleep

from PySide6.QtCore import QCoreApplication


def wait_for_qt(predicate, *, timeout=5):
    deadline = monotonic() + timeout
    while not predicate():
        if monotonic() >= deadline:
            raise AssertionError('Timed out waiting for a queued Qt result')
        QCoreApplication.processEvents()
        sleep(.005)
