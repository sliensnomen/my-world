# simulation/execution/ · 受控事件执行与世界状态转移系统（PR 03）

> 基础：PR 01（只读适配层）与 PR 02（运行时与快照）均已合并进 `main`。
> 核心问题：给定已有世界状态与一个候选事件，系统能否判断它是否具备执行条件，并且**只通过
> 合法、可追溯的机制**改变世界？

**一句话**：候选事件**没有**修改世界的权限。只有通过验证、绑定运行历史并持有执行写入凭据
完成原子提交的事件，才能改变正式运行状态。单独验证对世界是纯只读的。

## 四个对象的区分

| 对象 | 是什么 | 能否改变正式世界 |
|---|---|---|
| `EventProposal`（事件提案） | 希望发生的候选事件（谁、对什么、何时、在哪里、来源） | **不能**；不能自带差分或验证结果 |
| `EventRule`（事件规则） | 某类事件成立条件与效果的显式声明（含版本、读／写范围） | 本身不写世界 |
| `ValidationResult`（验证结果） | 各前置条件的独立四值结论、证据与整体汇总、当时的 `state_version` | **不能**；只读 |
| `StateDelta`（状态差分） / `ExecutionRecord`（执行记录） | 已提交事件产生的状态差分（`origin="executor"`，带事件 ID）与正式历史记录 | 只能经 `Runtime.commit_execution` 凭据入口写入 |

## 正式写入边界与运行归属（审计 P1 / P3）

`origin="executor"` 字符串**只是来源记录，不授予写入权限**。软件架构边界如下：

- **写入凭据**：`simulation/runtime/deltas.py` 定义不可外部构造的单例 `EXECUTOR_WRITE_TOKEN`
  （非内部 key 实例化抛 `PermissionError`）。`Runtime.commit_execution(deltas, record, *, token)`
  与 `Runtime.replay_executor_deltas(deltas, *, token)` 必须核对凭据。
- **普通入口拒绝正式来源**：`Runtime.commit` / `commit_all` 一律拒绝 `origin="executor"` 的差分
  （抛 `DeltaError`），也没有 `token` 参数可绕。
- **账本挂接也要凭据且不可覆盖**：`attach_execution_records(records, *, token=None)` 与
  `commit_execution` 一样核对 `EXECUTOR_WRITE_TOKEN`（无 token 或假 token 抛 `PermissionError`），
  且要求实例当前执行账本为空，否则抛 `DeltaError`——外部无法清空已有账本让已执行事件二次生效，
  也不能给伪造快照补挂假账本骗过交叉核对（E59）。内部仅 `ExecutionSnapshot.restore()` 与 `replay()`
  在全新实例上首次挂账时调用。
- **测试覆盖不得隐藏正式结果**：`test-support` 差分若试图覆盖或撤回（`value=None`）当前已有的
  `executor` 覆盖，直接抛 `DeltaError`，整个批次不落地。有效状态查询（`EffectiveWorld`）既认
  `origin="executor"`，还要交叉核对运行实例账本（见下节「账本交叉核对」）。
- **差分绑定事件身份**：`StateDelta.validate()` 要求 `origin="executor"` 时差分必须有非空 `ref`；
  `commit_execution` 进一步要求 `d.ref == record.event_id.value`，且事件 ID 不在账本索引中。
- **差分与账本同成败**：`commit_execution` 先备份覆盖层、`changes`、`state_version`、账本与索引，
  任一步异常即整份恢复后抛出——不会留下「状态变了但账本没记」或「账本记了但状态没写全」。
- **账本归运行实例所有**：权威账本（`_execution_ledger`）与事件 ID 索引（`_execution_index`）存放在
  `Runtime` 上，执行器只是该运行历史上的一个操作者：
  - `ExecutionEngine(runtime, rules=..., registry=...)` 创建时即绑定一个 `Runtime`；`execute` /
    `validate` 若被传入另一个实例，抛 `ExecutionError`（不跨世界串历史、不混账本）。
  - 同一实例更换/新建执行器不会忘记已提交事件（`engine.ledger` 直接读 `runtime.execution_records()`，
    防重复也查 `runtime.execution_lookup(id)`，O(1) 索引）。
  - 不同运行历史（如从同一父快照恢复出的分支）各自持有账本，可独立使用相同事件 ID；从父快照继承的
    祖先记录保留其原始 `record.runtime_id` 与 `runtime_id` 来源，不改写成新实例 ID。
  - 规则注册表（`RuleRegistry`）可跨实例共享，账本不共享。
  - 边界性质：这是软件架构层的写入边界，不是对抗恶意 Python 代码的安全沙箱；直接改私有属性不在威胁模型内。

