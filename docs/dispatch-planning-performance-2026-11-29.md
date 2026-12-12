# 派遣规划：单次 next_dispatch 调用内复用失败条件（2026-11-29）

## 当前阶段与范围

正式源码已实现，维护测试 RED/GREEN 与相关检查已完成；两轮完整套件及逐身份对照已完成且均非green；正式actual-production完整 Tick A/B及宏观29合同已执行，最终fresh五文件独立验收尚待coordinator发起。**本页不是独立 PASS 或交付签收，整体性能目标保持 ACTIVE，全项目仍非 green。**

仅修改 `execution/rift_dispatch.py::next_dispatch`，采用已冻结的 Python 最小方案，不引入 Rust、依赖、公共 API、跨调用缓存或排序/优先级/重试变化。源码 SHA-256 为 `8858a8f1339e15bcc7eb0bf6ef2937538e525bab91a5d0bbed47a9e24d46604e`；原版为 `a5e42711f806265f740bf1d8f3171d041c93d1d1fbec7ffae0179f4af781260f`。其它函数（包括 `choose_team`）AST 未变。

每次 `next_dispatch` 新建本地 set，仅记录真实求解结果为 `None` 的 condition key。每个 task 仍依次执行 eligibility、真实 `dispatch_count`、condition.get 和 group 校验，再决定是否省略重复失败的 `choose_team`。成功第一次返回原 task/count/member/template 对象结构、类型和顺序。下一次独立调用不会沿用 set。

## 热点证据与不利控制（临时研究，非最终正式收益）

两份合成 owned 库存均非当前账号。真实 31008 的跨规则稀有桥接模板会让全 44 模板反而较容易；不能把全模板库存当最坏情况。目录派生 32-template 子集、真实 upgrade19/slot4、68 task/9 queries 保留后：uniform25 最少四人；mixed0/25 各项个体预检通过但 slot4 联合无解，原版对167..155重解十三次后仍到154成功，不是整个 tick 无解。

冻结临时 spike 的完整 Tick 五 matched-seed pairs：

- Mixed 两臂独立中位数 **519.0991→49.5385 ms**，比值 **10.478700x**，降低 **90.456832%**。另一个统计量 median paired speedup 是 **10.648864x**、median paired 降低 **90.609327%**；两者不混用。
- Uniform 负控 **2快/3慢**，中位数25.5962→25.7154ms；保留 seed17 +0.189740%、seed42 **+10.522580% / +2.5498ms**、seed20261129 +3.335116% 全部不利样本，不宣称普遍加速或零开销。
- 实际诊断 mixed `choose_team` **14→2**、组合 **540932→43556**；task cost trace仍14。临时 full-Tick lookup14仅由冻结源码次序推得，不冒称已经 spy。正式新维护 unit 已对14 task 的真实 cost/get/group各14次作断言。
- 同一 SourceFileLoader/两侧精确 pyc miss、pair内相同 seed0/1/17/42/20261129、service-only 固定 wall clock 下，完整 typed state/disk/params/receipts 相同。各 tick5 refresh+9 query+1 mutation、2原 inventory snapshot/copy/sorts、3 save/原子 JSON，均保留。

原始全 paired 表、坏样本、guard/loader/哈希及初次静态生成错误保留在 `.tmp/perf-remaining-20261129/dispatch-plan-reuse-spike/runtime/RESULT.md` 和 `final-manifest.json`。**它们是进入正式阶段的研究证据，不替代正式 production-byte A/B 或最终独立结果。**

## 正式 actual-production 完整 Tick A/B（已执行，待独立签收）
正式命令：`C:/Python313/python.exe -B .tmp/perf-remaining-20261129/dispatch-plan-reuse-implementation/controller.py --exclusive root-granted`，exit0。恰13个fresh child，全部terminal/0、无timeout/restart：1个current-only原29 macro child（实际29次service.tick单列），后12个paired child/24性能tick。无warm/loop/profile或额外样本。
实际current从production源文件读8858a bytes，before读冻结a5e4，两侧同native SourceFileLoader/get_data、同精确pyc miss，真实origin/codefilename/BASE_DIR不改。按匹配seed0/1/17/42/20261129交替先后顺序；完整typed state/disk/pending/history/params/receipts在诊断及全部10个plain case-pair同值，无业务字段normalize。
|Seed|顺序|Case|Before ms|Current ms|相对变化（+慢）|
|---:|---|---|---:|---:|---:|
|0|before/current|uniform|25.6167|26.7616|+4.4694%|
|0|before/current|mixed|522.2954|51.6668|-90.1077%|
|1|current/before|uniform|27.8501|26.7206|-4.0556%|
|1|current/before|mixed|566.4805|51.9427|-90.8306%|
|17|before/current|uniform|25.4274|25.8132|+1.5173%|
|17|before/current|mixed|552.2815|53.4042|-90.3303%|
|42|current/before|uniform|26.4779|27.5168|+3.9236%|
|42|current/before|mixed|544.0896|49.7420|-90.8578%|
|20261129|before/current|uniform|28.4003|26.2236|-7.6644%|
|20261129|before/current|mixed|557.7878|52.7201|-90.5484%|

