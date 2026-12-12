# 保存图片 CLI：现状测量证据（2026-12-03）

## 结论与捕获范围

**没有优化或新旧 A/B。** 五个 fresh guarded children，各按同一顺序执行全部 10 case，共 **50 次未 profile 完整 CLI 调用**。真实保存图片检测中位数 **141.2819 ms**；原 OpenCV 检测实现保留，不引入复杂 cache 或速度承诺。

[紧凑 JSON](all-scope-saved-image-20261203.json) SHA-256：`e64f2c48f7a096e3410bb3b8031a66b441fee192921053f92eac742110d87207`。它逐字段保留原 summary：50 原始样本、10 case 完整 status/stdout/stderr、107 source / 8 input manifest、2 原图副本记录、全部 profile 归因与原始 artifact/log SHA；完整原始批次与 `.prof` 留在 `.tmp/all-scope/saved-image-profile/`。不是最新 HEAD 的复测。

捕获环境：Python 3.13.2、OpenCV 4.10.0、numpy 2.3.5、psutil 7.2.2。依赖版本、dirty 工作树及 scratch probe 不是干净 Git checkout 单独可精确重建的环境；按捕获 SHA 限定，不刷新旧 manifest 迁就后续其他源码修改。

## 输入、原链与边界

- 真实只读副本：`images/全屏/全屏_专家.png`，1920×1080 / 1,725,090 B；`images/部分/专家.png`，26×14 / 374 B。两原件与副本在测量汇总时 SHA 相同；原字节 SHA/路径在 JSON，后续 live 图像可能改变，不推断其未来状态。
- 真实 `.98/--all` 命中 `(1239,622,26,14)`、`(1094,646,26,14)`，按 y/x 阅读顺序；完整 score 与 JSON 文本未取整。其余为明确标记的非平坦 RNG37 合成图：best/all/ROI/miss/scale2/scale0.5，以及三种合法错误状态；fixture 生成/PNG 编码在独立准备 child，不在检测 timer 内。
- 执行真实 `runpy.run_module("macroflow.cli", run_name="__main__")`：保留 native_crash_report → argparse/main → _run_command → _detect_image → load_image/fromfile/imdecode → resize/crop/matchTemplate/minMaxLoc → 原排序/JSON print。未复制 handler 或 fake 检测逻辑。
- 唯一应用 runtime seam：临时 `storage.BASE_DIR` 指向本任务 `native-diagnostics/<tag>`，真实诊断日志仍创建/关闭/清理，仅落在 scratch；所有业务图像参数是绝对冻结路径。每个 case 的 Python-level JSON/INI/TOML/YAML 隐式应用配置读取为空；未以任务内配置替代真实配置读取。
- 原 Qt/Tk/mss guarded runner 保留；额外拒绝诊断目录外的写/文件变更、socket/process，以及 capture/OCR engine/SendInput/SetWindowsHookExW 入口。guard attempts=0；诊断目录内允许的真实写/清理不是“零写入”。该 audit 是 Python 应用事件边界，不是全部 native OS syscall 监控。
- 固定 PYTHONPATH/PYTHONIOENCODING 与 PYTHONDONTWRITEBYTECODE=1（已有 pyc 可读、无新 pyc 写）。原 guard 已 preload cv2/numpy/core.ocr/PySide；runpy 每次重建 CLI namespace，后续 dependency caches/allocator/文件 cache 已变暖。**不是裸冷 CLI/import/应用启动。**
- stdout/stderr 采用 StringIO 捕获：真实序列化/print 已计入，OS console delivery 未测。parent wall 仅归整个 10-case child batch，含解释器/guard/unittest/setup/hash/report/exit，不拆给单命令 startup。

## 未 profile baseline：每行五个原值均在 JSON

| case | status / matches | wall 中位 ms |
|---|---|---:|
| stored_pair | 0 / 2 matches | 141.2819 |
| synthetic_best | 0 / 1 matches | 30.2601 |
| synthetic_all | 0 / 2 matches | 29.9868 |
| synthetic_roi | 0 / 1 matches | 16.8347 |
| synthetic_miss | 0 / 0 matches | 16.4028 |
| synthetic_scale2 | 0 / 1 matches | 17.2944 |
| synthetic_scale05 | 0 / 1 matches | 29.4275 |
| invalid_threshold | 2 / 空 stdout / 明确 stderr | 11.3466 |
| outside_roi | 2 / 空 stdout / 明确 stderr | 15.8220 |
| flat_template | 2 / 空 stdout / 明确 stderr | 15.8429 |

