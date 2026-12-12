"""Call trusted Windows DLL plugins in a child process.

Macro ABI v1 uses a same-bitness DLL and undecorated cdecl exports::

    uint32_t macro_plugin_abi_version(void);  /* returns 1 */
    int32_t macro_plugin_invoke(const void *request, uint32_t request_size,
                                void *reply, uint32_t reply_capacity,
                                uint32_t *reply_size);

Buffers contain UTF-8 JSON without a terminating NUL. The caller owns both
buffers and the DLL may use them only during the call. Return zero and set
``reply_size`` to the bytes written on success, or return a nonzero application
status. Each request and successful reply is limited to 1 MiB. Calls are serial
and the DLL stays loaded for one context. The child isolates process failures
from the caller but runs with the caller's Windows permissions.
"""

from __future__ import annotations

from collections.abc import Sequence
import ctypes
import json
import math
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading


_MAX_JSON_BYTES = 1024 * 1024
_MAX_FRAME_BYTES = _MAX_JSON_BYTES + 1024
_LENGTH = struct.Struct("<I")
_DLL_SEARCH_FLAGS = 0x00000100 | 0x00001000  # DLL_LOAD_DIR | DEFAULT_DIRS
_ZEUS_ENCODING = "gbk"


class NativePluginError(RuntimeError):
    """The DLL could not be loaded or called through the worker."""


class NativePluginCallError(NativePluginError):
    """The DLL returned an application failure status."""

    def __init__(self, status: int):
        self.status = status
        super().__init__(f"原生插件调用返回状态 {status}。")


