# 多任务表格悬浮刷新（2026-12-10）

## 原因与处理

`SelectionTableView.mouseMoveEvent` 原来每次鼠标移动都请求整个 viewport 刷新，即使悬浮行没有改变。Qt 的原生行悬浮路径本身已经局部刷新；额外的全视口请求会把局部刷新扩大到整个表格。工作流展示模型的相关 `data()` 路径为内存读取，本次不加缓存、不改模型。

现在只在悬浮行改变时更新状态，并对旧/新行按当前 `rowViewportPosition()`、`rowHeight()` 请求局部更新；区域裁剪到 viewport，覆盖完整可见宽度。离开或进入空白仅清除旧行。同一行内移动不再附加项目级刷新。Qt 原生鼠标分派、选择、勾选、拖拽、既有颜色与绘制逻辑保持原样。没有定时器、防抖、强制同步重绘或新依赖。

复用依据：[QWidget.update(QRect)](https://doc.qt.io/qt-6/qwidget.html#update-1)、[QTableView 行几何](https://doc.qt.io/qt-6/qtableview.html#rowViewportPosition)、[Qt 上游 setHoverIndex 行级更新](https://github.com/qt/qtbase/blob/dev/src/widgets/itemviews/qabstractitemview.cpp)。直接使用已有 PySide6/Qt 能力，不引入其他表格库。

## 可重复的后台工作量测量

对比 `8343d1a5` 中的真实原方法和修后方法；同一轨迹每行移动20次、依次跨行、往返10轮。使用 fake viewport 记录项目代码请求的更新次数与像素面积，Qt 原生鼠标事件边界被 mock，没有创建窗口。

| 场景 | 鼠标事件 | 项目刷新请求（前→后） | 全视口请求（前→后） | 累计请求像素面积（前→后） |
|---|---:|---:|---:|---:|
| 6行×9列，880×240 viewport，行高30 | 1200 | 1200→119 | 1200→0 | 253,440,000→3,141,600（减少98.76%） |
| 40行×9列，880×1200 viewport，行高30 | 8000 | 8000→799 | 8000→0 | 8,448,000,000→21,093,600（减少99.75%） |

这些是项目请求的脏区工作量，不是最终合并后的绘制面积、完整 Qt paint 计数、帧时间或真实鼠标到屏幕延迟。不能据此声称实机延迟降低某个毫秒数。原有单元测试和实际指针体验仍需区分。

测量中间脚本/结果位于 `.tmp/hover-latency/measure.py` 和 `measurements.json`；日志 `.tmp/test-logs/table-hover-measure.log`。正式无窗口回归 `tests/test_table_hover_responsiveness.py` 覆盖同一行、跨行、离开/空白、变量行高、垂直滚动裁剪与隐藏/离屏行；原生分派保留。未启动可见 GUI、未注入桌面输入。

## 已知基线问题

扩展103项回归有1失败、2错误；隔离导出的 `8343d1a5` 在相同用例上得到相同结果：`test_qt_native_tables` 的旧背景色断言与当前 theme 不符；`test_qt_workflow_steps.AdventureWorkflowTests` 两个旧 fake Player 缺少 `_poll_guards`。本次不调整这些无关断言或视觉样式。基线证据 `.tmp/test-logs/table-hover-baseline.log`；扩展结果 `.tmp/test-logs/dev-check-related-1796900496723483400-tests.log`。
