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
                                IdentityError, RuntimeId, SnapshotId, StateDelta,
                                WorldClock, as_runtime_id, as_snapshot_id,
                                content_fingerprint, new_runtime_id, new_snapshot_id)
from simulation.runtime.clock import checked_number  # noqa: E402
from simulation.runtime.testsupport import test_delta  # noqa: E402
from simulation.runtime.serde import (SnapshotError, canonical_json,  # noqa: E402
                                      state_from_text, state_to_text)
from simulation import load_world_state  # noqa: E402
from simulation.runtime.snapshot import (SNAPSHOT_FORMAT_VERSION, Snapshot,  # noqa: E402
                                         SnapshotFormatError, SnapshotIntegrityError,
                                         SnapshotOrigin)
from simulation.runtime.runtime import (InitialState, create_runtime,  # noqa: E402
                                        create_runtime_from_snapshot)
from simulation.runtime.store import (SnapshotIOError, load_snapshot,  # noqa: E402
                                      save_snapshot)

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
    # V1 不产生 restored 锚定标记：构造与载入都拒绝
    for make in (lambda: WorldClock(3.0, None, "restored"),
                 lambda: WorldClock.from_dict({"now": 3.0, "known_horizon": None,
                                               "anchor": "restored"})):
        try:
            make()
        except ClockError:
            pass
        else:
            raise AssertionError("restored 锚定标记却没被拒绝")
    # 非有限数字一律拒绝
    for bad in (True, False, float("nan"), float("inf"), "3", None, [1]):
        try:
            WorldClock().advance(bad)
        except ClockError:
            pass
        else:
            raise AssertionError(f"非有限时间却没被拒绝：{bad!r}")
    # 往返
    data = WorldClock(6.0, 5.0, "explicit").to_dict()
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
    # 数值类型原样保留：整数不转成浮点数
    assert checked_number(3, "x") == 3
    assert isinstance(checked_number(3, "x"), int)
    assert isinstance(checked_number(3.0, "x"), float)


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
    # 来源注册表：PR 03 起登记执行来源；测试用来源仍在
    assert ALLOWED_ORIGINS == {"test-support", "executor"}
    # 关联标识 ref 原样保留与校验
    ref_delta = StateDelta("lamp", "holder", "a", "executor", "r", None, "ev-1")
    assert ref_delta.to_dict()["ref"] == "ev-1"
    assert StateDelta.from_dict(ref_delta.to_dict()).ref == "ev-1"
    try:
        StateDelta.from_dict({"subject": "lamp", "axis": "holder", "value": "a",
                              "origin": "executor", "reason": "r"}).validate()
    except DeltaError:
        pass
    else:
        raise AssertionError("executor 来源缺事件 ref 却没被拒绝")
    bad_ref = StateDelta("lamp", "holder", "a", "executor", "r", None, "")
    try:
        bad_ref.validate()
    except DeltaError:
        pass
    else:
        raise AssertionError("空 ref 没被拒绝")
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


# ---- 4. 运行实例（R01–R03、R05–R07、R09、R15、R16） ------------------------

def _two_runtimes():
    base = InitialState.from_state(load_world_state(GREY_HARBOR))
    return create_runtime(base), create_runtime(base)


def check_r01_runtime_inherits_world():
    state = load_world_state(GREY_HARBOR)
    runtime = create_runtime(state)
    assert isinstance(runtime.runtime_id, RuntimeId)
    assert runtime.origin.kind == "initial"
    assert runtime.source_fingerprint == content_fingerprint(state_to_text(state))
    assert runtime.state().to_dict() == state.to_dict()
    holder = runtime.attribute("holder", "tide-lamp")
    assert holder.value == "lin-wan"
    assert [e.card_id for e in holder.candidates[0].support] == ["ev-tide-transfer"]
    assert runtime.clock().now is None
    assert runtime.clock().known_horizon == 4.0
    assert runtime.overrides() == () and runtime.changes() == ()
    try:
        runtime.attribute("holder", "no-such-id")
    except KeyError:
        pass
    else:
        raise AssertionError("未知 id 却没抛 KeyError")


def check_r02_two_runtimes_share_initial_content():
    a, b = _two_runtimes()
    assert a.runtime_id != b.runtime_id
    assert a.state().to_dict() == b.state().to_dict()
    assert a.source_fingerprint == b.source_fingerprint
    assert a.snapshot(snapshot_id="a", created_at="2026-01-01T00:00:00Z").content_fingerprint == \
        b.snapshot(snapshot_id="b", created_at="2026-01-02T00:00:00Z").content_fingerprint


def check_r03_change_in_a_does_not_touch_b():
    a, b = _two_runtimes()
    before = b.snapshot(snapshot_id="b0", created_at="2026-01-01T00:00:00Z").content_fingerprint
    a.commit(test_delta("tide-lamp", "holder", "tide-office", reason="A 改"))
    a.advance_clock(6.0)
    after = b.snapshot(snapshot_id="b1", created_at="2026-01-01T00:00:00Z").content_fingerprint
    assert after == before
    assert b.override("holder", "tide-lamp") is None
    assert b.changes() == ()
    assert b.clock().now is None
    assert a.override("holder", "tide-lamp").value == "tide-office"
    assert a.clock().now == 6.0
    # 基础状态没被写：属性层仍是 PR 01 语义
    assert a.attribute("holder", "tide-lamp").value == "lin-wan"


def check_r05_old_snapshot_survives_later_changes():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    old = runtime.snapshot(snapshot_id="s-old", created_at="2026-01-01T00:00:00Z")
    fingerprint = old.content_fingerprint
    state_before = old.state().to_dict()
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office"))
    runtime.advance_clock(9.0)
    assert old.content_fingerprint == fingerprint
    assert old.state().to_dict() == state_before
    assert old.overrides() == () and old.clock().now is None
    new = runtime.snapshot(snapshot_id="s-new", created_at="2026-01-02T00:00:00Z")
    assert new.content_fingerprint != fingerprint
    assert new.overrides()[0].value == "tide-office"


def check_r06_restore_from_snapshot_is_identical():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office", reason="r"))
    runtime.advance_clock(7.0)
    snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    restored = create_runtime_from_snapshot(snapshot)
    assert restored.runtime_id != runtime.runtime_id
    assert restored.origin.kind == "snapshot"
    assert restored.origin.parent_snapshot_id == SnapshotId("s")
    assert restored.state().to_dict() == runtime.state().to_dict()
    assert restored.clock().to_dict() == runtime.clock().to_dict()
    assert restored.overrides() == runtime.overrides()
    assert restored.changes() == runtime.changes()
    assert restored.source_fingerprint == runtime.source_fingerprint
    _assert_attribute_equal(restored.attribute("holder", "tide-lamp"),
                            runtime.attribute("holder", "tide-lamp"), "holder")
    # 恢复后时钟同样不得倒退
    try:
        restored.advance_clock(6.0)
    except ClockError:
        pass
    else:
        raise AssertionError("恢复后时钟倒退却没被拒绝")
    # 恢复出来的实例再拍快照，逻辑内容与原快照一致
    again = restored.snapshot(snapshot_id="s2", created_at="2026-01-03T00:00:00Z")
    assert again.content_fingerprint == snapshot.content_fingerprint


