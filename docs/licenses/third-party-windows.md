# Windows 发行版第三方许可说明

本软件使用 Qt 6.12.0、Qt for Python（PySide6 Essentials 和 Shiboken6 6.12.0）和 pynput 1.8.2。安装向导从 PyPI 下载这些项目发布的 wheel，并在校验文件后安装。第三方组件适用其各自的许可条件，GNU LGPL 3.0 和 GNU GPL 3.0 许可正文随包提供。

- [Qt 6.12.0 源码与许可](https://code.qt.io/cgit/qt/qtbase.git/tree/?h=v6.12.0)
- [Qt for Python 6.12.0 源码与许可](https://code.qt.io/cgit/pyside/pyside-setup.git/tree/?h=v6.12.0)
- [pynput 1.8.2 源码与许可](https://github.com/moses-palmer/pynput/tree/v1.8.2)

关闭软件后，可以用接口兼容的 Windows x64 版本替换 `_internal` 中的 Qt DLL、PySide6 / Shiboken6 扩展和 `pynput` 库文件。替换时保持目录结构，并使用与应用附带的 Python 3.13 运行时兼容的扩展。允许按照相应许可证修改这些组件并为调试其修改而逆向分析。

RapidOCR 和 ONNX Runtime 等离线识别组件的许可和依赖清单位于 `rapidocr_ocr`。Qt FlowLayout 示例代码的许可见 `qt-flowlayout-BSD-3-Clause.txt`。

## 原生 Qt 源码迁移状态（2026-12-05）

当前源码运行入口仍为 `run.bat`；Qt 依赖清单仅保留 PySide6 Essentials 与 Shiboken6 6.12.0。第三方控件依赖及其专用间接依赖已从该清单移除，现有 `.deps` 安装目录保持原状。源码使用项目原生控件与已获批准的 MIT Tabler 图标，来源见 `src/macroflow/ui/assets/tabler/SOURCES.json`。

这是源码依赖事实，不是对已有 EXE、ZIP、安装器或其附带资源的许可结论。本轮没有构建、解包或替换发行产物；原有 `dist` / `Release` 不代表本次源码状态。未来新发行仍须独立核查实际收集文件、Qt/PySide6/Shiboken6/pynput 等适用许可与替换条件，GNU LGPL/GPL 正文和其他现有许可说明继续保留。
