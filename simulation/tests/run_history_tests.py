#!/usr/bin/env python3
"""simulation/history（可能历史、分支隔离与检查点）独立回归套件。"""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import os  # noqa: E402  (used below via module global)
import subprocess
import sys
import tempfile
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import load_world_state  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.runtime.deltas import StateDelta, EXECUTOR_WRITE_TOKEN  # noqa: E402
from simulation.cognition import BeliefPolicy, CognitionSnapshot  # noqa: E402
from simulation.runtime.identity import RuntimeId, content_fingerprint  # noqa: E402
from simulation.runtime.serde import canonical_json  # noqa: E402
from simulation.execution import EventProposal, ExecutionEngine  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.execution.rules import EffectSpec  # noqa: E402
from simulation.execution.conditions import ConditionResult  # noqa: E402
from simulation.cognition import BeliefClaim, VisibilityRule  # noqa: E402
from simulation import Status  # noqa: E402
from simulation.history import (  # noqa: E402
    AuditLog, Branch, BranchFrozenError, BranchStateError, ChainSequence, Checkpoint, CheckpointCycleError,
    CheckpointDepthError, CheckpointError, CheckpointId, CheckpointMismatchError, CheckpointStore,
    DeltaCheckpoint, DuplicateCheckpointError, DuplicateHistoryError, HistoryId, HistoryManager,
    HistorySnapshot, HistorySnapshotError, IdentityError, ManagedCognitionEngine, ManagedRuntime,
    MissingCheckpointError, OverlayMap, RuleVersionError, as_history_id, clone_cognition,
    load_history_snapshot, new_history_id, save_history_snapshot, CheckpointMismatchError,
)

BODY = "正文" * 80


def _fm(lines):
    return "---\n" + "\n".join(lines) + f"\n---\n\n{BODY}\n"


def card(eid, type_="character", extra=""):
    lines = [f"id: {eid}", f"title: {eid}", f"type: {type_}", "author: t",
             "date: 2026-01-01", "status: canon", "load_bearing: false",
             "canon_refs: []", "conflicts_with: []", "depends_on: []",
             "superseded_by: null", "ai_assisted: false"]
    if extra:
        lines.append(extra.rstrip("\n"))
    return _fm(lines)


def ev_card(eid, kind, *, ws=1.0, by=(), to=(), obj=()):
    lines = [f"id: {eid}", f"title: {eid}", "type: event", "author: t",
             "date: 2026-01-01", "status: canon", "load_bearing: false",
             f"when_sort: {ws}", f"event_kind: {kind}"]
    for name, ids in (("by", by), ("to", to), ("object", obj)):
        if ids:
            lines.append(f"{name}:")
            lines.extend(f"- {x}" for x in ids)
    return _fm(lines)


def history_files():
    return {
        "licheng": card("licheng", extra="owns:\n- tongdeng"),
        "wangwu": card("wangwu"),
        "zhangsan": card("zhangsan"),
        "zhaoliu": card("zhaoliu"),
        "tongdeng": card("tongdeng", "item"),
        "matou": card("matou", "location"),
        "cangku": card("cangku", "location"),
        "ev-custody": ev_card("ev-custody", "custody", by=("licheng",),
                              to=("licheng",), obj=("tongdeng",)),
        "ev-ml": ev_card("ev-ml", "move", obj=("licheng",), to=("matou",)),
        "ev-mw": ev_card("ev-mw", "move", obj=("wangwu",), to=("matou",)),
        "ev-mz": ev_card("ev-mz", "move", obj=("zhangsan",), to=("matou",)),
        "ev-mzl": ev_card("ev-mzl", "move", obj=("zhaoliu",), to=("matou",)),
        "ev-mo": ev_card("ev-mo", "move", obj=("tongdeng",), to=("matou",)),
    }


def make_world(tmp: Path, files=None) -> Path:
    root = Path(tmp) / f"world-{len(list(Path(tmp).glob('world-*')))}"
    (root / "entries").mkdir(parents=True, exist_ok=True)
    for name, text in (files or history_files()).items():
        (root / "entries" / f"{name}.md").write_text(text, encoding="utf-8")
    return root


def make_rt(tmp: Path, now=5.0):
    world = make_world(tmp)
    rt = create_runtime(load_world_state(world))
    if now is not None:
        rt.advance_clock(now)
    return rt, world


def make_manager(tmp: Path, *, mode="single", history_id="root", visibility_rules=()):
    source, world = make_rt(tmp)
    manager = HistoryManager(mode=mode)
    root = manager.create_root(source, history_id=history_id,
                               execution_rules=[CustodyTransferRule()],
                               visibility_rules=visibility_rules)
    return manager, root, source, world


def delta(subject="tongdeng", value="cangku", axis="location"):
    return StateDelta(subject=subject, axis=axis, value=value,
                      origin="test-support", reason="history test", at=5.0)


def custody_proposal(event_id, actor="licheng", receiver="wangwu", at=5):
    return EventProposal(event_id=event_id, event_type="custody_transfer", actor=actor,
        participants=(("receiver", receiver),), objects=("tongdeng",),
        at=at, location="matou", origin="test")


def transfer(rt, event_id="ev-live", receiver="wangwu"):
    return ExecutionEngine(rt, rules=[CustodyTransferRule()]).execute(
        custody_proposal(event_id, receiver=receiver, at=rt.clock().now), rt)


def message(eng, mid, value, *, deliver_at=6, correction_scope=None):
    return eng.send_message(
        message_id=mid, sender="src", receiver="s",
        claims=[BeliefClaim("custodian", "tongdeng", value, fact_time=5)],
        deliver_at=deliver_at, sent_time=5, update_mode="correct",
        correction_scope=correction_scope)


def check_h01():
    hid = HistoryId("root-a")
    assert str(hid) == "root-a", "字段 history_id 应保留显式合法值"
    assert as_history_id(hid) is hid, "字段 history_id 同类包装应原样返回"


def check_h02():
    for bad in ("", "has space", "line\nbreak", "x" * 129, None, 7):
        try:
            HistoryId(bad)
        except IdentityError:
            pass
        else:
            raise AssertionError(f"字段 history_id 非法值未拒绝：{bad!r}")


def check_h03():
    try:
        as_history_id(RuntimeId("runtime-a"))
    except IdentityError:
        pass
    else:
        raise AssertionError("字段 history_id 不得接受 RuntimeId")
    assert HistoryId("same") != CheckpointId("same"), "字段 identity 类型边界丢失"


def check_h04():
    ids = {new_history_id() for _ in range(100)}
    assert len(ids) == 100, "字段 history_id 随机生成出现重复"
    assert all(len(x.value) == 32 for x in ids), "字段 history_id 应使用独立 UUID"


def check_h11():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        parent = ManagedRuntime.from_runtime(source)
        child = parent.clone_for_branch()
        child.commit(delta())
        assert child.override("location", "tongdeng").value == "cangku", \
            "字段 overrides 子分支提交未生效"
        assert parent.override("location", "tongdeng") is None, \
            "字段 overrides 子分支污染父历史"
        assert len(parent.changes()) == 0 and len(child.changes()) == 1, \
            "字段 changes 父子的可变历史未隔离"


def check_h12():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        parent = ManagedRuntime.from_runtime(source)
        child = parent.clone_for_branch()
        child.advance_clock(8.0)
        assert parent.clock().now == 5.0 and child.clock().now == 8.0, \
            "字段 clock 分支推进互相污染"


def check_h13():
    first = ChainSequence(("a", "b"))
    second = ChainSequence.from_tail(first.tail_node)
    second.append("c")
    assert tuple(first) == ("a", "b") and tuple(second) == ("a", "b", "c"), \
        "字段 event_prefix 持久链写入污染共享前缀"
    assert first.tail_node is second.tail_node.prev, \
        "字段 shared_prefix 分叉未复用同一不可变尾节点"
    assert second[-2:] == ("b", "c") and second[-1] == "c", \
        "字段 event_prefix 索引或切片错误"


def check_h14():
    parent = OverlayMap({"a": 1, "b": 2})
    child = parent.clone()
    assert child.head is parent.head and child.base is parent.base, \
        "字段 shared_overlay 克隆未共享不可变前缀"
    child["a"] = 3
    del child["b"]
    child["c"] = 4
    assert dict(parent) == {"a": 1, "b": 2}, "字段 overrides 父映射被写时复制污染"
    assert dict(child) == {"a": 3, "c": 4}, "字段 overrides 子映射更新或删除错误"
    assert child.base is parent.base, "字段 shared_overlay 未共享不可变底表"


def check_h30():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        rt = ManagedRuntime.from_runtime(source)
        rt.lock_frozen()
        for call in ((lambda: rt.commit(delta())),
                     (lambda: rt.advance_clock(6.0))):
            try:
                call()
            except BranchFrozenError:
                pass
            else:
                raise AssertionError("字段 lifecycle 冻结后仍允许修改")
        assert rt.clock().now == 5.0 and not rt.changes(), \
            "字段 frozen_state 冻结拒绝修改时状态被改变"


def check_h17():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        transfer(source, "ev-parent")
        parent = ManagedRuntime.from_runtime(source)
        child = parent.clone_for_branch()
        assert child.execution_records() == parent.execution_records(), \
            "字段 event_prefix 子历史未继承父事件"
        assert child.execution_lookup("ev-parent") is parent.execution_lookup("ev-parent"), \
            "字段 shared_events 已提交冻结记录未共享"
        transfer(child, "ev-child")
        assert parent.execution_lookup("ev-child") is None, \
            "字段 execution_index 子事件污染父去重状态"


def check_h18():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        parent = ManagedRuntime.from_runtime(source)
        left = parent.clone_for_branch()
        right = parent.clone_for_branch()
        transfer(left, "ev-same")
        result = transfer(right, "ev-same")
        assert result.status == "Committed", "字段 execution_index 兄弟历史误判重复事件"
        assert len(left.execution_records()) == len(right.execution_records()) == 1, \
            "字段 event_history 同 ID 分支事件未分别记账"


def check_h23():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        rt = ManagedRuntime.from_runtime(source)
        eng = ManagedCognitionEngine(rt)
        claim = BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)
        eng.grant_initial("s", [claim], at_time=1)
        other_rt = rt.clone_for_branch()
        other = clone_cognition(eng, other_rt)
        other.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                            at_time=2, update_mode="correct")
        assert eng.view_for("s").current_value("custodian", "tongdeng") == "licheng", \
            "字段 beliefs.evidence 兄弟历史共享主体信念"
        assert other.view_for("s").current_value("custodian", "tongdeng") == "wangwu", \
            "字段 beliefs.evidence 子历史修正未生效"
        old = eng._minds["s"]
        new = other._minds["s"]
        assert old.evidence is not new.evidence and old.observations is not new.observations, \
            "字段 cognition_containers 分叉共享了可变容器"
        assert old.observations[0] is new.observations[0], \
            "字段 shared_cognition_records 不可变观察未共享"


def check_h26():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        rt = ManagedRuntime.from_runtime(source)
        eng = ManagedCognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=1)],
                            at_time=1)
        message(eng, "Z-first", "wangwu")
        message(eng, "A-second", "licheng")
        other_rt = rt.clone_for_branch()
        other = clone_cognition(eng, other_rt)
        other_rt.advance_clock(6)
        other.deliver_due()
        assert other.view_for("s").current_value("custodian", "tongdeng") == "licheng", \
            "字段 pending_order 分叉遗漏或重排未投递消息"
        assert eng.pending_delivery_count() == 2 and other.pending_delivery_count() == 0, \
            "字段 pending_deliveries 子历史投递污染父历史"


def check_h34():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        rt = ManagedRuntime.from_runtime(source)
        eng = ManagedCognitionEngine(rt)
        eng.lock_frozen()
        for call in ((lambda: eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng")], at_time=1)),
                     (lambda: message(eng, "frozen", "wangwu")),
                     (lambda: eng.deliver_due())):
            try:
                call()
            except BranchFrozenError:
                pass
            else:
                raise AssertionError("字段 lifecycle 冻结认知旧引用仍可修改")


def check_h42():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        rt = ManagedRuntime.from_runtime(source)
        eng = ManagedCognitionEngine(rt)
        eng.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)],
                            at_time=1)
        transfer(rt, "ev-before-checkpoint")
        shared_tail = rt._execution_ledger.tail_node
        message(eng, "Z-first", "wangwu")
        message(eng, "A-second", "licheng")
        cp = Checkpoint.capture("history-a", rt, eng, execution_rules=[CustodyTransferRule()])
        rt.advance_clock(9)
        message(eng, "later", "zhaoliu", deliver_at=10)
        restored_rt, restored_eng = cp.restore()
        assert restored_rt.clock().now == 5.0, "字段 checkpoint.clock 被父历史后来推进污染"
        assert restored_eng.pending_delivery_count() == 2, \
            "字段 checkpoint.pending 恢复材料受后来消息影响"
        restored_rt.advance_clock(6)
        restored_eng.deliver_due()
        assert restored_eng.view_for("s").current_value("custodian", "tongdeng") == "licheng", \
            "字段 checkpoint.pending_order 检查点恢复改变同刻消息信念"
        assert restored_rt._execution_ledger.tail_node is shared_tail, \
            "字段 checkpoint.shared_prefix 恢复未复用不可变历史前缀"


def check_h36():
    log = AuditLog()
    first = log.record("fork", "history-a", reason="研究另一种调拨", details={"candidate": "history-b"})
    second = log.record("freeze", "history-b", reason="暂停计算")
    assert first.sequence == 1 and second.sequence == 2, "字段 audit.sequence 管理审计顺序错误"
    assert first.origin == "simulator-management", "字段 audit.origin 管理来源未独立标记"
    assert log.records()[0].to_dict()["details"] == {"candidate": "history-b"}, \
        "字段 audit.details 管理原因或来源丢失"


def check_h05():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, source, _ = make_manager(tmp)
        source.commit(delta())
        assert root.runtime.override("location", "tongdeng") is None, \
            "字段 root_ownership 外部原运行引用绕过管理器修改根历史"
        assert root.lifecycle == "active" and root.designation == "candidate", \
            "字段 root_state 根历史默认状态错误"
        assert root.parent_history_id is None and root.history_id.value == "root", \
            "字段 root_identity 根历史身份或父引用错误"
        assert manager.get("root") is root, "字段 history_registry 根历史未注册"


def check_h06():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.execute_event(EventProposal(event_id="ev-before", event_type="custody_transfer",
            actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
            at=5, location="matou", origin="test"))
        child = manager.fork("root", history_id="child", reason="测试分叉")
        assert child.parent_history_id == "root" and child.fork_point.event_prefix_length == 1, \
            "字段 fork_point 当前节点分叉未精确绑定事件前缀"
        assert child.runtime.execution_records() == root.runtime.execution_records(), \
            "字段 event_prefix 子历史未继承当前事件"
        assert root.designation == "candidate" and child.designation == "candidate", \
            "字段 designation 分叉暗中改变正式指定"


def check_h07():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        cp = manager.save_checkpoint("root")
        root.execute_event(EventProposal(event_id="ev-later", event_type="custody_transfer",
            actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
            at=5, location="matou", origin="test"))
        root.advance_clock(8)
        child = manager.fork("root", history_id="child", at_checkpoint_id=cp)
        assert len(child.runtime.execution_records()) == 0 and child.runtime.clock().now == 5.0, \
            "字段 fork_point 已保存检查点分叉错误使用父当前状态"
        assert child.fork_checkpoint_id == str(cp.checkpoint_id), "字段 fork_checkpoint 绑定来源丢失"


def check_h08():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        first = manager.save_checkpoint("root")
        root.execute_event(EventProposal(event_id="ev-same-time", event_type="custody_transfer",
            actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
            at=5, location="matou", origin="test"))
        second = manager.save_checkpoint("root")
        assert first != second, "字段 checkpoint_id 同刻不同前缀被合并"
        assert manager.checkpoint(second).fork_point.event_prefix_length == 1, \
            "字段 fork_point 同刻第二事件前缀丢失"
        assert manager.checkpoint(first).fork_point.clock_now == \
            manager.checkpoint(second).fork_point.clock_now == 5.0, \
            "字段 fork_point 同刻夹具未成立"


def check_h09():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        other = manager.fork("root", history_id="other")
        cp = manager.save_checkpoint("other")
        try:
            manager.fork("root", at_checkpoint_id=cp)
        except CheckpointMismatchError:
            pass
        else:
            raise AssertionError("字段 fork_point 接受属于其他父历史的检查点")


def check_h10():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.fork("root", history_id="duplicate")
        try:
            manager.fork("root", history_id="duplicate")
        except DuplicateHistoryError:
            pass
        else:
            raise AssertionError("字段 history_id 重复身份被覆盖")


def check_h19():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        child.runtime.commit(delta())
        root.runtime.commit(delta(value="matou"))
        assert child.runtime.override("location", "tongdeng").value == "cangku", \
            "字段 overrides 子分支值错误"
        assert root.runtime.override("location", "tongdeng").value == "matou", \
            "字段 overrides 父分支值错误"


def check_h20():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        child = manager.fork("root", history_id="child")
        child.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=2)],
                            at_time=2, update_mode="correct")
        assert root.cognition.view_for("s").current_value("custodian", "tongdeng") == "licheng", \
            "字段 beliefs 子修正污染父历史"
        assert root.cognition._minds["s"]._by_key is not child.cognition._minds["s"]._by_key, \
            "字段 cognition_index 深层索引仍共享"


