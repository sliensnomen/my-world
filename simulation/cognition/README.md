# simulation/cognition/ · 主体观察、信息传播与认知隔离系统（PR 04）

**产品状态**：现行主线，部分交付（PR 04 V1 认知基础设施；不含 LLM、人格与自主决策）。
**一句话说明**：让同一个客观世界里的不同角色，只凭各自实际看到、听到或被明确告知的信息
形成不同、甚至相互矛盾的四值认知，同时保证「将来喂给决策器或 LLM 的输入」拿不到客观真相、
后台失败原因或未送达消息。

## 它能解决什么问题

铜灯客观上已经由李成保管交给了王五（PR 03 正式事件执行完成）。在这套模块里可以同时成立：

| 角色 / 层次 | 对「铜灯由谁保管」的认知 | 来源 |
|---|---|---|
| 客观世界（`EffectiveWorld` 查询） | `wangwu`（王五），命题四值为 `True` | PR 03 正式账本与覆盖层 |
| 李成（交付者） | 知道已交给王五（`True`） | 参与者观察 |
| 王五（接收者） | 知道已收到王五自己保管（`True`） | 参与者观察 |
| 张三（未目击，起初以为归李成） | 仍信 `licheng`（李成）：`李成保管=True`、`王五保管=False` | 初始背景知识，未被后台改 |
| 赵六（收到错误消息） | 相信张三保管（`zhangsan=True`），客观却不成立 | 消息主张（内容可为假） |

客观状态变化**不会**自动改写任何角色的信念；角色的错误信念也**不会**反向修改客观世界、
正式账本或原始卡片。

## 三种世界与使用入口

三层严格分开，查询入口不同：

| 层次 | 定义 | 查询方式（都在后台代码里） | 能否交给未来决策器 / LLM |
|---|---|---|---|
| 客观世界 | 当前运行历史实际成立的状态与已提交正式事件 | `EffectiveWorld(runtime)`、`runtime.execution_records()` | 否 |
| 主体认知世界 | 某个主体相信成立的状态 | `engine.view_for(subject_id)` 返回的 `SubjectView`（隔离视图） | **是（唯一入口）** |
| 模型已知世界 | 后台拥有的全部证据、消息队列、真实来源与审计记录 | `CognitionAuditor(engine)` 与引擎的后台只读方法 | 否 |

最小使用例子（Python API，只读操作与投递分开）：

```python
from simulation.cognition import (CognitionEngine, VisibilityRule, BeliefClaim)

rule = VisibilityRule(
    rule_id="part-rule", event_type="custody_transfer", observation_type="participant",
    receiver_mode="roles", match_roles=("actor", "receiver"),
    visible_fields=("custodian",), label="交接双方")
eng = CognitionEngine(runtime, visibility_rules=[rule])  # runtime 为 PR02 运行实例（后台持有）
# PR03 执行完一笔 Committed 的 custody_transfer 后：
eng.sync()  # 把已提交正式事件按可见性规则投影为各主体的观察

# 发消息不会立刻改接收者认知；只有到期投递后才进入其观察与信念：
eng.send_message(message_id="m1", sender="wangwu", receiver="zhangsan",
                 claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                 deliver_at=10, sent_time=6, claimed_sender="wangwu", visible_origin="王五来信")
runtime.advance_clock(9)
eng.deliver_due()     # -> 0，世界时钟 T9 未到期，张三视图不变
runtime.advance_clock(10)
eng.deliver_due()     # -> 1，世界时钟到达 T10，投递成功

view = eng.view_for("zhangsan")   # 唯一面向主体的只读对象
st = view.belief_status("custodian", "tongdeng", "wangwu")  # Status.TRUE
json_text = view.to_json()        # 可直接序列化、可哈希 fingerprint()，不含后台引用
```

以上代码会**读取** `runtime` 的正式账本、**写入**认知引擎自己的认知容器；不写磁盘、不改客观状态。
写盘入口只有显式的 `save_cognition_snapshot(snap, path)`（排他创建，不覆盖已有文件）。

## 模块架构与依赖方向

