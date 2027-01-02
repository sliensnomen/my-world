# simulation/opportunity/ · 行动机会与有限视野验证（PR07）

**产品状态**：现行主线，部分交付（PR07 V1 经首轮审计 R1–R7 与复审 P1–P3/O45 修复后的只读机会查询与有限前缀比较；不含 PR08 目标/归因、PR09 复合规划或 LLM）。
**一句话说明**：在一个已声明的有限世界里，少展开一些无关未知细节，同时把某人能尝试什么、谁能拒绝他、窗口何时关闭、他当时能知道什么查清楚，并能用独立参照表核对提前展开与按需展开是否保留了同样的机会。

## 它能解决什么问题

官员 T1 没查档、T3 把粮车送走了。只回放已经发生的历史会得出「查档功能删了也没关系」；要发现删错了什么，必须回到 T1 的信息条件检查那条没走过的路。反过来，T4 才到的回信提前给官员看，即使让运输结果更好，世界也已经失真；只改终局档案而没有改变当时可见经历时，档案差异与决策差异必须分开报告。

## 最小例子与入口

```bash
python3 examples/opportunity_demo.py
python3 simulation/tests/run_opportunity_tests.py
python3 tools/check.py case opportunity O35
python3 tools/check.py module opportunity
```

最小代码用法（只读，不提交正式事件）：

```python
ctx = OpportunityContext("branch-id", runtime=branch.runtime, rule_dependencies=[dep])
ctx.add_variable(cust_addr, Domain.enumeration(("li", "zhang")))
engine = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(CustodyTransferRule(),))
record = engine.query_action(action_ref, CustodyTransferRule(), proposal, dependency=dep)
subject_input = build_subject_input(branch.cognition.view_for("li"), known_methods, subjective_rules)
```

## 正式支持的范围与职责边界

- **稳定行动标识 `ActionRef`**：由主体 `actor`、动作类型 `action_type`、参数元组 `params`、阶段 `stage` 与窗口 `window` 共同决定身份；同名不同对象、不同回应者或不同阶段不串号。
- **动作—提案—规则绑定 `ProposalBinding`**：`query_action` 在验证前按三段顺序把关，**全部不耗费事件验证预算、不调用 PR06 事件求值**：
  1. 结构性范围外（动作类型未在 `scope.declared_actions`、阶段与 `scope.stage` 不符、`scope.rule_versions` 声明的规则 ID 缺失或版本不等于规则对象版本）直接返回 `in_scope=False`、`completion="unsupported"`、`quantifier="undetermined"`。
  2. 身份不自洽（`action.actor != proposal.actor`、映射后 `event_type` 与提案或规则不符、`proposal.rule_version != rule.version`、参与者/客体/提案参数值不符，或出现既无显式映射也不在提案字段中的动作参数）抛类型化异常 `ActionBindingError`（属于 `OpportunityError`）。参数名不同的适配器用 `ProposalBinding(event_type_map=..., param_map=...)` 声明 `participant` / `object_index` / `param` / `location` 映射；也可指定 `rule_id` 绑定。
  3. 主体与时间范围外（动作主体不在 `scope.subjects` 中，或分析时点超过 `scope.horizon`）返回范围外 `unsupported`。
