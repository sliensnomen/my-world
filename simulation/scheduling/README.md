# 有界自主运行与事件调度（`simulation/scheduling/`，世界自主运行与事件时间驱动）｜功能底账

## 1. 功能名、产品状态与一句话说明

- 功能名：有界自主运行与事件调度（模块目录 `simulation/scheduling/`）。
- 产品状态：**现行主线，部分交付**（阶段实验模块，堆叠于 PR09 分支之上，尚未合并入 `main`）。
- 一句话说明：作者给一个已经定好起点时钟的世界、主体席位、公开报时、外部输入和每次运行的工作量上限，调用一次运行接口，之后「谁先思考、谁该回应、时钟何时推进」都由调度内核决定；作者可随时停下查看、接着跑，或在稳定边界分叉改写后续。它不改写世界资料、人物信念、目标账本、计划与事件执行规则，只负责给已有的规划与执行内核按节奏发调用机会。

## 2. 它能解决什么问题

- 本项目具体场景：铜灯实验中，甲（`a`）想把乙（`b`）手里的灯交给丙（`c`）。以前做实验要作者在测试脚本里手动写「T1 叫甲审议、推进到 T2 投递、叫乙审议、推进到 T3 发报时、再叫甲审议」。现在作者只声明席位顺序 `seats`（席位列表）、公开报时点、外部输入与运行上限，只调用一次 `run_until`（运行至指定时刻），世界自己走向配合交接、拒绝或沉默；只把丙的隐藏位置改到侧库，甲仍会尝试同一步交接，但正式结果被规则拒绝。
- 分支与版本基线：分支 `feat/bounded-world-runner` 堆叠在 PR09 `feat/contingent-plans` 的 `9067d530cc1a20aeaaeb43a031db997533ee4748` 上（PR09 审计基准原样未改）。合并顺序：先合 PR09 入 `main`，再将 PR10 合入 `main`。

## 3. 使用入口和一个最小例子

### 真实入口（均已实现并实测）

- 中文自验演示脚本：`python3 -B examples/scheduling_demo.py`（自包含世界，不导入测试目录、不读验收 JSON）。
- 独立测试套件：`python3 -B simulation/tests/run_scheduling_tests.py`（支持原生环境变量 `SCHEDULING_CASE_ID` 精确单跑、`SCHEDULING_FILTER` 子串筛选，CI 中带筛选直接失败，`-O`/`PYTHONOPTIMIZE` 拒绝运行）。
- 分级入口：`python3 -B tools/check.py case scheduling S01`、`module scheduling`、`fast`（10 套仿真）、`full`（20 套完整回归）。
- Python 库入口（`simulation.scheduling` 导出）：`WorldRunner`（世界调度器）、`RunnerConfig`（运行器静态配置）、`ExternalInput`（声明式外部输入）、`restore_runner`（从配套包恢复接管）、`RunReport`（运行报告）。最小入口如下（只演示接口形状，完整可运行版本见演示脚本）：

```python
from simulation.scheduling import WorldRunner

# 前提：manager/branch 已锚定活跃，config 为 RunnerConfig（内含 PR09 SessionConfig、显式席位 seats），
# schedule 为声明式 ExternalInput 元组（报时、消息、改期）。下面会写内存中的世界与临时目录世界文件：
runner = WorldRunner.start(manager, history_id, config=config, schedule=schedule)
report = runner.run_until(4, budget=200)   # 作者只调用这一次；运行内核自动推进时钟、投递与审议
# 看到的结果：report.stop_reason（停机原因）、report.now（世界时刻，正常到界为 4）、
# report.researcher['turns']（每次回合的唤醒依据与选路/回执），以及真实 EffectiveWorld 保管人变化。
```

最小例子的前提与边界：分支必须已经锚定时钟且处于活动可写状态、分支没有继承旧规划前缀（继承规划前缀的分支必须走 `restore_runner` 配套恢复）；运行会在该内存世界与临时世界文件上产生真实消息和事件，测试世界用完由临时目录清理机制删除。

## 4. 正式支持的范围

按作者想做的事分组（每条只调公开接口，旧层职责不旁路）：