```text
simulation/cognition/
  errors.py       异常：CognitionError / CognitionSnapshotError（兼容 SnapshotError）/ CognitionBindingError
  identity.py     类型化身份：ObservationId / MessageId / DeliveryId / EvidenceId（互不混用）
  belief.py       BeliefClaim、EvidenceItem、BeliefPolicy 与四值计算纯函数（只用 Status）
  memory.py       Mind（单主体认知状态容器）、RevisionRecord、ReceiptRecord
  observation.py  ObservationRecord（后台观察账本记录，含 actual_origin 与 source_event_digest）
  message.py      Message、Delivery、PendingQueue（最小堆按到期时间弹出的待投递队列）
  visibility.py   VisibilityRule、FeedbackRule、事件候选字段提取
  view.py         SubjectView 及全部子视图数据类（只 import 标准库与 Status）
  engine.py       CognitionEngine（绑定一个 Runtime 的后台认知编排器，两阶段原子提交）
  audit.py        CognitionAuditor（客观对照、信念溯源、泄漏结构审计，后台专用）
  snapshot.py     CognitionSnapshot（组合快照）与 save_cognition_snapshot / load_cognition_snapshot
```

依赖方向由测试 AST 锁死：`view.py` 与 `belief.py` 不得 import `simulation.runtime`、
`simulation.execution` 或引擎/审计/记忆/消息等后台模块；整个 `cognition/` 包不调用 PR03 的
`execute` / `commit*` / `attach_execution_records` / `advance_clock`，也不写文件、不硬编码
任何实验人物、地点或物品 ID。

## 正式支持的范围

### 1. 观察类型与可见性规则（`VisibilityRule`）

支持六类认知信息来源：直接参与（`participant`）、直接目击（`witness`）、明确通知与定向消息
（消息投递走 `directed_message` 等消息通道）、公开信息（`audience` 模式显式列出受众）、
初始认知（`grant_initial`）。**默认不可见**：只有命中该 `event_type` 的显式规则、且接收者通过
规则条件检查时才生成观察。

- `receiver_mode`（接收者选择方式）三选一：
  - `roles`：按 `match_roles` 从 `proposal.actor` 与 `proposal.participants` 取参与者；
  - `at_location`：从规则显式声明的 `watchers` 候选列表中筛选（不遍历全主体）；
  - `audience`：直接使用规则显式声明的 `audience` 受众名单。
- 位置条件 `require_same_location=True`（`at_location` 默认适用）：要求接收者**在事件发生时刻**
  的位置等于事件 `place`。引擎按账本顺序增量维护 `_hist_state` 历史属性表，追平历史时也只用
  当时位置，不拿后来时刻的世界状态替代历史现场（C48）。
- 可见字段白名单 `visible_fields`：观察 `content` 只含这些字段（`place`、`actor`、`objects`、
  `participants`、`fact_time`、各属性轴名如 `custodian`、`轴_before`、`params:<键>`）。
  即使某人直接参与事件，未列入 `visible_fields` 的字段也不会给他——搬运工只看到 `objects`
  就不知道真实保管人（C09）。信念主张只从 `claim_axes` 且确实可见的轴字段生成。
- 同一主体同一事件命中多条规则时按 `priority` 大者优先、再按 `rule_id` 字典序小者优先，
  只产生一条观察（C13）。

### 2. 消息传播、延迟与真实来源分离

- `Message`（消息信封）保存真实 `sender`、接收者可见的 `claimed_sender` / `visible_origin`、
  后台 `actual_origin`（如 `forged-document`、`rumor`）、发送时间、主张 `claims` 与可选文本
  `text`。消息内容由调用方显式指定，可以是错的、谣言或谎言，也可以是偶然猜中真相的猜测。
- **时间铁律（审计裁决）**：`T发送 <= T预计送达 <= T实际获知 <= T世界当前时钟`，且认知模块**绝不**
  自动推进客观世界时钟。`deliver_due()` 与 `deliver_delivery(did)` 的实际获知时间一律取当前世界时钟
  `clock.now`；世界时钟未锚定时拒绝投递；可选参数 `to_time` 只是「本次处理到哪个历史时间点为止已到期
  的部分」，必须 `to_time <= clock.now`，传更大的未来时间会抛 `CognitionError`（C53、C54）。
  发消息同样要求时钟已锚定且 `sent_time <= clock.now`。`grant_initial(..., at_time=t)` 显式给时间时
  也必须 `t <= clock.now`（未锚定时不能靠参数建立时间事实，C55）；`at_time` 默认 `None` 表示「模拟开始前
  已掌握的背景知识」（`learned_time=None`，P6/C68 允许在时钟后来锚定后正常快照恢复）。
