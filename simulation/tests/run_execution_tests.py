#!/usr/bin/env python3
"""simulation/execution（受控事件执行与世界状态转移）的回归网。

E01–E59 验收场景 + 四值与有效状态基础检查 + 依赖方向／只读／无硬编码锁（变异自证见 PR 报告）。
不引 pytest。
用法: python3 simulation/tests/run_execution_tests.py    退出码: 0=全绿 1=有偏差
"""
from __future__ import annotations

import ast
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import (Evidence, EvidenceKind, Ordering, Status, load_world_state)  # noqa: E402
from simulation.runtime import (ClockError, DeltaError, IdentityError,  # noqa: E402
                                RuntimeId, SnapshotError, SnapshotId, StateDelta,
                                create_runtime, create_runtime_from_snapshot)
from simulation.runtime.testsupport import test_delta  # noqa: E402
from simulation.runtime.deltas import EXECUTOR_WRITE_TOKEN  # noqa: E402
from simulation.execution import EffectiveWorld, EventId  # noqa: E402

BODY = "正文" * 120
GREY_HARBOR = ROOT / "examples" / "grey-harbor"


# ---- 工具 ----------------------------------------------------------------

def _frontmatter(lines: list[str], body: str = BODY) -> str:
    return "---\n" + "\n".join(lines) + "\n---\n\n" + body + "\n"


def entity_card(entry_id: str, type_: str = "character", *, status: str = "canon",
                extra: str = "") -> str:
    lines = [f"id: {entry_id}", f"title: {entry_id}", f"type: {type_}",
             "author: t", "date: 2026-01-01", f"status: {status}",
             "load_bearing: false", "canon_refs: []", "conflicts_with: []",
             "depends_on: []", "superseded_by: null", "ai_assisted: false"]
    if extra:
        lines.append(extra.rstrip("\n"))
    return _frontmatter(lines)


def event_card(entry_id: str, kind: str, *, when_sort=None, when=None,
               by=(), to=(), object=(), from_=(), result=(),
               extra_sort: str = "", extra: str = "") -> str:
    lines = [f"id: {entry_id}", f"title: {entry_id}", "type: event",
             "author: t", "date: 2026-01-01", "status: canon",
             "load_bearing: false", "canon_refs: []", "conflicts_with: []",
             "depends_on: []", "superseded_by: null", "ai_assisted: false"]
    if when is not None:
        lines.append(f"when: {when}")
    if when_sort is not None:
        lines.append(f"when_sort: {when_sort}")
    if extra_sort:
        lines.append(extra_sort.rstrip("\n"))
    if extra:
        lines.append(extra.rstrip("\n"))
    lines.append(f"event_kind: {kind}")
    for name, ids in (("by", by), ("to", to), ("object", object),
                      ("from", from_), ("result", result)):
        if ids:
            lines.append(f"{name}:")
            lines.extend(f"- {i}" for i in ids)
    return _frontmatter(lines)


def make_world(tmp: Path, files: dict[str, str]) -> Path:
    root = tmp / "world"
    (root / "entries").mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (root / "entries" / f"{name}.md").write_text(text, encoding="utf-8")
    return root


def _sample_evidence() -> Evidence:
    return Evidence(kind=EvidenceKind.EVENT, card_id="ev-1", rel="entries/ev-1.md",
                    digest="0" * 64, card_status="canon", source_field="custody.to",
                    event_kind="custody", when=None, when_sort=1.0,
                    ordering=Ordering.WHEN_SORT)


# ---- 1. 基础类型、四值与有效状态 ------------------------------------------

def check_event_identity_types():
    from simulation.execution.identity import EventId, as_event_id

    eid = EventId("ev-x")
    assert str(eid) == "ev-x"
    assert eid != RuntimeId("ev-x") and eid != SnapshotId("ev-x")
    assert isinstance(eid, EventId)
    for bad in ("", None, 1, b"x"):
        try:
            EventId(bad)
        except IdentityError:
            pass
        else:
            raise AssertionError(f"事件身份没拒绝 {bad!r}")
    for bad in (RuntimeId("r"), SnapshotId("s"), ""):
        try:
            as_event_id(bad)
        except IdentityError:
            pass
        else:
            raise AssertionError("as_event_id 没拒绝混用或空值")
    assert as_event_id("ev-1") == EventId("ev-1")
    assert as_event_id(eid) is eid


def check_proposal_validation_and_digest():
    from simulation.execution.identity import EventId
    from simulation.execution.proposal import EventProposal, ProposalError

    def make(**overrides):
        base = dict(event_id="ev-1", event_type="custody_transfer", actor="licheng",
                    participants=(("receiver", "wangwu"),), objects=("tongdeng",),
                    at=5, location="matou", params={"note": "合法参数"},
                    origin="test", parents=(), rule_version=1)
        base.update(overrides)
        return EventProposal(**base)

    p = make()
    assert isinstance(p.event_id, EventId)
    # 参数与参与者的排列顺序不影响内容指纹
    same = make(participants=(("receiver", "wangwu"),), params={"note": "合法参数"})
    assert p.digest() == same.digest()
    assert p.digest() != make(actor="other").digest()
    # 拒绝自带差分或验证结果
    for key in ("delta", "deltas", "state_delta", "effect", "effects", "after",
                "value_override", "verdict", "status"):
        try:
            make(params={key: "x"})
        except ProposalError:
            pass
        else:
            raise AssertionError(f"提案自带非法字段 `{key}` 却没被拒绝")
    for bad in (dict(event_type=""), dict(origin=""), dict(rule_version=0),
                dict(rule_version=True), dict(at=float("nan")), dict(at="x"),
                dict(actor=""), dict(participants=(("receiver", "a"), ("receiver", "b")))):
        try:
            make(**bad)
        except ProposalError:
            pass
        else:
            raise AssertionError(f"坏提案没被拒绝：{bad}")
    # 往返与严格反序列化
    data = p.to_dict()
    assert EventProposal.from_dict(data).digest() == p.digest()
    for bad_data in ({"event_type": "x"}, dict(data, params=[1])):
        try:
            EventProposal.from_dict(bad_data)
        except ProposalError:
            pass
        else:
            raise AssertionError("坏提案字典没被拒绝")


def check_four_value_verdict_mapping():
    from simulation.execution.conditions import ConditionResult
    from simulation.execution.validation import ValidationResult

    def cond(name, status):
        return ConditionResult(name=name, status=status, support=(_sample_evidence(),))

    cases = [
        ((Status.TRUE, Status.TRUE), ("valid", Status.TRUE)),
        ((Status.TRUE, Status.FALSE), ("rejected", Status.FALSE)),
        ((Status.TRUE, Status.UNKNOWN), ("unresolved", Status.UNKNOWN)),
        ((Status.TRUE, Status.BOTH), ("conflict", Status.BOTH)),
        ((Status.UNKNOWN, Status.BOTH), ("conflict", Status.BOTH)),
        ((Status.FALSE, Status.BOTH), ("conflict", Status.BOTH)),
        ((Status.UNKNOWN, Status.FALSE), ("rejected", Status.FALSE)),
    ]
    for statuses, expected in cases:
        got = ValidationResult.summarize([cond(f"c{i}", s) for i, s in enumerate(statuses)])
        assert got == expected, (statuses, got)

    # 汇总结果必须与条件自洽；条件各自保留证据
    vr = ValidationResult.build(conditions=[cond("a", Status.TRUE), cond("b", Status.BOTH)],
                                proposal_id="ev-1", proposal_digest="d" * 64,
                                rule_id="r", rule_version=1, state_version=0, clock_now=None)
    assert vr.verdict == "conflict" and vr.overall is Status.BOTH
    assert len(vr.conditions) == 2 and all(c.support for c in vr.conditions)
    assert vr.to_dict() and ValidationResult.from_dict(vr.to_dict()).to_dict() == vr.to_dict()
    # 篡改汇总结果却不改条件 → 重建拒绝
    bad = vr.to_dict()
    bad["verdict"] = "valid"
    try:
        ValidationResult.from_dict(bad)
    except Exception:
        pass
    else:
        raise AssertionError("篡改后的验证结果没被拒")


def check_effective_world_queries():
    from simulation.execution import EffectiveWorld, EventProposal, ExecutionEngine
    from simulation.execution.custody import CustodyTransferRule

    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper"),
            "other": entity_card("other"),
            "lamp2": entity_card("lamp2", "item"),
            "harbor": entity_card("harbor", "location"),
            "dead": entity_card("dead", "item"),
            "ev-c1": event_card("ev-c1", "custody", when_sort=1.0, by=("other",),
                                to=("keeper",), object=("lamp",)),
            "ev-c2": event_card("ev-c2", "custody", when_sort=2.0, by=("other",),
                                to=("other",), object=("lamp2",)),
            "ev-c3": event_card("ev-c3", "custody", when_sort=2.0, by=("other",),
                                to=("keeper",), object=("lamp2",)),
            "ev-mk": event_card("ev-mk", "move", when_sort=1.0, object=("keeper",), to=("harbor",)),
            "ev-mo": event_card("ev-mo", "move", when_sort=1.0, object=("other",), to=("harbor",)),
            "ev-move": event_card("ev-move", "move", when_sort=1.0,
                                  object=("lamp",), to=("harbor",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=1.0, object=("dead",)),
            "ev-ghost": event_card("ev-ghost", "modify", when_sort=1.0,
                                   object=("ghost",)),
        })
        runtime = create_runtime(load_world_state(root))
        runtime.advance_clock(5.0)
        world = EffectiveWorld(runtime)
        eff = world.effective("custodian", "lamp")
        assert eff.value == "keeper" and eff.source == "base"
        assert eff.value is not None and not eff.base_undecided
        assert world.effective("location", "lamp").value == "harbor"

        # 运行期事件覆盖优先于基础值（通过执行器受控产生）
        engine = ExecutionEngine(runtime, rules=[CustodyTransferRule()])
        prop = EventProposal(event_id="ev-run", event_type="custody_transfer", actor="keeper",
                             participants=(("receiver", "other"),), objects=("lamp",),
                             at=5.0, location="harbor", origin="test")
        res = engine.execute(prop, runtime)
        assert res.status == "Committed", res.reasons
        eff2 = EffectiveWorld(runtime).effective("custodian", "lamp")
        assert eff2.value == "other" and eff2.source == "event" and eff2.event_id == "ev-run"

        # test-support 覆盖不算正式事实来源：有效位置仍是基础值 harbor
        runtime.commit(test_delta("lamp", "location", "ghost-place"))
        loc_eff = EffectiveWorld(runtime).effective("location", "lamp")
        assert loc_eff.value == "harbor" and loc_eff.source == "base"

        # 基础冲突不被掩盖
        c = EffectiveWorld(runtime).effective("custodian", "lamp2")
        assert c.value is None and c.base_undecided and c.base_status is Status.BOTH

        # 存在性映射
        assert world.existence_of("lamp")[0] is Status.TRUE
        assert world.existence_of("dead")[0] is Status.FALSE
        assert world.existence_of("ghost")[0] is Status.UNKNOWN
        assert world.existence_of("lamp2")[0] is Status.TRUE


