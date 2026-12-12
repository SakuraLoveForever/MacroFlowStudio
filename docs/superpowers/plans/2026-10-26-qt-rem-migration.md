# Qt 雷姆界面迁移实施计划

**Spec:** `docs/superpowers/specs/2026-10-26-qt-rem-ui-design.md`

**Goal:** 用 PySide6/Qt 原生桌面界面替换 Tk 界面，先只有雷姆主题，保留业务能力。用户已选择 Qt 路线，授权实现，不再询问是否要开始。

**Tech stack:** Python 3.13、PySide6 Essentials（QtCore/QtGui/QtWidgets）、现有 core/execution/input 业务模块；不引入网页内核或第二套 Python UI 事件循环。选定明确版本并锁定，避免不必要的 Addons。新增 GUI 依赖只安装到项目 .deps。

## 工作区与约束

继续当前 checkout。开始前记录文件清单和 diff，当前已有未提交修改必须保留；原始差异备份为 `.tmp/rem-ui/preexisting.patch`。禁止 reset/stash/checkout、git stage/commit/push，禁止修改真实脚本/工作流/设置等用户数据，禁止终止用户进程。

**禁止启动任何可见或隐藏的应用窗口进行测试，不创建 Tk/Qt Widgets 窗口、不截图、不冒烟、不构建/打包。** 只运行纯逻辑测试、非 GUI QtCore 测试、编译检查。Qt Widgets 测试用替身验证构造协议或模型契约，不能用启动应用代替测试。

功能迁移不允许减少功能、假按钮、TODO、NotImplementedError 或将已有表单降级为必须手写 JSON。旧源码只可在新实现完成、接口接通且审查通过后移除。正式入口切换与删除旧界面由 Codex 最终复核；DeepSeek 先实现完整的新路径并报告覆盖情况。

## 阶段与验证

1. **业务接口解耦**：盘点 RuntimeShell/ExecutionController 的 Tk 依赖，提取纯数据 SessionState、录制/回放/工作流/全局守卫/恢复服务。复用现有 MacroPlayer、MacroRecorder、模型/存储，保持动作语义。注意 detect_overlay 为纯 Win32，可原样复用，不是 Tk 迁移阻碍；不要为不存在的 Tk 依赖重写后端。
2. **Qt 设计系统**：`src/macroflow/ui/qt/` 内实现单一 RemPalette、QSS、基础表单/卡片/导航/提示、静态 PNG 角色资源、原生图标与可访问焦点。不要使用全局动画循环；资源路径同时支持源码与冻结包。QtCore 模型和格式逻辑写后台测试。
3. **编辑与管理界面**：主窗口导航、脚本和工作流 model/view 表格、全部动作配置对话框、模块管理/模块对象表单与代码段编辑器、窗口与进程选择、日志、设置。所有动作必须连接服务层。保留识别测试 5 秒、进程关闭默认不选、所有现有校验与高级设置。
4. **运行体验**：托盘、F8/F9/F10/F12/自定义快捷键、绑定窗口、录制/片段录制、执行小窗 no-activate/DPI/多显示器、四边四角收起/展开动画、异常恢复和独立看门狗。Studio 与 Runner 都要覆盖，恢复子进程参数一致。
5. **插件与持久化**：接通内置/外置插件配置、卡片与执行事件，保存草稿/撤销与恢复/设置，不丢弃用户仓库协议等已有未提交工作；沿用已有数据文件及后端存储。
6. **验收**：列出保留业务测试、待替换 Tk 前端测试、新 Qt 测试矩阵。逐功能检查不存在占位；编译检查、纯后台单测、资源静态校验。整理实际完成/未完成事项，不以旧 Tk 测试通过声称 Qt UI 已验证。Codex 复查后再处理正式入口、旧代码移除、依赖与未来 spec 数据收集及 Git 提交。

每阶段先实现最小端到端可测切片，再扩展下一阶段。可以在同一委托中持续执行全部阶段，遇到缺少可安全推断的信息先依据现有实现确定，不逐项询问。若模型会话容量不足，保留工作并报告可复用的 session ID，便于继续。