- **独占接管与启动校验**：`WorldRunner.start`（启动调度器）为单分支建立并独占一个 PR09 `PlanSession`（规划会话）；未锚定、非活动/只读、同一分支重复接管、继承规划前缀但无配套包均在启动时拒绝（复用 PR09 保护）。
- **推进视界与有限预算**：`run_until(until, budget=...)` 包含截止时刻 `until`；`step()`（推进一步）等价于给 1 个工作单位且不额外改变游标。每次调用必须有显式非负整数预算；倒退时刻、非有限数（NaN/inf）、布尔值预算/时刻一律拒绝且拒绝前后状态完全不变。`budget=0` 返回 `budget_exhausted`（预算耗尽），不推进时钟、不改队列/轮转游标/账本/审计前缀，且报告里仍如实标出是否已有待核对锁。
- **五种工作单位计费**：一次推进时钟、执行一条已到期外部输入（含改期与报时）、调用一次批投递 `deliver_due`、完成一名单人回合（紧邻执行 `review` → `preview_step` → 最多一次 `commit_step`，绝不跨人缓存预览票）、执行一次 `session.reconcile` 各计 1 单位。队列整理与纯状态选取不计单位，另计 `queue_checks`（队列整理检查量）。
- **旧驱动跨代身份保护**：所有公共可写入口（`enqueue`、`run_until`、`step`、`save_runner_checkpoint`）共用引用检查，无条件经 `bridge.assert_runtime_matches` 比对当前 `runtime_id` 与驱动绑定的 `_bound_runtime_id`；待核对状态也不豁免跨代检查（同代执行前缀变化仍留给 `reconcile`）。`freeze`/`archive` 再 `manager.resume` 后分支虽恢复活跃，但运行实例已换代，旧驱动在任何业务写入、登记、消费或对账前抛 `SchedulingStateError`（`runner_stale_runtime`），且不自动重新绑定新 `runtime`、不改变日程摘要与审计。`restore_runner` 读取旧驱动的业务日程摘要仍为纯只读，跨代恢复照常核验后接管。
- **外部输入声明与幂等**：`enqueue`（登记外部输入）只接受 `ExternalInput`，分三类：`time_signal`（公开报时，经真实 PR04 消息通道送达接收者形成可见时间观察）、`message`（外部消息，携带结构化 `claims` 与 `update_mode` 信念更新方式）、`reschedule`（改期未投递项）。相同 `input_id` 同内容重复登记幂等返回 `False`，同 `input_id` 异内容拒绝；同一投递同一声明生效时刻 `(target, at)` 的冲突改期（`new_due` 不同）一律拒绝（`reschedule_conflict`）——核对范围覆盖**全部已登记指令（含已消费执行且仍有效的同刻改期）**，绝不只查未消费指令，因此冲突结论不受计算预算、指令是否恰好已被消费的暂停位置影响；早于当前时钟或指向已封闭批次时点的追写拒绝。运行中不接收任意回调。**改期静态铁律**：`reschedule` 在 `ExternalInput` 构造时即统一要求 `new_due >= at`（`new_due` 早于声明时间 `at` 一律抛 `SchedulingInputError`，错误标签 `reschedule_new_due_before_at`）；构造器、`from_dict` 字典、`start` 的 `schedule`、`enqueue` 批量与恢复包输入反序列化全部汇流经此入口，混合有效/无效批量在 `enqueue` 内整批原子拒绝、有效项也不入队。**改期运行期诊断**：`new_due >= at` 只保证声明时刻自洽，目标投递的存在性与 `pending` 状态只能在受理执行时确认——桥接保留 `new_due >= clock.now` 动态校验（`reschedule_past_due`），目标不存在抛 `reschedule_missing_delivery`，目标已投递/非待投递抛 `reschedule_not_pending`。运行时失败会把明确 `SchedulingInputError` 直接抛给调用方、不吞错、不改写投递记录、不把该项标进 `consumed_input_ids`（绝不伪造改期成功）；该项留在注册表内供调用方诊断，排查后应通过显式分叉/恢复或在新分支上驱动，而非无视错误硬重跑。
- **以真实投递和个人观察为唤醒依据**：以 PR04 `deliveries(status="pending")`（待投递项列表）为投递权威；每次 `deliver_due` 后检查是否仍有 `deliver_at <= now` 的残留 `pending` 项。唤醒只来自已声明渠道：初次接管（每个启用决策者至多一次初审）、实际投递或事件同步产生的本人观察差分（用公开 `SubjectView.observations` 观察列表差分检测，含交接引发的非行动者观察）、外部输入真正形成的可见变化、公开报时经信息通道形成的观察。推进世界时钟本身不会把人物的 `perceived_time`（主体感知时刻）改成新时钟值；本版不生成无声明依据的内部提醒，也不做无新材料的纯进度自激入队。
- **公开报时发件来源与通道标识**：`time_signal` 的发件人严格按「单条显式 `sender` → 配置 `signal_sender` → 兼容默认来源」顺序确定，全部用 `is not None` 判断，不用真假回退绕过空字符串校验（空串在输入与配置构造时即拒绝）。兼容默认来源按主体 ID 排序稳定选取首个非接收者主体，不受 `profiles` 注册顺序影响。所有 `time_signal` 信封和接收人观察的可见来源标签 `visible_origin` / `origin_label` 统一标为「公开报时」；输入审计另记录 `signal_sender_source`（`explicit_input` / `config_signal_sender` / `default_fallback`）和 `sender_note`（明确发件字段只是报时通道路由标识，不是该角色主动发言）。
- **外部输入消息 ID 唯一与防冒认**：外部消息与报时消息使用由 `input_id` 确定性派生的消息 ID。正式发送前若发现 `cognition.messages()` 中**已存在同 `message_id` 信封**，因本运行器对该输入尚无成功写入凭据，一律直接抛 `SchedulingStateError`（`external_message_id_collision`）——不复用、不按部分字段猜相同、不覆写外部信封；输入不标 `consumed`、时钟不动、后续人物回合不启动。已正常消费过的输入再次用同内容幂等登记时返回 `False` 且绝不重新发信。
- **同刻追加输入的投递前后边界（R7）**：运行器按开放时点维护「已执行最后一个输入排序键 `_intake_last_key`」和「本时点首次投递是否已发起 `_delivery_started_for_time`」（只有预算充足、即将真正调用 `deliver_due` 时才置标记；预算不足不置位，随批次封闭或新时点开启重置）。① 首次投递发起前允许追加本刻输入——即便阶段已显示 `delivery`，只要投递未发起，继续前也要重读未消费输入并回到 `intake` 按原 `agenda` 顺序接入、按单位计费，绝不重跑已消费输入；若新输入排序键早于本时点已执行的最后接入键，在 `enqueue` 时拒绝。② 首次投递开始后（含部分投递失败 `delivery_blocked`、同刻后续轮次）或待对账阶段，禁止向当前时刻追加外部输入，统一抛 `SchedulingInputError`（`enqueue_after_delivery`）。③ 未来时点输入（声明时间晚于当前时钟）在上述暂停下仍可正常登记。④ 所有非幂等新项先整批验证再登记：任何一条被拒则整批不写入（混合的未来项也不写入），时钟、计划、席位与阶段不变；已登记的同 ID 同内容请求按幂等契约直接返回 `False`，不重复发送也不触发当前刻冲突。⑤ 外部 `enqueue` 规则不影响 PR09 在回合内新发信件由下一轮③投递的既有语义。
- **同刻确定串行与席位轮转**：同刻按阶段顺序执行「接入（先改期，再消息，再报时；每类按显式 `source_seq` 排序）→ 批投递 → 唤醒合并 → 席位回合」。同一主体本轮多条理由合并成一次审议，`refs` 保留全部去重后的具体观察标识。`participants_in_seat_order`（席位顺序参与者选取）只从显式 `seats` 顺序出发、跳过未就绪的空闲席，不用字典序、集合哈希或插入顺序决定先手。每轮有实际参与者的回合完整结束，下一轮起点移到该轮首位实际参与者的下一席。回合内新发的信件等到下一轮③投递（同钟点后续投递批次，不插在当轮其他席位中间）。
- **两类异常分开处理**：① 投递批内一封内部失败、一封成功时 PR04 不向调用方抛错，本模块通过批后残留 `pending` 检查返回 `delivery_blocked`（投递受阻），停在原时钟、不推进时间、不提前审议半批；外部故障清除后再次调用运行接口即显式恢复，只重试仍到期的 `pending` 项并合并唤醒。② PR09 提交抛 `PendingReconciliationError` 时返回 `reconciliation_required`（须对账），封锁后续新写与切计划，只允许调用原 `session.reconcile`；已发生相符只补同步与一次内部回执，未发生仍有效按原 ID 受控重试，`invalidated`（失效释放）只释放锁并按现有可见依据安排重审，真冲突继续保留锁。对账后补采新观察；其他意外异常保留原类型并通过 `add_note` 附调度上下文上抛，不改写成世界内失败。
- **稳定边界配套保存与恢复**：`save_runner_checkpoint()` 只在稳定边界（同刻工作清空、无未消费唤醒、无到期未处理投递、无待核对锁、非半轮暂停）可用，内部绑定 PR09 原 `save_plan_checkpoint` 原包与本模块配置摘要、席位游标、消费记录、可见观察游标、封闭时点、审计前缀与调度版本。`restore_runner(manager, branch, bundle)` 在**任何业务写入之前**先完成内层/外层摘要、配套关系、检查点世界时刻与分支时点、已消费输入唯一性与日志一致性、观察游标前缀、席位合法性、业务日程前缀一致性、管理器登记及同运行代次重复接管校验，再调 PR09 `restore_plan_session` 装新会话代次。**业务日程前缀保护**：运行器提供 `schedule_state_digest()`（业务日程快照内容摘要），快照覆盖注册输入全集、已消费顺序日志、阶段、`batch_time`/`last_closed_time`、轮次与 `same_time_rounds`、当前轮参与者与位置、席位游标、投递进度标记、未消费唤醒理由及观察游标（不含计时、查询指标或审计日志序号）；新增输入会改变摘要，同内容幂等重复登记和查询不改变。目标分支当前仍有未取代驱动时，其当前业务日程摘要必须与包一致——在保存后又登记了改期或向前推进过的原分支拒绝用旧包直接接管（错误标签 `schedule_prefix_diverged`，原会话代次、输入与执行账本不变、原驱动仍可继续）；该检查只看目标分支自己的当前驱动，**不会拿父支后来登记的日程去禁止从旧包精确分叉出的新子支**（需追溯改写请显式分叉）。**同代重复接管守卫**：仅当分支当前登记驱动绑定在分支现行 `runtime_id` 上且已由同一包恢复时，才拒绝再次装入同包（`runner_duplicate_restore`）；冻结/归档再 `resume` 已替换运行实例，旧驱动绑定的是失效旧 `runtime`，跨代再次装入同包照常核验前缀与 PR09 证据后放行，并只在成功后使旧驱动失效。跨支恢复配 PR05 精确 `manager.fork(..., at_checkpoint_id=bundle.world_checkpoint_id)` 使用。恢复后旧 runner 引用立即失效，冻结/归档期间旧驱动拒写，`manager.resume` 换回新运行实例后旧驱动仍拒写，须由配套包恢复接管。
- **研究者报告与主体侧说明分离**：`RunReport` 同时给出核心摘要、`researcher`（研究者日志，含逐回合 `wake_basis`（唤醒依据）、`ordered_turns`（实际执行回合主体顺序）、选路、回执与后台结果、成本）和 `subjects`（按主体给出的可见说明，只含本人感知时刻、目标状态枚举与选路/等待原因，不含隐藏位置或后台 `Rejected` 等结果码）。
- **外部旁路防护**：独占期间若检测到 `branch.runtime` 运行实例 ID、世界时钟或正式执行前缀在运行器未执行相应写入的情况下被外部改写（旁路绕过声明入口），先阻止旧游标继续执行并抛 `SchedulingStateError`（`runner_external_divergence`）；若处于 PR09 待核对锁状态则优先遵守 PR09 对账协议。

