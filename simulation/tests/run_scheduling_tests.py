#!/usr/bin/env python3
"""simulation/scheduling（有界自主运行与事件调度）独立回归套件。

Q01 起为模型与纯队列单测，S01 起对应 PR10 独立验收表；支持 SCHEDULING_CASE_ID 与 SCHEDULING_FILTER；不引 pytest。
"""
from __future__ import annotations

import json
import math
import operator
import os
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "simulation" / "tests"))

import planning_fixture as fx  # noqa: E402
from simulation.cognition import BeliefClaim  # noqa: E402
from simulation.planning.model import digest  # noqa: E402

from simulation.scheduling.errors import (  # noqa: E402
    SchedulingCheckpointError, SchedulingError, SchedulingInputError, SchedulingStateError,
)
from simulation.scheduling.model import (  # noqa: E402
    ExternalInput, RunReport, RunnerConfig, WakeReason,
)
from simulation.scheduling import agenda, WorldRunner, restore_runner  # noqa: E402
from simulation.scheduling import SchedulingCheckpointError  # noqa: E402
import scheduling_fixture as sfx  # noqa: E402


def _expect_exc(exc_types, fn, label):
    try:
        fn()
    except exc_types as e:
        return e
    except Exception as e:
        raise AssertionError(f"字段 {label} 异常类型错误：期望 {exc_types}，实际 {type(e).__name__}: {e}") from e
    raise AssertionError(f"字段 {label} 应抛 {exc_types} 但未抛")


def check_q01_external_input_freeze_and_roundtrip():
    to_list = ["a"]
    sig = ExternalInput(kind="time_signal", input_id="sig-1", at=3, to=to_list, source="author", source_seq=1)
    to_list.append("b")
    assert sig.to == ("a",), f"字段 Q01_freeze 外部 list 修改影响了冻结输入：{sig.to}"
    claim = BeliefClaim("custodian", "lamp", "a", False, 2)
    msg = ExternalInput.message(input_id="m-in-1", at=2, receiver="a", sender="b", claims=[claim],
                                deliver_at=4, update_mode="accept", source="author")
    assert msg.deliver_at == 4 and msg.claims[0][:4] == ("custodian", "lamp", "a", False)
    assert msg.claims[0][4] == 2
    rs = ExternalInput.reschedule(input_id="rs-1", at=2, target="did-1", new_due=4, source_seq=2)
    d = msg.to_dict()
    d["claims"][0][2] = "mutated"
    assert msg.claims[0][2] == "a"
    for obj in (sig, msg, rs):
        rt = ExternalInput.from_dict(obj.to_dict())
        assert rt.to_dict() == obj.to_dict() and rt.content_digest() == obj.content_digest(), \
            f"字段 Q01_roundtrip 往返或摘要不同：{obj.to_dict()} vs {rt.to_dict()}"


def check_q02_external_input_invalid_rejected():
    base = ExternalInput.message(input_id="m1", at=2, receiver="a", sender="b",
                                 claims=(("custodian", "lamp", "a", False, 2),)).to_dict()
    bad_cases = []
    for k, v in (
        ("at", True), ("at", float("nan")), ("at", float("inf")), ("at", None),
        ("source_seq", -1), ("source_seq", True), ("source_seq", 1.5),
        ("kind", "unknown"), ("receiver", ""), ("sender", None), ("update_mode", "bogus"),
    ):
        bad_cases.append({**base, k: v})
    bad_cases.append({**base, "claims": ()})
    bad_cases.append({**base, "deliver_at": 1})
    for d in bad_cases:
        _expect_exc(SchedulingInputError, lambda d=d: ExternalInput.from_dict(d), "Q02_invalid_input")
    for kw in (
        {"kind": "time_signal", "input_id": "s", "at": 3, "to": (), "source": "s"},
        {"kind": "time_signal", "input_id": "s", "at": 3, "to": ("a", "a"), "source": "s"},
        {"kind": "reschedule", "input_id": "r", "at": 2, "target": "", "new_due": 4, "source": "s"},
        {"kind": "reschedule", "input_id": "r", "at": 2, "target": "d", "new_due": True, "source": "s"},
        {"kind": "reschedule", "input_id": "", "at": 2, "target": "d", "new_due": 4, "source": "s"},
    ):
        _expect_exc(SchedulingInputError, lambda kw=kw: ExternalInput(**kw), "Q02_ctor_invalid")


def check_q03_runner_config_validation_and_digest():
    scfg = fx.build_session_config("cooperate")
    c1 = RunnerConfig(session_config=scfg, seats=("a", "b"))
    assert c1.decision_subjects == ("a", "b") and c1.max_same_time_rounds > 0
    c2 = RunnerConfig(session_config=scfg, seats=("b", "a"))
    assert c1.semantic_digest() != c2.semantic_digest(), \
        f"字段 Q03_seat_config_digest 显式席位顺序属于模型输入，交换后配置摘要须不同：{c1.semantic_digest()}"
    for kw in (
        {"seats": ()},
        {"seats": ("a", "a")},
        {"seats": ("a", "ghost")},
        {"seats": ("a", "b"), "decision_subjects": ("c",)},
        {"seats": ("a", "b"), "max_same_time_rounds": 0},
        {"seats": ("a", "b"), "max_same_time_rounds": True},
    ):
        _expect_exc(SchedulingInputError, lambda kw=kw: RunnerConfig(session_config=scfg, **kw),
                    "Q03_config_invalid")


def check_q04_agenda_intake_order_invariant():
    items = [
        ExternalInput.time_signal("sig-b", 3, ("a",), source_seq=2),
        ExternalInput.message("msg-z", 3, "a", "b", (("k", "lamp", "v", False, 3),), source_seq=1),
        ExternalInput.reschedule("rs-2", 3, "d2", 5, source_seq=9),
        ExternalInput.time_signal("sig-a", 3, ("a",), source_seq=1),
        ExternalInput.message("msg-a", 3, "a", "b", (("k", "lamp", "v", False, 3),), source_seq=1),
        ExternalInput.reschedule("rs-1", 3, "d1", 4, source_seq=2),
    ]
    expected_ids = ["rs-1", "rs-2", "msg-a", "msg-z", "sig-a", "sig-b"]
    for perm in (items, list(reversed(items)), items[2:] + items[:2], sorted(items, key=lambda x: x.input_id)):
        ordered = agenda.order_intake_inputs(perm)
        assert [x.input_id for x in ordered] == expected_ids, \
            f"字段 Q04_order_invariant 接入顺序须按类别与显式 source_seq 而非插入/字典序：{[x.input_id for x in ordered]}"
    assert [x.input_id for x in agenda.order_intake_inputs(set(items))] == expected_ids


def check_q05_agenda_time_selection_boundaries():
    c = agenda.select_next_time
    r1 = c(candidate_times=(4, 2, 5), current_time=3, until=6, has_current_work=True)
    assert (r1.target_time, r1.advance_to, r1.reason) == (3, None, "work_at_current"), r1
    r2 = c(candidate_times=(10, 1000000), current_time=1, until=10**9, has_current_work=False)
    assert (r2.target_time, r2.advance_to, r2.reason) == (10, 10, "advance_to_due"), r2
    r2b = c(candidate_times=(1000000,), current_time=1, until=10**9, has_current_work=False)
    assert r2b.advance_to == 1000000 and r2b.reason == "advance_to_due", r2b
    r3 = c(candidate_times=(10,), current_time=1, until=4, has_current_work=False)
    assert (r3.target_time, r3.advance_to, r3.reason) == (4, 4, "advance_to_until"), r3
    r4 = c(candidate_times=(), current_time=2, until=4, has_current_work=False)
    assert (r4.target_time, r4.advance_to, r4.reason) == (None, None, "none_quiescent"), r4
    r5 = c(candidate_times=(10,), current_time=4, until=4, has_current_work=False)
    assert r5.reason == "at_until_closed" and r5.advance_to is None, r5
    r6 = c(candidate_times=(4,), current_time=4, until=4, has_current_work=False)
    assert r6.reason == "work_at_current" and r6.advance_to is None and r6.target_time == 4, r6
    for bad_until in (True, float("nan"), float("inf"), 2):
        _expect_exc(SchedulingInputError, lambda u=bad_until: c(
            candidate_times=(5,), current_time=3, until=u, has_current_work=False), "Q05_bad_until")


def check_q06_agenda_merge_reasons_and_dedup():
    r1 = WakeReason(reason_id="wr-1", kind="observation", subject_id="a", at=2, refs=("obs-2",))
    r2 = WakeReason(reason_id="wr-2", kind="observation", subject_id="a", at=2, refs=("obs-1",))
    r1_dup = WakeReason(reason_id="wr-1", kind="observation", subject_id="a", at=2, refs=("obs-2",))
    m1 = agenda.merge_subject_reasons([r1, r2, r1_dup])
    m2 = agenda.merge_subject_reasons({r2, r1})
    assert m1.refs == m2.refs and m1.refs == ("obs-1", "obs-2"), m1
    assert m1.reason_ids == m2.reason_ids and len(m1.reason_ids) == 2
    bad = WakeReason(reason_id="wr-1", kind="initial", subject_id="a", at=2, refs=("other",))
    _expect_exc(SchedulingInputError, lambda: agenda.merge_subject_reasons([r1, bad]),
                "Q06_same_reason_id_diff_content")
    _expect_exc(SchedulingInputError, lambda: agenda.merge_subject_reasons([]), "Q06_empty_merge")


def check_q07_agenda_rotation_and_seat_order():
    seats = ("a", "b", "c", "d")
    assert agenda.rotate_seats(seats, 1) == ("b", "c", "d", "a")
    assert agenda.rotate_seats(seats, 0) == seats
    assert agenda.next_cursor_after_round(seats, "b") == 2
    assert agenda.next_cursor_after_round(seats, "d") == 0
    p1 = agenda.participants_in_seat_order(seats, 2, {"d", "b", "a"})
    p2 = agenda.participants_in_seat_order(seats, 2, ["a", "b", "d"])
    # c 不在 active 集合中，从游标 2(c) 开始轮到的 active 顺序应为 d, a, b，且与 active 容器顺序无关
    assert p1 == p2 == ("d", "a", "b"), p1
    for bad in (-1, 4, True):
        _expect_exc(SchedulingInputError, lambda b=bad: agenda.rotate_seats(seats, b), "Q07_bad_cursor")
    _expect_exc(SchedulingInputError, lambda: agenda.next_cursor_after_round(seats, "zz"), "Q07_bad_first_participant")


def check_q08_run_report_frozen_and_separated_views():
    counts = {"review": 3, "nested": {"x": 1}}
    subj = {"a": {"goals": ["g1"]}}
    rep = RunReport(
        stop_reason="horizon_reached", now=4, next_due=None, phase="select_time",
        pending_count=0, work_used=12, work_limit=20, counts=counts,
        audit_refs=("r1",), researcher={"trace_len": 5}, subjects=subj,
    )
    counts["review"] = 999
    subj["a"]["goals"].append("hacked")
    assert rep.counts["review"] == 3 and rep.subjects["a"]["goals"] == ("g1",)
    import operator
    _expect_exc(TypeError, lambda: operator.setitem(rep.counts, "new", 1), "Q08_counts_readonly")
    _expect_exc(TypeError, lambda: operator.setitem(rep.subjects, "b", {}), "Q08_subjects_readonly")
    d = rep.to_dict()
    assert d["stop_reason"] == "horizon_reached" and d["researcher"] == {"trace_len": 5}
    assert RunReport.from_dict(d).to_dict() == d


def check_q09_scheduling_tiered_runner_and_native_guards():
    import importlib.util, subprocess
    spec = importlib.util.spec_from_file_location("tc_scheduling_check", ROOT / "tools" / "check.py")
    tc = importlib.util.module_from_spec(spec)
    sys.modules["tc_scheduling_check"] = tc
    spec.loader.exec_module(tc)
    assert tc.CASE_SUITES.get("scheduling") == ("simulation/tests/run_scheduling_tests.py", "SCHEDULING_CASE_ID")
    mod_scripts = set(tc.build_plan("module", "scheduling").scripts)
    assert "simulation/tests/run_scheduling_tests.py" in mod_scripts and "simulation/tests/run_planning_tests.py" in mod_scripts
    assert len(tc.FAST_SCRIPTS) == 10 and len(tc.FULL_SCRIPTS) == 20
    assert tc.validate_manifest() == [], tc.validate_manifest()
    base_env = {k: v for k, v in os.environ.items()
                if k not in ("SCHEDULING_FILTER", "SCHEDULING_CASE_ID", "GITHUB_ACTIONS", "PYTHONOPTIMIZE")}
    base_env["PYTHONDONTWRITEBYTECODE"] = "1"
    script = str(ROOT / "simulation" / "tests" / "run_scheduling_tests.py")

    def child(extra_env):
        env = dict(base_env)
        env.update(extra_env)
        return subprocess.run([sys.executable, "-B", script], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=60)

    p1 = child({"SCHEDULING_CASE_ID": "Q01"})
    assert p1.returncode == 0 and "PASS Q01 " in p1.stdout and "PASS Q02 " not in p1.stdout, p1.stdout[-300:]
    p2 = child({"SCHEDULING_CASE_ID": "S99"})
    assert p2.returncode != 0 and "case_zero_match" in p2.stdout
    p3 = child({"GITHUB_ACTIONS": "true", "SCHEDULING_CASE_ID": "Q01"})
    assert p3.returncode != 0 and "ci_filter_forbidden" in p3.stdout
    p4 = child({"PYTHONOPTIMIZE": "1"})
    assert p4.returncode != 0 and "assertions_disabled" in p4.stdout


def _install_session_spies(session, branch):
    calls = {"review": [], "preview_step": [], "commit_step": [], "deliver_due": [], "advance_clock": []}
    orig_review = session.review
    orig_preview = session.preview_step
    orig_commit = session.commit_step
    orig_deliver = branch.deliver_due
    orig_adv = branch.advance_clock

    def review_spy(subject_id, **kw):
        calls["review"].append((subject_id, branch.runtime.clock().now))
        return orig_review(subject_id, **kw)

    def preview_spy(subject_id, **kw):
        calls["preview_step"].append((subject_id, branch.runtime.clock().now))
        return orig_preview(subject_id, **kw)

    def commit_spy(ticket, **kw):
        calls["commit_step"].append((ticket.subject_id, branch.runtime.clock().now))
        return orig_commit(ticket, **kw)

    def deliver_spy(*args, **kw):
        calls["deliver_due"].append(branch.runtime.clock().now)
        return orig_deliver(*args, **kw)

    def adv_spy(to, **kw):
        calls["advance_clock"].append((branch.runtime.clock().now, to))
        return orig_adv(to, **kw)

    session.review = review_spy
    session.preview_step = preview_spy
    session.commit_step = commit_spy
    branch.deliver_due = deliver_spy
    branch.advance_clock = adv_spy
    return calls


def _load_pr10_json():
    import hashlib, json
    raw = (ROOT / "simulation" / "tests" / "pr10_acceptance.json").read_bytes()
    sha = hashlib.sha256(raw).hexdigest()
    assert sha == "919d0d1f7f9d9a9d83aebc61c3d1f6fc8887df925e9ce8734cf3fea35a48485b", \
        f"字段 acceptance_sha256 验收 JSON 哈希被改动：{sha}"
    return json.loads(raw.decode("utf-8"))


def _run_lamp_json_case(case_id: str):
    doc = _load_pr10_json()
    defaults = dict(doc["defaults"])
    spec = next(c for c in doc["cases"] if c["id"] == case_id)
    env = {**defaults, **spec["overrides"]}
    mgr, br, rcfg, schedule = sfx.build_lamp_setup(env, history_id=f"hist-pr10-{case_id.lower()}")
    runner = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=schedule)
    spies = _install_session_spies(runner.session, br)
    rep = runner.run_until(env["until"], budget=2000)
    assert rep.now == env["until"], f"字段 {case_id}_now 运行终点应为 {env['until']}：now={rep.now} reason={rep.stop_reason}"
    actual = sfx.business_actual(br, runner.session)
    exp = spec["expected"]
    if case_id == "S04":
        ds = [d for d in br.cognition.deliveries() if d.message_id in {m.message_id for m in br.cognition.messages()}]
        req_deliveries = [d for d in ds if d.receiver == "b"]
        assert req_deliveries and all(d.deliver_at == 4 and d.delivered_at == 4 for d in req_deliveries), \
            f"字段 actual_delivery_time S04 改期后请求投递实际时间应为 4：{[(d.deliver_at, d.delivered_at, d.status) for d in req_deliveries]}"
    for k in ("messages", "attempts", "commits", "final_custodian"):
        assert actual[k] == exp[k], f"字段 {case_id}_{k} 预期 {exp[k]}，实际 {actual[k]}（stop={rep.stop_reason}）"
    assert br.runtime.execution_count() == len(exp["commits"]), \
        f"字段 {case_id}_commits_count 正式执行事件数不符：{br.runtime.execution_count()}"
    return runner, rep, spies, actual


def check_s01_cooperate_once_run():
    _run_lamp_json_case("S01")


def check_s02_refuse_once_run():
    _run_lamp_json_case("S02")


def check_s03_silent_once_run():
    _run_lamp_json_case("S03")


def check_s04_reschedule_once_run():
    _run_lamp_json_case("S04")


def check_s05_hidden_place_reject_once_run():
    _run_lamp_json_case("S05")


def check_s06_actor_only_visibility_once_run():
    _run_lamp_json_case("S06")


def check_s07_wrong_receipt_once_run():
    _run_lamp_json_case("S07")


def check_s08_conflict_evidence_once_run():
    _run_lamp_json_case("S08")


def check_s09_non_custody_archive_scheduler_wakeup():
    # 两组完全不同的主体、物件、模板 ID 与时间参数；均只调用一次 run_until，无任何公开报时信号
    cases = (
        dict(subject_p="ren", subject_q="yun", topic_id="jade-seal", template_prefix="arc2",
             t_start=1, t_q_due=3, t_p_due=5, deadline=9, timeout_at=7,
             answer_value="denied-copy", refusal_value="refused",
             end_reason_p="archive_refusal_answer_received", end_reason_q="archive_reply_sent", until=6),
        dict(subject_p="qing", subject_q="dan", topic_id="bronze-map", template_prefix="arc7",
             t_start=1, t_q_due=4, t_p_due=6, deadline=10, timeout_at=8,
             answer_value="copy-not-granted", refusal_value="denied-letter",
             end_reason_p="archive_denied_letter_end", end_reason_q="archive_denied_reply_done", until=7),
    )
    for idx, params in enumerate(cases):
        until = params.pop("until")
        mgr, br, rcfg, meta = sfx.build_archive_inquiry_env(**params)
        runner = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=())
        spies = _install_session_spies(runner.session, br)
        rep = runner.run_until(until, budget=500)
        p, q, topic = meta["subject_p"], meta["subject_q"], meta["topic_id"]
        p_review_times = [t for s_id, t in spies["review"] if s_id == p]
        q_review_times = [t for s_id, t in spies["review"] if s_id == q]
        assert any(t == meta["t_q_due"] for t in q_review_times), \
            f"字段 S09_q_wake 第 {idx} 组 q 应在收到询问的 {meta['t_q_due']} 被调度器唤醒审议：{q_review_times}"
        assert any(t == meta["t_p_due"] for t in p_review_times), \
            f"字段 S09_p_wake 第 {idx} 组 p 应在收到回信的 {meta['t_p_due']} 被调度器唤醒审议：{p_review_times}"
        got_ans = br.cognition.view_for(p).current_value("archive_answer", topic)
        assert got_ans == meta["answer_value"], f"字段 S09_answer 期望 {meta['answer_value']} 实际 {got_ans}"
        inst_p = next(i for i in runner.session.plan_book.instances if i.owner_id == p)
        assert inst_p.end_reason == meta["end_reason_p"] and inst_p.status == "ended", \
            f"字段 S09_end_reason 计划结束原因不符：{inst_p.end_reason} / {inst_p.status}"
        assert br.runtime.execution_count() == 0, f"字段 S09_no_events 非库房场景不得写物理事件"
        msg_rcpts = [r for r in runner.session.plan_book.receipts if r.effect_kind == "message"]
        assert len(msg_rcpts) == 2, f"字段 S09_two_messages 应恰有两封计划信件（询问+回信）：{len(msg_rcpts)}"


# ---- 阶段 3：时间/可见性/同刻/席位/竞争/预算/异常恢复 ----------------------------------------

def _plain_local(v):
    from collections.abc import Mapping
    if isinstance(v, Mapping):
        return {k: _plain_local(val) for k, val in v.items()}
    if isinstance(v, (tuple, list)):
        return [_plain_local(x) for x in v]
    return v


def _biz_trace_from_audit(audit_entries, branch, session):
    turns = []
    for e in audit_entries:
        if e.get("kind") == "turn":
            turns.append((
                e["subject_id"], e["clock_now"], e["perceived_time"], e["round_no"],
                e["selection_type"], e["wait_reason"], e["end_reason"], e["guard_status"],
                tuple(tuple(x) for x in (e["action_params"] or ())),
                e["commit_outcome"], e["commit_executed"], e["receipt_result"], e["receipt_kind"],
            ))
    ordered_turn_subjects = [t[0] for t in turns]
    msg_rcpts = [(r.action["action_type"], r.action["actor"], tuple(sorted(r.action["params"])),
                  r.result, r.clock_now) for r in session.plan_book.receipts if r.effect_kind == "message"]
    ev_records = [(rec.proposal.event_type, rec.proposal.actor, rec.proposal.participant("receiver"),
                   tuple(rec.proposal.objects), rec.proposal.location, rec.proposal.at)
                  for rec in branch.runtime.execution_records()]
    ev_rcpts = [(r.result, r.clock_now) for r in session.plan_book.receipts if r.effect_kind == "event"]
    goals = {}
    for sid, led in sorted(session.goal_book.ledgers.items()):
        goals[sid] = tuple((e.state, e.subjective_satisfied.value, e.progress_status.value,
                            e.pursuing, e.end_reason) for e in led.entries)
    from simulation.execution import EffectiveWorld
    cust = EffectiveWorld(branch.runtime).effective("custodian", "lamp").value
    return {
        "ordered_turns": ordered_turn_subjects,
        "turns": turns,
        "msg_rcpts": msg_rcpts,
        "ev_records": ev_records,
        "ev_rcpts": ev_rcpts,
        "goals": goals,
        "custodian": cust,
    }


