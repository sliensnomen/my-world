# simulation/motivation/ · 主体动力、归因与目标承诺（PR08）

**产品状态**：现行主线，部分交付（PR08 V1 有限规则版：确定性模板触发、主观归因、目标竞争与承诺、版本化目标账本与配套检查点、标注为场景适配器的组织授权流程；不含 PR09 复合规划、真实 LLM 调用或通用制度引擎）。
**一句话说明**：让人物只凭自己看得见的消息、观察和既有责任去形成目标、解释成败、在冲突和期限内做取舍并修订承诺；人物自以为达成了什么与世界上实际发生了什么分开记录，事后可以逐条回放回答「他为什么此时追求这个目标，后来又为什么改主意」。

## 它能解决什么问题

以值守员场景为例：T1 下值前收到家信得知家里明日可能断粮，预支申请必须在 T1 下值前递交且由上级审批，名册交接在 T2。相邻货箱夜里悄悄被邻居补满（无人告知）和没有补满这两个世界里，值守员应当做出**完全一样**的主观决定；而他收到一张有误的送粮收据时，会真诚地自认口粮目标已达成并关闭追求，尽管客观包裹仍在办公室——等后来收到更正消息，又应当在截止前重开同一个目标，而不是把原目标悄悄删掉或改成「从来没错过」。PR08 就是把这套「主观决定链」和「客观事实核验」同时落地并可核查。

## 使用入口和一个最小例子

```bash
# 运行中文时序表演示（stdout 输出 JSON，含「中文时序表」「markdown时序表」「主体侧输出」「隐藏对照摘要」）
python3 examples/motivation_demo.py

# 运行模块独立测试（G01 起连续编号；支持 MOTIVATION_FILTER 与 MOTIVATION_CASE_ID）
python3 simulation/tests/run_motivation_tests.py

# 通过分级测试工具跑单用例与直接依赖模块组（动力 + 机会 + 认知 + 历史）
python3 tools/check.py case motivation G01
python3 tools/check.py module motivation
```

最小代码用法（预览只读、不提交事件、不改世界时钟；应用才产生新账本版本）：

```python
from simulation.motivation import (
    MotivationStrategy, build_motivation_input, initial_ledger, preview_decision, apply_decision,
)
# view：PR04 的 SubjectView；menu：用同一 view 与 known_methods 调 PR07 build_subject_input 得到的菜单
led0 = initial_ledger(view.subject_id, str(branch.history_id))
inp = build_motivation_input(view, menu, profile, led0, known_methods=known_methods)
prev = preview_decision(inp, strategy=MotivationStrategy(), templates=templates, methods=method_infos, time_capacity=1)
assert prev.triggered  # 预览不产生任何副作用
out = apply_decision(branch, inp, prev, led0, profile=profile, strategy=MotivationStrategy(),
                     templates=templates, methods=method_infos)
new_ledger = out.ledger   # 新 GoalLedger，ledger_version + 1；branch 上的正式世界/认知记录不变
```

输入参数缩写示例（模板、档案、已知办法）的完整可运行构造见 `examples/motivation_demo.py` 与测试 `simulation/tests/run_motivation_tests.py` 中的 `FOOD_TEMPLATE`、`ROSTER_TEMPLATE`、`make_profile()`。

## 正式支持的范围

### 四个清楚的操作边界

1. **构造主体输入 `build_motivation_input`**：接收本人 `SubjectView`（PR04 人物视图）、由同一视图构造的 PR07 菜单 `SubjectDecisionInput`、本人 `SubjectProfile`（主体档案：角色、关系、长期责任、底线、风险偏好、公开声明的优先顺序等）和既有 `GoalLedger`（目标账本）。
   - 只接受 `SubjectView`，拒绝传入后台运行时（`Runtime`）、分支（`Branch`）或客观世界对象；档案、账本、菜单与视图四者的 `subject_id` 必须一致。
   - 重新调用 PR07 `build_subject_input` 重建菜单并做逐字节 JSON 比对：拼接旧菜单、他人菜单或塞入不可见指称的伪造菜单直接抛 `SubjectInputError`（输入错误异常）。
   - 对外主体载荷 `to_dict()` 不含 `ledger_digest`（账本内容摘要里绑定了分支 `history_ref`，会泄漏后台分支可区分信号），同时递归禁带 `branch_id`、`history_ref`、`parent_history_id`、`origin_id` 及 PR04 禁带后台键；保留对人物有意义的本地消息顺序、可见消息原文、`perceived_time` 与自身 `ledger_version`。后台提交绑定凭据单独放在 `binding_dict()` 与 `input_digest()` 中（只用于预览/应用绑定），`run_proposer` 只把干净的 `to_dict()` 传给提议器回调（G75 实测不同分支名但同经历/档案/目标的回调原始字典完全相等，不再靠测试辅助函数事后删字段通过）。
   - `from_dict` 支持从导出的主体侧 JSON 字典独立还原输入并重跑预览（验证主体输出可交给后续决策器独立消费）。
2. **预览决定 `preview_decision`**：纯函数、无副作用；不导入 `Runtime`、`Branch`、`EffectiveWorld`、`objective.py`（客观核验模块）或事件执行器（由 G24 的 AST 检查钉住）。返回不可变的 `DecisionPreview`（决定预览），内含触发原因、候选与考虑标记、归因、方法评估、竞争摘要、建议条目与建议修订、下一步意向及计数指标（`rule_checks`、`candidates_generated`、`reviews_performed`、`deliberations` 等）。
3. **应用决定 `apply_decision`**：除分支活跃可写、前缀与主体一致外，正式应用还核验：
   - **账本生产实例血统 `branch_runtime_id`**：非空时必须等于目标分支 `runtime.runtime_id`（手工重绑定或异源账本直接提交拒绝，G85、G86）。
   - **输入与真实账本逐项对账**：`prior_goals`（既有目标）、`review_progress`/`review_context_digest`/`review_cache`（审议进度与缓存）必须等于真实 `ledger` 对应内容，`view_payload` 必须与 `view_fingerprint`/`subject_id` 自洽——不能只改输入 `prior_goals` 而保留原账本摘要绕过核验（G87）。账本版本/摘要与输入摘要一致、`decision_id` 未应用过。
   - **完整策略与重算核验**：`strategy_digest` 覆盖全部策略字段，模板/办法 `config_digest` 一致，当前分支 `SubjectView` 指纹未变；按绑定输入重算纯预览要求 `recomputed.to_dict() == preview.to_dict()` 完全一致（连 `decision_origin` 篡改也会被重算抓出，G88）。
   不符项抛 `LedgerConflictError` 或 `DuplicateDecisionError`。成功后只返回新 `GoalLedger` 与 `AppliedDecision`，**不写 PR03/04/05 的正式记录**。
4. **客观核验与回放**：`evaluate_objective_goal`（客观目标核验）独立读取被授权的运行时状态给出客观满足状态；`compare_inquiry_answer`（查明答案核对）比对人物自认查明的答案与客观事实，不回填人物信念；`replay_decisions`（按记录回放）依据初始账本与 `AppliedDecision` 链重放：核对每条 `record_digest`（记录自身完整性摘要）、决定来源 `decision_origin`、前后版本递增算术（`changed=True` 版本 +1、`False` 不变）、前后账本摘要链，并交叉核对 `decision_id` 出现在结果账本 `applied_decision_ids` 中、`last_decision_origin` 与记录一致——替换决定 ID 或来源（即使重算自身摘要）都会被拒，顺序颠倒或漏条也抛 `MotivationLedgerError`。

### 目标、来源、触发与归因

- **方法机会绑定 PR07 菜单（`MethodInfo` 与菜单 `ActionRef`）**：`MethodInfo` 除 `method_id`、`action_type`、`window`、`duration`、`permission_authority` 外，可声明 `stage`（默认 `"current"`）与 `params`（参数名值对，用于指定具体接收者/物品等）。预览时按主体 `actor`、`action_type`、`stage`、窗口内容以及 `params` 在 `SubjectMotivationInput` 已核验的 PR07 菜单项中匹配：恰好匹配一个行动标识 `ActionRef.key()` 才记 `bound=True` 并可进入 `available_method_ids`；菜单为空（未声明该方法）标 `bound=False, reason="method_not_in_pr07_menu"`，多接收者/多物品等导致匹配多个不同 `ActionRef.key()` 而未由 `params` 消歧标 `bound=False, reason="method_action_ambiguous"`，均不把辅助表里的办法塞进可用清单或下一步意向（空菜单允许想解决问题，但不能凭辅助表加已知办法）。已关窗口或办法窗口不匹配时 `timely=False` 同样不可用；主观未知（菜单项 `subjective_status` 非 `True`）不筛掉已知尝试。菜单内每个 `ActionRef` 的 `key` 都由 `ActionRef.from_dict(act).key()` 按内容字段重算并核对相等且 `actor == subject_id`：在 `SubjectMotivationInput` 构造（含 `dataclasses.replace` 构造路径）和引擎菜单绑定两处核验，凡把预支申请内容的 `key` 换成核验名册的键、或改参数不改键一律抛 `SubjectInputError`，绑定层也不信任未通过重算的 key（G97）。
  `next_step_intention` 与 `deferred_action_intention` 附带 `action_key` 和完整 `action` 字典，可直接 `ActionRef.from_dict(...)` 还原并与菜单 key 核对（G76–G78，G39 也用主观意向还原出的 `ActionRef` 直接过 PR07 机会核验得出与后台一致的一允一拒）。

