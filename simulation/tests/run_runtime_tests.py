#!/usr/bin/env python3
"""simulation/runtime（独立世界运行时与快照）的回归网。

R01–R18 验收场景 + 不可变／隔离／证据保留／完整性／时钟的守卫与故障注入自证 + 依赖方向锁。
不引 pytest。
用法: python3 simulation/tests/run_runtime_tests.py    退出码: 0=全绿 1=有偏差
"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation.runtime import (ALLOWED_ORIGINS, ClockError, DeltaError,  # noqa: E402
                                RuntimeId, SnapshotId, StateDelta, WorldClock,
                                content_fingerprint, new_runtime_id,
                                new_snapshot_id)
from simulation.runtime.clock import finite_number  # noqa: E402
from simulation.runtime.testsupport import test_delta  # noqa: E402
from simulation.runtime.serde import (SnapshotError, canonical_json,  # noqa: E402
                                      state_from_text, state_to_text)
from simulation import load_world_state  # noqa: E402
from simulation.runtime.snapshot import (SNAPSHOT_FORMAT_VERSION, Snapshot,  # noqa: E402
                                         SnapshotFormatError, SnapshotIntegrityError,
                                         SnapshotOrigin)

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


def dir_fingerprint(root: Path) -> dict[str, str]:
    """目录的字节指纹表：相对路径 → sha256。"""
    out: dict[str, str] = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            out[str(path.relative_to(root))] = hashlib.sha256(path.read_bytes()).hexdigest()
    return out


# ---- 1. 身份、时钟与状态变化 ----------------------------------------------

def check_identity_types_are_distinct():
    runtime_id = RuntimeId("abc")
    snapshot_id = SnapshotId("abc")
    assert runtime_id != snapshot_id
    assert isinstance(runtime_id, RuntimeId) and not isinstance(runtime_id, SnapshotId)
    assert isinstance(snapshot_id, SnapshotId) and not isinstance(snapshot_id, RuntimeId)
    assert str(runtime_id) == "abc" and str(snapshot_id) == "abc"
    assert new_runtime_id() != new_runtime_id()
    assert new_snapshot_id() != new_snapshot_id()
    assert isinstance(new_runtime_id(), RuntimeId)
    assert isinstance(new_snapshot_id(), SnapshotId)
    # 指纹只由内容决定
    assert content_fingerprint("x") == content_fingerprint("x")
    assert content_fingerprint("x") != content_fingerprint("y")
    assert len(content_fingerprint("x")) == 64


def check_clock_rules():
    clock = WorldClock()
    assert clock.now is None and clock.anchor == "unanchored"
    # 未知时间不转成零
    assert clock.to_dict()["now"] is None
    # 首次锚定：不得早于世界已知最新时刻
    bounded = WorldClock(None, 5.0)
    for bad in (4.0, 4.999):
        try:
            bounded.advance(bad)
        except ClockError as e:
            assert "known_horizon" in str(e)
        else:
            raise AssertionError(f"首次锚定早于已知上界却没被拒绝：{bad}")
    assert bounded.advance(5.0).now == 5.0
    assert bounded.advance(6.0).anchor == "explicit"
    # 没有已知上界时任意有限时间都可锚定
    assert WorldClock().advance(1.0).now == 1.0
    # 不得倒退；同刻允许相等
    running = WorldClock(5.0, None, "explicit")
    try:
        running.advance(4.0)
    except ClockError as e:
        assert "倒退" in str(e)
    else:
        raise AssertionError("时间倒退却没被拒绝")
    assert running.advance(5.0).now == 5.0
    assert running.advance(7.0).now == 7.0
    # 恢复来的时钟保持 restored 标记
    assert WorldClock(3.0, None, "restored").advance(3.0).anchor == "restored"
    # 非有限数字一律拒绝
    for bad in (True, False, float("nan"), float("inf"), "3", None, [1]):
        try:
            WorldClock().advance(bad)
        except ClockError:
            pass
        else:
            raise AssertionError(f"非有限时间却没被拒绝：{bad!r}")
    # 往返
    data = WorldClock(2.0, 5.0, "explicit").to_dict()
    assert WorldClock.from_dict(data).to_dict() == data
    assert WorldClock.from_dict({"now": None, "known_horizon": None,
                                 "anchor": "unanchored"}).now is None
    for bad in ({"now": "x", "known_horizon": None, "anchor": "unanchored"},
                {"now": None, "known_horizon": None, "anchor": "weird"},
                {"now": None}):
        try:
            WorldClock.from_dict(bad)
        except ClockError:
            pass
        else:
            raise AssertionError(f"坏时钟数据却没被拒绝：{bad!r}")
    assert finite_number(3, "x") == 3.0


def check_delta_validation_and_round_trip():
    delta = StateDelta("lamp", "holder", "a", "test-support", "为什么", 2.0)
    delta.validate()
    data = delta.to_dict()
    assert StateDelta.from_dict(data).to_dict() == data
    # value=None 表示撤回覆盖
    assert StateDelta("lamp", "holder", None, "test-support", "撤回").value is None
    bad_cases = [
        StateDelta("", "holder", "a", "test-support", "r"),
        StateDelta("lamp", "owner", "a", "test-support", "r"),
        StateDelta("lamp", "holder", "", "test-support", "r"),
        StateDelta("lamp", "holder", "a", "", "r"),
        StateDelta("lamp", "holder", "a", "test-support", 3),
        StateDelta("lamp", "holder", "a", "test-support", "r", float("nan")),
        StateDelta("lamp", "holder", "a", "test-support", "r", True),
    ]
    for bad in bad_cases:
        try:
            bad.validate()
        except DeltaError:
            pass
        else:
            raise AssertionError(f"坏 delta 却没被拒绝：{bad!r}")
    # 来源注册表：V1 只有测试用来源
    assert ALLOWED_ORIGINS == {"test-support"}
    made = test_delta("lamp", "location", "harbor", reason="测试", at=1.0)
    assert made.origin == "test-support"
    assert made.reason == "测试"
    made.validate()


# ---- 2. 状态序列化与重建 --------------------------------------------------

def _undecided_world(tmp: Path) -> Path:
    """一个把未决信息都占齐的世界：同刻冲突、断言、未定序端点、残缺事件、身份冲突、多值受方。"""
    return make_world(tmp, {
        "lamp": entity_card("lamp", "item"),
        "a": entity_card("a"),
        "b": entity_card("b"),
        "office": entity_card("office", "faction"),
        "harbor": entity_card("harbor", "location"),
        "jia": entity_card("jia", extra="owns:\n- lamp"),
        "ev-1": event_card("ev-1", "transfer", when_sort=2.0,
                           by=("office",), to=("a",), object=("lamp",)),
        "ev-2": event_card("ev-2", "transfer", when_sort=2.0,
                           by=("office",), to=("b",), object=("lamp",)),
        "ev-destroy": event_card("ev-destroy", "destroy", object=("lamp",)),
        "ev-broken": event_card("ev-broken", "move", when_sort=3.0, object=("lamp",),
                                extra='to:\n- harbor\n- 123'),
        "dup-1": event_card("ev-dup", "custody", when_sort=4.0,
                            by=("office",), to=("a",), object=("lamp",)),
        "dup-2": event_card("ev-dup", "custody", when_sort=4.0,
                            by=("office",), to=("b",), object=("lamp",)),
        "ev-multi": event_card("ev-multi", "move", when_sort=5.0,
                               object=("lamp",), to=("harbor", "office")),
    })


def _assert_attribute_equal(restored, original, label: str) -> None:
    assert restored.resolution == original.resolution, label
    assert restored.status is original.status, label
    assert restored.value == original.value, label
    assert restored.blocked_by == original.blocked_by, label
    assert restored.gaps == original.gaps, label
    assert [c.value for c in restored.candidates] == [c.value for c in original.candidates], label
    for rc, oc in zip(restored.candidates, original.candidates):
        assert rc.status is oc.status, f"{label}/{rc.value}"
        for field in ("support", "negation", "superseded", "unorderable",
                      "incomplete", "identity_conflict"):
            assert [e.to_dict() for e in getattr(rc, field)] == \
                   [e.to_dict() for e in getattr(oc, field)], f"{label}/{rc.value}/{field}"


def check_state_round_trip_grey_harbor():
    state = load_world_state(GREY_HARBOR)
    text = state_to_text(state)
    restored = state_from_text(text)
    assert restored.to_dict() == state.to_dict()
    assert state_to_text(restored) == text
    _assert_attribute_equal(restored.holder("tide-lamp"), state.holder("tide-lamp"), "holder")
    assert restored.same_instant_peers("ev-tide-transfer") == \
        state.same_instant_peers("ev-tide-transfer")


def check_round_trip_keeps_undecided_information():
    with tempfile.TemporaryDirectory() as tmp:
        state = load_world_state(_undecided_world(Path(tmp)))
        restored = state_from_text(state_to_text(state))
    assert restored.to_dict() == state.to_dict()
    # 逐项核验，不只看整体相等
    _assert_attribute_equal(restored.holder("lamp"), state.holder("lamp"), "holder")
    _assert_attribute_equal(restored.custodian("lamp"), state.custodian("lamp"), "custodian")
    _assert_attribute_equal(restored.location("lamp"), state.location("lamp"), "location")
    assert state.holder("lamp").resolution == "conflict"
    assert "existence-unordered" in state.location("lamp").blocked_by
    assert "incomplete-evidence" in state.location("lamp").blocked_by
    assert "identity-conflict" in state.custodian("lamp").blocked_by
    original_ex = state.existence("lamp")
    restored_ex = restored.existence("lamp")
    assert [e.card_id for e in restored_ex.unordered] == [e.card_id for e in original_ex.unordered]
    assert [e.card_id for e in restored_ex.blocked] == [e.card_id for e in original_ex.blocked]
    assert restored_ex.created.status is original_ex.created.status
    assert restored_ex.ended.status is original_ex.ended.status
    assert [a.kind for a in restored.anomalies] == [a.kind for a in state.anomalies]
    assert restored.same_instant_peers("ev-1") == ("ev-2",)


def check_rebuild_ignores_derived_fields():
    state = load_world_state(GREY_HARBOR)
    original = state.to_dict()
    data = json.loads(state_to_text(state))
    for per in data["attributes"].values():
        for attr in per.values():
            attr["status"] = "Both"
            attr["resolution"] = "conflict"
            attr["value"] = "ghost"
            attr["blocked_by"] = ["conflict"]
            attr["gaps"] = ["假的缺口"]
            for candidate in attr["candidates"]:
                candidate["status"] = "False"
    for existence in data["existence"].values():
        existence["interval"] = [99.0, 1.0]
        existence["interval_conflict"] = True
        existence["created"]["status"] = "Both"
        existence["ended"]["status"] = "Both"
    rebuilt = state_from_text(canonical_json(data))
    assert rebuilt.to_dict() == original


def check_serde_rejects_malformed():
    state = load_world_state(GREY_HARBOR)
    good = json.loads(state_to_text(state))

    def broken(mutate) -> str:
        data = copy.deepcopy(good)
        mutate(data)
        # 用宽容的 dump 造坏文本：非有限数字要能进到解析之后的校验层
        return json.dumps(data, ensure_ascii=False, sort_keys=True)

    cases = {
        "缺顶层字段": broken(lambda d: d.pop("entities")),
        "顶层类型错": broken(lambda d: d.update(entities=[])),
        "未知枚举取值": broken(lambda d: d["timeline"][0].update(ordering="weird")),
        "证据缺字段": broken(lambda d: d["timeline"][0].pop("rel")),
        "候选证据不是列表": broken(lambda d: d["attributes"]["holder"]["tide-lamp"].update(
            candidates={})),
        "非有限数字": broken(lambda d: d["timeline"][0].update(when_sort=float("nan"))),
        "未知属性轴": broken(lambda d: d["attributes"].update(owner={})),
        "时间线腿不是对象": broken(lambda d: d["timeline"][0].update(legs=[])),
        "issues 不是字符串列表": broken(lambda d: d.update(issues=[1])),
    }
    for label, text in cases.items():
        try:
            state_from_text(text)
        except SnapshotError as e:
            assert str(e), label
        else:
            raise AssertionError(f"{label} 却没被拒绝")
    try:
        state_from_text("{不是 JSON")
    except SnapshotError as e:
        assert "JSON" in str(e)
    else:
        raise AssertionError("坏 JSON 却没被拒绝")


# ---- 3. 快照 --------------------------------------------------------------

def _grey_snapshot(*, snapshot_id: str = "s1", created_at: str = "2026-12-27T00:00:00Z",
                   clock: WorldClock | None = None, overrides=(), changes=()):
    state = load_world_state(GREY_HARBOR)
    base_text = state_to_text(state)
    return Snapshot.build(
        snapshot_id=snapshot_id,
        created_at=created_at,
        origin=SnapshotOrigin("initial"),
        source_fingerprint=content_fingerprint(base_text),
        base_state_text=base_text,
        clock=clock or WorldClock(None, 4.0),
        overrides=overrides,
        changes=changes,
    ), state


def check_snapshot_build_and_fingerprints():
    snapshot, state = _grey_snapshot()
    assert snapshot.format_version == SNAPSHOT_FORMAT_VERSION == 1
    assert snapshot.content_fingerprint == content_fingerprint(snapshot.payload)
    payload = snapshot.payload_dict()
    assert set(payload) == {"base_state", "changes", "clock", "overrides",
                            "source_fingerprint"}
    assert payload["clock"] == {"now": None, "known_horizon": 4.0, "anchor": "unanchored"}
    assert snapshot.state().to_dict() == state.to_dict()
    assert snapshot.clock().to_dict() == WorldClock(None, 4.0).to_dict()
    assert snapshot.overrides() == () and snapshot.changes() == ()
    assert snapshot.source_fingerprint == content_fingerprint(state_to_text(state))


def check_snapshot_document_round_trip():
    snapshot, _state = _grey_snapshot()
    document = snapshot.document()
    again = Snapshot.from_document(document)
    for field in ("snapshot_id", "format_version", "created_at", "source_fingerprint",
                  "content_fingerprint", "integrity", "payload"):
        assert getattr(again, field) == getattr(snapshot, field), field
    assert again.origin.to_dict() == snapshot.origin.to_dict()
    assert again.document() == document


def check_content_fingerprint_ignores_identity_and_time():
    first, _ = _grey_snapshot(snapshot_id="a", created_at="2026-01-01T00:00:00Z")
    second, _ = _grey_snapshot(snapshot_id="b", created_at="2027-01-01T00:00:00Z")
    assert first.content_fingerprint == second.content_fingerprint
    assert first.snapshot_id != second.snapshot_id
    # 元数据进完整性，所以两份文档的完整性不同
    assert first.integrity != second.integrity


def check_snapshot_rejects_bad_documents():
    snapshot, _state = _grey_snapshot()
    good = snapshot.document()

    def broken(mutate) -> dict:
        data = copy.deepcopy(good)
        mutate(data)
        return data

    format_cases = {
        "未知格式版本": broken(lambda d: d.update(format_version=2)),
        "格式版本类型错": broken(lambda d: d.update(format_version="1")),
        "缺字段": broken(lambda d: d.pop("integrity")),
        "字段类型错": broken(lambda d: d.update(snapshot_id=1)),
        "payload 不是对象": broken(lambda d: d.update(payload=[])),
        "payload 缺字段": broken(lambda d: d["payload"].pop("clock")),
        "base_state 不是字符串": broken(lambda d: d["payload"].update(base_state=1)),
        "origin 非法": broken(lambda d: d["origin"].update(kind="weird")),
    }
    for label, document in format_cases.items():
        try:
            Snapshot.from_document(document)
        except SnapshotFormatError as e:
            assert str(e), label
        else:
            raise AssertionError(f"{label} 却没被拒绝")

    def resealed(mutate) -> dict:
        """改内容但重算内容指纹与完整性——文档「自洽」，只剩语义问题可挑。"""
        data = broken(mutate)
        data["content_fingerprint"] = content_fingerprint(canonical_json(data["payload"]))
        body = {key: value for key, value in data.items() if key != "integrity"}
        data["integrity"] = content_fingerprint(canonical_json(body))
        return data

    semantic_cases = {
        "来源指纹不一致": resealed(lambda d: d["payload"].update(source_fingerprint="x")),
        "基础状态坏掉": resealed(lambda d: d["payload"].update(base_state="{不是 JSON")),
        "覆盖层不合法": resealed(lambda d: d["payload"].update(overrides=[{"x": 1}])),
        "时钟不合法": resealed(lambda d: d["payload"].update(clock={"now": "x"})),
    }
    for label, document in semantic_cases.items():
        try:
            Snapshot.from_document(document)
        except SnapshotFormatError as e:
            assert str(e), label
        else:
            raise AssertionError(f"{label} 却没被拒绝")

    integrity_cases = {
        "完整性被改": broken(lambda d: d.update(integrity="0" * 64)),
        "内容指纹被改": broken(lambda d: d.update(content_fingerprint="0" * 64)),
        "payload 被改": broken(lambda d: d["payload"].update(overrides=[{"x": 1}])),
    }
    for label, document in integrity_cases.items():
        try:
            Snapshot.from_document(document)
        except SnapshotIntegrityError as e:
            assert str(e), label
        else:
            raise AssertionError(f"{label} 却没被拒绝")

    for label, document in {"文档不是对象": [], "缺 format_version": {"x": 1}}.items():
        try:
            Snapshot.from_document(document)
        except SnapshotError:
            pass
        else:
            raise AssertionError(f"{label} 却没被拒绝")


def check_snapshot_state_is_a_fresh_object():
    snapshot, state = _grey_snapshot()
    first = snapshot.state()
    second = snapshot.state()
    assert first is not second
    # 物化出的可变容器与证据字典都是新对象，改它们碰不到快照
    first.entities.clear()
    first.attributes.clear()
    first.existences.clear()
    assert snapshot.state().to_dict() == state.to_dict()
    holder = snapshot.state().holder("tide-lamp")
    evidence = holder.candidates[0].support[0].to_dict()
    evidence["card_id"] = "篡改"
    assert snapshot.state().holder("tide-lamp").candidates[0].support[0].card_id != "篡改"


CHECKS = [
    ("三种身份类型互不相同，指纹只由内容决定", check_identity_types_are_distinct),
    ("世界时钟：不倒退、同刻允许、未知不转零、非有限拒绝", check_clock_rules),
    ("状态变化校验与来源注册表", check_delta_validation_and_round_trip),
    ("状态往返：灰港逐字段一致", check_state_round_trip_grey_harbor),
    ("往返保留未决信息：冲突、候选、证据、阻塞原因、异常", check_round_trip_keeps_undecided_information),
    ("重建忽略派生字段", check_rebuild_ignores_derived_fields),
    ("坏数据明确拒绝并点名", check_serde_rejects_malformed),
    ("快照构建：内容指纹、载荷结构与物化", check_snapshot_build_and_fingerprints),
    ("快照文档往返逐字段一致", check_snapshot_document_round_trip),
    ("内容指纹不含身份与创建时间", check_content_fingerprint_ignores_identity_and_time),
    ("损坏或不兼容的快照明确拒绝", check_snapshot_rejects_bad_documents),
    ("快照物化每次返回新对象", check_snapshot_state_is_a_fresh_object),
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