def _first_actor_by_round_from_audit(audit_entries):
    by_round = {}
    order_keys = []
    for e in audit_entries:
        if e.get("kind") != "turn":
            continue
        k = (e["clock_now"], e.get("round_no"))
        if k not in by_round:
            by_round[k] = []
            order_keys.append(k)
        by_round[k].append(e["subject_id"])
    keys_sorted = sorted(by_round)
    return [by_round[k][0] for k in keys_sorted], [by_round[k] for k in keys_sorted]


def check_s10_delivery_timing_learned_time_and_first_review():
    # 1) 提前（早到期先投递）：deliver_at=2 的信在 T2 投递，远早于 T4 信号
    m, b, _ = fx.make_lamp_world(history_id="hist-s10-early")
    b.send_message(message_id="m-early", sender="b", receiver="a",
                   claims=(BeliefClaim("timing_note", "lamp", "early_v", False, 2),),
                   deliver_at=2, sent_time=1, update_mode="accept")
    b.advance_clock(1)  # 保持在 T1 锚定
    from simulation.scheduling import ExternalInput
    rcfg = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("a", "b"))
    sched = (ExternalInput.time_signal("sig-t4-early", 4, ("a",)),)
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    view_at_first_review = []
    orig_review = r.session.review
    def review_wrap(sid, **kw):
        if sid == "a" and b.runtime.clock().now >= 2 and not view_at_first_review:
            view_at_first_review.append(b.cognition.view_for("a"))
        return orig_review(sid, **kw)
    r.session.review = review_wrap
    rep = r.run_until(4, budget=300)
    ds = [d for d in b.cognition.deliveries() if d.message_id == "m-early"]
    assert ds and ds[0].delivered_at == 2 and ds[0].deliver_at == 2, f"字段 learned_time 早到期消息投递时间异常：{ds}"
    o_early = [o for o in b.cognition.view_for("a").observations
               if any(c[0] == "timing_note" for c in o.content[0][1])]
    # o.content 为 tuple pairs；用直接 beliefs/obs 摘要核对 learned_time
    obs_rows = [(o.obs_id, o.learned_time, o.content) for o in b.cognition.view_for("a").observations]
    early_obs = [t for t in obs_rows if "early_v" in json.dumps(t[2], ensure_ascii=False)]
    assert early_obs and all(t[1] == 2 for t in early_obs), \
        f"字段 learned_time 提前/早到期投递的实际 learned_time 应为 2：{early_obs}"
    assert view_at_first_review and "early_v" in json.dumps(view_at_first_review[0].to_dict(), ensure_ascii=False), \
        "字段 first_review_visible_set 首次审议前视图必须已包含本次已投递材料"

    # 2) 截止同刻与迟到：世界在 T3，预先存在 deliver_at=2（迟到）与 deliver_at=3（截止同刻）两条 pending
    m2, b2, _ = fx.make_lamp_world(history_id="hist-s10-due-late")
    b2.send_message(message_id="m-late", sender="b", receiver="a",
                    claims=(BeliefClaim("timing_note", "lamp", "late_v", False, 1),),
                    deliver_at=2, sent_time=1, update_mode="accept")
    b2.send_message(message_id="m-same", sender="b", receiver="a",
                    claims=(BeliefClaim("timing_note", "lamp", "same_v", False, 1),),
                    deliver_at=3, sent_time=1, update_mode="accept")
    b2.advance_clock(3)
    rcfg2 = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("a", "b"))
    sched2 = (ExternalInput.time_signal("sig-t5-late", 5, ("a",)),)
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    seq_events = []
    orig_deliver2 = b2.deliver_due
    orig_rev2 = r2.session.review
    rev_views_2 = []
    def del_wrap2(*a2, **k2):
        ret = orig_deliver2(*a2, **k2)
        seq_events.append(("deliver", b2.runtime.clock().now, ret))
        return ret
    def rev_wrap2(sid, **kw):
        if sid == "a" and not rev_views_2:
            rev_views_2.append(b2.cognition.view_for("a"))
        seq_events.append(("review_a", b2.runtime.clock().now))
        return orig_rev2(sid, **kw)
    b2.deliver_due = del_wrap2
    r2.session.review = rev_wrap2
    rep2 = r2.run_until(5, budget=300)
    dmap = {d.message_id: d for d in b2.cognition.deliveries() if d.message_id in ("m-late", "m-same")}
    assert dmap["m-late"].deliver_at == 2 and dmap["m-late"].delivered_at == 3, \
        f"字段 learned_time 迟到消息 deliver_at=2 实际 learned/delivered 应为 3：{dmap['m-late']}"
    assert dmap["m-same"].deliver_at == 3 and dmap["m-same"].delivered_at == 3, \
        f"字段 learned_time 截止同刻消息 deliver_at=3 实际 learned/delivered 应为 3：{dmap['m-same']}"
    obs2 = [(o.learned_time, o.content) for o in b2.cognition.view_for("a").observations]
    lt = [t[0] for t in obs2 if "late_v" in json.dumps(t[1], ensure_ascii=False)]
    st = [t[0] for t in obs2 if "same_v" in json.dumps(t[1], ensure_ascii=False)]
    assert lt == [3] and st == [3], f"字段 learned_time 两条消息观察 learned_time 应为 [3]/[3]：{lt}/{st}"
    assert rev_views_2 and "late_v" in json.dumps(rev_views_2[0].to_dict(), ensure_ascii=False) and \
        "same_v" in json.dumps(rev_views_2[0].to_dict(), ensure_ascii=False), \
        "字段 first_review_visible_set 迟到与同刻材料合并投递后首次审议前必须同时可见"
    idx_d = next(i for i, e in enumerate(seq_events) if e[0] == "deliver" and e[1] == 3 and e[2] >= 2)
    idx_r = next(i for i, e in enumerate(seq_events) if e[0] == "review_a")
    assert idx_d < idx_r, f"字段 first_review_visible_set 必须整批投递完成后才首次审议：{seq_events[:5]}"


def check_s11_conflicting_batch_one_review_and_both():
    from simulation.scheduling import ExternalInput
    m, b, _ = fx.make_lamp_world(history_id="hist-s11-conflict")
    rcfg = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    sched = (
        ExternalInput.message("conf-1", 2, "a", "b", (("custodian", "lamp", "a", False, 2),),
                              update_mode="keep_conflict", deliver_at=2, source_seq=1),
        ExternalInput.message("conf-2", 2, "a", "b", (("custodian", "lamp", "b", False, 2),),
                              update_mode="keep_conflict", deliver_at=2, source_seq=2),
    )
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    reviews_a_t2 = []
    orig_rev = r.session.review
    def rev_w(sid, **kw):
        if sid == "a" and b.runtime.clock().now == 2:
            v = b.cognition.view_for("a")
            msg_obs = len([o for o in v.observations if o.observation_type == "directed_message"])
            reviews_a_t2.append((v.belief_status("custodian", "lamp", "a").value,
                                 v.belief_status("custodian", "lamp", "b").value, msg_obs))
        return orig_rev(sid, **kw)
    r.session.review = rev_w
    r.run_until(2, budget=200)
    assert reviews_a_t2, f"字段 first_review_visible_set T2 应有一次合并后审议：{reviews_a_t2}"
    st_a, st_b, msg_obs = reviews_a_t2[0]
    assert st_a == "Both" and st_b == "Both" and msg_obs >= 2, \
        f"字段 first_review_visible_set 首次审议前必须已见两封信且为 Both：{(st_a, st_b, msg_obs)}"
    assert len(reviews_a_t2) == 1, f"字段 review_count 同批两封冲突信对同一收件人只应审议一次：{reviews_a_t2}"
    assert b.cognition.view_for("a").belief_status("custodian", "lamp", "a").value == "Both"


def check_s12_same_time_new_letter_next_round_and_insertion_order():
    m, b, rcfg = sfx.build_same_time_letter_env()
    r = WorldRunner.start(m, str(b.history_id), config=rcfg)
    seq = []
    orig_del = b.deliver_due
    orig_rev = r.session.review
    orig_commit = r.session.commit_step
    ping_id_holder = {}

    def del_spy(*a, **kw):
        before_st = {d.delivery_id: d.status for d in b.cognition.deliveries()}
        ret = orig_del(*a, **kw)
        after_ds = b.cognition.deliveries()
        just_delivered_ids = [d.delivery_id for d in after_ds
                              if before_st.get(d.delivery_id) == "pending" and d.status == "delivered"]
        pid = ping_id_holder.get("mid")
        has_ping = any(d.delivery_id in just_delivered_ids and d.message_id == pid for d in after_ds)
        seq.append(("deliver", b.runtime.clock().now, has_ping))
        return ret

    def rev_spy(sid, **kw):
        seq.append(("review", sid, b.runtime.clock().now, len(b.cognition.view_for("b").observations)))
        return orig_rev(sid, **kw)

    def commit_spy(ticket, **kw):
        seq.append(("commit", ticket.subject_id, b.runtime.clock().now))
        out = orig_commit(ticket, **kw)
        if ticket.subject_id == "a" and not ping_id_holder:
            ping_id_holder["mid"] = out.receipt.message_id
        return out

    b.deliver_due = del_spy
    r.session.review = rev_spy
    r.session.commit_step = commit_spy
    r.run_until(2, budget=300)
    ping_msg = [m for m in b.cognition.messages() if m.sender == "a"][0]
    d_ping = [d for d in b.cognition.deliveries() if d.message_id == ping_msg.message_id][0]
    assert d_ping.deliver_at == 1 and d_ping.delivered_at == 1, \
        f"字段 actual_delivery_time 同刻信件应在 T1 后续投递轮投递（learned=1）而非推迟世界时钟：{d_ping}"
    a_commit_idx = next(i for i, e in enumerate(seq) if e[0] == "commit" and e[1] == "a")
    ping_deliver_idx = next(i for i, e in enumerate(seq) if e[0] == "deliver" and e[2] is True)
    rev_b_indices = [i for i, e in enumerate(seq) if e[0] == "review" and e[1] == "b"]
    assert a_commit_idx < ping_deliver_idx and rev_b_indices and rev_b_indices[0] < ping_deliver_idx < max(rev_b_indices), \
        f"字段 ordered_turns 顺序须为『a 同刻发信→b 首轮未见该信→下一轮③投递→b 复审』：{seq}"
    # b 首轮视图的观察数少于含 ping 观察的最终数（首轮未见新信）
    b_first_rev_idx = rev_b_indices[0]
    assert seq[b_first_rev_idx][3] < len(b.cognition.view_for("b").observations), \
        f"字段 first_review_visible_set b 首轮审议前不应看到同刻轮内刚发未投的信：{seq}"

    # 容器插入顺序不变性：初始 schedule 加入多条同刻输入并打乱传入顺序，显式 source_seq 不变
    from simulation.scheduling import ExternalInput
    traces = []
    for order_seed in (0, 1, 2):
        m2, b2, rcfg2 = sfx.build_same_time_letter_env()
        base_items = [
            ExternalInput.message(f"ord-msg-{k}", 3, "a", "b", (("plain_x", "lamp", f"v{k}", False, 3),),
                                  deliver_at=3, source_seq=10 + k)
            for k in range(3)
        ] + [ExternalInput.time_signal(f"ord-sig-{k}", 4, ("a",), source_seq=20 + k) for k in range(2)]
        perm = list(base_items)
        perm = perm[order_seed:] + perm[:order_seed]
        if order_seed == 2:
            perm = list(reversed(perm))
        sched = tuple(perm)
        r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched)
        r2.run_until(4, budget=500)
        tr = _biz_trace_from_audit(r2.audit_log(), b2, r2.session)
        traces.append(tr)
    assert traces[0]["ordered_turns"] == traces[1]["ordered_turns"] == traces[2]["ordered_turns"], \
        f"字段 ordered_turns 打乱 schedule 容器插入顺序不得改变 ordered_turns"
    assert traces[0] == traces[1] == traces[2], "字段 ordered_turns 不同容器插入顺序的业务轨迹必须完全相同"


def check_s13_no_visible_time_signal_no_t3_attempt():
    doc = _load_pr10_json()
    env = {**doc["defaults"]}
    env["public_time_signals"] = [s for s in env["public_time_signals"] if s["at"] != 3]
    mgr, br, rcfg, sched = sfx.build_lamp_setup(env, history_id="hist-s13-nosig")
    runner = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
    rep = runner.run_until(3, budget=300)
    act = sfx.business_actual(br, runner.session)
    perceived_a = br.cognition.view_for("a").perceived_time
    assert act["attempts"] == ["B>A:Committed"] and "A>C" not in "".join(act["attempts"]), \
        f"字段 action_before_visible_time 无 T3 报时不得偷用世界时间发起 A>C 尝试：{act['attempts']}"
    assert perceived_a == 2 and rep.now == 3 and act["final_custodian"] == "A", \
        f"字段 action_before_visible_time 无 T3 报时时甲 perceived_time 应保持 2（实际 {perceived_a}，时钟 {rep.now}）"

    # 独立对照：恢复 T3 报时即产生 A>C
    mgr2, br2, rcfg2, sched2 = sfx.build_lamp_setup(doc["defaults"], history_id="hist-s13-withsig")
    r2 = WorldRunner.start(mgr2, str(br2.history_id), config=rcfg2, schedule=sched2)
    r2.run_until(3, budget=300)
    act2 = sfx.business_actual(br2, r2.session)
    assert act2["attempts"] == ["B>A:Committed", "A>C:Committed"] and act2["final_custodian"] == "C", \
        f"字段 action_before_visible_time 对照有 T3 报时必须成功交接：{act2}"


def check_s14_hidden_presence_pair_identical_basis_diff_result():
    doc = _load_pr10_json()
    results = {}
    for tag, place in (("present", "office"), ("absent", "storehouse")):
        env = {**doc["defaults"], "c_place": place}
        mgr, br, rcfg, sched = sfx.build_lamp_setup(env, history_id=f"hist-s14-{tag}")
        r = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
        captured = {}
        seq = []
        orig_commit = r.session.commit_step
        orig_rev = r.session.review
        orig_del = br.deliver_due

        def rev_s(sid, **kw):
            out = orig_rev(sid, **kw)
            seq.append(("review", sid))
            return out

        def del_s(*a, **kw):
            ret = orig_del(*a, **kw)
            seq.append(("deliver", ret))
            return ret

        def commit_s(ticket, **kw):
            st = json.loads(ticket.step_json)
            if ticket.subject_id == "a" and st["selection_type"] == "attempt":
                captured["subject_json"] = r.session.build_subject_plan_input("a").to_json()
                captured["action_step_json"] = ticket.step_json
            out = orig_commit(ticket, **kw)
            if ticket.subject_id == "a" and st["selection_type"] == "attempt":
                seq.append(("attempt_commit_a", out.receipt.result if out.receipt else None))
            return out

        r.session.commit_step = commit_s
        r.session.review = rev_s
        br.deliver_due = del_s
        rep = r.run_until(4, budget=500)
        a_attempt_turns = [t for t in rep.researcher["turns"] if t["subject_id"] == "a" and t["selection_type"] == "attempt"]
        assert a_attempt_turns, f"{tag} 应产生一次 A 的 attempt"
        captured["wake_basis"] = a_attempt_turns[0]["wake_basis"]
        captured["actual"] = sfx.business_actual(br, r.session)
        # 尝试提交之后、下一次实际成功投递之前，不得因后台结果被额外唤醒
        idx_c = next(i for i, e in enumerate(seq) if e[0] == "attempt_commit_a")
        next_del_idx = next((i for i in range(idx_c + 1, len(seq))
                             if seq[i][0] == "deliver" and seq[i][1] > 0), len(seq))
        reviews_between = [seq[i] for i in range(idx_c + 1, next_del_idx) if seq[i] == ("review", "a")]
        captured["extra_reviews_before_next_delivery"] = reviews_between
        results[tag] = captured

    a, b = results["present"], results["absent"]
    assert a["subject_json"] == b["subject_json"], "字段 S14_subject_json 隐藏丙位置不得改变甲尝试前主体 JSON"
    assert a["action_step_json"] == b["action_step_json"], "字段 S14_action 隐藏丙位置不得改变甲尝试动作"
    assert a["wake_basis"] == b["wake_basis"], f"字段 wake_basis 两次尝试前唤醒依据必须一致：{a['wake_basis']} vs {b['wake_basis']}"
    assert a["actual"]["final_custodian"] == "C" and a["actual"]["commits"] == ["B>A", "A>C"], f"字段 S14_present_result {a['actual']}"
    assert b["actual"]["final_custodian"] == "A" and b["actual"]["commits"] == ["B>A"] and \
        b["actual"]["attempts"][-1] == "A>C:Rejected", f"字段 S14_absent_result {b['actual']}"
    assert b["extra_reviews_before_next_delivery"] == [], \
        f"字段 wake_basis 无可见反馈时不得因后台 Rejected 结果额外唤醒：{b['extra_reviews_before_next_delivery']}"


def check_s15_single_item_contention_and_two_participant_rotation():
    m, b, rcfg, sched = sfx.build_contention_env()
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    r.run_until(4, budget=300)
    ev_receipts = [x for x in r.session.plan_book.receipts if x.effect_kind == "event"]
    recs = list(b.runtime.execution_records())
    from simulation.execution import EffectiveWorld
    cust = EffectiveWorld(b.runtime).effective("custodian", "lamp").value
    assert len(recs) == 1 and len([x for x in ev_receipts if x.result == "Committed"]) == 1, \
        f"字段 S15_max_one_commit 唯一物品最多一次有效转出：records={len(recs)} receipts={[x.result for x in ev_receipts]}"
    assert cust == "a" and [(x.proposal.actor, x.proposal.participant("receiver")) for x in recs] == [("b", "a")], \
        f"字段 S15_winner_custodian 最终保管人应与唯一成交转出一致：{cust}"
    assert any(x.result == "Rejected" for x in ev_receipts), \
        f"字段 S15_second_revalidated 第二次争用必须由 PR03 真实重验拒绝：{[x.result for x in ev_receipts]}"
    # 不能用两次成功回滚模拟：正式执行账本只含那一笔真实交接，无补偿/回滚条目
    assert all(x.proposal.event_type == "custody_transfer" for x in recs)

    # 两名真正参与者的轮转：不同席位先后次序在轮次间轮转
    m2, b2, rcfg2, sched2 = sfx.build_rotation_env(subjects=("a", "b"), seats=("a", "b"))
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    rep2 = r2.run_until(3, budget=300)
    firsts, rounds = _first_actor_by_round_from_audit(r2.audit_log())
    assert firsts[:3] == ["a", "b", "a"] and all(len(rd) == 2 for rd in rounds[:3]), \
        f"字段 first_actor_by_round 两真实参与者应按席位轮转参与多轮：{firsts} {rounds}"


def check_s16_seat_rotation_reverse_rename_shuffle_and_no_loop():
    m, b, rcfg, sched = sfx.build_rotation_env()
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    rep = r.run_until(3, budget=500)
    firsts, rounds = _first_actor_by_round_from_audit(r.audit_log())
    assert firsts == ["s1", "s2", "s3"], f"字段 first_actor_by_round 默认席位首轮与连续轮次起点应为 s1,s2,s3：{firsts}"
    assert rounds == [["s1", "s2", "s3"], ["s2", "s3", "s1"], ["s3", "s1", "s2"]], \
        f"字段 first_actor_by_round 连续轮次轮转顺序错误：{rounds}"

    # 无新材料重复调用不循环
    rev_cnt_after = sum(1 for e in r.audit_log() if e.get("kind") == "turn")
    msg_cnt_after = len(b.cognition.messages())
    r.run_until(3, budget=50)
    r.run_until(3, budget=0)
    assert sum(1 for e in r.audit_log() if e.get("kind") == "turn") == rev_cnt_after and \
        len(b.cognition.messages()) == msg_cnt_after, "字段 review_count 无新材料重复调用不得循环产生新回合/消息"

    # 反转显式席位首轮顺序对应改变
    m2, b2, rcfg2, sched2 = sfx.build_rotation_env(seats=("s3", "s2", "s1"))
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    r2.run_until(3, budget=500)
    firsts2, _ = _first_actor_by_round_from_audit(r2.audit_log())
    assert firsts2 == ["s3", "s2", "s1"] and firsts2[0] != firsts[0], \
        f"字段 first_actor_by_round 反转显式席位后首轮顺序须对应改变：{firsts2}"

    # 改名映射（映射后字典序与原顺序不同）+ 换 SessionConfig 注册顺序：业务轨迹映射回原名后完全一致
    name_map = {"s1": "zeta", "s2": "alpha", "s3": "mid"}
    inv_map = {v: k for k, v in name_map.items()}
    renamed_subs = tuple(name_map[s] for s in ("s1", "s2", "s3"))
    m3, b3, rcfg3, sched3 = sfx.build_rotation_env(subjects=renamed_subs, seats=renamed_subs, shuffle_cfg=True)
    # schedule 由 builder 生成但 subject 顺序是 renamed 顺序；为使输入来源序号与原名场景一致，按显式 source_seq 排序即可
    from simulation.scheduling import agenda
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=tuple(sched3))
    r3.run_until(3, budget=500)
    firsts3, rounds3 = _first_actor_by_round_from_audit(r3.audit_log())
    mapped_back_firsts = [inv_map.get(x, x) for x in firsts3]
    assert mapped_back_firsts == firsts, \
        f"字段 first_actor_by_round 改名映射后按席位顺序的相对轮转须保持不变：{mapped_back_firsts} vs {firsts}"
    mapped_back_rounds = [[inv_map.get(x, x) for x in rd] for rd in rounds3]
    assert mapped_back_rounds == rounds, f"字段 first_actor_by_round 改名映射完整轮次不变：{mapped_back_rounds}"


