# 插件页构造期事件导致启动退出修复

基点：91477301。用户双击run.bat后没有窗口；2026-12-02 22:43:48的crash.log明确记录MainWindow._build_pages → PluginsPage._build_console → layout.addWidget(scroll)期间同步事件，eventFilter读取尚未创建的action_stack，抛出AttributeError。未将启动失败误判为后台常驻或视觉未显示。

## 根因与最小修复

改版bcbcc636把viewport事件filter装在console其它控件创建之前。filter接收所有事件，非Resize也会计算第二分支的self.action_stack；Resize则过早调用依赖header等控件的_reflow_console。action_stack自己的filter也在其余依赖创建之前安装。将两次installEventFilter统一移至所有console控件与Tab顺序构造完成后，保持原eventFilter、初始_reflow_console及Resize路由不变。没有增加hasattr/getattr兜底、空对象、timer、异常吞掉或新依赖；不改布局、样式和业务动作。

复用Qt已有生命周期能力。官方：[事件系统](https://doc.qt.io/qt-6/eventsandfilters.html)、[QObject过滤器](https://doc.qt.io/qt-6/qobject.html#installEventFilter)。安装后filter即接收被观察对象的事件，初始化依赖应先准备好。只读检查logs/modules/workflows同类注册：对应filter需要的字段在安装前已构造，未发现相同缺失属性证据，因此未扩改其它页。graphify现有图查询指向旧ui/app/plugins_page.py，根因以当前源码/实际crash栈为准。

## 后台回归

新增tests/test_qt_plugin_construction.py：实际执行_build_console，所有widget构造均mock；真实QObject/QEvent/QCoreApplication安装filter并在layout.addWidget和action_stack.addWidget过程中投递Polish、Resize、Show事件。页面宿主使用SimpleNamespace，缺字段不会被Mock自动制造；事件异常捕获后在发送边界重新抛出，防PySide override吞掉错误使测试假绿。构造完成后验证viewport Resize只重排、action_stack Resize只调整动作区，非Resize均传递给基类。只在本测试拥有QCoreApplication时shutdown清理。

- 首个装配尝试3 errors为测试宿主遗漏context且无QCoreApplication未投递事件，不作产品红灯；日志plugin-startup-construction-red.log保留。
- 补齐装配后正式红灯3 tests / 3 errors：Polish/Show缺action_stack，Resize缺header，与实际崩溃生命周期一致。plugin-startup-construction-red2.log。
- 移动两处注册后同组3 tests OK，plugin-startup-construction-green.log。
- 首次related命令写错两个不存在模块名，87 tests / 2 errors / skipped=3，报告1796222863966595100，保留plugin-startup-related-first.log；不是产品回归。
- 正确相关命令：141 tests，OK(skipped=3)，imports/tests/compile全部exit0，报告1796222886216939900；入口plugin-startup-related.log。不从testsRun减总skip推算成功数量。

命令（PowerShell，解释器C:/Python313/python.exe，PYTHONPATH=.tmp/dev-deps;.deps;src;项目根，HYPOTHESIS_STORAGE_DIRECTORY=.tmp/hypothesis）：

```
C:/Python313/python.exe tests/run_headless.py tests.test_qt_plugin_construction
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_plugin_construction tests.test_qt_plugin_console tests.test_qt_plugin_catalog tests.test_qt_plugin_tabs tests.test_qt_runner_plugins tests.test_macro_console_shell tests.test_qt_module_log_console tests.test_qt_settings_management_console
```

日志均在.tmp/test-logs/；原crash.log未改，快照.tmp/plugin-startup-fix/crash-before.log。验证未启动run.bat/pythonw、GUI或离屏widget、完整AppContext、游戏/输入；不能将这些后台合同当成实际窗口启动验收。待独立审查。


## 第1轮独立验收：PASS

3文件首末SHA一致。独立相关141 tests，OK(skipped=3)，imports/tests/compile全exit0，报告1796222992707007200；独立探针模块5 tests OK（2新增、3导入合同）。基线方法在同一构造fixture复现action_stack/header缺字段；当前构造与两Resize路由通过。独立探针另核viewport/action_stack/unrelated对象的事件基类实际调用参数及True/False返回，补足正式测试仅检查Mock预置返回值的弱断言。git diff --check通过。

首个独立探针因复制基线函数globals使mock未生效而报错，改为原module globals后通过；原失败日志保留，不当产品失败。证据`.tmp/test-logs/plugin-startup-review-related.log`、`plugin-startup-review-independent2.log`及`.tmp/plugin-startup-review/independent_probe.py`。原crash.log未修改。此次PASS证明已知构造崩溃修复，真实窗口启动仍由用户确认；未运行GUI/离屏/完整AppContext/游戏或打包。
