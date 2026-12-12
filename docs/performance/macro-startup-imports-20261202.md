# Macro：可选拼音依赖的启动导入优化

日期：2026-12-02。基线 HEAD：`198ff533` 的完整值见附件。工作树有大量原有未提交修改；HEAD 不是全部被测源码。**第2轮独立审查PASS**；不代表整个性能目标完成。

独立验收：related45/45无跳过，imports/tests/compile exit0；既有中文排序、driver五合同、源冻结两合同均通过。独立重算10个raw、213源/335输入hash、实际加载覆盖与完整结果，公开入口及最终模块集合一致；审查证据三项通过。日志`.tmp/test-logs/startup-review2-{related,contracts-sort,evidence-final}.log`。仅支持启动导入切片收益，不支持总成本改善；首轮源冻结缺口及原样本保留。未运行真实GUI/点击/首帧或全量。

## 1. 结论与代价

只把 `src/macroflow/services/module_library.py` 的 `from pypinyin import lazy_pinyin` 移入 `pinyin_sort_key`，不换算法、不改拼音数据、不改页面/UI、不加依赖或惰性加载框架。

五对交替 fresh、已有守卫预热 Qt 后：

- app 剩余导入 wall 中位数：**429.620 → 270.072 ms**；逐对节省中位数 **135.010 ms**，五对都改善。
- app 导入 RSS 增量中位数：**82.016 → 32.770 MiB**；约 49.246 MiB 字典内存延后分配，不是永远节省。
- **首次真实批操作扫描/排序变慢**：703.396 → 857.614 ms；逐对新增成本中位数 **145.359 ms**。这是同步延迟，没有消失或异步执行。
- 不使用“加入脚本 / 从脚本移除 / 查看引用”等批操作时，不再加载拼音字典。首次使用后仍加载并常驻，后续复用 Python 模块缓存。
- import + 首次批操作的合计切片中位数：1121.719 → 1126.317 ms。**候选中位数略慢 4.598 ms，两对合计更慢**。仅启动导入有明确改善，总成本没有改善证据。

现有 `_pick_scripts` 在同步扫描结束后才打开 `ScriptPickDialog`，没有提前显示 busy 状态。此次没有新增反馈或改交互；首次批操作约增加 0.1 秒 import 的权衡必须保留。真实点击、绘制和用户是否感到卡顿不在本轮证据内。

## 2. 测量边界与来源

解释器：`C:/Python313/python.exe`，CPython 3.13.2 / Windows 11。依赖来自现有 `.deps`，包括 PySide6-Essentials 6.12.0、PySide6-Fluent-Widgets 1.11.3、psutil 7.2.2、pypinyin 0.55.0（MIT）。没有安装、升级或修改依赖。

所有产品导入和工作负载均通过现有 `tests/run_headless.py`。不构造 QApplication、QGuiApplication、QWidget、Tk，不使用 offscreen；不构造完整 AppContext，不调用本地内存插件、游戏、输入或协议。`memory_plugin` 仅导入已有 `_PluginProxy`，没有访问代理加载真实插件。实际批扫描只读设置和已知脚本/sidecar，并由现有库静态读取，不执行脚本。

守卫先导入 Qt、Tk、workflow、wininput 等，正式探针开始前已有 **617 个模块**。因此所有“启动”数值均指**守卫预热后剩余导入**，不是整应用冷启动、冷磁盘或首帧。原 macro-upgrade 基线 554.510 ms 也属于这个边界；当前基线重新测量，不拿跨阶段绝对值差当作本次收益。

两轮 `-X importtime` 单独运行，用于归因，不纳入正式 wall/CPU 统计。随后 app、runner、pypinyin 各五个未插桩 fresh；取得主协调独占后，再做五对旧新 app 测量。没有清空 OS 文件缓存，也没有锁 CPU 频率。CPU 用 `process_time_ns`，Windows 约 15.625 ms 量化；RSS 为测前后差，`peak_wset` 是进程累计峰值，不是本切片独立峰值或真实窗口常驻内存。

本轮先查询现有 graphify 图作定位，再读取当前 owning source；没有把历史图当作当前证明。

## 3. 热点与不做的优化

独立 app importtime 插桩轮显示：

| 导入路径 | 插桩累计 ms | 判断 |
| --- | ---: | --- |
| ModulesPage → module_library → pypinyin | 164.135（pypinyin） | 词组/单字字典加载占主要可选成本 |
| action_editor | 65.192 | 脚本页启动就构造 ActionListEditor；仅移入构造函数仍会发生，不当作收益 |
| execution_mini → navigation_minimap → battle_map_dialog | 50.626（battle_map_dialog） | LogsPage 启动也构造 NavigationMinimapPanel，不是纯可选弹框 |
| context | 68.751 | 共享服务导入；不为减少数字重写服务架构 |

