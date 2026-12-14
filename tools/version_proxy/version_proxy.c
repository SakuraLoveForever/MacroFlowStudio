/*
 * version.dll 代理 + 进程内守卫（x64）
 *
 * 用途：把本 DLL 放到微端目录并命名为 version.dll，宿主加载它时先转发 System32 的
 * 真实导出，然后在本进程内做守卫：
 *   - 拦截 ExitProcess / TerminateProcess(self) / PostQuitMessage：不让客户端自己退出；
 *   - 丢弃 6000ms 的看门狗定时器（样本里 过检测[防止傻居6秒关闭] 的等价做法）；
 *   - 周期向本进程主窗口补发 WM_ACTIVATEAPP，客户端不会被判成"已失活"；
 *   - 周期隐藏外置聊天框窗口（AirAloneChat.exe 的 Flash AIR 窗口）。
 *
 * 构建：tools/version_proxy/build.ps1（MinGW gcc，x64）。
 * 配置：与 DLL 同目录的 guard.ini，见 read_config()。
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <psapi.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>
#include <wctype.h>
#include "MinHook.h"

#define LOG_SIZE 4096
#define MAX_WIN_TRACK 8

static HMODULE g_orig = NULL;
static HMODULE g_self = NULL;
static CRITICAL_SECTION g_lock;
static int g_verbose = 0;        /* 默认不落盘日志，避免在微端目录留下 guard.log 痕迹 */
static int g_block_exit = 1;
static int g_keepalive = 1;
static int g_hide_scaling = 1;   /* 让客户端以为 100% 缩放，提示框根本不弹 */
static int g_hide_chat = 1;      /* 隐藏外置聊天框窗口（独立进程 AirAloneChat.exe） */
static int g_hide_module = 1;    /* 从 PEB 加载器模块列表摘除自身，降低被反作弊枚举发现的风险 */
static DWORD g_last_chat_log = 0;
static int g_dpi = 96;
static volatile LONG g_allow_exit = 0;   /* 用户真的关窗口 / 放了 allow_exit 文件时放行退出 */
static wchar_t g_allow_file[MAX_PATH] = L"";
static int g_blocked_exits = 0;
static DWORD g_keepalive_ms = 2000;
static DWORD g_skip_timer_ms = 6000;
static wchar_t g_host_module[64] = L"MicroClient.exe";
static char g_log_path[MAX_PATH + 16] = "";
static volatile LONG g_hooked = 0;

static void logf_msg(const char *fmt, ...)
{
    if (!g_verbose) return;
    char text[1024];
    va_list args;
    va_start(args, fmt);
    wvsprintfA(text, fmt, args);
    va_end(args);

    OutputDebugStringA("[guard] ");
    OutputDebugStringA(text);
    OutputDebugStringA("\n");

    if (!g_log_path[0]) return;
    EnterCriticalSection(&g_lock);
    HANDLE file = CreateFileA(g_log_path, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE,
                              NULL, OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file != INVALID_HANDLE_VALUE) {
        DWORD written = 0;
        SYSTEMTIME now;
        char stamp[64];
        GetLocalTime(&now);
        int len = wsprintfA(stamp, "%04d-%02d-%02d %02d:%02d:%02d  ",
                            now.wYear, now.wMonth, now.wDay, now.wHour, now.wMinute, now.wSecond);
        WriteFile(file, stamp, (DWORD)len, &written, NULL);
        WriteFile(file, text, (DWORD)strlen(text), &written, NULL);
        WriteFile(file, "\r\n", 2, &written, NULL);
        CloseHandle(file);
    }
    LeaveCriticalSection(&g_lock);
}

static void path_beside_self(const wchar_t *name, wchar_t *out, DWORD count)
{
    wchar_t module[MAX_PATH];
    DWORD len = GetModuleFileNameW(g_self, module, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) { out[0] = 0; return; }
    wchar_t *slash = wcsrchr(module, L'\\');
    if (slash) slash[1] = 0;
    _snwprintf(out, count, L"%s%s", module, name);
    out[count - 1] = 0;
}

static void read_config(void)
{
    wchar_t ini[MAX_PATH];
    path_beside_self(L"guard.ini", ini, MAX_PATH);
    if (!ini[0]) return;
    g_verbose = (int)GetPrivateProfileIntW(L"guard", L"verbose", 0, ini);
    g_hide_module = (int)GetPrivateProfileIntW(L"guard", L"hide_module", 1, ini);
    g_block_exit = (int)GetPrivateProfileIntW(L"guard", L"block_exit", 0, ini);
    g_keepalive = (int)GetPrivateProfileIntW(L"guard", L"keepalive", 1, ini);
    g_keepalive_ms = (DWORD)GetPrivateProfileIntW(L"guard", L"keepalive_ms", 2000, ini);
    g_skip_timer_ms = (DWORD)GetPrivateProfileIntW(L"guard", L"skip_timer_ms", 6000, ini);
    g_hide_scaling = (int)GetPrivateProfileIntW(L"guard", L"hide_scaling", 1, ini);
    g_hide_chat = (int)GetPrivateProfileIntW(L"guard", L"hide_chat", 1, ini);
    g_dpi = (int)GetPrivateProfileIntW(L"guard", L"dpi", 96, ini);
    if (g_dpi < 48 || g_dpi > 480) g_dpi = 96;
    GetPrivateProfileStringW(L"guard", L"host_module", L"MicroClient.exe",
                             g_host_module, 64, ini);
    g_host_module[63] = 0;

    char narrow[MAX_PATH];
    wcstombs(narrow, ini, sizeof(narrow));
    narrow[sizeof(narrow) - 1] = 0;
    char *slash = strrchr(narrow, '\\');
    if (slash) {
        slash[1] = 0;
        _snprintf(g_log_path, sizeof(g_log_path), "%sguard.log", narrow);
        g_log_path[sizeof(g_log_path) - 1] = 0;
    }
}

