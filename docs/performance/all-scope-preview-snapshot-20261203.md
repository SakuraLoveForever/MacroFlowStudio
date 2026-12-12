# 脚本预览：惰性模块名称快照候选（2026-12-03）

## 范围与唯一性能结论

**受 guard 的完整 synthetic 128-action 预览，本轮五对中位数 257.6814 → 42.3309 ms，6.0873×；实际模块仓库读取 43 → 1。** 这是受支持的非空完整 CLI 操作，不是 mock 空库；也不是当前真实空脚本库、旧 258 项库、GUI 或全产品的收益。原始不利值和顺序偏差全部保留，不校正主比值，不宣称所有路径无性能回归。

[完整紧凑 JSON](all-scope-preview-snapshot-20261203.json) SHA-256：**`04c3de7a8578050219c76ad0257542c44eff859d7ef3af7fadba448af37fb15d`**。保留主 A/B **170** 个原始非 profile 对象、单独 **34** 个 profile case、独立预定义 A/A **170** 个控制对象、108-artifact SHA、完整逐方法 RED/GREEN 状态和来源。稳定的完整 status/stdout/stderr 只引用[既有基线 JSON](all-scope-document-cli-20261203.json)的已固定值，不再复制 22 份相同输出；原批次完整输出仍在 scratch 按 SHA 留存。

仅改产品 `services/library.py::execution_preview`，新增 `tests/test_library_preview_snapshot.py` 和本报告/JSON。用户原 dirty CLI、actions、storage 及既有基线两文件未改；未改 UI、通用 live trace、模块读取/归一化 owner 或外部 mapping 的现有语义。**候选待 fresh reviewer，不由实现者给独立验收 verdict。**

## 最小实现与真实异常边界

复用已导入的标准库 `functools.cache`：一次 script preview 创建一个无参局部 loader 和 truthy 的 get-only 对象，传入原 `action_summary`。首个非空 key 的真实读取发生在 `module_display_name.get()` 内，仍处于原 action_summary 的 try 中。现有消费只有 truthiness、None identity 和 get(key)，未建立 Mapping/Protocol、额外配置、跨调用缓存或第二次 fallback 读。

- **成功字典一次**：名称取自同一首次成功快照；missing key 不触发第二条 live 路径。空/纯 delay/逻辑 Python metadata/无 key 不读取仓库。
- **异常不缓存**：实际 legacy region Infinity 导致 OverflowError 时，原 owner 仍把该行显示为“配置有误”；下一条需名称行正常重试一次。没有把读取移到逐行异常边界外，也不复制 error-render 代码。若下一行恢复成功，从这次成功起共享快照。
- **下一 preview 新读**：改名、删除、原子替换、仓库删除及路径切换都会在下一调用可见；同次首次读取后的变更不把后续名称拼成两个版本。
- **外部参数不变**：script 分支继续忽略 None、`{}`、非空/禁止消费的 caller mapping；workflow 分支仍使用原 mapping。没有顺便改变 Qt Runner 的参数含义。
- **警告是显式批次变化**：损坏 JSON/UTF-8/non-dict 或 read-error 的原 loader 报警后成功返回内置项字典，一次 preview 只报一次，下次再读再报。旧的逐行重复 warnings 与新批次 stderr 不承诺字节相等。真正抛出的异常仍不缓存，失败行各自读取/错误；稳定合法仓库的完整输出才用于 A/B 全等检查。

本机 CPython `Lib/functools.py` 源码与 stdlib-only 机制检查确认：成功返回后才写 cache，异常不保存，成功空 dict 也会缓存。没有新增依赖、替换 JSON/归一化或安装包。单 key loader 的旧优化只减少归一化、仍每次读盘；本次不改它或通用注册查找的新鲜度。

## TDD、相关验证与保留失败

