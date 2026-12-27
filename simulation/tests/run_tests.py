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
from simulation import WorldState, load_world_state  # noqa: E402
from simulation.evidence import (RESOLUTION_ASSERTION, RESOLUTION_CONFLICT,  # noqa: E402
                                 RESOLUTION_DETERMINED, RESOLUTION_MULTI,
                                 RESOLUTION_NONE, RESOLUTION_UNORDERED)
from simulation.evidence import (RESOLUTION_EXISTENCE_CONFLICT,  # noqa: E402
                                 RESOLUTION_EXISTENCE_INCOMPLETE,
                                 RESOLUTION_EXISTENCE_UNORDERED,
                                 RESOLUTION_IDENTITY_CONFLICT,
                                 RESOLUTION_INCOMPLETE)
from simulation.timeline import same_instant_peers  # noqa: E402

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

    # 前置条件冲突不污染自身证据：阻塞只影响形态与 value，status 仍按自身证据算
    blocked = Attribute("holder", "lamp", (Candidate("a", support=(ev,)),),
                        existence_conflict=True)
    assert blocked.resolution == "existence-conflict"
    assert blocked.status is Status.TRUE
    assert blocked.value is None
    assert blocked.blocked_by == ("existence-conflict",)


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
    # 同刻成员按需查，不在事件上存同伴清单（问题五）
    assert same_instant_peers(timeline, "ev-a") == ("ev-b",)
    assert same_instant_peers(timeline, "ev-b") == ("ev-a",)
    assert same_instant_peers(timeline, "ev-c") == ()
    assert by_id["ev-a"].instant_size == 2
    assert by_id["ev-c"].instant_size == 1
    assert "same_instant" not in by_id["ev-a"].to_dict()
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
    assert ex.interval_conflict is False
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
    # 矛盾的窗口不给区间：下游不许拿到 start > end 的反向区间
    assert ex.interval_conflict is True
    assert ex.interval == (None, None)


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


# ---- 4. 属性折叠 ----------------------------------------------------------

def _holder(root: Path, axis: str = "holder", subject: str = "lamp"):
    attributes, _existences, _anomalies = _fold_of(root)
    return attributes[(axis, subject)]


def check_holder_from_flow_is_determined():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        holder = _holder(root)
    assert holder.resolution == RESOLUTION_DETERMINED
    assert holder.status is Status.TRUE
    assert holder.value == "a"
    assert [e.card_id for e in holder.candidates[0].support] == ["ev-give"]
    assert holder.candidates[0].support[0].source_field == "transfer.to"
    assert holder.unordered == ()


def check_superseded_holder_is_false():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-1": event_card("ev-1", "transfer", when_sort=1.0,
                               by=("office",), to=("a",), object=("lamp",)),
            "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                               by=("a",), to=("b",), object=("lamp",)),
        })
        holder = _holder(root)
    by_value = {c.value: c for c in holder.candidates}
    assert holder.resolution == RESOLUTION_DETERMINED
    assert holder.value == "b"
    assert by_value["a"].status is Status.FALSE
    assert [e.card_id for e in by_value["a"].superseded] == ["ev-1"]
    assert [e.card_id for e in by_value["a"].negation] == ["ev-2"]
    assert by_value["b"].status is Status.TRUE


def check_same_value_same_instant_is_one_candidate():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-1": event_card("ev-1", "transfer", when_sort=2.0,
                               by=("office",), to=("a",), object=("lamp",)),
            "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                               by=("office",), to=("a",), object=("lamp",)),
        })
        holder = _holder(root)
    assert len(holder.candidates) == 1
    assert holder.resolution == RESOLUTION_DETERMINED
    assert holder.status is Status.TRUE
    assert holder.value == "a"
    assert [e.card_id for e in holder.candidates[0].support] == ["ev-1", "ev-2"]
    assert holder.candidates[0].negation == ()


def check_conflicting_same_instant_is_both():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-1": event_card("ev-1", "transfer", when_sort=2.0,
                               by=("office",), to=("a",), object=("lamp",)),
            "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                               by=("office",), to=("b",), object=("lamp",)),
        })
        holder = _holder(root)
    by_value = {c.value: c for c in holder.candidates}
    assert holder.resolution == RESOLUTION_CONFLICT
    assert holder.status is Status.BOTH
    assert holder.value is None
    assert by_value["a"].status is Status.BOTH
    assert by_value["b"].status is Status.BOTH
    assert [e.card_id for e in by_value["a"].negation] == ["ev-2"]
    assert [e.card_id for e in by_value["b"].negation] == ["ev-1"]


def check_multi_recipient_keeps_candidates():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a", "b"), object=("lamp",)),
        })
        holder = _holder(root)
    assert holder.resolution == RESOLUTION_MULTI
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert [c.value for c in holder.candidates] == ["a", "b"]
    assert all(c.status is Status.TRUE for c in holder.candidates)
    assert all(c.negation == () for c in holder.candidates)


def check_unorderable_transfer_is_not_certain():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer",
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        holder = _holder(root)
    assert holder.resolution == RESOLUTION_UNORDERED
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert [e.card_id for e in holder.unordered] == ["ev-give"]
    by_value = {c.value: c for c in holder.candidates}
    assert by_value["a"].status is Status.UNKNOWN
    assert [e.card_id for e in by_value["a"].unorderable] == ["ev-give"]
    assert by_value["a"].support == ()


def check_assertion_only_is_kept_with_its_nature():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper", extra="owns:\n- lamp"),
        })
        holder = _holder(root)
    assert holder.resolution == RESOLUTION_ASSERTION
    assert holder.status is Status.TRUE
    assert holder.value == "keeper"
    ev = holder.candidates[0].support[0]
    assert ev.kind is EvidenceKind.ASSERTION
    assert ev.source_field == "owns"
    assert ev.rel == "entries/keeper.md"
    assert ev.card_status == "canon"
    assert len(ev.digest) == 64
    assert ev.ordering is Ordering.NONE


def check_assertion_vs_flow_is_both():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a", extra="owns:\n- lamp"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("b",), object=("lamp",)),
        })
        holder = _holder(root)
    by_value = {c.value: c for c in holder.candidates}
    assert holder.resolution == RESOLUTION_CONFLICT
    assert holder.status is Status.BOTH
    assert holder.value is None
    assert by_value["a"].status is Status.BOTH
    assert [e.card_id for e in by_value["a"].negation] == ["ev-give"]
    assert by_value["b"].status is Status.BOTH
    assert [e.kind for e in by_value["b"].negation] == [EvidenceKind.ASSERTION]
    assert [e.card_id for e in by_value["b"].negation] == ["a"]