static void load_original(void)
{
    wchar_t system_dir[MAX_PATH];
    wchar_t dll[MAX_PATH];
    UINT len = GetSystemDirectoryW(system_dir, MAX_PATH);
    if (len == 0 || len >= MAX_PATH) return;
    _snwprintf(dll, MAX_PATH, L"%s\\version.dll", system_dir);
    dll[MAX_PATH - 1] = 0;
    g_orig = LoadLibraryExW(dll, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    if (!g_orig) logf_msg("load original version.dll failed: %lu", GetLastError());
}

static FARPROC original(const char *name)
{
    return g_orig ? GetProcAddress(g_orig, name) : NULL;
}

/* ------------------------- version.dll 转发导出 ------------------------- */

typedef BOOL (WINAPI *fn_bool_daawdd)(DWORD, LPCSTR, DWORD, DWORD, LPVOID);
typedef BOOL (WINAPI *fn_bool_dwawdd)(DWORD, LPCWSTR, DWORD, DWORD, LPVOID);
typedef BOOL (WINAPI *fn_gfv_a)(LPCSTR, DWORD, DWORD, LPVOID);
typedef BOOL (WINAPI *fn_gfv_w)(LPCWSTR, DWORD, DWORD, LPVOID);
typedef DWORD (WINAPI *fn_dword_a)(LPCSTR, LPDWORD);
typedef DWORD (WINAPI *fn_dword_wa)(LPCWSTR, LPDWORD);
typedef DWORD (WINAPI *fn_dword_da)(DWORD, LPCSTR, LPDWORD);
typedef DWORD (WINAPI *fn_dword_dw)(DWORD, LPCWSTR, LPDWORD);
typedef BOOL (WINAPI *fn_query_a)(LPCVOID, LPCSTR, LPVOID *, PUINT);
typedef BOOL (WINAPI *fn_query_w)(LPCVOID, LPCWSTR, LPVOID *, PUINT);

BOOL WINAPI GetFileVersionInfoA(LPCSTR file, DWORD handle, DWORD size, LPVOID data)
{
    fn_gfv_a fn = (fn_gfv_a)original("GetFileVersionInfoA");
    return fn ? fn(file, handle, size, data) : FALSE;
}

BOOL WINAPI GetFileVersionInfoW(LPCWSTR file, DWORD handle, DWORD size, LPVOID data)
{
    fn_gfv_w fn = (fn_gfv_w)original("GetFileVersionInfoW");
    return fn ? fn(file, handle, size, data) : FALSE;
}

BOOL WINAPI GetFileVersionInfoExA(DWORD flags, LPCSTR file, DWORD handle, DWORD size, LPVOID data)
{
    fn_bool_daawdd fn = (fn_bool_daawdd)original("GetFileVersionInfoExA");
    return fn ? fn(flags, file, handle, size, data) : FALSE;
}

BOOL WINAPI GetFileVersionInfoExW(DWORD flags, LPCWSTR file, DWORD handle, DWORD size, LPVOID data)
{
    fn_bool_dwawdd fn = (fn_bool_dwawdd)original("GetFileVersionInfoExW");
    return fn ? fn(flags, file, handle, size, data) : FALSE;
}

BOOL WINAPI GetFileVersionInfoByHandle(DWORD flags, HANDLE file, DWORD size, LPVOID data)
{
    typedef BOOL (WINAPI *fn)(DWORD, HANDLE, DWORD, LPVOID);
    fn func = (fn)original("GetFileVersionInfoByHandle");
    return func ? func(flags, file, size, data) : FALSE;
}

DWORD WINAPI GetFileVersionInfoSizeA(LPCSTR file, LPDWORD handle)
{
    fn_dword_a fn = (fn_dword_a)original("GetFileVersionInfoSizeA");
    return fn ? fn(file, handle) : 0;
}

DWORD WINAPI GetFileVersionInfoSizeW(LPCWSTR file, LPDWORD handle)
{
    fn_dword_wa fn = (fn_dword_wa)original("GetFileVersionInfoSizeW");
    return fn ? fn(file, handle) : 0;
}

DWORD WINAPI GetFileVersionInfoSizeExA(DWORD flags, LPCSTR file, LPDWORD handle)
{
    fn_dword_da fn = (fn_dword_da)original("GetFileVersionInfoSizeExA");
    return fn ? fn(flags, file, handle) : 0;
}

DWORD WINAPI GetFileVersionInfoSizeExW(DWORD flags, LPCWSTR file, LPDWORD handle)
{
    fn_dword_dw fn = (fn_dword_dw)original("GetFileVersionInfoSizeExW");
    return fn ? fn(flags, file, handle) : 0;
}

BOOL WINAPI VerQueryValueA(LPCVOID block, LPCSTR sub, LPVOID *buffer, PUINT length)
{
    fn_query_a fn = (fn_query_a)original("VerQueryValueA");
    return fn ? fn(block, sub, buffer, length) : FALSE;
}

BOOL WINAPI VerQueryValueW(LPCVOID block, LPCWSTR sub, LPVOID *buffer, PUINT length)
{
    fn_query_w fn = (fn_query_w)original("VerQueryValueW");
    return fn ? fn(block, sub, buffer, length) : FALSE;
}

DWORD WINAPI VerLanguageNameA(DWORD language, LPSTR buffer, DWORD count)
{
    typedef DWORD (WINAPI *fn)(DWORD, LPSTR, DWORD);
    fn func = (fn)original("VerLanguageNameA");
    return func ? func(language, buffer, count) : 0;
}

DWORD WINAPI VerLanguageNameW(DWORD language, LPWSTR buffer, DWORD count)
{
    typedef DWORD (WINAPI *fn)(DWORD, LPWSTR, DWORD);
    fn func = (fn)original("VerLanguageNameW");
    return func ? func(language, buffer, count) : 0;
}

DWORD WINAPI VerFindFileA(DWORD flags, LPSTR name, LPSTR win_dir, LPSTR app_dir,
                          LPSTR cur_dir, PUINT cur_len, LPSTR dest_dir, PUINT dest_len)
{
    typedef DWORD (WINAPI *fn)(DWORD, LPSTR, LPSTR, LPSTR, LPSTR, PUINT, LPSTR, PUINT);
    fn func = (fn)original("VerFindFileA");
    return func ? func(flags, name, win_dir, app_dir, cur_dir, cur_len, dest_dir, dest_len) : 0;
}

DWORD WINAPI VerFindFileW(DWORD flags, LPWSTR name, LPWSTR win_dir, LPWSTR app_dir,
                          LPWSTR cur_dir, PUINT cur_len, LPWSTR dest_dir, PUINT dest_len)
{
    typedef DWORD (WINAPI *fn)(DWORD, LPWSTR, LPWSTR, LPWSTR, LPWSTR, PUINT, LPWSTR, PUINT);
    fn func = (fn)original("VerFindFileW");
    return func ? func(flags, name, win_dir, app_dir, cur_dir, cur_len, dest_dir, dest_len) : 0;
}

DWORD WINAPI VerInstallFileA(DWORD flags, LPSTR src, LPSTR dest, LPSTR src_dir,
                             LPSTR dest_dir, LPSTR cur_dir, LPSTR temp, PUINT temp_len)
{
    typedef DWORD (WINAPI *fn)(DWORD, LPSTR, LPSTR, LPSTR, LPSTR, LPSTR, LPSTR, PUINT);
    fn func = (fn)original("VerInstallFileA");
    return func ? func(flags, src, dest, src_dir, dest_dir, cur_dir, temp, temp_len) : 0;
}

DWORD WINAPI VerInstallFileW(DWORD flags, LPWSTR src, LPWSTR dest, LPWSTR src_dir,
                             LPWSTR dest_dir, LPWSTR cur_dir, LPWSTR temp, PUINT temp_len)
{
    typedef DWORD (WINAPI *fn)(DWORD, LPWSTR, LPWSTR, LPWSTR, LPWSTR, LPWSTR, LPWSTR, PUINT);
    fn func = (fn)original("VerInstallFileW");
    return func ? func(flags, src, dest, src_dir, dest_dir, cur_dir, temp, temp_len) : 0;
}

/* ------------------------------ 进程内守卫 ------------------------------ */

static BOOL (WINAPI *real_TerminateProcess)(HANDLE, UINT) = NULL;
static VOID (WINAPI *real_ExitProcess)(UINT) = NULL;
static VOID (WINAPI *real_PostQuitMessage)(int) = NULL;
typedef UINT_PTR (WINAPI *fn_SetTimer)(HWND, UINT_PTR, UINT, TIMERPROC);
static fn_SetTimer real_SetTimer = NULL;

static int exit_allowed(void)
{
    if (!g_block_exit) return 1;
    if (InterlockedCompareExchange(&g_allow_exit, 0, 0)) return 1;
    if (g_allow_file[0] && GetFileAttributesW(g_allow_file) != INVALID_FILE_ATTRIBUTES) {
        logf_msg("exit allowed by allow_exit file");
        return 1;
    }
    return 0;
}

static void WINAPI guard_ExitProcess(UINT code)
{
    if (exit_allowed()) {
        logf_msg("ExitProcess(%u) forwarded", code);
        if (real_ExitProcess) real_ExitProcess(code);
        return;
    }
    ++g_blocked_exits;
    logf_msg("blocked ExitProcess(%u) - 结束微端 或删除 allow_exit 文件可退出", code);
}

static BOOL WINAPI guard_TerminateProcess(HANDLE process, UINT code)
{
    if (process == GetCurrentProcess()) {
        if (exit_allowed()) {
            logf_msg("TerminateProcess(self, %u) forwarded", code);
            return real_TerminateProcess ? real_TerminateProcess(process, code) : TRUE;
        }
        ++g_blocked_exits;
        logf_msg("blocked TerminateProcess(self, %u)", code);
        return TRUE;
    }
    return real_TerminateProcess ? real_TerminateProcess(process, code) : FALSE;
}

static void WINAPI guard_PostQuitMessage(int code)
{
    if (exit_allowed()) {
        if (real_PostQuitMessage) real_PostQuitMessage(code);
        else PostQuitMessage(code);
        return;
    }
    ++g_blocked_exits;
    logf_msg("blocked PostQuitMessage(%d)", code);
}

static UINT_PTR WINAPI guard_SetTimer(HWND window, UINT_PTR id, UINT elapse, TIMERPROC proc)
{
    if (g_skip_timer_ms && elapse == g_skip_timer_ms) {
        logf_msg("dropped watchdog timer %lu (%lu ms)", (unsigned long)id, (unsigned long)elapse);
        return 0;
    }
    return real_SetTimer ? real_SetTimer(window, id, elapse, proc) : 0;
}

/* --------------------- 拦掉外置聊天框的启动（老棉裤 1.16 的做法） --------------------- */

/* 样本的做法：微端用 CreateProcess 起 wdapp://lobby_chat 子进程打开外置聊天窗，
 * 在 CreateProcess 命中这个 URL 时直接不让子进程起来，聊天窗因此根本不会出现。 */
typedef BOOL (WINAPI *fn_create_process_w)(LPCWSTR, LPWSTR, LPSECURITY_ATTRIBUTES,
                                           LPSECURITY_ATTRIBUTES, BOOL, DWORD, LPVOID,
                                           LPCWSTR, LPSTARTUPINFOW, LPPROCESS_INFORMATION);
typedef BOOL (WINAPI *fn_create_process_a)(LPCSTR, LPSTR, LPSECURITY_ATTRIBUTES,
                                           LPSECURITY_ATTRIBUTES, BOOL, DWORD, LPVOID,
                                           LPCSTR, LPSTARTUPINFOA, LPPROCESS_INFORMATION);

static fn_create_process_w real_CreateProcessW = NULL;
static fn_create_process_a real_CreateProcessA = NULL;
static volatile LONG g_blocked_chat_launches = 0;

static int text_has_lobby_chat(const wchar_t *text)
{
    static const wchar_t needle[] = L"wdapp://lobby_chat";
    if (!text) return 0;
    size_t length = wcslen(text);
    size_t needle_length = wcslen(needle);
    if (length < needle_length) return 0;
    /* 不区分大小写地找一次就够：命令行里只会出现一次。 */
    wchar_t buffer[1024];
    size_t i = 0;
    for (; i < length && i < (sizeof(buffer) / sizeof(buffer[0])) - 1; ++i) {
        buffer[i] = (wchar_t)towlower(text[i]);
    }
    buffer[i] = 0;
    return wcsstr(buffer, needle) != NULL;
}

static void note_blocked_chat_launch(void)
{
    if (InterlockedIncrement(&g_blocked_chat_launches) <= 5) {
        logf_msg("blocked wdapp://lobby_chat launch (#%ld)", (long)g_blocked_chat_launches);
    }
}

static BOOL WINAPI guard_CreateProcessW(LPCWSTR application, LPWSTR command,
                                        LPSECURITY_ATTRIBUTES process_attributes,
                                        LPSECURITY_ATTRIBUTES thread_attributes, BOOL inherit,
                                        DWORD flags, LPVOID environment, LPCWSTR directory,
                                        LPSTARTUPINFOW startup, LPPROCESS_INFORMATION info)
{
    if (g_hide_chat && (text_has_lobby_chat(application) || text_has_lobby_chat(command))) {
        note_blocked_chat_launch();
        SetLastError(ERROR_ACCESS_DENIED);
        if (info) memset(info, 0, sizeof(*info));
        return FALSE;
    }
    return real_CreateProcessW
               ? real_CreateProcessW(application, command, process_attributes, thread_attributes,
                                     inherit, flags, environment, directory, startup, info)
               : FALSE;
}

static BOOL WINAPI guard_CreateProcessA(LPCSTR application, LPSTR command,
                                        LPSECURITY_ATTRIBUTES process_attributes,
                                        LPSECURITY_ATTRIBUTES thread_attributes, BOOL inherit,
                                        DWORD flags, LPVOID environment, LPCSTR directory,
                                        LPSTARTUPINFOA startup, LPPROCESS_INFORMATION info)
{
    wchar_t wide[1024];
    if (g_hide_chat && application) {
        MultiByteToWideChar(CP_ACP, 0, application, -1, wide, 1024);
        if (text_has_lobby_chat(wide)) {
            note_blocked_chat_launch();
            SetLastError(ERROR_ACCESS_DENIED);
            if (info) memset(info, 0, sizeof(*info));
            return FALSE;
        }
    }
    if (g_hide_chat && command) {
        MultiByteToWideChar(CP_ACP, 0, command, -1, wide, 1024);
        if (text_has_lobby_chat(wide)) {
            note_blocked_chat_launch();
            SetLastError(ERROR_ACCESS_DENIED);
            if (info) memset(info, 0, sizeof(*info));
            return FALSE;
        }
    }
    return real_CreateProcessA
               ? real_CreateProcessA(application, command, process_attributes, thread_attributes,
                                     inherit, flags, environment, directory, startup, info)
               : FALSE;
}

/* --------------------- 进程内关闭缩放提示（不依赖 MacroFlow） --------------------- */

static volatile LONG g_closed_dialogs = 0;

static int dialog_text_has_keyword(HWND dialog)
{
    static const wchar_t *keywords[] = { L"显示比例", L"放大了", L"125%", L"注销或重启" };
    int hit = 0;
    HWND child = NULL;
    for (int i = 0; i < 32 && !hit; ++i) {
        child = FindWindowExW(dialog, child, NULL, NULL);
        if (!child) break;
        wchar_t text[512];
        text[0] = 0;
        DWORD_PTR result = 0;
        if (SendMessageTimeoutW(child, WM_GETTEXT, (WPARAM)512, (LPARAM)text,
                                SMTO_ABORTIFHUNG | SMTO_BLOCK, 50, &result) && text[0]) {
            for (int k = 0; k < (int)(sizeof(keywords) / sizeof(keywords[0])); ++k) {
                if (wcsstr(text, keywords[k])) { hit = 1; break; }
            }
        }
    }
    return hit;
}

static BOOL CALLBACK close_dialog_if_scaling(HWND window, LPARAM param)
{
    (void)param;
    DWORD process = 0;
    GetWindowThreadProcessId(window, &process);
    if (process != GetCurrentProcessId()) return TRUE;
    if (!IsWindowVisible(window)) return TRUE;

    wchar_t class_name[64];
    class_name[0] = 0;
    GetClassNameW(window, class_name, 64);
    wchar_t title[128];
    title[0] = 0;
    GetWindowTextW(window, title, 128);
    int is_dialog = (_wcsicmp(class_name, L"#32770") == 0)
                    || (_wcsicmp(title, L"Warning") == 0)
                    || (_wcsicmp(title, L"提示") == 0)
                    || (_wcsicmp(title, L"警告") == 0);
    if (!is_dialog) return TRUE;
    if (!dialog_text_has_keyword(window)) return TRUE;

    if (PostMessageW(window, WM_CLOSE, 0, 0)) {
        InterlockedIncrement(&g_closed_dialogs);
        logf_msg("closed scaling dialog in-process (hwnd %p)", (void *)window);
        Sleep(150);
        if (IsWindow(window)) {
            PostMessageW(window, WM_COMMAND, 1, 0);   /* IDOK 兜底 */
        }
    }
    return TRUE;
}

static void close_scaling_dialogs(void)
{
    if (!g_hide_scaling) return;
    EnumWindows((WNDENUMPROC)close_dialog_if_scaling, 0);
}

/* ------------------------- 缩放提示：进程内屏蔽 ------------------------- */

typedef int (WINAPI *fn_GetDeviceCaps)(HDC, int);
typedef UINT (WINAPI *fn_GetDpiForWindow)(HWND);
typedef UINT (WINAPI *fn_GetDpiForSystem)(void);
typedef HRESULT (WINAPI *fn_GetDpiForMonitor)(HMONITOR, int, UINT *, UINT *);

static fn_GetDeviceCaps real_GetDeviceCaps = NULL;
static fn_GetDpiForWindow real_GetDpiForWindow = NULL;
static fn_GetDpiForSystem real_GetDpiForSystem = NULL;
static fn_GetDpiForMonitor real_GetDpiForMonitor = NULL;

#define LOGPIXELSX_ 88
#define LOGPIXELSY_ 90

static int WINAPI guard_GetDeviceCaps(HDC hdc, int index)
{
    if (g_hide_scaling && (index == LOGPIXELSX_ || index == LOGPIXELSY_)) {
        return g_dpi;
    }
    return real_GetDeviceCaps ? real_GetDeviceCaps(hdc, index) : 0;
}

static UINT WINAPI guard_GetDpiForWindow(HWND window)
{
    if (g_hide_scaling) return (UINT)g_dpi;
    return real_GetDpiForWindow ? real_GetDpiForWindow(window) : (UINT)g_dpi;
}

static UINT WINAPI guard_GetDpiForSystem(void)
{
    if (g_hide_scaling) return (UINT)g_dpi;
    return real_GetDpiForSystem ? real_GetDpiForSystem() : (UINT)g_dpi;
}

static HRESULT WINAPI guard_GetDpiForMonitor(HMONITOR monitor, int type, UINT *dpi_x, UINT *dpi_y)
{
    if (g_hide_scaling) {
        if (dpi_x) *dpi_x = (UINT)g_dpi;
        if (dpi_y) *dpi_y = (UINT)g_dpi;
        return S_OK;
    }
    if (!real_GetDpiForMonitor) return E_FAIL;
    return real_GetDpiForMonitor(monitor, type, dpi_x, dpi_y);
}

/* ------------------------- 内联钩子（MinHook） ------------------------- */
/* IAT 改写会在各模块导入表里留下指向 version.dll 的指针，反作弊扫描即可发现；
 * 改为在目标 API 入口写入跳转（Detours/样本同类做法），导入表保持原样，
 * 且对所有调用方（含 GetProcAddress/延迟加载）生效。 */
static int hook_api(HMODULE module, const char *name, LPVOID detour, LPVOID *original)
{
    if (!module) return 0;
    FARPROC target = GetProcAddress(module, name);
    if (!target) return 0;
    MH_STATUS status = MH_CreateHook((LPVOID)target, detour, original);
    if (status != MH_OK) {
        logf_msg("MH_CreateHook(%s) failed: %d", name, (int)status);
        return 0;
    }
    return 1;
}

static void install_hooks(void)
{
    if (InterlockedExchange(&g_hooked, 1) != 0) return;
    MH_STATUS status = MH_Initialize();
    if (status != MH_OK) {
        logf_msg("MinHook initialize failed: %d", (int)status);
        return;
    }
    HMODULE kernel = GetModuleHandleW(L"kernel32.dll");
    HMODULE user = GetModuleHandleW(L"user32.dll");
    HMODULE gdi = GetModuleHandleW(L"gdi32.dll");
    HMODULE shcore = LoadLibraryW(L"shcore.dll");
    int created = 0;
    if (g_block_exit) {
        created += hook_api(kernel, "ExitProcess", (LPVOID)guard_ExitProcess, (LPVOID *)&real_ExitProcess);
        created += hook_api(kernel, "TerminateProcess", (LPVOID)guard_TerminateProcess, (LPVOID *)&real_TerminateProcess);
        created += hook_api(user, "PostQuitMessage", (LPVOID)guard_PostQuitMessage, (LPVOID *)&real_PostQuitMessage);
        created += hook_api(user, "SetTimer", (LPVOID)guard_SetTimer, (LPVOID *)&real_SetTimer);
    }
    if (g_hide_chat) {
        created += hook_api(kernel, "CreateProcessW", (LPVOID)guard_CreateProcessW, (LPVOID *)&real_CreateProcessW);
        created += hook_api(kernel, "CreateProcessA", (LPVOID)guard_CreateProcessA, (LPVOID *)&real_CreateProcessA);
    }
    if (g_hide_scaling) {
        created += hook_api(gdi, "GetDeviceCaps", (LPVOID)guard_GetDeviceCaps, (LPVOID *)&real_GetDeviceCaps);
        created += hook_api(user, "GetDpiForWindow", (LPVOID)guard_GetDpiForWindow, (LPVOID *)&real_GetDpiForWindow);
        created += hook_api(user, "GetDpiForSystem", (LPVOID)guard_GetDpiForSystem, (LPVOID *)&real_GetDpiForSystem);
        created += hook_api(shcore, "GetDpiForMonitor", (LPVOID)guard_GetDpiForMonitor, (LPVOID *)&real_GetDpiForMonitor);
    }
    if (!created) {
        logf_msg("no inline hooks created");
        return;
    }
    status = MH_EnableHook(MH_ALL_HOOKS);
    if (status != MH_OK) {
        logf_msg("MinHook enable failed: %d", (int)status);
        return;
    }
    logf_msg("inline hooks installed: %d (block_exit=%d hide_scaling=%d hide_chat=%d dpi=%d)",
             created, g_block_exit, g_hide_scaling, g_hide_chat, g_dpi);
}

/* ------------------------- 隐藏自身模块 ------------------------- */
/* 样本的 passNp 构建把代理伪装成 version.dll；再把自己从 PEB 的模块链表中摘除，
 * 使 EnumProcessModules / 模块枚举看不到我们的代理（转发用的 System32 version.dll
 * 仍保持正常登记，看起来就是系统原件）。只在本进程、只摘自身，不碰其他模块。 */
typedef struct _MF_LIST_ENTRY {
    struct _MF_LIST_ENTRY *Flink;
    struct _MF_LIST_ENTRY *Blink;
} MF_LIST_ENTRY;

static void unlink_loader_entry(MF_LIST_ENTRY *entry)
{
    if (!entry || !entry->Flink || !entry->Blink || entry->Flink == entry || entry->Blink == entry) return;
    entry->Flink->Blink = entry->Blink;
    entry->Blink->Flink = entry->Flink;
    entry->Flink = entry;
    entry->Blink = entry;
}

static void hide_from_loader(void)
{
    if (!g_hide_module || !g_self) return;
#ifdef _WIN64
    BYTE *peb = (BYTE *)__readgsqword(0x60);
    BYTE *ldr = *(BYTE **)(peb + 0x18);
    MF_LIST_ENTRY *head = (MF_LIST_ENTRY *)(ldr + 0x10);
    const DWORD mem_off = 0x10, init_off = 0x20, base_off = 0x30;
#else
    BYTE *peb = (BYTE *)__readfsdword(0x30);
    BYTE *ldr = *(BYTE **)(peb + 0x0C);
    MF_LIST_ENTRY *head = (MF_LIST_ENTRY *)(ldr + 0x0C);
    const DWORD mem_off = 0x08, init_off = 0x10, base_off = 0x18;
#endif
    if (!peb || !ldr || !head) return;
    MF_LIST_ENTRY *link = head->Flink;
    for (int guard = 0; guard < 4096 && link && link != head; ++guard, link = link->Flink) {
        BYTE *entry = (BYTE *)link;  /* InLoadOrderLinks 是表头，位于结构偏移 0 */
        if (*(HMODULE *)(entry + base_off) == g_self) {
            unlink_loader_entry((MF_LIST_ENTRY *)entry);
            unlink_loader_entry((MF_LIST_ENTRY *)(entry + mem_off));
            unlink_loader_entry((MF_LIST_ENTRY *)(entry + init_off));
            logf_msg("module hidden from loader lists");
            return;
        }
    }
}

static int g_seen_window = 0;
static int g_empty_ticks = 0;

static BOOL CALLBACK has_client_window(HWND window, LPARAM param)
{
    DWORD process = 0;
    GetWindowThreadProcessId(window, &process);
    if (process != GetCurrentProcessId()) return TRUE;
    if (!IsWindowVisible(window) || IsIconic(window)) return TRUE;
    RECT rect;
    if (!GetClientRect(window, &rect)) return TRUE;
    if ((rect.right - rect.left) * (rect.bottom - rect.top) < 200 * 200) return TRUE;
    *(int *)param = 1;
    return FALSE;
}

/* ------------------------- 外置聊天框 ------------------------- */

/* 关键字直接用码位写，避免源文件编码影响匹配。 */
static const wchar_t kChatWord[] = { 0x804A, 0x5929, 0 };      /* 聊天 */
static const wchar_t kFloatWord[] = { 0x60AC, 0x6D6E, 0 };     /* 悬浮 */

static void lower_w(wchar_t *text)
{
    for (; *text; ++text) {
        wchar_t lower = (wchar_t)towlower(*text);
        if (lower != 0) *text = lower;
    }
}

static void image_name_of(HWND window, wchar_t *out, DWORD count)
{
    DWORD process_id = 0;
    out[0] = 0;
    GetWindowThreadProcessId(window, &process_id);
    if (!process_id) return;
    HANDLE process = OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, FALSE, process_id);
    if (!process) return;
    DWORD size = count;
    if (!QueryFullProcessImageNameW(process, 0, out, &size)) out[0] = 0;
    CloseHandle(process);
    wchar_t *slash = wcsrchr(out, L'\\');
    if (slash) memmove(out, slash + 1, (wcslen(slash + 1) + 1) * sizeof(wchar_t));
}

