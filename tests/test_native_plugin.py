import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from macroflow.execution.native_plugin import NativePlugin, NativePluginCallError, NativePluginError


_PLUGIN = r"""
#include <windows.h>
#include <stdint.h>
#include <string.h>
#include <stdio.h>

__declspec(dllexport) uint32_t __cdecl macro_plugin_abi_version(void) {
    return ABI_VERSION;
}

__declspec(dllexport) int32_t __cdecl macro_plugin_invoke(
    const void *request, uint32_t size, void *reply, uint32_t capacity, uint32_t *used
) {
    static unsigned calls = 0;
    char result[64];
    if (size == 6 && memcmp(request, "\"fail\"", 6) == 0) return 17;
    if (size == 6 && memcmp(request, "\"wait\"", 6) == 0) {
        wchar_t path[MAX_PATH];
        DWORD length = GetEnvironmentVariableW(L"MACROFLOW_NATIVE_FIXTURE_ENTERED", path, MAX_PATH);
        if (length && length < MAX_PATH) {
            FILE *file = _wfopen(path, L"w");
            if (file) fclose(file);
        }
        Sleep(10000);
    }
    if (size == 7 && memcmp(request, "\"crash\"", 7) == 0)
        TerminateProcess(GetCurrentProcess(), 0xC0000005);
    if (size == 5 && memcmp(request, "\"bad\"", 5) == 0) {
        *used = capacity + 1;
        return 0;
    }
    if (size == 9 && memcmp(request, "\"invalid\"", 9) == 0) {
        const char *invalid = "null,\"status\":8";
        *used = strlen(invalid);
        memcpy(reply, invalid, *used);
        return 0;
    }
    if (size == 7 && memcmp(request, "\"print\"", 7) == 0) {
        DWORD written;
        WriteFile(GetStdHandle(STD_OUTPUT_HANDLE), "win32 log\n", 10, &written, NULL);
        fputs("stdio log\n", stdout);
        fflush(stdout);
    }
    int length = snprintf(result, sizeof(result), "{\"calls\":%u,\"request_bytes\":%u}", ++calls, size);
    if (length <= 0 || (uint32_t)length > capacity) return 18;
    memcpy(reply, result, length);
    *used = length;
    return 0;
}
"""


@unittest.skipUnless(os.name == "nt", "Windows native plugin ABI")
class NativePluginTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        compiler = shutil.which("gcc")
        if compiler is None:
            raise unittest.SkipTest("gcc is required to compile the native plugin fixture")

        root = Path(__file__).resolve().parents[1] / ".tmp" / "native-plugin"
        root.mkdir(parents=True, exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=root)
        cls.addClassCleanup(temporary.cleanup)
        directory = Path(temporary.name)
        source = directory / "plugin.c"
        source.write_text(_PLUGIN, encoding="ascii")
        cls.plugin = directory / "插件.dll"
        cls.wrong_abi = directory / "wrong-abi.dll"
        for version, target in ((1, cls.plugin), (2, cls.wrong_abi)):
            # Build to an ASCII name because not every Windows gcc accepts a Unicode argument.
            build_target = directory / "fixture.dll"
            subprocess.run([compiler, "-shared", f"-DABI_VERSION={version}", str(source),
                            "-o", str(build_target)], check=True, capture_output=True)
            build_target.rename(target)

    def test_success_and_native_status_keep_worker_alive(self):
        with NativePlugin(self.plugin) as plugin:
            self.assertEqual(plugin.invoke({"name": "示例"}), {"calls": 1, "request_bytes": 17})
            with self.assertRaises(NativePluginCallError) as raised:
                plugin.invoke("fail")
            self.assertEqual(raised.exception.status, 17)
            self.assertEqual(plugin.invoke(None), {"calls": 2, "request_bytes": 4})

    def test_abi_handshake_rejects_unsupported_version(self):
        with self.assertRaisesRegex(NativePluginError, r"ABI.*2"):
            with NativePlugin(self.wrong_abi):
                self.fail("worker accepted an unsupported ABI")

    def test_invalid_reply_length_is_rejected_before_read(self):
        with NativePlugin(self.plugin) as plugin:
            with self.assertRaisesRegex(NativePluginError, "长度"):
                plugin.invoke("bad")

    def test_native_reply_must_be_a_complete_json_value(self):
        with NativePlugin(self.plugin) as plugin:
            with self.assertRaisesRegex(NativePluginError, "回执无效"):
                plugin.invoke("invalid")

    def test_native_stdout_cannot_corrupt_the_protocol(self):
        with NativePlugin(self.plugin) as plugin:
            self.assertEqual(plugin.invoke("print"), {"calls": 1, "request_bytes": 7})

    def test_worker_exit_and_timeout_are_reported(self):
        with NativePlugin(self.plugin) as plugin:
            with self.assertRaisesRegex(NativePluginError, "退出"):
                plugin.invoke("crash")
        with NativePlugin(self.plugin) as plugin:
            with self.assertRaisesRegex(NativePluginError, "超时"):
                plugin.invoke("wait", timeout=0.2)
            with self.assertRaisesRegex(NativePluginError, "关闭"):
                plugin.invoke(None)

    def test_force_stopping_the_script_also_stops_its_busy_plugin_worker(self):
        import _winapi

        marker = self.plugin.with_name("call-entered")
        source_dir = Path(__file__).resolve().parents[1] / "src"
        program = """
import sys
sys.path.insert(0, sys.argv[1])
from macroflow.execution.native_plugin import NativePlugin
with NativePlugin(sys.argv[2], timeout=15) as plugin:
    print(plugin._process.pid, flush=True)
    plugin.invoke('wait')
"""
        with subprocess.Popen([sys.executable, "-c", program, str(source_dir), str(self.plugin)],
                              stdout=subprocess.PIPE,
                              env={**os.environ, "MACROFLOW_NATIVE_FIXTURE_ENTERED": str(marker)}) as script:
            worker = None
            try:
                pid = int(script.stdout.readline())
                worker = _winapi.OpenProcess(_winapi.SYNCHRONIZE | 1, False, pid)  # PROCESS_TERMINATE
                deadline = time.monotonic() + 5
                while not marker.exists() and script.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertTrue(marker.exists(), "fixture did not enter its native call")
                script.kill()
                script.wait(timeout=2)
                self.assertEqual(_winapi.WaitForSingleObject(worker, 2000), _winapi.WAIT_OBJECT_0)
            finally:
                script.kill()
                if worker is not None:
                    if _winapi.WaitForSingleObject(worker, 0) != _winapi.WAIT_OBJECT_0:
                        _winapi.TerminateProcess(worker, 1)
                        _winapi.WaitForSingleObject(worker, 2000)
                    _winapi.CloseHandle(worker)