def check_h21():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        left = manager.fork("root", history_id="left")
        right = manager.fork("root", history_id="right")
        proposal = EventProposal(event_id="ev-both", event_type="custody_transfer",
            actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
            at=5, location="matou", origin="test")
        assert left.execute_event(proposal).status == "Committed", "字段 execution 左分支未提交"
        assert right.execute_event(proposal).status == "Committed", "字段 execution 右分支被误判重复"


def check_h22():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        result = root.execute_event(EventProposal(event_id="ev-reject", event_type="custody_transfer",
            actor="wangwu", participants=(("receiver", "zhangsan"),), objects=("tongdeng",),
            at=5, location="matou", origin="test"))
        assert result.status == "Rejected", "字段 execution_result 非法交接夹具未拒绝"
        assert root.assessment_state == "unassessed" and root.lifecycle == "active", \
            "字段 assessment_state 单次拒绝被错误解释为历史不可能"


def check_h27():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        root.send_message(message_id="m", sender="src", receiver="s",
            claims=[BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)],
            deliver_at=6, sent_time=5, update_mode="correct")
        child = manager.fork("root", history_id="child")
        did = child.cognition.deliveries()[0].delivery_id
        child.cognition.reschedule_delivery(did, 9)
        assert root.cognition.deliveries()[0].deliver_at == 6, \
            "字段 deliveries 子历史改期污染父历史"
        assert child.cognition.deliveries()[0].deliver_at == 9, "字段 deliveries 子历史改期未生效"


def check_h28():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        root.execute_event(EventProposal(event_id="ev-later", event_type="custody_transfer",
            actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
            at=5, location="matou", origin="test"))
        assert child.cognition.consumed_count == 0, "字段 cognition_progress 父后来事件污染子游标"
        root.cognition.sync()
        assert child.cognition.consumed_count == 0, "字段 cognition_progress 父同步污染子游标"


def check_h31():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        root.send_message(message_id="m", sender="src", receiver="s", claims=[], deliver_at=6, sent_time=5)
        manager.freeze("root")
        assert root.lifecycle == "frozen" and root.runtime.clock().now == 5.0, \
            "字段 lifecycle 冻结未保留时钟"
        assert root.cognition.pending_delivery_count() == 1, "字段 pending 冻结丢失未投递消息"
        assert root.assessment_state == "unassessed", "字段 assessment_state 冻结被当作逻辑否定"


def check_h32():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.freeze("root")
        for call in ((lambda: root.advance_clock(6)), (lambda: root.sync_cognition()),
                     (lambda: root.runtime.advance_clock(6))):
            try:
                call()
            except BranchFrozenError:
                pass
            else:
                raise AssertionError("字段 lifecycle 冻结历史仍允许修改")
        root.runtime = root.runtime.clone_for_branch()
        root.cognition = clone_cognition(root.cognition, root.runtime)
        try:
            root.advance_clock(6)
        except BranchFrozenError:
            pass
        else:
            raise AssertionError("字段 lifecycle 新运行实例绕过冻结分支管理态")


def check_h33():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.send_message(message_id="m", sender="src", receiver="s", claims=[], deliver_at=6, sent_time=5)
        manager.freeze("root")
        old_rt = root.runtime
        manager.resume("root")
        assert root.lifecycle == "active" and root.runtime is not old_rt, \
            "字段 runtime_reference 恢复未建立新实例"
        assert root.runtime.clock().now == 5.0 and root.cognition.pending_delivery_count() == 1, \
            "字段 resume 恢复自动推进时间或投递消息"
        root.advance_clock(6)
        root.deliver_due()
        assert root.cognition.pending_delivery_count() == 0, "字段 resume 恢复后无法继续运行"


def check_h35():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.freeze("root")
        cp_id = root.recovery_checkpoint_id
        del manager._checkpoints[cp_id]
        try:
            manager.resume("root")
        except MissingCheckpointError:
            pass
        else:
            raise AssertionError("字段 recovery_checkpoint 缺失材料仍继续恢复")
        assert root.lifecycle == "frozen" and root.recovery_checkpoint_id == cp_id, \
            "字段 recovery_failure 恢复失败破坏原冻结历史"


def check_h37():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        manager.designate_committed("root")
        manager.designate_committed("child")
        assert root.designation == "candidate" and child.designation == "committed", \
            "字段 designation 单历史模式未切换正式轨迹"
        assert manager.get("root") is root, "字段 designation 原正式历史被删除"


def check_h38():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, mode="multi")
        child = manager.fork("root", history_id="child")
        manager.designate_committed(("root", "child"))
        assert {root.designation, child.designation} == {"committed"}, \
            "字段 designation 多历史模式不能同时指定多条正式轨迹"


def check_h39():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, mode="research")
        child = manager.fork("root", history_id="child")
        assert manager.committed() == (), "字段 mode 研究模式强制指定正式历史"
        before = manager.history_content_fingerprint("root")
        manager.designate_committed("child")
        assert manager.history_content_fingerprint("root") == before, \
            "字段 world_state 管理模式修改了世界内容"


def check_h40():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.set_author_lock("root", True)
        manager.freeze("root")
        assert root.author_locked and root.lifecycle == "frozen", \
            "字段 author_lock 锁定与生命周期被压缩为一个状态"
        manager.resume("root")
        assert root.author_locked and root.runtime.clock().now == 5.0, \
            "字段 author_lock 作者保护被错误解释为时间停止或自动解锁"


def check_h41():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.record_external_assessment("root", "excluded_by_external_proof",
                                           reason="外部证明", proof_ref="proof-1")
        assert root.assessment_state == "excluded_by_external_proof", \
            "字段 assessment_state 外部评估未登记"
        manager.freeze("root")
        assert root.assessment_state == "excluded_by_external_proof", \
            "字段 assessment_state 冻结篡改已有外部评估"
        try:
            manager.record_external_assessment("root", "logically_impossible")
        except BranchStateError:
            pass
        else:
            raise AssertionError("字段 assessment_state 接受无证明能力的自动不可能标签")


def check_h56():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        left = manager.fork("root", history_id="left")
        right = manager.fork("root", history_id="right")
        assert left.history_id != right.history_id, "字段 history_id 相同状态错误合并历史"
        assert manager.objective_state_fingerprint("left") == manager.objective_state_fingerprint("right"), \
            "字段 objective_state 相同初态指纹应一致"
        assert manager.compare("left", "right").identities_equal is False, \
            "字段 comparison 状态相同被当成身份相同"


def check_h62():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        grand = manager.fork("child", history_id="grand")
        manager.fork("root", history_id="sibling")
        assert manager.ancestors("grand") == ("child", "root"), "字段 lineage 祖先链错误"
        assert manager.children_of("root") == ("child", "sibling"), "字段 lineage 直接子历史错误"
        assert manager.common_ancestor("grand", "sibling") == "root", "字段 lineage 最近共同祖先错误"
        assert len(manager.common_prefix("grand", "sibling")) == 0, "字段 common_prefix 共同过去错误"
        root.execute_event(EventProposal(event_id="ev-root-later", event_type="custody_transfer",
            actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
            at=5, location="matou", origin="test"))
        assert len(manager.common_prefix("grand", "sibling")) == 0, \
            "字段 common_prefix 父历史后来推进改变分叉时共同过去"
        manager.freeze("root")
        assert child.lifecycle == grand.lifecycle == "active", "字段 lifecycle 冻结祖先影响活跃后代"


def resign_history_document(document):
    body = {key: value for key, value in document.items() if key != "integrity"}
    document["integrity"] = content_fingerprint(canonical_json(body))
    return document


def check_h43():
    store = CheckpointStore()
    base = DeltaCheckpoint.create("base", operations=({"op": "set", "path": ["grain"], "value": 10},))
    store.register(base)
    child = DeltaCheckpoint.create("child", parent=base,
        operations=({"op": "set", "path": ["grain"], "value": 4},
                    {"op": "set", "path": ["decision"], "value": "qinghe"}))
    store.register(child)
    assert store.resolve("child") == {"grain": 4, "decision": "qinghe"}, \
        "字段 delta_payload 增量检查点展开错误"
    material = store.materialize("child", checkpoint_id="material")
    store.register(material)
    assert material.parent_checkpoint_id is None, "字段 checkpoint_depth 物化仍依赖父检查点"
    assert store.resolve("material") == {"grain": 4, "decision": "qinghe"}, \
        "字段 materialized_payload 物化改变内容"


def check_h44():
    store = CheckpointStore()
    orphan = DeltaCheckpoint.create("orphan", parent_id="missing", parent_digest="x",
        operations=({"op": "set", "path": ["x"], "value": 1},))
    store.register(orphan)
    try:
        store.resolve("orphan")
    except MissingCheckpointError:
        pass
    else:
        raise AssertionError("字段 parent_checkpoint 缺失检查点却继续恢复")


def check_h45():
    store = CheckpointStore()
    base = DeltaCheckpoint.create("base", operations=({"op": "set", "path": ["x"], "value": 1},))
    store.register(base)
    bad = DeltaCheckpoint.create("bad", parent_id=str(base.checkpoint_id), parent_digest="0" * 64,
        operations=({"op": "set", "path": ["y"], "value": 2},))
    store.register(bad)
    try:
        store.resolve("bad")
    except CheckpointMismatchError:
        pass
    else:
        raise AssertionError("字段 parent_digest 错误父内容绑定未拒绝")


def check_h46():
    store = CheckpointStore()
    a = DeltaCheckpoint.create("a", parent_id="b", parent_digest="x")
    b = DeltaCheckpoint.create("b", parent_id="a", parent_digest="y")
    store.register(a)
    store.register(b)
    try:
        store.resolve("a")
    except CheckpointCycleError:
        pass
    else:
        raise AssertionError("字段 parent_checkpoint 循环依赖未拒绝")


def check_h47():
    store = CheckpointStore()
    first = DeltaCheckpoint.create("same", operations=({"op": "set", "path": ["x"], "value": 1},))
    second = DeltaCheckpoint.create("same", operations=({"op": "set", "path": ["x"], "value": 2},))
    store.register(first)
    try:
        store.register(second)
    except DuplicateCheckpointError:
        pass
    else:
        raise AssertionError("字段 checkpoint_id 重复身份被覆盖")


def check_h48():
    store = CheckpointStore(max_depth=2)
    previous = None
    for index in range(4):
        current = DeltaCheckpoint.create(f"cp-{index}", parent=previous,
            operations=({"op": "set", "path": [f"k{index}"], "value": index},))
        store.register(current)
        previous = current
    try:
        store.resolve("cp-3")
    except CheckpointDepthError:
        pass
    else:
        raise AssertionError("字段 checkpoint_depth 过深依赖链未拒绝")


def _snapshot_case(tmp):
    manager, root, _, world = make_manager(tmp)
    root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
    root.execute_event(EventProposal(event_id="ev-snapshot", event_type="custody_transfer",
        actor="licheng", participants=(("receiver", "wangwu"),), objects=("tongdeng",),
        at=5, location="matou", origin="test"))
    child = manager.fork("root", history_id="child")
    message(child.cognition, "Z-first", "wangwu")
    message(child.cognition, "A-second", "licheng")
    return manager, child, world


def check_h49():
    with tempfile.TemporaryDirectory() as tmp:
        manager, child, _ = _snapshot_case(tmp)
        snap = HistorySnapshot.capture(child, audit_records=manager.audit_records())
        restored = HistoryManager.from_snapshot(snap.document(), execution_rules=[CustodyTransferRule()])
        branch = restored.get("child")
        assert branch.parent_history_id == "root" and not restored.parent_present("child"), \
            "字段 lineage_parent 独立快照未如实标记父材料缺失"
        assert branch.runtime.clock().now == child.runtime.clock().now, "字段 snapshot.clock 恢复不一致"
        assert branch.cognition.view_for("s").to_json() == child.cognition.view_for("s").to_json(), \
            "字段 snapshot.cognition 独立恢复改变主体认知"
        assert restored.history_content_fingerprint("child") == manager.history_content_fingerprint("child"), \
            "字段 snapshot.history 历史内容指纹不一致"
        branch.advance_clock(6)
        branch.deliver_due()
        child.advance_clock(6)
        child.deliver_due()
        assert branch.cognition.view_for("s").to_json() == child.cognition.view_for("s").to_json(), \
            "字段 snapshot.pending_order 恢复后同刻消息顺序改变"


def check_h50():
    with tempfile.TemporaryDirectory() as tmp:
        _, child, _ = _snapshot_case(tmp)
        document = HistorySnapshot.capture(child).document()
        document["current_point"]["event_prefix_length"] += 1
        resign_history_document(document)
        for entry in (lambda: HistoryManager.from_snapshot(document, execution_rules=[CustodyTransferRule()]),
                      lambda: HistoryManager(mode="research").restore_snapshot_dict(
                          document, execution_rules=[CustodyTransferRule()])):
            try:
                entry()
            except HistorySnapshotError:
                pass
            else:
                raise AssertionError("字段 current_point.event_prefix 完整性重算后仍绕过前缀语义校验")
        bad_fork = HistorySnapshot.capture(child).document()
        bad_fork["fork_point"]["checkpoint_content_digest"] = "0" * 64
        resign_history_document(bad_fork)
        try:
            HistoryManager.from_snapshot(bad_fork, execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 fork_point.checkpoint_digest 分叉检查点摘要未核验")


def check_h70():
    with tempfile.TemporaryDirectory() as tmp:
        source_manager, child, _ = _snapshot_case(tmp)
        document = HistorySnapshot.capture(child,
            audit_records=source_manager.audit_records()).document()
        target, root, _, _ = make_manager(Path(tmp) / "target")
        existing_audit = tuple(record.audit_id for record in target.audit_records())
        target.restore_snapshot_dict(document, execution_rules=[CustodyTransferRule()])
        after = tuple(record.audit_id for record in target.audit_records())
        assert all(audit_id in after for audit_id in existing_audit), \
            "字段 management_audit 恢复新历史替换已有管理审计"
        assert target.get("root") is root and target.get("child").parent_history_id == "root", \
            "字段 history_registry 恢复破坏已有分支"


def check_h51():
    class CustodyV2(CustodyTransferRule):
        version = 2

    with tempfile.TemporaryDirectory() as tmp:
        manager, _, _ = _snapshot_case(tmp)
        document = HistorySnapshot.capture(manager.get("root")).document()
        try:
            HistoryManager.from_snapshot(document, execution_rules=[CustodyV2()])
        except RuleVersionError:
            pass
        else:
            raise AssertionError("字段 rule_versions 恢复忽略规则版本差异")


def check_h52():
    with tempfile.TemporaryDirectory() as tmp:
        _, child, _ = _snapshot_case(tmp)
        path = Path(tmp) / "history.json"
        snap = HistorySnapshot.capture(child)
        save_history_snapshot(snap, path)
        loaded = load_history_snapshot(path)
        restored = HistoryManager.from_snapshot(loaded.document(), execution_rules=[CustodyTransferRule()])
        assert restored.get("child").runtime.execution_records() == child.runtime.execution_records(), \
            "字段 file_snapshot 文件恢复事件不一致"
        document = loaded.document()
        document["current_point"]["event_prefix_length"] += 1
        resign_history_document(document)
        path.write_text(json.dumps(document), encoding="utf-8")
        try:
            HistoryManager.from_snapshot(load_history_snapshot(path).document(),
                                         execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 file_snapshot 文件入口绕过语义校验")


def check_h53():
    with tempfile.TemporaryDirectory() as tmp:
        _, child, _ = _snapshot_case(tmp)
        path = Path(tmp) / "history.json"
        save_history_snapshot(HistorySnapshot.capture(child), path)
        code = """
import json, sys
from simulation.history import HistoryManager, load_history_snapshot
from simulation.execution.custody import CustodyTransferRule
m = HistoryManager.from_snapshot(load_history_snapshot(sys.argv[1]).document(),
                                 execution_rules=[CustodyTransferRule()])
b = m.get('child')
print(json.dumps({'time': b.runtime.clock().now,
                  'events': len(b.runtime.execution_records()),
                  'custodian': b.runtime.override('custodian', 'tongdeng').value}, sort_keys=True))
"""
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        result = subprocess.run([sys.executable, "-c", code, str(path)], cwd=ROOT, env=env,
                                capture_output=True, text=True, timeout=30)
        assert result.returncode == 0, f"字段 cross_process 子进程恢复失败：{result.stderr}"
        assert json.loads(result.stdout) == {"time": 5.0, "events": 1, "custodian": "wangwu"}, \
            "字段 cross_process 跨进程恢复内容不一致"


def check_h54():
    with tempfile.TemporaryDirectory() as tmp:
        manager, child, _ = _snapshot_case(tmp)
        manager.freeze("child")
        document = HistorySnapshot.capture(child, audit_records=manager.audit_records()).document()
        restored = HistoryManager.from_snapshot(document, execution_rules=[CustodyTransferRule()])
        branch = restored.get("child")
        assert branch.lifecycle == "frozen", "字段 lifecycle 冻结快照恢复后暗中激活"
        try:
            branch.advance_clock(6)
        except BranchFrozenError:
            pass
        else:
            raise AssertionError("字段 lifecycle 冻结快照恢复后仍可修改"
        )
        restored.resume("child")
        assert branch.runtime.clock().now == 5.0, "字段 resume 显式恢复自动推进时钟"


def check_h55():
    with tempfile.TemporaryDirectory() as tmp:
        manager, child, _ = _snapshot_case(tmp)
        document = HistorySnapshot.capture(child).document()
        try:
            manager.restore_snapshot_dict(document, execution_rules=[CustodyTransferRule()])
        except DuplicateHistoryError:
            pass
        else:
            raise AssertionError("字段 history_id 内存恢复覆盖已有同 ID 历史")


def participant_rules():
    return [VisibilityRule(rule_id="participant", event_type="custody_transfer",
        observation_type="participant", receiver_mode="roles", match_roles=("actor", "receiver"),
        priority=10, visible_fields=("custodian", "place", "objects"), label="交接双方")]


def check_h15():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        children = [manager.fork("root", history_id=f"child-{index}") for index in range(10)]
        assert all(child.runtime._base is root.runtime._base for child in children), \
            "字段 shared_base 基础世界被重复物化"
        assert all(child.runtime.state() is root.runtime.state() for child in children), \
            "字段 shared_base 只读世界未共享"
        original_state = ManagedRuntime.state
        calls = []
        def counted_state(self):
            calls.append(str(self.runtime_id))
            return original_state(self)
        ManagedRuntime.state = counted_state
        try:
            manager.fork("root", history_id="no-base-rescan")
        finally:
            ManagedRuntime.state = original_state
        assert calls == [], "字段 shared_base 分叉仍通过认知构造扫描基础属性表"
        child = manager.get("no-base-rescan")
        assert child.cognition._hist_state.base is root.cognition._hist_state.base, \
            "字段 shared_hist_state 历史位置基础索引未共享"
        child.execute_event(custody_proposal("ev-hist-state"))
        assert len(child.cognition._hist_state) == len(root.cognition._hist_state), \
            "字段 shared_hist_state 子历史事件不应改变根索引长度"
        root.execute_event(custody_proposal("ev-hist-root", actor="licheng", receiver="zhangsan"))
        assert root.cognition._hist_state[("custodian", "tongdeng")] == "zhangsan" and \
            child.cognition._hist_state[("custodian", "tongdeng")] == "wangwu", \
            "字段 shared_hist_state 写时覆盖索引相互污染"


def check_h16():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        tail = child.runtime._changes.tail_node
        assert child.runtime.changes() == () and child.runtime._changes.tail_node is tail, \
            "字段 first_read 首次读取物化或改写持久链"
        child.runtime.commit(delta())
        assert child.runtime._changes.tail_node.prev is tail, \
            "字段 first_write 首次写入未仅追加一个持久节点"
        child.runtime.commit(delta(value="matou"))
        assert len(child.runtime.changes()) == 2 and len(root.runtime.changes()) == 0, \
            "字段 repeated_write 连续演化污染父历史"


def check_h24():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        left = manager.fork("root", history_id="left")
        right = manager.fork("root", history_id="right")
        left.execute_event(custody_proposal("ev-left"))
        assert len(left.cognition.observations_of("wangwu")) == 1, \
            "字段 observations 左分支合法观察未生成"
        assert right.cognition.observations_of("wangwu") == (), \
            "字段 observations 左分支观察污染兄弟历史"


def check_h25():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        child = manager.fork("root", history_id="child")
        message(child.cognition, "correct", "wangwu")
        child.advance_clock(6)
        child.deliver_due()
        assert len(child.cognition.revisions_of("s")) == 1, "字段 revisions 子历史修正未记录"
        assert root.cognition.revisions_of("s") == (), "字段 revisions 子历史修正污染父历史"


def check_h29():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        child.cognition.instantiate_subject("child-only")
        assert child.cognition.created_subjects() == ("child-only",), "字段 subjects 子主体未建立"
        assert root.cognition.created_subjects() == (), "字段 subjects 子主体污染父历史"


def check_h57():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        left = manager.fork("root", history_id="left")
        manager.fork("root", history_id="right")
        left.execute_event(custody_proposal("ev-left"))
        diff = manager.compare("left", "right")
        assert [(x["axis"], x["subject"], x["left"], x["right"]) for x in diff.objective] == [
            ("custodian", "tongdeng", "wangwu", "licheng")], \
            "字段 comparison.objective 客观状态差异错误"


def check_h58():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        left = manager.fork("root", history_id="left")
        manager.fork("root", history_id="right")
        left.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)], at_time=5)
        right = manager.get("right")
        right.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=5)], at_time=5)
        diff = manager.compare("left", "right")
        assert len(diff.beliefs) == 1 and diff.beliefs[0][0] == "s" and not diff.cognition_equal, \
            "字段 comparison.beliefs 主体信念差异丢失"