def check_r07_two_runtimes_from_one_snapshot_are_isolated():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office"))
    snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    left = create_runtime_from_snapshot(snapshot)
    right = create_runtime_from_snapshot(snapshot)
    assert left.runtime_id != right.runtime_id
    left.commit(test_delta("tide-lamp", "holder", "lin-wan", reason="左"))
    left.advance_clock(8.0)
    assert right.override("holder", "tide-lamp").value == "tide-office"
    assert right.changes() == snapshot.changes()
    assert right.clock().now is None
    assert snapshot.overrides()[0].value == "tide-office"


def check_r09_clock_advances_on_instance():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    assert runtime.clock().now is None and runtime.clock().known_horizon == 4.0
    try:
        runtime.advance_clock(3.0)
    except ClockError as e:
        assert "known_horizon" in str(e)
    else:
        raise AssertionError("早于已知上界却没被拒绝")
    assert runtime.advance_clock(4.0).now == 4.0
    assert runtime.advance_clock(4.0).now == 4.0
    try:
        runtime.advance_clock(3.9)
    except ClockError as e:
        assert "倒退" in str(e)
    else:
        raise AssertionError("倒退却没被拒绝")
    assert runtime.clock().now == 4.0


def check_r15_same_content_different_identity():
    a, b = _two_runtimes()
    sa = a.snapshot(snapshot_id="sa", created_at="2026-01-01T00:00:00Z")
    sb = b.snapshot(snapshot_id="sb", created_at="2026-01-01T00:00:00Z")
    assert sa.content_fingerprint == sb.content_fingerprint
    assert sa.snapshot_id != sb.snapshot_id
    assert sa.origin.runtime_id != sb.origin.runtime_id
    assert sa.integrity != sb.integrity


def check_r16_same_value_different_provenance_is_not_merged():
    with tempfile.TemporaryDirectory() as tmp_flow, tempfile.TemporaryDirectory() as tmp_claim:
        flow_world = make_world(Path(tmp_flow), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("keeper",), object=("lamp",)),
        })
        claim_world = make_world(Path(tmp_claim), {
            "lamp": entity_card("lamp", "item"),
            "keeper": entity_card("keeper", extra="owns:\n- lamp"),
        })
        flow = create_runtime(load_world_state(flow_world))
        claim = create_runtime(load_world_state(claim_world))
    assert flow.attribute("holder", "lamp").value == claim.attribute("holder", "lamp").value == "keeper"
    assert flow.attribute("holder", "lamp").resolution == "determined"
    assert claim.attribute("holder", "lamp").resolution == "assertion-only"
    assert [e.card_id for e in flow.attribute("holder", "lamp").candidates[0].support] == ["ev-give"]
    assert [e.card_id for e in claim.attribute("holder", "lamp").candidates[0].support] == ["keeper"]
    assert flow.source_fingerprint != claim.source_fingerprint
    # 各自存成快照再恢复，来源与证据不合并
    flow_back = create_runtime_from_snapshot(
        flow.snapshot(snapshot_id="f", created_at="2026-01-01T00:00:00Z"))
    claim_back = create_runtime_from_snapshot(
        claim.snapshot(snapshot_id="c", created_at="2026-01-01T00:00:00Z"))
    assert flow_back.attribute("holder", "lamp").resolution == "determined"
    assert claim_back.attribute("holder", "lamp").resolution == "assertion-only"
    assert [e.card_id for e in claim_back.attribute("holder", "lamp").candidates[0].support] == ["keeper"]


def check_commit_boundary_and_overrides():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    rogue = StateDelta("tide-lamp", "holder", "tide-office", "intruder", "越权")
    try:
        runtime.commit(rogue)
    except DeltaError as e:
        assert "intruder" in str(e)
    else:
        raise AssertionError("未登记来源却没被拒绝")
    assert runtime.overrides() == () and runtime.changes() == ()
    try:
        runtime.commit({"subject": "x"})
    except DeltaError:
        pass
    else:
        raise AssertionError("非 StateDelta 却没被拒绝")
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office"))
    assert runtime.override("holder", "tide-lamp").value == "tide-office"
    runtime.commit(test_delta("tide-lamp", "holder", None, reason="撤回"))
    assert runtime.override("holder", "tide-lamp") is None
    assert len(runtime.changes()) == 2
    runtime.commit(test_delta("tide-lamp", "location", "grey-harbor"))
    runtime.commit(test_delta("tide-lamp", "holder", "lin-wan"))
    assert [(d.axis, d.subject) for d in runtime.overrides()] == [
        ("holder", "tide-lamp"), ("location", "tide-lamp")]


def check_state_is_shared_and_copy_is_private():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    assert runtime.state() is runtime.state()
    private = runtime.state_copy()
    assert private is not runtime.state()
    assert private.to_dict() == runtime.state().to_dict()
    private.entities.clear()
    assert runtime.state().entities
    assert runtime.state().to_dict() != private.to_dict()


# ---- 5. 持久化与恢复（R08、R10、R12–R14、R17、R18） ------------------------

def _undecided_runtime():
    tmp = tempfile.TemporaryDirectory()
    world = _undecided_world(Path(tmp.name))
    runtime = create_runtime(load_world_state(world))
    runtime.commit(test_delta("lamp", "holder", "a", reason="运行期声明"))
    runtime.advance_clock(6.0)
    return tmp, runtime


def check_save_and_load_round_trip():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office"))
    runtime.advance_clock(5.0)
    snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "store" / "s.json"
        save_snapshot(snapshot, path)
        loaded = load_snapshot(path)
    assert loaded.payload == snapshot.payload
    assert loaded.snapshot_id == snapshot.snapshot_id
    assert loaded.integrity == snapshot.integrity
    assert loaded.content_fingerprint == snapshot.content_fingerprint


def check_r08_save_restore_keeps_evidence_semantics():
    tmp, runtime = _undecided_runtime()
    try:
        snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
        with tempfile.TemporaryDirectory() as store_dir:
            path = Path(store_dir) / "s.json"
            save_snapshot(snapshot, path)
            restored = create_runtime_from_snapshot(load_snapshot(path))
        for axis in ("holder", "custodian", "location"):
            _assert_attribute_equal(restored.attribute(axis, "lamp"),
                                    runtime.attribute(axis, "lamp"), axis)
        assert restored.overrides() == runtime.overrides()
        assert restored.changes() == runtime.changes()
        assert restored.clock().to_dict() == runtime.clock().to_dict()
        assert [a.kind for a in restored.state().anomalies] == \
               [a.kind for a in runtime.state().anomalies]
    finally:
        tmp.cleanup()


def check_r10_source_world_changes_do_not_affect_snapshot():
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        state = load_world_state(world)
        snapshot = create_runtime(state).snapshot(snapshot_id="s",
                                                 created_at="2026-01-01T00:00:00Z")
        path = Path(tmp) / "store" / "s.json"
        save_snapshot(snapshot, path)
        before = snapshot.state().to_dict()
        # 原始资料被修改：换持有人，再加一笔移交
        (world / "entries" / "a.md").write_text(
            entity_card("a", extra="owns:\n- lamp"), encoding="utf-8")
        (world / "entries" / "ev-give2.md").write_text(
            event_card("ev-give2", "transfer", when_sort=2.0,
                       by=("office",), to=("office",), object=("lamp",)),
            encoding="utf-8")
        changed = load_world_state(world)
        assert changed.to_dict() != before
        loaded = load_snapshot(path)
        assert loaded.state().to_dict() == before
        assert loaded.content_fingerprint == snapshot.content_fingerprint


