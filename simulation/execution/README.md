# simulation/execution/ · 受控事件执行与世界状态转移系统（PR 03）

> 基础：PR 01（只读适配层）与 PR 02（运行时与快照）均已合并进 `main`。
> 核心问题：给定已有世界状态与一个候选事件，系统能否判断它是否具备执行条件，并且**只通过
> 合法、可追溯的机制**改变世界？

**一句话**：候选事件**没有**修改世界的权限。只有通过验证并完成原子提交的事件，才能改变
正式运行状态。单独验证对世界是纯只读的。

## 四个对象的区分

| 对象 | 是什么 | 能否改变正式世界 |
|---|---|---|
| `EventProposal`（事件提案） | 希望发生的候选事件（谁、对什么、何时、在哪里、来源） | **不能**；不能自带差分或验证结果 |
| `EventRule`（事件规则） | 某类事件成立条件与效果的显式声明（含版本、读／写范围） | 本身不写世界 |
| `ValidationResult`（验证结果） | 各前置条件的独立四值结论、证据与整体汇总、当时的 `state_version` | **不能**；只读 |
| `StateDelta`（状态差分） / `ExecutionRecord`（执行记录） | 已提交事件产生的状态差分（`origin="executor"`，带事件 ID）与正式历史记录 | 已提交的差分改变了正式覆盖层 |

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
`detail`），不压成一条结论。

**作者断言的口径**（已按裁决实现）：断言推出的属性值（PR 01 的 `assertion-only`）可以作为
前置条件的支持（有支持、无否定），但有效状态标 `source = "base-assertion"`、条件 `detail` 写明
「来源：作者断言」，下游能区分它与「经过事件验证」的事实。

## 运行期有效状态查询（`effective.py`）

`EffectiveWorld(runtime)` 在 PR 01 的基础状态之上叠加运行期覆盖层：

- **只认 `origin="executor"` 的覆盖层**：PR 02 的 `test-support` 测试覆盖**不算**正式事件的事实来源。
- `EffectiveValue` 带：`value`、`source`（`base` / `base-assertion` / `event`）、`event_id`（来自哪条
  运行期事件）、`evidence`、`base_status` / `base_resolution` / `base_blocked_by` / `base_undecided`。
- **不掩盖基础冲突与未决**：`base_undecided` 始终报告基础属性的状态。没有运行期事件覆盖时，
  基础结论未确定（多候选、冲突、未定序、阻塞、无证据）→ `value` 为 `None`，不取第一个候选。
- 后续验证读取的是**有效状态**：铜灯已经交给王五后，有效保管人就是王五，李成不能再交一次（E11/E12）。
- PR 01 的原始查询接口（`runtime.state()` / `runtime.attribute()`）原样保留，作者资料不改。

## 内置事件类型与字段映射（按 PR 01 实际轴语义）

PR 01 的三个轴：`custodian`（保管，`custody` 事件与 `custody_of` 断言推出）、`holder`（持有/所有，
`transfer`/`grant`/`owns` 推出）、`location`（位置，`move` 推出）。**保管权、所有权与物理位置
分别处理。**

### 保管权交接 CustodyTransfer（`custody_transfer` v1）

- 声明：读 `custodian` / `location`，写 **`custodian`（仅此一个轴）**。
- 输入：`actor`=交付者、`participants` 恰含唯一 `receiver`、`objects` 恰 1 个物品、`location`=交接地点。
- 必要前提：交付者/接收者/物品存在（见下面的存在性映射）、交付者当前有效保管人 == 交付者、
  交付者位置与物品位置符合交接地点、交付者 ≠ 接收者、事件发生在当前时刻。
- 效果：只写 `custodian` = 接收者；`holder`、`location` 与存在性保持不变（E20）。

### 位置变化 Relocation（`relocation` v1）

- 声明：读 `location`，写 **`location`（仅此一个轴）**，不自动改所有权与保管权。
- 输入：`objects` 恰 1 个移动实体、`params.to` 目标地点、可选 `params.from` 声明起点。
- 通行机制：构造参数 `edges` 是**显式声明**的 `(起点, 终点)` 可达对（`mechanism` 命名该机制）。
  不在表中：默认 `Unknown`（无法证明可达，未决）；`strict_edges=True` 时 `False`（明确禁止，拒绝）。
  **禁止凭常识认定任意两处互达。**

