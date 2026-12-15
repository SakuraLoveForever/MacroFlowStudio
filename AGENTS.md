# AGENTS.md

## Engineering principles

- Do not preserve backward compatibility. Remove obsolete paths instead of adding compatibility layers, fallbacks, or migrations.
- Choose the simplest implementation that fully meets the current requirements. Avoid speculative abstractions, configuration, and indirection.
- Grow the system in layers. Start from the smallest version that works end to end, and add each new capability on top of a product that already works. Never trade a working product for unfinished complexity.
- Keep components modular and concerns clearly separated.
- Prefer established, well-maintained libraries when they reduce overall complexity or improve reliability. Do not reimplement common functionality without a clear reason.
- Lean on the dependencies already in the project before writing your own implementation or adding packages. Do not assume a library lacks a capability without checking its documentation and types.
- Make architectural decisions for the long term. Do not accept a stopgap that only works for now and is meant to be replaced later.

## UI 设计预览规则

- 修改或新增任何 UI 布局、控件样式、交互排版前，必须先制作可审核的蓝图预览图，并在获得用户确认后再修改 UI 代码。
- 蓝图必须体现实际窗口比例、间距、控件状态和文字内容。

## 开源复用规则

- 每次新增功能前先检索 GitHub 上高相关、高 Star 的开源项目，结合近期维护、许可证、技术栈和部署/集成成本筛选；优先直接集成成熟项目或复用已有依赖，确认不适合后再自行实现，并简要说明取舍。

## 游戏通信接口归档与复用规则

- 涉及游戏大厅、服务器通信或免点击自动化的后续会话，开始排查或实现前必须先阅读 `docs/game-communication/README.md`，按其中的函数名核对当前源码，优先复用已有入口，避免重复逆向。
- 每发现、实现或确认一个逆向通信接口或相关业务函数，立即登记到上述同一文件；包括原生大厅调用、IPC、协议请求、回包处理、Unity 启动/返厅和奖励领取。不得只留在聊天、临时脚本或任务日志中；尚未证实的候选也要登记并标为“待验证”。
- 每条记录至少包含用途、源码路径与类/函数名、调用入口及最小脱敏示例、参数/回包结构和完成判据、账号/频道/版本等调用前提、是否依赖注入/识图/模拟输入，以及验证日期、状态、证据路径和未解决问题。
- 严格区分“仅静态发现”“后台测试通过”“实机验证”“待验证”“已停用”；开局、正式参战、自然结算、任务计数、领奖和返厅分别标注，不能用单阶段成功代替整链验证。接口改名、迁移、停用或调用条件变化时，同步修订原条目，保持索引与当前实现一致。
- 只记录脱敏结构和必要示例，不写入密码、Cookie、访问令牌、签名 URL 或完整原生登录命令行。

## 执行授权规则

- 用户提交任务即授权在任务范围内自主选择方案、修改文件并完成必要验证，无需逐项审批；仅在明显超出范围、存在不可逆的重大外部影响、缺少用户必须作出的关键决定或无法安全推断意图时暂停询问。

## Git 提交与交付规则

- 每次完成修改并通过所需验证后，提交当前任务的改动；只有用户明确要求推送时才 push 到远程仓库。
- 每次提交附带 summary，说明本次修改内容及验证结果；交付回复包含提交标识和简短修改摘要，用户要求推送时另行报告推送结果。
- 不将与当前任务无关的已有未提交改动混入提交；用户要求推送但推送失败时，保留本地提交并报告具体原因，不强制推送。

## 构建与打包规则

- **默认使用 BAT 启动源码**：日常开发、修改和交付使用项目根目录的 `run.bat`，重启后即可使用最新源码。
- **仅按明确要求构建或打包**：需要新建或更新 EXE 时运行 `build.ps1`；需要 ZIP 时运行 `pack.ps1`，可使用现有 `dist` 输入，无需先重新构建。仅对本次新构建的 EXE 运行全量测试与 `verify_build.py` 静态校验；不得将已有 EXE 或 ZIP 当作最新源码产物交付。
- **源码修改仍须后台验证**：按[开发指南](docs/development.md#后台验证--background-verification)运行相关单元测试和编译检查，必要时运行全量测试；不以构建代替源码验证，也不启动软件界面进行验证。

## 协作测试授权

- 用户已授权 Codex 在本项目当前及后续任务中，使用本机 DeepSeek Harness 协助测试和代码复查，无需逐次请求授权。
- 默认以只读方式委托测试和报告问题，不授权其修改代码；不启动或操作可见界面。

## 开发文件存放规则

- 后台测试日志统一写入 `.tmp/test-logs/`，诊断脚本、快照和中间结果放入 `.tmp/<任务名>/`；写入前创建目录。不得在根目录新增 `.tmp-*.log`、`full.log`、`tmp/` 等开发临时文件或目录。
- 历史临时文件归档到 `.tmp/archive/<整理批次>/`，保留原文件及路径、大小、SHA-256 清单；移动后校验内容，不覆盖同名文件。
- 长期维护的工具放 `tools/`，项目说明放 `docs/`。根目录保留启动、构建入口、依赖清单、项目说明及应用所需本地数据；应用自身的崩溃日志和第三方日志遵循现有运行路径。

## 操作记录与结果核对

- 每项任务在 `.tmp/<任务名>/` 建立持久操作台账，记录时间、源码版本、排查依据、判断与不确定项、执行操作、改动文件、验证命令、退出码及证据路径。开始、关键进展、失败、取消和最终结果均须记录，不只在聊天中报告。
- 启动或退出游戏、清理进程、修改登录方式及改变既有功能行为前，先向用户说明具体动作、影响和验收标准并取得确认；普通只读排查、后台测试和已讨论范围内的小步实现自主推进，发现新情况或需扩大范围时先讨论。
- 软件关键执行链与实际验证需保留开始、完成、失败、取消、跳过及未确认状态，并能关联同一任务与步骤。直登分别核对进程启动、账号区服和大厅就绪；退出分别核对窗口关闭与相关进程最终状态，不以窗口消失或进程创建代替完整成功。
- 保留失败和返工证据，区分已完成、已验证和未验证。追补记录必须注明为事后整理及其证据来源，不伪造当时记录或时间；旧功能回归优先追溯最后可用版本及改动来源。
- 日志禁止记录密码、Cookie、访问令牌、签名URL或完整原生登录命令行；不采集无关输入或屏幕内容。错误信息须脱敏，但应保留异常类型、错误码、阶段和代码位置供核对。
- 复用现有日志体系，详细过程写文件、界面展示摘要；不因逐次轮询或重复状态刷屏阻塞输入、日志滚动和界面交互。