static int is_skeleton_class(const wchar_t *cls)
{
    static const wchar_t *names[] = {
        L"cefbrowserwindow", L"chrome_widgetwin_0", L"chrome_widgetwin_1",
        L"chrome_renderwidgethosthwnd", L"chrome_systemmessagewindow",
        L"msctfime ui", L"ime", L"default ime", L"csettingdialog", L"messaging", L"static",
    };
    unsigned i;
    if (wcsncmp(cls, L"chrome_", 7) == 0) return 1;
    for (i = 0; i < sizeof(names) / sizeof(names[0]); ++i) {
        if (wcscmp(cls, names[i]) == 0) return 1;
    }
    return 0;
}

static int is_chat_window(HWND window)
{
    if (!IsWindowVisible(window) || IsIconic(window)) return 0;
    RECT client;
    if (!GetClientRect(window, &client)) return 0;
    if ((client.right - client.left) < 200 || (client.bottom - client.top) < 200) return 0;

    wchar_t cls[256] = L"";
    wchar_t title[512] = L"";
    wchar_t image[MAX_PATH] = L"";
    GetClassNameW(window, cls, 256);
    GetWindowTextW(window, title, 512);
    image_name_of(window, image, MAX_PATH);
    lower_w(cls);
    lower_w(title);
    lower_w(image);
    if (is_skeleton_class(cls)) return 0;

    /* 聊天框宿主进程：AirAloneChat.exe，窗口是 Flash AIR 的 ApolloRuntimeContentWindow */
    if (wcscmp(image, L"airalonechat.exe") == 0 &&
        wcscmp(cls, L"apolloruntimecontentwindow") == 0) {
        return 1;
    }
    /* 其余只认微端进程里标题/类名带关键字的窗口 */
    if (wcscmp(image, L"microclient.exe") != 0 && wcscmp(image, L"microclient64.exe") != 0 &&
        wcscmp(image, L"airalonechat.exe") != 0) {
        return 0;
    }
    if (wcscmp(cls, L"ssjj_mainwnd") == 0) return 0;
    if (wcsstr(title, kChatWord) || wcsstr(cls, kChatWord) ||
        wcsstr(title, L"chat") || wcsstr(cls, L"chat") ||
        wcsstr(title, kFloatWord) || wcsstr(cls, kFloatWord)) {
        return 1;
    }
    return 0;
}