### 存在性四值映射（仓库数据结构限制下的口径）

PR 01 的 `Existence` 是 `created` / `ended` 两个声明加窗口证据：

| 情况 | 四值 | 含义 |
|---|---|---|
| `ended` 为 `True`（已销毁/死亡） | `False` | 明确不存在（E05 拒绝） |
| 窗口自相矛盾 / `ended` 为 `Both` | `Both` | 存在冲突 |
| 端点未定序或残缺 | `Unknown` | 未决 |
| 有实体卡且无终结记录，或有开窗事件 | `True` | 存在（来源见证据） |
| 无实体卡也无开窗事件（如只被引用） | `Unknown` | **未确认存在**（E06 未决，不是拒绝） |

## 七项硬约束如何落地

1. **验证与执行分离**：`validate()` 不调用 `commit`、不改时钟、不写账本、不动快照（E13）。
2. **执行前重新检查条件**：`execute()` **总是重新验证**（`expected` 仅用于判断旧结果是否因
   `state_version` 变化而失效并记录说明），旧验证结果不能直接提交（E14）。
3. **原子提交**：PR 02 新增 `Runtime.commit_all(deltas)`——先把全部差分校验完再一次写入覆盖层
   与 `changes`、递增 `state_version`；任一失败一条都不写（E15）。效果差分越界由执行器在提交前
   拒绝（E10）。原子事件失败不留部分正式结果；多步骤计划的边界留给未来复合行动系统。
4. **防重复执行**：防重复只按**已提交账本**判定——同一 `EventId` 与相同内容返回 `Duplicate`（不重复
   生效），同 ID 不同内容明确 `Rejected`；不同历史分支各自独立（E16、E17、E30）。快照恢复保留账本
   与已执行身份（E26）。新增 `EventId` 类型，与 `RuntimeId`/`SnapshotId` 混用抛 `IdentityError`。
5. **时间一致性**：沿用 `WorldClock`；当前只支持**当前时刻的原子状态变化**——`proposal.at` 必须
   等于当前世界时间，早于当前时间（过去）或晚于当前时间（未来提前）均为必要前提 `False` → 拒绝；
   `at` 或时钟未锚定为 `None` 时为 `Unknown` → 未决。**未知时间不转成零**，同刻允许且不靠 ID 定因果。
6. **冲突事件处理（8.6）**：V1 采用**串行提交**语义，账本记录 `sequence` 与 `world_time`，并承认
   执行顺序可能影响结果（E23、E24）；不自动生成所有可能历史分支。
7. **禁止隐式补全**：不创建缺失实体、不补未知资源、不造权限、不解决冲突、不发明新规则。越界写入
   拒绝；缺实体/缺证据按 Unknown 处理而非补齐。

## 结果分类（10.1）

| 结果 | 含义 | 改正式世界？ |
|---|---|---|
| `Committed` | 已成功原子提交 | 是 |
| `Rejected` | 明确违反条件、未注册类型、越界写入或同 ID 不同提案 | 否 |
| `Unresolved` | 必要前提未知（含无法证明可达） | 否 |
| `Conflict` | 证据或必要前提冲突（Both） | 否 |
| `Duplicate` | 相同内容的事件已执行过 | 否 |
| `Error` | 模拟器或规则内部异常（如效果生成抛错、差分本身不合法导致提交失败） | 否 |

**Error 不写成「行动失败」**：它明确表示模拟器/规则侧出错且世界未变（E15）。非 Committed 的结果
只进进程内 `attempts` 供参考，**不写入持久化正式历史**；历史只记 `Committed`（不伪造历史）。

## 正式记录与因果（10.2）