- `Delivery`（投递记录）按接收者一人一条，身份用 `make_delivery_id(message_id, receiver)`（规范 JSON
  二元组编码，无分隔符碰撞，C66），各自独立 `pending` / `delivered` / `failed` 状态。同一 `message_id`
  可向多个接收者用不同 `deliver_at` 投递（C17）；重复发送若改了 `deliver_at` 会抛 `CognitionError`
  （C67），显式改期请调用 `reschedule_delivery(delivery_id, new_deliver_at)`（只针对仍为 `pending` 的项）。
- **待投递队列可重试与顺序持久化**：最小堆 `PendingQueue` 按 `(deliver_at, 持久化入队序号 enqueue_seq)` 排序
  （同刻顺序**不受后台消息 ID 或投递 ID 影响**）。`enqueue_seq` 随快照 `pending_enqueue_seqs` 保存，恢复时
  按原序号重新入堆——同刻两消息 `Z`/`A` 存档恢复后投递顺序与连续运行一致（C73、C74）；`reschedule_delivery`
  改期只改 `deliver_at`、保留原 `enqueue_seq`；采用 peek 窥视 + 成功后 `ack` 才移出 `_pending_ids` 的机制。批量 `deliver_due` 遇到
  某条投递发生引擎/规则内部异常时：已成功投递的照常保留且不重复；异常项**保持 `pending` 与投递资格**、
  错误详情记入后台 `engine.delivery_errors()`；本批后续到期消息照常处理（C57）。之后反复重试只补投
  失败项一次（C58），异常现场快照恢复后与连续运行最终状态一致（C59）。`fail_delivery` 才表示明确失败
  并置为 `failed`（不再投递）。消息入队前做语义检查（如 `correct` 模式空主张在 `send_message` 直接拒绝）。
- 幂等与去重：`deliver_due` 重复调用、`deliver_delivery` 对已投递项再次调用、相同内容、相同接收者集合
  与相同 `deliver_at` 的 `send_message` 重复调用都不会重复生成观察（C16）；同 `message_id` 不同内容抛
  `CognitionError`。
- **未送达或失败消息对主体完全不可见**：`SubjectView` 里既没有它的内容，也没有队列长度、
  `message_id` 或预计送达时间（C18、C33、C36）。
- 视图只显示 `visible_origin`（如「王五名义来信」）与 `claimed_sender`，看不到 `actual_origin`
  （如 `forged-document`）或真实发件人；后台审计能看到两者（C28）。

### 3. 四值逻辑、排他值否定与四种信念更新模式

四值完全复用 PR 01 的 `Status`（`Status.from_evidence(support, negation)`）：

| 正向支持 | 否定支持 | `Status` | 在本模块里的典型来源 |
|---|---|---|---|
| 有 | 无 | `True` | 有支持该值的活跃证据，且无相反证据 |
| 无 | 有 | `False` | 有明确否定证据，**或排他轴在相关事实时间窗口内有另一个已支持值** |
| 无 | 无 | `Unknown` | 没有任何相关证据（绝不把不知道自动判成 False） |
| 有 | 有 | `Both` | 同值既有支持又有明确否定，或排他轴在同一事实时间窗口支持了两个不同值 |

- **排他性必须显式声明（裁决）**：`BeliefPolicy(exclusive_axes=("custodian", "holder", "location"), ...)`
  只把显式列出的轴当排他轴（默认只有这三个单值轴）；未声明的轴（职业、技能、身份、标签等天然多值轴）
  一律非排他，多个值可同时为 `True`，不会互判 `Both`（C69）。
- **事实时间窗口（`fact_time`）**：显式传 `fact_time` 时只算该精确时间的证据；不传时**排他轴**取活跃证据
  中最大 `fact_time` 窗口（T1 归李成、T2 归王五不混判 Both，C20；旧报告不顶掉新认知，C25），
  **非排他轴**保留全部活跃证据（较早学会的技能不会被较晚新消息挤出窗口，C69）。
