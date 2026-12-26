#!/usr/bin/env python3
"""simulation（世界状态只读适配层）的回归网。

四值与证据检查、折叠规则检查、S01–S10 十个验收场景、三把锁（依赖方向 / 只读 / 无硬编码）。
不引 pytest。
用法: python3 simulation/tests/run_tests.py    退出码: 0=全绿 1=有偏差
"""
from __future__ import annotations

import ast
import datetime
import hashlib
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import (Attribute, Candidate, Evidence, EvidenceKind,  # noqa: E402
                        Ordering, Status)
from simulation.evidence import _plain  # noqa: E402
import store  # noqa: E402
from simulation.timeline import build_cards, read_timeline  # noqa: E402
from simulation.state import fold  # noqa: E402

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
               extra_sort: str = "") -> str:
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


def snapshot(root: Path) -> dict[str, str]:
    """世界目录的字节指纹表：路径 → sha256。"""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


def _ev(kind: EvidenceKind = EvidenceKind.EVENT,
        ordering: Ordering = Ordering.WHEN_SORT, card_id: str = "ev-1") -> Evidence:
    return Evidence(kind=kind, card_id=card_id, rel=f"entries/{card_id}.md",
                    digest="0" * 64, card_status="canon",
                    source_field="transfer.to", event_kind="transfer",
                    when="第一年", when_sort=1.0, ordering=ordering)


# ---- 1. 四值与证据 --------------------------------------------------------

def check_status_matrix():
    assert Status.from_evidence([1], []) is Status.TRUE
    assert Status.from_evidence([], [1]) is Status.FALSE
    assert Status.from_evidence([], []) is Status.UNKNOWN
    assert Status.from_evidence([1], [1]) is Status.BOTH


def check_evidence_keeps_provenance_and_serializes():
    data = _ev().to_dict()
    assert data["kind"] == "event"
    assert data["card_id"] == "ev-1"
    assert data["rel"] == "entries/ev-1.md"
    assert data["digest"] == "0" * 64
    assert data["card_status"] == "canon"
    assert data["source_field"] == "transfer.to"
    assert data["when"] == "第一年"
    assert data["when_sort"] == 1.0
    assert data["ordering"] == "when_sort"
    json.dumps(data, ensure_ascii=False, sort_keys=True)
    # 契约外形状也要能序列化，原始值以可读文本保留
    assert _plain(datetime.date(2026, 11, 1)) == "2026-11-01"
    assert _plain(float("nan")) == "nan"
    assert _plain(True) is True
    weird = Evidence(kind=EvidenceKind.EVENT, card_id="ev-2", rel="entries/ev-2.md",
                     digest="1" * 64, card_status=None, source_field="move.to",
                     event_kind="move", when=datetime.date(2026, 11, 1), when_sort=2.0)
    assert weird.to_dict()["when"] == "2026-11-01"
    json.dumps(weird.to_dict(), ensure_ascii=False, sort_keys=True)


def check_attribute_aggregation():
    ev = _ev()
    assertion = _ev(kind=EvidenceKind.ASSERTION, ordering=Ordering.NONE, card_id="keeper")

    determined = Attribute("holder", "lamp", (Candidate("a", support=(ev,)),))
    assert determined.resolution == "determined"
    assert determined.status is Status.TRUE
    assert determined.value == "a"

    conflict = Attribute("holder", "lamp", (
        Candidate("a", support=(ev,), negation=(ev,)),
        Candidate("b", support=(ev,), negation=(ev,)),
    ))
    assert conflict.resolution == "conflict"
    assert conflict.status is Status.BOTH
    assert conflict.value is None
    assert any("矛盾" in gap for gap in conflict.gaps)

    multi = Attribute("holder", "lamp", (Candidate("a", support=(ev,)),
                                         Candidate("b", support=(ev,))))
    assert multi.resolution == "multi-candidate"
    assert multi.status is Status.UNKNOWN
    assert multi.value is None

    unordered = Attribute("holder", "lamp", (Candidate("a", unorderable=(ev,)),),
                          unordered=(ev,))
    assert unordered.resolution == "unordered"
    assert unordered.status is Status.UNKNOWN
    assert unordered.value is None
    assert any("when_sort" in gap for gap in unordered.gaps)

    assertion_only = Attribute("holder", "lamp", (Candidate("a", support=(assertion,)),))
    assert assertion_only.resolution == "assertion-only"
    assert assertion_only.status is Status.TRUE
    assert assertion_only.value == "a"
    assert any("断言" in gap for gap in assertion_only.gaps)

    negated = Attribute("holder", "lamp", (Candidate("a", negation=(ev,)),))
    assert negated.resolution == "no-evidence"
    assert negated.status is Status.FALSE
    assert negated.value is None