def check_assertion_clash_is_both():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a", extra="owns:\n- lamp"),
            "b": entity_card("b", extra="owns:\n- lamp"),
        })
        holder = _holder(root)
    by_value = {c.value: c for c in holder.candidates}
    assert holder.resolution == RESOLUTION_CONFLICT
    assert holder.status is Status.BOTH
    assert holder.value is None
    assert by_value["a"].status is Status.BOTH
    assert [e.card_id for e in by_value["a"].negation] == ["b"]
    assert [e.card_id for e in by_value["b"].negation] == ["a"]


def check_unordered_plus_assertion_stays_unordered():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a", extra="owns:\n- lamp"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer",
                                  by=("office",), to=("b",), object=("lamp",)),
        })
        holder = _holder(root)
    assert holder.resolution == RESOLUTION_UNORDERED
    # 断言提供了自身支持；未定序事件只是阻塞，不污染自身证据
    assert holder.status is Status.TRUE
    assert holder.value is None


def check_empty_recipient_leg_is_not_evidence():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "office": entity_card("office", "faction"),
            "ev-empty": event_card("ev-empty", "transfer", when_sort=1.0,
                                   by=("office",), object=("lamp",), extra="to: []"),
            "ev-missing": event_card("ev-missing", "transfer", when_sort=2.0,
                                     by=("office",), object=("lamp",)),
        })
        attributes, _existences, _anomalies = _fold_of(root)
        # 事件本身仍留在时间线里（腿缺失由判定层管，本层不补造）
        entries, _index, _issues = store.collect(root)
        ids = [e.card_id for e in read_timeline(entries, build_cards(entries))]
    # 残缺事件只留证据：不作支持、不作否定，属性因此不能给出确定结论
    holder = attributes[("holder", "lamp")]
    assert holder.resolution == RESOLUTION_INCOMPLETE, holder.resolution
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert holder.supported == ()
    assert ids == ["ev-empty", "ev-missing"]


def check_out_of_window_event_is_anomaly():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "yard": entity_card("yard", "location"),
            "harbor": entity_card("harbor", "location"),
            "ev-create": event_card("ev-create", "create", when_sort=1.0, object=("lamp",)),
            "ev-move-1": event_card("ev-move-1", "move", when_sort=2.0,
                                    object=("lamp",), to=("yard",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=3.0, object=("lamp",)),
            "ev-move-2": event_card("ev-move-2", "move", when_sort=4.0,
                                    object=("lamp",), to=("harbor",)),
        })
        attributes, existences, anomalies = _fold_of(root)
    location = attributes[("location", "lamp")]
    assert location.resolution == RESOLUTION_DETERMINED
    assert location.value == "yard"
    assert "harbor" not in [c.value for c in location.candidates]
    kinds = [(a.kind, a.evidence.card_id) for a in anomalies]
    assert ("outside-existence-window", "ev-move-2") in kinds, kinds
    assert existences["lamp"].interval == (1.0, 3.0)


def check_axes_are_independent():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "owner": entity_card("owner"),
            "keeper": entity_card("keeper"),
            "office": entity_card("office", "faction"),
            "harbor": entity_card("harbor", "location"),
            "ev-give": event_card("ev-give", "transfer", when_sort=2.0,
                                  by=("office",), to=("owner",), object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=2.0,
                                  object=("lamp",), to=("harbor",)),
            "ev-keep": event_card("ev-keep", "custody", when_sort=3.0,
                                  by=("office",), to=("keeper",), object=("lamp",)),
        })
        attributes, _existences, _anomalies = _fold_of(root)
    assert attributes[("holder", "lamp")].value == "owner"
    assert attributes[("location", "lamp")].value == "harbor"
    assert attributes[("custodian", "lamp")].value == "keeper"
    for axis in ("holder", "custodian", "location"):
        assert attributes[(axis, "lamp")].resolution == RESOLUTION_DETERMINED
        assert attributes[(axis, "lamp")].status is Status.TRUE


# ---- 5. 十个验收场景与入口行为 --------------------------------------------

def check_s01_grey_harbor_reads_holder():
    state = load_world_state(GREY_HARBOR)
    holder = state.holder("tide-lamp")
    assert holder.resolution == RESOLUTION_DETERMINED, holder.resolution
    assert holder.status is Status.TRUE
    assert holder.value == "lin-wan", holder.value
    assert [e.card_id for e in holder.candidates[0].support] == ["ev-tide-transfer"]
    assert holder.candidates[0].support[0].kind is EvidenceKind.EVENT
    location = state.location("tide-lamp")
    assert location.resolution == RESOLUTION_DETERMINED
    assert location.value == "grey-harbor"
    assert [e.card_id for e in location.candidates[0].support] == ["ev-tide-move"]
    existence = state.existence("tide-lamp")
    assert existence.interval == (1.0, None)
    assert existence.created.status is Status.TRUE
    assert existence.ended.status is Status.UNKNOWN
    assert state.custodian("tide-lamp").resolution == RESOLUTION_NONE
    entity = state.entities["tide-lamp"]
    assert entity.source == "card"
    assert entity.type == "item"
    assert entity.rel == "entries/items/tide-lamp.md"
    assert len(entity.digest) == 64
    assert entity.card_status == "draft"


def check_s02_transfer_without_when_sort_is_not_certain():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer",
                                  by=("office",), to=("keeper",), object=("lamp",)),
        })
        holder = load_world_state(root).holder("lamp")
    assert holder.resolution == RESOLUTION_UNORDERED
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert [e.card_id for e in holder.unordered] == ["ev-give"]
    assert any("when_sort" in gap for gap in holder.gaps)


def check_s03_multi_recipient_is_not_one_fact():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a", "b"), object=("lamp",)),
        })
        holder = load_world_state(root).holder("lamp")
    assert holder.resolution == RESOLUTION_MULTI
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert [c.value for c in holder.candidates] == ["a", "b"]


