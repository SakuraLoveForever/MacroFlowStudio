# 文档 CLI：完整后台读操作现状基线（2026-12-03）

## 结论与冻结范围

**仅现状 baseline，没有优化或新旧 A/B。** 五个 fresh guarded children，各执行相同 17 case，共 **85 次非 profile 完整 CLI 调用**；随后独立第六 child 做 **17 组 profile**，不混入基准。没有产品、测试、配置或用户脚本修改，也没有据此宣称整体性能目标完成。

[紧凑完整证据 JSON](all-scope-document-cli-20261203.json) SHA-256：**`a00318e676122041200a1e98e7fc01636aaaa248d6c55f079cb4c021522586bb`**。原 summary / inputs 对象原样保留，含 85 个原始 wall/CPU/内存对象、17 组 profile 归因、50 个 artifact SHA、672 个原件及 8 个 synthetic 输入清单、376 个目录记录、108 个加载应用文件及 373 个加载依赖文件 SHA。完整 status/stdout/stderr 保留一份；六批逐值/文本相等，原批次和 17 个 `.prof` 仍按 SHA 留档。

源捕获 HEAD 为 **`5f117d3cc5dda10eed9ef9b1e5e31f630ad7c802`**，实际身份是当时含原有 dirty 的工作树快照，不是干净 HEAD、后续测试提交或 live UI。用户原 dirty `cli_documents.py` 原字节 SHA 为 `1766001a068fd10b17ee79430f42521fa1b33b8731a8dfecef931f0e42e51cf3`；从未改写它，也未用后续源码更新历史 manifest。

## 真实负载、synthetic 与空/错误边界

- **真实非空**：3 个 JSON workflow，47/47/1 行；242 个原始模块（124 action / 118 recognition）；98 张识别图片，结果 92 adopted / 6 unused。全部配置、源码、runner 和数据逐字节复制，347 个 scripts 目录的原拓扑也保留。工作流中的插件和旧绝对路径只是预览 metadata，不执行、不读取 live 目标。
- **明确 synthetic**：8 个 JSON 脚本，每个 128 actions，合计 1,024 actions / 344 个独立预期引用；另预览其中一个完整 128-action 脚本。固定 action_id，源文件位于真实发现根之外，不恢复退役用户脚本。
- **真实空边界**：当前脚本筛选、默认配置引用扫描为空。scripts 中现有文件仅辅助/路线数据，不构成旧资料库。旧 [258 项资料库 A/B](macro-final-comparison-20261202.md) 已退役，不重跑空库冒充其收益。
- **错误边界**：真实 Python workflow preview 被拒绝、synthetic 缺失 module key，均是预期 status2；不拿错误快路径声称提速。

15 个成功 case 均 status0 / 空 stderr；两个拒绝 case 均 status2 / 空 stdout / 明确 stderr。完整 library 结果及 workflow 筛选均为 3 项；预览全行与实际 service 输出相等；module list/show 完整字段与新鲜归一化结果相等；图片 all/adopted/unused 保持原顺序、无遗漏；344 个引用逐个等于独立 `(path,row,action_id)` 配方。

## 五个 fresh children：未 profile 基准

全部五次原值、顺序、CPU、RSS before/after 与依赖预加载状态在 JSON，不只保留中位数。

| case | 类型 | wall 中位 ms | CPU 中位 ms |
|---|---|---:|---:|
| real_library_all | 真实：3 workflow，完整发现 | 113.1793 | 109.375 |
| real_library_workflow | 真实：workflow 筛选 | 80.6567 | 78.125 |
| empty_script_filter_boundary | 真实空边界 | 79.5131 | 78.125 |
| real_workflow_preview_0 | 真实：47 行 | 21.7278 | 15.625 |
| real_workflow_preview_1 | 真实：47 行 | 20.5461 | 15.625 |
| real_workflow_preview_2 | 真实：1 行 | 20.0626 | 15.625 |
| real_module_list | 真实：242 项 | 20.3497 | 31.250 |
| real_module_show_action | 真实：动作完整定义 | 21.7585 | 15.625 |
| real_module_show_recognition | 真实：识别完整定义 | 19.7219 | 15.625 |
| empty_default_references_boundary | 真实空边界 | 24.2019 | 31.250 |
| synthetic_explicit_references | synthetic：344 引用 | 24.6343 | 31.250 |
| synthetic_script_preview | synthetic：128 actions / 43 module refs | 191.1494 | 187.500 |
| real_module_images_all | 真实：98 图片库存 | 61.3350 | 62.500 |
| real_module_images_adopted | 真实：92 adopted | 59.0623 | 62.500 |
| real_module_images_unused | 真实：6 unused | 61.0152 | 62.500 |
| python_workflow_rejected_boundary | 拒绝边界：不执行 Python | 16.1524 | 15.625 |
| missing_module_boundary | synthetic 错误 key | 20.2535 | 15.625 |

