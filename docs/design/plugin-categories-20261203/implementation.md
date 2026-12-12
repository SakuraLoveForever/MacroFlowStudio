# 插件分类折叠与层级实施记录

基点38b2b713。用户确认preview.png后实施；用户追加授权后的fresh独立验收PASS，源码实现及后台验证完成，真实窗口视觉仍待人工确认。

## 实施

- 继续使用QTreeWidget父分类/子插件。仅该列表的_PluginTree在分类标题整行（含箭头）处理左击，阻止原生同事件重复翻转；分类双击不二次翻转。Enter/Space切换、左键收起、右键展开，插件行仍交原生树处理。
- 分类允许原生current/focus；业务selected_plugin_key和详情不因分类聚焦清空。其它分类独立，初次展开；显式select_plugin展开其分类后定位。
- 原生expanded状态存于既有heading，刷新不重建heading。搜索开始保存各组展开状态，查询变化时临时展开匹配组，清空恢复。相同查询下刷新不覆盖用户手动折叠。滚动锚点若落在收起组的子条目，则定位标题，防scrollToItem自动展开。
- 局部_PluginCategoryDelegate只自绘分类条：raised底、加粗冰蓝文字、展开箭头、hover与焦点轮廓。使用Qt选项字体，分类高度至少38（约30标题带加8间隙），字体增大时按fontMetrics增长。子条目保持原生绘制与选择，来源/说明用次文字、就绪用success，子行弱分隔，16逻辑像素树缩进。不创建每行widget、不加timer/动画/依赖。
- 原0a258bb9过滤器后注册顺序保留，构造事件回归仍实际执行。插件执行、设置、状态定时更新及其它页实现未改。

## 已运行检查

PowerShell环境：PYTHONPATH=.tmp/dev-deps;.deps;src;项目根；解释器C:/Python313/python.exe，headless runner；日志全部.tmp/test-logs/。

1. 新4tests红灯：1failure、6errors（keyboard subcases缺_PluginTree/原分类选择语义/搜索未展开）；plugin-categories-red.log。
2. 实施后首组22tests/2failures/4skips，plugin-categories-green-first.log。1failure为旧断言类别仅Enabled，不符合新增键盘focus要求，迁为Enabled|Selectable；1failure是旧Mock对新role返回truthy造成误判，将角色判断使用明确bool True。3个额外skip是构造装配原patch QTreeWidget未随实际局部子类更新，立即迁为_PluginTree/Delegate mock，未运行真实widget。
3. 迁移后22tests OK(skipped=1)，plugin-categories-green2.log；剩余1skip为console另一个构造fixture仍需迁移，最终同样更新，业务断言保留。
4. 新9tests OK，plugin-categories-extra.log：单击/双击、键盘、分类不清业务选择、搜索恢复、同查询刷新保留手动折叠、收起组锚点、普通插件原生透传、标题绘制与字号增长合同。
5. 初轮related89tests OK(skipped=4)，报告1796229474323028300，对应上列未迁完fixture版本，不作为最终版。
6. 最终命令：

```
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_plugin_categories tests.test_qt_plugin_console tests.test_qt_plugin_construction tests.test_qt_plugin_catalog tests.test_qt_plugin_tabs tests.test_qt_runner_plugins tests.test_macro_console_shell tests.test_qt_module_log_console tests.test_qt_settings_management_console
```

**150 tests，OK(skipped=3)**，imports/tests/compile全部exit0，报告1796229531028431800；入口plugin-categories-related-final.log。3skip均既有需Qt平台子进程的GUI合同，未把跳过算作验证通过。git diff --check通过。

## 复用与未验证

沿用批准蓝图中UI UX Pro Max层级/对比度与Qt官方原生树展开/选择/委托绘制能力；未新增依赖。原生Qt负责滚动、模型、展开状态与可访问树结构，本地代码只补分类整行交互及差异样式。

