# 有限条件计划与多主体协作（`simulation/planning/`）

## 1. 功能名、产品状态、一句话说明

- **功能名**：复合条件计划与多主体协作（PR09 参考实现）。
- **产品状态**：实验性功能（当前主线新增模块，有限域初版）。只在显式声明、编译通过的有限计划模板内按本人可见证据逐步推进，每步最多产生一项外部写入；不是通用自主规划器。
- **一句话说明**：让已经作出承诺的人，只根据自己实际收到的消息和已应用的目标决定，分多次完成一件需要别人配合的事；对方可以拒绝、拖延、沉默或失败，而已经发生的历史不能被后续失败或计划终止悄悄抹掉。

## 2. 它能解决什么问题

用本仓库首个演示场景说清：铜灯（`lamp`）目前在乙手中，甲想在 T4 前让丙成为保管人（`custodian(lamp)` 为丙）。甲在 T1 能做的是**向乙发请求**，不能替乙答应；乙收到请求后由乙自己的目标、角色与偏好独立决定是否交接或回绝；甲在 T3 只有在本人相信自己已持灯、且当轮目标审议给出可执行转交意向时才尝试转交。如果丙其实不在交接地点而甲不知道，第二次交接会被交接规则拒绝，但乙交给甲那一步已经发生、灯仍留在甲手里。本模块让这三类历史（乙配合、乙拒绝、乙沉默或甲错误信念导致失败）都能从本人证据与真实历史分别解释，而不是最后由后台直接改写一个结局。

## 3. 使用入口和一个最小例子

### 可运行入口

| 入口 | 命令 | 是否写世界/落盘 |
|---|---|---|
| 规划独立测试套件（P01–P33 共 33 项） | `python3 -B simulation/tests/run_planning_tests.py` | 只在临时测试世界运行，测试后临时目录清理 |
| 中文时序对照演示 | `python3 -B examples/planning_demo.py` | 只在临时演示世界运行，打印人物可见/后台分栏表与无后台字段的主体 JSON |
| 单用例定向（L0） | `python3 -B tools/check.py case planning P01`（或 `P32`） | 只跑指定用例 |
| 规划模块分组（L1，6 套） | `python3 -B tools/check.py module planning` | 规划、动力、机会、认知、执行、历史六套原规模运行 |
| 快速回归（L2，9 套） | `python3 -B tools/check.py fast` | 九套仿真套件原规模运行（含 H71 `full-100x100`） |

原生套件支持 `PLANNING_CASE_ID`（精确编号如 `P32`）与 `PLANNING_FILTER`（名称子串），两者同时设置、零匹配、多匹配、CI 环境设置筛选或解释器带 `-O` 关闭断言时均以非零码拒绝。

### 最小代码例子（只读编译与效果构造，不写世界）

下面这段代码可在仓库根目录直接运行：它把一份声明式模板编译校验、注册进模板库，并把一个已构造的行动标识（`ActionRef`）编译成消息参数——全程纯函数，不触碰分支或世界。若只观察公开结果，屏幕上会打印编译后的节点数、模板摘要前 12 位和消息预计送达时间 `2`：

```python
from simulation.opportunity.model import ActionRef, Window
from simulation.planning import (EffectBinding, Guard, Node, PlanTemplate,
                                 TemplateRegistry, build_effect, compile_template, validate_binding)

binding = EffectBinding(
    action_type="request_transfer", kind="message",
    param_keys=("receiver", "item", "request_code"), receiver_param="receiver",
    claims=(("lamp_request", "$param:item", "open", False),
            ("request_code", "$param:item", "$param:request_code", False)),
)
tpl = compile_template(PlanTemplate(
    template_id="demo-tpl", version=1, owner_role="requester",
    goal_template_id="demo-goal-template", entry="send_req",
    nodes=(
        Node("send_req", "send", next="wait_reply", method_id="m_req", action_type="request_transfer"),
        Node("wait_reply", "await", next="end_node", allow_infinite=True,
             wake_guards=(Guard("wake-any", "belief_status",
                                (("axis", "lamp_request"), ("subject", "lamp"),
                                 ("value", "open"), ("status", "True"))),)),
        Node("end_node", "end", end_reason="route_finished"),
    ),
), bindings=[binding])

registry = TemplateRegistry([tpl], bindings=[binding])   # 注册库只存声明；同号同内容幂等、异内容拒绝
act = ActionRef("user-1", "request_transfer",
                (("receiver", "user-2"), ("item", "lamp"), ("request_code", "user-1-rq-1")),
                window=Window(1, 1, duration=0))
validate_binding(act, subject_id="user-1", binding=binding)
eff = build_effect(act, binding=binding, command_id="cmd-demo-1", clock_now=1)
print(len(registry.get("demo-tpl", 1).nodes), tpl.digest()[:12], eff.to_send_kwargs()["deliver_at"])
# 输出三列：3 <12位摘要> 2（digest 前 12 位随声明内容固定，不写死在此说明中）
```

若要推进完整会话，调用顺序固定为（详见附录 A）：`PlanSession.start`（建会话）→ `session.review`（PR08 审议并经 `apply_for` 应用目标账本）→ `session.preview_step`（纯预览，返回主体步 `SubjectStep` 与后台票 `StepTicket`）→ `session.commit_step`（唯一正式写入入口）→ 需要时对账 `session.reconcile`；配套保存/恢复用 `save_plan_checkpoint` / `restore_plan_session`。

## 4. 正式支持的范围