## 5. 怎样理解结果

`run_until` / `step` 返回 `RunReport`，常用字段：

| 字段 | 实际含义 |
|---|---|
| `stop_reason`（停机原因） | 本次为什么停下（见下表），不是目标是否达成的判断 |
| `now`（当前世界时刻） | 读取 `branch.runtime.clock().now` 得到的唯一真实世界时刻 |
| `next_due`（下一到期时刻） | 当前仍可见的最早未来投递或已登记未消费输入时点，没有则为 `None` |
| `phase`（所在阶段） | 停机时运行器所处阶段（如 `select_time` 时点间、`intake` 接入中、`delivery` 投递阶段、`round_turn` 回合中），供同对象续跑 |
| `pending_count`（待投递数） | PR04 当前 `status="pending"` 的投递条数 |
| `work_used` / `work_limit`（本次已用/给定预算） | 本次调用实际消耗的工作单位数与上限 |
| `counts`（计数表） | 本次真实 `review`/`preview`/`commit`/`deliver_due`/`advance_clock`/`reconcile` 调用数、投递扫描条数、观察扫描人次、`queue_checks` 与账本回执计数 |
| `researcher` / `subjects`（研究者/主体视图） | 两份分开的输出：前者给研究者完整复盘，后者只给人物视角说明，互不混用 |

六种 `stop_reason`（停机原因）的具体解释：

| `stop_reason` | 含义 | 作者接着怎么做 |
|---|---|---|
| `horizon_reached`（到界封闭） | 已到达 `until` 且当前时刻可执行工作已处理封闭（未来更晚事项保留在队列） | 查看或用更大 `until` 继续；相同边界重复调用业务无变化 |
| `quiescent`（静止无未来事） | 当前与未来都没有任何已登记到期项、待投递项或待处理唤醒（与「目标是否完成」无关，未解决目标在报告里仍可见） | 通过 `enqueue` 注入新外部输入或结束本次运行 |
| `budget_exhausted`（预算耗尽） | 预算用完（含 `budget=0`）停在完整工作单位之间，或到界但尚有工作无预算执行 | 用新的正整数 `budget` 继续同一对象即可，游标和席位不会重置 |
| `same_time_limit`（同刻轮数上限） | 同一世界时刻完整回合轮数达到 `max_same_time_rounds` 安全上限（跨调用累计，不自动把时间加一） | 说明环境/唤醒有自激故障，保留现场；已触发标记持续报告 `same_time_limit` |
| `delivery_blocked`（投递受阻） | `deliver_due` 后仍有 `deliver_at <= now` 的 `pending` 投递项（PR04 内部吞了单项异常） | 排除外部/投递故障后再调用 `run_until` 继续，只重试仍到期 `pending` 项 |
| `reconciliation_required`（须先对账） | PR09 提交或 `reconcile` 后仍有未确认尝试锁 | 再次调用运行接口，内核只调用原 `session.reconcile`；真冲突会一直保留锁直到外部信封/事件冲突消除或回滚恢复 |