## 实现进展（2026-10-26，DeepSeek 实现，待 Codex 审查）

新入口仍在 `src/macroflow/ui/qt`，`run.bat` 与旧 Tk 路径未改动；PySide6-Essentials 6.12.0 + shiboken6 6.12.0 锁定在 `requirements-qt.txt`。

**服务层（`src/macroflow/services/`，无 tkinter）**：actions 目录/校验、ScriptSession/WorkflowSession（撤销重做/复制/移动/跳转引用）、library、module_probe（识别测试）、playback（单播放器线程、暂停/恢复/停止、事件流）、recording、guards（识图/OCR/数字/进程、冷却/保持/超时分支/二次匹配）、workflow（步骤执行、模块/全局/插件、工作流恢复与重跑、分辨率与前台进程最小化）、interval_plugins（定时插件）、recovery、warehouse、module_library（模块批量加入/移除/引用扫描）。

**Qt 界面（`src/macroflow/ui/qt/`）**：雷姆主题（QPalette+QSS+静态立绘）、主窗口侧栏/顶栏/状态栏/托盘、脚本页（库/动作表 + 37 类动作原生动编辑、整脚本录制与“录制动作”折行录制成一条 `recorded_input`、录制内容可单独编辑与重新录制、片段执行、撤销重做、分类与触发、内嵌触发条件编辑器）、工作流页与步骤编辑器（含冒险自动进房章节配置、第 2 次起重复起始行）、模块管理/模块编辑器/引用与批量加入脚本、插件页（定时插件、后台游戏、进程缺失重启、外置插件、仓库一键开启）、仓库窗口、冒险窗口、日志页、设置页（录制/窗口绑定/执行/热键/分辨率/说明）、执行小窗（no-activate、靠边收起、拖动保存位置）、浮动通知、Studio 入口与 Runner、`--watchdog`/`--recover-workflow`/`--open-script`/`--new-script`/`--edit-module` 启动参数。

此外，动作编辑器的 `page` 动作已有完整原生页面动作编辑器（战斗界面内存/大厅整页截图、等待出现/消失/立即判断、超时与跳转、点击坐标与按键次数、执行后延时、结果提示），对齐旧 `ui/dialogs/page_action.py` 的保存校验。

日志已对齐旧版三路：`services/log_store.py` 每次启动在 `logs/日期/` 下新建 `MacroFlow_*.log`（事件，带 `[HH:MM:SS] [鼠标 x,y]` 前缀，30 秒内相同消息合并并补“重复 N 次”）、`MacroFlow_trace_*.log`（执行明细：每行动作的时间/行号/动作/等待与耗时，模块内部细节以 “└ ” 缩进）和 `MacroFlow_global_*.log`（工作流/脚本全局模块的识别观测、触发与失败）。日志页对应事件日志/执行明细/全局模块（工作流与脚本双栏）三个视图，各自筛选、清空、导出，并可打开日志目录。

独立运行脚本（脚本页 / F9 / Runner）的全局检测已接通：播放器每次重复进入脚本作用域时按（起始行、片段末行）注册脚本内 `global_detect` 行（行范围外不启用），退出作用域按 key 注销；带 `settings.trigger` 的全局脚本在语句体播放完后保持检测，命中后用守卫 hit 回放整段脚本动作，直到 F12 停止（与旧 `global_detect.py` / `execution.py` 语义一致）。工作流里的脚本步骤仍由工作流自身的守卫服务按步骤注册/清理。

**后台验证**：`PYTHONPATH=".deps;src" C:/Python313/python.exe -m unittest tests.test_qt_models tests.test_qt_services tests.test_qt_services_regressions tests.test_qt_workflow_steps tests.test_qt_interval_plugins tests.test_qt_adventure tests.test_qt_module_library tests.test_qt_warehouse tests.test_qt_conditions tests.test_qt_route_editor tests.test_qt_recovery tests.test_qt_module_editor tests.test_qt_activation tests.test_qt_script_import tests.test_qt_recording_fold tests.test_qt_trigger_editor tests.test_qt_script_globals tests.test_qt_log_store tests.test_qt_script_close tests.test_qt_row_diagnostic tests.test_qt_image_inventory tests.test_qt_workflow_schedule tests.test_qt_save_targets tests.test_qt_key_search tests.test_qt_referenced_script tests.test_qt_page_validation tests.test_qt_action_fields tests.test_qt_module_shortcuts tests.test_qt_repeat_start tests.test_qt_module_category tests.test_qt_edge_geometry tests.test_warehouse_protocol` → 254 项通过；全部 Qt 模块 `py_compile` 通过。未启动任何界面。