测试使用真实 JSON 文件、242 项完整模块 fixture 和真实 loader/归一化/显示；计数只包裹实际 owner，不返回空仓库制造收益。覆盖完整 128 actions/43 refs、外部参数继续忽略、0-load、非引用 template、真实 Infinity/恢复、批内改名删除、调用间刷新/path switch、warnings、disabled/recognition/legacy/missing/fallback/jump、原 trace fresh 和 workflow 参数。

| 检查 | 观察结果 |
|---|---|
| 原产品初始 RED | 15 methods，15 FAIL records；其中一条是测试 jump 文本期望漏空格 |
| 最小产品后 green1 | 15 methods，1 FAIL，仍是上述测试 literal；保留原日志 |
| 修正 literal 后，真实冻结 before 重放同一测试 | **8 失败 methods / 14 FAIL records，7 methods 已 ok**；不能用 testsRun 减 subtest failure 数推算通过方法 |
| corrected GREEN | 15/15 methods OK |
| 相关后台回归 | **78/78 OK，无 skip** |
| imports | 3 kept / 0 broken，exit0 |
| 定向 py_compile | 产品/新测试编译到 owned scratch，exit0 |
| 正反顺序非计时 A/B 验证 | 各 34 完整命令，exit0；全输出相等，真实 reads43→1 |
| 非计时 A/A 验证 | 34 完整命令，exit0；两侧 reads43/43 |

before 原已满足的 7 methods 逐项保留：Infinity 逐行/CLI status0、disabled/legacy/missing 等名称合同、每调用新鲜替换/删除/path switch、空/no-key 0-load、Python metadata 不执行、通用 trace fresh、workflow mapping。它们是保留合同，不计新增修复。14 FAIL 是 subtest 记录，不是 14 个 bug。

原命令（项目根，PYTHONPATH 为 `.tmp/dev-deps;.deps;src;.`；before replay 额外 prepend 本任务 scratch）：

```powershell
C:/Python313/python.exe tests/run_headless.py tests.test_library_preview_snapshot
C:/Python313/python.exe tests/run_headless.py before_preview_tests
C:/Python313/python.exe tests/run_headless.py tests.test_library_preview_snapshot tests.test_cli_documents tests.test_module_lookup_performance tests.test_module_library_performance tests.test_library_category_index tests.test_process_library tests.test_readonly_cli_imports
C:/Python313/python.exe -c "from importlinter.cli import lint_imports_command; lint_imports_command()" .importlinter --cache-dir .tmp/import-linter-cache
C:/Python313/python.exe -c "import py_compile; py_compile.compile('src/macroflow/services/library.py',cfile='.tmp/all-scope/preview-snapshot/library.pyc',doraise=True); py_compile.compile('tests/test_library_preview_snapshot.py',cfile='.tmp/all-scope/preview-snapshot/test_library_preview_snapshot.pyc',doraise=True)"
```

编译用 `py_compile.compile(..., cfile='.tmp/all-scope/preview-snapshot/…', doraise=True)`；实际两个目标、日志路径和退出码均固定在 JSON。Pyright executable/module 未发现，未安装，**没有声称静态类型检查通过**。原 dict 注解较 get-only 消费域窄，本批没有为它扩写公共接口框架或隐藏诊断。

## 同源隔离与完整负载

真实 before 源来自[基线](all-scope-document-cli-20261203.md)捕获的 **`5f117d3c`** 工作树字节，不是整洁 HEAD。候选开始时 HEAD 为 `38ed4b1f…`；相关原字节相同。before `library.py` SHA `de54a8e827ba96fb5830a41b8b9e8279768100894105f5e5066084fce8fe6ee8`，candidate SHA `b20124e39b803361fb855dc696e4de3e8ebab81912dfef0e8fc1b377dbaa25fb`。函数外原字节 prefix/suffix 和 AST 完全相等，唯一产品差异是 execution_preview。

两 owner 仅提取各自真实函数 AST，放到隔离 module globals，在每侧切换 `library.execution_preview`；其余复制源码、原 __main__/parser/handler、680 个输入、原 guard 文件和权限不变。两侧函数准备在 timer 外，实际 load/JSON/归一化/显示/cache 创建、输出及诊断生命周期仍在完整命令 timer 内。不是预载一个空 mapping，也不是重现完整旧应用。