## 四值逻辑：读取世界与改变世界的证明要求不同

前置条件映射到 `Status`（`True` / `False` / `Unknown` / `Both`），整体汇总（必要前提，优先级
Both > False > Unknown > True）：

| 必要条件结论 | 整体 verdict | 默认处理 |
|---|---|---|
| 全部 `True` | `valid` | 生成效果并进入原子提交 |
| 任一 `False` | `rejected` | 拒绝执行（`Rejected`） |
| 任一 `Unknown` | `unresolved` | 未决（`Unresolved`），**Unknown 不转 True 也不转 False** |
| 任一 `Both` | `conflict` | 冲突阻塞（`Conflict`），**Both 不当 True** |

规则与验证结果都保留**每个前置条件独立的四值与证据**（`support` / `negation` / `origin_refs` /
`detail`），不压成一条结论。所有条件 `origin_refs` 都是完整的 `"card:<id>"` / `"event:<id>"` /
`"entity:<id>"` 字符串元组（不拆成单字符）。

**作者断言的口径**（已裁决批准）：断言推出的属性值（PR 01 的 `assertion-only`）可以作为前置条件
的支持（有支持、无否定），但有效状态标 `source = "base-assertion"`、条件 `detail` 写明
「来源：作者断言」，下游能区分它与「经过事件验证」的事实。

## 运行期有效状态与证据分离（`effective.py`，审计 P6）

`EffectiveWorld(runtime)` 在 PR 01 的基础状态之上叠加运行期覆盖层，查询单点用
`runtime.override(axis, subject)` O(1) 完成（不每次收集整表覆盖）：

- **只认 `origin="executor"` 且有账本支撑的覆盖层**：PR 02 的 `test-support` 测试覆盖**不算**正式事件的
  事实来源。即便来源字符串是 `executor`，采信前还必须满足：`delta.ref` 非空、
  `runtime.execution_lookup(delta.ref)` 在权威账本里找得到该正式事件记录，且该记录的 `record.deltas`
  里确有 `(delta.axis, delta.subject, delta.value)` 这一项（既核对记录存在，也核对值匹配——借用真事件
  `ref` 但写入第三值的覆盖同样被拒，E52 已专项覆盖）。没有账本支撑的 `executor` 覆盖一律不采信，
  回退基础状态且不给 `source="event"`。
  - **堵住手写 PR 02 裸快照造「幽灵事实」**：外部用公开 `Snapshot.build` 或手写 JSON 经 `load_snapshot` +
    `create_runtime_from_snapshot` 塞入带假 `ref` 的 `executor` 差分时，裸快照恢复本身允许搬运数据（PR 02
    兼容行为保留），但实例的执行账本为空，`EffectiveWorld` 交叉核对不通过 → 回退基础值，后续交接也
    不能被这条假覆盖支撑为 `Committed`（E52）。
  - 差分重放 `replay()` 出的新实例会把被重放的历史记录原样挂到自身账本（不新建条目），因此重放实例
    的 `EffectiveWorld` 同样能交叉核对到账本（E27、E37）。
- `EffectiveValue` 字段分工：
  - `value` / `source` / `base_status` / `base_resolution` / `base_blocked_by` / `base_undecided`：当前
    有效值及其基础背景；
  - `direct_refs` / `event_id`：**当前有效值的直接来源**（运行期事件给 `("event:<id>",)` 与事件 ID；
    基础值从**命中 `base_value` 的那个候选**的支持证据提取 `card:<id>` 元组并去重，不取 `candidates[0]`——
    候选列表按值字典序排列，旧值字母序在前也不会拿错来源，E57）；
  - `evidence`：当前值的支持证据（来源为运行期事件时为空 `()`，不拿基础卡片证据冒充事件证据）；
  - `base_evidence`：被替代或沿用的**基础历史证据**单独保存在这里，供追溯与后续认知系统使用。