def check_h59():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        left = manager.fork("root", history_id="left")
        manager.fork("root", history_id="right")
        left.execute_event(custody_proposal("ev-left"))
        diff = manager.compare("left", "right")
        assert [item[0] for item in diff.observations] == ["licheng", "wangwu"], \
            "字段 comparison.observations 可见信息差异错误"


def check_h60():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.send_message(message_id="m", sender="src", receiver="s", claims=[], deliver_at=6, sent_time=5)
        left = manager.fork("root", history_id="left")
        manager.fork("root", history_id="right")
        left.advance_clock(6)
        left.deliver_due()
        diff = manager.compare("left", "right")
        assert diff.messages["left"][0]["status"] == "delivered" and \
            diff.messages["right"][0]["status"] == "pending", \
            "字段 comparison.messages 投递状态差异错误"


def check_h61():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        direct = manager.fork("root", history_id="direct")
        indirect = manager.fork("root", history_id="indirect")
        direct.execute_event(custody_proposal("ev-direct", receiver="zhangsan"))
        indirect.execute_event(custody_proposal("ev-first", receiver="wangwu"))
        indirect.execute_event(custody_proposal("ev-second", actor="wangwu", receiver="zhangsan"))
        assert direct.runtime.override("custodian", "tongdeng").value == \
            indirect.runtime.override("custodian", "tongdeng").value == "zhangsan", \
            "字段 final_state 相同终局夹具未成立"
        diff = manager.compare("direct", "indirect")
        assert diff.objective_state_equal and not diff.event_history_equal and not diff.identities_equal, \
            "字段 comparison 相同现在抹去不同过去"
        assert diff.events["left_only"] == ("ev-direct",) and \
            diff.events["right_only"] == ("ev-first", "ev-second"), "字段 comparison.events 中间过程丢失"


def check_h63():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        parent = "root"
        for index in range(20):
            manager.fork(parent, history_id=f"deep-{index}")
            parent = f"deep-{index}"
        for index in range(50):
            manager.fork("root", history_id=f"wide-{index}")
        assert len(manager.ancestors(parent)) == 20, "字段 lineage 深层祖先链错误"
        assert len(manager.children_of("root")) == 51, "字段 lineage 宽层直接子历史错误"


def check_h64():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child")
        grand = manager.fork("child", history_id="grand")
        manager.freeze("root")
        manager.freeze("child")
        manager.resume("grand")  # 活跃历史重复恢复应无操作
        assert grand.lifecycle == "active" and child.lifecycle == "frozen", \
            "字段 resume 恢复一代覆盖其他历史"
        manager.resume("child")
        assert child.runtime.clock().now == 5.0 and root.lifecycle == "frozen", \
            "字段 resume 恢复子代覆盖父代"


def check_h65():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.execute_event(custody_proposal("ev-common"))
        manager.fork("root", history_id="old-child")
        root.execute_event(custody_proposal("ev-root-later", actor="wangwu", receiver="zhangsan"))
        manager.fork("root", history_id="new-child")
        prefix = manager.common_prefix("old-child", "new-child")
        assert tuple(str(record.event_id) for record in prefix) == ("ev-common",), \
            "字段 common_prefix 未按分叉检查点截取共同过去"
        cp = manager.divergence_checkpoint("old-child", "new-child")
        assert cp.fork_point.event_prefix_length == 1, "字段 divergence_checkpoint 分歧点错误"


def check_h66():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="child", origin="counterfactual", reason="研究")
        diff = manager.compare("root", "child")
        assert diff.rules_and_origin["left"]["origin"] == "author" and \
            diff.rules_and_origin["right"]["origin"] == "counterfactual", \
            "字段 comparison.origin 管理来源差异丢失"
        assert child.reason == "研究" and child.rule_versions == (("custody-transfer", 1),), \
            "字段 history.reason 或 rule_versions 丢失"


def check_h67():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        left = manager.fork("root", history_id="left")
        right = manager.fork("root", history_id="right")
        left.execute_event(custody_proposal("ev-left", receiver="zhangsan"))
        right.execute_event(custody_proposal("ev-r1"))
        right.execute_event(custody_proposal("ev-r2", actor="wangwu", receiver="zhangsan"))
        assert manager.objective_state_fingerprint("left") == manager.objective_state_fingerprint("right"), \
            "字段 objective_fingerprint 当前客观状态应相同"
        assert manager.history_content_fingerprint("left") != manager.history_content_fingerprint("right"), \
            "字段 history_fingerprint 不同事件链被合并"
        assert manager.cognition_fingerprint("left") == manager.cognition_fingerprint("right"), \
            "字段 cognition_fingerprint 无认知差异时不应不同"


def check_h68():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        for index in range(5):
            manager.save_checkpoint("root")
            root.execute_event(custody_proposal(f"ev-{index}",
                actor="licheng" if index % 2 == 0 else "wangwu",
                receiver="wangwu" if index % 2 == 0 else "licheng"))
        expected = manager.history_content_fingerprint("root")
        manager.freeze("root")
        manager.resume("root")
        assert manager.history_content_fingerprint("root") == expected, \
            "字段 long_recovery 长期检查点后恢复改变历史内容"
        assert len(root.runtime.execution_records()) == 5, "字段 long_recovery 事件重复消费或丢失"
        message(root.cognition, "cache-invalidation", "wangwu", deliver_at=10)
        before = manager.save_checkpoint("root")
        delivery = next(d for d in root.cognition.deliveries()
                        if d.message_id == "cache-invalidation")
        root.cognition.reschedule_delivery(delivery.delivery_id, 11)
        after = manager.save_checkpoint("root")
        assert before.fork_point.checkpoint_content_digest != after.fork_point.checkpoint_content_digest, \
            "字段 checkpoint_cache 认知改期后复用了过期摘要"


def check_h69():
    views = []
    for pair in ((("Z", "wangwu"), ("A", "licheng")),
                 (("A", "wangwu"), ("Z", "licheng"))):
        with tempfile.TemporaryDirectory() as tmp:
            manager, root, _, _ = make_manager(tmp)
            root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=1)], at_time=1)
            for mid, value in pair:
                message(root.cognition, mid, value)
            child = manager.fork("root", history_id="child")
            child.advance_clock(6)
            child.deliver_due()
            views.append(child.cognition.view_for("s").to_json())
            assert child.cognition.view_for("s").current_value("custodian", "tongdeng") == "licheng", \
                "字段 pending_order 隐藏编号交换改变后入队修正结果"
    assert views[0] == views[1], "字段 hidden_ids 仅后台编号不同导致主体完整视图不同"


class DispatchRule(CustodyTransferRule):
    rule_id = "test-dispatch"
    event_type = "test_dispatch"
    input_spec = "测试夹具：T3 前把粮食批次交给指定村，并消耗唯一运输令牌"

    def preconditions(self, proposal, world):
        base = super().preconditions(proposal, world)
        return (*base, ConditionResult("dispatch_deadline",
            Status.TRUE if proposal.at <= 3 else Status.FALSE, detail="T3 发车截止"),
            ConditionResult("transport_available",
                Status.TRUE if world.effective("custodian", "ship-token").value == "central"
                else Status.FALSE, detail="运输机会由 ship-token 的当前保管状态结算"),)

    def effects(self, proposal, world):
        return (EffectSpec("custodian", "grain", proposal.participant("receiver")),
                EffectSpec("custodian", "ship-token", "spent"))


class OneShotManagedCognition(ManagedCognitionEngine):
    failed_once = False

    def _deliver_one(self, delivery_id, now):
        delivery = self._deliveries.get(delivery_id)
        if delivery is not None and delivery.message_id == "B-retry" and not self.failed_once:
            self.failed_once = True
            raise RuntimeError("测试一次性异常")
        return super()._deliver_one(delivery_id, now)


def check_h71():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        for index in range(100):
            root.execute_event(custody_proposal(f"common-{index}",
                actor="licheng" if index % 2 == 0 else "wangwu",
                receiver="wangwu" if index % 2 == 0 else "licheng"))
        shared_base = root.runtime._base
        shared_tail = root.runtime._execution_ledger.tail_node
        children = [manager.fork("root", history_id=f"child-{index}") for index in range(100)]
        assert all(child.runtime._base is shared_base and
                   child.runtime._execution_ledger.tail_node is shared_tail for child in children), \
            "字段 structural_sharing 100 个分叉重复解析或复制事件前缀"
        for index, child in enumerate(children):
            child.execute_event(custody_proposal(f"unique-{index}", receiver="zhangsan"))
        assert all(child.runtime._execution_ledger.tail_node.prev is shared_tail for child in children), \
            "字段 marginal_nodes 每个分支不是只新增自己的事件节点"
        assert len(root.runtime.execution_records()) == 100, "字段 structural_sharing 子写入污染根历史"


def check_h72():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, world = make_manager(tmp)
        before = {str(path.relative_to(world)): hashlib.sha256(path.read_bytes()).hexdigest()
                  for path in world.rglob("*") if path.is_file()}
        child = manager.fork("root", history_id="child")
        child.execute_event(custody_proposal("ev-child"))
        manager.freeze("child")
        save_history_snapshot(HistorySnapshot.capture(child), Path(tmp) / "outside.json")
        after = {str(path.relative_to(world)): hashlib.sha256(path.read_bytes()).hexdigest()
                 for path in world.rglob("*") if path.is_file()}
        assert after == before, "字段 original_world 读取分叉或快照修改原始世界文件"


def check_h73():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.set_author_lock("root", True)
        manager.archive("root")
        assert root.lifecycle == "archived" and root.author_locked, "字段 archived 归档状态或保护丢失"
        try:
            root.advance_clock(6)
        except BranchFrozenError:
            pass
        else:
            raise AssertionError("字段 archived 归档历史仍可修改")
        manager.resume("root")
        assert root.lifecycle == "active" and root.author_locked, "字段 archived 恢复丢失作者保护"


def check_h74():
    for path in (ROOT / "simulation" / "history").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            for name in names:
                assert name.split(".")[0] not in {"spine", "judges", "store", "canonlint"}, \
                    f"字段 dependency_direction {path.name} 反向依赖 {name}"
        text = path.read_text(encoding="utf-8")
        for experimental in ("licheng", "wangwu", "tongdeng", "qinghe", "baishi"):
            assert experimental not in text, f"字段 hardcoded_ids {path.name} 硬编码 {experimental}"


def check_h75():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        before_view = root.cognition.view_for("s").to_json()
        before_events = root.runtime.execution_records()
        manager.fork("root", history_id="child")
        manager.designate_committed("root")
        manager.set_author_lock("root", True)
        manager.record_external_assessment("root", "marked_possible", reason="外部登记")
        manager.freeze("root")
        assert root.runtime.execution_records() == before_events, "字段 world_events 管理操作污染世界内事件"
        assert root.cognition.view_for("s").to_json() == before_view, "字段 beliefs 管理操作改变人物认知"
        assert len(manager.audit_records()) >= 6, "字段 management_audit 管理操作未独立留痕"


def experiment_a_world(tmp):
    files = history_files()
    files.update({
        "central": card("central", extra="owns:\n- grain\n- ship-token"),
        "qinghe": card("qinghe"), "baishi": card("baishi"), "spent": card("spent"),
        "grain": card("grain", "item"), "ship-token": card("ship-token", "item"),
        "ev-grain-custody": ev_card("ev-grain-custody", "custody", by=("central",),
                                    to=("central",), obj=("grain",)),
        "ev-token-custody": ev_card("ev-token-custody", "custody", by=("central",),
                                    to=("central",), obj=("ship-token",)),
    })
    for index, entity in enumerate(("central", "qinghe", "baishi", "spent", "grain", "ship-token")):
        kind = "move"
        files[f"ev-position-{index}"] = ev_card(f"ev-position-{index}", kind, obj=(entity,), to=("matou",))
    world = make_world(tmp, files)
    source = create_runtime(load_world_state(world))
    source.advance_clock(1)
    manager = HistoryManager(mode="research")
    root = manager.create_root(source, history_id="root", execution_rules=[DispatchRule()])
    root.advance_clock(3)
    return manager, root


def dispatch_proposal(event_id, receiver, at=3):
    return EventProposal(event_id=event_id, event_type="test_dispatch", actor="central",
        participants=(("receiver", receiver),), objects=("grain",), at=at,
        location="matou", origin="test")