- **规则实现权威与缓存隔离（`RuleConflictError`）**：PR06 基类的执行器缓存已按规则实现签名分桶（同实现共享、不同实现各自隔离且 `validate`/`effects` 同源）。PR07 在此基础上采用更严格的单一实现权威：`OpportunityContext` 通过 `register_rule_implementation`（或构造参数 `rules=`）登记唯一权威规则对象，`OpportunityEngine` 构造时把 `event_rules` 注册进上下文（同时构造 `registry` 或默认由 `event_rules` 构建）。上下文的 `_engine`、`evaluate_event`/`evaluate_observation` 和 `_event_outcome` 都会先把规则对象规范化为该登记实例再验证，并对同一 `rule_id` 下 `type` 或 `preconditions`/`check_inputs`/`effects` 函数不同的对象抛 `RuleConflictError`——在验证前抛出，零事件求值、零预算消耗，因此「先正常后宽松」与「先宽松后正常」不会改变正常规则判定。同一规则类的新实例允许使用（内部仍用规范实例执行）；共享上下文的第二个引擎若注册冲突实现也会抛错。机会记录保存 `rule_impl`（实现类路径），`is_current` 一并核对。
- **上下文类型与显式注册表双入口封闭**：`OpportunityEngine` 只接受 `OpportunityContext`，构造时传入普通 PR06 `AnalysisContext` 直接抛 `ScopeError`（普通 PR06 上下文虽已不再发生跨实现缓存污染，但缺少 PR07 单一权威登记约束，PR07 仍按类型门禁拒绝）；即便引擎私有 `_ctx` 被替换成普通上下文，查询（`_check_ctx_bound`）抛 `ScopeError`、`is_current` 返回 `False`。显式传入的 `registry` 与 `event_rules` 中同事件类型的规则在构造时必须满足 `rule_id`、`version` 一致且 `_same_rule_impl` 通过，否则抛 `RuleConflictError`；`query_action` 在预算扣除与 PR06 求值前再核一次 `_assert_registry_rule_consistent`（冲突零求值零预算）；`is_current` 除 ID 与版本外也对 `registry.get(...)` 的结果核对 `_same_rule_impl`，所以注册表被换成同 ID/版本的另一实现后，旧记录 `is_current=False`、`require_current` 抛 `StaleOpportunityError`。
- **行动参数双向完整性**：默认要求提案 `participants` 的每个角色与 `objects` 的每个客体都由 `ActionRef.params`（或 `param_map` 显式映射）提供且值一致，不能只遍历已给的参数单向检查。省略 `receiver` 的「李成交接灯」无法同时借不同接收者提案返回 `valid`/`rejected`（直接抛 `ActionBindingError` 且不耗预算）；完整提供时不同接收者的 `ActionRef.key()` 必不相同。`ProposalBinding` 提供三类显式声明：`identity_params`（必须出现在动作参数中的额外必需身份参数，如提案 `params` 中的键）、`non_identity_params`（免除映射到提案字段的适配器附加参数名；这些名字仍在 `ActionRef.key()` 中）、`non_identity_proposal_fields`（免除必须由动作参数提供的提案字段，如载体对象 `exog` 或非身份参与者角色）。`identity_params` 与 `non_identity_params` 或与 `param_map` 重叠会在构造时报 `ScopeError`。
- **horizon 单位与生效点**：`AnalysisScope.horizon` 是与世界时钟同单位的**绝对时间终点**（不是相对跨度）。生效于提案分析时点 `proposal.at`（`at` 未给时取当前世界时钟 `now`）；`t_at > horizon` 判为范围外。实验 A 的 T1–T3 是场景决策时点，终局目标探针统一在分析截面时钟 T5 评估（提案 `at=5`、`horizon=5`）。
- **机会窗口 `Window` 与未知窗口时间**：记录起止、端点是否包含、持续时长 `duration` 与期限类型 `deadline_basis`（`departure` 看启动时刻，`arrival` 看启动+持续后的到达时刻）。窗口时间未知（`proposal.at` 与当前时钟都不可得）时 `OpportunityRecord.window_open` 为 `None` 而不是 `False`，不会直接认定窗口已关闭，`quantifier` 保持 `undetermined`。
- **PR06 依赖保守透传与预算**：
  - `dependency` 省略时原样传 `None` 给 `AnalysisContext.evaluate_event`，由 PR06 使用**上下文已登记依赖**（含 `complete=False`、`extra_addresses` 等）或 PR06 默认 `RuleDependency.from_event_rule`（默认 `complete=False`）；PR07 不偷造 `complete=True`。不完整依赖得到 `completion="unsupported"` 与 PR06 原始 `value_state`。
  - `BudgetLedger` 管组合预算，引擎另记录累计 `combination_enumerations` 消耗：有效预算取「`scope.combination_budget` 扣除本引擎累计已花后的余额」与「传入账本 `remaining`」的较小者（非空项取 min）。因此 `scope.combination_budget=0` 不能被外部宽松账本绕过，同一引擎累计花费也不能突破声明的 scope 组合上限。零组合预算下不调用 PR06 验证、不枚举候选，仍允许返回窗口、成本等已有元数据。
  - `PrefixBudget`（在 `compare.py`）是可跨多次 `expand_prefix_tree` 共享的前缀扩展账本；`run_a_candidate(prefix_budget=...)` 把同一个 `PrefixBudget` 传给全部世界，整次扩展数不超过该上限（每世界独立限额属于另一口径，本轮未默认开启）。
