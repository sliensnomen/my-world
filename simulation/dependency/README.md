# simulation/dependency/ · 因果依赖与延迟实例化（PR06）

**产品状态**：现行主线，部分交付（PR06 V1 有限域因果分析与条件展开；不含 PR07 行动机会计算、LLM 或 ATMS）。
**一句话说明**：让尚未确定的细节继续保持未决，只在查询、观察或候选事件真正需要时，按声明的因果依赖和有限约束展开相关候选，而不把假设写进正式世界或人物认知。

## 它能解决什么问题

作者只写“青河村有居民”时，不必立即给每个人生成职业和经历。以后做一次交接查询，只需要确定与交接合法性或现场观察相关的变量；无关物品的位置仍可保持 `Deferred`（尚未展开）。

如果以后补全人物细节，补全必须满足过去事实、硬证据和已声明依赖，不能因为剧情临时需要就捏造一个本应对过去产生影响的因果机制。

## L0 / L1 / L2 与 PR01 四值

| 层次 | 内容 | 本模块何时建立 |
|---|---|---|
| L0 引用位置 | `AttributeAddress`（实体 ID、属性 ID、`stage` 阶段、`origin_id` 同源标识） | 注册变量时建立；跨分叉保持同源地址 |
| L1 因果机制 | PR03 规则 `read_axes` / `write_axes`、显式额外依赖、PR04 `VisibilityRule`、约束和依赖图 | 查询前声明；未完整声明时保守拒绝剪枝 |
| L2 具体取值 | 候选值、联合合法组合和条件记录 | 只在分析上下文里按需展开，不写回正式世界 |

### 统一有效证据合并（`EvidenceMerger`）

PR01 基础证据、PR03 正式事件当前值和 PR06 候选/假设先经 `ctx.merger`（`merge.py`）合并成 `MergedEvidence`，再进入下游，不各自实现优先级：

- PR03 正式事件覆盖和 PR01 硬值优先于候选赋值；PR06 假设只作用于真正未决变量，且只在本运行时/时钟位置有效。
- 候选或假设与硬值/明确否定冲突时合并为 `Both`，不静默改成假设值或否定值。
- `resolve`、`_ContextWorld`（供 PR03 `validate` 和可见性规则使用）、观察者位置读取和 `matches` 都经过同一 `EvidenceMerger.merge`。
- 存在性（`attribute="existence"` 且 `stage="current"`）统一继承 `EffectiveWorld.existence_of` 的四值，True 与 False 对称：

  | 有效存在证据 | 合并与候选规则 |
  |---|---|
  | `True` | 固定存在（硬值 True）：不进分支，`resolve` 为 `Resolved/True`，域外开放域不影响它；`base_value=False` 与 `assume(False)` 抛 `EvidenceConflictError` |
  | `False` | 固定不存在（硬值 False）：`base_value=True`、`assume(True)` 抛 `EvidenceConflictError`，候选 True 不能复活 |
  | `Both` | 保留 `Both` 冲突，不被候选或 `base_value` 裁决；依赖它的查询产生冲突 |
  | `Unknown` | 才允许按有限候选、`base_value` 或 `assume` 展开；显式 `base_value=True` 后只有 True 候选，False 不匹配 `matches` |

  未注册存在变量时 `_ContextWorld.existence_of` 也直接返回 `EffectiveWorld.existence_of` 的原始四值（含 `Both`，不降级成 `Unknown`）。
- 观察位置依赖完全由 `VisibilityRule` 决定（与 PR04 `allows_receiver` 同口径）：`receiver_mode == "at_location"`（现场目击）或 `require_same_location=True` 时才把观察者位置纳入初始相关变量并读取其位置；指定接收者的公告（`audience`）和不要求同地点的角色通知（`roles`）不读取、不展开观察者位置变量。因此不要求同地的公告面对观察者位置 `Unknown`、开放未决或 `Both` 仍能正常得出观察结果，不会被 `Unsupported` 或位置冲突拖垮。
- 需要位置时，观察者位置的 `Unknown` 和 `Both` 独立保留在 `outcome["observation_status"]`（取值 `"Unknown"` / `"Both"`），对应 `observations` 为 `None`（不等于不可观察的 `False`）；四值优先级沿用 PR03 `Both > False > Unknown > True`。
- `matches` 复用合并结果检查硬值、明确否定和上下文约束，并拒绝跨版本记录（`runtime_token`、`context_version`、`dependency_version`、`context_id`、`history_ref` 任一不符即 `False`）。普通封闭值域只是注册时点的候选生成集合，不是永久类型约束：正式事件产生域外新值（如保管人变成王五）后，硬值优先，`matches` 不按旧值域拒绝该硬值；永久类型约束应由 PR03 规则在执行器提交前检查。