def check_experiment_a():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root = experiment_a_world(tmp)
        a = manager.fork("root", history_id="A")
        b = manager.fork("root", history_id="B")
        c = manager.fork("root", history_id="C")
        d = manager.fork("root", history_id="D")
        assert a.execute_event(dispatch_proposal("dispatch", "qinghe")).status == "Committed", \
            "字段 experiment_A 青河调拨未提交"
        assert a.execute_event(dispatch_proposal("second-dispatch", "baishi")).status == "Rejected", \
            "字段 experiment_A.transport 同一历史重复使用唯一运输机会"
        assert b.execute_event(dispatch_proposal("dispatch", "baishi")).status == "Committed", \
            "字段 experiment_A 白石调拨被另一分支消耗机会"
        assert a.runtime.override("custodian", "grain").value == "qinghe" and \
            b.runtime.override("custodian", "grain").value == "baishi" and \
            c.runtime.override("custodian", "grain") is None, \
            "字段 experiment_A.resources 各村资源结算互相污染"
        assert a.runtime.override("custodian", "ship-token").value == "spent" and \
            b.runtime.override("custodian", "ship-token").value == "spent" and \
            d.runtime.override("custodian", "ship-token") is None, \
            "字段 experiment_A.transport 运输机会结算不独立"
        d.send_message(message_id="investigation", sender="investigator", receiver="s",
            claims=[BeliefClaim("report", "grain", "needs-review", fact_time=2)],
            deliver_at=3, sent_time=2)
        d.advance_clock(3)
        d.deliver_due()
        assert d.cognition.view_for("s").current_value("report", "grain") == "needs-review" and \
            a.cognition.view_for("s").messages == (), "字段 experiment_A.cognition 调查消息跨历史泄露"
        assert manager.common_prefix("A", "B") == (), "字段 experiment_A.common_past 共同过去被修改"
        for history_id in ("A", "B", "C", "D"):
            expected = manager.history_content_fingerprint(history_id)
            manager.freeze(history_id)
            manager.resume(history_id)
            assert manager.history_content_fingerprint(history_id) == expected, \
                f"字段 experiment_A.resume {history_id} 冻结恢复改变历史"
        late = manager.fork("root", history_id="late")
        late.advance_clock(4)
        result = late.execute_event(dispatch_proposal("late-dispatch", "qinghe", at=4))
        assert result.status == "Rejected" and late.assessment_state == "unassessed", \
            "字段 experiment_A.deadline 截止时间或拒绝语义错误"
        assert manager.compare("A", "B").event_history_equal is False, \
            "字段 event_history_equal 同 ID 不同接收者被误判相同历史"


def check_experiment_b():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=1)], at_time=1)
        message(root.cognition, "inflight", "wangwu")
        a = manager.fork("root", history_id="A")
        b = manager.fork("root", history_id="B")
        c = manager.fork("root", history_id="C")
        a.advance_clock(6)
        a.deliver_due()
        did_b = b.cognition.deliveries()[0].delivery_id
        b.cognition.reschedule_delivery(did_b, 8)
        b.advance_clock(6)
        b.deliver_due()
        did_c = c.cognition.deliveries()[0].delivery_id
        c.cognition.fail_delivery(did_c)
        c.advance_clock(6)
        c.deliver_due()
        assert manager.objective_state_fingerprint("A") == manager.objective_state_fingerprint("B") == \
            manager.objective_state_fingerprint("C"), "字段 experiment_B.objective 客观物品状态应相同"
        assert a.cognition.view_for("s").current_value("custodian", "tongdeng") == "wangwu", \
            "字段 experiment_B.A 按时送达未形成信念"
        assert b.cognition.view_for("s").current_value("custodian", "tongdeng") == "zhangsan" and \
            b.cognition.deliveries()[0].status == "pending", "字段 experiment_B.B 改期仍提前送达"
        assert c.cognition.view_for("s").current_value("custodian", "tongdeng") == "zhangsan" and \
            c.cognition.deliveries()[0].status == "failed", "字段 experiment_B.C 失败仍形成新信念"
        assert len({manager.cognition_fingerprint(x) for x in ("A", "B", "C")}) == 3, \
            "字段 experiment_B.cognition 相同客观状态错误共享认知"


def check_experiment_c():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        direct = manager.fork("root", history_id="direct")
        indirect = manager.fork("root", history_id="indirect")
        direct.execute_event(custody_proposal("direct-transfer", receiver="zhangsan"))
        indirect.execute_event(custody_proposal("first-transfer", receiver="wangwu"))
        indirect.execute_event(custody_proposal("second-transfer", actor="wangwu", receiver="zhangsan"))
        assert direct.runtime.override("custodian", "tongdeng").value == \
            indirect.runtime.override("custodian", "tongdeng").value == "zhangsan", \
            "字段 experiment_C.final 终局保管不同"
        assert indirect.cognition.observations_of("wangwu") != () and \
            direct.cognition.observations_of("wangwu") == (), "字段 experiment_C.memory 中间观察者记忆丢失"
        diff = manager.compare("direct", "indirect")
        assert diff.objective_state_equal and not diff.event_history_equal and \
            not diff.cognition_equal and diff.future_behavior_equivalence == "not-proven", \
            "字段 experiment_C.comparison 状态、历史、认知或未来等价维度混淆"


def check_experiment_d():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.execute_event(custody_proposal("ev-g0"))
        child = manager.fork("root", history_id="child")
        root.execute_event(custody_proposal("ev-g1", actor="wangwu", receiver="zhangsan"))
        child.execute_event(custody_proposal("ev-c0", actor="wangwu", receiver="zhaoliu"))
        grand = manager.fork("child", history_id="grand")
        child.execute_event(custody_proposal("ev-c1", actor="zhaoliu", receiver="wangwu"))
        assert manager.ancestors("grand") == ("child", "root"), "字段 experiment_D.lineage 三代关系错误"
        assert tuple(str(r.event_id) for r in grand.runtime.execution_records()) == \
            ("ev-g0", "ev-c0"), "字段 experiment_D.isolation 父历史后来事件污染子历史"
        manager.freeze("root")
        assert child.lifecycle == grand.lifecycle == "active", "字段 experiment_D.freeze 冻结祖父影响后代"
        manager.freeze("child")
        manager.resume("grand")
        manager.resume("child")
        assert len(manager.get("child").runtime.execution_records()) == 3 and \
            len(grand.runtime.execution_records()) == 2, "字段 experiment_D.resume 恢复一代覆盖另一代"
        assert len(manager.common_prefix("grand", "root")) == 1, \
            "字段 experiment_D.common_past 祖先当前状态取代分叉时共同过去"


def setup_experiment_e(tmp):
    manager, root, _, _ = make_manager(tmp)
    root.cognition = OneShotManagedCognition(root.runtime)
    root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "zhangsan", fact_time=1)], at_time=1)
    message(root.cognition, "Z-first", "wangwu", deliver_at=7)
    message(root.cognition, "A-second", "licheng", deliver_at=7, correction_scope="value")
    message(root.cognition, "B-retry", "zhaoliu", deliver_at=6)
    message(root.cognition, "R-rescheduled", "wangwu", deliver_at=8)
    message(root.cognition, "U-pending", "zhangsan", deliver_at=9)
    did_r = next(d.delivery_id for d in root.cognition.deliveries() if d.message_id == "R-rescheduled")
    root.cognition.reschedule_delivery(did_r, 7)
    root.advance_clock(6)
    root.deliver_due()
    retry = next(d for d in root.cognition.deliveries() if d.message_id == "B-retry")
    assert retry.status == "pending" and root.cognition._delivery_errors, \
        "字段 experiment_E.fixture 一次性异常夹具未生效"
    return manager, root


def finish_experiment_e(branch):
    branch.advance_clock(7)
    branch.deliver_due()
    branch.deliver_due()
    branch.advance_clock(8)
    branch.deliver_due()
    return {
        "view": branch.cognition.view_for("s").to_json(),
        "observations": [{key: value for key, value in o.to_dict().items() if key != "history_ref"}
                         for o in branch.cognition.observations_of("s")],
        "revisions": [r.to_dict() for r in branch.cognition.revisions_of("s")],
        "deliveries": [d.to_dict() for d in branch.cognition.deliveries()],
        "pending": branch.cognition._pending_queue.enqueue_seq_map(),
        "errors": list(branch.cognition._delivery_errors),
    }


def check_experiment_e():
    outcomes = []
    for mode in ("continuous", "freeze", "snapshot", "fork"):
        with tempfile.TemporaryDirectory() as tmp:
            manager, root = setup_experiment_e(tmp)
            if mode == "freeze":
                manager.freeze("root")
                branch = manager.resume("root")
            elif mode == "snapshot":
                document = HistorySnapshot.capture(root).document()
                restored = HistoryManager.from_snapshot(document, execution_rules=[CustodyTransferRule()])
                branch = restored.get("root")
            elif mode == "fork":
                branch = manager.fork("root", history_id="child")
            else:
                branch = root
            outcomes.append(finish_experiment_e(branch))
    for mode, outcome in zip(("freeze", "snapshot", "fork"), outcomes[1:]):
        assert outcome == outcomes[0], f"字段 experiment_E.{mode} 存档恢复或分叉改变完整认知因果"


def record_ids(records):
    return tuple(str(record.event_id) for record in records)


def check_h76():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        assert root.execute_event(custody_proposal("ev-1", receiver="wangwu")).status == "Committed"
        a = manager.fork("root", history_id="A")
        assert root.execute_event(custody_proposal("ev-2", actor="wangwu", receiver="licheng")).status == "Committed"
        b = manager.fork("root", history_id="B")
        assert a.execute_event(custody_proposal("ev-a1", actor="wangwu", receiver="zhangsan")).status == "Committed"
        assert b.execute_event(custody_proposal("ev-b1", actor="licheng", receiver="zhaoliu")).status == "Committed"
        a1 = manager.fork("A", history_id="A1")
        b1 = manager.fork("B", history_id="B1")
        for left, right in ((a, b), (a1, b1)):
            forward = record_ids(manager.common_prefix(left.history_id, right.history_id))
            backward = record_ids(manager.common_prefix(right.history_id, left.history_id))
            assert forward == backward == ("ev-1",), \
                f"字段 common_prefix 交换对称或共同过去错误：{forward} / {backward}"
            assert manager.divergence_checkpoint(left.history_id, right.history_id) == \
                manager.divergence_checkpoint(right.history_id, left.history_id), \
                "字段 divergence_checkpoint 交换参数后结果不同"


def check_h77():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        left = manager.fork("root", history_id="left")
        right = manager.fork("root", history_id="right")
        left.execute_event(custody_proposal("same-id", receiver="wangwu"))
        right.execute_event(custody_proposal("same-id", receiver="zhangsan"))
        diff = manager.compare("left", "right")
        assert record_ids(left.runtime.execution_records()) == record_ids(right.runtime.execution_records()), \
            "字段 history_ids 同 ID 反例夹具未成立"
        assert diff.event_history_equal is False, "字段 event_history_equal 同 ID 不同内容被判相同"


def _root_and_child_documents(tmp):
    manager, root, _, _ = make_manager(tmp)
    root.execute_event(custody_proposal("ev-prefix"))
    child = manager.fork("root", history_id="child")
    root_doc = HistorySnapshot.capture(root).document()
    child_doc = HistorySnapshot.capture(child, audit_records=manager.audit_records()).document()
    return root_doc, child_doc


def check_h78():
    for order in ("child-first", "parent-first"):
        with tempfile.TemporaryDirectory() as tmp:
            root_doc, child_doc = _root_and_child_documents(tmp)
            manager = HistoryManager(mode="research")
            docs = (child_doc, root_doc) if order == "child-first" else (root_doc, child_doc)
            for document in docs:
                manager.restore_snapshot_dict(document, execution_rules=[CustodyTransferRule()])
            child = manager.get("child")
            assert child.fork_checkpoint is not None, "字段 fork_checkpoint 恢复未建立实际检查点"
            assert manager.parent_present("child"), f"字段 lineage_connected {order} 未重连父历史"
            assert record_ids(manager.common_prefix("child", "root")) == ("ev-prefix",), \
                f"字段 common_prefix {order} 重连后共同过去错误"


def check_h79():
    with tempfile.TemporaryDirectory() as tmp:
        _, child_doc = _root_and_child_documents(tmp)
        other_files = history_files()
        other_files["different"] = card("different")
        other_world = make_world(Path(tmp) / "other", other_files)
        other_source = create_runtime(load_world_state(other_world))
        other_source.advance_clock(5)
        manager = HistoryManager(mode="research")
        manager.create_root(other_source, history_id="root", execution_rules=[CustodyTransferRule()])
        manager.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
        assert not manager.parent_present("child"), "字段 parent_present 同名异源父历史被错误连接"
        assert manager.ancestors("child") == () and manager.common_prefix("child", "root") == (), \
            "字段 lineage_connected 异源父历史仍给出共同过去"
        assert manager.children_of("root") == (), "字段 lineage_connected 异源父历史 children 错误连接"


