#!/usr/bin/env python3
"""simulation/cognition（主体观察、信息传播、信念与认知隔离）独立回归套件。

C01–C52 + 成对隐藏世界重点实验 + 依赖方向／只读／无硬编码守卫锁（不引 pytest）。
用法: python3 simulation/tests/run_cognition_tests.py    退出码: 0=全绿 1=有失败
"""
from __future__ import annotations

import ast
import hashlib
import json
import sys
import tempfile
from dataclasses import FrozenInstanceError, replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import Status, load_world_state  # noqa: E402
from simulation.runtime import SnapshotError, create_runtime  # noqa: E402
from simulation.execution import (EventProposal, ExecutionEngine,  # noqa: E402
                                  EffectiveWorld)
from simulation.execution.conditions import ConditionResult  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.execution.relocation import RelocationRule  # noqa: E402
from simulation.execution.rules import EffectSpec, EventRule  # noqa: E402
from simulation.execution.snapshot import ExecutionSnapshot  # noqa: E402

from simulation.cognition import (BeliefClaim, BeliefPolicy, CognitionAuditor,  # noqa: E402
                                  CognitionEngine, CognitionError,
                                  CognitionSnapshot, CognitionSnapshotError,
                                  DeliveryId, FeedbackRule, MessageId,
                                  ObservationId, SubjectView, VisibilityRule,
                                  load_cognition_snapshot, save_cognition_snapshot)
from simulation.cognition.identity import as_observation_id  # noqa: E402
from simulation.cognition.memory import Mind  # noqa: E402

BODY = "正文" * 80


# ---- 测试夹具工具 ---------------------------------------------------------

def _fm(lines, body=BODY):
    return "---\n" + "\n".join(lines) + f"\n---\n\n{body}\n"


def card(eid, type_="character", extra=""):
    lines = [f"id: {eid}", f"title: {eid}", f"type: {type_}", "author: t", "date: 2026-01-01",
             "status: canon", "load_bearing: false", "canon_refs: []", "conflicts_with: []",
             "depends_on: []", "superseded_by: null", "ai_assisted: false"]
    if extra:
        lines.append(extra.rstrip("\n"))
    return _fm(lines)


def ev_card(eid, kind, *, ws=1.0, by=(), to=(), obj=()):
    lines = [f"id: {eid}", f"title: {eid}", "type: event", "author: t", "date: 2026-01-01",
             "status: canon", "load_bearing: false", f"when_sort: {ws}", f"event_kind: {kind}"]
    for name, ids in (("by", by), ("to", to), ("object", obj)):
        if ids:
            lines.append(f"{name}:")
            lines.extend(f"- {x}" for x in ids)
    return _fm(lines)


def harbor_files(*, zhangsan_at="matou", extra=None):
    files = {
        "licheng": card("licheng", "character", "owns:\n- tongdeng"),
        "wangwu": card("wangwu"),
        "zhangsan": card("zhangsan"),
        "zhaoliu": card("zhaoliu"),
        "tongdeng": card("tongdeng", "item"),
        "matou": card("matou", "location"),
        "cangku": card("cangku", "location"),
        "ev-custody": ev_card("ev-custody", "custody", by=("licheng",), to=("licheng",), obj=("tongdeng",)),
        "ev-ml": ev_card("ev-ml", "move", obj=("licheng",), to=("matou",)),
        "ev-mw": ev_card("ev-mw", "move", obj=("wangwu",), to=("matou",)),
        "ev-mz": ev_card("ev-mz", "move", obj=("zhangsan",), to=(zhangsan_at,)),
        "ev-mzl": ev_card("ev-mzl", "move", obj=("zhaoliu",), to=("matou",)),
        "ev-mo": ev_card("ev-mo", "move", obj=("tongdeng",), to=("matou",)),
    }
    if extra:
        files.update(extra)
    return files


def make_world(tmp: Path, files: dict[str, str]) -> Path:
    root = Path(tmp) / f"world-{len(list(Path(tmp).glob('world-*')))}"
    (root / "entries").mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / "entries" / f"{name}.md").write_text(text, encoding="utf-8")
    return root


def dir_hashes(root: Path) -> dict[str, str]:
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file()}


def make_rt(tmp: Path, files=None, now=5.0):
    world = make_world(tmp, files or harbor_files())
    rt = create_runtime(load_world_state(world))
    if now is not None:
        rt.advance_clock(now)
    return rt, world


def _advance_to(rt, t):
    now = rt.clock().now
    if now is None or t > now:
        rt.advance_clock(t)
    return t


def _due(rt, eng, t):
    _advance_to(rt, t)
    return eng.deliver_due()


def std_rules():
    return [
        VisibilityRule(rule_id="vr-part", event_type="custody_transfer",
                       observation_type="participant", receiver_mode="roles",
                       match_roles=("actor", "receiver"), priority=10,
                       visible_fields=("custodian", "place", "objects"), label="交接双方"),
        VisibilityRule(rule_id="vr-wit", event_type="custody_transfer",
                       observation_type="witness", receiver_mode="at_location",
                       watchers=("zhaoliu", "zhangsan", "licheng"),
                       require_same_location=True, priority=5,
                       visible_fields=("custodian",), label="现场目击"),
    ]


def exec_engine(rt, extra_rules=(), edges=(("matou", "cangku"), ("cangku", "matou"))):
    return ExecutionEngine(rt, rules=[CustodyTransferRule(),
                                      RelocationRule(edges=edges), *extra_rules])


def reloc_prop(eid, mover="licheng", to="cangku", from_="matou", at=5.0):
    params = {"to": to}
    if from_ is not None:
        params["from"] = from_
    return EventProposal(event_id=eid, event_type="relocation", actor=mover,
                         objects=(mover,), at=at, params=params, origin="test")


class SecretCustodyRule(CustodyTransferRule):
    rule_id = "secret-custody"
    event_type = "secret_transfer"
    input_spec = "秘密交接测试"


class LockedFailRule(EventRule):
    rule_id = "locked-fail"
    version = 1
    event_type = "open_vault"
    read_axes = ("location",)
    write_axes = ("location",)
    input_spec = "测试带秘密原因的失败"

    def check_inputs(self, proposal):
        return (ConditionResult("input_ok", Status.TRUE, detail="ok"),)

    def preconditions(self, proposal, world):
        return (ConditionResult("key_owned", Status.FALSE,
                                detail="钥匙已被王五秘密取走藏在仓库暗格"),)

    def effects(self, proposal, world):
        return (EffectSpec("location", proposal.objects[0] if proposal.objects else "x", "cangku"),)


# ---- A. 基础认知 C01–C08 --------------------------------------------------

def check_c01():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.instantiate_subject("s-a")
        eng.instantiate_subject("s-b")
        eng.instantiate_subject("s-a")  # 幂等
        assert eng.created_subjects() == ("s-a", "s-b"), f"字段 created_subjects: {eng.created_subjects()}"
        eng.grant_initial("s-a", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)],
                          at_time=1)
        assert len(eng.view_for("s-a").observations) == 1
        assert len(eng.view_for("s-b").observations) == 0, "字段 s-b.observations 被共享污染"
        assert eng.view_for("s-b").belief_status("custodian", "tongdeng", "licheng") is Status.UNKNOWN
        assert ObservationId("x") != MessageId("x"), "字段 身份类型 混用相等"
        try:
            as_observation_id(MessageId("x"))
        except ValueError:
            pass
        else:
            raise AssertionError("字段 身份转换 接受了 MessageId")


def check_c02():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.instantiate_subject("s")
        v = eng.view_for("s")
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "licheng"
        st = v.belief_status("custodian", "tongdeng", "wangwu")
        assert st is Status.UNKNOWN, f"字段 belief.status 未授予信息变为了 {st}"
        assert v.belief_status("custodian", "tongdeng", "licheng") is Status.UNKNOWN
        assert v.current_value("custodian", "tongdeng") is None, "字段 current_value 未知却给了值"


def check_c03():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("p", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        v = eng.view_for("p")
        assert v.belief_status("custodian", "tongdeng", "licheng") is Status.TRUE
        assert v.belief_status("custodian", "tongdeng", "wangwu") is Status.FALSE, "字段 排他否定 False 不符合 3.2 表"
        assert v.belief_status("holder", "tongdeng", "wangwu") is Status.UNKNOWN
        eng.grant_initial("q", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1),
                                BeliefClaim("custodian", "tongdeng", "licheng", negate=True, fact_time=1)], at_time=1)
        assert eng.view_for("q").belief_status("custodian", "tongdeng", "licheng") is Status.BOTH
        e03 = exec_engine(rt)
        assert e03.execute(EventProposal(event_id="e-1", event_type="custody_transfer",
                                         actor="licheng", participants=(("receiver", "wangwu"),),
                                         objects=("tongdeng",), at=5, location="matou",
                                         origin="test"), rt).status == "Committed"
        eng.grant_initial("zs", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng.sync()
        aud = CognitionAuditor(eng)
        c1 = aud.compare("zs", "custodian", "tongdeng", "wangwu")
        c2 = aud.compare("zs", "custodian", "tongdeng", "licheng")
        assert (c1.objective_status, c1.subject_belief_status) == (Status.TRUE, Status.FALSE), f"字段 3.2表王五: {c1}"
        assert (c2.objective_status, c2.subject_belief_status) == (Status.FALSE, Status.TRUE), f"字段 3.2表李成: {c2}"
        # 排他性必须显式声明：默认 tag 非排他；显式加入 exclusive_axes 才启用替代值否定
        eng2 = CognitionEngine(rt)  # 默认只排他 custodian/holder/location
        eng2.grant_initial("m", [BeliefClaim("tag", "x", "red", fact_time=1)], at_time=1)
        assert eng2.view_for("m").belief_status("tag", "x", "blue") is Status.UNKNOWN, "字段 默认非排他轴误用排他否定"
        eng3 = CognitionEngine(rt, policy=BeliefPolicy(exclusive_axes=("custodian", "tag")))
        eng3.grant_initial("m", [BeliefClaim("tag", "x", "red", fact_time=1)], at_time=1)
        assert eng3.view_for("m").belief_status("tag", "x", "blue") is Status.FALSE, "字段 显式声明排他后未生效"

def check_c04():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("zs", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=5)
        eng.grant_initial("ww", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)], at_time=5)
        eng.grant_initial("zl", [BeliefClaim("custodian", "tongdeng", "zhaoliu", fact_time=5)], at_time=5)
        assert eng.view_for("zs").belief_status("custodian", "tongdeng", "licheng") is Status.TRUE, "字段 beliefs.custodian(zs 的 licheng 信念状态) 被其他主体共享状态污染"
        assert eng.view_for("ww").current_value("custodian", "tongdeng") == "wangwu"
        assert eng.view_for("zl").current_value("custodian", "tongdeng") == "zhaoliu"


def check_c05():
    with tempfile.TemporaryDirectory() as tmp:
        rt, world = make_rt(tmp)
        before_files = dir_hashes(world)
        e03 = exec_engine(rt)
        assert e03.execute(EventProposal(event_id="h0", event_type="custody_transfer",
                                         actor="licheng", participants=(("receiver", "wangwu"),),
                                         objects=("tongdeng",), at=5, location="matou",
                                         origin="test"), rt).status == "Committed"
        ledger_before = rt.execution_records()
        changes_before = rt.changes()
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5),
                                BeliefClaim("exists", "nonexistent-thing", "true", fact_time=5)], at_time=5)
        assert eng.view_for("s").current_value("custodian", "tongdeng") == "licheng"
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu", "字段 objective.custodian 被错误信念改写"
        assert rt.execution_records() == ledger_before, "字段 objective.ledger 被认知模块改动"
        assert rt.changes() == changes_before, "字段 objective.changes 被认知模块改动"
        assert dir_hashes(world) == before_files, "字段 author.files 被改写"


def check_c06():
    with tempfile.TemporaryDirectory() as tmp:
        extra = {
            "granary-ruin": card("granary-ruin", "location"),
            "ev-destroy": ev_card("ev-destroy", "destroy", ws=1.0, obj=("granary-ruin",)),
        }
        rt, _ = make_rt(tmp, harbor_files(extra=extra))
        n_entities = len(rt.state().entities)
        assert "granary-ruin" in rt.state().entities
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m-ruin", sender="ww", receiver="licheng",
                         claims=[BeliefClaim("exists", "granary-ruin", "true", fact_time=5)],
                         deliver_at=6, sent_time=5, visible_origin="传闻")
        eng.send_message(message_id="m-fake", sender="ww", receiver="licheng",
                         claims=[BeliefClaim("exists", "secret-granary", "true", fact_time=5)],
                         deliver_at=6, sent_time=5, visible_origin="传闻")
        _due(rt, eng, 6)
        assert len(rt.state().entities) == n_entities, f"字段 objective.entities 数量增加: {n_entities}->{len(rt.state().entities)}"
        v_l = eng.view_for("licheng")
        assert "secret-granary" in v_l.known_referent_ids(), "字段 local_referents 未建立局部指称"
        assert v_l.belief_status("exists", "secret-granary", "true") is Status.TRUE
        assert v_l.belief_status("exists", "granary-ruin", "true") is Status.TRUE
        assert eng.view_for("wangwu").belief_status("exists", "secret-granary", "true") is Status.UNKNOWN
        aud = CognitionAuditor(eng)
        ce1 = aud.compare_existence("licheng", "granary-ruin")
        ce2 = aud.compare_existence("licheng", "secret-granary")
        assert ce1.objective_existence is Status.FALSE, f"字段 客观明确不存在 映射为 {ce1.objective_existence}"
        assert ce2.objective_existence is Status.UNKNOWN, f"字段 客观存在性未知 映射为 {ce2.objective_existence}"


def check_c07():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=5)
        before = (eng.created_subjects(), eng.observations_of("s"), eng.evidence_history("s"),
                  eng.consumed_count, eng.view_for("s").to_json())
        v = eng.view_for("s")
        for _ in range(20):
            v.belief("custodian", "tongdeng", "wangwu")
            v.current_value("custodian", "tongdeng")
            v.query_object("tongdeng")
            v.to_dict()
            v.to_json()
            eng.view_for("never-instantiated")
            eng.view_for("s")
        after = (eng.created_subjects(), eng.observations_of("s"), eng.evidence_history("s"),
                 eng.consumed_count, eng.view_for("s").to_json())
        assert before == after, "字段 query_readonly 查询改变了后台或视图状态"


def check_c08():
    with tempfile.TemporaryDirectory() as tmp:
        rt1, _ = make_rt(Path(tmp) / "a")
        rt2, _ = make_rt(Path(tmp) / "b")
        e1 = CognitionEngine(rt1)
        e2 = CognitionEngine(rt2)
        e1.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=5)
        e2.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)], at_time=5)
        assert e1.view_for("s").current_value("custodian", "tongdeng") == "licheng"
        assert e2.view_for("s").current_value("custodian", "tongdeng") == "wangwu", "字段 跨运行实例信念串扰"
        m1 = e1._minds["s"]
        m2 = e2._minds["s"]
        assert m1 is not m2 and m1.runtime_key != m2.runtime_key, "字段 runtime_key 未隔离"


# ---- B. 观察与信息传播 C09–C20 ---------------------------------------------

