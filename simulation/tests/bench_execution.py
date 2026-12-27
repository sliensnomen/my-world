#!/usr/bin/env python3
"""PR 03 规模对照实验（不进 CI）。

报告：单事件验证次数、连续执行条数、世界规模（500/2000/6000 客体）、历史长度
（0/100/1000/10000 条事件）对验证、提交、有效查询、历史内存、快照与恢复/重放的影响；
另补两组覆盖规模对照（1 件物品交接 10000 次 vs 10000 件不同物品各交接一次）与事件 ID
索引查重耗时对照。不设依赖具体机器的绝对耗时门槛。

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

from simulation import Evidence, EvidenceKind, Ordering, load_world_state  # noqa: E402
from simulation.evidence import Attribute, Candidate, Entity  # noqa: E402
from simulation.world import WorldState  # noqa: E402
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


def in_memory_world(n_items: int) -> WorldState:
    """内存直接构造 PR 01 世界状态（避免为上万件物品写数万个卡片文件）。"""
    def _ev(card_id, val, field):
        return Evidence(kind=EvidenceKind.EVENT, card_id=card_id, rel=f"{card_id}.md",
                        digest="d", card_status="canon", source_field=field,
                        event_kind="custody", when=1.0, when_sort=1.0,
                        ordering=Ordering.WHEN_SORT)

    def _attr(name, subj, val):
        return Attribute(name, subj, candidates=(
            Candidate(value=val, support=(_ev(f"ev-{subj}-{name}", val, name),)),))

    ents = {eid: Entity(eid, "character", eid, "card") for eid in ("a", "b", "c")}
    ents["loc1"] = Entity("loc1", "location", "loc1", "card")
    attrs = {("location", eid): _attr("location", eid, "loc1") for eid in ("a", "b", "c")}
    for i in range(n_items):
        iid = f"it-{i}"
        ents[iid] = Entity(iid, "item", iid, "card")
        attrs[("custodian", iid)] = _attr("custodian", iid, "a")
        attrs[("location", iid)] = _attr("location", iid, "loc1")
    return WorldState(root=Path("<mem>"), entities=ents, timeline=(), attributes=attrs,
                      existences={}, anomalies=(), unreadable=(), issues=())


def _engine(rt):
    return ExecutionEngine(rt, rules=[CustodyTransferRule(), RelocationRule(edges=(("loc1", "loc2"),))])


def handoff_proposal(eid, deliverer, receiver, obj="it-0", at=5.0):
    return EventProposal(event_id=eid, event_type="custody_transfer", actor=deliverer,
                         participants=(("receiver", receiver),), objects=(obj,),
                         at=at, location="loc1", origin="test")


def handoffs(n: int, obj: str = "it-0"):
    holders = ("a", "b", "c")
    return [handoff_proposal(f"ev-{i}", holders[i % 3], holders[(i + 1) % 3], obj=obj)
            for i in range(n)]


def main() -> int:
    print("PR 03 规模对照实验（本机单次测量；不设硬门槛）")
    with tempfile.TemporaryDirectory() as tmp:
        small = build_world(Path(tmp) / "small", 20)
        runtime = create_runtime(load_world_state(small))
        runtime.advance_clock(5.0)
        engine = _engine(runtime)
        prop = handoffs(1)[0]

        print("\n① 单事件验证")
        for count in (100, 1000, 10000):
            start = time.perf_counter()
            for _ in range(count):
                v = engine.validate(prop, runtime)
                assert v.verdict == "valid"
            elapsed = time.perf_counter() - start
            print(f"  {count:>5} 次验证：{elapsed:.3f}s（平均 {elapsed / count * 1000:.4f} ms/次）")

        print("\n② 连续事件执行（1 件物品循环交接，测历史长度影响）")
        for count in (100, 1000, 10000):
            rt = create_runtime(load_world_state(small))
            rt.advance_clock(5.0)
            eng = _engine(rt)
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
                  f"覆盖+账本相关内存增量 {current / 1e6:.2f} MB")

        print("\n③ 不同基础世界规模（500 / 2000 / 6000 客体，测基础规模影响）")
        for size in (500, 2000, 6000):
            world = build_world(Path(tmp) / f"w{size}", size)
            rt = create_runtime(load_world_state(world))
            rt.advance_clock(5.0)
            eng = _engine(rt)
            start = time.perf_counter()
            for _ in range(100):
                eng.validate(prop, rt)
            t_validate = (time.perf_counter() - start) / 100

            start = time.perf_counter()
            for _ in range(100):
                EffectiveWorld(rt).effective("custodian", "it-0")
            t_query = (time.perf_counter() - start) / 100

            holder = "a"
            start = time.perf_counter()
            for i in range(100):
                target = "b" if holder == "a" else "a"
                eng.execute(handoff_proposal(f"sz-{size}-{i}", holder, target), rt)
                holder = target
            t_commit = (time.perf_counter() - start) / 100
            print(f"  {size} 客体：验证 {t_validate * 1000:.4f} ms，提交 {t_commit * 1000:.4f} ms，"
                  f"有效查询 {t_query * 1000:.4f} ms")

        print("\n④ 历史长度 0 / 100 / 1000 / 10000（内存、快照、恢复与重放）")
        for length in (0, 100, 1000, 10000):
            rt = create_runtime(in_memory_world(20))
            rt.advance_clock(5.0)
            eng = _engine(rt)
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
            start = time.perf_counter()
            eng.verify_history(rt_back, snap.records())
            t_verify = time.perf_counter() - start
            print(f"  历史 {length:>5} 条：账本内存增量 {ledger_mem / 1e6:.2f} MB，"
                  f"快照 JSON {size / 1e6:.2f} MB（创建 {t_snap:.3f}s），"
                  f"恢复（含历史一致性验证）{t_restore:.3f}s，差分重放 {t_replay:.3f}s，"
                  f"单独历史一致性验证 {t_verify:.3f}s")

        print("\n⑤ 运行期覆盖规模对照（10000 件不同物品各交接一次，同一基础世界）")
        rt_wide = create_runtime(in_memory_world(10000))
        rt_wide.advance_clock(5.0)
        eng_wide = _engine(rt_wide)
        props_wide = [handoff_proposal(f"w-{i}", "a", "b", obj=f"it-{i}") for i in range(10000)]
        tracemalloc.start()
        mem0 = tracemalloc.get_traced_memory()[0]
        t0 = time.perf_counter()
        for p in props_wide:
            r = eng_wide.execute(p, rt_wide)
            assert r.status == "Committed", (r.status, r.reasons)
        t_wide = time.perf_counter() - t0
        mem_wide = tracemalloc.get_traced_memory()[0] - mem0
        tracemalloc.stop()

        # 在同一基础世界上构造 0 / 1000 / 10000 个运行期覆盖键，测单点有效查询耗时
        for n_over in (0, 1000, 10000):
            rt_q = create_runtime(in_memory_world(10000))
            rt_q.advance_clock(5.0)
            eng_q = _engine(rt_q)
            for i in range(n_over):
                eng_q.execute(handoff_proposal(f"q-{n_over}-{i}", "a", "b", obj=f"it-{i}"), rt_q)
            start = time.perf_counter()
            for _ in range(10000):
                EffectiveWorld(rt_q).effective("custodian", "it-9999")
            t_q = (time.perf_counter() - start) / 10000
            print(f"  覆盖键 {n_over:>5} 个：单点有效查询 {t_q * 1000:.4f} ms")
        print(f"  10000 件不同物品各交接一次：总 {t_wide:.3f}s（平均 {t_wide / 10000 * 1000:.4f} ms/条），"
              f"覆盖+账本内存增量 {mem_wide / 1e6:.2f} MB，覆盖键数 {len(rt_wide.overrides())}")

        print("\n⑥ 事件 ID 索引查重（已有历史长度增长后重复提交旧事件 ID）")
        for length in (1000, 10000):
            rt = create_runtime(in_memory_world(20))
            rt.advance_clock(5.0)
            eng = _engine(rt)
            for p in handoffs(length):
                eng.execute(p, rt)
            dup = handoffs(1)[0]
            start = time.perf_counter()
            for _ in range(1000):
                r = eng.execute(dup, rt)
                assert r.status == "Duplicate"
            elapsed = time.perf_counter() - start
            print(f"  历史 {length:>5} 条时 1000 次重复事件查重：{elapsed:.4f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
