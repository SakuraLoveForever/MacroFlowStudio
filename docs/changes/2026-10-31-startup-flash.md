# 启动圆环期间反复闪窗修复

根因：共享PageHeader先创建无父对象的QLabel副标题，再调用setVisible(True)，最后才由布局设置父对象。Qt会在此期间将它作为独立顶层窗口显示，随后因重新挂到页面而隐藏。启动圆环显示时连续构建多个页面，反复触发这一过程。

修复：副标题创建时直接指定words为父对象，再应用已有的显示条件。保留圆环、页面尺寸、布局、文字和隐藏空副标题的行为，不隐藏整个应用或屏蔽所有启动事件。

后台事件回归：修改前捕获7个QLabel/PageSubtitle顶层Show事件，修改后为0；隐藏页面中的副标题更新也不创建独立窗口，非空/空副标题的显示状态保持正确。测试使用offscreen和Qt事件记录，没有启动软件主界面、截图或进行可见操作。

验证：10项启动相关测试通过。扩展检查55项，52项通过，另2个失败和1个错误均已在修改前HEAD源码复现，涉及旧响应式布局断言、已删除的path_label和模块列表测试替身缺少_view_for，未混入本次修复。compileall、git diff --check通过。

全量发现范围核查运行至1677项，在既有播放器等待测试处受60秒保护中断；记录11个失败、46个错误，全部属于此前复现的基线集合。不能宣称全量通过。

日志位于.tmp/test-logs/startup-flash-red.log、startup-flash-targeted.log、startup-flash-targeted-final.log、startup-flash-baseline.log、startup-flash-interaction-baseline.log、startup-flash-full.log和startup-flash-full-audit.json。通过run.bat重新启动源码生效；未构建、打包或推送。