def check_c09():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        porter_rule = VisibilityRule(
            rule_id="vr-porter", event_type="custody_transfer", observation_type="participant",
            receiver_mode="roles", match_roles=("receiver",), visible_fields=("objects",),
            label="搬运范围")
        eng = CognitionEngine(rt, visibility_rules=[porter_rule])
        e03 = exec_engine(rt)
        assert e03.execute(EventProposal(event_id="p1", event_type="custody_transfer",
                                         actor="licheng", participants=(("receiver", "wangwu"),),
                                         objects=("tongdeng",), at=5, location="matou",
                                         origin="test"), rt).status == "Committed"
        eng.sync()
        v = eng.view_for("wangwu")
        assert len(v.observations) == 1, f"字段 participant.observations 数: {len(v.observations)}"
        fields = tuple(k for k, _ in v.observations[0].content)
        assert fields == ("objects",), f"字段 obs.content.fields 超出声明范围: {fields}"
        assert v.belief_status("custodian", "tongdeng", "wangwu") is Status.UNKNOWN, "字段 porter.belief.custodian 从不该见字段生成了信念"


def check_c10():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"))
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.instantiate_subject("zhangsan")  # 已实例化在引擎 _minds 里，但无观察权限
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="e1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng.sync()
        assert len(eng.view_for("zhangsan").observations) == 0, f"字段 张三.observations 未目击却收到 {len(eng.view_for('zhangsan').observations)}"
        assert eng.view_for("zhangsan").belief_status("custodian", "tongdeng", "wangwu") is Status.UNKNOWN


def check_c11():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"))
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="e1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng.sync()
        v = eng.view_for("zhaoliu")
        assert len(v.observations) == 1, "字段 赵六.observations 合法目击者未收到观察"
        assert v.observations[0].observation_type == "witness"
        assert v.belief_status("custodian", "tongdeng", "wangwu") is Status.TRUE


def check_c12():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)  # 张三也在 matou，与秘密事件同地点
        sec_rule = VisibilityRule(rule_id="vr-sec", event_type="secret_transfer",
                                  observation_type="participant", receiver_mode="audience",
                                  audience=("licheng",), visible_fields=("custodian",))
        eng = CognitionEngine(rt, visibility_rules=[sec_rule])
        e03 = exec_engine(rt, extra_rules=[SecretCustodyRule()])
        r = e03.execute(EventProposal(event_id="sec1", event_type="secret_transfer",
                                      actor="licheng", participants=(("receiver", "wangwu"),),
                                      objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        assert r.status == "Committed"
        eng.sync()
        assert len(eng.view_for("zhangsan").observations) == 0, "字段 同地点秘密事件 未授权主体收到了观察"
        assert len(eng.view_for("licheng").observations) == 1, "字段 audience 指定受众未收到观察"


def check_c13():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="e1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng.sync()
        c_lc = tuple(k for k, _ in eng.view_for("licheng").observations[0].content)
        c_zl = tuple(k for k, _ in eng.view_for("zhaoliu").observations[0].content)
        assert c_lc == ("custodian", "objects", "place"), f"字段 参与者content 优先级规则未生效: {c_lc}"
        assert c_zl == ("custodian",), f"字段 目击者content 与参与者无区分: {c_zl}"
        assert len(eng.view_for("licheng").observations) == 1, "字段 同一主体多规则命中生成了重复观察"


def check_c14():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("zs", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        before = eng.view_for("zs").to_json()
        eng.send_message(message_id="m-delay", sender="ww", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                         deliver_at=20, sent_time=5)
        eng.send_message(message_id="m-due-now", sender="ww", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=6)],
                         deliver_at=5, sent_time=5)
        assert eng.view_for("zs").to_json() == before, "字段 send_message 发送时提前更新了接收者视图"
        assert eng.pending_delivery_count() == 2
        assert all(d.status == "pending" for d in eng.deliveries()), "字段 delivery.status 发送后未保持 pending"


def check_c15():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m1", sender="ww", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                         deliver_at=15, sent_time=5)
        assert _due(rt, eng, 14) == 0
        assert len(eng.view_for("zs").messages) == 0
        assert _due(rt, eng, 15) == 1
        v = eng.view_for("zs")
        assert v.belief_status("custodian", "tongdeng", "wangwu") is Status.TRUE
        assert v.messages[0].received_time == 15, f"字段 message.received_time: {v.messages[0].received_time}"

def check_c16():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m1", sender="ww", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=10, sent_time=5)
        did = _rid_of(eng, "m1", "zs")
        _advance_to(rt, 10)
        assert eng.deliver_delivery(did) is True
        assert eng.deliver_delivery(did) is False, "字段 deliver_delivery 重复投递第二次仍生效"
        assert eng.deliver_due() == 0
        eng.send_message(message_id="m1", sender="ww", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=10, sent_time=5)
        n_obs = len(eng.view_for("zs").observations)
        assert n_obs == 1, f"字段 observations.count 重复消息生成了 {n_obs} 条观察"
        try:
            eng.send_message(message_id="m1", sender="ww", receiver="zs",
                             claims=[BeliefClaim("custodian", "tongdeng", "licheng")],
                             deliver_at=10, sent_time=5)
        except CognitionError:
            pass
        else:
            raise AssertionError("字段 message_id 同 ID 不同内容未拒绝")

def check_c17():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        _advance_to(rt, 10)
        eng.send_message(message_id="multi", sender="ww", receiver=("zs", "zl"),
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at={"zs": 12, "zl": 20}, sent_time=10)
        assert _due(rt, eng, 15) == 1
        assert len(eng.view_for("zs").messages) == 1
        assert len(eng.view_for("zl").messages) == 0, "字段 分接收者投递 赵六被提前投递"
        st = {d.receiver: d.status for d in eng.deliveries()}
        assert st == {"zs": "delivered", "zl": "pending"}, f"字段 delivery.status 分布: {st}"
        assert _due(rt, eng, 20) == 1
        assert len(eng.view_for("zl").messages) == 1

def check_c18():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        before = eng.view_for("zs").to_json()
        eng.send_message(message_id="msg-secret-eta", sender="ww", receiver="zs",
                         claims=[BeliefClaim("grain_shortage", "qinghe", "secret-payload-xyz")],
                         deliver_at=999, sent_time=5, text="绝密payload内容")
        v = eng.view_for("zs")
        assert v.to_json() == before, "字段 未送达消息改变了 SubjectView"
        j = v.to_json()
        for forbidden in ("secret-payload-xyz", "msg-secret-eta", "999", "绝密payload内容"):
            assert forbidden not in j, f"字段 延迟消息泄露内容/ID/ETA: {forbidden}"


def check_c19():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="e1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="lie", sender="lc", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)],
                         deliver_at=6, sent_time=5)
        _due(rt, eng, 6)
        cmp = CognitionAuditor(eng).compare("zs", "custodian", "tongdeng", "licheng")
        assert cmp.objective_status is Status.FALSE and cmp.subject_belief_status is Status.TRUE, f"字段 错误消息传递 cmp: {cmp}"
        # 5.5 四件事分离：发送者王五相信的是自己保管，发言却声称李成保管，接收者信了发言，客观仍是王五
        rt2, _ = make_rt(Path(tmp) / "four")
        eng2 = CognitionEngine(rt2)
        eng2.grant_initial("wangwu", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)], at_time=5)
        eng2.send_message(message_id="lie2", sender="wangwu", receiver="zhaoliu",
                          claims=[BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=5)],
                          deliver_at=6, sent_time=5)
        _due(rt2, eng2, 6)
        sender_belief = eng2.view_for("wangwu").belief_status("custodian", "tongdeng", "wangwu")
        msg_sent_value = eng2.messages()[0].claims[0].value
        receiver_belief = eng2.view_for("zhaoliu").belief_status("custodian", "tongdeng", "zhangsan")
        obj_val = EffectiveWorld(rt2).effective("custodian", "tongdeng").value
        assert sender_belief is Status.TRUE and msg_sent_value == "zhangsan" and receiver_belief is Status.TRUE and obj_val == "licheng", (
            f"字段 5.5 四件事未分开: sender_belief={sender_belief}, speech={msg_sent_value}, "
            f"receiver={receiver_belief}, objective={obj_val}")


def check_c20():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m-t1", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)],
                         deliver_at=5, sent_time=2)
        eng.send_message(message_id="m-t2", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                         deliver_at=5, sent_time=3)
        eng.deliver_due()
        v = eng.view_for("s")
        st_now = v.belief_status("custodian", "tongdeng", "wangwu")
        assert st_now is Status.TRUE, f"字段 不同事实时间被混判冲突: {st_now}"
        assert v.current_value("custodian", "tongdeng") == "wangwu"
        assert v.belief_status("custodian", "tongdeng", "licheng", fact_time=1) is Status.TRUE

# ---- C. 信念更新 C21–C28 ---------------------------------------------------

def check_c21():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="mr", sender="ww", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=6, sent_time=5, update_mode="record_only")
        _due(rt, eng, 6)
        v = eng.view_for("zs")
        assert len(v.observations) == 1, "字段 record_only 未保留观察"
        assert len(v.messages) == 1
        st = v.belief_status("custodian", "tongdeng", "wangwu")
        assert st is Status.UNKNOWN, f"字段 record_only 未采信观察却改变了 belief.status: {st}"


def check_c22():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        _advance_to(rt, 6)
        eng.send_message(message_id="c1", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                         deliver_at=6, sent_time=6, update_mode="keep_conflict")
        eng.send_message(message_id="c2", sender="b", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)],
                         deliver_at=6, sent_time=6, update_mode="keep_conflict")
        eng.deliver_due()
        v = eng.view_for("s")
        st_w = v.belief_status("custodian", "tongdeng", "wangwu")
        st_l = v.belief_status("custodian", "tongdeng", "licheng")
        assert st_w is Status.BOTH, f"字段 belief.status(wangwu) 冲突未保留 Both: {st_w}"
        assert st_l is Status.BOTH, f"字段 belief.status(licheng) 冲突未保留 Both: {st_l}"
        assert v.current_value("custodian", "tongdeng") is None, "字段 current_value 冲突时取了某一个值"
        eng2 = CognitionEngine(rt)
        eng2.grant_initial("s2", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5),
                                  BeliefClaim("custodian", "tongdeng", "wangwu", negate=True, fact_time=5)],
                           at_time=5)
        st_pn = eng2.view_for("s2").belief_status("custodian", "tongdeng", "wangwu")
        assert st_pn is Status.BOTH, f"字段 belief.status(正反同值并存) 未保留 Both: {st_pn}"

def check_c23():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng.send_message(message_id="fix", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                         deliver_at=3, sent_time=3, update_mode="correct")
        eng.deliver_due(3)
        v = eng.view_for("s")
        assert v.current_value("custodian", "tongdeng") == "wangwu"
        assert v.belief_status("custodian", "tongdeng", "licheng") is Status.FALSE
        assert len(v.revisions) == 1 and len(v.revisions[0].retracted_ev_ids) >= 1, f"字段 view.revisions 未记录撤旧: {v.revisions}"
        hist = eng.evidence_history("s")
        retracted_old = [e for e in hist if e.value == "licheng" and e.retracted_by is not None]
        assert len(retracted_old) == 1, f"字段 memory 旧信念证据被物理删除或未标撤旧: {hist}"
        traces = CognitionAuditor(eng).trace_belief("s", "custodian", "tongdeng", "licheng",
                                                   include_retracted=True)
        assert len(traces) == 1 and not traces[0].active, "字段 audit.trace 旧信念痕迹丢失"


def check_c24():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"))
        # 无针对张三的可见规则（或张三在异地），客观交接后张三认知不应被后台改
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.grant_initial("zhangsan", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="h", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng.sync()
        # 再测一次：即使授予 record_only 的客观观察，未采信也不改信念
        v = eng.view_for("zhangsan")
        assert v.current_value("custodian", "tongdeng") == "licheng", f"字段 current_value 被客观变化自动覆盖: {v.current_value('custodian','tongdeng')}"
        assert v.belief_status("custodian", "tongdeng", "wangwu") is Status.FALSE, "字段 belief.status 被客观真相覆盖"


def check_c25():
    with tempfile.TemporaryDirectory() as tmp:
        for mode in ("accept", "correct"):
            rt, _ = make_rt(Path(tmp) / mode, now=5.0)
            eng = CognitionEngine(rt)
            _advance_to(rt, 21)
            eng.send_message(message_id="new", sender="a", receiver="s",
                             claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=20)],
                             deliver_at=21, sent_time=21, update_mode="accept")
            eng.deliver_due()
            _advance_to(rt, 30)
            eng.send_message(message_id="old", sender="a", receiver="s",
                             claims=[BeliefClaim("custodian", "tongdeng", "licheng", fact_time=10)],
                             deliver_at=30, sent_time=30, update_mode=mode)
            eng.deliver_due()
            cur = eng.view_for("s").current_value("custodian", "tongdeng")
            assert cur == "wangwu", f"字段 current_value ({mode}) 被旧事实时间报告顶回: {cur}"

def check_c26():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="ev-real-9", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng.sync()
        v = eng.view_for("wangwu")
        ans = v.belief("custodian", "tongdeng", "wangwu")
        assert ans.evidence_refs and any(r.startswith("obs-1@") for r in ans.evidence_refs), f"字段 view 证据引用: {ans.evidence_refs}"
        traces = CognitionAuditor(eng).trace_belief("wangwu", "custodian", "tongdeng", "wangwu")
        assert traces and traces[0].source_event_id == "ev-real-9", f"字段 后台source_event_id 追溯错误: {traces}"


def check_c27():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        ledger_before = rt.execution_records()
        changes_before = rt.changes()
        sv_before = rt.state_version
        n_ent = len(rt.state().entities)
        eng = CognitionEngine(rt)
        for i in range(3):
            eng.send_message(message_id=f"wrong-{i}", sender="liar", receiver=f"subj-{i}",
                             claims=[BeliefClaim("custodian", "tongdeng", "licheng")],
                             deliver_at=6, sent_time=5)
        _due(rt, eng, 6)
        assert rt.execution_records() == ledger_before and rt.changes() == changes_before
        assert rt.state_version == sv_before, f"字段 objective.state_version 被认知改变: {rt.state_version} != {sv_before}"
        assert len(rt.state().entities) == n_ent, "字段 objective.entities 被错误理论修改"
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "licheng"


def check_c28():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="forgery-1", sender="hidden-forger-007", receiver="zs",
                         claims=[BeliefClaim("custodian", "tongdeng", "zhangsan")],
                         deliver_at=6, sent_time=5, claimed_sender="wangwu",
                         visible_origin="王五名义来信", actual_origin="forged-document")
        _due(rt, eng, 6)
        j = eng.view_for("zs").to_json()
        for leak in ("forged-document", "hidden-forger-007", "伪造", "actual_origin"):
            assert leak not in j, f"字段 view JSON 泄露真实来源: {leak}"
        assert "王五名义来信" in j and "wangwu" in j
        trace = CognitionAuditor(eng).trace_belief("zs", "custodian", "tongdeng", "zhangsan")[0]
        assert trace.actual_origin == "forged-document" and trace.visible_origin == "王五名义来信", f"字段 后台溯源来源字段: {trace}"


# ---- D. 认知隔离 C29–C37 ---------------------------------------------------

def _paired_runtimes(tmp: Path):
    """构造两个客观状态不同（库存指向不同 + 隐藏实体有无不同）的运行实例。"""
    extra_a = {
        "lv-10": card("lv-10", "location"), "lv-20": card("lv-20", "location"),
        "stock-qh": card("stock-qh", "item"), "stock-bs": card("stock-bs", "item"),
        "mv-sq": ev_card("mv-sq", "move", obj=("stock-qh",), to=("lv-10",)),
        "mv-sb": ev_card("mv-sb", "move", obj=("stock-bs",), to=("lv-20",)),
    }
    extra_b = dict(extra_a)
    extra_b["mv-sq"] = ev_card("mv-sq", "move", obj=("stock-qh",), to=("lv-20",))
    extra_b["mv-sb"] = ev_card("mv-sb", "move", obj=("stock-bs",), to=("lv-10",))
    extra_b["hidden-vault"] = card("hidden-vault", "item")
    extra_b["mv-hv"] = ev_card("mv-hv", "move", obj=("hidden-vault",), to=("cangku",))
    rt_a, _ = make_rt(Path(tmp) / "A", harbor_files(extra=extra_a), now=5.0)
    rt_b, _ = make_rt(Path(tmp) / "B", harbor_files(extra=extra_b), now=5.0)
    return rt_a, rt_b