**列表逐行识别诊断**：`services/row_diagnostic.py` 复用播放器 `_diagnose_row_list_condition_click`（一次抓屏、逐行输出识别字，从不点击）；`ui/qt/row_diagnostic.py` 显示带命中/未命中标注的截图（可缩放、可保存）与逐行日志；`row_list_editor.py` 恢复旧 Tk 的“框选第二行基准…”“测试当前屏幕（不点击）”“测试选择的图片（不点击）”三个入口。

**进程名库与说明文案**：旧 Tk 的进程名库（运行进程列表、鼠标抓取、保存/移除、给 close_app 与进程缺失重启/防遮挡名单复用）已迁到 `ui/qt/process_names.py`：可编辑下拉 + “刷新运行列表/鼠标抓取/保存到库/移除选中/使用选中”，`ProcessNameField` 接入 close_app、模块识别进程、进程缺失重启；工作流页的“防遮挡进程”改为“编辑名单…”对话框（多选、1–60 秒间隔）并保留原输入框，步骤工具栏提供“进程名库…”。游戏设置说明默认文案移到无界面依赖的 `core/game_setup_note.py`（旧 Tk 改为从这里导入），设置页新增“恢复默认”（二次确认，不自动保存）。

**工作流排期与复制**：`services/workflow.py` 新增 `parse_start_at`（空即立即执行，格式错误抛“时间格式错误，请使用格式：2026-08-03 23:30:00”）与 `save_workflow_copy`（深拷贝、清空排期、重分配 step_id、绝不覆盖同名文件）。`run_workflow` 在第一步前按 `start_at` 分片等待（期间可暂停、可 F12 停止、守卫照常轮询），并写“工作流已排期/工作流等待至…”状态与日志；`context.start_workflow` 先校验格式，非法直接拒绝启动。Qt 工作流页新增“选择时间…”（`QDateTimeEdit` 日历弹窗，含“立即执行（清除时间）”）、“清除时间”和“复制工作流”（`QInputDialog` 命名后保存副本并打开）。

**保存即改名/移动**：对齐旧 Tk 的保存语义。`services/session.py` 新增 `script_category_directory`（按设置里的分类目录解析）、`script_save_target`（文件名或分类变化时移到新位置并返回被移动的旧路径，同名文件自动加序号，绝不覆盖）、`workflow_save_target`（工作流改名同理）。`context.save_script/save_workflow` 在保存成功后删除旧文件，脚本改名还会用 `storage.remap_hotkey_script_bindings` 同步更新指向旧路径的快捷键绑定并记日志；覆盖已有文件前仍走 `archive_overwritten_script` 备份。

**引用脚本入口**：脚本动作右键对 `script_ref` 提供“在当前编辑器打开 / 在新窗口打开 / 单独执行引用的脚本…”；`AppContext.open_script_in_new_window` 复用 `--open-script` 子进程入口，`AppContext.run_referenced_script` 校验路径/忙碌/空脚本后用与编辑器执行相同的 `_play_script` 路径（激活窗口、全局守卫、插件 arm）。

**键鼠搜索与批量延迟**：`core/key_search.py`（无 tkinter）提供 `key_action_matches` / `set_matching_key_action_delays`，旧 Tk 的 `ui/app/summaries.py` 改为从它导入。Qt 脚本页筛选行新增“捕获键鼠”（`InputCapturer` + 钩子线程信号桥，Esc 取消）、“全部/按下/抬起/Press”状态筛选与“设置匹配延迟…”，命中计数显示在筛选行，选中的动作会同步高亮。