def check_h80():
    manager = HistoryManager(mode="research")
    try:
        manager._validate_no_lineage_cycle({"a": "b", "b": "a"})
    except HistorySnapshotError:
        pass
    else:
        raise AssertionError("字段 lineage_cycle 跨快照导入循环未拒绝")
    try:
        manager._validate_no_lineage_cycle({"self": "self"})
    except HistorySnapshotError:
        pass
    else:
        raise AssertionError("字段 lineage_cycle 自父引用未拒绝")
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        child = manager.fork("root", history_id="original-child")
        doc_first = HistorySnapshot.capture(Branch(
            history_id="P", parent_history_id="root", runtime=child.runtime,
            cognition=child.cognition, execution_rules=child.execution_rules,
            fork_checkpoint=child.fork_checkpoint)).document()
        doc_second = HistorySnapshot.capture(Branch(
            history_id="root", parent_history_id="P", runtime=child.runtime,
            cognition=child.cognition, execution_rules=child.execution_rules,
            fork_checkpoint=child.fork_checkpoint)).document()
        target = HistoryManager(mode="research")
        target.restore_snapshot_dict(doc_first, execution_rules=[CustodyTransferRule()])
        try:
            target.restore_snapshot_dict(doc_second, execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 lineage_cycle 先后导入两个快照形成循环")


def check_h81():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        root.execute_event(custody_proposal("ev-visibility"))
        document = HistorySnapshot.capture(root).document()
        try:
            HistoryManager.from_snapshot(document, execution_rules=[CustodyTransferRule()])
        except RuleVersionError:
            pass
        else:
            raise AssertionError("字段 visibility_rules 恢复后继续运行却缺少原规则")
        wrong_policy = BeliefPolicy(default_message_mode="correct")
        try:
            HistoryManager.from_snapshot(document, execution_rules=[CustodyTransferRule()],
                                         visibility_rules=participant_rules(), policy=wrong_policy)
        except RuleVersionError:
            pass
        else:
            raise AssertionError("字段 belief_policy 不兼容策略被恢复")
        read_only = HistoryManager.from_snapshot(document, purpose="read_only",
            execution_rules=[CustodyTransferRule()]).get("root")
        assert read_only.read_only and read_only.validation_scope == "partial-rules", \
            "字段 restoration_scope 只读恢复未标注部分规则"
        try:
            read_only.advance_clock(6)
        except BranchStateError:
            pass
        else:
            raise AssertionError("字段 read_only 只读恢复历史仍允许修改")
        full = HistoryManager.from_snapshot(document, execution_rules=[CustodyTransferRule()],
                                            visibility_rules=participant_rules()).get("root")
        assert full.validation_scope == "full-rules" and not full.read_only, \
            "字段 validation_scope 完整规则恢复标注错误"
        bad = HistorySnapshot.capture(manager.get("root")).document()
        bad["current_point"]["checkpoint_content_digest"] = "0" * 64
        resign_history_document(bad)
        try:
            HistoryManager.from_snapshot(bad, purpose="read_only")
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 current_point.checkpoint_content_digest 只读恢复跳过完整摘要核验")


def check_h82():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        source = root.runtime
        manager.create_root(source, history_id="committed", designation="committed")
        for call in (
            lambda: manager.create_root(source, history_id="committed-2", designation="committed"),
            lambda: manager.fork("root", designation="committed"),
        ):
            try:
                call()
            except BranchStateError:
                pass
            else:
                raise AssertionError("字段 designation 单历史模式创建入口绕过正式数量约束")
        switched = manager.fork("root", history_id="switched", designation="committed", switch=True)
        assert switched.designation == "committed" and manager.get("committed").designation == "candidate", \
            "字段 designation switch=True 未显式切换正式身份"
        document = HistorySnapshot.capture(switched).document()
        try:
            other = HistoryManager(mode="single")
            other.create_root(source, history_id="other", designation="committed")
            other.restore_snapshot_dict(document, execution_rules=[CustodyTransferRule()])
        except DuplicateHistoryError:
            raise AssertionError("字段 designation 测试夹具身份意外重复")
        except BranchStateError:
            pass
        else:
            raise AssertionError("字段 designation 恢复入口未拒绝额外正式历史")
        for field in ("lifecycle", "designation", "author_locked", "assessment_state"):
            try:
                setattr(root, field, None)
            except AttributeError:
                pass
            else:
                raise AssertionError(f"字段 {field} 可直接赋值绕过管理审计")


def check_h83():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.record_external_assessment("root", "excluded_by_external_proof",
                                           reason="库存证明不含该可能性", proof_ref="proof://A/17")
        document = HistorySnapshot.capture(root).document()
        try:
            restored = HistoryManager.from_snapshot(document, purpose="read_only").get("root")
        except HistorySnapshotError as e:
            raise AssertionError("字段 assessment_record 排除理由或证明引用丢失") from e
        assert restored.assessment_state == "excluded_by_external_proof", "字段 assessment_state 排除状态丢失"
        assert restored.assessment_record is not None and \
            restored.assessment_record["reason"] == "库存证明不含该可能性" and \
            restored.assessment_record["proof_ref"] == "proof://A/17", \
            "字段 assessment_record 排除理由或证明引用丢失"
        bad = HistorySnapshot.capture(root).document()
        bad["assessment_state"] = "invented-state"
        resign_history_document(bad)
        try:
            HistoryManager.from_snapshot(bad, purpose="read_only")
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 assessment_state 恢复接受非法状态")
        bad_proof = HistorySnapshot.capture(root).document()
        bad_proof["assessment_record"] = None
        resign_history_document(bad_proof)
        try:
            HistoryManager.from_snapshot(bad_proof, purpose="read_only")
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 assessment_record 逻辑排除缺失证明仍恢复")


def check_h84():
    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(tmp)
        transfer(source, "ev-old")
        rt = ManagedRuntime.from_runtime(source)
        shared_base = rt._overrides.base
        old_value = rt.override("custodian", "tongdeng").value
        original_apply = rt._apply_deltas
        def apply_then_fail(items):
            original_apply(items)
            raise RuntimeError("测试注入提交后异常")
        rt._apply_deltas = apply_then_fail
        try:
            result = ExecutionEngine(rt, rules=[CustodyTransferRule()]).execute(
                custody_proposal("ev-fail", actor=old_value, receiver="zhangsan"), rt)
            assert result.status == "Error", "字段 transaction 异常注入未进入 Error 分支"
        finally:
            rt._apply_deltas = original_apply
        assert isinstance(rt._overrides, OverlayMap) and isinstance(rt._changes, ChainSequence) and \
            isinstance(rt._execution_ledger, ChainSequence) and isinstance(rt._execution_index, OverlayMap), \
            "字段 transaction_types 异常回滚把持久化容器换成普通 list/dict"
        assert rt.override("custodian", "tongdeng").value == old_value and \
            len(rt.execution_records()) == 1 and rt.execution_lookup("ev-fail") is None, \
            "字段 transaction_rollback 异常回滚未恢复内容"
        assert rt._overrides.base is shared_base, "字段 transaction_sharing 回滚破坏共享底表"


class _ProbeKey:
    comparisons = 0

    def __init__(self, value):
        self.value = value

    def __hash__(self):
        return self.value

    def __eq__(self, other):
        type(self).comparisons += 1
        return isinstance(other, _ProbeKey) and self.value == other.value


def check_h85():
    _ProbeKey.comparisons = 0
    mapping = OverlayMap()
    for index in range(400):
        mapping[_ProbeKey(index)] = index
    for index in range(400):
        assert mapping[_ProbeKey(index)] == index, "字段 overlay_value 查找值错误"
    assert _ProbeKey.comparisons < 20_000, \
        f"字段 index_comparisons 更新链查找随历史超线性增长：{_ProbeKey.comparisons}"


def check_h86():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        root.execute_event(custody_proposal("ev-sync-check"), sync_cognition=False)
        def forbidden():
            raise AssertionError("字段 cognition_sync 同步再次物化完整执行账本")
        root.runtime.execution_records = forbidden
        try:
            consumed = root.cognition.sync()
        finally:
            root.runtime.__dict__.pop("execution_records", None)
        assert consumed == 1 and root.cognition.consumed_count == 1, "字段 cognition_sync 增量同步结果错误"
        chain = ChainSequence(("a", "b", "c"))
        assert tuple(chain.iter_from(0)) == ("a", "b", "c") and tuple(chain.iter_from(1)) == ("b", "c"), \
            "字段 iter_from 链尾跳过的起始位置错误"


def check_h87():
    from simulation.tests.bench_history import write_output, fork_phase_stats
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "partial.json"
        write_output({"rows": [{"id": 1}]}, path, complete=False)
        assert path.exists(), "字段 benchmark_partial 未逐组合保存结果"
        partial = json.loads(path.read_text(encoding="utf-8"))
        assert partial["rows"] == [{"id": 1}] and partial["complete"] is False, \
            "字段 benchmark_partial 未逐组合保存结果"
        write_output({"rows": [{"id": 1}, {"id": 2}]}, path, complete=True)
        complete = json.loads(path.read_text(encoding="utf-8"))
        assert complete["complete"] is True and len(complete["rows"]) == 2, "字段 benchmark_complete 完成标记错误"
        phases = fork_phase_stats((0.1, 0.2, 0.3))
        assert phases["cold_seconds"] == 0.1 and phases["warm_median_seconds"] == 0.25, \
            "字段 cold_warm 未区分冷启动与已有缓存分叉"


def check_h88():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        root.execute_event(custody_proposal("ev-read-only"))
        document = HistorySnapshot.capture(root).document()
        read_only = HistoryManager.from_snapshot(document, purpose="read_only",
            execution_rules=[CustodyTransferRule()]).get("root")
        try:
            manager = HistoryManager.from_snapshot(document, purpose="read_only",
                execution_rules=[CustodyTransferRule()])
            read_only = manager.get("root")
            manager.fork("root", history_id="child-from-read-only")
        except BranchStateError:
            pass
        else:
            raise AssertionError("字段 read_only 只读历史分叉重新获得运行能力")


def check_h89():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        root.execute_event(custody_proposal("ev-rules"))
        document = HistorySnapshot.capture(root).document()
        read_only_manager = HistoryManager.from_snapshot(document, purpose="read_only",
            execution_rules=[CustodyTransferRule()])
        read_only = read_only_manager.get("root")
        exported = HistorySnapshot.capture(read_only).document()
        try:
            HistoryManager.from_snapshot(exported, purpose="run", execution_rules=[CustodyTransferRule()])
        except RuleVersionError:
            pass
        else:
            raise AssertionError("字段 validation_scope 只读历史再导出后遗忘规则需求")
        upgraded = HistoryManager.from_snapshot(exported, purpose="run",
            execution_rules=[CustodyTransferRule()], visibility_rules=participant_rules()).get("root")
        assert not upgraded.read_only and upgraded.validation_scope == "full-rules", \
            "字段 validation_scope 补齐并重新验证后未恢复完整运行资格"
        before_count = len(upgraded.cognition.observations_of("licheng"))
        assert upgraded.execute_event(custody_proposal(
            "ev-after-upgrade", actor="wangwu", receiver="licheng")).status == "Committed", \
            "字段 upgrade_event 升级后事件未成功"
        assert len(upgraded.cognition.observations_of("licheng")) == before_count + 1 and any(
            observation.source_event_id == "ev-after-upgrade"
            for observation in upgraded.cognition.observations_of("licheng")), \
            "字段 upgrade_observation 补齐后缺少 ev-after-upgrade 对应的新增观察"
        tampered = HistorySnapshot.capture(root).document()
        tampered["visibility_rule_versions"] = []
        resign_history_document(tampered)
        try:
            HistoryManager.from_snapshot(tampered, purpose="read_only")
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 registered_rules 外层规则声明与内嵌不一致仍恢复")
        inner_bad = HistorySnapshot.capture(root).document()
        inner_bad["cognition_document"]["cognition"]["registered_rules"] = []
        inner_body = {key: value for key, value in inner_bad["cognition_document"].items() if key != "integrity"}
        inner_bad["cognition_document"]["integrity"] = content_fingerprint(canonical_json(inner_body))
        resign_history_document(inner_bad)
        try:
            HistoryManager.from_snapshot(inner_bad, purpose="read_only")
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 registered_rules 内嵌规则声明被篡改后仍恢复")


def check_h90():
    for _ in range(16):
        with tempfile.TemporaryDirectory() as tmp:
            manager, root, _, _ = make_manager(tmp)
            root.advance_clock(6)
            a = manager.fork("root", history_id="A")
            root.advance_clock(7)
            b = manager.fork("root", history_id="B")
            for left, right in ((a, b), (b, a)):
                point = manager.divergence_checkpoint(left.history_id, right.history_id).fork_point
                assert point.clock_now == 6 and point.checkpoint_position == a.fork_point.checkpoint_position, \
                    f"字段 checkpoint_position 无新事件时共同过去取到较后时间：{point.to_dict()}"


def check_h91():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        early = manager.save_checkpoint("root")
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=5)], at_time=5)
        late = manager.save_checkpoint("root")
        a = manager.fork("root", at_checkpoint_id=early, history_id="A")
        b = manager.fork("root", at_checkpoint_id=late, history_id="B")
        point = manager.divergence_checkpoint("A", "B").fork_point
        assert point.clock_now == 5 and point.checkpoint_position == early.fork_point.checkpoint_position, \
            "字段 checkpoint_position 同刻不同认知进度未按稳定位置确定分歧点"


def check_h92():
    with tempfile.TemporaryDirectory() as tmp:
        _, child_doc = _root_and_child_documents(tmp)
        other_files = history_files()
        other_files["different"] = card("different")
        other_world = make_world(Path(tmp) / "other", other_files)
        other_source = create_runtime(load_world_state(other_world))
        other_source.advance_clock(5)
        manager = HistoryManager(mode="research")
        manager.create_root(other_source, history_id="root", execution_rules=[CustodyTransferRule()])
        imported = manager.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
        try:
            manager.fork("root", at_checkpoint_id=imported.fork_checkpoint_id)
        except CheckpointMismatchError:
            pass
        else:
            raise AssertionError("字段 fork_checkpoint 未连接父历史的检查点被用于跨世界分叉")

    with tempfile.TemporaryDirectory() as tmp:
        manager_a, root_a, _, _ = make_manager(Path(tmp) / "a")
        root_a.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        child_a = manager_a.fork("root", history_id="child")
        child_doc = HistorySnapshot.capture(child_a).document()
        manager_b, root_b, _, _ = make_manager(Path(tmp) / "b")
        root_b.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "wangwu", fact_time=1)], at_time=1)
        manager_b.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
        assert not manager_b.parent_present("child"), "字段 lineage_connected 初始信念不同的父历史被错误连接"


def check_h93():
    with tempfile.TemporaryDirectory() as tmp:
        _, child_doc = _root_and_child_documents(tmp)
        manager = HistoryManager(mode="research")
        manager.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
        try:
            manager.fork("child", history_id="root")
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 lineage_cycle 普通分叉用缺失父名制造循环")


def check_h94():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.designate_committed("root")
        audit_before = len(manager.audit_records())
        try:
            manager.fork("root", at_checkpoint_id="missing-checkpoint",
                         history_id="new-official", designation="committed", switch=True)
        except MissingCheckpointError:
            pass
        else:
            raise AssertionError("字段 designation 测试缺失检查点未失败")
        assert root.designation == "committed" and manager.committed() == ("root",), \
            "字段 designation 正式切换失败后取消原正式历史"
        assert len(manager.audit_records()) == audit_before and "new-official" not in manager._branches, \
            "字段 atomic_switch 失败切换留下管理审计或半创建分支"


def check_h95():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.freeze("root")
        other = manager.fork("root", history_id="other")
        other.advance_clock(6)
        other_cp = manager.save_checkpoint("other")
        for field in ("history_id", "parent_history_id", "fork_checkpoint",
                      "recovery_checkpoint_id", "recovery_checkpoint_digest"):
            try:
                setattr(root, field, str(other_cp.checkpoint_id))
            except AttributeError:
                pass
            else:
                raise AssertionError(f"字段 {field} 核心管理字段可直接修改")
        root._recovery_checkpoint_id = str(other_cp.checkpoint_id)
        try:
            manager.resume("root")
        except CheckpointMismatchError:
            pass
        else:
            raise AssertionError("字段 recovery_binding 错误恢复检查点仍改变冻结历史")
        assert root.lifecycle == "frozen" and root.runtime.clock().now == 5.0, \
            "字段 recovery_binding 拒绝错误恢复后冻结进度改变"
        same_history_wrong = manager.save_checkpoint("root")
        root._recovery_checkpoint_id = str(same_history_wrong.checkpoint_id)
        try:
            manager.resume("root")
        except CheckpointMismatchError:
            pass
        else:
            raise AssertionError("字段 recovery_binding 同历史不同内容的恢复检查点也被接受")


def check_h96():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        document = HistorySnapshot.capture(root).document()
        path = Path(tmp) / "semantics.json"
        save_history_snapshot(HistorySnapshot.from_document(document), path)
        for label, entry in (("memory", lambda: HistoryManager.from_snapshot(document)),
                             ("file", lambda: HistoryManager.from_snapshot(load_history_snapshot(path).document()))):
            try:
                entry()
            except RuleVersionError:
                pass
            else:
                raise AssertionError(f"字段 rule_versions 恢复入口 {label} 未拒绝缺失可见性规则")
        for label, loader in (("memory", HistorySnapshot.from_document(document)),
                              ("file", load_history_snapshot(path))):
            restored = HistoryManager.from_snapshot(loader.document(), purpose="read_only").get("root")
            assert restored.read_only, f"字段 read_only 恢复入口 {label} 行为不一致"


def check_h97():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.grant_initial("s", [BeliefClaim("custodian", "tongdeng", "licheng", fact_time=1)], at_time=1)
        child = manager.fork("root", history_id="A")
        message(root.cognition, "correction-later", "wangwu")
        root.advance_clock(6)
        root.deliver_due()
        assert root.cognition.revisions_of("s"), "字段 fixture 正常信念修正未产生修正记录"
        assert manager.parent_present("A"), "字段 lineage 正常信念修正后父历史连接断裂"
        assert manager.ancestors("A") == ("root",), "字段 ancestors 正常修正后祖先丢失"
        again = manager.fork("root", at_checkpoint_id=child.fork_checkpoint_id, history_id="A-again")
        assert again.history_id.value == "A-again", "字段 original_checkpoint 正常修正后原检查点无法使用"
        mind = root.cognition._minds["s"]
        first = mind.evidence[1]
        mind.evidence[1] = replace(first, value="zhaoliu")
        assert not manager.parent_present("A"), "字段 cognition_prefix 篡改初始证据内容仍被接受"


def check_h98():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        child = manager.fork("root", history_id="child")
        document = HistorySnapshot.capture(child).document()
        partial = HistoryManager.from_snapshot(document, purpose="read_only",
            execution_rules=[CustodyTransferRule()]).get("child")
        target, _, _, _ = make_manager(Path(tmp) / "target", visibility_rules=participant_rules())
        target.save_checkpoint("root")
        try:
            target.create_root(partial.cognition, history_id="root-from-cog")
        except BranchStateError:
            pass
        else:
            raise AssertionError("字段 read_only 从只读认知引擎创建根历史获得运行能力")
        try:
            target.create_root(partial.runtime, history_id="root-from-rt")
        except BranchStateError:
            pass
        else:
            raise AssertionError("字段 read_only 从只读运行引用创建根历史获得运行能力")
        target.restore_snapshot_dict(document, purpose="read_only", execution_rules=[CustodyTransferRule()])
        imported = target.get("child")
        try:
            target.fork("root", at_checkpoint_id=imported.fork_checkpoint_id,
                         history_id="from-partial-cp")
        except RuleVersionError:
            pass
        else:
            raise AssertionError("字段 checkpoint_rules 只读检查点未补齐规则仍产生可运行历史")
        completed = target.fork("root", at_checkpoint_id=imported.fork_checkpoint_id,
            history_id="from-full-cp", visibility_rules=participant_rules())
        assert completed.validation_scope == "full-rules" and len(completed.cognition._rules) == 1, \
            "字段 checkpoint_rules 补齐规则后未恢复完整资格"
        assert completed.execute_event(custody_proposal("ev-cp-rules")).status == "Committed"
        assert completed.cognition.observations_of("wangwu"), "字段 checkpoint_rules 补齐后仍未产生观察"


def check_h99():
    for order in ("parent-first", "child-first"):
        with tempfile.TemporaryDirectory() as tmp:
            manager, root, _, _ = make_manager(tmp)
            root.advance_clock(5)
            early = manager.save_checkpoint("root")
            a = manager.fork("root", at_checkpoint_id=early, history_id="A")
            root.advance_clock(6)
            manager.save_checkpoint("root")
            root.advance_clock(7)
            root_doc = HistorySnapshot.capture(root).document()
            child_doc = HistorySnapshot.capture(a).document()
            target = HistoryManager(mode="research")
            if order == "parent-first":
                target.restore_snapshot_dict(root_doc, execution_rules=[CustodyTransferRule()])
                target.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
            else:
                target.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
                target.restore_snapshot_dict(root_doc, execution_rules=[CustodyTransferRule()])
            assert target.parent_present("A"), f"字段 position_ceiling {order} 位置关系未保持"
            parent = target.get("root")
            new_cp = target.save_checkpoint("root")
            assert new_cp.fork_point.checkpoint_position > early.fork_point.checkpoint_position, \
                "字段 position_ceiling 跨快照后检查点位置从零重来"
            b = target.fork("root", history_id="B")
            point = target.divergence_checkpoint("A", "B").fork_point
            assert point.clock_now == 5 and point.checkpoint_position == early.fork_point.checkpoint_position, \
                f"字段 position_ceiling {order} 恢复后共同过去错误：{point.to_dict()}"