- **不掩盖基础冲突与未决**：`base_undecided` 始终报告基础属性的状态。没有运行期事件覆盖时，基础
  结论未确定（多候选、冲突、未定序、阻塞、无证据）→ `value` 为 `None`，不取第一个候选。
- 后续验证读取的是**有效状态**：铜灯经 E1 交给王五后，再验证王五交给张三时，`deliverer_is_custodian`
  为 `True`，`origin_refs` 指向 `event:<E1>`，证明链来自 E1 而不是最初给李成的卡片（E11、E47、E48）。
- 完全不在实体索引中的未知 ID：`attribute()` 抛出的 `KeyError` 在 `effective()` 内捕获，返回
  `source="missing-subject"`、`value=None`、`base_resolution="missing-subject"`，不向外抛异常。

## 内置事件类型与字段映射（按 PR 01 实际轴语义）

PR 01 的三个轴：`custodian`（保管，`custody` 事件与 `custody_of` 断言推出）、`holder`（持有/所有，
`transfer`/`grant`/`owns` 推出）、`location`（位置，`move` 推出）。**保管权、所有权与物理位置
分别处理。**

### 保管权交接 CustodyTransfer（`custody_transfer` v1）——现场实物交接

定义：本规则表示**已经完成的现场实物交接**（远程委托、法定保管权变更、代理交付属于另外的事件规则，
不通过放宽现场交接前提实现）。

- 声明：读 `custodian` / `location`，写 **`custodian`（仅此一个轴）**。
- 输入：`actor`=交付者、`participants` 恰含唯一 `receiver`、`objects` 恰 1 个物品、`location`=交接地点。
- 必要前提：交付者/接收者/物品/交接地点存在（见存在性映射）、交接地点实体类型为 `location`
  （无卡→`Unknown`，非 location→`False`）、交付者当前有效保管人 == 交付者、**交付者、接收者、物品
  三方位置都与交接地点相同**（异地 `False`、未知 `Unknown`、冲突 `Both`）、交付者 ≠ 接收者、事件发生在当前时刻。
  位置时间条件由执行器统一加入（见 P7 统一约束），规则自身不重复声明时间底线。
- 效果：只写 `custodian` = 接收者；`holder`、`location` 与存在性保持不变（E20）。
- 接收者位置核对（E41–E43）：接收者明确在异地 → `Rejected`；位置未知 → `Unresolved`；位置冲突 →
  `Conflict`（不进入提交）。

### 位置变化 Relocation（`relocation` v1）

- 声明：读 `location`，写 **`location`（仅此一个轴）**，不自动改所有权与保管权。
- 输入：`objects` 恰 1 个移动实体、`params.to` 目标地点、可选 `params.from` 声明起点。
- 通行机制：构造参数 `edges` 是**显式声明**的 `(起点, 终点)` 可达对（`mechanism` 命名该机制）。
  不在表中：默认 `Unknown`（无法证明可达，未决）；`strict_edges=True` 时 `False`（明确禁止，拒绝）。
  **禁止凭常识认定任意两处互达。**

### 存在性四值映射（审计裁决顺序：冲突优先）

PR 01 的 `Existence` 是 `created` / `ended` 两个声明加窗口证据，按以下顺序判定：

1. `created` 或 `ended` 为 `Both`，或存在窗口自相矛盾（`interval_conflict`）→ **`Both`**（冲突优先）；
2. `ended` 为 `True`（已销毁/死亡、窗口明确关闭）→ **`False`**；
3. 存在端点未定序、被阻塞或结构残缺（`blocked` / `unordered`）→ **`Unknown`**；
4. 有实体卡（`source="card"`）且无终结记录，或有开窗事件记录 → **`True`**；
5. 无实体卡也无开窗事件（如纯引用 ID，不在实体索引里也一样）→ **`Unknown`**（未确认存在，E06/E45）。

## 执行器统一约束 vs 具体规则职责（审计 P7）

