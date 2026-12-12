# 紧凑 Qt UI 开源复用调研

查询日期：2026-10-27。范围：Windows、现有 PySide6 Essentials 6.12、离线源码启动；需要修复几何与信息布局，保留业务服务和冰蓝雷姆主题。

结论：直接适配 [Qt 官方 FlowLayout](https://github.com/pyside/pyside-setup/blob/dev/examples/widgets/layouts/flowlayout/flowlayout.py)，配合现有 QBoxLayout/QSS；不安装新主题库。官方示例明确提供 BSD-3-Clause 许可，源文件保留版权，许可全文存于 `docs/licenses/qt-flowlayout-BSD-3-Clause.txt`。改动包括隐藏项处理、确定的间距、内容尺寸、插入操作。原生布局已有全部需要的伸缩/换行基础能力。

GitHub API 本轮返回未认证限流；Star 使用本轮仓库网页显示的约数，不能视作精确计数。未能核实的时间明确列出，不用发布时间代替代码维护时间。

| 项目 | Star / 核验日 | 代码维护 / 最新发布 | 许可证 | 技术栈与部署难度 | 能直接用的部分 | 二次开发点 | 改造成本 | 主要风险 |
|---|---|---|---|---|---|---|---|---|
| [QFluentWidgets](https://github.com/zhiyiYo/PyQt-Fluent-Widgets) | 网页约 8.1k / 2026-10-27 | 实质提交日期未核实；[release 页面](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/releases)显示 v1.7.0、10月20日，年份未核实；未见归档标识 | [GPL-3.0](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/LICENSE)；另有商业许可 | Python、PyQt/PySide；中 | 导航、设置卡、FlowLayout | 现有控件类、主题与菜单需适配，角色仍需自行接入 | 高（整套替换） | 许可义务、额外框架与部署依赖；不复制其代码 |
| [PyQtDarkTheme](https://github.com/5yutan5/PyQtDarkTheme) | 网页 757 / 2026-10-27 | 实质提交日期未核实；[release 页面](https://github.com/5yutan5/PyQtDarkTheme/releases)显示 v2.1.0、12月25日，年份未核实；未见归档标识 | [MIT](https://github.com/5yutan5/PyQtDarkTheme/blob/main/LICENSE.txt)，图标另有 Apache-2.0 | Python、PySide/PyQt；低 | 深浅 QSS、调色板 | 仍须实现所有响应式布局和角色，现有对象名样式须重整 | 中 | 引入第二套 QSS 不能解决溢出，增加样式冲突面 |
| [qt-material](https://github.com/UN-GCPDS/qt-material) | 网页约 2.9k / 2026-10-27 | 实质提交日期未核实；[release 页面](https://github.com/UN-GCPDS/qt-material/releases)无发布；未见归档标识 | [BSD-2-Clause](https://github.com/UN-GCPDS/qt-material/blob/master/LICENSE) | Python、Qt Widgets、样式模板；低 | Material 主题、density_scale | 调整品牌样式；所有布局问题和角色仍需实现 | 中 | 替换现有样式、额外模板依赖，默认 Material 外观并不等于用户要求 |

以上成本是针对现有前端的相对工程判断，不是工期承诺。三个候选均不提供本项目后台插件的直接业务接入，也不提供六页面的雷姆素材。

接入步骤：保留当前 PySide6 依赖 → 将官方最小 FlowLayout 收入共享 widgets → 页头/工具栏/插件条目复用 → 后台几何测试检验长文本、不同宽度与字体 → 全量后台回归。角色使用内置 imagegen 生成并随源码保存，不从第三方仓库抓取未授权图片，不运行时联网下载。

## 后续截图反馈的适配

本日继续查看 [QFluentWidgets 设置界面示例](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/examples/window/settings/setting_interface.py)、[设置卡片说明](https://github.com/zhiyiYo/PyQt-Fluent-Widgets/blob/master/docs/source/settings.rst) 和 [qt-material](https://github.com/UN-GCPDS/qt-material)，参考按内容组织卡片、减少拉伸占位的方式；不复制 GPL 组件实现。现有 AdaptiveCards 改为把下一张卡片放入较短列，使用 Qt 高宽协商保持各卡片独立高度；运行日志放在列布局之外。

选项框采用已安装 Qt 6.12 的 [QComboBox 原生 API](https://doc.qt.io/qtforpython-6/PySide6/QtWidgets/QComboBox.html)：`AdjustToMinimumContentsLengthWithIcon` 避免由最长选项撑宽；`LabelDrawingMode.UseDelegate` 配合 `ElideRight` 和完整悬停文本。启动圆环使用同一 Qt 的 QPainter 画弧，只在真实阶段完成时更新，没有引入新动画/界面框架依赖。三个候选的许可与集成成本判断仍如上表。