- **目标类型 `GOAL_TYPES`（4 类）**：`achieve`（达成）、`maintain`（维持）、`avoid`（避免）、`inquire`（查明）。
- **来源标签 `SOURCE_TAGS`（7 类）**：`drive`（驱力/需要）、`value_identity`（价值/认同）、`role_institution`（角色/制度职责）、`relation_commitment`（关系/承诺）、`belief_attribution`（信念/归因引发）、`resource_opportunity`（资源/机会）、`social_influence`（社会影响）。
- **目标身份 `GoalSpec.identity_tuple`**：由 `(subject_id, goal_type, object_id, axis, expected_value, deadline, window_start, window_end)` 决定，`goal_id` 是其内容哈希。措辞 `wording` 不进身份；不同来源指向同一身份时合并为一个目标，合并 `source_tags` 与 `sources`（证据/来源引用），同源重复家信不翻倍目标也不虚增优先权重（G04、G22）。
- **模板触发 `GoalTemplate` 与 `instantiate_from_templates`**：模板只在本人信念满足 `trigger_beliefs`（触发信念三元组，值按 `SubjectView.belief_status` 为四值判断）且具备 `required_responsibility_tag`（要求的长期责任）时产生目标。信念为 `Unknown`（未知）或仅收到未采信消息（如 `record_only`（仅记录）模式消息）不会触发目标；未满足条件逐条记录在 `unmet_conditions` 里供检查（G05、G06、G09）。`object_override` 可指定目标对象（区别于责任归属对象 `beneficiary`）。
- **主观归因 `attribution.py`**：把人物可见线索归入多个备选 `CauseSpec`（原因说明，如运输延迟、被人扣留），输出 `AttributionHypothesis`（归因假设）并标明模态 `modality`：`believed`（采信）、`suspected`（怀疑，上限受 `suspicion_cap` 约束，不会自动升级成事实）等；每条归因携带可见 `evidence_refs` 与 `counter_refs`，无理由拒信不会自动推出「上级恶意」（G17、G21）。

### 竞争、承诺、反馈与预算

- **考虑与状态生命周期**：`GOAL_STATES` 含 `candidate`（候选，尚未进入本轮考虑，如受关注度上限限制）、`considered`（已考虑但未采纳）、`adopted`（已采纳/承诺中）、`suspended`（暂缓，保留承诺记录）、`rejected`（明确拒绝，含拒绝原因 `reject_reason`）、`abandoned`（主动放弃）、`closed`（已关闭，含 `end_reason` 结束原因）。`candidate`（没顾上考虑）与 `rejected`（想清楚后明确拒绝）严格区分（G14）。
- **时间窗口与时段争用**：`MethodInfo` 携带 PR07 `Window`（窗口起止与可及时性）、持续时间、审批权威 `permission_authority` 等。`time_capacity` 显式给定且合格候选数超过容量时才发生时段争用；容量足够或可容纳时目标并存采纳（G15）。
- **争用裁决顺序**：先看可及时办理办法的最早关闭窗口紧迫度（窗口越紧越优先），再看本人档案公开声明的 `priority_order`（个人优先顺序）。因此保护不可恢复窗口的示例策略优先于一般个人排序（A1）；换模板列表顺序、换人物名称或换同源证据展示顺序不影响结果（G16、B 对照）。
- **平局处理**：平手时若策略 `inertia_on_tie=True`（允许延续惯性）且并列组里恰有一个旧 `adopted` 承诺，延续该旧承诺并记 `inertia_continue`（有来源惯性）；否则返回 `undecided_tie`（平局未决），**绝不靠列表或哈希首项选一个赢家**（G16、B 四行）。
- **反馈 `FeedbackEvent`（7 类）**：`application_submitted`、`approved_unpaid`、`method_rejected`、`window_closed`、`late_failure_notice`、`mind_changed`、`correction_evidence`。除 `kind`、`source_ref`、`goal_id`、`method_id` 外支持显式 `claim`（`(axis, subject, value[, negate])`）与 `origin_kind`（`perception` / `intrinsic` / `intervention`）。
  - **显式可编辑反馈映射**：`DEFAULT_FEEDBACK_MAPPING` 为每种类型给出 `FeedbackRule`（允许的引用证据种类 `allowed_ref_types`、允许命题轴/取值 `allowed_claim_axes`/`allowed_claim_values`、是否核对目标命题/触发命题/办法匹配、允许 `origin_kind` 等）。调用方可传 `feedback_mapping` 按 `kind` 覆盖修改（G81 实测自定义结构化取值白名单默认拒绝、自定义映射放行），映射内容纳入 `preview_context` 与决定绑定，应用重算核验一致。
  - **外部结构化信息（`origin_kind="perception"`）**：`source_ref` 必须在本人当前 `SubjectView` 可见引用中；按 `FeedbackRule` 核对引用证据种类、**命题极性（`negate=True` 的否定命题不得当肯定结果——如“没有被拒绝”绝不会变成“被拒”）**、命题轴与取值、对象、关联申请 `method_id`（须在目标声明办法内，结构化命题的主体须为该 `method_id`）、时间（引用证据 `fact_time` 不得晚于当前感知时间）与目标主体/接收人一致；给了显式 `claim` 时必须与出处实际命题完全一致。不匹配时抛 `SubjectInputError`（G79、G80、G90）。
  - **迟到失败反馈 `late_failure_notice` 的严格来源核验**：除可见引用外，命题必须同时满足——极性为肯定（`negate=False`，“仍缺粮”的否定命题不算失败证据）、取值匹配模板触发值（或目标轴上确证的非达成值）、**事实时点 `fact_time` 不早于目标截止时点 `deadline`**（T1 旧家信 `fact_time=1` 不能用来证明 T3 到期失败）且不晚于当前感知时间、并且在该 `fact_time` 上当前信念仍认为该命题为 `True`（已被更正撤回的旧信念不作数）。合法正对照 T3 仍缺粮仍可判 `expired_unfulfilled_at_deadline`（G96）。
  - **自然语言反馈的神经符号边界**：无结构化 `claims` 的纯文本消息/观察**永不直接产生正式拒绝、批准、关闭或放弃效果，任何单个关键词都不能直接改目标或扣办法**（“主管说没有拒绝，请等待答复”含“拒”字也不会误判被拒，G90）。这类反馈只作为候选解释放进 `DecisionPreview.unverified_feedback_candidates`（`mode="natural_language_candidate"`）供后续模型或核验器解读，不把关键词匹配当成事实理解。若模板设置了 `allow_text_candidate=False` 则纯文本直接拒收。
  - **主动改意（`mind_changed`）**：默认只允许 `origin_kind="intrinsic"`（`source_ref` 为 `intrinsic:...` 内在决定标识）或 `origin_kind="intervention"`（`source_ref` 为 `intervention:...` 且 `reason_label` 非空的明确外部干预）；拿外部家信 `ev-1` 包装成主动放弃会在输入核验被拒绝（G79、G81）。原有 G18/G37/G46/G48 正对照已改用真实投递的批准未到账/拒信消息，G53 主动改意改用内在来源。
  - 办法受阻（申请被拒/窗口关闭）：`failure_policy="keep_goal"` 保留目标与采纳状态继续追（只把受阻办法移出可用列表）；`"cautious_pause"` 在唯一办法且无未受阻替代办法时暂缓。一次受挫不改变人格或长期责任，也不把拒信等同于放弃口粮目标（G17、M06）。
  - 批准未到账：`approved_unpaid` 只更新办法进度 `method_progress`，自评不因此变 `True`，不关闭目标；本人自评达成关闭（`self_satisfied`）与客观交付分离（G18）。
  - **完成事实五问唯一事实源原则（含 R14 及再审丢失修复）**：是否曾经达成（当前仍有效的历史证据窗口）、首次达成时间（最早仍有效满足时点 `satisfied_fact_time`，当前不满足时也不清空）、获知时间（该窗口支持证据的接收时间 `satisfied_learned_time`）、是否按时达成（首次达成时点对照 `goal.deadline` 的 `met_on_time`）、当前是否满足（当前信念窗口 `progress_status`）——**全部只在 `criteria.py` 的 `evaluate_subjective_goal` 中按当前证据一次算出**（连同 `ever_satisfied` 标记），`engine.py` 的 `achieve` 生命周期分支只负责决定 `state`/`end_reason`/是否继续追求（`pursuing`）并直接引用 `se` 的这些字段，**不再重算或覆盖满足字段，消除「判据清空 + 部分分支补找」双路径**。因此：① T2 送达、T4 转走时，无论 T2 是否中途审议、经历多少次零预算或再审一次无反馈审议，都收敛到同一业务字段（`closed`/`fulfillment_lost_after_satisfaction`、`satisfied_fact_time=2`、`satisfied_learned_time=2`、`progress_status=False`）；② 原依据已被更正否定且当前无其他有效满足窗口（`satisfaction_basis_corrected`）时，当前满足时点按统一证据源为 None（原旧时点保留在修订 `before` 供审计）；③ 迟到满足 `satisfied_after_deadline_late` 记实际迟到满足时点（如 5）与对应获知时间；④ 客观非瞬时维持/避免区间、零预算幂等待审与 R14 7 日程矩阵原则继续成立（G94/G95/G102，另经 200 条随机审议/预算日程压力核对视图指纹唯一且业务字段完全一致——只有审计计数用的 `entry_version` 因历史变更次数不同而不同）。
  - 达成时点与生命周期裁决补充（所有满足字段一律引用 `se`，不另起第二套计算）：`criteria.py` 算出的 `se["raw_belief_status"]`（当前是否仍相信满足）、`se["ever_satisfied"]`/`se["satisfied_fact_time"]`/`se["satisfied_learned_time"]`（当前证据中仍有效的历史满足窗口及最早时点/对应获知时点）、`se["met_on_time"]`（首次有效满足时点与期限比较）分别回答「当前满足、曾经达成、按时达成」，生命周期只据此决定关闭原因与追求状态：
    - 当前仍相信满足且按时 → `closed` / `self_satisfied`（迟到则 `satisfied_after_deadline_late` 或保留原 `expired_unfulfilled_at_deadline`；事实时点未知则不冒充按时完成，字段同样取 `se`）；
    - 当前不再相信满足但 `se["ever_satisfied"]` 且 `satisfied_fact_time` 非空（历史窗口仍有效、后来被转移）→ `fulfillment_lost_after_satisfaction`，时点与获知时间直接沿用 `se`（如 2 与 2），与是否中途审议、是否再审一次无关（G100、G102）；
    - 当前不再满足且无任何仍有效的历史满足窗口，且原目标属于已完成关闭类条目（含 `satisfaction_basis_invalidated_pending_review` 待审标记）：有待审标记或有效反证/撤回时，截止前重开同一 `goal_id`（`reopen_before_deadline_on_counterevidence`），截止后判 `satisfaction_basis_corrected`（满足时点取 `se` 的 None，原旧时点保留在修订 `before` 中供审计）；
    - T2 错收据→T4 更正→T5 才真实到货一起重审时，`se` 直接给出 T5 有效满足时点（`satisfied_fact_time=5`），故记 `satisfied_after_deadline_late`、按时自评 False、当前进度 True，原 T2 关闭记录留在修订 `before` 中（G89）。
  - 截止后到期与有来源补救：仍在采纳的目标在截止后收到本人可见的 `late_failure_notice` 且当前未自评达成时，才保留原到期关闭记录（`expired_unfulfilled_at_deadline`）；补救目标只在匹配模板显式声明 `remedy_deadline_offset`（正数）且目标/模板有办法来源时才生成，期限按规则 `当前感知时点 + offset` 计算，不再无条件派生固定「次日补救」（G20、G70）。
  - 主动改变主意与干预来源：`mind_changed` 支持 `suspended`、`abandoned`、`rejected`，只作用于指定 `goal_id`（或全局未指定目标），不波及兄弟目标（G53）。当任一正式反馈携带 `origin_kind="intervention"`（作者明确干预）或策略 `external_intervention=True` 时，预览 `decision_origin` 即为 `external_intervention`，并贯穿新承诺 `commitment.origin="external"`、修订 `RevisionRecord.origin="external_intervention"`、应用记录 `AppliedDecision.decision_origin`、账本 `last_decision_origin` 与回放结果；`intrinsic` 内在改意在未开策略开关时保持 `spontaneous`（G88）。
