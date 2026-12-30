"""只读机会引擎：复用 PR06 延迟展开与统一证据合并、PR03 权威验证，共享预算并绑定版本。"""
from __future__ import annotations

from simulation.dependency import AnalysisContext, ValueState
from simulation.dependency.context import _ContextWorld
from simulation.execution.rules import RuleRegistry
from simulation.runtime.serde import canonical_json

from .errors import ActionBindingError, RuleConflictError, ScopeError, StaleOpportunityError
from .model import ProposalBinding
from .records import ConditionItem, OpportunityRecord, _condition_signature
from .scope import AnalysisScope

_ZERO_METRICS = {
    "combination_enumerations": 0, "event_evaluations": 0, "evaluation_calls": 0,
    "variable_reads": 0, "condition_records": 0, "global_constraint_checks": 0,
    "unresolved_combinations": 0, "unresolved": 0, "excluded": 0,
}


def _fn_obj(func):
    return getattr(func, "__func__", func)


def _same_rule_impl(a, b) -> bool:
    """判断两个规则对象是否为同一实现：同一类、同 ID/版本/事件类型且前置/输入/效果函数一致。

    同一规则类的新实例 `type` 与函数对象相同，判为同一实现；不同类或覆盖方法的子类判为冲突实现。
    """
    return (a.rule_id == b.rule_id and a.version == b.version and a.event_type == b.event_type
            and type(a) is type(b)
            and _fn_obj(a.preconditions) is _fn_obj(b.preconditions)
            and _fn_obj(a.check_inputs) is _fn_obj(b.check_inputs)
            and _fn_obj(a.effects) is _fn_obj(b.effects)
            and tuple(a.read_axes) == tuple(b.read_axes)
            and tuple(a.write_axes) == tuple(b.write_axes))


def _rule_class_path(rule) -> str:
    t = type(rule)
    return f"{t.__module__}.{t.__qualname__}"


class OpportunityContext(AnalysisContext):
    """PR06 上下文的只读扩展：附带完整条件证据 JSON，并以正式注册规则实现为唯一权威实现。

    PR06 基类 `_engine` 缓存只按 `(rule_id, version, event_type)` 键存放执行器。这里在 `_engine`、
    `evaluate_event`/`evaluate_observation` 与 `_event_outcome` 入口统一走 `register_rule_implementation`
    规范化为上下文唯一登记的规则对象，拒绝同身份不同实现的规则，防止缓存被调用顺序污染。
    """

    def __init__(self, *args, rules=(), **kwargs):
        super().__init__(*args, **kwargs)
        self._pr07_rule_impls = {}
        for r in rules:
            self.register_rule_implementation(r)

    def register_rule_implementation(self, rule):
        rid = rule.rule_id
        existing = self._pr07_rule_impls.get(rid)
        if existing is not None:
            if not _same_rule_impl(existing, rule):
                raise RuleConflictError(
                    f"规则身份 {rid!r} 已绑定正式实现 {type(existing).__name__}，拒绝冲突实现 {type(rule).__name__}"
                    f"（rule_id/version/event_type 相同但规则类或验证函数不同）")
            return existing
        self._pr07_rule_impls[rid] = rule
        return rule

    def _engine(self, rule):
        canonical = self.register_rule_implementation(rule)
        return super()._engine(canonical)

    def evaluate_event(self, rule, proposal, **kwargs):
        canonical = self.register_rule_implementation(rule)
        return super().evaluate_event(canonical, proposal, **kwargs)

    def evaluate_observation(self, visibility_rule, event_rule, proposal, observers, **kwargs):
        canonical = self.register_rule_implementation(event_rule)
        return super().evaluate_observation(visibility_rule, canonical, proposal, observers, **kwargs)

    def _event_outcome(self, rule, proposal, assignment, include_observation=False, visibility=None, reads=None,
                       stage="current") -> dict:
        rule = self.register_rule_implementation(rule)
        read_list = reads if reads is not None else []
        world = _ContextWorld(self, assignment, read_list, stage=stage)
        vr = self._engine(rule).validate(proposal, world=world)
        from simulation import Status
        legal = True if vr.verdict == "valid" else (False if vr.verdict == "rejected" else None)
        effects = tuple((effect.axis, effect.subject, effect.value) for effect in rule.effects(proposal, world)) if vr.verdict == "valid" else ()
        observations = {}
        observation_status = {}
        if include_observation and visibility is not None:
            from simulation.dependency.context import _visibility_needs_location
            vis_rule = visibility[0]
            needs_location = _visibility_needs_location(vis_rule)
            for observer in visibility[1]:
                candidates = vis_rule.candidate_receivers(proposal)
                if observer not in candidates:
                    obs_status = Status.FALSE
                else:
                    event_status = (Status.BOTH if vr.verdict == "conflict" else
                                    Status.TRUE if legal is True else (Status.FALSE if legal is False else Status.UNKNOWN))
                    if needs_location:
                        loc_eff = world.effective("location", observer)
                        if loc_eff.base_status is Status.BOTH or loc_eff.base_resolution == "conflict":
                            loc_status = Status.BOTH
                        elif loc_eff.value is None:
                            loc_status = Status.UNKNOWN if loc_eff.base_status is not Status.FALSE else Status.FALSE
                        else:
                            loc_status = Status.TRUE if vis_rule.allows_receiver(proposal, loc_eff.value) else Status.FALSE
                        statuses = {event_status, loc_status}
                        obs_status = (Status.BOTH if Status.BOTH in statuses else
                                      Status.FALSE if Status.FALSE in statuses else
                                      Status.UNKNOWN if Status.UNKNOWN in statuses else Status.TRUE)
                    else:
                        obs_status = event_status
                observation_status[observer] = obs_status.value
                observations[observer] = True if obs_status is Status.TRUE else (False if obs_status is Status.FALSE else None)
        return {
            "legal": legal, "verdict": vr.verdict, "overall": vr.overall.value,
            "conditions": [[condition.name, condition.status.value] for condition in vr.conditions],
            "condition_details": [condition.to_dict() for condition in vr.conditions],
            "exclusions": [[condition.name, condition.status.value] for condition in vr.conditions
                           if condition.required and condition.status is not Status.TRUE],
            "effects": [list(effect) for effect in effects],
            "reads": [list(r) for r in read_list],
            "observations": observations,
            "observation_status": observation_status,
        }