- **Mixed正式独立中位数552.2815→51.9427ms**，比值**10.632514x**、降低**90.594887%**，5/5快。另列median paired比值**10.580173x**、paired降低**90.548359%**，不混为同一统计量。
- **Uniform正式负控26.4779→26.7206ms，+0.916613%**；2快3慢，median paired **+1.517261%**。全部不利样本保留：seed0 +1.1449ms/+4.469350%、seed17 +0.3858ms/+1.517261%、seed42 +1.0389ms/+3.923650%。不宣称零开销/全面加速，临时spike更差seed42+10.522580%也不覆盖。
- 实际诊断uniform两臂13726组合不变；mixed before对167..155各41448失败后154用2108成功，choose14/540932组合；current仅167/154求解，choose2/43556组合，taskcost实际仍14，保留全部task traversal/validation。原spike lookup14仍是推导，正式维护15th unit已实测public cost/get/group各14。
- 每端点真实15RPC/receives、9condition batch、2原inventory copy/sorts、3save/atomic JSON；选task167或154/count100/成员类型顺序同值。锁、ownership、detached persist引用/disk一致性合同通过；最终pendingNone、unknown/busy False。
- 独立macro原29断言全部通过，实际29次tick含early gate返回，非速度样本，完整trace另存。原clock/expiry/finish、stock、stop/control_epoch、账号/generation、unsent/uncertain、pending/intent/atomic publication未被小核心改动略过。恰1个声明owned uncertainty诊断sink，禁用边界attempt仍0。
- 所有child guard0、1136 source/test+27focused+22owned+旧339文件前后hash一致，source/test从RED/GREEN/full到A/B仍8858a/17a949。五维护文件在A/B过程中也未变；之后仅这3份文档记录实际结果，input manifest9c871a...及at-run五文件hash保留，不覆写输入。
全原paired绝对/相对值、source-read path/loader proof、宏观29名字和逐tick/RPC计数、完整状态及raw报告见 implementation/runtime/RESULT.md、OBSERVED-SUMMARY.json 与 controller-result.json。这是正式实现者证据，不是独立review结果。

## 维护测试：真实 RED 与当前 GREEN

新 `tests/test_rift_dispatch_planning_reuse.py` 无 `.tmp` 依赖，仅小型纯数据目录、5–6枪灵及既有 task/gun fixture；不启动 Thread/native/GUI，不读真实用户配置。每次 public API 调用都 detached-copy 实际输入，并在 finally 检查未被修改。

1. 原始 production a5e4、首14 tests：3个真实计数 FAIL，分别 `3!=1`（同条件）、`3!=2`（不同ID）、`2!=1`（后续 group检查）；没有“私有 helper 缺失”式 RED。其余11项通过。
2. 源码精确复制8858a后14 GREEN。仅将首行描述从 Tick-local 改为 **Call-local**，不改断言。
3. 经 root 批准加唯一必要快 case：13失败任务+1可行 fallback，小5枪灵。冻结 before 正常 SourceFileLoader+原 headless 下，真实 **14!=2 RED**；实际 cost/get/group 都先完成14次检查。Current最终 **15 tests GREEN**。
4. 最终一致 related scope：原 dispatch/client/service29 + 新15 + dev_check固定25 = **69**。Before仅上述4个预期新 RED；current **69全通过、0skip**。既有29独立 before/current均通过。
5. 原 `dev_check` 三 import contracts **3 kept/0 broken**。Current `dev_check related` imports/tests/compile 均 exit0。源码及新 test 单独内存 compile亦通过；未用构建代替检查。

实际命令（均为原 headless 入口；before wrapper 仅把精确业务源文件的 bytes/pyc切至冻结原版，不改断言）：

```powershell
C:/Python313/python.exe -B tests/run_headless.py tests.test_rift_dispatch_planning_reuse
C:/Python313/python.exe -B tests/run_headless.py tests.test_rift_dispatch tests.test_rift_dispatch_client tests.test_rift_dispatch_service
C:/Python313/python.exe -B .tmp/perf-remaining-20261129/dispatch-plan-reuse-implementation/run_before.py tests.test_rift_dispatch_planning_reuse.DispatchPlanningReuseTests.test_thirteen_failed_tasks_then_fallback_keep_fourteen_cost_lookup_group_checks
C:/Python313/python.exe -B .tmp/perf-remaining-20261129/dispatch-plan-reuse-implementation/run_before_related.py related tests.test_rift_dispatch tests.test_rift_dispatch_client tests.test_rift_dispatch_service tests.test_rift_dispatch_planning_reuse
C:/Python313/python.exe -B tools/dev_check.py related tests.test_rift_dispatch tests.test_rift_dispatch_client tests.test_rift_dispatch_service tests.test_rift_dispatch_planning_reuse
```