def check_s04_same_instant_conflict_is_kept():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-1": event_card("ev-1", "transfer", when_sort=2.0,
                               by=("office",), to=("a",), object=("lamp",)),
            "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                               by=("office",), to=("b",), object=("lamp",)),
        })
        state = load_world_state(root)
    holder = state.holder("lamp")
    assert holder.resolution == RESOLUTION_CONFLICT
    assert holder.status is Status.BOTH
    assert holder.value is None
    assert {c.value for c in holder.candidates} == {"a", "b"}
    assert all(c.status is Status.BOTH for c in holder.candidates)
    assert state.same_instant_peers("ev-1") == ("ev-2",)


def check_s05_same_instant_move_and_transfer_are_separate():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "owner": entity_card("owner"),
            "office": entity_card("office", "faction"),
            "harbor": entity_card("harbor", "location"),
            "ev-give": event_card("ev-give", "transfer", when_sort=2.0,
                                  by=("office",), to=("owner",), object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=2.0,
                                  object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    assert state.holder("lamp").resolution == RESOLUTION_DETERMINED
    assert state.holder("lamp").value == "owner"
    assert state.location("lamp").resolution == RESOLUTION_DETERMINED
    assert state.location("lamp").value == "harbor"
    assert state.anomalies == ()


def check_s06_move_after_destroy_is_anomaly():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "yard": entity_card("yard", "location"),
            "harbor": entity_card("harbor", "location"),
            "ev-create": event_card("ev-create", "create", when_sort=1.0, object=("lamp",)),
            "ev-move-1": event_card("ev-move-1", "move", when_sort=2.0,
                                    object=("lamp",), to=("yard",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=3.0, object=("lamp",)),
            "ev-move-2": event_card("ev-move-2", "move", when_sort=4.0,
                                    object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    location = state.location("lamp")
    assert location.value == "yard"
    assert "harbor" not in [c.value for c in location.candidates]
    kinds = [(a.kind, a.evidence.card_id) for a in state.anomalies]
    assert ("outside-existence-window", "ev-move-2") in kinds, kinds
    existence = state.existence("lamp")
    assert existence.interval == (1.0, 3.0)
    assert existence.ended.status is Status.TRUE


def check_s07_assertion_only_keeps_source():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper", status="draft", extra="owns:\n- lamp"),
        })
        holder = load_world_state(root).holder("lamp")
    assert holder.resolution == RESOLUTION_ASSERTION
    assert holder.status is Status.TRUE
    assert holder.value == "keeper"
    ev = holder.candidates[0].support[0]
    assert ev.kind is EvidenceKind.ASSERTION
    assert ev.rel == "entries/keeper.md"
    assert ev.card_status == "draft"
    assert len(ev.digest) == 64
    assert any("断言" in gap for gap in holder.gaps)


def check_s08_holder_and_custodian_differ():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "owner": entity_card("owner"),
            "keeper": entity_card("keeper"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("owner",), object=("lamp",)),
            "ev-keep": event_card("ev-keep", "custody", when_sort=2.0,
                                  by=("office",), to=("keeper",), object=("lamp",)),
        })
        state = load_world_state(root)
    assert state.holder("lamp").value == "owner"
    assert state.custodian("lamp").value == "keeper"
    assert state.holder("lamp").resolution == RESOLUTION_DETERMINED
    assert state.custodian("lamp").resolution == RESOLUTION_DETERMINED


def check_s09_repeat_load_is_identical():
    first = load_world_state(GREY_HARBOR)
    second = load_world_state(GREY_HARBOR)
    assert first.to_json() == second.to_json()
    with tempfile.TemporaryDirectory() as tmp:
        copied = Path(tmp) / "copy"
        shutil.copytree(GREY_HARBOR, copied, ignore=shutil.ignore_patterns(".git"))
        third = load_world_state(copied)
    assert first.to_json() == third.to_json()


def check_s10_world_files_untouched():
    before = snapshot(GREY_HARBOR)
    state = load_world_state(GREY_HARBOR)
    for subject in sorted(state.entities):
        state.holder(subject)
        state.custodian(subject)
        state.location(subject)
        state.existence(subject)
    state.to_json()
    assert snapshot(GREY_HARBOR) == before
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        before_tmp = snapshot(root)
        load_world_state(root).to_json()
        assert snapshot(root) == before_tmp


def check_s06b_transform_does_not_inherit():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "lamp-2": entity_card("lamp-2", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "harbor": entity_card("harbor", "location"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a",), object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=1.0,
                                  object=("lamp",), to=("harbor",)),
            "ev-make": event_card("ev-make", "transform", when_sort=2.0,
                                  object=("lamp",), result=("lamp-2",)),
        })
        state = load_world_state(root)
    assert state.holder("lamp").value == "a"
    assert state.holder("lamp-2").resolution == RESOLUTION_NONE
    assert state.location("lamp-2").resolution == RESOLUTION_NONE
    assert state.existence("lamp-2").created.status is Status.TRUE
    assert state.existence("lamp").ended.status is Status.TRUE


def check_dangling_reference_is_reference_entity():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("ghost",), object=("lamp",)),
        })
        state = load_world_state(root)
    ghost = state.entities["ghost"]
    assert ghost.source == "reference"
    assert ghost.rel is None
    assert ghost.digest is None
    assert ghost.referenced_by == ("ev-give",)
    assert state.holder("lamp").value == "ghost"


def check_unreadable_and_issues_are_recorded():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "dup-1": entity_card("dup", "item"),
            "dup-2": entity_card("dup", "item"),
            "broken": "---\nid: broken\ntitle: [未闭合\n---\n\n正文\n",
        })
        state = load_world_state(root)
    rels = [u.rel for u in state.unreadable]
    assert "entries/broken.md" in rels, rels
    assert any("CA114" in issue for issue in state.issues), state.issues
    assert "broken" not in state.entities


def check_unknown_id_and_wrong_directory():
    state = load_world_state(GREY_HARBOR)
    for call in (state.holder, state.custodian, state.location, state.existence):
        try:
            call("no-such-id")
        except KeyError as e:
            assert "no-such-id" in str(e)
        else:
            raise AssertionError(f"{call.__name__} 对未知 id 没有抛 KeyError")
    with tempfile.TemporaryDirectory() as tmp:
        try:
            load_world_state(Path(tmp))
        except ValueError as e:
            assert "世界" in str(e)
        else:
            raise AssertionError("把空目录当世界加载没有抛 ValueError")


# ---- 6. 三把锁 ------------------------------------------------------------

