# 全范围阶段 4K：动作复制只克隆一次（2026-12-03）

补记：阶段 4M 仅精简本文的持久证据，详见第 6 节；没有重测或修改性能实现。

## 1. 性能：先 profile，再减少重复工作

`ScriptSession.duplicate_indices` 原先先调用 `clone_actions_with_new_ids(originals)`，再传给内部同样会克隆的 `add_actions`。两次都是完整 deepcopy、ID 规范化和顶层 ID/跳转重映射；后一条路径已经负责校验、检查点和插入。`e8b28e20` 曾移除 clone helper 内部的双 deepcopy，本轮发现和移除的是**调用方层面的两次克隆**，不是重新计算旧收益。

探索 profile：1,000 步录制的两次克隆累计约 0.030 / 0.041 秒，5,000 步约 0.152 / 0.204 秒，约占 73–75%。探索包含调用计数仪器，不作为最终速度比。原始材料在 `.tmp/all-scope/model-identities/duplicate-baseline.json` 及同目录 profile 文本。第一次尝试把绝对路径传给公开 route 参数，被真实校验拒绝；改用规定的 route basename 后继续，失败日志 `.tmp/test-logs/all-scope-model-identities-profile-invalid-route.log` 保留。

### 最终同负载配对

| 工作负载 | before ms | current ms | 中位数比 |
|---|---:|---:|---:|
| 当前玛雅5节点数据派生的四动作计划 | 0.1192 | 0.0798 | 1.49373× |
| 合成 4 行、共 1,000 个录制步骤 | 6.5971 | 4.3093 | 1.53090× |
| 合成 10 行、共 5,000 个录制步骤 | 31.9961 | 21.0272 | 1.52165× |

当前保留的 scripts 没有非空 actions JSON 用户文档；第一项通过公开 `script_code.sequence` 从保留的 `玛雅5.json` 节点生成并校验合法动作，**不是当前用户实际复制操作的采样**。后两项明确是合成录制负载。小计划绝对收益只有约 0.0394 ms，不把它夸成可见交互改善，更不是整个产品 100 倍。

```powershell
C:/Python313/python.exe tools/benchmark_duplicate_actions.py --before-rev c5297184 --output .tmp/all-scope/model-identities/duplicate-paired.json
```

五个 fresh 子进程交替 before/current 顺序，每模式、每负载先热身一次，然后运行五次，共 150 个正式计时操作。时间覆盖真实 duplicate_indices、内部校验、checkpoint 和插入；构造输入、结果校验、undo/redo 和所有权检查在计时区外。 正式计时也将 models.new_action_id 注入为确定性 lambda；因此数字是使用确定性 ID 工厂的真实复制/校验/历史逻辑受控耗时，**不是未修改生产 uuid4 工厂的墙钟测量**。仅热身对 clone helper 计数：每对旧实现为两次、新实现为一次；正式计时没有 clone spy。只从 Git 取出旧 owner 的真实方法代码，在模块对象中使用当前不变依赖；不改工作树，不声称还原历史整应用。

采样经协调独占，其他 agent 暂停测试，完成后解除。150 个原始 wall/CPU/RSS 样本、每模式原始快照 SHA、53 项实际已加载源码/输入 SHA、old owner SHA、三个完整输出摘要/维度及精确输入配方保留于 [紧凑持久证据](all-scope-duplicate-actions-20261203.json)，当前导出 SHA-256 为 `209dcf30bbf1b219a82a3252a3c8331e898ba32cba66f4a34e2efe5b687c07e4`。完整规范化输出仍保留于 [本机完整原件](../../.tmp/all-scope/model-identities/duplicate-evidence-full.json) 和第 6 节的不可变 Git 对象。该 manifest 不是全仓源码指纹。

Windows CPU 时钟粒度使小计划及 1,000 步单次样本的 CPU 中位数为 0，**不是零 CPU 消耗**；5,000 步的进程 CPU 中位数为 31.250 / 15.625 ms。RSS 是操作前后读数，peak_wset 是进程累计峰值，未据此声称内存下降。所有原样本保留，没有去掉较慢样本。