def check_s17_zero_budget_no_side_effects_and_finished_idempotent():
    m, b, _ = fx.make_lamp_world(history_id="hist-s17-zero")
    rcfg = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    from simulation.scheduling import ExternalInput
    sched = (ExternalInput.time_signal("sig3", 3, ("a",)), ExternalInput.time_signal("sig4", 4, ("a", "b")))
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    spies = _install_session_spies(r.session, b)
    snap0 = (b.runtime.clock().now, r.session.plan_book.digest(), r.session.plan_book.book_version,
             len(r.audit_log()), tuple(r.consumed_input_ids))
    rep0 = r.run_until(4, budget=0)
    clock_delta = b.runtime.clock().now - snap0[0]
    assert rep0.stop_reason == "budget_exhausted" and rep0.work_used == 0 and clock_delta == 0, \
        f"字段 clock_delta budget=0 时钟增量必须为 0：delta={clock_delta} reason={rep0.stop_reason}"
    assert all(len(v) == 0 for v in spies.values()), f"字段 S17_zero_calls 预算 0 所有业务调用计数必须为 0：{spies}"
    assert (b.runtime.clock().now, r.session.plan_book.digest(), r.session.plan_book.book_version,
            len(r.audit_log()), tuple(r.consumed_input_ids)) == snap0, "字段 S17_cursor_unchanged budget=0 游标/账本/审计前缀不得改变"
    assert "review_budget" not in repr(spies)

    r.run_until(4, budget=500)
    msg_n = len(b.cognition.messages())
    ev_n = b.runtime.execution_count()
    rcpt_n = len(r.session.plan_book.receipts)
    pb_d = r.session.plan_book.digest()
    for _ in range(3):
        r.run_until(4, budget=50)
    assert (len(b.cognition.messages()), b.runtime.execution_count(), len(r.session.plan_book.receipts),
            r.session.plan_book.digest()) == (msg_n, ev_n, rcpt_n, pb_d), \
        "字段 S17_finished_repeat 已完结世界重复调用不得增加消息、正式事件或计划回执"


def _run_lamp_biz_env(env, mode):
    mgr, br, rcfg, sched = sfx.build_lamp_setup(env, history_id=f"hist-s18-{mode}")
    r = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
    if mode == "one_shot":
        r.run_until(4, budget=10000)
    elif mode == "unit_step":
        for _ in range(4000):
            rep = r.step()
            if rep.stop_reason == "quiescent" and rep.work_used == 0:
                break
        else:
            raise AssertionError("unit_step 4000 步内未达静止终点")
    elif mode == "alt_013":
        budgets = [0, 1, 3]
        for i in range(6000):
            rep = r.run_until(4, budget=budgets[i % 3])
            if rep.now == 4 and rep.stop_reason in ("horizon_reached", "quiescent") and rep.work_used == 0:
                break
        else:
            raise AssertionError(f"交替 0/1/3 6000 次未达终点：last={rep.stop_reason} now={rep.now} used={rep.work_used}")
    elif mode == "per_time":
        for t in (1, 2, 3, 4):
            r.run_until(t, budget=2000)
    else:
        raise AssertionError(mode)
    # 终态确认无残余可写业务
    before = (len(br.cognition.messages()), br.runtime.execution_count(), len(r.session.plan_book.receipts))
    r.run_until(4, budget=100)
    after = (len(br.cognition.messages()), br.runtime.execution_count(), len(r.session.plan_book.receipts))
    assert before == after, f"{mode} 结束后仍有额外业务发生：{before} -> {after}"
    return _biz_trace_from_audit(r.audit_log(), br, r.session), r


def check_s18_four_budget_modes_and_explicit_pause_points():
    doc = _load_pr10_json()
    for case_id in ("S01", "S02"):
        spec = next(c for c in doc["cases"] if c["id"] == case_id)
        env = {**doc["defaults"], **spec["overrides"]}
        base_trace, _ = _run_lamp_biz_env(env, "one_shot")
        traces = {"one_shot": base_trace}
        for mode in ("unit_step", "alt_013", "per_time"):
            tr, _ = _run_lamp_biz_env(env, mode)
            traces[mode] = tr
            assert tr["ordered_turns"] == base_trace["ordered_turns"], \
                f"字段 ordered_turns {case_id} 模式 {mode} 的 ordered_turns 与一次跑完不同"
            assert tr == base_trace, f"字段 S18_biz_trace {case_id} 模式 {mode} 业务轨迹与一次跑完不一致"

        # 用单个探针世界逐单位 step() 精确记录三类暂停点所在的单位序号 k
        mp, bp, rcfgp, schedp = sfx.build_lamp_setup(env)
        rp = WorldRunner.start(mp, str(bp.history_id), config=rcfgp, schedule=schedp)
        d_times_p, rv_times_p = [], []
        orig_dp, orig_rvp = bp.deliver_due, rp.session.review
        def dsp(*a, **kw):
            d_times_p.append(bp.runtime.clock().now)
            return orig_dp(*a, **kw)
        def rvp(sid, **kw):
            rv_times_p.append((sid, bp.runtime.clock().now))
            return orig_rvp(sid, **kw)
        bp.deliver_due = dsp
        rp.session.review = rvp
        pause_budgets = {"advance_before_delivery": None, "delivered_before_review": None, "between_two_people": None}
        for k in range(1, 200):
            rp.step()
            now = bp.runtime.clock().now
            if pause_budgets["advance_before_delivery"] is None and now == 2 and 2 not in d_times_p:
                pause_budgets["advance_before_delivery"] = k
            if pause_budgets["delivered_before_review"] is None and now == 2 and 2 in d_times_p and not any(t == 2 for _, t in rv_times_p):
                pause_budgets["delivered_before_review"] = k
            if (pause_budgets["between_two_people"] is None and rp._round_participants
                    and 0 < rp._round_turn_pos < len(rp._round_participants)):
                pause_budgets["between_two_people"] = k
            if all(v is not None for v in pause_budgets.values()):
                break
        assert all(v is not None for v in pause_budgets.values()), \
            f"字段 S18_pause_coverage 单探针 200 单位内未找齐三个指定暂停点：{pause_budgets}"

        for pname, k in pause_budgets.items():
            mgr, br, rcfg, sched = sfx.build_lamp_setup(env)
            r = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
            pre = r.run_until(4, budget=k)
            assert pre.stop_reason == "budget_exhausted", f"{case_id} {pname} budget={k} 应停在预算耗尽：{pre.stop_reason}"
            # 复核确实命中对应暂停位置
            if pname == "advance_before_delivery":
                assert br.runtime.clock().now == 2 and not any(
                    e["kind"] == "deliver_due" and e.get("clock_now") == 2 for e in r.audit_log())
            elif pname == "between_two_people":
                assert r._round_participants and 0 < r._round_turn_pos < len(r._round_participants)
            r.run_until(4, budget=10000)
            trp = _biz_trace_from_audit(r.audit_log(), br, r.session)
            assert trp["ordered_turns"] == base_trace["ordered_turns"], \
                f"字段 ordered_turns {case_id} 暂停点 {pname}（budget={k}）续跑后 ordered_turns 偏离"
            assert trp == base_trace, f"字段 S18_biz_trace {case_id} 暂停点 {pname} 续跑业务轨迹偏离"


def check_s19_same_time_loop_limit_and_quiescent_unresolved():
    m, b, rcfg0, sched0 = sfx.build_rotation_env()
    rcfg_small = RunnerConfig(session_config=rcfg0.session_config, seats=rcfg0.seats, max_same_time_rounds=3)
    r = WorldRunner.start(m, str(b.history_id), config=rcfg_small, schedule=sched0)
    phantom = {"n": 0}
    orig_harvest = r._harvest_observations

    def fault_harvest(at_time):
        n = orig_harvest(at_time)
        phantom["n"] += 1
        # 故障注入：每轮整理队列后凭空追加一条同刻唤醒理由，制造同刻循环
        from simulation.scheduling.model import WakeReason
        r._add_wake_reason(WakeReason(reason_id=f"phantom-{phantom['n']}", kind="observation",
                                      subject_id="s1", at=at_time, refs=(f"phantom@{phantom['n']}",)))
        return n

    r._harvest_observations = fault_harvest
    rep1 = r.run_until(5, budget=500)
    assert rep1.stop_reason == "same_time_limit" and rep1.now == 1, \
        f"字段 same_time_limit 同刻循环故障应触发 same_time_limit 且不自动加时钟：{rep1.stop_reason} now={rep1.now}"
    turns_at_hit = sum(1 for e in r.audit_log() if e.get("kind") == "turn")
    clock_at_hit = b.runtime.clock().now
    for _ in range(6):
        rep_k = r.run_until(5, budget=1)
        assert rep_k.stop_reason == "same_time_limit", f"字段 same_time_limit 小预算分次不得绕过同刻上限：{rep_k.stop_reason}"
    assert sum(1 for e in r.audit_log() if e.get("kind") == "turn") == turns_at_hit and \
        b.runtime.clock().now == clock_at_hit, "字段 same_time_limit 触发上限后小预算调用不得继续偷跑回合或推进时间"

    # 无到期项时返回静止，等待目标仍未解决（cooperate 无 T3 报时，T2 后甲持灯未交丙且未来无投递/输入）
    m2, br2, _ = fx.make_lamp_world(history_id="hist-s19-quiescent")
    rcfg2 = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    r2 = WorldRunner.start(m2, str(br2.history_id), config=rcfg2, schedule=())
    rep_q = r2.run_until(10, budget=200)
    assert rep_q.stop_reason == "quiescent" and rep_q.now == 2 and rep_q.next_due is None, \
        f"字段 S19_quiescent 完全无未来工作时须停在原时刻返回 quiescent：{rep_q.stop_reason} now={rep_q.now}"
    led_a = r2.session.goal_book.ledger_for("a")
    assert any(e.state == "adopted" and e.pursuing for e in led_a.entries), \
        "字段 S19_unresolved_wait quiescent 时甲尚未完成的目标应保持 adopted/追求中（未解决等待）"


def check_s20_partial_delivery_failure_blocks_then_recovers():
    m, b, _ = fx.make_lamp_world(history_id="hist-s20-partial-del")
    # 预置两封都给 b 的信均 deliver_at=2；b 为唯一决策者且 silent 不发计划信，T2 批内恰这两封
    b.send_message(message_id="pd-1", sender="a", receiver="b",
                   claims=(BeliefClaim("pd_axis", "x", "v1", False, 1),), deliver_at=2, sent_time=1)
    b.send_message(message_id="pd-2", sender="a", receiver="b",
                   claims=(BeliefClaim("pd_axis", "x", "v2", False, 1),), deliver_at=2, sent_time=1)
    from simulation.scheduling import ExternalInput
    rcfg = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("b",), decision_subjects=("b",))
    sched = (ExternalInput.time_signal("sig4-pd", 4, ("a",)),)
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    deliver_log = []
    orig_deliver = b.deliver_due

    def del_wrap(*a, **kw):
        ret = orig_deliver(*a, **kw)
        deliver_log.append((b.runtime.clock().now, ret))
        return ret

    b.deliver_due = del_wrap
    did_fail = [d.delivery_id for d in b.cognition.deliveries() if d.message_id == "pd-2"][0]
    cog = b.cognition
    orig_do = cog._deliver_one
    state = {"failed_once": False}

    def flaky_do(did, now):
        if did == did_fail and not state["failed_once"]:
            state["failed_once"] = True
            raise RuntimeError("injected partial delivery failure")
        return orig_do(did, now)

    cog._deliver_one = flaky_do
    first_review_after_resume = []
    review_clock_log = []

    def review_spy(sid, **kw):
        review_clock_log.append((sid, b.runtime.clock().now))
        if sid == "b" and b.runtime.clock().now >= 2 and not first_review_after_resume:
            first_review_after_resume.append(b.cognition.view_for("b").to_dict())
        return orig_review(sid, **kw)

    orig_review = r.session.review
    r.session.review = review_spy

    rep1 = r.run_until(4, budget=200)
    assert rep1.stop_reason == "delivery_blocked", \
        f"字段 delivery_blocked 部分投递失败且 PR04 未外抛时必须返回 delivery_blocked：{rep1.stop_reason}"
    assert rep1.now == 2 and b.runtime.clock().now == 2, \
        f"字段 delivery_blocked 投递受阻时禁止推进世界时钟：now={rep1.now}"
    assert not [t for s_id, t in review_clock_log if s_id == "b" and t == 2], \
        f"字段 first_review_visible_set 投递未齐前禁止提前审议半批：{review_clock_log}"
    ok_d_before = next(d for d in b.cognition.deliveries() if d.message_id == "pd-1")
    ok_snap_before = (ok_d_before.status, ok_d_before.delivered_at, ok_d_before.obs_seq)

    # 去掉外部故障后显式继续：只重试仍到期的 pending，已成功项不重复送达，首次审议已见全批两封
    cog._deliver_one = orig_do
    r.run_until(4, budget=500)
    t2_rets = [ret for (clk, ret) in deliver_log if clk == 2]
    assert t2_rets == [1, 1], \
        f"字段 delivery_blocked 恢复两次在 T2 的投递各成功 1 条（首次半批 1、补投剩余 1），实际 {t2_rets}"
    ok_d_after = next(d for d in b.cognition.deliveries() if d.message_id == "pd-1")
    assert (ok_d_after.status, ok_d_after.delivered_at, ok_d_after.obs_seq) == ok_snap_before, \
        f"字段 delivery_blocked 已成功投递的 pd-1 不得被重复投递（obs_seq 应保持）：{ok_snap_before} vs {(ok_d_after.status, ok_d_after.delivered_at, ok_d_after.obs_seq)}"
    d_fail = next(d for d in b.cognition.deliveries() if d.message_id == "pd-2")
    assert d_fail.status == "delivered" and d_fail.delivered_at == 2, f"字段 actual_delivery_time pd-2 补投时间：{d_fail.delivered_at}"
    assert len(b.cognition.delivery_errors()) == 1, f"字段 delivery_blocked 错误计数不应新增：{b.cognition.delivery_errors()}"
    assert first_review_after_resume and all(
        v in json.dumps(first_review_after_resume[0], ensure_ascii=False) for v in ("v1", "v2")), \
        f"字段 first_review_visible_set 恢复后首次审议前必须同时看到两封信：{bool(first_review_after_resume)}"


def check_s21_three_fault_reconcile_paths_counts():
    from simulation.planning import PendingReconciliationError
    from simulation.cognition import BeliefClaim

    def run_with_fault(kind):
        m, b, _ = fx.make_lamp_world(history_id=f"hist-s21-{kind}")
        rcfg = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
        from simulation.scheduling import ExternalInput
        sched = (ExternalInput.time_signal("s3", 3, ("a",)), ExternalInput.time_signal("s4", 4, ("a", "b")))
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        state = {"fired": False}

        if kind == "send_after_enqueue_raise":
            orig_send = b.send_message
            def send_hook(**kw):
                out = orig_send(**kw)
                if not state["fired"] and kw.get("message_id", "").startswith("pm-"):
                    state["fired"] = True
                    raise RuntimeError("injected after send_message enqueue")
                return out
            b.send_message = send_hook
        elif kind == "sync_after_execute_before_observe":
            orig_sync = b.sync_cognition
            orig_exec = b.execute_event
            def exec_hook(proposal, **kw):
                out = orig_exec(proposal, **kw)
                # commit_step 内部随后会调 branch.sync_cognition()
                return out
            b.execute_event = exec_hook
            def sync_hook(*a, **kw):
                # 只在交接写世界后首次 sync 抛错一次
                if not state["fired"] and b.runtime.execution_count() >= 1:
                    state["fired"] = True
                    raise RuntimeError("injected after event commit before cognition sync")
                return orig_sync(*a, **kw)
            b.sync_cognition = sync_hook
        elif kind == "before_write_event":
            orig_exec2 = b.execute_event
            def exec_fail_before(proposal, **kw):
                if not state["fired"] and proposal.event_type == "custody_transfer":
                    state["fired"] = True
                    raise RuntimeError("injected before event write")
                return orig_exec2(proposal, **kw)
            b.execute_event = exec_fail_before

        r.session.review  # bound check
        orig_rec = r.session.reconcile
        rec_calls = {"n": 0}
        def rec_spy(*a, **kw):
            rec_calls["n"] += 1
            return orig_rec(*a, **kw)
        r.session.reconcile = rec_spy

        rep1 = r.run_until(4, budget=500)
        assert rep1.stop_reason == "reconciliation_required" and r.session.has_pending_reconciliation, \
            f"{kind} 注入异常应返回 reconciliation_required 且保留 PR09 锁：{rep1.stop_reason}"
        # 锁定期间 budget=0 仍须报告锁且不调用业务
        rep_z = r.run_until(4, budget=0)
        assert rep_z.stop_reason == "budget_exhausted" and rep_z.counts["pending_reconciliation"] == 1
        # 恢复对账与继续
        r.session.reconcile = rec_spy  # reconcile 内部调用 session 原方法，无嵌套
        rep2 = r.run_until(4, budget=2000)
        assert not r.session.has_pending_reconciliation and rec_calls["n"] >= 1, \
            f"{kind} 对账后锁应解除且调用过原 session.reconcile：calls={rec_calls['n']}"
        # 回执与消息计数唯一性核对放在业务终局断言之前（变异若重发可精确命中 message_count）
        receipts = list(r.session.plan_book.receipts)
        assert len({x.command_id for x in receipts}) == len(receipts), \
            f"字段 S21_command_unique {kind} 同一命令出现多张落定回执"
        msg_envelopes_plan = [m for m in b.cognition.messages() if m.message_id.startswith("pm-")]
        assert len(msg_envelopes_plan) == 1, \
            f"字段 message_count 发信对账后计划消息信封必须恰好 1 封（不得重发）：{len(msg_envelopes_plan)}"
        actual = sfx.business_actual(b, r.session)
        exp = next(c["expected"] for c in _load_pr10_json()["cases"] if c["id"] == "S01")
        assert actual == exp, f"字段 S21_biz_after_reconcile {kind} 对账恢复后业务结果应与 S01 一致：{actual} vs {exp}"
        exec_recs = list(b.runtime.execution_records())
        assert len(exec_recs) == 2 and len({x.event_id.value for x in exec_recs}) == 2, \
            f"{kind} 两笔交接各写一次正式事件（不得重复执行）：{len(exec_recs)}"
        # 新观察次数核对：B>A 交接对 a 的个人观察只同步一次
        a_participant_obs_t2 = [o for o in b.cognition.view_for("a").observations
                                if o.observation_type == "participant" and o.learned_time == 2]
        assert len(a_participant_obs_t2) == 1, \
            f"字段 S21_obs_count 乙在 T2 交接对甲产生的个人观察须恰好 1 次：{len(a_participant_obs_t2)}"
        return rec_calls["n"]

    for k in ("send_after_enqueue_raise", "sync_after_execute_before_observe", "before_write_event"):
        run_with_fault(k)


def check_s22_true_conflict_lock_and_invalidated_release():
    from simulation.planning import PendingReconciliationError
    from simulation.cognition import BeliefClaim

    # 1) 真实信封冲突：同 message_id 异 deliver_at 保留待核对，反复 reconcile 不解锁不改外部不推进时钟
    m, b, _ = fx.make_lamp_world(history_id="hist-s22-conflict")
    rcfg = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=())
    orig_send = b.send_message
    def send_mut(**kw):
        kw2 = dict(kw)
        if kw.get("message_id", "").startswith("pm-"):
            kw2["deliver_at"] = 4
            out = orig_send(**kw2)
            b.send_message = orig_send
            raise RuntimeError("injected after mutated deliver_at send")
        return orig_send(**kw)
    b.send_message = send_mut
    r1 = r.run_until(4, budget=100)
    assert r1.stop_reason == "reconciliation_required" and r.session.has_pending_reconciliation
    receipts_before = len(r.session.plan_book.receipts)
    ext_due_before = b.cognition.deliveries()[0].deliver_at
    for _ in range(3):
        rk = r.run_until(4, budget=5)
        assert rk.stop_reason == "reconciliation_required" and r.session.has_pending_reconciliation
    assert b.runtime.clock().now == 1 and len(r.session.plan_book.receipts) == receipts_before and \
        b.cognition.deliveries()[0].deliver_at == ext_due_before == 4, \
        "字段 S22_lock_integrity 冲突待核对期间不得推进时钟、补假回执或改写外部信封"

    # 2) 确认未发生且条件失效走 invalidated 释放（故障夹具 + 真实 PR04 否定证据，不改时钟）
    from simulation.scheduling import ExternalInput
    m3, b3, _ = fx.make_lamp_world(history_id="hist-s22-invalidate-clean")
    rcfg2 = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    sched2 = (ExternalInput.time_signal("s3-inv", 3, ("a",)),)
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg2, schedule=sched2)

    # 单探针世界逐单位 step() 定位『T2 已投递、时钟 T2、尚无正式事件、未进入待核对』的单位序号
    mp, bp, rcfgp, schedp = sfx.build_lamp_setup(
        {"c_place": "office", "visibility": "participants", "b_policy": "cooperate",
         "seats": ["A", "B"], "public_time_signals": [{"at": 3, "to": ["A"]}], "external_inputs": []})
    rp = WorldRunner.start(mp, str(bp.history_id), config=rcfgp, schedule=schedp)
    found_budget = None
    for k in range(1, 60):
        rp.step()
        if bp.runtime.clock().now == 2 and any(e["kind"] == "deliver_due" and e["delivered_count"] >= 1 for e in rp.audit_log()) and \
                bp.runtime.execution_count() == 0 and not rp.has_pending_reconciliation:
            found_budget = k
            break
    assert found_budget is not None, "单探针应能找到『T2 已投递但尚未交接』的精确预算位置"
    r3.run_until(2, budget=found_budget)
    assert b3.runtime.clock().now == 2 and b3.runtime.execution_count() == 0 and not r3.has_pending_reconciliation

    orig_exec3 = b3.execute_event
    st3 = {"fired": False}
    failed_cid = []

    def exec_fail3(proposal, **kw):
        if proposal.event_type == "custody_transfer" and not st3["fired"]:
            st3["fired"] = True
            raise RuntimeError("injected before hand_to_A write")
        return orig_exec3(proposal, **kw)

    orig_commit3 = r3.session.commit_step

    def commit_capture(ticket, **kw):
        failed_cid.append(ticket.command_id)
        return orig_commit3(ticket, **kw)

    r3.session.commit_step = commit_capture
    b3.execute_event = exec_fail3
    rep_p = r3.run_until(4, budget=50)
    assert rep_p.stop_reason == "reconciliation_required" and b3.runtime.execution_count() == 0 and r3.has_pending_reconciliation
    assert failed_cid and failed_cid[-1]

    # 外部投递真实否定证据（negate=True，时钟仍为 T2）
    orig_del_b3 = b3.deliver_due
    fx.deliver_external_message(b3, sender="a", receiver="b",
                                claims=(BeliefClaim(fx.REQ_AXIS, "lamp", fx.REQ_OPEN_VAL, True, 2),),
                                deliver_at=2, update_mode="accept", tag="s22-cancel-neg")
    orig_del_b3()
    assert r3.session.current_public_intention("b") is None

    # 逐单位 step() 直到 PR09 待核对锁解除：该步只执行了一次 reconcile，invalidated 只释放不执行外部事件
    for _ in range(10):
        if not r3.has_pending_reconciliation:
            break
        st_one = r3.step()
    rec_summaries = [e["result_summary"] for e in r3.audit_log() if e["kind"] == "reconcile"]
    assert not r3.has_pending_reconciliation and any(s.get("invalidated") == 1 for s in rec_summaries), \
        f"字段 S22_invalidated 确认未写且意向失效必须经 invalidated 释放：{rec_summaries}"
    assert b3.runtime.execution_count() == 0 and b3.runtime.clock().now == 2 and \
        all(rcpt.command_id != failed_cid[-1] for rcpt in r3.session.plan_book.receipts), \
        f"字段 S22_no_stale_event invalidated 释放不得补执行旧交接或写其成功回执：exec={b3.runtime.execution_count()}"
    # 释放后运行器可继续跑完而不被旧锁卡死
    r3.run_until(4, budget=200)
    assert not r3.has_pending_reconciliation