- **四种更新模式**（`update_mode`，在规则、消息或 `grant_initial` 上显式指定）：
  - `record_only`（仅记录）：观察与回执进入视图，信念证据不变（C21）。
  - `accept`（接受）：追加证据，不删除旧证据（C19、C22）。
  - `keep_conflict`（保留冲突）：同样不撤旧，并在证据上标记冲突保留策略。
  - `correct`（明确修正）：按声明撤旧立新。**排他轴默认撤旧范围为 `axis_subject`（同 `(axis, subject)`
    旧正向支持）**，**非排他轴默认只撤同 `(axis, subject, value)` 的旧支持**（修正一项技能不会误忘另一项
    技能，C69）。显式参数 `correction_scope` 可指定 `"value"` 或 `"axis_subject"`；在非排他轴上指定
    `"axis_subject"` 会抛 `CognitionError`（必须先显式声明排他）。默认开启 `retract_not_newer_fact_time`
    防倒退保护；负向主张（`negate=True`）只撤对应那个值的正向支持。`correct` 消息入队时必须有非空主张。
  消息上的显式 `correction_scope` 在投递时完整传入观察与修正计算，不会在投递中丢失（C75）。
- 撤旧**从不物理删除**旧证据或旧观察：旧 `EvidenceItem` 只被标上 `retracted_by`（指向修正记录序号），
  同时新增一条 `RevisionRecord`（时间、原因、撤了哪些、立了哪些），写入 `view.revisions` 摘要，
  完整内容可由 `engine.evidence_history` / `CognitionAuditor.trace_belief` 查询（C23）。

### 4. 局部指称与客观存在性区分

消息或初始认知提到一个客观世界没有（或未确认存在）的 ID（如「秘密粮仓」）时，只在主体自己的
`known_referents` 和信念里登记一个**局部指称**，不会向 `WorldState.entities` 添加实体（C06、C51）。
后台 `CognitionAuditor.compare_existence` 能把「客观明确终结/不存在」（`False`）与「无卡无开窗、
存在性未知」（`Unknown`）分开报出，而主体视图只看得到自己的信念。

### 5. 与 PR 03 事件执行器的接口

- 只消费 `runtime.execution_records()`（Committed 正式历史）中游标之后的新记录，外加 `event_id`
  集合去重。`Rejected` / `Unresolved` / `Conflict` / `Error` 不在正式账本里，`Duplicate` 不新增账本项，
  单独 `validate()` 也不写账本——所以它们天然不产生观察或信念变化（C38–C40）。
- `sync()` 按事件两阶段提交：先把该事件所有可见主体的观察与信念变更在 `_BatchBuilder` 里纯计算好，
  再对所有涉及主体做 `validate_batch` 预校验，全部通过才一次性写入。中途任一步抛异常：该事件
  在任何主体身上都不留部分观察、消费游标停在该事件之前；之前已消费事件不回退，客观 PR 03 账本
  一个字节不动，排除故障后重试 `sync()` 恰好补投一次（测试 `PR03 接口 同步失败整事件回滚可重试且不撤销客观账本`）。
- PR 03 执行失败的后台 `reasons` **从不**自动进入认知：只有显式提供 `FeedbackRule`（允许该结果分类）
  并调用 `record_action_feedback(subject_id, result, visible_feedback="门没有打开", rule=...)` 时，
  主体才收到调用方给定的可见文本 `visible_feedback`，看不到后台拒绝原因（C34）。

## 主体视图 `SubjectView`：字段、编号与反间接泄漏

`view_for(subject_id)` 是**纯只读**的（查询不写缓存以外的认知状态，对从未实例化的主体直接返回
空视图且不创建 `Mind`），返回的对象可重复安全共享。视图包含：

| 字段 / 方法 | 内容 | 不包含 |
|---|---|---|
| `local_version` | 主体本地版本 `len(observations) + len(revisions)` | 客观 `state_version`（C30） |
| `perceived_time` | 本人观察 `learned_time` 的最大值（未知为 `None`） | 全局时钟后来推进值 |
| `known_referents` / `known_referent_ids()` | 本人听说过的局部指称及已知字段名 | 全局实体索引 |
| `beliefs` / `belief(...)` / `belief_status(...)` / `current_value(...)` | 当前活跃证据及四值结论 | 已被撤旧的证据、卡片 digest |
| `observations` | 本人已获得的全部观察（含 `record_only` 未采信的） | 后台 `actual_origin`、全局事件 ID |
| `messages` | 本人已投递收到的消息回执 | 待送达/失败消息 |
| `revisions` | 本人信念修正摘要历史 | 其他主体的修正 |
| `query_object(entity_id)` | 只查本人已知信息 | 对「客观存在但本人未知」与「客观不存在」返回**完全相同**的结果（C31） |

