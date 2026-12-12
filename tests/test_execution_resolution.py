"""Execution display policy without windows or real display changes."""
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from hypothesis import example, given, settings, strategies as st
from PySide6 import QtWidgets
from macroflow.core import execution_resolution as resolution_policy
from macroflow.ui.qt import context as context_module
from macroflow.core.execution_resolution import (
    apply_execution_resolution, fit_geometry, restore_execution_resolution,
)


class ResolutionPolicyTests(unittest.TestCase):
    def setUp(self):
        self.settings = {'execution_resolution': ' 1280×720 '}
        self.saved = ('DISPLAY', {'name': 'Original'})
        self.capture = Mock(return_value=self.saved)
        self.apply = Mock()
        self.fit = Mock()
        self.log = Mock()

    def apply_settings(self):
        return apply_execution_resolution(self.settings, capture=self.capture,
                                          apply=self.apply, fit=self.fit, log=self.log)

    def test_empty_or_missing_style_does_not_capture_or_apply(self):
        for name in ('', '  ', None, 'missing style'):
            with self.subTest(name=name):
                self.settings['execution_resolution'] = name
                self.assertEqual(self.apply_settings(), (False, None))
        self.capture.assert_not_called()
        self.apply.assert_not_called()
        self.fit.assert_not_called()
        self.log.assert_not_called()

    def test_capture_precedes_apply_fit_and_remembers_original_by_default(self):
        calls = Mock()
        calls.attach_mock(self.capture, 'capture')
        calls.attach_mock(self.apply, 'apply')
        calls.attach_mock(self.fit, 'fit')
        self.assertEqual(self.apply_settings(), (True, self.saved))
        self.assertEqual([c[0] for c in calls.mock_calls], ['capture', 'apply', 'fit'])
        action = self.capture.call_args.args[0]
        self.assertEqual((action['width'], action['height']), (1280, 720))
        self.apply.assert_called_once_with(action)
        self.log.assert_not_called()

    def test_restore_toggle_is_read_after_apply_and_clears_saved_state_when_disabled(self):
        self.apply.side_effect = lambda action: self.settings.update(restore_resolution_after_run=False)
        self.assertEqual(self.apply_settings(), (True, None))
        self.fit.assert_called_once_with()

    def test_capture_failure_does_not_prevent_apply_but_no_restore_is_saved(self):
        self.capture.side_effect = OSError('capture failed')
        self.assertEqual(self.apply_settings(), (True, None))
        self.apply.assert_called_once()
        self.fit.assert_called_once_with()
        self.log.assert_not_called()

    def test_empty_captured_style_does_not_save_restore(self):
        self.capture.return_value = ('DISPLAY', {})
        self.assertEqual(self.apply_settings(), (True, None))

    def test_apply_failure_does_not_fit_or_replace_existing_state(self):
        self.apply.side_effect = OSError('change failed')
        self.assertEqual(self.apply_settings(), (False, None))
        self.fit.assert_not_called()
        self.log.assert_called_once_with('执行前分辨率应用失败：change failed')

    def test_fit_failure_is_reported_as_apply_failure(self):
        self.fit.side_effect = OSError('fit failed')
        self.assertEqual(self.apply_settings(), (False, None))
        self.log.assert_called_once_with('执行前分辨率应用失败：fit failed')

    def test_restore_calls_backend_then_fit_and_success_log(self):
        restore = Mock()
        calls = Mock()
        for name, function in [('restore', restore), ('fit', self.fit), ('log', self.log)]:
            calls.attach_mock(function, name)
        restore_execution_resolution(self.saved, restore=restore, fit=self.fit, log=self.log)
        restore.assert_called_once_with(*self.saved)
        self.assertEqual([c[0] for c in calls.mock_calls], ['restore', 'fit', 'log'])
        self.log.assert_called_once_with('执行结束：恢复 Original 分辨率与缩放。')

    def test_restore_failure_or_fit_failure_keeps_original_error_message(self):
        for fail_fit in (False, True):
            with self.subTest(fail_fit=fail_fit):
                restore, fit, log = Mock(), Mock(), Mock()
                (fit if fail_fit else restore).side_effect = OSError('restore failed')
                restore_execution_resolution(self.saved, restore=restore, fit=fit, log=log)
                log.assert_called_once_with('执行结束恢复分辨率失败：restore failed')
                if not fail_fit:
                    fit.assert_not_called()

    def test_no_saved_style_does_nothing(self):
        restore = Mock()
        restore_execution_resolution(None, restore=restore, fit=self.fit, log=self.log)
        restore.assert_not_called()
        self.fit.assert_not_called()
        self.log.assert_not_called()

    def test_core_import_is_independent_of_gui_and_application(self):
        root = str(Path(__file__).resolve().parents[1] / 'src')
        code = (f'import sys; sys.path.insert(0, {root!r}); '
                'import macroflow.core.execution_resolution; '
                'blocked = ("PySide6", "tkinter", "PIL", "numpy", "macroflow.services", '
                '"macroflow.input", "macroflow.execution", "macroflow.ui"); '
                'assert not [n for n in sys.modules if any(n == p or n.startswith(p + ".") for p in blocked)]')
        result = subprocess.run([sys.executable, '-I', '-c', code], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


class WindowGeometryTests(unittest.TestCase):
    def test_geometry_already_inside_available_area_is_unchanged(self):
        self.assertEqual(fit_geometry((10, 20, 300, 200), (0, 0, 1920, 1040)), (10, 20, 300, 200))

    def test_oversized_window_is_shrunk_to_available_area(self):
        self.assertEqual(fit_geometry((100, 200, 2560, 1440), (0, 0, 1920, 1040)), (0, 0, 1920, 1040))

    def test_negative_monitor_origin_and_taskbar_offset_are_preserved(self):
        self.assertEqual(fit_geometry((-2300, -100, 800, 600), (-1920, 40, 1920, 1040)),
                         (-1920, 40, 800, 600))
        self.assertEqual(fit_geometry((10, 900, 800, 600), (-1920, 40, 1920, 1040)),
                         (-800, 480, 800, 600))


RECTANGLES = st.tuples(st.integers(-8000, 8000), st.integers(-8000, 8000),
                      st.integers(1, 6000), st.integers(1, 6000))
MINIMUMS = st.tuples(st.integers(1, 2000), st.integers(1, 2000))
WINDOWS = st.lists(st.tuples(RECTANGLES, MINIMUMS,
                           st.sampled_from(('normal', 'hidden', 'maximized', 'fullscreen')),
                           st.booleans()), max_size=6)


def projected_geometry(geometry, area):
    """Independent piecewise projection for valid positive rectangles."""
    x, y, width, height = geometry
    left, top, available_width, available_height = area
    width = width if width <= available_width else available_width
    height = height if height <= available_height else available_height
    if x < left:
        x = left
    elif x + width > left + available_width:
        x = left + available_width - width
    if y < top:
        y = top
    elif y + height > top + available_height:
        y = top + available_height - height
    return x, y, width, height


def rectangle(values):
    return SimpleNamespace(x=lambda: values[0], y=lambda: values[1],
                           width=lambda: values[2], height=lambda: values[3])


class FakeWindow:
    """Record requests and model Qt's explicit minimum-size constraint, without Qt objects."""
    def __init__(self, geometry, minimum, state='normal', screen=None):
        x, y, width, height = geometry
        self.values = x, y, max(width, minimum[0]), max(height, minimum[1])
        self.minimum, self.state, self.display = minimum, state, screen
        self.requests, self.reads = [], []

    def isVisible(self):
        return self.state != 'hidden'

    def isMaximized(self):
        return self.state == 'maximized'

    def isFullScreen(self):
        return self.state == 'fullscreen'

    def screen(self):
        self.reads.append('screen')
        return self.display

    def geometry(self):
        self.reads.append('geometry')
        return rectangle(self.values)

    def setGeometry(self, *values):
        self.requests.append(values)
        x, y, width, height = values
        self.values = x, y, max(width, self.minimum[0]), max(height, self.minimum[1])


class ResolutionWindowProperties(unittest.TestCase):
    @settings(max_examples=120, deadline=None)
    @example(geometry=(-2300, -100, 2560, 1440), area=(-1920, 40, 1920, 1040))
    @given(geometry=RECTANGLES, area=RECTANGLES)
    def test_d3d6b8ee_requested_geometry_is_contained_non_growing_and_idempotent(self, geometry, area):
        fitted = resolution_policy.fit_geometry(geometry, area)
        x, y, width, height = fitted
        left, top, available_width, available_height = area
        self.assertEqual(fitted, projected_geometry(geometry, area))
        self.assertTrue(left <= x and x + width <= left + available_width)
        self.assertTrue(top <= y and y + height <= top + available_height)
        self.assertTrue(0 < width <= geometry[2] and 0 < height <= geometry[3])
        self.assertEqual(resolution_policy.fit_geometry(fitted, area), fitted)
        if (left <= geometry[0] and geometry[0] + geometry[2] <= left + available_width
                and top <= geometry[1] and geometry[1] + geometry[3] <= top + available_height):
            self.assertEqual(fitted, geometry)

    @settings(max_examples=75, deadline=None)
    @example(area=(-100, 40, 100, 80), primary=(0, 0, 100, 80), application=True,
             primary_present=True, specs=[((500, 500, 600, 500), (400, 300), 'normal', True),
                                          ((500, 500, 600, 500), (1, 1), 'hidden', True),
                                          ((500, 500, 600, 500), (1, 1), 'maximized', True),
                                          ((500, 500, 600, 500), (1, 1), 'fullscreen', True)])
    @example(area=(-100, 40, 100, 80), primary=(0, 0, 100, 80), application=True,
             primary_present=True, specs=[((500, 500, 600, 500), (1, 1), 'normal', False)])
    @example(area=(-100, 40, 100, 80), primary=(0, 0, 100, 80), application=False,
             primary_present=True, specs=[((500, 500, 600, 500), (1, 1), 'normal', True)])
    @example(area=(-100, 40, 100, 80), primary=(0, 0, 100, 80), application=True,
             primary_present=False, specs=[((500, 500, 600, 500), (1, 1), 'normal', False)])
    @given(area=RECTANGLES, primary=RECTANGLES, application=st.booleans(),
           primary_present=st.booleans(), specs=WINDOWS)
    def test_d3d6b8ee_fake_adapter_respects_window_state_screen_and_minimum_size(
            self, area, primary, application, primary_present, specs):
        screen = SimpleNamespace(availableGeometry=lambda: rectangle(area))
        fallback = SimpleNamespace(availableGeometry=lambda: rectangle(primary)) if primary_present else None
        windows = [FakeWindow(geometry, minimum, state, screen if own else None)
                   for geometry, minimum, state, own in specs]
        app = SimpleNamespace(topLevelWidgets=lambda: windows, primaryScreen=lambda: fallback)
        with patch.object(QtWidgets, 'QApplication', SimpleNamespace(instance=lambda: app if application else None)):
            for _round in range(2):
                before = [(window.values, len(window.requests), len(window.reads)) for window in windows]
                context_module.AppContext._fit_windows_to_screen(SimpleNamespace())
                for window, (original, requests, reads) in zip(windows, before):
                    chosen = area if window.display is not None else primary if primary_present else None
                    eligible = application and window.state == 'normal' and chosen is not None
                    expected = projected_geometry(original, chosen) if eligible else original
                    self.assertEqual(window.requests[requests:], [expected] if expected != original else [])
                    realized = (expected[0], expected[1], max(expected[2], window.minimum[0]),
                                max(expected[3], window.minimum[1]))
                    self.assertEqual(window.values, realized)
                    if not application or window.state != 'normal':
                        self.assertEqual(len(window.reads), reads)
                    if eligible:
                        self.assertLessEqual(realized[2], original[2])
                        self.assertLessEqual(realized[3], original[3])
                        # Qt may clamp the request back above a too-small work area.
                        if window.minimum[0] <= chosen[2] and window.minimum[1] <= chosen[3]:
                            self.assertEqual(projected_geometry(realized, chosen), realized)

    @settings(max_examples=55, deadline=None)
    @example(style='1280×720', workspace=False, remember=True, failure='none')
    @given(style=st.sampled_from(('1280×720', '', 'missing style')), workspace=st.booleans(),
           remember=st.booleans(), failure=st.sampled_from(('none', 'capture', 'apply', 'restore')))
    def test_d3d6b8ee_actual_apply_restore_calls_fit_in_order_and_consumes_saved_style(
            self, style, workspace, remember, failure):
        events = []
        saved = 'DISPLAY', {'name': 'Original'}
        window = FakeWindow((2000, 1500, 1600, 1000), (100, 100))
        app = SimpleNamespace(topLevelWidgets=lambda: [window], primaryScreen=lambda:
                              SimpleNamespace(availableGeometry=lambda: rectangle((-100, 40, 1000, 700))))

        def capture(action):
            events.append('capture')
            if failure == 'capture':
                raise OSError('capture failed')
            return saved

        def apply(playback, action, phase):
            self.assertIs(playback, context.playback)
            self.assertEqual(phase, '启动')
            events.append('apply')
            if failure == 'apply':
                raise OSError('apply failed')

        def restore(device, action, *, interruptible):
            self.assertEqual((device, action, interruptible), (*saved, False))
            events.append('restore')
            if failure == 'restore':
                raise OSError('restore failed')
            window.values = (2000, 1500, 1600, 1000)

        context = SimpleNamespace(settings={'execution_resolution': style, 'restore_resolution_after_run': remember},
                                  playback=SimpleNamespace(player=SimpleNamespace(
                                      _capture_display_style=capture, _set_display_resolution=restore)),
                                  _execution_restore=None, _append_log=Mock())

        def fit():
            events.append('fit')
            context_module.AppContext._fit_windows_to_screen(context)

        context._fit_windows_to_screen = fit
        queued_fits = []
        context._fitWindowsToScreenRequested = SimpleNamespace(emit=lambda: queued_fits.append(fit))
        with (patch.object(QtWidgets, 'QApplication', SimpleNamespace(instance=lambda: app)),
              patch('macroflow.execution.workspace_instance.current_workspace', return_value=object() if workspace else None),
              patch('macroflow.services.workflow._apply_resolution', side_effect=apply)):
            context_module.AppContext._apply_execution_resolution(context)
            attempted = not workspace and style == '1280×720'
            applied = attempted and failure != 'apply'
            expected = (['capture', 'apply'] + (['fit'] if applied else [])) if attempted else []
            self.assertEqual(events, expected)
            stored = applied and failure != 'capture' and remember
            self.assertEqual(context._execution_restore, saved if stored else None)
            self.assertEqual(window.requests, [(-100, 40, 1000, 700)] if applied else [])
            context_module.AppContext._restore_execution_resolution(context)
            if stored:
                expected += ['restore']
            self.assertEqual(events, expected)
            self.assertIsNone(context._execution_restore)
            self.assertEqual(window.requests, [(-100, 40, 1000, 700)] * int(applied))
            context_module.AppContext._restore_execution_resolution(context)
            self.assertEqual(events, expected)
            self.assertEqual(len(queued_fits), int(stored and failure != 'restore'))
            for queued_fit in queued_fits:
                queued_fit()
                expected += ['fit']
            self.assertEqual(events, expected)
            self.assertEqual(window.requests, [(-100, 40, 1000, 700)] *
                             (int(applied) + int(stored and failure != 'restore')))