def harbor_world_files():
    return {
        "licheng": entity_card("licheng", extra="owns:\n- tongdeng"),
        "wangwu": entity_card("wangwu"),
        "zhangsan": entity_card("zhangsan"),
        "tongdeng": entity_card("tongdeng", "item"),
        "matou": entity_card("matou", "location"),
        "cangku": entity_card("cangku", "location"),
        "ev-custody": event_card("ev-custody", "custody", when_sort=1.0,
                                 by=("licheng",), to=("licheng",), object=("tongdeng",)),
        "ev-m1": event_card("ev-m1", "move", when_sort=1.0, object=("licheng",), to=("matou",)),
        "ev-m2": event_card("ev-m2", "move", when_sort=1.0, object=("wangwu",), to=("matou",)),
        "ev-m3": event_card("ev-m3", "move", when_sort=1.0, object=("zhangsan",), to=("matou",)),
        "ev-m4": event_card("ev-m4", "move", when_sort=1.0, object=("tongdeng",), to=("matou",)),
    }


def make_harbor(tmp: Path):
    root = make_world(tmp, harbor_world_files())
    runtime = create_runtime(load_world_state(root))
    runtime.advance_clock(5.0)
    return runtime


def custody_proposal(event_id="ev-p1", actor="licheng", receiver="wangwu",
                     obj="tongdeng", at=5.0, location="matou", parents=()):
    from simulation.execution import EventProposal
    return EventProposal(event_id=event_id, event_type="custody_transfer", actor=actor,
                         participants=(("receiver", receiver),), objects=(obj,), at=at,
                         location=location, origin="test", parents=parents, rule_version=1)


def check_rule_registry_and_declarations():
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.errors import RuleError
    from simulation.execution.relocation import RelocationRule
    from simulation.execution.rules import EventRule, RuleRegistry

    registry = RuleRegistry()
    custody = CustodyTransferRule()
    registry.register(custody)
    registry.register(RelocationRule(edges=(("matou", "cangku"),)))
    assert registry.get("custody_transfer").write_axes == ("custodian",)
    assert registry.get("custody_transfer").read_axes == ("custodian", "location")
    assert registry.versions() == {"custody_transfer": 1, "relocation": 1}
    for action in (lambda: registry.register(CustodyTransferRule()),
                   lambda: registry.get("not-registered"),
                   lambda: registry.get("custody_transfer", 99)):
        try:
            action()
        except RuleError:
            pass
        else:
            raise AssertionError("注册表没拒绝重复/未注册/版本不符")

    class BadRule(EventRule):
        rule_id = "bad"
        event_type = "bad_type"
        write_axes = ()
        input_spec = ""

    try:
        registry.register(BadRule())
    except RuleError:
        pass
    else:
        raise AssertionError("声明不全的规则没被拒")


def check_custody_rule_preconditions():
    from simulation.execution import EffectiveWorld
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.validation import ValidationResult

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        world = EffectiveWorld(runtime)
        rule = CustodyTransferRule()
        by_name = {c.name: c for c in rule.preconditions(custody_proposal(), world)}
        assert by_name and all(c.status is Status.TRUE for c in by_name.values()), {
            n: c.status.value for n, c in by_name.items()}

        cases = [
            (custody_proposal(actor="wangwu"), "deliverer_is_custodian", Status.FALSE),
            (custody_proposal(receiver="licheng"), "distinct_parties", Status.FALSE),
            (custody_proposal(location="cangku"), "deliverer_at_location", Status.FALSE),
        ]
        for prop, name, expected in cases:
            conditions = {c.name: c for c in rule.preconditions(prop, world)}
            assert conditions[name].status is expected, (name, conditions[name].status)
        verdict, _ = ValidationResult.summarize(rule.preconditions(custody_proposal(actor="wangwu"), world))
        assert verdict == "rejected"


def check_relocation_rule_preconditions():
    from simulation.execution import EffectiveWorld, EventProposal
    from simulation.execution.relocation import RelocationRule

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        world = EffectiveWorld(runtime)

        def prop(eid, to, from_=None, mover="licheng"):
            params = {"to": to}
            if from_ is not None:
                params["from"] = from_
            return EventProposal(event_id=eid, event_type="relocation", actor=mover,
                                 objects=(mover,), at=5.0, params=params, origin="test")

        non_strict = RelocationRule(edges=(("matou", "cangku"),))
        ok = non_strict.preconditions(prop("ev-r1", "cangku", "matou"), world)
        assert all(c.status is Status.TRUE for c in ok), [(c.name, c.status.value) for c in ok]

        # 无法证明可达（未声明不等于禁止）→ 该条件 Unknown
        unk = {c.name: c for c in non_strict.preconditions(prop("ev-r2", "matou", "matou"), world)}
        assert unk["mechanism_and_reachability"].status is Status.UNKNOWN

        # 明确禁止规则拒绝 → False
        strict = RelocationRule(edges=(("matou", "cangku"),), strict_edges=True)
        st = {c.name: c for c in strict.preconditions(prop("ev-r3", "matou", "matou"), world)}
        assert st["mechanism_and_reachability"].status is Status.FALSE

        # 起点不一致 → False
        fm = {c.name: c for c in non_strict.preconditions(prop("ev-r4", "cangku", "cangku"), world)}
        assert fm["from_matches_current"].status is Status.FALSE

        # 目标不是 location → False
        dest = {c.name: c for c in non_strict.preconditions(prop("ev-r5", "tongdeng", "matou"), world)}
        assert dest["destination_exists"].status is Status.FALSE

    assert non_strict.write_axes == ("location",)


def _engine(rt):
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.executor import ExecutionEngine
    from simulation.execution.relocation import RelocationRule
    return ExecutionEngine(rt, rules=[
        CustodyTransferRule(),
        RelocationRule(edges=(("matou", "cangku"),)),
    ])


def check_executor_flow_and_read_only_validate():
    from simulation.execution import EffectiveWorld

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        engine = _engine(runtime)
        prop = custody_proposal()

        v1 = engine.validate(prop, runtime)
        v2 = engine.validate(prop, runtime)
        assert v1.verdict == "valid" and v2.verdict == "valid"
        assert runtime.overrides() == () and runtime.changes() == ()
        assert runtime.clock().now == 5.0 and engine.ledger == ()

        result = engine.execute(prop, runtime, expected=v1)
        assert result.status == "Committed", result.reasons
        eff = EffectiveWorld(runtime)
        assert eff.effective("custodian", "tongdeng").value == "wangwu"
        assert eff.effective("custodian", "tongdeng").source == "event"
        # 所有权与位置不动
        assert eff.effective("holder", "tongdeng").value == "licheng"
        assert eff.effective("location", "tongdeng").value == "matou"
        assert len(engine.ledger) == 1
        rec = engine.ledger[0]
        assert rec.rule_version == 1 and rec.runtime_id == str(runtime.runtime_id)
        assert rec.conditions and rec.deltas and rec.before and rec.after


def check_executor_stale_duplicates_and_bounds():
    from simulation.execution import EffectiveWorld, EventProposal

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        engine = _engine(runtime)
        stale = engine.validate(custody_proposal(event_id="ev-a", receiver="wangwu"), runtime)
        assert stale.verdict == "valid"
        # 先交给张三，再提交旧的「交给王五」验证结果 → 不得按旧验证提交
        b = engine.execute(custody_proposal(event_id="ev-b", receiver="zhangsan"), runtime)
        assert b.status == "Committed"
        a = engine.execute(custody_proposal(event_id="ev-a", receiver="wangwu"), runtime, expected=stale)
        assert a.status != "Committed"
        assert EffectiveWorld(runtime).effective("custodian", "tongdeng").value == "zhangsan"

        # 重复执行同一事件 ID + 相同内容 → Duplicate，不重复生效
        prop_b = custody_proposal(event_id="ev-b", receiver="zhangsan")
        before_len = len(engine.ledger)
        dup = engine.execute(prop_b, runtime)
        assert dup.status == "Duplicate" and dup.duplicate_of == "ev-b"
        assert len(engine.ledger) == before_len

        # 同一事件 ID 不同内容 → 明确拒绝
        diff = engine.execute(custody_proposal(event_id="ev-b", receiver="wangwu"), runtime)
        assert diff.status == "Rejected"
        assert EffectiveWorld(runtime).effective("custodian", "tongdeng").value == "zhangsan"

        # 未注册事件类型 → 拒绝执行
        unreg = EventProposal(event_id="ev-u", event_type="not_registered", actor="licheng",
                              at=5.0, origin="test")
        r = engine.execute(unreg, runtime)
        assert r.status == "Rejected"
        assert len(engine.ledger) == before_len

    # 规则试图修改未声明属性 → 拒绝且无部分提交（custodian 也不能动）
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.executor import ExecutionEngine
    from simulation.execution.rules import EffectSpec

    class GreedyRule(CustodyTransferRule):
        rule_id = "greedy-custody"
        event_type = "custody_transfer"

        def effects(self, proposal, world):
            base = super().effects(proposal, world)
            return base + (EffectSpec("holder", proposal.objects[0], "intruder-holder"),)

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        engine = ExecutionEngine(runtime, rules=[GreedyRule()])
        result = engine.execute(custody_proposal(), runtime)
        assert result.status == "Rejected", result.status
        eff = EffectiveWorld(runtime)
        assert eff.effective("custodian", "tongdeng").value == "licheng"
        assert eff.effective("holder", "tongdeng").value == "licheng"
        assert engine.ledger == ()


def check_execution_snapshot_save_restore_and_replay():
    from simulation.execution import EffectiveWorld
    from simulation.execution.executor import ExecutionEngine
    from simulation.execution.snapshot import (ExecutionSnapshot, load_execution_snapshot,
                                               save_execution_snapshot)
    from simulation.runtime import save_snapshot

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        engine = _engine(runtime)
        a = engine.execute(custody_proposal(event_id="ev-a", receiver="wangwu"), runtime)
        b = engine.execute(custody_proposal(event_id="ev-b", actor="wangwu", receiver="zhangsan"), runtime)
        assert a.status == "Committed" and b.status == "Committed"

        snap = ExecutionSnapshot.capture(runtime, engine.ledger, created_at="2026-01-01T00:00:00Z")
        path = Path(tmp) / "store" / "exec.json"
        save_execution_snapshot(snap, path)
        loaded = load_execution_snapshot(path)
        restored = loaded.restore()
        restored_engine = _engine(restored)
        eff = EffectiveWorld(restored)
        assert eff.effective("custodian", "tongdeng").value == "zhangsan"
        assert restored.clock().now == runtime.clock().now == 5.0
        assert restored.state_version == runtime.state_version
        assert len(restored_engine.ledger) == 2
        assert [r.event_id.value for r in restored_engine.ledger] == ["ev-a", "ev-b"]

        # E26：恢复后重复执行旧事件 → 不重复生效
        ledger_before = len(restored_engine.ledger)
        dup = restored_engine.execute(custody_proposal(event_id="ev-a", receiver="wangwu"), restored)
        assert dup.status == "Duplicate" and len(restored_engine.ledger) == ledger_before

        # E27：重放与实际执行结果一致
        replayed = restored_engine.replay(loaded.pr02_snapshot(), loaded.records())
        assert EffectiveWorld(replayed).effective("custodian", "tongdeng").value == "zhangsan"
        assert EffectiveWorld(replayed).effective("holder", "tongdeng").value == "licheng"

        # E30 预备：从同一快照恢复两个实例 → 原快照不变、两个未来彼此独立
        r1 = loaded.restore()
        r2 = loaded.restore()
        e1, e2 = _engine(r1), _engine(r2)
        e1.execute(custody_proposal(event_id="ev-c", actor="zhangsan", receiver="wangwu"), r1)
        assert EffectiveWorld(r1).effective("custodian", "tongdeng").value == "wangwu"
        assert EffectiveWorld(r2).effective("custodian", "tongdeng").value == "zhangsan"
        assert len(loaded.records()) == 2