每条 `ExecutionRecord` 含：`sequence`（提交顺序）、`event_id`、`proposal` 全文与 `proposal_digest`、
`rule_id` 与 `rule_version`、`runtime_id`、`world_time`（发生时刻）、`origin`（提案来源）、
`conditions`（验证时的各条件四值与证据）、`reads`（读取了哪些关键状态）、`before`/`after`（改变
前后值）、`deltas`（具体差分，带 `ref` 事件 ID）、`parents`（提案声明的前置事件）与 `reason`。
这是最小的前向因果来源链；不做完整因果图、溯因或反事实求解。

## 与快照系统集成（十一）

PR 02 的快照格式**不动**；PR 03 使用自己的**执行快照**格式
（`kind = "canonlint.execution-snapshot"`，`format_version = 1`），内嵌一份完整的 PR 02 快照文档
（自带完整性）+ 正式执行账本 + `state_version` + 外层完整性哈希。

- 保存与恢复：`save_execution_snapshot` / `load_execution_snapshot`（复用 PR 02 的拒绝规则与排他
  创建）与 `ExecutionSnapshot.restore(engine=...)`。
- 恢复时校验：内嵌 PR 02 快照完整性、外层完整性、账本里提案与指纹一致、事件 ID 不重复、世界时间
  不倒退，以及**账本重放结果必须等于当前 `executor` 覆盖层**——不一致明确拒绝（E28），不伪造历史。
- PR 02 的裸快照（无 `kind`）直接交给 `load_execution_snapshot` 会被**明确拒绝**（不伪造空历史）。
- 恢复后把账本装进新引擎（`restore(engine=...)`），已执行事件身份与顺序继续有效（E25、E26），
  恢复后的新事件不污染原快照（E30）。

## 本次明确不做

LLM 接入与训练、人物自主决策/信念/认知边界、张力调度、大规模并行历史搜索、自动生成新实体、
自动发明复合行动模板、完整资源经济、制度法律演化、高级行动计划、完整反事实推理、前端界面。
也不做：完整事件调度器（只有当前时刻原子变化）、完整因果图、运行时加载外部规则代码。

## 已知限制与技术债

- **持续时间的行动未建模**：只有当前时刻的原子状态变化；持续过程留待「明确阶段/完成条件」扩展。
- **同刻竞争只有串行语义**：不自动生成可能历史分支（顺序影响结果由账本 `sequence` 记录）。
- **执行快照内嵌完整状态**：长历史下快照大小与恢复时间随账本增长（见性能报告）。
- **覆盖层混合来源**：同一实例上若同时存在 `test-support` 与 `executor` 覆盖，有效状态只认
  `executor`；账本一致性也只核对 `executor` 覆盖层。
- **条件明细文本**：`ValidationResult.reasons` 在非 valid 时自动拼接各条件 detail，仅为人读。

## 需架构负责人确认的语义口径（本次自定）

1. 位置条件（交付者与物品位置）列为**必要前提**：位置未知 → `Unknown`（未决）而不默认放行。
2. 效果差分本身不合法导致 `commit_all` 失败记为 **`Error`**（规则/模拟器侧错误，世界未变），
   而非 `Rejected`；越界写入（规则改未声明属性）记 **`Rejected`**。
3. 非 Committed 的处理结果不写入持久化账本（避免把未发生的尝试写进正式历史），保留在 `attempts`。
4. 存在性映射（见上表）：「无实体卡但只被引用」= 未确认存在（Unknown）。
5. PR 02 的 `ALLOWED_ORIGINS` 增加 `executor`：为扩展来源注册表的有意改动，PR 02 测试中拿
   `executor` 举例「未登记来源」的三处断言已改用 `intruder`（未放宽其它断言）。

## 测试、变异自证与性能

`simulation/tests/run_execution_tests.py`（42 项）：E01–E30 全部场景 + 基础类型/四值/有效状态检查
+ 守卫锁（依赖方向、只读、无硬编码）。八处变异自证全部精确命中任务书指定的目标断言（实际记录
见 PR 描述）。

`simulation/tests/bench_execution.py`（不进 CI）给出验证、连续执行、世界规模与历史长度的实测对照，
**不设依赖具体机器的硬门槛**，也不把「创建空白实例」的成本等同于「推演」的成本。
