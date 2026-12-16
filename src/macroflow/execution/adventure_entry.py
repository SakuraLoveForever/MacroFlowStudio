"""Initialize the local adventure UI using the user's existing image modules."""
import ctypes
from concurrent.futures import Future
from contextlib import ExitStack
from ctypes import wintypes
from dataclasses import dataclass
from threading import Thread

from macroflow.core.image_match import find_template_in_image
from macroflow.core.modules import image_module_for_key
from macroflow.core.storage import load_module_objects, resolve_path

# 模块库里的模板和区域都取自 1920x1080 的录制屏（scripts/切换 的
# recorded_screen），回放时按当前参考屏宽度等比缩放模板。
REFERENCE_SCREEN_WIDTH = 1920
# 窗口右上角的关闭/最小化/重新选服按钮区不允许命中清理模块：资讯叉叉是通用
# 白色叉叉，和游戏窗口关闭按钮像素几乎一致，误点会把游戏关掉。尺寸按 1920
# 录制屏定义，随截到的画面宽度等比缩放。
WINDOW_CONTROL_WIDTH = 120
WINDOW_CONTROL_HEIGHT = 40


class BackgroundClickTimeout(RuntimeError):
    """A surface message timed out, possibly after its button press was delivered."""

    def __init__(self, phase):
        super().__init__(f'后台点击 {phase} 消息等待超时')
        self.phase = phase
        self.press_attempted = phase != 'move'


class BackgroundClickUnconfirmed(RuntimeError):
    """A press was attempted; callers may confirm its result but must not retry it as unsent."""

    def __init__(self, detail, *, phase='up'):
        super().__init__(detail)
        self.phase = phase
        self.press_attempted = True


@dataclass(frozen=True)
class BackgroundClickReceipt:
    """Truthy guard receipt for an attempted/partial click, never page-success evidence."""
    detail: str
    press_attempted: bool = True


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = (
        ('biSize', wintypes.DWORD),
        ('biWidth', wintypes.LONG),
        ('biHeight', wintypes.LONG),
        ('biPlanes', wintypes.WORD),
        ('biBitCount', wintypes.WORD),
        ('biCompression', wintypes.DWORD),
        ('biSizeImage', wintypes.DWORD),
        ('biXPelsPerMeter', wintypes.LONG),
        ('biYPelsPerMeter', wintypes.LONG),
        ('biClrUsed', wintypes.DWORD),
        ('biClrImportant', wintypes.DWORD),
    )


class _BitmapInfo(ctypes.Structure):
    _fields_ = (('bmiHeader', _BitmapInfoHeader), ('bmiColors', wintypes.DWORD * 1))


def module(name):
    # Plugins own their clicks; only independent recognition conditions apply here.
    matches = [(key, obj) for key, obj in load_module_objects().items()
               if obj.get('module_kind') == 'recognition' and obj.get('name') == name]
    if len(matches) != 1:
        raise ValueError(f'识别模块名称不存在或不唯一：{name}')
    key, obj = matches[0]
    if name == '资讯叉叉' and not obj.get('enabled', True):
        return None
    return image_module_for_key(key)