判断真实业务结果时，测试与研究者应直接交叉读取：PR04 消息信封与投递表、PR09 `plan_book.receipts`、PR03 `runtime.execution_records()` 正式事件账本，以及 `EffectiveWorld`（有效世界派生状态）计算出的真实保管人，不要只看 `RunReport` 自报计数。

## 6. 现在明确做不到的事

- **单进程、单活动历史、串行瞬时动作**：不支持多进程同时驱动同一分支、不做全局同时博弈、不做连续时间过程或通用自然灾害模拟，不做任意非声明模板的自动发明与自主搜索（PR09 模板之外不会新造模板）。
- **不保证跨进程断电恢复与持久化队列**：`RunnerCheckpointBundle` 的登记索引保存在同一 `HistoryManager` 实例的内存表中（与 PR09 `PlanCheckpointBundle` 的登记方式一致），只承诺**同一管理器实例内**的恢复与分叉。进程重启后没有从磁盘重建调度器配套包注册表的入口，不提供跨进程消息队列或断电事务恢复。
- **唤醒公开扫描是显式计量的过渡方案，不是索引级复杂度**：为准确覆盖「投递之外由交接事件同步带来的观察」且不读隐藏世界，本版按 `decision_subjects` 逐一读取公开 `SubjectView.observations` 长度做差分。因此稳态虽然只重审 1 名收件人（见下方 C02），公开扫描人次仍随决策主体数线性增长（4/32/128 主体时单次收集扫描 4/8/... 人次，整轮累计见实测表 `steady_scanned_subjects`）。报告如实单列扫描量，不宣称 O(1) 索引唤醒。
- **时间链边界**：`deliver_due` 一次批投递可能处理多封信，本版只计量批大小与耗时，不保证单次批投递毫秒级硬上界。报告中的墙钟耗时与内存峰值只作成本观察，不设跨机器秒数门槛；时间测量与内存跟踪分开运行，避免 `tracemalloc` 干扰计时。
- **主体认知与身份边界**：公开报时通过真实消息通道投递，发件人字段是调度配置选择的通道来源，不构成身份认证；`claimed_sender` 仍只是发件人自称。拒绝 `reconcile` 之外的任何私有会话状态篡改；对账期间外部若用非公开入口改写世界时钟或执行账本，旁路检查会阻止旧游标。
- **未接入 LLM、前端、自然语言自由指令解析**：所有外部输入都是声明式结构化数据；文本 `text` 只是消息附带字段，不会由关键词触发行动。

## 7. 维护地图

### 模块划分与唯一职责

| 要改什么 | 主要代码 | 禁止越界的职责（架构约束） |
|---|---|---|
| 冻结配置、外部输入、报告与异常类别 | `simulation/scheduling/model.py`、`errors.py` | 不持有可写历史对象、不调用业务逻辑；异常只在 `errors.py` 声明类别 |
| 最早时点、稳定排序、同批合并、轮转游标与去重 | `simulation/scheduling/agenda.py` | 纯函数，不查真实保管人、不挑计划赢家、不 import 分支或会话 |
| 时钟推进、批投递与残留核对、改期、外部发信、个人观察差分、PR09 会话调用 | `simulation/scheduling/bridge.py` | 唯一旧层适配入口；只调公开接口，不私改底层容器、不复制规则判断 |
| 唯一循环、五类工作单位预算、停机与续跑、席位回合顺序、两类异常处理 | `simulation/scheduling/runner.py` | 不拼接人物行动、不判断目标完成、不按案例编号/人物名/灯分派；不实现第二套 `choose_step`/`commit_step`/`reconcile` |
| PR09 原包绑定、调度前缀与消费记录、恢复前语义核验 | `simulation/scheduling/checkpoint.py` | 不新建空计划冒充恢复，不携带旧预览票；先语义核验后写业务 |
| 研究者日志、主体可见说明、业务与成本整理 | `simulation/scheduling/report.py` | 纯只读公开状态，绝不把后台结果写回主体输入 |
| 最小公开导出（无可写队列） | `simulation/scheduling/__init__.py` | 只导出运行器、配置、输入、报告、配套包与错误 |

测试夹具与生成关系：`simulation/tests/scheduling_fixture.py` 是**手写维护**的测试夹具（非生成器脚本产出，也不改仓库 `tests/make_worlds.py` 生成的卡世界）；所有测试世界在临时目录构造，退出时由 `atexit` 清理。`simulation/tests/pr10_acceptance.json` 是随任务书下发的独立验收表，逐字节未改（SHA-256 `919d0d1f7f9d9a9d83aebc61c3d1f6fc8887df925e9ce8734cf3fea35a48485b`），测试每次断言前核对哈希；测试代码只从 JSON 取环境/输入部分建世界，`expected` 仅在外层比较真实来源结果。PR09 原 `pr09_acceptance.json` 与原测试全部保留。

### 现有测试与分级实测

- 独立套件 `simulation/tests/run_scheduling_tests.py`：字面量 `CHECKS` 共 **52 项全部通过**：`Q01–Q09`（模型/纯队列/分级原生守卫 9 项）、`S01–S28`（对应任务书验收表 S01–S28 逐项各 1 个独立可单跑用例 28 项）、`C01–C04`（四个小规模成本实验 4 项）、`R01–R07`（首轮架构审计 R1–R5 独立回归 7 项）、`R08–R10`（第二轮复审 R6–R7 独立回归 3 项）、`R11`（同刻冲突改期预算不变性回归 1 项）。调度器 AST 精确预期识别 **52** 个唯一用例；文件内只有一处 `print(f"PASS {name}")`。
- `tools/check.py case scheduling S01`、`module scheduling`、`fast`、`full` 均已接入，CI 原四个检查名（`canonlint (3.12)`、`canonlint (3.14)`、`classlint (3.12)`、`classlint (3.14)`）不变。`fast` 为 10 套仿真，`full` 为 20 套脚本（canonlint job 19 个 + classlint job 1 个）；O33、P33 的数量断言已更新为 10/20 并保留全部成员核验。
- 分级实测（最终 `.py` 代码提交 `ecd2d83fc247d55874561931b71dbb5ad7a58334` 上的工作区实测，其后仅 README 文档提交）：
  - `python3 -B tools/check.py fast`：10 套仿真共 **687 PASS / 0 FAIL**（685 + 本轮止血新增 H115、SG01 各 1 项），H71 原规模 `full-100x100`，无替代项、无跳过项。
  - `python3 -B tools/check.py module scheduling`：6 套（调度 53 + 规划 42 + 动力 102 + 认知 83 + 执行 71 + 历史 120）共 **471 PASS / 0 FAIL**，H71 原规模。
  - 双版本完整 L3（20 套）与 GitHub CI 实测结果记录于本分支 PR 正文（含最终提交 SHA 与 run 链接）。

