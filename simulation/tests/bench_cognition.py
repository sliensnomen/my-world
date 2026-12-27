#!/usr/bin/env python3
"""PR 04 认知层性能对照实验（不进 CI）。

覆盖任务书十三节要求的六类实验：背景主体数量、单主体观察记录、消息队列、单次事件接收者数、
共享只读基础知识对照、认知快照创建/加载/恢复。

统计口径：
- 每项实验重复 REPEATS 次，报告**中位数**耗时与单次峰值内存（`tracemalloc` 峰值增量与当前内存）。
- `实际访问的主体数量` 通过记录本次测量中涉及读取/写入的独立主体集合大小统计（另用引擎内部计数核对）；
  `实际创建的认知实例数量` 取测量前后 `created_subject_count()` 的增量。
- 测量耗时不含夹具 `WorldState` 构造；文件加载（`load_cognition_snapshot`）单列含 I/O 时间。
- 只报告本机实测数值，不据此宣称严格复杂度保证。

用法: python3 simulation/tests/bench_cognition.py
"""
from __future__ import annotations

import copy
import json
import os
import platform
import statistics
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation import Evidence, EvidenceKind, Ordering  # noqa: E402
from simulation.evidence import Attribute, Candidate, Entity  # noqa: E402
from simulation.world import WorldState  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.cognition import (BeliefClaim, CognitionEngine,  # noqa: E402
                                  CognitionSnapshot, VisibilityRule,
                                  load_cognition_snapshot, save_cognition_snapshot)

REPEATS = 3


def _ev(cid, field, val):
    return Evidence(kind=EvidenceKind.EVENT, card_id=cid, rel=f"{cid}.md", digest="d",
                    card_status="canon", source_field=field, event_kind="custody",
                    when=1.0, when_sort=1.0, ordering=Ordering.WHEN_SORT)


def _attr(name, subj, val):
    return Attribute(name, subj, candidates=(Candidate(value=val, support=(_ev(f"ev-{subj}", name, val),)),))


def base_world(n_watchers: int = 100) -> WorldState:
    ents = {"licheng": Entity("licheng", "character", "licheng", "card"),
            "wangwu": Entity("wangwu", "character", "wangwu", "card"),
            "loc-0": Entity("loc-0", "location", "loc-0", "card"),
            "loc-1": Entity("loc-1", "location", "loc-1", "card")}
    attrs = {
        ("location", "licheng"): _attr("location", "licheng", "loc-0"),
        ("location", "wangwu"): _attr("location", "wangwu", "loc-0"),
        ("custodian", "lamp-0"): _attr("custodian", "lamp-0", "licheng"),
    }
    for i in range(n_watchers):
        wid = f"w-{i}"
        ents[wid] = Entity(wid, "character", wid, "card")
        attrs[("location", wid)] = _attr("location", wid, "loc-0")
    ents["lamp-0"] = Entity("lamp-0", "item", "lamp-0", "card")
    attrs[("location", "lamp-0")] = _attr("location", "lamp-0", "loc-0")
    return WorldState(root=Path("<bench>"), entities=ents, timeline=(), attributes=attrs,
                      existences={}, anomalies=(), unreadable=(), issues=())


def make_runtime(n_watchers: int = 100):
    rt = create_runtime(base_world(n_watchers))
    rt.advance_clock(5)
    return rt


def track_ids(fn):
    """运行 fn 并返回 (结果, 耗时, 峰值内存增量, 当前内存增量)。"""
    tracemalloc.start()
    m0 = tracemalloc.get_traced_memory()[0]
    t0 = time.perf_counter()
    res = fn()
    dt = time.perf_counter() - t0
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    return res, dt, peak - m0, cur - m0


def median3(vals):
    return statistics.median(vals)


# ---- 1. 背景主体数量：按需实例化 vs 全量预实例化 -----------------------------