def _raw_match(template_path, image, threshold, origin):
    """按原始像素直接匹配（不做参考宽度归一化），供模板本来就是当前尺寸时兜底。"""
    import cv2
    import numpy as np

    data = np.fromfile(str(template_path), dtype=np.uint8)
    template = cv2.imdecode(data, cv2.IMREAD_COLOR)
    if template is None or template.shape[0] > image.shape[0] or template.shape[1] > image.shape[1]:
        return None
    result = cv2.matchTemplate(image, template, cv2.TM_CCOEFF_NORMED)
    _, score, _, point = cv2.minMaxLoc(result)
    if score < float(threshold):
        return None
    x = int(origin[0]) + point[0]
    y = int(origin[1]) + point[1]
    height, width = template.shape[:2]
    return {"x": x, "y": y, "width": width, "height": height,
            "center_x": x + width // 2, "center_y": y + height // 2, "score": float(score)}


def background_frame(hwnd, width, height, *, copy_client_dc=False):
    """Request client painting with a bounded wait; unsupported surfaces return None."""
    import numpy as np
    import pywintypes
    import win32gui

    gdi = ctypes.windll.gdi32
    create_dib = gdi.CreateDIBSection
    create_dib.argtypes = (wintypes.HDC, ctypes.POINTER(_BitmapInfo), wintypes.UINT,
                           ctypes.POINTER(ctypes.c_void_p), wintypes.HANDLE, wintypes.DWORD)
    create_dib.restype = wintypes.HBITMAP

    # Top-down 32-bit BI_RGB has a known BGRX layout and width * 4 row stride.
    info = _BitmapInfo(_BitmapInfoHeader(ctypes.sizeof(_BitmapInfoHeader), width, -height, 1, 32))
    bits = ctypes.c_void_p()
    with ExitStack() as cleanup:
        handle = win32gui.GetDC(hwnd)
        if not handle:
            raise ctypes.WinError(descr='GetDC failed')
        cleanup.callback(win32gui.ReleaseDC, hwnd, handle)
        bitmap = create_dib(handle, ctypes.byref(info), 0, ctypes.byref(bits), None, 0)
        if not bitmap:
            raise ctypes.WinError(descr='CreateDIBSection failed')
        cleanup.callback(win32gui.DeleteObject, bitmap)
        if not bits:
            raise OSError('CreateDIBSection returned no pixel buffer')
        memory = win32gui.CreateCompatibleDC(handle)
        if not memory:
            raise ctypes.WinError(descr='CreateCompatibleDC failed')
        cleanup.callback(win32gui.DeleteDC, memory)
        previous = win32gui.SelectObject(memory, bitmap)
        if not previous:
            raise ctypes.WinError(descr='SelectObject failed')
        cleanup.callback(win32gui.SelectObject, memory, previous)
        buffer = (ctypes.c_ubyte * (height * width * 4)).from_address(bits.value)
        pixels = np.frombuffer(buffer, dtype=np.uint8).reshape(height, width, 4)

        def read_image():
            gdi.GdiFlush()
            image = pixels[:, :, :3].copy()
            return image if image.std() > 2 else None

        # Some embedded AIR/native hosts implement WM_PRINTCLIENT but ignore
        # WM_PRINT. Both requests are bounded and never activate the window.
        for message in (0x0317, 0x0318):
            win32gui.PatBlt(memory, 0, 0, width, height, 0x00000042)  # BLACKNESS
            gdi.GdiFlush()  # Finish clearing before the target paints into this DC.
            try:
                win32gui.SendMessageTimeout(hwnd, message, memory, 0x1C, 0x22, 400)
            except pywintypes.error:
                continue
            image = read_image()
            if image is not None:
                return image
        if copy_client_dc:
            # On an inactive private desktop the target's client DC can retain
            # pixels even when it ignores both print messages.
            win32gui.PatBlt(memory, 0, 0, width, height, 0x00000042)
            gdi.GdiFlush()
            try:
                win32gui.BitBlt(memory, 0, 0, width, height, handle, 0, 0, 0x00CC0020)
            except pywintypes.error:
                pass
            else:
                image = read_image()
                if image is not None:
                    return image
        # AIR may ignore both WM_PRINT messages while still implementing the
        # native PrintWindow path. It renders into the same offscreen bitmap;
        # the call does not activate or move the target window.
        try:
            print_window = ctypes.windll.user32.PrintWindow
            print_window.argtypes = (wintypes.HWND, wintypes.HDC, wintypes.UINT)
            print_window.restype = wintypes.BOOL
            if print_window(hwnd, memory, 3):
                return read_image()
        except (OSError, ctypes.ArgumentError):
            pass
        return None


def _private_background_frame(name, hwnd, width, height):
    import pywintypes
    import win32api
    import win32con
    import win32service

    from .adventure_desktop import set_thread_desktop
    from .background_policy import NoFocusError

    try:
        with ExitStack() as cleanup:
            desktop = win32service.OpenDesktop(name, 0, False, win32con.GENERIC_ALL)
            cleanup.callback(desktop.CloseDesktop)
            original = win32service.GetThreadDesktop(win32api.GetCurrentThreadId())
            cleanup.callback(original.Detach)
            if not set_thread_desktop(desktop):
                raise NoFocusError('私有大厅取帧线程绑定桌面失败，已停止当前步骤。')

            def restore():
                if not set_thread_desktop(original):
                    raise NoFocusError('私有大厅取帧线程恢复桌面失败，已停止当前步骤。')

            cleanup.callback(restore)
            return background_frame(hwnd, width, height, copy_client_dc=True)
    except (OSError, pywintypes.error) as exc:
        raise NoFocusError(f'私有大厅后台取帧失败，已停止当前步骤：{exc}') from exc


class AdventureEntry:
    def __init__(self, *, template_reference_width=REFERENCE_SCREEN_WIDTH, capture_timeout=None,
                 capture_surface=None, capture_desktop=None):
        self.template_reference_width = template_reference_width
        self.capture_timeout = capture_timeout
        self.capture_desktop = capture_desktop
        self.foreground_mode = False
        self.capture_surface = capture_surface or self._capture_surface
        self._paint_thread = None
        self._paint_future = None
        self._paint_request = None
        self.ready = self.chat_done = False
        self.adventure_click_sent = False
        self.last_probe = -1000.0
        self.status = '准备进入游戏冒险板块'

    @staticmethod
    def _check(stopped):
        if stopped.is_set():
            raise InterruptedError('已取消冒险入口操作')

    def _paint(self, hwnd, width, height, *, capture_group=None):
        if self.capture_timeout is None and self.capture_desktop is None:
            return background_frame(hwnd, width, height)
        if self._paint_thread is not None and self._paint_thread.is_alive():
            return None
        request = (self.capture_desktop, hwnd, width, height, capture_group)
        if self._paint_future is not None:
            if self._paint_request == request:
                result, self._paint_future = self._paint_future, None
                return result.result()
            if (capture_group is not None and self._paint_request[0] == self.capture_desktop
                    and self._paint_request[-1] == capture_group):
                # Preserve a completed wrapper read until its turn in this
                # capture group, even though the child is considered first.
                return None
            self._paint_future = None
        result = Future()
        self._paint_future, self._paint_request = result, request
        desktop = self.capture_desktop

        def paint():
            try:
                if desktop is None:
                    image = background_frame(hwnd, width, height)
                else:
                    image = _private_background_frame(desktop, hwnd, width, height)
                result.set_result(image)
            except Exception as exc:
                result.set_exception(exc)

        # PrintWindow can block on the target. Keep one offscreen read in flight
        # and let the watchdog continue if the frame missed its deadline.
        self._paint_thread = Thread(target=paint, name='MacroFlowAdventureFrame', daemon=True)
        self._paint_thread.start()
        self._paint_thread.join(self.capture_timeout)
        if result.done():
            self._paint_future = None
            return result.result()
        return None

    def find_surface(self, recovery):
        from macroflow.input.wininput import user32, get_window_info
        from .adventure_recovery import _windows_for

        if recovery.lobby is None:
            self.status = '等待游戏大厅窗口载入，暂不进房'
            return None
        candidates = [get_window_info(hwnd) for hwnd in
                      _windows_for({recovery.lobby.pid}, recovery.desktop)]
        # AIR also owns a larger hidden "Messaging" helper window. It does not
        # render the lobby and must never be selected as the capture/input target.
        candidates = [w for w in candidates if w
                      and w.class_name == 'ApolloRuntimeContentWindow'
                      and user32.IsWindowVisible(w.hwnd)
                      and w.client_size[0] >= 640 and w.client_size[1] >= 400]
        if not candidates:
            self.status = '等待 AIR 内容窗口载入，暂不操作'
            return None
        self.last_window_sizes = [tuple(w.client_size) for w in candidates]
        return max(candidates, key=lambda w: w.window_rect[2] * w.window_rect[3])

    def _capture(self, recovery, stopped):
        surface = self.find_surface(recovery)
        if surface is None:
            return None
        self._check(stopped)
        return self.capture_surface(surface)

    def _capture_surface(self, surface):
        from macroflow.input.wininput import user32, get_window_info

        hwnd, rect = surface.hwnd, surface.window_rect
        root = int(user32.GetAncestor(hwnd, 2) or hwnd)
        host = get_window_info(root) if root != hwnd else None
        capture_group = (hwnd, rect, surface.client_size, root,
                         (host.window_rect, host.client_size) if host is not None else None)
        image = self._paint(hwnd, *surface.client_size, capture_group=capture_group)
        if image is None:
            # The native wrapper can own painting for embedded AIR. Crop
            # only the known AIR client area from that wrapper's rendering.
            if host is not None:
                import win32gui
                host_image = self._paint(root, *host.client_size, capture_group=capture_group)
                if host_image is not None:
                    sx, sy = win32gui.ClientToScreen(hwnd, (0, 0))
                    rx, ry = win32gui.ClientToScreen(root, (0, 0))
                    x, y = sx - rx, sy - ry
                    width, height = surface.client_size
                    if (0 <= x and 0 <= y and x + width <= host_image.shape[1]
                            and y + height <= host_image.shape[0]):
                        crop = host_image[y:y + height, x:x + width].copy()
                        if crop.std() > 2:
                            image = crop
        if image is not None:
            import win32gui
            offset_x = offset_y = 0
            trimmed = self._trim_painted_area(image)
            if trimmed is not None:
                image, offset_x, offset_y = trimmed
            origin = win32gui.ClientToScreen(hwnd, (0, 0))
            origin = (origin[0] + offset_x, origin[1] + offset_y)
            return image, origin, hwnd, rect
        self.status = (f'等待后台内容帧（{surface.class_name}，'
                       f'{surface.client_size[0]}×{surface.client_size[1]}），不会切前台')
        return None

    @staticmethod
    def _trim_painted_area(image, threshold=8):
        """裁掉四周没被绘制的黑边。

        200% 缩放下 AIR 画布按逻辑尺寸（1024 宽）绘制，窗口客户区却是 2048，
        抓到的帧右边和下边都是黑的；模板按逻辑尺寸录制，不裁就会永远匹配不上。
        """
        import numpy as np

        if image is None or not hasattr(image, "size") or image.size == 0:
            return None
        mask = image.max(axis=2) > threshold
        rows = np.flatnonzero(mask.any(axis=1))
        cols = np.flatnonzero(mask.any(axis=0))
        if rows.size == 0 or cols.size == 0:
            return None
        top, bottom = int(rows[0]), int(rows[-1]) + 1
        left, right = int(cols[0]), int(cols[-1]) + 1
        if (left, top, right, bottom) == (0, 0, image.shape[1], image.shape[0]):
            return None
        if (right - left) < 320 or (bottom - top) < 200:
            return None   # 只裁出一个小角说明画面还没画全，别当成有效帧
        return image[top:bottom, left:right].copy(), left, top

    @staticmethod
    def _frame_scale(image, reference_width=REFERENCE_SCREEN_WIDTH):
        """模板缩放 = 当前游戏画面宽度 / 模块库录制屏宽度（1920）。

        大厅画面会按窗口宽度缩放，截到的画面越宽模板越大；不能拿显示器宽度算，
        窗口不是全屏时两者并不相等。
        """
        width = int(image.shape[1]) if image is not None and getattr(image, 'shape', None) else 0
        return width / reference_width if width > 0 else 1.0

    @staticmethod
    def _control_box(image_width):
        """窗口控制按钮区大小；按钮是游戏自己画在画面右上的，随画面宽度缩放。"""
        scale = image_width / REFERENCE_SCREEN_WIDTH if image_width else 1.0
        return (max(1, round(WINDOW_CONTROL_WIDTH * scale)),
                max(1, round(WINDOW_CONTROL_HEIGHT * scale)))

    @classmethod
    def _window_controls(cls, hit, origin, image_width):
        # A template can straddle the left edge of the native control area.
        # Checking only its center lets the common white news ``x`` through
        # when the match is a few pixels wider than the masked area.
        local_x = int(hit['center_x']) - int(origin[0])
        local_y = int(hit['center_y']) - int(origin[1])
        width, height = cls._control_box(image_width)
        hit_width = max(1, int(hit.get('width', 22)))
        hit_height = max(1, int(hit.get('height', 22)))
        left = int(hit.get('x', local_x - hit_width // 2)) - int(origin[0])
        top = int(hit.get('y', local_y - hit_height // 2)) - int(origin[1])
        right = left + hit_width
        bottom = top + hit_height
        return right >= image_width - width and bottom > 0 and top <= height

    @classmethod
    def _without_window_controls(cls, image):
        """遮住窗口右上角控制按钮区，再让清理模块做匹配。

        AIR 大厅把「最小化/最大化/关闭」画在画面右上角，资讯叉叉模板又是通用的
        白色叉叉；不遮住这一块时最佳匹配永远落在关闭按钮上（实测 0.997），
        会挡住真正的匹配结果。
        """
        height, width = image.shape[:2]
        box_width, box_height = cls._control_box(width)
        masked = image.copy()
        masked[:box_height, max(0, width - box_width):] = 0
        return masked

    def _match(self, name, frame):
        config = module(name)
        if config is None:
            return None
        image, origin, _, _ = frame
        # The embedded activity panel owns the AIR-stage top-right close
        # button. The mask protects only the native window controls when
        # looking for the independent news close button.
        if name != '精彩活动叉叉':
            image = self._without_window_controls(image)
        template = resolve_path(config['template'])
        threshold = config.get('threshold', .85)
        scaled = self._frame_scale(image, self.template_reference_width)
        # 匹配器会先把截图归一化到参考宽度，模板按录制尺度可能差 2 倍，
        # 因此把常用尺度都试一遍，命中即返回。
        seen = []
        for scale in (scaled, 1.0, 0.5, 2.0):
            if any(abs(scale - used) < 1e-6 for used in seen):
                continue
            seen.append(scale)
            hit = find_template_in_image(template, image, threshold, origin, scale=scale)
            if hit is not None:
                break
        if hit is None:
            hit = _raw_match(template, image, threshold, origin)
        if name == '精彩活动叉叉':
            return hit
        if hit is None:
            # 认不出时把画面尺寸带上，便于判断是不是窗口尺寸/缩放变了。
            self.status = (f'未识别到 {name}（画面 {image.shape[1]}×{image.shape[0]}，'
                           f'尺寸与模板录制时不一致时也会这样）')
        if hit is None or not self._window_controls(hit, origin, image.shape[1]):
            return hit
        return None

    def _click(self, name, hit, frame, stopped, *, wait_for_dispatch=False):
        from macroflow.input.wininput import get_window_info
        image, origin, hwnd, rect = frame
        current = get_window_info(hwnd)
        if current is None:
            self.status = '游戏内容窗口已失效，等待重新识别'
            return False
        if current.window_rect != rect:
            self.status = '游戏内容窗口位置或尺寸已变化，等待重新识别'
            return False
        x, y = int(hit['center_x']), int(hit['center_y'])
        if not (rect[0] <= x < rect[0] + rect[2] and rect[1] <= y < rect[1] + rect[3]):
            self.status = '识别坐标超出游戏内容窗口，等待重新识别'
            return False
        self._check(stopped)
        import win32gui
        local = win32gui.ScreenToClient(hwnd, (x, y))
        if self.foreground_mode:
            from .foreground_fallback import foreground_click_surface
            return foreground_click_surface(hwnd, local, stopped, hold_ms=50)
        return self._click_client(hwnd, local, stopped, wait_for_dispatch=wait_for_dispatch)

    def click_surface(self, surface, local, stopped, *, valid_source=None, valid_release=None,
                       expected_identity=None, hold_ms=50):
        from macroflow.input.wininput import get_window_info

        current = get_window_info(surface.hwnd)
        if current is None:
            self.status = '游戏内容窗口已失效，等待重新查找'
            return False
        if current.client_size != surface.client_size or current.process_path != surface.process_path:
            self.status = '游戏内容窗口尺寸或进程已变化，等待重新查找'
            return False
        return self._click_client(surface.hwnd, local, stopped, wait_for_dispatch=True,
                                  timeout_surface=surface, valid_source=valid_source,
                                  valid_release=valid_release, expected_identity=expected_identity,
                                  hold_ms=hold_ms)

    def _click_client(self, hwnd, local, stopped, *, wait_for_dispatch=False, timeout_surface=None,
                      valid_source=None, valid_release=None, expected_identity=None, hold_ms=50):
        """False means no press; True means dispatch complete, not UI success; uncertainty raises."""
        import pywintypes
        import win32gui
        from macroflow.input.game_window_focus import window_identity

        self._check(stopped)
        hold_seconds = max(0, int(hold_ms)) / 1000
        identity = window_identity(hwnd) if expected_identity is None else expected_identity
        if identity is None:
            self.status = '游戏内容窗口身份已失效，未发送输入'
            return False

        def owned(*, release=False):
            if valid_release is not None and not valid_release():
                return False
            if not release and timeout_surface is not None:
                from macroflow.input.wininput import get_window_info
                current = get_window_info(hwnd)
                if (current is None or current.client_size != timeout_surface.client_size
                        or current.process_path != timeout_surface.process_path
                        or current.window_rect != timeout_surface.window_rect):
                    return False
            if window_identity(hwnd) != identity:
                return False
            # Keep the final source check pure: native queries above can yield
            # while a worker replaces its lobby/desktop ownership.
            return release or valid_source is None or valid_source()

        position = (local[1] & 0xffff) << 16 | (local[0] & 0xffff)
        pressed = False
        phase = 'move'
        def deliver(message, keys):
            nonlocal pressed, phase
            valid = owned(release=message == 0x0202)
            if message != 0x0202:
                self._check(stopped)  # Ownership/native queries may have blocked across F12.
            if not valid:
                self.status = '游戏内容窗口归属已变化，未向替代窗口发送输入'
                return False
            phase = {0x0200: 'move', 0x0201: 'down', 0x0202: 'up'}[message]
            if message == 0x0201:
                pressed = True  # Adjacent to the actual dispatch, after every validation/cancel check.
            if wait_for_dispatch:
                # SMTO_ABORTIFHUNG | SMTO_ERRORONEXIT; a real LRESULT may be zero.
                try:
                    win32gui.SendMessageTimeout(hwnd, message, keys, position, 0x22, 400)
                except pywintypes.error as exc:
                    if timeout_surface is None or exc.winerror != 1460:
                        raise
                    phase = {0x0200: 'move', 0x0201: 'down', 0x0202: 'up'}[message]
                    raise BackgroundClickTimeout(phase) from exc
            else:
                win32gui.PostMessage(hwnd, message, keys, position)
            return True

        if not deliver(0x0200, 0):
            return False
        self._check(stopped)
        pending = None
        released = False
        try:
            if not deliver(0x0201, 1):
                return False
            stopped.wait(hold_seconds)
        except BackgroundClickTimeout as exc:
            pending = exc
        except (OSError, pywintypes.error, RuntimeError) as exc:
            if not pressed:
                self._check(stopped)
                raise
            code = getattr(exc, 'winerror', getattr(exc, 'errno', None))
            pending = BackgroundClickUnconfirmed(
                f'后台点击 {phase} 按下已尝试，结果未确认（{type(exc).__name__}，错误码 {code}）', phase=phase)
            pending.__cause__ = exc
        finally:
            if pressed:
                try:
                    released = deliver(0x0202, 0)
                except BackgroundClickTimeout as exc:
                    from macroflow.input.wininput import get_window_info

                    pending = pending or exc
                    try:
                        current = get_window_info(hwnd)
                        if (owned(release=True) and current is not None and current.client_size == timeout_surface.client_size
                                and current.process_path == timeout_surface.process_path
                                and current.class_name == timeout_surface.class_name):
                            win32gui.PostMessage(hwnd, 0x0202, 0, position)
                    except (OSError, pywintypes.error, RuntimeError) as release_error:
                        pending.add_note(f'后台松开排队失败：{release_error}')
                except (OSError, pywintypes.error, RuntimeError) as release_error:
                    if pending is None:
                        code = getattr(release_error, 'winerror', getattr(release_error, 'errno', None))
                        pending = BackgroundClickUnconfirmed(
                            f'后台按下已尝试，松开结果未确认（{type(release_error).__name__}，错误码 {code}）；未重复点击', phase='up')
                        pending.__cause__ = release_error
                    else:
                        pending.add_note(f'后台松开响应失败：{release_error}')
        self._check(stopped)
        if pending is not None:
            raise pending
        if not released:
            raise BackgroundClickUnconfirmed('后台按下已尝试，原窗口身份变化，未向替代窗口松开；结果未确认')
        return True

    def step(self, recovery, stopped, now):
        self._check(stopped)
        if self.ready:
            return True
        if now - self.last_probe < 1.5:
            return False
        self.last_probe = now
        frame = self._capture(recovery, stopped)
        self._check(stopped)
        if frame is None:
            return False
        for name in ('主线关卡', '资讯叉叉', '精彩活动叉叉', '聊天', '板块_冒险模式'):
            if name == '聊天' and self.chat_done:
                continue
            hit = self._match(name, frame)
            if hit is None:
                continue
            if name == '主线关卡':
                self.ready = True
                self.status = '已确认本地冒险首页，继续后台同步房间'
                return True
            if name == '板块_冒险模式' and self.adventure_click_sent:
                self.status = '冒险入口点击已尝试，持续确认首页；未重复点击'
                return False
            try:
                sent = self._click(name, hit, frame, stopped)
            except (BackgroundClickTimeout, BackgroundClickUnconfirmed) as exc:
                if not exc.press_attempted or name not in ('板块_冒险模式', '聊天'):
                    raise
                self.adventure_click_sent |= name == '板块_冒险模式'
                self.chat_done |= name == '聊天'
                self.status = f'{name}后台点击结果未确认，持续识别；未重复点击。{exc}'
                return False
            if sent:
                self.chat_done |= name == '聊天'
                self.adventure_click_sent |= name == '板块_冒险模式'
                self.status = f'已点击{name}，等待页面确认；不会提前进房'
            return False
        self.status = '等待大厅、登录资讯、活动弹窗或冒险入口载入，暂不进房'
        return False


class AdventureModeEntry:
    """Open the local adventure mode once and confirm two valid home frames."""

    def __init__(self, entry):
        self.entry = entry
        self.home_frames = 0
        self.entrance_seen = False
        self.click_sent = False
        self.last_status = None

    def _report(self, status, progress):
        if status != self.last_status:
            self.last_status = status
            progress(status)

    def step(self, recovery, stopped, *, allowed, click, progress):
        if self.home_frames >= 2:
            return True
        frame = self.entry._capture(recovery, stopped)
        return self.observe(frame, stopped, allowed=allowed, click=click, progress=progress)

    def observe(self, frame, stopped, *, allowed, click, progress):
        if not allowed():
            return False
        if frame is None:
            self.home_frames = 0
            self._report(self.entry.status, progress)
            return False
        home = self.entry._match('主线关卡', frame)
        if not allowed():
            return False
        if home is not None:
            if self.home_frames < 2:
                self.home_frames += 1
            if self.home_frames == 2:
                self._report('连续两帧识别到冒险首页，后台操作完成', progress)
                return True
            return False
        self.home_frames = 0
        if not self.click_sent:
            hit = self.entry._match('板块_冒险模式', frame)
            if hit is not None and allowed():
                self.entrance_seen = True
                # An interrupted or uncertain post cannot justify a second click.
                self.click_sent = True
                try:
                    self.click_sent = bool(click('板块_冒险模式', hit, frame, stopped))
                except (BackgroundClickTimeout, BackgroundClickUnconfirmed) as exc:
                    if not exc.press_attempted:
                        self.click_sent = False
                        raise
                    self.click_sent = True
                    self._report(f'冒险入口按下已尝试，结果未确认；持续确认首页，未重复点击。{exc}', progress)
                    return False
                if self.click_sent:
                    progress('已发送一次冒险模式入口后台点击，等待冒险首页确认')
                elif allowed():
                    self._report(f'冒险模式后台点击暂未发送：{self.entry.status}', progress)
        return False
