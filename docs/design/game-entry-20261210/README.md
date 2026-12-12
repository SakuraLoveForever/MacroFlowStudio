# 游戏入口导入与启动前检查

状态：用户确认蓝图，并补充要求使用文件资源管理器选择路径。下图为批准设计，不是运行截图。

![批准蓝图](blueprint.png)

## 操作

- 账号中心原“更改目录”升级为“导入入口”：两个菜单分别调用Windows原生文件选择器（`.exe` / `.lnk`）和文件夹选择器，不提供手动路径输入框，也不禁用Qt原生对话框。
- 候选先检查，确认“使用此入口”才保存；确认时重新检查，不复用陈旧绿色结果。取消、检查失败、保存异常均不覆盖原环境。
- “启动前检查”对已配置目录做只读检查，不保存、不登录。
- 来源、实际目标、安装目录、启动组件/架构是可选择复制的只读标签；账号编辑器原来的账号/密码输入框仍保留。
- 检查在线程执行，通过queued信号回主线程显示。重复点击被禁用，关闭/过期结果不会更新或保存；文件选择取消没有副作用。字体放大与窄桌面窗口使用正文滚动和现有FlowLayout换行，不改变启动尺寸。

## 共用启动路径

`SSJJAccountVault.launch_account` 在读账号/修改登录缓存前运行同一只读检查，覆盖账号页以及脚本/多任务的账号直登动作，保留原私有桌面、区服URL、缓存切换与启动参数。

只保存原有 `ssjj_game_dir` 根目录设置，不创建第二套游戏路径配置。使用原context/save_app_settings原子写盘路径；失败恢复该设置的原内存值。

## 复用与明确边界

- 复用项目已有pywin32 Shell COM：IPersistFile.Load只读加载，GetPath/GetArguments/GetWorkingDirectory读取信息；CoInitializeEx/CoUninitialize在调用线程成对使用。不调用Resolve、ShellExecute、Save，不执行选中的快捷方式或附加参数。
- 最小闭环是现有4399微端登录链路的安装结构；接受安装根目录、根目录中的WDlauncher.exe、MicroClient64/MicroClient.exe或指向这些程序的lnk。MicroClient启动不要求原链路未使用的WDlauncher存在，也不强制启动器和微端同位数。
- 读取PE签名、COFF machine与可执行标记报告组件架构，不按MicroClient64目录名称猜测位数。无效PE、未知EXE目标、URL/Steam协议入口、错误目录明确阻断；显式选错的路径不会被其他安装目录静默替代。
- 安装结构校验不是发行平台来源鉴定、数字签名认证、完整依赖可用性保证或实机登录成功证明。没有新增其他平台适配器，不宣称可启动Steam/台服。没有根据模糊目录名猜平台。
- 只读检查不调用有副作用的prepare_login，不清缓存、不切账号、不解密凭据、不启动游戏、不安装补丁、不加载第三方DLL。进程冲突复用vault现有probe；账号与区服在真实登录时继续沿用原验证。
- 检查通过到执行之间仍可能有文件/进程变化；真实登录每次重查，不承诺操作系统层面的原子“检查并启动”。

## 参考与验证

采用已有依赖与原生能力，不安装新工具。参考[Microsoft Shell Links](https://learn.microsoft.com/en-us/windows/win32/shell/links)和[IShellLinkW::GetPath](https://learn.microsoft.com/en-us/windows/win32/api/shobjidl_core/nf-shobjidl_core-ishelllinkw-getpath)。既有pywin32维护/许可调查见[研究报告](../../research/2026-12-10-new-tool-packages.md)。不复制候选工具的EXE/DLL。

新增后台回归包含真实磁盘PE、真实临时COM快捷方式(主线程与worker，不执行目标)、坏快捷方式COM清理、错误目录不回退、检查无写入、文件删除后确认失败、保存异常回滚、原生picker取消/选择、线程异常/重复/过期/关闭隔离。旧账号与私有桌面测试仅将b'MZ'假程序替换为合法架构头夹具，保留原行为断言。

未创建可见或离屏GUI，未注入桌面输入、未运行游戏。Qt构造测试的跳过不代表界面视觉验收；后台检查只证明允许范围内的逻辑与边界。