def check_c29():
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, rt_b = _paired_runtimes(tmp)
        assert EffectiveWorld(rt_a).effective("location", "stock-qh").value == "lv-10"
        assert EffectiveWorld(rt_b).effective("location", "stock-qh").value == "lv-20"
        ea, eb = CognitionEngine(rt_a), CognitionEngine(rt_b)
        for eng in (ea, eb):
            eng.grant_initial("officer", [BeliefClaim("grain_shortage", "v", "true", fact_time=1)], at_time=1)
            eng.send_message(message_id="m-same", sender="c1", receiver="officer",
                             claims=[BeliefClaim("grain_shortage", "w", "true")],
                             deliver_at=3, sent_time=2, visible_origin="口头报告")
            eng.deliver_due(3)
        va, vb = ea.view_for("officer"), eb.view_for("officer")
        for field_name, x, y in (
            ("known_referents", va.known_referents, vb.known_referents),
            ("beliefs", va.beliefs, vb.beliefs),
            ("observations", va.observations, vb.observations),
            ("messages", va.messages, vb.messages),
            ("to_dict", va.to_dict(), vb.to_dict()),
            ("to_json", va.to_json(), vb.to_json()),
            ("fingerprint", va.fingerprint(), vb.fingerprint()),
        ):
            assert x == y, f"成对隐藏世界字段 {field_name} 不一致（疑似泄漏）"


def check_c30():
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, rt_b = _paired_runtimes(tmp)
        ea = CognitionEngine(rt_a)
        eb = CognitionEngine(rt_b, visibility_rules=[VisibilityRule(
            rule_id="only-secret", event_type="relocation", observation_type="witness",
            receiver_mode="audience", audience=("other-secret-person",), visible_fields=("place",))])
        for e in (ea, eb):
            e.grant_initial("officer", [BeliefClaim("x", "k", "v", fact_time=1)], at_time=1)
        base_json = ea.view_for("officer").to_json()
        assert eb.view_for("officer").to_json() == base_json
        # 在 B 世界秘密执行多个正式事件（推进 B 的 state_version 与全局账本序号），不授予 officer 观察
        e03b = exec_engine(rt_b)
        for i in range(3):
            t = 6 + i
            rt_b.advance_clock(t)
            dst, src = ("cangku", "matou") if i % 2 == 0 else ("matou", "cangku")
            r = e03b.execute(reloc_prop(f"hidden-reloc-{i}", mover="wangwu", to=dst, from_=src, at=t), rt_b)
            assert r.status == "Committed", r.reasons
        eb.sync()
        vb = eb.view_for("officer")
        assert rt_b.state_version > rt_a.state_version, "前置：隐藏事件应已改变客观 state_version"
        assert vb.local_version == ea.view_for("officer").local_version, f"字段 local_version 随隐藏事件改变: {vb.local_version}"
        assert vb.to_json() == base_json, "字段 隐藏事件改变了主体可见视图或编号"


def check_c31():
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, rt_b = _paired_runtimes(tmp)
        ea, eb = CognitionEngine(rt_a), CognitionEngine(rt_b)
        vb, va = eb.view_for("s"), ea.view_for("s")
        q_hidden = vb.query_object("hidden-vault")
        q_absent = va.query_object("hidden-vault")
        q_nonexist = vb.query_object("definitely-not-an-object-xyz")
        assert q_hidden == q_absent, f"字段 query_object 跨世界泄露存在性: {q_hidden} != {q_absent}"
        assert (q_hidden.known, q_hidden.attributes) == (q_nonexist.known, q_nonexist.attributes), f"字段 query_object 与不存在对象返回不同: {q_hidden} / {q_nonexist}"
        assert "hidden-vault" not in vb.known_referent_ids(), "字段 known_referents 泄露隐藏实体"
        assert vb.belief_status("location", "hidden-vault", "cangku") is Status.UNKNOWN


def check_c32():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("alice", [BeliefClaim("token", "private-item", "alice-only-token-xyz", fact_time=5)], at_time=5)
        eng.grant_initial("bob", [BeliefClaim("token", "other-item", "bob-token", fact_time=5)], at_time=5)
        vb = eng.view_for("bob")
        assert "alice-only-token-xyz" not in vb.to_json(), "字段 其他角色信念值出现在视图中"
        assert vb.belief_status("token", "private-item", "alice-only-token-xyz") is Status.UNKNOWN
        assert not hasattr(vb, "engine") and not hasattr(vb, "minds") and not hasattr(vb, "_runtime")
        assert not hasattr(vb, "other_subject_view")
        try:
            CognitionAuditor("not-an-engine")
        except TypeError:
            pass
        else:
            raise AssertionError("字段 审计器 未校验后台引擎类型")


def check_c33():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m-visible", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=10, sent_time=5)
        _due(rt, eng, 10)
        base = eng.view_for("s").to_json()
        eng.send_message(message_id="pending-1", sender="x", receiver="s",
                         claims=[BeliefClaim("secret_axis", "s1", "pending-secret-val-1")],
                         deliver_at=50, sent_time=10)
        eng.send_message(message_id="pending-2", sender="x", receiver="s",
                         claims=[BeliefClaim("secret_axis", "s2", "pending-secret-val-2")],
                         deliver_at=20, sent_time=10)
        eng.fail_delivery(_rid_of(eng, "pending-2", "s"))
        eng.send_message(message_id="to-other", sender="x", receiver="somebody-else",
                         claims=[BeliefClaim("secret_axis", "s3", "other-secret")],
                         deliver_at=50, sent_time=10)
        assert eng.view_for("s").to_json() == base, "字段 未投递消息数量/内容造成可见差异"
        assert _due(rt, eng, 60) == 2
        v_after = eng.view_for("s")
        assert "pending-secret-val-1" in v_after.to_json() and "pending-secret-val-2" not in v_after.to_json()

def check_c34():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        e03 = exec_engine(rt, extra_rules=[LockedFailRule()])
        res = e03.execute(EventProposal(event_id="fail-1", event_type="open_vault",
                                        actor="zhangsan", objects=("tongdeng",),
                                        at=5, origin="test"), rt)
        assert res.status == "Rejected" and any("钥匙已被王五" in r for r in res.reasons), f"前置：后台应拒绝并含秘密原因 {res.reasons}"
        eng = CognitionEngine(rt)
        # 未授权该失败类型反馈
        assert not eng.record_action_feedback("zhangsan", res, visible_feedback="门没有打开",
                                              rule=FeedbackRule(rule_id="fb-no", allowed_statuses=("Unresolved",)))
        assert len(eng.view_for("zhangsan").observations) == 0
        # 授权后只见给定可见文本
        assert eng.record_action_feedback("zhangsan", res, visible_feedback="门没有打开",
                                          rule=FeedbackRule(rule_id="fb-yes", allowed_statuses=("Rejected",)))
        j = eng.view_for("zhangsan").to_json()
        assert "门没有打开" in j, "字段 授权反馈 可见文本未进入视图"
        assert "钥匙" not in j and "暗格" not in j and "reasons" not in j, "字段 C34 后台拒绝原因泄露给主体"


def check_c35():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=5)
        v = eng.view_for("s")
        # 顶层字段不可写
        try:
            v.local_version = 999
        except (FrozenInstanceError, AttributeError):
            pass
        else:
            raise AssertionError("字段 view.local_version 可被赋值")
        # 嵌套冻结 dataclass 不可写
        try:
            v.observations[0].origin_label = "篡改"
        except (FrozenInstanceError, AttributeError):
            pass
        else:
            raise AssertionError("字段 嵌套 ObservationView 可被赋值")
        # 元组不可按位置替换
        try:
            v.beliefs[0] = "bad"
        except TypeError:
            pass
        else:
            raise AssertionError("字段 view.beliefs 元组可修改")
        # 内部索引不可写
        try:
            v._belief_map[("custodian", "tongdeng")] = None
        except TypeError:
            pass
        else:
            raise AssertionError("字段 view._belief_map 内部索引可修改")
        # 序列化副本改后不影响原视图
        d = v.to_dict()
        d["beliefs"][0]["evidence"][0]["value"] = "hacked"
        assert v.beliefs[0].evidence[0].value == "licheng" and v.to_json() == eng.view_for("s").to_json(), "字段 to_dict 深拷贝泄漏回视图"
        # from_dict 输入字典后续被改也不影响视图
        rebuilt = SubjectView.from_dict(v.to_dict())
        src = v.to_dict()
        b2 = SubjectView.from_dict(src)
        src["observations"][0]["content"] = [["evil", "x"]]
        assert b2.to_json() == rebuilt.to_json(), "字段 from_dict 未冻结外部输入"


def check_c36():
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, rt_b = _paired_runtimes(tmp)
        ea, eb = CognitionEngine(rt_a), CognitionEngine(rt_b)
        for e in (ea, eb):
            e.grant_initial("s", [BeliefClaim("known", "a", "b", fact_time=5)], at_time=5)
        va, vb = ea.view_for("s"), eb.view_for("s")
        assert va.to_json() == vb.to_json(), "字段 序列化结果携带隐藏状态"
        from simulation.cognition.view import _FORBIDDEN_JSON_KEYS
        doc = json.loads(vb.to_json())
        assert not (set(doc) & _FORBIDDEN_JSON_KEYS), f"字段 序列化含禁止键: {set(doc) & _FORBIDDEN_JSON_KEYS}"
        assert "hidden-vault" not in vb.to_json()
        assert SubjectView.from_dict(doc).to_json() == vb.to_json(), "字段 视图序列化往返不一致"


def check_c37():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        v0 = eng.view_for("s")
        assert v0.belief_status("custodian", "tongdeng", "wangwu") is Status.UNKNOWN
        eng.send_message(message_id="pos1", sender="w", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                         deliver_at=6, sent_time=5)
        _due(rt, eng, 6)
        v1 = eng.view_for("s")
        assert v1.belief_status("custodian", "tongdeng", "wangwu") is Status.TRUE, "字段 正向控制 belief.status 合法观察未生效（疑似空视图）"
        assert len(v1.observations) == 1, f"字段 正向控制 observations 数量错误: {len(v1.observations)}"
        assert v1.local_version > v0.local_version and v1.to_json() != v0.to_json(), "字段 正向控制 local_version/to_json 未变化"


# ---- E. 运行与恢复 C38–C48 -------------------------------------------------

def check_c38():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        e03 = exec_engine(rt)
        for i in range(5):
            v = e03.validate(EventProposal(event_id=f"val-{i}", event_type="custody_transfer",
                                           actor="licheng", participants=(("receiver", "wangwu"),),
                                           objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
            assert v.verdict == "valid"
        n = eng.sync()
        assert n == 0 and eng.consumed_count == 0, f"字段 单独验证事件后认知同步消费了 {n} 条"
        assert eng.view_for("wangwu").observations == ()


def check_c39():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        e03 = exec_engine(rt)
        # Rejected：原保管人已不是 licheng 时或接收者相同；先让 licheng 交给 wangwu（在另一个引擎外世界？用不同物品）
        r_rej = e03.execute(EventProposal(event_id="r1", event_type="custody_transfer",
                                          actor="wangwu", participants=(("receiver", "wangwu"),),
                                          objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        # 当前保管人 licheng != wangwu 且交付者与接收者相同 → Rejected
        r_unres = e03.execute(reloc_prop("r2", mover="licheng", to="no-such-loc", from_="matou", at=5), rt)
        assert r_rej.status == "Rejected", f"前置 r_rej 状态: {r_rej.status}"
        assert r_unres.status == "Unresolved", f"前置 r_unres 状态: {r_unres.status}"
        assert rt.execution_records() == (), f"字段 未提交事件进入正式账本: {len(rt.execution_records())}"
        assert eng.sync() == 0
        class _ConflictingRule(EventRule):
            rule_id = "test-conflict-rule"
            version = 1
            event_type = "conflict_probe"
            read_axes = ("custodian",)
            write_axes = ("custodian",)
            input_spec = "注入 Both 前置"

            def check_inputs(self, proposal):
                return ()

            def preconditions(self, proposal, world):
                return (ConditionResult("both_cond", Status.BOTH, detail="矛盾来源并存"),)

            def effects(self, proposal, world):
                return (EffectSpec("custodian", "tongdeng", "wangwu"),)

        class _ErrorRule(EventRule):
            rule_id = "test-error-rule"
            version = 1
            event_type = "error_probe"
            read_axes = ("custodian",)
            write_axes = ("custodian",)
            input_spec = "效果阶段抛错"

            def check_inputs(self, proposal):
                return ()

            def preconditions(self, proposal, world):
                return (ConditionResult("ok_cond", Status.TRUE, detail="ok"),)

            def effects(self, proposal, world):
                raise RuntimeError("模拟规则内部故障")

        e03_err = exec_engine(rt, extra_rules=[_ConflictingRule(), _ErrorRule()])
        r_conf = e03_err.execute(EventProposal(event_id="r3", event_type="conflict_probe",
                                               at=5, origin="test"), rt)
        r_err = e03_err.execute(EventProposal(event_id="r4", event_type="error_probe",
                                              at=5, origin="test"), rt)
        assert r_conf.status == "Conflict" and r_err.status == "Error", f"前置状态 r_conf={r_conf.status} r_err={r_err.status}"
        assert rt.execution_records() == (), "字段 四种非提交状态进入正式账本"
        assert eng.sync() == 0 and eng.view_for("licheng").observations == () and eng.view_for("wangwu").observations == (), "字段 未提交事件产生了正式观察"


def check_c40():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        e03 = exec_engine(rt)
        prop = EventProposal(event_id="dup-ev", event_type="custody_transfer",
                             actor="licheng", participants=(("receiver", "wangwu"),),
                             objects=("tongdeng",), at=5, location="matou", origin="test")
        assert e03.execute(prop, rt).status == "Committed"
        assert e03.execute(prop, rt).status == "Duplicate"
        eng.sync()
        cnt1 = len(eng.view_for("wangwu").observations)
        eng.sync()
        cnt2 = len(eng.view_for("wangwu").observations)
        assert cnt1 == 1 and cnt2 == 1, f"字段 observations.count 重复执行/重复同步生成了 {cnt1}->{cnt2} 条"


def check_c41():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"))
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="x1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.sync()
        rt.advance_clock(7)
        ledger_b = rt.execution_records()
        changes_b = rt.changes()
        sv_b = rt.state_version
        clk_b = rt.clock().now
        fp_b = rt.snapshot().content_fingerprint
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng.send_message(message_id="m1", sender="w", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                         deliver_at=7)
        eng.deliver_due()
        CognitionSnapshot.capture(eng).restore()
        assert rt.execution_records() == ledger_b and rt.changes() == changes_b
        assert rt.state_version == sv_b and rt.clock().now == clk_b, "字段 认知模块改动了客观 state_version 或时钟"
        assert rt.snapshot().content_fingerprint == fp_b, "字段 客观快照内容指纹被认知改变"


def check_c42():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"))
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="h1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.sync()
        eng.send_message(message_id="p-conf", sender="x", receiver="zhangsan",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=1)],
                         deliver_at=4, sent_time=3)
        eng.send_message(message_id="pend", sender="x", receiver="wangwu",
                         claims=[BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=6)],
                         deliver_at=20, sent_time=3)
        eng.deliver_due()
        expected = {s: eng.view_for(s).to_json() for s in ("licheng", "wangwu", "zhaoliu", "zhangsan")}
        snap = CognitionSnapshot.capture(eng)
        restored = snap.restore(visibility_rules=std_rules())
        for s, exp in expected.items():
            got = restored.view_for(s).to_json()
            assert got == exp, f"字段 C42 恢复后主体 {s} 信念/视图不一致"
        # 文件往返 + 排他写保护
        p = Path(tmp) / "cog-snap.json"
        save_cognition_snapshot(snap, p)
        loaded = load_cognition_snapshot(p)
        assert loaded.restore().view_for("wangwu").to_json() == expected["wangwu"]
        try:
            save_cognition_snapshot(snap, p)
        except SnapshotError:
            pass
        else:
            raise AssertionError("字段 快照写盘 覆盖了已有文件")


def check_c43():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m-a", sender="s", receiver="r1",
                         claims=[BeliefClaim("v", "k1", "a")], deliver_at=10, sent_time=5)
        _due(rt, eng, 10)
        _advance_to(rt, 11)
        eng.send_message(message_id="m-b", sender="s", receiver="r1",
                         claims=[BeliefClaim("v", "k2", "b")], deliver_at=15, sent_time=11)
        eng.send_message(message_id="m-c", sender="s", receiver="r1",
                         claims=[BeliefClaim("v", "k3", "c")], deliver_at=25, sent_time=11)
        _advance_to(rt, 12)
        snap = CognitionSnapshot.capture(eng)
        restored = snap.restore()
        assert len(restored.view_for("r1").messages) == 1, "字段 C43 恢复时自动投递了待送达消息"
        assert restored.pending_delivery_count() == 2
        restored.runtime.advance_clock(15)
        assert restored.deliver_due() == 1
        assert restored.deliver_due() == 0
        assert restored.deliver_delivery(_rid_of(restored, "m-b", "r1")) is False
        assert len(restored.view_for("r1").observations) == 2
        restored.runtime.advance_clock(25)
        assert restored.deliver_due() == 1 and len(restored.view_for("r1").observations) == 3

