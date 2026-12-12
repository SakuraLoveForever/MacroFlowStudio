# 全范围阶段 2D：模块名称解析等价精简（2026-12-03）

## 范围与结果

仅修改纯数据模块 `src/macroflow/core/modules.py`，新增性质测试、专用比较工具与证据。没有改动已有 dirty 的 `workflow_code.py`、模块数据或 UI。

实际工作负载的五个 fresh 进程中，当前实现每一对都快于旧 owner：38 次名称查找整批的每操作墙钟中位数 **2.348230 → 0.866365 ms，2.71044 倍**；完整 47 行静态预览 **6.036065 → 3.257570 ms，1.85293 倍**。倍数为两组中位数之比，非单个调用的保证；不是 GUI、游戏或整个产品的加速倍数。

该应用文件 **159 → 157 物理行，131 → 131 非空非整行注释行**。移除分组 helper 后，新的扫描逻辑增加了等量非空代码；物理行仅少了 2 行分隔空行，**不计为实质代码减半进展**。没有删功能、删测试或移动代码；距离全应用减半目标仍很远。

## 先测量，再修改

现有 `template_regions.json` 为 147,067 bytes，正常加载出 242 个模块、124 个动作模块。现有 `workflows/20261116_001542.py` 有 47 行，其中 38 个模块名称选择器；这些选择器的名称查找全部成功。

探索 profile 对同一实际静态预览调用 20 次，名称解析累计 0.201 / 0.330 秒，约 61%；构建 `_actions_by_name` 名称分组占 0.120 秒。探索时另测过合成规模，但不用于当前收益结论。首次完整输出相等断言因正常的新 UUID 不同而失败；诊断确认只有 step_id 在变化，随后对每次调用注入相同但内部唯一的 ID 序列，完整输出再比较，不删除任何业务字段。

原实现每次查找都构建整个模块名称分组，再格式化所有动作模块的分类名称。新实现直接扫描现有快照，收集直接名称匹配和分类名称匹配；对于非空且不以 `）` 结尾的选择器，分类名称按现有格式不可能匹配，因此跳过无关格式化。名称导出仅计数同名动作，不再构建整个名称分组。没有跨调用缓存；调用方编辑快照后立即可见。

## 等价域与不变量

公开契约是字符串选择器和正常模块字典；生成检查额外覆盖缺字段、falsey 名称/分类、未知分类、recognition/非 action 项。没有添加面向假设输入的兼容层。

- **名称与分类**：保留大小写敏感的直接匹配、默认 switch 分类、分类限定名称、准确错误文本及导出后的反查。
- **顺序**：直接匹配保留原字典遍历顺序。旧实现的分类候选按名称分组，而新扫描按模块顺序；这两个内部顺序可能不同，但可观察结果一致。分类匹配存在且总候选超过一个时，原分支只返回固定重名错误，不展示候选顺序；只有一个候选时结果就是同一个 key；没有分类匹配时，建议列表只来自直接匹配，顺序完全保留。空选择器与未知分类也走同样计数/固定错误规则。
- **纯读取与新鲜度**：函数不修改输入，不保留快照外状态。同名添加、改名、分类更改后，每次重新扫描当前字典。
- 上述是正常字典域的源码分支论证，配合有限生成检查；没有声称机器证明所有 Python 自定义对象或所有模块行为。

实际名称选择能力由提交 `c6d853e3` 引入；检查了该提交和 `bb431d55` 的 split-module 修复 diff。本阶段性质对应 c6d853e3 的名称/歧义契约及本轮性能回归，**不把功能提交冒充另一个历史 bug 修复**。本轮没有声称新增覆盖剩余 584 条修复候选。

