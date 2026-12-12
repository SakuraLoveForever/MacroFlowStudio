# OCR 预加载导致空闲 CPU 高占用

## 定位

2026-10-26，用户报告运行 MacroFlow 后 CPU 100%。只读采样已运行进程 PID 10444：进程占用约 579% CPU（psutil 按单核 100% 计），107 个线程，其中 13 个原生线程持续消耗 CPU。Python 主线程采样处于 Tk mainloop 等待，并未发现贴边动画的忙循环。

OCR 启动预加载创建检测、方向分类、识别三个 ONNX Runtime session。项目未指定推理线程数；已安装 RapidOCR 的 `_init_sess_opts` 保留 Runtime 默认值，后者会创建覆盖物理核心的线程池。官方说明见 [ONNX Runtime thread management](https://onnxruntime.ai/docs/performance/tune-performance/threading.html)。本机实验确认在不执行识别时这些原生线程仍消耗大量 CPU。

## 独立后台复现与验证

使用与 run.bat 相同的 Python 3.13 和 .deps；只加载本地模型、生成测试文字数组，不启动应用、不调用抓屏或界面操作。

| 设置 | 加载后空闲 3 秒的 CPU 时间 | 测试文字识别 |
| --- | ---: | --- |
| 原配置（默认线程池） | 9.031 秒 | 本轮仅测空闲资源消耗 |
| intra-op=2、inter-op=1 | 0.578 秒 | `MacroFlow 123`，约 111 ms |
| intra-op=1、inter-op=1 | 0.000 秒 | `MacroFlow 123`，约 105 ms |

CPU 时间为进程 user+system 时间增量；多线程可超过实际经过时间。不同轮次有系统负载差异，数字不是所有机器的性能保证，也不代表活动工作流的总 CPU 用量。

## 修复

在现有 RapidOCR params 中明确设置 `EngineConfig.onnxruntime.intra_op_num_threads=1` 和 `inter_op_num_threads=1`，三个模型均在调用线程上推理，不创建各自覆盖全部核心的工作池。无需增加依赖或改变 OCR 模型、识别阈值、执行间隔。

回归测试检查初始化边界传入的线程配置，删除配置即可复现失败。实际 Runtime 验证还读取三个 session 的 `get_session_options()`，确认它们的 intra/inter 均为 1；识别前后各空闲 3 秒，CPU 时间均为 0。

当前运行进程不会热更新已创建的模型 session；通过 run.bat 重启后生效。本次不关闭用户正在运行的工作流，不构建 exe 或 ZIP。