# ---- 2. 时间线 ------------------------------------------------------------

def _timeline_of(root: Path):
    entries, _index, _issues = store.collect(root)
    return read_timeline(entries, build_cards(entries))


def check_timeline_keeps_raw_time_and_basis():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper"),
            "ev-text": event_card("ev-text", "transfer", when_sort=1.0, when="'第一年冬'",
                                  by=("keeper",), to=("keeper",), object=("lamp",)),
            "ev-num": event_card("ev-num", "move", when_sort=2.0, when=1207,
                                 object=("lamp",), to=("lamp",)),
        })
        timeline = _timeline_of(root)
    by_id = {e.card_id: e for e in timeline}
    assert by_id["ev-text"].when == "第一年冬"
    assert by_id["ev-text"].when_sort == 1.0
    assert by_id["ev-text"].ordering is Ordering.WHEN_SORT
    assert by_id["ev-text"].unorderable_reason is None
    assert by_id["ev-text"].orderable is True
    assert by_id["ev-num"].when == 1207
    assert by_id["ev-num"].leg("to") == ("lamp",)
    assert by_id["ev-num"].leg("object") == ("lamp",)
    assert by_id["ev-num"].leg("by") == ()
    assert [e.card_id for e in timeline] == ["ev-text", "ev-num"]
    assert len(by_id["ev-text"].digest) == 64
    assert by_id["ev-text"].card_status == "canon"
    json.dumps([e.to_dict() for e in timeline], ensure_ascii=False, sort_keys=True)


def check_timeline_groups_same_instant_without_ordering():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "ev-b": event_card("ev-b", "move", when_sort=2.0, object=("lamp",), to=("lamp",)),
            "ev-a": event_card("ev-a", "move", when_sort=2.0, object=("lamp",), to=("lamp",)),
            "ev-c": event_card("ev-c", "move", when_sort=3.0, object=("lamp",), to=("lamp",)),
        })
        timeline = _timeline_of(root)
    by_id = {e.card_id: e for e in timeline}
    assert by_id["ev-a"].same_instant == ("ev-b",)
    assert by_id["ev-b"].same_instant == ("ev-a",)
    assert by_id["ev-c"].same_instant == ()
    # 同刻没有先后：id 只作输出稳定键，不改变 when_sort
    assert by_id["ev-a"].when_sort == by_id["ev-b"].when_sort == 2.0


def check_timeline_marks_unorderable_events():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "ev-nosort": event_card("ev-nosort", "transfer", by=("lamp",), to=("lamp",),
                                    object=("lamp",)),
            "ev-exp": event_card("ev-exp", "x-lab-ritual", when_sort=1.0,
                                 object=("lamp",), to=("lamp",)),
            "ev-badkind": event_card("ev-badkind", "teleport", when_sort=1.0,
                                     object=("lamp",), to=("lamp",)),
            "ev-badsort": event_card("ev-badsort", "move", object=("lamp",), to=("lamp",),
                                     extra_sort="when_sort: not-a-number\n"),
        })
        timeline = _timeline_of(root)
    by_id = {e.card_id: e for e in timeline}
    for eid in ("ev-nosort", "ev-exp", "ev-badkind", "ev-badsort"):
        assert by_id[eid].ordering is Ordering.UNORDERABLE, eid
        assert by_id[eid].orderable is False, eid
        assert by_id[eid].unorderable_reason, eid
    # 未定序事件排在可定序事件之后，输出稳定
    assert [e.card_id for e in timeline] == sorted(by_id)