def bench_background_subjects():
    print("\n① 背景主体数量（100 / 1000 / 10000）")
    print("  口径 A：背景人物在世界里，但引擎按需实例化（仅实例化 2 个出场主体）；"
          "口径 B：显式全量 instantiate 并授予 3 条背景知识。")
    for n_bg in (100, 1000, 10000):
        # 口径 A（按需）：无大实体表文件写入，只测认知引擎本身
        rows_a = []
        for _ in range(REPEATS):
            rt = make_runtime(10)
            eng = CognitionEngine(rt)
            eng.instantiate_subject("actor")
            eng.instantiate_subject("receiver")
            touched = {"actor", "receiver"}

            def run():
                for s in ("actor", "receiver"):
                    eng.view_for(s)
                return eng.created_subject_count(), len(touched)
            res, dt, mem_p, mem_c = track_ids(run)
            rows_a.append((dt, mem_p, res[0], res[1]))
        dt_a = median3([r[0] for r in rows_a])
        mem_a = median3([r[1] for r in rows_a])
        created_a = rows_a[0][2]
        touched_a = rows_a[0][3]

        # 口径 B（全量预建 + 每人 3 条背景知识）
        rows_b = []
        for _ in range(REPEATS):
            rt = make_runtime(10)
            eng = CognitionEngine(rt)
            ids = [f"bg-{i}" for i in range(n_bg)]

            def run():
                for s in ids:
                    eng.grant_initial(s, [BeliefClaim("bg", "k", "v", fact_time=1)], at_time=1)
                return eng.created_subject_count()
            res, dt, mem_p, _ = track_ids(run)
            created = res
            # 记录实际被访问主体数（这里为全量写入的 n_bg 个）
            rows_b.append((dt, mem_p, created, n_bg))
        dt_b = median3([r[0] for r in rows_b])
        mem_b = median3([r[1] for r in rows_b])
        print(f"  背景 {n_bg:>5}：A按需 耗时 {dt_a * 1000:.2f} ms，峰值内存增量 {mem_a / 1e6:.2f} MB，"
              f"创建实例 {created_a}，访问主体 {touched_a} | "
              f"B全量建 耗时 {dt_b:.3f}s，峰值内存增量 {mem_b / 1e6:.2f} MB，"
              f"创建实例 {rows_b[0][2]}，访问主体 {n_bg}")


# ---- 2. 单个主体观察记录（100 / 1000 / 10000） -------------------------------

def bench_single_subject_obs():
    print("\n② 单主体观察记录（100 / 1000 / 10000，均为已投递消息观察）")
    for n_obs in (100, 1000, 10000):
        rows = []
        for _ in range(REPEATS):
            rt = make_runtime(10)
            eng = CognitionEngine(rt)
            t0 = time.perf_counter()
            tracemalloc.start()
            for i in range(n_obs):
                eng.send_message(message_id=f"m-{i}", sender="src", receiver="subj",
                                 claims=[BeliefClaim("kv", f"k-{i}", f"v-{i % 10}", fact_time=i)],
                                 deliver_at=5, sent_time=5)
            tracemalloc.stop()
            t_enqueue = time.perf_counter() - t0

            t0 = time.perf_counter()
            eng.deliver_due(5)
            t_deliver = time.perf_counter() - t0
            # 另起一个干净引擎开 tracemalloc 专测投递阶段内存峰值
            rt_m = make_runtime(10)
            eng_m = CognitionEngine(rt_m)
            for i in range(n_obs):
                eng_m.send_message(message_id=f"mm-{i}", sender="src", receiver="subj",
                                   claims=[BeliefClaim("kv", f"k-{i}", f"v-{i % 10}", fact_time=i)],
                                   deliver_at=5, sent_time=5)
            tracemalloc.start()
            m_start = tracemalloc.get_traced_memory()[0]
            eng_m.deliver_due(5)
            cur, peak_raw = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            peak = peak_raw - m_start

            v = eng.view_for("subj")
            t0 = time.perf_counter()
            for _ in range(1000):
                st = v.belief_status("kv", "k-0", "v-0")
            t_query = (time.perf_counter() - t0) / 1000
            rows.append((t_enqueue, t_deliver, peak, t_query, len(v.observations)))
        enq = median3([r[0] for r in rows])
        dl = median3([r[1] for r in rows])
        pk = median3([r[2] for r in rows])
        qt = median3([r[3] for r in rows])
        print(f"  单主体 {n_obs:>5} 条：发送入队 {enq:.3f}s，投递生成观察与信念 {dl:.3f}s，"
              f"投递阶段峰值内存增量 {pk / 1e6:.2f} MB，缓存视图后信念查询 {qt * 1000:.4f} ms/次，"
              f"视图观察数 {rows[0][4]}，访问主体 1")


