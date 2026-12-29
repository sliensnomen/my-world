"""只读机会引擎：复用 PR06 延迟展开与统一证据合并、PR03 权威验证，共享预算并绑定版本。"""
from __future__ import annotations

from simulation.dependency import AnalysisContext, RuleDependency, ValueState
from simulation.dependency.context import _ContextWorld

from .errors import ScopeError, StaleOpportunityError
from .records import ConditionItem, OpportunityRecord
from .scope import AnalysisScope

_ZERO_METRICS = {
    "combination_enumerations": 0, "event_evaluations": 0, "evaluation_calls": 0,
    "variable_reads": 0, "condition_records": 0, "global_constraint_checks": 0,
    "unresolved_combinations": 0, "unresolved": 0, "excluded": 0,
}


class OpportunityContext(AnalysisContext):
    """PR06 上下文的只读扩展：在同一轮 PR03 验证结果上附带完整条件证据 JSON，不增加验证次数。"""

    def _event_outcome(self, rule, proposal, assignment, include_observation=False, visibility=None, reads=None,
                       stage="current") -> dict:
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


class OpportunityEngine:
    """绑定 AnalysisScope 与 PR06 上下文的只读机会查询引擎；没有正式世界写入权。"""

    def __init__(self, *, scope: AnalysisScope, ctx: AnalysisContext, event_rules=(), ledger: BudgetLedger | None = None):
        if not isinstance(scope, AnalysisScope):
            raise ScopeError("OpportunityEngine 需要 AnalysisScope")
        if ctx.history_ref != scope.history_ref:
            raise ScopeError(f"上下文 history_ref={ctx.history_ref!r} 与范围 {scope.history_ref!r} 不一致")
        self.scope = scope
        self._ctx = ctx
        self._ledger = ledger if ledger is not None else BudgetLedger(scope.combination_budget)
        self._rules = {r.rule_id: r for r in event_rules}
        self._rule_versions = {r.rule_id: r.version for r in event_rules}

    @property
    def ctx(self):
        return self._ctx

    @property
    def ledger(self):
        return self._ledger

    def reset_budget(self):
        self._ledger = BudgetLedger(self.scope.combination_budget)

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

    def query_action(self, action: ActionRef, rule, proposal, *, dependency=None,
                     ledger: BudgetLedger | None = None, costs=(), controller=None,
                     permission_authority=None, responder_options=(), possible_feedback=(),
                     consequences=(), view_fingerprints=()) -> OpportunityRecord:
        ledger = ledger if ledger is not None else self._ledger
        t_at = proposal.at if proposal is not None and proposal.at is not None else self._now()
        window_open = bool(action.window.allows_start(t_at)) if t_at is not None else False
        rule_versions = ((rule.rule_id, rule.version),) if rule is not None else tuple(self.scope.rule_versions)
        common = dict(
            action=action, controller=controller or action.actor, window_open=window_open,
            costs=tuple(costs), permission_authority=permission_authority,
            responder_options=tuple(responder_options), possible_feedback=tuple(possible_feedback),
            rule_versions=rule_versions, scope_fingerprint=self.scope.fingerprint(),
            history_ref=self.scope.history_ref, origin_id=self.scope.origin_id,
            runtime_token=self._runtime_token(), context_version=self._ctx.context_version,
            dependency_version=self._ctx.dependency_graph.version,
            view_fingerprints=tuple(view_fingerprints),
        )

        in_scope = (action.action_type in self.scope.declared_actions
                    and action.stage == self.scope.stage)
        if not in_scope:
            return OpportunityRecord(premise_verdict=None, verdicts=(), quantifier="undetermined",
                                     completion="unsupported", in_scope=False, source="out-of-scope", **common)

        if ledger.remaining == 0:
            ledger.counters["budget_skips"] += 1
            return OpportunityRecord(
                premise_verdict=None, verdicts=(), quantifier="undetermined", completion="budget-exhausted",
                in_scope=True, source="pr06-lazy-budget-skip", pr06_value_state=ValueState.BUDGET_EXHAUSTED,
                pr06_global_consistency="unverified", pr06_coverage_complete=False,
                metrics=dict(_ZERO_METRICS), pr06_metrics=dict(_ZERO_METRICS), **common)

        dep = dependency or RuleDependency.from_event_rule(rule, complete=True)
        budget_arg = ledger.remaining
        res = self._ctx.evaluate_event(rule, proposal, dependency=dep, budget=budget_arg, stage=action.stage)
        ledger.record_pr06(res.metrics)

        records = list(res.records)
        verdict_set = sorted({r.outcome["verdict"] for r in records})
        premise_verdict = verdict_set[0] if len(verdict_set) == 1 else None

        if res.value_state == ValueState.BUDGET_EXHAUSTED:
            completion = "budget-exhausted"
        elif res.global_consistency == "no-global-compatible" or res.value_state == ValueState.UNSATISFIABLE or res.complete_worlds == 0:
            completion = "global-unsatisfiable"
        elif res.value_state == ValueState.BOTH:
            completion = "complete"
        elif res.value_state == ValueState.UNSUPPORTED and res.global_consistency != "unverified":
            completion = "unsupported"
        elif res.global_consistency == "unverified" or not res.coverage_complete:
            completion = "global-unverified"
        elif res.coverage_complete and res.value_state == ValueState.RESOLVED:
            completion = "complete"
        else:
            completion = "global-unverified"

        # 世界可行性把窗口纳入：窗口关闭对所有世界都不可行，但不改写 PR03 前提自身的 verdict
        n_worlds = res.complete_worlds
        if completion != "complete" or not n_worlds or not records:
            quantifier = "undetermined"
        else:
            has_valid = any(r.outcome["verdict"] == "valid" for r in records) and window_open
            has_rejected = (any(r.outcome["verdict"] == "rejected" for r in records) or not window_open)
            has_indeterminate = any(r.outcome["verdict"] in ("unresolved", "conflict") for r in records)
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

        feas_w = [r.to_dict()["fixed"] for r in records if r.outcome["verdict"] == "valid" and window_open]
        infeas_w = [r.to_dict()["fixed"] for r in records if r.outcome["verdict"] == "rejected" or not window_open]

        cond_items = []
        if records:
            outcome0 = records[0].outcome
            details = outcome0.get("condition_details")
            if details is not None:
                from simulation import Status
                for cd in details:
                    cond_items.append(ConditionItem(cd["name"], Status(cd["status"]), cd.get("detail", ""),
                                                   tuple(cd.get("origin_refs", ())),
                                                   tuple(cd.get("support", ())), tuple(cd.get("negation", ()))))
            else:
                from simulation import Status
                for cname, cst in outcome0.get("conditions", ()):
                    cond_items.append(ConditionItem(cname, Status(cst)))

        return OpportunityRecord(
            premise_verdict=premise_verdict, verdicts=tuple(verdict_set), quantifier=quantifier,
            completion=completion, conditions=tuple(cond_items), in_scope=True, source="pr06-lazy",
            consequences=tuple(consequences), feasible_witnesses=tuple(feas_w), infeasible_witnesses=tuple(infeas_w),
            pr06_value_state=res.value_state, pr06_global_consistency=res.global_consistency,
            pr06_coverage_complete=res.coverage_complete, metrics=dict(res.metrics), pr06_metrics=dict(res.metrics),
            _pr06_query=res, **common)

    def is_current(self, record: OpportunityRecord) -> bool:
        """核对范围指纹、历史/来源、上下文版本、依赖图、运行时令牌、规则版本与角色视图版本。"""
        if record.scope_fingerprint != self.scope.fingerprint():
            return False
        if record.history_ref != self.scope.history_ref or record.origin_id != self.scope.origin_id:
            return False
        if record.context_version != self._ctx.context_version or record.dependency_version != self._ctx.dependency_graph.version:
            return False
        if record.runtime_token != self._runtime_token():
            return False
        current_rule_versions = tuple(sorted({(r, v) for r, v in record.rule_versions if r in self._rule_versions}))
        expected_current = tuple(sorted((r, self._rule_versions[r]) for r, _ in current_rule_versions))
        if record.rule_versions and current_rule_versions and record.rule_versions != expected_current:
            return False
        if record._pr06_query is not None and not self._ctx.is_current(record._pr06_query):
            return False
        return True

    def is_current_with_views(self, record: OpportunityRecord, view_for_subject) -> bool:
        """在 is_current 基础上核对记录绑定的角色视图指纹（消息投递只影响接收人的相关记录）。"""
        if not self.is_current(record):
            return False
        for subject_id, fp in record.view_fingerprints:
            if view_for_subject(subject_id).fingerprint() != fp:
                return False
        return True

    def require_current(self, record: OpportunityRecord) -> OpportunityRecord:
        if not self.is_current(record):
            raise StaleOpportunityError(
                f"机会结果已过期（scope/history/context/runtime 绑定不符）：action={record.action.key()}")
        return record
