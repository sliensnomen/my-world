#!/usr/bin/env python3
"""PR05 历史分支性能与结构共享对照（不进 CI，不设机器相关耗时门槛）。"""
from __future__ import annotations

import argparse
import json
import os
import platform
import statistics
import sys
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from simulation.cognition import BeliefClaim, CognitionSnapshot  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.runtime.runtime import InitialState  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.runtime.serde import canonical_json  # noqa: E402
from simulation.history import (Branch, HistoryManager, HistorySnapshot,  # noqa: E402
                                ManagedRuntime, clone_cognition)
from simulation.tests.bench_execution import in_memory_world, handoff_proposal  # noqa: E402


def stats(values):
    return {"median": statistics.median(values), "min": min(values), "max": max(values),
            "unit": "s", "repeats": len(values)}


def write_output(payload, path, *, complete):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {**payload, "complete": bool(complete)}
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(document, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def fork_phase_stats(values):
    values = tuple(values)
    cold = values[0]
    warm = values[1:] or values
    return {"cold_seconds": cold, "warm_median_seconds": statistics.median(warm),
            "warm_min_seconds": min(warm), "warm_max_seconds": max(warm)}


def make_root(size, history=100, subjects=10, beliefs=5, pending=100):
    start = time.perf_counter()
    source = create_runtime(in_memory_world(size))
    source.advance_clock(5)
    manager = HistoryManager(mode="research")
    root = manager.create_root(source, history_id="root", execution_rules=[CustodyTransferRule()])
    for index in range(history):
        holders = ("a", "b", "c")
        result = root.execute_event(handoff_proposal(
            f"common-{index}", holders[index % 3], holders[(index + 1) % 3]))
        assert result.status == "Committed", result.reasons
    for subject_index in range(subjects):
        sid = f"subject-{subject_index}"
        claims = [BeliefClaim("background", f"key-{index}", f"value-{subject_index}-{index}",
                              fact_time=index) for index in range(beliefs)]
        root.grant_initial(sid, claims, at_time=1)
    for index in range(pending):
        root.send_message(message_id=f"pending-{index}", sender="source",
            receiver=f"subject-{index % subjects}",
            claims=[BeliefClaim("report", f"key-{index}", str(index), fact_time=5)],
            deliver_at=10, sent_time=5)
    return manager, root, time.perf_counter() - start


def full_copy_factory(root):
    snapshot = CognitionSnapshot.capture(root.cognition)
    rules = tuple(root.cognition._rules.values())
    feedback = tuple(root.cognition._feedback_rules.values())

    def fork(index):
        restored = snapshot.restore(visibility_rules=rules, feedback_rules=feedback)
        runtime = ManagedRuntime.from_runtime(restored.runtime)
        cognition = clone_cognition(restored, runtime)
        return Branch(history_id=f"A-{index}", parent_history_id="root", runtime=runtime,
                      cognition=cognition, execution_rules=root.execution_rules,
                      fork_checkpoint=root.fork_checkpoint, origin="full-copy-control")
    return fork


def overlay_copy_factory(root):
    def fork(index):
        runtime = ManagedRuntime(runtime_id=f"control-runtime-{index}", base=root.runtime._base,
            clock=root.runtime.clock(), overrides=dict(root.runtime._overrides),
            changes=list(root.runtime._changes), origin=root.runtime.origin,
            state_version=root.runtime.state_version)
        runtime._execution_ledger = list(root.runtime.execution_records())
        runtime._execution_index = dict(root.runtime._execution_index)
        cognition = clone_cognition(root.cognition, runtime)
        cognition._hist_state = dict(root.cognition._hist_state)
        return Branch(history_id=f"C-{index}", parent_history_id="root", runtime=runtime,
                      cognition=cognition, execution_rules=root.execution_rules,
                      fork_checkpoint=root.fork_checkpoint, origin="overlay-control")
    return fork


def shared_factory(manager):
    return lambda index: manager.fork("root", history_id=f"B-{index}")


def execute_unique(branch, index, count=1):
    holders = ("a", "b", "c")
    for offset in range(count):
        current = branch.runtime.override("custodian", "it-0")
        holder = current.value if current is not None else "a"
        target = holders[(holders.index(holder) + 1) % 3]
        result = branch.execute_event(handoff_proposal(
            f"unique-{branch.history_id}-{index}-{offset}", holder, target))
        assert result.status == "Committed", result.reasons


def measure_cell(size, branches, implementation, history=100, repeats=3):
    fork_times = []
    fork_phases = []
    first_reads = []
    first_writes = []
    repeated_writes = []
    compare_times = []
    freeze_times = []
    resume_times = []
    root_times = []
    for _ in range(repeats):
        manager, root, root_time = make_root(size, history)
        root_times.append(root_time)
        if implementation == "A":
            factory = full_copy_factory(root)
        elif implementation == "C":
            factory = overlay_copy_factory(root)
        else:
            factory = shared_factory(manager)
        branch_times = []
        children = []
        for index in range(branches):
            start = time.perf_counter()
            children.append(factory(index))
            branch_times.append(time.perf_counter() - start)
        fork_times.append(statistics.median(branch_times))
        fork_phases.append(fork_phase_stats(branch_times))
        structural = {
            "base_shared_after_fork": all(child.runtime._base is root.runtime._base for child in children),
            "event_prefix_shared_after_fork": all(
                getattr(child.runtime._execution_ledger, "tail_node", None) is root.runtime._execution_ledger.tail_node
                for child in children),
        }
        start = time.perf_counter()
        children[0].runtime.execution_records()
        children[0].cognition.view_for("subject-0")
        first_reads.append(time.perf_counter() - start)
        start = time.perf_counter()
        execute_unique(children[0], 0)
        first_writes.append(time.perf_counter() - start)
        start = time.perf_counter()
        execute_unique(children[0], 1, 10)
        repeated_writes.append((time.perf_counter() - start) / 10)
        if implementation == "B":
            start = time.perf_counter()
            manager.compare(str(children[0].history_id), str(children[1].history_id))
            compare_times.append(time.perf_counter() - start)
            start = time.perf_counter()
            manager.freeze(str(children[0].history_id))
            freeze_times.append(time.perf_counter() - start)
            start = time.perf_counter()
            manager.resume(str(children[0].history_id))
            resume_times.append(time.perf_counter() - start)
    memory = measure_memory(size, branches, implementation, history)
    return {
        "implementation": implementation, "objects": size, "branches": branches,
        "common_events": history, "subjects": 10, "beliefs_per_subject": 5,
        "pending_messages": 100, "root_create": stats(root_times),
        "structural_proof": structural,
        "fork_per_branch": stats(fork_times),
        "cold_fork": stats([phase["cold_seconds"] for phase in fork_phases]),
        "warm_fork": stats([phase["warm_median_seconds"] for phase in fork_phases]),
        "first_read": stats(first_reads),
        "first_write": stats(first_writes), "repeated_write_per_event": stats(repeated_writes),
        "compare": stats(compare_times) if compare_times else None,
        "freeze": stats(freeze_times) if freeze_times else None,
        "resume": stats(resume_times) if resume_times else None,
        **memory,
    }


def measure_memory(size, branches, implementation, history):
    manager, root, _ = make_root(size, history)
    if implementation == "A":
        factory = full_copy_factory(root)
    elif implementation == "C":
        factory = overlay_copy_factory(root)
    else:
        factory = shared_factory(manager)
    tracemalloc.start()
    before = tracemalloc.get_traced_memory()[0]
    children = []
    last_before = before
    for index in range(branches):
        if index == branches - 1:
            last_before = tracemalloc.get_traced_memory()[0]
        children.append(factory(index))
    current, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    checkpoint_bytes = None
    if implementation == "B":
        tracemalloc.start()
        cp_before = tracemalloc.get_traced_memory()[0]
        checkpoint = manager.save_checkpoint("root")
        cp_current = tracemalloc.get_traced_memory()[0]
        tracemalloc.stop()
        checkpoint_bytes = {
            "allocated_current_bytes": cp_current - cp_before,
            "fork_point_json_bytes": len(canonical_json(checkpoint.fork_point.to_dict()).encode()),
        }
    return {
        "peak_increment_bytes": peak - before, "current_increment_bytes": current - before,
        "average_branch_bytes": (current - before) / branches,
        "last_branch_marginal_bytes": current - last_before,
        "internal_checkpoint": checkpoint_bytes,
        "retained_branches": len(children),
    }


def should_skip(implementation, size, branches, history):
    if implementation == "B":
        return None
    if implementation == "A":
        allowed = ((history == 100 and ((size < 6000 and branches == 10)
                   or (size == 500 and branches == 100)))
                   or (history == 1000 and size == 500 and branches == 10))
        if allowed:
            return None
        return "安全停止：完整快照逐分支恢复在该组合上超过本机时间/内存预算；未运行、未推算"
    work = (size + history * 20) * branches
    limit = 3_000_000
    if work > limit:
        return f"安全停止：估计单元工作量 {work} 超过本脚本 C 组上限 {limit}；未运行、未推算"
    return None


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--quick", action="store_true")
    parser.add_argument("--output", default=str(ROOT / ".review-scratch" / "pr05-benchmark.json"))
    args = parser.parse_args()
    sizes = (500,) if args.quick else (500, 2000, 6000)
    branch_counts = (10, 100) if args.quick else (10, 100, 1000)
    histories = (1000,) if args.quick else (100, 1000, 10000)
    results = []
    output_path = Path(args.output)
    output_env = {"python": sys.version, "platform": platform.platform(),
                  "machine": platform.machine()}
    for history in histories:
        for size in sizes:
            for branches in branch_counts:
                for implementation in ("A", "C", "B"):
                    reason = should_skip(implementation, size, branches, history)
                    if reason:
                        results.append({"implementation": implementation, "objects": size,
                                        "branches": branches, "common_events": history,
                                        "skipped": reason})
                        write_output({"environment": output_env, "results": results}, output_path, complete=False)
                        print(f"SKIP {implementation} objects={size} branches={branches} history={history}: {reason}",
                              flush=True)
                        continue
                    print(f"RUN {implementation} objects={size} branches={branches} history={history}", flush=True)
                    row = measure_cell(size, branches, implementation, history,
                                       repeats=2 if args.quick else 3)
                    results.append(row)
                    write_output({"environment": output_env, "results": results}, output_path, complete=False)
                    print(f"  fork ms={row['fork_per_branch']['median'] * 1000:.4f} "
                          f"peak MB={row['peak_increment_bytes'] / 1e6:.3f} "
                          f"marginal KB={row['last_branch_marginal_bytes'] / 1e3:.3f}", flush=True)
    snapshot_rows = []
    for size in sizes:
        _, root, _ = make_root(size, 100)
        start = time.perf_counter()
        snapshot = HistorySnapshot.capture(root)
        elapsed = time.perf_counter() - start
        snapshot_rows.append({"objects": size, "common_events": 100,
                              "capture_seconds": elapsed,
                              "json_bytes": len(canonical_json(snapshot.document()).encode())})
    deep_rows = []
    for depth in (20, 100):
        manager, root, _ = make_root(500, 100)
        parent = "root"
        start = time.perf_counter()
        for index in range(depth):
            child = manager.fork(parent, history_id=f"deep-{index}")
            parent = str(child.history_id)
        deep_rows.append({"depth": depth, "total_seconds": time.perf_counter() - start,
                          "ancestors": len(manager.ancestors(parent))})
    output = {
        "environment": {"python": sys.version, "platform": platform.platform(),
                        "machine": platform.machine(), "pid": os.getpid()},
        "method": {"repeats": 2 if args.quick else 3,
                   "timing": "perf_counter 墙钟；tracemalloc 单独一轮测内存",
                   "base_load": "每组合 10 主体×5 信念 + 100 pending；事件数见 common_events",
                   "A": "完整 CognitionSnapshot 恢复式分叉",
                   "B": "PR05 持久链与 OverlayMap 结构共享",
                   "C": "共享 InitialState、复制全部动态容器的中间对照"},
        "results": results, "full_snapshots": snapshot_rows, "deep_chains": deep_rows,
    }
    write_output(output, output_path, complete=True)
    print(f"WROTE {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