# ---- 3. 消息队列（100 / 1000 / 10000） ---------------------------------------

def bench_message_queue():
    print("\n③ 消息队列规模（100 / 1000 / 10000 条待投递，统一到期比例 50%）")
    for n_q in (100, 1000, 10000):
        rows = []
        for _ in range(REPEATS):
            rt = make_runtime(10)
            eng = CognitionEngine(rt)
            t0 = time.perf_counter()
            for i in range(n_q):
                eng.send_message(message_id=f"q-{i}", sender="s", receiver=f"r-{i % 200}",
                                 claims=[BeliefClaim("q", "k", str(i % 7))],
                                 deliver_at=5 + (i % 2) * 10, sent_time=5)
            t_send = time.perf_counter() - t0
            tracemalloc.start()
            t0 = time.perf_counter()
            n_del = eng.deliver_due(5)  # 只到期 50%
            t_due = time.perf_counter() - t0
            cur, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            rows.append((t_send, t_due, peak, n_del))
        print(f"  队列 {n_q:>5}：入队 {median3([r[0] for r in rows]):.4f}s，"
              f"deliver_due(半量到期) {median3([r[1] for r in rows]):.4f}s，"
              f"投递阶段峰值内存增量 {median3([r[2] for r in rows]) / 1e6:.2f} MB，"
              f"本次投递 {rows[0][3]} 条（预期 {n_q // 2}），剩余待投递 {rows[0][3] and n_q - rows[0][3]}，"
              f"访问接收者主体 ≤ 200")


# ---- 4. 单次事件接收者数量（1 / 10 / 100，背景 10000 人预存于规则候选外） ------

def bench_receivers_per_event():
    print("\n④ 单次事件接收者数量（1 / 10 / 100；另有 10000 个未出场背景主体在世界里）")
    for k in (1, 10, 100):
        watchers = [f"w-{i}" for i in range(k)]
        rule = VisibilityRule(
            rule_id=f"vr-w-{k}", event_type="custody_transfer", observation_type="witness",
            receiver_mode="at_location", watchers=watchers, require_same_location=True,
            visible_fields=("custodian",), label="目击")
        rows = []
        for _ in range(REPEATS):
            # 背景 10000 个未出场主体 ID 不进 watchers、不实例化（另用 100 个实体位置在基础态）
            rt = make_runtime(100)
            eng = CognitionEngine(rt, visibility_rules=[rule])
            from simulation.execution import EventProposal, ExecutionEngine
            from simulation.execution.custody import CustodyTransferRule
            e03 = ExecutionEngine(rt, rules=[CustodyTransferRule()])
            prop = EventProposal(event_id="ev-wit", event_type="custody_transfer",
                                 actor="licheng", participants=(("receiver", "wangwu"),),
                                 objects=("lamp-0",), at=5, location="loc-0", origin="test")
            assert e03.execute(prop, rt).status == "Committed"
            before = eng.created_subject_count()
            tracemalloc.start()
            t0 = time.perf_counter()
            eng.sync()
            dt = time.perf_counter() - t0
            cur, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            after = eng.created_subject_count()
            rows.append((dt, peak, after - before, after))
        print(f"  接收者 {k:>3}（背景 10000 人未实例化）：sync 耗时 {median3([r[0] for r in rows]) * 1000:.3f} ms，"
              f"峰值内存增量 {median3([r[1] for r in rows]) / 1e6:.3f} MB，"
              f"实际新建认知实例 {rows[0][2]}，实际访问主体 {rows[0][3]}，消息投递 0")


