# 后台验证器：明确 Qt 平台子进程拦截

日期：2026-12-02。基线：`bcbcc636`，本阶段只修改后台测试运行器及新增回归，不修改产品业务。状态：候选冻结，待协调者安排独立审查。

## 已复现问题

Task11 扩大检查运行 `tests.test_qt_ui_font_scale` 时，原 `gui_subprocess_requested` 只识别 `-c` 内直接 Qt/Tk 构造与应用入口，漏过 `from tests.test_qt_ui_font_scale import check_settings_control; check_settings_control()` 的间接函数调用。其 `subprocess.run` 明确传入 `QT_QPA_PLATFORM=offscreen`，四个离屏 Qt 子进程在原 guard 下实际启动，随后全部退出；没有操作可见软件窗口。该行为违反当前任务更严格的禁止离屏验证边界，不能将其算作获准视觉验收。

原报告 `.tmp/test-logs/dev-check-related-1796193294206154700.json` 与对应日志保留。114 tests，2 failures/18 skips；imports exit0，tests exit1，compile 因 fail-fast 未运行。两项失败分别为旧固定44宽断言与旧 catalog Mock 不可迭代，由 Task11 在其授权范围处理。本阶段未再次启动任何 GUI/offscreen 子进程。

## 最小修复及能力来源

复用标准库与既有 runner 的 OS 边界，不加依赖，不跟踪导入函数源码，不创建通用沙箱：