def check_execution_snapshot_rejects_v1_and_bad_history():
    from simulation.execution.snapshot import (ExecutionSnapshot, load_execution_snapshot,
                                               save_execution_snapshot)
    from simulation.runtime import save_snapshot

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        engine = _engine(runtime)
        engine.execute(custody_proposal(), runtime)
        snap = ExecutionSnapshot.capture(runtime, engine.ledger, created_at="2026-01-01T00:00:00Z")
        path = Path(tmp) / "good.json"
        save_execution_snapshot(snap, path)

        # PR 02 的 v1 裸快照直接交给执行快照加载器 → 拒绝
        bare = runtime.snapshot(snapshot_id="bare", created_at="2026-01-01T00:00:00Z")
        bare_path = Path(tmp) / "bare.json"
        save_snapshot(bare, bare_path)
        try:
            load_execution_snapshot(bare_path)
        except SnapshotError:
            pass
        else:
            raise AssertionError("PR 02 v1 裸快照没被拒绝")

        # E28：记录与状态差分不一致（篡改账本差分但重算外层完整性）→ 拒绝恢复/加载
        doc = snap.to_document()
        doc["ledger"][0]["deltas"][0]["value"] = "zhangsan"
        from simulation.runtime.identity import content_fingerprint
        from simulation.runtime.serde import canonical_json
        body = {k: v for k, v in doc.items() if k != "integrity"}
        doc["integrity"] = content_fingerprint(canonical_json(body))
        bad_path = Path(tmp) / "bad.json"
        bad_path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        try:
            load_execution_snapshot(bad_path)
        except SnapshotError as e:
            assert str(e)
        else:
            raise AssertionError("账本与差分不一致的快照没被拒绝")


# ---- 7. E01–E30 正式验收场景 ---------------------------------------------

def _runtime(tmp: Path, files: dict, now=5.0):
    world = make_world(tmp, files)
    rt = create_runtime(load_world_state(world))
    if now is not None:
        rt.advance_clock(now)
    return rt, world


def _reloc_prop(eid, mover="licheng", to="cangku", from_="matou", at=5.0):
    from simulation.execution import EventProposal
    params = {"to": to}
    if from_ is not None:
        params["from"] = from_
    return EventProposal(event_id=eid, event_type="relocation", actor=mover,
                         objects=(mover,), at=at, params=params, origin="test")


def check_e01():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine(rt).execute(custody_proposal(), rt)
        assert res.status == "Committed"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"


def check_e02():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine(rt).execute(custody_proposal(actor="wangwu", receiver="zhangsan"), rt)
        assert res.status == "Rejected"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "licheng"


def check_e03():
    files = harbor_world_files()
    del files["ev-custody"]  # 没有保管流水：保管关系未知
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine(rt).execute(custody_proposal(), rt)
        assert res.status == "Unresolved", (res.status, res.reasons)
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value is None
        # Unknown 不自动转 False 或 True
        assert res.validation is not None and res.validation.overall is Status.UNKNOWN


def check_e04():
    files = harbor_world_files()
    # 再加一条同刻不同保管人的 custody：保管关系冲突
    files["ev-c2"] = event_card("ev-c2", "custody", when_sort=1.0,
                                by=("licheng",), to=("wangwu",), object=("tongdeng",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine(rt).execute(custody_proposal(), rt)
        assert res.status == "Conflict", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["deliverer_is_custodian"] is Status.BOTH


def check_e05():
    files = harbor_world_files()
    files["ev-destroy"] = event_card("ev-destroy", "destroy", when_sort=2.0, object=("tongdeng",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine(rt).execute(custody_proposal(), rt)
        assert res.status == "Rejected", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["item_exists"] is Status.FALSE


def check_e06():
    files = harbor_world_files()
    # 只被引用、没有卡的实体 ghost
    files["ev-ghost"] = event_card("ev-ghost", "modify", when_sort=1.0,
                                   by=("ghost",), object=("tongdeng",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine(rt).execute(custody_proposal(receiver="ghost"), rt)
        assert res.status == "Unresolved", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["receiver_exists"] is Status.UNKNOWN


def check_e07():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine(rt).execute(_reloc_prop("ev-r1"), rt)
        assert res.status == "Committed", res.reasons
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("location", "licheng").value == "cangku"


def check_e08():
    from simulation.execution import EffectiveWorld, EventProposal, ExecutionEngine
    from simulation.execution.relocation import RelocationRule
    files = harbor_world_files()
    files["far"] = entity_card("far", "location")

    def prop_to_far(eid):
        return EventProposal(event_id=eid, event_type="relocation", actor="licheng",
                             objects=("licheng",), at=5.0,
                             params={"to": "far", "from": "matou"}, origin="test")

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        loose = ExecutionEngine(rt, rules=[RelocationRule(edges=(("matou", "cangku"),))])
        r1 = loose.execute(prop_to_far("ev-f1"), rt)
        assert r1.status == "Unresolved", (r1.status, r1.reasons)

        strict = ExecutionEngine(rt, rules=[RelocationRule(edges=(("matou", "cangku"),),
                                                          strict_edges=True)])
        r2 = strict.execute(prop_to_far("ev-f2"), rt)
        assert r2.status == "Rejected", (r2.status, r2.reasons)
        assert EffectiveWorld(rt).effective("location", "licheng").value == "matou"


def check_e09():
    from simulation.execution import EventProposal
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        before = rt.overrides()
        prop = EventProposal(event_id="ev-x9", event_type="fly_to_moon", actor="licheng",
                             at=5.0, origin="test")
        res = _engine(rt).execute(prop, rt)
        assert res.status == "Rejected"
        assert rt.overrides() == before


def check_e10():
    from simulation.execution import EffectiveWorld, ExecutionEngine
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.rules import EffectSpec

    class Overwrite(CustodyTransferRule):
        event_type = "custody_transfer"

        def effects(self, proposal, world):
            return super().effects(proposal, world) + (
                EffectSpec("location", proposal.objects[0], "cangku"),)

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = ExecutionEngine(rt, rules=[Overwrite()]).execute(custody_proposal(), rt)
        assert res.status == "Rejected"
        eff = EffectiveWorld(rt)
        assert eff.effective("custodian", "tongdeng").value == "licheng"
        assert eff.effective("location", "tongdeng").value == "matou"


def check_e11():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        a = engine.execute(custody_proposal(event_id="e1", receiver="wangwu"), rt)
        b = engine.execute(custody_proposal(event_id="e2", actor="wangwu", receiver="zhangsan"), rt)
        assert a.status == b.status == "Committed"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "zhangsan"


def check_e12():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        assert engine.execute(custody_proposal(event_id="e1", receiver="wangwu"), rt).status == "Committed"
        again = engine.execute(custody_proposal(event_id="e2", actor="licheng", receiver="zhangsan"), rt)
        assert again.status == "Rejected"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"


def check_e13():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        snap_before = rt.snapshot(snapshot_id="s0", created_at="2026-01-01T00:00:00Z").content_fingerprint
        for _ in range(3):
            v = engine.validate(custody_proposal(), rt)
            assert v.verdict == "valid"
        assert engine.ledger == ()
        assert rt.overrides() == () and rt.changes() == () and rt.state_version == 0
        assert rt.clock().now == 5.0
        assert rt.snapshot(snapshot_id="s1", created_at="2026-01-01T00:00:00Z").content_fingerprint == snap_before


def check_e14():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        stale = engine.validate(custody_proposal(event_id="e-old", receiver="wangwu"), rt)
        engine.execute(custody_proposal(event_id="e-new", receiver="zhangsan"), rt)
        res = engine.execute(custody_proposal(event_id="e-old", receiver="wangwu"), rt, expected=stale)
        assert res.status != "Committed"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "zhangsan"


def check_e15():
    from simulation.execution import EffectiveWorld, ExecutionEngine
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.rules import EffectSpec

    class MultiFail(CustodyTransferRule):
        write_axes = ("custodian", "location", "holder")

        def effects(self, proposal, world):
            return (
                EffectSpec("custodian", proposal.objects[0], "wangwu"),
                EffectSpec("location", proposal.objects[0], "cangku"),
                # 第三条值非法：空字符串 → commit_all 全量校验失败，前两条也不许落地
                EffectSpec("holder", proposal.objects[0], ""),
            )

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        before_holder = EffectiveWorld(rt).effective("holder", "tongdeng").value
        res = ExecutionEngine(rt, rules=[MultiFail()]).execute(custody_proposal(), rt)
        assert res.status in ("Rejected", "Error"), res.status
        eff = EffectiveWorld(rt)
        assert eff.effective("custodian", "tongdeng").value == "licheng"
        assert eff.effective("location", "tongdeng").value == "matou"
        assert eff.effective("holder", "tongdeng").value == before_holder
        assert rt.state_version == 0 and rt.changes() == ()

        # 直接考 commit_execution 事务原子性：第一条合法、第二条 axis 非法（validate 时才拦）
        import dataclasses as _dc
        rt2, _ = _runtime(Path(tmp) / "tx", harbor_world_files())
        e2 = _engine(rt2)
        base_rec = e2.execute(custody_proposal(event_id="tx-base", receiver="wangwu"), rt2).record
        good = StateDelta("tongdeng", "custodian", "licheng", "executor", "批次1", 5.0, "tx-batch")
        bad_axis = StateDelta("tongdeng", "location", "", "executor", "批次2坏值", 5.0, "tx-batch")
        rec_tx = _dc.replace(base_rec, sequence=1, event_id=EventId("tx-batch"),
                             deltas=(good, bad_axis))
        snap_before = (rt2.overrides(), rt2.changes(), rt2.state_version, rt2.execution_records())
        try:
            rt2.commit_execution((good, bad_axis), rec_tx, token=EXECUTOR_WRITE_TOKEN)
        except DeltaError:
            pass
        else:
            raise AssertionError("含非法差分的 commit_execution 竟然成功")
        assert (rt2.overrides(), rt2.changes(), rt2.state_version, rt2.execution_records()) == snap_before


def check_e16():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        prop = custody_proposal()
        assert engine.execute(prop, rt).status == "Committed"
        before_ver = rt.state_version
        again = engine.execute(prop, rt)
        assert again.status == "Duplicate" and rt.state_version == before_ver
        assert len(engine.ledger) == 1


def check_e17():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="same", receiver="wangwu"), rt)
        res = engine.execute(custody_proposal(event_id="same", receiver="zhangsan"), rt)
        assert res.status == "Rejected"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"
        assert len(engine.ledger) == 1


def check_e18():
    from simulation.execution import EffectiveWorld
    from simulation.runtime import InitialState, create_runtime

    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), harbor_world_files())
        base = InitialState.from_state(load_world_state(world))
        a, b = create_runtime(base), create_runtime(base)
        a.advance_clock(5.0)
        b.advance_clock(5.0)
        ea, eb = _engine(a), _engine(b)
        assert ea.execute(custody_proposal(event_id="a", receiver="wangwu"), a).status == "Committed"
        assert eb.execute(_reloc_prop("b"), b).status == "Committed"
        assert EffectiveWorld(a).effective("location", "licheng").value == "matou"
        assert EffectiveWorld(b).effective("custodian", "tongdeng").value == "licheng"


def check_e19():
    with tempfile.TemporaryDirectory() as tmp:
        rt, world = _runtime(Path(tmp), harbor_world_files())
        before_files = {p.relative_to(world).as_posix(): p.read_bytes()
                        for p in sorted(world.rglob("*.md"))}
        before_state = load_world_state(world).to_dict()
        assert _engine(rt).execute(custody_proposal(), rt).status == "Committed"
        after_files = {p.relative_to(world).as_posix(): p.read_bytes()
                       for p in sorted(world.rglob("*.md"))}
        assert before_files == after_files
        assert load_world_state(world).to_dict() == before_state


def check_e20():
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        before = EffectiveWorld(rt)
        holder_before = before.effective("holder", "tongdeng").value
        loc_before = before.effective("location", "tongdeng").value
        assert holder_before == "licheng" and loc_before == "matou"
        _engine(rt).execute(custody_proposal(), rt)
        after = EffectiveWorld(rt)
        assert after.effective("holder", "tongdeng").value == holder_before
        assert after.effective("location", "tongdeng").value == loc_before
        assert after.effective("custodian", "tongdeng").value == "wangwu"


def check_e21():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files(), now=10.0)
        res = _engine(rt).execute(custody_proposal(at=4.0), rt)
        assert res.status == "Rejected"
        assert rt.clock().now == 10.0 and rt.overrides() == ()


def check_e22():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files(), now=5.0)
        res = _engine(rt).execute(custody_proposal(at=9.0), rt)
        assert res.status == "Rejected" and rt.overrides() == () and rt.clock().now == 5.0