def check_h100():
    with tempfile.TemporaryDirectory() as tmp:
        manager_a, root_a, _, _ = make_manager(Path(tmp) / "a")
        message(root_a.cognition, "pending-only-in-a", "wangwu", deliver_at=9)
        child_a = manager_a.fork("root", history_id="child")
        child_doc = HistorySnapshot.capture(child_a).document()
        manager_b, _, _, _ = make_manager(Path(tmp) / "b")
        manager_b.save_checkpoint("root")
        manager_b.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
        assert not manager_b.parent_present("child"), "字段 pending_prefix 待投递消息不同的父历史被错误连接"
        try:
            manager_b.fork("root", at_checkpoint_id=child_a.fork_checkpoint_id)
        except CheckpointMismatchError:
            pass
        else:
            raise AssertionError("字段 pending_prefix 凭不同 pending 检查点凭空带入消息")

        root_b = manager_b.get("root")
        other_base = make_world(Path(tmp) / "base-b", {**history_files(), "base-only": card("base-only")})
        other_source = create_runtime(load_world_state(other_base))
        other_source.advance_clock(5)
        manager_other = HistoryManager(mode="research")
        other_root = manager_other.create_root(other_source, history_id="root",
                                               execution_rules=[CustodyTransferRule()])
        other_cp = manager_other.save_checkpoint("root")
        assert other_root.runtime.source_fingerprint != root_a.runtime.source_fingerprint, \
            "字段 fixture 两个世界基础指纹必须确实不同"
        fork_runtime, fork_cognition = other_cp.restore()
        bad = HistorySnapshot.capture(child_a).document()
        bad["fork_point"] = other_cp.fork_point.to_dict()
        bad["fork_checkpoint_id"] = str(other_cp.checkpoint_id)
        bad["fork_checkpoint_document"] = CognitionSnapshot.capture(fork_cognition).to_document()
        resign_history_document(bad)
        target = HistoryManager(mode="research")
        target.create_root(root_b.runtime, history_id="root")
        try:
            target.restore_snapshot_dict(bad, execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 fork_base 子历史与分叉材料不属于同一基础世界仍接受")


def check_h101():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        root.advance_clock(6)
        existing = manager.save_checkpoint("root")
        manager.designate_committed("root")
        audit_before = len(manager.audit_records())
        before_branches = set(manager._branches)
        other_manager, _, _, _ = make_manager(Path(tmp) / "other")
        source_child = other_manager.fork("root", history_id="source-child")
        document = HistorySnapshot.capture(source_child).document()
        document["fork_checkpoint_id"] = str(existing.checkpoint_id)
        document["designation"] = "committed"
        resign_history_document(document)
        try:
            manager.restore_snapshot_dict(document, purpose="run", execution_rules=[CustodyTransferRule()], switch=True)
        except CheckpointMismatchError:
            pass
        else:
            raise AssertionError("字段 checkpoint_registration 冲突检查点未在提交前拒绝")
        assert root.designation == "committed" and manager.committed() == ("root",), \
            "字段 atomic_restore 恢复失败替换了原正式历史"
        assert set(manager._branches) == before_branches and len(manager.audit_records()) == audit_before, \
            "字段 atomic_restore 恢复失败留下分支或审计半状态"


def check_h102():
    with tempfile.TemporaryDirectory() as tmp:
        _, root, _, _ = make_manager(tmp)
        snapshot = HistorySnapshot.capture(root)
        broken = HistorySnapshot(snapshot.body_text, "0" * 64)
        manager = HistoryManager(mode="research")
        before = set(manager._branches)
        try:
            manager.restore_snapshot_dict(broken, execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 snapshot_integrity 内存 HistorySnapshot 对象绕过完整性")
        assert set(manager._branches) == before, "字段 snapshot_integrity 失败对象修改管理器"


def check_h103():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        child = manager.fork("root", history_id="child")
        document = HistorySnapshot.capture(child).document()
        partial_manager = HistoryManager.from_snapshot(document, purpose="read_only",
            execution_rules=[CustodyTransferRule()])
        partial = partial_manager.get("child")
        cp = partial_manager.save_checkpoint("child")
        try:
            cp.restore()
        except RuleVersionError:
            pass
        else:
            raise AssertionError("字段 checkpoint_restore 直接 restore 绕过原始规则需求")
        runtime, cognition = cp.restore(visibility_rules=participant_rules())
        rebuilt_manager = HistoryManager(mode="research")
        rebuilt = rebuilt_manager.create_root(cognition, history_id="rebuilt",
                                              execution_rules=[CustodyTransferRule()])
        assert rebuilt.validation_scope == "full-rules" and len(rebuilt.cognition._rules) == 1
        assert rebuilt.execute_event(custody_proposal("ev-rebuilt")).status == "Committed"
        assert rebuilt.cognition.observations_of("wangwu"), "字段 checkpoint_restore 补齐后观察未恢复"

        other_manager = HistoryManager(mode="research")
        other_root = other_manager.create_root(root.runtime, history_id="root",
            visibility_rules=[], execution_rules=[CustodyTransferRule()])
        other_cp = other_manager.save_checkpoint("root")
        manager._register_checkpoint(other_cp)
        try:
            manager.fork("root", at_checkpoint_id=other_cp.checkpoint_id, history_id="wrong-rules")
        except (CheckpointMismatchError, RuleVersionError):
            pass
        else:
            raise AssertionError("字段 rule_provenance 不同观察规则父历史的检查点错误连接")


def check_h104():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        message(root.cognition, "shared-message", "wangwu", deliver_at=6)
        base_doc = HistorySnapshot.capture(root).document()
        manager_a = HistoryManager.from_snapshot(base_doc, execution_rules=[CustodyTransferRule()])
        manager_b = HistoryManager.from_snapshot(base_doc, execution_rules=[CustodyTransferRule()])
        a_root = manager_a.get("root")
        a_root.advance_clock(6)
        manager_a.get("root").cognition.deliver_due()
        a_root.advance_clock(7)
        local_cp = manager_a.save_checkpoint("root")
        b_root = manager_b.get("root")
        b_root.advance_clock(7)
        child_b = manager_b.fork("root", history_id="external-child")
        imported = manager_a.restore_snapshot_dict(HistorySnapshot.capture(child_b).document(),
                                                   execution_rules=[CustodyTransferRule()])
        assert not manager_a.parent_present("external-child"), \
            "字段 provenance_chain 同位置不同消息状态仍错误连接"
        assert a_root.cognition.deliveries()[0].status == "delivered", \
            "字段 provenance_chain 本地已送达状态被外部覆盖"
        try:
            manager_a.fork("root", at_checkpoint_id=child_b.fork_checkpoint_id)
        except (CheckpointMismatchError, MissingCheckpointError):
            pass
        else:
            raise AssertionError("字段 provenance_chain 非本地来源检查点重新分叉成功")


def check_h105():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp)
        manager.save_checkpoint("root")
        manager.save_checkpoint("root")
        document = HistorySnapshot.capture(root).document()
        bad = dict(document)
        bad["checkpoint_position_ceiling"] = 0
        bad["checkpoint_origins"] = []
        resign_history_document(bad)
        try:
            HistoryManager.from_snapshot(bad, execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 position_cross_check 当前位置与位置上界不一致仍接受")
        bad_origin = HistorySnapshot.capture(root).document()
        bad_origin["checkpoint_origins"][0]["previous_digest"] = "broken-link"
        resign_history_document(bad_origin)
        try:
            HistoryManager.from_snapshot(bad_origin, execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 provenance_chain 前序摘要链接断裂仍接受")
        snapshot = HistorySnapshot.capture(root)
        broken = HistorySnapshot(snapshot.body_text, "0" * 64)
        try:
            broken.restore_verified(execution_rules=[CustodyTransferRule()])
        except HistorySnapshotError:
            pass
        else:
            raise AssertionError("字段 direct_restore_integrity restore_verified 未校验对象完整性")


def check_h106():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        child = manager.fork("root", history_id="child")
        document = HistorySnapshot.capture(child).document()
        target = HistoryManager(mode="research")
        target.create_root(root.runtime, history_id="root", execution_rules=[CustodyTransferRule()],
                           visibility_rules=participant_rules())
        target.save_checkpoint("root")
        target.restore_snapshot_dict(document, purpose="read_only", execution_rules=[CustodyTransferRule()])
        completed = target.fork(
            "root", at_checkpoint_id=target.get("child").fork_checkpoint_id,
            history_id="completed", visibility_rules=participant_rules())
        assert completed.execute_event(custody_proposal("ev-before-export")).status == "Committed"
        try:
            first = HistorySnapshot.capture(completed).document()
        except Exception as e:
            raise AssertionError("字段 export_after_upgrade 补齐规则后导出失败") from e
        assert first["fork_point"] is not None, "字段 export_after_upgrade 补齐分支无法导出"
        target.freeze("completed")
        target.resume("completed")
        second = HistorySnapshot.capture(completed).document()
        assert first["fork_point"]["checkpoint_content_digest"] == second["fork_point"]["checkpoint_content_digest"], \
            "字段 export_after_upgrade 冻结恢复前后分叉检查点改变"
        before_fp = completed.cognition.view_for("licheng").to_json()
        restored = HistoryManager.from_snapshot(second, purpose="run", execution_rules=[CustodyTransferRule()],
                                                visibility_rules=participant_rules()).get("completed")
        assert restored.cognition.view_for("licheng").to_json() == before_fp, \
            "字段 export_after_upgrade 再导入后认知指纹不一致"
        assert restored.execute_event(custody_proposal(
            "ev-after-import", actor="wangwu", receiver="licheng")).status == "Committed", \
            "字段 export_after_upgrade 再导入后无法继续执行"
        assert restored.cognition.view_for("licheng").to_json() != before_fp, \
            "字段 export_after_upgrade 再导入后人物认知未继续更新"
        for entry in (lambda rules: HistoryManager.from_snapshot(first, purpose="run", execution_rules=rules),
                      lambda rules: HistoryManager.from_snapshot(second, purpose="run", execution_rules=rules)):
            try:
                entry([CustodyTransferRule()])
            except RuleVersionError:
                pass
            else:
                raise AssertionError("字段 export_after_upgrade 缺原可见性规则仍恢复运行")


def check_h107():
    with tempfile.TemporaryDirectory() as tmp:
        manager, root, _, _ = make_manager(tmp, visibility_rules=participant_rules())
        child = manager.fork("root", history_id="child")
        document = HistorySnapshot.capture(child).document()
        partial = HistoryManager.from_snapshot(document, purpose="read_only",
            execution_rules=[CustodyTransferRule()]).get("child")
        copied_rt = ManagedRuntime.from_runtime(partial.runtime)
        copied_cognition = clone_cognition(partial.cognition, copied_rt)
        shallow_cognition = copy.copy(partial.cognition)
        for label, source in (("runtime-copy", copied_rt), ("cognition-clone", copied_cognition),
                              ("shallow-copy", shallow_cognition)):
            target = HistoryManager(mode="research")
            try:
                target.create_root(source, history_id=f"copied-{label}")
            except BranchStateError:
                pass
            else:
                raise AssertionError(f"字段 copy_qualification {label} 公开复制后丢失只读规则资格")



def _replace_runtime_str(value, runtime_id):
    text_rt = "" if runtime_id is None else str(runtime_id)
    if not text_rt:
        return value
    if isinstance(value, str):
        return value.replace(text_rt, "<runtime_id>")
    if isinstance(value, dict):
        return {k: _replace_runtime_str(v, runtime_id) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_replace_runtime_str(v, runtime_id) for v in value]
    return value


def _canonicalize_tokens(value, mapping):
    if isinstance(value, dict):
        out = {}
        for key in sorted(value):
            item = value[key]
            if key in ("checkpoint_id", "fork_checkpoint_id", "recovery_checkpoint_id") and item is not None:
                text = str(item)
                if text not in mapping:
                    mapping[text] = f"ref-{len(mapping)}"
                out[key] = mapping[text]
            else:
                out[key] = _canonicalize_tokens(item, mapping)
        return out
    if isinstance(value, (list, tuple)):
        return [_canonicalize_tokens(item, mapping) for item in value]
    if isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value):
        if value not in mapping:
            mapping[value] = f"ref-{len(mapping)}"
        return mapping[value]
    return value


def _manager_snapshot(manager):
    """确定性管理器状态快照：随机 checkpoint/audit/runtime ID 与含 runtime_id 的摘要经保等式单射换名。"""
    from simulation.history.comparison import objective_state_fingerprint, event_chain_fingerprint
    for cp in manager._checkpoints.values():
        cp.validate()
    branches = {}
    for key in sorted(manager._branches):
        b = manager._branches[key]
        events = b.runtime.execution_records()
        try:
            anc = list(manager.ancestors(key))
        except ValueError as e:
            anc = f"error:{type(e).__name__}:{e}"
        branches[key] = {
            "parent_history_id": b.parent_history_id,
            "lineage_flag": bool(manager._lineage_connected.get(key, False)),
            "parent_present": manager.parent_present(key),
            "ancestors": anc,
            "lifecycle": b.lifecycle, "designation": b.designation,
            "author_locked": b.author_locked, "read_only": b.read_only,
            "validation_scope": b.validation_scope, "rule_versions": list(b.rule_versions),
            "fork_checkpoint_id": b.fork_checkpoint_id,
            "recovery_checkpoint_id": b.recovery_checkpoint_id,
            "recovery_checkpoint_digest": b.recovery_checkpoint_digest,
            "checkpoint_position_ceiling": b.checkpoint_position_ceiling,
            "checkpoint_origins": b.checkpoint_origins,
            "clock": b.runtime.clock().to_dict(), "state_version": b.runtime.state_version,
            "objective_fp": objective_state_fingerprint(b.runtime),
            "event_chain_fp": event_chain_fingerprint(events),
            "event_ids": [str(r.event_id) for r in events],
            "cognition_fp": manager.cognition_fingerprint(key),
            "messages": _replace_runtime_str([m.to_dict() for m in b.cognition.messages()], b.runtime.runtime_id),
            "deliveries": _replace_runtime_str([d.to_dict() for d in b.cognition.deliveries()], b.runtime.runtime_id),
            "pending_order": sorted((str(k), int(v)) for k, v in b.cognition._pending_queue.enqueue_seq_map().items()),
        }
    children_map = {key: sorted(str(x) for x in manager.children_of(key)) for key in branches}
    common_ancestor_map = {}
    common_prefix_map = {}
    divergence_map = {}
    keys = sorted(branches)
    for i, left in enumerate(keys):
        for right in keys[i + 1:]:
            pair = f"{left}|{right}"
            common_ancestor_map[pair] = manager.common_ancestor(left, right)
            common_prefix_map[pair] = [str(r.event_id) for r in manager.common_prefix(left, right)]
            div = manager.divergence_checkpoint(left, right)
            divergence_map[pair] = None if div is None else {
                "checkpoint_id": str(div.checkpoint_id),
                "event_prefix_length": div.fork_point.event_prefix_length,
                "checkpoint_position": div.fork_point.checkpoint_position}
    audit = []
    for record in manager.audit_records():
        details = _replace_runtime_str(record.details, None)
        audit.append({"seq": record.sequence, "op": record.operation, "history_id": record.history_id,
                      "origin": record.origin, "reason": record.reason, "details": details})
    assert len({r.audit_id for r in manager.audit_records()}) == len(audit), "审计 ID 唯一性被破坏"

    cp_entries = []
    for cp in sorted(manager._checkpoints.values(),
                     key=lambda c: (c.fork_point.source_history_id, c.fork_point.checkpoint_position,
                                    c.fork_point.event_prefix_length, c.fork_point.state_version,
                                    str(c.fork_point.clock_now))):
        cp_entries.append({"checkpoint_id": str(cp.checkpoint_id), "fork_point": cp.fork_point.to_dict(),
                           "required_rule_versions": cp.required_rule_versions})
    raw = {"branches": branches, "children_of": children_map, "common_ancestor": common_ancestor_map,
           "common_prefix": common_prefix_map, "divergence": divergence_map,
           "checkpoints": cp_entries, "committed": sorted(manager.committed()), "audit": audit}
    tokenized = _canonicalize_tokens(raw, {})
    return json.loads(canonical_json(tokenized))


def _first_diff(left, right, path="$"):
    if type(left) is not type(right):
        return path, left, right
    if isinstance(left, dict):
        if set(left) != set(right):
            return f"{path}.keys", sorted(set(left) - set(right)), sorted(set(right) - set(left))
        for key in sorted(left):
            found = _first_diff(left[key], right[key], f"{path}[{key!r}]")
            if found is not None:
                return found
        return None
    if isinstance(left, (list, tuple)):
        if len(left) != len(right):
            return f"{path}.len", len(left), len(right)
        for index, (a, b) in enumerate(zip(left, right)):
            found = _first_diff(a, b, f"{path}[{index}]")
            if found is not None:
                return found
        return None
    return None if left == right else (path, left, right)


def _assert_matches_reference(subject, reference, label):
    subject_state = _manager_snapshot(subject)
    reference._relink_all()
    reference_state = _manager_snapshot(reference)
    diff = _first_diff(subject_state, reference_state)
    assert diff is None, f"{label} 字段 incremental_vs_full path={diff[0]} subject={diff[1]!r} reference={diff[2]!r}"


def _expect_error(exc_type, fn, field):
    try:
        fn()
    except exc_type:
        return True
    except Exception as e:  # noqa: BLE001
        raise AssertionError(f"{field} 抛出非预期异常 {type(e).__name__}: {e}") from e
    raise AssertionError(f"{field} 应拒绝但未抛 {exc_type.__name__}")


def _valid_transfer(branch, event_id):
    from simulation.execution.effective import EffectiveWorld
    current = EffectiveWorld(branch.runtime).effective("custodian", "tongdeng").value
    receiver = next((r for r in ("wangwu", "licheng", "zhangsan") if r != current), None)
    result = branch.execute_event(custody_proposal(event_id, actor=current, receiver=receiver,
                                                    at=branch.runtime.clock().now))
    assert result.status == "Committed", f"字段 fixture 事件 {event_id} 未提交：{result.status}/{result.reasons}"
    return result


def check_h108():
    for n in (1, 8, 32, 100):
        with tempfile.TemporaryDirectory() as tmp:
            manager, root, _, _ = make_manager(Path(tmp), mode="research")
            for index in range(100):
                res = root.execute_event(custody_proposal(
                    f"common-{index}", actor="licheng" if index % 2 == 0 else "wangwu",
                    receiver="wangwu" if index % 2 == 0 else "licheng"))
                assert res.status == "Committed", "字段 fixture 共同事件未提交"
            shared_base = root.runtime._base
            shared_tail = root.runtime._execution_ledger.tail_node

            per_fork_local = []
            original = manager._checkpoint_matches_parent

            def probe(checkpoint, parent):
                per_fork_local[-1].append(str(checkpoint.checkpoint_id))
                return original(checkpoint, parent)

            manager._checkpoint_matches_parent = probe
            old_cp_ids = set()
            total_checks = 0
            total_sibling_repeats = 0
            new_child_checks = []
            children = []
            for i in range(n):
                per_fork_local.append([])
                child = manager.fork("root", history_id=f"child-{i}")
                children.append(child)
                local = per_fork_local[-1]
                total_checks += len(local)
                total_sibling_repeats += sum(1 for cid in local if cid in old_cp_ids)
                cp_id = str(child.fork_checkpoint.checkpoint_id)
                new_child_checks.append(sum(1 for cid in local if cid == cp_id))
                old_cp_ids.add(cp_id)
            manager._checkpoint_matches_parent = original

            assert total_sibling_repeats == 0, \
                f"字段 relink_sibling_repeat n={n} 旧兄弟被重复内容核验 {total_sibling_repeats} 次"
            assert all(count >= 1 for count in new_child_checks), \
                f"字段 relink_new_verified n={n} 新增父子关系缺少实质核验：{new_child_checks}"
            assert total_checks <= 2 * n, \
                f"字段 relink_count_total n={n} 父子核验累计 {total_checks} 超过 2n={2 * n}"
            assert all(c.runtime._base is shared_base and
                       c.runtime._execution_ledger.tail_node is shared_tail for c in children), \
                "字段 structural_sharing 增量分叉破坏共享前缀"
            for i, child in enumerate(children):
                _valid_transfer(child, f"branch-ev-{i}")
                assert child.runtime._execution_ledger.tail_node.prev is shared_tail
                assert manager.parent_present(str(child.history_id))
            assert len(root.runtime.execution_records()) == 100, "字段 structural_sharing 子写入污染父历史"



def _checkpoint_id_at(manager, source_history_id, position):
    matches = [str(cp.checkpoint_id) for cp in manager._checkpoints.values()
               if cp.fork_point.source_history_id == source_history_id and
               cp.fork_point.checkpoint_position == position]
    assert len(matches) == 1, f"字段 fixture 检查点位置 {position} 未唯一解析：{matches}"
    return matches[0]


class _TwinRun:
    def __init__(self, tmp, *, mode="research", visibility_rules=(), empty=False):
        if empty:
            self.subject, self.s_root = HistoryManager(mode=mode), None
            self.reference, self.r_root = HistoryManager(mode=mode), None
        else:
            self.subject, self.s_root, _, _ = make_manager(
                Path(tmp) / "subject", mode=mode, visibility_rules=visibility_rules)
            self.reference, self.r_root, _, _ = make_manager(
                Path(tmp) / "reference", mode=mode, visibility_rules=visibility_rules)

    def both(self, label, op):
        s_result = op(self.subject)
        op(self.reference)
        _assert_matches_reference(self.subject, self.reference, label)
        return s_result

    def expect_error(self, label, exc_type, op):
        for m in (self.subject, self.reference):
            _expect_error(exc_type, lambda m=m: op(m), f"{label} 字段 expected_rejection")
        _assert_matches_reference(self.subject, self.reference, label)


def check_h109():
    with tempfile.TemporaryDirectory() as tmp:
        t = _TwinRun(tmp, visibility_rules=participant_rules())
        t.both("H109-initial", lambda m: [_valid_transfer(m.get("root"), f"init-{i}") for i in range(3)])
        t.both("H109-root-clock-6", lambda m: m.get("root").advance_clock(6))
        t.both("H109-fork-b1", lambda m: m.fork("root", history_id="b1").history_id)
        t.both("H109-root-ev4", lambda m: _valid_transfer(m.get("root"), "root-ev-4").event_id)
        t.both("H109-fork-b2", lambda m: m.fork("root", history_id="b2").history_id)
        t.both("H109-b1-ev", lambda m: _valid_transfer(m.get("b1"), "b1-own").event_id)

        early_holder = []
        t.both("H109-save-early", lambda m: early_holder.append(m.save_checkpoint("root")) or True)
        early_cp_id = str(early_holder[0].checkpoint_id)
        early_pos = early_holder[0].fork_point.checkpoint_position
        early_len = early_holder[0].fork_point.event_prefix_length
        early_clock = early_holder[0].fork_point.clock_now

        def advance_root(m):
            m.get("root").advance_clock(7)
            _valid_transfer(m.get("root"), "root-ev-after-early")
            message(m.get("root").cognition, "root-msg-late", "wangwu", deliver_at=9)
            return True
        t.both("H109-root-advance", advance_root)
        t.both("H109-fork-from-old-cp",
               lambda m: m.fork("root", at_checkpoint_id=_checkpoint_id_at(m, "root", early_pos), history_id="old-cp-child").history_id)
        for m in (t.subject, t.reference):
            child = m.get("old-cp-child")
            point = child.fork_checkpoint.fork_point
            assert point.checkpoint_position == early_pos and point.event_prefix_length == early_len, \
                "字段 T02 旧检查点位置或前缀长度未精确继承"
            assert "root-ev-after-early" not in [str(r.event_id) for r in child.runtime.execution_records()]
            assert point.clock_now == early_clock != m.get("root").runtime.clock().now, \
                "字段 T02 父后续时钟泄漏进旧检查点子历史"
            assert all(msg.message_id != "root-msg-late" for msg in child.cognition.messages()), \
                "字段 T02 父后续消息泄漏进旧检查点子历史"
            assert m.parent_present("old-cp-child")
        t.both("H109-after-old-fork-tip", lambda m: m.fork("root", history_id="tip-after-old").history_id)
        t.both("H109-child-own-ev", lambda m: _valid_transfer(m.get("b2"), "b2-own-ev").event_id)


def _three_level_documents(tmp):
    manager, root, _, _ = make_manager(Path(tmp) / "src", mode="research")
    _valid_transfer(root, "src-ev-1")
    mid = manager.fork("root", history_id="mid")
    manager.fork("mid", history_id="leaf")
    root_doc = HistorySnapshot.capture(manager.get("root")).document()
    mid_doc = HistorySnapshot.capture(mid).document()
    leaf_doc = HistorySnapshot.capture(manager.get("leaf")).document()
    return root_doc, mid_doc, leaf_doc, mid


def check_h110():
    with tempfile.TemporaryDirectory() as tmp:
        root_doc, mid_doc, leaf_doc, mid_branch = _three_level_documents(tmp)
        for order_name, order in (("child-first", (leaf_doc, mid_doc, root_doc)),
                                  ("grandchild-first", (leaf_doc, root_doc, mid_doc)),
                                  ("parent-first", (root_doc, mid_doc, leaf_doc))):
            t = _TwinRun(Path(tmp) / order_name, mode="research", empty=True)
            for step, doc in enumerate(order):
                t.both(f"H110-import-{order_name}-{step}",
                       lambda m, _doc=doc: m.restore_snapshot_dict(
                           _doc, execution_rules=[CustodyTransferRule()]).history_id)
            for m in (t.subject, t.reference):
                assert m.parent_present("mid") and m.parent_present("leaf"), \
                    f"字段 T03 晚到父历史未合法连接：{order_name}"
                assert m.ancestors("leaf") == ("mid", "root"), f"字段 T03 祖先链错误：{m.ancestors('leaf')}"

        src3 = HistoryManager(mode="research")
        s3_root, _ = make_rt(Path(tmp) / "late-src")
        src3.create_root(s3_root, history_id="brand-new", execution_rules=[CustodyTransferRule()])
        late_child = src3.fork("brand-new", history_id="orphan")
        orphan_doc = HistorySnapshot.capture(late_child).document()
        t2 = _TwinRun(Path(tmp) / "fork-late-name", mode="research", empty=True)
        t2.both("H110-t2-root", lambda m: m.restore_snapshot_dict(root_doc, execution_rules=[CustodyTransferRule()]).history_id)
        t2.both("H110-orphan", lambda m: m.restore_snapshot_dict(orphan_doc, execution_rules=[CustodyTransferRule()]).history_id)
        for m in (t2.subject, t2.reference):
            assert not m.parent_present("orphan"), "字段 fixture 父名缺失时孤儿不应已连接"
        t2.both("H110-fork-new-id", lambda m: m.fork("root", history_id="brand-new").history_id)
        for m in (t2.subject, t2.reference):
            assert "brand-new" in m._branches and "orphan" in m._branches

        _, child_doc, _, _ = _three_level_documents(Path(tmp) / "cycle-src")
        t3 = _TwinRun(Path(tmp) / "fork-cycle", mode="research", empty=True)
        for m in (t3.subject, t3.reference):
            m.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()])
        _assert_matches_reference(t3.subject, t3.reference, "H110-pre-cycle")
        t3.expect_error("H110-fork-cycle", HistorySnapshotError, lambda m: m.fork("mid", history_id="root"))
        for m in (t3.subject, t3.reference):
            assert "root" not in m._branches and not m.parent_present("mid"), \
                "字段 T05 循环拒绝后残留新分支或错误连接"

        t4 = _TwinRun(Path(tmp) / "import-cycle", mode="research", empty=True)
        src_manager, src, _, _ = make_manager(Path(tmp) / "import-cycle-src", mode="research")
        src_child_fork = src_manager.fork("root", history_id="src-cp-child")
        doc_first = HistorySnapshot.capture(Branch(
            history_id="P", parent_history_id="root", runtime=src.runtime,
            cognition=src.cognition, execution_rules=src.execution_rules,
            fork_checkpoint=src_child_fork.fork_checkpoint)).document()
        doc_second = HistorySnapshot.capture(Branch(
            history_id="root", parent_history_id="P", runtime=src.runtime,
            cognition=src.cognition, execution_rules=src.execution_rules,
            fork_checkpoint=src_child_fork.fork_checkpoint)).document()
        t4.both("H110-import-P", lambda m: m.restore_snapshot_dict(doc_first, execution_rules=[CustodyTransferRule()]).history_id)
        t4.expect_error("H110-import-cycle-reject", HistorySnapshotError,
                        lambda m: m.restore_snapshot_dict(doc_second, execution_rules=[CustodyTransferRule()]))
        for m in (t4.subject, t4.reference):
            assert "root" not in m._branches and "P" in m._branches and not m.parent_present("P"), \
                "字段 T05 导入补齐循环被拒后原谱系被污染"


