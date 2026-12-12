"""Keep a bound battle's native cursor/window calls off the user's desktop.

The guard attaches before Mono is ready. Calls made before attachment remain
outside its coverage; it never guesses at or reverses the user's mouse motion.
"""

import time
from contextlib import contextmanager
from threading import Event, Lock, RLock, Thread, Timer


BATTLE_READY_SECONDS = 5
BATTLE_DETACH_WAIT_SECONDS = 1


class BattleGuardCleanupPending(RuntimeError):
    """The original protection still owns the native hooks."""


@contextmanager
def frida_native_deadline(seconds, message='战斗端原生操作超时'):
    """Bound a native Frida operation on this thread."""
    from frida import Cancellable, OperationCancelledError

    cancellation = Cancellable()
    timer = Timer(seconds, cancellation.cancel)
    timer.daemon = True
    timer.start()
    try:
        with cancellation:
            yield
    except OperationCancelledError as exc:
        raise TimeoutError(message) from exc
    finally:
        timer.cancel()


def wait_battle_agent(script, receive, *, timeout=BATTLE_READY_SECONDS):
    """Load one script and accept its direct initialization marker within the same deadline."""
    started = Event()
    state = error = None

    def message_received(message, data):
        nonlocal state, error
        payload = message.get('payload')
        if (message.get('type') == 'send' and isinstance(payload, dict)
                and payload.get('kind') == 'agent_init'):
            status = payload.get('state')
            if not started.is_set() and status in ('ready', 'waiting', 'error'):
                state, error = status, payload.get('error')
                started.set()
            return
        if message.get('type') == 'error' and not started.is_set():
            state, error = 'error', message.get('description')
            started.set()
            return
        receive(message, data)

    script.on('message', message_received)
    deadline = time.monotonic() + timeout
    with frida_native_deadline(timeout):
        script.load()
    if not started.wait(max(0.0, deadline - time.monotonic())):
        raise TimeoutError('未收到战斗端脚本就绪确认')
    if state == 'error':
        raise RuntimeError(str(error or '战斗端脚本初始化失败'))
    return state == 'ready'


class BattleSessionDetach:
    """Keep one exact native detach alive while bounding each owner's wait."""

    def __init__(self, session, process, *, cancel_if_exited=None):
        self.session = session
        self.process = process
        self._cancel_if_exited = cancel_if_exited
        self._cancellable = None
        self._lock = Lock()
        self._worker = None
        self._finished = Event()
        self._detached = False
        self.error = None

    @property
    def pending(self) -> bool:
        return not self._finished.is_set()

    def _process_exited(self) -> bool:
        try:
            if self._cancel_if_exited is not None:
                return self._cancel_if_exited()
            return self.process is not None and not self.process.is_running()
        except Exception:
            return False

    def wait(self, *, timeout=None) -> bool:
        with self._lock:
            if self._worker is None:
                if self._cancel_if_exited is None and self._process_exited():
                    return True
                if self._cancel_if_exited is not None:
                    from frida import _frida

                    self._cancellable = _frida.Cancellable()
                self._worker = Thread(target=self._detach, name='MacroFlowBattleDetach', daemon=True)
                self._worker.start()
            if (self._cancellable is not None and not self._finished.is_set()
                    and not self._cancellable.is_cancelled() and self._process_exited()):
                self._cancellable.cancel()
        wait_seconds = BATTLE_DETACH_WAIT_SECONDS if timeout is None else min(timeout, BATTLE_DETACH_WAIT_SECONDS)
        return self._finished.wait(wait_seconds) and (
            self._detached or (self._cancellable is not None and self._cancellable.is_cancelled())
            or self._process_exited())

    def _detach(self) -> None:
        try:
            if self._cancellable is None:
                self.session.detach()
            else:
                self._detach_until_native_callback()
        except Exception as exc:
            self.error = exc
        else:
            self._detached = True
        finally:
            self._finished.set()

    def _detach_until_native_callback(self) -> None:
        # Frida's synchronous wrapper can wake on cancellation before this
        # callback. The worker must wait for native completion, not that signal.
        completed = Event()
        error = None

        def on_complete(_result, native_error):
            nonlocal error
            error = native_error
            completed.set()

        self.session._impl.detach(on_complete, self._cancellable)
        completed.wait()
        if error is not None:
            raise error