**运行前检查**：工作流页在启动前用 `services/workflow.py:missing_script_rows`（跳过停用行、模块/插件行与空路径；支持起始行/片段范围）检查缺失脚本，命中时提示“第 N 行脚本不存在，执行时将跳过。”并写日志；保存脚本时若正在录制会拒绝并提示先按 F8 停止（对齐旧 Tk）。

**提示音与测试声音**：`core/alerts.py` 的 `play_alert`/`prewarm_alert` 由 `AppContext._sound` 统一调用（尊重 `sound_enabled`）：开始执行、执行成功、执行失败、开始/结束录制、紧急停止各播一次；F12/停止按钮触发的停止只播紧急停止音，随后的 finished 事件不再叠一声。设置页录制卡新增“测试声音”，未勾选“播放快捷键提示音”时提示先勾选（对齐旧 Tk `test_sound`）。

**坐标闪烁定位与动作插入位置**：旧 Tk 目标窗口卡片的“闪烁定位”迁为 `ui/qt/screen.py:CoordinateFlashDialog`（`QSpinBox` 限定虚拟桌面范围、支持负坐标，确认后隐藏宿主窗口并在坐标处闪 28×28 标记 3 秒），设置页“目标窗口”卡提供“坐标闪烁定位…”；动作表的“添加动作”改为在选中行下方插入，右键菜单另加“在此行上方/下方插入动作…”，与旧 Tk 的插入上方/下方一致（仍可在无选中时追加到末尾）。

**脚本行的模块级设置**：旧 Tk 的模块引用行对话框支持“模块完成后等待、阻塞超时、成功/超时跳转目标、读取数字的比较数字”。Qt `action_editor.FIELDS["image_match"]` 现已补齐 `after_delay_ms`、`blocking_timeout_enabled`、`blocking_timeout_ms`、`found_jump_action_id`、`timeout_jump_action_id` 与 `expected_number`（新增 `int_optional` 控件：留空即删除该键，避免非数字模块被写入 0 参与比较）；`services/actions.py:validate_action` 的跳转目标校验对新增字段直接生效，`tests/test_qt_action_fields.py` 覆盖字段契约。

**工作流模块快捷入口**：旧 Tk 的工作流全局模块列表支持“直接编辑引用的模块”和“在新窗口打开模块”。Qt 步骤右键菜单（`module` / `global_module` 行）新增「编辑引用的模块…」（原地打开 `ModuleEditorDialog`，保存后同步步骤 config 的 `module_key`/`template` 并记一次 undo 检查点）与「在新窗口打开模块」（`AppContext.edit_module_in_new_window` 复用 `--edit-module` 启动参数）；`pages/workflows.py:step_module_key` 统一从 `config.module_key` 回退 `config.template`。`tests/test_qt_module_shortcuts.py` 5 项覆盖 key 提取与窗口启动拒绝/拼接。

**工作流重复起始行与汇总修正**：`workflow_editor.repeat_start_choices(actions, saved)` 生成“第 2 次起从指定行开始”的下拉项，旧配置在脚本文件缺失时以「原来的起始行（脚本当前不可用）」保留，不再静默丢弃（对齐旧 `WorkflowRepeatDialog`）。同时新增 `services/actions.action_row_index(actions)`（action_id → 1 基行号）供跳转文案使用，修复 `pages/scripts.py` 的脚本片段插入对话框把动作列表错当行号映射传入 `action_summary`（原会抛 `TypeError: unexpected keyword argument 'actions'`，导致“插入脚本片段范围”不可用）。`tests/test_qt_repeat_start.py` 3 项、`tests/test_qt_action_fields.py` 增 2 项覆盖。

**模块列表修改时间与排序**：模块表新增“修改时间”列（`modified_at` 显示为 `YYYY-MM-DD HH:MM:SS`，缺失显示 `—`），默认按修改时间倒序（最新在前），点击表头可切换；排序用 `Qt.UserRole` 原始 ISO 值，避免缺失时间被排到最前（对齐旧 `TemplateRegionManagerDialog` 的 `sort_column=modified_at` 默认倒序）。`tests/test_qt_models.py` 增 2 项覆盖格式与升降序顺序。

