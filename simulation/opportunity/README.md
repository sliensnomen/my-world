# simulation/opportunity/ · 行动机会与有限视野验证（PR07）

**产品状态**：现行主线，部分交付（PR07 V1 只读机会查询与有限前缀比较；不含 PR08 目标/归因、PR09 复合规划或 LLM）。
**一句话说明**：在一个已声明的有限世界里，少展开一些无关未知细节，同时把某人能尝试什么、谁能拒绝他、窗口何时关闭、他当时能知道什么查清楚，并能用独立参照表核对提前展开与按需展开是否保留了同样的机会。

## 它能解决什么问题

官员 T1 没查档、T3 把粮车送走了。只回放已经发生的历史会得出“查档功能删了也没关系”；要发现删错了什么，必须回到 T1 检查那条没走过的路。反过来，T4 才到的回信提前给官员看，即使让运输结果更好，世界也已经失真。

## 最小例子与入口

```bash
python3 examples/opportunity_demo.py
python3 simulation/tests/run_opportunity_tests.py
python3 tools/check.py case opportunity O01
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

- **稳定行动标识 `ActionRef`**：由主体 `actor`、动作类型 `action_type`、参数元组 `params`（含回应者等参数）、阶段 `stage` 与窗口 `window` 共同决定身份，同名不同对象、不同回应者或不同阶段不串号。
- **机会窗口 `Window`**：记录起止、端点是否包含、持续时长 `duration` 与期限类型 `deadline_basis`（`departure` 发车期限看启动时刻，`arrival` 到达期限看启动+持续时长后的到达时刻）。
- **单步机会查询 `OpportunityEngine.query_action`**：事件步骤直接调用 PR06 `AnalysisContext.evaluate_event`，内部经 `EvidenceMerger` 合并 PR01/PR03 硬证据与候选，并由 PR03 `ExecutionEngine.validate` 统一判定（含时间、因果父、规则版本和 `Both > False > Unknown > True`）。未声明动作类型或跨阶段动作返回范围外（`in_scope=False`、`completion="unsupported"`），不消耗预算。
- **条件证据保留**：`OpportunityContext` 只继承 PR06 `AnalysisContext`，在**同一次** PR03 `validate` 结果 `vr` 上把 `ConditionResult.to_dict()` 写入 `outcome["condition_details"]`；不多跑一次验证，所以 `event_evaluations` 与 PR06 原生计数一致。
- **四视角分离 `perspectives.py`**：
  - `objective`（客观）：只取 `OpportunityRecord` 的 PR03 验证与覆盖结论。
  - `subjective`（主观）：只读当事人 `SubjectView` 与 `SubjectiveRule`（显式条件→结论四值规则）；条件不足或规则缺失时返回 `Status.UNKNOWN`/`unresolved`，且已知动作仍留在主体菜单里。
  - `considered`（实际考虑）：只读调用方提供的受版本约束 `ConsiderationRecord`；有正向记录报 `recorded`（`True`），只有 `negated=True` 的明确否认记录才报 `explicitly_denied`（`False`），无记录报 `unrecorded`（`Unknown`）。
  - `social`（社会认知）：只读指定观察者自己的 `SubjectView` 和显式规则（`social_perspective(observer_view, ...)`），绝不回退当事人或全知视图。
  - `perspective_integrity_error` 校验来源自洽，`perspective_is_current` 核对绑定视图指纹与本地版本。
- **主体侧菜单 `build_subject_input`**：函数签名只收 `SubjectView`、`KnownMethod` 和 `SubjectiveRule`，不能传入 `Runtime`、`Branch` 或研究报告。参数来源分三类：`literal`（公开字面量）、`self`、`known_referents`（只从 `SubjectView` 已知指称与可见信念主语中取，不读后台实体表）。菜单顺序按公开字段确定性排序；输出不含后台失败原因、预算标签或隐藏条件。

## 怎样理解结果

### 三栏结论分开

| 栏 | 取值 | 含义 |
|---|---|---|
| `premise_verdict` / `verdicts` | `valid` / `rejected` / `unresolved` / `conflict`（或 `None`） | PR03 当前条件下事件前提判定；多世界分歧时 `premise_verdict=None`，`verdicts` 给出出现的判定集合；每条前提的完整证据在 `ConditionItem` / `condition_details` |
| `quantifier`（量化结论） | `all_feasible`（全部可行）、`partial_feasible`（部分可行）、`all_infeasible`（全部不可行）、`undetermined`（尚未判定） | 只有在相容世界非空、全局相容、覆盖完整且相关结论确定时才给前三种确定结论；窗口关闭纳入可行性但不篡改 PR03 `premise_verdict`；预算不足即使找到成功见证也只把见证放进 `feasible_witnesses` 而 `quantifier` 保持 `undetermined` |
| `completion`（计算完成度） | `complete`、`budget-exhausted`、`unsupported`、`global-unsatisfiable`、`global-unverified` | 映射并保留 PR06 原始 `value_state`、`global_consistency`、`coverage_complete` 与完整 `metrics`；空域/全局无解不会产出真空“全部可行”，Both 保留 `conflict` 不拆成两条真值分支 |

### 比较报告与成本

- 两个量词分开：本模块通用内核承诺**机会查询与有限前缀比较**，不宣称“存在一套只看本人经历的统一策略在所有世界成功”；后者只在实验 C 这类显式有限集合中用 `check_uniform_policy_consistency` 单独核对，杜绝把各世界事后最优答案拼成全知策略。
- `compare_records` 双向核对缺失（`missing_keys`）与多余（`extra_keys`）以及字段差异，状态为 `consistent`（声明范围内已核对一致）/ `different`（已发现差异）/ `unproven`（一侧未算完，附 `reason`）。差异按 `layer` 分列：`decision`（行动者、控制者、可见经历、可尝试动作、窗口）、`consequence`（反馈、资源、成本、职责变化、后继）、`order`（顺序）、`archive`（事后档案；档案一旦进入后续决策的可见经历就会体现在 `decision` 层）。`first_counterexample` 给出受影响主体、时点、前缀、具体字段、两侧值、适用条件与规则版本，只交研究者。
- `verify_condition_coverage` 用调用方给的 `ctx.matches` 核对：每个相容世界恰好命中 1 条记录、非法世界命中 0 条、无孤儿记录；mismatch 项必带 `assignment`（完整赋值）、`path`、`hits` 与 `expected_hits`——总记录数不变的错配也能查出。
- `BudgetLedger` 与 `expand_prefix_tree` 分别管 PR06 组合预算与前缀扩展预算；预算扣减按真实 `combination_enumerations` 累加，`global_constraint_checks` 单列。零组合预算下不调用 PR06 验证、不枚举候选，但允许返回窗口、控制权、成本等已有元数据；零前缀预算下不调用 `next_states`。

## 现在明确做不到的事（边界）

- 不做一般行动机会搜索或无限规划（PR09）；不做动机、利益、归因与目标生成（PR08）；不接 LLM，不做通用反事实自动求解或责任裁决。
- 非 PR03 规则的有限场景转移由显式场景适配器提供，在本模块记录/报告中标为 `scenario-adapter` 边界；PR06 观察核验只说明“可能看见”，实际消息送达与角色视图更新必须走 PR04。
- 判断结果依赖声明的 `RuleDependency.complete` 与注册变量范围；声明外的后台变量不被读取。机会查询本身不写正式世界，但如果调用方随后拿提案去 `Branch.execute_event`，正式提交仍由 PR03 执行器重新验证。
- `OpportunityEngine` 绑定构建时的 `AnalysisScope` 与上下文；跨进程或换分支后应新建上下文，旧记录复用前必须经 `is_current` / `require_current` 检查。

## 维护地图

| 要改什么 | 主要代码 | 测试证据（`simulation/tests/run_opportunity_tests.py`） |
|---|---|---|
| 行动标识与窗口 | `model.py` | O20、O21、O05 |
| 范围声明 | `scope.py` | O20、O25、D 集成 |
| 三栏记录、条件证据与查询预算 | `engine.py`、`records.py` | O22、O23、O24、O13 |
| 四视角与来源完整性 | `perspectives.py` | O08、O10、O28 |
| 主体侧菜单与顺序/集合比较 | `subject.py` | O03、O04、O29 |
| 有限前缀比较、反例与覆盖核对 | `compare.py` | O01、O02、O06、O07、O14、O32 |
| 实验 A–D 独立参照与候选管线 | 测试侧 `simulation/tests/opportunity_reference.py`（纯规则独立表，禁导 PR07）与 `opportunity_candidate.py`（PR03/04/05/06 + PR07） | `实验 A`、`实验 B`、`实验 C`、`实验 D`、O01–O14、O31 |

文档入口：本 README 为模块功能底账与维护入口；完整使用/测试纪律见仓库根 `CONTRIBUTING.md` 第 4 节；运行 `python3 examples/opportunity_demo.py` 可直接查看一份最小只读查询输出。