def check_e23():
    files = harbor_world_files()
    files["tongdeng2"] = entity_card("tongdeng2", "item")
    files["ev-c2"] = event_card("ev-c2", "custody", when_sort=1.0,
                                by=("licheng",), to=("licheng",), object=("tongdeng2",))
    files["ev-m5"] = event_card("ev-m5", "move", when_sort=1.0, object=("tongdeng2",), to=("matou",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        engine = _engine(rt)
        a = engine.execute(custody_proposal(event_id="same-t1", receiver="wangwu", obj="tongdeng"), rt)
        b = engine.execute(custody_proposal(event_id="same-t2", receiver="zhangsan", obj="tongdeng2"), rt)
        assert a.status == b.status == "Committed"
        assert a.record.world_time == b.record.world_time == 5.0
        assert (a.record.sequence, b.record.sequence) == (0, 1)
        # 账本记录执行顺序，不凭世界时间推断因果先后
        assert a.record.world_time == b.record.world_time


def check_e24():
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        a = engine.execute(custody_proposal(event_id="race-a", receiver="wangwu"), rt)
        b = engine.execute(custody_proposal(event_id="race-b", receiver="zhangsan"), rt)
        assert a.status == "Committed" and b.status == "Rejected"
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"
        # 换个顺序结果不同，但账本会记录执行顺序
        rt2, _ = _runtime(Path(tmp) / "w2", harbor_world_files())
        engine2 = _engine(rt2)
        engine2.execute(custody_proposal(event_id="race-b", receiver="zhangsan"), rt2)
        r = engine2.execute(custody_proposal(event_id="race-a", receiver="wangwu"), rt2)
        assert r.status == "Rejected"
        assert EffectiveWorld(rt2).effective("custodian", "tongdeng").value == "zhangsan"


def check_e25():
    from simulation.execution import EffectiveWorld
    from simulation.execution.snapshot import (ExecutionSnapshot, load_execution_snapshot,
                                               save_execution_snapshot)
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="s1", receiver="wangwu"), rt)
        engine.execute(custody_proposal(event_id="s2", actor="wangwu", receiver="zhangsan"), rt)
        path = Path(tmp) / "exec.json"
        save_execution_snapshot(ExecutionSnapshot.capture(rt, engine.ledger), path)
        restored = load_execution_snapshot(path).restore()
        e2 = _engine(restored)
        assert EffectiveWorld(restored).effective("custodian", "tongdeng").value == "zhangsan"
        assert [r.event_id.value for r in e2.ledger] == ["s1", "s2"]
        assert restored.clock().now == rt.clock().now


def check_e26():
    from simulation.execution.snapshot import (ExecutionSnapshot, load_execution_snapshot,
                                               save_execution_snapshot)
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="old1", receiver="wangwu"), rt)
        path = Path(tmp) / "exec.json"
        save_execution_snapshot(ExecutionSnapshot.capture(rt, engine.ledger), path)
        restored = load_execution_snapshot(path).restore()
        e2 = _engine(restored)
        res = e2.execute(custody_proposal(event_id="old1", receiver="wangwu"), restored)
        assert res.status == "Duplicate" and len(e2.ledger) == 1


def check_e27():
    from simulation.execution import EffectiveWorld
    from simulation.execution.snapshot import ExecutionSnapshot
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="r1", receiver="wangwu"), rt)
        engine.execute(_reloc_prop("r2", mover="wangwu"), rt)  # wangwu 位置非必要前提；改自身位置
        snap = ExecutionSnapshot.capture(rt, engine.ledger)
        replayed = engine.replay(rt.state(), snap.records())
        eff_a, eff_b = EffectiveWorld(rt), EffectiveWorld(replayed)
        for axis in ("custodian", "holder", "location"):
            for subject in ("tongdeng", "licheng", "wangwu"):
                assert eff_a.effective(axis, subject).value == eff_b.effective(axis, subject).value
        assert sorted((d.axis, d.subject, d.value) for d in rt.overrides()) == \
            sorted((d.axis, d.subject, d.value) for d in replayed.overrides())


def check_e28():
    from simulation.execution import ExecutionEngine
    from simulation.execution.snapshot import ExecutionSnapshot
    from simulation.runtime.identity import content_fingerprint
    from simulation.runtime.serde import canonical_json

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(), rt)
        snap = ExecutionSnapshot.capture(rt, engine.ledger)
        doc = snap.to_document()
        doc["ledger"][0]["deltas"][0]["value"] = "zhangsan"
        body = {k: v for k, v in doc.items() if k != "integrity"}
        doc["integrity"] = content_fingerprint(canonical_json(body))
        bad = ExecutionSnapshot.from_document(doc)
        try:
            bad.restore()
        except SnapshotError:
            pass
        else:
            raise AssertionError("历史与差分不一致的快照没被拒绝恢复")

        # 直接篡改运行实例覆盖层 → verify_ledger 拒绝
        from simulation.runtime.deltas import StateDelta
        from simulation.runtime import DeltaError
        try:
            rt.commit_all((StateDelta("tongdeng", "custodian", "zhangsan", "executor", "篡改", None, "hack"),))
        except DeltaError:
            pass
        else:
            raise AssertionError("外部直接声明 executor 来源竟然写入成功")


def check_e29():
    files = harbor_world_files()
    files["u1"] = entity_card("u1", "item")
    files["u2"] = entity_card("u2", "item")
    # u1 保管未知（无 custody）；u2 保管冲突
    files["ev-u2a"] = event_card("ev-u2a", "custody", when_sort=1.0, by=("licheng",), to=("licheng",), object=("u2",))
    files["ev-u2b"] = event_card("ev-u2b", "custody", when_sort=1.0, by=("licheng",), to=("wangwu",), object=("u2",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        before = rt.state().to_dict()
        res = _engine(rt).execute(custody_proposal(obj="tongdeng"), rt)
        assert res.status == "Committed"
        # 无关的未知与冲突原样保留：基础状态一个字没变
        assert rt.state().to_dict() == before
        base = rt.state()
        u1_attr = base.attributes.get(("custodian", "u1"))
        assert u1_attr is None or u1_attr.value is None  # u1 的保管仍然未知
        assert base.attributes[("custodian", "u2")].resolution == "conflict"


def check_e30():
    from simulation.execution import EffectiveWorld
    from simulation.execution.snapshot import ExecutionSnapshot
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="base1", receiver="wangwu"), rt)
        snap = ExecutionSnapshot.capture(rt, engine.ledger, created_at="2026-01-01T00:00:00Z")
        fp_before = snap.to_document()["integrity"]
        r1, r2 = snap.restore(), snap.restore()
        e1, e2 = _engine(r1), _engine(r2)
        e1.execute(custody_proposal(event_id="b-a", actor="wangwu", receiver="licheng"), r1)
        e2.execute(_reloc_prop("b-b"), r2)  # 另一个未来：不交接，改位置
        assert EffectiveWorld(r1).effective("custodian", "tongdeng").value == "licheng"
        assert EffectiveWorld(r2).effective("custodian", "tongdeng").value == "wangwu"
        assert EffectiveWorld(r1).effective("location", "licheng").value == "matou"
        assert snap.to_document()["integrity"] == fp_before
        assert len(snap.records()) == 1


def check_execution_locks():
    import ast as _ast
    for_module = sorted((ROOT / "simulation" / "execution").glob("*.py"))
    forbidden_imports = {"simulation.runtime.testsupport", "simulation.state", "judges",
                         "canonlint", "classlint", "spine", "unified", "econ", "serve", "pickle"}
    forbidden_roots = {"judges", "canonlint", "classlint", "spine", "unified", "econ", "serve", "pickle"}
    write_attrs = {"write_text", "write_bytes", "writelines", "mkdir", "unlink", "rmdir", "remove"}
    problems = []
    for path in for_module:
        text = path.read_text(encoding="utf-8")
        tree = _ast.parse(text)
        for node in _ast.walk(tree):
            if isinstance(node, _ast.Import):
                for alias in node.names:
                    if alias.name in forbidden_imports or alias.name.split(".")[0] in forbidden_roots:
                        problems.append(f"{path.name}: import {alias.name}")
            elif isinstance(node, _ast.ImportFrom) and node.module:
                if node.module in forbidden_imports or node.module.split(".")[0] in forbidden_roots:
                    problems.append(f"{path.name}: from {node.module} import ...")
                if node.module == "testsupport":
                    problems.append(f"{path.name}: 依赖 testsupport")
            if isinstance(node, _ast.Attribute) and node.attr in write_attrs:
                problems.append(f"{path.name}: 出现写调用 .{node.attr}")
            if isinstance(node, _ast.Call) and isinstance(node.func, _ast.Name) and node.func.id == "open":
                problems.append(f"{path.name}: 出现 open()")
        for needle in ("lin-wan", "tide-lamp", "grey-harbor", "examples/"):
            if needle in text:
                problems.append(f"{path.name}: 出现灰港字样 {needle}")

    # 既有模块（PR 01 / PR 02）不得反向依赖 execution
    for folder in ((ROOT / "simulation"), (ROOT / "simulation" / "runtime")):
        for path in sorted(folder.glob("*.py")):
            tree = _ast.parse(path.read_text(encoding="utf-8"))
            for node in _ast.walk(tree):
                if isinstance(node, _ast.ImportFrom) and node.module and "execution" in node.module.split("."):
                    if "execution" in node.module:
                        problems.append(f"{path.name} 不得 import execution")
                if isinstance(node, _ast.Import) and any("execution" in a.name for a in node.names):
                    problems.append(f"{path.name} 不得 import execution")
    assert not problems, "；".join(problems)



