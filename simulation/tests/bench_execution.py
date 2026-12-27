#!/usr/bin/env python3
"""PR 03 规模对照实验（不进 CI）。

按任务书十四节报告：单事件验证次数、连续执行条数、世界规模（500/2000/6000 客体）、历史长度
（0/100/1000/10000 条事件）对验证、提交、有效查询、历史内存、快照与恢复/重放的影响。
不设依赖具体机器的绝对耗时门槛。

用法: python3 simulation/tests/bench_execution.py
"""
from __future__ import annotations

import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import load_world_state  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EffectiveWorld, EventProposal  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.execution.executor import ExecutionEngine  # noqa: E402
from simulation.execution.relocation import RelocationRule  # noqa: E402
from simulation.execution.snapshot import ExecutionSnapshot  # noqa: E402

BODY = "正文" * 120


def _card(eid, type_, extra=""):
    lines = [f"id: {eid}", f"title: {eid}", f"type: {type_}", "author: t", "date: 2026-01-01",
             "status: canon", "load_bearing: false", "canon_refs: []", "conflicts_with: []",
             "depends_on: []", "superseded_by: null", "ai_assisted: false"]
    if extra:
        lines.extend(extra.rstrip("\n").splitlines())
    return "---\n" + "\n".join(lines) + f"\n---\n\n{BODY}\n"


def _event(eid, kind, ws, to, obj, by="a"):
    lines = [f"id: {eid}", f"title: {eid}", "type: event", "author: t", "date: 2026-01-01",
             "status: canon", "load_bearing: false", f"when_sort: {ws}", f"event_kind: {kind}"]
    for name, ids in (("by", (by,) if kind in ("transfer", "custody") else ()),
                      ("to", (to,)), ("object", (obj,))):
        if ids:
            lines.append(f"{name}:")
            lines.extend(f"- {x}" for x in ids)
    return "---\n" + "\n".join(lines) + f"\n---\n\n{BODY}\n"


def build_world(root: Path, n_items: int) -> Path:
    (root / "entries").mkdir(parents=True, exist_ok=True)
    for eid in ("a", "b", "c"):
        (root / "entries" / f"{eid}.md").write_text(_card(eid, "character"), encoding="utf-8")
    for eid in ("loc1", "loc2"):
        (root / "entries" / f"{eid}.md").write_text(_card(eid, "location"), encoding="utf-8")
    for eid in ("a", "b", "c"):
        (root / "entries" / f"ev-cm-{eid}.md").write_text(
            _event(f"ev-cm-{eid}", "move", 1.0, "loc1", eid), encoding="utf-8")
    for i in range(n_items):
        (root / "entries" / f"it-{i}.md").write_text(_card(f"it-{i}", "item"), encoding="utf-8")
        (root / "entries" / f"ev-init-{i}.md").write_text(
            _event(f"ev-init-{i}", "custody", 1.0, "a", f"it-{i}"), encoding="utf-8")
        (root / "entries" / f"ev-mv-{i}.md").write_text(
            _event(f"ev-mv-{i}", "move", 1.0, "loc1", f"it-{i}"), encoding="utf-8")
    return root


def _engine():
    return ExecutionEngine(rules=[CustodyTransferRule(), RelocationRule(edges=(("loc1", "loc2"),))])


def _handoff(eid, receiver, at=5.0):
    return EventProposal(event_id=eid, event_type="custody_transfer", actor=None,
                         participants=(("receiver", receiver),), objects=("it-0",),
                         at=at, location="loc1", origin="test")


def handoff_proposal(eid, deliverer, receiver, at=5.0):
    return EventProposal(event_id=eid, event_type="custody_transfer", actor=deliverer,
                         participants=(("receiver", receiver),), objects=("it-0",),
                         at=at, location="loc1", origin="test")


def handoffs(n: int):
    holders = ("a", "b", "c")
    return [handoff_proposal(f"ev-{i}", holders[i % 3], holders[(i + 1) % 3]) for i in range(n)]