### S01–S28 实际结果对照摘要

- S01–S08（JSON 八世界各一次 `run_until(4)` 调用，禁止 `run_a_case` 手动驱动）：

| 用例 | `messages`（计划消息） | `attempts`（交接尝试与结果） | `commits`（正式交接） | `final_custodian`（最终真实保管人） |
|---|---|---|---|---|
| S01 | `['request']` | `['B>A:Committed', 'A>C:Committed']` | `['B>A', 'A>C']` | C |
| S02（乙拒绝政策） | `['request', 'refusal']` | `[]` | `[]` | B |
| S03（乙沉默政策） | `['request']` | `[]` | `[]` | B |
| S04（请求改期到 T4） | `['request']` | `[]` | `[]` | B |
| S05（丙在侧库隐藏缺席） | `['request']` | `['B>A:Committed', 'A>C:Rejected']` | `['B>A']` | A |
| S06（仅行为者可见） | `['request']` | `['B>A:Committed']` | `['B>A']` | A |
| S07（错误收据误导） | `['request']` | `['A>C:Rejected']` | `[]` | B |
| S08（冲突证据） | `['request']` | `[]` | `[]` | B |

  注：上表 `messages`/`attempts` 来自 PR09 `plan_book.receipts` 并与 PR04 实际信封核对，`commits` 来自 PR03 正式事件账本，`final_custodian` 来自 `EffectiveWorld`；公开报时经 PR04 真实消息通道发送，但属于外部信号不计入计划消息回执（与 JSON `counting` 口径一致）。失败案例时序原因（用于排查时间线）：S04 请求 `deliver_at` 被改到 T4 才投递，`perceived_time` 与窗口均未在 T2–T3 促成乙回应；S05 乙 T2 转给甲成功，但丙不在交接地点导致甲 T3 的 `A>C` 被 PR03 拒绝；S07 乙沉默未交灯，甲被 T2 错误收据误导相信灯已归己，T3 尝试 `A>C` 时真实保管人仍是乙而拒绝；S08 `keep_conflict` 让甲对保管归属为 `Both`，选路进入冲突待审，不产生交接。
- S09–S28 关键实测点：
  - S09：两组更换主体 ID（`ren`/`yun` 与 `qing`/`dan`）、物件（`jade-seal` 与 `bronze-map`）、模板前缀（`arc2`/`arc7`）与时间点（收信 `3/4`、回信 `5/6`）的非库房档案微世界，零公开报时，单次 `run_until` 由调度器在 T3/T4 唤醒乙、T5/T6 唤醒甲，全部走完询问→拒答→计划结束。
  - S10–S14：迟到与同刻投递 `learned_time` 精确等于实际获知时钟且首次审议前整批可见；同批两封冲突信一次审议出 `Both`；同刻新发信在同一钟点的下一轮③投递；去掉 T3 报时并在 T3 截止时甲 `perceived_time` 保持 2 不发起 `A>C`；丙在场/缺席成对运行中甲尝试前主体 JSON、动作与 `wake_basis` 完全相同而正式结果不同，且隐藏 `Rejected` 不触发额外思考。
  - S15–S19：同保管人两次独立目标争用同一灯仅 1 笔真实转出成功、第二次被 PR03 `Rejected` 重验拒绝且无回滚补偿；席位反转首轮对应改变、连续轮次 `s1,s2,s3 → s2,s3,s1 → s3,s1,s2` 轮转、非字典序改名映射与注册换序后相对顺序不变；`budget=0` 业务调用零次且时钟/游标/账本/审计前缀不变；四种预算模式与三个指定暂停位置续跑全业务轨迹与一次跑完完全一致；同刻循环故障触发 `same_time_limit` 后小预算分次不能绕过，无到期项时返回 `quiescent` 且目标保持追求中。
  - S20–S28：同批一失败一成功被 `delivery_blocked` 拦下且不半批审议，恢复后只补投剩余 1 条（已成功项观察 `obs_seq` 不变）；发信入队后异常、交接写后同步前异常、写前异常三类对账均只落定一次命令回执与外部记录并回到 S01 终局；真信封冲突持续锁定不改外部不偷走时钟，确认未写且否定证据使旧意向失效时经 `invalidated` 释放且不执行旧交接；T1 保存分叉改期、四类包语义篡改命中各自字段、冻结/归档旧引用拒写与合法恢复；执行间 `enqueue` 新投递可发现、改期旧时点不投递、远跨度一次长跳；S27 AST 与类级真实 spy 核验无案例/名字/灯分派，插入空闲主体不改变 a/b 业务结果。

### 小规模成本实验（实测数字，耗时只报不设跨机器门槛）

计量口径：真实子进程/调用计数来自 `LegacyBridge.metrics` 与真实 spy；「计时运行耗时」在不开启 `tracemalloc` 的正常运行上测得；「内存峰值」在**另一次独立运行**上开启 `tracemalloc` 测得（两者分开，不互相污染）。全部属于小规模计数，长历史与大分支矩阵不进入 `fast`/`full`。

**① 空闲跨度（同一未来报时信号，无中间提醒）**

| 终点跨度 | 实际停机时刻 | 推进时钟次数 | 跨空档长跳次数 | 批投递调用次数 | 总审议次数（初审2+稳态1） | 公开观察扫描人次 | 计时运行耗时（秒） | 独立内存运行峰值（字节） |
|---|---|---|---|---|---|---|---|---|
| 至 10 | 10 | 1 | 1 | 2 | 3 | 10 | 0.023020 | 117,345 |
| 至 1,000,000 | 1000000 | 1 | 1 | 2 | 3 | 10 | 0.021651 | 115,259 |

结论：跨度从 10 改为 1,000,000 时，空档上只有一次直达目标时点的时钟推进，推进次数与空档长度无关（初始终止时刻 T1 有初次接管工作，故 `advance_clock_calls` 总计 1 次、批投递 2 次含初次批次）。

**② 局部唤醒（N 名已初始化决策者，稳态一封定向信给中间席位主体，无连锁、无其他到期项）**

