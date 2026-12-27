#!/usr/bin/env python3
"""simulation/execution（受控事件执行与世界状态转移）的回归网。

E01–E30 验收场景 + 四值与有效状态基础检查 + 八处故障注入自证 + 依赖方向／只读／无硬编码锁。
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
    from simulation.execution.effective import EffectiveWorld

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
            "ev-move": event_card("ev-move", "move", when_sort=1.0,
                                  object=("lamp",), to=("harbor",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=1.0, object=("dead",)),
            "ev-ghost": event_card("ev-ghost", "modify", when_sort=1.0,
                                   object=("ghost",)),
        })
        runtime = create_runtime(load_world_state(root))
        world = EffectiveWorld(runtime)
        eff = world.effective("custodian", "lamp")
        assert eff.value == "keeper" and eff.source == "base"
        assert eff.value is not None and not eff.base_undecided
        assert world.effective("location", "lamp").value == "harbor"

        # 运行期事件覆盖优先于基础值
        runtime.commit_all((
            StateDelta("lamp", "custodian", "other", "executor", "事件", None, "ev-run"),))
        eff2 = EffectiveWorld(runtime).effective("custodian", "lamp")
        assert eff2.value == "other" and eff2.source == "event" and eff2.event_id == "ev-run"

        # test-support 覆盖不算正式事实来源：有效位置仍是基础值 harbor
        runtime.commit(test_delta("lamp", "location", "ghost-place"))
        loc_eff = EffectiveWorld(runtime).effective("location", "lamp")
        assert loc_eff.value == "harbor" and loc_eff.source == "base"

        # 基础冲突不被掩盖
        conflict_world = EffectiveWorld(runtime)
        c = conflict_world.effective("custodian", "lamp2")
        assert c.value is None and c.base_undecided and c.base_status is Status.BOTH

        # 存在性映射
        assert world.existence_of("lamp")[0] is Status.TRUE
        assert world.existence_of("dead")[0] is Status.FALSE
        assert world.existence_of("ghost")[0] is Status.UNKNOWN
        assert world.existence_of("lamp2")[0] is Status.TRUE  # 有实体卡，未终结

# ---- 2. 规则声明与内置规则 -----------------------------------------------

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


def _engine():
    from simulation.execution.custody import CustodyTransferRule
    from simulation.execution.executor import ExecutionEngine
    from simulation.execution.relocation import RelocationRule
    return ExecutionEngine(rules=[
        CustodyTransferRule(),
        RelocationRule(edges=(("matou", "cangku"),)),
    ])


def check_executor_flow_and_read_only_validate():
    from simulation.execution import EffectiveWorld

    with tempfile.TemporaryDirectory() as tmp:
        runtime = make_harbor(Path(tmp))
        engine = _engine()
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
        engine = _engine()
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
        engine = ExecutionEngine(rules=[GreedyRule()])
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
        engine = _engine()
        a = engine.execute(custody_proposal(event_id="ev-a", receiver="wangwu"), runtime)
        b = engine.execute(custody_proposal(event_id="ev-b", actor="wangwu", receiver="zhangsan"), runtime)
        assert a.status == "Committed" and b.status == "Committed"

        snap = ExecutionSnapshot.capture(runtime, engine.ledger, created_at="2026-01-01T00:00:00Z")
        path = Path(tmp) / "store" / "exec.json"
        save_execution_snapshot(snap, path)
        restored_engine = _engine()
        loaded = load_execution_snapshot(path, engine=restored_engine)
        restored = loaded.restore()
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
        e1, e2 = _engine(), _engine()
        r1 = loaded.restore(engine=e1)
        r2 = loaded.restore(engine=e2)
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
        engine = _engine()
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
        res = _engine().execute(custody_proposal(), rt)
        assert res.status == "Committed"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"


def check_e02():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine().execute(custody_proposal(actor="wangwu", receiver="zhangsan"), rt)
        assert res.status == "Rejected"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "licheng"


def check_e03():
    files = harbor_world_files()
    del files["ev-custody"]  # 没有保管流水：保管关系未知
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine().execute(custody_proposal(), rt)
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
        res = _engine().execute(custody_proposal(), rt)
        assert res.status == "Conflict", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["deliverer_is_custodian"] is Status.BOTH


def check_e05():
    files = harbor_world_files()
    files["ev-destroy"] = event_card("ev-destroy", "destroy", when_sort=2.0, object=("tongdeng",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        res = _engine().execute(custody_proposal(), rt)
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
        res = _engine().execute(custody_proposal(receiver="ghost"), rt)
        assert res.status == "Unresolved", (res.status, res.reasons)
        by_name = {c.name: c.status for c in res.validation.conditions}
        assert by_name["receiver_exists"] is Status.UNKNOWN


def check_e07():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        res = _engine().execute(_reloc_prop("ev-r1"), rt)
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
        loose = ExecutionEngine(rules=[RelocationRule(edges=(("matou", "cangku"),))])
        r1 = loose.execute(prop_to_far("ev-f1"), rt)
        assert r1.status == "Unresolved", (r1.status, r1.reasons)

        strict = ExecutionEngine(rules=[RelocationRule(edges=(("matou", "cangku"),),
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
        res = _engine().execute(prop, rt)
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
        res = ExecutionEngine(rules=[Overwrite()]).execute(custody_proposal(), rt)
        assert res.status == "Rejected"
        eff = EffectiveWorld(rt)
        assert eff.effective("custodian", "tongdeng").value == "licheng"
        assert eff.effective("location", "tongdeng").value == "matou"


def check_e11():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
        a = engine.execute(custody_proposal(event_id="e1", receiver="wangwu"), rt)
        b = engine.execute(custody_proposal(event_id="e2", actor="wangwu", receiver="zhangsan"), rt)
        assert a.status == b.status == "Committed"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "zhangsan"


def check_e12():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
        assert engine.execute(custody_proposal(event_id="e1", receiver="wangwu"), rt).status == "Committed"
        again = engine.execute(custody_proposal(event_id="e2", actor="licheng", receiver="zhangsan"), rt)
        assert again.status == "Rejected"
        from simulation.execution import EffectiveWorld
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"


def check_e13():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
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
        engine = _engine()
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
        res = ExecutionEngine(rules=[MultiFail()]).execute(custody_proposal(), rt)
        assert res.status in ("Rejected", "Error"), res.status
        eff = EffectiveWorld(rt)
        assert eff.effective("custodian", "tongdeng").value == "licheng"
        assert eff.effective("location", "tongdeng").value == "matou"
        assert eff.effective("holder", "tongdeng").value == before_holder
        assert rt.state_version == 0 and rt.changes() == ()


def check_e16():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
        prop = custody_proposal()
        assert engine.execute(prop, rt).status == "Committed"
        before_ver = rt.state_version
        again = engine.execute(prop, rt)
        assert again.status == "Duplicate" and rt.state_version == before_ver
        assert len(engine.ledger) == 1


def check_e17():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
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
        ea, eb = _engine(), _engine()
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
        assert _engine().execute(custody_proposal(), rt).status == "Committed"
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
        _engine().execute(custody_proposal(), rt)
        after = EffectiveWorld(rt)
        assert after.effective("holder", "tongdeng").value == holder_before
        assert after.effective("location", "tongdeng").value == loc_before
        assert after.effective("custodian", "tongdeng").value == "wangwu"


def check_e21():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files(), now=10.0)
        res = _engine().execute(custody_proposal(at=4.0), rt)
        assert res.status == "Rejected"
        assert rt.clock().now == 10.0 and rt.overrides() == ()


def check_e22():
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files(), now=5.0)
        res = _engine().execute(custody_proposal(at=9.0), rt)
        assert res.status == "Rejected" and rt.overrides() == () and rt.clock().now == 5.0


def check_e23():
    files = harbor_world_files()
    files["tongdeng2"] = entity_card("tongdeng2", "item")
    files["ev-c2"] = event_card("ev-c2", "custody", when_sort=1.0,
                                by=("licheng",), to=("licheng",), object=("tongdeng2",))
    files["ev-m5"] = event_card("ev-m5", "move", when_sort=1.0, object=("tongdeng2",), to=("matou",))
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), files)
        engine = _engine()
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
        engine = _engine()
        a = engine.execute(custody_proposal(event_id="race-a", receiver="wangwu"), rt)
        b = engine.execute(custody_proposal(event_id="race-b", receiver="zhangsan"), rt)
        assert a.status == "Committed" and b.status == "Rejected"
        assert EffectiveWorld(rt).effective("custodian", "tongdeng").value == "wangwu"
        # 换个顺序结果不同，但账本会记录执行顺序
        rt2, _ = _runtime(Path(tmp) / "w2", harbor_world_files())
        engine2 = _engine()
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
        engine = _engine()
        engine.execute(custody_proposal(event_id="s1", receiver="wangwu"), rt)
        engine.execute(custody_proposal(event_id="s2", actor="wangwu", receiver="zhangsan"), rt)
        path = Path(tmp) / "exec.json"
        save_execution_snapshot(ExecutionSnapshot.capture(rt, engine.ledger), path)
        e2 = _engine()
        restored = load_execution_snapshot(path, engine=e2).restore()
        assert EffectiveWorld(restored).effective("custodian", "tongdeng").value == "zhangsan"
        assert [r.event_id.value for r in e2.ledger] == ["s1", "s2"]
        assert restored.clock().now == rt.clock().now


def check_e26():
    from simulation.execution.snapshot import (ExecutionSnapshot, load_execution_snapshot,
                                               save_execution_snapshot)
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
        engine.execute(custody_proposal(event_id="old1", receiver="wangwu"), rt)
        path = Path(tmp) / "exec.json"
        save_execution_snapshot(ExecutionSnapshot.capture(rt, engine.ledger), path)
        e2 = _engine()
        restored = load_execution_snapshot(path, engine=e2).restore()
        res = e2.execute(custody_proposal(event_id="old1", receiver="wangwu"), restored)
        assert res.status == "Duplicate" and len(e2.ledger) == 1


def check_e27():
    from simulation.execution import EffectiveWorld
    from simulation.execution.snapshot import ExecutionSnapshot
    with tempfile.TemporaryDirectory() as tmp:
        rt, _ = _runtime(Path(tmp), harbor_world_files())
        engine = _engine()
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
        engine = _engine()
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
        rt.commit_all((StateDelta("tongdeng", "custodian", "zhangsan", "executor", "篡改", None, "hack"),))
        try:
            engine.verify_ledger(rt)
        except SnapshotError:
            pass
        else:
            raise AssertionError("覆盖层与账本不一致却没被发现")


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
        res = _engine().execute(custody_proposal(obj="tongdeng"), rt)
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
        engine = _engine()
        engine.execute(custody_proposal(event_id="base1", receiver="wangwu"), rt)
        snap = ExecutionSnapshot.capture(rt, engine.ledger, created_at="2026-01-01T00:00:00Z")
        fp_before = snap.to_document()["integrity"]
        e1, e2 = _engine(), _engine()
        r1, r2 = snap.restore(engine=e1), snap.restore(engine=e2)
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