FORBIDDEN_IMPORTS = {"judges", "canonlint", "classlint", "spine", "unified", "econ",
                     "serve", "re", "yaml", "subprocess"}
FORBIDDEN_CALLS = {"derive_state", "state_certainty", "final_acts_by_object",
                   "ordered_events", "derive_membership", "endpoint_boundaries",
                   "existence_windows"}
WRITE_ATTRS = {"write_text", "write_bytes", "writelines", "mkdir", "unlink", "rmdir",
               "rename", "touch", "chmod", "symlink_to", "copy", "copytree", "rmtree",
               "move", "replace"}
FORBIDDEN_TEXT = ("lin-wan", "tide-lamp", "tide-office", "grey-harbor", "ev-tide",
                  "灰港", "examples/")
ONE_X_FILES = [ROOT / "canonlint.py", ROOT / "serve.py", ROOT / "econ.py",
               ROOT / "ledger.py", ROOT / "classlint" / "classlint.py",
               *sorted((ROOT / "store").glob("*.py")),
               *sorted((ROOT / "judges").rglob("*.py")),
               *sorted((ROOT / "unified").glob("*.py")),
               *sorted((ROOT / "spine").glob("*.py"))]


def _imports(tree) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def _dependency_problems(path_name: str, text: str) -> list[str]:
    """一份源码里的依赖方向问题：禁用的模块、禁用的展示用派生状态（含直接导入）。"""
    tree = ast.parse(text)
    problems: list[str] = []
    for name in sorted(_imports(tree)):
        if name in FORBIDDEN_IMPORTS:
            problems.append(f"{path_name} 不得 import {name}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in FORBIDDEN_CALLS:
            problems.append(f"{path_name} 不得调用 {node.attr}（展示用派生状态）")
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if alias.name in FORBIDDEN_CALLS:
                    problems.append(f"{path_name} 不得 from {node.module} import "
                                    f"{alias.name}（展示用派生状态）")
    return problems


def check_dependency_direction_lock():
    problems: list[str] = []
    for path in sorted((ROOT / "simulation").glob("*.py")):
        problems.extend(_dependency_problems(path.name, path.read_text(encoding="utf-8")))
    for path in ONE_X_FILES:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if "simulation" in _imports(tree):
            problems.append(f"{path.relative_to(ROOT)} 不得 import simulation")
    assert not problems, "；".join(problems)


def check_lock_catches_direct_import_of_display_state():
    # 锁不能只认 `ledger.derive_state(...)`：直接导入同样要报出来
    problems = _dependency_problems("fake.py", "from ledger import derive_state\n")
    assert problems, "直接导入展示用派生状态时，依赖方向锁必须报出来"
    assert _dependency_problems("fake.py", "from ledger import event_view\n") == []


def check_read_only_lock():
    problems: list[str] = []
    for path in sorted((ROOT / "simulation").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in WRITE_ATTRS:
                problems.append(f"{path.name}: 出现写调用 .{node.attr}")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "open"):
                for arg in node.args[1:]:
                    if (isinstance(arg, ast.Constant) and isinstance(arg.value, str)
                            and any(c in arg.value for c in "wax+")):
                        problems.append(f"{path.name}: open() 带写模式 {arg.value!r}")
    assert not problems, "；".join(problems)


def check_no_hardcoded_fixture():
    problems: list[str] = []
    for path in sorted((ROOT / "simulation").glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for needle in FORBIDDEN_TEXT:
            if needle in text:
                problems.append(f"{path.name}: 出现 {needle!r}")
    assert not problems, "；".join(problems)


# ---- 7. 二次审计：S11–S17 与新守卫 ----------------------------------------

def check_s11_existence_conflict_does_not_release_window():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=1.0, object=("lamp",)),
            "ev-create": event_card("ev-create", "create", when_sort=2.0, object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=3.0,
                                  object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_EXISTENCE_CONFLICT, location.resolution
    # 自身证据无冲突 → 不是 Both（前置条件冲突不污染自身证据）
    assert location.status is Status.TRUE
    assert location.value is None
    assert location.existence_conflict is True
    # 证据仍在：移动事件保留为候选支持，只是不能成为确定结论
    assert [c.value for c in location.candidates] == ["harbor"]
    assert [e.card_id for e in location.candidates[0].support] == ["ev-move"]
    assert location.candidates[0].negation == ()
    ex = state.existence("lamp")
    assert ex.interval_conflict is True
    assert ex.interval == (None, None)


def check_s12_same_instant_create_and_destroy_blocks_transfer():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-create": event_card("ev-create", "create", when_sort=1.0, object=("lamp",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=1.0, object=("lamp",)),
            "ev-give": event_card("ev-give", "transfer", when_sort=2.0,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        state = load_world_state(root)
    holder = state.holder("lamp")
    assert holder.resolution == RESOLUTION_EXISTENCE_CONFLICT, holder.resolution
    assert holder.status is Status.TRUE
    assert holder.value is None
    assert state.existence("lamp").interval_conflict is True


def check_s13_transfer_without_actor_cannot_determine_holder():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  to=("a",), object=("lamp",)),
        })
        state = load_world_state(root)
    holder = state.holder("lamp")
    assert holder.resolution == RESOLUTION_INCOMPLETE, holder.resolution
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert [e.card_id for e in holder.incomplete] == ["ev-give"]
    # 原始事件与错误原因都保留
    entry = {e.card_id: e for e in state.timeline}["ev-give"]
    assert entry.structural_errors
    assert any("by" in reason for reason in entry.structural_errors), entry.structural_errors
    # 候选值只作为不可用证据留下，不作支持
    by_value = {c.value: c for c in holder.candidates}
    assert by_value["a"].support == ()
    assert [e.card_id for e in by_value["a"].incomplete] == ["ev-give"]


def check_s13b_incomplete_event_does_not_override_earlier_evidence():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-1": event_card("ev-1", "transfer", when_sort=1.0,
                               by=("office",), to=("a",), object=("lamp",)),
            # 更晚的移交缺执行者：不得无条件覆盖更早的有效证据
            "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                               to=("b",), object=("lamp",)),
        })
        holder = load_world_state(root).holder("lamp")
    by_value = {c.value: c for c in holder.candidates}
    assert holder.resolution == RESOLUTION_INCOMPLETE, holder.resolution
    # 自身证据仍由更早那笔有效移交支撑（未被覆盖）；残缺事件只阻塞结论
    assert holder.status is Status.TRUE
    assert holder.value is None
    assert [e.card_id for e in by_value["a"].support] == ["ev-1"]
    assert by_value["a"].negation == ()
    assert by_value["b"].support == ()
    assert [e.card_id for e in by_value["b"].incomplete] == ["ev-2"]


