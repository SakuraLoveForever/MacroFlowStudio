# 执行小窗贴边隐藏

查询日期：2026-10-26。结论：继续使用项目已有 Tkinter/ttkbootstrap 和 Win32 窗口控制，不新增依赖。检索没有发现可直接嵌入当前 Tk 小窗、同时覆盖四边四角收缩、悬停恢复且不激活游戏窗口的成熟库。

## 开源复用比较

Star、归档状态、提交日期与发布日期来自本次 GitHub API 查询；许可证读取了仓库 LICENSE。下表的提交时间仅表示仓库最新提交，不将其等同于最近实质代码维护（后者未逐项核实）。三个仓库均未归档。

| 候选 | Star | 最新提交 / Release（UTC） | 许可证 | 可复用部分、缺口与成本 |
| --- | ---: | --- | --- | --- |
| [ttkbootstrap](https://github.com/israel-dryer/ttkbootstrap) | 2662 | 2026-10-25 / 2026-10-25 | [MIT](https://github.com/israel-dryer/ttkbootstrap/blob/master/LICENSE) | 已有依赖，Tk Toplevel、控件及 after 事件循环可直接复用；没有现成贴边隐藏控制器。补充局部状态与几何动画，集成成本低，无新增部署组件。继续使用项目锁定版本，不升级。 |
| [PyQt-Frameless-Window](https://github.com/zhiyiYo/PyQt-Frameless-Window) | 766 | 2026-08-02 / 2026-02-07 | [GPL-3.0](https://github.com/zhiyiYo/PyQt-Frameless-Window/blob/master/LICENSE) | 无边框窗口基础设施；不是 Tk 的自动隐藏插件。需要引入 Qt、另一套事件循环及重写小窗，成本高，仍需开发贴边策略；分发还需评估 GPL 义务。不采用。 |
| [pywinauto](https://github.com/pywinauto/pywinauto) | 6230 | 2026-10-23 / 2026-10-15 | [BSD-3-Clause](https://github.com/pywinauto/pywinauto/blob/master/LICENSE) | 已有依赖，可控制 Windows 窗口位置/尺寸，但不是自动隐藏动画库。仍需开发全部交互；直接复用项目已有 SetWindowPos 封装更短，也明确保留 SWP_NOACTIVATE。集成成本低，但本功能无需调用自动化层。 |

以上为窗口基础能力候选，没有把任何一项视为提供完整自动隐藏功能。采用已有能力，新增一个独立的执行小窗隐藏控制器；没有复制候选仓库代码。

## 行为与实现

- 仅执行小窗启用。进入当前应用所在显示器工作区四边 16 物理像素内即可自动隐藏；四角同时满足两个方向时，向相应角收缩。
- 鼠标离开小窗及 12 像素缓冲区约 650 毫秒后收起。边缘标识为 8×32 或 32×8，角落为 18×18。
- 鼠标进入标识周围 12 像素时展开，回到保存的完整位置。收起和展开使用约 220 毫秒的 cubic ease-out，支持中途反向。
- 只保存展开位置。拖动期间停止收缩，移到中间后不自动隐藏；分辨率/工作区改变时重新计算位置。关闭小窗时取消控制器定时器。
- 通过 SetWindowPos 同时改变位置和尺寸，明确保留 SWP_NOACTIVATE 和 SWP_NOZORDER，支持负桌面坐标。每帧不创建新窗口、不请求焦点。
- 原有状态刷新仍运行，但不再覆盖控制器的收起尺寸。

## 验证

后台单元测试覆盖四边四角、负坐标、悬停缓冲、动画中间帧与反向、拖动、工作区变化、重复刷新、关闭取消定时器和原生窗口标志。测试使用模拟窗口及时间，不创建 Tk 根窗口或启动软件界面。交付沿用根目录 run.bat，不构建 exe/ZIP。