- **有效期、重绑定、规则注册表与视图指纹**：
  - 构造与每次查询都核对 `ctx.history_ref == scope.history_ref` 与 `ctx` 的 `origin_id == scope.origin_id`（不一致在构造时抛 `ScopeError`）。引擎创建后若调用 `ctx.rebind(...)` 或改变 origin，旧记录 `is_current` 为 `False`，继续用旧引擎 `query_action` 抛 `StaleOpportunityError`——要求按新历史重建引擎（或同步重绑范围）后再查。
  - `is_current` 逐项核对记录 `rule_versions` 在当前引擎 `event_rules` 与 `RuleRegistry`（可经 `registry=` 显式传入）中存在且版本一致；规则缺失或版本不符返回 `False`，绝不因过滤成空集放行。
  - 若记录带 `view_fingerprints`：`is_current(record)` / `require_current(record)` 未提供 `view_for_subject` 时返回 `False` / 抛 `StaleOpportunityError`，不会漏验视图。公开完整复用入口是 `is_current(record, view_for_subject=...)` 或 `require_current(record, view_for_subject=...)`（`is_current_with_views` 同义）。显式传 `objective_only=True` 只核验客观部分（范围、历史、上下文、运行时、规则表），用于明确的客观-only 消费边界。
- **PR03/PR06 边界**：事件步骤调用 PR06 `evaluate_event`，内部经 `EvidenceMerger` 合并硬证据与候选并由 PR03 `ExecutionEngine.validate` 统一判定；`OpportunityContext._event_outcome` 在同一次验证结果 `vr` 上附带 `condition_details` 与 `reads`（真实读取的轴与主体），不多跑一次验证。机会查询本身不写正式世界；正式提交仍须由调用方走 `Branch.execute_event` 并由 PR03 执行器重新验证。

## 四视角分离与主体侧菜单

### 四视角（`perspectives.py`）

- `four_perspectives` 要求 `objective_record.action.key() == action.key()` 且 `subject_view.subject_id == action.actor`，否则抛 `PerspectiveError`。所有视角结果都带 `action_key` 供核对。
- `objective`（客观）：`status` 映射 PR03 前提真值（`valid→True`、`rejected→False`、`unresolved→Unknown`、`conflict→Both`），**单读 `status` 不等于「现在能做」**；同时返回 `premise_verdict`、`quantifier`、`completion`、`window_open`（窗口关闭可以同时出现前提 `valid` 与量化 `all_infeasible`）。
- `subjective`（主观）：只读当事人 `SubjectView` 与 `SubjectiveRule`；视图主体与动作主体不一致抛 `PerspectiveError`；无匹配规则或条件证据不足返回 `Unknown` 并保留菜单尝试入口。
- `considered`（实际考虑）：只读 `ConsiderationRecord`，按 `as_of`（缺省为 `action.window.end`）过滤掉 `time > as_of` 的未来记录；`version` 显式指定时只取该版本，`version=None` 且版本均为整数时先取最大版本；再取最新有效时点 `t_max` 的记录：
  - 仅正记录报 `recorded`（`True`）；仅负记录报 `explicitly_denied`（`False`）；同一有效时点正反并存报 `Status.BOTH`、`detail_code="conflicted"`，并在 `sources` 保留双方全部来源，`source` 标为 `consideration-conflict`；无记录报 `unrecorded`（`Unknown`）。正反两种来源记录都有 `perspective_integrity_error` 校验。
- `social`（社会认知）：只读指定观察者 `observer_view` 与 `social_rules`，不回退当事人或全知视图。`SubjectiveRule` 条件支持 `$actor`（目标行动主体）、`$self`（视图主体）、`$param:<参数名>`（动作参数值）占位符，以及 `match_params`（按对象/回应者参数筛选适用规则）和 `subject_scoped=True`（要求条件主体全部使用 `$` 占位符，禁止硬编码他人 ID）。因此观察者相信「li 有权」不会让「wang 有权」的社会判断变成 `True`，缺少对应依据时保留 `Unknown`。

### 主体侧菜单（`subject.py`）