def check_s14_partially_broken_recipient_list_is_not_a_conclusion():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), object=("lamp",),
                                  extra="to:\n- a\n- 123"),
        })
        state = load_world_state(root)
    holder = state.holder("lamp")
    assert holder.resolution == RESOLUTION_INCOMPLETE, holder.resolution
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    by_value = {c.value: c for c in holder.candidates}
    assert by_value["a"].support == ()
    assert [e.card_id for e in by_value["a"].incomplete] == ["ev-give"]
    entry = {e.card_id: e for e in state.timeline}["ev-give"]
    assert any("to" in reason for reason in entry.structural_errors), entry.structural_errors


def check_s15_conflict_with_assertion_has_correct_evidence_lists():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "jia": entity_card("jia", extra="owns:\n- lamp"),
            "yi": entity_card("yi"),
            "office": entity_card("office", "faction"),
            "ev-1": event_card("ev-1", "transfer", when_sort=2.0,
                               by=("office",), to=("jia",), object=("lamp",)),
            "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                               by=("office",), to=("yi",), object=("lamp",)),
        })
        holder = load_world_state(root).holder("lamp")
    by_value = {c.value: c for c in holder.candidates}
    # 逐条核验证据来源，不只看最终的 Both
    assert {e.card_id for e in by_value["jia"].support} == {"ev-1", "jia"}
    assert {e.card_id for e in by_value["jia"].negation} == {"ev-2"}
    assert {e.card_id for e in by_value["yi"].support} == {"ev-2"}
    assert {e.card_id for e in by_value["yi"].negation} == {"ev-1", "jia"}
    # 同一份证据不得同时出现在同一候选的支持与否定里
    for candidate in holder.candidates:
        support = {(e.kind.value, e.card_id, e.source_field) for e in candidate.support}
        negation = {(e.kind.value, e.card_id, e.source_field) for e in candidate.negation}
        assert not (support & negation), (candidate.value, support & negation)


def check_s16_duplicate_event_id_is_isolated():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-dup-1": event_card("ev-dup", "transfer", when_sort=1.0,
                                   by=("office",), to=("a",), object=("lamp",)),
            "ev-dup-2": event_card("ev-dup", "transfer", when_sort=1.0,
                                   by=("office",), to=("a",), object=("lamp",)),
        })
        state = load_world_state(root)
    holder = state.holder("lamp")
    assert holder.resolution == RESOLUTION_IDENTITY_CONFLICT, holder.resolution
    assert holder.status is Status.UNKNOWN
    assert holder.value is None
    assert len(holder.identity_conflict) == 2
    # 双方来源都保留，且都标出身份冲突
    dups = [e for e in state.timeline if e.card_id == "ev-dup"]
    assert len(dups) == 2
    assert {e.rel for e in dups} == {"entries/ev-dup-1.md", "entries/ev-dup-2.md"}
    assert all(e.identity_conflict for e in dups)
    kinds = [(a.kind, a.subject) for a in state.anomalies]
    assert ("duplicate-identity", "ev-dup") in kinds, kinds
    assert any("CA114" in issue for issue in state.issues), state.issues


def check_s17_same_instant_storage_is_linear():
    def measure(n: int) -> int:
        with tempfile.TemporaryDirectory() as tmp:
            files = {"harbor": entity_card("harbor", "location")}
            for i in range(n):
                files[f"obj-{i}"] = entity_card(f"obj-{i}", "item")
                files[f"ev-{i:04d}"] = event_card(f"ev-{i:04d}", "move", when_sort=5.0,
                                                  object=(f"obj-{i}",), to=("harbor",))
            state = load_world_state(make_world(Path(tmp), files))
        # 事件上不存同伴清单，只存同刻事件数
        assert all("same_instant" not in e.to_dict() for e in state.timeline)
        assert all(e.instant_size == n for e in state.timeline)
        assert len(state.same_instant_peers("ev-0000")) == n - 1
        return len(state.to_json())

    small = measure(50)
    large = measure(200)
    ratio = large / small
    # 线性增长约 4 倍；旧的同伴清单设计约 16 倍
    assert ratio < 6, ratio


def check_structural_errors_reuse_required_legs():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-missing": event_card("ev-missing", "transfer", when_sort=1.0,
                                     by=("office",), to=("a",), object=("lamp",),
                                     extra=""),
            "ev-empty": event_card("ev-empty", "custody", when_sort=2.0,
                                   by=("office",), object=("lamp",), extra="to: []"),
            "ev-bad": event_card("ev-bad", "move", when_sort=3.0, object=("lamp",),
                                 extra="to:\n- a\n- 123"),
            "ev-ok": event_card("ev-ok", "move", when_sort=4.0,
                                object=("lamp",), to=("a",)),
        })
        timeline = _timeline_of(root)
    by_id = {e.card_id: e for e in timeline}
    assert by_id["ev-missing"].structural_errors == ()
    assert any("to" in reason for reason in by_id["ev-empty"].structural_errors)
    assert any("to" in reason for reason in by_id["ev-bad"].structural_errors)
    assert by_id["ev-ok"].structural_errors == ()