L0–L2 是属性建立层次，不是未来的六级模拟精度。历史身份由上下文 `history_ref` 单独记录，与属性地址、变量身份 `VariableId` 和取值都不混用。

PR01 四值 `Status`（`True` / `False` / `Unknown` / `Both`）继续表达证据；`ValueState`（取值状态）另外表达：

| 值 | 含义 |
|---|---|
| `Unknown` | 没有充分支持或否定证据（事件条件可产生 `Unresolved`） |
| `Both` | 同时有支持和否定证据，不做裁决 |
| `Deferred` | 有封闭候选但尚未选定一个值；开放未知也保持 Deferred 且 `domain_complete=False` |
| `Resolved` | 在当前条件与有限域下有确定结果（联合查询可给出多组合法组合） |
| `Unsatisfiable` | 封闭候选和声明约束下没有相容赋值 |
| `Budget exhausted` | 预算不足，未探索组合不等于被逻辑排除 |
| `Unsupported` | 开放值域需要有限枚举、规则依赖声明不完整或存在同刻依赖循环 |

`Domain.open_unknown()`（开放值域）不会转成封闭枚举；`Domain.empty()` 明确表示空域并导致不可满足。

## 使用入口与最小例子

只读查询示例（不写入 Runtime）：

```python
from simulation.dependency import AnalysisContext, Domain, AttributeAddress, RuleDependency
from simulation.execution.custody import CustodyTransferRule
from simulation.execution import EventProposal

address = AttributeAddress("lamp", "custodian", stage="current")
ctx = AnalysisContext("history-A", runtime=runtime)
ctx.add_variable(address, Domain.enumeration(("li", "zhang")))

proposal = EventProposal(
    event_id="candidate-1", event_type="custody_transfer", actor="li",
    participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="dock", origin="test")
binding = RuleDependency.from_event_rule(CustodyTransferRule(), complete=True)
result = ctx.evaluate_event(CustodyTransferRule(), proposal, dependency=binding)
```

`result.records` 是条件记录；每条 `ConditionRecord` 含部分固定赋值 `fixed`（包含当前时点仍有效的 `assume` 假设，不含已过期假设）、`assumptions`、结构化结果 `outcome`、规则版本和历史引用。`fixed`、`outcome`（含嵌套的 `conditions` / `effects` / `observations`）和 `assumptions` 都深层冻结，外部修改会抛 `TypeError`；`to_dict()` 返回独立的普通字典/列表副本，改副本不影响原记录。候选世界匹配必须调用 `ctx.matches(record, full_assignment)`，不能只对部分 `fixed` 做手工拼接；属性元组键只解析到本上下文 `origin_id`（无歧义的 `current` 阶段），不做跨来源排序回退。`ctx.is_current(result)` 在规则、约束、假设、依赖图或运行时状态/时钟变化后返回 `False`；推进后的旧 `ConditionRecord` 同样不能跨版本匹配。

## 正式支持的范围

- **地址与值域**：布尔、有限枚举、有限实体引用、单值、开放未知和空值域；跨阶段 `stage` 与跨来源 `origin_id` 严格隔离。`_ContextWorld` 只按当前上下文的精确 `origin_id` 和查询 `stage` 取变量，来源缺失时直接读该来源的运行时/基础状态，不排序挑选其他来源的变量；事件和观察初始变量也只收本来源地址。候选域记录注册时的运行时令牌（`domain_token`）标明时间适用范围。
- **约束**：`Equals`、`NotEquals`、`CandidateRestriction`、`AllowedCombinations` 和 `MutuallyExclusive`（布尔互斥，任意两个至多一个为真）。
- **依赖**：显式约束闭包、依赖图间接依赖闭包、PR03 `read_axes`/`write_axes`、PR04 观察者的位置与规则版本依赖。
- **保守规则**：`RuleDependency.complete` 默认是 `False`。调用方必须确认读取范围完整（包括存在性、实体类型和规则隐含条件）后才显式传 `complete=True`。默认直接返回 `Unsupported`，不宣称其他变量可安全忽略。PR03 `EffectiveWorld.reads` 只代表一次实际读取，不作为路径无关证明。
- **联合展开**：有限域笛卡尔积过滤约束，输出相容条件组合；开放域在需要联合展开时返回 `Unsupported`。
- **预算与过期**：`budget` 限制真实候选组合枚举（`islice`），预算为 0 时组合枚举、事件求值和条件变量读取都为 0；预算不足返回 `Budget exhausted` 和未探索组合数。结果绑定 `context_version`、上下文实例 ID、Runtime `state_version`/账本长度/时钟和依赖图版本。`DependencyGraph` 节点自循环也会被检出。
- **分支隔离**：`context.fork(history_ref)` 复制独立假设、约束、图、审计和计数；硬证据和 `Both` 不能被 `assume` 覆盖。
- **审计**：`audit_records()` 记录触发来源、展开地址、历史、规则 ID/版本、值域完整性和原因。

