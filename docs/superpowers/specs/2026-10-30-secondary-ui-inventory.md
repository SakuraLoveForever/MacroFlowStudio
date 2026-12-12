# 二级窗口实施清单

状态：蓝图已确认，源码实施中；完成状态以交付验证记录为准。分类依据当前源码，不启动软件。源文件均相对于 `src/macroflow/ui/qt/`。

| 窗口 | 源文件 | 拟用布局 | 必须保留 |
| --- | --- | --- | --- |
| ActionDialog | action_editor.py | 短表单 / 按动作类型分页 | 全部动作字段、条件显隐、模块引用、补救段、保存校验 |
| ModuleEditorDialog | module_editor.py | 识别短表单；动作分页 | 四种识别方式、可关闭前置识别、成功/超时动作、屏幕测试 |
| WorkflowStepDialog | workflow_editor.py | 按步骤类型分组分页 | 步骤字段、模块/脚本绑定、动态字段 |
| PluginSettingsDialog | pages/plugins.py | 短表单 / 复杂插件分页 | 插件特定字段、默认值、校验、说明 |
| TriggerConditionDialog | trigger_editor.py | 单页属性表 | 模块/模板、区域、清除触发、触发语义 |
| RouteMarkDialog | route_editor.py | 单页属性表 | 起点与纠正点差异、坐标/角度、相对时间 |
| ScriptDirectoriesDialog | pages/settings.py | 单页目录表单 | 各类目录、浏览、空值规则 |
| HotkeyBindingDialog | pages/settings.py | 单页属性表 | 捕获、保留键、重复检查、退出释放捕获 |
| HotkeyScriptsDialog | pages/settings.py | 表格管理器 | 添加、编辑、开关、删除、清空与保存 |
| ResolutionStyleDialog | pages/settings.py | 单页属性表 | 分辨率与缩放配置、校验 |
| ResolutionStylesDialog | pages/settings.py | 列表管理器 | 新建、编辑、删除、选用配置 |
| ScriptPickerDialog | pages/scripts.py | 列表选择器 | 脚本选择、分类与路径 |
| ScriptRangeDialog | pages/scripts.py | 单页属性表 | 范围与校验 |
| ScriptPickDialog | pages/modules.py | 列表选择器 | 模块内脚本选择与返回值 |
| ModuleReferencesDialog | pages/modules.py | 列表查看器 | 引用来源与定位 |
| ImageInventoryDialog | pages/modules.py | 图片列表管理器 | 图片预览、路径和管理操作 |
| WorkflowBatchDialog | pages/workflows.py | 单页批量表单 | 勾选内容、批量参数、作用范围 |
| 工作流库内联 QDialog | pages/workflows.py | 列表管理器 | 原工作流库内容及打开/保存行为 |
| ProcessLibraryDialog | process_names.py | 列表管理器 | 运行列表、刷新、抓取、保存到库、多选 |
| ForegroundProcessesDialog | process_names.py | 列表选择器 | 前置进程选择、进程数据 |
| TemplateRegionsDialog | template_regions.py | 表格管理器 | 模板与模块对应、区域编辑、确认后写入 |
| RowListDiagnosticDialog | row_diagnostic.py | 表格/分组详情 | 诊断信息、定位与原操作 |
| WindowPickerDialog | screen.py | 列表选择器 | 枚举、刷新、双击、返回 hwnd/进程/标题 |
| CoordinateFlashDialog | screen.py | 简单坐标表单 | 负坐标、多显示器、闪烁定位 |
| CoordinateReader | inspection.py | 小型运行工具窗 | 不抢焦点、置顶、复制/取消、释放轮询 |
| AdventureRoomWindow | adventure_dialog.py | 设置/高级/状态分页 | 进房、停止、自动保存、F7/F12、后台任务 |
| RewardsWindow | rewards_dialog.py | 选择内容/运行状态工具窗 | 自动保存、领取/停止、关闭时既有任务行为 |
| HomelandWindow | homeland_dialog.py | 配方/详情/状态工具窗 | 解锁状态、刷新、循环制作、关闭后继续、F12 |
| _ScreenMask | screen.py | 专用覆盖层 | 遮罩、框选、取消、窗口恢复、模态释放 |

共 28 个自定义 QDialog 类和 1 个内联窗口。嵌入其中的 ActionListEditor、RouteEditor、MultiConditionEditor、RowListConditionEditor、RecordedInputEditor 和 AdventureDesktopFields 等仍在所属二级窗口实施范围内。在主界面复用时，不继承二级窗口专用外观。

盘点生成结果见蓝图目录的 `verification.json`。源码若新增窗口，实施验收须同步更新清单，不能因盘点时没有出现而漏改。
