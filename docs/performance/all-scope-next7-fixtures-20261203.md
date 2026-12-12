# Next7：脚本全局检测与原生到达协议 fixture（2026-12-03）

## 范围、复用与 RED

只改 `tests/test_qt_script_globals.py`、`tests/test_ssjj_challenge_weapon_skill.py`、`tests/test_node_route_confirmed_arrival.py` 和本文。三路径与 selected15 一致，修改前均 clean；产品、UI、运行器、初始 dirty 38 及其他 agent 文件均未编辑。没有新增依赖、兼容层或 skip。

实现前核对官方 [unittest.mock 的 owner patch / 调用断言](https://docs.python.org/3.13/library/unittest.mock.html#where-to-patch) 与 [Hypothesis given/settings](https://hypothesis.readthedocs.io/en/latest/reference/api.html#hypothesis.given)。实际复用现有 Mock、Hypothesis、L2 的 `industrial_driver`（真实 MacroPlayer / _BattleSession / ChallengeProgress）、NodeRoute 与已有动作图；不另造输入策略、回调框架或路由实现。

先分别跑三个完整模块，均由原 guarded runner 执行，**18 个方法，7 ERROR / 0 FAIL / 0 skip**；七个完整标题与原账本稳定 ID 精确一致：

| 模块 | RED 方法 / ERROR | 日志 `.tmp/test-logs/` |
|---|---:|---|
| qt_script_globals | 11 / 3 | `all-scope-next7-red-test_qt_script_globals.log` |
| ssjj_challenge_weapon_skill | 2 / 3 | `all-scope-next7-red-test_ssjj_challenge_weapon_skill.log` |
| node_route_confirmed_arrival | 5 / 1 | `all-scope-next7-red-test_node_route_confirmed_arrival.log` |

## 当前 owner 合同与最小修正

1. **脚本启动类型。** `PlaybackService.start_script` 的 `7951a32f` 已显式调用 `_start(..., execution_kind='script')`；原同步启动边界只接 execution_hwnd。现在边界有明确命名参数及与实际 owner 一致的 background 默认值，严格断言 label / hwnd / script 类型后才执行 job；不吞任意 kwargs。原默认、单步、片段三种子例和禁用全局行/事后 monitor 的全部原断言保留。
2. **战斗帧形状。** `150fcde1` 的实际 _aim 请求 `include_actor_position=True` 并解包六字段。两个原用例提供明确第六字段 actor_position，首个 reader 严格断言该关键词为 True；第二个断言两次精确帧调用。E 开关、相邻按下/释放时刻、两轮冷却、目标出现后才按 E、结算异常 finally 释放的原断言均保留。
3. **战斗输入守卫不旁路。** 用 L2 真实 _BattleSession 的 room/input/cursor 校验，不再用整 session 的隐式 Mock 真值。仅 frame、CursorState/已有纯内存 reader、前台读取与最终 send_key/send_button 为隔离边界；has_focus 明确 True。保留真实 active/input_guard/cleanup；断言发生 active/cursor 读取，移除 send_key patch 的 create=True。
4. **到达回调协议。** `8c2c0500` 后 navigate 规划完整点列，通过 on_progress / required_points 确认经过节点。严格 movement 边界校验所需 9/10 两节点并发布真实样本；经实际 `_HANDPICKED_ROUTE` owner 调用对应 planned-copy 的 plan，再由真实回调写入 confirmed_entry。保留 arrived、confirmed_entry=10、victory 三个原业务断言，并新增确认轨迹 [9,10]、只走一次及真实进度读取断言。

到达用例原方法名中的“before planning next”属于旧分段时序，当前测试仍保留该方法身份，但明确验证现有整段规划/逐点确认合同，不声称仍是旧规划调用顺序。真实 driver._check / _combat / io_checkpoint / room 验证全部执行；没有添加空核心 patch。结算、角色采样、移动和物理按键读取只是本用例的 IO 边界，没有发出真实输入或建立游戏连接。

## 新增性质与边界

新增 **3 个方法**，全部调用实际 owner；两个生成检查均 `max_examples=60, derandomize=True, deadline=None`，不称穷举或形式证明。

- `test_script_globals_follow_explicit_mode_and_selection`：生成 default/single/segment、全局开关、负数至 4 的重复参数；真实 start_script 选择分支并仅在工作线程/物理 player.play 边界同步替换，核对各次 play 的精确 actions、开关与规范化 repeats。只有 enabled 且普通完整脚本才调用事后 monitor，输入动作不变。
- `test_native_confirmation_requires_observed_grounded_same_floor_waypoints`：真实 navigate + NodeRoute + checkpoint，生成首节点回调有无、落地标志、相对目标高度 -30..30，以及末节点回调有无；未观测/悬空必须被 pending_arrivals 拒绝，超过同层 15 高度必须被真实确认拒绝，错误路径不写成功 navigation 结果。显式覆盖 +15 允许 / +16 拒绝。
- `test_changed_room_is_rejected_before_sampling_or_sending_weapon_inputs`：改变纯 reader 的房间指针，真实输入守卫必须在帧采样和键鼠发送前抛出当前精确 ChallengeStopped，最终清空 deadline；spy 断言 frame 与发送均未调用。

明确限制：最后一个节点可由 navigate 的最终当前角色样本确认，不一定需要独立 progress 回调；生成例 `last_callback=False` 且首节点已观测时仍应成功。因此不提出“每个节点必须独立回调”这一更强但错误的命题。

## 历史 / 隔离突变敏感性

`.tmp/all-scope/next7/sensitivity.py` 只在独立测试进程内取实际源码替换，不修改产品文件；仍由原 guarded runner 执行。最终六条各 **1 test / 1 FAIL / 0 ERROR / 0 skip，退出 1**，均是真实行为断言，不是导入失败：

| 探针 | 实际被捕获的差异 |
|---|---|
| HistoricalExecutionKind | Git `7951a32f^` 的真实 start_script 未传类型，边界见 background 而非 script。仅重放旧 owner 函数/当前依赖，不是历史整应用。 |
| ForcedGlobalFlag | 当前 start_script 把真实三处分支的 globals 开关强制 True，生成禁用例被捕获。 |
| MissingArrivalGuard | 删除真实 navigate 的 pending_arrivals 拒绝，未观测中间点错误成功；预期 RuntimeError 未抛出。 |
| MissingFloorGuard | 删除 NodeRoute 的同层高度校验，+16 高度错误接受；预期 ValueError 未抛出。 |
| MissingSkillRelease | 删除实际 _AimInputs 的 E 释放，结算路径只记录 E down，缺少 up。 |
| MissingRoomGuard | 删除真实 _BattleSession 的房间指针检查，错误到达帧采样边界，被明确 AssertionError 捕获。 |

日志为 `.tmp/test-logs/all-scope-next7-sensitivity-<探针名>.log`。七个原稳定 ID、全部旧/新方法、六条日志 SHA 与源码 SHA 位于 `.tmp/all-scope/next7/evidence.json`，SHA-256 `1c2982141718791abc8c4282c18d49e38ccf12805f2607f7f14755540b4b4076`。

## 最终后台验证与未验事项

```powershell
$env:PYTHONPATH="$PWD/.tmp/dev-deps;$PWD/.deps;$PWD/src;$PWD"
$env:HYPOTHESIS_STORAGE_DIRECTORY="$PWD/.tmp/hypothesis"
C:/Python313/python.exe tests/run_headless.py tests.test_qt_script_globals tests.test_ssjj_challenge_weapon_skill tests.test_node_route_confirmed_arrival
C:/Python313/python.exe tools/dev_check.py related tests.test_qt_script_globals tests.test_ssjj_challenge_weapon_skill tests.test_node_route_confirmed_arrival tests.test_industrial_contract_properties tests.test_industrial1_modules tests.test_native_boost_taps tests.test_native_route_observability tests.test_ssjj_node_route tests.test_node_route_gate_actions tests.test_plugin_playback_lifecycle --timeout 180
C:/Python313/python.exe -m py_compile tests/test_qt_script_globals.py tests/test_ssjj_challenge_weapon_skill.py tests/test_node_route_confirmed_arrival.py
```

三个完整模块最终 **21 tests，OK，0 skip**，全部旧 18 方法保留；日志 `all-scope-next7-green-frozen.log`。最终 related **105 tests，OK，0 skip**；imports/tests/compile 退出 **0/0/0**，阶段耗时 **0.289 / 8.147 / 0.181 秒**，报告 `.tmp/test-logs/dev-check-related-1796297624368833600.json`，入口 `all-scope-next7-related.log`。额外三文件 py_compile、限定 diff-check 均退出 0；初始 dirty 38 SHA 全部未变。

保留实施中失败：`all-scope-next7-progress3.log` 的严格 session 缺 input_guard 产生 3 ERROR，随后改用真实 session 校验而非补空函数；`all-scope-next7-green.log` 的新 guard 用例诊断文字写错产生 1 FAIL，改为实际精确文字后重验通过。其余 progress1/2/4 通过日志不覆盖；没有把这些失败或敏感性预期 FAIL 隐去。

没有运行全套、性能 benchmark、GUI、实际输入、游戏、协议、用户 workflow、构建、打包或推送；没有发现需扩展到产品修改的已复现缺陷。相关测试通过不预扣完整回归账本，当前完整回归仍以已冻结阶段五 160 标题为准，待下一完整检查点重新核对；100 倍、减半、全部历史性质和全部不变量目标均未完成。候选未提交，交 fresh reviewer。