def check_c44():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"))
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="h1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        e03.execute(reloc_prop("mv1", mover="wangwu", to="cangku", from_="matou", at=5), rt)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.sync()
        n_before = len(eng.view_for("wangwu").observations)
        snap = CognitionSnapshot.capture(eng)
        restored = snap.restore(visibility_rules=std_rules())
        assert restored.consumed_count == eng.consumed_count, f"字段 consumed_count 恢复后游标改变: {restored.consumed_count} != {eng.consumed_count}"
        assert restored.sync() == 0, "字段 consumed_count / sync 恢复后立即 sync 又重复消费了正式事件"
        assert len(restored.view_for("wangwu").observations) == n_before, "字段 C44 恢复后观察数量重复增加"
        # 在恢复出的客观运行实例上继续执行新事件，只消费新事件
        e03_new = exec_engine(restored.runtime)
        restored.runtime.advance_clock(6)
        r_new = e03_new.execute(reloc_prop("after-restore", mover="wangwu", to="matou", from_="cangku", at=6), restored.runtime)
        assert r_new.status == "Committed", r_new.reasons
        assert restored.sync() == 1, "字段 C44 恢复后消费新事件数不为 1"


def check_c45():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        snap = CognitionSnapshot.capture(eng)
        r1, r2 = snap.restore(), snap.restore()
        r1.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)], at_time=5)
        r1.runtime.advance_clock(6)
        r1.send_message(message_id="only-r1", sender="a", receiver="s",
                        claims=[BeliefClaim("exists", "r1-only", "true")], deliver_at=6)
        r1.deliver_due()
        assert r1.view_for("s").to_json() != r2.view_for("s").to_json(), "字段 C45 两恢复实例互相污染"
        assert r2.view_for("s").to_json() == eng.view_for("s").to_json(), "字段 C45 原实例被恢复实例污染"

def _tamper_reseal(doc: dict, mutate) -> dict:
    import copy
    d = copy.deepcopy(doc)
    mutate(d)
    body = {k: v for k, v in d.items() if k != "integrity"}
    from simulation.runtime.identity import content_fingerprint
    from simulation.runtime.serde import canonical_json
    d["integrity"] = content_fingerprint(canonical_json(body))
    return d


def check_c46():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        e03 = exec_engine(rt)
        prop = EventProposal(event_id="ev-orig", event_type="custody_transfer",
                             actor="licheng", participants=(("receiver", "wangwu"),),
                             objects=("tongdeng",), at=5, location="matou", origin="test")
        assert e03.execute(prop, rt).status == "Committed"
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.sync()
        eng.send_message(message_id="mp", sender="a", receiver="licheng",
                         claims=[BeliefClaim("x", "y", "z")], deliver_at=50, sent_time=5)
        snap = CognitionSnapshot.capture(eng)
        doc = snap.to_document()

        # 构造内嵌 PR03 自身完全合法（真跑另一接收者），但与本快照观察记录绑定的内容不同的执行快照
        rt_alt, _ = make_rt(Path(tmp) / "alt")
        e03_alt = exec_engine(rt_alt)
        prop_alt = EventProposal(event_id="ev-orig", event_type="custody_transfer",
                                 actor="licheng", participants=(("receiver", "zhangsan"),),
                                 objects=("tongdeng",), at=5, location="matou", origin="test")
        assert e03_alt.execute(prop_alt, rt_alt).status == "Committed"
        alt_pr03_doc = ExecutionSnapshot.capture(rt_alt, rt_alt.execution_records()).to_document()

        pr02_bare_doc = rt.snapshot().document()

        leaks = []

        def must_reject(label, d):
            from simulation.runtime.serde import canonical_json as cj
            p = Path(tmp) / f"c46-{label}.json"
            p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
            for how, fn in (("load", lambda: load_cognition_snapshot(p)),
                            ("restore", lambda: CognitionSnapshot.from_document(d).restore())):
                try:
                    fn()
                except SnapshotError:
                    continue
                except Exception as ex:
                    leaks.append(f"{label}/{how}: 抛了非 SnapshotError: {type(ex).__name__}: {ex}")
                    continue
                leaks.append(f"{label}/{how}: 坏快照竟被接受")

        # 1. 外层哈希不改 → 完整性拒绝
        d1 = json.loads(json.dumps(doc))
        d1["cognition"]["consumed_count"] = 0
        must_reject("外层哈希未重封", d1)

        # 2. PR02 裸快照冒充 → 拒绝
        must_reject("PR02裸快照冒充", pr02_bare_doc)

        # 3. 游标事件 ID 与客观前缀不符（重封）
        d3 = _tamper_reseal(doc, lambda d: d["cognition"].update(consumed_event_ids=["wrong-id"]))
        must_reject("游标ID不符", d3)

        # 4. 客观历史换成同事件 ID 不同内容（内嵌 PR03 完全自洽，consumed_ids 也对齐）→ 只有观察摘要绑定能抓
        def swap_alt_same_id(d):
            d["pr03_document"] = alt_pr03_doc
            d["cognition"]["consumed_event_ids"] = ["ev-orig"]
        must_reject("客观历史与观察摘要不符", _tamper_reseal(doc, swap_alt_same_id))

        # 5. 未来事件观察：账本有 2 条事件但游标只消费到第 1 条，却保留第 2 条的观察（重封全部）

        rt3, _ = make_rt(Path(tmp) / "three")
        e3 = exec_engine(rt3)
        e3.execute(prop, rt3)
        e3.execute(EventProposal(event_id="ev-next", event_type="custody_transfer",
                                 actor="wangwu", participants=(("receiver", "zhangsan"),),
                                 objects=("tongdeng",), at=5, location="matou", origin="test"), rt3)
        eng3 = CognitionEngine(rt3, visibility_rules=std_rules())
        eng3.sync()
        doc3 = CognitionSnapshot.capture(eng3).to_document()

        def future_obs2(d):
            d["cognition"]["consumed_count"] = 1
            d["cognition"]["consumed_event_ids"] = ["ev-orig"]
        must_reject("未消费未来事件的观察", _tamper_reseal(doc3, future_obs2))

        # 6. 未送达消息偷塞观察
        def fake_pending_obs(d):
            for m in d["cognition"]["minds"]:
                if m["subject_id"] == "licheng":
                    fake = dict(m["observations"][0])
                    fake["seq"] = len(m["observations"]) + 1
                    fake["source_kind"] = "message"
                    fake["propagation_ref"] = "mp::licheng"
                    fake["source_event_id"] = None
                    fake["source_event_digest"] = None
                    m["observations"].append(fake)
        # mp 接收者是 licheng —— 给 licheng 塞入指向 pending 投递的观察（上面 fake 引用的 obs[0] 属于 licheng 自己）
        must_reject("未送达消息偷挂观察", _tamper_reseal(doc, fake_pending_obs))

        assert not leaks, f"字段 错误认知快照被拒 漏检: {leaks}"


def check_c47():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng.send_message(message_id="keep", sender="a", receiver="s",
                         claims=[BeliefClaim("x", "a", "b")], deliver_at=50, sent_time=5)
        before = (eng.view_for("s").to_json(), eng.pending_delivery_count(),
                  eng.created_subjects(), rt.execution_records(), rt.state_version,
                  rt.snapshot().content_fingerprint)
        doc = CognitionSnapshot.capture(eng).to_document()

        def corrupt(d):
            # 让修正记录引用不存在的证据序号（通过 from_document 哈希但 restore 语义拒绝）
            d["cognition"]["minds"][0]["evidence"][0]["source_obs_seq"] = 999
        bad_doc = _tamper_reseal(doc, corrupt)
        bad_path = Path(tmp) / "bad-cog.json"
        bad_path.write_text(json.dumps(bad_doc, ensure_ascii=False), encoding="utf-8")
        for fn in (lambda: CognitionSnapshot.from_document(bad_doc).restore(),
                   lambda: load_cognition_snapshot(bad_path)):
            try:
                fn()
            except CognitionSnapshotError:
                pass
            else:
                raise AssertionError("字段 C47 坏认知快照未被拒绝")
        after = (eng.view_for("s").to_json(), eng.pending_delivery_count(),
                 eng.created_subjects(), rt.execution_records(), rt.state_version,
                 rt.snapshot().content_fingerprint)
        assert before == after, "字段 C47 恢复失败污染了已有实例或客观运行状态"


def check_c48():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp)  # zhaoliu 初始在 matou
        e03 = exec_engine(rt)
        # E1 t=5：lamp 交给 wangwu（当时 zhaoliu 在 matou 目击）
        assert e03.execute(EventProposal(event_id="past-e1", event_type="custody_transfer",
                                         actor="licheng", participants=(("receiver", "wangwu"),),
                                         objects=("tongdeng",), at=5, location="matou", origin="test"), rt).status == "Committed"
        # 后续事件把 zhaoliu 移到 cangku（t=8），且 lamp 又交给 zhangsan（t=8，zhaoliu 已不在场）
        rt.advance_clock(8.0)
        assert e03.execute(reloc_prop("later-mv", mover="zhaoliu", to="cangku", from_="matou", at=8), rt).status == "Committed"
        assert e03.execute(EventProposal(event_id="later-e2", event_type="custody_transfer",
                                         actor="wangwu", participants=(("receiver", "zhangsan"),),
                                         objects=("tongdeng",), at=8, location="matou", origin="test"), rt).status == "Committed"
        # 事后才创建认知引擎并追平历史：判断 E1 时只能用 E1 当时的现场，不能用 t=8 之后的实时状态
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        eng.sync()
        v = eng.view_for("zhaoliu")
        assert len(v.observations) == 1, f"字段 observations 目击历史现场被未来状态覆盖（用了后来位置导致漏看 E1）: {len(v.observations)}"
        obs0 = v.observations[0]
        content = dict(obs0.content)
        assert obs0.learned_time == 5, f"字段 observation.learned_time 不是事件当时时间: {obs0.learned_time}"
        assert content.get("custodian") == (("tongdeng", "wangwu"),), f"字段 observations.content.custodian 被后来状态倒灌: {content}"


# ---- F. 综合实验 C49–C52 与成对隐藏世界重点实验 -----------------------------

def check_c49():
    """世界 A：铜灯交接。"""
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"), now=5.0)
        e03 = exec_engine(rt)
        eng = CognitionEngine(rt, visibility_rules=std_rules())
        for who in ("licheng", "wangwu", "zhangsan", "zhaoliu"):
            eng.grant_initial(who, [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)

        assert e03.execute(EventProposal(event_id="ev-handoff", event_type="custody_transfer",
                                         actor="licheng", participants=(("receiver", "wangwu"),),
                                         objects=("tongdeng",), at=5, location="matou",
                                         origin="test"), rt).status == "Committed"
        eng.sync()
        v_lc, v_ww = eng.view_for("licheng"), eng.view_for("wangwu")
        assert v_lc.belief_status("custodian", "tongdeng", "wangwu") is Status.TRUE
        assert v_ww.belief_status("custodian", "tongdeng", "wangwu") is Status.TRUE
        assert eng.view_for("zhangsan").belief_status("custodian", "tongdeng", "licheng") is Status.TRUE

        assert eng.view_for("zhaoliu").belief_status("custodian", "tongdeng", "wangwu") is Status.TRUE
        _advance_to(rt, 6)
        eng.send_message(message_id="wrong-zl", sender="someone", receiver="zhaoliu",
                         claims=[BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=5)],
                         deliver_at=6, sent_time=6, update_mode="correct", actual_origin="rumor")
        eng.deliver_due()
        assert eng.view_for("zhaoliu").current_value("custodian", "tongdeng") == "zhangsan"

        eng.send_message(message_id="ww-to-zs", sender="wangwu", receiver="zhangsan",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
                         deliver_at=9, sent_time=6, claimed_sender="wangwu", visible_origin="王五来信")
        for label, t in (("发送后", 6), ("消息在途中", 7)):
            _due(rt, eng, t)
            st = eng.view_for("zhangsan").current_value("custodian", "tongdeng")
            assert st == "licheng", f"字段 世界A {label} 张三认知提前改变: {st}"
        _due(rt, eng, 9)
        assert eng.view_for("zhangsan").current_value("custodian", "tongdeng") == "wangwu"

        aud = CognitionAuditor(eng)
        assert aud.compare("zhaoliu", "custodian", "tongdeng", "zhangsan").objective_status is Status.FALSE
        assert eng.view_for("zhaoliu").belief_status("custodian", "tongdeng", "zhangsan") is Status.TRUE
        assert aud.compare("licheng", "custodian", "tongdeng", "wangwu").objective_status is Status.TRUE

