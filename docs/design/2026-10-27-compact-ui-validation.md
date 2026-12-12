# 紧凑 UI 与分页面角色验证

后续说明：本页为当时验证记录；其中六项失败现已继续修复，详见 [全量回归修复记录](../research/2026-10-27-full-regression-repairs.md)。

2026-10-27。源码入口仍为 `run.bat`，没有构建 exe 或 ZIP，没有启动、操作或截图软件界面。

## 实现范围

- 六个主页面及弹窗使用的共享页头、卡片标题支持分行；工具栏复用 Qt 官方 FlowLayout 示例，保留 BSD-3-Clause 版权与许可。
- 模块、工作流、脚本、设置的密集按钮与选项换行；脚本的前置窗口配置分组，长路径和运行状态可折行。
- 插件后台入口改为统一条目，名称/说明与操作区分开；本地插件长描述不再挤走操作。条件表格限制列宽并保留模型 tooltip，可拖动列边界查看内容。
- 卡片按宽度切换一/两列，不再限制最大工作区宽度；导航从 238 缩至 216 个逻辑像素，调整标题、边框与蓝灰表面色。
- 六页面分别显示笔记本、钢笔、水晶、齿轮、记录册、整理发饰的雷姆。静态 PNG 随源码保存，按需缓存，不增加动画或常驻重绘。

## 本次验证

使用 `C:/Python313/python.exe`，`PYTHONPATH=.deps;src;.`，`QT_QPA_PLATFORM=offscreen`。系统 PATH 默认 Python 3.14 与项目 NumPy 二进制版本不匹配，因此不用于验证。

以下 58 项后台测试通过：

```powershell
C:/Python313/python.exe -m unittest tests.test_qt_responsive_ui tests.test_qt_compact_layout tests.test_qt_page_density tests.test_qt_cards tests.test_qt_theme tests.test_qt_rem_layout tests.test_qt_control_contracts tests.test_qt_scripts_page_build tests.test_qt_workflow_page_build tests.test_qt_interval_plugins tests.test_qt_settings_disclosure
C:/Python313/python.exe -m compileall -q src/macroflow/ui/qt
git diff --check
```

新增回归覆盖：240/420/800 宽度下完整按钮和行间无交叠；420/780/1400 宽度及 10/13pt 字体下页头无标题/按钮碰撞；长插件元数据；展开脚本信息后与库并排；超长路径、窗口名及运行状态；六张独立透明图片、页面映射及缓存。

独立只读审查没有发现新增缺陷。审查代理在隐藏控件上手动计算布局：824×650 页面（对应最小主窗口减去导航）下，长插件描述留在 756×190 条目中，卡片高度按内容分配，没有显示窗口或截图。

## 全量回归的既有问题

全量通过任务临时包装器调用 `tools/run_headless_tests.py`：禁止 QWidget.show、真实窗口/截图/输入；跳过发布产物校验。本轮没有把全量回归宣称为通过。

全量运行先遇到 Windows multiprocessing 不能从 stdin 恢复主脚本的问题，改为真实临时文件。随后因 QCoreApplication 与 QWidget 混用在设置页测试中原生退出；设置页测试单独进程运行通过。增加仅用于本次验证的 QApplication 类型保护后，遇到另一个测试夹具的原生退出。该测试在 HEAD `734a9ab` 的原始源码快照上同样退出，原生退出码 `-1073740791`；余下模块另起进程完成，尾段共 842 项，跳过 26 项。

以下六项失败均在修改前 HEAD 快照的独立目录中复现，未混入 UI 提交修复：

| 测试 | 原有问题 |
|---|---|
| `test_global_detect.GuardRegistrationTests.test_a_newly_registered_guard_is_scanned_without_waiting` | 新守卫注册后 poll 返回 None |
| `test_key_sequence_mouse.KeySequenceMouseTests.test_mixed_sequence_order_counts_and_gaps` | 鼠标停放行为与测试的未调用预期不符 |
| `test_qt_callback_integrity.QtCallbackIntegrityTests.test_every_direct_self_call_and_callback_resolves` | AppContext 调用缺失的 `_relocate_script_guards` |
| `test_qt_module_editor.ModuleEditorValidationTests.test_threshold_interval_and_second_match_ranges` | 校验没有抛出预期异常 |
| `test_qt_numeric_controls.NumericControlsTests.test_units_steps_wheel_and_compact_action_fields` | 测试对字段父组件层级的假设不符 |
| `test_qt_referenced_script.PlayScriptTests.test_forwards_repeats_and_activation_settings` | 播放器测试替身缺少 `set_restart_handler` |

尾段另有 `test_workflow_recovery.SupervisorTests.test_a_stalled_heartbeat_stops_the_run_only_once` 的 GBK 读取 UTF-8 日志错误；HEAD 快照同样复现。使用 `-X utf8` 单独重跑通过，未修改恢复服务。

本机完整日志保留于忽略目录：`tmp/compact-ui-full-tests-final.log`、`tmp/compact-ui-full-tests-tail.log`、`tmp/compact-ui-baseline-tests.log`、`tmp/compact-ui-baseline-other-tests.log`、`tmp/compact-ui-baseline-startup.log`、`tmp/compact-ui-baseline-encoding.log`。临时包装器与原始源码快照不提交。

此验证证明后台布局合同和资源接线；依照 AGENTS.md，没有进行实际界面的目视验收。