- `build_subject_input` 签名只收 `SubjectView`、`KnownMethod`、`SubjectiveRule`，不接收 `Runtime`、`Branch` 或研究报告。参数来源分 `literal`（公开字面量）、`self`、`known_referents`（只从 `SubjectView` 已知指称解析）。
- `known_referents` 的 `values` 视为**待过滤的后台候选池**：`rule_fingerprint` 只对**过滤后可见的参数取值集合**与公开规则/方法元数据计算，不随未通过过滤的后台候选名变化。`literal` 参数属于公开输入，变化会体现在可见菜单与指纹中。
- `compare_subject_inputs` 的比较契约：
  - `menu_set_equal` 按 `action.key()` 多重集合比较；`menu_order_equal` 按 `action.key()` 序列比较；`subjective_equal` 按 `{action.key(): (subjective_status, detail, source)}` 映射比较。纯换序只报 `menu_order` 且 `subjective_equal=True`；只改一个动作的主观判断只报 `subjective` 且 `menu_set_equal=True`。
  - `identical` 等于 `input_equal`（即完整 `to_json()` 完全一致，含 `experience`、菜单顺序与各字段、`rule_fingerprint`）。只要可见序列化输入有任何差异（例如仅 `rule_fingerprint` 不同），`identical` 就是 `False`。

## 条件记录、深冻结与比较器语义

- **条件证据矩阵与共同摘要**：`OpportunityRecord.condition_assignments` 按条件赋值规范 JSON 排序保存每项 `assignment`（固定变量键为 `AttributeAddress.key()` 字符串）、该记录的 `verdict` 及对应全部 `ConditionItem`（状态、`detail`、`origin_refs`、`support`、`negation`），候选顺序改变不影响结果。`conditions` 共同摘要要求条件名**在每一条记录中都恰好出现一次**且状态与证据签名完全一致（只在部分世界分支出现的条件不进共同摘要，但仍完整保留在 `condition_assignments`），世界间分歧不会汇成单个 `Both`。
- **整体前提 `premise_verdict` 与局部观察 `observed_premise_verdict` 分开**：只有 `completion == "complete"` 且非 `budget-exhausted` 时才给 `premise_verdict` 具体结论（含 Both 冲突时的 `conflict`）；预算耗尽或全局未验证等未完整求值情况下整体 `premise_verdict=None`（`objective` 视角 `status` 随之映射为 `Unknown`，不会随候选顺序在 `True`/`False` 间翻转）。已计算世界的局部观察保留在 `observed_premise_verdict`（局部结果一致时的判定）、`verdicts`（出现的判定集合）和 `condition_assignments` 每项的 `verdict` 中。
- **深层不可变与独立导出**：`costs`、`responder_options`、`possible_feedback`、`consequences`、`condition_assignments`、见证与指标字段都经 `_freeze_json` 递归冻结为 `MappingProxyType`/`tuple`（外部改原输入嵌套字典不会改到记录内部）。`to_dict()` 经 `thaw_json` 每次生成全新的独立嵌套字典/列表副本。
- **默认核对字段**：`DEFAULT_LAYER_FIELDS` 的 `decision` 层默认包含 `actor`、`controller`、`time`、`subject` 等字段；`time` 不只用于反例排序。实验 A/B 的显式比较字段也纳入了 `time`、`subject` 以及对应的账本/投递字段。
- **确定缺失 vs 尚未展开**：`compare_records` 可接收 `expansions`（`PrefixExpansion` 序列）与 `unexpanded_match(entry, rec)`。展开结果自带的 `unexpanded_entries`（未展开前沿路径）覆盖到的缺失键进入 `unverified_keys`，**不构造 `missing_record` 反例**、不进入 `missing_keys`；只有未被未展开区域覆盖的确定缺失才进入 `missing_keys` 并报 `missing_record`。
- **已证差异不被未证掩盖**：只要存在确定反例，`status` 就是 `different`（保留反例与分层计数）；若同时存在未验证范围，`earliest_is_proven=False` 且 `reason` 注明仅为已见差异、不保证全局最早。没有确定反例但有未验证范围时才是 `unproven`（附 `reason` 与 `unverified_count`）；两者都无才为 `consistent`。
- **零预算前缀展开**：`expand_prefix_tree` 用迭代器与惰性缓冲按需取根节点；零前缀预算下不调用 `next_states`、不调用 `record_for`、不预先物化全部根列表，只保留已知未展开前沿条目供未证范围核对。
- **局部覆盖与整组任务覆盖分开**：`run_a_candidate` 返回的 `summary` 中，`local_coverage_ok` 表示已求值子查询的条件记录无重、无孤儿、非法赋值 0 命中且标记 `complete` 的子查询完整覆盖；`task_coverage_complete` 表示全部 160 个终局 `reached_goal` 都已确定且前缀全部展开。`coverage_ok` 为两者同时成立。小组合预算下未探索世界 `reached_goal` 保留 `None`（不抛断言错误、不把未算当成 False），已求值部分正常保留。
- **条件记录覆盖核对 `verify_condition_coverage`**：逐赋值核对恰命中 1 条、非法赋值命中 0 条、无孤儿记录；mismatch 每项含 `assignment`（完整赋值）、`path`、`hits` 与 `expected_hits`。