# ---- 8. E31–E51 第一轮审计修复验收 -----------------------------------------

def check_e31():
    from simulation.runtime import DeltaError
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        forged = StateDelta("tongdeng", "custodian", "zhangsan", "executor", "伪造来源", 5.0, "fake")
        for call in (lambda: rt.commit(forged), lambda: rt.commit_all((forged,))):
            try:
                call()
            except DeltaError:
                pass
            else:
                raise AssertionError("普通调用方声明 executor 来源竟然能写入正式状态")
        # 伪造 token 也不行
        from simulation.execution.records import ExecutionRecord
        try:
            rt.commit_execution((forged,), object(), token=object())
        except PermissionError:
            pass
        else:
            raise AssertionError("伪造写入凭据竟然被接受")
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "licheng"


def check_e32():
    from simulation.runtime import DeltaError
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        assert _engine(rt).execute(custody_proposal(), rt).status == "Committed"
        # test-support 覆盖或撤回已生效正式结果 → 拒绝
        for value in ("zhangsan", None):
            try:
                rt.commit(test_delta("tongdeng", "custodian", value, reason="测试隐藏"))
            except DeltaError:
                pass
            else:
                raise AssertionError("test-support 覆盖竟然能隐藏正式事件结果")
        eff = EffectiveWorld(rt).effective("custodian", "tongdeng")
        assert eff.value == "wangwu" and eff.source == "event"


def check_e33():
    from simulation.execution.records import ExecutionRecord
    import dataclasses as _dc
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        bad_ref = StateDelta("tongdeng", "custodian", "wangwu", "executor", "无事件", 5.0, None)
        try:
            bad_ref.validate()
        except DeltaError:
            pass
        else:
            raise AssertionError("无 ref 的正式差分没被拒绝")

        engine = _engine(rt)
        base_rec = engine.execute(custody_proposal(event_id="ok-0", receiver="wangwu"), rt).record
        before_state_ver = rt.state_version
        before_overrides = rt.overrides()
        before_changes = rt.changes()
        before_ledger = rt.execution_records()

        good = StateDelta("tongdeng", "custodian", "licheng", "executor", "1", 5.0, "tx-1")
        bad = StateDelta("tongdeng", "location", "", "executor", "2", 5.0, "tx-1")
        rec = _dc.replace(base_rec, sequence=1, event_id=EventId("tx-1"),
                          proposal=_dc.replace(base_rec.proposal, event_id=EventId("tx-1")),
                          deltas=(good, bad))
        try:
            rt.commit_execution((good, bad), rec, token=EXECUTOR_WRITE_TOKEN)
        except (DeltaError, ValueError):
            pass
        else:
            raise AssertionError("含坏差分的批次竟然提交成功")
        assert rt.state_version == before_state_ver
        assert rt.overrides() == before_overrides
        assert rt.changes() == before_changes
        assert rt.execution_records() == before_ledger

        # 错 token 直接拒绝
        try:
            rt.commit_execution((good,), rec, token=object())
        except PermissionError:
            pass
        else:
            raise AssertionError("错误 token 竟能调用 commit_execution")


def check_e34():
    from simulation import Status as _S
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        # 历史甲：李 → 王五，王五 → 张三
        r1 = engine.execute(custody_proposal(event_id="h1", receiver="wangwu"), rt).record
        r2 = engine.execute(custody_proposal(event_id="h2", actor="wangwu", receiver="zhangsan"), rt).record

        # 历史乙：T1 改成 李 → 张三，T2 照抄甲的 王五 → 张三（王五根本没拿到灯）
        import dataclasses as _dc
        rt_c, _ = _runtime(Path(tmp) / "c", harbor_world_files())
        rec_t1_c = _engine(rt_c).execute(custody_proposal(event_id="h1", receiver="zhangsan"), rt_c).record
        # T2 用甲的 h2（声称 before 是 wangwu 保管）：最终都指向 zhangsan 或形成最终覆盖一致的效果
        # 重放乙：T1 灯到 zhangsan，T2 差分把灯交给 zhangsan → 最终覆盖与甲一致（都是 zhangsan）
        # 且 T2 的 before 是 wangwu，与 T1 之后的 zhangsan 不符 → 旧实现只看最终覆盖会漏检
        import copy as _copy
        rec_t2 = _copy.copy(r2)
        rec2_fixed = _dc.replace(rec_t2, sequence=1)
        rec1_b = _dc.replace(rec_t1_c, sequence=0)
        fake_records = [rec1_b, rec2_fixed]
        replayed = engine.replay(rt, records=fake_records)
        # 旧式只看最终覆盖：T1 已交给 zhangsan，T2 差分再写 zhangsan，最终覆盖一致
        assert {(d.axis, d.subject, d.value) for d in replayed.overrides() if d.origin == "executor"} == \
               {(d.axis, d.subject, d.value) for d in rt.overrides() if d.origin == "executor"}
        # 但 before 矛盾：历史一致性验证必须检出
        try:
            engine.verify_history(replayed, records=fake_records)
        except SnapshotError as e:
            assert "执行前状态" in str(e), str(e)
        else:
            raise AssertionError("最终状态相同但中间前置矛盾的历史没被检出")


def check_e35():
    import dataclasses as _dc
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="s1", receiver="wangwu"), rt)
        engine.execute(custody_proposal(event_id="s2", actor="wangwu", receiver="zhangsan"), rt)
        records = engine.ledger
        # 序号不连续
        bad1 = [_dc.replace(records[0], sequence=1), records[1]]
        for label, bad in (
            ("序号不连续", bad1),
            ("规则版本与提案不符", [_dc.replace(records[0], rule_version=9)]),
            ("事件 ID 与提案不符", [_dc.replace(records[0], event_id=EventId("other"))]),
        ):
            try:
                engine.verify_history(rt, records=bad)
            except SnapshotError:
                pass
            else:
                raise AssertionError(f"{label} 没被发现")


def check_e36():
    import dataclasses as _dc
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="s1", receiver="wangwu"), rt)
        rec = engine.ledger[0]
        # 差分事件引用指向别的事件
        bad_d = _dc.replace(rec.deltas[0], ref="other-event")
        bad1 = [_dc.replace(rec, deltas=(bad_d,))]
        # 时间不相容：差分时间与事件时间不同
        bad_d2 = _dc.replace(rec.deltas[0], at=99.0)
        bad2 = [_dc.replace(rec, deltas=(bad_d2,))]
        for label, bad in (("引用错误", bad1), ("时间不相容", bad2)):
            # 在重放后的新实例上核对：变更历史与最终覆盖层都和伪造差分一致，
            # 只有逐条核对 ref / 时间本身才能发现问题
            replayed_bad = engine.replay(rt, records=bad)
            try:
                engine.verify_history(replayed_bad, records=bad)
            except SnapshotError:
                pass
            else:
                raise AssertionError(f"{label} 没被发现")
        # 正式差分与 PR 02 变更历史不对应：额外注入一条无账本的差分
        rt.replay_executor_deltas(
            (StateDelta("tongdeng", "custodian", "wangwu", "executor", "额外", 5.0, rec.event_id.value),),
            token=EXECUTOR_WRITE_TOKEN)
        try:
            engine.verify_history(rt, records=[rec])
        except SnapshotError:
            pass
        else:
            raise AssertionError("与变更历史不对应的差分没被发现")


def check_e37():
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="r1", receiver="wangwu"), rt)
        engine.execute(custody_proposal(event_id="r2", actor="wangwu", receiver="zhangsan"), rt)
        rt.advance_clock(8.0)
        replayed = engine.replay(rt, target_clock=rt.clock().now)
        assert replayed.clock().now == rt.clock().now == 8.0
        # 重放实例同样通过完整历史一致性验证
        engine.verify_history(replayed, records=engine.ledger)
        assert EffectiveWorld(replayed).effective("custodian", "tongdeng").value == "zhangsan"
        # 接口区分差分重放与历史一致性验证
        assert "差分重放" in (engine.replay.__doc__ or "")
        assert "历史一致性验证" in (engine.verify_history.__doc__ or "")


def check_e38():
    from simulation.execution import ExecutionError, ExecutionEngine
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, _ = _runtime(Path(tmp) / "a", harbor_world_files())
        rt_b, _ = _runtime(Path(tmp) / "b", harbor_world_files())
        ea = _engine(rt_a)
        try:
            ea.execute(custody_proposal(), rt_b)
        except ExecutionError as e:
            assert "拒绝" in str(e)
        else:
            raise AssertionError("执行器跨实例执行没有被拒绝")
        assert rt_b.overrides() == () and ea.ledger == ()
        try:
            ea.validate(custody_proposal(), rt_b)
        except ExecutionError as e:
            assert "拒绝" in str(e)
        else:
            raise AssertionError("执行器跨实例 validate 没有被拒绝")
        assert rt_b.overrides() == () and ea.ledger == ()


def check_e39():
    from simulation.execution import ExecutionEngine
    from simulation.execution.snapshot import ExecutionSnapshot
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        e1 = _engine(rt)
        prop = custody_proposal(event_id="keep1", receiver="wangwu")
        assert e1.execute(prop, rt).status == "Committed"
        # 同一实例换一个空白新引擎 → 不能遗忘已提交事件
        e2 = _engine(rt)
        assert len(e2.ledger) == 1
        assert e2.execute(prop, rt).status == "Duplicate"
        # 不同历史可以分别执行同一个事件 ID
        snap = ExecutionSnapshot.capture(rt, e1.ledger)
        b1, b2 = snap.restore(), snap.restore()
        from simulation.execution import EffectiveWorld
        assert _engine(b1).execute(custody_proposal(event_id="branch", actor="wangwu", receiver="licheng"), b1).status == "Committed"
        assert EffectiveWorld(b2).effective("custodian", "tongdeng").value == "wangwu"


