"""PR07 实验与变异测试的候选管线：走 PR07 内核 + PR03 规则验证 + PR04 真实视图/投递 + PR06 延迟展开。

本模块不导入 opportunity_reference，候选记录由独立场景适配器与内核接口生成。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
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
    ActionRef, Window, AnalysisScope, BudgetLedger, OpportunityContext, OpportunityEngine,
    KnownMethod, build_subject_input, subjective_perspective, subjective_perspective as _sp,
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


class _AState:
    __slots__ = ("world", "codes", "t", "terminal", "letter_sched", "letter_text")

    def __init__(self, world, codes, t, terminal, letter_sched, letter_text):
        self.world = world
        self.codes = tuple(codes)
        self.t = t
        self.terminal = terminal
        self.letter_sched = letter_sched
        self.letter_text = letter_text


class AScenarioAdapter:
    """有限决策树适配器（标为 scenario-adapter 边界）：提供有限场景下一步规则、资源账与回应表。"""

    boundary = "scenario-adapter"

    def __init__(self, world, cfg: AConfig, engine: OpportunityEngine, pr06_cache: dict,
                 reach_rule: AReachRule, reach_dep: RuleDependency, ledger: BudgetLedger,
                 pr06_records_store: list, *, prefix_budget=None):
        self.w = world
        self.cfg = cfg
        self.engine = engine
        self.pr06_cache = pr06_cache
        self.reach_rule = reach_rule
        self.reach_dep = reach_dep
        self.ledger = ledger
        self.pr06_records_store = pr06_records_store

    def roots(self):
        return [_AState(self.w, (), 1, False, None, None)]

    def key(self, state):
        return f"{canonical(self.w)}|{canonical(list(state.codes))}"

    def _window(self, t):
        if t == 1:
            return Window(1, 1, True, True, 1, "departure")
        if t == 2:
            return Window(2, 2, True, True, 1, "departure")
        return Window(3, 3, True, self.cfg.t3_end_inclusive, 1, "departure")

    def _offers(self, state):
        if state.terminal:
            return [], []
        win = self._window(state.t)
        if state.t == 1:
            order = ["apply", "wait"]
            if self.cfg.delete_t1_apply:
                order = [x for x in order if x != "apply"]
        elif state.t == 2:
            order = ["send:qinghe", "send:baishi", "defer"]
        else:
            order = ["send:qinghe", "send:baishi", "none"]
        tryable = sorted([c for c in order if not c.startswith("send:") or win.allows_start(state.t)])
        order_eff = [c for c in order if not c.startswith("send:") or win.allows_start(state.t)]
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
            c.send_message(message_id=f"m-{abs(hash((canonical(state.world), state.codes))) % 100000000}",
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
        assert len(hits) == 1, f"字段 candidate_pr06_match 世界未唯一命中条件记录：{len(hits)}"
        return hits[0].outcome["verdict"] == "valid", qrec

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
            return {
                "key": self.key(state), "kind": "decision", "world_key": dict(state.world),
                "prefix": list(state.codes), "time": t, "subject": "officer", "actor": "officer", "controller": "officer",
                "tryable_actions": tryable, "order": order_eff, "window": win.to_dict(),
                "window_open": win.allows_start(t),
                "visible_experience": {"reply_visible": bool(msgs), "reply_text": rtext, "messages": msgs,
                                       "beliefs": {"known_short_village": rtext if rtext in VILLS else None}},
                "successors": [], "feedback": [], "resources": {}, "costs": [], "duty_changes": [],
                "archive": ({"reply_by_t4": self._archive_by_t4(state)}),
                "conditions": {"world": dict(state.world)}, "rule_version": "A-cand-v1",
            }
        # 终局资源账由适配器按路径独立推演
        stocks = {v: (10 if v == state.world["short"] else 20) for v in VILLS}
        central = 10
        shipped_count = 0
        dest = None
        for code in state.codes:
            if code.startswith("send:"):
                dest = code.split(":", 1)[1]
                shipped_count += 1
                if self.cfg.reuse_transport or shipped_count == 1:
                    central = 10 if self.cfg.reuse_transport else max(0, central - 10)
        if dest is not None:
            stocks[dest] += 10
        stocks = dict(sorted(stocks.items()))
        reached, _ = self._goal_via_pr06(state, dest if dest is not None else "none")
        dep_t = t - 1 if dest is not None else t
        msgs, _ = self._visible_messages(state, dep_t)
        rtext = msgs[-1]["text"] if msgs else None
        archive_val = {"reply_by_t4": self._archive_by_t4(state)}
        return {
            "key": self.key(state), "kind": "terminal", "world_key": dict(state.world),
            "prefix": list(state.codes), "time": t, "stage": "terminal",
            "subject": "environment", "actor": "environment", "controller": "environment",
            "tryable_actions": [], "order": [], "window": Window(dep_t, dep_t, True, True, 1, "departure").to_dict(),
            "window_open": False, "resources": {"central": central, "in_transit": 0, "stocks": stocks},
            "tick_totals": [sum(stocks.values()) + central, sum(stocks.values()) + central],
            "reached_goal": reached,
            "visible_experience": {"reply_visible": bool(msgs), "reply_text": rtext, "messages": msgs, "beliefs": {}},
            "feedback": ([f"arrived:{dest}"] if dest is not None else ["no-shipment"]),
            "costs": [], "duty_changes": [], "successors": [],
            "archive": ({"reply_by_t4": None} if archive_val is None else archive_val),
            "conditions": {"world": dict(state.world)}, "rule_version": "A-cand-v1",
        }

    def _archive_by_t4(self, state):
        if self.cfg.delete_reply or state.letter_text is None:
            return None
        # 用真实投递推进到 T4 查询档案
        _, view = self._visible_messages(state, 4)
        texts = [dict(m.content).get("text") for m in view.messages]
        return texts[-1] if texts else None


# 给 AConfig 加一个默认开关便于区分空档案与按需档案
AConfig.include_t4_archive = True


def _minimal_message_world():
    ev = Evidence(kind=EvidenceKind.EVENT, card_id="ev-t", rel="ev-t.md", digest="d", card_status="canon",
                  source_field="object", event_kind="move", when=1, when_sort=1, ordering=Ordering.WHEN_SORT)
    entities = {"officer": Entity("officer", "character", "officer", "card"),
                "approver": Entity("approver", "character", "approver", "card"),
                "dock": Entity("dock", "location", "dock", "card")}
    return WorldState(root=Path("<pr07-msg>"), entities=entities, timeline=(), attributes={}, existences={},
                      anomalies=(), unreadable=(), issues=())


def run_a_candidate(*, cfg: AConfig | None = None, prefix_budget=None, ledger: BudgetLedger | None = None):
    cfg = cfg if cfg is not None else AConfig()
    include_archive = not cfg.archive_on_demand
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(5)
    ctx = OpportunityContext("pr07-exp-A", runtime=rt,
                             rule_dependencies=[RuleDependency.from_event_rule(AReachRule(), complete=True)])
    ctx.add_variable(SHORT_AXIS_ADDR, Domain.enumeration(list(VILLS)))
    ctx.add_variable(COPY_ADDR, Domain.boolean())
    ctx.add_variable(APPR_ADDR, Domain.boolean())
    ctx.add_variable(ARR_ADDR, Domain.enumeration((2, 4)))
    scope = AnalysisScope(history_ref="pr07-exp-A", subjects=("officer",), responders=("approver",),
        declared_actions=("a_reach_check",), horizon=4, observation_channels=("letter-reply",),
        rule_versions=(("a-reach-rule", 1),), repertoire_version="A-1", allowed_external=("letter-arrival",),
        concerns=("reached_goal", "resources"), combination_budget=ledger.budget if ledger else None,
        prefix_budget=prefix_budget)
    engine = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(AReachRule(),))
    use_ledger = ledger if ledger is not None else engine.ledger
    reach_dep = RuleDependency.from_event_rule(AReachRule(), complete=True, extra_addresses=(SHORT_AXIS_ADDR,))
    pr06_records = []
    cache = {}

    class _BoundAdapter(AScenarioAdapter):
        def record_for(self, state):
            rec = super().record_for(state)
            if rec["kind"] == "terminal":
                if cfg.archive_on_demand:
                    rec["archive"] = {"reply_by_t4": None}
                elif not include_archive:
                    rec["archive"] = {}
            elif not include_archive and not cfg.archive_on_demand:
                rec["archive"] = {}
            return rec

    dec_all, term_all = [], []
    coverage_reports = []
    for w in cand_a_worlds():
        adapter = _BoundAdapter(w, cfg, engine, cache, AReachRule(), reach_dep, use_ledger, pr06_records)
        adapter.roots = lambda w=w: [_AState(w, (), 1, False, None, None)]
        ex = expand_prefix_tree(adapter, prefix_budget=prefix_budget)
        for rec in ex.records:
            if rec["kind"] == "decision":
                dec_all.append(rec)
            else:
                term_all.append(rec)
        coverage_reports.append({"expanded": ex.expanded_count, "next_calls": ex.next_calls,
                                 "unverified": ex.unverified_count, "complete": ex.complete})

    # 按已有前缀路径推导后继记录 key（不触发额外 next_states 展开）
    all_recs = dec_all + term_all
    for rec in dec_all:
        p_codes = tuple(rec["prefix"])
        kids = [list(other["prefix"]) for other in all_recs
                if other["world_key"] == rec["world_key"] and len(other["prefix"]) == len(p_codes) + 1
                and tuple(other["prefix"][:len(p_codes)]) == p_codes]
        rec["successors"] = sorted(kids, key=canonical)

    def get_archive(record_key_or_rec):
        target = record_key_or_rec
        for rec in term_all:
            if rec["key"] == target or rec is target:
                codes = tuple(rec["prefix"])
                w = rec["world_key"]
                is_apply = bool(codes and codes[0] == "apply")
                sched = (2 if cfg.early_reply else w["arrival"]) if is_apply and not cfg.delete_reply else None
                text = cand_reply_text(w, cfg.swap_names) if sched is not None else None
                st = _AState(w, codes, rec["time"], True, sched, text)
                ad = _BoundAdapter(w, cfg, engine, cache, AReachRule(), reach_dep, use_ledger, pr06_records)
                return {"reply_by_t4": ad._archive_by_t4(st)}
        return None

    full_assignments = [{SHORT_AXIS_ADDR: w["short"], COPY_ADDR: w["copy"], APPR_ADDR: w["approved"], ARR_ADDR: w["arrival"]}
                        for w in cand_a_worlds()]
    illegal_assignments = [{SHORT_AXIS_ADDR: "qinghe", COPY_ADDR: "not-bool", APPR_ADDR: True, ARR_ADDR: 2}]
    covs = []
    for q in cache.values():
        if q._pr06_query is None:
            continue
        covs.append(verify_condition_coverage(
            q._pr06_query.records, full_assignments,
            incompatible_worlds=illegal_assignments,
            matches_fn=ctx.matches,
            label_of=lambda a: f"short={a[SHORT_AXIS_ADDR]}/copy={a[COPY_ADDR]}/appr={a[APPR_ADDR]}/arr={a[ARR_ADDR]}"))
    cov_ok = bool(covs) and all(c.ok for c in covs)
    cov_mismatches = [m for c in covs for m in c.mismatches]
    summary = {
        "pr06_unique_records": len(pr06_records),
        "pr06_evaluations": use_ledger.counters["event_evaluations"],
        "pr06_combination_enumerations": use_ledger.counters["combination_enumerations"],
        "global_constraint_checks": use_ledger.counters["global_constraint_checks"],
        "variable_reads": use_ledger.counters["variable_reads"],
        "pr06_ledger": use_ledger.to_dict(),
        "coverage_ok": cov_ok, "coverage_mismatches": cov_mismatches, "pr06_cache_queries": tuple(cache.values()),
    }
    return dec_all, term_all, get_archive, summary, coverage_reports


# ---- 实验 B 候选适配器（使用真实 PR04 SubjectView） ----

def _b_runtime(clock):
    rt = create_runtime(_minimal_message_world())
    rt.advance_clock(clock)
    return rt


def _b_candidate_view(w, path_codes, kind, *, leak_no_check=False):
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
        # 用 clerk 视图信念投影
        v = cc.view_for("clerk")
        return v, {"beliefs": {f"{g.axis}:{g.subject}": v.current_value(g.axis, g.subject) for g in v.beliefs}, "messages": []}
    if kind == "terminal":
        # 发送 T4 赔付结果给甲（乙不收）并在 T4 真实投递
        payout = _b_terminal_payout(w, path_codes)
        c.send_message(message_id=f"t4-{abs(hash(canonical((w, path_codes)))) % 100000000}",
                       sender="clerk", receiver="jia", text=f"赔付{payout}", deliver_at=4, sent_time=1)
        for tick in (2, 3, 4):
            c.runtime.advance_clock(tick)
            c.deliver_due()
        v = c.view_for("jia")
        yi_v = c.view_for("yi")
        proj = {"beliefs": {f"{g.axis}:{g.subject}": v.current_value(g.axis, g.subject) for g in v.beliefs},
                "messages": []}
        # 终局决策层不参与比较；附 yi 信念供检查乙未收消息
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


def candidate_b(*, approval_controller_override=None, leak_no_check=False, archive_only_fault=False):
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
            # 审批节点只在未登记且申请时存在
            if not w["registered"]:
                _, aproj = _b_candidate_view(w, (t1, "apply"), "approval_decision")
                ctrl = approval_controller_override if approval_controller_override is not None else "clerk"
                decisions.append(make_dec(f"{wk}|{t1}|apply|APPROVAL", t1, 2, "approval", "approval_decision",
                                          "clerk", ctrl, "clerk",
                                          ("approve", "reject"), (t1, "apply"), aproj))
        # 终局按独立路径规则构建（与参照同路径语义）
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
            _, proj = _b_candidate_view(w, prefix, "terminal")
            proj = {"beliefs": {k: v for k, v in proj["beliefs"].items()}, "messages": []}
            arc = {"t4_jia_notice": payout, "mutated": bool(archive_only_fault)}
            terminals.append({
                "key": key, "kind": "terminal", "world_key": dict(w), "stage": "terminal", "time": 4,
                "subject": "jia", "actor": "environment", "controller": "environment",
                "prefix": list(prefix), "tryable_actions": [], "order": [], "window": {}, "window_open": False,
                "visible_experience": proj, "successors": [], "feedback": [payout], "resources": st,
                "costs": [], "duty_changes": [], "archive": arc,
                "conditions": {"world": dict(w)}, "rule_version": "B-cand-v1",
            })
    for rec in decisions:
        p = tuple(rec["prefix"])
        rec["successors"] = sorted([list(o["prefix"]) for o in decisions + terminals
                                    if o["world_key"] == rec["world_key"] and len(o["prefix"]) == len(p) + 1
                                    and tuple(o["prefix"][:len(p)]) == p], key=canonical)
    return decisions, terminals