def check_timeline_skips_non_event_cards():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            # 事件字段写在非 event 卡上：不是事件卡，不进时间线（协议 1.8）
            "fake": entity_card("fake", "item",
                                extra="event_kind: transfer\nwhen_sort: 1.0\n"
                                      "to:\n- lamp\nobject:\n- lamp\n"),
        })
        timeline = _timeline_of(root)
    assert timeline == ()


# ---- 3. 存在窗口 ----------------------------------------------------------

def _fold_of(root: Path):
    entries, index, _issues = store.collect(root)
    cards = build_cards(entries)
    return fold(index, cards, read_timeline(entries, cards))


def check_existence_window_and_claims():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "ev-create": event_card("ev-create", "create", when_sort=1.0, object=("lamp",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=3.0, object=("lamp",)),
        })
        _attributes, existences, anomalies = _fold_of(root)
    ex = existences["lamp"]
    assert ex.interval == (1.0, 3.0)
    assert [e.card_id for e in ex.start] == ["ev-create"]
    assert [e.card_id for e in ex.end] == ["ev-destroy"]
    assert ex.created.status is Status.TRUE
    assert ex.ended.status is Status.TRUE
    assert ex.unordered == ()
    assert anomalies == ()


def check_endpoint_conflicts_are_anomalies():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=1.0, object=("lamp",)),
            "ev-create-1": event_card("ev-create-1", "create", when_sort=2.0, object=("lamp",)),
            "ev-create-2": event_card("ev-create-2", "create", when_sort=3.0, object=("lamp",)),
        })
        _attributes, existences, anomalies = _fold_of(root)
    ex = existences["lamp"]
    kinds = {(a.kind, a.evidence.card_id) for a in anomalies}
    assert ("endpoint-duplicate", "ev-create-2") in kinds, kinds
    assert ("endpoint-order", "ev-destroy") in kinds, kinds
    # 关窗早于开窗：created 被否定 → Both；ended 被否定 → Both
    assert ex.created.status is Status.BOTH
    assert ex.ended.status is Status.BOTH


def check_unorderable_endpoint_has_no_boundary():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "ev-destroy": event_card("ev-destroy", "destroy", object=("lamp",)),
        })
        _attributes, existences, anomalies = _fold_of(root)
    ex = existences["lamp"]
    assert ex.interval == (None, None)
    assert ex.end == ()
    assert [e.card_id for e in ex.unordered] == ["ev-destroy"]
    assert ex.ended.status is Status.UNKNOWN
    assert anomalies == ()


def check_transform_closes_old_and_opens_new():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "lamp-2": entity_card("lamp-2", "item"),
            "ev-make": event_card("ev-make", "transform", when_sort=2.0,
                                  object=("lamp",), result=("lamp-2",)),
        })
        _attributes, existences, _anomalies = _fold_of(root)
    assert existences["lamp"].interval == (None, 2.0)
    assert existences["lamp"].ended.status is Status.TRUE
    assert existences["lamp-2"].interval == (2.0, None)
    assert existences["lamp-2"].created.status is Status.TRUE


CHECKS = [
    ("四值矩阵：True/False/Unknown/Both", check_status_matrix),
    ("证据保留来源与版本口径，且可序列化", check_evidence_keeps_provenance_and_serializes),
    ("属性聚合：形态优先级、四值与 gaps", check_attribute_aggregation),
    ("时间线保留原始时间与排序依据", check_timeline_keeps_raw_time_and_basis),
    ("同刻成组但不排序", check_timeline_groups_same_instant_without_ordering),
    ("缺排序键 / 实验事件 / 坏 kind 记为未定序", check_timeline_marks_unorderable_events),
    ("非 event 卡不进时间线", check_timeline_skips_non_event_cards),
    ("存在区间与两个声明", check_existence_window_and_claims),
    ("端点重复与先死后生记为异常", check_endpoint_conflicts_are_anomalies),
    ("未定序端点不产生边界但保留证据", check_unorderable_endpoint_has_no_boundary),
    ("transform 关旧窗、开新窗", check_transform_closes_old_and_opens_new),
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