每 fresh child 执行 before/after 各完整 **17 case**，五对顺序交替：B/A、A/B、B/A、A/B、B/A。保留 3 workflow / 95 行、242 modules、98 images、344 synthetic refs、128-action synthetic preview、两个真实空边界和两个拒绝边界，没有缩减为 target-only。所有 11 个正式 measured children 的双侧完整输出都等于固定基线；每 child 9 个故意 guard selfchecks 先阻断，**业务 forbidden0**，输入前后不变。

主 A/B 六 child 的 108 应用文件、374 加载依赖 SHA 一致；A/A 五 child 内同样一致。两组共享的 373 依赖字节相同，仅自身 probe 文件不同。actual A/A launcher 由预定义控制 manifest 独立固定；复用 raw metadata 中保留的原 paired launcher 字段未冒充它。

## 主 A/B 原值：不利结果同样交付

下表仅是本轮中位数。除目标行外，差异不归因为优化，也不认定均无回归；全部五次 wall/CPU/RSS、先后顺序与 raw 文件 SHA 在 JSON。

| case | before wall ms | candidate wall ms |
|---|---:|---:|
| real_library_all | 129.4647 | 137.5085 |
| real_library_workflow | 106.2046 | 99.7811 |
| empty_script_filter_boundary | 106.4222 | 102.5045 |
| real_workflow_preview_0 | 26.8108 | 28.5977 |
| real_workflow_preview_1 | 27.7664 | 44.6013 |
| real_workflow_preview_2 | 24.9777 | 45.3488 |
| real_module_list | 25.7309 | 44.0719 |
| real_module_show_action | 25.8642 | 41.2653 |
| real_module_show_recognition | 25.2518 | 43.9969 |
| empty_default_references_boundary | 28.3283 | 47.8384 |
| synthetic_explicit_references | 28.9243 | 75.1197 |
| **synthetic_script_preview** | **257.6814** | **42.3309** |
| real_module_images_all | 90.1814 | 106.0332 |
| real_module_images_adopted | 98.6045 | 150.7393 |
| real_module_images_unused | 91.4719 | 102.8242 |
| python_workflow_rejected_boundary | 21.9230 | 24.0621 |
| missing_module_boundary | 26.7279 | 45.1828 |

目标五对全部 candidate 更快，中位 CPU **265.625 → 31.250 ms**，但 CPU 约 15.625 ms 量化。**6.0873× 是两组 wall 中位数之比**，不是逐对比率中位数；未除以 A/A 校正。17 次 operation wall 总和的侧中位数 **1222.3225 → 1259.0072 ms**，本轮没有证明整个混合 batch 更快。

不利 pair2 仍保留：candidate library-all **254.5175 ms**、workflow-filter **255.6697 ms**、空 script-filter **319.7866 ms** 等；没有筛掉整对、首样本或慢路径。

## 独立 A/A：只证明同 owner 可复现偏差

发现顺序相关不利值后，主控预先批准**额外控制，不替换主 A/B**。两侧都用同一个真实原 before AST；其余 17 case、顺序、timer、资源采样、guard 和输入不变，仅 owner 选择、43/43 oracle、独立标签/日志元数据改变，完整 diff 与预定义 SHA 留档。未要求控制必须接近 1，没有据结果再筛值或追加样本。

| A/A fresh pair | 先后标签（两者均 before） | 第二侧 / 第一侧的 17-operation wall 总和 |
|---|---|---:|
| 0 | side1 / side2 | 1.8048 |
| 1 | side2 / side1 | 1.2979 |
| 2 | side1 / side2 | 1.3772 |
| 3 | side2 / side1 | 1.3272 |
| 4 | side1 / side2 | 1.3488 |