日志：`.tmp/test-logs/dispatch-plan-reuse-{red-new,before-existing,current-existing,red-fallback14,green-final15}.log`；最终 before related `.tmp/test-logs/dev-check-related-1795959916257100400-tests.log`（69/4fail），current `.tmp/test-logs/dev-check-related-1795959922734963100-{imports,tests,compile}.log`（69 GREEN）。早期68范围与原始 RED 日志同样保留，不覆盖或淡化。

既有29覆盖停止/快速重启、库存变化、账号/login stamp、generation、proven-unsent/unknown/late ACK、journal失败/原子发布等路径；原宏观29 adversarial清单与它们并非同一计数。Root另准的 **current-only、150s、独立原合同 child** 已按原29断言/必要原FakeIO/Fixture通过，实际29次tick单列，不混入正式12child/24性能tick统计。

## 正式证据门与限制

已执行的正式harness严格复用已审边界：current实际production bytes8858a、同SourceFileLoader/精确pyc miss、真实origin/BASE_DIR/库存/receive/原子保存；先current宏观合同，再诊断/typed parity，再五交替pairs。没有失败后的放宽/重启。两轮full是分别授权的原环境失配及默认环境纠正，不是重试隐藏失败。

### 本次实际 full 与环境纠正（两轮都保留）

本次唯一初始full因我额外覆盖深owned TEMP/TMP，偏离既有默认环境：
`E:\dev\my_projects\Vibe Coding\Macro\.tmp\perf-remaining-20261129\dispatch-plan-reuse-implementation\test-fixtures`。
原完整失败为8863项/394.247s、**65fail153err278skip**（stage397.323s、driver1），日志 `.tmp/test-logs/dev-check-full-1795960133384212100-tests.log`。对61fc最新8848基线保留213身份/次数，新增5：2 lifecycle FAIL、2 AllMapNavigation ERROR和TemplateRegion capture FAIL。WinError206长路径及workspace-relative capture差异与TEMP位置有关；同deep环境frozen-before/current五site窄跑均1fail2err复现后三个，两个lifecycle两次窄跑均过，未声称full-context重现。

覆盖前该进程继承TEMP/TMP未记录，不能倒填；我和root后来fresh shell均实读默认 `C:\Users\10524\AppData\Local\Temp`，这不是旧full当时环境的反向证明。Root因此只另授权一轮显式默认TEMP/TMP复跑，先保存完整argv/env/源test SHA到 `default-temp-full-command.json`；没有改生产/旧test/断言，没有超时观察后重启。

**最终 default-temp full：8863项/360.302s、63fail151err278skip**（stage363.257s，driver1），imports0；driver因tests失败未跑compile，随后另实际compileall0。日志 `.tmp/test-logs/dev-check-full-1795960785549006800-tests.log`；新15test全部ok。

- 对最新8848/62fail151err278skip：**保留213身份/213次，新增1次** `test_guard_restart_with_pending_owner_replays_setup_without_host_handoff`，无消失。该site在8835已有、latest8848缺席，不能把本轮相对新增笼统抹成“完全旧基线”。静态抽取的8835/本轮FAIL原始block逐字节相同（SHA7d9c2a81...），原assert/stacksite一致；playback源、该test与既有dirty test_player三SHA均同派遣前，证据 `lifecycle-full-static-evidence.json`/`guard-restart-raw.diff`。这不替代full-context因果或概率证明，未额外运行lifecycle诊断。
- 对误deep full：无新增、保留214，消失2 AllMap ERROR、Template capture FAIL和automatic-handoff FAIL。前三个环境site在恢复默认后消失；automatic-handoff本轮缺席**不称修复**，该site更早8827已有、8835/latest8848缺席。
- 最新基线共有5条raw trace差异仅先前明确的set打印序、Mock/function地址、owned tmp名；只按5个指定identity做诊断文本canonical后0差异，所有raw trace/原日志留存。对deep共有4条此类差异也同样保留。

完整identity+次数+原trace：`full-comparison.json`、`full-added-narrow-attribution.json`、`default-full-comparison-{latest,deep}.json`、`default-full-canonical-{latest,deep}.json`、`full-environment-disclosure.md`，均在implementation owned目录。**最终仍非green，不把已有215/214之类总数代替精确新增/消失说明。**

正式实现者结果已在本页完整冻结；最终签收只以即将产生的 `.tmp/perf-remaining-20261129/dispatch-plan-reuse-review1/REPORT.md` 为准，不预写其PASS，不计划验收后再改文档。Callback计时仍包含模拟 reply生成/deepcopy、上下文锁检查及 safety audit，不是实际 game/server/UI latency、FPS或监听调度成本；没有运行GUI/真实账户/游戏协议。最终最新五文件 independent review报告才是签收，整体目标保持 ACTIVE。所有app已terminal/exclusive已释放；未commit/push/build，原始不利证据与无关dirty均保留。