def _json_bytes(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")


def _reject_constant(value):
    raise ValueError(f"非法 JSON 常量 {value}")


def _read_frame(stream) -> bytes | None:
    header = stream.read(_LENGTH.size)
    if not header:
        return None
    if len(header) != _LENGTH.size:
        raise ValueError("消息头不完整。")
    size, = _LENGTH.unpack(header)
    if not 0 < size <= _MAX_FRAME_BYTES:
        raise ValueError("消息长度越界。")
    payload = stream.read(size)
    if len(payload) != size:
        raise ValueError("消息体不完整。")
    return payload


def _write_frame(stream, payload: bytes):
    stream.write(_LENGTH.pack(len(payload)) + payload)
    stream.flush()


def _check_timeout(timeout: float):
    if not math.isfinite(timeout) or timeout <= 0:
        raise ValueError("timeout 必须是大于零的有限秒数。")


class _PluginProcess:
    def __init__(self, path: str | Path, *, python: str, worker_mode: str, timeout: float):
        _check_timeout(timeout)
        self._path = Path(path).resolve()
        self._python = python
        self._worker_mode = worker_mode
        self._timeout = timeout
        self._lock = threading.Lock()
        self._process: subprocess.Popen | None = None

    def __enter__(self):
        if os.name != "nt":
            raise NativePluginError("原生 DLL 插件需要 Windows。")
        if getattr(sys, "frozen", False):
            raise NativePluginError("原生插件宿主需要从 脚本源码启动 MacroFlow。")
        with self._lock:
            if self._process is not None:
                raise NativePluginError("原生插件宿主已启动。")
            self._process = subprocess.Popen(
                [self._python, "-I", "-u", str(Path(__file__).resolve()), self._worker_mode, str(self._path)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            try:
                if self._exchange(None, self._timeout) != (b"V", 1):
                    raise NativePluginError("原生插件宿主握手不匹配。")
            except BaseException:
                self._close(force=True)
                raise
        return self

    def __exit__(self, *_):
        self.close()

    def close(self):
        with self._lock:
            self._close(force=False)

    def _close(self, *, force: bool):
        process = self._process
        if process is None:
            return
        self._process = None
        try:
            if force:
                process.kill()
            else:
                process.stdin.close()
            process.wait(timeout=self._timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        finally:
            process.stdin.close()
            process.stdout.close()

    def _exchange(self, request: bytes | None, timeout: float) -> tuple[bytes, object]:
        process = self._process
        if process is None:
            raise NativePluginError("原生插件宿主已关闭。")
        responses = queue.Queue(maxsize=1)

        def transfer():
            try:
                if request is not None:
                    _write_frame(process.stdin, request)
                responses.put(_read_frame(process.stdout))
            except (OSError, ValueError) as error:
                responses.put(error)

        threading.Thread(target=transfer, daemon=True).start()
        try:
            response = responses.get(timeout=timeout)
        except queue.Empty:
            self._close(force=True)
            raise NativePluginError(f"原生插件宿主在 {timeout:g} 秒后超时。") from None
        if response is None or isinstance(response, OSError):
            code = process.poll()
            self._close(force=True)
            raise NativePluginError(f"原生插件宿主退出或通信中断（退出码 {code}）。")
        try:
            if isinstance(response, ValueError):
                raise response
            kind = response[:1]
            value = json.loads(response[1:].decode("utf-8"), parse_constant=_reject_constant)
            if kind == b"E" and isinstance(value, str):
                raise NativePluginError(value)
            if kind == b"R" or (kind in (b"V", b"S") and type(value) is int):
                return kind, value
            raise ValueError("未知回执类型。")
        except (ValueError, RecursionError) as error:
            self._close(force=True)
            raise NativePluginError(f"原生插件宿主回执无效：{error}") from error

    def _invoke(self, request, *, timeout: float | None = None):
        timeout = self._timeout if timeout is None else timeout
        _check_timeout(timeout)
        payload = _json_bytes(request)
        if len(payload) > _MAX_JSON_BYTES:
            raise ValueError("原生插件请求超过 1 MiB。")
        with self._lock:
            kind, value = self._exchange(payload, timeout)
            if kind == b"R":
                return value
            if kind == b"S":
                raise NativePluginCallError(value)
            self._close(force=True)
            raise NativePluginError("原生插件宿主回执类型与调用不符。")


class NativePlugin(_PluginProcess):
    """Use ``with NativePlugin(path) as plugin: result = plugin.invoke(request)``.

    ``timeout`` applies to initialization and each call, in seconds. A timed-out
    call terminates the worker. A new context starts a fresh worker.
    """

    def __init__(self, path: str | Path, *, timeout: float = 5.0):
        super().__init__(path, python=sys.executable, worker_mode="--worker", timeout=timeout)

    def invoke(self, request, *, timeout: float | None = None):
        """Send a JSON value, returning a JSON value or raising a plugin error."""
        return self._invoke(request, timeout=timeout)


class ZeusLegacyPlugin(_PluginProcess):
    """Host a trusted legacy ZeusTool DLL with an explicit x86 Python executable."""

    def __init__(self, path: str | Path, *, python32: str | Path, timeout: float = 5.0):
        super().__init__(path, python=str(Path(python32).resolve()), worker_mode="--zeus-worker", timeout=timeout)

    def metadata(self) -> tuple[str, str]:
        """Return the plugin's name and UUID."""
        name, uuid = self._invoke(["metadata"])
        return name, uuid

    def status(self) -> int:
        return self._invoke(["status"])

    def set_enabled(self, enabled: bool) -> int:
        """Set the plugin to 1 or 0 and return the status read back from it."""
        if type(enabled) is not bool:
            raise TypeError("enabled 必须为布尔值。")
        return self._invoke(["enable", int(enabled)])

    def set_work_info(self, values: Sequence[int], text: str) -> None:
        """Pass the DLL six unsigned 32-bit values and a GBK string."""
        words = tuple(values)
        if len(words) != 6 or any(type(word) is not int or not 0 <= word <= 0xFFFFFFFF for word in words):
            raise ValueError("工作信息必须包含六个无符号 32 位整数。")
        if "\0" in text:
            raise ValueError("工作信息文本不能包含 NUL 字符。")
        self._invoke(["work_info", words, text])

    def open_settings(self, *, timeout: float | None = None) -> None:
        """Call the settings entry point, which may open the plugin's own UI."""
        self._invoke(["settings"], timeout=timeout)


def _macro_handler(path: str):
    library = ctypes.CDLL(path, winmode=_DLL_SEARCH_FLAGS)
    version = library.macro_plugin_abi_version
    version.argtypes = ()
    version.restype = ctypes.c_uint32
    abi_version = version()
    if abi_version != 1:
        raise ValueError(f"插件 ABI 版本 {abi_version}，宿主要求版本 1。")
    invoke = library.macro_plugin_invoke
    invoke.argtypes = (ctypes.c_char_p, ctypes.c_uint32, ctypes.c_void_p, ctypes.c_uint32,
                       ctypes.POINTER(ctypes.c_uint32))
    invoke.restype = ctypes.c_int32
    reply = ctypes.create_string_buffer(_MAX_JSON_BYTES)

    def handle(request):
        used = ctypes.c_uint32()
        status = invoke(request, len(request), reply, len(reply), ctypes.byref(used))
        if status:
            return b"S" + _json_bytes(status)
        if used.value > len(reply):
            raise ValueError("原生插件回执长度超过缓冲区。")
        return b"R" + reply[:used.value]

    return handle


def _zeus_handler(path: str):
    if struct.calcsize("P") != 4:
        raise ValueError("ZeusTool 旧版插件需要 32 位（x86）解释器。")
    library = ctypes.WinDLL(path, winmode=_DLL_SEARCH_FLAGS)

    def bind(name, result_type, *arg_types):
        function = getattr(library, name)
        function.restype = result_type
        function.argtypes = arg_types
        return function

    get_name = bind("GetPluginName", ctypes.c_char_p)
    get_uuid = bind("GetPluginUUID", ctypes.c_char_p)
    get_status = bind("GetPluginStatus", ctypes.c_int32)
    set_status = bind("SetPluginStatus", None, ctypes.c_int32)
    set_settings = bind("SetPluginSetting", None)
    set_work_info = bind("SetWorkInfo", None, *(ctypes.c_uint32,) * 6, ctypes.c_char_p)

    def handle(request):
        operation, *args = json.loads(request)
        result = None
        if operation == "metadata":
            name, uuid = get_name(), get_uuid()
            if name is None or uuid is None:
                raise ValueError("ZeusTool 插件未返回名称或 UUID。")
            result = [name.decode(_ZEUS_ENCODING), uuid.decode("ascii")]
        elif operation == "status":
            result = get_status()
        elif operation == "enable":
            requested, = args
            set_status(requested)
            result = get_status()
            if result != requested:
                raise ValueError(f"ZeusTool 插件状态设为 {requested}，实际回读 {result}。")
        elif operation == "work_info":
            words, text = args
            set_work_info(*words, text.encode(_ZEUS_ENCODING))
        elif operation == "settings":
            set_settings()
        else:
            raise ValueError(f"未知 ZeusTool 插件操作：{operation}")
        return b"R" + _json_bytes(result)

    return handle


def _worker(path: str, make_handler):
    import _winapi

    # MacroFlow may terminate its Python script process during a native call.
    # Watching the process handle also covers a worker whose stdin is not being read.
    parent = _winapi.OpenProcess(_winapi.SYNCHRONIZE, False, os.getppid())

    def terminate_with_parent():
        _winapi.WaitForSingleObject(parent, _winapi.INFINITE)
        os._exit(1)

    threading.Thread(target=terminate_with_parent, daemon=True).start()

    # Keep the protocol pipe even if the native DLL uses a standard output stream.
    with os.fdopen(os.dup(sys.stdout.fileno()), "wb") as output:
        os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
        try:
            handle = make_handler(path)
        except (OSError, AttributeError, ValueError) as error:
            message = f"无法加载原生插件：{error}"
            if getattr(error, "winerror", None) == 193:
                message += " 请核对 DLL 及其依赖与宿主进程位数是否一致。"
            _write_frame(output, b"E" + _json_bytes(message))
            return

        _write_frame(output, b"V1")
        while (request := _read_frame(sys.stdin.buffer)) is not None:
            try:
                response = handle(request)
            except (OSError, ValueError) as error:
                response = b"E" + _json_bytes(str(error))
            _write_frame(output, response)


if __name__ == "__main__" and len(sys.argv) == 3:
    if sys.argv[1] == "--worker":
        _worker(sys.argv[2], _macro_handler)
    elif sys.argv[1] == "--zeus-worker":
        _worker(sys.argv[2], _zeus_handler)
