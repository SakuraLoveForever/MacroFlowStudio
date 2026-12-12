"""Own one fenced Rift launch and its private Unity process lifecycle."""

import os
import re
from threading import Event, RLock, Thread

import psutil

from .adventure_desktop import BackgroundDesktop
from .ssjj_private_battle import PrivateBattle
from .ssjj_private_desktop import is_private_desktop, owns_private_unity_windows
from .ssjj_rift_launch import AirLaunchCapture, exact_endpoints, installation, owned_launch_command, suppressed_for_room


_ROOM_ID = re.compile(r'[1-9][0-9]{0,18}\Z')


class RiftBackground:
    def __init__(self, lobby):
        self.installation = installation(lobby)
        self._capture = AirLaunchCapture(self.installation)
        self._lock = RLock()
        self._desktop = self._battle = self._worker = self._attempt = self._error = None
        self._prepared = self._closed = self._armed = self._suppressed = self._cancelled = False
        self._worker_failed = Event()

    def prepare(self):
        """Prove the desktop and prepare the AIR fence before joining a room."""
        with self._lock:
            if self._closed or self._desktop is not None:
                return False
            exact_endpoints(self.installation)
            self._desktop = BackgroundDesktop()
            self._prepared = is_private_desktop(self._desktop) and self._capture.prepare() is True
            return self._prepared

    def arm(self, room_id, character_id):
        """Arm immediately before the caller posts an exact, independently validated join."""
        if (type(room_id) not in (str, int) or not _ROOM_ID.fullmatch(str(room_id)) or int(room_id) >= 2**63
                or type(character_id) is not int or not 0 < character_id < 2**63):
            return False
        with self._lock:
            if (not self._prepared or self._closed or self._attempt is not None
                    or not is_private_desktop(self._desktop)):
                return False
            self._attempt = str(room_id), character_id  # A lost arm reply still owns the fence.
            try:
                self._armed = self._capture.arm() is True
                return self._armed
            finally:
                if not self._armed and self._capture.arm_may_be_active is False:
                    self._attempt = None

    @property
    def has_attempt(self):
        with self._lock:
            return self._attempt is not None

    def start(self, room_id, character_id, *, before_start=None):
        """Consume one exact launch after the caller proves the owned native start receipt."""
        if type(room_id) not in (str, int) or type(character_id) is not int:
            return False
        with self._lock:
            if (not self._armed or self._cancelled or self._error or self._battle is not None
                    or self._attempt != (str(room_id), character_id)
                    or before_start is not None and not before_start()):
                return False
            try:
                body = self._capture.take()
            except Exception:
                self._error = 'Exact AIR launch capture was interrupted'
                return False
            if body is None:
                return False
            try:
                command = owned_launch_command(body, installation=self.installation, room_id=room_id,
                                               character_id=character_id)
            except ValueError:
                self._suppressed = suppressed_for_room(body, room_id=room_id, character_id=character_id)
                self._error = 'Native Rift launch did not match the approved boot fields'
                return False
            self._suppressed = True
            if not is_private_desktop(self._desktop):
                self._error = 'The Rift desktop is no longer private'
                return False
            try:
                environment = {**os.environ, **self._capture.launch_environment()}
                if before_start is not None and not before_start():
                    return False
                battle = self._battle = PrivateBattle(self._desktop, self.installation.launcher_path, command.unity_path)
                battle.start(command.argv, command.boot_token, env=environment)
            except Exception:
                self._error = 'Owned private Rift launch could not be started'
                return False
            try:
                self._worker = Thread(target=self._protect_child, args=(battle,), name='MacroFlowRiftStartup', daemon=True)
                self._worker.start()
            except Exception:
                battle.cancel_pending()
                self._error = 'Private Unity startup worker could not be started'
                return False
            return True

    def _protect_child(self, battle):
        try:
            battle.protect_child(timeout=40)
        except Exception:
            self._worker_failed.set()

    @property
    def desktop(self):
        """Borrow the private desktop for exact target verification."""
        with self._lock:
            return self._desktop

    @property
    def guarded_process(self):
        with self._lock:
            if (self._battle is None or self._error or self._worker_failed.is_set()
                    or not self.installation.air.current()):
                return None
            process = self._battle.guarded_process
            return process if process is not None and owns_private_unity_windows(process, self._desktop) else None

    def _chain_exited(self):
        return ((self._worker is None or not self._worker.is_alive())
                and (self._battle is None or self._battle.physically_exited))

    @property
    def suppressed_without_child(self):
        """Provide leave-only evidence of exact suppression and absence of our private child chain."""
        with self._lock:
            return self._suppressed and self._chain_exited()

    def confirm_suppressed_without_child(self, room_id, character_id):
        """Verify the held AIR launch so a stopped visit can leave without starting Unity."""
        with self._lock:
            if self._attempt != (str(room_id), character_id) or not self._armed or not self._chain_exited():
                return False
            if not self._suppressed:
                self._suppressed = suppressed_for_room(self._capture.take(), room_id=room_id,
                                                       character_id=character_id)
            return self._suppressed

    def status(self):
        with self._lock:
            capture = self._capture.status()
            guarded = self.guarded_process is not None
            battle = self._battle.status() if self._battle is not None else {}
            error = self._error or battle.get('error')
            if self._worker_failed.is_set() and not error:
                error = 'Private Unity startup could not be protected'
            if self._closed:
                state = 'closed'
            elif capture['state'] == 'lost' or capture.get('transport_error'):
                state, error = 'lost', 'Exact AIR launch fence changed'
            elif self._battle is not None and self._chain_exited():
                state = 'exited'
            elif battle.get('state') == 'returning':
                state = 'returning'
            elif guarded and not error:
                state = 'guarded'
            elif error or self._cancelled:
                state = 'unresolved'
            elif battle.get('state') == 'guarded':
                state = 'awaiting_private_window'
            elif self._battle is not None:
                state = 'launching'
            elif self._armed:
                state = 'captured' if capture.get('captured') else 'armed'
            elif self._attempt is not None:
                state = 'unresolved'
            else:
                state = 'prepared' if self._prepared else 'idle'
            return {'state': state, 'error': error, 'launcher_pid': battle.get('launcher_pid'),
                    'unity_pid': battle.get('unity_pid'), 'captured': bool(capture.get('captured')),
                    'blocked_start_requests': capture.get('blocked', 0), 'cursor_hooks': battle.get('hook_count', 0)}

    def cancel_pending(self):
        with self._lock:
            if self._attempt is not None:
                self._cancelled = True
            if self._battle is not None:
                self._battle.cancel_pending()

    def reset(self, *, terminal):
        """Release a completed attempt only after server return or proven-unsent join."""
        with self._lock:
            if terminal is not True or self._closed or not self._chain_exited():
                return False
            if self._attempt is None:
                return True
            if self._battle is not None and not self._battle.close():
                return False
            if not self._capture.reset(terminal=True):
                return False
            self._battle = self._worker = self._attempt = self._error = None
            self._armed = self._suppressed = self._cancelled = False
            self._worker_failed.clear()
            return True

    def can_exit_host(self, *, pending_visit, bound_process):
        """Check physical shutdown safety without waiting on native cleanup or releasing the fence."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            if self._desktop is None or self._desktop.visible:
                return False
            if pending_visit:
                return self._chain_exited() and (bound_process is None or not bound_process.is_running())
            if self._prepared or self._attempt is not None or self._battle is not None or self._worker is not None:
                return False
            for identity in (self.installation.air, self.installation.micro):
                try:
                    if not identity.process.is_running():  # psutil also checks PID reuse.
                        return True
                except (OSError, psutil.Error):
                    continue
            return False
        except Exception:
            return False  # A failed probe cannot establish that no private child remains.
        finally:
            self._lock.release()

    def close(self):
        with self._lock:
            if self._closed:
                return True
            if self._desktop is not None and self._desktop.visible:
                return False  # BackgroundDesktop.close would switch away from a shown desktop.
            try:
                if self._attempt is not None and self.installation.air.process.is_running():
                    return False
            except psutil.Error:
                return False
            if not self._chain_exited() or self._battle is not None and not self._battle.close():
                return False
            if not self._capture.close():
                return False
            if self._desktop is not None:
                self._desktop.close()
                self._desktop = None
            self._battle = self._worker = self._attempt = None
            self._suppressed = False
            self._closed = True
            return True