def check_e40():
    from simulation.runtime.identity import content_fingerprint
    from simulation.runtime.serde import canonical_json
    from simulation.execution.snapshot import (ExecutionSnapshot, load_execution_snapshot)
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        e1 = _engine(rt)
        e1.execute(custody_proposal(event_id="old-e", receiver="wangwu"), rt)
        snap = ExecutionSnapshot.capture(rt, e1.ledger)
        ledger_before = e1.ledger
        ver_before = rt.state_version

        # 坏快照恢复失败 → 原执行器与原实例账本完全不受影响
        doc = snap.to_document()
        doc["ledger"][0]["deltas"][0]["value"] = "zhangsan"
        body = {k: v for k, v in doc.items() if k != "integrity"}
        doc["integrity"] = content_fingerprint(canonical_json(body))
        bad_path = Path(tmp) / "bad.json"
        bad_path.write_text(json.dumps(doc), encoding="utf-8")
        try:
            load_execution_snapshot(bad_path)
        except SnapshotError:
            pass
        else:
            raise AssertionError("坏快照竟然加载成功")
        assert e1.ledger == ledger_before and rt.state_version == ver_before

        # 祖先事件保留原运行来源；新事件记新实例身份
        restored = snap.restore()
        new_res = _engine(restored).execute(
            custody_proposal(event_id="new-e", actor="wangwu", receiver="zhangsan"), restored)
        assert new_res.status == "Committed", new_res.reasons
        old_rec = restored.execution_lookup("old-e")
        assert old_rec.runtime_id == str(rt.runtime_id)
        assert restored.execution_lookup("new-e").runtime_id == str(restored.runtime_id)
        assert old_rec.runtime_id != str(restored.runtime_id)


def check_e41():
    files = harbor_world_files()
    # 王五在仓库 cangku，不在交接地点码头
    files["ev-m-wang"] = event_card("ev-m-wang", "move", when_sort=2.0, object=("wangwu",), to=("cangku",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine(rt).execute(custody_proposal(location="matou"), rt)
        assert res.status == "Rejected", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["receiver_at_location"] is Status.FALSE


def check_e42():
    # 接收者位置未知
    files = harbor_world_files()
    del files["ev-m2"]
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine(rt).execute(custody_proposal(), rt)
        assert res.status == "Unresolved", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["receiver_at_location"] is Status.UNKNOWN

    # 接收者位置冲突
    files2 = harbor_world_files()
    files2["ev-m2b"] = event_card("ev-m2b", "move", when_sort=1.0, object=("wangwu",), to=("cangku",))
    with tempfile.TemporaryDirectory() as tmp:
        rt2, _ = _runtime(Path(tmp), files2)
        res2 = _engine(rt2).execute(custody_proposal(), rt2)
        assert res2.status == "Conflict", (res2.status, res2.reasons)
        by_name2 = {c.name: c.status for c in res2.validation.conditions}
        assert by_name2["receiver_at_location"] is Status.BOTH


def check_e43():
    # 交接地点完全无记录：location_exists / location_is_place 未确认（Unknown），整体不得提交
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine(rt).execute(custody_proposal(location="no-such-place"), rt)
        assert res.status != "Committed", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["location_exists"] is Status.UNKNOWN
        assert by_name["location_is_place"] is Status.UNKNOWN
    # 交接地点是物品不是 location → 拒绝
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine(rt).execute(custody_proposal(location="tongdeng"), rt)
        assert res.status == "Rejected", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["location_is_place"] is Status.FALSE


def check_e44():
    from simulation.execution import EventProposal
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        p1 = EventProposal(event_id="m1", event_type="custody_transfer", actor=None,
                           participants=(("receiver", "wangwu"),), objects=("tongdeng",),
                           at=5.0, location="matou", origin="test")
        assert _engine(rt).execute(p1, rt).status == "Rejected"
        p2 = EventProposal(event_id="m2", event_type="custody_transfer", actor="licheng",
                           participants=(("receiver", "wangwu"),), objects=(),
                           at=5.0, location="matou", origin="test")
        assert _engine(rt).execute(p2, rt).status == "Rejected"
        assert len(_engine(rt).ledger) == 0


def check_e45():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        # 完全不存在于实体索引中的合法 ID
        res = _engine(rt).execute(custody_proposal(obj="never-existed-item"), rt)
        assert res.status == "Unresolved", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["item_exists"] is Status.UNKNOWN


def check_e46():
    from simulation.execution import EventProposal, ExecutionEngine, EventRule, RuleError
    from simulation.execution.rules import EffectSpec
    from simulation.execution.conditions import ConditionResult
    from simulation import Status as _S

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        p = EventProposal(event_id="rm1", event_type="relocation", actor="absent-mover",
                          objects=("absent-mover",), at=5.0,
                          params={"to": "cangku", "from": "matou"}, origin="test")
        res = _engine(rt).execute(p, rt)
        assert res.status == "Unresolved", (res.status, res.reasons)

    # 规则实现自身抛异常 → Error，世界不变，进程不崩
    class BuggyRule(EventRule):
        rule_id = "buggy"
        version = 1
        event_type = "buggy_action"
        read_axes = ("custodian",)
        write_axes = ("custodian",)
        input_spec = "测试"

        def check_inputs(self, proposal):
            raise RuntimeError("模拟规则实现崩溃")

        def preconditions(self, proposal, world):
            return ()

        def effects(self, proposal, world):
            return (EffectSpec("custodian", "tongdeng", "wangwu"),)

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        prop = EventProposal(event_id="bug1", event_type="buggy_action", actor="licheng",
                             at=5.0, origin="test")
        res = ExecutionEngine(rt, rules=[BuggyRule()]).execute(prop, rt)
        assert res.status == "Error", res.status
        assert rt.overrides() == ()


def check_e47():
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="ev-hand-1", receiver="wangwu"), rt)
        v2 = engine.validate(custody_proposal(event_id="ev-hand-2", actor="wangwu", receiver="zhangsan"), rt)
        cond = {c.name: c for c in v2.conditions}["deliverer_is_custodian"]
        assert cond.status is Status.TRUE
        # 直接来源引用确实来自第一次事件
        assert "event:ev-hand-1" in cond.origin_refs
        # 不再把最初证明李成的历史证据冒充为支持当前值的直接证据
        assert all(e.card_id != "ev-custody" for e in cond.support)
        assert all(isinstance(x, str) for x in cond.origin_refs)


def check_e48():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        engine.execute(custody_proposal(event_id="ev-hand-1", receiver="wangwu",
                                        parents=("ev-custody",)), rt)
        vr = engine.validate(custody_proposal(event_id="ev-hand-2", actor="wangwu",
                                              receiver="zhangsan", parents=("ev-hand-1",)), rt)
        for c in vr.conditions:
            for ref in c.origin_refs:
                assert isinstance(ref, str) and len(ref) > 2 and ":" in ref, c.origin_refs
            if c.name.startswith(("deliverer", "receiver", "item", "location")) and "exists" in c.name:
                assert all(ref.startswith("entity:") for ref in c.origin_refs)
        # 存在条件具体检查 origin_refs 不拆字符
        exists_refs = {c.name: c.origin_refs for c in vr.conditions if c.name.endswith("_exists")}
        assert exists_refs["item_exists"] == ("entity:tongdeng",), exists_refs["item_exists"]
        eff = EffectiveWorld(rt).effective("custodian", "tongdeng")
        assert eff.direct_refs == ("event:ev-hand-1",)
        assert any(e.card_id == "ev-custody" for e in eff.base_evidence)
        assert eff.event_id == "ev-hand-1"


def check_e49():
    from simulation.execution import EventProposal, ExecutionEngine, EventRule
    from simulation.execution.rules import EffectSpec
    from simulation.execution.conditions import ConditionResult

    class NoTimeRule(EventRule):
        rule_id = "no-time"
        version = 1
        event_type = "no_time_action"
        read_axes = ("location",)
        write_axes = ("location",)
        input_spec = "测时间兜底"

        def check_inputs(self, proposal):
            return ()

        def preconditions(self, proposal, world):
            return (ConditionResult("custom_ok", Status.TRUE, detail="规则自己不看时间"),)

        def effects(self, proposal, world):
            return (EffectSpec("location", "licheng", "cangku"),)

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        # 未来时刻：即使规则自己没查时间，引擎也必须阻止
        prop = EventProposal(event_id="future1", event_type="no_time_action",
                             at=99.0, origin="test")
        res = ExecutionEngine(rt, rules=[NoTimeRule()]).execute(prop, rt)
        assert res.status == "Rejected", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["time_current"] is Status.FALSE
        # 过去时刻同样拒绝
        res_past = ExecutionEngine(rt, rules=[NoTimeRule()]).execute(
            EventProposal(event_id="past1", event_type="no_time_action", at=1.0, origin="test"), rt)
        assert res_past.status == "Rejected"


def check_e50():
    from simulation.execution import ExecutionEngine, EventRule
    from simulation.execution.rules import EffectSpec

    class EmptyRule(EventRule):
        rule_id = "empty"
        version = 1
        event_type = "empty_effect"
        read_axes = ("custodian",)
        write_axes = ("custodian",)
        input_spec = "测空效果"

        def check_inputs(self, proposal):
            return ()

        def preconditions(self, proposal, world):
            return ()

        def effects(self, proposal, world):
            return ()

    class NoDiffRule(EmptyRule):
        rule_id = "nodiff"
        event_type = "no_diff_effect"

        def effects(self, proposal, world):
            return (EffectSpec("custodian", "tongdeng", "licheng"),)  # 与现值相同，无差异

    from simulation.execution import EventProposal
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        eng = ExecutionEngine(rt, rules=[EmptyRule(), NoDiffRule()])
        p1 = EventProposal(event_id="e1", event_type="empty_effect", at=5.0, origin="test")
        assert eng.execute(p1, rt).status == "Rejected"
        p2 = EventProposal(event_id="e2", event_type="no_diff_effect", at=5.0, origin="test")
        assert eng.execute(p2, rt).status == "Rejected"
        assert eng.ledger == () and rt.overrides() == ()


def check_e51():
    from simulation.execution import EventProposal, EventId
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine(rt)
        # 自引用父事件
        p1 = custody_proposal(event_id="self-p", parents=("self-p",))
        assert engine.execute(p1, rt).status == "Rejected"
        # 父事件无法解析
        p2 = custody_proposal(event_id="orphan-p", parents=(EventId("never-existed-ev"),))
        assert engine.execute(p2, rt).status == "Rejected"
        # 合法父事件：基础世界的事件卡 ID 与已提交账本事件 ID
        assert engine.execute(custody_proposal(event_id="valid-p", receiver="wangwu",
                                               parents=("ev-custody",)), rt).status == "Committed"
        assert engine.execute(custody_proposal(event_id="valid-p2", actor="wangwu", receiver="zhangsan",
                                               parents=("valid-p",)), rt).status == "Committed"



def _resealed_exec_doc(rt, records, mutate, *, base_rt=None):
    from simulation.runtime.identity import content_fingerprint
    from simulation.runtime.serde import canonical_json
    from simulation.execution.snapshot import ExecutionSnapshot
    doc = ExecutionSnapshot.capture(rt, records).to_document()
    if base_rt is not None:
        doc["pr02_document"] = base_rt.snapshot().document()
    mutate(doc)
    body = {k: v for k, v in doc.items() if k != "integrity"}
    doc["integrity"] = content_fingerprint(canonical_json(body))
    return doc


def _assert_snapshot_rejected(tmp: Path, doc: dict, label: str, leaks: list):
    from simulation.execution.snapshot import load_execution_snapshot
    path = Path(tmp) / f"bad-{label}.json"
    path.write_text(json.dumps(doc), encoding="utf-8")
    try:
        load_execution_snapshot(path)
    except SnapshotError:
        return
    except Exception as e:
        leaks.append(f"{label}: 抛了非 SnapshotError 的 {type(e).__name__}: {e}")
        return
    leaks.append(f"{label}: 坏历史竟被恢复接受")