按使用者想做的事分组（生产模块不含铜灯、人物名、T1/T3 或场景编号常量，已用搜索核对）：

1. **声明、编译与注册计划模板**
   - 支持五种节点：`choose`（条件分支）、`send`（发一条有明确接收者的结构化消息）、`attempt`（现场保管交接，生成且只生成一份 PR03 `EventProposal`）、`await`（等待可见反馈或公开时限）、`end`（方案终点，保留方案结束理由）。
   - 默认规模上限每模板 32 节点、64 边，可通过 `TemplateLimits` 或 `max_nodes`/`max_edges` 显式配置。编译时静态检查：唯一入口、节点/后继存在、无孤儿、无环（含 `await` 自循环）、所有非等待路径终点都是带 `end_reason` 的 `end` 节点、`send`/`attempt` 后继先到 `await` 或 `end`、守卫参数 `$param:` 均在 `param_keys` 声明、动作类型有适配绑定且 `attempt` 方法 `Window.duration` 为 `0`（瞬时交接，不虚构在途状态）。
   - `TemplateRegistry` 以 `(template_id, version)` 绑定规范化内容：同内容重复注册幂等、同号异内容拒绝、枚举顺序与注册顺序无关。执行中的 `PlanInstance` 固定原模板版本与摘要。
   - 主体只能从**本人已学模板清单**取得模板（会话配置 `repertoire` 记录 `source` 与 `source_ref`）；注册进库不等于主体已经学会。本轮模板知识来自显式初始知识配置，不声称已实现自主发明或社会传播。
2. **白名单主体投影与四值纯选路**
   - `SubjectPlanInput` 只含本人视图、同视图生成的 PR07 菜单、公开目标投影、已核验意向公开字段、本人计划公开进度、已学模板（含来源）与本人角色、公开序号提示；拒绝未知字段、整本目标账本、预览/应用记录对象、分支 ID、运行实例、世界/账本摘要、执行计数与预算字段。
   - 唯一选路函数 `policy.choose_step(subject_input)` 是纯函数（只 1 个参数，AST 禁止导入分支/运行时/执行后台模块），预览、提交前重算共用同一路径。可跨过无副作用的判断节点和已满足唤醒的 `await` 门，最多停在一个写入节点。
   - 模板选择按已采纳目标、已学清单、角色资格、入口守卫、完整意向与公开 `priority` 优先序过滤；多个相容方案无明确优先序或最高优先并列时返回 `undecided`（未决），绝不取列表首项。活动计划延续优先；换方案走 `start_alternative_plan` 另立实例并记录 `supersedes` 链，旧图无环。
3. **目标审议接线与硬约束**
   - `session.review` 在会话内部构造 PR07 菜单与 PR08 输入，调用 `preview_decision` 后经 `MotivationBook.apply_for` 校验并接收新目标书（兼容 `changed=False` 的有效重审），绝不接受调用者自造的 `preview`/`subject_input`/`ledger`。审议只更新目标账本，不写世界、不推进时钟。
   - 新的 `send` 或 `attempt` 必须具备真实已应用、未消耗的完整审议：预览 `completion` 为 `complete`、目标 `state` 为 `adopted` 且承诺有效、不在 `pending_review_keys` 中、意向 `schedulable_now` 为 True 且 `for_goal_id`/`method_id`/`action_key`/`action` 与当前节点及方法双向匹配；`deferred_action_intention`（延期意向）、空意向、平手未决或纯旧承诺都不能启动外部写入。纯可见进度登记与方案终止不要求可执行行动意向。恢复后绝不补造旧意向，必须重新 `review`。
4. **单步提交、异常对账与两类预算**
   - 全部正式写入经 `PlanSession.commit_step`：同一分支单写锁内先查会话代次、分支实例与运行实例、待核对锁、命令索引（已完成且内容相同只返回原回执并标 `replayed`，同号异内容立即拒绝），再核票据版本/视图/菜单/时钟/运行时版本/执行前缀与完整重选结果，最后执行一项或记录一次纯进度。
   - 发消息只走 `Branch.send_message`（入队成功只代表发出，不代表已读或同意）；交接走 `branch.execute_event(proposal, sync_cognition=False)` 登记结果后再 `branch.sync_cognition()`。提案事件 ID 与消息 ID 由内部命令 ID 确定性派生，调用者不能另塞提案或换动作。
   - 异常时先登记的不可变 `prepared` 记录保留在会话待核对区并封锁新外部写入；`reconcile()` 用 `runtime.execution_lookup`、`cognition.messages()`、`deliveries()` 与已消费事件核对：已发生且内容一致只补同步与一次计划书落账，未发生且前缀严格未变才允许同 ID 受控重试，判明不了就保留待核对，绝不换 ID 再发一次。
   - PR08 `review_budget` 原样传给 `preview_decision`（零审议预算按 PR08 规则只撤失效依据并保留待审）；PR09 `step_budget=0` 传给 `commit_step` 时不执行、不写回执、不移动游标、不作失败、不消耗机会，原时刻给正预算后可继续用同一票。一次调用最多消耗一个正式步骤名额。`Window.allows_start` 分别作用于主体感知时刻与提交时真实时钟（区分 `departure` 与 `arrival` 判据）；时钟前进错过窗口允许错过，不回填过去。

## 5. 怎样理解结果

### 守卫与选路四值（沿用 `simulation.Status`）

