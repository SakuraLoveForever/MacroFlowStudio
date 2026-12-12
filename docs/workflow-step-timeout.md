# 工作流步骤时限

普通脚本、内联动作和模块步骤可以设置独立的执行时限。JSON 工作流在相应行填写 `timeout_seconds`，Python 工作流可通过 `script`、`module` 或 `action` 的 `step_options` 设置。时限单位是秒，支持小数。省略或设为 0 时使用原有运行方式。插件和全局模块没有独立步骤时限。在编辑器中将有限时的行改为这两种类型时，原时限会被移除。

```python
from macroflow.workflow_code import action, script, workflow


def build_workflow():
    return workflow(
        script("准备文件.py", repeats=3, timeout_seconds=60),
        action("delay", ms=100, step_options={"timeout_seconds": 2}),
    )
```

例中的 60 秒由该行所有重复及重复间隔共享。开始前的 `before_ms` 等待和用户暂停不占用时限。分段循环或重跑重新进入该行时，从新的时限开始计时。

时限到达后，播放器在执行检查点或记录重复成功前结束该行。已完成的次数继续扣减，超时的那次和未执行的次数留在工作流中。Python 脚本子进程收尾后再继续下一行。行超时会写日志，整轮结束时报告超时行号，命令行返回 1。命令行的 `--timeout` 仍限制整轮，F12 仍停止整轮。

进程内同步原生调用要等到返回才会进入下一个检查点。独立定时插件已接管播放器时先完成插件，再判断原步骤是否超时。原有执行或收尾异常继续走原有失败处理。
