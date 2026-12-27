#!/usr/bin/env python3
"""PR 02 规模对照实验（不进 CI）。

报告创建运行实例、创建快照、保存／加载、从快照恢复的耗时与内存峰值，随世界规模与实例数
的变化。**不设依赖具体机器的硬门槛**，也不宣称未测量的性能提升——数字只描述这台机器上
的这一次测量。

用法: python3 simulation/tests/bench_runtime.py [条目规模 ...]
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
from simulation.runtime import (InitialState, create_runtime,  # noqa: E402
                                create_runtime_from_snapshot, load_snapshot,
                                save_snapshot)
from simulation.runtime.testsupport import test_delta  # noqa: E402

BODY = "正文" * 120
INSTANCE_COUNTS = (10, 100, 1000)


def card(entry_id: str, type_: str) -> str:
    return (f"---\nid: {entry_id}\ntitle: {entry_id}\ntype: {type_}\n"
            f"author: t\ndate: 2026-01-01\nstatus: canon\nload_bearing: false\n"
            f"canon_refs: []\nconflicts_with: []\ndepends_on: []\nsuperseded_by: null\n"
            f"ai_assisted: false\n---\n\n{BODY}\n")


def transfer(entry_id: str, when_sort, obj: str, to: str) -> str:
    sort_line = "" if when_sort is None else f"when_sort: {when_sort}\n"
    return (f"---\nid: {entry_id}\ntitle: {entry_id}\ntype: event\n"
            f"author: t\ndate: 2026-01-01\nstatus: canon\nload_bearing: false\n"
            f"{sort_line}event_kind: transfer\n"
            f"by:\n- {to}\nto:\n- {to}\nobject:\n- {obj}\n"
            f"canon_refs: []\nconflicts_with: []\ndepends_on: []\nsuperseded_by: null\n"
            f"ai_assisted: false\n---\n\n{BODY}\n")


def build_world(root: Path, n: int, *, unordered: bool = False) -> Path:
    entries = root / "entries"
    for kind in ("items", "characters", "events", "locations"):
        (entries / kind).mkdir(parents=True, exist_ok=True)
    (entries / "locations" / "harbor.md").write_text(card("harbor", "location"),
                                                    encoding="utf-8")
    for i in range(n):
        (entries / "items" / f"obj-{i}.md").write_text(card(f"obj-{i}", "item"),
                                                       encoding="utf-8")
        (entries / "characters" / f"who-{i}.md").write_text(card(f"who-{i}", "character"),
                                                            encoding="utf-8")
        (entries / "events" / f"ev-{i}.md").write_text(
            transfer(f"ev-{i}", None if unordered else float(i), f"obj-{i}", f"who-{i}"),
            encoding="utf-8")
    return root


def _timed(fn):
    tracemalloc.start()
    start = time.perf_counter()
    result = fn()
    elapsed = time.perf_counter() - start
    peak = tracemalloc.get_traced_memory()[1]
    tracemalloc.stop()
    return result, elapsed, peak


def measure(n: int, *, unordered: bool = False) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        world = build_world(Path(tmp) / "world", n, unordered=unordered)
        base, t_base, peak_base = _timed(lambda: InitialState.from_state(load_world_state(world)))

        create = {}
        for count in INSTANCE_COUNTS:
            _, elapsed, peak = _timed(lambda c=count: [create_runtime(base) for _ in range(c)])
            create[count] = (elapsed, peak)
        runtimes = [create_runtime(base) for _ in range(10)]
        for runtime in runtimes:
            runtime.commit(test_delta("obj-0", "holder", "who-1"))

        snapshot, t_snapshot, peak_snapshot = _timed(
            lambda: runtimes[0].snapshot(snapshot_id="s", created_at="2026-01-01T00:00:00Z"))
        path = Path(tmp) / "store" / "s.json"
        _, t_save, _ = _timed(lambda: save_snapshot(snapshot, path))
        loaded, t_load, _ = _timed(lambda: load_snapshot(path))
        _, t_restore, peak_restore = _timed(lambda: create_runtime_from_snapshot(loaded))
        size = path.stat().st_size
    return {
        "n": n, "base": (t_base, peak_base), "create": create,
        "snapshot": (t_snapshot, peak_snapshot), "save": t_save, "load": t_load,
        "restore": (t_restore, peak_restore), "size": size,
    }


def main(argv: list[str]) -> int:
    unordered = "--unordered" in argv
    sizes = [int(x) for x in argv if x != "--unordered"] or [500, 2000, 6000]
    label = "无序时间线（事件缺 when_sort）" if unordered else "有序时间线"
    print(f"规模对照实验 · {label}（本机单次测量；时间单位秒，内存为 tracemalloc 峰值 MB）")
    for n in sizes:
        row = measure(n, unordered=unordered)
        base_t, base_m = row["base"]
        print(f"\n== 世界规模 {n} 个客体（{n * 3 + 1} 张卡）")
        print(f"  读入、冻结并缓存载荷：{base_t:.3f}s / {base_m / 1e6:.1f}MB")
        for count, (elapsed, peak) in row["create"].items():
            print(f"  创建 {count:>4} 个实例：{elapsed:.3f}s / {peak / 1e6:.1f}MB"
                  f"（平均 {elapsed / count * 1000:.3f} ms/个）")
        snap_t, snap_m = row["snapshot"]
        print(f"  创建 1 个快照：{snap_t:.3f}s / {snap_m / 1e6:.1f}MB，"
              f"文件 {row['size'] / 1e6:.1f}MB")
        print(f"  保存 {row['save']:.3f}s；加载 {row['load']:.3f}s")
        restore_t, restore_m = row["restore"]
        print(f"  从快照恢复实例：{restore_t:.3f}s / {restore_m / 1e6:.1f}MB")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