def check_s26_dynamic_delivery_reschedule_and_far_jump_metrics():
    from simulation.scheduling import ExternalInput
    # 1) 停下查看后继续：执行间 enqueue 新增未来投递可被发现；改期使旧时间项不再投递
    m, b, _ = fx.make_lamp_world(history_id="hist-s26-dyn")
    b.send_message(message_id="old-m", sender="a", receiver="b",
                   claims=(BeliefClaim("resched_note", "lamp", "hello_rs", False, 1),),
                   deliver_at=2, sent_time=1, update_mode="accept")
    rcfg = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("a", "b"))
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=())
    r1 = r.run_until(1, budget=100)
    assert r1.now == 1
    ok1 = r.enqueue(ExternalInput.message("new-dyn-input", 3, "a", "b",
                                         (("dyn_axis", "lamp", "dyn_v", False, 3),), deliver_at=3, source="author"))
    ok2 = r.enqueue(ExternalInput.message("new-dyn-input", 3, "a", "b",
                                         (("dyn_axis", "lamp", "dyn_v", False, 3),), deliver_at=3, source="author"))
    assert ok1 is True and ok2 is False, f"字段 S26_idempotent_enqueue 相同外部输入重复登记须幂等：{ok1} {ok2}"
    did_old = [d.delivery_id for d in b.cognition.deliveries() if d.message_id == "old-m"][0]
    r.enqueue(ExternalInput.reschedule("rs-old-to-4", 2, did_old, 4))
    r2 = r.run_until(2, budget=200)
    d_old = next(d for d in b.cognition.deliveries() if d.message_id == "old-m")
    assert d_old.deliver_at == 4 and d_old.status == "pending" and d_old.delivered_at is None, \
        f"字段 actual_delivery_time 改期到 T4 后旧时间 T2 不得投递该项：{d_old.deliver_at} {d_old.status} {d_old.delivered_at}"
    assert not [o for o in b.cognition.view_for("b").observations if "hello_rs" in json.dumps(o.content, ensure_ascii=False)], \
        "字段 actual_delivery_time 旧时间 T2 不得让接收者观察到已改期的信件"
    r3 = r.run_until(3, budget=200)
    assert r3.now == 3 and b.cognition.view_for("a").belief_status("dyn_axis", "lamp", "dyn_v").value == "True", \
        f"字段 S26_new_delivery_discovered 运行间新增的未来投递必须被发现并在 T3 送达甲"
    r4 = r.run_until(4, budget=200)
    d_old_after = next(d for d in b.cognition.deliveries() if d.message_id == "old-m")
    assert d_old_after.delivered_at == 4 and d_old_after.deliver_at == 4, \
        f"字段 actual_delivery_time 改期项应在新时间 T4 投递（learned/delivered=4）：{d_old_after.delivered_at}"

    # 2) 空闲远跨度：只有一个未来信号时点，跨度 10 与 1,000,000 推进次数同阶且只有一次跨越空档的推进
    jump_targets = []
    for far in (10, 1000000):
        mm, bb, _ = fx.make_lamp_world(history_id=f"hist-s26-far-{far}")
        rc = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("a", "b"))
        sc = (ExternalInput.time_signal(f"far-sig-{far}", far, ("a",)),)
        rr = WorldRunner.start(mm, str(bb.history_id), config=rc, schedule=sc)
        adv_to = []
        orig_adv = bb.advance_clock
        def adv_spy(to, *a, _orig=orig_adv, **kw):
            adv_to.append((bb.runtime.clock().now, to))
            return _orig(to, *a, **kw)
        bb.advance_clock = adv_spy
        rep_f = rr.run_until(far, budget=500)
        assert rep_f.now == far
        # 记录非小步推进（跨越超过 1 时刻的长跳）
        long_jumps = [t for t in adv_to if t[1] - t[0] > 5]
        jump_targets.append((len(adv_to), long_jumps, rep_f.counts["advance_clock_calls"]))
    assert jump_targets[0][0] == jump_targets[1][0] and len(jump_targets[0][1]) == 1 and len(jump_targets[1][1]) == 1, \
        f"字段 S26_far_jump 只有一个未来时点时空档长短不应改变推进次数（都只有一次长跳）：{jump_targets}"


def check_s28_invalid_times_budgets_conflicts_and_report_leak():
    from simulation.scheduling import ExternalInput
    m, b, _ = fx.make_lamp_world(history_id="hist-s28-invalid")
    rcfg = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    sched = (ExternalInput.time_signal("sig-s28", 3, ("a",)),)
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)

    def snap():
        return (b.runtime.clock().now, r.session.plan_book.digest(), r.session.plan_book.book_version,
                tuple(l.content_digest() for l in r.session.goal_book.ledgers.values()),
                r._seat_cursor, tuple(sorted(x.reason_id for x in r._wake_pool)),
                len(r.audit_log()), tuple(sorted(r._inputs)))

    for bad_until in (float("nan"), float("inf"), float("-inf"), True, None, 0):
        s0 = snap()
        _expect_exc(SchedulingInputError, lambda u=bad_until: r.run_until(u, budget=5), "S28_bad_until")
        assert snap() == s0, f"字段 clock_delta 非法 until 拒绝前后状态必须完全一致：{bad_until}"
    for bad_budget in (-1, True, 1.5, None, float("nan")):
        s0 = snap()
        _expect_exc(SchedulingInputError, lambda bb=bad_budget: r.run_until(3, budget=bb), "S28_bad_budget")
        assert snap() == s0, f"字段 clock_delta 非法 budget 拒绝前后状态必须完全一致：{bad_budget}"

    # 预算 0 拒绝任何业务且不消耗单位
    s0 = snap()
    rz = r.run_until(3, budget=0)
    assert rz.stop_reason == "budget_exhausted" and snap() == s0, f"字段 clock_delta budget=0 不得改变状态/时钟"

    # 外部输入：唯一 ID 异内容、冲突改期、过去时间、已封闭时点拒绝且状态不变
    valid_in = ExternalInput.message("inp-u1", 3, "a", "b", (("k1", "lamp", "v1", False, 3),), deliver_at=3)
    assert r.enqueue(valid_in) is True
    assert r.enqueue(ExternalInput.from_dict(valid_in.to_dict())) is False, "同内容重复 input_id 须幂等返回 False"
    s0 = snap()
    _expect_exc(SchedulingInputError, lambda: r.enqueue(ExternalInput.message(
        "inp-u1", 3, "a", "b", (("k1", "lamp", "v_CHANGED", False, 3),), deliver_at=3)), "S28_input_id_conflict")
    assert snap() == s0, "字段 S28_input_conflict_state 同 ID 异内容拒绝前后状态须一致"
    _expect_exc(SchedulingInputError, lambda: r.enqueue(ExternalInput.message(
        "inp-past", 0, "a", "b", (("k1", "lamp", "v1", False, 0),), deliver_at=0)), "S28_past_input")

    # 跑到 T1 封闭后：对已封闭 T1 时点 enqueue(at=1) 必须拒绝且不改状态
    r.run_until(1, budget=200)
    assert b.runtime.clock().now == 1
    s1 = snap()
    _expect_exc(SchedulingInputError, lambda: r.enqueue(ExternalInput.message(
        "inp-closed-t1", 1, "a", "b", (("k1", "lamp", "v1", False, 1),), deliver_at=1)), "S28_closed_batch_input")
    assert snap() == s1, "字段 S28_closed_batch_state 向已封闭批次追写拒绝后状态须不变"
    # 相同目标冲突改期拒绝
    did = b.cognition.deliveries(status="pending")[0].delivery_id
    r.enqueue(ExternalInput.reschedule("rs-c1", 2, did, 3))
    s2 = snap()
    _expect_exc(SchedulingInputError, lambda: r.enqueue(ExternalInput.reschedule("rs-c2", 2, did, 4)),
                "S28_reschedule_conflict")
    assert snap() == s2, "字段 S28_reschedule_conflict_state 冲突改期拒绝后状态须不变"

    # 重复接管拒绝
    _expect_exc(SchedulingStateError, lambda: WorldRunner.start(
        m, str(b.history_id), config=rcfg, schedule=()), "S28_duplicate_takeover")

    # 报告不泄露隐藏信息：c_place=storehouse 与 Rejected 后台结果不出现在主体侧说明
    doc = _load_pr10_json()
    env5 = {**doc["defaults"], "c_place": "storehouse"}
    m5, b5, rcfg5, sched5 = sfx.build_lamp_setup(env5, history_id="hist-s28-leak")
    r5 = WorldRunner.start(m5, str(b5.history_id), config=rcfg5, schedule=sched5)
    rep5 = r5.run_until(4, budget=500)
    subj_txt = json.dumps(_plain_local(rep5.subjects), ensure_ascii=False)
    assert "storehouse" not in subj_txt and "Rejected" not in subj_txt and "a" in rep5.subjects, \
        f"字段 S28_report_leak 主体侧报告泄露隐藏位置或后台结果：{subj_txt}"
    assert len(rep5.researcher["turns"]) > 0 and rep5.subjects["a"] != rep5.researcher


# ---- 阶段 4：配套检查点、分叉、冻结归档与恢复 -----------------------------------------------

def _json_expected_for(case_id):
    return next(c["expected"] for c in _load_pr10_json()["cases"] if c["id"] == case_id)


def check_s23_t1_stable_fork_reschedule_and_restore_continuity():
    doc = _load_pr10_json()
    env = {**doc["defaults"]}
    # 额外加两条外部输入：一条 T1 已消费（收信），一条 T3 未来消费（未消费）——验证恢复后 consumed_input_ids 精确保留
    from simulation.scheduling import ExternalInput
    extra_early = ExternalInput.message("pre-t1-note", 1, "b", "a",
                                        (("plain_seed", "obj", "ok", False, 1),), deliver_at=1, source="seed")
    extra_late = ExternalInput.message("future-t3-note", 3, "b", "a",
                                       (("plain_later", "obj", "later", False, 3),), deliver_at=3, source="seed")

    # 基线连续一次跑完（含同样两条额外外部输入）
    m0, b0, rcfg0, sched0 = sfx.build_lamp_setup(env, history_id="hist-s23-baseline")
    r_base = WorldRunner.start(m0, str(b0.history_id), config=rcfg0, schedule=tuple(sched0) + (extra_early, extra_late))
    r_base.run_until(4, budget=2000)
    base_trace = _biz_trace_from_audit(r_base.audit_log(), b0, r_base.session)
    base_actual = sfx.business_actual(b0, r_base.session)
    assert base_actual["final_custodian"] == "C", base_actual

    # 测试支 1：同支 T1 稳定边界保存+恢复后继续 == 连续运行；且恢复后 _applied 已清空须重审才走
    m1, b1, rcfg1, sched1 = sfx.build_lamp_setup(env, history_id="hist-s23-samebranch")
    r1 = WorldRunner.start(m1, str(b1.history_id), config=rcfg1, schedule=tuple(sched1) + (extra_early, extra_late))
    r1.run_until(1, budget=500)
    assert b1.runtime.clock().now == 1
    consumed_at_save = tuple(r1.consumed_input_ids)
    assert "pre-t1-note" in consumed_at_save and "future-t3-note" not in consumed_at_save
    bundle = r1.save_runner_checkpoint()
    assert bundle.clock_now == 1 and bundle.consumed_input_ids == consumed_at_save
    r1_rest = restore_runner(m1, b1, bundle)
    assert r1_rest is not r1 and tuple(r1_rest.consumed_input_ids) == consumed_at_save, \
        f"字段 consumed_input_ids 恢复后必须完整保留已消费外部输入：{r1_rest.consumed_input_ids} vs {consumed_at_save}"
    # 旧引用立即失效（恢复更换会话后原引用仍失效）
    _expect_exc(SchedulingError, lambda: r1.run_until(2, budget=10), "S23_old_runner_ref_invalid_after_restore")
    r1_rest.run_until(4, budget=2000)
    tr1 = _biz_trace_from_audit([e for e in r1_rest.audit_log()], b1, r1_rest.session)
    # 比较业务结果与完整业务要素（审计游标从保存点续起，不含保存前回合日志）
    assert sfx.business_actual(b1, r1_rest.session) == base_actual, \
        f"字段 S23_restore_continuity 同支恢复终局须与连续运行一致：{sfx.business_actual(b1, r1_rest.session)} vs {base_actual}"
    assert r1_rest.consumed_input_ids == r_base.consumed_input_ids, \
        f"字段 consumed_input_ids 恢复续跑后最终消费集合须与连续运行完全一致：{r1_rest.consumed_input_ids} vs {r_base.consumed_input_ids}"
    # 未来那条外部输入在续跑中只被消费一次（不因旧输入丢失而重发）
    assert sum(1 for x in r1_rest.consumed_input_ids if x == "future-t3-note") == 1

    # 测试支 2：T1 保存并精确分叉出子支1与子支2；子支1改期请求投递到 T4 错过窗口，父支与子支2不变
    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(env, history_id="hist-s23-fork-parent")
    r_parent = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    r_parent.run_until(1, budget=500)
    bnd = r_parent.save_runner_checkpoint()
    parent_msgs_before = len(b2.cognition.messages())
    parent_led_before = r_parent.session.goal_book.ledger_for("a").content_digest()

    child1 = m2.fork(str(b2.history_id), at_checkpoint_id=bnd.world_checkpoint_id, history_id="hist-s23-child-early")
    child2 = m2.fork(str(b2.history_id), at_checkpoint_id=bnd.world_checkpoint_id, history_id="hist-s23-child-sib")
    rc1 = restore_runner(m2, child1, bnd)
    rc2 = restore_runner(m2, child2, bnd)
    assert bnd.world_checkpoint_id in {child1.fork_checkpoint_id, child2.fork_checkpoint_id}

    # 在子支1登记 T2 改期输入：将继承到的请求待投递项从 T2 改到 T4（只读找唯一 pending 请求投递）
    pend_req_dids = sorted(d.delivery_id for d in child1.cognition.deliveries(status="pending")
                           if d.receiver == "b")
    assert len(pend_req_dids) == 1, f"子支1 应继承恰 1 条待投递请求：{pend_req_dids}"
    rc1.enqueue(ExternalInput.reschedule("child-reschedule", 2, pend_req_dids[0], 4, source="child-author"))
    rc1.run_until(4, budget=2000)
    act_child1 = sfx.business_actual(child1, rc1.session)
    assert act_child1["attempts"] == [] and act_child1["final_custodian"] == "B", \
        f"字段 S23_child_missed_window 子支改期到 T4 后应错过交接窗口：{act_child1}"
    assert all(d.delivered_at == 4 for d in child1.cognition.deliveries()
               if d.delivery_id == pend_req_dids[0]), "子支改期项应在 T4 才投递（actual_delivery_time）"

    # 父支与兄弟子支各自继续（父支用原驱动，兄弟子支用其恢复驱动）→ 均不受子支1影响，得到 S01 正常终局
    r_parent.run_until(4, budget=2000)
    rc2.run_until(4, budget=2000)
    act_p = sfx.business_actual(b2, r_parent.session)
    act_sib = sfx.business_actual(child2, rc2.session)
    exp_s01 = _json_expected_for("S01")
    assert act_p == exp_s01 and act_sib == exp_s01, f"字段 S23_parent_sibling_unaffected 父支/兄弟支应保持原轨迹：{act_p} / {act_sib}"
    # 三者的目标书/计划书互不共享写污染：父支与兄弟支业务计划书完全一致，子支1与它们独立
    def norm_plan_book(sess):
        return (
            [(i.owner_id, i.goal_id, i.template_id, i.template_version, i.node_id, i.status, i.end_reason,
              i.progress_version, i.step_seq, i.request_code, i.supersedes)
             for i in sess.plan_book.instances],
            [(r.effect_kind, r.node_id, r.result, r.clock_now,
              r.action.get("action_type") if r.action else None) for r in sess.plan_book.receipts],
        )
    assert norm_plan_book(r_parent.session) == norm_plan_book(rc2.session), \
        "字段 S23_sibling_plan_diverged 子支1改期不得污染兄弟支规范化业务计划书"
    # 跨支规范化业务结果与基线连续运行一致（跨分支去除 command_id 等运行实例哈希）
    assert sfx.business_actual(b2, r_parent.session) == base_actual and \
        sfx.business_actual(child2, rc2.session) == base_actual


def check_s24_bundle_semantic_tamper_and_identity_rejections():
    from simulation.scheduling import checkpoint as cp_mod

    def make_saved_at_t(label_suffix):
        m, b, rcfg, sched = sfx.build_lamp_setup(
            {"c_place": "office", "visibility": "participants", "b_policy": "cooperate",
             "seats": ["A", "B"], "public_time_signals": [{"at": 3, "to": ["A"]},
                                                          {"at": 4, "to": ["A", "B"]}],
             "external_inputs": [{"kind": "wrong_receipt", "at": 2, "sender": "B", "to": "A",
                                  "mode": "accept", "custodian_claims": ["A"]}]},
            history_id=f"hist-s24-{label_suffix}")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        return m, b, r


    m_a, b_a, r_a = make_saved_at_t("base-a")
    r_a.run_until(2, budget=500)
    # 若 T2 非稳定边界则跑到 T3 后检查稳定；先找 T1/T2 稳定点：直接用 T1 包测语义
    m1, b1, r1 = make_saved_at_t("b1-t1")
    r1.run_until(1, budget=200)
    bnd1 = r1.save_runner_checkpoint()
    # 晚期稳定包：run_until(3) 会把 T3 时点工作完整跑完并封闭（select_time、时钟 3），T2 外部输入已消费
    m2, b2, r2 = make_saved_at_t("t3-stab")
    r2.run_until(3, budget=2000)
    assert r2._phase == "select_time" and b2.runtime.clock().now == 3 and not r2.has_pending_reconciliation
    bnd2 = r2.save_runner_checkpoint()
    assert bnd2.consumed_input_ids and bnd2.clock_now == 3

    def expect_semantic(label, fn, tag):
        e = _expect_exc(SchedulingCheckpointError, fn, label)
        assert tag in str(e), f"字段 S24_semantic_tag_{label} 必须到达指定语义校验 [{tag}]，实际错误：{e}"

    # 1) 配套错换：把 bnd1 的 plan_bundle 换成晚期 bnd2 的 plan_bundle（重算外层摘要）
    bad_swap = bnd1.recomputed_with_changes(
        plan_bundle=bnd2.plan_bundle, plan_bundle_id=bnd2.plan_bundle_id, plan_book_digest=bnd2.plan_book_digest)
    expect_semantic("swap_pair", lambda: restore_runner(m1, b1, bad_swap), "plan_pair_binding")

    # 2) 早期世界搭晚期日程：晚期 runner 消费/时刻字段 + 早期世界检查点与其配套 plan_bundle
    early_wcp = bnd1.world_checkpoint_id
    late_with_early_w = bnd2.recomputed_with_changes(
        world_checkpoint_id=bnd1.world_checkpoint_id, world_checkpoint_digest=bnd1.world_checkpoint_digest)
    expect_semantic("early_world_late_sched", lambda: restore_runner(m1, b1, late_with_early_w), "plan_pair_binding")

    late_pair_with_early_cp = bnd2.recomputed_with_changes(
        world_checkpoint_id=bnd1.world_checkpoint_id, world_checkpoint_digest=bnd1.world_checkpoint_digest,
        plan_bundle=bnd1.plan_bundle, plan_bundle_id=bnd1.plan_bundle_id, plan_book_digest=bnd1.plan_book_digest,
        plan_receipt_count=bnd1.plan_receipt_count)
    # 此时 world/plan 内部互相一致，但早期检查点世界时刻 != 晚期包 clock_now（或已消费时刻超出）
    expect_semantic("early_world_pair_late_clock", lambda: restore_runner(m1, b1, late_pair_with_early_cp),
                    "checkpoint_clock_binding")

    # 3) 重复消费：consumed_input_ids 中同一输入 ID 出现两次
    dup_consumed = bnd2.recomputed_with_changes(consumed_input_ids=bnd2.consumed_input_ids + (bnd2.consumed_input_ids[0],))
    expect_semantic("dup_consumed_ids", lambda: restore_runner(m2, b2, dup_consumed), "consumed_input_ids")
    # 消费记录声称消费了从未登记的 input_id
    unknown_consumed = bnd2.recomputed_with_changes(
        consumed_input_ids=bnd2.consumed_input_ids + ("never-registered-input",))
    expect_semantic("unknown_consumed", lambda: restore_runner(m2, b2, unknown_consumed), "consumed_input_ids")

    # 4) 篡改配置后只重算外层摘要（不更新内部 runner_config_inner_digest）
    tampered_cfg = {**dict(bnd1.runner_pure_config), "seats": list(reversed(bnd1.runner_pure_config["seats"]))}
    cfg_tamper = bnd1.recomputed_with_changes(runner_pure_config=tampered_cfg)
    expect_semantic("cfg_tamper_outer_only", lambda: restore_runner(m1, b1, cfg_tamper), "runner_config_digest")

    # 其他格式/未来包/前缀/未登记包：全部在任何业务写入前拒绝
    state_before = (b1.runtime.clock().now, r1.session.plan_book.digest(), len(b1.cognition.messages()))
    forged_unregistered = bnd1.recomputed_with_changes(source_history_id=bnd1.source_history_id,
                                                       audit_seq=bnd1.audit_seq + 5)
    # audit_seq 属合法字段修改，若外层自洽重算且未登记，须被登记/身份校验拒绝（且不改分支）
    _expect_exc(SchedulingCheckpointError, lambda: restore_runner(m1, b1, forged_unregistered), "unregistered_forged_bundle")
    assert (b1.runtime.clock().now, r1.session.plan_book.digest(), len(b1.cognition.messages())) == state_before

    # 未来包/错分支时点：把晚期 bnd2 恢复到仍在 T1 的 b1（且 b1 活跃会话状态与 bnd2 不符）
    _expect_exc(SchedulingCheckpointError, lambda: restore_runner(m1, b1, bnd2), "future_or_mismatched_bundle")
    assert (b1.runtime.clock().now, r1.session.plan_book.digest()) == (state_before[0], state_before[1])

    # 重复接管：同一恢复后仍活跃的包再次 restore 同一分支须拒绝且原活跃驱动继续可用
    m3, b3, rcfg3, sched3 = sfx.build_lamp_setup(doc_env := _load_pr10_json()["defaults"], history_id="hist-s24-dup-restore")
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=sched3)
    r3.run_until(1, budget=200)
    bnd3 = r3.save_runner_checkpoint()
    r3a = restore_runner(m3, b3, bnd3)
    assert r3._superseded, "恢复替换会话后旧 runner 必须标记为已取代"
    _expect_exc(SchedulingCheckpointError, lambda: restore_runner(m3, b3, bnd3), "duplicate_restore_takeover")
    # 合法新会话 r3a 未被失败重复接管破坏
    r3a.run_until(4, budget=500)
    assert sfx.business_actual(b3, r3a.session) == _json_expected_for("S01")