没有启动run.bat、GUI/离屏控件、完整AppContext、游戏/输入或打包。绘制测试使用QtCore事件/几何、非widget宿主和mock painter，不能证明实际窗口绘制、真实字号/DPI、鼠标hover、键盘焦点/读屏效果。需人工按蓝图确认视觉与真实操作。无性能提速声明。当前未commit，待fresh reviewer。


## 第1轮独立FAIL与返工

独立探针确认_reload_external虽blockSignals(tree)，但恢复当前项到已选子节点仍经过Qt6.12 selectionModel.currentChanged→autoScroll→QTreeView.scrollTo展开父项，刷新丢手动折叠。原探针`.tmp/plugin-categories-review1/refresh_probe.py`及失败日志`plugin-categories-review1-refresh-probe2.log`保留；旧5文件候选manifest保留为`.tmp/plugin-categories/review1-candidate-sha256.json`。

新增正式3tests使用实际_reload_external/_filter_plugins、模拟原生setCurrentItem展开祖先，先3failures，`plugin-categories-review1-rework-red.log`。恢复树current焦点与业务已选详情分离：保留当前可见分类焦点；若业务条目处在收起组，用该heading恢复树current，另用真实业务item更新详情。_filter_plugins在初次匹配/清空无结果搜索后选第一条时同样先检查组折叠，防自动current展开。显式select_plugin仍有意展开定位，不全局关闭autoScroll，不影响键盘自动滚动。

原3正式合同绿，全部新12tests OK；另补聚焦其它分类而业务选择仍在原分类的刷新合同。原独立probe原样重跑1test OK，`plugin-categories-review1-original-green.log`。最终新测试13项，related总154 tests，OK(skipped=3)，imports/tests/compile全exit0，报告1796229850245163000，入口plugin-categories-review2-related.log。真实GUI/离屏/完整AppContext仍未运行，不把Mock模拟native顺序当真实窗口验收。待fresh第2轮审查，不commit。


## 第2轮独立FAIL与原生选择返工

独立真实QItemSelectionModel探针确认：分类点击使用默认setCurrentItem会ClearAndSelect，虽业务key/详情保留，但原生子项selection消失，重新展开缺少选中高亮。原探针`.tmp/plugin-categories-review2/selection_probe.py`及失败日志保留；第2轮候选保留`.tmp/plugin-categories/review2-candidate-sha256.json`。

在_PluginTree覆写Qt原生selectionCommand：分类index返回NoUpdate（涵盖原生Up/Down键盘导航），普通插件index完全交原实现。分类鼠标setCurrentItem显式NoUpdate。恢复业务详情时通过selectionModel.select(index, ClearAndSelect|Rows)恢复实际子项selection而不移动current，因此刷新重建外部子项也可重新选中，且不触发autoScroll重开折叠组；清空业务选择时clearSelection。没有全局关闭autoScroll、没有另建选择框架。保留第1轮focus/selection与自动展开修复及显式select_plugin展开语义。

正式新增3tests以真实QtCore QAbstractListModel/QItemSelectionModel验证selectedRows/isSelected，先2failures/1error，`plugin-categories-review2-native-selection-red.log`，修复后绿。之后补真实_reload_external替换外部row、映射新index、保留分类current和折叠的真实selection回归，4tests OK，`plugin-categories-review2-real-refresh.log`。全部新分类合同17项。两轮原独立探针原样复跑共2tests OK，`plugin-categories-review2-original-probes-green.log`，打印业务key p / selected_rows [1] / expanded True。

最终related158 tests，OK(skipped=3)，imports/tests/compile全exit0，报告1796230119820360000，入口plugin-categories-review3-related.log。git diff --check通过。QtCore模型/事件与装配mocks不等于实际GUI验收；依旧无GUI/离屏/完整AppContext/游戏输入/打包，不commit，待第3轮独立审查。


## 第3轮历史结论：FAIL（追加审查已确认此轮为误判）