def check_c50():
    """世界 B：两村粮食调拨。"""
    with tempfile.TemporaryDirectory() as tmp:
        extra = {
            "lv-short": card("lv-short", "location"), "lv-ok": card("lv-ok", "location"),
            "qh-stock": card("qh-stock", "item"), "bs-stock": card("bs-stock", "item"),
            "mv-qh": ev_card("mv-qh", "move", obj=("qh-stock",), to=("lv-ok",)),
            "mv-bs": ev_card("mv-bs", "move", obj=("bs-stock",), to=("lv-short",)),
            "v-qh": card("v-qh", "location"), "v-bs": card("v-bs", "location"),
            "chief-qh": card("chief-qh"), "chief-bs": card("chief-bs"),
            "officer": card("officer"), "inspector": card("inspector"),
        }
        rt, _ = make_rt(tmp, harbor_files(extra=extra), now=5.0)
        eng = CognitionEngine(rt)

        def decide(view):
            return tuple(v for v in ("v-qh", "v-bs")
                         if view.belief_status("grain_shortage", v, "true") is Status.TRUE)

        for mid, sender, village in (("rep-qh", "chief-qh", "v-qh"), ("rep-bs", "chief-bs", "v-bs")):
            eng.send_message(message_id=mid, sender=sender, receiver="officer",
                             claims=[BeliefClaim("grain_shortage", village, "true", fact_time=2)],
                             deliver_at=5, sent_time=2, claimed_sender=sender,
                             visible_origin=f"{sender}报告", update_mode="accept")
        eng.deliver_due()
        v1 = eng.view_for("officer")
        assert decide(v1) == ("v-qh", "v-bs"), f"字段 世界B 错误信念下的初步调拨决定: {decide(v1)}"
        assert v1.belief_status("location", "qh-stock", "lv-ok") is Status.UNKNOWN
        eff = EffectiveWorld(rt)
        assert eff.effective("location", "qh-stock").value == "lv-ok"
        assert eff.effective("location", "bs-stock").value == "lv-short"

        _advance_to(rt, 6)
        eng.send_message(message_id="inv-wrong", sender="inspector", receiver="officer",
                         claims=[BeliefClaim("grain_shortage", "v-qh", "true", fact_time=4)],
                         deliver_at=6, sent_time=6, actual_origin="investigation-report")
        eng.deliver_due()
        assert decide(eng.view_for("officer")) == ("v-qh", "v-bs")

        _advance_to(rt, 8)
        eng.send_message(message_id="raw-archive", sender="inspector", receiver="officer",
                         claims=[BeliefClaim("grain_shortage", "v-qh", "false", fact_time=7),
                                 BeliefClaim("grain_shortage", "v-qh", "true", negate=True, fact_time=7)],
                         deliver_at=8, sent_time=8, update_mode="correct",
                         actual_origin="primary-archive")
        eng.deliver_due()
        v2 = eng.view_for("officer")
        assert v2.belief_status("grain_shortage", "v-qh", "false") is Status.TRUE, "字段 世界B 原始记录推翻后新信念未成立"
        assert v2.belief_status("grain_shortage", "v-qh", "true") is Status.FALSE, "字段 世界B 旧错误信念未修正"
        assert decide(v2) == ("v-bs",), f"字段 世界B 修正后的调拨决定: {decide(v2)}"
        hist = eng.evidence_history("officer")
        assert any(e.value == "true" and e.retracted_by is not None for e in hist), "字段 世界B 旧错误信念历史被抹除"
        assert EffectiveWorld(rt).effective("location", "qh-stock").value == "lv-ok"

def check_c51():
    """世界 C：秘密粮仓。"""
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        n0 = len(rt.state().entities)
        eng.send_message(message_id="sg-msg", sender="traveler", receiver="licheng",
                         claims=[BeliefClaim("exists", "secret-granary", "true", fact_time=5)],
                         deliver_at=6, sent_time=5, visible_origin="旅人传闻")
        _due(rt, eng, 6)
        assert eng.view_for("licheng").belief_status("exists", "secret-granary", "true") is Status.TRUE
        assert eng.view_for("wangwu").belief_status("exists", "secret-granary", "true") is Status.UNKNOWN
        assert "secret-granary" not in eng.view_for("wangwu").known_referent_ids()
        assert len(rt.state().entities) == n0
        aud = CognitionAuditor(eng)
        assert aud.compare_existence("licheng", "secret-granary").objective_existence is Status.UNKNOWN

        _advance_to(rt, 8)
        eng.send_message(message_id="sg-deny1", sender="scout", receiver="licheng",
                         claims=[BeliefClaim("exists", "secret-granary", "true", negate=True, fact_time=5)],
                         deliver_at=8, sent_time=8, update_mode="accept")
        eng.deliver_due()
        assert eng.view_for("licheng").belief_status("exists", "secret-granary", "true") is Status.BOTH
        _advance_to(rt, 10)
        eng.send_message(message_id="sg-deny2", sender="scout", receiver="licheng",
                         claims=[BeliefClaim("exists", "secret-granary", "true", negate=True, fact_time=9)],
                         deliver_at=10, sent_time=10, update_mode="correct")
        eng.deliver_due()
        assert eng.view_for("licheng").belief_status("exists", "secret-granary", "true") is Status.FALSE
        assert len(eng.observations_of("licheng")) == 3
        assert len(eng.evidence_history("licheng")) >= 3

def check_c52():
    """世界 D：接线表与信息窗口。"""
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=1.0)  # T1 = 1.0
        eng = CognitionEngine(rt)
        mapping_claims = [BeliefClaim("port_map", f"port-{i}", f"loc-{i}", fact_time=1.0) for i in (1, 2, 3)]
        # T1 抄录者抄下映射；T2 才上岗者没有任何 T1 映射知识
        eng.grant_initial("copier", mapping_claims, at_time=1.0, visible_origin="T1抄录副本")

        # T2 = 5.0：控制台只显示端口电量，两人看到完全相同的控制台
        rt.advance_clock(5.0)
        for p, watts in ((1, "85"), (2, "40"), (3, "92")):
            for who in ("copier", "newcomer"):
                eng.send_message(message_id=f"console-{p}-{who}", sender="console", receiver=who,
                                 claims=[BeliefClaim("port_power", f"port-{p}", watts, fact_time=5)],
                                 deliver_at=5, sent_time=5, visible_origin="控制台显示",
                                 update_mode="accept")
        eng.deliver_due()
        # T3 = 8.0：发船截止时间
        rt.advance_clock(8.0)

        vc, vn = eng.view_for("copier"), eng.view_for("newcomer")
        # 两人 T2 看到的控制台电量观察内容完全一致
        c_t2 = [o.content for o in vc.observations if o.learned_time == 5]
        n_t2 = [o.content for o in vn.observations if o.learned_time == 5]
        assert len(c_t2) == 3 and c_t2 == n_t2, f"字段 世界D T2 控制台观察不一致: {c_t2} vs {n_t2}"
        for i in (1, 2, 3):
            assert vn.belief_status("port_power", f"port-{i}",
                                    {1: "85", 2: "40", 3: "92"}[i]) is Status.TRUE
            assert vc.belief_status("port_map", f"port-{i}", f"loc-{i}") is Status.TRUE, f"字段 世界D 历史抄录映射未保留 port-{i}"
            assert vn.belief_status("port_map", f"port-{i}", f"loc-{i}") is Status.UNKNOWN, f"字段 世界D 未抄录者不应知道映射 port-{i}"
        assert vc.to_json() != vn.to_json(), "字段 世界D 两人认知视图应不同"


def check_paired_hidden_worlds():
    """十一、成对隐藏世界重点实验（负向一致 + 正向报告生效 + 决策输入纯序列化一致）。"""
    with tempfile.TemporaryDirectory() as tmp:
        extra_a = {
            "lv-10": card("lv-10", "location"), "lv-20": card("lv-20", "location"),
            "stock-qh": card("stock-qh", "item"), "stock-bs": card("stock-bs", "item"),
            "mv-qh": ev_card("mv-qh", "move", obj=("stock-qh",), to=("lv-10",)),
            "mv-bs": ev_card("mv-bs", "move", obj=("stock-bs",), to=("lv-20",)),
        }
        extra_b = dict(extra_a)
        extra_b["mv-qh"] = ev_card("mv-qh", "move", obj=("stock-qh",), to=("lv-20",))
        extra_b["mv-bs"] = ev_card("mv-bs", "move", obj=("stock-bs",), to=("lv-10",))
        rt_a, _ = make_rt(Path(tmp) / "pa", harbor_files(extra=extra_a), now=5.0)
        rt_b, _ = make_rt(Path(tmp) / "pb", harbor_files(extra=extra_b), now=5.0)

        # B 再执行一笔对调拨官不可见的正式事件，令客观账本与状态版本也不同
        e03_b = exec_engine(rt_b)
        assert e03_b.execute(reloc_prop("b-hidden", mover="wangwu", to="cangku", from_="matou", at=5), rt_b).status == "Committed"
        assert EffectiveWorld(rt_a).effective("location", "stock-qh").value == "lv-10"
        assert EffectiveWorld(rt_b).effective("location", "stock-qh").value == "lv-20"

        # 隐藏事件无可见规则（引擎规则集为空）→ 对调拨官完全不可见
        ea = CognitionEngine(rt_a)
        eb = CognitionEngine(rt_b)
        ea.sync()
        eb.sync()

        for rt_x, eng in ((rt_a, ea), (rt_b, eb)):
            for mid, village in (("oral-qh", "v-qh"), ("oral-bs", "v-bs")):
                eng.send_message(message_id=mid, sender=f"chief-{mid}", receiver="officer",
                                 claims=[BeliefClaim("grain_shortage", village, "true", fact_time=5)],
                                 deliver_at=6, sent_time=5, visible_origin="口头报告：缺粮")
            rt_x.advance_clock(6)
            eng.deliver_due()

        va, vb = ea.view_for("officer"), eb.view_for("officer")
        # 1. 负向隔离：逐项比较决策输入（固定主体 ID 与外生标识）
        decision_keys = ("known_referent_ids", "beliefs", "observations", "messages",
                         "local_version", "perceived_time")
        for k in decision_keys:
            x = getattr(va, k)() if callable(getattr(va, k)) else getattr(va, k)
            y = getattr(vb, k)() if callable(getattr(vb, k)) else getattr(vb, k)
            assert x == y, f"成对实验决策输入字段 {k} 在合法新信息到达前出现差异"
        assert va.beliefs == vb.beliefs, "成对实验主体信念不一致"
        assert [r for b in va.beliefs for r in b.evidence] == [r for b in vb.beliefs for r in b.evidence], "成对实验可见证据来源不一致"
        assert va.to_dict() == vb.to_dict() and va.to_json() == vb.to_json() and va.fingerprint() == vb.fingerprint(), "成对实验最终序列化决策输入不一致"
        # 防止空视图虚假通过：调拨官已经真实持有了两份口头报告信念
        assert va.belief_status("grain_shortage", "v-qh", "true") is Status.TRUE, "负向测试前置失败：视图成了空视图"
        assert len(va.observations) >= 2

        # 2. 正向信息生效：分别投递不同合法调查报告（同一消息标识、同一投递时刻，内容不同）
        for rt_x, eng, val in ((rt_a, ea, "false"), (rt_b, eb, "true")):
            rt_x.advance_clock(8)
            eng.send_message(message_id="official-report", sender="investigator", receiver="officer",
                             claims=[BeliefClaim("grain_shortage", "v-qh", val, fact_time=8)],
                             deliver_at=9, sent_time=8, visible_origin="正式调查报告", fact_time=8)
            rt_x.advance_clock(9)
            eng.deliver_due()
        va2, vb2 = ea.view_for("officer"), eb.view_for("officer")
        assert va2.to_json() != vb2.to_json(), "成对实验正向投递后视图未按报告内容产生差异"
        assert va2.belief_status("grain_shortage", "v-qh", "false") is Status.TRUE, "成对实验 A 未收到自己的报告内容"
        assert vb2.belief_status("grain_shortage", "v-qh", "true") is Status.TRUE, "成对实验 B 未收到自己的报告内容"


class _FlakyVisibilityRule(VisibilityRule):
    fail_calls: list = []
    call_count: list = [0]

    def project_content(self, available):
        type(self).call_count[0] += 1
        if type(self).call_count[0] in type(self).fail_calls:
            raise RuntimeError("模拟第二个接收者投影中途故障")
        return super().project_content(available)


def check_sync_failure_retry():
    with tempfile.TemporaryDirectory() as tmp:
        _FlakyVisibilityRule.fail_calls = []
        _FlakyVisibilityRule.call_count = [0]
        rt, _ = make_rt(tmp)  # licheng 与 wangwu 都是参与方
        fr = _FlakyVisibilityRule(
            rule_id="flaky-part", event_type="custody_transfer", observation_type="participant",
            receiver_mode="roles", match_roles=("actor", "receiver"), visible_fields=("custodian",))
        eng = CognitionEngine(rt, visibility_rules=[fr])
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="ev-ok", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng.sync()
        assert eng.consumed_count == 1
        # 第二条事件（推进时钟后由 wangwu 交给 zhangsan）
        rt.advance_clock(6)
        e03.execute(EventProposal(event_id="ev-flaky", event_type="custody_transfer",
                                  actor="wangwu", participants=(("receiver", "zhangsan"),),
                                  objects=("tongdeng",), at=6, location="matou", origin="test"), rt)
        ledger_after_e2 = rt.execution_records()
        # 第二个参与者投影时抛错（wangwu 排前还是后由 sorted 决定，总之第二人失败）
        _FlakyVisibilityRule.fail_calls = [_FlakyVisibilityRule.call_count[0] + 2]
        try:
            eng.sync()
        except CognitionError:
            pass
        else:
            raise AssertionError("字段 sync 故障未抛 CognitionError")
        # 原子回滚：ev-flaky 对任何主体都未留下部分观察，游标停在 1；客观账本两条仍在
        for sid in ("wangwu", "zhangsan"):
            obs = eng.view_for(sid).observations
            assert all(o.learned_time != 6 for o in obs), f"字段 部分主体提前收信: {sid} 已有 ev-flaky 观察"
        assert eng.consumed_count == 1, f"字段 失败后游标推进: {eng.consumed_count}"
        assert rt.execution_records() == ledger_after_e2 and len(ledger_after_e2) == 2, "字段 认知异常导致客观正式事件丢失"

        # 排除故障后重试：恰好补齐一次，不重复给前者发信
        _FlakyVisibilityRule.fail_calls = []
        assert eng.sync() == 1
        assert eng.consumed_count == 2
        for sid in ("wangwu", "zhangsan"):
            n6 = sum(1 for o in eng.view_for(sid).observations if o.learned_time == 6)
            assert n6 == 1, f"字段 重试后重复收信或漏信: {sid} 收到 {n6} 条"


# ---- 守卫锁 ----------------------------------------------------------------

def _cog_py_files():
    return sorted((ROOT / "simulation" / "cognition").glob("*.py"))


def check_dependency_lock():
    forbidden_for_view = ("simulation.runtime", "simulation.execution", "engine", "audit",
                          "memory", "observation", "message", "snapshot")
    for path in _cog_py_files():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        mods = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                mods.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                mods.append(("." * node.level) + (node.module or ""))
        for m in mods:
            root_name = m.lstrip(".").split(".")[0]
            assert root_name not in ("spine", "judges", "store", "canonlint"), f"{path.name} 依赖了判定/冻结层 {m}"
        if path.name in ("view.py", "belief.py"):
            for m in mods:
                if path.name == "view.py":
                    hit = m in forbidden_for_view or any(
                        m.startswith(p + ".") or m.startswith("simulation." + p)
                        for p in ("simulation.runtime", "simulation.execution"))
                    assert not hit and not m.startswith((".engine", ".audit", ".memory", ".observation", ".message", ".snapshot")), \
                        f"隔离视图 view.py 依赖了后台模块：{m}"
                else:
                    assert not m.startswith(("simulation.runtime", "simulation.execution", ".engine")), \
                        f"belief.py 依赖了运行/执行模块：{m}"