def check_incomplete_endpoint_blocks_dependent_attribute():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "ev-create": event_card("ev-create", "create", when_sort=1.0, object=("lamp",)),
            # 销毁事件的客体腿部分损坏：不能关窗，也不能让依赖它的移动变成确定结论
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=2.0,
                                     extra="object:\n- lamp\n- 123"),
            "ev-move": event_card("ev-move", "move", when_sort=3.0,
                                  object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    ex = state.existence("lamp")
    assert [e.card_id for e in ex.blocked] == ["ev-destroy"]
    assert ex.interval == (1.0, None)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_EXISTENCE_INCOMPLETE, location.resolution
    assert location.status is Status.TRUE
    assert location.value is None


# ---- 8. 三次裁决：S18–S20 ------------------------------------------------

def check_s18_unordered_endpoint_blocks_move():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            # 销毁缺 when_sort：它可能发生在移动之前或之后，合法性无法判断
            "ev-destroy": event_card("ev-destroy", "destroy", object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=2.0,
                                  object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    ex = state.existence("lamp")
    assert [e.card_id for e in ex.unordered] == ["ev-destroy"]
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_EXISTENCE_UNORDERED, location.resolution
    assert location.value is None
    assert location.existence_unordered is True
    # 候选证据保留，自身证据不被污染
    assert [c.value for c in location.candidates] == ["harbor"]
    assert [e.card_id for e in location.candidates[0].support] == ["ev-move"]
    assert location.candidates[0].negation == ()
    assert location.status is Status.TRUE


def check_s19_existence_conflict_does_not_pollute_own_evidence():
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "jia": entity_card("jia", extra="owns:\n- lamp"),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=1.0, object=("lamp",)),
            "ev-create": event_card("ev-create", "create", when_sort=2.0, object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=3.0,
                                  object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_EXISTENCE_CONFLICT
    assert location.value is None
    assert location.existence_conflict is True
    # 自身证据：只有移动事件的支持，没有被注入任何否定
    assert [c.value for c in location.candidates] == ["harbor"]
    assert [e.card_id for e in location.candidates[0].support] == ["ev-move"]
    assert location.candidates[0].negation == ()
    assert location.candidates[0].superseded == ()
    assert location.status is Status.TRUE
    # 持有轴同理：断言支持、无否定，但结论仍被存在冲突阻塞
    holder = state.holder("lamp")
    assert holder.resolution == RESOLUTION_EXISTENCE_CONFLICT
    assert holder.value is None
    assert [e.card_id for e in holder.candidates[0].support] == ["jia"]
    assert holder.candidates[0].negation == ()
    assert holder.status is Status.TRUE


def _s20_world(tmp: Path, *, unordered_endpoint: bool, unordered_move: bool,
               broken_move: bool) -> Path:
    files = {
        "lamp": entity_card("lamp", "item"),
        "harbor": entity_card("harbor", "location"),
        "ev-move-ok": event_card("ev-move-ok", "move", when_sort=2.0,
                                 object=("lamp",), to=("harbor",)),
    }
    files["ev-destroy"] = (event_card("ev-destroy", "destroy", object=("lamp",))
                           if unordered_endpoint
                           else event_card("ev-destroy", "destroy", when_sort=5.0,
                                           object=("lamp",)))
    if unordered_move:
        files["ev-move-nosort"] = event_card("ev-move-nosort", "move",
                                             object=("lamp",), to=("harbor",))
    if broken_move:
        files["ev-move-broken"] = event_card("ev-move-broken", "move", when_sort=3.0,
                                             object=("lamp",),
                                             extra="to:\n- harbor\n- 123")
    return make_world(tmp, files)


def check_s20_multiple_blockers_are_listed_and_removable():
    with tempfile.TemporaryDirectory() as tmp:
        location = load_world_state(_s20_world(
            Path(tmp), unordered_endpoint=True, unordered_move=True,
            broken_move=True)).location("lamp")
    assert set(location.blocked_by) == {RESOLUTION_EXISTENCE_UNORDERED,
                                        RESOLUTION_UNORDERED,
                                        RESOLUTION_INCOMPLETE}, location.blocked_by
    assert location.resolution == RESOLUTION_EXISTENCE_UNORDERED
    assert location.value is None
    # 逐项解除：每去掉一个阻塞原因，blocked_by 少一项，优先级跟着重算
    with tempfile.TemporaryDirectory() as tmp:
        location = load_world_state(_s20_world(
            Path(tmp), unordered_endpoint=True, unordered_move=True,
            broken_move=False)).location("lamp")
    assert set(location.blocked_by) == {RESOLUTION_EXISTENCE_UNORDERED,
                                        RESOLUTION_UNORDERED}
    assert location.resolution == RESOLUTION_EXISTENCE_UNORDERED
    with tempfile.TemporaryDirectory() as tmp:
        location = load_world_state(_s20_world(
            Path(tmp), unordered_endpoint=True, unordered_move=False,
            broken_move=False)).location("lamp")
    assert location.blocked_by == (RESOLUTION_EXISTENCE_UNORDERED,)
    assert location.resolution == RESOLUTION_EXISTENCE_UNORDERED
    with tempfile.TemporaryDirectory() as tmp:
        location = load_world_state(_s20_world(
            Path(tmp), unordered_endpoint=False, unordered_move=False,
            broken_move=False)).location("lamp")
    assert location.blocked_by == ()
    assert location.resolution == RESOLUTION_DETERMINED
    assert location.value == "harbor"
    assert location.status is Status.TRUE


# ---- 9. 四次审计：P1-1 / P2-2 / P2-3 / P2-4 / P2-5 / P3 --------------------

def check_scalar_object_leg_does_not_escape():
    """P1-1：object 写成标量时，残缺事件不能从折叠里蒸发。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "yard": entity_card("yard", "location"),
            "harbor": entity_card("harbor", "location"),
            "ev-1": event_card("ev-1", "move", when_sort=1.0, object=("lamp",), to=("yard",)),
            # 漏了方括号：object: lamp
            "ev-2": event_card("ev-2", "move", when_sort=2.0, to=("harbor",),
                               extra="object: lamp"),
        })
        state = load_world_state(root)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_INCOMPLETE, location.resolution
    assert location.value is None
    assert [e.card_id for e in location.incomplete] == ["ev-2"]
    by_value = {c.value: c for c in location.candidates}
    # 更早的有效证据仍在；残缺事件声称的受方也留痕
    assert [e.card_id for e in by_value["yard"].support] == ["ev-1"]
    assert [e.card_id for e in by_value["harbor"].incomplete] == ["ev-2"]
    assert location.status is Status.TRUE


def check_scalar_object_destroy_does_not_close_window_silently():
    """P1-1：标量 object 的 destroy 不能静默不关窗，也不能让后续移动变成确定结论。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=2.0,
                                     extra="object: lamp"),
            "ev-move": event_card("ev-move", "move", when_sort=3.0,
                                  object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    ex = state.existence("lamp")
    assert [e.card_id for e in ex.blocked] == ["ev-destroy"]
    assert ex.interval == (None, None)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_EXISTENCE_INCOMPLETE, location.resolution
    assert location.value is None


def check_unattributable_incomplete_event_is_recorded():
    """P1-1 边界：完全提不出客体 id 的残缺事件至少记一条全局异常。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "ev-move": event_card("ev-move", "move", when_sort=1.0,
                                  object=("lamp",), to=("harbor",)),
            # object 是数字：提不出任何 id
            "ev-broken": event_card("ev-broken", "move", when_sort=2.0, to=("harbor",),
                                    extra="object: 123"),
        })
        state = load_world_state(root)
    kinds = [(a.kind, a.subject) for a in state.anomalies]
    assert ("unattributable-event", "ev-broken") in kinds, kinds
    # 有效事件照常给结论
    assert state.location("lamp").resolution == RESOLUTION_DETERMINED


def check_blocked_by_includes_conflict_and_multi_candidate():
    """P2-2：blocked_by 必须包含 conflict 与 multi-candidate，顺序与优先级对齐。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "yard": entity_card("yard", "location"),
            "ev-1": event_card("ev-1", "move", when_sort=2.0, object=("lamp",), to=("harbor",)),
            "ev-2": event_card("ev-2", "move", when_sort=2.0, object=("lamp",), to=("yard",)),
            # 未定序端点：再叠一层阻塞
            "ev-destroy": event_card("ev-destroy", "destroy", object=("lamp",)),
        })
        location = load_world_state(root).location("lamp")
    assert location.resolution == RESOLUTION_CONFLICT
    assert location.value is None
    assert location.blocked_by[0] == RESOLUTION_CONFLICT
    # 全部阻塞原因都在：自身证据冲突 + 前置条件未定序 + 多候选
    assert set(location.blocked_by) == {RESOLUTION_CONFLICT, RESOLUTION_EXISTENCE_UNORDERED,
                                        RESOLUTION_MULTI}

    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "yard": entity_card("yard", "location"),
            "ev-1": event_card("ev-1", "move", when_sort=2.0,
                               object=("lamp",), to=("harbor", "yard")),
        })
        location = load_world_state(root).location("lamp")
    assert location.resolution == RESOLUTION_MULTI
    assert location.value is None
    assert location.blocked_by == (RESOLUTION_MULTI,)


