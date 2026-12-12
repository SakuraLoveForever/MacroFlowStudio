# Launcher、文件动作与回调身份检查（2026-12-03）

## 范围与基线

本批仅修改四个初始 clean 测试文件与本文：`test_qt_script_launcher.py`、`test_qt_callback_integrity.py`、`test_qt_document_file_actions.py`、`test_plugin_playback_lifecycle.py`。没有产品/UI 修改、依赖安装或源码迁移，不改已有 dirty 的 `motion_geometry.py` / 攻击工具。

先等待其他 agent 的独占 profile 完成，收到解除通知后才运行 RED。四个完整模块原样为 **28 tests，3 FAIL / 9 ERROR / 1 skip**，对应阶段三仍存在的 12 个标题，不是仅九项缺字段。日志 `.tmp/test-logs/all-scope-launcher-red.log`。

## 按实际拥有者修复 fixture

- **主入口**：给 shell 明确 `_scheduled_session=None`，符合 `170818a6` 的真实初始化；不修改当前 `run_current` 延迟任务取消逻辑。
- **保存服务**：复用真实 `ScriptSession`、`LibraryRefresh`、`AppContext.save_script/request_save_script/reject_pending_script_save`。文件复制与文本转换仍真实写入临时目标并核对原字节/动作。`.py/.txt` 的非迁移同步支路不创建 reference worker，测试额外检查 preparation 仍为 None、refresh 不 running。
- **源码控件**：只补当前按钮、document state/header 等实际初始化状态，绑定真实 summary 和 `_set_editor_actions`；隐藏动作模型明确为空，真实函数发现状态相等后直接返回。没有把整个同步方法或策略替换成空函数。
- **构造协议**：在已有 QObject/control factory 隔离上补 `width()` 和新增 `primary_button` 工厂边界。原菜单、三个快捷键的回调/上下文、信号连接检查全部保留；额外要求实际配置的快捷键、菜单及按钮 callback 可调用，避免 Mock.connect 接受 None 掩盖错误。没有构建 QWidget。
- **录制**：fixture 使用真实静态 `_source_document`，继续调用真实 record_action 和 session 插入路径。
- **插件射击**：补敌人 snapshot 的必需 `boss=False`，保留真实 BattleFrame/PlaybackService 和“插件前放开射击、插件后恢复、完成一次”的原事件序列；不改目标选择策略。

## 两处旧断言的契约核对

这些断言不是仅替换字段后照旧成立，因此明确记录更新，而非声称每条旧调用断言原样保留。

### JSON 当前动作运行与逻辑源码保存

已阅读 `b49a1bdadc8a06063753992787176880670d1e6a` 的实际 diff：`run_all` 对非逻辑源码直接调用 `context.start_script`，由其处理当前动作/源码缓冲与验证，不再要求页面先调用 `save_if_dirty`。

原 `test_json_run_saves_existing_action_edits_before_playback` 更名为 `test_json_run_uses_current_action_edits_without_forcing_save`：使用真实磁盘 JSON 和真实 session.update_action/start_script，断言实际播放边界收到修改后的当前动作、次数准确、原磁盘内容未被强制改写；再插入无效动作，要求验证失败且没有第二次播放。

另增 `test_logic_source_run_requires_successful_save_when_dirty`，覆盖仍要求保存的逻辑源码支路：保存失败时不得运行，成功后才按原 repeats/globals 进入引用播放。保存前运行的业务约束保留在当前适用域，不强迫产品恢复过时的页面调用顺序。

### 记事本：未保存脚本的保存/取消与源码提示

`c6d853e323adc3f3789c35e7f12af4e0e74320c7` 引入脚本无路径时先 save，以及 `.py/.txt` 编辑后“下次运行读取最新内容”的提示。脚本取消保存就返回，不应继续要求旧的“先保存”警告；工作流未保存告警仍逐字验证，已有 dirty 文件依旧禁止启动记事本。

测试现在分别验证取消不启动 QProcess、不产生伪错误；另增真实 session.save 创建目标后才能通过文件存在/dirty 检查并调用隔离的 QProcess。原始路径、带空格参数、SystemRoot、失败/权限错误和 JSON 重新打开提示的断言均保留，`.py` 提示改按当前实际契约检查。

## 回调审计的域、反例与限制

旧检查在派生类只查本类实例赋值和 class hasattr，误报父类 `chart/_image_ready` 字段，以及 `_RowReordering` 在实际 Qt 消费者中可用的方法。保留原 **直接 self 调用/参数引用** AST 遍历，仅补两类解析：

1. 从本次真实项目 class AST 收集实例赋值，经每个接收者的实际 MRO 合并字段。
2. 对非 QObject mixin，将要求分别交给本次审阅范围内 **每一个**实际 Qt 消费者 MRO 验证；不把不同消费者的名称并成一个可满足集合。