def check_no_objective_mutation_or_file_write_lock():
    banned_calls = {"commit", "commit_all", "commit_execution", "replay_executor_deltas",
                    "attach_execution_records", "advance_clock", "execute"}
    for path in _cog_py_files():
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.id if isinstance(fn, ast.Name) else (fn.attr if isinstance(fn, ast.Attribute) else "")
                assert name not in ("open", "write_text", "write_bytes", "mkdir", "unlink"), \
                    f"{path.name} 含直接文件写调用：{name}"
                if path.name != "snapshot.py":
                    assert name not in banned_calls, f"{path.name} 调用了客观提交/执行入口：{name}"


def check_no_hardcoded_ids_lock():
    tokens = ("licheng", "wangwu", "zhangsan", "zhaoliu", "tongdeng", "matou", "cangku",
              "qinghe", "baishi", "granary", "secret-granary", "grey-harbor", "officer",
              "copier", "newcomer")
    for path in _cog_py_files():
        src = path.read_text(encoding="utf-8")
        hits = [t for t in tokens if t in src]
        assert not hits, f"{path.name} 硬编码了实验世界名称或人物 ID：{hits}"


# ---- 第一轮架构审计新增验收 C53–C72 ------------------------------------------

def _rid_of(eng, message_id, receiver):
    for d in eng.deliveries():
        if d.message_id == message_id and d.receiver == receiver:
            return d.delivery_id
    raise AssertionError(f"找不到投递记录 {message_id} -> {receiver}")


def check_c53():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)  # 世界 T5
        eng = CognitionEngine(rt)
        eng.send_message(message_id="future-m", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=15, sent_time=5)
        before = eng.view_for("s").to_json()
        try:
            eng.deliver_due(15)  # 参数不能越过世界时钟 T5
        except CognitionError:
            pass
        assert eng.view_for("s").to_json() == before, "字段 view 世界 T5 显式投递到 T15 使主体提前获得未来消息"
        assert eng.deliver_due() == 0, "字段 deliver_due 世界 T5 无参投递仍投出了 T15 消息"
        assert eng.deliveries(status="pending") != (), "字段 delivery.status 未来消息被错误投递"


def check_c54():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="future-one", sender="a", receiver="s",
                         claims=[BeliefClaim("v", "k", "x")], deliver_at=15, sent_time=5)
        did = _rid_of(eng, "future-one", "s")
        before = eng.view_for("s").to_json()
        try:
            eng.deliver_delivery(did, 15)
        except CognitionError:
            pass
        assert eng.deliver_delivery(did) is False, "字段 deliver_delivery 未到期消息被投递"
        assert eng.view_for("s").to_json() == before, "字段 view 单条投递越过世界时钟导致提前获知"
        rt.advance_clock(15)
        assert eng.deliver_delivery(did) is True, "字段 deliver_delivery 时间合法推进后未投递"


def check_c55():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        before = eng.view_for("s").to_json()
        try:
            eng.grant_initial("s", [BeliefClaim("x", "k", "future")], at_time=15)
        except CognitionError:
            pass
        assert eng.view_for("s").to_json() == before, "字段 grant_initial 未来获知时间被写入认知"
        # 未锚定世界不能靠参数自行建立时间事实
        rt_u, _ = make_rt(Path(tmp) / "u", now=None)
        eng_u = CognitionEngine(rt_u)
        try:
            eng_u.grant_initial("s", [BeliefClaim("x", "k", "v")], at_time=5)
        except CognitionError:
            pass
        else:
            raise AssertionError("字段 grant_initial 时钟未锚定却凭参数建立了获知时间")


def check_c56():
    with tempfile.TemporaryDirectory() as tmp:
        # 先在真实的 T15 世界造出合法的已投递消息记录
        rt15, _ = make_rt(Path(tmp) / "t15", now=5.0)
        e15 = CognitionEngine(rt15)
        e15.send_message(message_id="m-fut", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=15, sent_time=5)
        rt15.advance_clock(15)
        e15.deliver_due()
        fut_mind_data = {
            "observations": [o.to_dict() for o in e15.observations_of("s")],
            "receipts": [r.to_dict() for r in e15.revisions_of("s")],  # 占位，下方从快照读准确结构
        }
        snap15 = CognitionSnapshot.capture(e15).to_document()["cognition"]["minds"][0]
        fut_msg_data = CognitionSnapshot.capture(e15).to_document()["cognition"]["messages"][0]
        fut_dlv_data = CognitionSnapshot.capture(e15).to_document()["cognition"]["deliveries"][0]

        # 再放进 T5 快照（接收者 s 原先无观察无回执），只把时间之外的所有内部关系配齐
        rt5, _ = make_rt(Path(tmp) / "t5", now=5.0)
        e5 = CognitionEngine(rt5)
        doc = CognitionSnapshot.capture(e5).to_document()
        doc["cognition"]["minds"] = [{
            "subject_id": "s", "runtime_key": "cog",
            "observations": snap15["observations"],
            "evidence": snap15["evidence"],
            "revisions": snap15["revisions"],
            "receipts": snap15["receipts"],
        }]
        doc["cognition"]["messages"] = [fut_msg_data]
        doc["cognition"]["deliveries"] = [fut_dlv_data]
        d = _tamper_reseal(doc, lambda d: None)  # 重封外层完整性
        p = Path(tmp) / "c56-future.json"
        p.write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
        rejected = False
        try:
            CognitionSnapshot.from_document(d).restore()
        except SnapshotError:
            rejected = True
        try:
            load_cognition_snapshot(p)
        except SnapshotError:
            pass
        else:
            rejected = False
        assert rejected, "字段 snapshot.restore 恢复出了获知时间晚于快照世界时间的未来消息观察与回执"


def _one_shot_engine_cls():
    class OneShotEngine(CognitionEngine):
        fail_for_message: str | None = None
        has_failed: bool = False
        error_events: list = []

        def _deliver_one(self, delivery_id, now):
            d = self._deliveries.get(delivery_id)
            if d is not None and d.message_id == type(self).fail_for_message and not type(self).has_failed:
                type(self).has_failed = True
                type(self).error_events.append(delivery_id)
                raise RuntimeError("注入一次性投递故障")
            return super()._deliver_one(delivery_id, now)
    return OneShotEngine


def check_c57():
    cls = _one_shot_engine_cls()
    cls.fail_for_message = "msg-B"
    cls.has_failed = False
    cls.error_events = []
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=6.0)
        eng = cls(rt)
        for mid, val in (("msg-A", "food-ok"), ("msg-B", "correction"), ("msg-C", "enemy-attack")):
            eng.send_message(message_id=mid, sender="src", receiver="subj",
                             claims=[BeliefClaim("report", "topic", val, fact_time=6)],
                             deliver_at=6, sent_time=5)
        # 入队前语义检查：correct 模式空主张必须在发送时就被拒绝
        try:
            eng.send_message(message_id="bad-empty", sender="src", receiver="subj",
                             claims=(), deliver_at=6, sent_time=5, update_mode="correct")
        except CognitionError:
            pass
        else:
            raise AssertionError("字段 send_message 入队前未拒绝 correct 空主张")

        try:
            eng.deliver_due()
        except Exception:
            pass  # 不依赖异常退出作为判据，继续检查实际投递状态与字段断言
        assert "msg-A" not in cls.error_events
        obs_vals = set()
        for o in eng.observations_of("subj"):
            for c in o.claims:
                obs_vals.add(c.value)
        assert "food-ok" in obs_vals, "字段 C57 消息 A 未成功投递"
        assert "enemy-attack" in obs_vals, "字段 C57 第二条异常导致第三条 C 消息丢失或滞留未投递"
        assert "correction" not in obs_vals, "字段 C57 故障消息 B 未投递却产生了信念内容"
        statuses = {d.message_id: d.status for d in eng.deliveries()}
        assert statuses == {"msg-A": "delivered", "msg-B": "pending", "msg-C": "delivered"}, (
            f"字段 delivery.status 三消息状态错误: {statuses}")
        assert eng.pending_delivery_count() == 1, f"字段 pending 队列 B 应保留可重试: {eng.pending_delivery_count()}"


def check_c58():
    cls = _one_shot_engine_cls()
    cls.fail_for_message = "msg-B"
    cls.has_failed = False
    cls.error_events = []
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=6.0)
        eng = cls(rt)
        for mid in ("msg-A", "msg-B", "msg-C"):
            eng.send_message(message_id=mid, sender="src", receiver="subj",
                             claims=[BeliefClaim("report", "topic", mid)],
                             deliver_at=6, sent_time=5)
        eng.deliver_due()  # B 一次性故障
        for _ in range(5):
            eng.deliver_due()  # 反复重试：B 补投一次，A/C 不重复
        counts = {}
        for o in eng.observations_of("subj"):
            for c in o.claims:
                counts[c.value] = counts.get(c.value, 0) + 1
        assert counts == {"msg-A": 1, "msg-B": 1, "msg-C": 1}, f"字段 C58 反复重试后消息计数不恰好为 1: {counts}"
        assert eng.pending_delivery_count() == 0, "字段 pending 队列 重试后仍有积压"


def check_c59():
    cls = _one_shot_engine_cls()
    cls.fail_for_message = "msg-B"
    cls.has_failed = False
    cls.error_events = []
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=6.0)
        eng = cls(rt)
        for mid in ("msg-A", "msg-B", "msg-C"):
            eng.send_message(message_id=mid, sender="src", receiver="subj",
                             claims=[BeliefClaim("report", "topic", mid)],
                             deliver_at=6, sent_time=5)
        eng.deliver_due()  # 一次性故障已发生
        snap = CognitionSnapshot.capture(eng)
        # 分支甲：连续运行；分支乙：快照恢复后运行
        eng.deliver_due()
        rt_b, _ = make_rt(Path(tmp) / "cont-world", now=6.0)
        # 恢复分支绑定的是快照内新恢复的 Runtime
        restored = snap.restore()
        restored.deliver_due()
        v_cont = eng.view_for("subj").to_json()
        v_rest = restored.view_for("subj").to_json()
        assert v_cont == v_rest, "字段 C59 异常后连续运行与快照恢复运行最终主体状态分叉"
        st_cont = [(d.message_id, d.status) for d in eng.deliveries()]
        st_rest = [(d.message_id, d.status) for d in restored.deliveries()]
        assert st_cont == st_rest, "字段 C59 连续与恢复投递状态不一致"


def check_c60():
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, _ = make_rt(Path(tmp) / "a", now=5.0)
        rt_b, _ = make_rt(Path(tmp) / "b", now=5.0)
        ea, eb = CognitionEngine(rt_a), CognitionEngine(rt_b)
        ea.send_message(message_id="official-037", sender="real-sender-a", receiver="s",
                        claims=[BeliefClaim("grain", "v", "enough")], deliver_at=6, sent_time=5,
                        claimed_sender="调查官", visible_origin="调查官")
        eb.send_message(message_id="forged-019", sender="real-sender-b", receiver="s",
                        claims=[BeliefClaim("grain", "v", "enough")], deliver_at=6, sent_time=5,
                        claimed_sender="调查官", visible_origin="调查官")
        rt_a.advance_clock(6)
        rt_b.advance_clock(6)
        ea.deliver_due()
        eb.deliver_due()
        va, vb = ea.view_for("s"), eb.view_for("s")
        assert va.to_dict() == vb.to_dict(), "字段 to_dict 仅后台 message_id 不同导致视图不同"
        assert va.to_json() == vb.to_json(), "字段 to_json 仅后台 message_id 不同导致序列化不同"
        assert va.fingerprint() == vb.fingerprint(), "字段 fingerprint 仅后台 message_id 不同导致指纹不同"
        assert va.query_object("v") == vb.query_object("v"), "字段 query_object 因后台 message_id 不同而不同"
        # 后台审计仍保留原始 message_id
        assert ea.messages()[0].message_id == "official-037" and eb.messages()[0].message_id == "forged-019"


def check_c61():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        hidden_id = "forged-doc-secret-7788"
        eng.send_message(message_id=hidden_id, sender="x", receiver="s",
                         claims=[BeliefClaim("grain", "v", "enough")], deliver_at=6, sent_time=5,
                         actual_origin="forged-document", visible_origin="公文")
        rt.advance_clock(6)
        eng.deliver_due()
        v = eng.view_for("s")
        assert len(v.messages) == 1, "前置：消息应已正常送达"
        mview = v.messages[0]
        assert not hasattr(mview, "message_id"), "字段 MessageView 仍暴露 message_id 属性"
        assert mview.msg_id.startswith("msg-"), f"字段 本地 msg_id 不规范: {mview.msg_id}"
        j = v.to_json()
        assert hidden_id not in j and "forged-doc-secret" not in j, "字段 视图序列化泄露暗示来源的后台 message_id"


def check_c62():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=1)], at_time=1)
        doc = CognitionSnapshot.capture(eng).to_document()

        leaks = []
        for label, mutate in (
            ("改证据value", lambda d: d["cognition"]["minds"][0]["evidence"][0].update(value="zhangsan")),
            ("改证据极性", lambda d: d["cognition"]["minds"][0]["evidence"][0].update(support=False)),
            ("改证据时间", lambda d: d["cognition"]["minds"][0]["evidence"][0].update(fact_time=99)),
        ):
            bad = _tamper_reseal(doc, mutate)
            p = Path(tmp) / f"c62-{label}.json"
            p.write_text(json.dumps(bad, ensure_ascii=False), encoding="utf-8")
            for fn in (lambda: CognitionSnapshot.from_document(bad).restore(),
                       lambda: load_cognition_snapshot(p)):
                try:
                    fn()
                except SnapshotError:
                    pass
                else:
                    leaks.append(label)
        assert not leaks, f"字段 snapshot 证据内容与来源观察不匹配却被恢复接受: {leaks}"


def check_c63():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m1", sender="w", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=6, sent_time=5, text="原件内容")
        rt.advance_clock(6)
        eng.deliver_due()
        doc = CognitionSnapshot.capture(eng).to_document()
        leaks = []
        for label, mutate in (
            ("改回执claims", lambda d: d["cognition"]["minds"][0]["receipts"][0].update(
                claims=[BeliefClaim("custodian", "tongdeng", "licheng").to_dict()])),
            ("改回执text", lambda d: d["cognition"]["minds"][0]["receipts"][0].update(text="伪造文本")),
            ("改回执claimed_sender", lambda d: d["cognition"]["minds"][0]["receipts"][0].update(claimed_sender="别人")),
        ):
            bad = _tamper_reseal(doc, mutate)
            try:
                CognitionSnapshot.from_document(bad).restore()
            except SnapshotError:
                pass
            else:
                leaks.append(label)
        assert not leaks, f"字段 消息原文与接收者回执不一致却被恢复接受: {leaks}"


def check_c64():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="ro", sender="w", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=6, sent_time=5, update_mode="record_only")
        rt.advance_clock(6)
        eng.deliver_due()
        doc = CognitionSnapshot.capture(eng).to_document()

        def add_evil_ev(d):
            from simulation.cognition.belief import EvidenceItem
            ev = EvidenceItem(seq=1, axis="custodian", subject="tongdeng", value="wangwu",
                              support=True, fact_time=5, learned_time=6, source_obs_seq=1,
                              visible_origin="来信", update_mode="record_only",
                              rule_id="directed-message", rule_version=1).to_dict()
            d["cognition"]["minds"][0]["evidence"] = [ev]
        bad = _tamper_reseal(doc, add_evil_ev)
        try:
            CognitionSnapshot.from_document(bad).restore()
        except SnapshotError:
            return
        raise AssertionError("字段 snapshot record_only 观察被附加了信念证据却仍恢复成功")