| 状态值 | 含义 | 在本模块中的典型例子 |
|---|---|---|
| `True`（真） | 命题有支持、无否定 | 甲当前相信 `custodian`（保管人）为甲本人；本地已收回执中存在当前请求号对应的结构化拒信 |
| `False`（假） | 命题无支持、有否定（含排他轴最新窗口他值支持） | 甲仍相信灯在乙手中，因此 `custodian(lamp)=甲` 为 `False`；或没有任何匹配当前请求号的拒信回执（对“有无此条回执”谓词为 `False`，**不等于对方拒绝**） |
| `Unknown`（未知） | 无支持、无否定，或参数未解析/感知时刻未知 | 从未有任何保管信息；或守卫引用的 `$param:` 实参尚未解析出来。竞争路线出现 `Unknown` 时选路先等待 |
| `Both`（冲突） | 支持与否定同时存在 | 同一事实时点收到两条冲突保管消息，甲 `belief_status` 为 `Both`；进入冲突待审，不走 `else` 也不当拒绝 |

### `choose_step` 选路规则与 `SubjectStep` 字段

- 多个守卫结果合成：至少两个 `True` → `ambiguous`（歧义未决，不看列表顺序）；恰好一个 `True` 且其余均为 `False`（或被显式 `exclusive_group` 排除的竞争 `Unknown`）→ 前进到该分支目标；仍有竞争 `Unknown` 或出现 `Both` → 分别 `wait`（等待）或 `conflict`（冲突待审）；没有 `True` 且含 `Both` → `conflict`；没有 `True`/`Both` 但含 `Unknown` → `wait`；全部 `False` → 仅当声明了显式 `else_target` 才前进，否则停在原处 `wait`（`all_false_no_else`）。
- `await` 门：任一唤醒守卫为 `True` 或 `Both`（`Both` 放行到后续判断处理冲突）或显式 `timeout_at` 已到期（按 `view.perceived_time` 判断）才穿过；否则返回 `wait`（`awaiting_signal`），不轮询忙转、不自动快进、不代人回应。同刻回信与超时同时成立时，外部先投递本批到期消息，选路在 `choose` 节点优先看到明确的拒绝或有效证据，超时只负责打开等待门。

| `SubjectStep` 字段 | 含义 |
|---|---|
| `selection_type`（选择类型） | `send` / `attempt`（写入步，带公开 `action`）或 `end` / `progress` / `conflict`（纯进度步）或 `wait` / `ambiguous` / `undecided` / `need_review`（不发出写票） |
| `node_id` / `base_node_id` / `path` | 本次停下的节点、进入预览前的游标位置、途中跨过的无副作用节点序列 |
| `visible_basis`（可见依据） | 守卫四值与命题字段、本地回执/证据引用、公开意向标识；`claimed_sender` 匹配会显式标 `identity_basis: claimed_sender`（身份依赖发件人自称，属主观判断而非身份认证） |
| `wait_reason`（等待/不执行原因） | 固定公开白名单原因码（如 `awaiting_signal`、`guard_unknown`、`no_current_intention`、`intention_mismatch`、`conflict_guard`），绝不携带后台拒绝理由、内部错误或预算/审计信息 |
| `end_reason`（方案结束理由） | 模板 `end` 节点声明的方案路线结束理由；**只结束这份办法，不等于目标达成或目标放弃** |

### 后台结果与本人进度分开

| 后台结果（`StepReceipt.result` / PR03） | 后台计划与世界处理 | 本人可见侧看到什么 |
|---|---|---|
| `Committed`（已提交） | 正式世界写入成功，保留事件 ID 与实际记录引用，随后同步认知；事件本身不可逆 | 仅在可见性规则把交接观察投给本人时，本人视图才获得新信念；无观察时本人计划进度只记 `attempt_pending_feedback`（已尝试待反馈） |
| `Rejected`（规则拒绝） | 世界无写入。保留已尝试回执与此前步骤；不自动发拒信、不撤销上一步、不关闭目标 | 无结果观察时本人计划进度同样是 `attempt_pending_feedback`（不知道被拒原因） |
| `Unresolved` / `Conflict`（未决/冲突） | 世界无写入，原样保存 `Unresolved`/`Conflict` 结果，停止有关结算，游标留在原尝试节点不前进到下一步 | 不声明物理失败；意向已消耗，须新依据重新审议后才可发起新尝试 |
| `Duplicate`（重复） | 只有本会话已登记同一尝试、同一内容与外部记录时才可对账；非本会话登记的同号结果直接拒绝并进入待核对，绝不计第二次成功 | 不当作一次新的成功 |
| `Error`（工程错误） | PR03 返回 `Error` 或调用抛异常时保留待核对状态并抛 `PendingReconciliationError`，封锁新写；`reconcile` 核对未写且前缀未变时以同一 `event_id` 受控重试，不把工程故障写成世界内原因 | 主体侧不收到工程错误码 |
| 消息入队成功 | 记 `message_id`（与 `event_id` 分字段存储）、正文/主张、收发者、发送与预计送达时刻，回执 `result="Enqueued"` | 发件人知道自己发出了信（`subject_progress="message_sent_awaiting_delivery"`），不知道对方是否收到或同意 |

### 目标事实与计划进度只各管一处