def check_r12_corrupt_or_incompatible_files_are_rejected():
    snapshot = create_runtime(load_world_state(GREY_HARBOR)).snapshot(
        snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        good = Path(tmp) / "good.json"
        save_snapshot(snapshot, good)
        text = good.read_text(encoding="utf-8")

        def write(name: str, content: str) -> Path:
            path = Path(tmp) / name
            path.write_text(content, encoding="utf-8")
            return path

        cases = {
            "坏 JSON": (write("bad.json", text[: len(text) // 2]), SnapshotFormatError),
            "未知版本": (write("v9.json", text.replace('"format_version": 1',
                                                      '"format_version": 9')),
                         SnapshotFormatError),
            "缺字段": (write("missing.json", text.replace('"integrity"', '"_x"')),
                       SnapshotFormatError),
            "被改动": (write("tampered.json", text.replace('"snapshot_id": "s"',
                                                           '"snapshot_id": "z"')),
                       SnapshotIntegrityError),
        }
        for label, (path, expected) in cases.items():
            try:
                load_snapshot(path)
            except expected as e:
                assert str(e), label
            else:
                raise AssertionError(f"{label} 却没被拒绝")
        for label, path in (("文件不存在", Path(tmp) / "nope.json"),
                            ("路径是目录", Path(tmp))):
            try:
                load_snapshot(path)
            except SnapshotIOError:
                pass
            else:
                raise AssertionError(f"{label} 却没被拒绝")


def check_r13_restore_after_world_deleted():
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=1.0,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        state = load_world_state(world)
        snapshot = create_runtime(state).snapshot(snapshot_id="s",
                                                 created_at="2026-01-01T00:00:00Z")
        path = Path(tmp) / "store" / "s.json"
        save_snapshot(snapshot, path)
        shutil.rmtree(world)
        assert not world.exists()
        restored = create_runtime_from_snapshot(load_snapshot(path))
        assert restored.state().to_dict() == state.to_dict()
        assert restored.attribute("holder", "lamp").value == "a"


def check_r14_restore_in_new_process():
    state = load_world_state(GREY_HARBOR)
    snapshot = create_runtime(state).snapshot(snapshot_id="s",
                                              created_at="2026-01-01T00:00:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "s.json"
        save_snapshot(snapshot, path)
        script = (
            "import sys\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from simulation.runtime import create_runtime_from_snapshot, load_snapshot\n"
            "from simulation.runtime.identity import content_fingerprint\n"
            "from simulation.runtime.serde import state_to_text\n"
            f"snap = load_snapshot({str(path)!r})\n"
            "rt = create_runtime_from_snapshot(snap)\n"
            "print(content_fingerprint(state_to_text(rt.state())))\n"
            "print(snap.content_fingerprint)\n"
        )
        out = subprocess.run([sys.executable, "-c", script], capture_output=True,
                             text=True, cwd=str(ROOT))
    assert out.returncode == 0, out.stderr
    state_fp, content_fp = out.stdout.split()
    assert state_fp == content_fingerprint(state_to_text(state))
    assert content_fp == snapshot.content_fingerprint


def check_r17_blockers_survive_restore():
    tmp, runtime = _undecided_runtime()
    try:
        snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
        restored = create_runtime_from_snapshot(snapshot)
        for axis in ("holder", "custodian", "location"):
            assert restored.attribute(axis, "lamp").blocked_by == \
                runtime.attribute(axis, "lamp").blocked_by, axis
        assert restored.attribute("location", "lamp").blocked_by  # 确有阻塞原因
        original = runtime.state().existence("lamp")
        back = restored.state().existence("lamp")
        assert [e.card_id for e in back.unordered] == [e.card_id for e in original.unordered]
        assert [e.card_id for e in back.blocked] == [e.card_id for e in original.blocked]
        assert [a.kind for a in restored.state().anomalies] == \
               [a.kind for a in runtime.state().anomalies]
    finally:
        tmp.cleanup()


def check_r18_same_instant_events_keep_no_order():
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "b": entity_card("b"),
            "office": entity_card("office", "faction"),
            "ev-c": event_card("ev-c", "transfer", when_sort=2.0,
                               by=("office",), to=("a",), object=("lamp",)),
            "ev-a": event_card("ev-a", "transfer", when_sort=2.0,
                               by=("office",), to=("b",), object=("lamp",)),
            "ev-b": event_card("ev-b", "transfer", when_sort=2.0,
                               by=("office",), to=("a",), object=("lamp",)),
        })
        state = load_world_state(world)
        snapshot = create_runtime(state).snapshot(snapshot_id="s",
                                                 created_at="2026-01-01T00:00:00Z")
        restored = create_runtime_from_snapshot(snapshot).state()
    assert [e.card_id for e in restored.timeline] == [e.card_id for e in state.timeline]
    for card_id in ("ev-a", "ev-b", "ev-c"):
        assert restored.same_instant_peers(card_id) == state.same_instant_peers(card_id)
        assert len(restored.same_instant_peers(card_id)) == 2
    # 同刻多笔不同受方：冲突保留，不按 id 裁决
    holder = restored.holder("lamp")
    assert holder.resolution == "conflict" and holder.value is None
    assert {c.value for c in holder.candidates} == {"a", "b"}


def check_persistence_refusals():
    snapshot = create_runtime(load_world_state(GREY_HARBOR)).snapshot(
        snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), {"lamp": entity_card("lamp", "item")})
        git_dir = Path(tmp) / "repo" / ".git"
        git_dir.mkdir(parents=True)
        target = Path(tmp) / "s.json"

        refused = {
            "写进世界目录": world / "entries" / "s.json",
            "写进 .git": git_dir / "s.json",
            "路径是目录": Path(tmp),
        }
        for label, path in refused.items():
            try:
                save_snapshot(snapshot, path)
            except SnapshotIOError:
                pass
            else:
                raise AssertionError(f"{label} 却没被拒绝")
        assert not (world / "entries" / "s.json").exists()
        assert not (git_dir / "s.json").exists()

        save_snapshot(snapshot, target)
        original = target.read_bytes()
        try:
            save_snapshot(snapshot, target)
        except SnapshotIOError:
            pass
        else:
            raise AssertionError("覆盖已有文件却没被拒绝")
        assert target.read_bytes() == original
        assert load_snapshot(target).payload == snapshot.payload


# ---- 6. 不可变性、隔离性与守卫锁（R04、R11） ------------------------------

RUNTIME_DIR = ROOT / "simulation" / "runtime"
FORBIDDEN_IMPORTS = {"judges", "canonlint", "classlint", "spine", "unified", "econ",
                     "serve", "re", "yaml", "subprocess", "pickle"}
WRITE_ATTRS = {"write_text", "write_bytes", "writelines", "mkdir", "unlink", "rmdir",
               "rename", "touch", "chmod", "symlink_to", "copy", "copytree", "rmtree",
               "move", "replace"}
FORBIDDEN_TEXT = ("lin-wan", "tide-lamp", "tide-office", "grey-harbor", "ev-tide",
                  "灰港", "examples/")


def _imports(tree) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module.split(".")[0])
    return names


def check_r04_runtime_changes_leave_world_files_untouched():
    with tempfile.TemporaryDirectory() as tmp:
        world = _undecided_world(Path(tmp))
        before = dir_fingerprint(world)
        runtime = create_runtime(load_world_state(world))
        runtime.commit(test_delta("lamp", "holder", "a"))
        runtime.advance_clock(9.0)
        snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
        create_runtime_from_snapshot(snapshot).commit(test_delta("lamp", "location", "harbor"))
        assert dir_fingerprint(world) == before


def check_r11_mutating_snapshot_data_does_not_pollute():
    state = load_world_state(GREY_HARBOR)
    runtime = create_runtime(state)
    snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    other = create_runtime_from_snapshot(snapshot)
    expected = state.to_dict()

    # 改物化出的状态
    materialized = snapshot.state()
    materialized.entities.clear()
    materialized.attributes.clear()
    materialized.existences.clear()
    # 改载荷与文档（每次都是新对象）
    payload = snapshot.payload_dict()
    payload["base_state"] = "{}"
    payload["overrides"].append({"x": 1})
    document = snapshot.document()
    document["payload"]["base_state"] = "{}"
    document["integrity"] = "0" * 64
    # 改物化出的证据字典
    evidence = snapshot.state().holder("tide-lamp").candidates[0].support[0].to_dict()
    evidence["card_id"] = "篡改"

    assert snapshot.base_state_text() != "{}"
    assert snapshot.overrides() == ()
    assert snapshot.document()["integrity"] != "0" * 64
    assert snapshot.state().to_dict() == expected
    assert snapshot.state().holder("tide-lamp").candidates[0].support[0].card_id != "篡改"
    # 其他实例也不受影响
    assert other.state().to_dict() == expected
    assert other.overrides() == ()


def check_dependency_direction_lock():
    problems: list[str] = []
    for path in sorted(RUNTIME_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name in sorted(_imports(tree)):
            if name in FORBIDDEN_IMPORTS:
                problems.append(f"{path.name} 不得 import {name}")
        for node in ast.walk(tree):
            module = getattr(node, "module", None)
            if isinstance(node, ast.ImportFrom) and module in {"simulation.state", "state"}:
                problems.append(f"{path.name} 不得依赖 PR 01 的折叠实现 simulation.state")
            if isinstance(node, ast.Import) and any(
                    alias.name == "simulation.state" for alias in node.names):
                problems.append(f"{path.name} 不得依赖 PR 01 的折叠实现 simulation.state")
    # PR 01 的模块不得反向依赖运行时
    for path in sorted((ROOT / "simulation").glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and \
                    node.module.split(".")[0] == "runtime":
                problems.append(f"{path.name} 不得 import simulation.runtime")
            if isinstance(node, ast.Import) and any(
                    alias.name.startswith("simulation.runtime") for alias in node.names):
                problems.append(f"{path.name} 不得 import simulation.runtime")
    assert not problems, "；".join(problems)


def check_read_only_lock():
    problems: list[str] = []
    for path in sorted(RUNTIME_DIR.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        if path.name == "store.py":
            continue  # 唯一允许写的地方：显式给定的快照路径
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in WRITE_ATTRS:
                problems.append(f"{path.name}: 出现写调用 .{node.attr}")
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                    and node.func.id == "open"):
                problems.append(f"{path.name}: 出现 open()")
    assert not problems, "；".join(problems)
    # store.py 的写必须先过拒绝规则，且用排他创建
    source = (RUNTIME_DIR / "store.py").read_text(encoding="utf-8")
    assert source.index("_refuse_reason(resolved)") < source.index('open(target, "x"')
    assert "looks_like_world" in source


def check_no_hardcoded_fixture():
    problems: list[str] = []
    for path in sorted(RUNTIME_DIR.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for needle in FORBIDDEN_TEXT:
            if needle in text:
                problems.append(f"{path.name}: 出现 {needle!r}")
    assert not problems, "；".join(problems)


# ---- 7. 二次审计：R19–R29 ------------------------------------------------

def check_r19_shared_state_cannot_be_mutated():
    a, b = _two_runtimes()
    shared = a.state()
    # 共享基础状态深层不可变：改字典一律被拒绝
    for label, mutate in (("清空实体", lambda: shared.entities.clear()),
                          ("清空属性", lambda: shared.attributes.clear()),
                          ("清空存在", lambda: shared.existences.clear()),
                          ("写入实体", lambda: shared.entities.__setitem__("x", None))):
        try:
            mutate()
        except (TypeError, AttributeError):
            # 只读视图：赋值/删除抛 TypeError，没有的修改方法抛 AttributeError——都是拒绝
            pass
        else:
            raise AssertionError(f"共享基础状态居然可以被修改：{label}")
    # B 与基础状态不受影响，缓存文本与实时查询一致
    assert a.attribute("holder", "tide-lamp").value == "lin-wan"
    assert b.attribute("holder", "tide-lamp").value == "lin-wan"
    assert state_to_text(a.state()) == a.base_state_text
    snapshot = b.snapshot(snapshot_id="sb", created_at="2026-01-01T00:00:00Z")
    assert "tide-lamp" in snapshot.state().entities
    assert snapshot.state().to_dict() == load_world_state(GREY_HARBOR).to_dict()


def check_r20_external_state_cannot_pollute_after_init():
    state = load_world_state(GREY_HARBOR)
    expected = state.to_dict()
    runtime = create_runtime(state)
    # 初始化完成后改外部传入的对象
    state.entities.clear()
    state.attributes.clear()
    state.existences.clear()
    assert runtime.state().to_dict() == expected
    assert state_to_text(runtime.state()) == runtime.base_state_text
    assert runtime.attribute("holder", "tide-lamp").value == "lin-wan"
    snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    assert snapshot.state().to_dict() == expected


def check_r27_unknown_horizon_is_cached():
    import simulation.runtime.runtime as runtime_module

    with tempfile.TemporaryDirectory() as tmp:
        files = {"lamp": entity_card("lamp", "item"),
                 "harbor": entity_card("harbor", "location")}
        for i in range(200):
            files[f"ev-{i}"] = event_card(f"ev-{i}", "move", object=("lamp",), to=("harbor",))
        world = make_world(Path(tmp), files)
        calls = {"n": 0}
        original = runtime_module._known_horizon

        def counting(state):
            calls["n"] += 1
            return original(state)

        runtime_module._known_horizon = counting
        try:
            base = InitialState.from_state(load_world_state(world))
            after_base = calls["n"]
            runtimes = [create_runtime(base) for _ in range(50)]
        finally:
            runtime_module._known_horizon = original
    assert base.known_horizon is None
    assert after_base == 1, after_base
    # 已知上界「已算出、结果为未知」同样被缓存：创建实例不再重扫时间线
    assert calls["n"] == 1, calls["n"]
    assert all(r.clock().known_horizon is None for r in runtimes)


def check_r29_identity_types_are_not_mixable():
    state = load_world_state(GREY_HARBOR)
    runtime = create_runtime(state)
    try:
        create_runtime(state, runtime_id=SnapshotId("s"))
    except IdentityError as e:
        assert "运行身份" in str(e)
    else:
        raise AssertionError("快照身份被当成了运行身份")
    try:
        runtime.snapshot(snapshot_id=RuntimeId("r"))
    except IdentityError as e:
        assert "快照身份" in str(e)
    else:
        raise AssertionError("运行身份被当成了快照身份")
    # 字符串仍可用（JSON 表达），内部是类型化的
    snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    assert isinstance(snapshot.snapshot_id, SnapshotId)
    assert isinstance(snapshot.origin.runtime_id, RuntimeId)
    assert snapshot.origin.runtime_id == runtime.runtime_id
    typed = runtime.snapshot(snapshot_id=SnapshotId("s2"), created_at="2026-01-01T00:00:00Z")
    assert typed.snapshot_id == SnapshotId("s2")
    restored = create_runtime_from_snapshot(snapshot)
    assert isinstance(restored.origin.parent_snapshot_id, SnapshotId)
    assert restored.origin.parent_snapshot_id == snapshot.snapshot_id
    # 文档里仍是字符串
    assert snapshot.document()["snapshot_id"] == "s"
    assert Snapshot.from_document(snapshot.document()).snapshot_id == SnapshotId("s")


def _resealed(document: dict, mutate) -> dict:
    """改内容但重算内容指纹与完整性——文档「自洽」，只剩语义问题可挑。"""
    data = copy.deepcopy(document)
    mutate(data)
    data["content_fingerprint"] = content_fingerprint(canonical_json(data["payload"]))
    body = {key: value for key, value in data.items() if key != "integrity"}
    data["integrity"] = content_fingerprint(canonical_json(body))
    return data


def check_r21_integer_time_round_trip_keeps_fingerprint():
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=4,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        runtime = create_runtime(load_world_state(world))
        assert runtime.clock().known_horizon == 4
        assert isinstance(runtime.clock().known_horizon, int)
        runtime.advance_clock(5)
        snapshot = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z")
        restored = create_runtime_from_snapshot(snapshot)
        again = restored.snapshot(snapshot_id="s2", created_at="2026-01-02T00:00:00Z")
    assert isinstance(restored.clock().now, int)
    assert restored.clock().now == 5
    assert again.content_fingerprint == snapshot.content_fingerprint


def check_r22_large_and_mixed_numbers_do_not_lose_precision():
    # 混合类型各自保留：4 是 int，4.0 是 float
    integer = WorldClock(4, None, "explicit")
    decimal = WorldClock(4.0, None, "explicit")
    assert isinstance(integer.now, int) and isinstance(decimal.now, float)
    assert isinstance(WorldClock.from_dict(integer.to_dict()).now, int)
    assert isinstance(WorldClock.from_dict(decimal.to_dict()).now, float)
    # 边界值精确保留
    edge = WorldClock(None, 2 ** 53, "unanchored")
    assert WorldClock.from_dict(edge.to_dict()).known_horizon == 2 ** 53
    # 超出双精度安全整数范围：明确拒绝，不静默丢精度
    for bad in (2 ** 53 + 1, -(2 ** 53) - 1):
        try:
            WorldClock(None, bad, "unanchored")
        except ClockError as e:
            assert "2**53" in str(e)
        else:
            raise AssertionError(f"超出范围的大整数却没被拒绝：{bad}")
    with tempfile.TemporaryDirectory() as tmp:
        world = make_world(Path(tmp), {
            "lamp": entity_card("lamp", "item"),
            "a": entity_card("a"),
            "office": entity_card("office", "faction"),
            "ev-give": event_card("ev-give", "transfer", when_sort=9007199254740993,
                                  by=("office",), to=("a",), object=("lamp",)),
        })
        try:
            create_runtime(load_world_state(world))
        except (ClockError, SnapshotError) as e:
            assert "2**53" in str(e)
        else:
            raise AssertionError("世界里的大整数时间却没被拒绝")


def check_r23_clock_invariants_rejected_on_load():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    runtime.advance_clock(6.0)
    good = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z").document()
    cases = {
        "早于已知上界": _resealed(good, lambda d: d["payload"]["clock"].update(now=2.0)),
        "未锚定却有 now": _resealed(good, lambda d: d["payload"]["clock"].update(
            anchor="unanchored")),
        "已锚定却无 now": _resealed(good, lambda d: d["payload"]["clock"].update(now=None)),
        "未知锚定标记": _resealed(good, lambda d: d["payload"]["clock"].update(anchor="restored")),
    }
    for label, document in cases.items():
        try:
            Snapshot.from_document(document)
        except SnapshotFormatError as e:
            assert str(e), label
        else:
            raise AssertionError(f"{label} 却没被拒绝")


def check_r24_source_fingerprint_must_match_base_state():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    good = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z").document()
    document = _resealed(good, lambda d: (
        d.update(source_fingerprint="0" * 64),
        d["payload"].update(source_fingerprint="0" * 64)))
    try:
        Snapshot.from_document(document)
    except SnapshotFormatError as e:
        assert "来源" in str(e) or "source" in str(e)
    else:
        raise AssertionError("来源指纹与基础状态不符却没被拒绝")


def check_r25_unregistered_origin_rejected_on_restore():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office"))
    good = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z").document()
    document = _resealed(good, lambda d: (
        d["payload"]["overrides"][0].update(origin="intruder"),
        d["payload"]["changes"][0].update(origin="intruder")))
    try:
        Snapshot.from_document(document)
    except SnapshotFormatError as e:
        assert "intruder" in str(e)
    else:
        raise AssertionError("未登记的变更来源在恢复时却没被拒绝")


def check_r26_overrides_must_match_history():
    runtime = create_runtime(load_world_state(GREY_HARBOR))
    runtime.commit(test_delta("tide-lamp", "holder", "tide-office"))
    good = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z").document()
    # 覆盖层说灯归林晚，历史说最后一笔交给港务局——正常运行路径产生不了这种状态
    document = _resealed(good, lambda d: d["payload"]["overrides"][0].update(value="lin-wan"))
    try:
        Snapshot.from_document(document)
    except SnapshotFormatError as e:
        assert "覆盖层" in str(e) or "历史" in str(e)
    else:
        raise AssertionError("覆盖层与变更历史不一致却没被拒绝")


def check_r28_concurrent_save_allows_only_one():
    import threading

    base = InitialState.from_state(load_world_state(GREY_HARBOR))
    first = create_runtime(base)
    second = create_runtime(base)
    second.commit(test_delta("tide-lamp", "holder", "tide-office"))
    snapshots = [first.snapshot(snapshot_id="a", created_at="2026-01-01T00:00:00Z"),
                 second.snapshot(snapshot_id="b", created_at="2026-01-01T00:00:00Z")]
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "s.json"
        results: list[tuple[str, str]] = []

        def worker(snapshot):
            try:
                save_snapshot(snapshot, target)
                results.append(("ok", str(snapshot.snapshot_id)))
            except SnapshotIOError:
                results.append(("refused", str(snapshot.snapshot_id)))

        threads = [threading.Thread(target=worker, args=(snapshots[i % 2],))
                   for i in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        winners = [r for r in results if r[0] == "ok"]
        assert len(winners) == 1, results
        loaded = load_snapshot(target)
        assert str(loaded.snapshot_id) == winners[0][1]
        expected = snapshots[0] if winners[0][1] == "a" else snapshots[1]
        assert loaded.payload == expected.payload


def _ordered_world(tmp: Path) -> Path:
    return make_world(tmp, {
        "lamp": entity_card("lamp", "item"),
        "a": entity_card("a"),
        "office": entity_card("office", "faction"),
        "ev-1": event_card("ev-1", "transfer", when_sort=1.0,
                           by=("office",), to=("a",), object=("lamp",)),
        "ev-2": event_card("ev-2", "transfer", when_sort=10.0,
                           by=("office",), to=("a",), object=("lamp",)),
    })


def check_r30_horizon_is_bound_to_base_timeline():
    with tempfile.TemporaryDirectory() as tmp:
        world = _ordered_world(Path(tmp))
        state = load_world_state(world)
        runtime = create_runtime(state)
        assert runtime.clock().known_horizon == 10.0
        runtime.advance_clock(12.0)
        good = runtime.snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z").document()
        base_text = state_to_text(state)

        with tempfile.TemporaryDirectory() as tmp2:
            unordered_world = make_world(Path(tmp2), {
                "lamp": entity_card("lamp", "item"),
                "a": entity_card("a"),
                "office": entity_card("office", "faction"),
                "ev-1": event_card("ev-1", "transfer",
                                   by=("office",), to=("a",), object=("lamp",)),
            })
            unordered = create_runtime(load_world_state(unordered_world))
            assert unordered.clock().known_horizon is None
            unordered.advance_clock(6.0)
            forged = _resealed(
                unordered.snapshot(snapshot_id="u", created_at="2026-01-01T00:00:00Z").document(),
                lambda d: d["payload"]["clock"].update(known_horizon=5.0))

    cases = {
        "上界过低": _resealed(good, lambda d: d["payload"]["clock"].update(known_horizon=4.0)),
        "上界过高": _resealed(good, lambda d: d["payload"]["clock"].update(
            known_horizon=20.0, now=25.0)),
        "有序历史却声明未知": _resealed(good, lambda d: d["payload"]["clock"].update(
            known_horizon=None)),
        "无序历史伪造上界": forged,
    }
    for label, document in cases.items():
        try:
            Snapshot.from_document(document)
        except SnapshotFormatError as e:
            assert "上界" in str(e), (label, str(e))
        else:
            raise AssertionError(f"{label} 却没被拒绝")

    # 公开的内存恢复入口同样受约束：直接构造的快照不能绕过
    in_memory = Snapshot.build(
        snapshot_id="m", created_at="2026-01-01T00:00:00Z",
        origin=SnapshotOrigin("runtime", None, None),
        source_fingerprint=content_fingerprint(base_text),
        base_state_text=base_text,
        clock=WorldClock(12.0, 4.0, "explicit"),
        overrides=(), changes=())
    try:
        create_runtime_from_snapshot(in_memory)
    except SnapshotFormatError as e:
        assert "上界" in str(e)
    else:
        raise AssertionError("内存快照恢复绕过了上界绑定")


def check_r31_nested_values_are_normalized_at_load():
    state = load_world_state(GREY_HARBOR)
    data = json.loads(state_to_text(state))
    by_id = {item["card_id"]: item for item in data["timeline"]}
    by_id["ev-tide-create"]["when"] = [1, [2, 3]]
    by_id["ev-tide-move"]["event_kind"] = {"a": {"b": 1}}
    crafted = canonical_json(data)
    snapshot = Snapshot.build(
        snapshot_id="n", created_at="2026-01-01T00:00:00Z",
        origin=SnapshotOrigin("runtime", None, None),
        source_fingerprint=content_fingerprint(crafted),
        base_state_text=crafted,
        clock=WorldClock(None, 4.0),
        overrides=(), changes=())
    left = create_runtime_from_snapshot(snapshot)
    right = create_runtime_from_snapshot(snapshot)
    entries = {e.card_id: e for e in left.state().timeline}
    # 规范化输入的边界：容器在**载入时**就按 PR 01 口径变成文本，状态里不再有可变容器
    assert isinstance(entries["ev-tide-create"].when, str)
    assert isinstance(entries["ev-tide-move"].event_kind, str)
    # 一层层都改不动
    for label, mutate in (("外层列表", lambda: entries["ev-tide-create"].when.append(9)),
                          ("内层列表", lambda: entries["ev-tide-create"].when[1].append(9)),
                          ("外层字典", lambda: entries["ev-tide-move"].event_kind.__setitem__(
                              "x", 1)),
                          ("内层字典", lambda: entries["ev-tide-move"].event_kind["a"].__setitem__(
                              "c", 2))):
        try:
            mutate()
        except (TypeError, AttributeError):
            pass
        else:
            raise AssertionError(f"嵌套结构居然可以被修改：{label}")
    # 最初的载荷文本 vs 恢复后重新序列化：类型在载入时已定，此后稳定
    text = state_to_text(left.state())
    payload = json.loads(text)
    by_id = {item["card_id"]: item for item in payload["timeline"]}
    assert by_id["ev-tide-create"]["when"] == str([1, [2, 3]])
    assert by_id["ev-tide-move"]["event_kind"] == str({"a": {"b": 1}})
    assert text != crafted
    assert state_to_text(state_from_text(text)) == text
    # 其他实例与历史快照不受影响
    assert right.state().to_dict() == left.state().to_dict()
    assert snapshot.state().to_dict() == left.state().to_dict()
    # PR 01 的处理语义不变：除被改的两个字段外，其余原样（排序依据、腿、形状错标记）
    original = {e.card_id: e for e in state.timeline}
    assert entries["ev-tide-create"].when_sort == original["ev-tide-create"].when_sort
    assert entries["ev-tide-create"].leg("object") == original["ev-tide-create"].leg("object")
    assert entries["ev-tide-move"].ordering is original["ev-tide-move"].ordering
    assert entries["ev-tide-move"].shape_errors == original["ev-tide-move"].shape_errors


def check_shared_base_two_instances():
    base = InitialState.from_state(load_world_state(GREY_HARBOR))
    left = create_runtime(base)
    right = create_runtime(base)
    # 真正共享同一基础状态（同一个对象）
    assert left.state() is right.state()
    assert left.base_state_text == right.base_state_text
    for mutate in (lambda: left.state().entities.clear(),
                   lambda: left.state().attributes.clear(),
                   lambda: left.state().existences.clear()):
        try:
            mutate()
        except (TypeError, AttributeError):
            pass
        else:
            raise AssertionError("共享基础状态居然可以被修改")
    # 一个实例的变化不影响另一个
    left.commit(test_delta("tide-lamp", "holder", "tide-office"))
    left.advance_clock(9.0)
    assert right.override("holder", "tide-lamp") is None
    assert right.changes() == ()
    assert right.clock().now is None
    assert right.state() is left.state()
    assert right.attribute("holder", "tide-lamp").value == "lin-wan"
    # 缓存文本与实时查询一致
    assert state_to_text(right.state()) == right.base_state_text


def check_direct_snapshot_object_cannot_bypass():
    state = load_world_state(GREY_HARBOR)
    base_text = state_to_text(state)
    fp = content_fingerprint(base_text)
    payload_obj = {
        "base_state": base_text,
        "changes": [],
        "clock": {"now": None, "known_horizon": 4.0, "anchor": "unanchored"},
        "overrides": [],
        "source_fingerprint": fp,
    }

    def direct(mutate=None) -> Snapshot:
        """绕过 Snapshot.build 与 from_document，直接构造对象。"""
        obj = copy.deepcopy(payload_obj)
        if mutate:
            mutate(obj)
        payload = canonical_json(obj)
        return Snapshot(
            snapshot_id=SnapshotId("d"), format_version=SNAPSHOT_FORMAT_VERSION,
            created_at="2026-01-01T00:00:00Z",
            origin=SnapshotOrigin("runtime", None, None),
            source_fingerprint=obj["source_fingerprint"],
            content_fingerprint=content_fingerprint(payload),
            integrity="0" * 64, payload=payload)

    # 对照：自洽的直接构造对象可以恢复
    control = create_runtime_from_snapshot(direct())
    assert control.attribute("holder", "tide-lamp").value == "lin-wan"

    delta = test_delta("tide-lamp", "holder", "tide-office").to_dict()
    rogue = dict(delta, origin="intruder")
    cases = {
        "来源绑定": (direct(lambda o: o.update(source_fingerprint="0" * 64)), "来源"),
        "覆盖层重放": (direct(lambda o: o.update(overrides=[delta])), "覆盖层"),
        "变更来源": (direct(lambda o: o.update(overrides=[rogue], changes=[rogue])), "intruder"),
        "时间上界": (direct(lambda o: o["clock"].update(known_horizon=2.0)), "上界"),
    }
    for label, (snapshot, needle) in cases.items():
        try:
            create_runtime_from_snapshot(snapshot)
        except SnapshotFormatError as e:
            assert needle in str(e), (label, str(e))
        else:
            raise AssertionError(f"直接构造的快照绕过了{label}")

    good = direct()
    broken = Snapshot(
        snapshot_id=good.snapshot_id, format_version=good.format_version,
        created_at=good.created_at, origin=good.origin,
        source_fingerprint=good.source_fingerprint,
        content_fingerprint="0" * 64, integrity=good.integrity, payload=good.payload)
    try:
        create_runtime_from_snapshot(broken)
    except SnapshotFormatError as e:
        assert "内容指纹" in str(e)
    else:
        raise AssertionError("内容指纹不自洽却没被拒绝")


def check_overlay_order_is_canonical_and_history_keeps_order():
    state = load_world_state(GREY_HARBOR)
    base_text = state_to_text(state)
    fp = content_fingerprint(base_text)
    # 提交顺序故意与轴序相反：这样「变更历史被重排」才测得出来
    first = test_delta("tide-lamp", "location", "grey-harbor", reason="一").to_dict()
    second = test_delta("tide-lamp", "holder", "tide-office", reason="二").to_dict()
    changes = [first, second]

    def snapshot_with(overrides) -> Snapshot:
        obj = {"base_state": base_text, "changes": changes,
               "clock": {"now": None, "known_horizon": 4.0, "anchor": "unanchored"},
               "overrides": overrides, "source_fingerprint": fp}
        payload = canonical_json(obj)
        return Snapshot(
            snapshot_id=SnapshotId("o"), format_version=SNAPSHOT_FORMAT_VERSION,
            created_at="2026-01-01T00:00:00Z",
            origin=SnapshotOrigin("runtime", None, None),
            source_fingerprint=fp, content_fingerprint=content_fingerprint(payload),
            integrity="0" * 64, payload=payload)

    forward = create_runtime_from_snapshot(snapshot_with([first, second]))
    reversed_ = create_runtime_from_snapshot(snapshot_with([second, first]))
    # 覆盖层按 (axis, subject) 规范化：两种输入顺序恢复后再拍快照，内容指纹相同
    left = forward.snapshot(snapshot_id="a", created_at="2026-01-01T00:00:00Z")
    right = reversed_.snapshot(snapshot_id="b", created_at="2026-01-01T00:00:00Z")
    assert left.content_fingerprint == right.content_fingerprint
    assert [(d.axis, d.subject) for d in forward.overrides()] == [
        ("holder", "tide-lamp"), ("location", "tide-lamp")]
    # 变更历史严格保留提交顺序
    assert [d.reason for d in forward.changes()] == ["一", "二"]
    assert [d.reason for d in reversed_.changes()] == ["一", "二"]


def check_in_memory_snapshot_cannot_bypass_semantics():
    state = load_world_state(GREY_HARBOR)
    base_text = state_to_text(state)
    origin = SnapshotOrigin("runtime", None, None)
    common = dict(snapshot_id="m", created_at="2026-01-01T00:00:00Z", origin=origin,
                  base_state_text=base_text, clock=WorldClock(None, 4.0))
    try:
        Snapshot.build(source_fingerprint="0" * 64, overrides=(), changes=(), **common)
    except SnapshotFormatError as e:
        assert "来源" in str(e)
    else:
        raise AssertionError("内存快照绕过了来源绑定")
    try:
        Snapshot.build(source_fingerprint=content_fingerprint(base_text),
                       overrides=(test_delta("tide-lamp", "holder", "tide-office"),),
                       changes=(), **common)
    except SnapshotFormatError as e:
        assert "覆盖层" in str(e)
    else:
        raise AssertionError("内存快照绕过了覆盖层重放检查")
    rogue = StateDelta("tide-lamp", "holder", "tide-office", "intruder", "越权")
    try:
        Snapshot.build(source_fingerprint=content_fingerprint(base_text),
                       overrides=(rogue,), changes=(rogue,), **common)
    except SnapshotFormatError as e:
        assert "intruder" in str(e)
    else:
        raise AssertionError("内存快照绕过了变更来源注册表")


def check_identity_rejects_empty_and_wrong_types():
    for make in (lambda: RuntimeId(""), lambda: RuntimeId(1), lambda: RuntimeId(None),
                 lambda: SnapshotId(""), lambda: SnapshotId(1), lambda: SnapshotId(None)):
        try:
            make()
        except IdentityError:
            pass
        else:
            raise AssertionError("身份没拒绝空值或错误类型")
    for bad in ("", None, 1, [], {}):
        for coerce in (as_runtime_id, as_snapshot_id):
            try:
                coerce(bad)
            except IdentityError:
                pass
            else:
                raise AssertionError(f"身份转换没拒绝 {bad!r}")


def check_save_cleanup_only_removes_own_file():
    snapshot = create_runtime(load_world_state(GREY_HARBOR)).snapshot(
        snapshot_id="s", created_at="2026-01-01T00:00:00Z")
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "s.json"
        target.write_text("别人的文件", encoding="utf-8")
        original = target.read_bytes()
        original_mkdir = Path.mkdir

        def failing(self, *args, **kwargs):
            raise OSError("模拟目录创建失败")

        Path.mkdir = failing
        try:
            try:
                save_snapshot(snapshot, target)
            except SnapshotIOError:
                pass
            else:
                raise AssertionError("写失败却没报错")
        finally:
            Path.mkdir = original_mkdir
        # 这次调用没有创建过文件，就不许删别人的
        assert target.read_bytes() == original

def check_atomic_commit_all_and_state_version():
    base = InitialState.from_state(load_world_state(GREY_HARBOR))
    runtime = create_runtime(base)
    assert runtime.state_version == 0
    good = test_delta("tide-lamp", "holder", "tide-office")
    bad = StateDelta("tide-lamp", "location", "harbor", "intruder", "非法来源")
    try:
        runtime.commit_all((good, bad))
    except DeltaError:
        pass
    else:
        raise AssertionError("commit_all 里有非法来源却没被拒绝")
    assert runtime.overrides() == () and runtime.changes() == ()
    assert runtime.state_version == 0
    runtime.commit_all((good, test_delta("tide-lamp", "location", "grey-harbor")))
    assert len(runtime.overrides()) == 2 and len(runtime.changes()) == 2
    assert runtime.state_version == 1
    runtime.commit(test_delta("tide-lamp", "holder", "lin-wan"))
    assert runtime.state_version == 2
    restored = create_runtime_from_snapshot(runtime.snapshot(snapshot_id="s",
                                                            created_at="2026-01-01T00:00:00Z"))
    assert restored.state_version == 0
    import types
    from simulation.runtime.deltas import EXECUTOR_WRITE_TOKEN
    exec_rt = create_runtime(base)
    exec_delta = StateDelta("tide-lamp", "holder", "tide-office", "executor", "事件", None, "ev-x")
    try:
        exec_rt.commit_all((exec_delta,))
    except DeltaError:
        pass
    else:
        raise AssertionError("普通 commit_all 竟能提交 executor 来源差分")
    assert exec_rt.overrides() == ()
    fake_rec = types.SimpleNamespace(event_id=types.SimpleNamespace(value="ev-x"))
    exec_rt.commit_execution((exec_delta,), fake_rec, token=EXECUTOR_WRITE_TOKEN)
    back = create_runtime_from_snapshot(exec_rt.snapshot(snapshot_id="s2",
                                                        created_at="2026-01-01T00:00:00Z"))
    assert back.override("holder", "tide-lamp").ref == "ev-x"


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
    ("R01 从灰港创建运行实例：状态与证据继承", check_r01_runtime_inherits_world),
    ("R02 同一底稿两个实例：身份不同、初始内容一致", check_r02_two_runtimes_share_initial_content),
    ("R03 修改实例 A：实例 B 不受影响", check_r03_change_in_a_does_not_touch_b),
    ("R05 快照后继续修改：旧快照不变", check_r05_old_snapshot_survives_later_changes),
    ("R06 从快照恢复：状态、时间、证据一致", check_r06_restore_from_snapshot_is_identical),
    ("R07 同一快照两个实例：后续变化隔离", check_r07_two_runtimes_from_one_snapshot_are_isolated),
    ("R09 推进世界时钟：不倒退、同刻允许", check_r09_clock_advances_on_instance),
    ("R15 相同逻辑状态、不同运行身份", check_r15_same_content_different_identity),
    ("R16 来源不同但当前值相同：证据不合并", check_r16_same_value_different_provenance_is_not_merged),
    ("提交边界与覆盖层（含撤回）", check_commit_boundary_and_overrides),
    ("基础状态共享只读，state_copy 私有", check_state_is_shared_and_copy_is_private),
    ("保存与加载往返一致", check_save_and_load_round_trip),
    ("R08 保存并恢复：未知、冲突、候选与证据完整保留", check_r08_save_restore_keeps_evidence_semantics),
    ("R10 原始资料被修改：已保存快照不受影响", check_r10_source_world_changes_do_not_affect_snapshot),
    ("R12 损坏或不兼容的快照明确拒绝", check_r12_corrupt_or_incompatible_files_are_rejected),
    ("R13 删除原始世界目录后仍能恢复", check_r13_restore_after_world_deleted),
    ("R14 独立新进程恢复", check_r14_restore_in_new_process),
    ("R17 未定序端点、残缺与身份冲突：阻塞原因恢复前后一致", check_r17_blockers_survive_restore),
    ("R18 同一时刻多条事件：不虚构先后", check_r18_same_instant_events_keep_no_order),
    ("持久化拒绝规则：世界目录、.git、覆盖、目录", check_persistence_refusals),
    ("R04 修改运行实例：原始世界文件不变", check_r04_runtime_changes_leave_world_files_untouched),
    ("R11 修改快照嵌套数据：不污染快照或其他实例", check_r11_mutating_snapshot_data_does_not_pollute),
    ("依赖方向锁：runtime 不碰判定层与折叠实现，PR 01 不反向依赖", check_dependency_direction_lock),
    ("只读锁：除显式快照路径外没有写调用", check_read_only_lock),
    ("无硬编码锁：实现里没有灰港的 id 与 examples 路径", check_no_hardcoded_fixture),
    ("原子提交 commit_all、状态版本与执行来源 ref", check_atomic_commit_all_and_state_version),
    ("R19 直接改共享基础状态：被拒绝，其他实例与缓存不受影响", check_r19_shared_state_cannot_be_mutated),
    ("R20 初始化后改外部传入的 WorldState：实例与缓存不受影响", check_r20_external_state_cannot_pollute_after_init),
    ("R27 已知上界为未知时同样缓存，不重复扫描", check_r27_unknown_horizon_is_cached),
    ("R29 运行身份与快照身份混用：明确拒绝", check_r29_identity_types_are_not_mixable),
    ("R21 整数时间往返：内容指纹稳定", check_r21_integer_time_round_trip_keeps_fingerprint),
    ("R22 大整数与混合数字类型：不静默丢精度", check_r22_large_and_mixed_numbers_do_not_lose_precision),
    ("R23 世界时间早于已知上界或锚定状态矛盾：加载时拒绝", check_r23_clock_invariants_rejected_on_load),
    ("R24 来源指纹与基础状态不符：拒绝", check_r24_source_fingerprint_must_match_base_state),
    ("R25 变更来源未注册：恢复时同样拒绝", check_r25_unregistered_origin_rejected_on_restore),
    ("R26 覆盖层与变更历史不一致：拒绝", check_r26_overrides_must_match_history),
    ("R28 并发保存同一路径：只允许一个成功", check_r28_concurrent_save_allows_only_one),
    ("R30 已知上界与基础时间线绑定：过低、过高、错误为 None、伪造", check_r30_horizon_is_bound_to_base_timeline),
    ("R31 嵌套容器在载入时规范化，首次序列化即稳定", check_r31_nested_values_are_normalized_at_load),
    ("真正共享同一基础状态的两个实例", check_shared_base_two_instances),
    ("直接构造的 Snapshot 对象不能绕过恢复入口的语义校验", check_direct_snapshot_object_cannot_bypass),
    ("覆盖层顺序规范化，变更历史保留提交顺序", check_overlay_order_is_canonical_and_history_keeps_order),
    ("直接构造的内存快照不能绕过来源绑定与覆盖层重放", check_in_memory_snapshot_cannot_bypass_semantics),
    ("身份类型拒绝空值与错误类型", check_identity_rejects_empty_and_wrong_types),
    ("写失败时只清理本次调用创建的文件", check_save_cleanup_only_removes_own_file),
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