def check_h111():
    with tempfile.TemporaryDirectory() as tmp:
        _, child_doc = _root_and_child_documents(tmp)
        other_files = history_files()
        other_files["different"] = card("different")
        other_world = make_world(Path(tmp) / "other-world", other_files)
        other_source = create_runtime(load_world_state(other_world))
        other_source.advance_clock(5)

        t = _TwinRun(Path(tmp) / "diff-origin", mode="research", empty=True)
        t.both("H111-create-other-root",
               lambda m: m.create_root(other_source, history_id="root", execution_rules=[CustodyTransferRule()]).history_id)
        t.both("H111-import-child", lambda m: m.restore_snapshot_dict(child_doc, execution_rules=[CustodyTransferRule()]).history_id)
        for m in (t.subject, t.reference):
            assert not m.parent_present("child") and m.ancestors("child") == () and m.children_of("root") == (), \
                "字段 T04 同名异源父历史被错误连接"
        t.both("H111-add-sibling", lambda m: m.fork("root", history_id="sibling").history_id)
        t.expect_error("H111-cross-parent-cp", CheckpointMismatchError,
                       lambda m: m.fork("sibling", at_checkpoint_id=m.get("child").fork_checkpoint_id,
                                        history_id="cross-x"))
        # 位置越界：kid 的检查点位置为 2，导入上限仅 1 的同名父历史时不得连接
        src, sroot, _, _ = make_manager(Path(tmp) / "pos-src", mode="research")
        src.save_checkpoint("root")
        root_early_doc = HistorySnapshot.capture(sroot).document()
        kid = src.fork("root", history_id="kid")
        assert kid.fork_checkpoint.fork_point.checkpoint_position == 2
        kid_doc = HistorySnapshot.capture(kid).document()
        t3 = _TwinRun(Path(tmp) / "pos-overflow", mode="research", empty=True)
        t3.both("H111-pos-kid-first", lambda m: m.restore_snapshot_dict(kid_doc, execution_rules=[CustodyTransferRule()]).history_id)
        t3.both("H111-pos-root-later", lambda m: m.restore_snapshot_dict(root_early_doc, execution_rules=[CustodyTransferRule()]).history_id)
        for m in (t3.subject, t3.reference):
            assert not m.parent_present("kid") and m.get("root").checkpoint_position_ceiling == 1, \
                "字段 T04 超出父位置上限的检查点被误连"

        # 认知与消息材料冲突：A 根发消息后分叉子，B 根同位置检查点内容不同
        ma, ra, _, _ = make_manager(Path(tmp) / "msg-a", mode="research")
        message(ra.cognition, "only-in-a", "wangwu", deliver_at=9)
        ka = ma.fork("root", history_id="ka")
        ka_doc = HistorySnapshot.capture(ka).document()
        mb, rb, _, _ = make_manager(Path(tmp) / "msg-b", mode="research")
        mb.save_checkpoint("root")
        rb_doc = HistorySnapshot.capture(rb).document()
        t4 = _TwinRun(Path(tmp) / "msg-conflict", mode="research", empty=True)
        t4.both("H111-msg-kid", lambda m: m.restore_snapshot_dict(ka_doc, execution_rules=[CustodyTransferRule()]).history_id)
        t4.both("H111-msg-root", lambda m: m.restore_snapshot_dict(rb_doc, execution_rules=[CustodyTransferRule()]).history_id)
        for m in (t4.subject, t4.reference):
            assert not m.parent_present("ka"), "字段 T04 认知/消息前缀不符仍连接父子关系"


def check_h112():
    with tempfile.TemporaryDirectory() as tmp:
        t = _TwinRun(tmp, visibility_rules=participant_rules())
        t.both("H112-root-ev", lambda m: _valid_transfer(m.get("root"), "h112-ev").event_id)
        t.both("H112-fork-child", lambda m: m.fork("root", history_id="child").history_id)
        t.both("H112-freeze-child", lambda m: m.freeze("child").lifecycle)
        t.both("H112-fork-from-frozen", lambda m: m.fork("child", history_id="from-frozen").history_id)
        t.both("H112-resume-child", lambda m: m.resume("child").lifecycle)
        t.both("H112-archive-child", lambda m: m.archive("child").lifecycle)
        t.expect_error("H112-archived-write", BranchFrozenError,
                       lambda m: m.get("child").execute_event(custody_proposal("arch-ev")))
        t.both("H112-resume-archived", lambda m: m.resume("child").lifecycle)

        # 规则补齐资格（与 H98 同构：源根与目标根同为初始状态与位置 1 检查点）
        source, sroot, _, _ = make_manager(Path(tmp) / "qual-src", visibility_rules=participant_rules())
        s_child = source.fork("root", history_id="qual-child")
        q_doc = HistorySnapshot.capture(s_child).document()
        t2 = _TwinRun(Path(tmp) / "qual-twin", visibility_rules=participant_rules())
        t2.both("H112-t2-save-root-cp", lambda m: m.save_checkpoint("root").fork_point.checkpoint_position)
        t2.both("H112-t2-import-partial", lambda m: m.restore_snapshot_dict(
            q_doc, purpose="read_only", execution_rules=[CustodyTransferRule()]).history_id)
        t2.expect_error("H112-t2-readonly-fork", BranchStateError,
                        lambda m: m.fork("qual-child", history_id="ro-from-qual"))
        t2.expect_error("H112-rule-qual-fork", RuleVersionError,
                        lambda m: m.fork("root", at_checkpoint_id=m.get("qual-child").fork_checkpoint_id,
                                         history_id="rq-x"))
        t2.both("H112-complete-rules-fork",
                lambda m: m.fork("root", at_checkpoint_id=m.get("qual-child").fork_checkpoint_id,
                                 history_id="rq-full", visibility_rules=participant_rules()).history_id)
        t2.both("H112-completed-event",
                lambda m: _valid_transfer(m.get("rq-full"), "rq-full-ev").event_id)
        for m in (t2.subject, t2.reference):
            assert m.get("rq-full").validation_scope == "full-rules" and m.get("qual-child").read_only