| 执行器统一保证（规则忘写也拦得住） | 具体规则负责 |
|---|---|
| 世界时间底线：`proposal.at == 当前时钟` 才为 True；早于或晚于当前时刻为 `False`；`at` 或时钟为 `None` 为 `Unknown`（E49） | 特定行动自身的时间条件 |
| 事件身份格式与 O(1) 索引查重（相同 ID 同内容 `Duplicate`，同 ID 不同内容 `Rejected`） | 行动参与者要求 |
| 正式写入边界（凭据 token + 差分绑定 `record.event_id`） | 具体状态效果 |
| 原子提交、差分与账本同成败、越界写入拒绝（E10） | 资源与位置要求 |
| 至少存在有效状态差异：空效果或无一条属性值改变 → `Rejected`（E50） | 该行动特有的机制 |
| 基础因果引用合法性：自引用父事件 `False`；父事件须能在当前历史账本或基础事件卡（`is_event_card`）中解析，否则 `False`（E51） | 特定因果条件 |
| 提交前总是重新验证（`expected` 仅用于报告 `state_version` 变化） | — |

**技术债声明（未严格实现）**：规则 `read_axes` 目前作为声明保留并参与越界写入检查，但引擎**尚未**
自动比对该规则实际读取的属性集合是否完全落在声明的 `read_axes` 内；读集的完整自动验证留待后续。

## 结果分类与异常隔离（10.1 + 审计 P5）

| 情况 | 结果 |
|---|---|
| 提案结构错误、必要参数缺失（如无交付者、物品列表为空、地点缺失、origin 不在 `ORIGINS` 白名单） | `Rejected`（E44；`EventProposal` 构造抛 `ProposalError`，E58） |
| 身份格式合法但必要实体存在性未知（完全无卡、无开窗记录的 ID） | `Unresolved`（E06、E45） |
| 必要实体已明确不存在（存在窗口已关闭） | `Rejected`（E05） |
| 必要前提为 `False`、越界写入、空效果、无状态差异、因果父事件不合法、效果写入目标不在实体索引中（不隐式创建实体）、同 ID 不同内容 | `Rejected` |
| 必要前提 `Unknown`（含位置未知、无法证明可达、纯引用实体） | `Unresolved` |
| 必要前提 `Both`（证据冲突、位置冲突） | `Conflict` |
| 相同 ID 且内容相同的事件已提交过 | `Duplicate` |
| 规则验证/效果生成或效果后处理（类型检查、`axis/subject/value` 访问、键哈希、差分构造）自身抛异常、效果非 `EffectSpec`、差分不合法导致提交失败 | `Error`（E56） |

`EffectSpec` 自身在 `__post_init__` 校验 `axis`、`subject`、`value` 均为非空字符串（非法抛 `RuleError`）；
即便规则绕过构造返回畸形效果（如 `object()`、不可哈希 subject），`execute()` 的效果处理保护区也会把
异常捕获归为 `Error` 记入 `attempts`，不裸抛给调用方（E56）。

`EventProposal.origin` 强制在白名单 `ORIGINS = ("author", "test", "decider", "llm")` 内。快照账本里若混入
提案结构非法的记录，`ExecutionRecord.from_dict` 会把 `ProposalError` 包装成 `SnapshotError`，保证恢复
入口只抛快照类错误（E58）。

上表所有非 `Committed` 路径都**不抛未捕获异常到调用方、不写正式状态**，统一记入执行器进程内
`attempts` 列表（`Duplicate` 也会记入 `attempts`，与文档一致）。持久化正式账本只记 `Committed`。
`Error` 明确表示模拟器/规则侧出错且世界未变，不伪装成世界内行动失败。

## 七项硬约束如何落地

1. **验证与执行分离**：`validate()` 不调用提交入口、不改时钟、不写账本、不动快照（E13）。
2. **执行前重新检查条件**：`execute()` 总是重新 `validate()`（E14）；未注册规则类型验证返回
   `registered_type=False`（`Rejected`），不抛未捕获异常。
3. **原子提交**：正式差分经 `Runtime.commit_execution` 凭据入口一次性写入覆盖层、`changes`、账本
   与索引并递增 `state_version`；任一失败整份回滚（E15、E33）。非正式来源走 `commit_all` 但碰不到
   `executor` 覆盖。
4. **防重复执行**：按运行实例的权威账本与 `_execution_index`（O(1)）判定——同 ID 同内容 `Duplicate`、
   同 ID 不同内容 `Rejected`；不同历史分支各自独立（E16、E17、E30、E39）。恢复保留账本与已执行
   身份（E26、E40）。`EventId` 与 `RuntimeId`/`SnapshotId` 混用抛 `IdentityError`。
