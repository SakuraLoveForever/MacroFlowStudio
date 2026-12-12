# 软件设置统一排版

用户已确认这两张904×560蓝图，并授权其他设置分类统一排版、保留现有功能。图片是设计稿，不是运行截图。

![录制与显示](recording.png)
![执行行为](execution.png)

## 交互与布局契约

- 八个分类：录制与显示、执行行为、目标窗口、快捷键、目录与说明、坐标记录、新建默认值、私有桌面。
- 名称与辅助文字在左，开关/数值/动作在右；行最小高度48，文字换行自然增高，不固定高度。控件组使用项目现有 FlowLayout，可在窄桌面窗口/字体放大时换行；未引入移动端布局或修改默认窗口大小。
- 设置页专属卡片：标题与说明在面板外，正文左右16间距，行内上下8、文字与控件间20，设置组间16。颜色使用当前 PALETTE，不改变全局主题。
- 开关保留 QCheckBox 的原生 checked/toggled、焦点和键盘语义，使用已有 ToggleSwitch 外观；空文字开关必须有 accessibleName，帮助文字作为 accessibleDescription，标题保留 buddy。
- 长状态值（当前文件、最近坐标）使用全文宽度，不挤在右侧控件列。快捷键继续使用只读展示表和配置弹窗，不改表格语义。
- 页面沿用 CategoryPages 的现有桌面窄窗重排、独立滚动与分类滚动位置恢复。私有桌面入口索引动态计算。
- 设置值、默认值、即时保存、后台线程、Qt队列信号、副作用、失败回退都不改；禁用/发送中/失败反馈沿用原路径。

## 功能保留清单

| 分类 | 保留功能 |
|---|---|
| 录制与显示 | sound_enabled、测试声音/飞书；mini_window_enabled、execution_mini_enabled、execution_mini_edge_hide；main_window_always_on_top及alwaysOnTopChanged；execution_main_window_topmost；ui_reduce_motion与应用属性；close_action；执行小窗位置MINI_CORNER_KEY |
| 执行行为 | repeat；partial_script_globals、partial_workflow_globals；focus_mode_enabled；switch_english_input_enabled；PRIVATE_DESKTOP_KEY、NO_FOCUS_KEY；GAME_FOCUS_KEY及设置失败时开关回退 |
| 目标窗口 | 选择/清除绑定、完整标题及省略显示；activate_target_enabled、park_cursor_after_click；坐标定位、坐标读取复制、拖动取窗口、进程与窗口信息；样式配置、执行分辨率选择、restore_resolution_after_run |
| 快捷键 | 列表状态刷新，空表仍可见，脚本选择/编辑/启停/删除等仍由原配置弹窗负责 |
| 目录与说明 | 分类脚本目录配置、引用提交保护、库刷新、脚本函数说明 |
| 坐标记录 | 启停记录、F8保存、打开目录、当前文件和最后坐标、状态更新 |
| 新建默认值 | 自动跑图脚本属性、寻路步骤默认配置及原保存弹窗 |
| 私有桌面 | 当前桌面状态、切换与重入阻止、原异步线程和错误提示、选择并启动程序、F7往返 |

## 复用与验证

使用现有原生 Qt、Card、ToggleSwitch 和项目改编的 Qt FlowLayout（BSD-3-Clause），未增加依赖。参考 [UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill/blob/main/src/ui-ux-pro-max/templates/base/quick-reference.md) 的标签/帮助/间距规则，以及 [Qt表单布局](https://doc.qt.io/qt-6/qformlayout.html) 能力。

无窗口回归覆盖实际 builder 的完整行/入口清单、开关初值与持久化、原信号/副作用、焦点设置失败回退、飞书加载恢复、全宽状态值、控件组在100%/200%尺寸下的真实 FlowLayout 几何。测试只替换 QWidget 构造/系统边界，不启动可见或离屏应用。

真实 Qt 布局和视觉体验尚未验收；后台运行器跳过的构造测试不能当作视觉通过。没有构建或打包EXE。
