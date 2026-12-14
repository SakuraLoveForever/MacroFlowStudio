# 老棉裤 1.16 反检测对照与补齐（2026-12-15）

样本：`研究/傻傻居居老棉裤1.16/傻傻居居老棉裤.exe`
SHA-256：`d280ff5f654eaa083440126f6571ec31617fc36a759273a8d1fdda115d33b258`

## 1. 样本侧可确认的事实

- PE 资源 `PATCH/135`（x64，3,125,248 字节）与 `PATCH/137`（x86，506,368 字节）都是伪装成 `version.dll` 的 DLL，导出 17 个 version 符号、序号 1..17，带 `VS_VERSION_INFO` 与 manifest。
- `PATCH/135` 的导入表包含 `SuspendThread`、`GetThreadContext`、`SetThreadContext`、`VirtualAllocEx`、`WriteProcessMemory`、`VirtualProtectEx` 等线程/内存 API，并含宽字符串 `Detours has automatically repaired its import table size`。
- 载荷含 `[+] HookCreateBrowser`、`[+] on function cef_browser_host_create_browser ,try set cookie`，链接 `libcef.dll` 的 cookie 接口；构建路径包含 `...\version_x64_passNp\Release\`。
- 结论：样本的“过检测”不是单纯文件替换，而是 **version.dll 代理 + 进程内 API 内联钩子（Detours）+ Np 绕过构建**；其加密 `.sedata` 段的具体绕过代码仍不可见，不能把未知部分当成已证明的机制。

## 2. 对照表

| 能力 | 样本（静态证据） | 本次修改前 | 本次处理 |
| --- | --- | --- | --- |
| version.dll 代理与 17 个转发导出 | x64+x86 | x64 | 保留并补 x86 产物 |
| 进程内钩子方式 | Detours 内联钩子 | 逐模块改写 IAT | 改为 **MinHook 内联钩子**，IAT 保持原样 |
| 模块自身隐藏 | `passNp` 构建（具体实现加密） | 无，模块枚举可见 | PEB 三条加载器链表摘除自身（`hide_module=1` 默认开） |
| 版本资源/manifest | 有，OriginalFilename=version.dll | 无 | 增加 `VS_VERSION_INFO` + manifest |
| 落盘痕迹 | 未见固定日志名 | `verbose=1` 默认在微端目录生成 `guard.log` | 默认 `verbose=0`；解除时同时清 `guard.log` |
| 符号暴露 | 被壳保护 | MinGW 未 strip，带 guard_* 符号名 | 构建加 `-s` strip；删除 IAT 扫描代码 |
| 防止 6 秒关闭 | 有 | 拦 ExitProcess/TerminateProcess/PostQuitMessage + 丢弃 6000ms SetTimer | 保留，改由内联钩子覆盖全部调用方 |
| 后台保活 | 有 | 周期补 WM_ACTIVATEAPP/WM_ACTIVATE | 保留 |
| 缩放提示屏蔽 | 有 | DPI API 改写 + 进程内关框 + DPI 兼容层 | 保留，DPI 钩子迁到内联钩子 |
| 屏蔽外置聊天框 | 有 | 拦 `wdapp://lobby_chat` 的 CreateProcess + 隐藏窗口 | 保留，CreateProcess 钩子迁到内联钩子 |
| 获取登录信息/强制登录 | CEF cookie 注入 | 未做 | 不纳入反检测：属于凭据写入，仓库已有独立登录缓存 |
| 经典/深度模式、启动器 | 有 | 由 game_screen/DPI 层覆盖 | 不在本次反检测补齐范围 |

## 3. 落地改动

- `tools/version_proxy/minhook/`：引入 MinHook v1.3.3（BSD-2-Clause，许可证保留）。
- `tools/version_proxy/version_proxy.c`：
  - 删除 `patch_iat_in` / `patch_all_modules`，改用 `MH_Initialize` + `MH_CreateHook` + `MH_EnableHook`；守卫函数通过 trampoline 调用原 API。
  - `SetTimer(…, 6000, …)` 丢弃，其它间隔与 DPI 非目标调用原样转发。
  - 新增 `hide_from_loader()`：在 x64/x86 分别按 PEB 偏移遍历 InLoadOrder 链表，摘除自身在 InLoadOrder/InMemoryOrder/InInitializationOrder 三条链表的节点；System32 原版 version.dll 正常保留。
  - `guard.ini` 新增 `hide_module`（默认 1）；`verbose` 默认改为 0；DPI 守卫继续使用 `dpi`。
  - 守卫线程在 DllMain 返回后等待 200ms 再装钩子，避免加载器锁期间挂起线程。
- `tools/version_proxy/version_proxy.rc` / `.manifest`：增加 version.dll 风格版本资源与 manifest。
- `tools/version_proxy/build.ps1`：MinGW x64 构建，编译 MinHook 与资源并 `-s`；`tools/version_proxy/build_x86.cmd`：MSVC BuildTools x86 构建，输出 `version_proxy_x86.dll`。
- `src/macroflow/assets/native/version_proxy.dll`（x64，43,008 字节）与 `version_proxy_x86.dll`（x86，143,872 字节）。
- `src/macroflow/execution/anti_detect.py`：`verify_proxy_dll` 同时识别 x64（0x8664）与 x86（0x14c）并返回 `arch/x64/x86`；`GUARD_DEFAULTS` 默认 `verbose=0`、`hide_module=1`。
- `src/macroflow/execution/microclient_tools_guard.py`：读取微端 EXE 的 PE machine（`client_architecture`），x86 客户端自动选 `version_proxy_x86.dll`，未知/缺失按 x64；`guard_settings` 写入 `verbose=0`、`hide_module=1`；解除安装清理 `guard.log`。

## 4. 验证

- 独立探针（x64 与 x86 各一次）：`guard.ini dpi=120, hide_scaling=1, hide_chat=1, verbose=1` 下
  - `GetDpiForSystem()`、`GetDeviceCaps(LOGPIXELSX)` 返回 120；非 DPI 项 `GetDeviceCaps(BITSPIXEL)` 仍为 32（原函数经 trampoline 转发）。
  - `CreateProcessW("wdapp://lobby_chat")` 返回失败且错误码 5；普通 `cmd.exe` 创建成功。
  - `EnumProcessModules` 结果不含代理模块（`enum_has_proxy=0`），日志记录 `module hidden from loader lists`。
  - x86 探针同样得到 `dpi=120 logx=120 wd_ok=0 normal_ok=1 enum_has_proxy=0`。
- 退出拦截探针（x64，`block_exit=1`）：`SetTimer(6000)` 返回 0、`SetTimer(1000)` 正常；关窗后 2 秒允许退出并转发 `ExitProcess(0)`。
- 后台测试：`C:/Python313/python.exe tools/dev_check.py related tests.test_anti_detect tests.test_scaling_and_tools_guard tests.test_builtin_plugin_release --timeout 600`，imports/tests/compile 全部退出 0。
- 未启动真实游戏/微端界面；真实客户端上反作弊（nProtect/Np 内核驱动）对 PEB 扫内存、线程枚举、系统 DLL 内联钩子的额外检测不在本机可验证范围。

## 5. 剩余风险

- 本修改降低用户态常见检测面（IAT 异常指针、模块枚举、空版本资源、固定日志文件、未 strip 符号），不能保证绕过内核级反作弊的完整内存扫描；样本自身加密载荷是否还有更强的 Np 绕过逻辑无法从静态证据确认。
- x86 产物只在 32 位探针进程中验证，未在 32 位 MicroClient 实机运行；当前游戏客户端目录为 MicroClient_64（x64）。