AGENT = r'''
'use strict';
const replaced = [], callbacks = [];
function dispose() {
    for (const address of replaced.splice(0).reverse()) Interceptor.revert(address);
    Interceptor.flush();
}
rpc.exports = {dispose};
try {
    const user = Process.getModuleByName('user32.dll');
    const abi = Process.arch === 'ia32' ? 'stdcall' : 'default';
    const owner = new NativeFunction(user.findExportByName('GetWindowThreadProcessId'),
        'uint', ['pointer', 'pointer'], abi);
    function owned(hwnd) {
        const pid = Memory.alloc(4);
        pid.writeU32(0);
        owner(hwnd, pid);
        return pid.readU32() === Process.id;
    }
    function replace(name, result, args, handler, optional) {
        const address = user.findExportByName(name);
        if (address === null) {
            if (optional) return;
            throw new Error('后台保护入口缺失：' + name);
        }
        // Windows may export multiple cursor API names at the same address.
        if (replaced.some(target => String(target) === String(address))) return;
        let original;
        const callback = new NativeCallback(function(...values) {
            return handler(original, ...values);
        }, result, args, abi);
        callbacks.push(callback);
        original = new NativeFunction(Interceptor.replaceFast(address, callback), result, args, abi);
        replaced.push(address);
    }
    replace('SetCursorPos', 'int', ['int', 'int'], () => 1);
    replace('SetPhysicalCursorPos', 'int', ['int', 'int'], () => 1, true);
    replace('ClipCursor', 'int', ['pointer'], (original, rect) => rect.isNull() ? original(rect) : 1);
    for (const name of ['SetForegroundWindow', 'BringWindowToTop']) {
        replace(name, 'int', ['pointer'], (original, hwnd) => owned(hwnd) ? 1 : original(hwnd));
    }
    replace('SetActiveWindow', 'pointer', ['pointer'],
        (original, hwnd) => owned(hwnd) ? ptr(0) : original(hwnd));
    replace('SwitchToThisWindow', 'void', ['pointer', 'int'], (original, hwnd, alt) => {
        if (!owned(hwnd)) original(hwnd, alt);
    });
    for (const name of ['ShowWindow', 'ShowWindowAsync']) {
        replace(name, 'int', ['pointer', 'int'], (original, hwnd, command) =>
            original(hwnd, owned(hwnd) && command !== 0 ? 7 : command));
    }
    replace('SetWindowPos', 'int', ['pointer', 'pointer', 'int', 'int', 'int', 'int', 'uint'],
        (original, hwnd, after, x, y, width, height, flags) =>
            original(hwnd, after, x, y, width, height,
                owned(hwnd) ? (flags | 0x14) & ~0x40 : flags));
    Interceptor.flush();
    send({kind:'agent_init', state:'ready'});
} catch (failure) {
    dispose();
    send({kind:'agent_init', state:'error', error:String(failure)});
}
'''


class AdventureBackgroundGuard:
    def __init__(self):
        self.process = self.session = self.script = None
        self._lifecycle_lock = RLock()
        self._retiring_session = None

    def protect(self, pid):
        import frida
        import psutil

        with self._lifecycle_lock:
            if (self.script is not None and self.process.pid == pid and self.process.is_running()
                    and self.session.is_detached is not True):
                return
            if not self.close():
                raise BattleGuardCleanupPending('旧后台保护会话分离尚未确认')
            self.process = psutil.Process(pid)
            self.process.create_time()
            try:
                with frida_native_deadline(BATTLE_READY_SECONDS):
                    self.session = frida.attach(pid)
                    self.script = self.session.create_script(AGENT)
                if not wait_battle_agent(self.script, lambda _message, _data: None,
                                         timeout=BATTLE_READY_SECONDS):
                    raise RuntimeError('游戏后台保护尚未就绪')
                if not self.process.is_running() or self.session.is_detached is True:
                    raise RuntimeError('游戏后台保护初始化期间战斗端已退出')
            except Exception as exc:
                if not self.close():
                    raise BattleGuardCleanupPending(f'{exc}；旧后台保护会话分离尚未确认') from exc
                raise

    def close(self) -> bool:
        with self._lifecycle_lock:
            self.script = None
            if self.session is not None:
                if self._retiring_session is None:
                    self._retiring_session = BattleSessionDetach(self.session, self.process)
                if not self._retiring_session.wait():
                    return False
                self._retiring_session = None
            self.process = self.session = None
            return True