def check_e52():
    from simulation.runtime import Snapshot
    from simulation.runtime.store import load_snapshot
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp) / "clean", harbor_world_files())
        base_snap = rt.snapshot()
        fake_delta = StateDelta("tongdeng", "custodian", "wangwu", "executor",
                                "外部伪造正式来源", 5.0, "ev-fake-json")
        forged = Snapshot.build(
            snapshot_id="forged-pr02", created_at="2026-01-01T00:00:00Z",
            origin=base_snap.origin, source_fingerprint=base_snap.source_fingerprint,
            base_state_text=base_snap.base_state_text(), clock=base_snap.clock(),
            overrides=(fake_delta,), changes=(fake_delta,))
        # 走公开手写 JSON 文件 + load_snapshot 通道
        raw_path = Path(tmp) / "forged-pr02.json"
        raw_path.write_text(json.dumps(forged.document()), encoding="utf-8")
        rf = create_runtime_from_snapshot(load_snapshot(raw_path))
        assert len(rf.execution_records()) == 0
        eff = EffectiveWorld(rf).effective("custodian", "tongdeng")
        assert eff.source != "event" and eff.event_id != "ev-fake-json", eff
        assert eff.value == "licheng", eff

        # 伪造覆盖不能支撑后续 wangwu -> zhangsan 正式交接
        res = _engine(rf).execute(
            custody_proposal(event_id="evil-hand", actor="wangwu", receiver="zhangsan"), rf)
        assert res.status == "Rejected", (res.status, res.reasons)
        assert EffectiveWorld(rf).effective("custodian", "tongdeng").value == "licheng"

        # 正面控制：真实执行账本支撑的覆盖在快照恢复后仍然被采信
        rt_ok, _ = _runtime(Path(tmp) / "ok", harbor_world_files())
        e_ok = _engine(rt_ok)
        assert e_ok.execute(custody_proposal(event_id="ev-real-1", receiver="wangwu"), rt_ok).status == "Committed"
        from simulation.execution.snapshot import ExecutionSnapshot
        rt_back = ExecutionSnapshot.capture(rt_ok, e_ok.ledger).restore()
        eff_ok = EffectiveWorld(rt_back).effective("custodian", "tongdeng")
        assert eff_ok.value == "wangwu" and eff_ok.source == "event" and eff_ok.event_id == "ev-real-1"

        # 交叉核对「值匹配」半段：ref 真实存在于账本，但覆盖值不是该事件写入的值 → 不采信
        borrowed = StateDelta("tongdeng", "custodian", "zhangsan", "executor",
                              "借用真 ref 写第三值", 5.0, "ev-real-1")
        rt_ok.replay_executor_deltas((borrowed,), token=EXECUTOR_WRITE_TOKEN)
        cur_override = rt_ok.override("custodian", "tongdeng")
        assert cur_override.value == "zhangsan" and cur_override.ref == "ev-real-1"
        eff_bad_val = EffectiveWorld(rt_ok).effective("custodian", "tongdeng")
        assert eff_bad_val.value == "licheng" and eff_bad_val.source == "base" \
            and eff_bad_val.event_id is None, eff_bad_val


def check_e53():
    import dataclasses as _dc
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        e1 = _engine(rt)
        assert e1.execute(custody_proposal(event_id="p2-one", receiver="wangwu"), rt).status == "Committed"
        rec = e1.ledger[0]
        clean_rt, _ = _runtime(Path(tmp) / "clean", harbor_world_files())
        leaks = []

        def swap_before_unrelated(doc):
            # 值碰巧等于当前值（wangwu 的 custodian 为 None）→ 旧 before 值比对拦不住
            doc["ledger"][0]["before"] = [["custodian", "wangwu", None]]

        def dup_before(doc):
            b = doc["ledger"][0]["before"][0]
            doc["ledger"][0]["before"] = [b, b]

        def empty_record(doc):
            row = doc["ledger"][0]
            row["before"], row["after"], row["deltas"] = [], [], []

        from simulation.runtime import Snapshot
        base_snap = clean_rt.snapshot()

        def dup_delta_keys(doc):
            row = doc["ledger"][0]
            row["before"] = [row["before"][0], row["before"][0]]
            row["deltas"] = [row["deltas"][0], row["deltas"][0]]
            row["after"] = [row["after"][0], row["after"][0]]
            # 内嵌 PR 02 的 changes 同步含两条重复差分、覆盖层取最终重放结果并重封完整性
            dups = tuple(StateDelta.from_dict(d) for d in row["deltas"])
            pr02 = Snapshot.build(
                snapshot_id="pr02-dup-keys", created_at="2026-01-01T00:00:00Z",
                origin=base_snap.origin, source_fingerprint=base_snap.source_fingerprint,
                base_state_text=base_snap.base_state_text(), clock=base_snap.clock(),
                overrides=(dups[-1],), changes=dups)
            doc["pr02_document"] = pr02.document()
            doc["state_version"] = 1

        for label, mut in (
            ("before为空", lambda d: d["ledger"][0].update(before=[])),
            ("before换成无关属性", swap_before_unrelated),
            ("before重复键", dup_before),
            ("空效果记录", empty_record),
            ("deltas重复键", dup_delta_keys),
        ):
            base = clean_rt if label == "空效果记录" else None
            _assert_snapshot_rejected(
                tmp, _resealed_exec_doc(rt, [rec], mut, base_rt=base), label, leaks)
        assert not leaks, leaks


def check_e54():
    from simulation.execution import EventProposal
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        e1 = _engine(rt)
        assert e1.execute(custody_proposal(event_id="p2-time", receiver="wangwu"), rt).status == "Committed"
        rec = e1.ledger[0]

        from simulation.runtime import Snapshot
        base_rt, _ = _runtime(Path(tmp) / "base-for-null", harbor_world_files())
        base_snap = base_rt.snapshot()

        def null_time(doc):
            row = doc["ledger"][0]
            row["world_time"] = None
            row["proposal"]["at"] = None
            row["proposal_digest"] = EventProposal.from_dict(row["proposal"]).digest()
            for d in row["deltas"]:
                d["at"] = None
            # 内嵌 PR 02 快照也同步为同一份 at=None 差分并重算完整性，排除被总账对账顺带拦截
            forged_deltas = tuple(StateDelta.from_dict(d) for d in row["deltas"])
            pr02 = Snapshot.build(
                snapshot_id="pr02-null-time", created_at="2026-01-01T00:00:00Z",
                origin=base_snap.origin, source_fingerprint=base_snap.source_fingerprint,
                base_state_text=base_snap.base_state_text(), clock=base_snap.clock(),
                overrides=forged_deltas, changes=forged_deltas)
            doc["pr02_document"] = pr02.document()

        cases = [
            ("world_time与at为None", null_time),
            ("rec.parents篡改", lambda d: d["ledger"][0].update(parents=["ev-nonexistent"])),
            ("rec.origin与提案不符", lambda d: d["ledger"][0].update(origin="author")),
            ("conditions为空", lambda d: d["ledger"][0].update(conditions=[])),
            ("required条件非True", lambda d: d["ledger"][0]["conditions"][0].update(status=Status.UNKNOWN.value)),
            ("rule_id为空", lambda d: d["ledger"][0].update(rule_id="")),
        ]
        leaks = []
        for label, mut in cases:
            _assert_snapshot_rejected(tmp, _resealed_exec_doc(rt, [rec], mut), label, leaks)
        assert not leaks, leaks


def check_e55():
    from simulation.execution import ExecutionError
    with tempfile.TemporaryDirectory() as tmp:
        rt_a, _ = _runtime(Path(tmp) / "a", harbor_world_files())
        rt_b, _ = _runtime(Path(tmp) / "b", harbor_world_files())
        ea = _engine(rt_a)
        for label, call in (
            ("validate(prop, rt_b)", lambda: ea.validate(custody_proposal(), rt_b)),
            ("execute(prop, rt_b)", lambda: ea.execute(custody_proposal(), rt_b)),
        ):
            try:
                call()
            except ExecutionError:
                pass
            else:
                raise AssertionError(f"{label} 未抛 ExecutionError")
        assert ea.validate(custody_proposal(), rt_a).verdict == "valid"
        assert ea.validate(custody_proposal()).verdict == "valid"


def check_e56():
    from simulation.execution import EventRule
    from simulation.execution.rules import EffectSpec
    from simulation.execution.errors import RuleError

    class BadEffectsRule(EventRule):
        rule_id = "bad-effects"
        version = 1
        event_type = "bad_effects"
        read_axes = ("custodian",)
        write_axes = ("custodian",)
        input_spec = "测试畸形效果"
        payload = None

        def check_inputs(self, proposal):
            return ()

        def preconditions(self, proposal, world):
            return ()

        def effects(self, proposal, world):
            return self.payload

    for label, payload in (
        ("非EffectSpec对象", (object(),)),
        ("subject为list的EffectSpec实例", (
            (lambda: (lambda s: (object.__setattr__(s, "axis", "custodian"),
                                  object.__setattr__(s, "subject", ["wangwu"]),
                                  object.__setattr__(s, "value", "wangwu"), s)[-1])(object.__new__(EffectSpec)))(),
        )),
    ):
        with tempfile.TemporaryDirectory() as tmp:
            rt, _ = _runtime(Path(tmp), harbor_world_files())
            rule = BadEffectsRule()
            rule.payload = payload
            from simulation.execution import EventProposal, ExecutionEngine
            eng = ExecutionEngine(rt, rules=[rule])
            prop = EventProposal(event_id=f"bad-{label}", event_type="bad_effects",
                                 actor="licheng", at=5.0, origin="test")
            res = eng.execute(prop, rt)  # 不得向外抛异常
            assert res.status == "Error", (label, res.status, res.reasons)
            assert eng.attempts and eng.attempts[-1].status == "Error"
            assert rt.execution_records() == () and rt.overrides() == ()

    for bad_args in (("custodian", ["wangwu"], "wangwu"), ("", "tongdeng", "wangwu"),
                     ("custodian", "tongdeng", None), (123, "tongdeng", "wangwu")):
        try:
            EffectSpec(*bad_args)
        except (RuleError, ValueError):
            pass
        else:
            raise AssertionError(f"非法 EffectSpec 未在构造时被拒绝：{bad_args!r}")


def check_e57():
    from simulation.execution import EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        files = {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a", "location"),
            "z": entity_card("z", "location"),
            "ev-mv-a": event_card("ev-mv-a", "move", when_sort=1.0, object=("lamp",), to=("a",)),
            "ev-mv-z": event_card("ev-mv-z", "move", when_sort=2.0, object=("lamp",), to=("z",)),
        }
        rt, _ = _runtime(Path(tmp), files, now=5.0)
        base = rt.attribute("location", "lamp")
        assert base.value == "z" and base.candidates[0].value == "a", [
            (c.value, len(c.support)) for c in base.candidates]
        eff = EffectiveWorld(rt).effective("location", "lamp")
        assert eff.value == "z"
        assert eff.evidence and all(e.card_id == "ev-mv-z" for e in eff.evidence)
        assert eff.direct_refs == ("card:ev-mv-z",), eff.direct_refs


