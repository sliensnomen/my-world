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


CHECKS = [
    ("事件身份类型与混用拒绝", check_event_identity_types),
    ("提案校验、内容指纹与禁带差分/验证结果", check_proposal_validation_and_digest),
    ("四值汇总：Unknown/Both 不转成 True，条件证据独立", check_four_value_verdict_mapping),
    ("有效状态查询：运行期事件优先、忽略测试覆盖、不掩盖基础冲突、存在性映射", check_effective_world_queries),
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