## 2. 代码：只减少一个实际重复调用

应用仅修改 `src/macroflow/services/session.py::ScriptSession.duplicate_indices`：删除第一次 clone，把 originals 直接交给 `add_actions`，返回索引用 originals 长度计算。该文件 **738→737 物理行、641→640 非空非整行注释行**；本阶段应用净减 **1 个有效行**。没有改 from_dict、前台进程规范化、add_action 的 UUID 逻辑或任何 UI/用户数据。

仍复用标准库 [deepcopy 的递归隔离](https://docs.python.org/3.13/library/copy.html)，没有增加依赖、兼容层或跨操作缓存。新路径仍执行 add_actions 的那一次 clone、真实模块引用校验、一个历史检查点、ID 检查和插入，不省略功能。

## 3. 身份与历史性质

新 `tests/test_action_identity_properties.py` 八项检查：

- 100 个生成文档/选择：重复、乱序、越界及整数文本索引，空选择不改历史；有效选择只 clone 一次。完整 payload、五个跳转字段、原行对象、外部/哨兵引用、输入不变、单检查点、undo/redo 精确快照及实时模型/历史栈可变对象隔离均检查。
- 60 个生成 clone 合同覆盖全部五种 JUMP_TARGET_KEYS、内部目标/自环和元数据。
- 60 个生成折叠录制结构核对 sibling 范围唯一 ID 与二次规范化幂等性。跨外层行复用同一内层 ID 不被误判为全局冲突。
- 4 种无效索引（max_examples=30 为上限），以及真实缺失模块绑定的固定案例，均确认失败前不创建历史、不修改原模型；没有将错误转成成功。
- 固定例子确认内层录制字典深度脱离，但已有内层 ID 保留。
- fresh 子进程导入 benchmark，不改变 sys.path；数据/外部引用被破坏的 benchmark 输入必须在报速度前拒绝。特别保留元数据中的字面量 `new-0`，不把 ID 双射变成全局字符串替换。

RED：旧真实 caller 上先运行前六项，**6 tests，1 FAIL**；最小有效选择 `[0]` 的 clone 次数为 2 而非 1，日志 `.tmp/test-logs/all-scope-duplicate-actions-red.log`。最小 caller 修改后六项 GREEN，再新增两个 benchmark 检查并联合验证。

实际历史敏感性：

| 来源 | 真实旧函数重放结果 |
|---|---|
| `a09ddb97^` 的 clone helper | `equal_jump_action_id` 仍指向 old-target 而不是克隆目标；**1 FAIL**，`.tmp/test-logs/all-scope-duplicate-actions-history-ocr.log` |
| `dfd93d33^` 的 ensure_action_ids | 内层 `children=[['']]` 仍是空 ID，或重复内层 ID 未修正；Hypothesis 汇总两个断言反例为异常组，**1 ERROR**，不是导入错误；`.tmp/test-logs/all-scope-duplicate-actions-history-recorded.log` |

探针 `.tmp/all-scope/model-identities/history_probe.py` 从实际 Git revision 仅提取对应函数，在独立测试进程内存替换，不修改产品文件。a09ddb97 是已确认 OCR 分支复制缺陷修复；dfd93d33 是折叠录制身份支持的引入契约，不另计为一个已修历史 bug。`b9a25ab4` 的历史所有权转移行为由生成操作与已有 `tests/test_history_snapshot_performance.py` 联合保护；未声称新测试重放了该整个性能变更。

## 4. 等价前提、条件论证和反例

ID 工厂的前提明确为：每次新 ID 相互不同，且不等于输入中的既有身份/目标字符串和保留哨兵。测试使用 disjoint 的 old-/new- 命名空间；不把随机 UUID 的低碰撞概率冒充绝对数学保证。数据为正常 JSON 模型，不涉及自定义 __deepcopy__/__int__ 副作用。

在此前提下，旧路径是 C(C(rows))，新路径是 C(rows)。C 深复制选中行、为顶层身份建立一一映射，只改所属内部跳转，外部目标保留。两次映射的复合与一次映射只在新顶层 ID 字符串上不同，数据与目标归属不变；内层已有 ID 两条路径都保留。选择排序/去重、插入位置及 add_actions 后续逻辑完全未改。

旧实现消费 2N 个顶层新 ID，新实现消费 N 个，因此**不声称两版本生成的原始 ID 字符串相等**。benchmark 先逐字段构造预期并验证完整复制结果，再只对新顶层 ID 和确属选中源行的内部跳转做双射规范化。原行、外部/哨兵引用、任意元数据以及内层 ID 原样保留；每一模式自身 undo/redo 的原始快照必须严格相等。命题限于上述模型与工厂前提，非全库机器证明。

实际运行并保留的反例（`.tmp/all-scope/model-identities/counterexamples.json`）：

1. **“from_dict 总是深度隔离”不成立。** MacroScript.from_dict 共享嵌套动作字典；Workflow.from_dict 的 step 字典是新对象、内部 action 仍共享。to_dict 的 asdict 快照才深度脱离。这符合 `_DocumentHistory` 明确的所有权转移设计，本轮没有加冗余 deepcopy。
2. **“克隆后树中所有 ID 全局刷新”不成立。** 顶层 outer 变成 fresh-outer，已存在的 recorded step ID 仍是 inner；两者字典深度脱离。正确契约是 sibling 身份范围和顶层克隆映射。
3. **“前台进程名称规范化无条件幂等”不成立。** `['" app.exe "']` 第一次变为 `[' app.exe ']`，第二次变为 `['app.exe']`。引号内的空格是否属于合法 Windows basename 需要约定；本轮只记录反例，没有擅自 strip 或修复，也没有新增测试强制锁死这一待决行为。

## 5. 最终后台验证与剩余

```powershell
C:/Python313/python.exe tools/dev_check.py related tests.test_action_identity_properties tests.test_qt_services.SessionTests tests.test_history_snapshot_performance tests.test_storage_and_bindings.StorageTests.test_action_ids_survive_reorder_and_legacy_jump_is_migrated tests.test_storage_and_bindings.StorageTests.test_cloned_actions_get_new_ids_and_internal_jump_is_remapped tests.test_storage_and_bindings.StorageTests.test_cloned_unconditional_jump_is_remapped tests.test_player.PlayerTests.test_clone_actions_remaps_ocr_compare_jump_targets tests.test_script_editing.ScriptEditingTests.test_recorded_input_steps_get_action_ids --timeout 180
```

**55 tests，OK，0 skip**；imports/tests/compile 全部退出 0，阶段耗时 **0.249 / 6.481 / 0.111 秒**。报告 `.tmp/test-logs/dev-check-related-1796293358990480700.json`。应用 owner、新测试、benchmark 额外 py_compile 和限定 git diff --check 均退出 0。未重新运行全量、真实 UI/输入/游戏/协议，也未构建、打包或推送。

## 6. 阶段 4M：只精简持久证据，不重测、不改程序

完整测量原件从 **2,502,515 bytes / 86,872 行** 导出为 **143,977 bytes / 2,553 行**，体积约减少 **94.25%**。这里只删除重复合成数据的文档转储，不是应用源码减半，也不是新的性能收益。

完整原件逐字节归档至 `.tmp/all-scope/model-identities/duplicate-evidence-full.json`，工作树 CRLF 字节 SHA 保持 `c8a23879a810497e795023c63902607e2664632cbbc9a3f26cb4169116965bb4`。不可变本地 Git 版本指针：`08afcbf2:docs/performance/all-scope-duplicate-actions-20261203.json`，可直接读取：

```powershell
git show 08afcbf2:docs/performance/all-scope-duplicate-actions-20261203.json
```

Git 的 text 规则将该对象保存为 LF；Git blob SHA 为 `61392fc7978ca53a00aee276890cfa9fcadac6f291243db5c726aeebf4fa9eda`，与原 CRLF 文件的字节 SHA 不同。已明确断言 `git_blob == raw_archive.replace(b'\r\n', b'\n')`，没有改写原件去强行匹配。工具工作树原始 SHA 与旧 Git LF blob SHA 也分别保存在 export_provenance 中。没有推送该提交，因此这里提供真实本地 Git 对象及读取命令，不伪造远程永久链接。

### 保留内容与导出配方

1. 原 JSON 除 `complete_canonical_outputs` 外的所有字段原样保留，包括全部五个 pair、150 个测量对象、summary、53 项 manifest、raw snapshot digest、clone 次数、环境与限制。逐字段断言相等，没有删慢样本或去重改写测量数据。
2. 三个完整输出分别使用**原工具同一算法** `sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode())` 计算 digest，连同行数/录制步骤数存入 complete_output_verification；每项均与现有 50 个样本的 canonical_output_sha256 一致。
3. 玛雅5路线原文件是 ignored 的本地数据，不能只剩不可逆 SHA。workload_inputs 保留原完整输出前四行所对应的精确原生输入脚本，包括原始字段、ID、坐标和 settings；其 digest 与该案例所有 raw_before_sha256 相同。
4. 两个合成案例只保存 4×250、10×500 参数、script_fields 和 `08afcbf2:tools/benchmark_duplicate_actions.py::workloads.recording` 的准确版本/源码哈希。按该纯生成器重建输入后，与原件中前半部分 action 列表完全相等，且与全部对应 raw_before_sha256 一致。不需要再存 6,000 个重复步骤的完整输入/克隆展开。

以下短 Python 检查可复核导出的核心保留关系（仅解析文档，不运行应用）：

```python
import hashlib, json
from pathlib import Path
full = json.loads(Path('.tmp/all-scope/model-identities/duplicate-evidence-full.json').read_text(encoding='utf-8'))
small = json.loads(Path('docs/performance/all-scope-duplicate-actions-20261203.json').read_text(encoding='utf-8'))
digest = lambda value: hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True).encode()).hexdigest()
for key, value in full.items():
    if key != 'complete_canonical_outputs':
        assert small[key] == value
for case, output in full['complete_canonical_outputs'].items():
    expected = digest(output)
    assert small['complete_output_verification'][case]['canonical_output_sha256'] == expected
    for pair in small['pairs']:
        for mode in ('before', 'current'):
            assert all(s['canonical_output_sha256'] == expected for s in pair['measurements'][case][mode]['samples'])
```

benchmark 工具、测试和产品文件没有修改。工具仍在内存中逐字段验证完整复制输出、raw undo/redo、所有权以及 pair 内/跨进程完整对象相等；随后原样写出完整 raw JSON 到 `.tmp`。本次只是该历史原件的有来源导出，不把原来的完整对象相等检查替换为仅比较哈希，不新增兼容读层或 fallback。现有 `--pair 0` 路径也仍可输出完整三个案例到本机临时文件。

### 可重现边界与验证

原测量加载过四个任务前已有 dirty 源文件：`execution/motion_geometry.py`、`execution/ssjj_aim.py`、`execution/ssjj_navigation.py`、`services/actions.py`。保留其测量时 SHA，不将 HEAD 当成完整被测工作树；旧完整输出也没有解决这些源码字节的可恢复性。现在的精确输入与生成配方足以核对历史输入，不承诺只凭 fresh checkout 就能恢复整套历史运行环境。未来重跑原工具仍应匹配原输入和源版本，不能悄悄用变化后的本地路线冒充原负载。

本轮执行了 JSON 解析、原件/旧 Git 换行关系断言、全部字段/150 样本保持断言、三项完整输出 digest 核对、精确原生输入与两个合成配方重建核对，以及限定 git diff --check。首个导出尝试因未区分 Git LF 与工作树 CRLF 字节而断言失败，未写文档；确认真实换行关系后修正为分别保留两种 SHA。没有运行应用测试、构建或重新计时。

本次纯文档导出候选待 fresh reviewer；全产品 100 倍、源码减半、其余历史性质和全局不变量仍未完成。