编号口径：视图里的 `obs-1`、`ev-1`、`msg-1`、`rev-1` 全部是**该主体自己的序号**，只在本人新增
对应记录时递增；其他主体收消息、后台发生隐藏事件都不会改变这些编号。`to_json()` 为键排序紧凑
JSON，`fingerprint()` 为其 sha256；因此两个客观状态不同但主体可见信息相同的世界里，主体视图
逐字节一致（C29、C36，成对隐藏世界实验）。所有字段都是元组或冻结 dataclass，深层不可变（C35）。

## 快照与恢复语义（`CognitionSnapshot`）

- **格式**：`kind="canonlint.cognition-snapshot"`，`format_version=1`。内嵌一份完整的 PR 03
  `ExecutionSnapshot` 文档（自带 PR 03 与 PR 02 完整性）+ 认知载荷（各主体观察、证据、修正、回执，
  消息与投递记录，消费游标 `consumed_count` 与 `consumed_event_ids`，信念策略与已注册规则版本号，
  快照世界时间）+ 外层完整性哈希（`content_fingerprint`）。
- **组合关系**：直接通过 `ExecutionSnapshot.capture` 嵌入 PR 03 快照，不修改 PR 03 格式。
- **恢复 `snap.restore(*, visibility_rules=None, policy=None)`**：返回一个**全新的 `CognitionEngine`**
  （绑定从内嵌 PR 03 快照恢复出的新 `Runtime`），不触碰调用方已有的任何引擎或实例。
  在返回前会在临时数据上完成：
  1. 外层完整性与内嵌 PR 03 完整性和历史验证；快照 `world_time` 等于内嵌时钟；
  2. 游标 `0 <= consumed_count <= len(ledger)` 且 `consumed_event_ids` 等于账本前缀的事件 ID 序列；
  3. 观察序号连续、证据与修正记录交叉引用闭合（撤旧标记与修正记录列表完全对称）；**跨记录语义核对**
     （审计 P4）：`record_only` 观察不得有信念证据（C64）；其余观察产生的证据集合（含命题 value、
     支持极性、fact_time、learned_time、可见来源、更新模式、规则 ID/版本）必须与由来源观察 `claims`
     推导出的期望证据签名多重集完全相等（C62）；回执与消息原文的 `claims`/`text`/`claimed_sender`/
     `visible_origin`/`sent_time` 完全一致（C63），消息观察的 `claims`/`content` 也等于由原文生成的内容；
     `correct` 修正记录的 `source_obs_seq` 指向 `correct` 观察、新增证据集合恰为该观察新增证据、被撤旧
     证据属于声明修正范围（C65）；事件观察在提供同版本规则时重跑投影核对字段白名单与 `content`；
  4. 每条事件观察必须落在已消费前缀内、且其 `source_event_digest` 与对应正式记录重算值一致、
     观察时间等于事件时间（拒绝未来事件观察提前登记，M15 变异专门验证这一条）；
  5. 消息观察、投递、回执三方一一闭环；`pending` / `failed` 投递在主体观察和回执里零痕迹；
  6. 时间顺序 `sent_time <= deliver_at <= delivered_at`。
- 恢复后时间核对：非初始观察 `learned_time` 不得为 `None` 且不得晚于快照 `world_time`（同步塞入未来
  消息观察与回执也拒绝，C56）；初始观察 `learned_time=None` 无论快照时钟是否已锚定都合法（C68）。
- **来源绑定与观察者资格核验（P8/P9）**：快照核对消息观察的 `update_mode` 与 `correction_scope` 与来源消息
  一致（C77）；事件观察在提供同版本规则时复用正常运行的 `select_event_rules_for_subjects`（按事件发生前
  历史位置与 `candidate_receivers`/`allows_receiver`）核验该主体确有观察资格且该规则是胜出规则，并核对
  `rule_version`、`observation_type`、`update_mode == rule.update_mode`（C76）。
- **恢复后行为**：pending 消息立即恢复后**仍保持未送达**，调用 `deliver_due` 后恰好投递一次（C43）；
  已消费事件不会被重新消费（C44）。从同一快照恢复的多个实例后续演化互不影响（C45）。