## 实验与成本口径（首轮审计 R5–R7 修订后）

### 实验 A（双村粮车）

- 16 个外生世界；每世界 5 个决策前缀、10 个终局。参照共 80 决策 + 160 终局 = 240 条。比较字段包含 `time`、`decision_time`、`subject`。
- **终局时刻语义**：`send:` 终局的 `decision_time` 为发车时刻（T2 或 T3），`time` 为抵达观察截面（`decision_time + 1`）；`none`（不发）在 T3 结束，故 `decision_time = time = 3`。决策时点可见信息按 `decision_time` 截面计算，T4 迟信只进档案查询，不进 T3 决策可见经历。
- **两段资源账 `transit_ledger`**：每个终局同时记录 `departed`（发车后即刻）与 `arrived`（抵达后）两个截面，128 个发车终局在 `departed` 均为中央 0、在途 10、村庄库存未变，在 `arrived` 均为在途 0、目的村库存 +10；`tick_totals` 分别为两个截面各自的「中央+在途+村庄库存」之和（均为 `[40, 40]`，不是把终局总量重复两次）。只破坏途中在途数而保持终局正确的变异会被 `transit_ledger` 与 `tick_totals` 在 128 条上全部检出。除账本变异外，O43 还用真实 PR03 规则与 `Branch.execute_event` 验证首次运输提交后二次运输机会查询 `rejected` 且正式执行被拒。
- **固定策略对照**：默认青河或默认白石下，正常 / 删回信 / 早回信 / 村名写反达标次数均为 `9 / 8 / 10 / 7`（分母均 16，两默认共 128 次）；早回信各有 8 例信息违规，`info_legal=False`。
- **按需档案**：`_archive_by_t4` 内部计数器实测——非按需模式 240 次；开启 `archive_on_demand=True` 后首次显式调用 `get_archive` 前为 **0 次**，查完 160 个终局档案后恰为 160 次且值与基线一致，T1–T3 决策字段与资源结果不变。

### 实验 B（港口行会）

- 参照与候选均为 8 决策 + 10 终局 = 18 条。审批节点由登记官 `clerk` 控制，登记官视图同时包含 `receipt_valid:guild=yes` 和 `registration:guild=unregistered`（以及初始 `seal_compensation:guild=yes`）。
- **消息因果**：候选先推进世界时钟到 T3 完成赔付结算（`payout`），再以 `sent_time=3`、`deliver_at=4` 发送「赔付」消息，T4 投递后甲 `SubjectView` 收到 `sent_time=3, received_time=4` 且 `text` 等于结算结果的 `赔付{payout}`。
- 终局记录带 `delivery`（甲真实回执的送达主体、文本、发送/收到时刻）、`yi_messages` 与 `yi_beliefs`（乙完整信念内容字典，不只是条数）。O44 分别只改 `sent_time`、收件人（改成 `yi`）、消息文本做独立变异，并先断言变异到达再核对 `delivery` / `yi_messages` 指定字段；同条数改乙信念值的反例也被 `yi_beliefs` 检出。

### 实验 C（接线表）