- **菜单参与预算上下文与真实判据缓存**：增量续跑上下文摘要包含 `menu_digest`（PR07 行动菜单）、`view_fingerprint`、`profile_digest`、`config_digest`、`strategy_digest`、`time_capacity` 和反馈/外部提议——只改菜单不改视图（如把口粮申请从菜单撤下）也会使旧进度与缓存失效（`review_progress_invalidated=True`），且在**零预算下绝不进入新竞争选赢家**（`completion="budget-exhausted"`、保留原采纳集合，G91）。
- **判据级真实计算缓存 `review_cache`**：部分预算预览把本轮已计算的各候选判据结果缓存进 `review_cache` 随账本持久化，下一轮在同上下文续跑时直接复用缓存结果，**不再对已审候选重复调用 `evaluate_subjective_goal`**（续跑轮连触发预检也跳过重复判据求值，直接因待办触发）；`metrics.criteria_evaluations` 报告的是预览内真实函数调用次数，G92 用外部 `monkeypatch` 调用计数独立核验「第二轮真实调用为 0、指标计数与真实调用相等、累计调用不超过满预算且业务结果一致」，证明的不只是逻辑进度而是真实计算节省（G92）。
- **预算与增量续跑**：`review_budget=0` 实际新审议次数为 0、零新采纳、不选竞争赢家；部分预算只新审议 `remaining[:review_budget]` 个尚未审过的候选，返回 `completion="budget-exhausted"`、`reviews_performed=本轮实际新审议数`、`pending_review_keys` 和已审进度 `review_progress`。账本在 `budget-exhausted` 应用时持久化 `review_progress` 与绑定当前视图/配置/策略完整摘要/时间容量/反馈/候选集合的 `review_context_digest`；输入（如视图、`time_capacity`）变化时旧进度失效重算（`metrics.review_progress_invalidated=True`），不在部分进度上提前宣布胜者。累计实际新审议次数与一次性满预算相等，最终账本完整业务条目与满预算一致（`1+1`、`1+1+1`、`0` 后各种续跑均覆盖；G24、G33、G73、G74）。
- **互斥先于时间容量与本轮办理安排**：同对象同排他轴且期望时间范围重叠的不同 `achieve` 值属于同刻单值互斥（`simultaneous_mutex`），即使 `time_capacity=2` 或 `None` 也进入竞争裁决而不并存采纳，互斥标记 `mutual_exclusion_goal_pairs` 始终保留；同排他轴但时间范围不重叠（可先后实现）或非排他多值轴不同取值不判同时互斥（G15、G71）。`MethodInfo.duration` 与 `time_capacity` 共同决定本轮能否办理：`time_capacity=0` 或 `duration > time_capacity` 时内在目标仍可成立（可 `adopted`），但 `next_step_intention`（本轮安排）为空，办法以后意向单独放在 `deferred_action_intention`（`reason="insufficient_time_capacity_now"`），区分本轮安排与以后意向（G72）。
- **唤醒与分阶段计数**：`MotivationBook`（多主体账本集合）按 `phase="initial"`（初始化审议）与 `phase="event"`（事件后审议）分开累计 `initial_reviews` / `event_reviews`；`woken_subjects_by_view_change` 只比较前后 `SubjectView` 指纹找出视图真正变化的主体（单次定向投递只唤醒接收者本人，G34）。

### 组织授权与外部提议（明确标为适配器边界）

- **组织目标流程 `org.py`**：每条组织记录与权限表都带 `boundary="scenario-adapter"`（场景适配器）标记，常量 `ORG_ADAPTER_BOUNDARY` 同步标注。
  - `propose_org_goal`：个人向组织提议目标，初始 `status="proposed"`、`org_goal_adopted=False`，`collective_group_commitment` 返回空元组——个人提议和「全体职员」标签都不会自动产生组织决定或群体统一意志。
  - `decide_org_proposal`：对照 `AuthorizationTable`（不可变授权三元组 `(组织, 权限, 主体)` 表，`ORG_DECIDE_PERMISSION="decide_org_goal"`）核验审批者。有权批准→`approved` 且成立组织目标；有权拒绝→`rejected`（是有效组织决定但提议不成立）；无权限/已失去权限（含秘密撤权后）→`unauthorized` 记录且不生效。
  - 秘密撤权只改客观权限表，不提前改变下属信念；正式投递撤权通知（`correct`（更正）模式）送达后下属信念才改变（G32）。
  - `validate_org_decision`：复核伪造 `approved` 或过期授权版本的决定记录，返回具体原因码（如 `approver_not_authorized_in_table`、`authorization_version_mismatch`），供 M09 与审计核对。
- **可替换候选提议入口 `proposal.py`**：`run_proposer` 只把干净的 `subject_input.to_dict()` 传给提议函数；`scripted_sample_proposer`（固定脚本样例提议器）强制标记 `provider_kind="scripted-fixture"`。`validate_external_proposals` 除核验主体、已知指称（允许人物信念中虚构的对象，不查后台实体表以免泄密）、可见证据引用非空与期限外，严格核对：
  - 指定 `template_id` 时模板 ID 与 `template_version` 必须精确匹配（版本不符报 `template_version_mismatch`）；未指定 `template_id` 时在同类型同轴候选模板中按全部约束筛选，唯一匹配才绑定、多个匹配报 `ambiguous_template_for_proposal`、零匹配报首个具体失败原因，**绝不只按目标类型和属性轴挑第一个模板**；
  - 可绑定对象（`object_override` 或责任对象）须与提议对象一致（`template_object_binding_mismatch`）；取值约束（`achieve`/`maintain`/`avoid` 须等于模板 `expected_value`，`inquire` 可为模板值或本人可见信念中出现过的假设值，否则 `template_expected_value_mismatch`）；模板触发适用条件（`trigger_beliefs` 须在当前视图满足，否则 `template_trigger_conditions_unmet`）与责任背景；
  - 方法来源（提议 `method_ids` 必须是模板声明方法的子集，否则 `method_source_not_template_declared`）；证据主题相关性（可见证据命题须涉及提议对象或模板触发命题，否则 `proposal_evidence_topic_mismatch`）。
  不通过的提议只进 `unsupported_proposals`（分析侧），不改写档案、规则或事实，也不跳过承诺程序；有信念依据的虚构对象提议与基于错误消息信念的提议有专门正对照（G82–G84，G23）。

### 账本、前缀与配套检查点