def check_s25_freeze_archive_old_ref_reject_and_half_save_guards():
    doc = _load_pr10_json()
    exp_s01 = _json_expected_for("S01")

    for op in ("freeze", "archive"):
        m, b, rcfg, sched = sfx.build_lamp_setup(doc["defaults"], history_id=f"hist-s25-{op}")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        r.run_until(1, budget=200)
        bnd = r.save_runner_checkpoint()
        if op == "freeze":
            m.freeze(str(b.history_id), reason="test")
        else:
            m.archive(str(b.history_id), reason="test")
        assert b.lifecycle == ("frozen" if op == "freeze" else "archived")
        pb_before = r.session.plan_book.digest()

        for label, fn in (
            ("run_until", lambda: r.run_until(4, budget=50)),
            ("step", lambda: r.step()),
            ("enqueue", lambda: r.enqueue(ExternalInput.time_signal("post-frz", 5, ("a",)))),
            ("save", lambda: r.save_runner_checkpoint()),
        ):
            _expect_exc(SchedulingError, fn, f"S25_{op}_old_ref_{label}")
        assert r.session.plan_book.digest() == pb_before, f"{op} 后旧引用拒写不得改动计划书"

        # 合法 resume 后，旧驱动仍不可继续写；经配套 restore_runner 恢复可继续且原引用仍失效
        m.resume(str(b.history_id), reason="resume")
        _expect_exc(SchedulingError, lambda: r.run_until(4, budget=50), f"S25_{op}_old_ref_after_resume")
        r_new = restore_runner(m, b, bnd)
        r_new.run_until(4, budget=1000)
        assert sfx.business_actual(b, r_new.session) == exp_s01, f"{op} 恢复继续终局须与 S01 一致"
        _expect_exc(SchedulingError, lambda: r.run_until(4, budget=50), f"S25_{op}_superseded_old_ref")

    # 半轮保存拒绝（预算停在非稳定阶段）
    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(doc["defaults"], history_id="hist-s25-half")
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    half_budget = None
    for k in range(1, 30):
        mp, bp, _ = fx.make_lamp_world(history_id=f"hist-s25-half-p-{k}")
        rp = WorldRunner.start(mp, str(bp.history_id), config=rcfg2, schedule=sched2)
        rp.run_until(4, budget=k)
        if rp._phase != "select_time":
            half_budget = k
            break
    assert half_budget is not None
    r2.run_until(4, budget=half_budget)
    pb2 = r2.session.plan_book.digest()
    _expect_exc(SchedulingError, lambda: r2.save_runner_checkpoint(), "S25_mid_round_save_rejected")
    assert r2.session.plan_book.digest() == pb2, "半轮保存拒绝不得改动状态"

    # 缺包空启动拒绝：子支携带规划检查点/请求前缀时普通 WorldRunner.start 不得绕过
    m3, b3, rcfg3, sched3 = sfx.build_lamp_setup(doc["defaults"], history_id="hist-s25-noprefix")
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=sched3)
    r3.run_until(1, budget=200)
    bnd3 = r3.save_runner_checkpoint()
    child = m3.fork(str(b3.history_id), at_checkpoint_id=bnd3.world_checkpoint_id)
    child_msgs_before = len(child.cognition.messages())
    e = _expect_exc(SchedulingError, lambda: WorldRunner.start(
        m3, str(child.history_id), config=rcfg3, schedule=()), "S25_plain_start_inherited_rejected")
    assert len(child.cognition.messages()) == child_msgs_before, "被拒绝的空启动不得改动子支消息"


# ---- 阶段 5：反硬编码追踪（S27）与小规模成本实验（C01–C04） ------------------------------------

PR10_COST_RESULTS = {}


def check_s27_no_case_dispatch_real_calls_traced_and_idle_subject():
    import ast
    from simulation.history import Branch
    from simulation.planning import PlanSession

    pkg_dir = ROOT / "simulation" / "scheduling"
    forbidden_names = {"lamp", "custodian", "lamp_request", "plan_reply", "request_code",
                       "S01", "S02", "S03", "S04", "S05", "S06", "S07", "S08", "A01", "A02", "A03"}
    for py in sorted(pkg_dir.glob("*.py")):
        tree = ast.parse(py.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                mod_names = []
                if isinstance(node, ast.ImportFrom):
                    mod_names.append(node.module or "")
                else:
                    mod_names.extend(a.name for a in node.names)
                for mn in mod_names:
                    assert "tests" not in mn and "fixture" not in mn and "scenarios" not in mn and "pr10_acceptance" not in mn, \
                        f"字段 S27_no_test_import 生产文件 {py.name} 禁止 import 测试/夹具/参照：{mn}"
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value not in forbidden_names, \
                    f"字段 S27_no_literal_dispatch 生产文件 {py.name} 出现案例/人物/灯专属字面量 {node.value!r}"
            if isinstance(node, ast.Compare):
                for comp in [node.left, *node.comparators]:
                    if isinstance(comp, ast.Constant) and isinstance(comp.value, str):
                        assert comp.value not in {"a", "b", "c"}, \
                            f"字段 S27_no_person_compare 生产文件 {py.name} 出现按单字母人物分派的比较：{comp.value}"

    # 类级真实调用追踪：任何 runner 对 review/preview_step/commit_step/deliver_due/advance_clock 的真实调用都必须经过原方法
    real_calls = {"review": [], "preview_step": [], "commit_step": [], "deliver_due": [], "advance_clock": []}
    orig_cls = {
        "review": PlanSession.review, "preview_step": PlanSession.preview_step, "commit_step": PlanSession.commit_step,
        "deliver_due": Branch.deliver_due, "advance_clock": Branch.advance_clock,
    }

    def wrap_cls(key, orig):
        def wrapped(self, *args, **kw):
            subj = getattr(self, "subject_id", None) or getattr(self, "history_id", None)
            arg0 = args[0] if args else None
            real_calls[key].append((str(subj), arg0 if isinstance(arg0, (str, int, float)) else type(arg0).__name__))
            return orig(self, *args, **kw)
        return wrapped

    for k, orig in orig_cls.items():
        setattr((PlanSession if k in ("review", "preview_step", "commit_step") else Branch), k, wrap_cls(k, orig))
    try:
        doc = _load_pr10_json()
        env = {**doc["defaults"]}
        mgr, br, rcfg, sched = sfx.build_lamp_setup(env, history_id="hist-s27-traced")
        r = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
        rep = r.run_until(4, budget=1000)
        assert rep.counts["review_calls"] == len(real_calls["review"]) and rep.counts["review_calls"] > 0, \
            f"字段 S27_real_call_trace review 自报计数须等于真实类方法调用数：{rep.counts['review_calls']} vs {len(real_calls['review'])}"
        assert rep.counts["preview_calls"] == len(real_calls["preview_step"]) and rep.counts["preview_calls"] > 0
        assert rep.counts["commit_calls"] == len(real_calls["commit_step"]) and rep.counts["commit_calls"] > 0
        assert rep.counts["deliver_due_calls"] == len(real_calls["deliver_due"]) and rep.counts["deliver_due_calls"] > 0
        assert rep.counts["advance_clock_calls"] == len(real_calls["advance_clock"]) and rep.counts["advance_clock_calls"] > 0
        base_actual = sfx.business_actual(br, r.session)
        base_biz = _biz_trace_from_audit(r.audit_log(), br, r.session)
    finally:
        for k, orig in orig_cls.items():
            setattr((PlanSession if k in ("review", "preview_step", "commit_step") else Branch), k, orig)

    # 增加空闲主体：座位插在 a、b 之间，分别测「非决策者空闲席」与「决策者但无触发目标空闲席」
    from simulation.motivation import SubjectProfile
    from dataclasses import replace as dc_replace
    for include_in_decision in (False, True):
        mgr2, br2, rcfg_base, sched2 = sfx.build_lamp_setup(env, history_id=f"hist-s27-idle-{include_in_decision}")
        scfg0 = rcfg_base.session_config
        prof_c = SubjectProfile("c", roles=("observer-idle",), known_object_ids=("lamp",),
                                sources=(("role_institution", "idle-c"),))
        scfg_idle = dc_replace(scfg0, profiles=tuple(list(scfg0.profiles) + [prof_c]),
                               goal_templates_by_subject=tuple(list(scfg0.goal_templates_by_subject) + [("c", ())]))
        seats_idle = ("a", "c", "b")
        dec_idle = ("a", "c", "b") if include_in_decision else ("a", "b")
        rcfg_idle = RunnerConfig(session_config=scfg_idle, seats=seats_idle, decision_subjects=dec_idle)
        ri = WorldRunner.start(mgr2, str(br2.history_id), config=rcfg_idle, schedule=sched2)
        ri.run_until(4, budget=1000)
        assert sfx.business_actual(br2, ri.session) == base_actual, \
            f"字段 idle_subject_invariance 增加空闲主体不得改变他人消息/尝试/交接/最终保管人：{sfx.business_actual(br2, ri.session)} vs {base_actual}"
        biz_idle = _biz_trace_from_audit(ri.audit_log(), br2, ri.session)
        ab_turns_base = [t for t in base_biz["turns"] if t[0] in ("a", "b")]
        ab_turns_idle = [t for t in biz_idle["turns"] if t[0] in ("a", "b")]
        assert ab_turns_idle == ab_turns_base, \
            f"字段 idle_subject_invariance 增加空闲席不得改变 a/b 的实际回合序列：{ab_turns_idle} vs {ab_turns_base}"


def check_c01_idle_span_cost():
    from simulation.scheduling.report import measure_peak_memory
    rows = []
    for far in (10, 1000000):
        m, b, rcfg = sfx.build_local_wake_env(2, prefix=f"far{str(far)[0]}_")
        from simulation.scheduling import ExternalInput
        sched = (ExternalInput.time_signal(f"far-signal-{far}", far, tuple(rcfg.seats[:1])),)
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        rep = r.run_until(far, budget=500)
        wall_only = rep.researcher["cost"]["wall_seconds"]
        # 内存跟踪独立另跑一次（不混入正常耗时测量）
        m2, b2, rcfg2 = sfx.build_local_wake_env(2, prefix=f"mem{str(far)[0]}_")
        sched2 = (ExternalInput.time_signal(f"far-signal-mem-{far}", far, tuple(rcfg2.seats[:1])),)
        _, peak_bytes = measure_peak_memory(lambda: (WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2), None)[0].run_until(far, budget=500))
        adv_targets = [e["to"] for e in r.audit_log() if e["kind"] == "advance_clock"]
        row = {
            "span_to": far, "now": rep.now, "advance_clock_calls": rep.counts["advance_clock_calls"],
            "long_jump_count": sum(1 for x in adv_targets if x > 5 and x == far),
            "deliver_due_calls": rep.counts["deliver_due_calls"],
            "review_calls_total": rep.counts["review_calls"],
            "due_items_after": rep.pending_count,
            "observation_scans": rep.counts["observation_scans"],
            "wall_seconds": round(wall_only, 6), "peak_bytes_memrun": peak_bytes,
        }
        assert rep.now == far and row["long_jump_count"] == 1 and adv_targets == [far], \
            f"字段 C01_single_jump 单个未来时点只应一次空档推进直达该时点：adv={adv_targets}"
        rows.append(row)
    assert rows[0]["advance_clock_calls"] == rows[1]["advance_clock_calls"], \
        f"字段 C01_span_invariance 跨度从 10 改到 1,000,000 推进次数必须不变：{rows}"
    PR10_COST_RESULTS["idle_span"] = rows


def check_c02_local_wake_scaling():
    from simulation.scheduling import ExternalInput
    from simulation.scheduling.report import measure_peak_memory
    rows = []
    for n in (4, 32, 128):
        m, b, rcfg = sfx.build_local_wake_env(n, prefix="lw")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=())
        rep_init = r.run_until(1, budget=n * 40)
        init_turns = sum(1 for e in r.audit_log() if e.get("kind") == "turn")
        assert init_turns == n, f"字段 C02_initial_takeover N={n} 初次接管每人至多一次初审，应 N={n} 实际 {init_turns}"
        target = rcfg.seats[n // 2]
        r.enqueue(ExternalInput.message(f"local-only-{n}", 2, target, "external-sender",
                                        (("need_signal", "obj", "go", False, 2),), deliver_at=2, source="exp"))
        turns_before = sum(1 for e in r.audit_log() if e.get("kind") == "turn")
        rev_spy = []
        orig_rev = r.session.review
        def rev_w(sid, _orig=orig_rev, **kw):
            rev_spy.append(sid)
            return _orig(sid, **kw)
        r.session.review = rev_w
        rep_st = r.run_until(2, budget=100)
        turns_after = sum(1 for e in r.audit_log() if e.get("kind") == "turn")
        r.session.review = orig_rev
        steady_turns = turns_after - turns_before
        assert steady_turns == 1 and rev_spy == [target], \
            f"字段 review_count N={n} 稳态单封定向信只应重审 1 名收件人 {target}：turns={steady_turns} rev={rev_spy}"
        rows.append({
            "n_subjects": n, "initial_turns": init_turns, "steady_review_turns": steady_turns,
            "steady_scanned_subjects": rep_st.counts["observation_scans"],
            "steady_review_calls": rep_st.counts["review_calls"],
            "wall_seconds_total": round(rep_init.researcher["cost"]["wall_seconds"] + rep_st.researcher["cost"]["wall_seconds"], 6),
            "queue_peak": r.metrics["queue_peak"],
        })
    PR10_COST_RESULTS["local_wake"] = rows


def check_c03_merged_wake_scaling():
    from simulation.scheduling import ExternalInput
    rows = []
    for k in (1, 8, 32):
        m, b, rcfg = sfx.build_local_wake_env(1, prefix="mg")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=())
        r.run_until(1, budget=50)
        target = rcfg.seats[0]
        for j in range(k):
            r.enqueue(ExternalInput.message(f"merge-{k}-{j}", 2, target, "external-sender",
                                            (("merge_note", f"item-{j}", "ok", False, 2),),
                                            deliver_at=2, source="exp", source_seq=j))
        t_before = sum(1 for e in r.audit_log() if e.get("kind") == "turn")
        rep = r.run_until(2, budget=200)
        turns = [e for e in r.audit_log() if e.get("kind") == "turn"][t_before:]
        assert len(turns) == 1, f"字段 review_count 同刻 k={k} 封信同批到达后收件人只应重审一次：{len(turns)}"
        refs_len = len(turns[0]["wake_basis"]["refs"])
        # 直接统计该收件人在时钟 2 新投递成功的消息数（不含 T1 初始：T1 无投递）
        delivered_at_2 = [d for d in b.cognition.deliveries() if d.status == "delivered" and d.delivered_at == 2 and d.receiver == target]
        assert len(delivered_at_2) == k and refs_len == k, \
            f"字段 C03_merge_counts k={k} 投递数与合并观察依据数都应为 k：delivered={len(delivered_at_2)} refs={refs_len}"
        rows.append({
            "k_messages": k, "delivered_count": len(delivered_at_2), "steady_review_turns": len(turns),
            "merged_wake_ref_count": refs_len, "deliver_due_calls_in_steady_call": rep.counts["deliver_due_calls"],
            "wall_seconds_steady": round(rep.researcher["cost"]["wall_seconds"], 6),
            "queue_peak": r.metrics["queue_peak"],
        })
    PR10_COST_RESULTS["merged_wake"] = rows


def check_c04_segmented_cost_modes():
    doc = _load_pr10_json()
    out = {}
    for case_id in ("S01", "S02"):
        spec = next(c for c in doc["cases"] if c["id"] == case_id)
        env = {**doc["defaults"], **spec["overrides"]}
        rows = []
        for mode in ("one_shot", "unit_step", "alt_013", "per_time"):
            # 时间测量不带 tracemalloc
            mgr, br, rcfg, sched = sfx.build_lamp_setup(env, history_id=f"hist-c04-{case_id}-{mode}")
            r = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=sched)
            wall_runs = []

            def drive_once():
                if mode == "one_shot":
                    r.run_until(4, budget=10000)
                elif mode == "unit_step":
                    for _ in range(500):
                        rep = r.step()
                        if rep.stop_reason == "quiescent" and rep.work_used == 0:
                            break
                elif mode == "alt_013":
                    bs = (0, 1, 3)
                    for i in range(1000):
                        rep = r.run_until(4, budget=bs[i % 3])
                        if rep.now == 4 and rep.stop_reason in ("horizon_reached", "quiescent") and rep.work_used == 0:
                            break
                else:
                    for t in (1, 2, 3, 4):
                        r.run_until(t, budget=2000)
                return True

            import time as _time
            t0 = _time.perf_counter()
            drive_once()
            wall_no_trace = _time.perf_counter() - t0

            # 独立跑一次记录内存峰值
            from simulation.scheduling.report import measure_peak_memory
            mgr2, br2, rcfg2, sched2 = sfx.build_lamp_setup(env, history_id=f"hist-c04-mem-{case_id}-{mode}")
            r2 = WorldRunner.start(mgr2, str(br2.history_id), config=rcfg2, schedule=sched2)
            def drive_mem():
                if mode == "one_shot":
                    r2.run_until(4, budget=10000)
                elif mode == "unit_step":
                    for _ in range(500):
                        rep = r2.step()
                        if rep.stop_reason == "quiescent" and rep.work_used == 0:
                            break
                elif mode == "alt_013":
                    bs = (0, 1, 3)
                    for i in range(1000):
                        rep = r2.run_until(4, budget=bs[i % 3])
                        if rep.now == 4 and rep.stop_reason in ("horizon_reached", "quiescent") and rep.work_used == 0:
                            break
                else:
                    for t in (1, 2, 3, 4):
                        r2.run_until(t, budget=2000)
            _, peak_b = measure_peak_memory(drive_mem)
            m = r.metrics
            rows.append({
                "mode": mode, "business_trace_hash": digest(_biz_trace_from_audit(r.audit_log(), br, r.session)),
                "reviews": m["reviews"], "previews": m["previews"], "commits": m["commits"],
                "deliver_due_calls": m["deliver_due_calls"], "advance_clock_calls": m["advance_clock_calls"],
                "queue_peak": m["queue_peak"], "wall_seconds_no_tracemalloc": round(wall_no_trace, 6),
                "peak_bytes_separate_memrun": peak_b,
            })
        hashes = {x["business_trace_hash"] for x in rows}
        assert len(hashes) == 1, f"字段 C04_cost_modes_biz_equal {case_id} 四模式业务摘要哈希必须相同：{hashes}"
        assert len({x["reviews"] for x in rows}) == 1 and len({x["commits"] for x in rows}) == 1, \
            f"字段 C04_extra_calls {case_id} 四模式真实 review/commit 总次数应一致（额外调用来自分段入口本身不计业务重审）"
        out[case_id] = rows
    PR10_COST_RESULTS["segmented_modes"] = out