## 与 PR01–PR05 的关系

- PR01：硬证据、明确否定和 `Both` 不能被候选覆盖；`EffectiveWorld` 只作基础值读取。
- PR02/PR03：事件合法性直接调用 PR03 权威入口 `ExecutionEngine.validate(proposal, world=...)`（该方法新增可选 world 视图参数，默认仍用 `EffectiveWorld`）。时间条件、因果父事件、`registry` 版本检查及 `ValidationResult.summarize` 的 `Both > False > Unknown > True` 优先级与正式验证完全一致。当前阶段变量动态读取 `EffectiveWorld`（含后续正式事件覆盖），不复用初始化时的旧快照值；不调用执行器提交正式事件。
- PR04：只复用 `VisibilityRule` 的 `candidate_receivers`、位置条件（`allows_receiver` 同口径）和版本声明计算“能否观察”。不调用 `CognitionEngine` 写观察或信念，人物不会知道系统做过假设。测试中用真实 `CognitionEngine(rt, visibility_rules=[...])` 提交事件并 `sync()`，与 PR06 对提交前同一世界的候选观察做差分对照。
- PR05：上下文可以绑定分支的 `branch.runtime`（只读引用），也可为多个候选分支各建独立 `AnalysisContext`。PR05 快照格式不变；分析上下文不跨进程恢复，跨进程后必须新建上下文重新计算，不能复用旧条件记录。

## 实验与确定性计数

```bash
python3 simulation/tests/run_dependency_tests.py
```

测试共 49 项，覆盖 D01–D27、实验 A–R 和 P14–P17 回归。D27 验证同 `rule_id/version/event_type` 但前置条件或 `effects` 不同的规则实现各自独立得出对应结论、与查询先后顺序无关，且条件记录里的 `validate` 与 `effects` 来自同一 canonical 规则对象。执行器缓存按规则实现签名（类对象、`preconditions`/`check_inputs`/`effects` 底层函数对象、读写轴与身份三元组）分桶，同实现的不同实例共享执行器，不同实现不共用执行器；`fork` 通过 `_new_child_context` 工厂钩子构造子上下文（基类默认产 `AnalysisContext`，子类如 PR07 重写保留子类类型与规则登记表）。D26 做定向断言：对指定地址、指定读取路径和指定结果字段同时核对「经过统一合并层」与「合并结果决定了输出字段」——单独让赵六位置读取绕过合并层改读运行时会使 D26 直接变红。独立穷举参照在测试文件里自行构造完整世界与 world 接口，不调用延迟展开实现；合法性参照与正式验证共用 PR03 权威语义。实验 E 只放行 4 种二值组合中的 2 种，并验证其余组合被条件记录覆盖 0 次。