- **目标完成事实只读 PR08**：`state`（目标生命周期状态）、`subjective_satisfied`（主体自评满足）、`progress_status`（当前进度四值）、`satisfied_fact_time`（满足事实时点）都从当前有效 `GoalLedger`（经 `session.goal_entry` 或 `session.goal_book` 查询）读取；PR09 计划书、`StepReceipt`、演示与报告都不另存一套“曾经完成”状态机，方案终止不会把目标标为完成（M16）。
- **计划实例字段只描述这份办法走到哪**：`status`（计划状态：`active` 进行中、`pending_review` 冲突待审、`ended` 方案路线已结束、`superseded` 已被新方案替代）、`end_reason`（方案路线结束理由，不是目标达成原因）、`progress_version`（计划进度版本，纯进度无变化或等待不变时不增加）、`supersedes`（被替代旧实例 ID）、`request_code`（公开请求关联码，由发件人 ID 与发件人本地公开序号生成，不含世界真值、历史身份或审计序号）。

## 6. 现在明确做不到的事

- **不做通用自主规划/全局调度**：不能任意搜索非声明模板、不能多分支并发写同一分支、不能一轮连续执行多个外部写入（每次 `commit_step` 最多一项）。
- **不保证跨进程断电事务恢复**：只对进程存活期间的异常中断提供 `prepared` 登记与 `reconcile` 核对；不承诺机器断电或两个进程同时写时的恢复。外部时钟和投递在会话调用之间由驱动方推进。
- **物理事件与消息适配有限**：`attempt` 仅支持 `Window.duration=0` 的现场 `custody_transfer`（保管权交接，只改 `custodian`，不改所有权或位置）；其他 `event_type` 在绑定注册时拒绝，不为非瞬时动作虚构在途状态。消息正文必须由声明与行动参数确定，纯文本关键词不会直接产生正式拒绝或关闭效果。
- **无身份认证、无 LLM、无自主学模板**：`claimed_sender` 只是发件人自称来源，匹配它只算主观判断；不接真实 LLM，不从任意自然语言生成可执行模板，不做模板自主发明或社会传播，不建模接收人丙的主动同意。
- **不代写世界内拒绝事件**：PR03 拒绝交接后不会自动补写“拒收事件”或回滚此前交接；也不把展示用派生状态或后台分析可行项当作已验证的模拟事实。旧 PR05 裸检查点缺目标/计划配套材料时明确报缺失，不能初始化空账本冒充恢复成功。

## 7. 维护地图

### 要改什么去哪里、用什么证明

| 要改什么 | 主要代码 | 现有测试证据 |
|---|---|---|
| 修改模型字段、深冻结或状态白名单 | `simulation/planning/model.py` | P01（深冻结/外部引用隔离/`PlanBook` 一目标一活跃约束）、P29（`supersedes` 链） |
| 模板静态规则、上限或注册幂等 | `simulation/planning/templates.py` | P02、P03、P04（环/自循环/孤儿/无终点/后继/漏参/同号异内容/非瞬时拒绝） |
| 行动绑定、消息/提案构造 | `simulation/planning/bindings.py` | P05、P21、P22（双向参数、`key` 重算、外部 ID 占用、`Unresolved`/`Error` 不伪造失败） |
| 主体输入白名单与公开步结构 | `simulation/planning/subject.py` | P06、P23、P25（后台键拒绝、菜单拼接拒绝、顶层字段精确集） |
| 选路四值规则、守卫、模板选择 | `simulation/planning/policy.py` | P11、P12、P14、P16、P25（四值、平手、Both、Unknown、`allows_start`、纯签名/AST 禁后台导入） |
| 会话生命周期、审议接线、提交与对账 | `simulation/planning/session.py` | P07–P10、P13–P22、P28、P30、P31（唯一写会话、已应用意向、异常锁、去重、预算） |
| 配套检查点与恢复核验 | `simulation/planning/checkpoint.py` | P27、P28、P29、P31（三分叉、冻结/归档恢复、旧包覆盖/异管理器/裸快照拒绝） |
| 测试夹具与场景驱动（测试维护，非生成器产出） | `simulation/tests/planning_fixture.py`、`simulation/tests/planning_scenarios.py` | 测试目录自包含，不导入任何旧测试模块作为业务基础；由 P07、P17–P31 驱动 |
| 独立验收预期文件 | `simulation/tests/pr09_acceptance.json` | 与原始附件逐字节相同（SHA-256 `8cea5cc1affb57344cfacd4a8a5a62fb6c06150c1ee6038d248426ee5dce081e`，P17–P19 每次断言前校验），测试只读 `expected` 用于最终断言 |
| 分级入口与 CI 接线 | `tools/check.py`、`.github/workflows/canonlint.yml`、`CONTRIBUTING.md`、`simulation/tests/run_opportunity_tests.py`（O33） | P33、O33、`tests/test_docs.py`、`tools/tests/run_check_tests.py` |

**三个唯一实现位置（改代码时不得旁路）**：
1. 选路只在 `simulation/planning/policy.py` 的 `choose_step`（预览 `preview_step` 与提交前重算 `commit_step` 内部 `_compute_preview_bundle` 都调它）。
2. 正式外部写入只在 `PlanSession.commit_step`（内部固定分派走 PR05 `Branch.send_message` 或 `Branch.execute_event` + `sync_cognition`），对账只在 `reconcile` 补同步或同 ID 受控重试。
3. 目标完成事实只在 PR08 `GoalLedger` / `preview_decision` + `apply_decision` 维护。

**角色标签映射说明**：仓库卡片 ID 要求小写，因此测试世界实体 ID 用 `a`/`b`/`c`（分别对应人读标签 A/B/C），映射只在测试侧 `planning_fixture.ROLE_LABEL` 与验收对照边界执行；生产 `simulation/planning/` 中没有任何人物或物品名映射。