- `GoalLedger` 为冻结不可变数据类，`content_digest()` 对规范化内容求摘要；`export_ledger` / `load_ledger` 带 `integrity_digest`（完整性摘要）校验，篡改导出内容会抛 `MotivationLedgerError`（G12）。
- 账本通过 `history_ref` 绑定分支名，并通过 `branch_runtime_id` 绑定**生产它的分支运行时实例**：经 `apply_decision` 应用时还会盖上 `world_state_digest`（纯内容世界+认知前缀摘要）与 `last_applied_clock_now`（应用时的世界时钟）。正式应用 `apply_decision`、保存配套 `save_paired_checkpoint`、捕获关联凭据 `capture_world_ledger_link` 与事后配对 `pair_existing_checkpoint` 都要求账本非空的 `branch_runtime_id` 与目标分支当前运行时一致——两个管理器下的同名分支运行时 ID 不同，因此同名异源账本无法经新建配套混入（G86）。`rebind_ledger_for_branch` 只是工作副本换名工具：保留原 `branch_runtime_id` 与首次应用时点戳，清除恢复标记，既不赋予“已核验恢复”身份，也不能把未来账本拿到过去子支正式应用（G85）。只有经 `restore_ledgers_for_branch` 核验配套恢复的账本才会合法改绑 `history_ref` 与目标分支的 `branch_runtime_id`——**无论是子支分叉恢复，还是同支在冻结 `freeze` / 归档 `archive` 后 `resume`（PR05 会换新运行时实例）或直接同支恢复**，都重新绑定当前 `branch.runtime.runtime_id` 并保留 `restored_from_checkpoint_id`/`restored_pair_digest`/`restored_world_state_digest` 恢复来源字段，使恢复后可以继续正式提交与再次建配套（G93，旧 G29 对账断言改为核对业务 `entries` 与 `ledger_version`）。
- `PairedCheckpoint`（配套检查点）把真实 PR05 世界检查点与一组主体账本导出配对，包含 `world_state_digest` 并纳入 `pair_digest` 计算。核验规则：
  - `save_paired_checkpoint` 只接受属于同一管理器分支对象且 `history_ref` 等于该分支 ID 的账本，并要求账本的重审/最近应用时钟不晚于当前世界时钟（早检查点拒绝未来账本）；
  - `pair_existing_checkpoint` 事后配对**必须提供当时记录的关联凭据 `RecordedWorldLink`**（由 `capture_world_ledger_link` 在当时世界状态保存检查点并生成）；无凭据、字典伪凭据、账本摘要不符、凭据属于其他世界检查点或不同分支实例一律抛 `CheckpointPairError`；
  - `verify_paired_checkpoint` 核对 `pair_digest`、世界检查点存在且自校验通过、检查点来源分支与内容摘要、重算 `world_state_digest` 与配套声明一致、每个内嵌账本 `integrity_digest` 及 `history_ref == source_history_ref`；
  - `restore_ledgers_for_branch` 要求目标 `branch` 是管理器中登记的那个分支实例（拒绝跨管理器同名异源分支或仿冒对象），且**目标分支当前实际世界+认知前缀与配套检查点完全一致**（同刻多发/少发消息导致认知前缀不同也拒）：满足时允许同支原样恢复或从该检查点直接分叉的子支恢复（重绑定到子支并记录 `restored_from_checkpoint_id` 等来源字段）。父支已前进时仍可调用 `verify_paired_checkpoint` 读取历史账本，但拒绝把旧配套账本恢复为当前分支最新账本；
  - 恢复时缺少某主体的配套账本记录，明确抛 `CheckpointPairError`（目标历史不可恢复），**绝不默认该人物没有承诺**（G29）。相关证据见 G28–G30、G55–G59、G63。
- `MotivationBook` 在分支内追加变更，跨分支通过外层显式分叉与 `rebind_ledger_for_branch` 处理；不重写父支或旧检查点账本。

## 怎样理解结果

### 四值判断 `Status`

人物自评与客观核验共用 PR01 四值语义，每个属性独立判断，不做隐式补值：

| 状态 | 含义（在本模块中的典型例子） |
|---|---|
| `True`（真） | 有支持且无否定。如采信收据显示包裹在 `family-home` → 人物自评达成 `True` |
| `False`（假） | 无支持且有否定（或排他轴上信念明确指向其他值/客观状态相反） |
| `Unknown`（未知） | 既无支持也无否定。如未收家信时 `family_food_short` 信念为 `Unknown`，不触发口粮目标 |
| `Both`（冲突） | 同时存在支持与否定。必须同一对象、同一命题轴且同一 `fact_time`（事实时点）通过 PR04 `keep_conflict`（保留冲突）模式产生；前后不同时点的变化不算冲突（G37） |

### 三层视角必须分开读

| 视角/字段 | 来源 | 含义与常见组合 |
|---|---|---|
| 意愿/承诺状态 `GoalEntry.state`（及 `pursuing`） | 竞争与承诺裁决 | 人物决定怎么分配追求；可 `adopted`（正在追）但自评仍 `Unknown`（还没送到） |
| 主观自评 `subjective_satisfied` / `progress_status` / `interval_complete` | `evaluate_subjective_goal` | 只读人物信念与档案。`achieve` 用满足证据事实时点判按时满足并记录事实/获知时点；`maintain`/`avoid` 检查区间内各事实时点的违例、冲突（保留 `Both`）与覆盖（覆盖不足或时段未结束保留 `Unknown`，已证中断判 `False`）；`inquire` 只给人物自认答案 `answer` 与自评状态（G11、G18、G66、G68） |
| 客观满足 `ObjectiveAssessment.objective_status` | `evaluate_objective_goal` | 只读后台世界状态独立判断，不进入 `SubjectMotivationInput`。错误收据场景下 `subjective_satisfied=True`（关闭）而 `objective_status=False` 是预期结果（G10、A4）。对非瞬时的 `maintain`/`avoid` 区间，在未定义历史截面查询时**不只凭当前值认证整个区间**：返回 `Unknown` 并标 `interval_verified=False`（瞬时同点区间允许用当前截面核验并标 `True`，G69） |

补充规则：
- **预算耗尽 `completion="budget-exhausted"`**：表示计算预算不足，不是人物主动不作为、不是世界失败，也不是目标过期；此时 `pending_review_keys` 非空且 `winner_goal_ids` 为空。
- **自评状态刷新不改变已明确终结的生命周期**：处于 `rejected`（明确拒绝）或 `abandoned`（主动放弃）的条目不会被普通证据刷新偷偷改回采纳；要改主意需显式反馈或重审路径。
- **注意力参数不入理由**：`attention_limit`（注意力/考虑上限）、`review_budget`（计算预算）与全知优先级只控制哪些候选进入本轮处理，不会写进人物的承诺理由 `reason_summary`，人物能看到的理由只有目标来源、窗口、个人优先关系、惯性与反馈。

### 首轮审计修复新增用例覆盖（G55–G84）

在原 G01–G54 全部保留（并替换 G24/G30 自身相等断言为跨运行/跨分叉版本比较）的基础上，新增 30 个反例与边界用例：

| 审计项 | 新增用例 | 覆盖的反例与正对照 |
|---|---|---|
| R1 旧检查点与未来账本/跨前缀 | G55–G59、G63 | 事后无凭据配对、伪造凭据、错时点关联凭据；早配早/晚配晚正对照与早配晚交叉拒绝；同刻不同消息/认知前缀拒绝；父支前进后历史可读但不可作当前账本恢复；跨管理器同名分支与仿冒对象拒绝；冻结/只读分支拒绝正式应用但可预览；手工 `rebind` 不获已核验恢复身份；配套世界摘要与内嵌账本 `history_ref` 核对 |
| R6 完整策略/预览绑定与回放 | G60–G62、G64 | 同版本切换 `external_intervention`/`failure_policy` 拒绝、同值新策略实例可用；替换空条目/改状态/删修订/改摘要/改下一步意向全部拒绝且无副作用；回放决定 ID/来源篡改（含重算自身摘要后）拒绝、版本算术核对、`changed=False` 记录混合回放与往返 |
| R2 达成时点/反证/区间/补救来源 | G65–G70 | T4 无关天气不撤销 T2 自评达成；误标天气反证输入边界拒绝；事实时点/获知时点/当前重审时间分离（截止前满足事后才知、截止后才满足、事实时点未知）；原依据更正 `satisfaction_basis_corrected` 与后来丧失 `fulfillment_lost_after_satisfaction` 区分；维持/避免区间违例、覆盖缺口 `Unknown`、同刻冲突 `Both`；客观非瞬时区间不只凭当前值认证；补救须有模板 `remedy_deadline_offset` 规则与办法来源 |
| R5 互斥/零时段/增量预算 | G71–G74（并强化 G33） | 同刻单值互斥在容量 2/`None` 下也不并存；不重叠时间窗口与非排他轴可并存；`time_capacity=0` 与时长超容量时本轮安排为空、以后意向单列；1+1、1+1+1、0 后续跑及连续 1→1 部分预算累计审议次数与完整业务结果等价满预算，输入或视图变化使旧进度失效；G33 改为有限部分预算链与完整业务断言 |
| R3 主体载荷与菜单行动绑定 | G75–G78（并强化 G39） | 提议器原始回调字典跨分支名完全相等且无 `ledger_digest`；空菜单加辅助 `MethodInfo` 只生目标不增办法且应用后也不进可用清单；多接收者/同名不同物品参数消歧、未消歧标歧义不取首项、阶段与窗口绑定、已关窗口不可用、主观未知仍可尝试；`next_step_intention.action` 精确还原 `ActionRef.key()` 并直接用于 PR07 核验 |
| R4 可见反馈映射与提议资格 | G79–G84（并强化 G18/G37/G46/G48 正对照来源） | 家信 `ev-1` 包装成拒信/批准未到账/主动放弃/位置反证全拒；他办法消息不串本申请；合法结构化与纯文本拒信、批准未到账正对照通过；显式 `claim` 与出处不符、非目标 `method_id`、未来事实时点拒绝；`mind_changed` 内在/明确干预来源与可编辑映射；外部提议 secret-palace 对象/取值/版本/方法来源反例、同轴多模板精确匹配不取首项、触发条件未满足与无关证据主题拒绝；虚构对象与错误信念提议正对照保留 |

### 第二轮审计修复新增用例覆盖（G85–G92）

