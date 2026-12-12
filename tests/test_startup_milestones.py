"""Startup progress regressions without constructing Qt windows."""
import unittest
import threading
import subprocess
from contextlib import ExitStack, contextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from PySide6.QtCore import QObject, QPointF

from macroflow.ui.qt import startup


NATIVE_THREAD = threading.Thread


class StartupMilestoneTests(unittest.TestCase):
    def progress(self, stages=None):
        return SimpleNamespace(stages=stages or startup.STAGES, completed=set(), percent=0,
                               stage_text='', update=Mock(), raise_=Mock(),
                               setAccessibleDescription=Mock())

    def test_determinate_paint_never_lags_completed_work(self):
        progress = self.progress()
        progress.percent = 90
        progress._display_percent = 57.0  # Reproduce the old lagging display.
        progress._timer = Mock()
        progress._timer.isActive.return_value = True
        progress.width = lambda: 360
        progress.height = lambda: 126
        progress._orbit_deg = 45.0
        progress._shimmer_pos = 0.0
        with patch.object(startup, 'QPainter') as factory:
            factory.return_value.fontMetrics.return_value.elidedText.return_value = '加载设置'
            startup.StartupProgress.paintEvent(progress, None)
        texts = [call.args[-1] for call in factory.return_value.drawText.call_args_list]
        self.assertIn('90%', texts)
        self.assertNotIn('57%', texts)

    def test_ready_cannot_report_success_before_other_work(self):
        progress = self.progress()
        with patch.object(startup.QApplication, 'processEvents'), self.assertRaises(ValueError):
            startup.StartupProgress.complete(progress, 'ready')
        self.assertEqual(progress.percent, 0)
        self.assertNotIn('ready', progress.completed)

    def test_duplicate_stage_does_not_regress_text_or_repaint(self):
        progress = self.progress()
        first, second = list(progress.stages)[:2]
        with patch.object(startup.QApplication, 'processEvents') as pump:
            startup.StartupProgress.complete(progress, first)
            startup.StartupProgress.complete(progress, second)
            text, percent = progress.stage_text, progress.percent
            startup.StartupProgress.complete(progress, first)
        self.assertEqual(progress.stage_text, text)
        self.assertEqual(progress.percent, percent)
        self.assertEqual(pump.call_count, 2)

    def test_both_modes_have_fine_real_completion_increments(self):
        for stages in (startup.STAGES, startup.RUNNER_STAGES):
            with self.subTest(stages=len(stages)):
                progress = self.progress(stages)
                values = [0]
                with patch.object(startup.QApplication, 'processEvents'):
                    for key in stages:
                        startup.StartupProgress.complete(progress, key)
                        values.append(progress.percent)
                self.assertLessEqual(max(b - a for a, b in zip(values, values[1:])), 5)
                self.assertEqual(values[-1], 100)

    @contextmanager
    def production_boot(self, mode, *, supplied_progress=True, fail_modules=False, fail_window=False):
        """Run real boot/constructor bodies, replacing only OS/Qt/service boundaries."""
        from macroflow.ui.qt import app, context, runner, action_editor
        from macroflow.ui.qt.pages import ssjj_accounts
        from macroflow.services import warehouse, rewards, homeland
        from macroflow.services import forever_land, normal_arena, adventure_sweep
        from macroflow.services import unified_adventure_sweep, collection_vouchers, rift_dispatch
        from macroflow.execution import adventure_bridge
        from macroflow.input import wininput
        import psutil
        import win32process
        module = app if mode == 'studio' else runner
        cls = module.MainWindow if mode == 'studio' else module.RunnerWindow
        stages = startup.STAGES if mode == 'studio' else startup.RUNNER_STAGES
        progress = self.progress(stages)
        trace, values, work = [], [0], []

        def complete(key):
            startup.StartupProgress.complete(progress, key)
            trace.append(key)
            values.append(progress.percent)

        progress.complete = complete
        progress.close = Mock()
        application = Mock()
        application.exec.return_value = 0
        window = MagicMock(pages={})

        forbidden_calls = []

        def forbid(name):
            def rejected(*args, **kwargs):
                forbidden_calls.append(name)
                raise AssertionError('startup fixture crossed real boundary: ' + name)
            return rejected

        with ExitStack() as stack:
            # Factories below are the primary isolation. These guards make an
            # accidentally added real worker/OS/bridge path fail even if it
            # catches its own exception during construction.
            for owner, name in ((NATIVE_THREAD, 'start'), (subprocess, 'Popen'),
                                (win32process, 'CreateProcess'), (psutil, 'process_iter'),
                                (psutil, 'Process'), (adventure_bridge.AdventureBridge, '__init__'),
                                (adventure_bridge.AdventureBridge, 'connect'),
                                (adventure_bridge, 'attach_with_retry')):
                stack.enter_context(patch.object(owner, name, side_effect=forbid(name)))
            for name in ('SendInput', 'SetWinEventHook', 'GetForegroundWindow', 'SetForegroundWindow'):
                stack.enter_context(patch.object(wininput.user32, name, side_effect=forbid(name)))
            stack.enter_context(patch.object(startup.QApplication, 'processEvents'))
            for name, value in list(vars(module).items()):
                if isinstance(value, type) and issubclass(value, QObject) and value is not cls:
                    stack.enter_context(patch.object(module, name))
            stack.enter_context(patch.object(module, 'super', return_value=Mock(), create=True))
            stack.enter_context(patch.object(module, 'ExecutionWindowPolicy'))
            stack.enter_context(patch.object(module, 'app_icon'))
            stack.enter_context(patch.object(action_editor, 'set_region_hook'))
            stack.enter_context(patch.object(action_editor, 'set_preview_handler'))
            stack.enter_context(patch.object(ssjj_accounts, 'SSJJAccountsPage'))
            if mode == 'studio':
                stack.enter_context(patch.object(module, 'current_workspace', return_value=None))
                window._build_pages = cls._build_pages.__get__(window)
            if fail_window:
                setattr(window, '_build_pages' if mode == 'studio' else '_build_run_tab',
                        Mock(side_effect=RuntimeError('page build failed')))
            for name in ('QTimer', 'SessionLogStore', 'LogCleanupService', 'PythonWorkflowBuild',
                         'PlaybackService', 'GuardService', 'RecordingService', 'CoordinateRecorder',
                         'HotkeyService', 'FocusInputGuard', 'RecoveryService', 'IntervalPluginService',
                         'DisconnectMonitor', 'GameWindowFocusGuard'):
                stack.enter_context(patch.object(context, name))
            stack.enter_context(patch.object(context.threading, 'Thread'))
            for provider, name in ((warehouse, 'WarehouseService'), (rewards, 'RewardService'),
                                   (homeland, 'HomelandService'), (forever_land, 'ForeverLandService'),
                                   (normal_arena, 'NormalArenaService'), (adventure_sweep, 'AdventureSweepService'),
                                   (unified_adventure_sweep, 'UnifiedAdventureSweep'),
                                   (collection_vouchers, 'CollectionVouchersService'),
                                   (rift_dispatch, 'RiftDispatchService')):
                stack.enter_context(patch.object(provider, name))
            stack.enter_context(patch.object(context, 'super', return_value=Mock(), create=True))
            stack.enter_context(patch.object(context.storage, 'ensure_dirs',
                                            side_effect=lambda: work.append('directories')))
            stack.enter_context(patch.object(context.storage, 'load_app_settings', return_value={}))
            stack.enter_context(patch.object(context.storage, 'load_module_objects',
                                            side_effect=RuntimeError('module load failed') if fail_modules else None,
                                            return_value={}))
            stack.enter_context(patch.object(context, 'discover_library', return_value=[]))
            stack.enter_context(patch.object(context, 'autoroute_catalog', return_value=()))
            stack.enter_context(patch.object(context, 'prewarm_alert'))

            def make_context(*args, **kwargs):
                instance = MagicMock()
                context.AppContext.__init__(instance, *args, **kwargs)
                return instance

            def make_window(*args, **kwargs):
                cls.__init__(window, *args, **kwargs)
                return window

            def begin(args):
                return application, progress

            stack.enter_context(patch.object(module, 'AppContext', side_effect=make_context))
            stack.enter_context(patch.object(module, cls.__name__, side_effect=make_window))
            stack.enter_context(patch.object(module, 'apply_theme'))
            stack.enter_context(patch.object(module.QApplication, 'instance', return_value=application))
            stack.enter_context(patch.object(startup, 'begin_startup', side_effect=begin))
            if supplied_progress:
                complete('imports')
            try:
                yield lambda: module.run(['macroflow'], startup=progress if supplied_progress else None), progress, trace, values, work
            finally:
                self.assertEqual(forbidden_calls, [], 'startup fixture must not touch real thread/OS/bridge boundaries')

    def test_real_studio_boot_reports_every_completed_stage_in_order(self):
        for supplied in (True, False):
            with self.subTest(supplied=supplied), self.production_boot('studio', supplied_progress=supplied) as boot:
                run, progress, trace, values, work = boot
                self.assertEqual(run(), 0)
                self.assertEqual(trace, list(startup.STAGES))
                self.assertEqual(progress.completed, set(startup.STAGES))
                self.assertEqual(values[-1], 100)
                self.assertEqual(work, ['directories'])
                progress.close.assert_called_once()

    def test_real_runner_boot_reports_every_completed_stage_in_order(self):
        for supplied in (True, False):
            with self.subTest(supplied=supplied), self.production_boot('runner', supplied_progress=supplied) as boot:
                run, progress, trace, values, _ = boot
                self.assertEqual(run(), 0)
                self.assertEqual(trace, list(startup.RUNNER_STAGES))
                self.assertEqual(progress.completed, set(startup.RUNNER_STAGES))
                self.assertEqual(values[-1], 100)
                progress.close.assert_called_once()

    def test_failed_real_context_never_completes_failed_or_later_stages(self):
        with self.production_boot('studio', fail_modules=True) as boot:
            run, progress, trace, _, _ = boot
            with self.assertRaisesRegex(RuntimeError, 'module load failed'):
                run()
            self.assertEqual(trace, ['imports', 'directories', 'settings_data'])
            self.assertNotIn('ready', progress.completed)
            self.assertLess(progress.percent, 100)

    def test_failed_real_page_construction_never_reaches_ready(self):
        for mode in ('studio', 'runner'):
            with self.subTest(mode=mode), self.production_boot(mode, fail_window=True) as boot:
                run, progress, trace, _, _ = boot
                with self.assertRaisesRegex(RuntimeError, 'page build failed'):
                    run()
                self.assertEqual(trace[-1], 'workbench' if mode == 'studio' else 'runner_shell')
                self.assertNotIn('ready', progress.completed)
                self.assertLess(progress.percent, 100)

    def test_entrypoint_closes_progress_and_releases_workspace_on_failure(self):
        from macroflow.ui.app import __main__ as entry
        from macroflow.ui.qt import app, runner
        from macroflow.execution import workspace_instance
        for args, module in ((['macroflow'], app), (['macroflow', '--runner'], runner)):
            with self.subTest(args=args):
                progress = Mock()
                with patch.object(startup, 'begin_startup', return_value=(Mock(), progress)), \
                     patch.object(workspace_instance, 'prepare_workspace'), \
                     patch.object(workspace_instance, 'release_workspace') as release, \
                     patch.object(module, 'run', side_effect=RuntimeError('boot failed')):
                    with self.assertRaisesRegex(RuntimeError, 'boot failed'):
                        entry.main(args)
                progress.close.assert_called_once()
                release.assert_called_once()
                self.assertNotIn(unittest.mock.call('ready'), progress.complete.call_args_list)

    def test_hiding_or_closing_progress_stops_decorative_timer(self):
        for name in ('hideEvent', 'closeEvent'):
            with self.subTest(event=name):
                progress = SimpleNamespace(_timer=Mock())
                with patch.object(startup, 'super', return_value=Mock(), create=True):
                    getattr(startup.StartupProgress, name)(progress, Mock())
                progress._timer.stop.assert_called_once()

    def test_production_fixture_never_starts_real_background_services(self):
        from macroflow.execution.adventure_bridge import AdventureBridge
        observed = []
        with patch.object(NATIVE_THREAD, 'start', autospec=True,
                          side_effect=lambda thread: observed.append(thread.name)), \
             patch.object(AdventureBridge, '__init__', side_effect=AssertionError('real bridge constructor')):
            with self.production_boot('studio') as boot:
                boot[0]()
        self.assertEqual(observed, [], 'startup fixture must replace every background service factory')

    def test_fixture_guards_detect_even_swallowed_real_boundary_calls(self):
        from macroflow.execution.adventure_bridge import AdventureBridge
        from macroflow.input import wininput
        attempts = (
            lambda: NATIVE_THREAD.start(Mock()),
            lambda: subprocess.Popen(['must-never-run']),
            lambda: AdventureBridge(Mock()),
            lambda: wininput.user32.SetWinEventHook(0, 0, None, None, 0, 0, 0),
        )
        for attempt in attempts:
            with self.subTest(boundary=attempt), self.assertRaisesRegex(AssertionError, 'must not touch real'):
                with self.production_boot('studio'):
                    try:
                        attempt()
                    except AssertionError:
                        pass  # An overly broad service catch must not hide an unsafe attempt.

    def timeline(self, stages, completed, *, percent=None):
        progress = self.progress(stages)
        progress.completed = set(completed)
        progress.percent = round(len(completed) * 100 / len(stages)) if percent is None else percent
        progress.width, progress.height = lambda: 360, lambda: 126
        progress._orbit_deg, progress._shimmer_pos = 45.0, 0.0
        with patch.object(startup, 'QPainter') as factory:
            factory.return_value.fontMetrics.return_value.elidedText.return_value = '启动阶段'
            startup.StartupProgress.paintEvent(progress, None)
        return [call.args for call in factory.return_value.drawEllipse.call_args_list
                if isinstance(call.args[0], QPointF) and call.args[0].y() == 92.0]

    def test_timeline_preserves_existing_slots_and_current_indicator_until_ready(self):
        for stages, slots in ((startup.STAGES, 10), (startup.RUNNER_STAGES, 5)):
            keys = list(stages)
            for count in (0, 1, len(keys) // 2, min(21, len(keys) - 1), len(keys) - 1, len(keys)):
                with self.subTest(total=len(keys), completed=count):
                    dots = self.timeline(stages, keys[:count])
                    xs = sorted({point.x() for point, *_ in dots})
                    self.assertEqual(len(xs), slots)
                    self.assertTrue(all(b - a == 12.0 for a, b in zip(xs, xs[1:])))
                    self.assertLessEqual(xs[-1], 342.0)
                    current = [point for point, radius, _ in dots if radius == 4.6]
                    self.assertEqual(len(current), int(count < len(keys)))
                    last_green = [point for point, radius, _ in dots if point.x() == xs[-1] and radius == 2.8]
                    self.assertEqual(bool(last_green), count == len(keys))

    def test_timeline_last_slot_requires_ready_and_all_actual_milestones(self):
        for stages in (startup.STAGES, startup.RUNNER_STAGES):
            for missing in ('ready', next(iter(stages))):
                with self.subTest(total=len(stages), missing=missing):
                    dots = self.timeline(stages, set(stages) - {missing}, percent=100)
                    xs = [point.x() for point, *_ in dots]
                    self.assertFalse(any(point.x() == max(xs) and radius == 2.8 for point, radius, _ in dots))
                    self.assertTrue(any(radius == 4.6 for _, radius, _ in dots))

    def test_real_production_completion_paints_matching_percent_and_visible_timeline(self):
        for mode, slots in (('studio', 10), ('runner', 5)):
            with self.subTest(mode=mode), self.production_boot(mode) as boot:
                run, progress, trace, _, _ = boot
                original_complete = progress.complete
                progress.width, progress.height = lambda: 360, lambda: 126
                progress._orbit_deg, progress._shimmer_pos = 45.0, 0.0
                painted = []

                def complete_and_paint(key):
                    original_complete(key)
                    with patch.object(startup, 'QPainter') as factory:
                        factory.return_value.fontMetrics.return_value.elidedText.return_value = progress.stage_text
                        startup.StartupProgress.paintEvent(progress, None)
                    painter = factory.return_value
                    self.assertIn(f'{progress.percent}%', [call.args[-1] for call in painter.drawText.call_args_list])
                    dots = [call.args for call in painter.drawEllipse.call_args_list
                            if isinstance(call.args[0], QPointF) and call.args[0].y() == 92.0]
                    self.assertEqual(len({point.x() for point, *_ in dots}), slots)
                    self.assertEqual(sum(radius == 4.6 for _, radius, _ in dots), int(key != 'ready'))
                    painted.append(key)

                progress.complete = complete_and_paint
                self.assertEqual(run(), 0)
                self.assertEqual(painted, trace[1:])  # The supplied import checkpoint already ran.


if __name__ == '__main__':
    unittest.main()