| 决策者数 N | 初审实际回合数 | 稳态实际重审回合数 | 稳态实际 `review` 调用 | 稳态公开观察扫描人次 | 初审+稳态总耗时（秒） | 唤醒队列峰值 |
|---|---|---|---|---|---|---|
| 4 | 4 | 1 | 1 | 8 | 0.066275 | 4 |
| 32 | 32 | 1 | 1 | 64 | 0.247070 | 32 |
| 128 | 128 | 1 | 1 | 256 | 0.941137 | 128 |

结论：初审 N 人各 1 次（符合初次接管规则）；稳态只重审 1 名收件人（`review` 调用 1 次）。注意 `steady_scanned_subjects` 统计的是本次运行报告收集的公开观察差分扫描人次，它随 N 线性增长——这正是第 6 节明示的「公开扫描过渡方案」边界。

**③ 合并唤醒（同一收件人同一时刻收到 1 / 8 / 32 封信）**

| 同批信件数 k | 实际投递成功数 | 稳态重审回合数 | 合并后保留观察引用数 | 本次运行批投递调用数 | 稳态耗时（秒） |
|---|---|---|---|---|---|
| 1 | 1 | 1 | 1 | 1 | 0.009089 |
| 8 | 8 | 1 | 8 | 1 | 0.024079 |
| 32 | 32 | 1 | 32 | 1 | 0.074031 |

结论：投递数精确分别为 1/8/32；合并后的唤醒引用数精确保留 1/8/32 条不同观察标识，实际重审均只有 1 次。

**④ 分段续跑四种模式对照（正常 S01 与拒绝 S02 环境）**

| 用例 | 模式 | 业务轨迹摘要前 12 位 | `review` | `preview` | `commit` | 批投递 | 推进时钟 | 队列峰值 | 纯计时耗时（秒） | 独立内存峰值（字节） |
|---|---|---|---|---|---|---|---|---|---|---|
| S01 | 一次跑完 | `249f8dd5a3e7` | 9 | 9 | 5 | 4 | 3 | 2 | 0.409055 | 587,831 |
| S01 | 逐单位 `step` | `249f8dd5a3e7` | 9 | 9 | 5 | 4 | 3 | 2 | 0.385268 | 560,837 |
| S01 | 交替 0/1/3 | `249f8dd5a3e7` | 9 | 9 | 5 | 4 | 3 | 2 | 0.399687 | 528,377 |
| S01 | 分时点 | `249f8dd5a3e7` | 9 | 9 | 5 | 4 | 3 | 2 | 0.389189 | 590,479 |
| S02 | 一次跑完 | `65103d7c77e3` | 6 | 6 | 3 | 4 | 3 | 2 | 0.227362 | 483,460 |
| S02 | 逐单位 `step` | `65103d7c77e3` | 6 | 6 | 3 | 4 | 3 | 2 | 0.236478 | 487,218 |
| S02 | 交替 0/1/3 | `65103d7c77e3` | 6 | 6 | 3 | 4 | 3 | 2 | 0.239260 | 449,590 |
| S02 | 分时点 | `65103d7c77e3` | 6 | 6 | 3 | 4 | 3 | 2 | 0.252612 | 417,676 |

结论：同一环境下四种模式的业务轨迹规范化摘要、`review`/`preview`/`commit`/批投递/推进时钟总数全部相同（分段只把同样的工作单位切到多次调用里执行，不引起额外业务重审）。分段模式之间的差别只在调度入口调用次数与墙钟开销，业务结果一致。

### 生产源码定向变异（冲突不变性 1/1 + 第二轮指定 3/3 + 首轮审计 6/6 + 原任务书 12/12，合计 22/22）

- 测量基准提交：`ecd2d83fc247d55874561931b71dbb5ad7a58334`（干净工作区提交后运行；其后仅 README 文档提交，`git diff ecd2d83fc247 HEAD -- '*.py'` 为空）。
- 方法与隔离：脚本 `.review-scratch/pr10_source_mutations.py` 在 `/tmp` 下复制干净工作副本，仅替换 `simulation/scheduling/*.py` 中唯一锚点（`count == 1`），`compile()` 通过后在临时副本中用 `SCHEDULING_CASE_ID` 精确跑单个目标用例（清除筛选、CI 与 `PYTHONOPTIMIZE` 环境变量，子进程 `python -B` 且 `PYTHONDONTWRITEBYTECODE=1`）。
- 命中硬条件：同一干净临时副本上目标用例基线 `rc == 0`；变异副本 `rc == 1` 且输出匹配 `^FAIL [^:\n]+: 字段 [^\n]*<指定标签>`（只匹配 `AssertionError` 的 `字段` 消息行；`NameError`/`TypeError`/导入失败/语法错误/其他字段失败均判 MISS，脚本结束删除整个临时目录）。
- 过程中真实修正记录：首次跑 M02 变异体自身漏写 `after_pend` 报 `NameError` 判 MISS、M11 锚点缩进不匹配判 MISS、随后 M05 改法在 T1 提前触顶未走到目标断言；均先修变异体或调整断言顺序使指定语义先行断言，未放宽任何断言条件，最终在上述干净提交上 12/12 全部命中。

**表 A：同刻冲突预算不变性守卫与第二轮复审指定守卫变异（4/4，全部在干净提交 `ecd2d83fc247` 上测得）**

| 编号 | 注入的生产错误 | 位置 | 用例 | 命中标签 | 基线→变异 rc |
|---|---|---|---|---|---|
| RM-C1 | 冲突核对退化为只查未消费改期，漏掉已执行仍生效的同刻改期 | `runner.py:218` | R11 | `reschedule_conflict` | 0→1 |
| RM-B1 | 撤掉公共入口共用引用检查中的换代检查 | `runner.py:277` | R08 | `r06_stale_runtime_rejected` | 0→1 |
| RM-B2 | 撤掉首次投递发起前对未消费接入输入的重读 | `runner.py:441` | R09 | `r07_pre_delivery_reread` | 0→1 |
| RM-B3 | 撤掉首次投递后/待对账对当前时刻输入的禁写 | `runner.py:230` | R09 | `r07_post_delivery_rejected` | 0→1 |

**表 B：首轮架构审计 R1–R5 守卫变异复核（6/6，同一提交）**