复用原生 dict 顺序与字符串能力，无新增依赖；官方依据：[Python 3.13 字典顺序保证](https://docs.python.org/3.13/library/stdtypes.html#mapping-types-dict)。没有采用跨操作索引缓存，以免保存后的名称变更失效。

## 可重复比较

```powershell
C:/Python313/python.exe tools/benchmark_module_lookup.py --before-rev 5f594722 --output .tmp/all-scope/module-name-profile/paired.json
```

工具从 Git 读取该 revision 的真实 owner 源码，只在独立模块对象里编译，不改工作树。比较时使用当前相同调用方与输入，不声称还原历史整个应用。每个 fresh 子进程交替 before/current 次序，两个实际工作负载各热身一次，然后各重复 20 次；五个进程共 400 个计时操作。每次完整结果相等检查包含在计时批次内。

两个版本的 38 项查找结果、完整 47 行预览和全部警告必须相等，且各进程之间相等后才汇总。预览仅将新 ID 工厂注入确定性且唯一序列，library 显式为空快照；原有缺失/不可用模块及脚本警告照常保留。工具未执行任何 Python source builder、插件或命令 handler。

采样前协调停止其他 agent 的测试；完成后明确解除独占。五对原始计时、CPU、RSS、全部输出、56 项已加载源码/输入 SHA-256 和旧 owner SHA 保存在 [原始证据](all-scope-module-lookup-20261203.json)。证据 SHA-256：`19bc5547b14dcbc6da1bf92a9fefe38a5314c365089aae4e6df477657a1313cd`。

| 每操作毫秒 | before 墙钟 | current 墙钟 | before CPU | current CPU |
|---|---:|---:|---:|---:|
| 当前 38 名称批次 | 2.348230 | 0.866365 | 2.343750 | 0.781250 |
| 当前 47 行完整预览 | 6.036065 | 3.257570 | 5.468750 | 3.125000 |

CPU 为各批进程 CPU 时间除以操作数后的五次中位数，受 Windows 时间粒度影响。RSS 只是操作前后读数；peak_wset 是该 fresh 进程累计峰值，不能归因于单个工作负载或算法。没有证实内存下降，也不以这些读数宣称内存优化。

## 回归与缺陷敏感性

`tests/test_module_name_properties.py` 保留独立的名称分组模型，核对 key、错误类型/全文、导出选择器和输入未修改。100 个生成快照覆盖歧义、分类、空名称、缺字段；另有 100 个裸名称格式化合同、60 个可变快照新鲜度例子、交错分组/字面分类名冲突固定例子。

RED：在旧真实实现上，四项新测试运行后只有格式化开销合同失败，`name='0', category=None` 时记录了 31 次不必要的分类格式化；其他三项功能等价合同通过。日志 `.tmp/test-logs/all-scope-module-name-red.log`。新实现四项 GREEN 通过；随后增加 benchmark 差异保护检查，注入返回错误 key 的旧实现，必须在报告速度前抛出完整输出不同断言，并恢复运行时补丁。

最终后台命令：

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_module_name_properties tests.test_workflow_source_authoring tests.test_module_binding_schema tests.test_module_objects tests.test_named_script_references --timeout 180
```

返工前结果 **233 tests，OK（skipped=2）**；imports/tests/compile 均退出 0，报告 `.tmp/test-logs/dev-check-related-1796289113198209100.json`。返工后的最终结果 **234 tests，OK（skipped=2）**；imports/tests/compile 均退出 0，阶段耗时 0.583 / 13.887 / 0.509 秒。报告 `.tmp/test-logs/dev-check-related-1796289591218283700.json`。owner、测试和 benchmark 额外 `py_compile`、仅本阶段文件的 `git diff --check` 均退出 0。

## 第一轮独立验收 FAIL 与返工

第一轮独立验收指出 benchmark 模块在普通 import 时改写全局 sys.path 优先级（P2）。这确实影响开发依赖隔离；仅凭当时相关测试通过不足以接受。协调者转交的独立 related 结果还包含既有 docstring 超时案例的一次失败：子进程在 1 秒内没有进入目标 case；该问题分派到独立阶段 2F，本阶段未修改 `tests/test_dev_validation.py`，也不将这次失败从记录中删除。

返工将路径 bootstrap 限制在 `__name__ == '__main__'`，普通 import 不再调整 sys.path。新增真实 fresh 子进程 import 回归，保证不是 cached module 掩盖问题：旧版本退出 1，明确观察到 src/.deps 被重新插到前面；日志 `.tmp/test-logs/all-scope-module-name-import-red.log`。修复后六项模块性质/benchmark 检查全部通过，日志 `.tmp/test-logs/all-scope-module-name-import-green.log`。复用 [Python 官方 __main__ 分离方式](https://docs.python.org/3.13/library/__main__.html)，没有新增依赖。

工具源码哈希改变后，重新协调独占并执行全部五对 fresh 比较，未沿用旧数字。本文首部和原始证据 JSON 现为返工后样本；原第一轮有效测量（查找 2.97419 倍、预览 1.69767 倍）及原 SHA `cdbc471bd79800e24cb8ad6b1576f357dfa7253dbe63ae9dbd9240d770ef9526` 保留于 `.tmp/all-scope/module-name-profile/paired-round1.json`，首次 FAIL 原因保持如上。返工采样日志 `.tmp/test-logs/all-scope-module-name-paired-round2.log`。当前候选须 fresh reviewer 再验收。

没有重跑全量套件，没有运行可见 UI、真实输入、游戏、协议或构建打包。整体全量红项、100 倍、减半及其余历史性质/不变量保持未完成；本阶段候选待 fresh reviewer 独立验收，未自行提交。