固定顺序包含 imports/cache 暖化：首个 CLI 额外导入并读取冻结 quick-room catalogue，后续 case 已部分变暖；不同 case 不是等价优化对照。images unused 的第五次 **102.9163 ms** 不利样本保留，未删首轮、慢样本或边界。

## 真实调用链、配置与副作用

运行复制的原 `tests/run_headless.py` 和原产品源码，调用真实 `runpy.run_module('macroflow.cli', run_name='__main__')`，保留 native_crash_report → main/argparse → 原 handler → 原读取/解析/归一化/排序 → JSON print，没有复制 handler 或 fake 业务结果。

快照 `storage.app_dir()` 自然指向 owned `runtree`，其 BASE_DIR、脚本/工作流/图片目录、app/module settings 和模块仓库常量及导入别名一致。每 case 的隐式配置读路径/次数留在 JSON；app_settings、module_settings、template_regions、workflow 和 catalogue 全部是冻结副本。没有偷读 live 私有配置或把复制配置冒充 live UI。

audit open/exec/写事件，加上 stat/lstat/scandir/listdir/readlink/realpath 的 Python 边界 guard 覆盖目录与绝对路径回流。Windows realpath 可绕过 os.stat 进入原生 `_getfinalpathname`，因此单独拦截。**9 个故意 selfcheck**（live 配置 open、scandir、listdir、绝对脚本 stat/resolve、输入覆写、用户代码 exec、process、network）均在执行前阻断；**业务 forbidden attempts 为 0**，两者不混计。

未创建 Qt/Tk application/widget/window，未执行用户 Python/plugin/workflow，未截图/OCR、识别图片、输入、发现/控制外部进程、访问游戏或网络。图片 case 仅库存 metadata。仅采当前 child 资源，不枚举其它进程。guard 是 Python 层入口证据，不是全部 native syscall 监控。

原诊断文件真实创建/关闭/删除，只落在 owned `runtree/logs/crash`；runner 临时配置和结果也仅写 owned scratch。所有 680 输入 SHA 在每 child 前后及导出时相同，未留下 crash 文件。只读 open 事件含失败的 pyc 查找；`PYTHONDONTWRITEBYTECODE=1`，无新增 bytecode。

## 独立 profile：归因，不是基准或收益

| 完整 case | 主要归因（profiled 累计值，嵌套勿相加） |
|---|---|
| real_library_workflow | discover_library 97.585 ms；361 resolve / 344 guarded_scandir；保留退役后空目录的真实遍历成本 |
| workflow/module 读取 | 242 项完整归一化约 10–12 ms；每次 CLI 构建 62 subparsers 约 14–15 ms |
| real_module_images_all | module_image_inventory 59.619 ms；300 resolve、98 display_path；guard metadata 成本包含在内 |
| synthetic_script_preview | 43 次 registered_module_object → load_module_objects；43 次仓库读取，10,406 次 _normalize_object；loader 478.517 ms / action_summary 483.400 ms |

真实路径未证明存在值得取消的校验/新鲜度成本，当前实现保留。synthetic 的重复整库 I/O 是受支持完整操作的合理**待验证候选**，不是可直接丢弃的空负载，也不是已完成优化。已有 `action_summary(module_objects=...)` 和仓库 loader 可供下一阶段评估，不新增依赖、不承诺倍数。