class BudgetLedger:
    """共享组合预算账本：扣减按 PR06 真实枚举数累加，并单列全局约束检查与其他计数。"""

    def __init__(self, budget=None):
        if budget is not None and (isinstance(budget, bool) or not isinstance(budget, int) or budget < 0):
            raise ScopeError(f"预算必须是非负整数或 None：{budget!r}")
        self.budget = budget
        self.spent_combinations = 0
        self.counters = {
            "combination_enumerations": 0, "event_evaluations": 0, "variable_reads": 0,
            "global_constraint_checks": 0, "condition_records": 0, "pr06_queries": 0,
            "budget_skips": 0, "unresolved_combinations": 0,
        }

    @property
    def remaining(self):
        if self.budget is None:
            return None
        return max(0, self.budget - self.spent_combinations)

    def record_pr06(self, metrics: dict) -> None:
        comb = int(metrics.get("combination_enumerations", 0))
        self.spent_combinations += comb
        for key in ("combination_enumerations", "event_evaluations", "variable_reads",
                    "global_constraint_checks", "unresolved_combinations"):
            self.counters[key] += int(metrics.get(key, 0))
        self.counters["condition_records"] += int(metrics.get("condition_records", 0))
        self.counters["pr06_queries"] += 1

    def to_dict(self) -> dict:
        return {"budget": self.budget, "spent_combinations": self.spent_combinations,
                "remaining": self.remaining, "counters": dict(self.counters)}


def _ctx_origin_id(ctx) -> str | None:
    return getattr(ctx, "_origin_id", getattr(ctx, "origin_id", None))


