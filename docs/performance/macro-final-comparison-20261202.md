# Macro 最终同负载性能复测（当前源码）

日期：2026-12-02。测量HEAD `9f2ca8258875d8293363f3a778926e6ea6853255`，分支 `private-work`。任务前已有dirty保留，HEAD不是全部被测树；实际身份以附件逐文件hash为准。**本阶段不改产品，只提交测量工具、合同与证据；第1轮fresh独立审查PASS，结论限本文所测局部业务函数。**

## 结论与边界

当前产品的完整资料库发现、三来源日志写盘及混合负载，在本轮五对交替样本中均比冻结before快，完整结果一致。以下仅是局部业务函数成本，不是完整应用启动、首帧、切页绘制、UI响应、真实游戏或帧率。不同阶段数字不相加，也不换算整应用提速倍数。

| 同负载 | before wall中位ms | current wall中位ms | 减少 | before/current CPU中位ms | before wall范围ms | current wall范围ms |
|---|---:|---:|---:|---:|---:|---:|
| 完整资料库258项 | 692.9154 | 568.5975 | 17.94% | 687.500 / 578.125 | 681.2469–702.7434 | 564.3722–573.6656 |
| 1000事件 | 153.6062 | 109.2665 | 28.87% | 156.250 / 109.375 | 149.8725–161.5569 | 107.9307–114.9001 |
| 1000执行明细 | 154.7224 | 115.4801 | 25.36% | 156.250 / 109.375 | 147.2435–168.4760 | 111.1075–117.6732 |
| 1000全局事件 | 162.0109 | 116.6595 | 27.99% | 171.875 / 109.375 | 150.7043–164.0207 | 113.4109–119.7601 |
| 3000条三来源混合 | 489.7600 | 340.5247 | 30.47% | 484.375 / 343.750 | 475.0137–510.6515 | 338.0814–345.2135 |

全部50个计时样本保留，无丢弃首轮或不利值。减少率为`100*(1-current_median/before_median)`，不是逐对百分比中位数。实际五对逐项wall/CPU/RSS与顺序均在[final-evidence.json](macro-final-comparison-20261202/final-evidence.json)。

## 版本与比较对象

- 真实current：普通导入`macroflow.services.library.discover_library`与`macroflow.services.log_store.SessionLogStore`。没有使用旧`library.after.py`或动态旧after快照冒充最终产品。
- 资料库before：复用已独立审查的`macro-library-optimization-20261202/library.before.py`和`script_paths.before.py`，来源为Task1修改前冻结字节、当时HEAD `71175428`。计时外把storage的分类owner切为对应版本；共享其余**当前**storage/解析依赖。故这是同环境内的原发现/分类算法对照，不是完整旧应用重现。
- 当前library比早期快照多了取消能力等后续演进；两侧都以`discover_library(settings, studio_scripts=True)`完整同步发现，current使用默认`cancelled=None`。五对全部有序五字段输出相同，说明此工作负载可比；不把这个结果推广至取消/异常分支或其它目录。
- 日志before：复用`macro-log-writer-20261202/before_log_store.py`，原始SHA `5171e5bbe9ac4195b0a62af35acc3e47010757b319aab1d5b7a20f23c62e0cfb`、Task5前HEAD `5cea72e7`。current SHA与已验收的mkdir最小优化版本相同。

| 当前owner / 入口 | SHA-256 |
|---|---|
| `src/macroflow/core/script_paths.py` | `787d5ad17a0641e917dd4d945af9c12089d03d303ad572dfc1f6d0f9a54e9a9d` |
| `src/macroflow/services/library.py` | `de54a8e827ba96fb5830a41b8b9e8279768100894105f5e5066084fce8fe6ee8` |
| `src/macroflow/services/log_store.py` | `b7f0bed38ff592547cd7967025d6b1aefb9fa6a2697ec223cec8d33db1946d8b` |
| `tools/benchmark_macro_final.py` | `0a641f24bf1bd4edfe736fd018dc9b76fa2a6f92ab4de2dd3d41d9a07acf1846` |
| `tests/test_macro_final_benchmark.py` | `acb76aff83812fe04355393ef6dcc32d84dd6a5cc2c57cd1a0a8f1cea26f0403` |

## 测量方法、输入与正确性