def check_unusable_only_candidate_gets_no_negation():
    """P2-3：只出现在不可用桶里的候选不得被更早的有效流水否定。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "yard": entity_card("yard", "location"),
            "harbor": entity_card("harbor", "location"),
            "ev-1": event_card("ev-1", "move", when_sort=1.0, object=("lamp",), to=("yard",)),
            # 缺 when_sort：可能更晚，也可能更早
            "ev-2": event_card("ev-2", "move", object=("lamp",), to=("harbor",)),
        })
        location = load_world_state(root).location("lamp")
    by_value = {c.value: c for c in location.candidates}
    assert by_value["harbor"].support == ()
    assert [e.card_id for e in by_value["harbor"].unorderable] == ["ev-2"]
    assert by_value["harbor"].negation == ()
    assert by_value["harbor"].status is Status.UNKNOWN


def check_invalid_when_sort_lands_in_unordered_bucket():
    """P2-4：when_sort 写坏 → 属性层进 unordered，不是 incomplete。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "yard": entity_card("yard", "location"),
            "harbor": entity_card("harbor", "location"),
            "ev-1": event_card("ev-1", "move", when_sort=1.0, object=("lamp",), to=("yard",)),
            "ev-2": event_card("ev-2", "move", object=("lamp",), to=("harbor",),
                               extra_sort="when_sort: abc"),
        })
        state = load_world_state(root)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_UNORDERED, location.resolution
    assert location.incomplete == ()
    assert [e.card_id for e in location.unordered] == ["ev-2"]
    by_value = {c.value: c for c in location.candidates}
    assert [e.card_id for e in by_value["harbor"].unorderable] == ["ev-2"]
    assert by_value["harbor"].incomplete == ()
    entry = {e.card_id: e for e in state.timeline}["ev-2"]
    assert entry.ordering is Ordering.UNORDERABLE
    assert entry.structural_errors == ()


def check_display_when_shape_error_does_not_block_folding():
    """P2-5：when 只是展示刻度；它的形状错不阻断 when_sort 有效的折叠。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            # when 不加引号 → YAML 解成 datetime.date
            "ev-create": event_card("ev-create", "create", when_sort=1.0, when="2026-01-01",
                                    object=("lamp",)),
            "ev-move": event_card("ev-move", "move", when_sort=2.0, when="2026-01-02",
                                  object=("lamp",), to=("harbor",)),
            "ev-destroy": event_card("ev-destroy", "destroy", when_sort=3.0, when="2026-01-03",
                                     object=("lamp",)),
        })
        state = load_world_state(root)
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_DETERMINED, location.resolution
    assert location.value == "harbor"
    ex = state.existence("lamp")
    assert ex.interval == (1.0, 3.0)
    assert ex.blocked == ()
    # 形状错仍留在时间线上供追踪
    entry = {e.card_id: e for e in state.timeline}["ev-move"]
    assert entry.shape_errors
    assert entry.structural_errors == ()


def check_non_required_leg_shape_error_does_not_block():
    """P2-5：非必填腿（如 transfer 的 from）形状错不阻断折叠。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0, by=("office",),
                                  to=("a",), object=("lamp",), extra="from: 123"),
        })
        holder = load_world_state(root).holder("lamp")
    assert holder.resolution == RESOLUTION_DETERMINED, holder.resolution
    assert holder.value == "a"