| 审计项 | 新增用例与测试调整 | 覆盖内容 |
|---|---|---|
| R7 未来账本重绑与同名跨源 | G85、G86；G35/G64 改为同支原生应用与同实例回放比较 | 未来账本手工 `rebind` 后正式应用拒绝、配套与关联凭据拒绝；不同管理器同名分支接收对方账本拒绝；原生/验证恢复路径正对照 |
| R8 替换 `prior_goals` 绕过账本 | G87（另 G92 覆盖 `review_cache` 对账） | 篡改输入 `prior_goals`、`review_progress`/`review_context_digest`、`view_payload` 在提交时逐项对真实账本拒绝，干净输入正对照 |
| R9 更正后迟到仍算按时 | G89（原 G65/G67 保留通过） | T2 错收据→T4 更正→T5 真到货一起重审：记 `satisfied_after_deadline_late`、`satisfied_fact_time=5`、按时自评 False/当前进度 True、旧记录在修订 `before`；无 T4 更正正对照保持 T2 首次达成 |
| R10 否定语义与文本关键词 | G90；调整 G17/G37/demo 拒信为正结构化 claim+文本、G80 纯文本断言改为候选解释、G81 自定义映射改测结构化取值白名单 | `negate=True` 结构化命题不生效；含“拒/关闭/未到账”但否定语义的文本不产生正式效果且只进 `unverified_feedback_candidates`；肯定极性正对照正常生效 |
| R11 干预被记自发 | G88（含双声明正对照与内在对照、篡改 `decision_origin` 拒绝） | `intervention` 反馈在策略开关 False 与 True（双声明）下均贯穿 `record.decision_origin`、`last_decision_origin`、修订 `origin` 与回放；`intrinsic` 保持 `spontaneous` |
| R12 零预算改选与重复判据调用 | G91、G92 | 菜单变化（视图不变）后零预算不改选且不选首项、旧进度失效；外部 monkeypatch 统计真实 `evaluate_subjective_goal` 调用证明续跑第二轮真实判据调用为 0 且业务结果与满预算一致 |

### 第三轮审计修复覆盖与预算语义拆分（G93–G98）

- **R13 冻结/归档 resume 恢复后续提交**：见上「账本、前缀与配套检查点」中 `restore_ledgers_for_branch` 对同支与子支统一绑定当前运行时并保留恢复来源的规则（G93 四模式 direct/fork/freeze/archive 全部「恢复成功 → 后续处理收据提交成功 → 再保存配套成功」，且 `restored.entries == l.entries`）。
- **R14 审议频率不变性**：已作为正式架构原则写入上面「达成时点」规则——无新因果差异（行动/干预等）时相同证据历史产生相同完成事实。G94 用 7 种审议/预算中途日程对 3 组场景逐一核对只有 1 个业务五元组结果（审计探针的合并审议与 T4/T5 分次审议反例收敛一致）。
- **预算语义拆分（审计第三节建议已采纳实现）**：「发现自己以前判断错了（撤销失效的完成依据）」与「决定继续投入资源追求（重新作出承诺）」拆开：
  - **零预算允许**：接收消息、更新证据信念（经 PR04 正式投递）、对已被有效反证推翻的 `self_satisfied` 条目撤销其有效完成标记（`end_reason="satisfaction_basis_invalidated_pending_review"`）、写入修订 `before`/`after` 并把该目标列入 `pending_review_keys` 等待重审。
  - **零预算不允许**：重新把目标改回 `adopted` 追求承诺、选出竞争赢家、生成下一步行动意向或记实际竞争审议次数——`review_budget=0` 现在**一律返回 `completion="budget-exhausted"`**（不再只在部分条件下触发）、`reviews_performed=0`、`next_step_intention=None`、`winner_goal_ids=[]`。
  - **重复零预算幂等与待审义务保持（R19）**：已被标为 `satisfaction_basis_invalidated_pending_review` 的条目在下一次或多次零预算中继续列入 `pending_review_keys`，不自动消除待审义务、不重新采纳，也不重复递增 `entry_version` 或账本版本（幂等）。给到正预算（如 `review_budget=1`）恢复重审时，凭借视图修订记录（原满足证据撤回）与待审标记重开目标，得到与「一次直接预算重审」完全相同的业务五元组（`G98` 与 `G101` 对连续 1、2、3 次零预算都验证通过）。

### 源头统一与待审一致性收尾（G102，针对「再审丢失曾经/获知时间 + 标记与待审列表不一致」）

- **唯一事实源**：`criteria.py` 的 `evaluate_subjective_goal` 现在对 `achieve` 无条件计算 `ever_satisfied`、`satisfied_fact_time`（最早有效满足时点，当前不满足也保留）、`satisfied_learned_time`（对应证据 `learned_time`）、`met_on_time`（时点对照期限）、`progress_status`（当前信念窗口），并返回 `ever_satisfied`；`engine.py` 基础刷新直接写 `se` 的满足字段，所有生命周期分支只做 `state`/`end_reason`/`pursuing` 裁决，不再出现某条路径重找时点、另一条路径用 `None` 覆盖。
- **待审标记与 `pending_review_keys` 不变量**：凡条目 `end_reason == "satisfaction_basis_invalidated_pending_review"`，在预算未完成返回与 `apply_decision` 落账两层都把其 `goal_id` 并入 `pending_review_keys`；完整预算完成路径会把待审标记条目转为正常生命周期结束原因并清空 `pending_review_keys`，杜绝「标记为等待重审但待审列表为空」（G102 对零预算→部分预算→满预算链逐步核验，并在完成后断言无遗留标记且待审为空）。
- **G102 覆盖**：任务书同款 2（是否 T2 提前审议）× 3（0/1/5 次零预算）× 2（是否再审一次）= **12 种运行方式** 交叉矩阵，断言最终 `view.fingerprint()` 完全一致、12 行业务字段（状态、关闭原因、曾经达成时点、获知时间、当前是否满足、按时自评、是否追求）完全相同；另附单标记目标的零预算→部分预算→满预算恢复链标记不变量检查，以及「1 个已标待重审标记目标 + 2 个未审活跃候选」强制进入部分预算分支（`review_budget=1 < len(remaining)=2`）时预览层 `pending_review_keys` 与落账层 `pending_review_keys` 双层保留标记目标直至重审清空的不变量检查。修复前本矩阵在本仓库实测复现了再审一次后 `satisfied_fact_time` 由 2 变 `None` 的分叉，修复后 12/12 收敛同一结果。

### 第四轮审计修复覆盖（G99–G101，对应 R17–R19）

| 审计项 | 用例 | 覆盖内容 |
|---|---|---|
| R17 非达成目标满足后未关闭回归 | G99（另 G11 时段未结束不误关保留） | 对 `achieve`/`maintain`/`avoid`/`inquire` 四类型逐一构造「先采纳/初始追求（`pursuing=True`、自评 `Unknown`）→ 满足证据到 T3 → 自评 `True` 且 `closed`/`self_satisfied`、`pursuing=False`」，双版本回归复现消除 |
| R18 曾达成后丧失受审议频率影响 | G100 | T1 采纳→T2 真送达→T3 截止→T4 转走：T2/T4 分次审议与仅 T4 一次审议的主体视图指纹相等，业务四元组均为 `("closed", "fulfillment_lost_after_satisfaction", 2, "False")`（曾经达成时点从纯证据历史读出，不靠中途是否关闭过） |
| R19 连续零预算绕过限制 | G101（G98 一并保留通过） | 连续 1、2、3 次零预算每轮均为 `budget-exhausted`、审议 0、无行动意向、非追求、结束原因非 `self_satisfied`、目标在 `pending_review_keys`；第 2 次起账本幂等不变；恢复预算（不重复传反馈）后业务五元组与直接预算重审一致且重新追求 |

### 四组实验实测摘要（G35–G40）

完整结构化指标在由测试在运行中实测收集（`EXPERIMENT_METRICS`）。实测结果与独立参照 `simulation/tests/motivation_reference.py`（手写表与独立规则函数，AST 核验不导入 `simulation.motivation`）一致：

| 组 | 实测结果（全部通过） |
|---|---|
| A 北堤粮署目标来源 | A0：无家信时口粮目标不生成（`food_present=False`），名册目标在（`roster_present=True`），家庭责任保留、断粮信念 `Unknown`。A1：真实投递家信后自发生成口粮目标且采纳（`commitment.origin="spontaneous"`），名册责任保留，申请窗口止 `T1`、审批权威为 `superior`（未替上级批准），示例策略优先窗口（`winner_is_food=True`）。A2：背后邻居送粮（客观 `objective_food=True` vs A1 `False`），A1 与 A2 的规范化主体输入与主观预览（目标/竞争理由/承诺）逐字段相等。A3：在 A2 上真实投递并采信收据（`officer` 消息数增加，`wang` 未收到），口粮条目关闭为 `self_satisfied`、自评 `True`、家庭责任不消失、旧修订一条不丢。A4：与 A3 视图 JSON 完全相同但后台未送粮，主观条目逐字段相等，客观 `A3=True` vs `A4=False`。A5：本人得知申请窗口已闭后原目标 `goal_id` 不变、需求保留，申请办法 `timely=False` 且移出当前可用办法 |
| B 同一处境不同取舍 | 名册截止提前至 T1 使两事争用时：`family`（家庭优先）→口粮 `adopted`、名册 `suspended`、下一步 `request_advance`；`duty`（职责优先）→名册 `adopted`、口粮 `suspended`、下一步 `check_roster`（承认可能错过申请/失职的记录保留在条目与理由中）；`no_order_tie`（无先后无旧承诺）→`undecided_tie`，两者均 `considered`、`winner` 为空、下一步意向为空；`no_order_inertia`（无先后、已采纳核册、允许惯性）→`inertia_continue` 延续名册 `adopted`。独立资格对照：改变已知职位/预支资格使 `role_eligible`、可用办法及理由字段实际改变（`qualification_control_changed=True`）。换人物名、换模板注册顺序后语义映射完全一致（`name_and_order_invariant=True`），且目标集合、承诺、下一步意向分别核对 |
| C 错误归因、失败与修正 | 从同一 PR05 检查点真实分叉 5 条分支分别投递无理由拒信、批准未到账、可信送粮凭据、矛盾凭据与后续更正。矛盾凭据通过 PR04 `keep_conflict` 在**同一 `fact_time`** 产出 `Both`（`same_fact_time_both="Both"`）；拒信只产生怀疑或核查目标（无理由拒信下 `malice_believed` 为假），归因模态保持 `suspected`；坚持策略与谨慎策略对同一拒信分别产出 `["adopted", "suspended"]`（`keep_vs_pause_states`），差别定位到策略 `failure_policy`；截止前重开与截止后另立补救各演示一次（G19/G20）；双村误报小例中官员选错村后自认查明 `inquiry_self_status="True"`，而独立客观核验 `inquiry_answer_matches_objective=False`（不选青河就反推青河缺粮） |
| D1 分叉与配套隔离 | 真实 PR05 父支采纳前后建配套点，从早期点分叉不继承父支未来承诺（`early_fork_inherits_future_commitments=False`）；同一前缀两子支只向一支定向投递拒绝/更正后，兄弟支、父支旧前缀与旧检查点账本摘要不变（`sibling_unchanged_after_single_delivery=True`） |
| D2 真实交接内核对照 | 用 PR07 机会菜单与 PR03 `CustodyTransferRule` 对同一角色主体视图做交接分析：后台保管人为本人（`custodian="officer"`）时 PR03 判 `valid`，为他人（`custodian="zhang"`）时判 `rejected`；两世界角色 `SubjectView` 与主观预览完全一致（`subjective_identical=True`）。在可执行分支由测试显式 `branch.execute_event` 提交一次后保管人变 `wang`，第二次同样交接被拒绝且保管人不变（`custodian_after_once="wang"`、`custodian_after_second_attempt="wang"`）；PR08 自身提交正式事件数为 `0`（`pr08_committed_events=0`） |
| D3 组织权限与边界 | 观测到 `proposed` / `approved` / `rejected` / `unauthorized` 四种状态记录，均有 `boundary="scenario-adapter"`；秘密撤权不提前改下属信念、撤权后旧批准者不能再批准；无组织「全体职员」无群体承诺（G31/G32） |
| D4 预算恢复与唤醒 | 零预算实际审议 `zero_budget_reviews=0` 且无新采纳；部分预算续跑结果与满预算逐字段一致（`partial_resume_matches_full=True`）；初始化与事件后重审计数器分开（`initial_vs_event_counters_separate=True`）；对无关主体集合做单次定向投递，实际重审人数 `targeted_delivery_woken_subjects=1` |