冻结候选5文件首末SHA全等。独立相关158 tests，OK(skipped=3)，imports/tests/compile全部exit0，报告1796230191919697000；前两轮原始探针2 tests OK，构造期事件合同实际执行。但这些绿灯未覆盖下述原生键盘条件，不能据此宣告功能完成。

阻断：分类selectionCommand返回NoUpdate保留子项selection，但Qt6.12 QAbstractItemView::keyPressEvent只有command != NoUpdate或SH_ItemView_MovementWithoutUpdatingSelection为真时才移动current。项目Fusion及stylesheet代理最终该hint为0，从首个子插件按Up因此不会移动到分类。独立实际产品键盘方法+真实QtCore QItemSelectionModel+官方原生gate探针1 test/1 failure；正式测试直接setCurrentIndex绕过该gate，覆盖不足。

证据`.tmp/plugin-categories-review3/keyboard_gate_probe.py`、`.tmp/test-logs/plugin-categories-review3-keyboard-gate.log`；同目录保存Qt6.12官方style源，前轮目录qabstractitemview.cpp:2440–2462。未运行GUI/离屏/真实输入。后续需修复分类键盘focus移动，同时保留原生child selection与前两轮折叠/自动滚动修复，并用完整原生路径条件验证。

本轮达到independent-dev-review三轮上限，未追加第4轮、未提交产品候选、未宣告完成。当前工作区保留未提交候选，日常run.bat会读取该源码，故其实际状态是鼠标折叠/样式已实施但键盘边界仍待修正，不是已经通过的交付版本。


## 追加授权后的第3轮结论纠正（未修改产品代码）

用户明确要求继续修复并允许追加审查。协调者/实现者核官方源码发现上节“Fusion及stylesheet最终hint为0”属于审查探针环境误建，不是已确认的当前产品缺陷。上节原FAIL、探针、日志保留为历史，不能再以其错误常量证明当前键盘阻断。Qt6.12.0 QCommonStyle::styleHint在SH_ItemView_MovementWithoutUpdatingSelection分支明确ret=true；QFusionStyle无该hint覆写；QStyleSheetStyle未覆盖此hint，最终转baseStyle。旧探针强制movement_without_selection=False，忽略具体分支，把默认初始值当最终结果。

进一步按项目headless runner执行实际Qt对象只读查询：QStyleFactory.create('Fusion')产生的是QObject style、不是QWidget；构造源码仅QCommonStyle初始化及名称赋值。没有创建任何QApplication/QGuiApplication/QWidget。实际PySide6及Qt版本均6.12.0；该style.styleHint(hint,None,None)返回1，查询前后QCoreApplication.instance身份不变。无需且没有新增QProxyStyle或平台兼容层。产品plugins.py逐字SHA仍等于第3轮冻结候选。

正式增加CompleteNativeKeyboardGateTests三项：使用实际Fusion styleHint（不是硬编码true）、真实QItemSelectionModel、实际selectionCommand/产品keyPressEvent，并完整执行native gate→setCurrentIndex/currentChanged回调→后续setSelection相同flags。覆盖Up/Down/Home/End/PageUp/PageDown跨两分类及普通插件目标、普通/Ctrl组合，验证current、selectedRows与业务key；普通plugin采用Qt6.12 SingleSelection实际ClearAndSelect/Deselect语义，不混用ExtendedSelection假设。MoveCursor目的index由测试提供，不声称验证真实widget几何或moveCursor。独立style查询合同还明确无application构造。三项通过，旧两轮真实缺陷的修复保留。

两轮原probe加准确接入实际Fusion hint的第三probe副本，共3tests OK，`plugin-categories-probes-corrected-fusion-green.log`，副本`.tmp/plugin-categories/corrected_keyboard_gate_probe.py`，原第三probe未改；其硬False版本重新运行仍1failure，`plugin-categories-original-false-gate-counterexample.log`，作为错误环境反例保留，不计作已证实产品错误。完整gate初轮由已核源码true常量装配的2tests OK日志也保留；最终版改为实际Fusion对象查询，日志`plugin-categories-native-fusion-complete-gate.log`。