- **继续消费未来正式事件与规则版本核对（C71）**：`restore(visibility_rules=..., feedback_rules=...)`
  传入规则时，若某规则 ID 在快照中有记录且版本不同，默认抛 `CognitionSnapshotError`；只有显式传
  `allow_rule_change=True` 才放行，并在 `restored.rule_changes` 里记录 `(rule_id, 原版本, 新版本)`，
  旧观察上的规则版本不被改写。快照只存规则 ID/版本元数据，不存规则代码；规则重投影验证程度如实记录在
  `restored.restoration_info`（含 `projection_reverified`、`unverified_projection_count` 与 `level`：
  有同版本规则时完整重投影计数，缺同版本规则时只做可见范围/主张核对并如实标为 `partial-projection-not-rerun`）。
- **仅有 PR 03 快照、没有认知记录时**：`load_cognition_snapshot` 会明确拒绝非认知快照文件。
  显式入口 `CognitionEngine.from_pr03_snapshot(pr03_snap, replay_past=False)` 默认把游标放到已有账本末尾，
  **不向任何主体补投影过去的事件**（绝不推定全员知道历史），只把内部 `_hist_state` 推进到当前状态；
  调用方显式传 `replay_past=True` 时才按当时历史可见性回放投影过去。

## 现在明确做不到的事（边界与技术债）

- 不接 LLM、不做提示词与自主决策、不生成主体人格/需求/目标、不自动生成谎言策略（谎言目前由测试或
  调用方显式给出消息内容）。
- 不做概率信念/贝叶斯更新、人格偏见、高阶心智理论（「张三知道李四知道……」的无限递归未建模）与
  心理偏见修正；不做视距遮挡、听觉距离传播与生理感知模型。
- 信念更新默认按事实时间窗口隔离时间变化，**同一事实时间窗口**内 `accept` 保留冲突为 `Both`，
  不会像概率系统那样按来源可信度自动加权消解（需显式 `correct` 规则）。
- 世界历史分支管理、未决过去实例化、增量快照留到 PR 05；当前认知快照是全量 JSON。
- 完整使用教程与网页入口尚不存在（本 PR 为后台 Python 模块，无前端）。

## 语义决定状态（含第一轮审计裁决结果）

1. **排他属性的其他已支持值构成否定证据**（裁决有条件批准，已按裁决调整）：排他性必须显式声明在
   `BeliefPolicy(exclusive_axes=...)`，默认只有 `custodian` / `holder` / `location`；非排他轴不互否也不受
   最大事实时间窗口收窄。命题 `False` 来自明确否定证据或排他替代值，绝不把 `Unknown` 转成 `False`。
2. **默认最大事实时间窗口**（批准 V1）：仅限排他轴默认窗口；事实时间与获知时间始终分开存放。
3. **`watchers` 显式指定潜在目击者**（批准）：`at_location` 只检查规则声明的 `watchers`，不遍历全主体。
4. **多规则命中取最高优先级一条观察**（暂时批准 V1 互斥规则语义）：按 `priority` 与 `rule_id` 定唯一规则。
5. **投递时间领先客观世界时钟**（**否决，已移除**）：现在投递的实际获知时间恒等于当前世界时钟；
   单条投递指定 `to_time` 时也按 `deliver_at <= to_time` 筛选到期资格、实际获知时间仍记世界当前时钟（C78）；
   参数不得越过世界时钟，模块不推进时钟。
6. **主体视图包含观察及修正摘要**（批准）：观察与修正摘要均不含后台消息 ID、事件 ID 或真实来源性质。
7. **仅有 PR03 快照时默认不补历史认知**（批准）：`from_pr03_snapshot` 默认游标在账本末尾，只推进历史状态。
8. **快照恢复后由调用方重新提供规则**（有条件批准，已落实版本核对）：同 `rule_id` 版本不符默认拒绝，
   显式 `allow_rule_change=True` 才放行并标记变更；未重投影程度在 `restoration_info` 如实声明。
9. **视图本地编号与后台消息编号**：`MessageView` 只有本地 `msg_id`，彻底去掉 `message_id` 字段；若公文
   确有可见文书编号由发送方放进 `text` 内容。投递同刻顺序按入队序号而非后台 ID（C60–C61、C72）。

## 测试、实验与性能证据

- 套件：`simulation/tests/run_cognition_tests.py` 共 **83 项检查**全绿：C01–C78、成对隐藏世界重点实验、
  PR 03 接口同步失败原子回滚与重试测试、3 道守卫锁。已在 Python 3.12 与 3.14 上运行通过。
  C15、C17、C43、C49、C50 及成对隐藏世界实验均已改为**先合法推进客观世界时钟**再投递，不放宽断言。