累计时间相互嵌套，不可相加。runner profile 中同一地图链累计更高，是 qfluentwidgets 在该路径首次加载的归因顺序，不等于地图本身多耗 200 ms。

两轮 importtime 均没有重复的自有模块执行行；实际模块集合也没有同一自有源文件被不同名字重复加载。重复 `import_module(target)` 只需约 0.005–0.008 ms；没有“每次 import 重跑字典”的证据。

完整追踪 `pinyin_sort_key`：

- `module_library.py` 只有 `valid_scripts_in` 和 `configured_script_files` 的有序返回需要它。
- 当前 Qt 树只有 `pages/modules.py` 直接导入 module_library；`_script_files` 只由批量加入、移除、查看引用触发。
- ModulesPage 构造和 `_reload`、ModuleTableModel 不调用拼音排序。ModuleFilterProxy 修改时间列按字符串比较，其它排序交给 Qt；启动默认按修改时间排序。
- 旧 Tk helpers/module_objects 和 CLI 也调用同一服务函数，保留原函数行为即可；它们不在当前 app 剩余导入模块集合中。

因此仅延迟 pypinyin 的实际首次需求，既不是把所有 page 导入挪到同样必经的构造函数，也不是延迟常用脚本编辑器的初始化成本。

## 4. 初始 fresh 基线（实现前）

每行五个 fresh，完整 raw 与源/依赖来源见附件。

| 工作负载 | wall 中位 ms | wall 范围 ms | CPU 中位 ms | RSS 增量中位 MiB |
| --- | ---: | ---: | ---: | ---: |
| app 剩余 import | 453.784 | 416.695–488.277 | 406.250 | 82.227 |
| runner 剩余 import | 252.690 | 231.391–283.838 | 234.375 | 26.340 |
| pypinyin 首次纯 import | 113.683 | 108.108–117.231 | 109.375 | 49.777 |

最后一行是独立纯 import 的首次预算，不是 Qt 点击端到端时间，也不保证等于候选中的首次批操作回退。runner 原本不导入 module_library/pypinyin，因此此次改动不以 runner 提速为目标。

## 5. 独立审查返工后重新采样的五对正式对比

**首轮独立审查结论为 FAIL**：原配对工具只冻结初始导入源与旧 overlay 共 210 文件，遗漏首次扫描实际加载的 `action_migration.py`、`text_script.py`、`script_sidecar.py`。当前文件未变化不能证明旧测量时未变化，因此原五对不作为完整冻结的正式证据，也不与本节新样本混算。

原数值完整保留在 [paired-evidence-incomplete-freeze.json](macro-startup-imports-20261202/paired-evidence-incomplete-freeze.json)，其中明确记录冻结缺口和首轮 FAIL。原 raw/log 另存 `.tmp/macro-startup-imports/review1-incomplete-freeze/`。该历史批的 import 中位旧/新为 433.942/272.278 ms，首次扫描 719.980/849.520 ms，合计 1143.537/1105.779 ms；这些不是下面重采数据。

最小修复只涉及诊断工具：预冻结明确的三个扫描源；每个子进程结束后，按 `final_modules` 实际来源逐个检查产品源/旧 overlay 是否已冻结以及内容 hash。发现未纳入的实际源或任何 hash 漂移就失败，不生成正式 summary。旧 overlay 保留自己的物理路径与 hash，不按新源 hash 校验。下面是修复后重新取得独占窗口采集的全新五对。

每对两个独立受限进程；顺序 before/after、after/before 交替。before 仅通过 `macroflow.services.__path__` 优先读取冻结的旧 module_library 单文件，其余产品、依赖、守卫、输入相同。没有来回替换共享工作树，也没有复制全仓。

每个进程先测 app import，再只读 `storage.load_app_settings()`，随后计时完整 `configured_script_files(settings)` 两次；后者包含真实文件发现、读取、验证与排序。所有返回均为 **67 个完全相同且顺序相同的路径**。不是只测一次字符串 key，也不是用户点击的完整响应。

| 对 | 旧 import ms | 新 import ms | 旧首次批操作 ms | 新首次批操作 ms | 旧 import+首次 ms | 新 import+首次 ms |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | 403.805 | 270.072 | 703.396 | 834.586 | 1107.201 | 1104.657 |
| 2 | 429.973 | 294.963 | 750.832 | 881.195 | 1180.805 | 1176.158 |
| 3 | 429.620 | 321.548 | 692.099 | 885.063 | 1121.719 | **1206.611** |
| 4 | 413.623 | 263.220 | 685.078 | 847.210 | 1098.701 | **1110.430** |
| 5 | 465.308 | 268.702 | 712.255 | 857.614 | 1177.563 | 1126.317 |