最终相关161 tests，OK(skipped=3)，imports/tests/compile全exit0，报告1796230778840340100，入口plugin-categories-corrected-gate-related.log。构造事件回归实际执行。仅测试和本实施说明变化；UI产品无新增改动。实际GUI/离屏/完整AppContext/run.bat/游戏输入仍未执行，尚待用户已授权的fresh追加独立验收与协调者提交。


## 用户追加授权后的独立验收：PASS

2026-12-03用户明确允许继续修复并追加审查。最新5文件候选首末SHA全等，产品plugins.py与第3轮候选逐字相同；没有为错误False环境假设增加QProxyStyle或其它兜底。

新审查者独立核同版本QCommonStyle显式返回true、Fusion/stylesheet代理未覆盖，实际创建纯QObject Fusion style查询返回1（无QApplication/QGuiApplication/QWidget）。修正第三轮探针为实际hint并补原生后续selection后，焦点正常到达分类且child selection保留。原错误探针及失败日志保留；它是错误环境模型的反例，不再作为当前产品键盘阻断的证据。

独立相关161 tests，OK(skipped=3)，imports/tests/compile全exit0，报告1796230894028091600；独立探针3 tests OK，前两轮真实缺陷回归通过。构造期事件3项实际执行非skip，git diff --check通过。证据`.tmp/test-logs/plugin-categories-extra-review-related.log`、`plugin-categories-extra-review-probes.log`及`.tmp/plugin-categories-extra-review/actual_keyboard_probe.py`。

分类整行/箭头点击、键盘、真实选中高亮、搜索与刷新状态保留、过滤器初始化顺序获得本轮后台验收。未运行GUI/离屏控件/完整AppContext/真实输入/打包；键盘证据包含真实产品方法、实际selection model与Fusion hint及重建的原生事件尾部，不等同真实窗口操作。最终视觉、DPI、悬停/焦点和读屏仍需人工确认。


## 默认收起追加要求（基点d12b1e1d）

用户要求“默认要是收起的”。仅修改两处默认bool：新建heading.setExpanded(False)；清空搜索时无搜索前快照的新分类默认为False。已有组不在添加child/刷新时重设expanded，保留手动展开/收起；搜索临时展开与显式select_plugin有意展开定位继续不变，外观布局未改。最新默认要求优先于前文历史“初次展开”描述。

正式DefaultCollapsedCategoryTests两项先2failures，`plugin-default-collapsed-red.log`；改两bool后2tests OK，`plugin-default-collapsed-green.log`。覆盖真实_add_catalog_row首次分类收起、追加child保持手动展开、清空搜索新分类无快照默认收起。既有NativeAutoscrollRefreshTests确认首次_filter选择收起组的首个匹配不触发父组自动展开；原真实_reload_external/键盘selection/构造事件回归一并通过。console仅同步原默认展开断言到False，不改其它业务断言。

准确命令：

```
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_plugin_categories tests.test_qt_plugin_console tests.test_qt_plugin_construction tests.test_qt_plugin_catalog tests.test_qt_plugin_tabs tests.test_qt_runner_plugins tests.test_macro_console_shell tests.test_qt_module_log_console tests.test_qt_settings_management_console
```

最终163 tests，OK(skipped=3)，imports/tests/compile全exit0，报告1796231149374727900，入口plugin-default-collapsed-related.log；git diff --check通过。无GUI/离屏/完整AppContext/run.bat/游戏输入或打包。未commit，待fresh独立审查。


默认收起补充第1轮独立PASS：5文件首末SHA一致，163 tests，OK(skipped=3)，imports/tests/compile全0，报告1796231261297845600；独立初次刷新/显式定位探针2 tests OK。新分类和搜索期新增分类清空后的默认均为收起，用户手动展开/刷新及显式定位展开语义保留。日志.tmp/test-logs/plugin-default-collapsed-review-*；未运行GUI/离屏/完整AppContext/真实输入或打包。