def check_e58():
    from simulation.execution import EventProposal, EventRule, ExecutionEngine
    from simulation.execution.errors import ProposalError
    from simulation.execution.rules import EffectSpec
    from simulation.execution.proposal import ORIGINS

    # 1. 快照里提案结构错（actor=""）→ load_execution_snapshot 抛 SnapshotError
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        e1 = _engine(rt)
        e1.execute(custody_proposal(event_id="p3-prop", receiver="wangwu"), rt)
        doc = _resealed_exec_doc(rt, e1.ledger,
                                 lambda d: d["ledger"][0]["proposal"].update(actor=""))
        leaks = []
        _assert_snapshot_rejected(tmp, doc, "proposal结构错", leaks)
        assert not leaks, leaks

    # 2. ORIGINS 白名单落地
    for origin in ORIGINS:
        EventProposal(event_id=f"o-{origin}", event_type="t", origin=origin)
    for bad_origin in ("arbitrary-string", "", None):
        try:
            EventProposal(event_id="o-bad", event_type="t", origin=bad_origin)
        except ProposalError:
            pass
        else:
            raise AssertionError(f"未在白名单的 origin 未被拒绝：{bad_origin!r}")

    # 3. 规则写不在实体索引中的 subject → 拒绝且不创建缺失实体
    class GhostWriteRule(EventRule):
        rule_id = "ghost-write"
        version = 1
        event_type = "ghost_write"
        read_axes = ("custodian",)
        write_axes = ("custodian",)
        input_spec = "写未知 subject 测试"

        def check_inputs(self, proposal):
            return ()

        def preconditions(self, proposal, world):
            return ()

        def effects(self, proposal, world):
            return (EffectSpec("custodian", "totally-unknown-id", "wangwu"),)

    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        eng = ExecutionEngine(rt, rules=[GhostWriteRule()])
        res = eng.execute(EventProposal(event_id="ghost-1", event_type="ghost_write",
                                        at=5.0, origin="test"), rt)
        assert res.status == "Rejected", (res.status, res.reasons)
        assert rt.execution_records() == () and rt.overrides() == ()
        assert "totally-unknown-id" not in rt.state().entities


def check_e59():
    import dataclasses as _dc
    from simulation.execution import ExecutionRecord, EffectiveWorld
    with tempfile.TemporaryDirectory() as tmp:
        # 1. 无 token / 假 token 挂账一律 PermissionError（包括伪造快照实例补挂假账本）
        rt_fake, _ = _runtime(Path(tmp) / "fake", harbor_world_files())
        base_snap = rt_fake.snapshot()
        fake_delta = StateDelta("tongdeng", "custodian", "wangwu", "executor",
                                "假覆盖", 5.0, "ev-fake-att")
        from simulation.runtime import Snapshot
        forged = Snapshot.build(
            snapshot_id="forged-att", created_at="2026-01-01T00:00:00Z",
            origin=base_snap.origin, source_fingerprint=base_snap.source_fingerprint,
            base_state_text=base_snap.base_state_text(), clock=base_snap.clock(),
            overrides=(fake_delta,), changes=(fake_delta,))
        rf = create_runtime_from_snapshot(forged, state_version=1)
        # 无 token 时交叉核对已正确回退基础态
        assert EffectiveWorld(rf).effective("custodian", "tongdeng").value == "licheng"

        engine_tmp = _engine(rt_fake)
        vr = engine_tmp.validate(custody_proposal(event_id="ev-fake-att", receiver="wangwu"), rt_fake)
        fake_rec = ExecutionRecord(
            sequence=0, event_id=EventId("ev-fake-att"),
            proposal=custody_proposal(event_id="ev-fake-att", receiver="wangwu"),
            proposal_digest=custody_proposal(event_id="ev-fake-att", receiver="wangwu").digest(),
            rule_id="custody-transfer", rule_version=1, runtime_id=str(rf.runtime_id),
            world_time=5.0, origin="test", conditions=vr.conditions, reads=vr.reads,
            before=(("custodian", "tongdeng", "licheng"),),
            after=(("custodian", "tongdeng", "wangwu"),),
            deltas=(fake_delta,), parents=(), reason="伪造")
        for label, call in (
            ("无token", lambda: rf.attach_execution_records([fake_rec])),
            ("假token", lambda: rf.attach_execution_records([fake_rec], token=object())),
        ):
            try:
                call()
            except PermissionError:
                pass
            else:
                raise AssertionError(f"{label} 挂接账本未抛 PermissionError")
        assert rf.execution_records() == ()
        assert EffectiveWorld(rf).effective("custodian", "tongdeng").value == "licheng"

        # 2. 已有真实账本的实例：即使持真 token 也不允许清空或覆盖重挂
        rt, _ = _runtime(Path(tmp) / "real", harbor_world_files())
        eng = _engine(rt)
        prop = custody_proposal(event_id="ev-double", receiver="wangwu")
        assert eng.execute(prop, rt).status == "Committed"
        ledger_before = rt.execution_records()
        assert len(ledger_before) == 1

        for label, recs in (("清空账本", []), ("换假账", [fake_rec])):
            try:
                rt.attach_execution_records(recs, token=EXECUTOR_WRITE_TOKEN)
            except DeltaError:
                pass
            else:
                raise AssertionError(f"{label} 竟能覆盖已有执行账本")
            assert rt.execution_records() == ledger_before
            assert rt.execution_lookup("ev-double") is ledger_before[0]

        assert eng.execute(prop, rt).status == "Duplicate"
        assert len(rt.execution_records()) == 1


CHECKS = [
    ("事件身份类型与混用拒绝", check_event_identity_types),
    ("提案校验、内容指纹与禁带差分/验证结果", check_proposal_validation_and_digest),
    ("四值汇总：Unknown/Both 不转成 True，条件证据独立", check_four_value_verdict_mapping),
    ("有效状态查询：运行期事件优先、忽略测试覆盖、不掩盖基础冲突、存在性映射", check_effective_world_queries),
    ("规则声明与注册表", check_rule_registry_and_declarations),
    ("保管权交接规则的前置条件", check_custody_rule_preconditions),
    ("位置变化规则的前置条件与显式通行关系", check_relocation_rule_preconditions),
    ("执行流程与只读验证", check_executor_flow_and_read_only_validate),
    ("过期验证、防重复、越界写入拒绝", check_executor_stale_duplicates_and_bounds),
    ("执行快照保存恢复、重放与隔离", check_execution_snapshot_save_restore_and_replay),
    ("执行快照拒绝 PR 02 v1 与坏历史", check_execution_snapshot_rejects_v1_and_bad_history),
    ("E01 合法保管权交接", check_e01),
    ("E02 非保管人交接：拒绝", check_e02),
    ("E03 保管关系未知：未决", check_e03),
    ("E04 保管关系冲突：冲突阻塞", check_e04),
    ("E05 明确不存在的物品：拒绝", check_e05),
    ("E06 未确认存在的必要参与者：未决", check_e06),
    ("E07 合法位置变化", check_e07),
    ("E08 无法证明可达：未决或明确禁止拒绝", check_e08),
    ("E09 未注册事件类型：拒绝", check_e09),
    ("E10 规则修改未声明属性：拒绝且无部分提交", check_e10),
    ("E11 李成→王五→张三连续交接", check_e11),
    ("E12 原保管人再次交接：拒绝", check_e12),
    ("E13 仅验证不执行：世界不变", check_e13),
    ("E14 验证后前置状态变化：旧结果不能提交", check_e14),
    ("E15 多字段提交失败：无部分正式变化", check_e15),
    ("E16 同一事件重复执行：不重复生效", check_e16),
    ("E17 同 ID 不同内容：明确拒绝", check_e17),
    ("E18 两个实例执行不同事件：相互隔离", check_e18),
    ("E19 执行事件后作者原始世界与基础状态不变", check_e19),
    ("E20 交接不改无关位置与所有权", check_e20),
    ("E21 过去时刻事件：拒绝", check_e21),
    ("E22 未来事件提前执行：不产生效果", check_e22),
    ("E23 同刻互不干涉事件均可成功", check_e23),
    ("E24 同刻争夺同一物品：不重复交付", check_e24),
    ("E25 执行后保存恢复：有效状态与历史一致", check_e25),
    ("E26 恢复后重复旧事件：不重复生效", check_e26),
    ("E27 历史重放与实际执行一致", check_e27),
    ("E28 记录与状态差分不一致：拒绝加载或恢复", check_e28),
    ("E29 原始未知与冲突不被无关事件消除", check_e29),
    ("E30 同一快照两实例分别演化、原快照不变", check_e30),
    ("执行层守卫锁（依赖方向 / 只读 / 无硬编码）", check_execution_locks),
    ("E31 普通调用方声明 executor 来源不能写正式状态", check_e31),
    ("E32 测试覆盖不能隐藏或撤回已生效正式结果", check_e32),
    ("E33 正式差分绑定事件身份且与账本同成败", check_e33),
    ("E34 最终状态相同但中间前置矛盾的历史能检出", check_e34),
    ("E35 序号、事件 ID、规则版本一致性校验", check_e35),
    ("E36 差分引用、时间相容与变更历史对应", check_e36),
    ("E37 重放时钟与历史连续性验证、区分差分重放", check_e37),
    ("E38 执行器跨实例执行被拒绝且不串历史", check_e38),
    ("E39 换执行器不忘事件；不同分支独立同 ID", check_e39),
    ("E40 恢复失败不污染原账本；祖先来源保留", check_e40),
    ("E41 接收者异地：现场交接拒绝", check_e41),
    ("E42 接收者位置未知与位置冲突分别处理", check_e42),
    ("E43 交接地点不存在与地点类型错误", check_e43),
    ("E44 缺失必要参数返回拒绝且不抛异常", check_e44),
    ("E45 完全未知实体与缺失参数分别处理", check_e45),
    ("E46 未知移动实体与规则内部异常的分类", check_e46),
    ("E47 连续交接后直接来源指向上一事件", check_e47),
    ("E48 基础历史证据与当前来源分离且引用不拆字符", check_e48),
    ("E49 规则不查时间时执行器仍拦截未来与过去事件", check_e49),
    ("E50 空效果与无状态差异效果不得提交", check_e50),
    ("E51 自引用与不可解析父事件拒绝、合法父事件通过", check_e51),
    ("E52 裸快照伪造 executor 覆盖不采信也不支撑交接", check_e52),
    ("E53 历史验证核对 before/after/deltas 非空、键集与去重", check_e53),
    ("E54 历史验证核对时间非空、parents/origin/conditions/rule_id", check_e54),
    ("E55 validate 与 execute 都强制运行实例绑定", check_e55),
    ("E56 畸形效果归 Error 不裸抛、EffectSpec 构造校验", check_e56),
    ("E57 基础值 direct_refs 取命中值候选而非首候选", check_e57),
    ("E58 提案异常包装、ORIGINS 白名单与禁写不存在实体", check_e58),
    ("E59 挂接执行账本需凭据且禁止覆盖已有账本", check_e59),


]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001 —— 任何异常都是失败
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
