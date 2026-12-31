#!/usr/bin/env python3
"""simulation/scheduling（有界自主运行与事件调度）独立回归套件。

Q01 起为模型与纯队列单测，S01 起对应 PR10 独立验收表；支持 SCHEDULING_CASE_ID 与 SCHEDULING_FILTER；不引 pytest。
"""
from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "simulation" / "tests"))

import planning_fixture as fx  # noqa: E402
from simulation.cognition import BeliefClaim  # noqa: E402

from simulation.scheduling.errors import (  # noqa: E402
    SchedulingCheckpointError, SchedulingError, SchedulingInputError, SchedulingStateError,
)
from simulation.scheduling.model import (  # noqa: E402
    ExternalInput, RunReport, RunnerConfig, WakeReason,
)
from simulation.scheduling import agenda, WorldRunner  # noqa: E402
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
    for k in ("messages", "attempts", "commits", "final_custodian"):
        assert actual[k] == exp[k], f"字段 {case_id}_{k} 预期 {exp[k]}，实际 {actual[k]}（stop={rep.stop_reason}）"
    assert br.runtime.execution_count() == len(exp["commits"]), \
        f"字段 {case_id}_commits_count 正式执行事件数不符：{br.runtime.execution_count()}"
    if case_id == "S04":
        ds = [d for d in br.cognition.deliveries() if d.message_id in {m.message_id for m in br.cognition.messages()}]
        req_deliveries = [d for d in ds if d.receiver == "b"]
        assert req_deliveries and all(d.deliver_at == 4 and d.delivered_at == 4 for d in req_deliveries), \
            f"字段 actual_delivery_time S04 改期后请求投递实际时间应为 4：{[(d.deliver_at, d.delivered_at, d.status) for d in req_deliveries]}"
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
