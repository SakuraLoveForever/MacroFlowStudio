# 原生 PySide6 控件替换设计

日期：2026-12-05。状态：**Task1–4已独立验收；Task5源码依赖清理与回归候选进行中，最终独立审查、真实视觉及发行验收仍待完成。**

用户已选择“保留 PySide6、以原生控件替换 QFluentWidgets”，并要求现有界面和全部功能保持不变，先看计划与蓝图再确认。组件外观是否符合现状、需要替换的图标是否可接受，以本轮蓝图与后续真实验收为准，不能由“技术方案已选”推定通过。

- [待确认蓝图及来源说明](../../design/native-qt-20261205/README.md)
- [蓝图浏览页](../../design/native-qt-20261205/index.html)：新绘工作台820×480、控件状态板1280×900、确认框820×480；600×312、1280×800及其他页面仅链接既有历史结构图，不冒充本轮新绘或实拍。
- [执行计划（已批准，分阶段验收）](../plans/2026-12-05-native-qt-widgets.md)
- [沿用的设计系统](../../../design-system/macro/MASTER.md)

## 1. 目标、基线与范围

**目标：移除应用对 QFluentWidgets 的运行依赖，保留当前 Qt 页面结构、视觉规则、数据格式、业务入口和交互语义。** 不把控件替换变成改版、功能精简、技术栈迁移或业务重写。

源码基线为 `private-work` 的 `30d5e048ae0e6a12338e98d883b9fe61d3077b55`；工作区还存在本轮之前的未提交修改。实施前重新记录文件哈希和 dirty 差异，采用获批准时的工作现场，不覆盖、重置或混入其他任务修改。本设计的路径与行为来自当前源码的只读核查，既有修改不因被阅读就成为本轮已验收成果。

设计阶段交付仅为本设计、执行计划与静态蓝图，未改产品源码、测试、依赖或构建。用户批准后，源码迁移按执行计划逐阶段开展；仍不安装依赖、不启动应用/离屏QWidget/游戏、不构建或发布安装包。

### 固定约束

- Windows 桌面，Python 3.13，沿用项目 PySide6 Essentials / Shiboken6 6.12.0；不顺带升级版本。
- 主窗口默认客户区 **820×480**，最小 **600×312**；大窗以 **1280×800** 检查。保留已有几何恢复和高 DPI 逻辑。
- 独立源码窗仍为最小 **720×480**、初始 **1100×740**；主窗最小尺寸不外推给独立窗。
- 字体继续 Microsoft YaHei UI；已有 `ui_font_scale` 取值 **90、95、100、105、110**，不新增比例。
- 沿用 `theme.PALETTE`、`app_font`、`apply_role_font`、QSS、现有布局和 objectName 语义；旧蓝图与当前源码不一致时，以当前源码为行为基线，并标明图仅为历史设计资产。
- 保留 Ctrl+K、F8、F9、F10、F12 与用户配置热键的原义。底栏“运行”不擅自标成 F10，F10 仍按已有工作流业务处理。
- 保留脚本与工作流 session、稳定 ID、源码缓冲、保存/放弃/取消、选择/滚动、插件类别默认收起及其状态恢复；不更改持久数据格式。
- 禁止复制或改名包装 GPL 实现来规避许可证；不建立假 `qfluentwidgets` 包、通用兼容层或双 UI 路径。
- 每一阶段只迁移当前实际使用的能力；未迁移调用可暂时继续使用原库，最终删除旧路径而非长期双轨。
- 自动验证只走 `tests/run_headless.py` / `tools/dev_check.py` 及静态检查；不得通过离屏 GUI 绕过构造器限制。蓝图资产检查不等于真实 Qt 验收。

## 2. 方案选择及复用

| 方案 | 取舍 | 决定 |
| --- | --- | --- |
| 获取 QFluentWidgets 闭源分发许可 | 应用改动最少，但需要单独确认授权范围与费用 | 用户本轮未选 |
| **原生 PySide6＋现有主题** | 使用项目已有能力，只补缺失交互；业务服务不动 | **用户已选** |
| 引入 QDarkStyle / qt-material 等主题库 | 仍要补表格、开关等交互，而且默认视觉与现状不同 | 不引入 |