### 正确性分母与行为计数（G53 实测）

每项正确性指标都给真实循环分母，不用总体通过率掩盖单项泄漏：

| 指标 | 分母（总次数） | 泄漏/不一致/差异数 | 说明 |
|---|---|---|---|
| 隐藏世界主观输入不一致 | 4 对隐藏世界配对 | 0 | 包裹到家与否 4 种真假组合，主体规范化输入逐字段比较 |
| 自发采纳无来源可追溯 | 3 次自发采纳承诺 | 0 | 承诺理由与目标来源均非空可追溯 |
| 越权组织批准成立 | 3 次无权限审批尝试 | 0 | 提议者自批及无授权同事审批均落 `unauthorized`、无群体承诺 |
| 错误提前修订 | 4 个场景（无变化 tick、过期无反证、截止后反证、定向改别人主意） | 0 | 不误重开已过期目标、不误改兄弟目标承诺 |
| 重复写入 | 3 次重复应用同一决定 | 0 | 全部抛 `DuplicateDecisionError`，账本版本不再增长 |
| 恢复差异 | 3 次独立保存配套点→分叉→恢复 | 0 | 恢复账本条目与版本与保存时一致 |

行为分类计数（同一 G53 内由真实预览累计的条目实例，`candidate` 到 `abandoned` 七类账本状态之和恒等于条目实例总数 `total_entry_instances`）：

| 类别 | 次数 | 来源场景举例 |
|---|---|---|
| `candidate`（未考虑候选） | 1 | `attention_limit=1` 下未进入本轮考虑的名册目标 |
| `considered`（已考虑未采纳） | 2 | 平局未决时两个目标都经过考虑但均未承诺 |
| `adopted`（采纳） | 3 | 单候选/竞争胜出采纳 |
| `suspended`（暂缓） | 1 | 容量争用中落选或主动 `mind_changed` 暂缓 |
| `rejected`（明确拒绝） | 1 | `mind_changed(value="rejected")` |
| `abandoned`（主动放弃） | 1 | `mind_changed(value="abandoned")` |
| `closed`（关闭） | 0（本采样批内未新增；关闭场景见 G10/G19/G20） | 本批采样聚焦上述分类路径 |
| 未决（事件/轮次计数） | 1 | `undecided_tie` 轮次 |
| 重开（修订计数） | 1 | `reopen_before_deadline_on_counterevidence` 修订 |

双向对照：「情境改变而目标应保持」——隐藏客观包裹已送达但未通知（A2）与无变化 `tick`（G53 提前修订第 1 场景）下原目标与承诺保持；「触发已发生而目标应调整」——可见收据送达（A3 关闭）、可见更正消息送达（A3→A4 后续投递或 G19/G37 重开）后目标状态与条目版本确实调整。这保证「永远不改目标」与「每次都乱改目标」两种实现都过不了。

### 同任务开销对照（G53 实测，非性能基准承诺）

任务：4 个主体（`officer`/`wang`/`zhang`/`superior`），初始化各做 1 次基线预览并应用（初始化阶段候选数为 0，两模式 `init_reviews_counter` 均为 0；非零初始化审议与事件审议分离证据见 G34/D4），随后做 4 次定向家信投递并推进时钟投递。比较「只调用视图变化主体的预览（lazy）」与「每轮对所有主体调用预览（full）」：

| 指标（事件后阶段真实计数/序列化长度） | 只重审视图变化的被唤醒主体（lazy） | 每轮全量调用预览（full） |
|---|---|---|
| `preview_decision` 调用次数 `preview_calls_event_total` | **4** | **16** |
| 规则检查次数合计 `rule_checks_event_total` | **8** | **38** |
| 实际进入审议的候选数 `deliberations_event_total` | 4 | 4 |
| 事件阶段账本版本增量 / 结束时版本号合计 | 4 / 8 | 4 / 8 |
| 账本规范化存储字节 `normalized_storage_bytes`（UTF-8） | 36,984 | 36,988 |
| 条目索引字节 `index_bytes` | 332 | 332 |
| `MotivationBook` 计数器（初始 / 事件审议） | 0 / 4 | 0 / 4 |

口径与诚实说明：由于未收到新信息的主体在 `tick` 心跳下 `triggered=False`（不重审承诺、不计审议），本小样本里两模式的实际进入审议候选数 `deliberations` 都为 4；差异体现在 `preview_decision` 调用次数（**4 vs 16**）与前置模板/信念规则检查次数（**8 vs 38**，这两个由 G53 硬断言 `lazy < full` 与精确 `4`/`16` 核对）。账本版本合计 8 来自每主体初始应用 1 版加事件阶段 1 版（lazy 4 个被唤醒者各 1 次、full 非唤醒者无实质变化不增版本）。字节数为 `json.dumps({sid: ledger.to_dict()}, ensure_ascii=False, sort_keys=True)` 的 UTF-8 长度；索引字节为全部 `(subject_id, goal_id, 条目位置)` 三元组列表的规范化 JSON 字节数。墙钟参考随本机负载波动（本地 Python 3.14.10 一次实测约 92ms 对 212ms），仅作信息记录；验收只钉确定性调用次数与规则检查计数，不设固定加速倍数承诺。回放成本由 `replay_decisions` 沿决定链顺序核对摘要与快照（G26/G52/G62），未混入上表。

### 变异证据：测试夹具故障注入 vs 生产源码变异（两类严格分开）

**第一类：测试夹具故障注入（G41–G52 对应 M01–M12）**。这些用例在测试进程内构造一个被故意改错的输入、替身视图或篡改副本，验证「干净实现字段不变 + 注入确实到达目标路径 + 指定语义字段能区分干净与故障」，**不修改生产源码**：

| 编号（用例） | 测试前状态 → 单一注入 | 到达证据与指定语义字段差异 | 应保持相等的干净字段 |
|---|---|---|---|
| M01（G41） | 干净隐藏包裹状态不进门角色输入 → 故障替身视图直接读隐藏送粮布尔值 | `faulty_view` JSON 随隐藏值变化（到达）；目标 `subjective_satisfied` 随隐藏值翻转（`M01_hidden_replaces_letter_detected`） | 干净管线在隐藏两态下主体输入与口粮目标集合完全相等 |
| M02（G42） | 纠正消息 T4 送达、T2 不重开 → 故障模式让消息 T2 提前投递 | T2 视图 `messages` 长度=1 且 `received_time=2`（到达）；T2 产生 `reopen_before_deadline_on_counterevidence` 修订而干净为 0（`M02_earliest_revision_time_diff`） | 干净 T2 未收到消息、无重开修订 |
| M03（G43） | `record_only` 收到未采信不触发目标、归因保持怀疑 → 故障逻辑按消息数生成目标并把模态写成 `believed` | 故障目标列表长度 1 vs 干净 0、模态 `believed` vs `suspected`；生产守卫另由 SM04 源码变异直接命中 | 干净未采信目标为空、怀疑模态不被抬高 |
| M04（G44） | 无家信无预填目标 → 外部提议塞入无证据/空证据口粮目标 | 生产接口将空证据提议列入 `unsupported_proposals`（原因 `no_subjective_evidence_refs`）；故障候选池手动并入无来源目标后候选数 +1（到达与池大小差异字段） | 干净无家信目标集合为空；外部无来源提议不进入采纳池 |
| M05（G45） | 同源两封家信去重为一个目标 → 故障列表把预览条目复制拼接两遍 | 故障候选数 = 干净 2 倍（`M05_goal_count_field`） | 干净单目标去重、优先级不因重复信翻倍、证据引用保留增多（G22 一并核对） |
| M06（G46） | 办法被拒目标仍 `adopted` → 故障条目把状态改为 `closed`/`abandoned_on_rejection` | 生命周期 `state` 与 `end_reason` 字段不同（`M06_lifecycle_and_reason_diff`） | 干净条目保持 `adopted` 且 `end_reason=None` |
| M07（G47） | 等窗口平局返回 `undecided_tie` → 故障函数直接取传入列表首个候选 | 交换模板顺序后故障赢家在 food/roster 间切换（到达），干净两种顺序均 `undecided_tie` 且结果相同 | 干净平局状态与空 `winner_goal_ids` 稳定 |
| M08（G48） | 批准未到账自评非 `True`、客观 `False` → 故障条目直接写 `subjective_satisfied=True` | 自评字段 `True` vs 非 `True`（`M08_self_status_diff_field`）；独立客观核验仍 `False` | 干净自评与客观都未虚增 |
| M09（G49） | 个人提议 `proposed` 且非组织决定 → 故障副本伪造 `approved`+自批者或伪造 `superior`+错误授权版本 | `validate_org_decision` 返回 `approver_not_authorized_in_table` 与 `authorization_version_mismatch` 精确原因码（生产核验函数直接测） | 干净个人提议校验通过但不成立组织目标 |
| M10（G50） | 早期点恢复账本修订数等于早期值 → 故障路径把父支未来账本重绑定到子支（带入未来修订） | 故障未来修订条数 - 干净 = 正数（`M10_future_revision_count_diff`）；跨支旧决定由 `apply_decision` 抛 `LedgerConflictError`（标签 `M10_cross_branch_ledger_rejected_in_m10`） | 干净恢复无未来修订、跨支应用被拒且原账本不变 |
| M11（G51） | 部分预算 `winner_goal_ids=[]` 且无 `suspended` 等待条目 → 故障摘要写入首候选为赢家并塞入暂缓条目 | 预算语义字段组合判定故障为真、干净为假（`M11_budget_semantic_guard_fields`） | 干净 `completion="budget-exhausted"`、无胜者、无自愿等待、世界时钟未变 |
| M12（G52） | 预览后账本摘要不变、重复应用被拒、修订只追加 → 故障账本直接多增一版并丢弃旧修订前缀 | 版本号差 +1 且摘要不同（`M12_version_count_diff`）；`clean_prefix_ok=True` vs `fault_prefix_ok=False`；生产 `apply_decision` 追加核验 `M12_clean_append_preserved` 与回放链精确还原 | 干净预览零写入、重复提交抛错、修订前缀完整、回放摘要一致 |

