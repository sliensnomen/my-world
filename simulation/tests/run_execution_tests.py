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
