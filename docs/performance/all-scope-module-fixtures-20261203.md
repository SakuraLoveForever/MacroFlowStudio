# 四项严格模块 fixture 与绑定性质（2026-12-03）

## 范围与事实

本批修复四个明确的测试边界漂移，不改产品/UI，不接触已有 dirty `tests/test_player.py`。涉及 `tests/test_module_search_and_wait.py`、`tests/test_plugin_conditions.py`、`tests/test_plugin_ui.py`、`tests/test_qt_trigger_editor.py`，新增 `tests/test_module_binding_properties.py`。

旧 fixture patch `registered_module_object`，实际 owner 已改为 `load_module_objects` 和严格 action/recognition 仓库快照；flat `recognize/template` 字典也不再是可执行模块对象。历史 `8cddb128` 引入拆分，`bb431d55` 修复拆分引用与启用状态，`02e5b6d6` 修复一个仓库快照内解析动作和识别，并保留仅识别的触发器用途。本批直接复用现有 constructors 和 resolver，没有给产品新增旧格式兼容。

四项原意保持：

- 配置的 5,000 ms 开始等待先于首次真实识别探针；现在提供 action + recognition，patch 实际读取边界，并核对只读一次指定 action key。
- 文字插件条件保留 expected_text、equals 和区域规则，正确调用文字 detector，不误走图片 detector。
- 插件条件接受图片识别；缺失、数字识别和没有前置识别的 special action 仍拒绝。后两类用真实严格对象表达，不再以旧 category 字段冒充模块类型。
- Qt 触发器绑定仍覆盖模板与区域，绑定保持原模块 key；直接识别模块是现有受支持契约。

所有原业务断言保留，没有删除、放宽或新增 skip。四模块原样 RED 27 tests、4 ERROR、1 skip；修复后原 27 tests OK、同 1 skip。

## 三项生成性质

新增纯后台 `ModuleBindingProperties`，各 100 个确定性生成例：

1. **单快照执行**：生成图片/文字/数字/进程四类识别和有效区域；即使下一次仓库读取会返回变化后的定义，实际执行仅 `load_module_objects(key='a')` 一次，探针和分支仍使用原始动作/识别，原仓库不被修改。映射 `02e5b6d6` 的实际修复意图。
2. **类型职责**：识别模块可以构造触发器引用，动作模块可以按 switch/global 分类构造执行行；识别模块始终不直接成为执行行。绑定使用同一识别模板/区域，但执行 key 保留 action 身份，仓库不变。
3. **拒绝失效定义**：disabled action、disabled recognition、缺失 recognition、recognition 被重设为 action 四类定义都拒绝构造可执行引用，不修改仓库。对应 `bb431d55` / `02e5b6d6` 的启用状态和类型隔离契约。

这些有限生成例不是普遍正确性或全库形式化证明；没有实际截图、OCR、进程查询或输入。

两个内存隔离变异均被性质捕获：重新读取仓库导致 2 次读取而非 1 次；移除 action enabled guard 使 disabled action 被接受。最终两项各 `FAILED (failures=1)`，不是导入错误。缩减例分别为 image + `(0,0,1,1)` 区域，以及 disabled_action + 最小区域。入口 `.tmp/all-scope/module-fixtures/module_binding_mutants.py`，日志 `.tmp/test-logs/all-scope-module-fixtures-mutant-{snapshot,enabled}.log`。

首次快照变异探针因克隆 globals 没有跟随读取 Mock，错误落到真实仓库并抛 ValueError；该诊断错误保存在 `all-scope-module-fixtures-mutant-snapshot-invalid-probe.log`，不算缺陷敏感性成功。改为显式转发当前隔离读取边界后，最终失败来自“调用 2 次”的真实断言。未修改产品文件。

复用现有标准库 [unittest.mock](https://docs.python.org/3.13/library/unittest.mock.html)、现有 module constructors/resolver 和已安装 Hypothesis，没有安装依赖或新增框架。

## 实际验证

项目根目录，沿用项目后台环境：

- RED：`C:/Python313/python.exe tests/run_headless.py tests.test_module_search_and_wait tests.test_plugin_conditions tests.test_plugin_ui tests.test_qt_trigger_editor`，27 tests、4 ERROR、1 skip，退出 1。日志 `all-scope-module-fixtures-red.log`。
- 原四模块 GREEN：同命令，27 tests OK、1 skip，退出 0。日志 `all-scope-module-fixtures-green1.log`。
- 加三项性质：上述命令追加 `tests.test_module_binding_properties`，30 tests OK、1 skip，退出 0。日志 `all-scope-module-fixtures-properties.log`。
- 最终相关验证：

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_module_search_and_wait tests.test_plugin_conditions tests.test_plugin_ui tests.test_qt_trigger_editor tests.test_module_binding_properties tests.test_module_binding_schema tests.test_module_redesign tests.test_bound_guard_schema --timeout 180
```

结果 **92 tests OK，1 skip**；imports/tests/compile 均退出 0，阶段耗时 0.639 / 9.593 / 0.540 秒。报告 `.tmp/test-logs/dev-check-related-1796289546029081300.json`，入口日志 `.tmp/test-logs/all-scope-module-fixtures-related.log`。所有简名日志位于 `.tmp/test-logs/`。

唯一 skip 仍是 `test_duration_defaults_to_seconds_without_changing_stored_time`，原后台守卫理由为需要真实窗口/截图/输入；RED、GREEN 和最终相关范围一致，未更改跳过策略。

- 五个变更/新增 Python 文件显式 `-m py_compile` 和定向 `git diff --check` 退出 0。已有 LF/CRLF 警告保留，没有改无关文件。

没有本批全量重跑、GUI、游戏、协议、构建或性能采样；不能由 92 项推导新的全仓失败总数。候选待 fresh reviewer，未提交。

## 明确保留的其他问题

这不是原八项模块相关标题全部解决：`test_script_editing.py` 的 disabled 独立测试和旧 special action 展开预期、`test_module_click_latency.py` 的 wait-until-disappears 旧回调行为、`test_process_detection.py` 的绑定进程名遇动作合并迁移，均存在额外契约分歧。尤其后者已使用严格 fixture，`d7d80401` 把 close_process 改写为 close_app 时不携带识别上下文；需要另批核对现行行为，不将它伪装为只缺 module_kind，也不为全量绿色恢复退役路径。