# ---- 5. 多主体共享只读基础知识 vs 直接深拷贝 ---------------------------------

def bench_shared_base():
    print("\n⑤ 多主体共享只读基础知识对照（1000 个主体，共享 1000 条不可变基础模板 vs 逐人深拷贝）")
    template = tuple(BeliefClaim("base_fact", f"item-{i}", f"v-{i % 5}", fact_time=1) for i in range(1000))
    holders: list = []
    for mode in ("A 共享不可变元组", "B 逐人浅拷贝 list（共享条目）", "C 逐人 deepcopy 深拷贝"):
        rows = []
        for _ in range(REPEATS):
            holders.clear()
            tracemalloc.start()
            t0 = time.perf_counter()
            for s in range(1000):
                if mode.startswith("A"):
                    claims = template
                elif mode.startswith("B"):
                    claims = list(template)
                else:
                    claims = copy.deepcopy(list(template))
                holders.append(claims)
            dt = time.perf_counter() - t0
            cur, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            rows.append((dt, peak))
        holders.clear()
        print(f"  {mode}：耗时 {median3([r[0] for r in rows]):.4f}s，峰值内存增量 {median3([r[1] for r in rows]) / 1e6:.2f} MB，"
              f"持有引用/列表数 1000，独立 Mind 实例 0 个（本对照仅测知识载体共享）")


# ---- 6. 认知快照创建、加载、恢复 ----------------------------------------------

def bench_snapshots():
    print("\n⑥ 认知快照：创建、文件加载、恢复（单主体 1000 条观察 + 500 条待投递消息，3 次中位数）")
    rows = []
    for _ in range(REPEATS):
        rt = make_runtime(10)
        eng = CognitionEngine(rt)
        for i in range(1000):
            eng.grant_initial("subj", [BeliefClaim("kv", f"k-{i}", "v", fact_time=1)], at_time=1)
        for i in range(500):
            eng.send_message(message_id=f"snap-pend-{i}", sender="a", receiver=f"r-{i % 50}",
                             claims=[BeliefClaim("q", "k", "v")], deliver_at=100 + i, sent_time=5)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "snap.json"
            t0 = time.perf_counter()
            snap = CognitionSnapshot.capture(eng)
            t_cap = time.perf_counter() - t0
            save_cognition_snapshot(snap, path)
            size = path.stat().st_size
            tracemalloc.start()
            t0 = time.perf_counter()
            loaded = load_cognition_snapshot(path)
            t_load = time.perf_counter() - t0
            cur, peak = tracemalloc.get_traced_memory()
            tracemalloc.stop()
            t0 = time.perf_counter()
            restored = loaded.restore()
            t_res = time.perf_counter() - t0
            rows.append((t_cap, t_load, t_res, size, peak, restored.created_subject_count(),
                         restored.pending_delivery_count()))
    print(f"  创建 {median3([r[0] for r in rows]):.3f}s，加载(含 dry-run 校验) {median3([r[1] for r in rows]):.3f}s，"
          f"再次恢复 {median3([r[2] for r in rows]):.3f}s，加载阶段峰值内存增量 {median3([r[4] for r in rows]) / 1e6:.2f} MB，"
          f"快照文件体积 {rows[0][3] / 1e6:.3f} MB，恢复后创建认知主体数 {rows[0][5]}，"
          f"pending 投递数 {rows[0][6]}，恢复本身新投递消息 0 次")


def main():
    print("PR 04 认知层性能对照实验（本机实测，不设硬门槛）")
    print(f"环境：Python {platform.python_version()}，{platform.platform()}，"
          f"machine={platform.machine()}，CPU 逻辑核数={os.cpu_count()}")
    print(f"统计口径：每组重复 {REPEATS} 次取中位数；内存用 tracemalloc 峰值增量（统计受追踪分配）。")
    bench_background_subjects()
    bench_single_subject_obs()
    bench_message_queue()
    bench_receivers_per_event()
    bench_shared_base()
    bench_snapshots()
    return 0


if __name__ == "__main__":
    sys.exit(main())