5. **时间一致性**：沿用 `WorldClock` 且由执行器统一兜底——`at` 不等于当前世界时间即拒绝（`None` 为
   未决）；同刻允许且不靠 ID 定因果（E21、E22、E23、E49）。
6. **冲突事件处理（8.6）**：V1 采用**串行提交**语义，账本记录 `sequence` 与 `world_time`，承认执行
   顺序可能影响结果（E24）；不自动生成所有可能历史分支。
7. **禁止隐式补全**：不创建缺失实体、不补未知资源、不造权限、不解决冲突、不发明新规则。越界写入
   拒绝；缺实体/缺证据按 Unknown 处理而非补齐。

## 正式记录与因果（10.2）

每条 `ExecutionRecord` 含：`sequence`（提交顺序，从 0 连续递增）、`event_id`、`proposal` 全文与
`proposal_digest`、`rule_id` 与 `rule_version`、`runtime_id`（提交该事件的运行实例，恢复后原样保留）、
`world_time`（发生时刻）、`origin`（提案来源）、`conditions`（验证时的各条件四值与证据）、`reads`
（读取了哪些状态）、`before`/`after`（改变前后值）、`deltas`（具体差分，`origin="executor"` 且 `ref`
指向事件 ID）、`parents`（提案声明的因果父事件）与 `reason`。这是最小的前向因果来源链；不做完整
因果图、溯因或反事实求解。

## 历史重放、历史验证与快照恢复（审计 P2 / P3）

必须区分三件事：

| 操作 | 入口 | 做什么 | 不做什么 |
|---|---|---|---|
| **差分重放** | `engine.replay(base_source=None, records=None, *, target_clock=None)` | 从基础状态重建新 `Runtime`，按顺序同步每条记录 `world_time`（倒退抛 `SnapshotError`）并凭 token 写入差分，最后推进到 `target_clock`（若指定），并把被重放的历史记录原样 `attach_execution_records` 到新实例账本供交叉核对 | 不重新执行规则、不查 `before` 矛盾、不生成新账本条目 |
| **历史一致性验证** | `engine.verify_history(runtime, records=None, *, registry=None)` | 逐条核对：序号 `== i` 连续唯一、事件 ID 不重复且 `rec.event_id == rec.proposal.event_id`、提案内容指纹一致、`rule_version` 与提案一致（可选 `registry` 核对 `rule_id`）、`rule_id` 非空字符串、`rec.origin == proposal.origin`、`rec.parents == tuple(str(p) for p in proposal.parents)`、`rec.conditions` 非空且所有 `required=True` 条件状态为 `True`；`world_time is not None` 且等于提案 `at`、`delta.at == world_time` 且世界时间不倒退；`deltas` 与 `after` 非空、差分 `(axis, subject)` 键无重复、`before` 与 `after` 的有序键列与差分键列完全一致、`before` 各值与此前历史模拟出的有效值一致、`after` 值与差分值一致、差分 `origin/ref` 正确；最后核对 `executor` 差分序列与实例 `changes()` 完全一致、重放覆盖层与当前 `executor` 覆盖层一致 | 不重新执行历史规则（**规则重新执行验证留待后续阶段**） |
| **差分重放 + 历史验证用于恢复** | `ExecutionSnapshot.restore()` / `load_execution_snapshot(path)` | 先在内嵌 PR 02 快照建出的临时实例上跑完整 `verify_history`，全部通过后才 `attach_execution_records` 挂上账本 | 任一步失败都不返回实例、不污染任何已有运行实例或执行器账本（E40） |

- **执行快照格式独立**：`kind = "canonlint.execution-snapshot"`，`format_version = 1`，内嵌完整 PR 02
  快照文档 + 正式账本 + `state_version` + 外层完整性哈希。PR 02 裸快照交给 `load_execution_snapshot`
  会被明确拒绝（不伪造空历史）。
- **API 形式**：`restore()` 与 `load_execution_snapshot(path)` 都**不需要传入已有引擎**，也不改写已有
  引擎；恢复后若要继续提交新事件，用 `ExecutionEngine(restored_runtime, rules=...)` 绑定新实例即可
  （E25、E26）。恢复实例的账本记录里祖先事件的 `runtime_id` 保留原值（E40）。