- 四组实验世界：世界 A `C49`、世界 B `C50`、世界 C `C51`、世界 D `C52`；成对隐藏世界实验与 C60、C72
  验证只改后台消息编号/隐藏通信数量时视图、JSON、指纹一致。
- **变异自证**：原 16 处（M01–M16）适配后全部仍命中目标测试与字段断言，另增针对本轮 P1–P6 修复的
  定向变异（详见 PR 审计修复报告评论）。还原全用反向精确写回，未用 `git checkout`。
- 性能实测（`simulation/tests/bench_cognition.py`，Python 3.14.10，Linux x86_64，12 逻辑核，重复 3 次
  取中位数；只报告实测点，不据此宣称严格复杂度保证）：

| 实验 | 实测结果摘要（修复后） |
|---|---|
| 背景主体 100 / 1000 / 10000（按需 vs 全量预建） | 按需（只实例化 2 人）：0.11–0.19 ms、只建 2 个实例、峰值内存增量近 0 MB；全量预建各 1 条背景知识：0.016s / 0.141s / 1.619s，峰值内存增量 0.19 / 2.00 / 22.90 MB |
| 单主体观察 100 / 1000 / 10000 | 投递耗时 0.006s / 0.051s / 0.562s，峰值内存增量 0.11 / 1.16 / 14.13 MB；缓存视图后信念查询约 0.0065 ms/次 |
| 消息队列 100 / 1000 / 10000（50% 到期） | 投递 50 / 500 / 5000 条耗时 0.0097s / 0.090s / 0.952s；剩余待投递恰为 50 / 500 / 5000 |
| 单事件接收者 1 / 10 / 100 | `sync` 0.384 / 1.992 / 19.161 ms，新建认知实例与访问主体恰为 1 / 10 / 100 |
| 共享 1000 条基础知识（1000 主体） | 共享不可变元组 0.0001s / 0.01 MB；逐人浅拷贝 list 0.0041s / 8.06 MB；逐人 deepcopy 20.34s / 185.20 MB |
| 认知快照（1000 观察 + 500 pending） | 创建 0.078s，文件加载含完整校验 0.897s，再次恢复 0.078s，体积 2.133 MB |
| 大量消息恢复（5000 条已投递消息） | 投递 0.262s，快照创建 0.428s，恢复 **0.462s**（预建 `propagation_ref`/回执索引替代逐投递扫描） |
| 大量信念修正恢复（排他轴连续 2000 次 `correct`） | 快照创建 0.210s，恢复 **0.302s**，当前信念正确收敛为最后值（`populate_verified` 撤旧索引替代嵌套扫描） |

- 性能局部优化与剩余小成本：正式事件 `sync()` 的已消费事件 ID 查重已从列表 `in` 改为 `_consumed_event_set`
  O(1) 查重（有序列表仍保留供快照前缀核对）；每次 `sync()` 调用开头仍取一次 `execution_records()` 元组快照，
  批量消费时只取一次，逐条高频单次调用时存在线性复制小成本（如实登记为后续可选优化点）。快照恢复、
  投递与回执关联、修正撤旧对称检查均已改为一次建索引的线性遍历。

## 维护地图与文档入口

| 要改什么 | 主要代码 | 现有测试证据 |
|---|---|---|
| 四值命题评估、排他否定、时间窗口 | `belief.py`、`view.py`（`belief` / `_eval`） | C03、C20、C22、C25，M02/M08 |
| 四种信念更新与撤旧历史 | `engine.py`（`_plan_evidence`）、`memory.py` | C21–C25，C51，M07 |
| 可见性规则、字段裁剪、历史现场 | `visibility.py`、`engine.py`（`sync`） | C09–C13、C48，M03/M04/M14 |
| 消息延迟、多接收者、去重 | `message.py`、`engine.py`（消息方法） | C14–C19、C33，M05/M06 |
| 隔离视图字段与反间接泄漏 | `view.py` | C29–C37，M01/M10/M16 |
| 后台审计与失败反馈边界 | `audit.py`、`engine.py`（`record_action_feedback`） | C26–C28、C34，M11 |
| 组合快照与客观历史绑定 | `snapshot.py` | C42–C47，M12/M15 |

**文档入口**：本文件是模块架构、状态字段与证据语义说明。独立的分步使用教程与维护指南专文
目前尚未编写；对外集成直接从 `simulation.cognition` 导入公开类并按上文最小例子使用。
