# 设置与管理主页面实施记录

日期：2026-12-02。候选基线：`bcbcc636`。状态：实现候选，待独立验收；本文不是运行时视觉验收。

## 范围与复用

沿用已批准的 `settings-820x480.png`、`settings-600x312.png`、`management-820x480.png`、`management-600x312.png` 及 MASTER。实现前实际查看四张图。只重组设置主页面、CategoryPages 与管理主工具导航；未重排业务对话框。没有新增依赖、设置存储、兼容层、后台 worker、轮询或动画 timer。

主参考仍为 [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill)，不引入 Web 组件。优先复用已安装 Qt / Fluent 和项目已有 BSD-3-Clause Qt 示例适配 [FlowLayout](../../../src/macroflow/ui/qt/widgets/flow.py)，许可见现有 `docs/licenses/qt-flowlayout-BSD-3-Clause.txt`。实现前协调者已联网核对 Qt 官方 [QListView flow/wrapping/ResizeMode](https://doc.qt.io/qt-6/qlistview.html)、[QFormLayout WrapLongRows](https://doc.qt.io/qt-6/qformlayout.html)、[QScrollArea](https://doc.qt.io/qt-6/qscrollarea.html) 和 QBoxLayout 能力。实际采用原生 QListWidget + QStackedWidget、原生滚动区、既有 FlowLayout；未另造布局框架。

## 入口与状态映射

### 设置

- 页头“软件设置”及原文字大小控制：原上下界、步长、point-size 应用和保存失败路径不变。百分比标签不再锁死44像素，使用内容最小宽并允许 sizeHint 随字体增长。
- 原七类别“录制与执行 / 目标窗口 / 快捷键 / 目录与说明 / 坐标记录 / 新建默认值 / 私有桌面”全部保留，仍使用同一个 navigation 的 `count/item/setCurrentRow`；管理坐标入口和私有桌面定位不改。
- 普通/宽窗为窄侧栏和原分类滚动页；紧凑窗同一导航改为最多四列换行，七项全部在正文上方。列宽扣除原生 frame，不把内容撑大的 body.width 当可用宽。
- 紧凑时外层滚动覆盖导航和表单，当前原页面按真实 sizeHint / minimumSizeHint / heightForWidth 取内容高度，避免形成两套互相争抢的垂直滚动。恢复宽窗时原类别滚动区接管垂直阅读。保存各类别的紧凑阅读位置，并在宽窄切换时转换内容锚点；不重建表单、不保存设置、不重连信号。
- 字体变化同步更新七项原生 item sizeHint；既有 Qt 焦点/列表键盘操作与滚动区的焦点可见性机制保留。真实键盘、读屏和 DPI 仍待人工确认。
- 录制与提示的原声音/飞书按钮、三小窗开关、置顶/显示与减少动效；分辨率选项；坐标记录动作和私有桌面动作行，改用既有 FlowLayout。其他控件、保存、通知、默认值和内部窗口保持原调用。
- 飞书真实发送中禁用和回调结果、减少动效保存及应用属性、坐标录制真实状态、异步私有桌面业务不改。

### 管理

- 原一级管理搜索菜单及13个完整别名、键盘/点击激活保留。库/调试/简易编辑仍同一个 scripts；预设同一个 workflows；坐标定位 settings 的“坐标记录”；任务房间设置仍 `select_plugin('adventure')`；日志/模块复用原实例。
- 四个原工具区增加局部导航：“延迟启动 / 脚本仓库 / 房间设置 / 图像识别修正”。普通四列、紧凑两列；字体提示过宽则进一步减少列数，使用独立 viewport 扣真实 margins。仅移动既有按钮，不重建、不重复连接。
- 页头提供原“管理功能 · 13 项”搜索入口。选择局部工具只更新可见 panel、选中态和真实标题/面包屑，记录各工具滚动位置；重新选择当前工具不重置位置，不启动业务。
- 延迟启动保持1–86400秒、默认30秒；真实开始/取消、F12、session身份/snapshot、忙碌/任务变化跳过及运行前保存链保持原函数。只重排标题、等待输入及并排可换行的开始/取消动作，增加静态范围和真实语义说明，不做假倒计时。
- repository / rooms / recognition 未画内部新图，原内容和回调不变，仅纳入共同导航/正文滚动。脚本包仍包含资源，不退化为文件复制；房间仍原 ActionDialog 和可编辑原生 workflow guard；图像区域仍原接受后 apply。
- 壳层底部执行栏、task_kind/F9/F10/F12、共享会话不变。

## 文件与 fixture 边界

产品仅 `src/macroflow/ui/qt/app.py` 的管理导航/构造与必要事件接入、`pages/settings.py` 的主页面布局、`widgets/category_pages.py`。全部实施前 clean。新增后台测试 `tests/test_qt_settings_management_console.py`。

确认 clean 后迁移：`test_macro_console_shell.py` 真实管理选择方法及几何 fixture；`test_qt_startup_imports.py` 新原生布局算术的数字 fixture；`test_qt_feishu_settings.py` 声音/飞书继续相邻但不再要求尾部 spacer；`test_qt_ui_font_scale.py` 固定44断言改为内容宽/可增长，原完整栈 fixture 的 `autoroute_catalog` 明确空 tuple。业务断言未删除，没有新增 skip。后两项涉及 GUI 的断言迁移没有实际 GUI 复验。

十八项设置业务方法、六项延迟/房间/识别业务方法 AST 与基线相同，记录 `.tmp/macro-settings-management/business-ast.json`。`open_management_tool` 只把原 panel 可见性循环委托到新选中/标题/滚动方法，13路由不变；不把 AST 一致当运行验证。

## 验证记录与失败保留

Python 使用 `C:/Python313/python.exe`，环境：

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
```

1. 实施前基线：

```powershell
& C:/Python313/python.exe tests/run_headless.py tests.test_qt_settings_disclosure tests.test_qt_feishu_settings tests.test_qt_mini_window_setting tests.test_qt_private_desktop_settings tests.test_macro_console_shell tests.test_qt_startup_imports
```

42项、5跳过，exit0。日志 `.tmp/test-logs/settings-management-baseline.log`。

2. TDD 初始8项全部 error（原类尚无新接口），`.tmp/test-logs/settings-management-red.log`；首版 mock 未补新几何值3 errors，`...green-first.log`；组合43项1 error（shell fixture缺新管理方法），`...assembly-first.log`；准确补充后43项exit0，`...assembly-second.log`。扩大18项时发现1个 combo.findData 的 mock 数值缺失，`...expanded-first.log`；修复后组合63项、8跳过、exit0，`...expanded-second.log`。新增滚动保持时 startup 新算术 fixture 缺数字1 error，`...scroll-green.log`，随后补准确数字。

3. **后台边界偏差，已立即报告协调者并停止重跑。** 扩大命令加入旧 `tests.test_qt_ui_font_scale`，原 headless guard 未识别 `-c` 间接调用模块内 `check_*` 的 subprocess，导致其4个隐藏/offscreen Qt 子进程实际被启动；没有操作可见窗口，不将其当视觉验收。四进程均已退出，其中两个exit0，两个exit1。确切命令：

```powershell
& C:/Python313/python.exe tools/dev_check.py related tests.test_qt_settings_management_console tests.test_qt_settings_disclosure tests.test_qt_feishu_settings tests.test_qt_mini_window_setting tests.test_qt_private_desktop_settings tests.test_macro_console_shell tests.test_qt_startup_imports tests.test_qt_task_workbench tests.test_qt_settings_layout tests.test_qt_ui_font_scale tests.test_qt_theme --timeout 180
```

报告 `.tmp/test-logs/dev-check-related-1796193294206154700.json`：imports exit0；tests exit1，114项、2 failures、18 skips；compile因fail-fast没有执行。`check_settings_control` 第75行仍要求 width44，实际未布局隐藏label宽640，与本次允许随字号增长的控件契约冲突；`check_live_page_stack` 旧context.autoroute_catalog为Mock，在workflows.py591遍历时报TypeError。另 `check_adventure_entry` / `check_startup_font_scale` 返回0，不作为获准验证通过证据。原报告与失败日志保留，不覆盖。已获协调者授权准确迁移两处 fixture，未再执行其check函数；runner堵漏由另一实现者独立负责，候选最终把该runner作为只读依赖记录，不混入本页修改。

4. 此后只运行新增无子进程、无原生控件构造的正式mock套件。`.tmp/test-logs/settings-management-pure-mock-bounds.log`：23/23通过、无skip，覆盖构造装配、导航/viewport/字号、紧凑类别滚动和宽窄锚点、管理全部真实动作连接、真实WorkflowSession的延迟snapshot/忙/取消、字号上下界/保存失败、减少动效原属性。首次18项扩展mock数值缺失的错误继续保留。

## 最终获准检查

Task12 runner已经fresh reviewer第2轮PASS并提交`bf924b36`；协调者明确确认后，使用该只读依赖再次运行上列**相同完整related命令**，没有删去font模块、没有直接调用任何check函数。最终报告`.tmp/test-logs/dev-check-related-1796194004717161800.json`：imports/tests/compile全部exit0；118项、96通过、22跳过。四个UiFontScaleTests均在新guard的OS边界以“subprocess requires Qt/Tk widgets, a Qt platform, or application startup”拦截跳过，不当作GUI断言通过或视觉证据。runner SHA-256为`bb4a56ac20aab61364f77db3f8b3f63041ff6a568d70396149e29a4336a911ec`；候选不包含其实现，只记录只读依赖。

新增后台套件最终24/24通过，无skip，增加了经真实`theme.apply_font_scale`方法但mock字体/role边界的主题不重装契约，以及真实FONT_SCALES全部百分比文本的最小宽测量；纯mock记录`.tmp/test-logs/settings-management-pure-mock-theme.log` / `...pure-mock-widths.log`，最终状态以完整related为准。源码/新测试专项py_compile、限定diff-check及新文本末尾空白检查通过。全部失败和偏差证据保留，没有以移除测试、改验收标准或隐藏错误制造绿灯。

等待协调者将完整候选交fresh reviewer；实现者不自发独立验收结论。未运行全量或性能采样，无新性能收益结论。

## 未验证

实际可见界面、DPI/跨屏、真实布局像素/字体边界、键盘/读屏、绘制帧率、游戏执行及打包均未验；误触发的offscreen子进程不构成这些验收。本文不宣称全程没有offscreen运行、不宣称全仓绿、不宣称实际性能加速。默认仍使用 `run.bat` 源码；没有commit/push或EXE/ZIP。

## 第1轮独立审查 FAIL 与候选2返工

独立审查确认：初版只在宽窄切换时转换当前类别，保存的是紧凑外层绝对位置；其它类别在另一模式打开时既未读取紧凑历史，也未转换原内层阅读位置。导航高84、间距12时，compact A220 → B300 → wide B204 → A错误为0（应124）；wide A180 → B240 → compact B336 → A错误为0（应276）。原独立探针`.tmp/macro-settings-management-review1/review_scroll_state.py`及失败日志保留，未覆盖或改写。

正式回归先复现两项失败，`.tmp/test-logs/settings-management-round2-scroll-red.log`：2项、2 failures、exit1。修复后同两项exit0，`...round2-scroll-green-first.log`。另用允许runner重跑未改的原独立探针，2/2通过，日志`...round2-original-probe.log`（仅用新路径保留结果，原失败日志仍在）。

候选2删除旧的按模式绝对坐标字典，按类别保存**相对表单顶部的逻辑像素坐标**。宽窗读取当前原页面滚动值；紧凑窗减去当时已布局的导航高度和间距。恢复任一类别时才按当前模式/导航实际高度转换，因此未显示类别也不丢原阅读位置。None明确表示工作区顶部，首次进入与顶部在字体变化后仍留顶部；负坐标保留部分导航阅读。原生scrollbar继续负责真实范围clamp，下一次读取实际clamp值，不以不可达位置冒充恢复成功。

布局恢复期间用一个局部重入标记防止同步viewport变化把中间clamp值记作用户阅读位置；布局结束若可用宽实际改变，直接按最终viewport重排但不覆盖保存坐标。没有新增timer、固定等待、通用状态框架或旧字段兼容层。原native页面、设置和业务回调不变。此坐标契约不是字体导致内容本身重新换行后“同一文字行”定位的证明。

新增正式覆盖7项：非当前类别两方向转换、反复字体/导航高度/宽度变化、首次类别/顶部、原生范围裁切、部分导航、同步viewport重入。扩展首次缺mock原生height数值造成4 errors，日志`...round2-scroll-expanded.log`保留；准确补数字后`...round2-scroll-expanded-green.log`：31/31通过，无skip。

最终使用上列**相同完整related命令**：`.tmp/test-logs/dev-check-related-1796194582882384000.json`，imports/tests/compile全部exit0；125项、103通过、22跳过。font模块仍由已独立验收runner在OS前跳过，不直接调用check函数。候选2专项py_compile、限定diff-check及9文件文本空白检查通过；清单`.tmp/macro-settings-management/candidate-round2-sha256.json`，保留首轮清单。仅CategoryPages、新正式测试、本文相对首候选发生变化，其他候选业务保持原内容。等待协调者安排fresh reviewer第2轮，不由实现者自判PASS。

## 独立验收结论

第2轮fresh reviewer PASS。九候选及runner依赖首末hash一致。完整related125项、103通过/22跳过，imports/tests/compile全exit0，报告`.tmp/test-logs/dev-check-related-1796194711498071200.json`。原首轮滚动失败探针2/2通过，独立几何顺序探针2/2通过；探针`.tmp/macro-settings-management-review2/review_geometry_order.py`，日志`.tmp/test-logs/settings-management-review2-geometry-order-only.log`。限定diff-check通过；完整AST比较确认业务方法原样。结合Qt6.12官方QScrollArea/QLayout源码核查布局激活和范围更新先于位置恢复。

已审四张批准蓝图、七类别、13路由、四工具区、字号/减少动效、保存及延迟启动边界。本轮未运行GUI/offscreen、DPI、键盘/读屏、游戏、全量、性能或打包。此前四个offscreen子进程误运行事实保留；修复runner后字体GUI测试跳过，不算视觉通过。