### 测试分级与套件实测（代码提交 `36313afacee2` 上的 `.py` 实测，后续仅改 README）

- `simulation/tests/run_planning_tests.py`：字面量 `CHECKS` 共 **33 项（P01–P33）**，全部通过；调度器 AST 精确预期识别 **33** 个唯一用例；文件内只有一处 `print(f"PASS {name}")` 形式的通过打印。支持 `PLANNING_CASE_ID`、`PLANNING_FILTER` 及 CI/`-O` 守卫（P33 用真实子进程逐项验证非零退出）。
- `python3 -B tools/check.py module planning`：**6 套共 454 PASS / 0 FAIL**（规划 33 + 动力 102 + 机会 46 + 认知 83 + 执行 71 + 历史 119），H71 为原规模 `full-100x100`。
- `python3 -B tools/check.py fast`：**9 套共 624 PASS / 0 FAIL**（原 8 套 591 + 规划 33），`tools/check.py`、CI 工作流、`CONTRIBUTING.md` 与磁盘仿真入口四方清单对账通过。
- 双 Python 完整 L3（19 套）与 GitHub CI 四项在最终提交上的实测结果见 PR 正文（随提交后 CI 一并回填）。

### 实验与验收摘要

A01–A12 全部逐字段命中独立验收预期（详见附录 C）。B1（A01 vs A05）第二次尝试前主体输入逐字节一致、无结果观察变体在尝试后主体视图也一致而后台一允一拒；B2（A03 vs A06）主体输入与等待理由一致而真实保管人不同（已先验证差异存在）；B3 请求码关联/否定极性/纯文本/`claimed_sender` 主观标记与 B4 换序/等价改名/平手均有专测（P23–P26）。C1–C4（P27–P30）覆盖三分叉、冻结/归档恢复、旧包覆盖拒绝与过期票和真实规则拒绝分列；D（P31–P32）四种运行方式的有序正式作用、可见消息、本人视图、目标业务字段和终局差分全部一致，且非库房「档案询问与拒绝回信」微型用例在同一 `choose_step` 与消息适配器下通过。

### 变异与假数据注入证据（两张表分开）

**第一类：假数据输入注入（生产源码零改动，直接在干净进程调用公开接口喂入伪造输入）**。全部 6 项被对应 `PlanningError` 子类拒绝，且外部副作用计数不变：