- Windows 11 build26300、64bit CPython3.13.2，解释器`C:/Python313/python.exe`；复用项目现有psutil7.2.2、标准库，无安装/升级依赖。方法来自官方[perf_counter_ns/process_time_ns](https://docs.python.org/3.13/library/time.html#time.perf_counter_ns)、[psutil内存API](https://psutil.readthedocs.io/en/latest/#psutil.Process.memory_info)；计时不包括hash、读取验证和工具导入。
- 五个fresh受限子进程，每进程测一对全部五负载；0/2/4 before先，1/3 current先。每个负载的两个版本共用相同进程依赖、输入与返回数组append；无profiler。协调者在两轮采样前确认停止其它主动测试/构建/渲染，完成后释放独占窗口。
- 资料库：使用当前app_settings、真实scripts/workflows/imports和全部配置分类目录。每样本保留读取/AST/排序/去重/分类/校验，不执行发现的用户脚本。完整有序`(kind,path,name,category,detail)`逐项相等，不只比数量或摘要。完整258项见[final-complete-output.json](macro-final-comparison-20261202/final-complete-output.json)。
- 日志：复用原1000条完整固定fixture；受控日期`2026-12-02T10:20:30.456000`、clock100、光标文字`[鼠标 12,34]`。每条event/trace/global均走真实格式化、锁、Path.exists/open/write/close；trace毫秒时间也以相同datetime输入固定，不删时间字段。global交替workflow/script；mixed每次依次event/trace/global共3000返回。
- 每负载在新临时目录创建store（构造在计时外），首次写入的建目录和header在计时内；未触碰真实应用日志。返回完整JSON bytes和所有实际文件名/完整文件bytes在同一pair内直接相等。跨fresh PID文件名自然不同，聚合output hash按event/trace/global语义流匹配完整字节，不把文件名差异说成相同；原每个文件名、字节数与hash仍全部留档。
- 1672个输入含全部当前src/tests源码、driver、旧快照、实际配置/分类目录及fixture；每worker前后与跨五对一致。475个实际已加载模块文件（含依赖）hash跨五对一致。输入聚合SHA `2fcd215df19bfe561793c081fff53691f640337a819dbe1f743f375310561d9d`。证据与验证脚本是采样后生成，不冒称它们也在测前清单内。

## 资源与噪声

库before/current RSS增量中位分别6,586,368/2,277,376 bytes；日志各负载两侧中位均0 bytes。进程累计peak working set最大120,025,088 bytes（约114.46MiB），不是单负载峰值。每进程两版本都已导入，因此RSS不是独立启动内存；库解析分配器/文件缓存、先后顺序也影响delta。不能据此声称稳定内存节省。CPU在本机有约15.625ms量化；未锁频、清OS文件缓存或隔离系统后台服务。五fresh只重置Python进程，不保证磁盘冷缓存。

| 对/PID | 顺序 | 库before/current ms | event before/current | trace before/current | global before/current | mixed before/current |
|---|---|---:|---:|---:|---:|---:|
| 0 / 37168 | before / current | 702.7434 / 568.5975 | 158.4730 / 114.9001 | 154.7224 / 116.1793 | 164.0207 / 113.4109 | 505.4001 / 338.4512 |
| 1 / 22088 | current / before | 681.2469 / 573.6656 | 153.6062 / 110.9075 | 147.9485 / 111.1075 | 150.7043 / 116.6595 | 489.7600 / 338.0814 |
| 2 / 34404 | before / current | 691.1701 / 564.3722 | 149.8725 / 108.4815 | 156.4007 / 112.9883 | 162.0109 / 119.7601 | 475.0137 / 344.2076 |
| 3 / 32112 | current / before | 692.9154 / 565.4909 | 151.9501 / 107.9307 | 168.4760 / 117.6732 | 163.1824 / 118.9970 | 483.4661 / 340.5247 |
| 4 / 7468 | before / current | 695.3987 / 569.1126 | 161.5569 / 109.2665 | 147.2435 / 115.4801 | 159.7148 / 116.2026 | 510.6515 / 345.2135 |

## 证据、复现与验证

最终raw根目录：`.tmp/macro-final-comparison/1796195536883928100/`。112个raw文件的长度/hash见[final-artifacts.json](macro-final-comparison-20261202/final-artifacts.json)；完整返回/日志代表字节在final-complete-output，逐样本和全部输入/已加载文件hash在final-evidence。raw保留所有before/current文件，不覆盖旧阶段或首轮文件。

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
# 重采前先确保独占性能窗口；每次写唯一新目录，不覆盖旧结果。
& C:/Python313/python.exe tools/benchmark_macro_final.py
# 仅校验本次已留存证据与raw，不重采、不启动界面：
& C:/Python313/python.exe docs/performance/macro-final-comparison-20261202/check_evidence.py
& C:/Python313/python.exe tools/dev_check.py related tests.test_macro_final_benchmark.FinalBenchmarkContracts tests.test_library_discovery_performance tests.test_library_category_index tests.test_log_store_performance tests.test_qt_log_store tests.test_log_cleanup tests.test_headless_gui_subprocess --timeout 180
```

- 新合同8/8通过，无计时工作：输入漂移、完整字段/次序、返回/文件字节差异、五对身份/顺序、缺失负载、跨样本语义漂移、子进程非零退出和缺失raw/worker输入身份。显式性能measurement用例默认不运行，只有driver提供唯一run环境时触发。
- 最终related **96/96通过、0skip**，imports/tests/compile全exit0；报告`.tmp/test-logs/dev-check-related-1796195595462487500.json`，入口`macro-final-comparison-final-related.log`。合同单测日志`macro-final-comparison-workload-green.log`。
- 证据checker验证全部统计、1672输入、50样本、475已加载文件、112原始artifact与完整canonical bytes，exit0；日志`.tmp/test-logs/macro-final-comparison-evidence-check.log`。

### 保留的失败与首轮样本

1. 初始合同先因driver尚未建立ImportError失败（`macro-final-comparison-contract-red.log`），随后6/6过；完整输出/语义合同扩至7/7后首轮采样成功。首轮run `.tmp/macro-final-comparison/1796195315037050200/`及其日志保留。附件不带`final-`前缀的evidence/artifacts/complete-output属于该**非最终**轮，不能混入最终统计。
2. 整理首轮附件时，初次shell遗漏PYTHONPATH导致缺psutil；继而canonical组装只glob顶层而日志实际在日期子目录，完整性断言失败，日志`macro-final-comparison-integrity.log`与诊断日志保留。改为rglob后逐字节核对通过（`macro-final-comparison-integrity-final.log`）；未改原采样/产品，也未隐去文件差异。
3. 发现聚合器对“所有raw都缺一个负载”的故障应更严格，先新增正式合同得到1fail（`macro-final-comparison-workload-red.log`），补齐完整五负载校验后8/8通过。driver/test hash改变，故独占重采全部五对，最终仅使用`final-`证据，不把首轮较大收益择优拿来交付。

## 不在本轮证明范围

- 没有创建可见或离屏QApplication/QGuiApplication/QWidget/Tk，没有完整AppContext、真实游戏输入/协议/服务启动停止、打包或全量测试。
- 新LogsPage每批`doItemsLayout()`的真实布局/绘制成本、窗口响应/高DPI/焦点/帧率未测；不以mock耗时或QtCore模型耗时替代。
- 后台刷新请求/owner发布、启动可选导入、任务停止边界沿用各已独立审查的历史报告，不冒称在本轮重测：手动刷新请求0.8541ms但总完成1015ms；catalog owner772.6281→0.1113ms但总完成1791.7077→1809.4097ms；可选拼音导入只是延后成本、合计无改善；任务服务切片不是完整任务或可选服务持锁耗时。参见各原报告。
- 本轮不重测独立pending-flush/同session flush周期；原日志writer报告中的不利flush样本继续有效，不能用本轮event收益推翻。
- 只支持本轮实库与固定日志负载的结果正确和局部收益，不证明任意用户负载或整体目标已经完成。

## 独立审查

第1轮reviewer PASS；十候选首末hash一致。独立完整related96/96通过、0跳过，imports/tests/compile全exit0，报告`.tmp/test-logs/dev-check-related-1796195840381752100.json`。checker核对1672输入、112raw、50样本、475loaded全部通过；独立2探针重算统计、raw集合与原始报告、输出计数/字节，三份before快照与对应Git基点一致。探针`.tmp/macro-final-comparison-review1/review_evidence.py`、日志`.tmp/test-logs/macro-final-comparison-review1-independent.log`。未重采、未运行GUI/offscreen/游戏/全量/打包，未以局部提升证明整应用响应或帧率。