[scratch 只读候选评估](../../.tmp/all-scope/document-cli-profile/PREVIEW_SNAPSHOT_ASSESSMENT.md) SHA 已固定在 JSON。现有 dict / None / `{}`、script 分支忽略传入 mapping、逐行 OverflowError 捕获、损坏仓库 warning 次数及下一次调用的新鲜读取，**均须下一候选明确证据与验收合同**。本批不设计异常 fallback、不修改这些行为、不执行候选 A/B；旧模块查找报告的倍数也不迁移到本负载。

## CPU、内存与启动边界

CPU 样本约 **15.625 ms** 量化。RSS delta **−1,921,024..1,740,800 B**；最大累计 peak_wset **111,915,008 B**。全部正/负样本保留；属于含解释器、guard、imports/cache 和先前输出的整个 child，不是单 operation allocation/peak 或内存改善。

五个 parent whole-batch wall 为 **3462.519 / 2654.012 / 2629.351 / 2643.850 / 2699.198 ms**；另一个 profile child 单列。parent 含解释器、runner、guard、setup/hash/oracle/报告/退出，不能拆成每命令 startup。

原 headless runner 已 preload Qt/workflow；准备复制/hash 已暖化文件缓存。timer 包括实际 __main__/parser、业务读/归一化、JSON print 和诊断生命周期；setup、hash、oracle 与 psutil 采样在 timer 外，guard bookkeeping 在内。StringIO 不含 OS console delivery。不是裸冷 CLI、冷盘或完整应用启动，也没有新旧 A/B、全应用或 GUI 加速结论。

## 保留失败、原命令与本次导出验证

首次非计时 validation1 **exit1**：原 storage 导入会对已经存在的 scripts/workflows/images 调 `mkdir(exist_ok=True)`，guard 在 OS 调用前阻断。没有输入字节或真实业务副作用。仅允许这三个已捕获目录经 native stat 确认仍为目录后的无变更 mkdir 尝试，不放开输入创建/覆写/移除。原失败日志保留；validate2/3 后续通过，9 selfchecks 与业务 0 仍分列。

原采样入口 `C:/Python313/python.exe .tmp/all-scope/document-cli-profile/run_measurements.py`：driver 及 baseline0..4、profile1 六个 child 均 exit0。85 非 profile 样本、17 profile cases 完整留存；quiet 随后释放。raw、原日志、源码/依赖/guard 身份由 JSON 的 50-artifact manifest 固定。安全验证后加计时的 harness 另冻存；旧安全版本按旧 SHA 精确逆变换重建归档，没有刷新旧 manifest 伪称新脚本参加旧验证。

本次只运行 `C:/Python313/python.exe .tmp/all-scope/document-cli-profile/export_durable.py` 与 stdlib 证据/文档检查：原 summary、inputs、完整输出值相等，680 文件、50 artifacts 及六批来源身份校验。没有重测、profile、产品导入、tests/compile/build、安装或提交。

最小本地复核（需原 scratch；这些本地工作树/原始输入不是 clean checkout 单独可重建的运行环境）：

```python
import hashlib, json
from pathlib import Path
load = lambda p: json.loads(Path(p).read_text(encoding='utf-8'))
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
d = load('docs/performance/all-scope-document-cli-20261203.json')
p, s = d['provenance'], d['evidence']
assert d['evidence'] == load(p['raw_summary_path'])
assert d['inputs'] == load(p['raw_inputs_path'])
assert sum(len(c['samples']) for c in s['cases']) == 85
assert len(s['profile_details']) == 17 and len(s['artifact_sha256']) == 50
for path, h in s['artifact_sha256'].items(): assert sha(path) == h
b = Path('.tmp/all-scope/document-cli-profile/results')
for tag in [*(f'baseline{i}' for i in range(5)), 'profile1']:
    raw = load(b / (tag + '.json'))
    assert raw['outputs'] == d['complete_captured_outputs']
    assert raw['source_sha256'] == s['source_sha256']
    assert raw['loaded_dependency_sha256'] == s['loaded_dependency_sha256']
    assert raw['all_attempts'] == raw['guard_selfchecks']['expected_attempts']
print('85 samples, 17 profile groups and complete frozen evidence verified')
```

本文和 JSON 交 fresh reviewer；整体覆盖、历史性质、不变量、100 倍和代码减半目标仍未完成。