新增两个固定负例：父字段应通过但 `self.chrat()` 必须报错；两个 Qt mixin 消费者中一个缺 required 方法，必须报该消费者。没有忽略类或名称白名单，也没有实现一般 Python 解释器。

**保留的 MISS：** 首次诊断删除真实 `copy_selected`，单独运行直接 AST 检查仍通过，退出 0；它处于 tuple 后再绑定到 loop callback 的间接路径，不在该扫描域。日志 `all-scope-launcher-mutant-callback-indirect-miss.log` 保留，这是“单独静态审计覆盖所有回调”主张的反例，不计为变异捕获成功，不静默扩大解释器范围。

随后分别验证两个实际路径：

- 删除真实 `_sync_from_context`：静态审计确实 `FAILED (failures=1)`，指出 `scripts.py:354` 缺失直接 callback。
- 删除真实 tuple callback `copy_selected`：实际构造协议检查 `FAILED (errors=1)`，在构建真实 callback tuple 时因缺方法抛 AttributeError，不是合成 helper 断言或环境失败。

因此当前直接扫描与实际构造协议互补，但不宣称所有间接路由都已覆盖。

## 历史录制修复生成性质

实际 bug 修复 `0401fccab3a25fe9e6404738170f6cc561b50fd5` 补齐 Qt 脚本回调，并在录制完成时检查当前 session 身份；已阅读实际 diff。

新增 60 个确定性生成例：1–5 个坐标 click 记录、是否切换 session。真实 record_action 捕获 callback 后，切换时必须抛错且旧/新两个真实 session 的 draft 均不变、编辑器不刷新；未切换时只向原文档插入一个 folded action 并刷新一次。输入记录列表自身保持不变。

在独立方法副本移除身份 guard，性质得到 **1 assertion failure**，缩减为 `changed=True, steps=[{'type':'click','x':0,'y':0}]`。不把有限生成例称为形式化证明；录制输入本身被边界 spy 隔离，没有真实键鼠事件。

三项最终缺陷探针通过原后台 runner 各退出 1（预期）：stale callback 断言失败、直接 callback 静态断言失败、间接 callback 实际构造 AttributeError。入口 `.tmp/all-scope/launcher/launcher_mutants.py`，最终日志 `.tmp/test-logs/all-scope-launcher-mutant-{recording,callback,shortcut}-final.log`；产品文件未改。

复用真实现有 owner、标准库 [unittest.mock](https://docs.python.org/3.13/library/unittest.mock.html) / AST / 文件能力及现有 Hypothesis，没有新增依赖。

## 实际验证与保留失败

- RED 原四模块：28 tests，3 FAIL / 9 ERROR / 1 skip，退出 1。
- 初次精确 fixture 修正：28 tests，2 FAIL / 1 ERROR / 1 skip；剩余为上述 JSON 保存旧断言与记事本旧契约，日志 `all-scope-launcher-progress1.log`。
- 中途插入新用例时曾拆开旧 dirty-document 断言块，py_compile 报第 118 行缩进错误；恢复原断言块后编译通过。该工具输出摘要保留在 `all-scope-launcher-edit-diagnostic.txt`，明确不是伪造的重跑日志。
- 第二次增补契约用例：30 tests，1 ERROR / 1 skip；新 JSON fixture 漏 recording 状态，日志 `all-scope-launcher-progress2.log`。随后补明确 running=False，不改产品。
- 四模块最终：**33 tests OK，1 skip**，日志 `all-scope-launcher-green.log`；净增五个测试，另有上述一个诚实更名/重构的旧契约测试。
- 唯一 skip 始终为原 `test_workflow_file_menu_places_notepad_after_open_folder` 的真实窗口要求，未调整后台守卫或增加 skip。

最终相关命令：

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_script_launcher tests.test_qt_callback_integrity tests.test_qt_document_file_actions tests.test_plugin_playback_lifecycle tests.test_script_document_save tests.test_qt_save_targets tests.test_qt_save_guard_identity tests.test_script_reference_prepare tests.test_script_editor_window --timeout 180
```

结果 **102 tests OK，1 skip**；imports/tests/compile 全部退出 0，阶段耗时 0.348 / 6.841 / 0.176 秒。报告 `.tmp/test-logs/dev-check-related-1796293266227706400.json`，入口日志 `.tmp/test-logs/all-scope-launcher-related.log`。四个测试文件显式 py_compile、定向 git diff --check 均退出 0。

简名日志均在 `.tmp/test-logs/`。本批没有重跑全量、性能采样、可见 UI、游戏、协议、构建或安装。最近阶段三完整检查点仍是 9,241 tests、62 FAIL / 132 ERROR / 287 skip；不能从 102 项直接推导新的全仓结果。候选待 fresh reviewer，未提交，四项全局目标保持进行中。
