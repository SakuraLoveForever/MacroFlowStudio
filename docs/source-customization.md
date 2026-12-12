# 源码自定义指南 · 12 模块深度索引

[← 返回仓库首页](../README.md) · [开发指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/development.md) · [代码执行指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/code-execution.md) · [项目目录](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/project-layout.md)

> [!NOTE]
> 本文档面向需要改动应用源码的开发者，所有源码链接均指向统一开发分支 `main`。如果只需编排自动化任务，请优先使用 Studio 界面或脚本/工作流入口，无需改动执行内核。

## 目录

1. [自己的脚本与 Python 接口](#1-自己的脚本与-python-接口)
2. [脚本语法、解析与保存](#2-脚本语法解析与保存)
3. [动作类型与执行内核](#3-动作类型与执行内核)
4. [识图与离线 OCR](#4-识图与离线-ocr)
5. [模块识别与条件分支](#5-模块识别与条件分支)
6. [工作流编排、执行与恢复](#6-工作流编排执行与恢复)
7. [录制、输入、快捷键与坐标](#7-录制输入快捷键与坐标)
8. [界面、主题与布局](#8-界面主题与布局)
9. [本地插件与内置插件](#9-本地插件与内置插件)
10. [游戏专用服务与导航](#10-游戏专用服务与导航)
11. [设置、存储、引用与导入导出](#11-设置存储引用与导入导出)
12. [命令行、日志与诊断](#12-命令行日志与诊断)
- [本地数据位置](#本地数据位置) · [标准修改流程](#标准修改流程)

---

### 1. 自己的脚本与 Python 接口

**改哪里：** 在设置指定的脚本目录新建 `.py`，或通过 Studio 新建脚本。应用接口定义在 [python_script.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/python_script.py)；完整用法见 [Python 脚本接口](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/python-scripts.md)。

三类入口不要混用：

| 入口 | 用途 | 编辑方式 |
| --- | --- | --- |
| `main(ctx)` | 普通 Python，适合函数、条件和循环 | 源码编辑器或外部编辑器 |
| `build_script()` | 返回动作计划，适合录制与动作表编辑 | 动作表与其源码表示 |
| `build_workflow()` | 返回工作流步骤，组合脚本、模块与插件 | 工作流源码及生成的步骤 |

最小普通 Python 示例，只写日志并等待，不发送键鼠输入：

```python
def main(ctx):
    for index in range(3):
        ctx.log(f'第 {index + 1} 轮')
        ctx.wait(ms=250)
```

将其保存为 `scripts/python/hello.py` 后，可先检查，再运行：

```powershell
.\run.bat script validate .\scripts\python\hello.py
.\run.bat script run .\scripts\python\hello.py --no-window-binding
```

**怎样改：** 优先调用 `ctx.action(...)`、`ctx.run_module(...)`、`ctx.run_script(...)` 等既有接口；等待用 `ctx.wait`，不要把长时间等待写成不响应暂停和停止的循环。需要新 API 时，在 `ScriptContext` 接入现有执行服务，而不是另造键鼠执行线程。

**如何验证：** `tests.test_python_scripts`、`tests.test_python_script_boundary`、`tests.test_cli_script`。运行涉及实际输入的个人脚本，不等于后台单元测试。

---

### 2. 脚本语法、解析与保存

**改哪里：** [script_code.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/script_code.py) 提供声明式动作函数；[script_source.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/script_source.py) 读取源码，[script_render.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/script_render.py) 输出源码，[script_sidecar.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/script_sidecar.py) 管理伴随信息。基础对象与动作标识见 [models.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/models.py)。

**怎样改：** 新增语法时同步检查“读取 → 动作对象 → 编辑 → 保存 → 再读取”的往返。复制、移动和跳转依赖稳定动作 ID，不要仅按列表下标重连引用。普通 Python 的 `main(ctx)` 与声明式计划有不同解析边界，不要把任意 Python 运算当作动作表支持的语法。

**如何验证：** `tests.test_script_authoring`、`tests.test_script_editing`、`tests.test_action_identity_properties`。详细任务写法见 [节点脚本编排指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/node-script-authoring.md)，其中路线示例是语法说明，不是已验证通关策略。

---

### 3. 动作类型与执行内核

**改哪里：** [actions.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/actions.py) 统一定义动作目录、默认参数、校验和摘要；[动作编辑器](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/action_editor.py) 提供表单；[player 包](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/execution/player) 按职责执行动作；[playback.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/playback.py) 协调执行会话。

**怎样改：** 添加动作应同时给出默认数据、参数校验、摘要、表单与执行分派，并检查声明式脚本的表示。识图、OCR、应用管理和流程控制已经分文件维护，新增逻辑放到所属职责，不继续堆到 UI 或总协调对象。遇到暂停、F12、异常与结束时，已按住的键鼠必须沿现有路径释放。

**如何验证：** `tests.test_action_palette_and_cache`、`tests.test_player`、`tests.test_python_scripts`；涉及动作字段时补 `tests.test_qt_action_fields`。

---

### 4. 识图与离线 OCR

**改哪里：** [image_match.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/image_match.py) 管图像匹配，[ocr.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/ocr.py) 管离线 OCR；动作执行接入 [player/image.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/player/image.py) 与 [player/ocr.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/player/ocr.py)。

**怎样改：** 调整阈值、文字匹配和区域时，先确认截图的坐标系与目标窗口缩放；模板、检测区域和返回坐标要一致。OCR 模型按需加载，发布运行目录中的 `rapidocr_ocr/` 是完整识别组件，不应只替换一个模型后假定依赖齐全。截图或引擎异常不应直接当成“目标没出现”。

**如何验证：** `tests.test_ocr_engine`、`tests.test_cli_detect_image`、`tests.test_module_match_diagnostics`；可用已保存图片做诊断，避免为调参反复触发真实操作。构建期 OCR 依赖闭包由 [ocr_deps_setup.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/tools/ocr_deps_setup.py) 维护，日常识别调试不需要重新构建。

---

### 5. 模块识别与条件分支

**改哪里：** [module_schema.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/module_schema.py) 和 [modules.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/modules.py) 管数据与规则；[module_library.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/module_library.py) 管目录与检索；[player/modules.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/player/modules.py) 管执行；[module_editor.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/module_editor.py) 和 [module_recognition.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/module_recognition.py) 管编辑。

**怎样改：** 先在模块管理里配置图片、文字、数字或进程条件，以及出现/消失、等待规则和结果分支；只有现有选项覆盖不了需求时才改 schema。新增字段要连通默认值、保存、重新打开、引用行与运行器。模块 ID 被脚本和工作流引用，改名或分类移动不应产生一个无关的新对象。

**如何验证：** `tests.test_module_objects`、`tests.test_module_detection`、`tests.test_module_search_and_wait`、`tests.test_module_binding_schema`。只测识别结果，还不足以证明跳转、等待和引用正确。

---

### 6. 工作流编排、执行与恢复

**改哪里：** [workflow_code.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/workflow_code.py) 定义 Python 编排接口，[python_workflow_build.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/python_workflow_build.py) 生成步骤，[workflow.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/workflow.py) 执行工作流；[保存服务](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/workflow_document_save.py) 管文档，[workflow_run_state.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/workflow_run_state.py) 管界面运行状态。

最小 Python 工作流只包含一个等待动作：

```python
from macroflow.workflow_code import action, workflow


def build_workflow():
    return workflow(
        action('delay', ms=250, step_id='wait'),
        name='等待示例',
    )
```

**怎样改：** 在工作流编辑器中调整步骤、次数、开始前等待与重复间隔；要改运行规则，再改服务层。区分“当前执行进度”“剩余次数”和“源码初始定义”。自动重跑、从指定步骤运行、片段试跑与手动停止不应混成同一种状态。全局检测与失败恢复分别由 [guards.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/guards.py)、[recovery.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/recovery.py) 等现有服务负责。

**如何验证：** `tests.test_python_workflow_build`、`tests.test_workflow_runtime_regressions`、`tests.test_workflow_run_state`、`tests.test_qt_workflow_start`。完整 API 和 CLI 选项见 [从代码使用 MacroFlow](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/code-execution.md)。

---

### 7. 录制、输入、快捷键与坐标

**改哪里：** [recorder.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/input/recorder.py) 与 [rawinput.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/input/rawinput.py) 采集输入，[recording.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/recording.py) 协调录制；[timeline.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/timeline.py) 管回放时序，[wininput.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/input/wininput.py) 发送输入。快捷键见 [hotkey_bindings.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/input/hotkey_bindings.py) 和 [Qt 热键入口](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/hotkeys.py)。

**怎样改：** 普通鼠标坐标与游戏相对转向是不同数据，调整采样不要混用。全局热键、录制事件和合成回放事件应保持隔离，避免把控制键或软件自己发出的输入重复录入。坐标适配还关联 [display_dpi.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/display_dpi.py) 与 [execution_resolution.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/execution_resolution.py)，改一处时检查同屏、换屏和不同 DPI 的行为。

**如何验证：** `tests.test_recorder_timeline`、`tests.test_timeline`、`tests.test_motion_replay`、`tests.test_dpi_compat`、`tests.test_hotkey_toggle`。先测代表性录制/回放数据，再判断时序优化是否真的改善精度。

---

### 8. 界面、主题与布局

**改哪里：** [app.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/app.py) 是工作台外壳；[pages/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/ui/qt/pages) 对应工作流、脚本、模块、插件、日志和设置六页；[theme.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/theme.py) 管共享外观；[widgets/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/ui/qt/widgets) 放共享控件；[context.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/context.py) 协调会话与服务。

**怎样改：** 配色优先改主题的语义色，字体与间距沿用共享规则，不在每页复制硬编码样式。业务逻辑放 service，`context.py` 保留协调职责。按 [项目规则](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/AGENTS.md)，涉及布局、控件样式或交互排版时，先给出符合真实窗口比例的蓝图并获得确认，再改 UI；沿用 [设计系统](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/design-system/macro/MASTER.md)。

**如何验证：** `tests.test_qt_theme`、`tests.test_qt_fluent_workbench`、`tests.test_qt_core_lifecycle`，再补受影响页面的后台测试。项目要求后台验证，不启动或操作可见界面；后台测试不等于完成真实截图或交互验收。

---

### 9. 本地插件与内置插件

**改哪里：** [external_plugins.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/external_plugins.py) 发现本地插件，[plugin_config.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/plugin_config.py) 管声明式设置，[workflow_plugins.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/workflow_plugins.py) 定义工作流插件接入；卡片入口见 [plugins.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/pages/plugins.py)。

**怎样改：** 本地单文件插件放 `plugins/<名称>.py`，声明元数据并提供 `main(ctx)`，复用现有播放器。例如：

```python
PLUGIN = {'name': '日志示例', 'description': '只记录一条消息'}


def main(ctx):
    ctx.log('插件运行完成')
```

目录插件用 `plugin.json` 指定类型与入口；具体格式见 [插件文档](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/studio-plugins.md)。该文档含历史演进记录，当前卡片入口应以 [统一入口说明](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/plugin-entry-points.md) 和实际代码为准。内置随应用维护的插件位于 [builtin_plugins/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/builtin_plugins)；用户导入的 `plugins/` 默认被 Git 忽略，不会因为更新源码自动入库。

**如何验证：** `tests.test_external_plugins`、`tests.test_plugin_settings_validation`、`tests.test_qt_external_plugin_guards`。检查运行入口、设置重开、暂停停止，以及与主脚本的执行互斥，不只检查卡片能显示。

---

### 10. 游戏专用服务与导航

**改哪里：** 游戏执行实现集中在 [execution/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/execution)，对应服务在 [services/](https://github.com/SakuraLoveForever/MacroFlowStudio/tree/main/src/macroflow/services)。导航入口为 [ssjj_navigation.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/execution/ssjj_navigation.py)；路线与小地图编辑见 [navigation_minimap.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/navigation_minimap.py)、[navigation_route_editing.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/ui/qt/navigation_route_editing.py)。其他功能按同名服务定位，例如冒险、仓库、家园、赛季与角色装扮。

**怎样改：** 优先改任务参数、已保存路线和插件设置。新增地图或路线需同时检查地图标识、资源版本、站立高度、节点连通性和动作结束条件；“发出操作”“到达目标”“收到结算”是不同结果。不要把开发示例节点号或一份旧路线当成所有账号/地图可用的默认策略。

**如何验证：** `tests.test_all_map_navigation`、`tests.test_navigation_route_editing`、`tests.test_node_script_authoring`，并补相应服务的回归。后台 mock 测试不证明真实游戏结果；需要实机验证时按项目规则检查运行进程与协议响应，明确记录实际覆盖范围。游戏相关功能受支持客户端、登录状态、本地插件和资源限制，通用录制/识别功能不依赖全部专用条件。

---

### 11. 设置、存储、引用与导入导出

**改哪里：** [storage.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/storage.py) 决定目录和读写，[app_preferences.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/app_preferences.py) 定义支持的设置，[plugin_settings.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/plugin_settings.py) 管插件配置。保存与重命名走 [脚本保存服务](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/script_document_save.py)、[工作流保存服务](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/workflow_document_save.py)；引用更新见 [script_references.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/script_references.py)；资源包见 [bundles.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/bundles.py)。

**怎样改：** 普通参数先在设置页修改；改默认值或新增设置时，连通读取、校验、保存与 UI。移动脚本或模块时更新引用，不只改文件名。导入导出要同时收集递归依赖、模板和模块，检查导入后引用是否仍然指向本次资源。

**如何验证：** `tests.test_storage_and_bindings`、`tests.test_storage_atomic_write`、`tests.test_script_document_save`、`tests.test_named_script_references`、`tests.test_bundles`。目录说明见 [项目目录](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/project-layout.md)。

---

### 12. 命令行、日志与诊断

**改哪里：** [cli.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/cli.py) 是命令行入口，`cli_*.py` 按文档、设置、日志与诊断等职责拆分；运行故障记录由 [run_diagnostics.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/core/run_diagnostics.py) 等模块维护，日志服务见 [log_store.py](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/src/macroflow/services/log_store.py)。

```powershell
.\run.bat --help
.\run.bat action list
.\run.bat script validate .\scripts\python\hello.py
.\run.bat workflow run .\workflows\我的工作流.py --headless --trace
.\run.bat diagnose latest
```

**怎样改：** 新命令优先复用 service 与同一个播放器，避免形成另一套执行语义。参数校验错误与执行错误应区分；日志注明真实动作、原因和结果，不把超时或未确认结果写成成功。CLI 工作流支持分开控制工作流全局检测和脚本全局检测，修改时检查桌面端的同一调用路径。

**如何验证：** `tests.test_cli_script`、`tests.test_cli_workflow_parity`、`tests.test_cli_diagnostics`、`tests.test_background_diagnostics`。完整命令与退出码见 [代码执行指南](https://github.com/SakuraLoveForever/MacroFlowStudio/blob/main/docs/code-execution.md)。

---

## 本地数据位置

| 本地位置 | 内容与注意事项 |
| --- | --- |
| `scripts/`、`workflows/` | 用户任务；部分随源码维护的脚本由 `.gitignore` 显式放行 |
| `images/` | 用户识别模板；迁移任务时一并保存 |
| `app_settings.json`、`runner_settings.json` | Studio / Runner 本地设置 |
| `template_regions.json` | 用户模块定义，包括识别条件、区域与处理动作；迁移任务时一并备份 |
| `module_settings.json` | 模块管理偏好，例如识图目录与默认重启行；不是模块定义文件 |
| `plugin_settings.json` | 插件配置；按实际文件和服务处理 |
| `plugins/` | 用户导入插件，默认不提交 |
| `logs/`、`backups/` | 应用日志与备份，不是应用源码 |
| `.deps/`、`.tmp/`、`build/`、`dist/` | 依赖、开发临时材料和构建产物 |

> [!WARNING]
> 私有仓库同样不应盲目执行 `git add -A`：本机日志、用户数据、凭据与其他任务的未提交修改需要单独审阅。Webhook、签名密钥等必须保留在本地，不得写入文档或示例。

## 标准修改流程

1. 检查 `git status`，明确本次范围，保留其他任务未提交改动。
2. 定位所属层、现有 API 与对应测试，优先复用既有能力。
3. 修改后运行相关后台测试（`python tools/dev_check.py related ...`）；跨模块改动补调用链回归。
4. 检查脚本保存往返、暂停/停止清理、错误提示与数据引用完整性。
5. 审查 diff，只提交本次已验证文件；推送仅按明确指令执行。