def check_h113():
    with tempfile.TemporaryDirectory() as tmp:
        t = _TwinRun(tmp, mode="single")
        t.both("H113-designate", lambda m: (m.designate_committed("root"), tuple(m.committed()))[1])
        before_s = _manager_snapshot(t.subject)
        t.expect_error("H113-failed-switch-fork", MissingCheckpointError,
                       lambda m: m.fork("root", at_checkpoint_id="missing-checkpoint",
                                        history_id="new-official", designation="committed", switch=True))
        assert _manager_snapshot(t.subject) == before_s, "字段 T07 失败分叉切换改变了原管理器状态"

        # 各管理器推进时钟后保存检查点，使其内容摘要不同于模板子分支的分叉检查点
        for m in (t.subject, t.reference):
            m.get("root").advance_clock(6)
        pos_list = []
        for m in (t.subject, t.reference):
            cp = m.save_checkpoint("root")
            pos_list.append(cp.fork_point.checkpoint_position)
        assert pos_list[0] == pos_list[1]
        _assert_matches_reference(t.subject, t.reference, "H113-after-save-cp")
        audit_before = [len(m.audit_records()) for m in (t.subject, t.reference)]
        template, _, _, _ = make_manager(Path(tmp) / "other", mode="research")
        source_child = template.fork("root", history_id="source-child")
        base_document = HistorySnapshot.capture(source_child).document()

        def bad_restore(m):
            doc = copy.deepcopy(base_document)
            own_cp_id = next(iter(m._checkpoints.keys()))
            doc["fork_checkpoint_id"] = str(own_cp_id)
            doc["designation"] = "committed"
            resign_history_document(doc)
            return m.restore_snapshot_dict(doc, purpose="run",
                execution_rules=[CustodyTransferRule()], switch=True)
        t.expect_error("H113-failed-restore-switch", CheckpointMismatchError, bad_restore)
        for m, before_count in zip((t.subject, t.reference), audit_before):
            assert m.committed() == ("root",) and "source-child" not in m._branches and \
                len(m.audit_records()) == before_count, "字段 T07 失败恢复后正式身份/分支/审计被污染"


def check_h114():
    code = (
        "import json, sys\n"
        "sys.path.insert(0, sys.argv[2]); sys.path.insert(0, sys.argv[2] + '/simulation/tests')\n"
        "import run_history_tests as t\n"
        "from simulation.history import HistoryManager\n"
        "from simulation.execution.custody import CustodyTransferRule\n"
        "m = HistoryManager.from_snapshot(json.load(open(sys.argv[1], encoding='utf-8')), mode='research', execution_rules=[CustodyTransferRule()])\n"
        "b = m.fork('child', history_id='sub-grand')\n"
        "r = t._valid_transfer(b, 'sub-ev-1')\n"
        "assert r.status == 'Committed', r.status\n"
        "print(json.dumps(t._manager_snapshot(m), ensure_ascii=False))\n"
    )
    with tempfile.TemporaryDirectory() as tmp:
        t_twin = _TwinRun(Path(tmp) / "twin", visibility_rules=())
        t_twin.both("H114-fork-child", lambda m: m.fork("root", history_id="child").history_id)
        t_twin.both("H114-child-ev", lambda m: _valid_transfer(m.get("child"), "live-ev-1").event_id)
        doc = HistorySnapshot.capture(t_twin.subject.get("child")).document()
        path = Path(tmp) / "child-snapshot.json"
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        for key in ("HISTORY_FILTER", "HISTORY_CASE_ID"):
            env.pop(key, None)
        proc = subprocess.run([sys.executable, "-c", code, str(path), str(ROOT)],
                              cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"字段 T08 跨进程恢复子进程失败：{proc.stderr}"

        ref_sub = HistoryManager.from_snapshot(doc, mode="research", execution_rules=[CustodyTransferRule()])
        b_ref = ref_sub.fork("child", history_id="sub-grand")
        _valid_transfer(b_ref, "sub-ev-1")
        ref_sub._relink_all()
        sub_snapshot = json.loads(proc.stdout)
        diff = _first_diff(sub_snapshot, _manager_snapshot(ref_sub))
        assert diff is None, f"字段 T08 跨进程恢复后与内存全量参照不一致 path={diff and diff[0]} subject={diff and diff[1]} ref={diff and diff[2]}"


def check_h115_orphan_executor_override_rejected():
    from simulation.runtime import create_runtime_from_snapshot
    from simulation.execution import EffectiveWorld
    from simulation.execution.snapshot import ExecutionSnapshot

    with tempfile.TemporaryDirectory() as tmp:
        source, _ = make_rt(Path(tmp))
        transfer(source, "ev-h115-live", receiver="wangwu")
        assert source.execution_count() == 1, f"字段 h115_setup 正式事件应入账：{source.execution_count()}"
        assert EffectiveWorld(source).effective("custodian", "tongdeng").value == "wangwu"

        # 正对照 A：带完整账本的源 Runtime 可直接建根
        mgr_direct = HistoryManager()
        root_direct = mgr_direct.create_root(
            source, history_id="h115-direct", execution_rules=[CustodyTransferRule()])
        assert root_direct.lifecycle == "active"
        assert EffectiveWorld(root_direct.runtime).effective("custodian", "tongdeng").value == "wangwu"

        # 正对照 B：ExecutionSnapshot（含执行账本）恢复后建根与恢复值均正确
        exec_rt = ExecutionSnapshot.capture(source, source.execution_records()).restore()
        assert exec_rt.execution_count() == 1
        mgr_exec = HistoryManager()
        root_exec = mgr_exec.create_root(
            exec_rt, history_id="h115-exec", execution_rules=[CustodyTransferRule()])
        assert root_exec.lifecycle == "active"
        assert EffectiveWorld(root_exec.runtime).effective("custodian", "tongdeng").value == "wangwu"

        # 反例 A：PR02 裸快照（不含执行账本）恢复出的覆盖层是孤儿，create_root 必须拒绝且不留分支
        bare_rt = create_runtime_from_snapshot(source.snapshot(snapshot_id="h115-bare"))
        assert bare_rt.execution_count() == 0 and bare_rt.override("custodian", "tongdeng") is not None
        mgr_bad = HistoryManager()
        err_a = None
        try:
            mgr_bad.create_root(bare_rt, history_id="h115-bare-root",
                                execution_rules=[CustodyTransferRule()])
        except BranchStateError as e:
            err_a = e
        assert err_a is not None, "字段 h115_bare_root_rejected 裸快照孤儿覆盖竟被 create_root 收编"
        assert mgr_bad.branches() == (), f"字段 h115_no_side_effect 拒绝后管理器不应残留分支：{mgr_bad.branches()}"
        assert "executor" in str(err_a) or "账本" in str(err_a), str(err_a)

        # 反例 B：账本无对应值（覆盖层与账本 delta 不一致）同样拒绝
        from simulation.runtime.deltas import StateDelta
        # 用伪造 Snapshot 构造值不一致：覆盖值为非账本记录的值，账本只证明 wangwu
        from simulation.runtime import Snapshot as _Snap
        fake_delta = StateDelta("tongdeng", "custodian", "zhaoliu", "executor", "伪造", None, "ev-h115-live")
        base_snap = source.snapshot(snapshot_id="h115-base-for-forge")
        forged = _Snap.build(
            snapshot_id="h115-forged", created_at="2026-01-01T00:00:00Z",
            origin=base_snap.origin, source_fingerprint=base_snap.source_fingerprint,
            base_state_text=base_snap.base_state_text(), clock=base_snap.clock(),
            overrides=(fake_delta,), changes=(fake_delta,))
        forged_rt = create_runtime_from_snapshot(forged)
        mgr_f = HistoryManager()
        err_b = None
        try:
            mgr_f.create_root(forged_rt, history_id="h115-forged-root",
                              execution_rules=[CustodyTransferRule()])
        except BranchStateError as e:
            err_b = e
        assert err_b is not None, "字段 h115_mismatch_rejected 值与账本不符的 executor 覆盖未被拒绝"
        assert mgr_f.branches() == ()

CHECKS = [
    ("H01 历史身份显式值与同类型转换", check_h01),
    ("H02 非法历史身份拒绝", check_h02),
    ("H03 历史身份与运行及检查点身份隔离", check_h03),
    ("H04 随机历史身份唯一且不依赖内容", check_h04),
    ("H05 根历史复制所有权并隔离外部引用", check_h05),
    ("H06 当前节点分叉绑定精确事件前缀", check_h06),
    ("H07 从已保存检查点分叉而非父当前状态", check_h07),
    ("H08 同刻不同事件前缀具有不同检查点", check_h08),
    ("H09 拒绝错误父历史检查点绑定", check_h09),
    ("H10 重复历史身份拒绝覆盖", check_h10),
    ("H11 客观覆盖层与变化历史隔离", check_h11),
    ("H12 世界时钟隔离", check_h12),
    ("H13 持久链共享不可变前缀", check_h13),
    ("H14 写时覆盖映射隔离更新与删除", check_h14),
    ("H17 已提交事件与去重状态完整继承", check_h17),
    ("H18 同 ID 事件在兄弟历史分别执行", check_h18),
    ("H19 管理分支双向状态隔离", check_h19),
    ("H20 深层信念索引与修正隔离", check_h20),
    ("H21 兄弟历史执行结果与去重隔离", check_h21),
    ("H22 单次拒绝不等于历史逻辑排除", check_h22),
    ("H23 主体信念容器隔离且记录共享", check_h23),
    ("H26 未投递消息继承且保持入队顺序", check_h26),
    ("H27 消息改期在分支间隔离", check_h27),
    ("H28 认知同步游标独立", check_h28),
    ("H30 冻结运行实例拒绝公开修改", check_h30),
    ("H31 冻结保留时钟认知与未完成投递", check_h31),
    ("H32 冻结分支公开操作与旧引用均拒改", check_h32),
    ("H33 恢复不自动推进或投递且可继续运行", check_h33),
    ("H34 冻结认知旧引用拒绝修改", check_h34),
    ("H35 恢复材料缺失失败且冻结原状保留", check_h35),
    ("H36 独立管理审计保留顺序与来源", check_h36),
    ("H37 单历史模式切换正式指定并保留原历史", check_h37),
    ("H38 多历史模式允许多条正式轨迹", check_h38),
    ("H39 研究模式不强制正式轨迹且不改世界", check_h39),
    ("H40 作者保护与生命周期独立", check_h40),
    ("H41 外部评估登记与冻结分离", check_h41),
    ("H42 内部检查点冻结材料并共享前缀", check_h42),
    ("H43 增量检查点展开与物化", check_h43),
    ("H44 缺失父检查点拒绝恢复", check_h44),
    ("H45 父检查点内容错绑拒绝", check_h45),
    ("H46 循环检查点依赖拒绝", check_h46),
    ("H47 重复检查点身份拒绝", check_h47),
    ("H48 过深增量依赖链拒绝", check_h48),
    ("H49 单历史独立完整快照恢复与继续运行", check_h49),
    ("H50 完整性重算后仍拒绝错误当前前缀", check_h50),
    ("H51 恢复核对规则版本", check_h51),
    ("H52 文件加载与内存入口共用语义校验", check_h52),
    ("H53 跨进程完整快照恢复", check_h53),
    ("H54 冻结快照恢复仍冻结且需显式恢复", check_h54),
    ("H55 内存恢复拒绝重复历史身份", check_h55),
    ("H56 相同状态不合并历史身份", check_h56),
    ("H62 多代谱系与共同过去不受祖先后续影响", check_h62),
    ("H15 基础世界只读共享", check_h15),
    ("H16 首次读取写入与连续写入成本结构", check_h16),
    ("H24 主体观察隔离", check_h24),
    ("H25 信念修正历史隔离", check_h25),
    ("H29 主体实例集合隔离", check_h29),
    ("H57 客观状态差异比较", check_h57),
    ("H58 主体信念差异比较", check_h58),
    ("H59 主体观察差异比较", check_h59),
    ("H60 消息与投递状态差异比较", check_h60),
    ("H61 相同终局不抹去不同事件历史", check_h61),
    ("H63 深层与宽层谱系", check_h63),
    ("H64 任意一代恢复不覆盖其他历史", check_h64),
    ("H65 共同前缀与精确分歧检查点", check_h65),
    ("H66 规则版本与来源差异", check_h66),
    ("H67 客观认知与历史指纹分维度", check_h67),
    ("H68 多检查点长期运行恢复一致", check_h68),
    ("H69 隐藏编号与入队顺序互换", check_h69),
    ("H70 恢复快照保留已有分支与管理审计", check_h70),
    ("H71 百事件百分支结构共享不变量", check_h71),
    ("H72 原始世界文件全程不变", check_h72),
    ("H73 归档恢复与作者保护", check_h73),
    ("H74 依赖方向与实验 ID 守卫锁", check_h74),
    ("H75 管理操作不污染世界事件与信念", check_h75),
    ("实验 A 两村粮食调拨", check_experiment_a),
    ("实验 B 同一过去不同认知未来", check_experiment_b),
    ("实验 C 不同历史相同终局", check_experiment_c),
    ("实验 D 多代分叉与恢复", check_experiment_d),
    ("实验 E 存档恢复分叉不改变认知历史", check_experiment_e),
    ("H76 共同前缀与分歧检查点交换对称", check_h76),
    ("H77 同 ID 不同内容事件历史不等价", check_h77),
    ("H78 快照重连谱系不受导入顺序影响", check_h78),
    ("H79 同名异源父历史不连接", check_h79),
    ("H80 谱系循环引用拒绝", check_h80),
    ("H81 恢复用途区分规则与策略兼容及完整摘要", check_h81),
    ("H82 单历史模式全入口约束与管理字段只读", check_h82),
    ("H83 外部排除理由与证明独立持久化", check_h83),
    ("H84 异常回滚保持持久容器类型与共享", check_h84),
    ("H85 持久索引查找比较次数有界", check_h85),
    ("H86 PR04 同步不重复物化完整账本", check_h86),
    ("H87 性能逐组合落盘与冷暖分叉区分", check_h87),
    ("H88 只读历史禁止分叉恢复运行能力", check_h88),
    ("H89 只读再导出保留规则需求且内外规则声明一致", check_h89),
    ("H90 无新事件不同世界时钟的分歧按稳定位置", check_h90),
    ("H91 同刻不同认知进度的分歧按稳定位置", check_h91),
    ("H92 未连接检查点禁止跨父分叉及信念前缀核验", check_h92),
    ("H93 普通分叉使用缺失父名同样禁止循环", check_h93),
    ("H94 正式切换失败保留原正式历史与审计", check_h94),
    ("H95 恢复检查点引用保护及恢复时绑定校验", check_h95),
    ("H96 内存与文件恢复入口语义一致", check_h96),
    ("H97 信念修正不改写过去且篡改初始证据拒绝", check_h97),
    ("H98 检查点携带规则资格与补齐后运行", check_h98),
    ("H99 跨快照检查点位置上限按两种顺序保持", check_h99),
    ("H100 pending 前缀归属与子历史分叉材料双向核验", check_h100),
    ("H101 快照恢复完整原子提交与冲突回滚", check_h101),
    ("H102 HistorySnapshot 对象也强制完整性", check_h102),
    ("H103 检查点直接恢复也集中核验规则资格", check_h103),
    ("H104 检查点来源链区分同位置不同历史状态", check_h104),
    ("H105 位置交叉核验与直接恢复完整性", check_h105),
    ("H106 补齐规则后导出冻结恢复与再导入", check_h106),
    ("H107 公开复制接口继承只读规则资格", check_h107),
    ("H108 同父分叉核验计数与旧兄弟零重核", check_h108),
    ("H109 父推进与旧检查点分叉差分", check_h109),
    ("H110 乱序导入晚到父名与循环差分", check_h110),
    ("H111 异源越界与材料冲突不误连差分", check_h111),
    ("H112 冻结恢复与规则资格差分", check_h112),
    ("H113 切换与恢复失败回滚差分", check_h113),
    ("H114 跨进程恢复后分叉对照", check_h114),
    ("H115 拒绝孤儿 executor 覆盖收编且正式恢复正对照放行", check_h115_orphan_executor_override_rejected),
]


def _case_id_of_name(name: str) -> str:
    import re as _re
    m = _re.match(r"^(H\d+|实验 [A-Z])(?:\s|$)", name)
    return m.group(1) if m else name


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled 检测到 Python 断言被关闭（sys.flags.optimize={sys.flags.optimize}），拒绝运行测试")
        return 1
    only = os.environ.get("HISTORY_FILTER")
    exact_id = os.environ.get("HISTORY_CASE_ID")
    active_filters = [k for k, v in (("HISTORY_FILTER", only), ("HISTORY_CASE_ID", exact_id)) if v]
    if os.environ.get("GITHUB_ACTIONS") == "true" and active_filters:
        print(f"字段 ci_filter_forbidden CI 环境禁止筛选变量缩小回归：{active_filters}")
        return 1
    if only and exact_id:
        print("字段 ambiguous_filter 不能同时设置 HISTORY_FILTER 与 HISTORY_CASE_ID")
        return 1
    if exact_id:
        selected = [item for item in CHECKS if _case_id_of_name(item[0]) == exact_id or item[0] == exact_id]
        if not selected:
            print(f"字段 case_zero_match HISTORY_CASE_ID={exact_id!r} 零匹配：未命中任何用例")
            return 1
        if len(selected) > 1:
            print(f"字段 case_ambiguous HISTORY_CASE_ID={exact_id!r} 命中多项用例：{[n for n, _ in selected]}")
            return 1
        print(f"定向实际命中用例: {[n for n, _ in selected]}")
    elif only:
        selected = [item for item in CHECKS if only in item[0]]
        if not selected:
            print(f"字段 filter_zero_match HISTORY_FILTER={only!r} 零匹配：未命中任何用例")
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
    if failed:
        print(f"\n{total} 项检查 | {failed} 项失败")
        return 1
    print(f"\n{total} 项检查 | 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