- **时钟边界**：`replay` 会把世界时钟推到各记录 `world_time`（及 `target_clock`）。若某历史从未锚定
  时钟（`world_time` 为 `None`），重放出的实例时钟仍是未锚定的——不能宣称「未锚定实例的完整运行状态
  已重放一致」（E27 验证时钟推进与最终有效状态，E37 验证时钟与历史连续性）。

## 本次明确不做

LLM 接入与训练、人物自主决策/信念/认知边界、张力调度、大规模并行历史搜索、自动生成新实体、
自动发明复合行动模板、完整资源经济、制度法律演化、高级行动计划、完整反事实推理、前端界面。
也不做：完整事件调度器（只有当前时刻原子变化）、完整因果图、运行时加载外部规则代码、
**历史规则的重新执行验证**（当前只做到差分重放 + 结构/状态连续性验证）。

## 已知限制与技术债

- **持续时间的行动未建模**：只有当前时刻的原子状态变化；持续过程留待后续阶段扩展。
- **同刻竞争只有串行语义**：不自动生成可能历史分支（顺序影响结果由账本 `sequence` 记录）。
- **执行快照内嵌完整状态与账本**：长历史下快照大小与创建/恢复时间随账本增长（见性能报告），增量
  快照优化留待后续 PR。
- **覆盖层混合来源**：同一实例上若直接构造过 `test-support` 覆盖（仅限没有正式覆盖的键），有效状态
  只认有账本支撑的 `executor` 覆盖；账本一致性也只核对 `executor` 覆盖层。
- **读集完整自动验证未实现**：`read_axes` 尚未由引擎自动核对实际读取范围（见上表）。
- **时钟未锚定历史**：`replay` 不凭空发明锚定时间。
- **条件明细文本**：`ValidationResult.reasons` 在非 valid 时自动拼接各条件 detail，仅为人读。

## 第一轮架构审计裁决已确认的语义口径

1. 位置未知阻塞物理交接：交付者、接收者、物品**三方**位置必须与交接地点相同；交接地点还需存在且
   类型为 `location`（E41–E43）。
2. 越界写入记 `Rejected`，非法差分导致提交失败记 `Error`（区分规则错误与世界内行动失败）。
3. 非 `Committed` 结果（含 `Duplicate`）只保留在 `attempts`，不进持久化正式账本。
4. 存在性映射：冲突优先 `Both` → 明确终结 `False` → 端点未定序/残缺 `Unknown` → 有卡/开窗 `True`
   → 纯引用无充分证据 `Unknown`。
5. 作者断言可提供必要条件支持，但必须标 `source="base-assertion"` 与来源说明，并保留卡片证据。
6. PR 02 `ALLOWED_ORIGINS` 新增 `executor`（并增加 `commit_all` 与 `ref` 字段、`state_version`），同时
   用凭据入口封闭正式写入权限。

## 测试、变异自证与性能

`simulation/tests/run_execution_tests.py` 共 **71 项检查**：E01–E30、第一轮审计新增 **E31–E51**（21 项）、
第二轮审计新增 **E52–E58**（7 项）、第三轮复检新增 **E59**，以及基础类型/四值/有效状态检查与守卫锁
（依赖方向、只读、无硬编码）。
E31–E51 对应第一轮审计验收：

- E31–E33（P1）：普通来源写不进正式状态；测试覆盖不能隐藏正式结果；差分绑定事件 ID 且与账本同成败。
- E34–E37（P2）：最终状态相同但中间 `before` 矛盾的历史被检出；序号/ID/规则版本一致；差分 `ref` 与时间
  相容、变更历史对应（含在重放实例上单独核对 `ref` 守卫）；重放推进时钟与历史连续性。
- E38–E40（P3）：跨实例操作拒绝；换执行器不忘事件、不同分支独立用同 ID；恢复失败不污染原账本且祖先
  `runtime_id` 保留。
