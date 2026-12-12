"""Daily power strengthening and explicitly started core upgrades."""
from contextlib import contextmanager
from datetime import datetime, time, timedelta
import os
from pathlib import Path
from threading import Event, Lock, Thread

from psutil import Error as ProcessError, NoSuchProcess, Process
from pywintypes import error as WindowsError

from macroflow.execution.core_upgrade import CORE_TYPES, CoreUpgradeClient, _UpgradeRefused
from macroflow.execution.workshop_power import PowerRefused, PowerUncertain, WorkshopPowerClient
from macroflow.services.background_diagnostics import report_background_failure

POWER_LOBBY_INTERVAL = 2


def _lobby_exited(identity):
    if identity is None:
        return False
    pid, created_at = identity
    try:
        current_created_at = Process(pid).create_time()
    except NoSuchProcess:
        return True
    except (ProcessError, OSError):
        return False
    return current_created_at is not None and current_created_at != created_at


@contextmanager
def _power_mutex():
    import win32event

    mutex = win32event.CreateMutex(None, False, r'Local\MacroFlowWorkshopPower')
    acquired = False
    try:
        outcome = win32event.WaitForSingleObject(mutex, 0)
        if outcome not in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED, win32event.WAIT_TIMEOUT):
            raise OSError(f'等待超能强化锁失败（{outcome}）')
        acquired = outcome != win32event.WAIT_TIMEOUT
        yield acquired
    finally:
        try:
            if acquired:
                win32event.ReleaseMutex(mutex)
        finally:
            mutex.Close()