| 编号 | 注入的假数据 | 实际异常类型 | 拒绝信息摘要 | 副作用核对 |
|---|---|---|---|---|
| FD01 | SubjectPlanInput 塞入含 ledger_digest 的伪造 plan 字典 | `PlanningInputError` | plan 公开字段不完整或含未知键：缺 ['end_reason', 'goal_id', 'node_id', 'params', 'plan_id', 'progress_ | 零副作用：True |
| FD02 | 调用者向 session.review 传自造假 preview 对象 | `PlanningInputError` | review 不接受调用者提供预览/输入/账本对象：['preview']（只能由会话内部构造并经 apply_for 校验） | 零副作用：True |
| FD03 | 已完成命令 command_id 搭配不同内容重签票重交 | `PlanningInputError` | 字段 command_conflict 同号异内容命令拒绝：pcmd-eaee3963e0953c8be90e4154253e5f4c | 零副作用：True |
| FD04 | commit_step 调用者另塞 actor/receiver 参数 | `PlanningInputError` | 字段 commit_no_caller commit_step 不接受调用者指定演员/收件人/提案/选择：['actor', 'receiver'] | 零副作用：True |
| FD05 | 保留旧 key 但改 receiver 的伪造 ActionRef 字典 | `PlanningInputError` | 行动 key 与按内容重算不符：声明 key='["a","request_transfer",[["deliver_at",2],["item","lamp"],["rece | 零副作用：True |
| FD06 | 把缺目标/计划配套的 PR05 裸检查点传给 restore_plan_session | `PlanCheckpointError` | bundle 必须是 PlanCheckpointBundle，得到 Checkpoint | 零副作用：True |

**第二类：生产源码定向变异（M01–M16，改生产守卫，16/16 按指定语义标签命中）**。测量基准代码提交 `36313afacee2c654077636148bd4d62dea12bc3c`（其后仅 `simulation/planning/README.md` 文档提交，`simulation/`、`tools/`、`examples/` 的 `.py` 与测试文件均未改动）。

- **隔离与判定规则**：在 `/tmp/pr09-mut-*` 临时副本中只改 `simulation/planning/*.py`（仓库工作区零改动，跑完整个临时目录删除）；子进程 `python -B` 与 `PYTHONDONTWRITEBYTECODE=1`，用 `PLANNING_CASE_ID` 精确跑单个目标用例并清除其他筛选与 CI 变量。
- **命中硬条件（四项同时满足）**：① 生产文件锚点子串 `count == 1`；② `compile()` 语法检查通过；③ 干净临时副本跑同一用例基线 `rc == 0`；④ 变异副本 `rc != 0`（实测全为 `1`）且 `stdout+stderr` 匹配正则 `^FAIL [^:\n]+: 字段 [^\n]*<标签>`——该正则要求 `FAIL` 后第一个冒号紧跟 `字段 <标签>`，只有测试 `AssertionError` 消息是这个格式，非零异常（如 `TypeError`/`PlanningInputError`）或导入失败都**不会**被计为命中。
- **结果**：M01–M16 共 **16/16** 命中对应任务书字段标签，无未命中项；还原靠临时副本用完即删，测量后干净工作区套件 33 项仍全绿。

| 编号 | 故意放入的生产错误 | 文件:行号 | 锚点改动摘要（单行 before → after） | 用例 | 命中标签 | 基线→变异 rc | 实际 FAIL 行（截断展示） |
|---|---|---|---|---|---|---|---|
| M01 | 主体输入携带额外账本摘要计数键 | `simulation/planning/subject.py:239` | `"public_seq_hint": self.public_seq_hint, }` → `"public_seq_hint": self.public_seq_hint, "goal_ledger_summary_count": len(se…` | P06 | `subject_input_equal` | 0→1 | FAIL P06 主体计划输入白名单与后台字段隔离: 字段 subject_input_equal 主体输入顶层字段超集：['goal_ledger_summary_count', 'goals', 'intention |
| M02 | await 无唤醒信号也未超时仍穿过等待门 | `simulation/planning/policy.py:221` | `if not wake_ids and not timed_out:` → `if False:` | P20 | `receiver_before_delivery` | 0→1 | FAIL P20 异常对账写锁与前缀保护、过期票据: 字段 receiver_before_delivery 无回复且未到时限时必须停在 await 等待：{'subject_id': 'a', 'node_id': ' |
| M03 | 消息匹配忽略命题取值（非拒信取值冒充拒信） | `simulation/planning/policy.py:67` | `if c[0] == axis and c[2] == val and bool(c[3]) == neg and (subj is None or c…` → `if c[0] == axis and True and bool(c[3]) == neg and (subj is None or c[1] == …` | P25 | `refusal_preserved` | 0→1 | FAIL P25 B3 请求关联否定文本与声称来源边界: 字段 refusal_preserved accepted 取值必须判 False：Status.TRUE |
| M04 | 已消耗意向不再标记为不可用 | `simulation/planning/session.py:508` | `if ar is None or ar.consumed or ar.preview.completion != "complete": return …` → `if ar is None: return None` | P14 | `applied_intention_only` | 0→1 | FAIL P14 已应用意向硬约束与窗口判据: 字段 applied_intention_only 已消耗的发信意向不得在未重新 review 时重复返回 |
| M05 | validate_binding 跳过 expected_params 参数值核验 | `simulation/planning/bindings.py:229` | `if expected_params is not None:` → `if False:` | P05 | `exact_action_binding` | 0→1 | FAIL P05 validate_binding 与 build_effect 双向精确绑定: 字段 P05_exact_action_binding 应抛 <class 'simulation.planning.er |
| M06 | message_match 忽略关联 subject（旧请求拒信串到当前请求） | `simulation/planning/policy.py:67` | `if c[0] == axis and c[2] == val and bool(c[3]) == neg and (subj is None or c…` → `if c[0] == axis and c[2] == val and bool(c[3]) == neg and True:` | P25 | `request_correlation` | 0→1 | FAIL P25 B3 请求关联否定文本与声称来源边界: 字段 request_correlation 旧请求/否定/纯文本不得放行当前拒绝节点：{'subject_id': 'a', 'node_id': 'n_end |
| M07 | Both 冲突不走冲突待审而落入 else/False 分支 | `simulation/planning/policy.py:179` | `has_both = any(st is Status.BOTH for _, _, st in case_evals) has_unknown = a…` → `has_both = any(st is Status.BOTH for _, _, st in case_evals) has_unknown = a…` | P11 | `guard_status` | 0→1 | FAIL P11 四值守卫选路与换序不变: 字段 guard_status Both 必须冲突待审不得走 else：{'subject_id': 'u_both', 'node_id': 'e_else', 'base_ |
| M08 | 窗口检查改用出发区间端点比较替代 Window.allows_start（忽略 arrival 判据） | `simulation/planning/policy.py:247` | `if view.perceived_time is None or not win.allows_start(view.perceived_time):` → `if view.perceived_time is None or not (win.start <= view.perceived_time <= w…` | P14 | `window_basis` | 0→1 | FAIL P14 已应用意向硬约束与窗口判据: 字段 window_basis 在 t=18 arrival 窗口判定错误：{'subject_id': 'u-w', 'node_id': 'att', 'base_no |
| M09 | preview_step 预览时递增计划书版本 | `simulation/planning/session.py:707` | `return StepPreview(step=step, ticket=ticket)` → `self._plan_book = PlanBook(book_version=self._plan_book.book_version + 1, in…` | P13 | `preview_side_effects` | 0→1 | FAIL P13 预览十次零副作用与凭据字段: 字段 preview_side_effects 十次预览输出必须一致 |
| M10 | commit_step 跳过票据新鲜度与重选一致性核验 | `simulation/planning/session.py:926` | `self._assert_ticket_fresh(ticket, inst_base_for_version) if step_budget == 0…` → `# [M10 变异] 跳过票据新鲜度与重选一致性核验，按票据内嵌步骤与当前时钟重新构造效果执行 step_re = ticket.subject_ste…` | P20 | `stale_ticket` | 0→1 | FAIL P20 异常对账写锁与前缀保护、过期票据: 字段 stale_ticket 视图已变旧票必须按过期拒绝 |
| M11 | 交接提案时间填过去时刻使原可成功交接被规则拒（破坏首次提交前缀） | `simulation/planning/bindings.py:296` | `participants=(("receiver", receiver),), objects=(item,), at=clock_now,` → `participants=(("receiver", receiver),), objects=(item,), at=clock_now - 1,` | P18 | `committed_prefix` | 0→1 | FAIL P18 实验 A05–A08 独立验收与 Both 边界: 字段 committed_prefix 第一次交接成功不得被后续失败撤销或跳过规则：{'messages': ['request'], 'attemp |
| M12 | reconcile 对已写世界的正式事件视而不见导致恢复流程卡死/误判 | `simulation/planning/session.py:1110` | `rec = branch.runtime.execution_lookup(cmd.event_id)` → `rec = None` | P20 | `external_effect_count` | 0→1 | FAIL P20 异常对账写锁与前缀保护、过期票据: 字段 external_effect_count 已写世界仅同步中断的尝试必须能 reconcile 完成：PendingReconciliationError: 字 |
| M13 | 去掉旧会话关闭与活动令牌隔离校验 | `simulation/planning/session.py:375` | `if self._closed: raise SessionFrozenError(f"会话已失效（{self._close_reason or 'cl…` → `holder = self._holder()` | P28 | `session_generation` | 0→1 | FAIL P28 C2 冻结归档恢复与旧会话旧票兄弟票拒绝: 字段 session_generation 应抛 <class 'simulation.planning.errors.SessionFrozenError' |
| M14 | step_budget=0 仍继续执行消耗机会 | `simulation/planning/session.py:928` | `if step_budget == 0:` → `if False:` | P19 | `step_budget_zero` | 0→1 | FAIL P19 实验 A09–A12 独立验收与故障对账计数: 字段 step_budget_zero 零步骤预算不执行不写回执 |
| M15 | 主体模板投影混入所有主体的已学模板清单 | `simulation/planning/session.py:598` | `for _, tid, ver, src, sref in self.config.repertoire_for(subject_id)]` → `for _, tid, ver, src, sref in self.config.repertoire]` | P15 | `repertoire_boundary` | 0→1 | FAIL P15 沉默乙由 PR08 角色资格真实拦截: 字段 repertoire_boundary 主体输入不得混入本人已学清单以外的模板：{'pt-relay-custody'} |
| M16 | 公开目标查询按状态伪造 closed/self_satisfied 而非真实 PR08 目标状态 | `simulation/planning/session.py:1177` | `return next((e for e in ledger.entries if e.goal_id == goal_id), None)` → `return (lambda e: replace(e, state="closed", end_reason="self_satisfied", su…` | P17 | `goal_evidence_source` | 0→1 | FAIL P17 实验 A01–A04 独立验收对照: 字段 goal_evidence_source 计划超时终止不得把 PR08 目标标为完成：{'goal': {'goal_id': '3d546ba4f025ea |

## 8. 文档入口

- **使用教程**：按操作顺序带读者搭建自有角色/模板的专文目前尚不存在，属于已知文档缺口；可先运行 `python3 -B examples/planning_demo.py` 并阅读上面的最小例子与附录 A 调用顺序。
- **维护与测试分级指南**：仓库根 `CONTRIBUTING.md`（含 `module planning`、`fast`、CI 清单说明）；世界状态与运行底座说明见 `simulation/README.md`。
- **上游模块说明**（本模块复用而不重写的语义来源）：
  - 目标与承诺：`simulation/motivation/README.md`
  - 行动机会与窗口：`simulation/opportunity/README.md`
  - 消息、观察与四值信念：`simulation/cognition/README.md`
  - 历史分支与检查点：`simulation/history/README.md`
  - 交接执行规则与记录：`simulation/execution/README.md`

---

## 附录 A：模块架构、文件划分与数据流

### 文件职责表

| 文件 | 提供的公开接口 | 边界约束 |
|---|---|---|
| `model.py` | `PlanTemplate`、`Node`、`Guard`、`PlanInstance`、`PlanBook`、`StepReceipt`（另含纯 ID/参数辅助函数） | 全部冻结值对象，嵌套列表/字典经 `MappingProxyType`/`tuple` 深冻结；无业务实例、无全局单例 |
| `templates.py` | `compile_template`、`TemplateRegistry`、`TemplateLimits` | 纯声明与静态校验；禁止任意表达式、回调、动态导入或执行字符串 |
| `subject.py` | `SubjectPlanInput`、`project_subject`、`SubjectStep`、`public_goal_projection`、`public_intention_projection` | 白名单构造与严格字段集；拒绝后台字段与整本账本透传；后台票据绝不进入主体输入 |
| `policy.py` | `choose_step` | 唯一选路纯函数；只收 1 个 `SubjectPlanInput`，不接触分支、管理器、后台结果或闭包 |
| `bindings.py` | `EffectBinding`、`validate_binding`、`build_effect`、`CompiledEffect` | 唯一绑定与效果构造；从 `ActionRef` 重算并核对 key、完整参数、窗口、收发者；生成一种确定消息参数或 `EventProposal`，调用者不能另塞事件 |
| `session.py` | `PlanSession`（`start`/`review`/`preview_step`/`commit_step`/`reconcile`/`build_subject_plan_input`/`start_alternative_plan`）、`SessionConfig`、`StepTicket`、`StepPreview`、`StepCommitResult` | 单分支单写者；独占持有目标书、计划书、版本、已应用审议上下文与待核对尝试；按管理器实例隔离的会话持有者校验代次 |
| `checkpoint.py` | `save_plan_checkpoint`、`restore_plan_session`、`PlanCheckpointBundle` | 同时采集 PR08 世界/目标配套与计划书；恢复走 PR08 `verify_paired_checkpoint` 与 `restore_ledgers_for_branch` 后核对计划/回执/执行/消息前缀 |
| `errors.py` / `__init__.py` | 9 类明确异常与统一导出 | 见附录 B 异常分类 |

### 数据流（文字版，对应任务书流程图）

`PR04 SubjectView` + `PR07 主观菜单` → `PR08 preview_decision + apply_for 目标重审` → 会话内已核验的公开意向 → 与本人视图、已学模板、计划公开进度一起组成 `SubjectPlanInput` → 纯 `choose_step` 得 `SubjectStep` → `commit_step` 后台复核并重建效果 → 发信走 PR04 消息队列、交接走 PR03 经 PR05 `Branch.execute_event` → 同步可见观察 → 外部在两次调用之间按时 `advance_clock`/`deliver_due` 投递消息回到主体视图。后台尝试与结果回执（`StepReceipt`）只存于会话计划书与回执前缀，仅供后台审计，不回填主体输入。

### 固定调用顺序与状态转换

| 调用 | 作用与落账边界 | 计划/目标状态变化 |
|---|---|---|
| `PlanSession.start(manager, history_id, config=...)` | 从受管活跃分支创建唯一写会话；同一管理器同一分支已有活跃写会话则拒绝 | 建立空 `PlanBook`（版本 0）与含初始账本的 `MotivationBook`；不改世界 |
| `session.review(subject_id, review_budget=..., feedback=...)` | 内部构造菜单与输入 → `preview_decision` → `apply_for` 应用 | 可更新会话目标书与已应用意向上下文；**不写世界、不推进时钟** |
| `session.preview_step(subject_id, ...)` | 纯 `choose_step` 预览 + 构造后台 `StepTicket`；可跨纯节点停在最多一个写入节点 | **零落账、零版本增加、零游标移动、不发号、不消耗意向** |
| `session.commit_step(ticket, step_budget=...)` | 复核票据、重选并比对完整效果后执行一项外部写入或一次纯进度 | 新计划仅在首次有效提交落账；游标推进、回执追加、`progress_version`/`book_version` 一次原子替换并消耗意向；`step_budget=0` 完全不变 |
| `session.reconcile()` | 对账 `_pending_commands` 中的未决命令，只补同步或前缀未变时同 ID 重试 | 完成后把该命令并入 `PlanBook` 一次；无待核对时幂等返回且不改任何版本 |
| `save_plan_checkpoint` / `restore_plan_session` | 保存：`PlanBook` 与世界/目标同时入包；恢复：核验全部配套与前缀后安装新会话代次 | 恢复后旧会话关闭、旧票失效（旧代次/旧运行实例拒绝），`_applied` 置空，必须重新 `review` |

**计划实例状态转换**（只描述计划路线，不改变 PR08 目标生命周期）：
- 新建未落账实例（预览中）：`active`，首次写入或允许的纯进度提交后正式入 `PlanBook`；纯 `wait` 不入账。
- 提交外部写入后：游标移到该节点唯一后继 `next`（若后继是 `end` 节点，则同时把方案路线置 `status="ended"` 并记该节点 `end_reason`；若后继是 `await`，停在等待门）；冲突选路纯进度提交置 `status="pending_review"` 且游标不动。
- 换方案：`start_alternative_plan` 把原实例置 `superseded` 并写入 `end_reason="superseded_by_alternative_plan"`（记录被替代而非完成），新实例 `status="active"` 且 `supersedes` 指回旧实例 ID；`PlanBook` 强制同一主体同一目标最多一份 `active`/`pending_review` 实例。
- 恢复/分叉：子支恢复继承检查点计划前缀（父支后续行动不进入子支早期包），但新会话必须重新审议才获得执行意向。

## 附录 B：异常类别速查

| 异常类 | 触发场景（典型字段标签） |
|---|---|
| `PlanningInputError`（输入错误） | 未知字段、后台字段混入、参数漏/多/错配、`ActionRef.key` 不符、调用者塞 `preview`/`actor`/`proposal`、同 `command_id` 异内容（`command_conflict`）、非本会话 Duplicate |
| `TemplateCompileError`（模板不合法） | 环/自循环、孤儿、无终点、`send` 后继非等待/终点、非瞬时 `attempt`、漏声明 `$param`、无适配、超节点/边上限、注册同号异内容 |
| `PlanningStaleError`（过期） | 票据版本/账本版本/视图/菜单/时钟/执行前缀与当前不符或重选结果不同（`stale_ticket`） |
| `PlanningCrossBranchError`（跨支） | 票据历史或运行实例不属于当前分支、传入分支不是管理器登记实例（`cross_branch_ticket` 等） |
| `PendingReconciliationError`（待核对） | 存在未确认尝试时调用新写或重复票、故障恢复无法判明、PR03 返回 `Error`（`pending_reconciliation`） |
| `SessionFrozenError`（只读冻结/会话失效） | 旧会话代次票据（`session_generation`）、已被新恢复会话替代的旧会话、分支冻结/归档/只读或会话已关闭 |
| `StepBudgetExhaustedError`（预算耗尽类别） | 预算异常类别预留；`commit_step(step_budget=0)` 默认返回 `outcome="step_budget_zero"` 的不执行结果而不抛异常 |
| `PlanCheckpointError`（计划配套检查点） | 包摘要篡改、异管理器未登记、旧包覆盖新状态、目标/计划/模板/前缀不一致、旧 PR05 裸快照缺配套材料（`bundle_tampered`、`plan_checkpoint_*`、`checkpoint_manager_mismatch`） |