同 owner 控制按槽位的中位比：images-all 第二/第一 **2.1401×**、adopted **2.2586×**、unused **2.3351×**，synthetic preview **1.3512×**；module-list **1.0170×**，首次 library 第二侧反而 **0.6947×**。因此偏差不是单一常数。**这不确定唯一因果，也不证明主 A/B 的所有慢 case 只是环境噪声或产品全无回归**。主数字不校正、不替换；当前只保留狭义候选交独立审查。

## 独立 profile、资源与剩余边界

第六 pair 单独 profile（candidate 先、before 后），34 个 `.prof` 不入基准。目标完整路径的确定性工作计数：仓库 read **43→1**，`_normalize_object` **10406→242**；原 loader/所有242项归一化仍真实执行。profile 的 loader 累计 **767.604→14.120 ms**，仅用于归因，不作为新的 benchmark 倍数。现有 profile 不足以给其它慢路径的顺序偏差下唯一原因结论。

主 A/B RSS delta **−2,629,632..1,945,600 B**，最大累计 peak_wset **117,559,296 B**；A/A 为 **−3,436,544..2,953,216 B / 117,968,896 B**。所有负值保留。这些是含 guard、imports/cache、先前输出的整个 child，不是单次 allocation/peak 或内存改善。parent whole-child wall 另列，含 runner/setup/hash/oracle/报告，不能拆成裸 CLI/应用 startup。

原 runner preload、复制/hash 暖文件缓存、StringIO 不含 console delivery、Python-level guard 非全部 native syscall 等限制沿基线保留。没有 GUI、游戏、输入、截图/OCR、外部进程发现/控制、网络、安装、构建或 full suite。本地 scratch/data/dirty 来源不是 clean checkout 单独可重建的运行环境。

此 owner **403→414 物理行、345→352 非空非整行注释行**，净增 11/7，不计代码减半进展。没有 100 倍、减半或全功能/历史性质/隐式不变量完成证据。

## 复核与交接

实际测量入口：`.tmp/all-scope/preview-snapshot/run_pairs.py`（主 A/B+profile）、`run_aa_control.py`（独立控制）；全部 11 正式 child / 两个 driver exit0。各 quiet 结束即释放，后续仅静态整理。测试/失败与主 A/B/A/A 全日志、输入/函数 freeze、完整输出、340 个原始非 profile 对象及 34 profiler 文件均按 JSON manifest 留档，不覆盖旧证据。

`summarize_final.py` 只用 stdlib 复核/导出，不导入产品或再测量。独立本地最小复核（需原 scratch）：

```python
import hashlib, json
from pathlib import Path
load = lambda p: json.loads(Path(p).read_text(encoding='utf-8'))
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
d = load('docs/performance/all-scope-preview-snapshot-20261203.json')
assert sum(len(c['before_or_side1_samples']) + len(c['after_or_side2_samples'])
           for c in d['primary_ab']['metrics']) == 170
assert sum(len(c['before_or_side1_samples']) + len(c['after_or_side2_samples'])
           for c in d['aa_control']['metrics']) == 170
assert sum(len(v) for v in d['primary_ab']['profile'].values()) == 34
for path, h in d['artifact_sha256'].items(): assert sha(path) == h
ref = d['stable_output_reference']
assert sha(ref['path']) == ref['sha256']
expected = load(ref['path'])['complete_captured_outputs']
root = Path('.tmp/all-scope/document-cli-profile/results/preview-paired')
for tag in [*(f'pair{i}' for i in range(5)), 'profile-pair1', *(f'aa-pair{i}' for i in range(5))]:
    raw = load(root / (tag + '.json'))
    assert raw['outputs']['before'] == raw['outputs']['after'] == expected
    assert raw['all_attempts'] == raw['guard_selfchecks']['expected_attempts']
print('Primary A/B, separate A/A and complete frozen evidence verified')
```

候选产品/新测试/本报告与 JSON 交 fresh reviewer；未提交、未自行批准实现。所有不利值、顺序偏差和未验范围继续开放。