| 指标（中位，范围） | 旧版 | 候选 |
| --- | --- | --- |
| import wall ms | 429.620（403.805–465.308） | 270.072（263.220–321.548） |
| import CPU ms | 390.625（375.000–437.500） | 265.625（234.375–296.875） |
| import RSS 增量 MiB | 82.016 | 32.770 |
| import 后累计 peak_wset MiB | 173.094 | 123.891 |
| 首次批操作 wall ms | 703.396（685.078–750.832） | 857.614（834.586–885.063） |
| 首次批操作 CPU ms | 703.125（687.500–750.000） | 843.750（828.125–859.375） |
| 第二次批操作 wall ms | 680.221（637.707–695.762） | 680.508（659.012–696.737） |
| 第二次批操作 CPU ms | 671.875（625.000–703.125） | 671.875（656.250–687.500） |

所有样本包括不利尾部均保留。第二次仍有文件扫描成本，不是整项操作都由 import cache 变成微秒。未建立第二次操作的严格统计等价结论；功能结果一致，当前样本不足以把候选最大值归因到两行 import 改动。

### 等价与材料范围

- 初始证据保存完整 guard 模块集合与各 target 新增集合，来源路径、依赖 METADATA hash、pypinyin 实际模块源 hash、209 个自有导入源/守卫 hash。
- 返工后新配对组预冻结 335 个必要设置、脚本、sidecar、工作流输入 hash 与 **213 个产品/守卫/旧单文件源 hash**；每轮实际加载的产品源均检查冻结包含性和指纹，采样后重新核对全部 hash。配置输入不被修改。
- 旧新 app 公开类/函数绑定、`run` 和 `MainWindow` 签名相同。
- 候选导入时仅少 34 个 pypinyin 模块，没有额外模块。首次批操作前候选没有 pypinyin，旧版已有；首次后双方都有，第二次复用同一模块。
- 只归一旧 module_library 的物理文件路径后，首次/第二次批操作后的完整模块集合与来源相同。额外扫描模块为 action_migration、text_script、script_sidecar；完整名称/来源保存在证据。
- `baseline-evidence.json` 中三份 JSON 输入 hash 和依赖源 hash是在初始采样结束后记录，不冒称初始阶段前后冻结。正式配对的源/输入冻结是另一个明确步骤。

## 6. 复用与取舍来源