static BOOL CALLBACK hide_chat_window(HWND window, LPARAM param)
{
    (void)param;
    if (!is_chat_window(window)) return TRUE;
    ShowWindow(window, SW_HIDE);
    if (GetTickCount() - g_last_chat_log >= 5000) {
        g_last_chat_log = GetTickCount();
        logf_msg("hide chat window %p", (void *)window);
    }
    return TRUE;
}

/* 外置聊天框挂在微端主窗口下面：EnumWindows 拿不到它，得再走一遍子孙窗口。 */
static BOOL CALLBACK hide_chat_in_children(HWND window, LPARAM param)
{
    wchar_t image[MAX_PATH] = L"";
    (void)param;
    if (!IsWindowVisible(window)) return TRUE;
    image_name_of(window, image, MAX_PATH);
    lower_w(image);
    if (wcscmp(image, L"microclient.exe") != 0 && wcscmp(image, L"microclient64.exe") != 0)
        return TRUE;
    EnumChildWindows(window, (WNDENUMPROC)hide_chat_window, 0);
    return TRUE;
}

static void hide_chat_windows(void)
{
    EnumWindows((WNDENUMPROC)hide_chat_window, 0);
    EnumWindows((WNDENUMPROC)hide_chat_in_children, 0);
}

static BOOL CALLBACK keepalive_window(HWND window, LPARAM param)
{
    DWORD process = 0;
    int *count = (int *)param;
    GetWindowThreadProcessId(window, &process);
    if (process != GetCurrentProcessId()) return TRUE;
    if (!IsWindowVisible(window) || IsIconic(window)) return TRUE;
    RECT rect;
    if (!GetClientRect(window, &rect)) return TRUE;
    if ((rect.right - rect.left) * (rect.bottom - rect.top) < 200 * 200) return TRUE;
    if (GetForegroundWindow() != window) {
        PostMessageW(window, WM_ACTIVATEAPP, TRUE, 0);
        PostMessageW(window, WM_ACTIVATE, WA_ACTIVE, 0);
        if (*count < MAX_WIN_TRACK) {
            logf_msg("keepalive -> hwnd %p", (void *)window);
            ++(*count);
        }
    }
    return FALSE;
}

