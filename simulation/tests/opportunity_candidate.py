"""PR07 实验与变异测试的候选管线：走 PR07 内核 + PR03 规则验证 + PR04 真实视图/投递 + PR06 延迟展开。

本模块不导入 opportunity_reference，候选记录由独立场景适配器与内核接口生成。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field, replace
import json
from pathlib import Path

from simulation import Status, Attribute, Candidate, Entity, Evidence, EvidenceKind, Ordering, WorldState, load_world_state
from simulation.runtime import create_runtime
from simulation.execution import EventProposal, ExecutionEngine
from simulation.execution.custody import CustodyTransferRule
from simulation.execution.rules import EventRule, EffectSpec, value_condition, input_condition, version_condition
from simulation.execution.conditions import ConditionResult
from simulation.dependency import Domain, AttributeAddress, RuleDependency, AllowedCombinations
from simulation.cognition import CognitionEngine, BeliefClaim

from simulation.opportunity import (
    ActionRef, Window, AnalysisScope, BudgetLedger, PrefixBudget, ProposalBinding, OpportunityContext, OpportunityEngine,
    KnownMethod, build_subject_input, subjective_perspective,
)
from simulation.opportunity.compare import (
    expand_prefix_tree, compare_records, verify_condition_coverage, compare_opportunity_fields,
)


def canonical(value) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def record_key_fn(r):
    return (canonical(r["world_key"]), tuple(r["prefix"]))


def compare_semantic(ref_records, cand_records, **kwargs):
    kwargs.setdefault("key_fn", record_key_fn)
    return compare_records(ref_records, cand_records, **kwargs)


def world_dict(w):
    return dict(w)


# ---- 实验 A 候选适配器（含故障注入配置） ----

VILLS = ("qinghe", "baishi")
SHORT_AXIS_ADDR = AttributeAddress("exog", "short_village")
COPY_ADDR = AttributeAddress("exog", "has_copy")
APPR_ADDR = AttributeAddress("exog", "approved")
ARR_ADDR = AttributeAddress("exog", "reply_arrival")
A_DECISION_PREFIXES = ((), ("apply",), ("wait",), ("apply", "defer"), ("wait", "defer"))


def cand_a_worlds():
    out = []
    for short in VILLS:
        for copy in (False, True):
            for approved in (False, True):
                for arrival in (2, 4):
                    out.append({"short": short, "copy": copy, "approved": approved, "arrival": arrival})
    return out


def cand_reply_text(w, swap_names):
    if not w["approved"]:
        return "拒绝"
    if not w["copy"]:
        return "无副本"
    v = w["short"]
    if swap_names:
        return "baishi" if v == "qinghe" else "qinghe"
    return v


class AReachRule(EventRule):
    """候选步骤前置规则：查询某目标村运达是否解决双村缺粮（读隐藏 short_village 轴）。"""

    rule_id = "a-reach-rule"
    version = 1
    event_type = "a_reach_check"
    read_axes = ("short_village",)
    write_axes = ("goal_flag",)
    input_spec = "dest 参数指定目的村"

    def check_inputs(self, proposal):
        return (version_condition(proposal, self.version),)

    def preconditions(self, proposal, world):
        dest = proposal.participant("dest")
        short_val = world.effective("short_village", "exog").value
        st = Status.TRUE if (dest != "none" and short_val == dest) else Status.FALSE
        return (ConditionResult("shortage_matches_dest", st, detail=f"short={short_val} dest={dest}"),)

    def effects(self, proposal, world):
        return (EffectSpec("goal_flag", "lamp", "goal-ok"),)


@dataclass
class AConfig:
    delete_t1_apply: bool = False
    delete_reply: bool = False
    early_reply: bool = False
    swap_names: bool = False
    t3_end_inclusive: bool = True
    reuse_transport: bool = False
    archive_on_demand: bool = False
    include_t4_archive: bool = True
    corrupt_in_transit: bool = False
    archive_counter: list = field(default_factory=lambda: [0])


def _a_window_for(t, cfg: AConfig) -> Window:
    if t == 1:
        return Window(1, 1, True, True, 1, "departure")
    if t == 2:
        return Window(2, 2, True, True, 1, "departure")
    return Window(3, 3, True, cfg.t3_end_inclusive, 1, "departure")


def _a_offers_for(t, cfg: AConfig):
    win = _a_window_for(t, cfg)
    if t == 1:
        order = ["apply", "wait"]
        if cfg.delete_t1_apply:
            order = [x for x in order if x != "apply"]
    elif t == 2:
        order = ["send:qinghe", "send:baishi", "defer"]
    else:
        order = ["send:qinghe", "send:baishi", "none"]
    tryable = sorted([c for c in order if not c.startswith("send:") or win.allows_start(t)])
    order_eff = [c for c in order if not c.startswith("send:") or win.allows_start(t)]
    return tryable, order_eff, win


def _a_declared_successors(codes, t, cfg: AConfig):
    if t == 1:
        order = ["apply", "wait"]
        if cfg.delete_t1_apply:
            order = [x for x in order if x != "apply"]
    elif t == 2:
        tryable, _, _ = _a_offers_for(2, cfg)
        order = tryable
    else:
        tryable, _, _ = _a_offers_for(3, cfg)
        order = tryable
    return sorted([list(codes) + [c] for c in order], key=canonical)


class _AState:
    __slots__ = ("world", "codes", "t", "terminal", "letter_sched", "letter_text")

    def __init__(self, world, codes, t, terminal, letter_sched, letter_text):
        self.world = world
        self.codes = tuple(codes)
        self.t = t
        self.terminal = terminal
        self.letter_sched = letter_sched
        self.letter_text = letter_text


def a_unexpanded_entry(state):
    return (canonical(state.world), tuple(state.codes))


def a_unexpanded_match(entry, rec):
    ew, ep = entry
    rw = canonical(rec["world_key"])
    rp = tuple(rec["prefix"])
    return ew == rw and rp[:len(ep)] == tuple(ep)


class AScenarioAdapter:
    """有限决策树适配器（标为 scenario-adapter 边界）：提供有限场景下一步规则、资源账与回应表。"""

    boundary = "scenario-adapter"

    def __init__(self, world, cfg: AConfig, engine: OpportunityEngine, pr06_cache: dict,
                 reach_rule: AReachRule, reach_dep: RuleDependency, ledger: BudgetLedger,
                 pr06_records_store: list, *, prefix_budget=None, multi_hit_counter=None):
        self.w = world
        self.cfg = cfg
        self.engine = engine
        self.pr06_cache = pr06_cache
        self.reach_rule = reach_rule
        self.reach_dep = reach_dep
        self.ledger = ledger
        self.pr06_records_store = pr06_records_store
        self.multi_hit_counter = multi_hit_counter if multi_hit_counter is not None else [0]

    def roots(self):
        return [_AState(self.w, (), 1, False, None, None)]

    def key(self, state):
        return f"{canonical(self.w)}|{canonical(list(state.codes))}"

    def unexpanded_entry(self, state):
        return a_unexpanded_entry(state)

    def _window(self, t):
        return _a_window_for(t, self.cfg)

    def _offers(self, state):
        if state.terminal:
            return [], []
        tryable, order_eff, _ = _a_offers_for(state.t, self.cfg)
        return tryable, order_eff

    def is_terminal(self, state):
        return state.terminal

    def _apply_code(self, state, code):
        codes = state.codes + (code,)
        if state.t == 1:
            if self.cfg.delete_reply:
                sched, text = None, None
            elif code == "apply":
                sched = 2 if self.cfg.early_reply else state.world["arrival"]
                text = cand_reply_text(state.world, self.cfg.swap_names)
            else:
                sched, text = None, None
            return _AState(state.world, codes, 2, False, sched, text)
        if code == "defer":
            return _AState(state.world, codes, 3, False, state.letter_sched, state.letter_text)
        if code == "none":
            # 不发在 T3 结束（决策/生效时刻 T3，终局观察时刻 time=3），T4 档案另查
            return _AState(state.world, codes, state.t, True, state.letter_sched, state.letter_text)
        return _AState(state.world, codes, state.t + 1, True, state.letter_sched, state.letter_text)

    def next_states(self, state):
        tryable, _ = self._offers(state)
        out = []
        for code in tryable:
            out.append(self._apply_code(state, code))
        return out

    def _visible_messages(self, state, up_to_t):
        # 用真实 PR04 CognitionEngine 逐刻投递，只从已送达回执构造可见消息
        rt = create_runtime(_minimal_message_world())
        rt.advance_clock(1)
        c = CognitionEngine(rt)
        if state.letter_sched is not None and state.letter_text is not None:
            c.send_message(message_id=f"m-{abs(hash((canonical(state.world), state.codes, state.letter_text))) % 100000000}",
                           sender="approver", receiver="officer", text=state.letter_text,
                           deliver_at=state.letter_sched, sent_time=1)
        now = rt.clock().now
        for tick in range(int(now) + 1, int(up_to_t) + 1):
            rt.advance_clock(tick)
            c.deliver_due()
        view = c.view_for("officer")
        return [{"text": dict(m.content).get("text"), "received_time": m.received_time} for m in view.messages], view

    def _goal_via_pr06(self, state, dest_for_probe):
        cache_key = dest_for_probe
        if cache_key not in self.pr06_cache:
            action = ActionRef("officer", "a_reach_check", (("dest", dest_for_probe),), "current", Window(0, 10))
            proposal = EventProposal(event_id=f"pr06-probe-{dest_for_probe}", event_type="a_reach_check",
                actor="officer", participants=(("dest", dest_for_probe),), objects=("exog",), at=5,
                location=None, origin="decider")
            rec = self.engine.query_action(action, self.reach_rule, proposal, dependency=self.reach_dep,
                                           ledger=self.ledger)
            self.pr06_cache[cache_key] = rec
            if rec._pr06_query is not None:
                for r in rec._pr06_query.records:
                    if r not in self.pr06_records_store:
                        self.pr06_records_store.append(r)
        qrec = self.pr06_cache[cache_key]
        if qrec._pr06_query is None:
            return None, qrec
        assignment = self._pr06_assignment(state.world)
        hits = [r for r in qrec._pr06_query.records if self.engine.ctx.matches(r, assignment)]
        if len(hits) == 0:
            # 预算不足未探索到的赋值：未证返回 None，不当逻辑错误抛异常
            return None, qrec
        if len(hits) > 1:
            self.multi_hit_counter[0] += 1
            return None, qrec
        verdict = hits[0].outcome["verdict"]
        return (True if verdict == "valid" else (False if verdict == "rejected" else None)), qrec

    @staticmethod
    def _pr06_assignment(world):
        return {SHORT_AXIS_ADDR: world["short"], COPY_ADDR: world["copy"],
                APPR_ADDR: world["approved"], ARR_ADDR: world["arrival"]}

    def record_for(self, state):
        is_term = state.terminal
        t = state.t
        if not is_term:
            tryable, order_eff = self._offers(state)
            win = self._window(t)
            msgs, view = self._visible_messages(state, t)
            rtext = msgs[-1]["text"] if msgs else None
            archive = {}
            if self.cfg.include_t4_archive and not self.cfg.archive_on_demand:
                archive = {"reply_by_t4": self._archive_by_t4(state)}
            return {
                "key": self.key(state), "kind": "decision", "world_key": dict(state.world),
                "prefix": list(state.codes), "time": t, "decision_time": t,
                "subject": "officer", "actor": "officer", "controller": "officer",
                "tryable_actions": tryable, "order": order_eff, "window": win.to_dict(),
                "window_open": win.allows_start(t),
                "visible_experience": {"reply_visible": bool(msgs), "reply_text": rtext, "messages": msgs,
                                       "beliefs": {"known_short_village": rtext if rtext in VILLS else None}},
                "successors": _a_declared_successors(state.codes, t, self.cfg),
                "feedback": [], "resources": {}, "costs": [], "duty_changes": [],
                "archive": archive,
                "conditions": {"world": dict(state.world)}, "rule_version": "A-cand-v1",
            }
        init_stocks = {v: (10 if v == state.world["short"] else 20) for v in VILLS}
        dest = None
        for code in state.codes:
            if code.startswith("send:"):
                dest = code.split(":", 1)[1]
        dep_t = (t - 1) if dest is not None else t
        is_ship = dest is not None
        central_after = 10 if (is_ship and self.cfg.reuse_transport) else (0 if is_ship else 10)
        departed_stocks = dict(sorted(init_stocks.items()))
        departed = {"central": central_after, "in_transit": (10 if (is_ship and not self.cfg.corrupt_in_transit) else 0),
                    "stocks": departed_stocks}
        if is_ship and self.cfg.corrupt_in_transit:
            departed["in_transit"] = 0
        arrived_stocks = dict(init_stocks)
        if is_ship:
            arrived_stocks[dest] += 10
        arrived_stocks = dict(sorted(arrived_stocks.items()))
        arrived = {"central": central_after, "in_transit": 0, "stocks": arrived_stocks}
        transit_ledger = {"departed": departed, "arrived": arrived}

        def _tot(snap):
            return snap["central"] + snap["in_transit"] + sum(snap["stocks"].values())

        reached, _ = self._goal_via_pr06(state, dest if dest is not None else "none")
        msgs, _ = self._visible_messages(state, dep_t)
        rtext = msgs[-1]["text"] if msgs else None
        archive = {}
        if self.cfg.include_t4_archive and not self.cfg.archive_on_demand:
            archive = {"reply_by_t4": self._archive_by_t4(state)}
        return {
            "key": self.key(state), "kind": "terminal", "world_key": dict(state.world),
            "prefix": list(state.codes), "time": t, "decision_time": dep_t, "stage": "terminal",
            "subject": "environment", "actor": "environment", "controller": "environment",
            "tryable_actions": [], "order": [], "window": Window(dep_t, dep_t, True, True, 1, "departure").to_dict(),
            "window_open": False,
            "resources": arrived,
            "tick_totals": [_tot(departed), _tot(arrived)],
            "transit_ledger": transit_ledger,
            "reached_goal": reached,
            "visible_experience": {"reply_visible": bool(msgs), "reply_text": rtext, "messages": msgs, "beliefs": {}},
            "feedback": ([f"arrived:{dest}"] if is_ship else ["no-shipment"]),
            "costs": [], "duty_changes": [], "successors": [],
            "archive": archive,
            "conditions": {"world": dict(state.world)}, "rule_version": "A-cand-v1",
        }

    def _archive_by_t4(self, state):
        self.cfg.archive_counter[0] += 1
        if self.cfg.delete_reply or state.letter_text is None:
            return None
        _, view = self._visible_messages(state, 4)
        texts = [dict(m.content).get("text") for m in view.messages]
        return texts[-1] if texts else None


def _minimal_message_world():
    ev = Evidence(kind=EvidenceKind.EVENT, card_id="ev-t", rel="ev-t.md", digest="d", card_status="canon",
                  source_field="object", event_kind="move", when=1, when_sort=1, ordering=Ordering.WHEN_SORT)
    entities = {"officer": Entity("officer", "character", "officer", "card"),
                "approver": Entity("approver", "character", "approver", "card"),
                "dock": Entity("dock", "location", "dock", "card")}
    return WorldState(root=Path("<pr07-msg>"), entities=entities, timeline=(), attributes={}, existences={},
                      anomalies=(), unreadable=(), issues=())


def run_a_candidate(*, cfg: AConfig | None = None, prefix_budget=None, ledger: BudgetLedger | None = None,
                    combination_budget=None):
    """候选 A 场景展开。

    - `prefix_budget`：整次运行**跨 16 个世界共享**的前缀扩展上限（需要每世界上限时另用其他适配参数）。
    - `ledger` / `combination_budget`：跨全部世界共享的组合预算上限；未探索的终局 `reached_goal` 保留 `None`。
    """
    cfg = cfg if cfg is not None else AConfig()
    cfg.archive_counter[0] = 0
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(5)
    ctx = OpportunityContext("pr07-exp-A", runtime=rt,
                             rule_dependencies=[RuleDependency.from_event_rule(AReachRule(), complete=True)])
    ctx.add_variable(SHORT_AXIS_ADDR, Domain.enumeration(list(VILLS)))
    ctx.add_variable(COPY_ADDR, Domain.boolean())
    ctx.add_variable(APPR_ADDR, Domain.boolean())
    ctx.add_variable(ARR_ADDR, Domain.enumeration((2, 4)))
    scope_budget = ledger.budget if ledger is not None else combination_budget
    scope = AnalysisScope(history_ref="pr07-exp-A", subjects=("officer",), responders=("approver",),
        declared_actions=("a_reach_check",), horizon=5, observation_channels=("letter-reply",),
        rule_versions=(("a-reach-rule", 1),), repertoire_version="A-1", allowed_external=("letter-arrival",),
        concerns=("reached_goal", "resources"), combination_budget=scope_budget,
        prefix_budget=prefix_budget)
    engine = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(AReachRule(),), ledger=ledger,
                               binding=ProposalBinding(non_identity_proposal_fields=("exog",)))
    use_ledger = ledger if ledger is not None else engine.ledger
    reach_dep = RuleDependency.from_event_rule(AReachRule(), complete=True, extra_addresses=(SHORT_AXIS_ADDR,))
    pr06_records = []
    cache = {}
    multi_hit_counter = [0]
    shared_prefix_budget = PrefixBudget(prefix_budget) if prefix_budget is not None else None

    dec_all, term_all = [], []
    coverage_reports = []
    expansions = []
    for w in cand_a_worlds():
        adapter = AScenarioAdapter(w, cfg, engine, cache, AReachRule(), reach_dep, use_ledger, pr06_records,
                                   multi_hit_counter=multi_hit_counter)
        ex = expand_prefix_tree(adapter, prefix_budget=shared_prefix_budget)
        expansions.append(ex)
        for rec in ex.records:
            if rec["kind"] == "decision":
                dec_all.append(rec)
            else:
                term_all.append(rec)
        coverage_reports.append({"expanded": ex.expanded_count, "next_calls": ex.next_calls,
                                 "unverified": ex.unverified_count, "complete": ex.complete})

    def get_archive(record_key_or_rec):
        for rec in term_all + dec_all:
            if rec["key"] == target_key(record_key_or_rec) or rec is record_key_or_rec:
                codes = tuple(rec["prefix"])
                w = rec["world_key"]
                is_apply = bool(codes and codes[0] == "apply")
                sched = (2 if cfg.early_reply else w["arrival"]) if is_apply and not cfg.delete_reply else None
                text = cand_reply_text(w, cfg.swap_names) if sched is not None else None
                st = _AState(w, codes, rec["time"], rec["kind"] == "terminal", sched, text)
                ad = AScenarioAdapter(w, cfg, engine, cache, AReachRule(), reach_dep, use_ledger, pr06_records)
                return {"reply_by_t4": ad._archive_by_t4(st)}
        return None

    def target_key(x):
        return x if isinstance(x, str) else x["key"]

    full_assignments = [{SHORT_AXIS_ADDR: w["short"], COPY_ADDR: w["copy"], APPR_ADDR: w["approved"], ARR_ADDR: w["arrival"]}
                        for w in cand_a_worlds()]
    illegal_assignments = [{SHORT_AXIS_ADDR: "qinghe", COPY_ADDR: "not-bool", APPR_ADDR: True, ARR_ADDR: 2}]

    # 局部覆盖：已生成的条件记录无重复覆盖（每个赋值至多命中 1 条）、无孤儿记录、非法赋值 0 命中，
    # 且凡是标记 complete 的子查询完整覆盖全部 16 个赋值。
    local_cov_ok = True
    local_details = []
    for q in cache.values():
        if q._pr06_query is None or not q._pr06_query.records:
            continue
        recs = q._pr06_query.records
        q_local_ok = True
        for a in full_assignments:
            h = sum(1 for r in recs if ctx.matches(r, a))
            if h > 1 or (q.completion == "complete" and h != 1):
                q_local_ok = False
        for bad in illegal_assignments:
            bh = sum(1 for r in recs if ctx.matches(r, bad))
            if bh != 0:
                q_local_ok = False
        for r in recs:
            if not any(ctx.matches(r, a) for a in full_assignments):
                q_local_ok = False
        if not q_local_ok:
            local_cov_ok = False
        local_details.append({"dest_query": q.action.param("dest"), "completion": q.completion, "local_ok": q_local_ok})

    none_reached = sum(1 for r in term_all if r["reached_goal"] is None)
    unexpanded_branches = sum(ex.unverified_count for ex in expansions)
    prefixes_complete = all(ex.complete for ex in expansions) and not any(c["unverified"] for c in coverage_reports)
    task_complete = (prefixes_complete and none_reached == 0 and len(term_all) == 160
                     and multi_hit_counter[0] == 0 and local_cov_ok)
    cov_ok = bool(local_cov_ok and task_complete)
    summary = {
        "pr06_unique_records": len(pr06_records),
        "pr06_evaluations": use_ledger.counters["event_evaluations"],
        "pr06_combination_enumerations": use_ledger.counters["combination_enumerations"],
        "global_constraint_checks": use_ledger.counters["global_constraint_checks"],
        "variable_reads": use_ledger.counters["variable_reads"],
        "pr06_ledger": use_ledger.to_dict(),
        "coverage_ok": cov_ok, "local_coverage_ok": local_cov_ok,
        "task_coverage_complete": task_complete,
        "reached_goal_none_count": none_reached,
        "unexpanded_prefix_branches": unexpanded_branches,
        "multi_hit_count": multi_hit_counter[0],
        "local_details": local_details,
        "coverage_mismatches": [],
        "pr06_cache_queries": tuple(cache.values()),
        "expansions": tuple(expansions),
        "unexpanded_match": a_unexpanded_match,
        "archive_counter": cfg.archive_counter,
        "archive_eval_calls": cfg.archive_counter[0],
        "prefix_budget_shared": shared_prefix_budget.to_dict() if shared_prefix_budget is not None else None,
    }
    return dec_all, term_all, get_archive, summary, coverage_reports


# ---- R7：真正的条件前缀延迟展开（不按 16 个世界逐一展开决策记录） ----

class _AStepNoHiddenRule(EventRule):
    rule_id = "a-step-nohidden"
    version = 1
    event_type = "a_step_nohidden"
    read_axes = ()
    write_axes = ("goal_flag",)
    input_spec = "不读取隐藏外生属性的机会步骤规则"

    def check_inputs(self, proposal):
        return (version_condition(proposal, self.version),)

    def preconditions(self, proposal, world):
        return (ConditionResult("step_declared", Status.TRUE, detail="菜单由场景声明，无需读隐藏变量"),)

    def effects(self, proposal, world):
        return (EffectSpec("goal_flag", "exog", "ok"),)


class _AStepArrivalOnlyRule(EventRule):
    rule_id = "a-step-arrival-only"
    version = 1
    event_type = "a_step_arrival_only"
    read_axes = ("reply_arrival",)
    write_axes = ("goal_flag",)
    input_spec = "只读取回信到达时刻（用于迟信分支判定，不读信件内容）"

    def check_inputs(self, proposal):
        return (version_condition(proposal, self.version),)

    def preconditions(self, proposal, world):
        arr = world.effective("reply_arrival", "exog").value
        return (ConditionResult("arrival_known_domain", Status.TRUE if arr in (2, 4) else Status.FALSE,
                                detail=f"reply_arrival={arr}"),)

    def effects(self, proposal, world):
        return (EffectSpec("goal_flag", "exog", "ok"),)


class _AStepReplyContentRule(EventRule):
    rule_id = "a-step-reply-content"
    version = 1
    event_type = "a_step_reply_content"
    read_axes = ("reply_arrival", "has_copy", "approved", "short_village")
    write_axes = ("goal_flag",)
    input_spec = "回信已到达分支：读取回信内容依赖的审批/副本/缺粮村变量"

    def check_inputs(self, proposal):
        return (version_condition(proposal, self.version),)

    def preconditions(self, proposal, world):
        arr = world.effective("reply_arrival", "exog").value
        cp = world.effective("has_copy", "exog").value
        ap = world.effective("approved", "exog").value
        sh = world.effective("short_village", "exog").value
        ok = arr in (2, 4) and isinstance(cp, bool) and isinstance(ap, bool) and sh in VILLS
        return (ConditionResult("reply_content_domain_ok", Status.TRUE if ok else Status.FALSE,
                                detail=f"arr={arr},cp={cp},ap={ap},sh={sh}"),)

    def effects(self, proposal, world):
        return (EffectSpec("goal_flag", "exog", "ok"),)


def _branch_visible_reply(t, mode, vals, cfg):
    """用真实 PR04 投递生成决策时点可见消息；迟信/无信模式不计算也不投递信件文本。"""
    if mode == "early-visible" and not cfg.delete_reply:
        letter_sched = 2
        letter_text = cand_reply_text({"short": vals["short_village"], "copy": vals["has_copy"],
                                       "approved": vals["approved"]}, cfg.swap_names)
    else:
        letter_sched, letter_text = None, None
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(1)
    c = CognitionEngine(rt)
    if letter_sched is not None and letter_text is not None:
        c.send_message(message_id=f"br-{abs(hash((t, letter_text))) % 100000000}",
                       sender="approver", receiver="officer", text=letter_text,
                       deliver_at=letter_sched, sent_time=1)
    for tick in range(2, int(t) + 1):
        rt.advance_clock(tick)
        c.deliver_due()
    view = c.view_for("officer")
    msgs = [{"text": dict(m.content).get("text"), "received_time": m.received_time} for m in view.messages]
    rtext = msgs[-1]["text"] if msgs else None
    return {"reply_visible": bool(msgs), "reply_text": rtext, "messages": msgs,
            "beliefs": {"known_short_village": rtext if rtext in VILLS else None}}


def run_a_lazy_decision_prefixes(*, cfg: AConfig | None = None, ledger: BudgetLedger | None = None,
                                 erase_apply_option: bool = False):
    """R7 条件前缀延迟展开：只为 5 个可达决策前缀构造 7 组条件分支，不枚举 16 个完整世界生成决策。

    分支条件由 PR06 `ConditionRecord` 承载；分支内已固定的外生变量以 `Domain.single` 声明，
    未决变量用原有限值域；步骤规则的 `read_axes` 精确限定该分支允许读取的隐藏属性。
    返回 `(cond_records, meta_by_id, summary)`：
    - `cond_records`：纯 JSON 可序列化的条件决策记录列表；
    - `meta_by_id`：每个 `cond_id` 对应的 `(branch_ctx, pr06_condition_record)`，供 `ctx.matches` 核对。
    """
    cfg = cfg if cfg is not None else AConfig()
    if erase_apply_option:
        cfg = replace(cfg, delete_t1_apply=True)
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(5)

    branch_specs = [
        # (prefix, time, fixed_domains, rule, visible_mode)
        ((), 1, {}, _AStepNoHiddenRule(), "none"),
        (("apply",), 2, {ARR_ADDR: 4}, _AStepArrivalOnlyRule(), "late-none"),
        (("apply",), 2, {ARR_ADDR: 2}, _AStepReplyContentRule(), "early-visible"),
        (("wait",), 2, {}, _AStepNoHiddenRule(), "none"),
        (("apply", "defer"), 3, {ARR_ADDR: 4}, _AStepArrivalOnlyRule(), "late-none"),
        (("apply", "defer"), 3, {ARR_ADDR: 2}, _AStepReplyContentRule(), "early-visible"),
        (("wait", "defer"), 3, {}, _AStepNoHiddenRule(), "none"),
    ]
    base_domains = {
        SHORT_AXIS_ADDR: Domain.enumeration(list(VILLS)),
        COPY_ADDR: Domain.boolean(),
        APPR_ADDR: Domain.boolean(),
        ARR_ADDR: Domain.enumeration((2, 4)),
    }
    cond_records = []
    meta_by_id = {}
    tot_evals = 0
    tot_combos = 0
    tot_reads_metric = 0
    unverified_branches = 0

    for b_idx, (prefix, t, fixed_domains, rule, vis_mode) in enumerate(branch_specs):
        bctx = OpportunityContext("pr07-exp-A-cond", runtime=rt, origin_id="base")
        for addr, dom in base_domains.items():
            bctx.add_variable(addr, Domain.single(fixed_domains[addr]) if addr in fixed_domains else dom)
        dep = RuleDependency.from_event_rule(rule, complete=True)
        win = _a_window_for(t, cfg)
        scope = AnalysisScope(history_ref="pr07-exp-A-cond", subjects=("officer",), responders=("approver",),
            declared_actions=(rule.event_type,), horizon=5, observation_channels=("letter-reply",),
            rule_versions=((rule.rule_id, rule.version),), repertoire_version="A-lazy-cond-1",
            allowed_external=(), concerns=("tryable_actions",), combination_budget=None)
        eng = OpportunityEngine(scope=scope, ctx=bctx, event_rules=(rule,),
                                binding=ProposalBinding(non_identity_proposal_fields=("exog",)))
        action = ActionRef("officer", rule.event_type, (), "current", win)
        proposal = EventProposal(event_id=f"cond-b{b_idx}", event_type=rule.event_type, actor="officer",
                                 participants=(), objects=("exog",), at=5, location=None, origin="decider")
        qrec = eng.query_action(action, rule, proposal, dependency=dep, ledger=ledger)
        m = qrec.metrics
        tot_evals += int(m.get("event_evaluations", 0))
        tot_combos += int(m.get("combination_enumerations", 0))
        tot_reads_metric += int(m.get("variable_reads", 0))

        tryable, order_eff, _ = _a_offers_for(t, cfg)

        records_here = list(qrec._pr06_query.records) if qrec._pr06_query is not None else []
        if not records_here:
            unverified_branches += 1
        for cr in records_here:
            fixed_plain = cr.to_dict()["fixed"]
            vals = {a.attribute: fixed_domains.get(a, None) for a in base_domains}
            for a in base_domains:
                if a.key() in fixed_plain:
                    vals[a.attribute] = fixed_plain[a.key()]
            ve = _branch_visible_reply(t, vis_mode, vals, cfg)
            cond_id = f"cond-{len(cond_records):03d}"
            read_axes = sorted({r[0] for r in cr.outcome.get("reads", ())})
            rec = {
                "cond_id": cond_id, "kind": "conditional_decision",
                "prefix": list(prefix), "time": t, "decision_time": t,
                "subject": "officer", "actor": "officer", "controller": "officer",
                "tryable_actions": list(tryable), "order": list(order_eff),
                "window": win.to_dict(), "window_open": win.allows_start(t),
                "visible_experience": ve,
                "condition_values": {k: fixed_plain[k] for k in sorted(fixed_plain)},
                "branch_fixed_keys": sorted(a.key() for a in fixed_domains),
                "read_axes": read_axes,
                "expanded_addresses": [a.key() for a in qrec._pr06_query.expanded_addresses],
                "successors": [], "feedback": [], "resources": {}, "costs": [],
                "archive": {}, "source": "pr06-lazy-conditional+scenario-adapter",
                "conditions": {"branch_fixed": {k: fixed_plain[k] for k in fixed_plain if k in {a.key() for a in fixed_domains}}},
                "rule_version": "A-lazy-cond-1",
            }
            cond_records.append(rec)
            meta_by_id[cond_id] = (bctx, cr)

    by_prefix = {}
    for r in cond_records:
        by_prefix.setdefault(tuple(r["prefix"]), []).append(r["cond_id"])
    decision_prefix_set = set(A_DECISION_PREFIXES)
    for r in cond_records:
        p = tuple(r["prefix"])
        succ_ids = []
        for a in r["tryable_actions"]:
            cp = p + (a,)
            if cp in decision_prefix_set:
                succ_ids.extend(by_prefix.get(cp, ()))
        r["successors"] = sorted(set(succ_ids))

    summary = {
        "conditional_records": len(cond_records),
        "branch_contexts": len(branch_specs),
        "pr06_event_evaluations": tot_evals,
        "pr06_combination_enumerations": tot_combos,
        "pr06_variable_reads": tot_reads_metric,
        "unverified_branches": unverified_branches,
        "boundary": "pr06-lazy-conditional+scenario-adapter",
    }
    return cond_records, meta_by_id, summary


# ---- 实验 B 候选适配器（使用真实 PR04 SubjectView） ----

def _b_runtime(clock):
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(clock)
    return rt


def _msg_receipts(view):
    return [{"delivered_to": view.subject_id, "text": dict(m.content).get("text"),
             "sent_time": m.sent_time, "received_time": m.received_time} for m in view.messages]


def _b_candidate_view(w, path_codes, kind, *, leak_no_check=False,
                      msg_sent_time=None, msg_receiver=None, msg_text=None):
    c = CognitionEngine(_b_runtime(1))
    reg_val = "registered" if w["registered"] else "unregistered"
    c.grant_initial("jia", [BeliefClaim("seal_compensation", "guild", "yes", fact_time=1)], at_time=1,
                    visible_origin="初始信念")
    c.grant_initial("yi", [BeliefClaim("seal_compensation", "guild", "yes", fact_time=1)], at_time=1,
                    visible_origin="初始信念")
    if path_codes and path_codes[0] == "check":
        c.grant_initial("jia", [BeliefClaim("registration", "guild", reg_val, fact_time=1)], at_time=1,
                        visible_origin="查簿")
    if leak_no_check and kind == "decision" and path_codes and path_codes[0] == "no_check":
        c.grant_initial("jia", [BeliefClaim("registration", "guild", reg_val, fact_time=1)], at_time=1,
                        visible_origin="泄露登记")
    if kind == "approval_decision":
        cc = CognitionEngine(_b_runtime(2))
        cc.grant_initial("clerk", [BeliefClaim("seal_compensation", "guild", "yes", fact_time=1)], at_time=1)
        cc.grant_initial("clerk", [BeliefClaim("receipt_valid", "guild", "yes", fact_time=2)], at_time=2)
        cc.grant_initial("clerk", [BeliefClaim("registration", "guild", "unregistered", fact_time=2)], at_time=2,
                         visible_origin="登记簿未登记且收据有效")
        v = cc.view_for("clerk")
        return v, {"beliefs": {f"{g.axis}:{g.subject}": v.current_value(g.axis, g.subject) for g in v.beliefs}, "messages": []}
    if kind == "terminal":
        # 先推进到 T3 完成赔付结算，再按结算结果发信，T4 投递给甲；乙不收消息
        for tick in (2, 3):
            c.runtime.advance_clock(tick)
            c.deliver_due()
        payout = _b_terminal_payout(w, path_codes)
        sent_time = 3 if msg_sent_time is None else msg_sent_time
        receiver = "jia" if msg_receiver is None else msg_receiver
        text = f"赔付{payout}" if msg_text is None else msg_text
        c.send_message(message_id=f"t4-{abs(hash(canonical((w, path_codes, receiver, sent_time, text)))) % 100000000}",
                       sender="clerk", receiver=receiver, text=text, deliver_at=4, sent_time=sent_time)
        c.runtime.advance_clock(4)
        c.deliver_due()
        v = c.view_for("jia")
        yi_v = c.view_for("yi")
        yi_beliefs = {f"{g.axis}:{g.subject}": yi_v.current_value(g.axis, g.subject) for g in yi_v.beliefs}
        proj = {"beliefs": {f"{g.axis}:{g.subject}": v.current_value(g.axis, g.subject) for g in v.beliefs},
                "messages": []}
        proj["_delivery"] = _msg_receipts(v)
        proj["_yi_messages"] = _msg_receipts(yi_v)
        proj["_yi_beliefs"] = yi_beliefs
        proj["_yi_belief_count"] = len(yi_v.beliefs)
        proj["_yi_msg_count"] = len(yi_v.messages)
        return v, proj
    v = c.view_for("jia")
    proj = {"beliefs": {f"{g.axis}:{g.subject}": v.current_value(g.axis, g.subject) for g in v.beliefs},
            "messages": [{"received_time": m.received_time} for m in v.messages]}
    return v, proj


def _b_terminal_payout(w, prefix_codes):
    orig_reg = w["registered"]
    approved = ("apply" in prefix_codes) and ("approve" in prefix_codes)
    reg_at_t3 = orig_reg or approved
    return 1 if reg_at_t3 else 0


def candidate_b(*, approval_controller_override=None, leak_no_check=False, archive_only_fault=False,
                msg_sent_time_override=None, msg_receiver_override=None, msg_text_override=None):
    decisions, terminals = [], []
    for w in ({"registered": True}, {"registered": False}):
        wk = "reg" if w["registered"] else "unreg"

        def make_dec(key, t1_code, t, stage, kind, actor, controller, perm_auth, tryable, prefix_codes, visible_proj):
            return {
                "key": key, "kind": kind, "world_key": dict(w), "stage": stage, "time": t,
                "subject": actor, "actor": actor, "controller": controller, "permission_authority": perm_auth,
                "prefix": list(prefix_codes), "tryable_actions": list(tryable), "order": list(tryable),
                "window": {"start": t, "end": t}, "window_open": True,
                "visible_experience": visible_proj, "successors": [],
                "feedback": [], "resources": {}, "costs": [], "duty_changes": [], "archive": {},
                "conditions": {"world": dict(w)}, "rule_version": "B-cand-v1",
            }

        decisions.append(make_dec(f"{wk}|T1", None, 1, "T1", "decision", "jia", "jia", "jia",
                                  ("check", "no_check"), (), _b_candidate_view(w, (), "decision")[1]))
        for t1 in ("check", "no_check"):
            _, proj = _b_candidate_view(w, (t1,), "decision", leak_no_check=leak_no_check)
            decisions.append(make_dec(f"{wk}|{t1}|T2", t1, 2, "T2", "decision", "jia", "jia", "clerk",
                                      ("apply", "giveup"), (t1,), proj))
            if not w["registered"]:
                _, aproj = _b_candidate_view(w, (t1, "apply"), "approval_decision")
                ctrl = approval_controller_override if approval_controller_override is not None else "clerk"
                decisions.append(make_dec(f"{wk}|{t1}|apply|APPROVAL", t1, 2, "approval", "approval_decision",
                                          "clerk", ctrl, "clerk",
                                          ("approve", "reject"), (t1, "apply"), aproj))
        term_specs = []
        for t1 in ("check", "no_check"):
            term_specs.append(((t1, "giveup"), "giveup", None))
            if w["registered"]:
                term_specs.append(((t1, "apply"), "already", None))
            else:
                term_specs.append(((t1, "apply", "approve"), "choice", "approve"))
                term_specs.append(((t1, "apply", "reject"), "choice", "reject"))
        for prefix, kind_code, choice in term_specs:
            wk2 = "reg" if w["registered"] else "unreg"
            t1 = prefix[0]
            suffix = "giveup" if kind_code == "giveup" else ("apply-already" if kind_code == "already" else f"apply|{choice}")
            key = f"{wk2}|{t1}|{suffix}|T4"
            payout = _b_terminal_payout(w, prefix)
            reg_after = payout == 1
            st = {"registered_at_t3": reg_after, "payout": payout, "public_fund": 1 - payout, "jia_gain": payout}
            _, raw_proj = _b_candidate_view(w, prefix, "terminal",
                                            msg_sent_time=msg_sent_time_override,
                                            msg_receiver=msg_receiver_override,
                                            msg_text=msg_text_override)
            proj = {"beliefs": dict(raw_proj["beliefs"]), "messages": []}
            arc = {"t4_jia_notice": payout, "mutated": bool(archive_only_fault)}
            terminals.append({
                "key": key, "kind": "terminal", "world_key": dict(w), "stage": "terminal", "time": 4,
                "subject": "jia", "actor": "environment", "controller": "environment",
                "prefix": list(prefix), "tryable_actions": [], "order": [], "window": {}, "window_open": False,
                "visible_experience": proj, "successors": [], "feedback": [payout], "resources": st,
                "delivery": raw_proj["_delivery"], "yi_messages": raw_proj["_yi_messages"],
                "yi_beliefs": raw_proj["_yi_beliefs"],
                "costs": [], "duty_changes": [], "archive": arc,
                "conditions": {"world": dict(w)}, "rule_version": "B-cand-v1",
            })
    for rec in decisions:
        p = tuple(rec["prefix"])
        rec["successors"] = sorted([list(o["prefix"]) for o in decisions + terminals
                                    if o["world_key"] == rec["world_key"] and len(o["prefix"]) == len(p) + 1
                                    and tuple(o["prefix"][:len(p)]) == p], key=canonical)
    return decisions, terminals


# ---- R6 / R7 实验支撑函数（不导入独立参照模块） ----

def project_a_lazy_decisions_for_worlds(cond_records, meta_by_id, worlds=None):
    """把条件决策记录按 ctx.matches 投影到每个完整赋值×可达前缀上（仅用于验证，不用于生成）。"""
    worlds = list(worlds) if worlds is not None else cand_a_worlds()
    cond_by_id = {r["cond_id"]: r for r in cond_records}
    decision_prefix_set = set(A_DECISION_PREFIXES)
    projected = []
    all_unique_hits = True
    for w in worlds:
        assignment = AScenarioAdapter._pr06_assignment(w)
        for p in A_DECISION_PREFIXES:
            bucket = [r for r in cond_records if tuple(r["prefix"]) == p]
            hits = [r for r in bucket if meta_by_id[r["cond_id"]][0].matches(meta_by_id[r["cond_id"]][1], assignment)]
            if len(hits) != 1:
                all_unique_hits = False
            if not hits:
                continue
            cr = hits[0]
            succs = []
            for sid in cr["successors"]:
                child = cond_by_id.get(sid)
                if child is None:
                    continue
                cctx, cpr = meta_by_id[sid]
                if tuple(child["prefix"]) in decision_prefix_set and cctx.matches(cpr, assignment):
                    succs.append(list(child["prefix"]))
            projected.append({
                "key": f"{canonical(w)}|{canonical(list(p))}", "world_key": dict(w), "prefix": list(p),
                "kind": "decision", "time": cr["time"], "subject": cr["subject"], "actor": cr["actor"],
                "controller": cr["controller"], "tryable_actions": list(cr["tryable_actions"]),
                "order": list(cr["order"]), "visible_experience": cr["visible_experience"],
                "window": dict(cr["window"]), "window_open": cr["window_open"],
                "successors": sorted(succs, key=canonical), "conditions": {"world": dict(w)},
                "rule_version": "A-lazy-cond-1",
            })
    full_assignments = [AScenarioAdapter._pr06_assignment(w) for w in worlds]
    illegal_assignments = [
        {SHORT_AXIS_ADDR: "nowhere-village", COPY_ADDR: True, APPR_ADDR: True, ARR_ADDR: 2},
        {SHORT_AXIS_ADDR: "qinghe", COPY_ADDR: "not-bool", APPR_ADDR: True, ARR_ADDR: 2},
        {SHORT_AXIS_ADDR: "qinghe", COPY_ADDR: True, APPR_ADDR: True, ARR_ADDR: 3},
    ]
    per_prefix_cov = {}
    for p in A_DECISION_PREFIXES:
        bucket = [r for r in cond_records if tuple(r["prefix"]) == p]
        cv = verify_condition_coverage(
            bucket, full_assignments, incompatible_worlds=illegal_assignments,
            matches_fn=lambda rec, a: meta_by_id[rec["cond_id"]][0].matches(meta_by_id[rec["cond_id"]][1], a),
            label_of=lambda a, p=p: f"prefix={list(p)} short={a[SHORT_AXIS_ADDR]} arrival={a[ARR_ADDR]}")
        per_prefix_cov[str(p)] = cv
    all_cov_ok = all(c.ok for c in per_prefix_cov.values())
    return projected, {
        "all_unique_hits": all_unique_hits and all_cov_ok,
        "per_prefix_coverage": per_prefix_cov,
        "world_prefix_pairs": len(projected),
    }


def build_a_target_cost_rows():
    """R6 同任务成本表：同一 AReachRule、4 个二值变量、3 个目标（青河/白石/不发）。

    每目标分别运行 PR06 `full_expansion_baseline` 与 `evaluate_event`，并从真实逐世界求值与
    真实 `ctx.matches` 统计存储对象字节、去重记录、重建索引字节与变量读取次数。
    """
    from itertools import product
    rule = AReachRule()
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(5)
    base_doms = {
        SHORT_AXIS_ADDR: Domain.enumeration(list(VILLS)),
        COPY_ADDR: Domain.boolean(),
        APPR_ADDR: Domain.boolean(),
        ARR_ADDR: Domain.enumeration((2, 4)),
    }
    addrs = list(base_doms)

    def fresh_ctx():
        ctx = OpportunityContext("pr07-r6-cost", runtime=rt)
        for a, d in base_doms.items():
            ctx.add_variable(a, d)
        return ctx

    assignments = [dict(zip(addrs, combo)) for combo in product(*(base_doms[a].values for a in addrs))]

    def sb(obj):
        return len(json.dumps(obj, ensure_ascii=False, sort_keys=True).encode("utf-8"))

    def plain_a(a):
        return {k.key(): v for k, v in a.items()}

    def independent_ok(a, target):
        return target != "none" and a[SHORT_AXIS_ADDR] == target

    per_target = []
    for target in ("qinghe", "baishi", "none"):
        prop = EventProposal(event_id=f"r6-{target}", event_type="a_reach_check", actor="officer",
                             participants=(("dest", target),), objects=("exog",), at=5, location=None, origin="decider")
        bctx = fresh_ctx()
        baseline = bctx.full_expansion_baseline(rule, prop)
        eager_objs = []
        eager_reads = 0
        for a in assignments:
            reads = []
            outcome = bctx._event_outcome(rule, prop, a, False, None, reads)
            eager_reads += len(reads)
            eager_objs.append({"assignment": plain_a(a), "outcome": outcome})

        dedup_keys = []
        dedup_outcomes = []
        eager_index = []
        for item in eager_objs:
            ck = canonical(item["outcome"])
            if ck not in dedup_keys:
                dedup_keys.append(ck)
                dedup_outcomes.append(item["outcome"])
            eager_index.append({"assignment": item["assignment"], "outcome_index": dedup_keys.index(ck)})

        lctx = fresh_ctx()
        q = lctx.evaluate_event(rule, prop, dependency=RuleDependency.from_event_rule(rule, complete=True))
        lazy_objs = [r.to_dict() for r in q.records]
        lazy_index = []
        lazy_judge_ok = 0
        for a in assignments:
            hits = [i for i, r in enumerate(q.records) if lctx.matches(r, a)]
            lazy_index.append({"assignment": plain_a(a), "record_index": hits[0] if len(hits) == 1 else None})
            if len(hits) == 1 and (q.records[hits[0]].outcome["verdict"] == "valid") == independent_ok(a, target):
                lazy_judge_ok += 1
        eager_judge_ok = sum(1 for item in eager_objs
                             if (item["outcome"]["verdict"] == "valid") == independent_ok_dict(item["assignment"], target))

        per_target.append({
            "target": target,
            "full": {
                "queries": baseline.evaluation_calls, "event_evaluations": baseline.evaluation_calls,
                "combination_enumerations": len(assignments), "variable_reads": eager_reads,
                "stored_objects": len(eager_objs), "serialized_bytes": sb(eager_objs),
                "world_index_bytes": 0, "judgment_ok": eager_judge_ok,
            },
            "dedup": {
                "queries": baseline.evaluation_calls, "event_evaluations": baseline.evaluation_calls,
                "combination_enumerations": len(assignments), "variable_reads": eager_reads,
                "stored_objects": len(dedup_outcomes), "serialized_bytes": sb(dedup_outcomes),
                "world_index_bytes": sb(eager_index), "judgment_ok": eager_judge_ok,
            },
            "lazy": {
                "queries": 1, "event_evaluations": q.event_evaluations,
                "combination_enumerations": q.combination_enumerations, "variable_reads": q.variable_reads,
                "stored_objects": len(lazy_objs), "serialized_bytes": sb(lazy_objs),
                "world_index_bytes": sb(lazy_index), "judgment_ok": lazy_judge_ok,
            },
            "baseline_report": {"complete_worlds": baseline.complete_worlds,
                                "compatible_worlds": baseline.compatible_worlds,
                                "dedup_count": baseline.dedup_count,
                                "evaluation_calls": baseline.evaluation_calls},
            "lazy_coverage_complete": q.coverage_complete,
            "eager_dedup_matches_baseline": baseline.dedup_count == len(dedup_outcomes),
            "_objects_check": {
                "full_bytes_recalc": sb(eager_objs),
                "dedup_bytes_recalc": sb(dedup_outcomes),
                "lazy_bytes_recalc": sb(lazy_objs),
            },
        })
    totals = {}
    for mode in ("full", "dedup", "lazy"):
        totals[mode] = {
            "event_evaluations": sum(t[mode]["event_evaluations"] for t in per_target),
            "combination_enumerations": sum(t[mode]["combination_enumerations"] for t in per_target),
            "variable_reads": sum(t[mode]["variable_reads"] for t in per_target),
            "stored_objects": sum(t[mode]["stored_objects"] for t in per_target),
            "serialized_bytes": sum(t[mode]["serialized_bytes"] for t in per_target),
            "world_index_bytes": sum(t[mode]["world_index_bytes"] for t in per_target),
            "judgment_ok": sum(t[mode]["judgment_ok"] for t in per_target),
        }
    return per_target, totals


def independent_ok_dict(plain_assignment, target):
    return plain_assignment.get(SHORT_AXIS_ADDR.key()) == target and target != "none"


def project_reachable_a_lazy_decisions(cond_records, meta_by_id, worlds=None):
    """分别计算条件赋值覆盖、从根沿 `successors` 的图可达性，并只投影图可达子集的世界×前缀记录。"""
    by_id = {r["cond_id"]: r for r in cond_records}
    queue = [r["cond_id"] for r in cond_records if tuple(r["prefix"]) == ()]
    seen = set(queue)
    while queue:
        cid = queue.pop(0)
        for sid in by_id[cid]["successors"]:
            if sid in by_id and sid not in seen:
                seen.add(sid)
                queue.append(sid)
    reachable = [r for r in cond_records if r["cond_id"] in seen]
    worlds = list(worlds) if worlds is not None else cand_a_worlds()

    full_assignments = [AScenarioAdapter._pr06_assignment(w) for w in worlds]
    illegal = [
        {SHORT_AXIS_ADDR: "nowhere-village", COPY_ADDR: True, APPR_ADDR: True, ARR_ADDR: 2},
        {SHORT_AXIS_ADDR: "qinghe", COPY_ADDR: "not-bool", APPR_ADDR: True, ARR_ADDR: 2},
    ]

    def _cov_ok(pool):
        oks = []
        for p in A_DECISION_PREFIXES:
            bucket = [r for r in pool if tuple(r["prefix"]) == p]
            cv = verify_condition_coverage(
                bucket, full_assignments, incompatible_worlds=illegal,
                matches_fn=lambda rec, a: meta_by_id[rec["cond_id"]][0].matches(meta_by_id[rec["cond_id"]][1], a),
                label_of=lambda a, p=p: f"prefix={list(p)} short={a[SHORT_AXIS_ADDR]}")
            oks.append(cv.ok)
        return all(oks)

    all_cov = _cov_ok(cond_records)
    reach_cov = _cov_ok(reachable)
    decision_prefix_set = set(A_DECISION_PREFIXES)
    projected = []
    unique_ok = True
    for w in worlds:
        a = AScenarioAdapter._pr06_assignment(w)
        for p in A_DECISION_PREFIXES:
            hits = [r for r in reachable
                    if tuple(r["prefix"]) == p and meta_by_id[r["cond_id"]][0].matches(meta_by_id[r["cond_id"]][1], a)]
            if len(hits) > 1:
                unique_ok = False
            for cr in hits[:1]:
                succs = []
                for sid in cr["successors"]:
                    if sid in seen and sid in by_id:
                        child = by_id[sid]
                        if tuple(child["prefix"]) in decision_prefix_set and meta_by_id[sid][0].matches(meta_by_id[sid][1], a):
                            succs.append(list(child["prefix"]))
                projected.append({
                    "key": f"{canonical(w)}|{canonical(list(p))}", "world_key": dict(w), "prefix": list(p),
                    "kind": "decision", "time": cr["time"], "subject": cr["subject"], "actor": cr["actor"],
                    "controller": cr["controller"], "tryable_actions": list(cr["tryable_actions"]),
                    "order": list(cr["order"]), "visible_experience": cr["visible_experience"],
                    "window": dict(cr["window"]), "window_open": cr["window_open"],
                    "successors": sorted(succs, key=canonical), "conditions": {"world": dict(w)},
                    "rule_version": "A-lazy-cond-1",
                })
    info = {
        "total_cond_records": len(cond_records),
        "reachable_cond_count": len(reachable),
        "unreachable_cond_count": len(cond_records) - len(reachable),
        "all_records_assignment_cov": all_cov,
        "reachable_assignment_cov": reach_cov,
        "reachable_proj_unique": unique_ok,
        "reachable_world_prefix_pairs": len(projected),
    }
    return projected, info