| 实验 | 实际结果 | 关键确定性计数 |
|---|---|---|
| A 铜灯交接 | 16 个完整世界各恰好被一个条件记录覆盖，逐世界结果一致；赵六与无关物品位置未展开 | 原变量 4、展开变量 2、完整世界 16、条件记录 4、求值调用 4、未解析变量 2；无关变量读取不触发提前展开（相关条件所需的共享变量读取照常计数） |
| B 观察依赖 | 交接合法性查询仍只展开 2 个变量；“赵六能否观察”展开 3 个变量（加入赵六位置）；无关物品位置仍 Deferred | 合法性展开 2；观察展开 3；两者都与独立 16 世界参照逐结果一致 |
| C 两村缺粮 | 合法组合只有 `{青河缺, 白石足}` 与 `{青河足, 白石缺}`；假设一值收缩另一值；冲突为 `Unsatisfiable`；预算 1 为 `Budget exhausted` | 合法组合 2、非法组合 2、冲突排除与预算路径分开 |
| D 历史隔离 | 父上下文仍 Deferred，A/B 各自假设互不污染 | 历史引用独立；不调用人物认知更新 |
| E 提前与延迟（非平凡约束） | 16 个完整世界中合法世界各覆盖一次，非法世界覆盖 0 次；合法性、前置条件、排除原因、观察和效果逐项一致 | 覆盖完整性 `coverage_complete=True`，未探索组合数 0 |
| F 真实预算 | 预算 0 时组合枚举、事件求值、变量读取均为 0；预算 1 最多枚举和求值 1 次；30 个无关变量不影响展开变量数 | `combination_enumerations` / `event_evaluations` 与实际包装计数一致 |
| G Both 与排列 | 两种候选排列下 `resolve`、`resolve_joint`、事件 `conflict` 与观察 `None` 完全一致；显式 `base_value` 覆盖硬位置抛 `EvidenceConflictError` | 候选顺序不改变结果 |
| H 历史推进 | 真实 PR05 分支提交交接后，旧结果失效，重查保管人变为王五，再次交接为 rejected；图加边也使旧结果失效 | `state_version` 与依赖图版本核对 |
| I 假设与非平凡覆盖 | 假设李成后 2 条记录代表 8 个相容世界，8 个世界各被 `ctx.matches` 匹配一次、违反假设的 8 个世界匹配 0 次；无关约束矛盾为 `Unsatisfiable` 且 `global_consistency=no-global-compatible` | 局部覆盖、全局相容与全局未验证分开 |
| J 来源与阶段 | `origin_id="world-A"` 观察变量进入展开；t5 查询不含 t6；错误规则 ID/版本返回 `Unsupported`；单节点自循环检出 | 地址四元组与规则身份核对 |
| K 执行器一致 | 过去时间 T4 在 PR03 与 PR06 都为 rejected；`Both+False` 都为 `conflict`；16 个具体世界逐一用 PR03 对真实 Runtime 验证与 PR06 一致 | 全部使用 `ExecutionEngine.validate` |
| L 存在性继承 | 已销毁铜灯不能被注册单值 True、`base_value=True`、假设 True 或事件候选恢复；未注册变量时继承 `EffectiveWorld.existence_of` 的 `False` 与 `Both` | 交接结果与 PR03 一致为 `rejected`，`item_exists=False` |
| M 假设与值域时间范围 | 正式交接提交后旧假设失效，新记录不再携带 `CUST=li`，可匹配王五、拒绝李成；旧记录跨 `runtime_token` / `context_version` 拒绝匹配；域外硬值王五不被旧候选域拦截 | 旧假设保留在上下文历史中但不进入 `_active_assumptions()` |
| N 空域与全排除 | 无关空值域、候选被否定全部排除、相关空值域和无关矛盾约束的 `complete_worlds` 都为 0，不宣称完整覆盖 | `global_consistency=no-global-compatible`、`coverage_complete=False`、`records=()` |
| O 观察者位置四值 | 赵六位置 `Both` 与 `Unknown` 分别输出 `observation_status="Both"` / `"Unknown"` 且 `observations=None`；确定不在现场为 `False` | 复用 PR03 四值优先级 |
| P 多来源隔离 | `world-A` 只展开 `world-A` 变量；`world-C` 来源缺失时不按排序回退到 `world-A`；`matches` 元组键不跨来源映射 | 精确四元组地址匹配 |
| Q 真实求值计数 | 全局未验证（预算不够证明约束闭包）时不做事件求值，报告计数与包装统计的实际调用数一致；覆盖预算 0、规则声明不完整、正常事件/观察路径 | `event_evaluations == evaluation_calls == 实际调用次数`，`condition_records == len(records)` |
| R 深层只读 | 修改 `outcome` 嵌套效果/条件/观察字典、固定赋值或 `assumptions` 均抛 `TypeError`；`to_dict()` 副本被改后原记录不变 | 递归 `MappingProxyType` + `tuple` 冻结 |

### 覆盖与全局相容性字段