# ---- 第一轮架构审计修复回归（R01–R05 对应评审 R1–R5） ------------------------------------------

def check_r01_restore_rejects_advanced_schedule_prefix_and_fork_control():
    from simulation.scheduling import SchedulingCheckpointError
    doc = _load_pr10_json()
    env = dict(doc["defaults"])
    m, b, rcfg, sched = sfx.build_lamp_setup(env, history_id="hist-r01-adv-parent")
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    r.run_until(1, budget=200)
    cp = r.save_runner_checkpoint()
    did = next(d.delivery_id for d in b.cognition.deliveries(status="pending") if d.receiver == "b")
    change_inp = ExternalInput.reschedule("change-r1", 2, did, 4, source="author")
    assert r.enqueue(change_inp) is True

    prefix_digest_with_change = r.schedule_state_digest()
    assert r.enqueue(ExternalInput.from_dict(change_inp.to_dict())) is False
    assert r.schedule_state_digest() == prefix_digest_with_change, \
        "字段 schedule_prefix_idempotent 同内容幂等重复登记不得改变业务日程摘要"

    gen_before = r.session.generation
    plan_d_before = r.session.plan_book.digest()
    led_d_before = [l.content_digest() for l in r.session.goal_book.ledgers.values()]
    exec_before = list(b.runtime.execution_records())
    inputs_before = {k: v.to_dict() for k, v in r._inputs.items()}
    consumed_before = tuple(r.consumed_input_ids)

    e = _expect_exc(SchedulingCheckpointError, lambda: restore_runner(m, b, cp), "schedule_prefix_stale_over_live_rejected")
    assert "schedule_prefix" in str(e), f"字段 schedule_prefix_diverged 应给出业务日程前缀拒绝标签：{e}"

    assert r.session.generation == gen_before and not r._superseded, \
        f"字段 schedule_prefix_reject_state 拒绝恢复不得使原会话失效：gen {gen_before}->{r.session.generation}"
    assert {k: v.to_dict() for k, v in r._inputs.items()} == inputs_before and \
        tuple(r.consumed_input_ids) == consumed_before and r.session.plan_book.digest() == plan_d_before and \
        [l.content_digest() for l in r.session.goal_book.ledgers.values()] == led_d_before and \
        list(b.runtime.execution_records()) == exec_before and b.runtime.clock().now == 1, \
        "字段 schedule_prefix_reject_state 拒绝恢复不得改变输入/消费位置/计划账本/执行账本"

    child = m.fork(str(b.history_id), at_checkpoint_id=cp.world_checkpoint_id, history_id="hist-r01-fork-from-p")
    rc = restore_runner(m, child, cp)
    assert "change-r1" not in [i.input_id for i in rc._inputs.values()] and \
        "change-r1" not in rc.consumed_input_ids, f"字段 schedule_fork_clean_inputs 新子支不应继承父支事后登记的改期：{list(rc._inputs)}"

    r.run_until(4, budget=2000)
    rc.run_until(4, budget=2000)
    assert sfx.business_actual(b, r.session)["final_custodian"] == "B" and "change-r1" in r.consumed_input_ids, \
        f"字段 schedule_parent_keeps_change 父支原驱动应保留改期并停在乙：{sfx.business_actual(b, r.session)}"
    assert sfx.business_actual(child, rc.session) == _json_expected_for("S01"), \
        f"字段 schedule_child_original_route 新子支按 P 原日程应正常交到丙：{sfx.business_actual(child, rc.session)}"

    # 正对照：同内容幂等重复登记与查询/计时指标不改变前缀，原地同前缀恢复仍成功
    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(env, history_id="hist-r01-clean-ctrl")
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    r2.run_until(1, budget=200)
    cp2 = r2.save_runner_checkpoint()
    for item in sched2:
        r2.enqueue(item)
    r2.metrics
    r2.audit_log()
    r2_rest = restore_runner(m2, b2, cp2)
    r2_rest.run_until(4, budget=2000)
    assert sfx.business_actual(b2, r2_rest.session) == _json_expected_for("S01"), \
        "字段 schedule_clean_in_place_restore 幂等重复与查询后原地恢复须保持原轨迹"


def check_r02_cross_runtime_cycle_and_same_generation_duplicate_guard():
    from simulation.scheduling import SchedulingCheckpointError
    doc = _load_pr10_json()
    env = dict(doc["defaults"])

    for label, ops in (
        ("freeze_twice", ("freeze", "freeze")),
        ("archive_twice", ("archive", "archive")),
        ("mixed_fa", ("freeze", "archive")),
        ("mixed_af", ("archive", "freeze")),
    ):
        m, b, rcfg, sched = sfx.build_lamp_setup(env, history_id=f"hist-r02-{label}")
        h = str(b.history_id)
        r_old = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        r_old.run_until(1, budget=200)
        cp = r_old.save_runner_checkpoint()
        cur_r = r_old
        prev_gen = r_old.session.generation
        for step_op in ops:
            if step_op == "freeze":
                m.freeze(h, reason=f"r02-{label}")
            else:
                m.archive(h, reason=f"r02-{label}")
            _expect_exc(SchedulingError, lambda: cur_r.run_until(4, budget=20), f"R02_old_ref_while_{step_op}")
            m.resume(h, reason="r02-resume")
            _expect_exc(SchedulingError, lambda: cur_r.run_until(4, budget=20), f"R02_old_ref_after_{step_op}_resume")
            prev_r = cur_r
            try:
                cur_r = restore_runner(m, b, cp)
            except SchedulingCheckpointError as e:
                raise AssertionError(f"字段 r02_cross_runtime_allowed 跨运行代次恢复同包不应被同代守卫误拦：{e}") from e
            assert cur_r is not prev_r and cur_r.session.generation > prev_gen and prev_r._superseded, \
                f"字段 r02_generation_advanced {label} 跨代恢复须安装新代次并取代旧驱动"
            prev_gen = cur_r.session.generation
            _expect_exc(SchedulingError, lambda pr=prev_r: pr.run_until(4, budget=20), f"R02_prev_driver_dead_{label}")
            assert b.runtime.clock().now == 1
        cur_r.run_until(4, budget=2000)
        assert sfx.business_actual(b, cur_r.session)["final_custodian"] == "C", f"{label} 跨代两轮恢复后续跑应到丙"

    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(env, history_id="hist-r02-same-gen-dup")
    r_orig = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    r_orig.run_until(1, budget=200)
    cp2 = r_orig.save_runner_checkpoint()
    r_first = restore_runner(m2, b2, cp2)
    gen_after_first = r_first.session.generation
    pb_before = r_first.session.plan_book.digest()
    e = _expect_exc(SchedulingCheckpointError, lambda: restore_runner(m2, b2, cp2), "R02_same_gen_duplicate_rejected")
    assert "duplicate" in str(e), f"字段 runner_duplicate_restore 同代重复装入应有明确标签：{e}"
    assert not r_first._superseded and r_first.session.generation == gen_after_first and \
        r_first.session.plan_book.digest() == pb_before and r_orig._superseded, \
        "字段 runner_duplicate_restore 同代重复拒绝不得顶替当前有效驱动或复活旧驱动"
    _expect_exc(SchedulingError, lambda: r_orig.run_until(4, budget=50), "R02_old_driver_cannot_revive")
    r_first.run_until(4, budget=2000)
    assert sfx.business_actual(b2, r_first.session) == _json_expected_for("S01"), "当前有效驱动应继续正常工作"



def check_r03_reschedule_time_order_static_and_atomic_batch():
    from simulation.scheduling import SchedulingCheckpointError
    doc = _load_pr10_json()
    env = dict(doc["defaults"])
    m, b, rcfg, sched = sfx.build_lamp_setup(env, history_id="hist-r03-main")
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    r.run_until(1, budget=200)
    did = next(d.delivery_id for d in b.cognition.deliveries(status="pending") if d.receiver == "b")

    # 1) 构造器与字典反序列化：new_due < at 一律拒绝并带明确字段标签
    e1 = _expect_exc(SchedulingInputError, lambda: ExternalInput.reschedule("bad-c", 2, did, 1), "reschedule_new_due_before_at_ctor")
    assert "reschedule_new_due_before_at" in str(e1) or "new_due" in str(e1)
    bad_dict = {"input_id": "bad-d", "kind": "reschedule", "at": 2, "new_due": 1, "target": did, "source": "t"}
    _expect_exc(SchedulingInputError, lambda: ExternalInput.from_dict(bad_dict), "R03_from_dict_new_due_lt_at")
    # new_due=at 构造合法（正对照静态边界）
    ok_eq = ExternalInput.reschedule("eq-at", 2, did, 2, source="t")
    assert ok_eq.new_due == 2 and ok_eq.at == 2

    # 2) start 批量 schedule 混入无效项整批拒绝：不建会话不占分支锁，随后干净 start 仍可用
    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(env, history_id="hist-r03-start-atomic")
    valid_rs = ExternalInput.reschedule("ok-pre", 2, did, 4).to_dict()
    bad_rs = dict(bad_dict, input_id="bad-pre", target=did)
    b_clock_before = b2.runtime.clock().now
    _expect_exc(SchedulingInputError, lambda: WorldRunner.start(
        m2, str(b2.history_id), config=rcfg2, schedule=(valid_rs, bad_rs)), "R03_start_mixed_rejected")
    assert b2.runtime.clock().now == b_clock_before and not b2.cognition.messages(), "start 拒绝不得写世界"
    r2_ok = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    assert r2_ok is not None, "被拒 start 不得留下占用分支的半成品会话或 runner 锁"

    # 3) enqueue 批量混合有效/无效：整批原子拒绝，合法项也不进注册表，时钟与计划不变
    snap0 = (b.runtime.clock().now, r.session.plan_book.digest(), set(r._inputs), tuple(r.consumed_input_ids))
    _expect_exc(SchedulingInputError, lambda: r.enqueue([valid_rs, bad_dict]), "R03_enqueue_mixed_batch_atomic")
    assert (b.runtime.clock().now, r.session.plan_book.digest(), set(r._inputs), tuple(r.consumed_input_ids)) == snap0, \
        "字段 R03_batch_atomic enqueue 混合批次必须整批拒绝，有效项也不得部分入队"

    # 4) 恢复反序列化路径拒绝含 new_due < at 的包（重算外层摘要），且目标会话与分支状态不变
    m3, b3, rcfg3, sched3 = sfx.build_lamp_setup(env, history_id="hist-r03-restore")
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=sched3)
    r3.run_until(1, budget=200)
    bnd = r3.save_runner_checkpoint()
    evil_inputs = list(bnd.registered_inputs) + [bad_dict]
    forged = bnd.recomputed_with_changes(registered_inputs=evil_inputs, remaining_input_ids=bnd.remaining_input_ids + ("bad-d",))
    gen_before = r3.session.generation
    _expect_exc(SchedulingError, lambda: restore_runner(m3, b3, forged), "R03_restore_deserialize_rejected")
    assert r3.session.generation == gen_before and not r3._superseded and b3.runtime.clock().now == 1, \
        "字段 R03_restore_reject_no_side_effect 恢复反序列化拒绝不得改变原会话代次或状态"

    # 5) 运行时才发现目标不存在或已经投递：抛明确诊断错误、不标 consumed、不改外部投递时间，绝不伪造改期成功
    # 新起两个干净世界分别验证目标不存在与目标已投递
    for mode in ("missing", "already_delivered"):
        mm, bb, rc, sc = sfx.build_lamp_setup(env, history_id=f"hist-r03-dyn-{mode}")
        if mode == "already_delivered":
            bb.send_message(message_id="msg-will-deliver", sender="b", receiver="a",
                            claims=(BeliefClaim("plain_info", "lamp", "ok", False, 1),), deliver_at=2, sent_time=1)
        rr = WorldRunner.start(mm, str(bb.history_id), config=rc, schedule=sc)
        rr.run_until(1, budget=200)
        target_did = ("[nonexistent]" if mode == "missing"
                      else next(d.delivery_id for d in bb.cognition.deliveries() if d.message_id == "msg-will-deliver"))
        if mode == "already_delivered":
            # 先让 T2 该信自然投递完（T2 内目标变 delivered），随后 enqueue 指向它的改期（at 在 T2 或稍后）
            rr.run_until(2, budget=500)
            assert next(d for d in bb.cognition.deliveries() if d.delivery_id == target_did).status == "delivered"
            at_decl = bb.runtime.clock().now + 1
            inp = ExternalInput.reschedule(f"rs-{mode}", at_decl, target_did, at_decl + 1)
        else:
            inp = ExternalInput.reschedule(f"rs-{mode}", 2, target_did, 3)
        assert rr.enqueue(inp) is True, "new_due>=at 的静态合法改期可登记，存在性留运行时核验"
        d_before = {d.delivery_id: (d.status, d.deliver_at, d.delivered_at) for d in bb.cognition.deliveries()}
        e = _expect_exc(SchedulingInputError, lambda: rr.run_until(4, budget=300), f"R03_runtime_diag_{mode}")
        expected_tag = "reschedule_missing_delivery" if mode == "missing" else "reschedule_not_pending"
        assert expected_tag in str(e), f"字段 {expected_tag} 运行期诊断应含明确标签：{e}"
        d_after = {d.delivery_id: (d.status, d.deliver_at, d.delivered_at) for d in bb.cognition.deliveries()}
        assert d_before == d_after and inp.input_id not in rr.consumed_input_ids, \
            f"字段 R03_no_fake_reschedule {mode} 失败改期不得标 consumed 或改写投递：consumed={rr.consumed_input_ids}"

    # 6) 正对照：new_due == at 与延至 T4 的真实执行都生效且正确送达
    for label, nd in (("eq_at", 2), ("to_4", 4)):
        mm, bb, rc, sc = sfx.build_lamp_setup(env, history_id=f"hist-r03-pos-{label}")
        # 预置一个非请求的外部 pending 消息投递到 T2，避免 a 的计划请求本身干扰断言定位
        bb.send_message(message_id=f"pos-target-{label}", sender="b", receiver="a",
                        claims=(BeliefClaim("pos_axis", "lamp", "pos_v", False, 1),), deliver_at=2, sent_time=1)
        rr = WorldRunner.start(mm, str(bb.history_id), config=rc, schedule=())
        target_did = next(d.delivery_id for d in bb.cognition.deliveries() if d.message_id == f"pos-target-{label}")
        rr.enqueue(ExternalInput.reschedule(f"pos-rs-{label}", 2, target_did, nd))
        rr.run_until(4, budget=500)
        d_res = next(d for d in bb.cognition.deliveries() if d.delivery_id == target_did)
        assert d_res.deliver_at == nd and d_res.delivered_at == nd, \
            f"字段 actual_delivery_time {label} new_due={nd} 应生效：deliver_at={d_res.deliver_at} delivered_at={d_res.delivered_at}"



def check_r04_signal_sender_priority_restore_and_provenance():
    from dataclasses import replace as dc_replace
    from simulation.cognition import BeliefClaim as BC

    # 空字符串不能用真假回退绕过：time_signal.sender 与 config.signal_sender 空串均在构造拒绝
    _expect_exc(SchedulingInputError, lambda: ExternalInput.time_signal("s-empty", 3, ("a",), sender=""), "R04_empty_input_sender")
    _expect_exc(SchedulingInputError, lambda: RunnerConfig(
        session_config=fx.build_session_config("cooperate"), seats=("a", "b"), signal_sender=""), "R04_empty_cfg_sender")

    # 配置 signal_sender="C"（映射为 c）生效于所有未单条指定 sender 的报时
    doc = _load_pr10_json()
    env = {**doc["defaults"], "signal_sender": "C"}
    m, b, rcfg, sched = sfx.build_lamp_setup(env, history_id="hist-r04-cfg")
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
    r.run_until(4, budget=500)
    got = sorted([(x.message_id, x.sender) for x in b.cognition.messages() if x.message_id.startswith("tsig-")])
    assert len(got) == 2 and all(s == "c" for _, s in got), f"字段 public_sender 配置 signal_sender=c 时两封 tsig 信封发件人都应为 c：{got}"
    # 真实接收人观察核对：观察的 origin_label 明确为公开报时通道而非角色主动发言
    for sid in ("a", "b"):
        v = b.cognition.view_for(sid)
        sig_obs = [o for o in v.observations if "public_time_signal" in json.dumps(o.content, ensure_ascii=False)]
        assert sig_obs and all(o.origin_label == "公开报时" for o in sig_obs), \
            f"字段 R04_signal_observation_origin 报时观察应标明公开报时来源标签：{[(o.origin_label) for o in sig_obs]}"
    tsig_audit = [e for e in r.audit_log() if e.get("kind") == "input" and e.get("input_kind") == "time_signal"]
    assert len(tsig_audit) == 2 and all(e.get("signal_sender_source") == "config_signal_sender" for e in tsig_audit), \
        f"字段 R04_sender_audit 审计须记录报时来源选择依据 config_signal_sender：{tsig_audit}"

    # 单条显式 sender 覆盖优先于配置 signal_sender；其余仍用配置
    m2, b2, rcfg2, _ = sfx.build_lamp_setup({"signal_sender": "C", "b_policy": "cooperate", "c_place": "office",
                                            "visibility": "participants", "external_inputs": [],
                                            "public_time_signals": [{"at": 3, "to": ["A"]}, {"at": 4, "to": ["A", "B"]}]},
                                            history_id="hist-r04-override")
    sch2 = list(sfx.build_lamp_setup({"public_time_signals": [{"at": 3, "to": ["A"]}, {"at": 4, "to": ["A", "B"]}],
                                    "b_policy": "cooperate", "c_place": "office", "visibility": "participants",
                                    "external_inputs": []})[3])
    from dataclasses import replace as drep
    sch2[0] = drep(sch2[0], sender="b")
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=tuple(sch2))
    r2.run_until(4, budget=500)
    tsig2 = sorted((x.sender, x.sent_time) for x in b2.cognition.messages() if x.message_id.startswith("tsig-"))
    assert tsig2 == sorted([("b", 3), ("c", 4)]), f"字段 public_sender 单条显式 sender=b 应覆盖配置 c，T4 仍用 c：{tsig2}"

    # 人物登记顺序无关 + 无配置默认来源兼容（默认来源确定性且不随 profiles 元组顺序改变）
    default_senders = []
    for rev_profiles in (False, True):
        m3, b3, rcfg3, sched3 = sfx.build_lamp_setup({**doc["defaults"], "b_policy": "silent"}, history_id=f"hist-r04-order-{rev_profiles}")
        scfg3 = rcfg3.session_config
        if rev_profiles:
            scfg3 = dc_replace(scfg3, profiles=tuple(reversed(scfg3.profiles)))
        rcfg3_r = RunnerConfig(session_config=scfg3, seats=rcfg3.seats, decision_subjects=rcfg3.decision_subjects)
        r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3_r, schedule=sched3)
        r3.run_until(4, budget=500)
        ts = sorted((x.sent_time, x.sender, x.visible_origin) for x in b3.cognition.messages() if x.message_id.startswith("tsig-"))
        default_senders.append(ts)
    assert default_senders[0] == default_senders[1] and len(default_senders[0]) == 2, \
        f"字段 R04_default_sender_order_invariant 无 signal_sender 配置时默认发件人不得随人物登记顺序改变：{default_senders}"

    # 恢复后 signal_sender 继续生效：T1 保存并分叉子支恢复后 T3/T4 报时仍用 c
    m4, b4, rcfg4, sched4 = sfx.build_lamp_setup({**doc["defaults"], "signal_sender": "C"}, history_id="hist-r04-restore")
    r4 = WorldRunner.start(m4, str(b4.history_id), config=rcfg4, schedule=sched4)
    r4.run_until(1, budget=200)
    cp4 = r4.save_runner_checkpoint()
    child4 = m4.fork(str(b4.history_id), at_checkpoint_id=cp4.world_checkpoint_id, history_id="hist-r04-child")
    rc4 = restore_runner(m4, child4, cp4)
    assert rc4.config.signal_sender == "c", "字段 R04_restore_signal_sender 恢复后 signal_sender 配置必须保留"
    rc4.run_until(4, budget=500)
    ts4 = [x.sender for x in child4.cognition.messages() if x.message_id.startswith("tsig-")]
    assert ts4 and all(s == "c" for s in ts4), f"字段 R04_restore_signal_sender 恢复后子支报时信封发件人仍应为 c：{ts4}"


def _r05_env_snapshot(br):
    return (sorted((m.message_id, m.sender, tuple(m.claims), m.text, m.sent_time, m.fact_time, m.update_mode, m.visible_origin)
                   for m in br.cognition.messages()),
            sorted((d.delivery_id, d.message_id, d.receiver, d.deliver_at, d.status, d.delivered_at)
                   for d in br.cognition.deliveries()))


def _r05_run_collision_variant(case_label, base_inp, expected_mid, pre_kwargs, start_clock, seed_clock):
    from simulation.cognition import BeliefClaim as BC
    m, b, _ = fx.make_lamp_world(history_id=f"hist-r05-{case_label}")
    b.advance_clock(seed_clock)
    kw = dict(message_id=expected_mid, sender="b", receiver="a",
              claims=(BC("public_time_signal", "public_clock", "3", False, 3),),
              deliver_at=3, sent_time=3, update_mode="accept", fact_time=3,
              observation_type="directed_message", text=None, visible_origin=None)
    kw.update(pre_kwargs)
    b.send_message(**kw)
    rcfg = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("a", "b"))
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=(base_inp,))
    before_env = _r05_env_snapshot(b)
    e = _expect_exc(SchedulingStateError, lambda: r.run_until(4, budget=100),
                    f"external_message_id_collision_{case_label}")
    assert "external_message_id_collision" in str(e)
    assert base_inp.input_id not in r.consumed_input_ids, \
        f"字段 consumed_input_ids {case_label} 冲突信封输入不得被标为已消费"
    assert _r05_env_snapshot(b) == before_env and b.runtime.clock().now == start_clock and \
        r.session.plan_book.receipts == () and not [x for x in r.audit_log() if x["kind"] == "turn"], \
        f"字段 R05_external_and_turns_untouched {case_label} 不得覆写外部信封、推进时钟或推进人物回合"


