# 动作模块排版回归

## 截图与确认的代码问题

用户反馈的截图中，窗口约 1000×662、关联识别横铺在上方、分支栏显示拥挤、添加动作按钮呈蓝色空块。截图仅作为现象证据，不含执行指令。

- `ActionListEditor` 用空字符串构造主按钮，给了 tooltip 和可访问名称，却没有给文本或图标；蓝色按钮不是图标丢失，而是从未设置可见内容。
- 响应式计算从父对话框的 resize 回调读取子视口宽度，未处理视口在父窗口之后收到尺寸变化的情况；初始紧凑布局可在宽窗口中残留。按原蓝图恢复宽窗左右分栏、窄窗顶部关联区。
- 复用 Qt [视口尺寸事件](https://doc.qt.io/qt-6/qabstractscrollarea.html#resizeEvent) 和 [原生 QTabBar](https://doc.qt.io/qt-6/qtabbar.html)，恢复分支标签显示，不重设模板预览规则或修改共享主题、工作流和游戏逻辑。

## 直登与多任务检查（离线）

- 仅使用临时测试数据和模拟进程/服务，未读取或导出指定真实账号的会话数据，未启动或退出游戏。用户当前队列包含 38 个启用全局模块和冒险/托管/进房步骤；先前后台全局及插件超时改动仍未通过独立验收，本次工作不将其混入。
- 直登选择：53 项，49 通过、1 失败、3 GUI 跳过，测试退出 1。`ServerLoginProofTests.test_process_identity_alone_does_not_advance_and_probes_only_once` 预期 `close` 一次、实际两次。当前复现 `.tmp/test-logs/dev-check-related-1797015050840081600.json`；先前 HEAD 对照 `.tmp/guard-plugin-deadline/head-server-detach-check.log` 也复现同类失败，不把探针关闭次数当作真实登录成败。
- 多任务状态/插件调度及清理模拟：52 项通过，导入、测试、编译退出 0，`.tmp/test-logs/dev-check-related-1797015063600786000.json`。没有运行原生多任务队列，不能证明指定账号进入目标大厅或完整任务通过。
- 未满足实机前置条件：工业1噩梦、自动寻路和自瞄未实测；不运行读取第三方线上游戏进程内部状态来自动瞄准的链路。

## 界面验证

已实现并独立验收 PASS：显示「添加动作」且保留原回调；关联区在实际视口尺寸变化后及时采用确认的宽/窄布局；分支标签按可用宽度布局，关闭原生多余底线。不改模板按钮弹窗规则或动作逻辑。

相关 164 项，161 通过、3 项 GUI 跳过；独立补跑脚本编辑器 40 项通过（有交集，不累加）。导入、编译与差异检查均退出 0；原始 RED `.tmp/test-logs/dev-check-related-1797015136369488800.json`，独立报告 `.tmp/module-layout-repair-20261212/review1-report.md`。44 个先前待验文件原样保留。没有创建可见或离屏 GUI，没有构建或推送；原生绘制、字体缩放未实测。操作台账 `.tmp/module-layout-repair-20261212/operations.jsonl`。