class OpportunityEngine:
    """绑定 AnalysisScope 与 PR06 上下文的只读机会查询引擎；没有正式世界写入权。"""

    def __init__(self, *, scope: AnalysisScope, ctx: OpportunityContext, event_rules=(),
                 ledger: BudgetLedger | None = None, binding: ProposalBinding | None = None, registry=None):
        if not isinstance(scope, AnalysisScope):
            raise ScopeError("OpportunityEngine 需要 AnalysisScope")
        if not isinstance(ctx, OpportunityContext):
            raise ScopeError(
                f"PR07 OpportunityEngine 只接受 OpportunityContext，拒绝普通 {type(ctx).__name__}"
                f"（普通 PR06 AnalysisContext 的 _engines 缓存可能已被其他规则实现污染，本模块不改 PR06 而直接收紧入口类型）")
        if ctx.history_ref != scope.history_ref:
            raise ScopeError(f"上下文 history_ref={ctx.history_ref!r} 与范围 {scope.history_ref!r} 不一致")
        ctx_origin = _ctx_origin_id(ctx)
        if ctx_origin is not None and ctx_origin != scope.origin_id:
            raise ScopeError(f"上下文 origin_id={ctx_origin!r} 与范围 origin_id={scope.origin_id!r} 不一致")
        if binding is not None and not isinstance(binding, ProposalBinding):
            raise ScopeError("binding 必须是 ProposalBinding 实例或 None")
        self.scope = scope
        self._ctx = ctx
        self._ledger = ledger if ledger is not None else BudgetLedger(scope.combination_budget)
        self._binding = binding if binding is not None else ProposalBinding()
        self._rules_by_id = {r.rule_id: r for r in event_rules}
        self._rule_versions = {r.rule_id: r.version for r in event_rules}
        if hasattr(ctx, "register_rule_implementation"):
            for r in event_rules:
                ctx.register_rule_implementation(r)
        self._spent_combinations = 0
        if registry is not None:
            self._registry = registry
        else:
            self._registry = RuleRegistry()
            seen_types = set()
            for rule in event_rules:
                if rule.event_type not in seen_types:
                    self._registry.register(rule)
                    seen_types.add(rule.event_type)
        for r in event_rules:
            self._assert_registry_rule_consistent(r)

    def _assert_registry_rule_consistent(self, rule) -> object:
        """核验正式注册表中同 event_type 的规则与给定规则对象身份及实现完全一致；不符抛 RuleConflictError。"""
        if rule is None:
            raise RuleConflictError("缺少用于正式注册表核验的规则对象")
        try:
            reg_rule = self._registry.get(rule.event_type)
        except Exception as e:
            raise RuleConflictError(
                f"正式规则注册表未登记事件类型 {rule.event_type!r}，拒绝执行规则 {rule.rule_id!r}：{e}") from e
        if (reg_rule.rule_id != rule.rule_id or reg_rule.version != rule.version
                or not _same_rule_impl(reg_rule, rule)):
            raise RuleConflictError(
                f"正式注册表实现 {type(reg_rule).__name__}（{reg_rule.rule_id!r} v{reg_rule.version}）与规则实现 "
                f"{type(rule).__name__}（{rule.rule_id!r} v{rule.version}）不一致：拒绝冲突实现")
        return reg_rule

    @property
    def ctx(self):
        return self._ctx

    @property
    def ledger(self):
        return self._ledger

    def reset_budget(self):
        self._ledger = BudgetLedger(self.scope.combination_budget)
        self._spent_combinations = 0

    def _runtime(self):
        return getattr(self._ctx, "_runtime", None)

    def _runtime_token(self) -> tuple:
        rt = self._runtime()
        if rt is None:
            return ()
        clock = rt.clock()
        return (rt.state_version, rt.execution_count(), clock.now, clock.known_horizon, clock.anchor)

    def _now(self):
        rt = self._runtime()
        if rt is not None:
            return rt.clock().now
        return None

    def _scope_out_reason_pre(self, action, rule) -> str | None:
        """声明动作类型、阶段与规则版本的结构性范围（先于身份一致性判断，未声明动作直接报范围外）。"""
        if action.action_type not in self.scope.declared_actions:
            return "action-type"
        if action.stage != self.scope.stage:
            return "stage"
        if self.scope.rule_versions:
            declared = dict(self.scope.rule_versions)
            if rule is None or rule.rule_id not in declared or declared[rule.rule_id] != rule.version:
                return "rule-version"
        return None

    def _scope_out_reason_post(self, action, t_at) -> str | None:
        """主体名单与时间 horizon 的范围边界（在 action/proposal 身份自洽确认后判断）。"""
        if action.actor not in self.scope.subjects:
            return "subject"
        if self.scope.horizon is not None and t_at is not None and t_at > self.scope.horizon:
            return "horizon"
        return None

    def _check_ctx_bound(self):
        if not isinstance(self._ctx, OpportunityContext):
            raise ScopeError("OpportunityEngine 的上下文必须是 OpportunityContext，拒绝普通 AnalysisContext")
        if self._ctx.history_ref != self.scope.history_ref or _ctx_origin_id(self._ctx) != self.scope.origin_id:
            raise StaleOpportunityError(
                f"上下文绑定已改变（ctx.history_ref={self._ctx.history_ref!r}, origin={_ctx_origin_id(self._ctx)!r}，"
                f"引擎范围绑定 {self.scope.history_ref!r}/{self.scope.origin_id!r}）：请重建引擎或同步重绑后再查询")

    def _resolve_authoritative_rule(self, rule):
        if rule is None:
            return None
        if hasattr(self._ctx, "register_rule_implementation"):
            # 上下文登记的权威实现若存在则直接核验并返回；若上下文尚未登记本 rule_id 而引擎登记了正式规则，先登记引擎规则
            rid = rule.rule_id
            registered = self._ctx._pr07_rule_impls.get(rid)
            if registered is None and rid in self._rules_by_id:
                registered = self._ctx.register_rule_implementation(self._rules_by_id[rid])
            return self._ctx.register_rule_implementation(rule)
        auth = self._rules_by_id.get(rule.rule_id)
        if auth is not None:
            if not _same_rule_impl(auth, rule):
                raise RuleConflictError(f"规则 {rule.rule_id!r} 传入实现与引擎正式注册实现不符：{type(rule).__name__} vs {type(auth).__name__}")
            return auth
        return rule

    def _check_identity(self, action, rule, proposal) -> None:
        if rule is None or proposal is None:
            raise ActionBindingError("身份绑定校验要求同时提供非空 rule 与 proposal")
        if self._binding.rule_id is not None and rule.rule_id != self._binding.rule_id:
            raise ActionBindingError(f"rule_id 绑定不符：绑定 {self._binding.rule_id!r}，传入 {rule.rule_id!r}")
        expected_et = self._binding.expected_event_type(action.action_type)
        if proposal.event_type != expected_et:
            raise ActionBindingError(f"事件类型不符：action.action_type={action.action_type!r} 对应 {expected_et!r}，proposal.event_type={proposal.event_type!r}")
        if rule.event_type != proposal.event_type:
            raise ActionBindingError(f"规则 event_type={rule.event_type!r} 与 proposal.event_type={proposal.event_type!r} 不符")
        if action.actor != proposal.actor:
            raise ActionBindingError(f"主体不符：action.actor={action.actor!r}，proposal.actor={proposal.actor!r}")
        if proposal.rule_version != rule.version:
            raise ActionBindingError(f"规则版本不符：proposal.rule_version={proposal.rule_version}，rule.version={rule.version}")

        pmap = {name: (kind, target) for name, kind, target in self._binding.param_map}
        non_id_params = set(self._binding.non_identity_params)
        non_id_prop = set(self._binding.non_identity_proposal_fields)
        identity_params = self._binding.identity_params
        participant_map = dict(proposal.participants)
        proposal_params = dict(proposal.params)
        params_dict = action.params_dict()
        covered_roles = set()
        covered_obj_values = set()
        covered_obj_indices = set()

        for name, val in action.params:
            if name in non_id_params:
                continue
            if name in pmap:
                kind, target = pmap[name]
                if kind == "participant":
                    ok = target in participant_map and participant_map[target] == val
                    actual = participant_map.get(target)
                    if ok:
                        covered_roles.add(target)
                elif kind == "object_index":
                    actual = proposal.objects[target] if 0 <= target < len(proposal.objects) else None
                    ok = 0 <= target < len(proposal.objects) and actual == val
                    if ok:
                        covered_obj_indices.add(target)
                elif kind == "param":
                    actual = proposal_params.get(target)
                    ok = target in proposal_params and actual == val
                else:  # location
                    actual = proposal.location
                    ok = actual == val
                if not ok:
                    raise ActionBindingError(f"参数 {name!r}（映射 {kind}:{target}）与提案不符：动作值 {val!r}，提案值 {actual!r}")
                continue
            if name in participant_map:
                if participant_map[name] != val:
                    raise ActionBindingError(f"参与者参数 {name!r} 不符：动作 {val!r}，提案 {participant_map[name]!r}")
                covered_roles.add(name)
            elif name in ("item", "object"):
                if not proposal.objects or val not in proposal.objects:
                    raise ActionBindingError(f"客体参数 {name!r}={val!r} 不在提案 objects={list(proposal.objects)!r} 中")
                covered_obj_values.add(val)
            elif name in proposal_params:
                if proposal_params[name] != val:
                    raise ActionBindingError(f"提案参数 {name!r} 不符：动作 {val!r}，提案 {proposal_params[name]!r}")
            else:
                raise ActionBindingError(f"动作参数 {name!r} 无声明映射且未列入 non_identity_params，拒绝静默忽略")

        # 双向完整性：显式必需参数必须齐全，且提案参与者/客体（未声明为非身份者）必须由动作身份参数覆盖
        for name in identity_params:
            if name not in params_dict:
                raise ActionBindingError(f"声明的必需身份参数 {name!r} 缺失于 ActionRef.params")
        for role in participant_map:
            if role in non_id_prop:
                continue
            if role not in covered_roles:
                raise ActionBindingError(
                    f"提案参与者角色 {role!r} 未在动作身份参数中提供：不能省略接收者等参与者参数使不同提案共用同一 action.key()")
        for idx, obj_val in enumerate(proposal.objects):
            if obj_val in non_id_prop:
                continue
            if obj_val not in covered_obj_values and idx not in covered_obj_indices:
                raise ActionBindingError(
                    f"提案客体 {obj_val!r}（objects[{idx}]）未在动作身份参数中提供，且未在 binding.non_identity_proposal_fields 声明")

    def query_action(self, action, rule, proposal, *, dependency=None,
                     ledger: BudgetLedger | None = None, costs=(), controller=None,
                     permission_authority=None, responder_options=(), possible_feedback=(),
                     consequences=(), view_fingerprints=()) -> OpportunityRecord:
        ledger = ledger if ledger is not None else self._ledger
        t_at = proposal.at if proposal is not None and proposal.at is not None else self._now()
        window_open = bool(action.window.allows_start(t_at)) if t_at is not None else None
        rule_versions = ((rule.rule_id, rule.version),) if rule is not None else tuple(self.scope.rule_versions)
        common = dict(
            action=action, controller=controller or action.actor, window_open=window_open,
            costs=costs, permission_authority=permission_authority,
            responder_options=responder_options, possible_feedback=possible_feedback,
            rule_versions=rule_versions, scope_fingerprint=self.scope.fingerprint(),
            history_ref=self.scope.history_ref, origin_id=self.scope.origin_id,
            runtime_token=self._runtime_token(), context_version=self._ctx.context_version,
            dependency_version=self._ctx.dependency_graph.version,
            view_fingerprints=tuple(view_fingerprints), rule_impl="",
        )

        out_reason = self._scope_out_reason_pre(action, rule)
        if out_reason is not None:
            return OpportunityRecord(premise_verdict=None, verdicts=(), quantifier="undetermined",
                                     completion="unsupported", in_scope=False,
                                     source=f"out-of-scope:{out_reason}", **common)

        self._check_ctx_bound()
        rule = self._resolve_authoritative_rule(rule)
        if rule is not None:
            common["rule_versions"] = ((rule.rule_id, rule.version),)
            common["rule_impl"] = _rule_class_path(rule)
        self._check_identity(action, rule, proposal)

        out_reason = self._scope_out_reason_post(action, t_at)
        if out_reason is not None:
            return OpportunityRecord(premise_verdict=None, verdicts=(), quantifier="undetermined",
                                     completion="unsupported", in_scope=False,
                                     source=f"out-of-scope:{out_reason}", **common)

        # 求值前最后核对：正式注册表中的规则实现必须与本次规范化的权威规则完全一致，零预算拦截冲突
        self._assert_registry_rule_consistent(rule)

        caps = []
        if self.scope.combination_budget is not None:
            caps.append(max(0, self.scope.combination_budget - self._spent_combinations))
        if ledger.remaining is not None:
            caps.append(ledger.remaining)
        budget_arg = min(caps) if caps else None

        if budget_arg == 0:
            ledger.counters["budget_skips"] += 1
            if ledger is not self._ledger:
                self._ledger.counters["budget_skips"] += 1
            return OpportunityRecord(
                premise_verdict=None, verdicts=(), quantifier="undetermined", completion="budget-exhausted",
                in_scope=True, source="pr06-lazy-budget-skip", pr06_value_state=ValueState.BUDGET_EXHAUSTED,
                pr06_global_consistency="unverified", pr06_coverage_complete=False,
                metrics=dict(_ZERO_METRICS), pr06_metrics=dict(_ZERO_METRICS), **common)

        res = self._ctx.evaluate_event(rule, proposal, dependency=dependency, budget=budget_arg, stage=action.stage)
        self._spent_combinations += int(res.metrics.get("combination_enumerations", 0))
        ledger.record_pr06(res.metrics)

        records = list(res.records)
        verdict_set = sorted({r.outcome["verdict"] for r in records})

        if res.value_state == ValueState.BUDGET_EXHAUSTED:
            completion = "budget-exhausted"
        elif res.global_consistency == "no-global-compatible" or res.value_state == ValueState.UNSATISFIABLE or res.complete_worlds == 0:
            completion = "global-unsatisfiable"
        elif res.value_state == ValueState.UNSUPPORTED:
            completion = "unsupported" if res.global_consistency != "unverified" or res.reason != "全局相容性未验证" else "global-unverified"
        elif res.value_state == ValueState.BOTH:
            completion = "complete"
        elif res.global_consistency == "unverified" or not res.coverage_complete:
            completion = "global-unverified"
        elif res.coverage_complete and res.value_state == ValueState.RESOLVED:
            completion = "complete"
        else:
            completion = "global-unverified"

        observed_premise_verdict = verdict_set[0] if len(verdict_set) == 1 else None
        premise_complete = completion == "complete" and res.value_state != ValueState.BUDGET_EXHAUSTED
        premise_verdict = observed_premise_verdict if premise_complete else None

        n_worlds = res.complete_worlds
        if completion != "complete" or not n_worlds or not records:
            quantifier = "undetermined"
        else:
            has_valid = any(r.outcome["verdict"] == "valid" for r in records) and window_open is True
            has_rejected = (any(r.outcome["verdict"] == "rejected" for r in records) or window_open is False)
            has_indeterminate = (any(r.outcome["verdict"] in ("unresolved", "conflict") for r in records)
                                 or window_open is None)
            if has_indeterminate:
                quantifier = "undetermined"
            elif has_valid and has_rejected:
                quantifier = "partial_feasible"
            elif has_valid:
                quantifier = "all_feasible"
            elif has_rejected:
                quantifier = "all_infeasible"
            else:
                quantifier = "undetermined"

        feas_w = [r.to_dict()["fixed"] for r in records if r.outcome["verdict"] == "valid" and window_open is True]
        infeas_w = [r.to_dict()["fixed"] for r in records if r.outcome["verdict"] == "rejected" or window_open is False]

        from simulation import Status
        per_world = []
        per_record_items = []
        sigs_by_name = {}
        items_by_name = {}
        for r in records:
            fixed_plain = r.to_dict()["fixed"]
            details = r.outcome.get("condition_details")
            items = []
            if details is not None:
                for cd in details:
                    items.append(ConditionItem(cd["name"], Status(cd["status"]), cd.get("detail", ""),
                                               tuple(cd.get("origin_refs", ())),
                                               tuple(cd.get("support", ())), tuple(cd.get("negation", ()))))
            else:
                for cname, cst in r.outcome.get("conditions", ()):
                    items.append(ConditionItem(cname, Status(cst)))
            items = tuple(sorted(items, key=lambda c: c.name))
            per_record_items.append(items)
            per_world.append({"assignment": fixed_plain, "verdict": r.outcome["verdict"],
                              "conditions": [it.to_dict() for it in items]})
            for it in items:
                sig = _condition_signature(it)
                sigs_by_name.setdefault(it.name, set()).add(sig)
                items_by_name.setdefault(it.name, {})[sig] = it
        per_world.sort(key=lambda entry: canonical_json(entry["assignment"]))
        # 共同条件必须在每条记录中都恰好出现一次，且状态与证据签名一致
        common_items = tuple(
            items_by_name[name][next(iter(sigs_by_name[name]))]
            for name in sorted(sigs_by_name)
            if len(sigs_by_name[name]) == 1
            and all(sum(1 for it in rec_items if it.name == name) == 1 for rec_items in per_record_items))

        return OpportunityRecord(
            premise_verdict=premise_verdict, verdicts=tuple(verdict_set), quantifier=quantifier,
            completion=completion, conditions=common_items, condition_assignments=tuple(per_world),
            observed_premise_verdict=observed_premise_verdict,
            in_scope=True, source="pr06-lazy",
            consequences=consequences, feasible_witnesses=feas_w, infeasible_witnesses=infeas_w,
            pr06_value_state=res.value_state, pr06_global_consistency=res.global_consistency,
            pr06_coverage_complete=res.coverage_complete, metrics=dict(res.metrics), pr06_metrics=dict(res.metrics),
            _pr06_query=res, **common)

    def is_current(self, record: OpportunityRecord, view_for_subject=None, *, objective_only: bool = False) -> bool:
        """核验记录是否当前有效。

        - 规则注册表逐项核验：record.rule_versions 中每个规则必须在当前引擎注册表中存在且版本一致，
          缺失或版本不符一律返回 False，绝不因过滤成空集放行。
        - 若记录带 `view_fingerprints` 且未显式声明 `objective_only=True`，必须提供 `view_for_subject`
          核验视图指纹，否则返回 False（避免漏验视图变化）。`objective_only=True` 是显式的仅客观部分核验入口。
        """
        if not isinstance(self._ctx, OpportunityContext):
            return False
        if self._ctx.history_ref != self.scope.history_ref or _ctx_origin_id(self._ctx) != self.scope.origin_id:
            return False
        if record.scope_fingerprint != self.scope.fingerprint():
            return False
        if record.history_ref != self.scope.history_ref or record.origin_id != self.scope.origin_id:
            return False
        if record.context_version != self._ctx.context_version or record.dependency_version != self._ctx.dependency_graph.version:
            return False
        if record.runtime_token != self._runtime_token():
            return False
        if record.rule_versions:
            for rid, ver in record.rule_versions:
                candidates = [r for r in self._rules_by_id.values() if r.rule_id == rid]
                if not candidates:
                    return False
                rule = candidates[0]
                if record.rule_impl and _rule_class_path(rule) != record.rule_impl:
                    return False
                if rule.version != ver:
                    return False
                try:
                    reg_rule = self._registry.get(rule.event_type, ver)
                except Exception:
                    return False
                if (reg_rule.rule_id != rid or reg_rule.version != ver
                        or not _same_rule_impl(reg_rule, rule)):
                    return False
        if record._pr06_query is not None and not self._ctx.is_current(record._pr06_query):
            return False
        if record.view_fingerprints and not objective_only:
            if view_for_subject is None:
                return False
            for subject_id, fp in record.view_fingerprints:
                if view_for_subject(subject_id).fingerprint() != fp:
                    return False
        return True

    def is_current_with_views(self, record: OpportunityRecord, view_for_subject) -> bool:
        return self.is_current(record, view_for_subject=view_for_subject)

    def require_current(self, record: OpportunityRecord, view_for_subject=None, *, objective_only: bool = False) -> OpportunityRecord:
        if not self.is_current(record, view_for_subject=view_for_subject, objective_only=objective_only):
            raise StaleOpportunityError(
                f"机会结果已过期或不完整核验（scope/history/origin/context/runtime/rule-registry/view 绑定不符）：action={record.action.key()}")
        return record