- [Python 3.13 import 系统](https://docs.python.org/3.13/reference/import.html)：复用已有模块缓存和普通函数内 import，不写 loader。
- [Python 3.13 命令行 importtime](https://docs.python.org/3.13/using/cmdline.html#cmdoption-X)：用官方自耗时/累计归因工具；插桩轮不当正式计时。
- [Python 3.13 importlib](https://docs.python.org/3.13/library/importlib.html#importlib.util.LazyLoader)：LazyLoader 会延后错误暴露且有约束；此处一个现有函数就能表达真实需求，不引框架。
- [Qt 性能建议](https://doc.qt.io/qtforpython-6/overviews/qtquick-performance.html)：以 profiling 定位，非必要后端按需连接。该文是 Qt Quick 指南，只借其测量/按需原则，不把 QML Loader 搬到 QWidget 项目。
- [pypinyin 上游](https://github.com/mozillazg/python-pinyin)、[官方用法](https://github.com/mozillazg/python-pinyin/blob/master/README.rst)：继续使用现有 MIT 依赖的默认词组、多音字和 `lazy_pinyin` API。项目已有维护中的 0.55.0，不移除词典、不用自制拼音替代，也不调整其环境变量来减功能。

## 7. 验证命令、结果及失败记录

以下均从项目根执行，日志位于 `.tmp/test-logs/`。

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
# 实现前：2 个插桩 fresh，app/runner 各 5 个正式 fresh，pypinyin 5 个 fresh。
& C:/Python313/python.exe docs/performance/macro-startup-imports-20261202/run_imports.py profile
& C:/Python313/python.exe docs/performance/macro-startup-imports-20261202/run_imports.py timing
& C:/Python313/python.exe docs/performance/macro-startup-imports-20261202/run_imports.py timing pypinyin
# 复现当前旧新候选：先取得独占采样窗口。固定 evidence 不会被重写。
& C:/Python313/python.exe docs/performance/macro-startup-imports-20261202/run_pairs.py
& C:/Python313/python.exe tests/run_headless.py tests.test_module_library_imports
& C:/Python313/python.exe tools/dev_check.py related tests.test_module_library_imports tests.test_module_library_performance tests.test_qt_module_library
& C:/Python313/python.exe tests/run_headless.py tests.test_module_objects.TemplateRegionTests.test_pinyin_sort_key_orders_chinese_names
& C:/Python313/python.exe docs/performance/macro-startup-imports-20261202/check_driver.py
& C:/Python313/python.exe docs/performance/macro-startup-imports-20261202/check_pair_sources.py
& C:/Python313/python.exe -m compileall -q src/macroflow/services/module_library.py tests/test_module_library_imports.py docs/performance/macro-startup-imports-20261202
```

- TDD red：新测试 2 项，拼音语义通过；fresh app 断言失败，原因是旧版 app 导入已经加载 pypinyin，exit 1。原失败日志保留为 `macro-startup-imports-tdd-red.log`。
- 最小实现后 green：2 项通过，exit 0；覆盖首批真实临时 JSON 脚本排序、后续模块复用，以及中文、多音字、数字、英文大小写、空白、空串和 None 原语义。
- related：Import Linter exit 0，45 项测试全部通过，无 skip；compile exit 0。首次日志 `macro-startup-imports-related.log` 和 `dev-check-related-1796161219430303000-*`。最后把测试临时目录收敛到本任务 `.tmp` 后重跑同一命令：45 项仍全部通过，三阶段 exit 0；最终日志 `macro-startup-imports-related-final.log` 和 `dev-check-related-1796161537964353200-*`。
- 既有中文排序单例：1 项通过，exit 0；`macro-startup-imports-existing-chinese-sort.log`。
- 初始 15 个计时 fresh 和 2 个 profile fresh 均 exit 0。首轮 10 个配对 fresh 虽 exit 0，但源冻结不完整，独立审查 FAIL，保留而不用于当前正式验收。返工后全新 10 个配对 fresh 全部 exit 0，213 源冻结及实际加载来源检查、335 输入复核、完整结果/库存断言通过。新配对日志 `macro-startup-imports-pair-*-*.log`，驱动日志 `macro-startup-imports-pairs-driver-review2.log`。
- runner 契约：fresh 创建日志目录、子进程 exit 23 原码传播、缺失新 raw、错误 token、源变化共 5 项通过。子进程全部 mock；失败不生成 summary，旧 raw 被清除。临时首版检查器自身错误地在第二轮仍检查第一轮 raw 不存在，初次 exit 1；修正为检查当前轮 raw，保留 `macro-startup-imports-driver-contract-initial.log`。最终重写为明确的 `assertRaises`，5 项仍通过；最终日志 `macro-startup-imports-driver-contract-final.log`。
- 限定 compileall exit 0，`git diff --check` 对产品改动 exit 0（仅 Git LF/CRLF 提示）。
- 源冻结负测 `check_pair_sources.py`：修前 2 errors（尚无实际来源核验能力），修后 2 项通过；三份源文件分别在冻结后修改均被拒绝，额外未冻结的实际加载源也被拒绝。日志 `macro-startup-imports-source-contract-red.log` / `macro-startup-imports-source-contract-green.log`。重采后再次执行，2 项仍通过（`macro-startup-imports-source-contract-final.log`）；原 driver 契约 5 项仍通过（`macro-startup-imports-driver-contract-review2.log`），限定 compileall 和产品 diff check 仍 exit 0。213 源/335 输入 hash 及实际来源包含性再次复核通过，历史 10 个样本与归档 raw 一致。这次工具返工没有修改产品或既有测试，也没有降低验收标准。

没有跑全量旧超时套件、真实 GUI、run.bat、构建/打包、真实游戏/协议、首次点击绘制或首帧；这些不算通过。没有提交或推送，留给主协调完成独立验收和任务提交。

## 附件

- [初始基线/完整模块与 profile 证据](macro-startup-imports-20261202/baseline-evidence.json)
- [五对全部数值、输入 hash、有序输出及模块集合差异](macro-startup-imports-20261202/paired-evidence.json)
- [首轮冻结不完整的历史五对（首轮 FAIL，排除混算）](macro-startup-imports-20261202/paired-evidence-incomplete-freeze.json)
- [fresh/profile 入口](macro-startup-imports-20261202/run_imports.py)、[配对入口](macro-startup-imports-20261202/run_pairs.py)、[受限探针](macro-startup-imports-20261202/test_startup_imports.py)、[runner 契约检查](macro-startup-imports-20261202/check_driver.py)、[实际源冻结负测](macro-startup-imports-20261202/check_pair_sources.py)

本地原始结果仍在 `.tmp/macro-startup-imports/`。持久证据对重复库存/路径列表做无损去重，不复制全仓源码或重复的海量清单；完整集合可按附件内的重建规则还原。