**第二类：生产源码定向变异（第五轮审计修复后最终生产代码实测，SM01–SM25，25/25 命中指定语义字段）**。此前各轮 SM 表的行号与部分锚点已随重构过期，**一律以本节针对最终生产代码重跑的 25 项为准，不沿用旧表凑数**。其中 SM01–SM07 直接攻击本轮「统一满足事实源 + 待审标记一致」守卫（判据层在当前不满足时清空首次达成时点/获知时间、把曾经达成绑到当前满足、后来丧失从旧账本而非 `se` 取时点、部分预算预览漏并标记目标、零预算落账清空待审列表、零预算失效依据不标待审），SM11 攻击 `satisfaction_basis_corrected` 不得保留无效旧时点，SM08–SM10 与 SM12–SM25 抽查非达成关闭、零预算幂等、R14/R13/R7–R12/R3–R6 关键守卫。

方法与判定标准：在 `/tmp/pr08-src-mut-r5-*` 临时副本中**只改临时副本的 `simulation/motivation/*.py`**（仓库跟踪文件零改动，跑完临时目录删除）；子进程 `python -B` 与 `PYTHONDONTWRITEBYTECODE=1`，用 `MOTIVATION_CASE_ID` 精确跑目标单用例并清除筛选与 `GITHUB_ACTIONS`。命中需同时满足：锚点 `count==1`、`compile()` 通过、干净临时副本基线 `rc=0`、变异副本 `rc=1` 且 `FAIL` 行精确包含指定标签。首轮 SM01 曾因 `ever_satisfied=True` 而时点为 None 触发下游 `None <= int` 的 TypeError（未命中标签，判 MISS），已改为同块同步以有效时点判 `met_on_time`、仅让输出时点为 None 的纯语义变异后重跑命中，不以异常退出凑 HIT。测量基准代码提交 `765be2896e7ef541de70720a1700de947c4aba7f`（其后仅本 README 文档提交，生产与测试 `.py` 未变），JSON 留存在本地 `.review-scratch/pr08-source-mutations-r5.json`。

| 编号 | 生产位置 | 改动摘要（单行，before → after） | 用例 | 命中标签 | 基线→变异退出码 |
|---|---|---|---|---|---|
| SM01 | `criteria.py:54` | `satisfied_fact_time = true_fts[0] if ever_satisfied else None win_su…` → `satisfied_fact_time = (true_fts[0] if (ever_satisfied and st is Stat…` | G102 | `G102_all12_same_business_facts` | 0→1 |
| SM02 | `criteria.py:59` | `satisfied_learned_time = lts_win[0] if lts_win else None` → `satisfied_learned_time = (lts_win[0] if st is Status.TRUE else None)` | G102 | `G102_all12_same_business_facts` | 0→1 |
| SM03 | `criteria.py:53` | `ever_satisfied = bool(true_fts)` → `ever_satisfied = (st is Status.TRUE)` | G102 | `G102_all12_same_business_facts` | 0→1 |
| SM04 | `engine.py:735` | `lost_e = replace(new_e, state="closed", end_reason="fulfillment_lost…` → `lost_e = replace(new_e, state="closed", end_reason="fulfillment_lost…` | G102 | `G102_all12_same_business_facts` | 0→1 |
| SM05 | `engine.py:625` | `pending = tuple(sorted(set(remaining[review_budget:]) \| marker_gids…` → `pending = tuple(sorted(set(remaining[review_budget:])))` | G102 | `G102_partial_budget_preview_pending_marker` | 0→1 |
| SM06 | `apply.py:163` | `new_pending = tuple(sorted(set(preview.pending_review_keys) \| marke…` → `new_pending = ()` | G102 | `G102_pending_marker_consistent_` | 0→1 |
| SM07 | `engine.py:575` | `z_new = replace(ze, end_reason="satisfaction_basis_invalidated_pendi…` → `z_new = replace(ze, end_reason="self_satisfied",` | G98 | `G98_basis_invalidated_marked_pending` | 0→1 |
| SM08 | `engine.py:788` | `if se["status"] is Status.TRUE and e2.state != "closed": closed_ok =…` → `if False: closed_ok = replace(` | G99 | `G99_non_achieve_close_on_satisfied_maintain` | 0→1 |
| SM09 | `engine.py:597` | `completion="budget-exhausted", reviews_performed=0, deliberations=0,` → `completion="complete", reviews_performed=0, deliberations=0,` | G101 | `G101_zero_round_guard_1_0` | 0→1 |
| SM10 | `criteria.py:54` | `satisfied_fact_time = true_fts[0] if ever_satisfied else None` → `satisfied_fact_time = (group_fts[-1] if group_fts else None)` | G95 | `G95_timely_case_T1位置更正不推翻T2` | 0→1 |
| SM11 | `engine.py:760` | `out_e = replace(new_e, state="closed", end_reason="satisfaction_basi…` → `out_e = replace(new_e, state="closed", end_reason="satisfaction_basi…` | G67 | `G67_false_basis_corrected_marked` | 0→1 |
| SM12 | `checkpoint.py:282` | `branch_runtime_id=str(branch.runtime.runtime_id), restored_from_chec…` → `branch_runtime_id=led.branch_runtime_id, restored_from_checkpoint_id…` | G93 | `G93_restored_bound_to_current_runtime_fork` | 0→1 |
| SM13 | `apply.py:109` | `if ledger.branch_runtime_id and ledger.branch_runtime_id != branch_r…` → `if False:` | G85 | `G85_rebound_future_apply_rejected` | 0→1 |
| SM14 | `apply.py:112` | `if canon(subject_input.prior_goals) != canon([e.to_dict() for e in l…` → `if False:` | G87 | `G87_prior_goals_substitution_rejected` | 0→1 |
| SM15 | `feedback.py:200` | `if dl is not None and ft < dl: continue` → `if False: continue` | G96 | `G96_old_must_not_expire` | 0→1 |
| SM16 | `feedback.py:213` | `(not p[3]) and # 结构化命题极性必须为肯定断言；negate=True（“未被拒绝”）不得当拒绝` → `True and` | G90 | `G90_structured_negated_polarity_rejected` | 0→1 |
| SM17 | `feedback.py:227` | `candidate_notes.append({` → `formal_list.append(fb) or candidate_notes.append({` | G90 | `G90_negation_text_not_formal_reject` | 0→1 |
| SM18 | `engine.py:381` | `decision_origin = "external_intervention" if (strategy.external_inte…` → `decision_origin = "external_intervention" if strategy.external_inter…` | G88 | `G88_intervention_origin_propagated` | 0→1 |
| SM19 | `input.py:53` | `if ar.actor != self.subject_id or ar.key() != act_d.get("key") or ca…` → `if False:` | G97 | `G97_swapped_key_must_reject` | 0→1 |
| SM20 | `apply.py:153` | `if recomputed.to_dict() != preview.to_dict():` → `if False:` | G61 | `G61_drop_all_entries_rejected` | 0→1 |
| SM21 | `engine.py:274` | `if bound_info is not None and not bound_info[0]:` → `if False:` | G76 | `G76_empty_menu_no_viable_method_from_aux` | 0→1 |
| SM22 | `engine.py:861` | `need_contention = contends or bool(mutex_pairs)` → `need_contention = contends` | G71 | `G71_mutex_not_coexist_any_capacity` | 0→1 |
| SM23 | `criteria.py:89` | `violation_fact_times = tuple(ft for ft in pts if pst[ft] is Status.F…` → `violation_fact_times = tuple(ft for ft in pts if pst[ft] is Status.B…` | G68 | `G68_maintain_interval_breach_false` | 0→1 |
| SM24 | `engine.py:410` | `if allow_prior_cache and gid is not None and gid in prior_cache_by_g…` → `if False:` | G92 | `G92_resume_real_savings_proven` | 0→1 |
| SM25 | `templates.py:40` | `if st is Status.TRUE:` → `if st is not Status.FALSE:` | G06 | `G06_only_roster_goal` | 0→1 |

