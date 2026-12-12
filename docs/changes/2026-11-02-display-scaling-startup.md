# 修复工作流启动时拒绝合法的低档缩放

用户报告启动分辨率/缩放无法执行、工作流前几步停止。最近实际运行日志显示
两个独立问题：

- `logs/2026-11-02/MacroFlow_20-33-44-374_2040.log`：20:34 首次设置
  1920×1080、100% 后未通过读回确认，再次启动立即报告无法切换到 100%。
- `logs/2026-11-02/MacroFlow_22-35-03-803_15840.log`：22:35 多次因同一缩放
  错误停止，尚未执行第一行；22:36 的另一次运行进入第一行并完成选服请求后，
  又在 22:36:29 报桌面归属读取失败。后一条不是缩放失败，也不是已确认的关闭
  游戏请求，不能合并归因。

## 确定的缩放缺陷

`wininput._display_scale_info` 将 `min_index` 用作推荐值的数组索引，却同时
用作当前值的下限。这拒绝了最低允许值与推荐值之间的合法当前缩放。
例如推荐 200% 的屏幕使用 100% 时，GET 返回 minRel=-4、curRel=-4、maxRel=2，
原代码错误返回 None；随后设置函数也因读不到合法当前状态而直接拒绝发请求。

修复为分别验证最低值、推荐值、最高值有序且不越界，以及当前值位于最低值至
最高值之间。设置仍以推荐档位为相对基准；没有放宽不合法数据、移除启动前读回
屏障或在设置失败时继续执行工作流。

只读原生查询结果保存在 `.tmp/display-startup-audit/readonly-state.json`：
DISPLAY1 当时为 2520×1680、90 Hz，GET 返回 minRel=-4、curRel=0、maxRel=2，
即当前/推荐 200%、最低 100%、最高 250%；DISPLAY2 为 1920×1080、165 Hz、100%。
没有对当前桌面发送分辨率或缩放写入，也不将这些查询当成历史故障时刻的状态。

## 验证

- 新增 `tests/test_display_scaling_relative.py`，原实现 5 failed、2 passed：
  100/125/150/175% 四个合法低档读取失败，设置 100% 被拒绝。日志
  `.tmp/test-logs/display-relative-before.log`。
- 最终相关 34 passed、9 subtests passed，退出码 0，覆盖底层数据解码、设置
  相对档位、固定执行显示器及两种启动确认屏障。日志
  `.tmp/test-logs/display-relative-focused.log`；两个 Python 文件编译通过。
- 独立只读复查未发现实质问题。未启动或操作可见软件、未实际修改桌面显示、
  未打包、未推送。
- 最终全量 167 failed、3730 passed、1056 subtests passed、26 warnings，退出码 1；
  日志 `.tmp/test-logs/display-relative-project-final.log` 和同名 `.exit.txt`。
  与 `037393c` 验证基线逐项比较，失败测试标识新增、消失均为 0，报告
  `.tmp/display-startup-audit/full-comparison.json`。不能表述为全量通过。
  本轮没有发生摘要后的原生崩溃，既有间歇性 Qt 退出异常仍未解决。

## 桌面归属错误仍待核实

上述历史日志将桌面读取的 Win32 错误统一替换为提示并隐藏原错误，无法确定
22:36:29 的具体 API 或错误码。本轮只读观察到的若干 GetThreadDesktop 错误 6
已由现有代码略过，不足以解释这次停止；可读的游戏 GUI 线程均属于 Default。
此修复没有删除实例归属检查或猜测接管未确认的私有桌面，不能声称后一故障已修复。

已运行的源码进程不会自动加载磁盘上的函数修改，交付后通过根目录 run.bat
重新启动 MacroFlow 才会使用修复后的实现；无需生成 exe。

### 后续桌面绑定核对

- 对当前已打开大厅（PID 25996）连续执行 100 次真实 `AdventureRecovery.bind`，
  全部识别为 Default 桌面，检查结束进程仍在运行。仅查询进程元数据和桌面名称；
  保护检查禁止启动、结束进程、创建和切换桌面。脚本和报告为
  `.tmp/display-startup-audit/probe_bind.py`、`bind-readonly.json`，退出码 0。
  这不能还原 22:36:29 的瞬时错误，也不证明后续插件已完成实机闭环。
- 修复错误信息丢失：保留原生异常链，在提示中列出 PID、TID、实际失败的
  `GetThreadDesktop` / `GetUserObjectInformation` 和 Win32 错误码。
  不改变拒绝接管未知桌面的行为，不新增关闭、迁移或重启游戏的动作。
- `tests/test_desktop_probe_errors.py` 的两个原生 API 失败子场景修改前均失败，
  日志 `.tmp/test-logs/desktop-probe-errors-before.log`。相关 144 passed、
  61 subtests passed，退出码 0；覆盖绑定、复用、选服及清理，日志
  `.tmp/test-logs/desktop-probe-errors-focused.log`。这些结果证明诊断缺失已修复，
  不能将本次修改称为已修复历史桌面归属中断。
- 生产代码修改后的完整后台测试为 167 failed、3731 passed、1058 subtests passed、
  27 warnings，258.24 秒，真实退出码 1；日志
  `.tmp/test-logs/desktop-probe-errors-project-final.log` 和同名 `.exit.txt`。
  对比前次完整运行的全部 FAILED/SUBFAILED 测试标识，新增、消失均为 0，报告
  `.tmp/display-startup-audit/desktop-probe-full-comparison.json`。本次仍出现原生
  access violation 诊断输出，之后测试继续至摘要并以 1 结束；不能声称全量通过
  或既有原生异常已解决。新增的流程级 DPI 用例稍后单独验证，未包含在本次全量中。

### 缩放与真实工作流启动屏障的联动回归

- Git 历史确认 `a09ddb9` 已包含推荐档位与最低档位混用的解码缺陷；`d52994b`
  将设置失败从提示后继续改为停止，再加读回确认，使该缺陷阻断第一行。
  不能把“新增了严格确认”本身当作端到端正确的证明。
- 新增 `tests/test_workflow_native_dpi.py`，实际经过 `run_workflow`、播放器启动
  显示动作和缩放读写函数，仅模拟 Win32 数据和模块动作。屏幕推荐 200%，
  分别从 200%、125%、100% 开始；要求任何一行开始前已达到 100%，随后依次
  调度 1 至 8 行。已是 100% 时不得多发设置请求。
- 将 `d616ae0` 之前的原始解码函数加载到独立验证进程，同一回归三个场景全部
  失败：200% 切到 100% 后无法确认，另外两个场景拒绝设置且均未进入第一行。
  日志 `.tmp/test-logs/workflow-native-dpi-before.log`（3 failed、退出码 1）。
  修复版本的显示相关 35 passed、12 subtests passed、退出码 0，日志
  `.tmp/test-logs/workflow-native-dpi-focused.log`；输入/输出摘要另保存在
  `.tmp/display-startup-audit/workflow-native-repro.json`。
- 最后将桌面诊断、绑定、选服、后台动作及显示相关用例合并运行，179 passed、
  73 subtests passed、退出码 0，日志
  `.tmp/test-logs/workflow-startup-followup-focused.log`；编译检查通过。
  此次只补充回归测试，没有再次修改生产实现，因此未重复前述全量。
- 测试证明启动显示屏障与行调度正确衔接，不等于 8 行插件真实游戏操作全部
  完成，也不解决历史桌面权限错误。两份用户原有测试修改的 SHA-256 未变，
  未加入提交；未操作可见界面、改变真实显示设置、构建打包或推送。