def main() -> int:
    print("PR 03 规模对照实验（本机单次测量；不设硬门槛）")
    with tempfile.TemporaryDirectory() as tmp:
        # ① ② 基准世界：小规模世界，测验证与连续执行次数
        small = build_world(Path(tmp) / "small", 20)
        runtime = create_runtime(load_world_state(small))
        runtime.advance_clock(5.0)
        engine = _engine()
        prop = handoffs(1)[0]

        print("\n① 单事件验证")
        for count in (100, 1000, 10000):
            start = time.perf_counter()
            for _ in range(count):
                v = engine.validate(prop, runtime)
                assert v.verdict == "valid"
            elapsed = time.perf_counter() - start
            print(f"  {count:>5} 次验证：{elapsed:.3f}s（平均 {elapsed / count * 1000:.4f} ms/次）")

        print("\n② 连续事件执行")
        for count in (100, 1000, 10000):
            rt = create_runtime(load_world_state(small))
            rt.advance_clock(5.0)
            eng = _engine()
            tracemalloc.start()
            start = time.perf_counter()
            for p in handoffs(count):
                r = eng.execute(p, rt)
                if r.status != "Committed":
                    raise SystemExit(f"连续执行中断：{r.status} {r.reasons}")
            elapsed = time.perf_counter() - start
            current = tracemalloc.get_traced_memory()[0]
            tracemalloc.stop()
            print(f"  {count:>5} 条执行：{elapsed:.3f}s（平均 {elapsed / count * 1000:.4f} ms/条），"
                  f"执行后账本相关内存 {current / 1e6:.2f} MB")

        # ③ 不同世界规模：验证、提交、有效查询耗时
        print("\n③ 不同世界规模（单事件）")
        for size in (500, 2000, 6000):
            world = build_world(Path(tmp) / f"w{size}", size)
            rt = create_runtime(load_world_state(world))
            rt.advance_clock(5.0)
            eng = _engine()
            start = time.perf_counter()
            for _ in range(100):
                eng.validate(prop, rt)
            t_validate = (time.perf_counter() - start) / 100

            start = time.perf_counter()
            for _ in range(100):
                EffectiveWorld(rt).effective("custodian", "it-0")
            t_query = (time.perf_counter() - start) / 100

            # 状态提交：交替移交两个角色，各做 100 次
            holder = "a"
            start = time.perf_counter()
            for i in range(100):
                target = "b" if holder == "a" else "a"
                eng.execute(handoff_proposal(f"sz-{size}-{i}", holder, target), rt)
                holder = target
            t_commit = (time.perf_counter() - start) / 100
            print(f"  {size} 客体：验证 {t_validate * 1000:.4f} ms，提交 {t_commit * 1000:.4f} ms，"
                  f"有效查询 {t_query * 1000:.4f} ms")

        # ④ 历史长度 0 / 100 / 1000 / 10000
        print("\n④ 历史长度对内存、快照、恢复与重放的影响")
        for length in (0, 100, 1000, 10000):
            rt = create_runtime(load_world_state(small))
            rt.advance_clock(5.0)
            eng = _engine()
            tracemalloc.start()
            base_mem = tracemalloc.get_traced_memory()[0]
            for p in handoffs(length):
                eng.execute(p, rt)
            ledger_mem = tracemalloc.get_traced_memory()[0] - base_mem
            start = time.perf_counter()
            snap = ExecutionSnapshot.capture(rt, eng.ledger)
            t_snap = time.perf_counter() - start
            tracemalloc.stop()

            from simulation.runtime.serde import canonical_json
            size = len(canonical_json(snap.to_document()).encode("utf-8"))
            start = time.perf_counter()
            rt_back = snap.restore()
            t_restore = time.perf_counter() - start
            start = time.perf_counter()
            replayed = eng.replay(rt.state(), snap.records())
            t_replay = time.perf_counter() - start
            print(f"  历史 {length:>5} 条：账本内存增量 {ledger_mem / 1e6:.2f} MB，"
                  f"快照 JSON {size / 1e6:.2f} MB（创建 {t_snap:.3f}s），"
                  f"恢复 {t_restore:.3f}s，重放 {t_replay:.3f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