上游复用核查延续前轮结论：Qt 本身已有 [QTableView](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QTableView.html)、[QStyledItemDelegate](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QStyledItemDelegate.html) 和 [QSS](https://doc.qt.io/qtforpython-6/overviews/qtwidgets-stylesheet.html)。既有设计系统遵循 [UI UX Pro Max 设计系统流程](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)，此次沿用，不再生成另一套设计系统。无需新增组件框架或图标包。

项目可直接复用：

- `widgets/common.py`：`PrimaryButton`、`primary_button`、`standard_button`、`icon_button`、`WrappedMessage` 等。
- `widgets/reorder_table.py`：已有原生 `ReorderTableView` 和 `_RowReordering`；保留 `rowsDropped(list, int)`、稳定行 ID 与现有重排算法。
- `widgets/dialog.py`：已有 `fit_dialog`、`exec_editor`、默认取消的删除确认框；只提取当前停止/清空也需要的最小确认构造。
- `controls.py`：已有 Qt `QPropertyAnimation` 滚动、嵌套边界传递、原生控件尺寸与完整文字提示。
- `theme.py`：已有完整调色板、字体角色、原生 Fusion/QSS 安装、Tabler 资源入口。保留而非覆盖。

## 3. 实际影响面

迁移前冻结基线有 **13 个文件直接导入 QFluentWidgets，21 个不同导入符号**，全部在 `ui/qt`。`core`、`services`、`execution`、`input` 未发现直接导入。主窗口已经继承 `QMainWindow`。

直接文件：`app.py`、`controls.py`、`log_highlighter.py`、`module_editor.py`、`python_source_editor.py`、`task_workbench.py`、`pages/logs.py`、`pages/plugins.py`、`pages/settings.py`、`pages/workflows.py`、`widgets/dialog.py`、`widgets/fluent_table.py`、`widgets/studio_panels.py`。另外 `theme.py`、`widgets/reorder_table.py` 存在间接耦合；相关测试既有普通 import，也有嵌入字符串中的 GUI import，不能只做 AST 顶层统计。

### 控件与接口映射

| 现有符号/用法 | 原生落点 | 必须保留或显式调整的接口 |
| --- | --- | --- |
| `PushButton` / `PrimaryPushButton` / `ToolButton` | 现有 `standard_button` / `PrimaryButton`，或 `QPushButton` / `QToolButton` | 图标通过 `setIcon(QIcon)` 设置；`clicked` 原连接与菜单归属不变；构造参数不机械照搬 |
| `StrongBodyLabel` / `CaptionLabel` | `QLabel`＋现有字体角色 | 相同文案、字号、换行、颜色与可选中文本 |
| `LineEdit` | `QLineEdit` | `textChanged`、验证器、placeholder、尺寸/焦点不变 |
| `SearchLineEdit` | 必要的 `SearchField(QLineEdit)` | 原生 `textChanged`，清空按钮和搜索图标；不额外增加过滤 debounce；命令面板原事件过滤器仍处理 Enter/上下键 |
| `ListWidget` | `QListWidget` | 命令结果列表保留 `itemClicked` / `itemActivated`、`Qt.UserRole` 命令键、过滤后首项选中、上下键环绕与空结果不执行；选中/悬停绘制沿现有主题。主窗口管理列表本来就是 `QListWidget`，无需重复迁移 |
| `CheckBox` | `QCheckBox` | checked、启用状态、信号载荷和初始化顺序按各调用点核对，不改模型字段 |
| `Pivot` | `QTabBar`＋页面内固定 route 映射 | route 仍为 `steps` / `globals`；`currentChanged(int)` 映射 route，标题更新用原生 `setTabText`；初始化不触发重复会话更新 |
| `SwitchButton` | 必要的 `ToggleSwitch(QCheckBox)` | 使用原生 `toggled(bool)`，把旧 `checkedChanged` 连接同步迁移；`减少动效` 为同一开/关文案，保留整行点击与键盘操作 |
| `IndeterminateProgressBar` | `QProgressBar`（range 0,0）＋现有 QSS | 移除旧 `start/stop` 调用，在原 owner 的开始/结束路径显式 show/hide；取消/关闭/迟到结果不重启 busy 指示 |
| `TableView` / `TableItemDelegate` | 原生 `QTableView` / `QStyledItemDelegate`＋项目绘制代理 | 勾选、选中、悬停、字体、行距、右键选行与编辑行为都测；不是只换继承类 |
| `FluentIcon` | 项目 `QIcon` 资源入口 | `StudioCommand.icon` 类型改为 `QIcon`，去除 `.icon()`；资源来源与外观等价单列验收，见第5节 |
| `Theme` / `setTheme` / `setThemeColor` | 现有 `apply_theme` / `PALETTE` | 不引入第二个主题状态或设置文件 |
| `setCustomStyleSheet` | 现有 app QSS＋必要的局部 `setStyleSheet` | `PushButton`、`PivotItem` 等旧选择器逐条迁移；按钮动态危险态、字号变化后样式不丢 |
| `SmoothMode` / `scrollDelagate` | 原生滚动条＋现有 `smooth_wheel` | 常规鼠标保持160ms OutCubic；触控板/修饰键/减少动效走原生；日志表禁平滑、历史锚点和底部跟随规则不变 |
| `MessageBox` | 项目原生 `QDialog` 确认组件 | 明确用 `exec() == QDialog.Accepted`；取消为默认/焦点/Esc；只确认后请求停止或清视图 |

### 必要新增接口（不模拟旧库 API）

- `widgets/search.py`：`SearchField(parent: QWidget | None = None)`，继承 `QLineEdit`，使用 Qt 原生信号和 `clear`，内置两枚原生 `QToolButton` 与局部布局以保留右侧搜索/清空图标、原尺寸及焦点显隐；不拥有业务搜索规则。Qt默认 QAction 子按钮的尺寸与原控件不同，因此不使用其默认图形/布局。
- `widgets/toggle.py`：`ToggleSwitch(text: str, parent: QWidget | None = None)`，继承 `QCheckBox`，checked/toggled 使用原生协议；绘制当前开关轮廓、布局和动效，不添加 settings 存储。
- `widgets/dialog.py`：`confirmation_dialog(parent, title, text, *, confirm_text) -> QDialog`；取消默认；现有 `confirm_delete` 继续提供原语义，内部复用构造。停止/清空的调用方仍自行决定业务动作。
- `widgets/table.py`：项目表格代理（以现有 `ElidedTextDelegate` 为基类）负责当前选中/悬停/复选框绘制。若原生 QSS 能达到同一绘制与事件结果，只使用已有代理，不为类名新增包装。新接口与 call site 在同一阶段批准并迁移。

不新增通用 Pivot、MessageBox、FluentIcon 枚举或全量 fluent 控件集合。单处使用的 QTabBar 和 busy bar 直接在现 owner 构造。

## 4. 外观与功能不变的验收定义

### 视觉不变

保留导航与页面位置、顶栏/底栏、全部文案与标签、字段顺序、语义色、字体层级、圆角、边距、控件高度和既有窗口尺寸策略。原先默认隐藏的动作表不因迁移重新显示；独立源码窗继续独立；插件类别默认收起。用户数据/状态由 fixture 表示，不用真实账号配置填蓝图。

状态板需覆盖默认、hover、pressed、focus、disabled、selected、错误、空数据、加载、忙碌/暂停/停止中。焦点、禁用、选中不能只靠颜色表达。截图图例和蓝图注记不是产品文案。

蓝图来自已有设计资产与当前源码映射，**不是当前应用实拍，也不是新控件运行证明**。未来若需要证明逐像素与交互一致，应在允许的人工实际运行条件下，由用户核对当前版/替换版同一配置；现有禁止自动可见 GUI/离屏 GUI 的规则不因本计划失效。自动后台检查通过仍须标明未覆盖视觉项目。

### 功能不变矩阵

| 范围 | 可观察验收 | 允许的后台证据 |
| --- | --- | --- |
| 壳层/任务工作台 | 当前任务运行、暂停、F12、停止中禁重启；切页不换 session；管理入口与13项别名均在 | 真实 callback mock/状态转换；`test_macro_console_shell`、`test_qt_task_workbench` |
| 脚本/源码窗 | 打开/保存/另存/放弃/取消、编辑状态、动作插入与源码 buffer 共用，原只读规则不变 | `test_script_editor_window`、`test_qt_scripts_page_build` |
| 工作流 | steps/globals 切换、计数、复选框、多选、拖拽、右键与局部执行；Python 静态只读预览规则不变 | `test_qt_workflow_sections`、`test_qt_workflow_checkboxes`、`test_qt_page_interactions` |
| 模块/识别 | 原字段、试测截图仅识别、busy指示、取消/关闭/F12与迟到结果处理 | `test_qt_module_recognition_test`、`test_qt_module_editor` |
| 日志 | 四来源、排序、全文搜索、多行原文、导出全部保留行、清视图不删磁盘/context store、历史锚点 | `test_qt_logs_clear`、`test_qt_module_log_console` |
| 设置/插件/管理 | 七类设置与既有字段、减少动效保存、插件分类/搜索恢复、内嵌panel返回和互斥入口 | `test_qt_settings_management_console`、`test_qt_settings_disclosure`、`test_qt_plugin_categories` |
| 输入/桌面/执行 | 录制回放、热键、输入释放、分辨率恢复、私有桌面生命周期均沿原服务 | `test_window_display_barrier`、`test_workflow_display_barrier` 与被影响的既有执行测试；不发送真实输入 |
| 尺寸/可访问性 | 原默认/最小、大窗、90–110字体、长文本、缩放后控件可达；accessibleName/Tab/Enter/Esc | 静态契约＋允许的未构造Widget测试；真实布局与读屏列为用户运行核对项 |

以上“保留”是验收目标，不宣称本轮功能已验证，也不把旧失败、跳过项改成通过。

## 5. 图标、许可与发布边界

图标是唯一已知可能影响可见形状的资源问题：当前既有 MIT Tabler 图标可以继续用；仍来自 `FluentIcon` 的图标不能简单替换为形状不同的图标并声称外观完全不变。实施前逐项列原资源来源、许可证和对应方案：

1. 如果原图形存在独立且允许该用法的许可，按原许可保留，并在清单中标明实际资源文件与来源；不能只根据名称猜测。
2. 如果没有可核实的许可，则用现有 MIT 资源或独立绘制的项目图标，保持语义、位置、色彩和尺寸，**形状差异要在蓝图/放大图中单列并再次获确认**。
3. 未解决的图标不纳入“已全部移除旧库且外观一致”的完成声明。不得直接提取旧库资源复制进项目后删除包。

移除 QFluentWidgets 解决的是这一项依赖，不代表最终发布全部许可已通过。保留 PySide6/Shiboken6、pynput/可能随包的pystray等实际依赖的 LGPL 义务，保留适用版权/许可文本和替换库所需信息。最终包应核对源码、字节码、原生库、QRC图标、OCR模型及第三方资源清单。参照 [Qt 官方 LGPL 义务](https://www.qt.io/development/open-source-lgpl-obligations)。设计阶段未修改许可说明；实施期仅更新实际依赖事实，仍不构建或发布；未来发行是单独 gate，不把隐藏 import 或删 requirements 当成包已清理。

## 6. 实施与审批门

1. **设计阶段（已完成）**：计划＋蓝图＋只读设计审查，已取得用户明确批准。
2. 批准后先冻结 dirty 基线、确认图标方案和视觉对照条件，补本计划所列红绿行为测试；不直接开始批量替换。
3. 先基础控件/图标/样式，再表格/滚动/页签，再确认框/开关/busy生命周期；每一阶段调用点与其实现一起迁移，保证当前源码入口保持连通。
4. 全部使用点迁完再移除旧依赖、包收集和无用资源。更新测试中的旧库类型断言时，必须保留独立行为断言与历史失败证据。
5. 独立 reviewer 对最终实际候选作 PASS/FAIL/BLOCKED。后台证据与用户视觉确认分别报告；没有真实视觉证据时不声称“逐像素一致、全部交互已实测”。

**确认记录：** 用户已批准计划/蓝图，并在逐项查看对照后批准17种Tabler候选轮廓，并追加批准4种菜单图标，共21种轮廓例外；其他布局、配色、尺寸及功能保持。后续真实视觉由用户人工运行核对；自动可见/离屏GUI限制仍有效。许可审查与运行验证不因方案批准而被视为完成。详见[执行记录](../../design/native-qt-20261205/implementation.md)。


## 实施中补充批准

用户额外确认输入菜单的剪切、复制、粘贴、撤销四种 Tabler 候选轮廓（cut / copy / clipboard / arrow-back-up），合计 21 种获批图标例外。菜单动作、条件、顺序及原有其他界面功能仍保持不变；图标审批不代表真实渲染已经验证。