**执行小窗当前动作**：播放器已通过 `on_trace` 发出 `action_trace` 事件，主窗执行小窗原先只在 `trace/log` 文本里取当前动作；现改为优先用 `services/actions.trace_action_text(event)`（“种类 · 内容”，失败回退“动作”）更新“当前动作”行，与旧 Tk 小窗显示执行行一致，`trace/log` 仍保留为兜底。`tests/test_qt_action_fields.py` 增 1 项。

**模块页右键菜单与独立测试**：`pages/modules.py` 新增表格右键菜单，对齐旧 `TemplateRegionManagerDialog._show_module_context_menu`：识别测试、▶ 测试指定次数…（`QInputDialog` 取次数后 `playback.play_actions` 独立运行该模块，不修改脚本/工作流）、复制…、切换分类子菜单（特殊分类自动写 `pure_action` 与 `special_action_type`）、工作流/脚本全局互转（改成 / 复制成，复制用新键并补名称）。分类迁移写成纯函数 `moved_category` / `duplicated_global`，`tests/test_qt_module_category.py` 5 项覆盖。旧的“图像采用情况”对话框此前已有筛选与“选择识图文件夹”，无需再补。

**工作流步骤右键**：补旧菜单的两项能力——「▶ 单独执行此步骤…」（按次数用 `segment=(row,row)` 测试模式跑，不扣次数）与「⇪ 在新窗口打开脚本」（`context.open_script_in_new_window`）。

**模块批量加入/移除与 Qt 端去 Tk 化**：批量移除脚本的勾选对话框补齐旧 `BatchModuleScriptDialog` 能力——分类筛选（带每类数量）、每个脚本的引用行数/“未使用”标注、已引用脚本预勾选（`services/module_library.module_usage_counts`）；筛选切换后勾选状态保持。另外把执行小窗依赖的 `hidden_rect` 抽到无 tkinter 的 `macroflow.ui.edge_geometry`，`ui/edge_hide.py` 只做兼容再导出；现在 `python -c import macroflow.ui.qt.*` 的全部 32 个 Qt 模块导入后 `sys.modules` 中不再出现 `tkinter`（只有旧 Tk 入口才加载）。

**识图/文字识别/关闭进程的完整参数**：对照旧 `ImageActionDialog`、`TextOcrDialog`、`OcrCompareDialog` 与 `CloseAppDialog` 补齐 Qt 动作表单缺失字段——`image_match` 增加区域模式、检测间隔（默认 3000）、持续等待、成功后/超时后等待、点击位置/自定义坐标/按键、结果提示，以及备用模板全套（模板、切换毫秒、区域模式、区域、命中后点击、出现后回到主检测或退出）；`text_ocr` 增加区域模式、检测间隔、成功/超时跳转目标与等待、结果提示（默认开）；`ocr_compare` 增加结果提示与检测间隔默认值；`close_app` 恢复“普通权限失败时以管理员重试”（默认勾选）；`global_detect` 补上内联区域模式、相似度与检测间隔默认值。整数控件支持声明旧默认值，避免旧脚本缺少字段时被保存成 0（缩小间隔或禁用等待）。

**组合按键的策略化输入**：Qt 动作编辑器新增 `KeySequenceField`（按键序列输入框 + 鼠标操作/次数 + 延时 + 插入按钮），调用无界面函数 `sequence_token(name, count, delay_ms)`（`src/macroflow/services/actions.py`）生成播放器认识的 `[左键]`、`[滚轮下:3]`、`[延时:500]` 记号，非法的鼠标名/次数/延时直接报错。旧 Tk `KeySequenceDialog` 的撤销/恢复由 QLineEdit 自带撤销替代。

**模块编辑器的识图区域预览**：模块编辑器识别区域行新增“显示区域”，用 `flash_region` 在屏幕上画出框选区域 3 秒（未框选时提示）。

**下拉框滚轮保护**：`theme.install_combo_wheel_guard` 在 `apply_theme` 时装到 QApplication 上，拦截所有 QComboBox 的滚轮事件（旧 Tk `disable_combobox_wheel_selection` 的等价实现），避免滚动设置页时误改取值。