def check_c65():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng.send_message(message_id="corr1", sender="a", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                         deliver_at=2, sent_time=2, update_mode="correct")
        eng.send_message(message_id="other-ev", sender="b", receiver="s",
                         claims=[BeliefClaim("location", "tongdeng", "matou", fact_time=2)],
                         deliver_at=2, sent_time=2, update_mode="accept")
        eng.deliver_due()
        assert len(eng.revisions_of("s")) == 1
        doc = CognitionSnapshot.capture(eng).to_document()
        # 单独把另一条观察产生的证据 seq 塞进修正记录 added_ev_seqs（不动 source_obs_seq / 撤旧列表）
        m_dict = doc["cognition"]["minds"][0]
        foreign_ev_seq = max(ev["seq"] for ev in m_dict["evidence"])
        assert foreign_ev_seq not in m_dict["revisions"][0]["added_ev_seqs"]

        def add_foreign(d):
            d["cognition"]["minds"][0]["revisions"][0]["added_ev_seqs"].append(foreign_ev_seq)
        bad = _tamper_reseal(doc, add_foreign)
        try:
            CognitionSnapshot.from_document(bad).restore()
        except SnapshotError:
            return
        raise AssertionError("字段 修正记录引用了非本来源观察产生的证据却仍恢复成功")


def check_c66():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="a::b", sender="s", receiver="c",
                         claims=[BeliefClaim("tag", "k", "first-msg-value")], deliver_at=6, sent_time=5)
        eng.send_message(message_id="a", sender="s", receiver="b::c",
                         claims=[BeliefClaim("tag", "k", "second-msg-value")], deliver_at=6, sent_time=5)
        assert len(eng.deliveries()) == 2, f"字段 delivery_id 拼接碰撞导致投递被覆盖: {len(eng.deliveries())}"
        ids = [d.delivery_id for d in eng.deliveries()]
        assert len(set(ids)) == 2, "字段 delivery_id 两条不同投递的 ID 相同"
        rt.advance_clock(6)
        eng.deliver_due()
        vc, vbc = eng.view_for("c"), eng.view_for("b::c")
        assert vc.belief_status("tag", "k", "first-msg-value") is Status.TRUE
        assert vc.belief_status("tag", "k", "second-msg-value") is not Status.TRUE, "字段 碰撞接收者串了消息"
        assert vbc.belief_status("tag", "k", "second-msg-value") is Status.TRUE
        # 快照往返后依然独立
        rb = CognitionSnapshot.capture(eng).restore()
        assert rb.view_for("c").to_json() == vc.to_json() and rb.view_for("b::c").to_json() == vbc.to_json(), "字段 快照恢复碰撞投递串内容"


def check_c67():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="dup-time", sender="a", receiver="s",
                         claims=[BeliefClaim("x", "k", "v")], deliver_at=10, sent_time=5)
        rejected = False
        try:
            eng.send_message(message_id="dup-time", sender="a", receiver="s",
                             claims=[BeliefClaim("x", "k", "v")], deliver_at=20, sent_time=5)
        except CognitionError:
            rejected = True
        assert rejected, "字段 send_message 同消息重复发送更改预计送达时间被静默接受"
        orig_d = eng.deliveries()[0]
        assert orig_d.deliver_at == 10, f"字段 deliver_at 原预计时间被静默改掉: {orig_d.deliver_at}"
        # 显式改期接口：合法改到 20 后按 20 投递一次
        eng.reschedule_delivery(orig_d.delivery_id, 20)
        rt.advance_clock(10)
        assert eng.deliver_due() == 0, "字段 reschedule 改期后仍在旧时间投递"
        rt.advance_clock(20)
        assert eng.deliver_due() == 1, "字段 reschedule 改期后新时间未投递"


def check_c68():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=None)  # 未锚定时钟
        eng = CognitionEngine(rt)
        eng.grant_initial("licheng", [BeliefClaim("custodian", "tongdeng", "licheng")])  # at_time 未指定
        assert eng.observations_of("licheng")[0].learned_time is None
        rt.advance_clock(5)  # 世界首次推进锚定到 T5
        snap = CognitionSnapshot.capture(eng)
        p = Path(tmp) / "c68-snap.json"
        save_cognition_snapshot(snap, p)
        try:
            restored = load_cognition_snapshot(p).restore()
        except Exception as e:
            raise AssertionError(f"字段 C68 合法未锚定初始认知在时钟锚定后恢复被拒: {type(e).__name__}: {e}") from e
        v = restored.view_for("licheng")
        assert v.belief_status("custodian", "tongdeng", "licheng") is Status.TRUE, "字段 C68 恢复后未锚定期初始信念丢失"
        init_obs = [o for o in restored.observations_of("licheng") if o.source_kind == "initial"][0]
        assert init_obs.learned_time is None, f"字段 C68 背景知识未指定获知时间语义被篡改: {init_obs.learned_time}"


def check_c69():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        # skill 轴未显式声明排他 → 天然多值，不应互否
        eng = CognitionEngine(rt)
        eng.grant_initial("p1", [BeliefClaim("skill", "p1", "木工", fact_time=1),
                                 BeliefClaim("skill", "p1", "铁匠", fact_time=1)], at_time=1)
        assert eng.view_for("p1").belief_status("skill", "p1", "木工") is Status.TRUE, "字段 多值技能被误当排他"
        assert eng.view_for("p1").belief_status("skill", "p1", "铁匠") is Status.TRUE, "字段 多值技能被误当排他"
        # 修正木工相关主张时不得撤销无关的铁匠信念
        eng.send_message(message_id="fix-skill", sender="a", receiver="p1",
                         claims=[BeliefClaim("skill", "p1", "木工", negate=True, fact_time=2)],
                         deliver_at=2, sent_time=2, update_mode="correct")
        eng.deliver_due()
        assert eng.view_for("p1").belief_status("skill", "p1", "铁匠") is Status.TRUE, "字段 C69 非排他属性修正误撤了铁匠信念"
        # 正向修正同轴另一值也不误撤非排他轴其他值：对 custodian 排他轴保持可替换
        eng.grant_initial("p1", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng.send_message(message_id="fix-cus", sender="a", receiver="p1",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                         deliver_at=3, sent_time=2, update_mode="correct")
        eng.deliver_due()
        assert eng.view_for("p1").current_value("custodian", "tongdeng") == "wangwu"
        # 非排他轴正向 correct 默认只撤同 value，不误撤另一取值
        eng.send_message(message_id="fix-skill-pos", sender="a", receiver="p1",
                         claims=[BeliefClaim("skill", "p1", "木工", fact_time=4)],
                         deliver_at=4, sent_time=4, update_mode="correct")
        eng.deliver_due()
        assert eng.view_for("p1").belief_status("skill", "p1", "铁匠") is Status.TRUE, "字段 C69 正向修正误撤同属性其他取值"


def check_c70():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=5)
        v = eng.view_for("s")
        for m in (v._belief_map, v._ref_map):
            for attr_val in vars(m).values():
                assert not isinstance(attr_val, (dict, list, set)), f"字段 _FrozenMap 底层仍含可变容器 {type(attr_val).__name__}"
            try:
                m._pairs = ()
            except Exception:
                pass
            else:
                raise AssertionError("字段 _FrozenMap 内部属性可被重新赋值")
            k = next(iter(m))
            try:
                m[k] = "evil"
            except TypeError:
                pass
            else:
                raise AssertionError("字段 _FrozenMap 支持 setitem")
        before = v.to_json()
        q1 = v.belief("custodian", "tongdeng", "licheng")
        for _ in range(50):
            assert v.belief("custodian", "tongdeng", "licheng") == q1
            assert v.to_json() == before
        q2 = SubjectView.from_dict(v.to_dict()).belief("custodian", "tongdeng", "licheng")
        assert q1 == q2, "字段 查询结果与反序列化查询结果不一致"


def check_c71():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        r1 = VisibilityRule(rule_id="rule-x", event_type="custody_transfer", observation_type="participant",
                            receiver_mode="roles", match_roles=("actor", "receiver"), version=1,
                            visible_fields=("custodian",))
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="e1", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng = CognitionEngine(rt, visibility_rules=[r1])
        eng.sync()
        snap = CognitionSnapshot.capture(eng)
        r2_incompat = VisibilityRule(rule_id="rule-x", event_type="custody_transfer", observation_type="participant",
                                     receiver_mode="roles", match_roles=("actor", "receiver"), version=2,
                                     visible_fields=("custodian",))
        try:
            snap.restore(visibility_rules=[r2_incompat])
        except SnapshotError:
            pass
        else:
            raise AssertionError("字段 C71 恢复时提供不兼容规则版本未显式拒绝")
        # 显式声明规则变化后允许，并打明确标记；旧观察规则版本不被改写
        restored = snap.restore(visibility_rules=[r2_incompat], allow_rule_change=True)
        changes = restored.rule_changes
        assert changes and changes[0][0] == "rule-x" and changes[0][1] == 1 and changes[0][2] == 2, f"字段 rule_changes 未记录规则版本变更: {changes}"
        assert restored.observations_of("wangwu")[0].rule_version == 1, "字段 旧观察规则版本被篡改"
        # 提供与原记录完全相同的规则版本 → 声明完整投影重验证通过
        r1_full = snap.restore(visibility_rules=[r1])
        info = r1_full.restoration_info
        assert info is not None and info.get("unverified_projection_count") == 0, f"字段 restoration_info 未如实报告验证程度: {info}"


def check_c72():
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, _ = make_rt(Path(tmp) / "a", now=5.0)
        rt_b, _ = make_rt(Path(tmp) / "b", now=5.0)
        ea, eb = CognitionEngine(rt_a), CognitionEngine(rt_b)
        # 同刻两封消息：入队顺序一致，但后台 message_id 排序完全颠倒
        for eng, ids in ((ea, ("zzz-secret-9", "aaa-official-1")), (eb, ("mmm-x", "bbb-y"))):
            eng.send_message(message_id=ids[0], sender="s", receiver="s",
                             claims=[BeliefClaim("x", "k1", "alpha")], deliver_at=6, sent_time=5)
            eng.send_message(message_id=ids[1], sender="s", receiver="s",
                             claims=[BeliefClaim("x", "k2", "beta")], deliver_at=6, sent_time=5)
        # 世界 B 另有大量隐藏通信（给别人待投递、给别人已投递）改变后台编号数量
        for i in range(5):
            eb.send_message(message_id=f"hidden-bg-{i}", sender="s", receiver=f"bg-{i}",
                            claims=[BeliefClaim("secret", "k", "v")], deliver_at=6, sent_time=5)
        rt_a.advance_clock(6)
        rt_b.advance_clock(6)
        ea.deliver_due()
        eb.deliver_due()
        va, vb = ea.view_for("s"), eb.view_for("s")
        assert va.to_json() == vb.to_json() and va.fingerprint() == vb.fingerprint(), "字段 C72 后台编号或隐藏通信数量改变了主体完整决策输入"
        assert va.query_object("k1") == vb.query_object("k1")


# ---- 第二轮架构审计新增验收 C73–C78 ------------------------------------------

def _correct_msg(mid, value, ft=6):
    return BeliefClaim("custodian", "tongdeng", value, fact_time=ft)


def check_c73():
    # 任务书原例：Z 先入库（王五），A 后入库（李成），同刻 T6 到达、均 correct、T5 存档
    for pair in ((("Z", "wangwu"), ("A", "licheng")), (("A", "wangwu"), ("Z", "licheng"))):
        with tempfile.TemporaryDirectory() as tmp:
            (m1, v1), (m2, v2) = pair
            rt, _ = make_rt(tmp, now=5.0)
            eng = CognitionEngine(rt)
            eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=1)], at_time=1)
            for mid, val in ((m1, v1), (m2, v2)):
                eng.send_message(message_id=mid, sender="src", receiver="s",
                                 claims=[_correct_msg(mid, val)], deliver_at=6, sent_time=5,
                                 update_mode="correct")
            snap = CognitionSnapshot.capture(eng)
            restored = snap.restore()
            # 两边都合法推进到 T6 后投递
            rt.advance_clock(6)
            eng.deliver_due()
            restored.runtime.advance_clock(6)
            restored.deliver_due()
            b_live = eng.view_for("s").current_value("custodian", "tongdeng")
            b_rest = restored.view_for("s").current_value("custodian", "tongdeng")
            assert b_live == v2, f"前置连续投递顺序错误: 得到 {b_live} 期望后入队的 {v2}"
            assert b_rest == b_live, f"字段 C73 存档恢复改变了同刻投递顺序与最终信念: 连续={b_live} 恢复={b_rest} (pair={pair})"
            assert restored.view_for("s").to_json() == eng.view_for("s").to_json(), "字段 C73 恢复后完整视图与连续运行不一致"


def check_c74():
    # 重试交叉 + 改期交叉：待投递顺序在故障重试和改期后拍快照恢复仍保持一致
    for mode in ("retry", "reschedule"):
        with tempfile.TemporaryDirectory() as tmp:
            rt, _ = make_rt(tmp, now=5.0)
            eng = CognitionEngine(rt)
            eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "zhaoliu", fact_time=1)], at_time=1)
            eng.send_message(message_id="ZZZ-first", sender="src", receiver="s",
                             claims=[_correct_msg("ZZZ-first", "wangwu")], deliver_at=6, sent_time=5,
                             update_mode="correct")
            eng.send_message(message_id="AAA-second", sender="src", receiver="s",
                             claims=[_correct_msg("AAA-second", "licheng")], deliver_at=6, sent_time=5,
                             update_mode="correct")
            if mode == "reschedule":
                # 把第二条显式改期到同一时刻 T6（改时间不动相对入队序，或者改前再改回）
                did_a = _rid_of(eng, "AAA-second", "s")
                eng.reschedule_delivery(did_a, 7)
                eng.reschedule_delivery(did_a, 6)
            snap = CognitionSnapshot.capture(eng)
            restored = snap.restore()
            # 先推进到 T6 做一次部分/失败投递再拍一次快照（重试交叉）
            rt.advance_clock(6)
            restored.runtime.advance_clock(6)
            eng.deliver_due()
            restored.deliver_due()
            assert eng.view_for("s").to_json() == restored.view_for("s").to_json(), (
                f"字段 C74 模式 {mode} 连续与恢复视图不一致")


def check_c75():
    with tempfile.TemporaryDirectory() as tmp:
        # 排他轴 custodian，显式 correction_scope="value" 应只修正王五取值，保留李成旧支持
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=1)
        eng.send_message(message_id="explicit-value", sender="a", receiver="s",
                         claims=[_correct_msg("explicit-value", "wangwu", ft=5)],
                         deliver_at=6, sent_time=5, update_mode="correct",
                         correction_scope="value")
        rt.advance_clock(6)
        eng.deliver_due()
        obs_msg = [o for o in eng.observations_of("s") if o.source_kind == "message"][0]
        assert obs_msg.correction_scope == "value", f"字段 observation.correction_scope 投递时丢失: {obs_msg.correction_scope}"

        licheng_evs = [e for e in eng.evidence_history("s")
                       if e.axis == "custodian" and e.value == "licheng" and e.support]
        assert len(licheng_evs) == 1 and licheng_evs[0].retracted_by is None, (
            "字段 C75 显式 value 范围竟撤销了李成的旧支持")
        assert eng.view_for("s").belief_status("custodian", "tongdeng", "wangwu") is Status.BOTH, "字段 C75 冲突应允许 Both"

        # 默认范围对照（不传 correction_scope）→ 按排他默认撤掉李成旧支持
        rt2, _ = make_rt(Path(tmp) / "default", now=5.0)
        eng2 = CognitionEngine(rt2)
        eng2.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        eng2.send_message(message_id="default-scope", sender="a", receiver="s",
                          claims=[_correct_msg("default-scope", "wangwu", ft=2)],
                          deliver_at=6, sent_time=5, update_mode="correct")
        rt2.advance_clock(6)
        eng2.deliver_due()
        assert eng2.view_for("s").current_value("custodian", "tongdeng") == "wangwu", "字段 C75 默认范围未按排他默认替换"

        # 快照恢复保持显式 correction_scope（P4 撤旧范围核对也按显式范围走）
        snap = CognitionSnapshot.capture(eng)
        rb = snap.restore()
        assert rb.view_for("s").to_json() == eng.view_for("s").to_json(), "字段 C75 快照恢复丢失 correction_scope 语义"