抄本策略只看 `SubjectView` 在 4 世界 `4/4` 成功且通过 `check_uniform_policy_consistency`；无抄本穷举 4 种只看信号的统一映射最大成功 `2/4`，事后 oracle 被判 `uniform=False` 并给出成对反例；两组地名换名结果保持对应。

### R6 同任务成本表（目标查询成本）

同一 `AReachRule`、4 个二值变量（缺粮村、有无副本、是否获准、回信到达时刻，共 16 个完整赋值）与 3 个目标（青河、白石、不发）。每目标都在全新上下文运行 PR06 `full_expansion_baseline` 与 `evaluate_event`；提前组另真实逐赋值调用 PR03 求值以取得结果对象、去重结果与读取数，延迟组用 `ctx.matches` 将 16 个赋值逐一匹配回条件记录，并与「目的地非空且等于缺粮村」独立判据核对。编码为 `json.dumps(..., ensure_ascii=False, sort_keys=True).encode("utf-8")`。

每目标明细（三个目标数值相同，除序列化字节略异）：

| 指标 | 完整展开（含 `full_expansion_baseline`） | 提前展开后按内容去重 | 延迟展开（`evaluate_event`） |
|---|---:|---:|---:|
| 每目标事件求值次数 | 16（与 `baseline.evaluation_calls` 一致） | 16 | 2 |
| 三目标合计事件求值次数 | 48 | 48 | 6 |
| 三目标合计组合枚举数 | 48 | 48 | 6 |
| 三目标合计变量读取次数 | 48 | 48 | 6 |
| 判断符合独立判据（三目标合计） | 48/48 | 48/48 | 48/48 |
| 三目标合计存储对象数 | 48 | 6（每目标去重后 2 个之和） | 6（条件记录数之和） |
| 三目标合计存储对象序列化字节 | 59,872 | 5,942 | 7,259 |
| 三目标合计重建索引字节 | 0（直接按世界存） | 12,768 | 12,720 |

各目标存储对象序列化字节分别为：完整展开 `19,944 / 19,944 / 19,984`，按内容去重 `1,979 / 1,979 / 1,984`，延迟展开 `2,418 / 2,418 / 2,423`；去重索引字节每目标 `4,256`，延迟重建索引字节每目标 `4,240`。

读表纪律：事件求值、组合枚举与变量读取在同任务下延迟展开确实从 48 降到 6；但延迟条件记录携带上下文与证据元数据，单条字节多于纯结果内容，因此去重后的纯结果字节（5,942）小于延迟条件记录字节（7,259），重建索引字节（12,768 对 12,720）也接近——**不能笼统宣称延迟展开在所有存储指标上都更省**。

### 完整场景成本与 R7 真机会保持对照（与目标查询成本拆表）

「目标查询成本」只证明三个目标查询在 4 变量下的延迟求值性质，不能外推成未走决策路径的机会保持。为此测试侧新增 `run_a_lazy_decision_prefixes()`，**只构造条件前缀而不逐一建立 16 个完整世界**：