def check_r05_receiver_collision_negative_and_no_resend():
    from simulation.planning.model import digest as pdigest
    from simulation.cognition import BeliefClaim as BC
    base_inp = ExternalInput.time_signal("tsig-receiver-test", 3, ("a",), sender="b")
    mid = "tsig-" + pdigest(["pr10-tsig", base_inp.input_id])[:24]
    # 同 sent_time=3 仅收件人不同；另附探针式 sent_time 也不同的收件人错配负例
    _r05_run_collision_variant("same_sent_time_receiver", base_inp, mid, {"receiver": "c"}, 3, 3)

    doc = _load_pr10_json()
    m, b, rcfg, sch = sfx.build_lamp_setup(dict(doc["defaults"]), history_id="hist-r05-probe-receiver")
    from dataclasses import replace as drep
    sch2 = (drep(sch[0], sender="b"), sch[1])
    first = sch2[0]
    pmid = "tsig-" + pdigest(["pr10-tsig", first.input_id])[:24]
    b.send_message(message_id=pmid, sender="b", receiver="b",
                   claims=(BC("public_time_signal", "public_clock", "3", False, 3),),
                   deliver_at=3, sent_time=1, update_mode="accept", fact_time=3, observation_type="directed_message")
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sch2)
    _expect_exc(SchedulingStateError, lambda: r.run_until(4, budget=100), "external_message_id_collision_probe_receiver")
    assert first.input_id not in r.consumed_input_ids

    # 已消费输入的正常重复登记不得重新发送
    m3, b3, _ = fx.make_lamp_world(history_id="hist-r05-no-resend")
    sig_inp = ExternalInput.time_signal("tsig-once-only", 1, ("a",), sender="b")
    rcfg3 = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("b",), decision_subjects=("b",))
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=(sig_inp,))
    tsig_send_calls = []
    orig_send = b3.send_message

    def send_spy(**kw):
        if kw.get("message_id", "").startswith("tsig-"):
            tsig_send_calls.append(kw["message_id"])
        return orig_send(**kw)

    b3.send_message = send_spy
    for _ in range(20):
        if sig_inp.input_id in r3.consumed_input_ids:
            break
        r3.step()
    assert sig_inp.input_id in r3.consumed_input_ids and r3._last_closed_time is None
    assert r3.enqueue(ExternalInput.from_dict(sig_inp.to_dict())) is False
    r3.run_until(2, budget=200)
    assert len(tsig_send_calls) == 1 and len([m for m in b3.cognition.messages() if m.message_id == tsig_send_calls[0]]) == 1, \
        f"字段 message_count 已消费输入重复登记不得重发信封：{tsig_send_calls}"


def check_r06_delivery_collision_negative():
    from simulation.planning.model import digest as pdigest
    from simulation.cognition import BeliefClaim as BC
    base_inp = ExternalInput.time_signal("tsig-delivery-test", 3, ("a",), sender="b")
    mid = "tsig-" + pdigest(["pr10-tsig", base_inp.input_id])[:24]
    # 同 sent_time=3 仅 deliver_at 不同
    _r05_run_collision_variant("same_sent_time_delivery", base_inp, mid, {"deliver_at": 4}, 3, 3)

    doc = _load_pr10_json()
    m, b, rcfg, sch = sfx.build_lamp_setup(dict(doc["defaults"]), history_id="hist-r06-probe-delivery")
    from dataclasses import replace as drep
    sch2 = (drep(sch[0], sender="b"), sch[1])
    first = sch2[0]
    pmid = "tsig-" + pdigest(["pr10-tsig", first.input_id])[:24]
    b.send_message(message_id=pmid, sender="b", receiver="a",
                   claims=(BC("public_time_signal", "public_clock", "3", False, 3),),
                   deliver_at=4, sent_time=1, update_mode="accept", fact_time=3, observation_type="directed_message")
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sch2)
    _expect_exc(SchedulingStateError, lambda: r.run_until(4, budget=100), "external_message_id_collision_probe_delivery")
    assert first.input_id not in r.consumed_input_ids


def check_r07_other_single_field_and_identical_unowned_collision():
    from simulation.cognition import BeliefClaim as BC
    from simulation.planning.model import digest as pdigest
    base_inp = ExternalInput.time_signal("tsig-other-fields", 3, ("a",), sender="b")
    mid = "tsig-" + pdigest(["pr10-tsig", base_inp.input_id])[:24]
    variants = [
        ("baseline_identical_no_write_proof", {}),
        ("fact_time_only", {"fact_time": 2}),
        ("update_mode_only", {"update_mode": "keep_conflict"}),
        ("observation_type_only", {"observation_type": "participant"}),
        ("claims_only", {"claims": (BC("public_time_signal", "public_clock", "99", False, 3),)}),
        ("text_only", {"text": "unexpected-text"}),
        ("sender_source_only", {"sender": "c"}),
    ]
    for name, patch in variants:
        _r05_run_collision_variant(name, base_inp, mid, patch, 3, 3)



# ---- 第二轮复审修复回归（R08 对应 R6，R09/R10 对应 R7） -----------------------------------------

def check_r08_cross_generation_blocks_every_entry_before_write_and_restore():
    doc = _load_pr10_json()
    env = dict(doc["defaults"])

    def make_stale_runner(tag):
        m, b, rcfg, sched = sfx.build_lamp_setup(env, history_id=f"hist-r08-{tag}")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        r.run_until(1, budget=200)
        cp = r.save_runner_checkpoint()
        return m, b, r, cp

    t5_inp = ExternalInput.time_signal("late-t5", 5, ("a",))
    t5_inp_b = ExternalInput.time_signal("late-t5-b", 5, ("a",))

    # 各入口在完全独立的新世界上，resume 后第一次操作就是它，绝不先用另一入口触发失效
    for op_kind in ("freeze", "archive"):
        for entry in ("enqueue_single", "enqueue_batch", "run_until", "step", "save_checkpoint"):
            m, b, r, cp = make_stale_runner(f"{op_kind}-{entry}")
            h = str(b.history_id)
            getattr(m, op_kind)(h, reason="r08")
            m.resume(h, reason="r08")
            assert b.lifecycle == "active" and r._bound_runtime_id != str(b.runtime.runtime_id)

            snap = (
                r.schedule_state_digest(), len(r.audit_log()), b.runtime.clock().now,
                list(b.runtime.execution_records()), len(b.cognition.messages()),
                r.session.plan_book.digest(), set(r._inputs), tuple(r.consumed_input_ids),
                r._bound_runtime_id,
            )

            def call_entry():
                if entry == "enqueue_single":
                    return r.enqueue(t5_inp)
                if entry == "enqueue_batch":
                    return r.enqueue([t5_inp, t5_inp_b])
                if entry == "run_until":
                    return r.run_until(5, budget=50)
                if entry == "step":
                    return r.step()
                return r.save_runner_checkpoint()

            e = _expect_exc(SchedulingStateError, call_entry, f"r06_stale_runtime_rejected_{op_kind}_{entry}")
            assert "runner_stale_runtime" in str(e), \
                f"字段 r06_stale_runtime_rejected 跨代旧驱动拒绝须带 runtime 绑定标签：{e}"
            after = (
                r.schedule_state_digest(), len(r.audit_log()), b.runtime.clock().now,
                list(b.runtime.execution_records()), len(b.cognition.messages()),
                r.session.plan_book.digest(), set(r._inputs), tuple(r.consumed_input_ids),
                r._bound_runtime_id,
            )
            assert after == snap, \
                f"字段 r06_stale_runtime_rejected {op_kind}/{entry} 拒绝前后日程摘要/审计/世界/计划/绑定引用须全部不变"

    # 待核对状态下跨代身份同样不豁免（同代执行前缀变化可由对账处理，跨代 runtime 绝不可豁免）
    for op_kind in ("freeze", "archive"):
        m, b, r, cp = make_stale_runner(f"pending-{op_kind}")
        # 直接置会话级对账状态标记验证 _run 内对账分支同样先过跨代身份门（不经任何写入副作用）
        r._in_reconcile = True
        getattr(m, op_kind)(str(b.history_id), reason="r08-p")
        m.resume(str(b.history_id), reason="r08-p")
        snap_d = r.schedule_state_digest()
        _expect_exc(SchedulingStateError, lambda: r.run_until(5, budget=10), "r06_stale_runtime_rejected_pending_reconcile")
        assert r.schedule_state_digest() == snap_d and r._bound_runtime_id != str(b.runtime.runtime_id), \
            "字段 r06_stale_runtime_rejected 待核对状态也不得跨代重绑 runtime"

    # 正对照与干净恢复：上述未成功写入后 restore_runner 合法，旧驱动仍拒写，新驱动可登记 T5 且只消费一次并交到丙
    for op_kind in ("freeze", "archive"):
        m, b, r, cp = make_stale_runner(f"clean-{op_kind}")
        h = str(b.history_id)
        getattr(m, op_kind)(h, reason="r08-c")
        m.resume(h, reason="r08-c")
        try:
            r.enqueue(t5_inp)
        except SchedulingStateError:
            pass
        rr = restore_runner(m, b, cp)
        assert rr.enqueue(ExternalInput.time_signal("valid-t5", 5, ("a",))) is True
        rr.run_until(5, budget=500)
        assert "valid-t5" in rr.consumed_input_ids and rr.consumed_input_ids.count("valid-t5") == 1 and \
            "late-t5" not in rr.consumed_input_ids
        assert sfx.business_actual(b, rr.session)["final_custodian"] == "C", \
            f"字段 r06_restore_clean_after_reject 拒绝旧驱动后合法恢复须正常交到丙：{sfx.business_actual(b, rr.session)}"
        _expect_exc(SchedulingStateError, lambda: r.enqueue(t5_inp), "r06_old_driver_still_dead_after_restore")



def check_r09_enqueue_timing_four_points():
    doc = _load_pr10_json()

    def setup_r09(tag):
        m, b, rcfg, sched = sfx.build_lamp_setup(dict(doc["defaults"]), history_id=f"hist-r09-{tag}")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        r.run_until(1, budget=200)
        did = next(d.delivery_id for d in b.cognition.deliveries(status="pending") if d.receiver == "b")
        return m, b, r, did

    def learned_of_delivery(br, delivery_id):
        d = next(x for x in br.cognition.deliveries() if x.delivery_id == delivery_id)
        assert d.obs_seq is not None
        obs = br.cognition.view_for(d.receiver).observations[d.obs_seq - 1]
        return d, obs.learned_time

    # 1) before：T1 封闭后提前登记 T2 改期至 T4 → 灯留乙
    m_b, b_b, r_b, did_b = setup_r09("before")
    req_b = ExternalInput.reschedule("move", 2, did_b, 4)
    assert r_b.enqueue(req_b) is True
    r_b.run_until(4, budget=500)
    act_b = sfx.business_actual(b_b, r_b.session)
    assert act_b["final_custodian"] == "B" and act_b["attempts"] == [] and "move" in r_b.consumed_input_ids, act_b
    d_b, lt_b = learned_of_delivery(b_b, did_b)
    assert d_b.deliver_at == 4 and d_b.delivered_at == 4 and lt_b == 4, f"字段 learned_time before 改期后实际获知应为 4：{lt_b}"

    # 2) pre：run_until(2, budget=1) 仅推进时钟仍 pending，暂停在首次投递之前 → 接受改期并先改期再投递批
    m_p, b_p, r_p, did_p = setup_r09("pre")
    z = r_p.run_until(2, budget=1)
    assert z.now == 2 and z.work_used == 1 and did_p in [d.delivery_id for d in b_p.cognition.deliveries(status="pending")], \
        "pre 前置应只推进时钟到 T2 且请求仍 pending"
    assert r_p.enqueue(ExternalInput.reschedule("move", 2, did_p, 4)) is True, \
        f"字段 r07_pre_delivery_reread_accept 投递尚未发起时追加本刻改期应接受"
    try:
        r_p.run_until(4, budget=500)
    except SchedulingError as e:
        raise AssertionError(f"字段 r07_pre_delivery_reread 投递前重读接入未生效导致运行报错：{e}") from e
    act_p = sfx.business_actual(b_p, r_p.session)
    assert act_p == act_b and act_p["final_custodian"] == "B" and act_p["attempts"] == [] and \
        "move" in r_p.consumed_input_ids, f"字段 r07_pre_delivery_reread 预投递改期后须先改期再批投递，终局同 before：{act_p}"
    d_p, lt_p = learned_of_delivery(b_p, did_p)
    assert d_p.deliver_at == 4 and d_p.delivered_at == 4 and lt_p == lt_b == 4, \
        f"字段 learned_time pre 投递前改期后真实 learned_time 应为 4（与 before 一致）：lt={lt_p}"
    assert r_p.consumed_input_ids == r_b.consumed_input_ids, \
        f"字段 r07_pre_delivery_reread_consume_order pre 与 before 的实际消费顺序须一致：{r_p.consumed_input_ids} vs {r_b.consumed_input_ids}"
    # 审计相对顺序：move 输入接入事件在首个非空投递批次之前，且不重复消费
    seq_items = [i for i, e in enumerate(r_p.audit_log()) if e.get("kind") == "input" and e.get("input_id") == "move"]
    first_delivery_idx = next(i for i, e in enumerate(r_p.audit_log()) if e.get("kind") == "deliver_due" and e.get("delivered_count", 0) > 0)
    assert len(seq_items) == 1 and seq_items[0] < first_delivery_idx, \
        f"字段 r07_pre_delivery_reread 改期输入接入须发生在批投递之前且只消费一次：{seq_items} vs {first_delivery_idx}"

    # 3) post：T2 已投递、乙尚未行动时整批（未来输入 + 当前改期）拒绝，digest 不变，继续原路径灯归丙
    m_o, b_o, r_o, did_o = setup_r09("post")
    for _ in range(30):
        r_o.step()
        if did_o not in [d.delivery_id for d in b_o.cognition.deliveries(status="pending")]:
            break
    assert did_o not in [d.delivery_id for d in b_o.cognition.deliveries(status="pending")] and \
        b_o.runtime.execution_count() == 0, "post 前置应为已投递且未发生交接"
    d_before = r_o.schedule_state_digest()
    inputs_before = {k: v.to_dict() for k, v in r_o._inputs.items()}
    cons_before = tuple(r_o.consumed_input_ids)
    bad_batch = [ExternalInput.time_signal("future-after-post", 5, ("a",)),
                 ExternalInput.reschedule("move", 2, did_o, 4)]
    _expect_exc(SchedulingInputError, lambda: r_o.enqueue(bad_batch), "r07_post_delivery_rejected_batch")
    assert r_o.schedule_state_digest() == d_before and {k: v.to_dict() for k, v in r_o._inputs.items()} == inputs_before and \
        tuple(r_o.consumed_input_ids) == cons_before, \
        f"字段 r07_post_delivery_atomic post 整批拒绝不得部分登记（未来输入也不得写入）：diff"
    r_o.run_until(4, budget=500)
    assert sfx.business_actual(b_o, r_o.session) == _json_expected_for("S01"), \
        f"字段 r07_post_continue_original post 拒绝新输入后继续原路径须与 S01 一致：{sfx.business_actual(b_o, r_o.session)}"
    assert "move" not in r_o.consumed_input_ids and "future-after-post" not in r_o.consumed_input_ids, \
        "字段 r07_post_batch_atomic 被拒批次内未来输入也不得被消费"

    # 4) future：run_until(2, budget=2) 后仅登记未来 T5 报时 → 正常接受并消费
    m_f, b_f, r_f, _ = setup_r09("future")
    r_f.run_until(2, budget=2)
    assert r_f.enqueue(ExternalInput.time_signal("future-sig", 5, ("a",))) is True
    r_f.run_until(5, budget=500)
    assert "future-sig" in r_f.consumed_input_ids and r_f.consumed_input_ids.count("future-sig") == 1 and \
        sfx.business_actual(b_f, r_f.session)["final_custodian"] == "C", "future 输入登记与终局须正常"


def check_r10_enqueue_delivery_rules_extended_cases():
    from simulation.cognition import BeliefClaim as BC

    # 1) 部分投递失败后：当前时刻追加（单条与混合批量）一律 SchedulingInputError 且原子不变；未来输入可登记；去故障恢复不重送
    m, b, _ = fx.make_lamp_world(history_id="hist-r10-partfail")
    b.send_message(message_id="pf-1", sender="a", receiver="b",
                   claims=(BC("pf_note", "x", "v1", False, 1),), deliver_at=2, sent_time=1)
    b.send_message(message_id="pf-2", sender="a", receiver="b",
                   claims=(BC("pf_note", "x", "v2", False, 1),), deliver_at=2, sent_time=1)
    rcfg = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("b",), decision_subjects=("b",))
    r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=())
    did_fail = next(d.delivery_id for d in b.cognition.deliveries() if d.message_id == "pf-2")
    cog = b.cognition
    orig_do = cog._deliver_one
    st = {"fired": False}

    def flaky(did, now):
        if did == did_fail and not st["fired"]:
            st["fired"] = True
            raise RuntimeError("injected partial fail")
        return orig_do(did, now)

    cog._deliver_one = flaky
    rep = r.run_until(4, budget=200)
    assert rep.stop_reason == "delivery_blocked" and b.runtime.clock().now == 2, rep.stop_reason
    d1_before = next((d.status, d.delivered_at, d.obs_seq) for d in b.cognition.deliveries() if d.message_id == "pf-1")
    dsnap0 = r.schedule_state_digest()
    cur_in = ExternalInput.message("cur-after-block", 2, "b", "a", (("late_note", "x", "y", False, 2),), deliver_at=2)
    fut_in = ExternalInput.time_signal("fut-after-block", 5, ("a",))
    _expect_exc(SchedulingInputError, lambda: r.enqueue(cur_in), "r07_delivery_blocked_no_append")
    _expect_exc(SchedulingInputError, lambda: r.enqueue([fut_in, cur_in]), "r07_delivery_blocked_no_batch_partial")
    assert r.schedule_state_digest() == dsnap0 and "fut-after-block" not in r._inputs, \
        "字段 r07_delivery_blocked_atomic 投递受阻后追加当前时刻或混合批次拒绝不得改动日程/部分写入"
    assert r.enqueue(fut_in) is True, "投递受阻期间未来时点输入仍应允许登记"
    cog._deliver_one = orig_do
    r.run_until(5, budget=500)
    d1_after = next((d.status, d.delivered_at, d.obs_seq) for d in b.cognition.deliveries() if d.message_id == "pf-1")
    assert d1_after == d1_before and "cur-after-block" not in r.consumed_input_ids and "fut-after-block" in r.consumed_input_ids, \
        f"字段 r07_recovery_no_redeliver 恢复后已成功项不得重送、被拒当前输入不得消费：{d1_after}"

    # 1b) 待对账阶段同样禁止向当前时刻追写外部输入（保留待核对锁，digest 不变）
    m1b, b1b, _ = fx.make_lamp_world(history_id="hist-r10-reconcile-lock")
    rcfg1b = RunnerConfig(session_config=fx.build_session_config("cooperate"), seats=("a", "b"))
    r1b = WorldRunner.start(m1b, str(b1b.history_id), config=rcfg1b, schedule=())
    orig_sb = b1b.send_message
    fired1b = {"v": False}

    def sb_fail(**kw):
        if not fired1b["v"] and kw.get("message_id", "").startswith("pm-"):
            fired1b["v"] = True
            raise RuntimeError("inject send fault for reconcile lock")
        return orig_sb(**kw)

    b1b.send_message = sb_fail
    rep_l = r1b.run_until(4, budget=50)
    assert rep_l.stop_reason == "reconciliation_required" and r1b.has_pending_reconciliation
    dlock = r1b.schedule_state_digest()
    _expect_exc(SchedulingInputError, lambda: r1b.enqueue(ExternalInput.time_signal("cur-in-lock", 1, ("a",))),
                "r07_reconcile_current_input_forbidden")
    assert r1b.schedule_state_digest() == dlock and r1b.has_pending_reconciliation, \
        "字段 r07_reconcile_lock_untouched 待核对期当前刻输入拒绝后不得改变日程或清除锁"

    # 2) 同刻二轮：在 T2 已进入后续轮次且批次未封闭时，禁止向 T2 当前时刻追加输入
    doc = _load_pr10_json()
    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(dict(doc["defaults"]), history_id="hist-r10-round2")
    # 单探针找 T2 内 round_no >= 1 且批次仍开的 step 次数
    mp, bp, rcfgp, schedp = sfx.build_lamp_setup(dict(doc["defaults"]), history_id="hist-r10-round2-probe")
    rp = WorldRunner.start(mp, str(bp.history_id), config=rcfgp, schedule=schedp)
    steps_to_r2 = None
    for k in range(1, 80):
        rp.step()
        if rp._batch_time == 2 and bp.runtime.clock().now == 2 and rp._round_no >= 1:
            steps_to_r2 = k
            break
    assert steps_to_r2 is not None, "应存在 T2 同刻二轮暂停点"
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    for _ in range(steps_to_r2):
        r2.step()
    assert r2._batch_time == 2 and b2.runtime.clock().now == 2 and r2._round_no >= 1
    d2_before = r2.schedule_state_digest()
    _expect_exc(SchedulingInputError, lambda: r2.enqueue(
        ExternalInput.message("r2-cur-msg", 2, "a", "b", (("r2x", "lamp", "v", False, 2),), deliver_at=2)),
        "r07_same_time_round2_forbidden")
    assert r2.schedule_state_digest() == d2_before, "字段 r07_round2_digest_unchanged 同刻二轮当前刻输入拒绝后日程摘要须不变"

    # 3) 重复预算零：pre 位置登记前后连续多次 budget=0 不消费、不改摘要、不影响后续接受与执行
    m3, b3, rcfg3, sched3 = sfx.build_lamp_setup(dict(doc["defaults"]), history_id="hist-r10-zero")
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=sched3)
    r3.run_until(1, budget=200)
    r3.run_until(2, budget=1)
    did3 = next(d.delivery_id for d in b3.cognition.deliveries(status="pending") if d.receiver == "b")
    r3.enqueue(ExternalInput.reschedule("move-zero", 2, did3, 4))
    dsnap3 = r3.schedule_state_digest()
    ccons3 = tuple(r3.consumed_input_ids)
    for _ in range(3):
        rz = r3.run_until(4, budget=0)
        assert rz.stop_reason == "budget_exhausted" and rz.work_used == 0
    assert r3.schedule_state_digest() == dsnap3 and tuple(r3.consumed_input_ids) == ccons3 and b3.runtime.clock().now == 2, \
        "字段 r07_zero_budget_repeat 重复 budget=0 不得消费输入或改变游标/摘要/时钟"
    r3.run_until(4, budget=500)
    assert sfx.business_actual(b3, r3.session)["final_custodian"] == "B" and "move-zero" in r3.consumed_input_ids, \
        "重复零预算后恢复正常运行仍须按已登记改期停在乙"

    # 4) 同刻多输入中途插入：排在已接入输入之前拒绝且不重跑；插到中间按 source_seq 顺序接入且各只消费一次
    m4, b4, _ = fx.make_lamp_world(history_id="hist-r10-insert")
    ia = ExternalInput.message("in-a", 2, "a", "b", (("ins_note", "x", "v10", False, 2),), deliver_at=4, source_seq=10)
    ic = ExternalInput.message("in-c", 2, "a", "b", (("ins_note", "x", "v30", False, 2),), deliver_at=4, source_seq=30)
    rcfg4 = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("b",), decision_subjects=("b",))
    # 探针定位第一条已消费、第二条未消费的步数
    mp4, bp4, _ = fx.make_lamp_world(history_id="hist-r10-insert-probe2")
    rcfg4p = RunnerConfig(session_config=fx.build_session_config("silent"), seats=("b",), decision_subjects=("b",))
    rp4 = WorldRunner.start(mp4, str(bp4.history_id), config=rcfg4p, schedule=(ia, ic))
    k_mid = None
    for k in range(1, 40):
        rp4.step()
        if "in-a" in rp4.consumed_input_ids and "in-c" not in rp4.consumed_input_ids:
            k_mid = k
            break
    assert k_mid is not None, "应能定位 T2 intake 已消费第一条而第二条未消费的暂停点"
    r4 = WorldRunner.start(m4, str(b4.history_id), config=rcfg4, schedule=(ia, ic))
    created_vals = []
    orig_sm4 = b4.send_message

    def sm_spy4(**kw):
        for cl in kw.get("claims", ()):
            if cl.axis == "ins_note":
                created_vals.append(cl.value)
        return orig_sm4(**kw)

    b4.send_message = sm_spy4
    for _ in range(k_mid):
        r4.step()
    assert tuple(r4.consumed_input_ids) == ("in-a",), f"应只消费了 in-a：{r4.consumed_input_ids}"
    d_mid = r4.schedule_state_digest()
    early = ExternalInput.message("in-early", 2, "a", "b", (("ins_note", "x", "v05", False, 2),), deliver_at=4, source_seq=5)
    e_ord = _expect_exc(SchedulingInputError, lambda: r4.enqueue(early), "r07_intake_order_reject_early")
    assert "intake_order" in str(e_ord), f"应给出接入顺序标签：{e_ord}"
    assert r4.schedule_state_digest() == d_mid and created_vals == ["v10"], \
        f"字段 r07_intake_order_reject_state 排前插入拒绝不得改状态或重跑已接入输入：{created_vals}"
    mid_in = ExternalInput.message("in-mid", 2, "a", "b", (("ins_note", "x", "v20", False, 2),), deliver_at=4, source_seq=20)
    assert r4.enqueue(mid_in) is True, "按显式来源序号插到尚未接入空位的输入应被接受"
    r4.run_until(4, budget=500)
    assert created_vals == ["v10", "v20", "v30"], f"字段 r07_mid_insert_creation_order 实际创建顺序须按 source_seq：{created_vals}"
    cons_rel = [x for x in r4.consumed_input_ids if x in ("in-a", "in-mid", "in-c")]
    assert cons_rel == ["in-a", "in-mid", "in-c"] and len(cons_rel) == 3, \
        f"字段 r07_mid_insert_consume_order 消费顺序须各一次且有序：{r4.consumed_input_ids}"

    # 5) 已投递后相同 ID 幂等重复返回 False 不重发；同 ID 异内容仍拒绝
    m5, b5, rcfg5, sched5 = sfx.build_lamp_setup(dict(doc["defaults"]), history_id="hist-r10-idem")
    r5 = WorldRunner.start(m5, str(b5.history_id), config=rcfg5, schedule=sched5)
    r5.run_until(1, budget=200)
    # T1 请求投递发生在 T2；T2 投递开始后，重投 T1 已登记的报时输入（T3/T4 schedule 中尚未消费的未来项可构造已消费项测）
    sig_t1 = ExternalInput.time_signal("tsig-dup-check", 1, ("a",))
    m5, b5, _ = fx.make_lamp_world(history_id="hist-r10-idem2")
    r5 = WorldRunner.start(m5, str(b5.history_id), config=rcfg5, schedule=(sig_t1,))
    send_cnt = []
    orig_s5 = b5.send_message

    def s5_spy(**kw):
        send_cnt.append(kw["message_id"])
        return orig_s5(**kw)

    b5.send_message = s5_spy
    # 跑完整个 T1（含投递与回合），然后 T2 暂停后继续同 ID 幂等重复（即便已封闭批次/已投递，幂等重复不写入也不抛冲突）
    r5.run_until(1, budget=200)
    n_sends_before = len(send_cnt)
    assert sig_t1.input_id in r5.consumed_input_ids
    assert r5.enqueue(ExternalInput.from_dict(sig_t1.to_dict())) is False, \
        "字段 input_idempotent_repeat 已消费同 ID 同内容重复请求须按幂等契约返回 False"
    assert len(send_cnt) == n_sends_before, "幂等重复不得触发任何重发"



