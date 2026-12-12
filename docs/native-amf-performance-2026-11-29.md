# 藏品冷配置解析：局部 Rust 加速（2026-11-29）

## 范围与取舍

只替换 `collection_catalog._decode_catalog_worker` 内部的冷六表计算，不重写应用。
Rust 接口为 `_macroflow_amf.extract_tables(payload: bytes, names: list[str]) -> str`：
接收 AMF3 字节，返回业务 JSON，不接文件路径、网络、账户、库存或输入控制。
通过 PyO3 `Python::detach` 在计算期间释放 GIL。

Python 仍负责原文件 MD5/SHA-256、XOR、双层 zlib、源绑定、派生缓存键、停止轮询、
子进程终止/join/清理，以及现有登录上下文。缓存仍为 `collection-catalog-v1-*`，
没有改变已验证缓存的数据语义或使已有温缓存失效。温缓存与模块导入不会加载原生扩展。

`read_resource` 仍返回完整 Py3AMF 对象和源 SHA-256，供六个维护中的完整资源提取工具使用。
这不是原生失败后的慢速回退。原生缺失、损坏、格式不支持时明确报错，不静默回退。

复用现有成熟 AMF 解析器，而不是新写协议引擎：

| 直接依赖 | 版本 | 许可证 | 用途 |
|---|---|---|---|
| [flash-lso](https://github.com/ruffle-rs/rust-flash-lso) | 0.7.0 | MIT | 原始 AMF3 `parse_single_element`，无需 LSO 包装 |
| [PyO3](https://github.com/PyO3/pyo3) | 0.30.1 | MIT OR Apache-2.0 | CPython 扩展与 GIL 释放 |
| [serde](https://github.com/serde-rs/serde) | 1.0.229 | MIT OR Apache-2.0 | 借用式序列化接口 |
| [serde_json](https://github.com/serde-rs/json) | 1.0.154 | MIT OR Apache-2.0 | 顺序保留的业务 JSON |

以实际下载的发布版 API 为准；没有照搬上游 main 已改变的 `Date` 变体。
上游默认 serde 枚举会带类型标签，所以这里仅适配其 `Value`，用 `SerializeMap/SerializeSeq`
直接输出业务 JSON；不创建第二棵 JSON Value 树。对象 ID 索引保存借用，不深拷贝完整解析树。

公开接口参考：[flash-lso 0.7.0](https://docs.rs/flash-lso/0.7.0/flash_lso/amf3/read/struct.AMF3Decoder.html)、
[PyO3 0.30.1](https://docs.rs/pyo3/0.30.1/pyo3/)。
锁定依赖的原始版权/许可证保存在 [`licenses/native-amf`](../licenses/native-amf/README.md)，
包括发布包遗漏而从对应源码提交下载的 flash-lso LICENSE。

没有引入新 allocator、修改/分叉上游解析器、安装 maturin 或新编译器。
Reader 热点主要仍是既有原生 RPM/FFI 调用，Rust 不会消除这些调用；这条方向本轮不改，
也不修改本地私有 plugins。

## Windows 源码构建与运行

本轮目标明确为 Windows x64、`C:/Python313/python.exe` 的 CPython 3.13。
实际验证环境为 Python 3.13.2、rustc/cargo 1.100.0、`x86_64-pc-windows-msvc`，
复用已安装的 MSVC 链接器与 Python 开发库。不是多平台或旧 Python ABI 兼容方案。

在项目根目录运行：

```powershell
powershell -ExecutionPolicy Bypass -File tools/build_native_amf.ps1
.\run.bat
```

构建脚本使用 `cargo build --release --locked`，设置 `PYO3_PYTHON`、
`PYO3_BUILD_EXTENSION_MODULE=1`，将 `_macroflow_amf.pyd` 部署到既有 `.deps/`。
Cargo 下载缓存、目标和编译临时目录都在 `.tmp/native-amf-build/`，环境变量调用结束后恢复。
没有修改依赖清单或全局 Python/Cargo 缓存，也不会在每次启动时自动编译。
构建失败会停止，不使用旧慢解析器掩盖问题。

Rust 源码位于 `src/native/amf_tables/`，Python 接入位于
`src/macroflow/execution/collection_catalog.py`。日常仍用 `run.bat` 启动源码。
本轮没有修改 `MacroFlowStudio.spec`、`build.ps1`、`pack.ps1` 或启动入口；
没有构建新 EXE/ZIP，现有 EXE 不代表本轮源码。未来明确要求打包时需另验原生扩展的打包收集。

运行 Rust 单测时明确把产物留在任务临时目录：

```powershell
$env:CARGO_HOME = "$PWD/.tmp/native-amf-build/cargo-home"
$env:CARGO_TARGET_DIR = "$PWD/.tmp/native-amf-build/target"
$env:PYO3_PYTHON = 'C:/Python313/python.exe'
$env:TMP = "$PWD/.tmp/native-amf-build/tmp"
$env:TEMP = $env:TMP
Remove-Item Env:PYO3_BUILD_EXTENSION_MODULE -ErrorAction SilentlyContinue
cargo test --locked --manifest-path src/native/amf_tables/Cargo.toml
```

## 实测方法

只读取本机已有的两份经过文件名 MD5 与内容 SHA-256 验证的资源，不访问游戏进程，
不使用账户数据、不联网取资源、不录制流量。解包 AMF 大小分别为 22,799,144 和 43,102,328 字节。
当前流包含 bool/integer/double/string/array/object，匿名动态对象，没有实际对象引用读取；
但实现仍支持共享对象、字符串和 trait 引用，不能据此忽略协议引用。

冷测量每次新进程、独立派生缓存目录，调用真实 `load_catalog`，实际 spawn 子进程。
只用测量代理在真实 worker 发送结果前记录其自身 CPU/峰值；不替换解析逻辑。
父流程 wall 包括源验证、spawn/import、解包、原生解析/投影/JSON、派生缓存读写、
CollectionCatalog 构建和进程清理。总 CPU 为父计时差加 worker 自身 CPU；父/worker 峰值分别报告，
不是把两个不同时间的峰值相加冒充同时峰值。比较与参考文件读取发生在计时/峰值采样之后。
不与其它重型测量或编译并行，不把预热、下载或编译时间算作运行收益。

## 结果

### 原始热点与额外对照

原版独立单资源 AMF 解析合计 51.247721s wall / 48.78125s CPU。
其中 GC 1.153594s，仅 2.25%；双层 zlib 合计约 0.2371s、读取/哈希 0.0487s、
XOR 0.00423s、六表 JSON 0.0669s。热点是 Python AMF 解析，不是 GC 或磁盘。
带 marker 计数包装的 53.869s 有额外开销，不作为性能基线。

原型阶段的单进程、双资源等价 worker 生命周期对照为
**58.228375s wall / 55.78125s CPU / 1139.164MiB**。
它保持 Python 循环的对象存活行为：第二次读取返回前，前一份完整根对象仍存活；
但不是真实旧 `load_catalog` 的 spawn、缓存与父流程端到端基线，不能据它宣称生产路径快 20 倍。
另测主动提前释放完整根对象的纯 Python 改进为 **32.648531s / 31.75 CPU / 938.605MiB**。
这个更简单的 Python 优化也有价值，不能隐藏；它也是额外诊断对照，不替代严格旧端到端测量。

冻结原型两次完整流程（含原生模块导入）为 3.026246s / 2.574274s，
峰值 1153.332 / 1157.066MiB。全部原型重复样本范围 2.57–4.23s；
最慢样本对上述单进程等价生命周期对照也约快 13.8 倍。
共享笔记本计时存在波动，不把单次最快值当固定保证。

### 生产接入后的真实冷/温路径

| 工作负载 | wall 秒 | CPU 秒 | worker 峰值 MiB | 父进程峰值 MiB |
|---|---:|---:|---:|---:|
| 冷路径 1 | 2.806852 | 2.78125（父 0.109375 + 子 2.671875） | 1162.410 | 57.535 |
| 冷路径 2 | 2.976376 | 2.96875（父 0.140625 + 子 2.828125） | 1136.789 | 56.746 |
| 对应温缓存 1 | 0.0843435 | 0.078125 | 不启动子进程 | — |
| 对应温缓存 2 | 0.1125361 | 0.125 | 不启动子进程 | — |

这两次是初步生产样本，保留其实际数据，但不把 58.228375s 的原型对照当作它们的真实旧端到端基线。
温测两次均没有在父进程加载 `_macroflow_amf`，也没有创建解码子进程。
温缓存本来已经很快，不能拿它和冷解码混比。

### 主控严格旧/新端到端对照

候选冻结后，主控使用同一 `bench_compare_pipeline.py`，从 Git `be800434` 复制完整旧 catalog 模块，
在真实父/子流程调用对应版本的 `load_catalog`，实际 spawn worker、隔离冷缓存；不是只在父进程
替换函数却让子进程仍运行新实现。源指纹保存在 `strict-baseline-source.json`。
独占执行顺序为 **baseline 1 → native 1 → native 2 → baseline 2**：

| 顺序与版本 | 冷 wall 秒 | 父+worker CPU 秒 | worker 峰值 MiB | 父进程峰值 MiB | 随后温缓存 wall 秒 |
|---|---:|---:|---:|---:|---:|
| 1：旧 baseline 1 | 44.2444165 | 42.34375 | 1266.191406 | 53.957031 | 0.1088424 |
| 2：新 native 1 | 2.6682626 | 2.6875 | 1162.667969 | 57.578125 | 0.0741065 |
| 3：新 native 2 | 2.8422953 | 2.734375 | 1158.816406 | 57.488281 | 0.1057351 |
| 4：旧 baseline 2 | 26.9261581 | 26.65625 | 1265.710938 | 57.605469 | 0.0741456 |

按同编号配对，新路径分别快 **16.58 倍 / 9.47 倍**，worker 峰值分别降低 **8.18% / 8.45%**。
父进程峰值独立列出，不把父/子峰值相加冒充同一时刻总峰值。
两次旧基线波动很大，原因尚未确定；保留全部样本，不挑选较慢旧样本夸大收益。
四次温缓存为 74–109ms，均未 spawn 解码子进程，也未在父进程导入原生模块。

四份缓存由 reviewer 独立校验为完全相同的 **3,754,640 字节**，SHA-256 均为
`64B93DE9E078793E7125CA6CEBC754FCFD32760ADE82A02A797831665AB975CF`。
六表、source、最终 favorites/directories/classifications 的字段、类型与顺序也全部等价。
完整样本在 `.tmp/native-perf-20261129/production/strict-*-result.json`，
配对结果在 `strict-comparison.json`。这些严格测量替代原型等价生命周期对照，作为生产加速结论依据。

**独立单资源内存明显增加，因此不要把扩展推广到完整资源读取工具。**

| 独立资源进程 | 原 Python 峰值 MiB | 原型 native 峰值 MiB（两次） | native wall 秒 / CPU 秒（两次） |
|---|---:|---|---|
| GameData | 506.20 | 778.449 / 778.305（约 +54%） | 2.002106 / 1.796875；1.519524 / 1.5 |
| GameDataOther | 924.70 | 1147.859 / 1147.168（约 +24%） | 2.267090 / 2.21875；1.914989 / 1.890625 |

这些独立样本来自冻结原型，不冒充生产路径测量。上游 `Value` 在本目标为 104 字节、
`Element` 为 128 字节；宽内联枚举和对象 ID 索引可能解释额外内存，未通过 allocator/profile
进一步拆分证明每一项。没有为追指标变更解析语义或引入新 allocator。

### 数据一致性

两次生产冷/温流程均逐节点比较了六表的完整值、JSON int/float 类型、字典键顺序、列表顺序、
源 SHA-256 映射，以及最终 favorites/directories/classifications；全部一致。
参照的原 Py3AMF 六表还与既有提取参考完整一致。没有只比较行数或数值相等而忽略类型。
数据、解码参考和测量脚本仅留本地 `.tmp/`，不提交真实游戏配置或个人数据。

## 验证记录与失败

日志统一为 `.tmp/test-logs/native-perf-production-*.log`；局部诊断与 SHA 清单在
`.tmp/native-perf-20261129/production/`。

- 接入前 RED：两个新生产测试均按预期失败，明确发现冷 worker 仍调用完整 Python decoder，
  且缺少 native 构建提示；`native-perf-production-red.log`，退出 1。没有修改断言使其变绿。
- 接入后 `cargo test --locked --manifest-path src/native/amf_tables/Cargo.toml`：9 项通过，退出 0。
  覆盖有符号整数边界、bool/Unicode/空集合、sealed/null、共享 object/string/trait 引用、混合数组、
  截断/非法/尾随字节、循环、非 JSON 值和 typed root。
- `powershell -ExecutionPolicy Bypass -File tools/build_native_amf.ps1`：真实 release 构建并部署成功。
  首次生产 release 编译 28.23s，后续无改动复核 0.16s；编译时间单列，不包含在加速指标中。
- 下列显式相关 headless 命令：116 项，0 失败，1 项真实窗口测试按既有规则跳过，退出 0。
- 对同一模块列表运行 `tools/dev_check.py related`：导入契约、相关测试、源码 compile 三阶段均退出 0。
  其中测试阶段 141 项、0 失败、1 跳过。
- `cargo fmt --check --manifest-path src/native/amf_tables/Cargo.toml`：当前 toolchain 缺少 rustfmt，
  退出 1；没有安装组件，不声称格式检查通过。
- 原型阶段的 RED、typed-root 回归失败、一次重复 stub 编译失败、一次诊断脚本依赖路径错误、
  所有后续 GREEN 与测量均保留在本地原型报告/日志；不把它们改写成从未发生。

```powershell
$env:PYTHONPATH = "$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY = "$PWD/.tmp/hypothesis"
& C:/Python313/python.exe tests/run_headless.py tests.test_collection_native_amf tests.test_collection_catalog tests.test_collection_resources tests.test_collection_client tests.test_collection_service tests.test_collection_requests tests.test_collection_ui_binding tests.test_collection_vouchers_ui
& C:/Python313/python.exe tools/dev_check.py related tests.test_collection_native_amf tests.test_collection_catalog tests.test_collection_resources tests.test_collection_client tests.test_collection_service tests.test_collection_requests tests.test_collection_ui_binding tests.test_collection_vouchers_ui
```

覆盖冷双资源、温缓存不导入 native、缺模块提示且无回退、源哈希/源绑定/派生来源不符、
格式失败不发布、缺表不发布、取消与子进程清理，以及完整 API 不缩表。
原账户请求、未确认操作、日志与 UI 业务未改变。

### 主控全量与有界差异诊断

冻结后主控实际运行新的全量 headless：**8772 项，513.304s，72 failures、151 errors、
278 skipped，10 次进程边界拦截，退出 1**，日志 `.tmp/test-logs/native-perf-full.log`。
上一轮是 8761 项、72 failures、151 errors、278 skipped、9 次边界拦截。
失败总数相同不代表失败身份相同；`full-comparison.json` 的逐项差异为：

- 新出现 `tests.test_native_crash_report.NativeCrashReportTests.test_success_leaves_valid_json_and_no_empty_crash_log`
  失败：cli-clean 返回 0 且 JSON 正确，但残留 crash log。
- 旧 `tests.test_adventure_workflow_timeout.AdventureWorkflowTimeoutTests.test_automatic_workflow_handoff_keeps_the_used_lobby_replay`
  失败在本次没有出现。

只读有界诊断保留原 headless 守卫及原断言，按 candidate/baseline/candidate/baseline 做了四次
真实 CLI 子进程探针。两模式同样导入并观察 collection；baseline 在子进程内实际执行 Git 旧模块，
不是父进程替换冒充旧实现。四次均通过、返回有效 JSON、没有残留日志；观察到 collection
目标函数调用均为 0、native 未加载。因此全量新增失败没有在这些小探针中复现，
**原因仍未确认，不能归为历史问题**。原全量残留报告所在临时目录已被测试清理，内容无法恢复；
探针 stdout/stderr/trace 已保留，不杜撰缺失报告内容。相同导入的观察也可能改变时序，
不据此排除全量上下文中的问题。

两份完整日志共有的七个 guard 失败 owner 经定向复跑：**7 项、7 failures、7 次拦截**，
每个 owner 一次；只读 profile 保存了 active test、线程和完整调用栈，没有弱化守卫。
这只解释这七个失败；全量 10 对 9 的额外拦截归属仍未确认。
诊断见 `.tmp/native-perf-20261129/production/delta-diagnosis/REPORT.md`，
日志 `.tmp/test-logs/native-perf-delta-*.log`。未修复范围外失败，不宣称全仓库绿色。

## 适用限制与尚未验收

这是有进程隔离的六表 JSON 投影，不是保留 AMF 对象身份的通用对象图 API。
共享引用按 JSON 值展开；循环、非有限浮点、undefined、typed/custom 等没有受支持的普通 JSON
表示时明确报错，不 stringify 或静默丢字段。未知类型仍由上游解析，不新造私有协议子集。
上游递归 decoder 未对任意对抗深度、无限内存消耗或每种 AMF 组合做硬化；有限 fixture
通过不等于完整 fuzz 安全。生产保留现有子进程隔离及异常退出检测。

新的全量及其新增/消失失败、未确认的边界差异已如上记录。独立 reviewer 的最终结论由主控单独交付；
实现者不自行批准候选。不能因为相关检查为绿就宣称全仓库通过，也不能把未确认的新失败归为历史问题。
未做可见 GUI、截图、真实游戏进程、真实输入、证书/代理修改、新 EXE/ZIP 或打包收集验收。
没有推送；本阶段由实现者交回证据，不自行批准或提交。
