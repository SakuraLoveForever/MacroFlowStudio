"""Run modes default to one round unless a count was explicitly supplied."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from hypothesis import given, settings, strategies as st

from macroflow.core.models import MacroScript
from macroflow.services.session import ScriptSession
from macroflow.ui.qt.context import AppContext


class ScriptRunCountTests(unittest.TestCase):
    def context(self):
        return SimpleNamespace(
            script_session=ScriptSession(MacroScript(name='fixture', actions=[{'type': 'delay', 'ms': 1}])),
            script_globals_enabled=True,
            settings={'repeat': 232322}, statusChanged=Mock(), _play_script=Mock(return_value=True))

    def test_default_and_individual_modes_do_not_inherit_saved_repeat_count(self):
        for options in ({}, {'single_action': True}, {'segment': (0, 2), 'segment_repeats': 4}):
            with self.subTest(options=options):
                ctx = self.context()
                self.assertTrue(AppContext.start_script(ctx, **options))
                self.assertEqual(ctx._play_script.call_args.kwargs['repeats'], 1)
                if 'segment_repeats' in options:
                    self.assertEqual(ctx._play_script.call_args.kwargs['segment_repeats'], 4)

    def test_explicit_repeat_count_is_honored(self):
        ctx = self.context()
        AppContext.start_script(ctx, repeats=3)
        self.assertEqual(ctx._play_script.call_args.kwargs['repeats'], 3)

    @settings(max_examples=100, derandomize=True, deadline=None)
    @given(stored=st.integers(-100, 1_000_000),
           repeats=st.one_of(st.none(), st.integers(-10, 10)),
           mode=st.sampled_from(['default', 'single', 'segment']),
           segment_repeats=st.integers(1, 10))
    def test_run_modes_ignore_saved_count_and_only_clamp_explicit_repeats(
            self, stored, repeats, mode, segment_repeats):
        ctx = self.context()
        ctx.settings['repeat'] = stored
        options = {'single_action': True} if mode == 'single' else (
            {'segment': (0, 0), 'segment_repeats': segment_repeats} if mode == 'segment' else {})
        self.assertTrue(AppContext.start_script(ctx, repeats=repeats, **options))
        call = ctx._play_script.call_args
        self.assertIs(call.args[0], ctx.script_session.script)
        self.assertEqual(call.kwargs['repeats'], 1 if repeats is None else max(1, repeats))
        self.assertEqual(call.kwargs['single_action'], mode == 'single')
        self.assertEqual(call.kwargs['segment'], (0, 0) if mode == 'segment' else None)
        self.assertEqual(call.kwargs['segment_repeats'], segment_repeats if mode == 'segment' else 1)


if __name__ == '__main__':
    unittest.main()