def check_r11_conflict_reschedule_invariant_across_budget():
    doc = _load_pr10_json()
    env = dict(doc["defaults"])

    # 对预算 1（首条未消费时暂停）与预算 2（首条已消费、投递未开始时暂停）均须按同一 reschedule_conflict 拒绝第二条
    baseline = None
    for bgt in (1, 2):
        m, b, rcfg, sched = sfx.build_lamp_setup(env, history_id=f"hist-r11-b{bgt}")
        r = WorldRunner.start(m, str(b.history_id), config=rcfg, schedule=sched)
        r.run_until(1, budget=200)
        did = next(d.delivery_id for d in b.cognition.deliveries(status="pending") if d.receiver == "b")
        first = ExternalInput.reschedule("rs-first", 2, did, 4, source_seq=0)
        assert r.enqueue(first) is True
        z = r.run_until(2, budget=bgt)
        assert z.now == 2 and z.work_used == bgt
        # 第二条要求仍在 T2 送达（new_due=2 == at=2 静态合法，但与本刻已生效/待执行改期冲突）
        second = ExternalInput.reschedule("rs-second", 2, did, 2, source_seq=0)
        snap_d = r.schedule_state_digest()
        e = _expect_exc(SchedulingInputError, lambda: r.enqueue(second),
                        f"reschedule_conflict_budget_invariant_b{bgt}")
        assert "reschedule_conflict" in str(e), \
            f"字段 reschedule_conflict 预算 {bgt} 拒绝第二条须源于同刻冲突规则本身，而非附带规则：{e}"
        assert r.schedule_state_digest() == snap_d and "rs-second" not in r._inputs and \
            "rs-second" not in r.consumed_input_ids, \
            f"字段 reschedule_conflict_reject_clean 预算 {bgt} 拒绝后不得部分写入或消费第二条"

        # 混合批量（第二条冲突 + 未来 T5 报时）同样整批拒绝且原子不变
        fut = ExternalInput.time_signal("t5-fut-r11", 5, ("a",))
        _expect_exc(SchedulingInputError, lambda: r.enqueue([fut, second]),
                    f"reschedule_conflict_batch_atomic_b{bgt}")
        assert r.schedule_state_digest() == snap_d and "t5-fut-r11" not in r._inputs, \
            f"字段 reschedule_conflict 预算 {bgt} 混合批次拒绝后不得部分写入"

        r.run_until(4, budget=1000)
        act = sfx.business_actual(b, r.session)
        assert act["final_custodian"] == "B" and act["attempts"] == [] and \
            "rs-first" in r.consumed_input_ids and "rs-second" not in r.consumed_input_ids, \
            f"字段 reschedule_conflict_history_b{bgt} 仅预算不同不得改变最终保管人/交接：{act}"
        d_req = next(x for x in b.cognition.deliveries() if x.delivery_id == did)
        assert d_req.deliver_at == 4 and d_req.delivered_at == 4, \
            f"字段 actual_delivery_time 预算 {bgt} 下请求应按首条有效改期在 T4 送达：{d_req.deliver_at}"
        cur = (act, r.consumed_input_ids)
        if baseline is None:
            baseline = cur
        else:
            assert cur == baseline, f"字段 reschedule_conflict_budget_biz_eq 不同预算最终业务结果与消费顺序须一致：{cur} vs {baseline}"

    # 正对照 A：同 target 同 at 但相同 new_due 不构成冲突（不同 ID 顺序键在后，允许幂等意图并存）
    m2, b2, rcfg2, sched2 = sfx.build_lamp_setup(env, history_id="hist-r11-pos-same-due")
    r2 = WorldRunner.start(m2, str(b2.history_id), config=rcfg2, schedule=sched2)
    r2.run_until(1, budget=200)
    did2 = next(d.delivery_id for d in b2.cognition.deliveries(status="pending") if d.receiver == "b")
    r2.enqueue(ExternalInput.reschedule("rs-a", 2, did2, 4))
    r2.run_until(2, budget=2)  # 第一条已消费、投递未开始
    assert r2.enqueue(ExternalInput.reschedule("rs-b-same-due", 2, did2, 4)) is True, \
        "同 target 同 at 且同 new_due 的两条指令不应误判为冲突"
    r2.run_until(4, budget=1000)
    assert sfx.business_actual(b2, r2.session)["final_custodian"] == "B", "同值改期后仍应按延迟到 T4 停在乙"

    # 正对照 B：不同时点 at 的先后连续改期不冲突（T1 先改到 T4，T3 再改到 T5）
    m3, b3, rcfg3, sched3 = sfx.build_lamp_setup(env, history_id="hist-r11-pos-diff-at")
    r3 = WorldRunner.start(m3, str(b3.history_id), config=rcfg3, schedule=sched3)
    r3.run_until(1, budget=200)
    did3 = next(d.delivery_id for d in b3.cognition.deliveries(status="pending") if d.receiver == "b")
    r3.enqueue(ExternalInput.reschedule("rs-at2", 2, did3, 4))
    r3.enqueue(ExternalInput.reschedule("rs-at3", 3, did3, 5))
    r3.run_until(5, budget=1000)
    d3 = next(x for x in b3.cognition.deliveries() if x.delivery_id == did3)
    assert d3.deliver_at == 5 and d3.delivered_at == 5 and sfx.business_actual(b3, r3.session)["final_custodian"] == "B", \
        f"字段 reschedule_diff_at_valid 不同生效时刻的连续改期应合法依次生效：deliver_at={d3.deliver_at}"


def check_sg01_runner_rejects_non_none_review_budget():
    doc = _load_pr10_json()
    env = dict(doc["defaults"])
    mgr, br, rcfg, schedule = sfx.build_lamp_setup(env, history_id="sg01-review-budget")
    assert rcfg.session_config.review_budget is None

    # start 拒绝 0、1、3 等非 None 预算：抛参数错 SchedulingInputError 且不留活动 runner 占位
    for rb in (0, 1, 3):
        bad_cfg = replace(rcfg, session_config=replace(rcfg.session_config, review_budget=rb))
        err = _expect_exc(
            SchedulingInputError,
            lambda bad_cfg=bad_cfg: WorldRunner.start(mgr, str(br.history_id), config=bad_cfg, schedule=schedule),
            f"SG01_start_rejects_review_budget_{rb}")
        assert "review_budget" in str(err), str(err)

    # 正对照：被拒绝的尝试没有留下占用该分支的活动 runner，默认 None 配置随后可正常启动与运行
    runner = WorldRunner.start(mgr, str(br.history_id), config=rcfg, schedule=schedule)
    rep = runner.run_until(env["until"], budget=2000)
    assert rep.now == env["until"], f"字段 SG01_default_none_continues 默认预算应正常跑到终点：{rep.now}"

    # restore_runner 对非 None review_budget 同样在任何恢复写入前抛 SchedulingInputError
    import types
    fake_bundle = types.SimpleNamespace(
        plan_bundle=types.SimpleNamespace(config_snapshot={"review_budget": 1}))
    err_r = _expect_exc(
        SchedulingInputError,
        lambda: restore_runner(mgr, br, fake_bundle),
        "SG01_restore_rejects_review_budget")
    assert "review_budget" in str(err_r), str(err_r)
    # 正对照：在独立分支上以默认 review_budget=None 短跑后保存检查点，restore_runner 正常恢复接管
    mgr2, br2, rcfg2, schedule2 = sfx.build_lamp_setup(env, history_id="sg01-restore-positive")
    r2 = WorldRunner.start(mgr2, str(br2.history_id), config=rcfg2, schedule=schedule2)
    r2.run_until(1, budget=500)
    bundle2 = r2.save_runner_checkpoint()
    assert bundle2.plan_bundle.config_snapshot.get("review_budget") is None
    restored2 = restore_runner(mgr2, br2, bundle2)
    assert restored2 is not r2 and restored2.session is not None

CHECKS = [
    ('Q01 ExternalInput 三类构造深冻结与往返一致', check_q01_external_input_freeze_and_roundtrip),
    ('Q02 ExternalInput 非法时间极性参数拒绝', check_q02_external_input_invalid_rejected),
    ('Q03 RunnerConfig 席位与决策者边界摘要', check_q03_runner_config_validation_and_digest),
    ('Q04 纯队列接入类别与显式来源序号稳定排序', check_q04_agenda_intake_order_invariant),
    ('Q05 纯队列最早时点与 until 边界选择', check_q05_agenda_time_selection_boundaries),
    ('Q06 同批唤醒理由合并去重与同号异内容拒绝', check_q06_agenda_merge_reasons_and_dedup),
    ('Q07 轮转游标推进与席位参与者排序', check_q07_agenda_rotation_and_seat_order),
    ('Q08 RunReport 深冻结与研究者主体报告分离', check_q08_run_report_frozen_and_separated_views),
    ('Q09 调度分级入口注册与原生筛选断言守卫', check_q09_scheduling_tiered_runner_and_native_guards),
    ('S01 铜灯自主推进配合一次调用', check_s01_cooperate_once_run),
    ('S02 铜灯自主推进拒绝一次调用', check_s02_refuse_once_run),
    ('S03 铜灯自主推进沉默一次调用', check_s03_silent_once_run),
    ('S04 铜灯请求改期到 T4 一次调用', check_s04_reschedule_once_run),
    ('S05 丙隐藏缺席致交接拒绝一次调用', check_s05_hidden_place_reject_once_run),
    ('S06 仅行为者可见下未尝试交接', check_s06_actor_only_visibility_once_run),
    ('S07 错误收据误导后尝试被拒', check_s07_wrong_receipt_once_run),
    ('S08 冲突证据致冲突待审不抢跑', check_s08_conflict_evidence_once_run),
    ('S09 非库房档案询问换主体物件模板时间唤醒', check_s09_non_custody_archive_scheduler_wakeup),
    ('S10 提前同刻迟到投递 learned_time 与首次审议', check_s10_delivery_timing_learned_time_and_first_review),
    ('S11 同批冲突信一次审议与真实 Both', check_s11_conflicting_batch_one_review_and_both),
    ('S12 同刻新发信下一轮投递与插入顺序无关', check_s12_same_time_new_letter_next_round_and_insertion_order),
    ('S13 无 T3 报时不得偷用世界时间', check_s13_no_visible_time_signal_no_t3_attempt),
    ('S14 隐藏丙在场缺席成对同依据不同结果', check_s14_hidden_presence_pair_identical_basis_diff_result),
    ('S15 唯一物品争用一次有效转出与两人轮转', check_s15_single_item_contention_and_two_participant_rotation),
    ('S16 席位首轮反转连续轮转改名换序不变', check_s16_seat_rotation_reverse_rename_shuffle_and_no_loop),
    ('S17 零预算零副作用与完结重复幂等', check_s17_zero_budget_no_side_effects_and_finished_idempotent),
    ('S18 四种预算模式与三暂停点业务轨迹一致', check_s18_four_budget_modes_and_explicit_pause_points),
    ('S19 同刻循环上限防绕过与静止未解决', check_s19_same_time_loop_limit_and_quiescent_unresolved),
    ('S20 同批部分投递失败拦截与恢复不重送', check_s20_partial_delivery_failure_blocks_then_recovers),
    ('S21 三类提交异常对账计数与单次落定', check_s21_three_fault_reconcile_paths_counts),
    ('S22 真冲突保留锁与失效路径释放', check_s22_true_conflict_lock_and_invalidated_release),
    ('S26 动态投递发现改期生效与远跳计量', check_s26_dynamic_delivery_reschedule_and_far_jump_metrics),
    ('S28 非法时间预算输入冲突拒绝与报告不泄密', check_s28_invalid_times_budgets_conflicts_and_report_leak),
    ('S23 T1 稳定保存分叉改期与恢复连续一致', check_s23_t1_stable_fork_reschedule_and_restore_continuity),
    ('S24 配套包四类语义篡改与身份重复拒绝', check_s24_bundle_semantic_tamper_and_identity_rejections),
    ('S25 冻结归档旧引用拒写与半轮缺包保护', check_s25_freeze_archive_old_ref_reject_and_half_save_guards),
    ('S27 反硬编码真实调用追踪与空闲主体隔离', check_s27_no_case_dispatch_real_calls_traced_and_idle_subject),
    ('C01 空闲跨度单次推进与内存分测小实验', check_c01_idle_span_cost),
    ('C02 局部唤醒初审与稳态单人重审小实验', check_c02_local_wake_scaling),
    ('C03 多信同批合并一次重审小实验', check_c03_merged_wake_scaling),
    ('C04 分段续跑成本与队列峰值对照小实验', check_c04_segmented_cost_modes),
    ('R01 业务日程前缀保护旧包恢复与新子支分叉正对照', check_r01_restore_rejects_advanced_schedule_prefix_and_fork_control),
    ('R02 跨运行代次重复恢复放行与同代重复拒绝', check_r02_cross_runtime_cycle_and_same_generation_duplicate_guard),
    ('R03 改期时间静态一致性拒绝与批量原子保护', check_r03_reschedule_time_order_static_and_atomic_batch),
    ('R04 报时发件来源优先级与恢复及通道来源审计', check_r04_signal_sender_priority_restore_and_provenance),
    ('R05 收件人同号信封独立负例与已消费防重发', check_r05_receiver_collision_negative_and_no_resend),
    ('R06 送达时间同号信封独立负例', check_r06_delivery_collision_negative),
    ('R07 同发送时刻单字段变体与无写入凭据拒绝', check_r07_other_single_field_and_identical_unowned_collision),
    ('R08 跨代旧驱动全入口拒写且合法恢复不受污染', check_r08_cross_generation_blocks_every_entry_before_write_and_restore),
    ('R09 外部输入登记四点时序（改期接入前中后与未来）', check_r09_enqueue_timing_four_points),
    ('R10 投递受阻二轮零预算插入顺序与幂等边界', check_r10_enqueue_delivery_rules_extended_cases),
    ('R11 同刻冲突改期拒绝不受计算预算影响', check_r11_conflict_reschedule_invariant_across_budget),
    ("SG01 runner 拒绝非 None review_budget 止血且默认配置正对照通过", check_sg01_runner_rejects_non_none_review_budget),
]


def _case_id_of_name(name: str) -> str:
    import re as _re
    m = _re.match(r"^([A-Z]+\d+)(?:\s|$)", name)
    return m.group(1) if m else name


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled 检测到 Python 断言被关闭（sys.flags.optimize={sys.flags.optimize}），拒绝运行测试")
        return 1
    only = os.environ.get("SCHEDULING_FILTER")
    exact_id = os.environ.get("SCHEDULING_CASE_ID")
    active_filters = [k for k, v in (("SCHEDULING_FILTER", only), ("SCHEDULING_CASE_ID", exact_id)) if v]
    if os.environ.get("GITHUB_ACTIONS") == "true" and active_filters:
        print(f"字段 ci_filter_forbidden CI 环境禁止筛选变量缩小回归：{active_filters}")
        return 1
    if only and exact_id:
        print("字段 ambiguous_filter 不能同时设置 SCHEDULING_FILTER 与 SCHEDULING_CASE_ID")
        return 1
    if exact_id:
        selected = [item for item in CHECKS if _case_id_of_name(item[0]) == exact_id or item[0] == exact_id]
        if not selected:
            print(f"字段 case_zero_match SCHEDULING_CASE_ID={exact_id!r} 零匹配：未命中任何用例")
            return 1
        if len(selected) > 1:
            print(f"字段 case_ambiguous SCHEDULING_CASE_ID={exact_id!r} 命中多项用例：{[n for n, _ in selected]}")
            return 1
        print(f"定向实际命中用例: {[n for n, _ in selected]}")
    elif only:
        selected = [item for item in CHECKS if only in item[0]]
        if not selected:
            print(f"字段 filter_zero_match SCHEDULING_FILTER={only!r} 零匹配：未命中任何用例")
            return 1
    else:
        selected = CHECKS
    failed = 0
    for name, fn in selected:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001
            print(f"FAIL {name}: {type(e).__name__}: {e}")
            failed += 1
        else:
            print(f"PASS {name}")
    total = len(selected)
    print(f"\n{total} 项检查 | {failed} 项失败" if failed else f"\n{total} 项检查 | 全部通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