- E41–E43（P4）：接收者异地拒绝、未知未决、冲突冲突态；交接地点不存在与类型非 location 拦截。
- E44–E46（P5）：缺失参数拒绝；完全未知实体未决不抛异常；未知移动实体与规则内部异常（`Error`）区分。
- E47–E48（P6）：连续交接后第二次交接直接来源指向第一次事件；基础历史证据分开保存、`origin_refs` 不拆字符。
- E49–E51（P7）：测试规则不调时间检查仍被引擎拦截未来/过去事件；空效果与无差异效果拒绝；自引用与不可
  解析父事件拒绝、合法父事件通过。

E52–E58 对应第二轮复检（全部经重封完整性哈希的快照文件或公开快照入口实测）：

- E52（P1-1）：手写 PR 02 快照塞假 `ref` 的 `executor` 覆盖，`EffectiveWorld` 回退基础值、后续交接不因此
  `Committed`；真实账本恢复后覆盖仍被正常采信；借用真事件 `ref` 但覆盖值改为第三值（`zhangsan`）时
  同样回退基础值 `licheng`（钉住交叉核对的值匹配半段）。
- E53（P1-2）：重封哈希后，`before` 为空、换成无关属性、重复键、`deltas/after` 空效果、`deltas` 重复键
  均抛 `SnapshotError` 拒绝恢复。
- E54（P1-2）：`world_time` 与 `at` 同设 `None`（配合同步 `at=None` 的内嵌 PR 02 快照隔离总账核对）、
  `rec.parents` 篡改、`rec.origin` 不符、`conditions` 为空、必要前提非 `True`、`rule_id` 空均拒绝恢复。
- E55（P2-1）：`validate` 与 `execute` 跨实例都抛 `ExecutionError`（E38 中也同步补了 `validate` 断言）。
- E56（P2-2）：规则返回 `(object(),)` 或 subject 为 list 的畸形效果归 `Error` 并记 `attempts`，不向外抛
  异常；非法 `EffectSpec` 构造抛 `RuleError`/`ValueError`。
- E57（P2-3）：旧候选值字母序在前（`a` 在前、`z` 在后）时，基础值 `direct_refs` 取命中值 `z` 对应卡片
  `("card:ev-mv-z",)`。
- E58（P3）：快照内提案 `actor=""` 重封哈希后抛 `SnapshotError`（不抛 `ProposalError`）；`ORIGINS` 白名单
  外 `origin` 拒绝；规则写不在实体索引的 `subject` 判 `Rejected` 且不创建实体。
- E59（第三轮 P1）：无 token 或假 token 调 `attach_execution_records` 抛 `PermissionError`（含给伪造快照
  实例补挂假账本）；已有真实账本的实例即使持真 token 清空或换假账也抛 `DeltaError`，原账本与索引不变、
  原事件重提仍 `Duplicate`。

**变异自证**：36 处定向变异全部使指定目标断言变红（首轮 8 处 + 第一轮修复新增 11 处 + 第二轮复检新增
14 处 + 第三轮复检新增 3 处），涵盖 M01–M36（第三轮新增：挂账去 token 核对→E59、去非空防覆盖→E59、
交叉核对去值匹配半段只留记录存在→E52）。第二轮新增的 14 处分别为：不核对账本直接信覆盖→E52；允许重复
键→E53；去掉键集合对应→E53；允许空差分→E53；允许 `world_time=None`→E54；去掉 `parents/origin` 核对→E54；
去掉 `conditions` 核对→E54；`validate` 跨实例放行→E38/E55；效果后处理保护区漏捕异常→E56；去掉
`EffectSpec` 校验→E56；`direct_refs` 退回 `candidates[0]`→E57；不包装 `ProposalError`→E58；不查 `ORIGINS`
白名单→E58；放行写不存在实体→E58。E15 与 E53 的部分子用例专门配了隔离后续对账的测试环境，确保变异
不是被别的守卫顺带兜住。还原全部采用反向精确写回（不用 `git checkout` 冲掉未提交代码）。

`simulation/tests/bench_execution.py`（不进 CI）给出基础世界规模、历史长度、运行期覆盖规模三个维度的
实测对照（具体数字见 PR 描述性能表）：结论只限定在实测范围内——有效查询用 O(1) 覆盖查找，不随覆盖
键数线性增长；事件查重用索引，不随历史长度平方增长；快照仍为全量格式，创建成本随历史线性增长。