- [Python subprocess 官方文档](https://docs.python.org/3/library/subprocess.html)：`run` 使用 `Popen`；明确 `env` 替代继承环境。`None` 使用当前 `os.environ`，`{}` 是明确空环境，不回退到父环境。
- [Qt QGuiApplication 官方文档](https://doc.qt.io/qt-6/qguiapplication.html#platformName-prop)：Qt 平台选择属于 GUI 平台能力；offscreen 仍是 GUI 应用，不等同 QCoreApplication。
- [pywin32 CreateProcess 上游接口](https://github.com/mhammond/pywin32/blob/main/win32/src/win32process.i)：第七个 `newEnvironment` 参数传字典或 None（继承）。沿用既有 CreateProcess 拦截点。

`gui_subprocess_requested(command, environment=None)` 在原直接构造/应用入口检查之前识别：有效 `QT_QPA_PLATFORM` 配置，以及 `-platform name`/`-platform=name` 参数。Popen 的关键字或第11个位置 env、CreateProcess 的第7个位置或 `newEnvironment` 显式值均送入判定；无显式环境才继承。skip 理由明确包含 Qt 平台。游戏进程/ taskkill 仍先以失败阻止，不能因平台环境而降成 skip。

明确的平台配置统一作为 GUI 测试意图拦截，即使命令表面只有间接函数或没有直接构造文本。没有配置平台的普通 Python、compile 与真实 QtCore 子进程仍可执行；guard 不自动删除用户环境改变测试含义。当前仓库文本交集检查发现另三份测试同时出现 QCoreApplication 与 QT_QPA_PLATFORM，实际是对 QWidget 发事件的离屏 GUI 测试，不是需要平台环境的纯 QtCore worker。

边界：没有平台配置、没有直接构造文本的任意间接函数仍不进行递归源码分析；该修复针对已确定的 GUI 意图，不宣称能隔离任意代码或覆盖所有 GUI 启动方式。

## 验证与保留证据

所有命令在项目根目录运行，Python `C:/Python313/python.exe`，环境：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
```

1. 原基线：

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_headless_process_boundaries tests.test_headless_failure_policy tests.test_log_preferences
```

25 tests，23通过/2跳过，exit0；`.tmp/test-logs/headless-guard-baseline.log`。两个跳过为原偏好 GUI fixture，不是新增加的测试豁免。

2. TDD：新增 `tests.test_headless_gui_subprocess` 首跑 exit1，5 failures/9 errors，保留 `.tmp/test-logs/headless-guard-red.log`。原接口不接收 environment 导致 TypeError，继承配置及两OS后端确实未被拦截。该首轮因直接导入已有 TestCase 导致旧8条被重复收集，随后改为模块引用，不删除原覆盖。首次修复后组合33 tests/2skip/exit0，日志 `headless-guard-green.log`。

3. 扩大回归：

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_headless_gui_subprocess tests.test_headless_process_boundaries tests.test_headless_failure_policy tests.test_log_preferences tests.test_qt_core_lifecycle
```

39 tests，37通过/2跳过，exit0，日志 `.tmp/test-logs/headless-guard-expanded.log`。新增12条没有 skip，覆盖显式/继承/空替代环境、平台参数、Popen位置/关键字和CreateProcess位置/关键字 OS 边界、game优先失败、四个真实font harness入口。OS边界测试将native Popen/CreateProcess替换成记录器，断言调用次数为零；四个check函数本身从未执行。另有一条真实 QCoreApplication 子进程成功输出 `QCoreApplication`，无GUI构造，验证非GUI子进程仍可运行。

4. 最终候选：

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_headless_gui_subprocess tests.test_headless_process_boundaries tests.test_headless_failure_policy tests.test_log_preferences tests.test_qt_core_lifecycle --timeout 180
C:/Python313/python.exe -m compileall -q tests/run_headless.py tests/test_headless_gui_subprocess.py
git diff --check -- tests/run_headless.py tests/test_headless_gui_subprocess.py docs/headless-subprocess-20261202.md
```

完整dev_check的公共契约及指定相关集合：64 tests，62通过/2跳过；imports/tests/compile均exit0。报告`.tmp/test-logs/dev-check-related-1796193591661072000.json`，入口`.tmp/test-logs/headless-guard-dev-check.log`。新增正式测试12项均执行，不把原业务失败改为成功。额外精确compile、diff-check及新文本末尾空白检查均exit0，日志`headless-guard-final-checks.log`。

## 第1轮独立审查失败与第2候选

reviewer 的 fake-native 独立探针复现显式普通字典环境键大小写漏检：Popen 的 `qt_qpa_platform` 与 CreateProcess 的 `Qt_Qpa_Platform` 均到达记录器，2项失败；没有启动 GUI。原探针`.tmp/macro-headless-guard-review1/review_environment_case.py`及`.tmp/test-logs/headless-guard-review1-environment-case.log`保留，不覆盖。

[Microsoft 官方说明](https://learn.microsoft.com/en-us/dotnet/api/system.environment.getenvironmentvariable?view=net-10.0#remarks)明确 Windows 环境变量名不区分大小写，普通Python字典的`.get`却区分。第二候选以现有环境映射逐键比较`name.upper()`和`QT_QPA_PLATFORM`，仍只判断非空真实配置；不增加源码追踪、兼容框架或环境改写。

新增正式回归对小写/混合键在Popen位置及关键字、CreateProcess位置及关键字四个OS边界逐一验证零native调用，并保留空值允许。先运行该单条回归：1 test、2 failures、exit1，日志`.tmp/test-logs/headless-guard-round2-case-red.log`；最小修复后同命令1 test通过、exit0，日志`headless-guard-round2-case-green.log`。每次native后端均为mock，无GUI/offscreen子进程。

第2候选完整命令与第4项相同，65 tests，63通过/2跳过；imports/tests/compile均exit0。报告`.tmp/test-logs/dev-check-related-1796193849260199700.json`，入口`headless-guard-round2-dev-check.log`。新增正式测试共13项无skip。额外精确compile、限定diff-check和末尾空白检查exit0；日志`headless-guard-round2-final-checks.log`。新冻结清单`.tmp/macro-headless-guard/candidate-round2-sha256.json`，第一候选清单保留；等待fresh reviewer复验。

## 未验证

未执行可见或离屏GUI、实际字体/DPI/视觉、游戏操作、全量、EXE/ZIP或性能测量。该阶段没有性能收益声明，也不代表整个项目测试通过。候选文件SHA-256见`.tmp/macro-headless-guard/candidate-sha256.json`；独立审查由协调者另行安排。

## 独立复验

第2轮fresh reviewer PASS。三个候选首末hash一致；完整related65项、63通过/2跳过，imports/tests/compile均exit0，报告`.tmp/test-logs/dev-check-related-1796193935095490700.json`。原首轮大小写失败探针2/2通过，Popen/CreateProcess均未到达fake native，日志`.tmp/test-logs/headless-guard-review2-case-regression.log`。精确compile与限定diff-check通过。四字体harness仅假后端验证，未执行check函数；真实纯QtCore子进程通过。明确平台配置统一skip，不递归追踪任意间接函数，也不是通用沙箱。该修复阶段未运行GUI，不抹去设置阶段此前四个offscreen子进程误运行事实。