static DWORD WINAPI guard_thread(LPVOID unused)
{
    (void)unused;
    /* DllMain 返回前不能做线程挂起/内联钩子安装；先让加载器锁释放。 */
    Sleep(200);
    install_hooks();
    hide_from_loader();
    DWORD last_keepalive = 0;
    DWORD last_chat = 0;
    while (TRUE) {
        if (g_block_exit) {
            /* 用户真的关掉客户端窗口后放行退出，别再让游戏变成关不掉的僵尸进程。 */
            int found = 0;
            EnumWindows((WNDENUMPROC)has_client_window, (LPARAM)&found);
            if (found) {
                g_seen_window = 1;
                g_empty_ticks = 0;
                if (InterlockedCompareExchange(&g_allow_exit, 0, 0)) {
                    InterlockedExchange(&g_allow_exit, 0);
                    logf_msg("client window back, exit blocking resumed");
                }
            } else if (g_seen_window) {
                if (++g_empty_ticks == 10) {
                    InterlockedExchange(&g_allow_exit, 1);
                    logf_msg("client window gone for 2s, exit allowed (blocked so far: %d)", g_blocked_exits);
                }
            }
        }
        if (g_hide_scaling) {
            close_scaling_dialogs();
        }
        if (g_hide_chat && GetTickCount() - last_chat >= 1000) {
            hide_chat_windows();
            last_chat = GetTickCount();
        }
        if (g_keepalive && GetTickCount() - last_keepalive >= (g_keepalive_ms ? g_keepalive_ms : 2000)) {
            int sent = 0;
            EnumWindows((WNDENUMPROC)keepalive_window, (LPARAM)&sent);
            last_keepalive = GetTickCount();
        }
        Sleep(200);
    }
    return 0;
}

BOOL WINAPI DllMain(HINSTANCE instance, DWORD reason, LPVOID reserved)
{
    (void)reserved;
    if (reason == DLL_PROCESS_ATTACH) {
        g_self = instance;
        DisableThreadLibraryCalls(instance);
        InitializeCriticalSection(&g_lock);
        read_config();
        load_original();
        logf_msg("version proxy attached (pid %lu)", GetCurrentProcessId());
        HANDLE thread = CreateThread(NULL, 0, guard_thread, NULL, 0, NULL);
        if (thread) CloseHandle(thread);
    } else if (reason == DLL_PROCESS_DETACH) {
        logf_msg("version proxy detached");
        DeleteCriticalSection(&g_lock);
    }
    return TRUE;
}