- 覆盖 T1 申请/等待、T2 反馈窗口（申请后早信/迟信、等待后）及 T3 暂缓后的反馈窗口共 **5 个声明决策前缀**、7 组条件分支上下文，由 PR06 生成 **21 条条件决策记录**（21 次真实 `event_evaluations`、21 次 `combination_enumerations`、66 次 `variable_reads`）。条件记录本身可 `json.dumps` 序列化（实测约 29,550 UTF-8 字节），不依赖后台 `meta`；世界匹配验证通过各分支 `ctx.matches` 完成。
- **读集证据来自真实验证**：T1 根节点与两条 `wait` 路径的条件记录 `read_axes == []` 且 `expanded_addresses == []`（不读取副本、审批或其他隐藏属性）；申请但迟信（`reply_arrival=4`）分支只读 `reply_arrival`，`condition_values` 仅含该一项，不读也不计算信件文本；申请且 T2 早信（`reply_arrival=2`）分支真实读取 `has_copy`、`approved`、`short_village`、`reply_arrival` 四个轴。
- **三项证据分开验证（O45 与候选模块 `project_reachable_a_lazy_decisions`）**：
  1. **条件赋值覆盖**：用各条件记录所属分支上下文的 `ctx.matches` 配合 `verify_condition_coverage` 分别核对 16 个完整赋值恰命中 1 条、非法赋值（越域村名、`has_copy` 非布尔、到达时刻 3）命中 0 条。报告分 `all_records_assignment_cov`（集合中全部条件记录各自桶内的覆盖）与 `reachable_assignment_cov`（仅图可达子集的覆盖）。
  2. **图可达性**：从根前缀（`prefix == []`）的记录出发沿 `successors` 做广度优先遍历得到可达 `cond_id` 集合，只对可达子集做「世界×前缀」投影并核对无重复命中。实测：
     - 正常模型：21 条条件记录中 **21** 条从根可达、0 条孤儿，`all_records_assignment_cov=True`、`reachable_assignment_cov=True`，可达图投影 **80** 对世界×前缀，与独立参照逐字段比较 `consistent`（`matched_count=80`、`missing_keys` 为空）。
     - 删除查档模型（`erase_apply_option=True`，映射为 `AConfig(delete_t1_apply=True)` 统一菜单源）：条件记录总数仍为 **21** 条，但从根沿 `successors` 只能到达 **3** 条（`[]`、`["wait"]`、`["wait","defer"]` 各 1 条），**18** 条成为不可达孤儿。此时 `all_records_assignment_cov=True`（21 条记录自身的赋值桶覆盖仍在），但 `reachable_assignment_cov=False`（可达子集已无法覆盖 apply 前缀的世界赋值），图可达投影只有 **48** 对世界×前缀而不再是 80。把该可达投影与完整参照 80 条直接比较：结果 `different`、`matched_count=48`、`missing_keys` 恰 **32** 个（全部是 `apply` 起始的查档路径组合）、`missing_record` 反例 32 条，同时根节点 `tryable_actions` 在 T1 的差异也被报出。
  3. **终局结果保持（真实注入故障的场景生成器）**：分别调用正常配置 `run_a_candidate(cfg=AConfig())` 与故障注入配置 `run_a_candidate(cfg=AConfig(delete_t1_apply=True))`，而不是两次调用同一个未注入故障的生成器。实测：正常场景 **160** 条终局，变异场景 **80** 条终局且全部以 `wait` 开头、无任何 `apply` 路径（故障确实到达场景终局树）。再把变异场景的 80 条可达终局与正常场景中同为 `wait` 前缀的 80 条终局比较 `resources`、`reached_goal`、`transit_ledger`、`tick_totals`、`time`、`decision_time`：结果 `consistent`、`matched_count=80`——可达路径上的终局物理结果完全保持，被删除的 80 条 `apply` 终局路径在变异场景中确定不存在。另断言条件图可达节点的每个 `tryable_actions` 菜单边都在对应世界的变异场景实际路径集合中。
- **未覆盖的保证范围如实列明**：条件决策前缀模块只保证上述 5 个决策前缀上的条件赋值覆盖与图可达机会字段；变异世界的终局结果保持通过真实场景适配器在 `wait` 可达路径上的生成与对照验证，未把粮车库存转移改造成通用 PR06 延迟状态转移。终局目标判定的同任务延迟性质由 R6 目标查询成本单独证明。

### 跨 PR03–06 真实接口集成（实验 D）

- 未定保管人 `li`/`zhang` 下 `quantifier="partial_feasible"`，无关 `appearance` 变量保持未展开（不在 `expanded_addresses`）。
- 真实 `HistoryManager` 分叉后一侧 `branch.execute_event` 提交交接 `Committed`，该分支旧机会记录失效、重查 `rejected`，原支与兄弟分支保管人不变，查询不写管理审计；`ctx.matches` 拒绝跨上下文记录。
- 只投递消息且时钟不变时，接收人旧主观结果失效、他人信念与输入不变、客观记录仍当前；同时现在严格核对 `SubjectView` 主体与动作主体一致。时钟、规则版本、依赖图、剧目、关心范围、来源或阶段变化均使旧结果不可作当前结论复用。

## 现在明确做不到的事（边界）