| 编号 | 注入的生产错误 | 位置 | 用例 | 命中标签 | 基线→变异 rc |
|---|---|---|---|---|---|
| RM-A1 | R1：恢复忽略目标分支业务日程前缀已变化，允许旧包覆盖已登记日程 | `checkpoint.py:333` | R01 | `schedule_prefix_stale_over_live_rejected` | 0→1 |
| RM-A2 | R2：同包重复接管守卫不核对当前 runtime 身份，把换代恢复也误拦为同代重复 | `checkpoint.py:343` | R02 | `r02_cross_runtime_allowed` | 0→1 |
| RM-A3 | R3：ExternalInput 构造放行 new_due < at 的必然非法改期 | `model.py:123` | R03 | `reschedule_new_due_before_at` | 0→1 |
| RM-A4 | R4：报时发件人忽略配置 signal_sender 直接回退默认来源 | `bridge.py:151` | R04 | `public_sender` | 0→1 |
| RM-A5a | R5a：同号信封复用核对漏掉接收人收件集合（只核发件人/主张/正文/送达时间） | `bridge.py:182` | R05 | `external_message_id_collision` | 0→1 |
| RM-A5b | R5b：同号信封复用核对漏掉送达时间 deliver_at（只核发件人/主张/正文/接收人） | `bridge.py:182` | R06 | `external_message_id_collision` | 0→1 |

**表 C：任务书原 12 项源码变异复核（12/12，同一提交）**

| 编号 | 注入的生产错误 | 位置 | 用例 | 命中标签 | 基线→变异 rc |
|---|---|---|---|---|---|
| M01 | 越过最早送达时点（取最晚未来时点替代最早到期时点） | `agenda.py:36` | S10 | `learned_time` | 0→1 |
| M02 | 半批先审议（适配层只投递首条且瞒报残留到期项） | `bridge.py:106` | S11 | `first_review_visible_set` | 0→1 |
| M03 | 后台时钟替代人物时间（每次推进时钟偷偷给主体塞可见观察） | `bridge.py:98` | S13 | `action_before_visible_time` | 0→1 |
| M04 | 隐藏后台结果触发额外思考（Rejected 结果直接生成新唤醒理由） | `runner.py:563` | S14 | `wake_basis` | 0→1 |
| M05 | 同人重复入队（同一轮参与者列表把同一主体重复排入两次） | `runner.py:467` | S11 | `review_count` | 0→1 |
| M06 | 忽略轮转游标（每轮固定从席位 0 开始） | `agenda.py:79` | S16 | `first_actor_by_round` | 0→1 |
| M07 | 零预算仍推进（把 budget=0 暗中改成 1 单位执行） | `runner.py:264` | S17 | `clock_delta` | 0→1 |
| M08 | 暂停后重置席位（每次续跑都把轮转游标重置为 0） | `runner.py:312` | S18 | `ordered_turns` | 0→1 |
| M09 | 未处理残留到期项（忽略投递后仍 pending 的到期项检查） | `runner.py:454` | S20 | `delivery_blocked` | 0→1 |
| M10 | 对账重新发送（对账落定后额外盲目重发一条新消息） | `bridge.py:239` | S21 | `message_count` | 0→1 |
| M11 | 恢复丢失已消费输入（恢复时不回填已消费输入记录） | `checkpoint.py:377` | S23 | `consumed_input_ids` | 0→1 |
| M12 | 改期仍使用旧时间（忽略 new_due 按原 deliver_at 改期） | `bridge.py:138` | S04 | `actual_delivery_time` | 0→1 |

## 附录：首轮架构审计（审查版本 `98c83c7`）R1–R5 修复对照与探针证据

审计探针为仓库外未改动脚本 `pr10_audit_98c83c7.py`（SHA-256 `b325f52d52f73623407713991741a46527c2dcc5e3c057307d6d40637053e7bb`，与下发附件逐字节一致）。修复前在 `98c83c7` 原样实测 **`PASS 3 FAIL 6 ERROR 0`（rc=1）**；三笔代码提交修复后在本机 Python 3.14.10 与 3.12.10 均原样实测 **`PASS 9 FAIL 0 ERROR`（rc=0）**，未给任何探针场景开特例。审查文档明确「只修调度层、对应测试和文档，不改 PR09 生产语义/验收 JSON/历史数据/既有测试预期，不新增通用事务框架」，本修复全部遵守。

| 评审项 | 修复前探针实测 | 当前唯一生效规则 | 仓库内独立测试 | 定向变异 |
|---|---|---|---|---|
| R1 恢复覆盖已登记日程（阻塞） | `FAIL R1 ('schedule_loss', 'C', ...)`（T1 后 enqueue 改期，再用旧包接管，改期丢失灯到丙） | 目标分支活跃驱动业务日程摘要 `schedule_state_digest` 必须与包快照一致；保存后新增日程或推进的分支拒绝旧包接管，拒绝在 `restore_plan_session` 之前，原会话代次/输入/账本/驱动不变 | R01（含原支保留改期停乙、从旧包 P 新分叉子支按原日程到丙、幂等与查询不拦正对照） | RM-A1 |
| R2 同包跨运行代次恢复误拦 | `FAIL R2 ('resume_generation', 2, ...)`（第二次 freeze/resume 后装同包触发 duplicate） | 同代重复守卫核对驱动绑定 `_bound_runtime_id == 分支当前 runtime_id`；换代只走前缀/登记/PR09 核验，旧驱动在恢复成功后才失效 | R02（freeze 两次、archive 两次、freeze/archive 混合两组合共四组正测 + 同代重复拒绝且原驱动不复活反测） | RM-A2 |
| R3 必然非法改期卡死 T2 | `FAIL R3 ('invalid_accepted', ...)`（`at=2,new_due=1` 被 enqueue 接受，两次 run 均在 T2 抛错） | `ExternalInput` 构造统一校验 `new_due >= at`（标签 `reschedule_new_due_before_at`），字典/构造/`start`/`enqueue`/恢复同走；批量原子拒绝；桥接保留时钟与目标状态动态校验 | R03（五种入口拒绝、混合批量有效项零入队、目标不存在 `reschedule_missing_delivery` 与已投递 `reschedule_not_pending` 运行期诊断不伪造消费、`new_due=at`/延至 T4 正对照） | RM-A3 |
| R4 报时来源配置未使用 | `FAIL R4 ('public_sender', ...)`（配置 C 却发出乙/甲） | 发件顺序单条显式 `sender` > 配置 `signal_sender` > 排序稳定的兼容默认；`is not None` 判断；信封与观察标「公开报时」，审计记录 `signal_sender_source` 与非角色主动发言说明 | R04（空串拒绝、配置覆盖、单条覆盖、登记顺序无关、无配置兼容、观察来源标签、恢复后保留） | RM-A4 |
| R5 同 ID 异内容信封误认成功（阻塞） | `FAIL R5a (... 'recipient' ...)`、`FAIL R5b (... 'delivery' ...)`（同号信封被冒认为已发送，输入标 consumed 灯到丙） | 无本调度输入写入凭据的既有同 `message_id` 信封一律直接拒绝抛 `SchedulingStateError`（`external_message_id_collision`），不冒认、不覆写、不标 consumed、不推进回合；已消费输入幂等重复不发送 | R05（收件人独立负例与幂等防重发）、R06（送达时间独立负例）、R07（同 `sent_time=3` 下 fact_time/update_mode/observation_type/claims/text/sender 单字段变体及全字段相同无写入凭据共 7 组） | RM-A5a（收件人）、RM-A5b（送达时间） |

