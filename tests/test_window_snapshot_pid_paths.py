"""Headless contracts for per-snapshot process identity pins; no native I/O.

The fake kernel permits PID reuse only after exit AND last-handle release.
A living HWND never changes its creating process. New children are created
before the separate child enumeration, not during that enumeration.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, replace
import inspect
import unittest
from unittest.mock import patch

from macroflow.execution import microclient_window_tools as tools
from macroflow.input import wininput


@dataclass
class Process:
    pid: int
    image: str
    alive: bool = True
    handles: int = 0


@dataclass(frozen=True)
class Window:
    owner: Process
    title: str
    class_name: str
    width: int = 800
    visible: bool = True
    minimized: bool = False


class Kernel:
    """A PID stays allocated while its live object or any handle exists."""
    def __init__(self):
        self.objects = {}
        self.handles = {}
        self.open_attempts = []
        self.opened = []
        self.closed = []
        self.peak_handles = 0
        self.next_handle = 1000
        self.query_results = []
        self.query_by_pid = {}
        self.open_results = []
        self.query_calls = 0
        self.query_hook = None
        self.trace = []

    def spawn(self, preferred, image):
        pid = preferred
        while pid in self.objects: pid += 10
        proc = Process(pid, image)
        self.objects[pid] = proc
        self.trace.append(['fake_process_created', pid, image])
        return proc

    def exit(self, proc):
        proc.alive = False
        self.trace.append(['fake_process_exited', proc.pid])
        if not proc.handles: del self.objects[proc.pid]

    def OpenProcess(self, rights, inherited, pid):
        assert rights == 0x1000 and inherited is False
        self.open_attempts.append(pid)
        if self.open_results and not self.open_results.pop(0): return 0
        proc = self.objects.get(pid)
        if proc is None: return 0
        handle = self.next_handle
        self.next_handle += 1
        self.handles[handle] = proc
        proc.handles += 1
        self.opened.append(handle)
        self.peak_handles = max(self.peak_handles, len(self.handles))
        return handle

    def QueryFullProcessImageNameW(self, handle, flags, buffer, size):
        assert flags == 0 and handle in self.handles
        self.query_calls += 1
        if self.query_hook is not None:
            hook, self.query_hook = self.query_hook, None
            hook()
        pid_results = self.query_by_pid.get(self.handles[handle].pid, [])
        result = (pid_results.pop(0) if pid_results else
                  self.query_results.pop(0) if self.query_results else self.handles[handle].image)
        if isinstance(result, BaseException): raise result
        if not result: return 0
        buffer.value = result
        size._obj.value = len(result)
        return 1

    def CloseHandle(self, handle):
        assert handle in self.handles, 'double close or invalid handle'
        proc = self.handles.pop(handle)
        self.closed.append(handle)
        proc.handles -= 1
        if not proc.alive and not proc.handles: del self.objects[proc.pid]
        return 1

    def assert_clean(self):
        assert not self.handles
        assert sorted(self.opened) == sorted(self.closed)
        assert len(self.closed) == len(set(self.closed))


class User32:
    def __init__(self, kernel, windows, tops, children=None):
        self.kernel, self.windows, self.tops = kernel, dict(windows), list(tops)
        self.children = dict(children or {})
        self.counts = Counter()
        self.after_top = None
        self.enum_top_failure = None
        self.enum_child_failure = None
        self.metadata_failure = None
        self.active_handles_at_owner_read = []
        self.active_handles_at_child_enum = []

    def callback(self, function):
        self.counts['callback_constructed'] += 1
        if self.counts['callback_constructed'] == 2 and self.after_top:
            assert self.counts['EnumWindows_done'] == 1 and not self.counts['EnumChildWindows']
            self.after_top()
        return function

    def EnumWindows(self, callback, param):
        self.counts['EnumWindows'] += 1
        for hwnd in tuple(self.tops):
            if hwnd in self.windows: callback(hwnd, param)
            if self.enum_top_failure == 'return_false':
                self.counts['EnumWindows_done'] += 1
                return 0
            if self.enum_top_failure == 'raise': raise OSError('synthetic EnumWindows wrapper error')
        self.counts['EnumWindows_done'] += 1
        return 1

    def EnumChildWindows(self, parent, callback, param):
        self.counts['EnumChildWindows'] += 1
        self.active_handles_at_child_enum.append(len(self.kernel.handles))
        if self.enum_child_failure: raise OSError('synthetic EnumChildWindows wrapper error')
        # Snapshot taken at this separate API's start. No child is added during it.
        for hwnd in tuple(self.children.get(parent.value, ())):
            if hwnd in self.windows: callback(hwnd, param)
        return 1

    def GetWindowThreadProcessId(self, hwnd, pointer):
        self.counts['GetWindowThreadProcessId'] += 1
        self.active_handles_at_owner_read.append(len(self.kernel.handles))
        pointer._obj.value = self.windows[int(hwnd)].owner.pid
        return 1

    def GetClassNameW(self, hwnd, buffer, count):
        self.counts['GetClassNameW'] += 1
        buffer.value = self.windows[int(hwnd)].class_name
        return len(buffer.value)

    def GetWindowTextLengthW(self, hwnd):
        self.counts["GetWindowTextLengthW"] += 1
        return len(self.windows[int(hwnd)].title)
    def GetWindowTextW(self, hwnd, buffer, count):
        self.counts['GetWindowTextW'] += 1
        buffer.value = self.windows[int(hwnd)].title
        return len(buffer.value)

    def GetWindowRect(self, hwnd, pointer):
        self.counts['GetWindowRect'] += 1
        if self.metadata_failure: raise OSError('synthetic metadata error')
        pointer._obj.right, pointer._obj.bottom = self.windows[int(hwnd)].width, 600
        return 1

    def GetClientRect(self, hwnd, pointer):
        self.counts['GetClientRect'] += 1
        pointer._obj.right, pointer._obj.bottom = self.windows[int(hwnd)].width-20, 560
        return 1

    def IsWindowVisible(self, hwnd):
        self.counts["IsWindowVisible"] += 1
        return self.windows[int(hwnd)].visible
    def IsIconic(self, hwnd):
        self.counts["IsIconic"] += 1
        return self.windows[int(hwnd)].minimized


def source(kernel, user):
    result = object.__new__(tools.Win32WindowSource)
    result._kernel32, result._user32 = kernel, user
    result._callback = user.callback
    return result


def ordinary_case():
    kernel = Kernel()
    main = kernel.spawn(10, 'FIXTURE/MiCrOcLiEnT.ExE')
    chat = kernel.spawn(20, 'FIXTURE/AirAloneChat.exe')
    user = User32(kernel, {
        101: Window(main, 'main', 'ssjj_mainwnd'),
        102: Window(main, 'second', 'Aux', 920, minimized=True),
        202: Window(chat, 'chat', 'ApolloRuntimeContentWindow', 1024),
        1101: Window(main, 'nested', 'CefBrowserWindow', 600)},
        [101, 102, 202], {101: [1101], 102: [1101]})
    return kernel, user


def lifecycle_case():
    kernel = Kernel()
    old = kernel.spawn(10, 'FIXTURE/Other.exe')
    main = kernel.spawn(20, 'FIXTURE/MicroClient.exe')
    user = User32(kernel, {101: Window(old, 'old', 'Other'),
                           202: Window(main, 'main', 'ssjj_mainwnd')}, [101, 202])
    transition = {}

    def between_calls():
        del user.windows[101]
        kernel.exit(old)
        child = kernel.spawn(10, 'FIXTURE/AirAloneChat.exe')
        user.windows[303] = Window(child, 'new child', 'ApolloRuntimeContentWindow')
        user.children[202] = [303]
        transition.update(pinned=kernel.objects.get(old.pid) is old,
                          reused=child.pid == old.pid)

    user.after_top = between_calls
    return kernel, user, transition


class SnapshotPidPathTests(unittest.TestCase):
    def run_snapshot(self, kernel, user, processes=tools.AUXILIARY_PROCESSES, instance=None):
        with patch.object(wininput, 'kernel32', kernel):
            try:
                return (instance or source(kernel, user)).snapshots(processes)
            finally:
                kernel.assert_clean()

    def test_repeated_top_child_pid_queries_once_and_keeps_all_fields(self):
        kernel, user = ordinary_case()
        rows = self.run_snapshot(kernel, user)
        self.assertEqual(rows, [
            tools.WindowSnapshot(101, 'main', 'ssjj_mainwnd', 'microclient.exe',
                                 True, False, (0, 0, 800, 600), (780, 560), 0),
            tools.WindowSnapshot(102, 'second', 'Aux', 'microclient.exe',
                                 True, True, (0, 0, 920, 600), (900, 560), 0),
            tools.WindowSnapshot(202, 'chat', 'ApolloRuntimeContentWindow', 'airalonechat.exe',
                                 True, False, (0, 0, 1024, 600), (1004, 560), 0),
            tools.WindowSnapshot(1101, 'nested', 'CefBrowserWindow', 'microclient.exe',
                                 True, False, (0, 0, 600, 600), (580, 560), 1)])
        self.assertEqual(kernel.query_calls, 2)
        self.assertEqual(len(kernel.opened), 2)
        self.assertEqual(user.active_handles_at_child_enum, [2, 2, 2])
        for field in ('GetWindowThreadProcessId', 'GetClassNameW', 'GetWindowTextLengthW',
                      'GetWindowTextW', 'GetWindowRect', 'GetClientRect',
                      'IsWindowVisible', 'IsIconic'):
            self.assertEqual(user.counts[field], 4, field)

    def test_successful_non_targets_are_pinned_but_never_read_target_fields(self):
        kernel, user = ordinary_case()
        other = kernel.spawn(30, 'FIXTURE/Other.exe')
        zero = Process(0, '')
        user.windows.update({301: Window(other, 'ignored', 'Other'),
                             302: Window(other, 'ignored twice', 'Other'),
                             303: Window(zero, 'no owner', 'Other')})
        user.tops += [301, 302, 303]
        rows = self.run_snapshot(kernel, user, [' MiCrOcLiEnT.ExE '])
        self.assertEqual([w.hwnd for w in rows], [101, 102, 1101])
        self.assertEqual(kernel.query_calls, 3)
        self.assertEqual(user.counts['GetWindowThreadProcessId'], 7)
        self.assertEqual(user.counts['GetWindowRect'], 3)
        self.assertEqual(user.active_handles_at_child_enum, [3, 3])

    def test_invisible_top_keeps_record_but_does_not_enumerate_its_children(self):
        kernel, user = ordinary_case()
        user.windows[101] = replace(user.windows[101], visible=False)
        user.windows[102] = replace(user.windows[102], visible=False)
        rows = self.run_snapshot(kernel, user)
        self.assertEqual([w.hwnd for w in rows], [101, 102, 202])
        self.assertFalse(rows[0].visible)
        self.assertEqual(user.counts['EnumChildWindows'], 1)

    def test_empty_query_then_success_is_not_cached_and_closes_before_next_owner(self):
        kernel, user = ordinary_case()
        kernel.query_results = ['', 'FIXTURE/MicroClient.exe']
        rows = self.run_snapshot(kernel, user)
        self.assertEqual([w.hwnd for w in rows], [102, 202, 1101])
        self.assertEqual(kernel.query_calls, 3)
        self.assertEqual(user.active_handles_at_owner_read[1], 0)

    def test_open_failure_then_success_is_not_cached_or_closed(self):
        kernel, user = ordinary_case()
        kernel.open_results = [False, True]
        rows = self.run_snapshot(kernel, user)
        self.assertEqual([w.hwnd for w in rows], [102, 202, 1101])
        self.assertEqual(len(kernel.opened), 2)
        self.assertEqual(user.active_handles_at_owner_read[1], 0)

    def test_query_error_after_prior_pin_unwinds_every_handle(self):
        kernel, user = ordinary_case()
        kernel.query_by_pid[20] = [OSError('synthetic query')]
        with self.assertRaisesRegex(OSError, 'synthetic query'):
            self.run_snapshot(kernel, user)
        self.assertEqual(len(kernel.closed), 2)

    def test_false_enumeration_retains_existing_partial_output(self):
        kernel, user = ordinary_case()
        user.enum_top_failure = 'return_false'
        rows = self.run_snapshot(kernel, user)
        self.assertEqual([w.hwnd for w in rows], [101, 1101])
        self.assertEqual(kernel.query_calls, 1)

    def test_top_wrapper_exception_unwinds_pin(self):
        kernel, user = ordinary_case()
        user.enum_top_failure = 'raise'
        with self.assertRaisesRegex(OSError, 'EnumWindows wrapper'):
            self.run_snapshot(kernel, user)
        self.assertEqual(len(kernel.closed), 1)

    def test_child_wrapper_exception_unwinds_all_pins(self):
        kernel, user = ordinary_case()
        user.enum_child_failure = True
        with self.assertRaisesRegex(OSError, 'EnumChildWindows wrapper'):
            self.run_snapshot(kernel, user)
        self.assertEqual(len(kernel.closed), 2)

    def test_metadata_exception_unwinds_query_pin(self):
        kernel, user = ordinary_case()
        user.metadata_failure = True
        with self.assertRaisesRegex(OSError, 'metadata error'):
            self.run_snapshot(kernel, user)
        self.assertEqual(len(kernel.closed), 1)

    def test_naive_memo_countermodel_and_production_identity_pin(self):
        # This small classifier follows the same two distinct API phases.
        # The naive variant is deliberately wrong, not a production fallback.
        def classify(naive):
            kernel, user, transition = lifecycle_case()
            paths, rows, tops = {}, [], []

            def collect(hwnd, _param):
                pid = user.windows[hwnd].owner.pid
                if not naive or pid not in paths:
                    paths[pid] = wininput.get_process_image_path(pid)
                name = tools.process_name(paths[pid])
                if name in tools.AUXILIARY_PROCESSES:
                    rows.append(hwnd)
                    if hwnd == 202:
                        tops.append(hwnd)
                return True

            with patch.object(wininput, 'kernel32', kernel):
                user.EnumWindows(user.callback(collect), 0)
                callback = user.callback(collect)
                for hwnd in tops:
                    user.EnumChildWindows(tools.wintypes.HWND(hwnd), callback, 0)
            kernel.assert_clean()
            return rows, transition

        original, old_transition = classify(False)
        naive, naive_transition = classify(True)
        self.assertEqual(original, [202, 303])
        self.assertEqual(naive, [202])
        self.assertTrue(old_transition['reused'] and naive_transition['reused'])
        kernel, user, transition = lifecycle_case()
        rows = self.run_snapshot(kernel, user)
        self.assertEqual([w.hwnd for w in rows], original)
        self.assertTrue(transition['pinned'])
        self.assertFalse(transition['reused'])
        self.assertNotIn(101, user.windows)
        self.assertNotEqual(user.windows[202].owner, user.windows[303].owner)
        self.assertEqual(kernel.spawn(10, 'FIXTURE/Replacement.exe').pid, 10)

    def test_cross_call_pid_identity_and_all_target_fields_refresh(self):
        kernel, user = ordinary_case()
        user.tops, user.children = [101], {}
        instance = source(kernel, user)
        first = self.run_snapshot(kernel, user, instance=instance)
        old = user.windows.pop(101).owner
        user.windows = {hwnd: window for hwnd, window in user.windows.items()
                        if window.owner is not old}
        kernel.exit(old)
        replacement = kernel.spawn(10, 'FIXTURE/AirAloneChat.exe')
        self.assertEqual(replacement.pid, 10)
        user.windows[303] = Window(replacement, 'new title', 'new class', 900, False, True)
        user.tops = [303]
        second = self.run_snapshot(kernel, user, instance=instance)
        self.assertEqual(first[0].process_name, 'microclient.exe')
        self.assertEqual(second, [tools.WindowSnapshot(
            303, 'new title', 'new class', 'airalonechat.exe', False, True,
            (0, 0, 900, 600), (880, 560), 0)])
        # Existing window remains the same creator, but its mutable fields change.
        user.windows[303] = replace(user.windows[303], title='third', width=700,
                                    visible=True, minimized=False)
        third = self.run_snapshot(kernel, user, instance=instance)
        self.assertEqual(third[0].title, 'third')
        self.assertEqual(third[0].rect[2], 700)
        self.assertTrue(third[0].visible)
        self.assertFalse(third[0].minimized)
        self.assertEqual(kernel.query_calls, 3)

    def test_separate_source_instances_do_not_share_paths(self):
        kernel, user = ordinary_case()
        self.run_snapshot(kernel, user)
        count = kernel.query_calls
        self.run_snapshot(kernel, user)
        self.assertEqual(kernel.query_calls - count, 2)

    def test_reentrant_call_closes_only_its_own_handle(self):
        kernel, user = ordinary_case()
        user.tops, user.children = [101], {}
        instance = source(kernel, user)
        active_after_inner = []

        def reenter():
            instance.snapshots()
            active_after_inner.append(len(kernel.handles))

        kernel.query_hook = reenter
        self.run_snapshot(kernel, user, instance=instance)
        self.assertEqual(active_after_inner, [1])
        self.assertEqual(kernel.peak_handles, 2)


class ProcessImagePathHelperTests(unittest.TestCase):
    def test_public_signature_is_unchanged(self):
        self.assertEqual(list(inspect.signature(wininput.get_process_image_path).parameters),
                         ['process_id'])

    def check_public(self, case):
        kernel = Kernel()
        kernel.spawn(10, 'FIXTURE/MicroClient.exe')
        if case == 'open_failure':
            kernel.open_results = [False]
        if case == 'empty':
            kernel.query_results = ['']
        if case == 'query_error':
            kernel.query_results = [OSError('synthetic helper query')]
        with patch.object(wininput, 'kernel32', kernel):
            if case == 'query_error':
                with self.assertRaisesRegex(OSError, 'synthetic helper query'):
                    wininput.get_process_image_path(10)
            else:
                result = wininput.get_process_image_path(0 if case == 'zero_pid' else 10)
                self.assertEqual(result, 'FIXTURE/MicroClient.exe' if case == 'success' else '')
        kernel.assert_clean()
        expected = 0 if case in ('zero_pid', 'open_failure') else 1
        self.assertEqual(len(kernel.opened), expected)
        self.assertEqual(kernel.query_calls, expected)
        self.assertEqual(len(kernel.open_attempts), 0 if case == 'zero_pid' else 1)

    def test_public_zero_pid(self): self.check_public('zero_pid')
    def test_public_open_failure(self): self.check_public('open_failure')
    def test_public_success(self): self.check_public('success')
    def test_public_empty(self): self.check_public('empty')
    def test_public_query_error(self): self.check_public('query_error')

    def check_caller_owned(self, raises):
        kernel = Kernel()
        kernel.spawn(10, 'FIXTURE/MicroClient.exe')
        handle = kernel.OpenProcess(0x1000, False, 10)
        if raises:
            kernel.query_results = [OSError('synthetic caller query')]
        try:
            with patch.object(wininput, 'kernel32', kernel):
                if raises:
                    with self.assertRaisesRegex(OSError, 'synthetic caller query'):
                        wininput._query_process_image_path(handle)
                else:
                    self.assertEqual(wininput._query_process_image_path(handle),
                                     'FIXTURE/MicroClient.exe')
            self.assertIn(handle, kernel.handles)
            self.assertEqual(kernel.closed, [])
            self.assertEqual(kernel.opened, [handle])
        finally:
            kernel.CloseHandle(handle)
            kernel.assert_clean()

    def test_by_handle_success_leaves_ownership_with_caller(self): self.check_caller_owned(False)
    def test_by_handle_error_leaves_ownership_with_caller(self): self.check_caller_owned(True)