def check_leg_id_format_is_validated():
    """P3：腿里的 id 不符合协议格式 → 残缺，不折成定论。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "ev-bad": event_card("ev-bad", "move", when_sort=1.0, object=("lamp",),
                                 extra='to:\n- "Bad_ID"'),
            "ev-empty": event_card("ev-empty", "move", when_sort=2.0, object=("lamp",),
                                   extra='to:\n- ""'),
        })
        location = load_world_state(root).location("lamp")
    assert location.resolution == RESOLUTION_INCOMPLETE, location.resolution
    assert location.value is None
    assert len(location.incomplete) == 2


def check_cross_type_duplicate_id_is_identity_conflict():
    """P3：实体卡与事件卡撞同一个 id 也算身份冲突。"""
    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "harbor": entity_card("harbor", "location"),
            "dup-entity": entity_card("ev-dup", "item"),
            "dup-event": event_card("ev-dup", "move", when_sort=1.0,
                                    object=("lamp",), to=("harbor",)),
        })
        state = load_world_state(root)
    entry = {e.card_id: e for e in state.timeline}["ev-dup"]
    assert entry.identity_conflict is True
    location = state.location("lamp")
    assert location.resolution == RESOLUTION_IDENTITY_CONFLICT, location.resolution
    assert location.value is None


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
    ("流水给出唯一结论 → determined", check_holder_from_flow_is_determined),
    ("被更晚流水覆盖的旧值 → 候选 False，证据留在 superseded", check_superseded_holder_is_false),
    ("同刻两笔同值移交 → 一个候选，不判冲突", check_same_value_same_instant_is_one_candidate),
    ("同刻两笔不同值移交 → Both，不按 id 裁决", check_conflicting_same_instant_is_both),
    ("单事件多值受方 → 候选全留，Unknown", check_multi_recipient_keeps_candidates),
    ("缺 when_sort 的移交 → unordered，不算确定", check_unorderable_transfer_is_not_certain),
    ("只有作者断言 → assertion-only，证据性质保留", check_assertion_only_is_kept_with_its_nature),
    ("断言与流水打架 → 双方 Both", check_assertion_vs_flow_is_both),
    ("断言互搏 → 双方 Both", check_assertion_clash_is_both),
    ("断言 + 未定序事件 → 仍是 unordered", check_unordered_plus_assertion_stays_unordered),
    ("空 / 缺受方腿 → 不进证据，事件仍留时间线", check_empty_recipient_leg_is_not_evidence),
    ("存在窗口外的事件 → 异常，不作有效状态", check_out_of_window_event_is_anomaly),
    ("持有 / 保管 / 位置三个属性各自独立", check_axes_are_independent),
    ("S01 正常灰港：林晚持有潮汐灯", check_s01_grey_harbor_reads_holder),
    ("S02 移交缺排序时间：持有人不确定", check_s02_transfer_without_when_sort_is_not_certain),
    ("S03 同一事件多个受方：保留候选", check_s03_multi_recipient_is_not_one_fact),
    ("S04 同刻冲突移交：保留冲突，不按 id 裁决", check_s04_same_instant_conflict_is_kept),
    ("S05 同刻移动与移交：两个属性分别处理", check_s05_same_instant_move_and_transfer_are_separate),
    ("S06 销毁后再次移动：保留异常，不作有效状态", check_s06_move_after_destroy_is_anomaly),
    ("S07 只有作者断言：保留来源与证据性质", check_s07_assertion_only_keeps_source),
    ("S08 持有者与保管者不同：两种关系分开", check_s08_holder_and_custodian_differ),
    ("S09 重复加载与换目录加载：结果一致", check_s09_repeat_load_is_identical),
    ("S10 完成整个读取：世界文件不变", check_s10_world_files_untouched),
    ("transform 的新身份不继承持有与位置", check_s06b_transform_does_not_inherit),
    ("悬空 id 记为仅引用实体，属性照常给候选", check_dangling_reference_is_reference_entity),
    ("解析失败的卡与重复 id 记入 unreadable / issues", check_unreadable_and_issues_are_recorded),
    ("未知 id 抛 KeyError，非世界目录抛 ValueError", check_unknown_id_and_wrong_directory),
    ("依赖方向锁：simulation 不碰判定层，1.x 不碰 simulation", check_dependency_direction_lock),
    ("依赖方向锁也抓直接导入的展示用派生状态", check_lock_catches_direct_import_of_display_state),
    ("S11 先销毁后创造再移动：存在冲突不释放移动限制", check_s11_existence_conflict_does_not_release_window),
    ("S12 同刻创造与销毁后移交：不能无条件确定", check_s12_same_instant_create_and_destroy_blocks_transfer),
    ("S13 移交缺执行者：保留残缺记录，不产生确定持有人", check_s13_transfer_without_actor_cannot_determine_holder),
    ("S13b 残缺事件不覆盖更早的有效证据", check_s13b_incomplete_event_does_not_override_earlier_evidence),
    ("S14 接收方列表部分损坏：不得只取剩余合法值", check_s14_partially_broken_recipient_list_is_not_a_conclusion),
    ("S15 同刻冲突叠加持有断言：逐条核验证据来源", check_s15_conflict_with_assertion_has_correct_evidence_lists),
    ("S16 相同事件 ID 出现两次：身份冲突不静默进入状态", check_s16_duplicate_event_id_is_isolated),
    ("S17 大量同刻事件：存储规模不平方增长", check_s17_same_instant_storage_is_linear),
    ("结构残缺复用 ledger 的必填腿定义", check_structural_errors_reuse_required_legs),
    ("残缺的端点事件不产生边界，且限制依赖它的结论", check_incomplete_endpoint_blocks_dependent_attribute),
    ("S18 未定序销毁影响移动：保守阻塞，候选证据保留", check_s18_unordered_endpoint_blocks_move),
    ("S19 存在冲突不污染属性自身证据", check_s19_existence_conflict_does_not_pollute_own_evidence),
    ("S20 多种阻塞原因同时存在，逐项解除", check_s20_multiple_blockers_are_listed_and_removable),
    ("P1-1 标量 object 的 move 不再蒸发", check_scalar_object_leg_does_not_escape),
    ("P1-1 标量 object 的 destroy 不再静默不关窗", check_scalar_object_destroy_does_not_close_window_silently),
    ("P1-1 提不出客体 id 的残缺事件记全局异常", check_unattributable_incomplete_event_is_recorded),
    ("P2-2 blocked_by 含 conflict 与 multi-candidate", check_blocked_by_includes_conflict_and_multi_candidate),
    ("P2-3 只在不可用桶里的候选不被否定", check_unusable_only_candidate_gets_no_negation),
    ("P2-4 when_sort 写坏落进 unordered 桶", check_invalid_when_sort_lands_in_unordered_bucket),
    ("P2-5 when 形状错不阻断折叠", check_display_when_shape_error_does_not_block_folding),
    ("P2-5 非必填腿形状错不阻断折叠", check_non_required_leg_shape_error_does_not_block),
    ("P3 腿里的 id 格式不合法 → 残缺", check_leg_id_format_is_validated),
    ("P3 跨卡片类型撞 id 也算身份冲突", check_cross_type_duplicate_id_is_identity_conflict),
    ("只读锁：没有写文件调用", check_read_only_lock),
    ("无硬编码锁：实现里没有灰港的 id 与 examples 路径", check_no_hardcoded_fixture),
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