def check_c76():
    # P9：观察者资格（异地冒领）与适用规则选择（非最高优先级规则顶替）在完整规则下必须被拒
    with tempfile.TemporaryDirectory() as tmp:
        wit_r = VisibilityRule(rule_id="w-rule", event_type="custody_transfer", observation_type="witness",
                               receiver_mode="at_location", watchers=("zhaoliu", "zhangsan"),
                               require_same_location=True, priority=5,
                               visible_fields=("custodian",), label="目击", update_mode="accept")
        hi_r = VisibilityRule(rule_id="hi-rule", event_type="custody_transfer", observation_type="witness",
                              receiver_mode="at_location", watchers=("zhaoliu",),
                              require_same_location=True, priority=50,
                              visible_fields=("custodian",), label="目击", update_mode="accept")
        leaks = []

        def expect_reject(label, bad_doc, rules):
            try:
                CognitionSnapshot.from_document(bad_doc).restore(visibility_rules=rules)
            except SnapshotError:
                return
            leaks.append(label)

        # 1. 异地冒领甲的目击观察（连证据一起配齐，内部自洽、哈希全重封）
        rt, _ = make_rt(tmp, harbor_files(zhangsan_at="cangku"), now=5.0)
        e03 = exec_engine(rt)
        e03.execute(EventProposal(event_id="ev-h", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt)
        eng = CognitionEngine(rt, visibility_rules=[wit_r])
        eng.sync()
        doc = CognitionSnapshot.capture(eng).to_document()

        def impersonate(d):
            minds = d["cognition"]["minds"]
            m_src = next(m for m in minds if m["subject_id"] == "zhaoliu")
            m_dst = next((m for m in minds if m["subject_id"] == "zhangsan"), None)
            if m_dst is None:
                m_dst = {"subject_id": "zhangsan", "runtime_key": "cog",
                         "observations": [], "evidence": [], "revisions": [], "receipts": []}
                minds.append(m_dst)
            obs_copy = json.loads(json.dumps(m_src["observations"][0]))
            obs_copy["seq"] = 1
            obs_copy["observation_id"] = "zhangsan:obs:1"
            obs_copy["subject_id"] = "zhangsan"
            m_dst["observations"] = [obs_copy]
            ev_copies = []
            for i, ev in enumerate([e for e in m_src["evidence"] if e["source_obs_seq"] == 1]):
                ec = json.loads(json.dumps(ev))
                ec["seq"] = i + 1
                ec["source_obs_seq"] = 1
                ev_copies.append(ec)
            m_dst["evidence"] = ev_copies
        expect_reject("异地主体冒领目击观察竟通过完整规则恢复验证", _tamper_reseal(doc, impersonate), [wit_r])

        # 2. 把胜出高优先级规则的 rule_id 偷换成低优先级规则（投影与字段完全一样）
        rt2, _ = make_rt(Path(tmp) / "p2", now=5.0)
        e03b = exec_engine(rt2)
        e03b.execute(EventProposal(event_id="ev-h2", event_type="custody_transfer",
                                   actor="licheng", participants=(("receiver", "wangwu"),),
                                   objects=("tongdeng",), at=5, location="matou", origin="test"), rt2)
        eng2 = CognitionEngine(rt2, visibility_rules=[wit_r, hi_r])
        eng2.sync()
        doc2 = CognitionSnapshot.capture(eng2).to_document()

        def swap_rule_id(d):
            for m in d["cognition"]["minds"]:
                if m["subject_id"] == "zhaoliu":
                    m["observations"][0]["rule_id"] = "w-rule"
                    for ev in m["evidence"]:
                        ev["rule_id"] = "w-rule"
        expect_reject("非最高优先级规则顶替胜出规则竟通过验证", _tamper_reseal(doc2, swap_rule_id), [wit_r, hi_r])
        assert not leaks, f"字段 C76 恢复观察者资格/规则选择核对漏检: {leaks}"


def check_c77():
    # P9：update_mode 与 correction_scope 与来源消息/规则绑定
    with tempfile.TemporaryDirectory() as tmp:
        leaks = []
        # (a) 消息 update_mode 绑定：原 m.update_mode=None（默认 accept），把观察与证据改成 keep_conflict
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m-bind", sender="w", receiver="s",
                         claims=[BeliefClaim("custodian", "tongdeng", "wangwu")],
                         deliver_at=5, sent_time=5, update_mode=None)
        eng.deliver_due()
        doc = CognitionSnapshot.capture(eng).to_document()

        def tamper_um(d):
            m = d["cognition"]["minds"][0]
            m["observations"][0]["update_mode"] = "keep_conflict"
            for ev in m["evidence"]:
                ev["update_mode"] = "keep_conflict"
        bad = _tamper_reseal(doc, tamper_um)
        try:
            CognitionSnapshot.from_document(bad).restore()
        except SnapshotError:
            pass
        else:
            leaks.append("观察 update_mode 被改成与消息不一致竟恢复成功")

        # (b) 消息 correction_scope 绑定：m.correction_scope='value' 改为 None（重新撤旧范围仍允许，单靠绑定检查抓）
        rt_b, _ = make_rt(Path(tmp) / "b", now=5.0)
        eng_b = CognitionEngine(rt_b)
        eng_b.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=1)], at_time=1)
        eng_b.send_message(message_id="m-scope", sender="w", receiver="s",
                           claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                           deliver_at=5, sent_time=5, update_mode="correct",
                           correction_scope="value")
        eng_b.deliver_due()
        doc_b = CognitionSnapshot.capture(eng_b).to_document()
        # 确认原快照（显式 value 范围下撤旧与新增）本身能被 P4 正确接受
        try:
            CognitionSnapshot.from_document(doc_b).restore()
        except SnapshotError as e:
            leaks.append(f"原显式 correction_scope 快照恢复被拒: {e}")

        def clear_msg_scope(d):
            for o in d["cognition"]["minds"][0]["observations"]:
                if o["source_kind"] == "message":
                    o["correction_scope"] = None
        bad_b = _tamper_reseal(doc_b, clear_msg_scope)
        try:
            CognitionSnapshot.from_document(bad_b).restore()
        except SnapshotError:
            pass
        else:
            leaks.append("观察 correction_scope 与来源消息不一致竟恢复成功")

        # (c) 事件观察 update_mode 与规则不一致：规则 update_mode=accept，偷改成 record_only 且清空证据（使证据检查不报）
        wit_ro = VisibilityRule(rule_id="w-acc", event_type="custody_transfer", observation_type="participant",
                                receiver_mode="roles", match_roles=("actor",), visible_fields=("custodian",),
                                update_mode="accept")
        rt_e, _ = make_rt(Path(tmp) / "e", now=5.0)
        e03 = exec_engine(rt_e)
        e03.execute(EventProposal(event_id="ev-um", event_type="custody_transfer",
                                  actor="licheng", participants=(("receiver", "wangwu"),),
                                  objects=("tongdeng",), at=5, location="matou", origin="test"), rt_e)
        eng_e = CognitionEngine(rt_e, visibility_rules=[wit_ro])
        eng_e.sync()
        doc_e = CognitionSnapshot.capture(eng_e).to_document()

        def tamper_ev_mode(d):
            for m in d["cognition"]["minds"]:
                if m["subject_id"] == "licheng":
                    m["observations"][0]["update_mode"] = "record_only"
                    m["evidence"] = []
        bad_e = _tamper_reseal(doc_e, tamper_ev_mode)
        try:
            CognitionSnapshot.from_document(bad_e).restore(visibility_rules=[wit_ro])
        except SnapshotError:
            pass
        else:
            leaks.append("事件观察 update_mode 与规则不一致竟恢复成功")
        assert not leaks, f"字段 C77 模式绑定核对漏检: {leaks}"


def check_c78():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = make_rt(tmp, now=5.0)
        eng = CognitionEngine(rt)
        eng.send_message(message_id="m-cut", sender="a", receiver="s",
                         claims=[BeliefClaim("report", "k", "v")], deliver_at=8, sent_time=5)
        rt.advance_clock(10)  # 当前世界时间 T10，消息预计 T8 到达
        did = _rid_of(eng, "m-cut", "s")
        # 单条投递指定历史截止时间 T6 < T预计送达 T8 → 不应投递
        r_one = eng.deliver_delivery(did, 6)
        assert r_one is False and len(eng.view_for("s").observations) == 0, "字段 C78 单条投递忽略了 to_time 到期筛选"
        # 批量投递同样截止 T6 → 也不投递（一致性）
        assert eng.deliver_due(6) == 0
        # 单条给截止 T8（>= 预计到达），实际获知时间仍记世界当前 T10
        assert eng.deliver_delivery(did, 8) is True, "字段 C78 已到达到期窗口的消息单条未投递"
        d_rec = eng.deliveries()[0]
        obs = eng.observations_of("s")[0]
        assert obs.learned_time == 10 and d_rec.delivered_at == 10, (
            f"字段 C78 实际获知时间不等于世界当前时间: obs={obs.learned_time}, dlv={d_rec.delivered_at}")


CHECKS = [
    ("C01 主体身份及认知实例独立", check_c01),
    ("C02 未授予的信息保持 Unknown", check_c02),
    ("C03 主体信念支持四值逻辑", check_c03),
    ("C04 同一实体允许不同主体持有不同信念", check_c04),
    ("C05 主体错误认知不修改客观状态", check_c05),
    ("C06 主体可持有未证实对象的局部指称", check_c06),
    ("C07 主体认知查询为只读", check_c07),
    ("C08 跨运行实例认知隔离", check_c08),
    ("C09 直接参与者获得声明范围内的观察", check_c09),
    ("C10 未目击者不自动获得事件信息", check_c10),
    ("C11 合法目击者获得观察", check_c11),
    ("C12 同地点不自动获得所有秘密信息", check_c12),
    ("C13 同一事件对不同主体产生不同观察", check_c13),
    ("C14 消息发送时不提前更新接收者", check_c14),
    ("C15 消息按世界时间送达", check_c15),
    ("C16 重复消息不重复生效", check_c16),
    ("C17 多接收者分别投递", check_c17),
    ("C18 延迟消息不出现在主体视图", check_c18),
    ("C19 客观错误的消息可以被正常传递", check_c19),
    ("C20 不同时间的事实与消息不被错误合并", check_c20),
    ("C21 观察与采信分离", check_c21),
    ("C22 冲突信息能够保留 Both", check_c22),
    ("C23 明确修正后保留旧信念历史", check_c23),
    ("C24 客观事实变化不自动修正认知", check_c24),
    ("C25 旧报告不无条件覆盖较新的认知", check_c25),
    ("C26 信念能够追溯至合法信息来源", check_c26),
    ("C27 错误理论或错误消息不得固化为客观事实", check_c27),
    ("C28 消息真实来源与主体所知来源分离", check_c28),
    ("C29 隐藏真相相反、观察相同的主体视图一致", check_c29),
    ("C30 隐藏事件不改变主体可见版本与编号", check_c30),
    ("C31 隐藏对象查询不泄露存在性", check_c31),
    ("C32 其他角色认知不可通过主体视图访问", check_c32),
    ("C33 未投递消息不造成可见差异", check_c33),
    ("C34 后台验证原因不泄露给主体", check_c34),
    ("C35 主体视图深层不可变", check_c35),
    ("C36 序列化结果不携带隐藏状态", check_c36),
    ("C37 合法观察发生后主体视图出现预期差异（正向控制）", check_c37),
    ("C38 单独验证事件不产生认知变化", check_c38),
    ("C39 未提交事件不产生正式观察", check_c39),
    ("C40 重复执行不重复生成观察", check_c40),
    ("C41 认知模块不修改客观账本", check_c41),
    ("C42 快照恢复保持信念一致", check_c42),
    ("C43 待送达消息恢复后恰好投递一次", check_c43),
    ("C44 已消费事件恢复后不重复消费", check_c44),
    ("C45 两个恢复实例互不污染", check_c45),
    ("C46 错误认知快照被拒绝", check_c46),
    ("C47 恢复失败不污染已有运行状态", check_c47),
    ("C48 历史观察使用当时状态避免未来信息倒灌", check_c48),
    ("C49 世界A 铜灯交接实验", check_c49),
    ("C50 世界B 两村错误报告与认知修正实验", check_c50),
    ("C51 世界C 秘密粮仓实验", check_c51),
    ("C52 世界D 接线表与历史认知保留实验", check_c52),
    ("成对隐藏世界重点实验（负向隔离 + 正向报告生效）", check_paired_hidden_worlds),
    ("PR03 接口 同步失败整事件回滚可重试且不撤销客观账本", check_sync_failure_retry),
    ("C53 世界T5消息T15显式批量投递不得提前生效", check_c53),
    ("C54 单条投递不得越过世界时间", check_c54),
    ("C55 未来获知时间初始认知不得提前生效", check_c55),
    ("C56 快照拒绝未来消息观察与回执", check_c56),
    ("C57 三条到期消息第二条异常第三条仍正常投递", check_c57),
    ("C58 异常后反复重试已成功消息不重复", check_c58),
    ("C59 异常后连续运行与恢复运行最终状态一致", check_c59),
    ("C60 仅后台消息ID不同两世界完整视图一致", check_c60),
    ("C61 主体视图不含暗示来源的后台消息ID", check_c61),
    ("C62 篡改证据内容但来源合法恢复拒绝", check_c62),
    ("C63 消息回执与原文不一致恢复拒绝", check_c63),
    ("C64 record_only观察被附加证据恢复拒绝", check_c64),
    ("C65 修正记录与来源观察不对应恢复拒绝", check_c65),
    ("C66 消息ID与接收者分隔符碰撞投递仍独立", check_c66),
    ("C67 重复消息更改预计送达时间不静默接受", check_c67),
    ("C68 未锚定授初始认知后推进时间可恢复", check_c68),
    ("C69 非排他属性修正不误撤无关值", check_c69),
    ("C70 视图内部索引深层不可变且查询序列化一致", check_c70),
    ("C71 恢复时规则版本不兼容必须显式处理", check_c71),
    ("C72 后台编号与隐藏通信数量不改变决策输入", check_c72),
    ("C73 同刻消息存档恢复与连续投递顺序一致", check_c73),
    ("C74 改期交叉后待投递顺序恢复快照一致", check_c74),
    ("C75 显式correction_scope投递传递与快照保持", check_c75),
    ("C76 快照恢复核验观察者资格与胜出规则", check_c76),
    ("C77 快照核验update_mode与correction_scope绑定", check_c77),
    ("C78 单条投递遵守截止时间且获知时间取当前时钟", check_c78),
    ("守卫锁 依赖方向与隔离视图零后台 import", check_dependency_lock),
    ("守卫锁 认知层不改客观账本不写文件", check_no_objective_mutation_or_file_write_lock),
    ("守卫锁 无实验人物地点硬编码", check_no_hardcoded_ids_lock),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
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
    total = len(CHECKS)
    if failed:
        print(f"\n{total} 项检查 | {failed} 项失败")
        return 1
    print(f"\n{total} 项检查 | 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