class WorkshopService:
    def __init__(self, warehouse, *, on_power_status=None):
        self.warehouse = warehouse
        self._on_power_status = on_power_status
        self._lock = Lock()
        self._client = None
        self._worker = None
        self._core_type = 1
        self._status = ''
        self._stopping = False
        self._closed = False
        self._power_stop = Event()
        self._shutdown = Event()
        self._power_worker = None
        self._power_client = None
        self._power_status = '等待冒险大厅', False
        self._power_fenced = False

    def snapshot(self):
        with self._lock:
            return {
                'core_type': self._core_type,
                'status': self._status,
                'busy': self._client is not None,
                'stopping': self._stopping,
                'closed': self._closed,
            }

    def start_core(self, core_type):
        if type(core_type) is not int or core_type not in CORE_TYPES:
            raise ValueError('核心类型无效')
        with self._lock:
            if self._closed:
                raise RuntimeError('改造工坊已关闭')
            if self._client is not None:
                raise RuntimeError('核心升级正在执行或收尾')
            self._core_type = core_type
            client = CoreUpgradeClient(self.warehouse)
            try:
                login = client.login_context()
                self._client = client
                self._status = '升级中 · 等待本次升级确认'
                self._worker = Thread(
                    target=self._run_core, args=(client, core_type, login),
                    name='MacroFlowWorkshopCore', daemon=True,
                )
                self._worker.start()
            except Exception as exc:
                self._client = None
                self._worker = None
                self._status = str(exc)
                raise

    def _run_core(self, client, core_type, login):
        confirmed = 0

        def progress(_result):
            nonlocal confirmed
            confirmed += 1
            with self._lock:
                if not self._stopping:
                    self._status = f'升级中 · 已确认 {confirmed} 次'

        try:
            client.run(core_type, expected_login=login, progress=progress)
            status = '升级结束' if confirmed else '当前没有符合条件的升级'
        except Exception as exc:
            status = str(exc) or '核心升级失败'
            if not isinstance(exc, _UpgradeRefused):
                report_background_failure('workshop', exc)
        with self._lock:
            self._status = f'{status} · 已确认 {confirmed} 次' if confirmed else status
            self._client = None
            self._worker = None
            self._stopping = False

    def _stop_core(self):
        if self._client is not None:
            self._stopping = True
            self._status = '停止中 · 等待当前请求收尾'
            self._client.stop()

    def stop_core(self):
        with self._lock:
            self._stop_core()

    def start_power(self):
        """Schedule the daily check independently of any plugin window."""
        with self._lock:
            if self._closed:
                raise RuntimeError('改造工坊已关闭')
            if self._power_worker is None and not self._power_stop.is_set():
                worker = Thread(target=self._run_power, name='MacroFlowWorkshopPower', daemon=True)
                worker.start()
                self._power_worker = worker

    def power_snapshot(self):
        with self._lock:
            return self._power_status

    def _run_power(self):
        try:
            with _power_mutex() as acquired:
                if not acquired:
                    self._set_power_status('其他窗口已接管超能强化，重新打开本程序后可重新接管', False)
                    return
                self._power_loop()
        except (ImportError, OSError, RuntimeError, WindowsError) as exc:
            self._set_power_status(f'超能强化后台启动失败（{exc}）', False)

    def _power_loop(self):
        path = Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'MacroFlowStudio' / 'workshop-power-day.txt'
        try:
            last_check = path.read_text('ascii')
        except FileNotFoundError:
            last_check = ''
        if last_check == datetime.now().date().isoformat():
            self._set_power_status('今日已检查', False)

        pending = None
        retired = None
        try:
            while not self._power_stop.is_set():
                now = datetime.now()
                today = now.date().isoformat()
                if last_check == today:
                    midnight = datetime.combine(now.date() + timedelta(days=1), time.min)
                    self._power_stop.wait(midnight.timestamp() - now.timestamp())
                    continue
                if retired is not None:
                    if not self._wait_for_lobby_exit(retired, detached=detached):
                        break
                    retired = None
                    if pending is None:
                        with self._lock:
                            self._power_fenced = False
                    continue
                if self.warehouse.bridge.session is None:
                    if not self._power_fenced:
                        self._set_power_status('等待冒险大厅', False)
                    self._power_stop.wait(POWER_LOBBY_INTERVAL)
                    continue

                with self._lock:
                    if self._power_stop.is_set():
                        break
                    # Record the attempt before opening a connection, including across restarts.
                    path.parent.mkdir(parents=True, exist_ok=True)
                    temporary = path.with_suffix('.tmp')
                    temporary.write_text(today, 'ascii')
                    temporary.replace(path)
                    last_check = today
                    client = self._power_client = WorkshopPowerClient()

                self._set_power_status('正在检查超能强化', True)
                try:
                    if pending is not None:
                        client.reconcile(pending)
                        pending = None
                        with self._lock:
                            self._power_fenced = False
                    after = client.run_one().after
                    self._set_power_status(f'今日已确认 {after.stage} 阶 {after.level} 级', False)
                except PowerUncertain as exc:
                    self._fence_power(str(exc))
                    if pending is not None or exc.pending is None:
                        break
                    pending = exc.pending
                    retired = client
                except PowerRefused as exc:
                    self._fence_power(str(exc))
                    retired = client
                except (OSError, ProcessError, RuntimeError, ValueError) as exc:
                    self._set_power_status(str(exc) or '超能强化检查失败', False)
                finally:
                    detached = self._retire_power_client(client)
                    if not detached:
                        retired = client
        finally:
            # F12 stops requests; it does not clear a result or detach fence.
            if self._power_fenced:
                self._shutdown.wait()

    def _wait_for_lobby_exit(self, client, *, detached):
        identity = client.process_identity
        if identity is None:
            return False
        while not self._power_stop.is_set():
            if _lobby_exited(identity) and (detached or self._retire_power_client(client)):
                self._set_power_status('旧游戏大厅已退出，等待新大厅登录后恢复超能强化', False)
                return True
            self._power_stop.wait(POWER_LOBBY_INTERVAL)
        return False

    def _retire_power_client(self, client):
        try:
            client.close()
            return True
        except Exception as exc:
            # Native Frida detach errors need not derive from OSError or RuntimeError.
            with self._lock:
                text = self._power_status[0]
            failure = f'关闭大厅连接失败（{exc}）'
            self._fence_power(text if text.endswith(failure) else f'{text}；{failure}')
            return False
        finally:
            with self._lock:
                self._power_client = None

    def _fence_power(self, text):
        with self._lock:
            self._power_fenced = True
            changed = not self._closed and self._power_status != (text, False)
            if changed:
                self._power_status = text, False
        if changed:
            self._log_power_status(text)

    def _set_power_status(self, text, active):
        with self._lock:
            changed = not self._power_stop.is_set() and self._power_status != (text, active)
            if changed:
                self._power_status = text, active
        if changed and not active:
            self._log_power_status(text)

    def _log_power_status(self, text):
        if self._on_power_status is not None:
            try:
                self._on_power_status(text)
            except Exception:
                pass  # A diagnostic consumer cannot interrupt game state handling.

    def _signal_power_stop(self, status):
        self._power_stop.set()
        if self._closed or not self._power_fenced:
            self._power_status = status, False
        if self._power_client is not None:
            self._power_client.stop()

    def stop_power(self):
        with self._lock:
            if self._closed or self._power_stop.is_set():
                return
            status = 'F12 已停止超能强化，重启程序后恢复'
            self._signal_power_stop(status)
        self._log_power_status(status)

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._stop_core()
            self._signal_power_stop('已停止超能强化')
            self._shutdown.set()
