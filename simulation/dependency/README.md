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

`result.records` 是条件记录；每条 `ConditionRecord` 含部分固定赋值 `fixed`、结构化结果 `outcome`、规则版本和历史引用。候选世界是否成立按 `fixed` 去匹配，不能只看单条 outcome。`ctx.is_current(result)` 在规则、约束、假设或历史引用变化后返回 `False`。

## 正式支持的范围

- **地址与值域**：布尔、有限枚举、有限实体引用、单值、开放未知和空值域；跨阶段 `stage` 隔离。
- **约束**：`Equals`、`NotEquals`、`CandidateRestriction`、`AllowedCombinations` 和 `MutuallyExclusive`（布尔互斥，任意两个至多一个为真）。
- **依赖**：显式约束闭包、依赖图间接依赖闭包、PR03 `read_axes`/`write_axes`、PR04 观察者的位置与规则版本依赖。
- **保守规则**：`RuleDependency.complete` 默认是 `False`。调用方必须确认读取范围完整（包括存在性、实体类型和规则隐含条件）后才显式传 `complete=True`。默认直接返回 `Unsupported`，不宣称其他变量可安全忽略。PR03 `EffectiveWorld.reads` 只代表一次实际读取，不作为路径无关证明。
- **联合展开**：有限域笛卡尔积过滤约束，输出相容条件组合；开放域在需要联合展开时返回 `Unsupported`。
- **预算与过期**：`budget` 限制枚举组合数；预算不足返回 `Budget exhausted` 和未探索组合数。结果绑定 `context_version`。
- **分支隔离**：`context.fork(history_ref)` 复制独立假设、约束、图、审计和计数；硬证据和 `Both` 不能被 `assume` 覆盖。
- **审计**：`audit_records()` 记录触发来源、展开地址、历史、规则 ID/版本、值域完整性和原因。

## 与 PR01–PR05 的关系

- PR01：硬证据、明确否定和 `Both` 不能被候选覆盖；`EffectiveWorld` 只作基础值读取。
- PR02/PR03：上下文调用原 `EventRule.check_inputs`、`preconditions` 和 `effects`，通过内部只读 world 接口提供候选赋值；不调用执行器提交正式事件，也不使用 `test-support` 或伪造 `executor` 来源。
- PR04：只复用 `VisibilityRule` 的接收者、位置条件和版本声明计算“能否观察”。不调用 `CognitionEngine` 写观察或信念，人物不会知道系统做过假设。
- PR05：上下文可以绑定分支的 `branch.runtime`（只读引用），也可为多个候选分支各建独立 `AnalysisContext`。PR05 快照格式不变；分析上下文不跨进程恢复，跨进程后必须新建上下文重新计算，不能复用旧条件记录。

## 实验与确定性计数

```bash
python3 simulation/tests/run_dependency_tests.py
```

测试共 30 项，覆盖 D01–D25、六个补充边界和实验 A–E。独立穷举参照在测试文件里自行实现 world 接口，不调用 `AnalysisContext` 或其内部求值函数。

| 实验 | 实际结果 | 关键确定性计数 |
|---|---|---|
| A 铜灯交接 | 16 个完整世界各恰好被一个条件记录覆盖，逐世界结果一致；赵六与无关物品位置未展开 | 原变量 4、展开变量 2、完整世界 16、条件记录 4、求值调用 4、未解析变量 2；无关变量读取不触发提前展开（相关条件所需的共享变量读取照常计数） |
| B 观察依赖 | 交接合法性查询仍只展开 2 个变量；“赵六能否观察”展开 3 个变量（加入赵六位置）；无关物品位置仍 Deferred | 合法性展开 2；观察展开 3；两者都与独立 16 世界参照逐结果一致 |
| C 两村缺粮 | 合法组合只有 `{青河缺, 白石足}` 与 `{青河足, 白石缺}`；假设一值收缩另一值；冲突为 `Unsatisfiable`；预算 1 为 `Budget exhausted` | 合法组合 2、非法组合 2、冲突排除与预算路径分开 |
| D 历史隔离 | 父上下文仍 Deferred，A/B 各自假设互不污染 | 历史引用独立；不调用人物认知更新 |
| E 提前与延迟 | 条件记录与独立 16 世界参照在合法性、前置条件状态、排除原因、观察和状态后果上逐项一致，且每个完整世界被覆盖恰好一次 | 覆盖完整性 `coverage_complete=True`，未探索组合数 0 |

每条 `QueryResult.metrics` 等价字段直接作为只读属性提供：`original_variables`、`expanded_variables`、`complete_worlds`、`condition_records`、`evaluation_calls`、`variable_reads`、`unresolved`、`excluded_count`、`unresolved_combinations` 和 `dedup_baseline`（完整展开内容去重后的结果种数）。

条件记录数少只说明把多个完整世界共享为条件，不说明内存或耗时同比下降。本阶段不跑大规模性能矩阵。

## 现在明确做不到的事

- 不计算完整行动机会，不做人物自主目标生成或 LLM 自动补全。
- 不做无限值域、通用约束求解器、ATMS 或自动历史因果修订。
- 规则依赖声明不完整时不能给出“可安全忽略某变量”的结论。
- 条件记录属于分析上下文，不是正式世界状态，也不是 PR05 完整历史快照的一部分。
- 分析上下文不可跨进程恢复；`QueryResult` 不承诺跨进程或跨上下文版本复用。
- 不证明一般行动机会保持、任意未来行为等价或完整反事实正确性。

## 维护地图

| 要改什么 | 代码 | 测试证据 |
|---|---|---|
| 地址与变量身份 | `identity.py` | D01–D02 |
| 值域与开放域 | `domains.py` | D03–D04、D13 |
| 联合约束 | `constraints.py` | D05–D07、实验 C |
| 依赖图与规则依赖 | `dependencies.py` | D08–D10、D16–D17、D21–D22 |
| 延迟展开、条件记录与计数 | `context.py`、`resolution.py` | D11–D15、D18–D25、实验 A–E |
| 展开审计 | `audit.py` | D24 |