- 不做一般行动机会搜索或无限规划（PR09）；不做动机、利益、归因与目标生成（PR08）；不接 LLM，不做通用反事实自动求解或责任裁决。
- 非 PR03 规则的有限场景转移（粮车库存账、行会审批/赔付结果、接线信号等）由显式场景适配器提供，标为 `scenario-adapter`；PR06 观察核验只说明「可能看见」，实际送达与主体输入必须走 PR04。
- 判断依赖显式声明的 `RuleDependency.complete` 与注册变量范围：声明不完整或未声明时保守返回 `unsupported`；声明漏了真实读取的后台变量则超出本模块保证范围。跨阶段动作一律范围外处理。
- 机会上下文与条件前缀分支上下文为进程内对象，不跨进程恢复；跨进程或换分支后须新建上下文重新查询。
- 条件决策前缀模块只覆盖实验 A 声明的 5 个决策前缀，不是通用行动规划器或完整未来状态模拟器。

## 维护地图

测试证据均在 `simulation/tests/run_opportunity_tests.py`（48 项检查：`O01`–`O14`、`O20`–`O25`、`O28`、`O29`、`O31`–`O52` 与 `实验 A`–`实验 D`，唯一编号、字面 `CHECKS` 表，支持 `case opportunity <编号>` 精确匹配）：

| 要改什么 | 主要代码 | 测试证据 |
|---|---|---|
| 行动标识、参数绑定映射与窗口 | `model.py` | O20、O21、O35、O47、O05 |
| 范围声明、horizon 单位 | `scope.py` | O20、O25、O35 |
| 三栏记录、条件矩阵、共同摘要与深冻结 | `records.py`、`engine.py` | O22、O23、O39 |
| 查询绑定/范围校验、规则实现权威与上下文/注册表入口、预算与前提分栏、rebind、fork 与视图复用 | `engine.py` | O24、O25、O35、O37、O38、O41、O46–O52、O11 |
| 四视角、考虑时点/Both、社会规则占位与参数 | `perspectives.py` | O28、O36、O40、O08、O10 |
| 主体侧菜单、可见参数指纹与集合/顺序/主观比较 | `subject.py` | O03、O04、O29、O40 |
| 有限前缀比较、确定缺失 vs 未展开、共享前缀预算 | `compare.py` | O01、O02、O06、O07、O14、O32、O42 |
| 实验 A/B/C 独立参照（禁导 PR07） | 测试侧 `simulation/tests/opportunity_reference.py` | 实验 A–C、O01–O14、O43、O44 |
| 场景适配器与 R7 条件决策前缀模块 | 测试侧 `simulation/tests/opportunity_candidate.py` | 实验 A–D、O41、O43、O44、O45 |

首轮与复审新增用例分工（O46/O47/O48 为复审 P1/P2/P3）：O35（绑定/范围/horizon/未知窗口）、O36（同动作四视角与错配负例、社会主体隔离）、O37（四类依赖与 rebind/origin）、O38（规则注册表与视图指纹复用入口）、O39（条件矩阵与深冻结）、O40（考虑时点/Both/版本与菜单比较契约）、O41（共享组合与作用域预算、局部/全局覆盖分离）、O42（确定缺失 vs 未展开、已证差异与默认时间/主体核对）、O43（途中两段账变异、按需档案 0 预取、真实二次运输拒绝）、O44（行会消息因果三类独立变异与乙完整信念）、O45（条件赋值覆盖、图可达性与真实故障终局保持三项分离验证）；O46（规则实现注册权威、冲突实现拒绝、同类新实例放行与 `rule_impl` 绑定）、O47（参与者/客体反向完整性、`identity_params` 与两类非身份声明）、O48（部分出现条件不进共同摘要、预算不足整体前提 `None` 而局部判断保留）；复审追加 O49（引擎拒绝普通 `AnalysisContext`、普通旧上下文先跑宽松规则不影响 PR07、`_ctx` 替换防护）、O50（显式 `registry` 与 `event_rules` 实现冲突构造即拒、求值前零预算拦截、旧记录 `require_current` 拒绝）；后续补 O51（`ctx.fork` 保留 `OpportunityContext` 子类与 `_pr07_rule_impls`，子上下文可直接交给 `OpportunityEngine` 使用且规则表与父隔离，普通 `AnalysisContext.fork` 仍返回基类）、O52（PR07 单一登记严格性正对照：同身份异实现仍抛 `RuleConflictError`、同实现新实例复用唯一引擎缓存）。

文档入口：本 README 为模块功能底账与维护入口；完整测试纪律与 CI 分级见仓库根 `CONTRIBUTING.md` 第 4 节。