## 8. 文档入口

- 相关模块功能底账：[`simulation/planning/README.md`](../planning/README.md)（PR09 计划与提交/对账）、[`simulation/history/README.md`](../history/README.md)（PR05 分支、冻结与检查点）、[`simulation/cognition/README.md`](../cognition/README.md)（PR04 信念与投递）、[`simulation/motivation/README.md`](../motivation/README.md)（PR08 目标与承诺）。
- 仓库分级命令与 CI 约定：根目录 `CONTRIBUTING.md` 第 4、5 节；仓库级说明见根目录 `README.md`。
- 历史架构依据：PR10 任务书（《CanonLint PR10｜有界自主运行与事件调度》）记录了当时的设计裁决与取舍原因，属于设计/任务文档；现行运行行为以本底账、`simulation/scheduling/` 代码和测试定义为准。
- **教程缺口**：目前尚无单独的「一步步操作教程」专文；可执行的中文操作示例请直接运行第 2 节的 `examples/scheduling_demo.py`，或在 Python 中按该脚本顺序调用公开接口。

---

## 附录：第二轮复审（审查版本 `055fc8f`）R6–R7 修复对照

两个探针均放在仓库外 `/tmp` 原样运行、未改一字：第一轮 `pr10_audit_98c83c7.py`（SHA-256 `b325f52d52f73623407713991741a46527c2dcc5e3c057307d6d40637053e7bb`），第二轮 `pr10_round2_055fc8f.py`（SHA-256 `7dc557b29df393c6aa6ca21b3e0e1cd62e3e223b731401a34d7c21b6f2a085a2`）。全程只改 `simulation/scheduling/`、`simulation/tests/run_scheduling_tests.py` 与本 README。

| 项 | 修复前（`055fc8f`）实测 | 修复后最终 head 实测 | 独立测试与变异 |
|---|---|---|---|
| R6 跨代旧驱动可 `enqueue` | 第二轮探针 `FAIL R6-freeze`、`FAIL R6-archive`（旧驱动 resume 后首次 `enqueue` 返回 True 改变日程摘要，合法 P 随后被 `schedule_prefix_diverged` 拒绝） | R6 提交后 `R6-freeze`/`R6-archive` 即转 PASS；最终第二轮探针 **`PASS 8 FAIL 0 ERROR`（rc=0）**，第一轮探针保持 **`PASS 9 FAIL 0 ERROR`（rc=0）** | R08（freeze/archive × 五种公共写入口各自独立新世界首次调用，外加待核对跨代不豁免；拒绝前后日程/审计/世界/计划/绑定不变；恢复后新驱动登记 T5 只消费一次灯到丙）+ 保留 R01 同代改期拒旧包对照；变异 RM-B1 |
| R7 暂停期追加同刻输入顺序矛盾 | 第二轮探针 `FAIL R7-pre`（投递后 `reschedule_not_pending` 灯到甲）、`FAIL R7-post`（`R7_accepted_after_delivery`） | 第二轮探针 **`PASS 8 FAIL 0 ERROR`**，同时旧探针 9/9 保持 | R09（四点表正反对照与业务轨迹、`learned_time=4`、交接次数、消费顺序一致比对）、R10（投递受阻追加与同号幂等、待对账禁写、同刻二轮、重复零预算、同刻多输入中途插入顺序与不重跑）；变异 RM-B2（撤投递前重读）、RM-B3（撤投递后禁写） |

原守卫全部保留并在代码提交 `ecd2d83fc247d55874561931b71dbb5ad7a58334` 上实测复核：同刻冲突守卫 1/1、第二轮守卫 3/3、首轮守卫 6/6、原任务书变异 12/12（合计 **22/22**）；后续仅 README 文档提交，所有 `.py` 与测试代码不变。

---

## 附录：同刻冲突改期预算不变性修复（审查反馈版本 `d6258e0`）

反馈实测：请求原定 T2 送达，指令一要求延迟到 T4，指令二要求仍在 T2 送达（同 `target` 同 `at=2`，`new_due` 4 vs 2）。原版冲突检查只读取 `unconsumed`（尚未消费）指令：计算预算 1 时指令一尚未消费、被 `reschedule_conflict` 拒绝（最终乙）；计算预算 2 时指令一已消费、进入 `unconsumed` 之外，指令二被错误接受并把投递改回 T2（最终丙）。

本模块原样复现结果与反馈表中的现象一致。根因修复（代码提交 `ecd2d83`）：`enqueue` 调用 `_check_conflicting_reschedules` 的既有输入参数由 `unconsumed` 改为全部已登记输入 `self._inputs.values()`——`self._inputs` 不随消费删除条目，且只有成功执行的输入才会写入 `_consumed_inputs`，因此已执行且仍生效的改期始终留在核对范围内。修复后预算 1 与预算 2 均在第二条 `enqueue` 时以同一标签 `reschedule_conflict` 拒绝（含混合批次原子拒绝、摘要与注册表不变），续跑后最终保管人均为乙、交接为空、请求实际在 T4 送达（`learned_time=4`）、消费顺序完全一致；同时保留同值改期不误判冲突与不同 `at` 时点连续改期合法两条正对照。回归用例 `R11`；定向变异 `RM-C1`（退回只查未消费指令）精确命中 `reschedule_conflict`，连同其余三组复核合计 **22/22**（代码基准 `ecd2d83fc247d55874561931b71dbb5ad7a58334`，其后仅 README 提交，`.py` 零差异）。