五个 parent whole-batch wall 为 1155.815 / 1135.684 / 1163.003 / 1152.735 / 1198.845 ms，主控 quiet 窗口总计约 5.812 s；普通 OS 调度仍有干扰。不同输入/ROI/命中数及错误快路径不是等价优化对照；35 次成功、15 次预期 status2 全部保留。

50 个原始 wall_ns/cpu_ns、memory before/after、peak_wset、dependency 状态、读/诊断事件计数与完整结果 digest 未删改。CPU 约 15.625 ms 记账粒度及零样本不表示零 CPU；RSS/peak 是含 guard/import/cache/先前 case 的整个 child，peak_wset 为累计进程 peak，不是 operation allocation/peak，负/零 delta 保留。

## 独立 cProfile：归因而非 baseline

| 真实 stored_pair 阶段 | calls | profiled 累计 ms |
|---|---:|---:|
| 完整 command / main / _detect_image | 1 | 187.941 / 182.586 / 131.727（嵌套，勿相加） |
| native matchTemplate | 1 | 97.331 |
| load_image / native imdecode | 2 | 26.345 / 25.150（嵌套） |
| native minMaxLoc | 3 | 4.099 |
| crop / JSON dumps | 1 | 0.004 / 0.051 |

另有只包一个 stored_pair 的 outer guarded-startup profile：1294.277 ms，含完整 guard/PySide/unittest/probe，combined _find_and_load 521 calls / 717.569 ms。这不是 CLI-only import/startup；不与 parent batch 或内层样本相减造启动时间。profile1 是准备版本，正式同源 profile2 与五个 baseline 的源 manifest 相同，旧资料仍保留。

真实 handler 主要成本在 native 匹配/解码；没有足够的 Python 检测热点支持重写 OpenCV 算法。通用 parser/entrypoint 成本另有观察，但本阶段未证明其可安全消除，不重复宣称历史 lazy-import 优化。复用官方 [OpenCV 4.10 matching](https://docs.opencv.org/4.10.0/d4/dc6/tutorial_py_template_matching.html)、[imdecode](https://docs.opencv.org/4.10.0/d4/da8/group__imgcodecs.html) 与 [Python cProfile](https://docs.python.org/3.13/library/profile.html)，无新依赖。

## 最小证据复核（仅 stdlib，不重测/读未来 live 原件）

在项目根目录运行 Python；需原 scratch snapshot。原始 manifest/path/SHA 全保留，source hash 不以当前工作树重新替换。

```python
import hashlib, json
from pathlib import Path
load = lambda p: json.loads(Path(p).read_text(encoding='utf-8'))
sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
d = load('docs/performance/all-scope-saved-image-20261203.json')
p = d['export_provenance']; assert sha(p['raw_summary_path']) == p['raw_summary_sha256']
s = load(p['raw_summary_path']); assert d['evidence'] == s
assert sum(len(r['samples']) for r in s['baseline_runs']) == 50
assert (len(s['source_sha256']), len(s['inputs']['input_sha256'])) == (107, 8)
for r in s['baseline_runs']:
    raw = load(Path('.tmp/all-scope/saved-image-profile') / (r['tag'] + '.json'))
    assert raw['samples'] == r['samples'] and raw['outputs'] == s['full_captured_outputs']
    assert json.dumps(raw['outputs'], ensure_ascii=False) == json.dumps(s['full_captured_outputs'], ensure_ascii=False)
for k in ('artifact_sha256', 'log_sha256'):
    for path, h in s[k].items(): assert sha(path) == h
print('50 original samples and complete captured evidence verified')
```

实际采样入口：`C:/Python313/python.exe .tmp/all-scope/saved-image-profile/run_baselines.py`，由其启动五个原 `tests/run_headless.py saved_image_probe.SavedImageProbe.test_run`；每 child 1 test OK、10 case、guard0。报告此处不重新执行它。此次只执行上面原生数据等价/原 artifact hash 校验与文档检查；未跑产品 tests/compile/build、profile 或测量，未修改 matrix/product/tests，未 commit。
