# 游戏入口导入与启动前检查

用户已确认 `.tmp/game-entry/blueprint.png`，并明确路径必须通过Windows原生文件/文件夹选择器选取，不提供路径输入框。范围只包括现有4399微端入口归一化及启动前检查。

1. 新增只读入口检查服务：解析文件/目录/lnk，读取PE架构、校验现有微端结构、复用进程冲突探针。不启动程序，不调用有缓存副作用的prepare_login。
2. 共用launch_account在账号/缓存副作用前重新检查；明确配置目录不静默回退到其他安装。原区服/账号/私有桌面启动协议保持。
3. 原生QFileDialog导入菜单与异步检查弹窗，路径只读可复制，取消/过期回调隔离，检查通过后确认保存；保存失败恢复原设置。
4. TDD先RED后GREEN，覆盖真实PE、受控真实COM快捷方式、错误路径、无副作用、登录前失败、picker取消/原生选项、状态生命周期和保存失败。更新旧测试的假PE夹具而非绕过校验。
5. 后台tools/dev_check.py相关回归与编译，日志.tmp/test-logs；不启动可见/离屏UI或游戏。不提交不推送，交协调者安排独立验收。

复用：既有pywin32 Shell COM、Thread/Qt queued signal、目录检测、_running_probe、存储原子保存。已核对Microsoft Shell Links和IShellLink文档，不增加依赖。