- `local_coverage_complete`：当前预算内相关组合是否已全部枚举；`coverage_complete` 还要求 `global_consistency == "global-compatible"`、有可行相关组合，并且每条产出记录都通过绑定原计算赋值与当前合并层的 `matches` 完整世界验证。
- `global_consistency`：`global-compatible`（其他约束也存在相容赋值）、`no-global-compatible`（空值域、全候选被排除或约束闭包无可行赋值，此时 `complete_worlds == 0`、不返回记录且不宣称完整覆盖）或 `unverified`（开放域、约束闭包含 Both 或预算不足以证明，此时也不做会被丢弃的事件求值）。全局检查只在约束变量闭包上求值，不调用事件求值，也不枚举无关非约束变量。
- 零候选与零变量的数学区分：只要枚举范围内存在一个候选数为零的变量（空域或候选被全排除），`_enumerate_rows` 立即停止并返回零个组合（`total=0`、`rows=[]`）；`resolve_joint` 对这些变量返回 `Unsatisfiable` 且 `combinations == ()`，`full_expansion_baseline` 返回 `BaselineReport(0, 0, 0, 0)`。而没有任何需要展开的变量时（`resolve_joint(())`），恰有一个空赋值 `({},)`，可正常参与后续求值。
- 约束回溯补全保留实际找到的完整赋值（`_constraint_extension` 返回赋值字典而不是布尔值），条件记录匹配验证直接使用该补全赋值，不再退回取候选首值，因此无关受约束变量的候选排列顺序不影响覆盖结论。

确定性计数通过 `QueryResult.metrics` 提供：`original_variables`、`expanded_variables`、`complete_worlds`（考虑假设与硬值后的相容世界域乘积）、`condition_records`、`combination_enumerations`（实际组合枚举数）、`excluded`（约束排除数）、`event_evaluations` / `evaluation_calls`（实际事件验证次数）、`variable_reads`、`unresolved`、`unresolved_combinations`、`global_constraint_checks` 和 `dedup_baseline`。默认查询的 `dedup_baseline` 恒为 `None`，不隐式全量枚举；需要基线时显式调用 `ctx.full_expansion_baseline(...)`，返回 `BaselineReport(complete_worlds, compatible_worlds, dedup_count, evaluation_calls)`。

条件记录数少只说明把多个完整世界共享为条件，不说明内存或耗时同比下降。本阶段不跑大规模性能矩阵。

## 现在明确做不到的事

- 不计算完整行动机会，不做人物自主目标生成或 LLM 自动补全。
- 不做无限值域、通用约束求解器、ATMS 或自动历史因果修订。
- 规则依赖声明不完整时不能给出“可安全忽略某变量”的结论。
- 条件记录属于分析上下文，不是正式世界状态，也不是 PR05 完整历史快照的一部分。
- 分析上下文不可跨进程恢复；`QueryResult` 不承诺跨进程或跨上下文版本复用。
- 不证明一般行动机会保持、任意未来行为等价或完整反事实正确性。
- **已登记技术债（非本轮合并阻塞）——约束连通分量分解**：`_global_analysis` 目前把所有显式约束变量放进同一个笛卡尔积逐组检查。实测 2、4、6 个互相独立、各自只有唯一合法值的布尔变量时，`global_constraint_checks` 分别为 4、16、64（`2^n` 增长），即使每组约束独立可解。后续优化方向是按约束图（变量为节点、共约束为边）的连通分量拆成独立约束组，分别求解相容性与相容组合数，再组合各分量结论（总相容世界数为各分量可行赋值数的乘积，若任一分量为 0 则全局为 0）。本 PR 限定有限域初版，保留该优化到后续专项处理。

## 维护地图

| 要改什么 | 代码 | 测试证据 |
|---|---|---|
| 地址与变量身份 | `identity.py` | D01–D02 |
| 值域与开放域 | `domains.py` | D03–D04、D13 |
| 联合约束 | `constraints.py` | D05–D07、实验 C |
| 依赖图与规则依赖 | `dependencies.py` | D08–D10、D16–D17、D21–D22 |
| 延迟展开、条件记录与计数 | `context.py`、`resolution.py` | D11–D15、D18–D25、实验 A–R、P14–P16 |
| 统一证据合并与存在性继承 | `merge.py` | D12、D26、实验 G、L、O、P17 |
| 展开审计 | `audit.py` | D24 |
