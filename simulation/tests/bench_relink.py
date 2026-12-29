#!/usr/bin/env python3
"""PR06.5 分叉谱系核验计数与耗时基准；独立专项运行，不进入日常测试发现。"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import run_history_tests as h  # noqa: E402

SCALES = (1, 8, 32, 100)
SIM_SCRIPTS = (
    "simulation/tests/run_tests.py",
    "simulation/tests/run_runtime_tests.py",
    "simulation/tests/run_execution_tests.py",
    "simulation/tests/run_cognition_tests.py",
    "simulation/tests/run_history_tests.py",
    "simulation/tests/run_dependency_tests.py",
)


def clean_env():
    env = dict(os.environ)
    for key in ("HISTORY_FILTER", "HISTORY_CASE_ID", "DEPENDENCY_FILTER", "DEPENDENCY_CASE_ID"):
        env.pop(key, None)
    return env


def commit_sha():
    out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
    return out.stdout.strip()


def root_with_hundred(manager_factory, tmp):
    manager, root, _, _ = manager_factory(Path(tmp))
    for index in range(100):
        result = root.execute_event(h.custody_proposal(
            f"common-{index}", actor="licheng" if index % 2 == 0 else "wangwu",
            receiver="wangwu" if index % 2 == 0 else "licheng"))
        if result.status != "Committed":
            raise RuntimeError(f"共同事件提交失败：{result.status}")
    return manager, root


class ContentCheckProbe:
    def __init__(self, manager):
        self.calls = []
        self._original = manager._checkpoint_matches_parent
        manager._checkpoint_matches_parent = self._call

    def _call(self, checkpoint, parent):
        self.calls.append((str(checkpoint.checkpoint_id), str(parent.history_id)))
        return self._original(checkpoint, parent)


def measure_scale(n):
    with tempfile.TemporaryDirectory() as tmp:
        manager, _ = root_with_hundred(h.make_manager, tmp)
        calls_per_fork = []
        children = []
        old_cp_ids = set()
        sibling_rechecks = 0
        total_calls = 0
        for i in range(n):
            local = []
            original = manager._checkpoint_matches_parent

            def tracked(checkpoint, parent, _local=local):
                _local.append(str(checkpoint.checkpoint_id))
                return original(checkpoint, parent)

            manager._checkpoint_matches_parent = tracked
            child = manager.fork("root", history_id=f"child-{i}")
            manager._checkpoint_matches_parent = original
            children.append(child)
            calls_per_fork.append(len(local))
            total_calls += len(local)
            sibling_rechecks += sum(1 for cp_id in local if cp_id in old_cp_ids)
            old_cp_ids.add(str(child.fork_checkpoint.checkpoint_id))

        w_start = time.perf_counter()
        for i, child in enumerate(children):
            child.execute_event(h.custody_proposal(f"branch-write-{i}", receiver="zhangsan"))
        write_seconds = time.perf_counter() - w_start

        q_start = time.perf_counter()
        parent_flags = [manager.parent_present(str(child.history_id)) for child in children]
        query_seconds = time.perf_counter() - q_start
        all_linked = all(parent_flags)

    with tempfile.TemporaryDirectory() as tmp:
        manager, _ = root_with_hundred(h.make_manager, tmp)
        start = time.perf_counter()
        for i in range(n):
            manager.fork("root", history_id=f"child-{i}")
        fork_seconds = time.perf_counter() - start

    return {
        "n": n,
        "total_content_checks": total_calls,
        "per_fork_content_checks": calls_per_fork,
        "old_sibling_rechecks": sibling_rechecks,
        "checks_per_new_child_min": min(calls_per_fork) if calls_per_fork else 0,
        "bound_2n": 2 * n,
        "meets_2n_and_zero_sibling": total_calls <= 2 * n and sibling_rechecks == 0,
        "fork_seconds": fork_seconds,
        "child_writes_seconds": write_seconds,
        "parent_present_query_seconds": query_seconds,
        "all_parent_present": all_linked,
    }


def measure_suite(script, samples, warmup):
    env = clean_env()
    times = []
    if warmup:
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, script], cwd=ROOT, env=env,
                              capture_output=True, text=True)
        if proc.returncode != 0:
            raise RuntimeError(f"预热套件失败 {script}: {proc.stdout[-2000:]}")
    for _ in range(samples):
        t0 = time.perf_counter()
        proc = subprocess.run([sys.executable, script], cwd=ROOT, env=env,
                              capture_output=True, text=True)
        dt = time.perf_counter() - t0
        if proc.returncode != 0:
            raise RuntimeError(f"套件失败 {script}: {proc.stdout[-2000:]}")
        times.append(dt)
    return times


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--label", default="run")
    parser.add_argument("--output", required=True)
    parser.add_argument("--samples", type=int, default=3)
    parser.add_argument("--scales-only", action="store_true")
    parser.add_argument("--only", choices=("scales", "h71", "history", "l2"), default=None)
    args = parser.parse_args()

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    report = {
        "label": args.label,
        "commit": commit_sha(),
        "root": str(ROOT),
        "python": sys.version,
        "executable": sys.executable,
        "platform": platform.platform(),
        "processor": platform.processor(),
        "cpu_count": os.cpu_count(),
        "probe_enabled_for_timing": False,
    }

    def save(stage):
        report["completed_stage"] = stage
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"STAGE {stage} saved -> {out}", flush=True)

    only = args.only
    if only in (None, "scales"):
        report["scales"] = [measure_scale(n) for n in SCALES]
        save("scales")
    if args.scales_only:
        save("scales-only")
        return
    if only in (None, "h71"):
        t0 = time.perf_counter()
        h.check_h71()
        report["h71_warmup_seconds"] = time.perf_counter() - t0
        times = []
        for _ in range(args.samples):
            t0 = time.perf_counter()
            h.check_h71()
            times.append(time.perf_counter() - t0)
        report["h71_samples_seconds"] = times
        report["h71_median_seconds"] = statistics.median(times)
        report["h71_range_seconds"] = [min(times), max(times)]
        save("h71")
    if only in (None, "history"):
        suite_times = measure_suite("simulation/tests/run_history_tests.py", args.samples, warmup=False)
        report["history_suite_samples_seconds"] = suite_times
        report["history_suite_median_seconds"] = statistics.median(suite_times)
        save("history")
    if only in (None, "l2"):
        fast_samples = []
        fast_detail = []
        for _ in range(args.samples):
            t0 = time.perf_counter()
            per_script = {}
            for script in SIM_SCRIPTS:
                st = time.perf_counter()
                proc = subprocess.run([sys.executable, script], cwd=ROOT, env=clean_env(),
                                      capture_output=True, text=True)
                per_script[script] = round(time.perf_counter() - st, 4)
                if proc.returncode != 0:
                    raise RuntimeError(f"L2 基线失败 {script}: {proc.stdout[-2000:]}")
            fast_samples.append(time.perf_counter() - t0)
            fast_detail.append(per_script)
        report["l2_samples_seconds"] = fast_samples
        report["l2_median_seconds"] = statistics.median(fast_samples)
        report["l2_per_script_seconds"] = fast_detail
        save("l2")

    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({
        "label": args.label, "commit": report["commit"],
        "scales": [(s["n"], s["total_content_checks"], s["old_sibling_rechecks"], round(s["fork_seconds"], 4))
                   for s in report["scales"]],
        "h71_median": report.get("h71_median_seconds"),
        "history_median": report.get("history_suite_median_seconds"),
        "l2_median": report.get("l2_median_seconds"),
    }, ensure_ascii=False))


if __name__ == "__main__":
    main()