结果与还原：25/25 全部按预定标签命中（干净基线全部 `rc=0`、变异后全部 `rc=1`）。还原由临时副本用完即删保证；最终干净 HEAD 下套件 G01–G102 共 **102** 项全通过，第 2/3/4 轮官方探针分别为 8/8、14/14、8/8 PASS（退出码均为 0）。

## 现在明确做不到的事

- **不做自主推演与事件提交**：`preview_decision` 与 `apply_decision` 都不会调用 `branch.execute_event`、不会推进 PR05 时钟或投递消息；外部信息必须经 PR04 `send_message`/`deliver_due` 或 `grant_initial` 正式到达人物视图后才成为下一轮输入（D2、A3 已验证）。复合计划、多步条件分支、多人联合行动属于 PR09，未实现。
- **不做真实 LLM 调用**：不联网、不训练、不调用任何模型 API；`scripted_sample_proposer` 只是固定脚本样例（`provider_kind="scripted-fixture"`），其结果不能报告成真实 LLM 实验。
- **不建通用制度/法律引擎**：`org.py` 的授权三元组表与审批四态是明确标注 `scenario-adapter` 的场景适配器；没有通用法人权限继承、合同违约法定推理或组织间制度演化。群体承诺只在存在一条有效 `approved` 授权记录时成立，不模拟群体内部协商。
- **不证明真实人类偏好或普遍社会规律**：本轮只验证「在给定驱力、目标模板、策略和窗口参数下，目标形成、竞争与修订是否按声明语义运行且主观/客观隔离」，不能据此声称学得了真实人类偏好、发现普遍社会规律，或证明神经符号方案优于纯规则方案。
- **不改变 PR05 快照格式，不支持只靠旧世界快照恢复目标**：目标账本独立于 PR05 检查点存储；若只拿到世界快照而没有配套 `PairedCheckpoint` 或账本导出/记录链，本模块无法恢复当时的目标承诺（也不会默认空承诺）。跨进程持久化需调用方自行保存 `export_ledger`/`PairedCheckpoint.to_dict()` 或 `AppliedDecision` 记录。
- **有限域与简化判据**：目标状态谓词限于 `achieve`/`maintain`/`avoid`/`inquire` 及档案声明轴；满足事实时点优先取当前信念窗口支持证据的 `fact_time`，`fact_time` 为 None（未知）时不伪造按时满足；PR04 `grant_initial` 会把缺省 `fact_time` 归一到授予时点，测试「事实时点未知」用 `fact_time=None` 的证据视图构造；客观 `maintain`/`avoid` 区间在未定义历史截面查询接口前只报 `Unknown` 而不做区间认证；未做大规模调度、跨主体并发写入事务或海量分支性能矩阵。
- **个性化研究边界**：长期责任、底线、风险偏好在档案内为显式声明输入，一次受挫或单次更正不会自动演化人格参数（`profile.version` 不被引擎自改，G06）。

## 维护地图

本模块夹具直接在测试与示例内构造（`simulation/tests/run_motivation_tests.py`、`examples/motivation_demo.py`），不走 `tests/make_worlds.py` 卡夹具生成器；因此修改场景参数直接改上述文件并重跑套件即可。

| 要改什么 | 主要代码 | 现有测试证据 |
|---|---|---|
| 目标类型/来源标签/身份元组/档案与策略字段/反馈类型 | `model.py`、`engine.py`（`FEEDBACK_KINDS`） | G01、G04、G14、G20、G23 |
| 输入隔离、菜单同源核验、导出导入 `from_dict`、禁带后台键 | `input.py`（`build_motivation_input`、`SubjectMotivationInput`）、`proposal.py`（`visible_local_refs`） | G02、G03、G54；源码变异 SM02 |
| 目标模板触发、信念四值门槛、未满足条件、来源合并 | `templates.py`（`evaluate_template`、`instantiate_from_templates`） | G05–G09、G22、实验 A（G35）；源码变异 SM01 |
| 主观满足/进度/维持时段/查明答案与客观核验分离 | `criteria.py`（`evaluate_subjective_goal`）、`objective.py`（`evaluate_objective_goal`、`compare_inquiry_answer`） | G10、G11、G18、C 双村误报（G37）；源码变异 SM03 |
| 主观归因、怀疑模态上限、多备选解释与核查提议 | `attribution.py`（`CauseSpec`、`build_attributions`） | G17、G21、G37；源码变异 SM04 |
| 触发判断、竞争与平局/惯性、承诺、7 类反馈修订、预算与待办 | `engine.py`（`preview_decision`）、`model.py`（`MotivationStrategy`） | G13–G21、G24、G33、实验 A–C（G35–G37）；源码变异 SM06–SM11、SM19 |
| 外部提议入口与核验、脚本样例标记 | `proposal.py`（`run_proposer`、`validate_external_proposals`、`scripted_sample_proposer`） | G23、G44；源码变异 SM05 |
| 账本不可变、导出完整性摘要、版本链与回放 | `ledger.py`（`GoalLedger`、`export_ledger`、`load_ledger`） | G12、G25、G26、G52；源码变异 SM18 |
| 应用核对、重复/过期拒绝、跨分支重绑定与回放链 | `apply.py`（`apply_decision`、`replay_decisions`、`rebind_ledger_for_branch`） | G25–G27、G52；源码变异 SM12、SM13、SM20 |
| 配套检查点保存/核验/恢复、早期分叉、缺记录报错 | `checkpoint.py`（`save_paired_checkpoint`、`verify_paired_checkpoint`、`restore_ledgers_for_branch`、`pair_existing_checkpoint`） | G28–G30、D1（G38）；源码变异 SM14、SM15 |
| 组织提议/审批/撤权/授权核验（`scenario-adapter`） | `org.py` | G31、G32、D3（G38）、G49；源码变异 SM16、SM17 |
| 世界前缀摘要与账本生产实例血统 | `binding.py`、`ledger.py`（`GoalLedger.branch_runtime_id`）、`apply.py` / `checkpoint.py` 血统核验 | G55–G59、G63、G85–G87 |
| 可见反馈映射规则与极性/文本候选边界 | `feedback.py`（`FeedbackRule`、`DEFAULT_FEEDBACK_MAPPING`、`validate_feedback_events`）、`engine.py`（`FeedbackEvent`、`unverified_feedback_candidates`） | G79–G81、G90、G24 |
| 完成事实纯证据判据与审议频率无关收敛 | `criteria.py`（`evaluate_subjective_goal`）、`engine.py`（`achieve` 统一生命周期分支） | G66、G67、G89、G94（7 日程矩阵）、G95 |
| 满足五问唯一事实源与待审标记一致性 | `criteria.py`（`evaluate_subjective_goal` 唯一事实源）、`engine.py`（`achieve` 生命周期只引用 `se`）、`apply.py`（待审列表兜底并集） | G102（12 矩阵+暂停恢复链）、G94/G100/G101 |
| 非达成通用关闭、纯证据曾经达成时点与零预算幂等待审 | `engine.py`（非 `achieve` 关闭分支、`achieve` 历史时点分支、零预算无条件闸口） | G99–G101、G17–G20、G98 |
| 菜单 `ActionRef` 键与内容一致性核验 | `input.py`（`SubjectMotivationInput.__post_init__`）、`engine.py`（`_bind_method_to_menu`） | G97、G76–G78、G39 |
| 外部提议严格绑定与可见引用解析 | `proposal.py`（`validate_external_proposals`、`describe_visible_ref`） | G23、G44、G82–G84 |
| 多主体账本簿、初始/事件计数分离与按视图变化唤醒 | `book.py`（`MotivationBook`、`woken_subjects_by_view_change`） | G33、G34、D4（G40）、G53 |
| 实验 A–D 独立参照表与规则 | `simulation/tests/motivation_reference.py`（禁止导入 `simulation.motivation`，G53 AST 核对） | G35–G40、G53 |
| 中文时序表演示与主体侧独立复用 | `examples/motivation_demo.py` | G54 |
| 测试分级、CI、模块筛选与环境守卫 | `tools/check.py`、`.github/workflows/canonlint.yml`、`CONTRIBUTING.md`、`docs/使用参考/协作流程.md` | `tools/tests/run_check_tests.py`、`tests/test_docs.py`；`case`/`module`/`fast`/`full` 实测 |

套件运行环境守卫：原生 runner 支持 `MOTIVATION_FILTER`（子串筛选）与 `MOTIVATION_CASE_ID`（精确 `G\d+` 编号，供 `tools/check.py case motivation <G编号>` 调用）。同时设置两种筛选、零匹配、`MOTIVATION_CASE_ID` 多匹配、CI 环境（`GITHUB_ACTIONS=true`）带筛选、`sys.flags.optimize != 0`（如 `python -O`）均非零退出。子进程调用统一使用 `-B` 与 `PYTHONDONTWRITEBYTECODE=1`（G54 同此），避免旧 `.pyc` 缓存干扰。

## 文档入口

- 使用教程（任务驱动、逐步操作顺序）：目前专文尚不存在，属于已知文档缺口；上手请直接运行本文件「使用入口和一个最小例子」中的 `python3 examples/motivation_demo.py` 与最小代码片段，并参考 `examples/motivation_demo.py` 内的分步注释。
- 维护指南：仓库级测试分级、CI 对账与提交纪律见 `CONTRIBUTING.md` 与 `docs/使用参考/协作流程.md`；同层机会查询接口语义见 `simulation/opportunity/README.md`，认知与消息可见性语义见 `simulation/cognition/README.md`，历史分支与检查点见 `simulation/history/README.md`。
- 项目入口与功能总览：根 `README.md`。