**模板区域管理的共享入口**：`TemplateRegionsDialog` 从模块页抽到独立模块 `src/macroflow/ui/qt/template_regions.py`，模块页与动作编辑器共用；`action_editor.set_region_hook`（由主窗 `MainWindow._manage_template_regions` 注入）让识图类动作的模板行出现“模板区域…”按钮，旧 `ImageActionDialog` 的相同入口得以保留。

**鼠标相对位移的两点测量**：mouse_move 的 ΔX/ΔY 合并成一个 `DeltaPointEdit`（[action_editor.py](src/macroflow/ui/qt/action_editor.py)），点“两点测量…”先点起点再点终点，自动填 Δ；`_collect` 把它拆回播放器读取的 `dx`/`dy`，留空或不是两个整数时报错。

**工作流步骤“移到行…”**：`WorkflowSession.move_steps_to(indices, target)`（[session.py](src/macroflow/services/session.py)）整块移动并返回新行号，非连续选择抛中文错误；工作流页右键菜单“⇢ 移到行…”用 `QInputDialog.getInt` 指定目标行，可撤销。

**执行端执行内容预览**：旧 Tk Runner 会用动作树/步骤树展示“将要运行什么”，Qt 执行端此前只有库列表。现新增只读预览表（行/类型/内容/执行前等待），数据由无界面函数 `execution_preview(kind, path, module_objects)`（`src/macroflow/services/library.py`）生成，选中脚本或工作流即刷新，读取失败在表内显示原因而不是崩溃。

**工作流多选排序**：`WorkflowSession.move_steps(indices, delta)`（对齐脚本页已有的 `move_actions`）让工作流页的“上移/下移”对多选步骤整块移动，边界处不动、可撤销；单选仍走原 `move_step`。旧 Tk 的拖拽排序未迁移，按钮与右键菜单是等价操作。

**动作字段覆盖面审计**：用脚本扫描 `src/macroflow/execution/player/*.py` 中全部 `action.get("…")` 读取的键，与 Qt `FIELDS` 及各专用编辑器（页面动作、列表条件、录制折行、坐标路线、多条件、失败代码段）对照后，只剩 `type`、`click`、`failure_*`、`no_match_action`、`retry_interval_ms` 由专用编辑器或通用失败代码段控件处理，没有未被任何 Qt 控件承接的执行参数。

**尚未覆盖 / 已知差距**：
1. Python 动作仅提供“选择文件 + 编辑代码…”（外部编辑器）；旧 Tk 界面本身没有 `module_bindings` 的表单入口（该键来自导入元数据），因此仍以 JSON 保留，不构成能力下降。
2. `ssjj_route.points` 旧版同样只有 JSON 编辑，Qt 未减少能力；`ssjj_recording` 的旧绝对时间格式会回退到 JSON 文本框并提示重录（坐标路线已支持“从此行开始”试跑）。
3. 表格排序：Codex 验收时已补充 Qt 原生拖拽交互，复用已有提交与撤销路径；筛选隐藏行时不允许模糊重排。
4. 按项目规则没有可见或隐藏窗口验证；实际观感、真实 DPI 布局与实机性能未测。后台契约测试、默认入口切换与代码提交由 Codex 完成，详见 `docs/design/qt-rem-acceptance.md`。

## Codex 后台验收（2026-10-26）

统一 `macroflow.ui.app` 入口已改为 Qt，`run.bat` 重启即使用新界面；Studio、Runner、新窗口与看门狗重启统一分派。补齐小窗的一次性过渡动画、靠近展开与拖拽排序，修复托盘分隔项解包、字体枚举、屏幕取点及 DPI 坐标、不激活窗口 Esc 取消、全局识图参数、冻结重启及 Runner 恢复参数问题。当前工作区最终全量 2494 项通过（44 跳过），独立导出全部 249 项 Qt 测试通过。隔离旧测试的三项环境/既有改动错误和未做实机视觉验证均记录在验收文档；没有构建 exe、打包或推送。
