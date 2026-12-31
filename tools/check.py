#!/usr/bin/env python3
"""CanonLint 分级测试调度入口（L0 定向 / L1 模块 / L2 快速 / L3 完整）。

只负责选择、环境隔离与结果核对；各原生测试脚本保持可独立直接运行。
"""
from __future__ import annotations

import argparse
import ast
from collections import Counter
from dataclasses import dataclass
import datetime as dt
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]

FAST_SCRIPTS = (
    "simulation/tests/run_tests.py",
    "simulation/tests/run_runtime_tests.py",
    "simulation/tests/run_execution_tests.py",
    "simulation/tests/run_cognition_tests.py",
    "simulation/tests/run_history_tests.py",
    "simulation/tests/run_dependency_tests.py",
    "simulation/tests/run_opportunity_tests.py",
    "simulation/tests/run_motivation_tests.py",
    "simulation/tests/run_planning_tests.py",
    "simulation/tests/run_scheduling_tests.py",
)

# L3 与 CI 完整 Python 脚本清单一致：canonlint job 全部脚本（按工作流顺序）+ classlint job 脚本。
FULL_SCRIPTS = (
    "tests/run_tests.py",
    "tests/test_schema.py",
    "tests/test_store.py",
    "tests/test_serve.py",
    "tests/test_docs.py",
    "tests/test_unified.py",
    "tests/test_write_parity.py",
    "tools/tests/run_check_tests.py",
    "simulation/tests/run_tests.py",
    "simulation/tests/run_runtime_tests.py",
    "simulation/tests/run_execution_tests.py",
    "simulation/tests/run_cognition_tests.py",
    "simulation/tests/run_history_tests.py",
    "simulation/tests/run_dependency_tests.py",
    "simulation/tests/run_opportunity_tests.py",
    "simulation/tests/run_motivation_tests.py",
    "simulation/tests/run_planning_tests.py",
    "simulation/tests/run_scheduling_tests.py",
    "spine/tests/run_tests.py",
    "classlint/tests/run_tests.py",
)

MODULE_PLANS = {
    "history": (
        "simulation/tests/run_history_tests.py",
        "simulation/tests/run_execution_tests.py",
        "simulation/tests/run_cognition_tests.py",
    ),
    "execution": (
        "simulation/tests/run_execution_tests.py",
        "simulation/tests/run_cognition_tests.py",
    ),
    "cognition": (
        "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_history_tests.py",
    ),
    "runtime": (
        "simulation/tests/run_runtime_tests.py",
        "simulation/tests/run_execution_tests.py",
        "simulation/tests/run_history_tests.py",
    ),
    "world": (
        "simulation/tests/run_tests.py",
        "simulation/tests/run_runtime_tests.py",
    ),
    "dependency": (
        "simulation/tests/run_dependency_tests.py",
        "simulation/tests/run_execution_tests.py",
    ),
    "opportunity": (
        "simulation/tests/run_opportunity_tests.py",
        "simulation/tests/run_dependency_tests.py",
        "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_execution_tests.py",
    ),
    "motivation": (
        "simulation/tests/run_motivation_tests.py",
        "simulation/tests/run_opportunity_tests.py",
        "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_history_tests.py",
    ),
    "scheduling": (
        "simulation/tests/run_scheduling_tests.py",
        "simulation/tests/run_planning_tests.py",
        "simulation/tests/run_motivation_tests.py",
        "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_execution_tests.py",
        "simulation/tests/run_history_tests.py",
    ),
    "planning": (
        "simulation/tests/run_planning_tests.py",
        "simulation/tests/run_motivation_tests.py",
        "simulation/tests/run_opportunity_tests.py",
        "simulation/tests/run_cognition_tests.py",
        "simulation/tests/run_execution_tests.py",
        "simulation/tests/run_history_tests.py",
    ),
}

CASE_SUITES = {
    "history": ("simulation/tests/run_history_tests.py", "HISTORY_CASE_ID"),
    "dependency": ("simulation/tests/run_dependency_tests.py", "DEPENDENCY_CASE_ID"),
    "opportunity": ("simulation/tests/run_opportunity_tests.py", "OPPORTUNITY_CASE_ID"),
    "motivation": ("simulation/tests/run_motivation_tests.py", "MOTIVATION_CASE_ID"),
    "planning": ("simulation/tests/run_planning_tests.py", "PLANNING_CASE_ID"),
    "scheduling": ("simulation/tests/run_scheduling_tests.py", "SCHEDULING_CASE_ID"),
}

HISTORY_SCRIPT = "simulation/tests/run_history_tests.py"

FILTER_ENV_KEYS = (
    "HISTORY_FILTER", "HISTORY_CASE_ID",
    "DEPENDENCY_FILTER", "DEPENDENCY_CASE_ID",
    "OPPORTUNITY_FILTER", "OPPORTUNITY_CASE_ID",
    "MOTIVATION_FILTER", "MOTIVATION_CASE_ID",
    "PLANNING_FILTER", "PLANNING_CASE_ID",
    "SCHEDULING_FILTER", "SCHEDULING_CASE_ID",
)
QUICK_OR_SKIP_ENV_KEYS = (
    "CANONLINT_ALLOW_SKIP", "H71_SMALL", "HISTORY_QUICK", "SKIP_H71",
)
STRIP_ENV_FOR_REGRESSION = FILTER_ENV_KEYS + QUICK_OR_SKIP_ENV_KEYS

PASS_LINE = re.compile(r"^PASS (.+)$")
FAIL_LINE = re.compile(r"^FAIL (.+)$")
SKIP_LINE = re.compile(r"^SKIP(?:PED)?(?:\s+(.*))?$")
SUMMARY_LINE = re.compile(r"^(\d+)\s*项检查\s*\|\s*(全部通过|(\d+)\s*项失败)\s*$", re.M)


class PlanError(ValueError):
    pass


@dataclass(frozen=True)
class CheckPlan:
    mode: str
    coverage: str
    scripts: tuple
    case_id: str | None = None
    case_env: str | None = None


def case_id_of(name: str) -> str:
    match = re.match(r"^([A-Z]+\d+|实验 [A-Z])(?:\s|$)", name)
    return match.group(1) if match else name


def match_exact_cases(names, case_id: str) -> list[str]:
    return [name for name in names if case_id_of(name) == case_id or name == case_id]


def build_plan(mode: str, suite: str | None = None, case_id: str | None = None) -> CheckPlan:
    if mode == "case":
        if suite not in CASE_SUITES:
            raise PlanError(f"字段 unknown_suite 未知 case 套件：{suite!r}（可选 {sorted(CASE_SUITES)}）")
        if not case_id or not isinstance(case_id, str) or not case_id.strip():
            raise PlanError("字段 missing_case_id case 模式必须提供非空完整用例编号")
        script, env_key = CASE_SUITES[suite]
        return CheckPlan(mode="case", coverage="single-case", scripts=(script,),
                         case_id=case_id, case_env=env_key)
    if mode == "module":
        if suite not in MODULE_PLANS:
            raise PlanError(f"字段 unknown_suite 未知 module 模块：{suite!r}（可选 {sorted(MODULE_PLANS)}）")
        return CheckPlan(mode="module", coverage="module-suites", scripts=MODULE_PLANS[suite])
    if mode == "fast":
        if suite is not None or case_id is not None:
            raise PlanError("字段 unsupported_option fast 模式不接受套件或编号参数")
        return CheckPlan(mode="fast", coverage="fast-sim-suites", scripts=FAST_SCRIPTS)
    if mode == "full":
        if suite is not None or case_id is not None:
            raise PlanError("字段 unsupported_option full 模式不接受套件或编号参数")
        return CheckPlan(mode="full", coverage="full-regression", scripts=FULL_SCRIPTS)
    raise PlanError(f"字段 unknown_mode 未知模式：{mode!r}")


def clean_child_env(mode: str, *, base_env=None, extra=None) -> dict:
    env = dict(os.environ if base_env is None else base_env)
    for key in STRIP_ENV_FOR_REGRESSION if mode in ("fast", "full", "module") else FILTER_ENV_KEYS:
        env.pop(key, None)
    env.pop("PYTHONOPTIMIZE", None)
    if mode == "case":
        # L0 case 是显式只跑一项的开发工具，不应继承 CI 完整回归标记触发原生的 CI 禁筛选守卫
        env.pop("GITHUB_ACTIONS", None)
    if extra:
        env.update(extra)
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def ci_scripts_by_job(workflow_text: str) -> dict:
    import yaml
    workflow = yaml.safe_load(workflow_text)
    result = {}
    for job, spec in workflow["jobs"].items():
        scripts = []
        for step in spec.get("steps", ()):
            run = step.get("run", "") or ""
            scripts.extend(re.findall(r"python3 ([A-Za-z0-9_/.\-]+\.py)", run))
        result[job] = scripts
    return result


def contributing_job_scripts(text: str) -> dict:
    rows = re.findall(r"^\| `(canonlint|classlint) \([\d.]+\)`[^|]*\|([^|]+)\|\s*$", text, re.M)
    out = {}
    for job, cell in rows:
        scripts = re.findall(r"`([A-Za-z0-9_/.\-]+\.py)`", cell)
        if job not in out:
            out[job] = scripts
    return out


def contributing_local_scripts(text: str) -> list:
    match = re.search(r"## 4\. 验证命令.*?```bash\n(.*?)```", text, re.S)
    if not match:
        return []
    return re.findall(r"python3 ([A-Za-z0-9_/.\-]+\.py)", match.group(1))


def disk_sim_suites(root: Path = ROOT) -> list:
    directory = root / "simulation/tests"
    return sorted(p.relative_to(root).as_posix()
                  for p in directory.glob("run*_tests.py")
                  if not p.name.startswith("bench_"))


def validate_manifest(root: Path | None = None, *, full_scripts=None, fast_scripts=None) -> list:
    root = Path(ROOT if root is None else root)
    full = list(FULL_SCRIPTS if full_scripts is None else full_scripts)
    fast = list(FAST_SCRIPTS if fast_scripts is None else fast_scripts)
    errors = []
    for label, items in (("full", full), ("fast", fast)):
        if len(items) != len(set(items)):
            errors.append(f"字段 manifest_duplicate {label} 清单含重复脚本")

    ci_by_job = ci_scripts_by_job((root / ".github/workflows/canonlint.yml").read_text(encoding="utf-8"))
    ci_canon = ci_by_job.get("canonlint", [])
    ci_class = ci_by_job.get("classlint", [])
    ci_all = ci_canon + ci_class
    contributing = (root / "CONTRIBUTING.md").read_text(encoding="utf-8")
    contrib_jobs = contributing_job_scripts(contributing)
    contrib_local = contributing_local_scripts(contributing)

    missing_full = [s for s in ci_all if s not in full]
    extra_full = [s for s in full if s not in ci_all]
    if full != ci_all:
        errors.append(f"字段 manifest_full_vs_ci L3 清单与 CI 脚本不一致；缺少 {missing_full}，多出 {extra_full}")
    for job, expected in (("canonlint", ci_canon), ("classlint", ci_class)):
        if contrib_jobs.get(job) != expected:
            errors.append(f"字段 manifest_contributing_vs_ci CONTRIBUTING {job} 表格脚本与 CI 不一致")
    if contrib_local != full:
        errors.append(
            f"字段 manifest_local_block_vs_full CONTRIBUTING §4 本地命令块与 L3 清单不一致；"
            f"块缺 {[s for s in full if s not in contrib_local]}，多出 {[s for s in contrib_local if s not in full]}")
    for script in ci_all:
        if not (root / script).is_file():
            errors.append(f"字段 manifest_missing_file CI/L3 脚本在磁盘不存在：{script}")

    sim_disk = disk_sim_suites(root)
    if sorted(fast) != sorted(sim_disk):
        errors.append(
            f"字段 manifest_fast_vs_disk_sim L2 与磁盘仿真入口（排除 bench_*）不一致；"
            f"漏 {sorted(set(sim_disk) - set(fast))}，多 {sorted(set(fast) - set(sim_disk))}")
    sim_missing_ci = [s for s in sim_disk if s not in ci_canon]
    if sim_missing_ci:
        errors.append(f"字段 manifest_sim_vs_ci 仿真入口未在 canonlint CI 中执行：{sim_missing_ci}")
    for script in full:
        if script not in contributing:
            errors.append(f"字段 manifest_contributing_missing CONTRIBUTING 未提及必需脚本：{script}")
    return errors


def expected_cases_for_script(script: str, root: Path | None = None) -> list | None:
    """仅对「CHECKS 为字面 (名称, 函数) 表且源码只有一处 print(f"PASS {name}")」的脚本给出精确预期用例表。

    其余脚本（如 test_store.py 在检查内部另有一行固定 PASS 输出、run_tests.py 等非 CHECKS 驱动脚本）
    返回 None，由调用方退回 rc、汇总与 FAIL/SKIP 行守卫——边界在文档中明确说明。
    """
    root = Path(ROOT if root is None else root)
    path = root / script
    if not path.is_file():
        return None
    source = path.read_text(encoding="utf-8")
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    names = None
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "CHECKS" for t in node.targets)
                and isinstance(node.value, (ast.List, ast.Tuple))):
            extracted = []
            for elt in node.value.elts:
                if (isinstance(elt, ast.Tuple) and elt.elts
                        and isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str)):
                    extracted.append(elt.elts[0].value)
                else:
                    return None
            names = extracted
            break
    if names is None or not names:
        return None
    pass_prints = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "print":
            seg = (ast.get_source_segment(source, node) or "").replace(" ", "")
            if "PASS" in seg and ("PASS{" in seg or '"PASS' in seg or "'PASS" in seg):
                pass_prints.append(seg)
    if len(pass_prints) != 1 or pass_prints[0] not in ('print(f"PASS{name}")', "print(f'PASS{name}')"):
        return None
    return names


def probe_python_interpreter(python_exe, *, timeout=20) -> dict | None:
    """用真实子进程探测测试解释器的版本、真实路径与 optimize 标志；失败返回 None。"""
    env = dict(os.environ)
    env.pop("PYTHONOPTIMIZE", None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    code = ("import sys, json; "
            "print(json.dumps({'version': sys.version.split()[0], "
            "'executable': sys.executable, 'optimize': sys.flags.optimize}))")
    try:
        proc = subprocess.run([str(python_exe), "-c", code], cwd=str(ROOT), env=env,
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    lines = [line for line in proc.stdout.splitlines() if line.strip()]
    if not lines:
        return None
    try:
        data = json.loads(lines[-1])
    except ValueError:
        return None
    if (not isinstance(data, dict) or not isinstance(data.get("version"), str)
            or not isinstance(data.get("executable"), str)
            or isinstance(data.get("optimize"), bool) or not isinstance(data.get("optimize"), int)):
        return None
    return data


def parse_case_lines(stdout: str):
    pass_names, fail_names = [], []
    for line in stdout.splitlines():
        m_pass = PASS_LINE.match(line)
        if m_pass:
            pass_names.append(m_pass.group(1).strip())
            continue
        m_fail = FAIL_LINE.match(line)
        if m_fail:
            fail_names.append(m_fail.group(1).split(": ", 1)[0].strip())
    return pass_names, fail_names


def evaluate_suite_result(script: str, *, rc: int, stdout: str, stderr: str, seconds: float,
                          mode: str, case_id: str | None = None) -> dict:
    pass_names, fail_names = parse_case_lines(stdout)
    skip_names = []
    for line in stdout.splitlines():
        m_skip = SKIP_LINE.match(line)
        if m_skip:
            skip_names.append((m_skip.group(1) or "").strip())
    summary_lines = SUMMARY_LINE.findall(stdout)
    if summary_lines:
        last_summary = summary_lines[-1]
        summary_total = int(last_summary[0])
        summary_failed = 0 if last_summary[1] == "全部通过" else int(last_summary[2])
        has_all_pass_summary = (last_summary[1] == "全部通过")
    else:
        summary_total = None
        summary_failed = None
        has_all_pass_summary = any(re.search(r"全部通过\s*$", line) for line in stdout.splitlines()[-5:])
    executed = pass_names + fail_names
    problems = []

    def problem(field, message):
        problems.append({"field": field, "message": message})

    h71_passed = (script == HISTORY_SCRIPT
                  and any(case_id_of(n) == "H71" for n in pass_names)
                  and not any(case_id_of(n) == "H71" for n in fail_names))
    expected_names = expected_cases_for_script(script) if mode != "case" else None
    missing_case_ids = []
    expected_matched = None

    if mode == "case":
        expected_matched = None
        if not executed:
            problem("case_zero_match", f"定向 {case_id} 未命中任何用例")
        elif len(executed) != 1:
            problem("case_scope_leak", f"定向 {case_id} 实际执行了 {len(executed)} 项用例：{executed}")
        elif not match_exact_cases(executed, case_id):
            problem("case_id_mismatch", f"期望编号 {case_id}，实际执行 {executed[0]!r}")
        if skip_names:
            problem("case_skipped", f"定向 {case_id} 出现 SKIP 输出：{skip_names}")
        if rc != 0 or fail_names:
            problem("subprocess_failed", f"子进程退出码 {rc}，失败行 {fail_names[:3]}")
    else:
        if rc != 0:
            problem("subprocess_failed", f"子进程 {script} 退出码 {rc}")
        elif not has_all_pass_summary:
            problem("subprocess_summary", f"{script} 退出码 0 但输出缺少「全部通过」汇总")
        if not stdout.strip():
            problem("subprocess_empty", f"{script} 子进程无任何标准输出")
        if (expected_names is not None and not pass_names) or summary_total == 0:
            problem("suite_zero_pass", f"{script} 零项通过（PASS 行 {len(pass_names)}，汇总项数 {summary_total}）")
        if fail_names and (has_all_pass_summary or rc == 0):
            problem("suite_summary_contradiction",
                    f"{script} 存在失败行却同时出现成功汇总或 rc=0：失败 {fail_names[:5]}")
        elif fail_names:
            problem("suite_fail_lines", f"{script} 输出包含 {len(fail_names)} 行 FAIL")
        if summary_failed:
            if has_all_pass_summary or rc == 0:
                problem("suite_summary_contradiction", f"{script} 汇总失败数 {summary_failed} 却与成功/退出 0 并存")
            else:
                problem("suite_fail_lines", f"{script} 汇总声明失败数 {summary_failed}")
        if skip_names:
            problem("suite_skipped", f"{script} 回归运行出现 {len(skip_names)} 个跳过项：{skip_names[:5]}")

        if expected_names is not None:
            exp_counter = Counter(expected_names)
            got_counter = Counter(executed)
            expected_matched = (exp_counter == got_counter)
            if not expected_matched:
                missing_names = sorted((exp_counter - got_counter).elements())
                unexpected_names = sorted((got_counter - exp_counter).elements())
                missing_case_ids = sorted({case_id_of(n) for n in missing_names})
                problem("suite_partial_cases",
                        f"{script} 实际执行与预期用例表不符：missing_ids={missing_case_ids} "
                        f"missing_count={len(missing_names)} unexpected_count={len(unexpected_names)} "
                        f"missing_sample={missing_names[:12]}")
            if summary_total is not None and summary_total != len(executed):
                problem("suite_summary_count_mismatch",
                        f"{script} 汇总声明 {summary_total} 项，但实际 PASS+FAIL 行数为 {len(executed)}")

    return {
        "script": script, "rc": rc, "seconds": round(seconds, 4),
        "pass_lines": len(pass_names), "fail_lines": len(fail_names),
        "passed_case_names": pass_names, "failed_case_names": fail_names, "executed_case_names": executed,
        "skipped_cases": skip_names,
        "case_names": executed if mode == "case" else [],
        "expected_cases_matched": expected_matched, "missing_case_ids": missing_case_ids,
        "h71_passed": h71_passed,
        "summary_total": summary_total, "summary_failed": summary_failed,
        "stdout_tail": stdout[-2000:], "stderr_tail": stderr[-1000:],
        "problems": problems,
    }


def run_suite_process(script: str, *, env, cwd=ROOT, python=None, timeout=600, runner=None,
                      mode="suite", case_id=None, log_path: Path | None = None) -> dict:
    runner = subprocess.run if runner is None else runner
    python = sys.executable if python is None else python
    t0 = time.perf_counter()
    stdout, stderr, rc, extra_problems = "", "", -1, []
    try:
        proc = runner([python, script], cwd=str(cwd), env=env, capture_output=True, text=True, timeout=timeout)
        stdout = proc.stdout or ""
        stderr = proc.stderr or ""
        rc = proc.returncode
    except subprocess.TimeoutExpired as e:
        raw_out, raw_err = e.stdout or "", e.stderr or ""
        stdout = raw_out.decode("utf-8", errors="replace") if isinstance(raw_out, bytes) else raw_out
        stderr = raw_err.decode("utf-8", errors="replace") if isinstance(raw_err, bytes) else raw_err
        extra_problems.append({"field": "subprocess_timeout", "message": f"超过 {timeout}s 未结束"})
    except OSError as e:
        extra_problems.append({"field": "subprocess_launch_error", "message": str(e)})
    seconds = time.perf_counter() - t0
    record = evaluate_suite_result(script, rc=rc, stdout=stdout, stderr=stderr, seconds=seconds,
                                   mode=mode, case_id=case_id)
    record["problems"].extend(extra_problems)
    if log_path is not None:
        Path(log_path).parent.mkdir(parents=True, exist_ok=True)
        Path(log_path).write_text(
            f"$ {python} {script}\n[exit_code={rc} elapsed={seconds:.4f}s]\n"
            f"--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}\n", encoding="utf-8")
    record["log_path"] = None if log_path is None else str(log_path)
    return record


def full_report_errors(report: dict, *, expected_scripts=None) -> list:
    expected = list(FULL_SCRIPTS if expected_scripts is None else expected_scripts)
    errors = []
    if report.get("mode") != "full" or report.get("coverage") != "full-regression":
        errors.append(f"字段 report_mode_not_full 报告模式 {report.get('mode')!r}/{report.get('coverage')!r} 不是完整回归")
    executed = list(report.get("executed_scripts", ()))
    if len(executed) != len(set(executed)) or sorted(executed) != sorted(expected):
        missing = sorted(set(expected) - set(executed))
        extra = sorted(set(executed) - set(expected))
        errors.append(f"字段 report_missing_suites 完整报告执行清单不符；缺 {missing}，多 {extra}")
    if report.get("replaced") or report.get("skipped"):
        errors.append(f"字段 report_substitution_or_skip 完整报告含替代项 {report.get('replaced')} 或跳过项 {report.get('skipped')}")
    record_skips = [f"{entry.get('script')}:{item}" for entry in report.get("scripts", ())
                    for item in entry.get("skipped_cases", ())]
    top_skips = set(report.get("skipped", ()))
    unregistered = [item for item in record_skips if item not in top_skips]
    if unregistered:
        errors.append(f"字段 report_unregistered_skip 脚本记录含未登记到报告顶层的跳过项：{unregistered}")
    if report.get("scheduler_optimize") not in (0, None) or report.get("test_python_optimize") not in (0, None):
        errors.append("字段 report_assertions_disabled 报告包含 optimize 非零的解释器标记")
    if HISTORY_SCRIPT in expected:
        hist_entry = next((entry for entry in report.get("scripts", ()) if entry.get("script") == HISTORY_SCRIPT), None)
        h71_in_pass = bool(hist_entry) and any(
            case_id_of(n) == "H71" for n in hist_entry.get("passed_case_names", ()))
        h71_not_fail = bool(hist_entry) and not any(
            case_id_of(n) == "H71" for n in hist_entry.get("failed_case_names", ()))
        if not (report.get("h71_covered") is True and report.get("h71_scale") == "full-100x100"
                and hist_entry and h71_in_pass and h71_not_fail
                and hist_entry.get("expected_cases_matched") is True and hist_entry.get("rc") == 0):
            errors.append("字段 report_h71_missing 报告缺少 H71 在原规模完整用例中的真实 PASS 执行证据")
    script_entries = {entry.get("script"): entry for entry in report.get("scripts", ())}
    bad_scripts = [s for s in expected
                   if s not in script_entries or script_entries[s].get("rc") != 0
                   or script_entries[s].get("problems")]
    if bad_scripts:
        errors.append(f"字段 report_failed_script 以下脚本未干净通过：{bad_scripts}")
    if report.get("exit_code") not in (0, None):
        errors.append(f"字段 report_exit_code 完整报告标记了非零退出码 {report.get('exit_code')}")
    return errors


def required_dependencies_missing(mode: str, *, root: Path = ROOT) -> list:
    missing = []
    if importlib.util.find_spec("yaml") is None:
        missing.append("pyyaml（python3 -m pip install pyyaml）")
    if mode == "full" and shutil.which("node") is None:
        missing.append("node（tests/test_serve.py 的 JS 检查需要，完整回归不允许跳过）")
    for script in FULL_SCRIPTS if mode == "full" else ():
        if not (Path(root) / script).is_file():
            missing.append(f"必需测试脚本文件 {script}")
    return missing


def git_commit(root: Path = ROOT) -> str:
    try:
        proc = subprocess.run(["git", "rev-parse", "HEAD"], cwd=str(root),
                              capture_output=True, text=True, timeout=10)
        return proc.stdout.strip() if proc.returncode == 0 else "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


def _unique_run_dir(out_dir=None) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    base = Path(tempfile.mkdtemp(prefix=f"check-{stamp}-{os.getpid()}-"))
    if out_dir is not None:
        root = Path(out_dir)
        root.mkdir(parents=True, exist_ok=True)
        candidate = root / f"run-{stamp}-{os.getpid()}"
        suffix = 0
        while candidate.exists():
            suffix += 1
            candidate = root / f"run-{stamp}-{os.getpid()}-{suffix}"
        candidate.mkdir(parents=True)
        base = candidate
    return base


def execute_plan(plan: CheckPlan, *, out_dir=None, python=None, runner=None,
                 manifest_errors=None, base_env=None) -> dict:
    if manifest_errors is None and plan.mode in ("fast", "full", "module"):
        manifest_errors = validate_manifest(ROOT)
    problems = list(manifest_errors or [])

    scheduler_optimize = sys.flags.optimize
    if scheduler_optimize != 0:
        problems.append(f"字段 assertions_disabled_plan 调度器自身运行在断言关闭模式（sys.flags.optimize={scheduler_optimize}）")

    test_python_req = str(python) if python is not None else sys.executable
    probe = probe_python_interpreter(test_python_req)
    test_py_version = test_py_exec = None
    test_py_opt = None
    if probe is None:
        problems.append(f"字段 python_probe_failed 无法探测测试解释器：{test_python_req}")
    else:
        test_py_version = probe["version"]
        test_py_exec = probe["executable"]
        test_py_opt = probe["optimize"]
        if test_py_opt != 0:
            problems.append(f"字段 assertions_disabled 测试解释器处于 optimize={test_py_opt} 模式：{test_py_exec}")

    missing_deps = required_dependencies_missing(plan.mode, root=ROOT) if plan.mode in ("fast", "full") else []
    for item in missing_deps:
        problems.append(f"字段 missing_dependency 缺少必需依赖：{item}")

    run_dir = _unique_run_dir(out_dir)
    script_records = []
    executed_scripts = []
    if not problems:
        for index, script in enumerate(plan.scripts):
            if plan.mode == "case":
                env = clean_child_env("case", base_env=base_env,
                                      extra={plan.case_env: plan.case_id})
            else:
                env = clean_child_env(plan.mode, base_env=base_env)
            log_path = run_dir / f"{index:02d}-{Path(script).name}.log"
            record = run_suite_process(script, env=env, cwd=ROOT, python=test_python_req, runner=runner,
                                       mode=plan.mode, case_id=plan.case_id, log_path=log_path)
            script_records.append(record)
            executed_scripts.append(script)

    for record in script_records:
        for item in record["problems"]:
            problems.append(f"字段 {item['field']} {record['script']}: {item['message']}")

    aggregated_skips = [f"{r['script']}:{item}" for r in script_records for item in r.get("skipped_cases", ())]
    h71_rec = next((r for r in script_records if r["script"] == HISTORY_SCRIPT), None)
    h71_covered = bool(h71_rec and h71_rec["rc"] == 0 and h71_rec.get("h71_passed") is True
                       and h71_rec.get("expected_cases_matched") is True and not h71_rec.get("skipped_cases"))
    h71_scale = ("full-100x100" if h71_covered
                 else ("not-verified" if plan.mode in ("fast", "full") else None))
    if plan.mode in ("fast", "full") and not h71_covered:
        problems.append("字段 h71_coverage_unverified 未获得 H71 在完整预期用例集合中的真实 PASS 依据，拒绝声明原规模 H71 覆盖")

    report = {
        "mode": plan.mode, "coverage": plan.coverage, "commit": git_commit(),
        "python": test_py_version,
        "test_python": test_py_version, "test_python_executable": test_py_exec,
        "python_executable": test_py_exec or test_python_req,
        "scheduler_python": sys.version.split()[0], "scheduler_python_executable": sys.executable,
        "scheduler_optimize": scheduler_optimize, "test_python_optimize": test_py_opt,
        "run_dir": str(run_dir), "executed_scripts": executed_scripts,
        "planned_scripts": list(plan.scripts), "scripts": script_records,
        "case_names": [name for r in script_records for name in r["case_names"]],
        "replaced": [], "skipped": aggregated_skips, "h71_covered": h71_covered, "h71_scale": h71_scale,
        "problems": problems, "exit_code": 0,
    }
    full_guard = full_report_errors(report) if plan.mode == "full" else []
    if full_guard:
        problems.extend(full_guard)
    failed = bool(problems) or any(record["rc"] != 0 or record["problems"] for record in script_records)
    report["exit_code"] = 1 if failed else 0
    (run_dir / "report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    return report


def _print_summary(report: dict) -> None:
    total_seconds = sum(r["seconds"] for r in report["scripts"])
    pass_lines = sum(r["pass_lines"] for r in report["scripts"])
    fail_lines = sum(r["fail_lines"] for r in report["scripts"])
    print(f"模式: {report['mode']} | 覆盖: {report['coverage']} | H71 规模: {report.get('h71_scale') or '-'}")
    print(f"提交: {report['commit']} | 调度器 Python: {report.get('scheduler_python')}"
          f" ({report.get('scheduler_python_executable')}) | 测试解释器 Python: {report.get('test_python')}"
          f" ({report.get('test_python_executable')})")
    print(f"计划脚本: {list(report['planned_scripts'])}")
    print(f"实际执行脚本 ({len(report['executed_scripts'])}): {report['executed_scripts']}")
    for record in report["scripts"]:
        print(f"  - {record['script']}: rc={record['rc']} 耗时={record['seconds']:.3f}s "
              f"PASS行={record['pass_lines']} FAIL行={record['fail_lines']} 日志={record['log_path']}")
    print(f"合计墙钟脚本耗时: {total_seconds:.3f}s | PASS 行 {pass_lines} / FAIL 行 {fail_lines} | "
          f"替代项: {report['replaced'] or '无'} | 跳过项: {report['skipped'] or '无'}")
    print(f"报告: {Path(report['run_dir']) / 'report.json'} | 退出码: {report['exit_code']}")
    if report["mode"] == "case":
        names = report["case_names"]
        print(f"实际命中用例: {names if names else '无'}")
    if report["problems"]:
        print("失败原因字段:")
        for item in report["problems"]:
            print(f"  {item}")


def main(argv=None) -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled_main tools/check.py 运行于断言关闭模式（sys.flags.optimize={sys.flags.optimize}），拒绝调度")
        return 1
    parser = argparse.ArgumentParser(description="CanonLint 分级测试入口")
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("case", "module", "fast", "full"):
        p = sub.add_parser(name)
        if name in ("case", "module"):
            p.add_argument("suite")
        if name == "case":
            p.add_argument("case_id")
        p.add_argument("--out-dir", default=None)
        p.add_argument("--python", default=None)
    args = parser.parse_args(argv)
    try:
        plan = build_plan(args.command, suite=getattr(args, "suite", None),
                          case_id=getattr(args, "case_id", None))
    except PlanError as e:
        print(f"参数错误: {e}", file=sys.stderr)
        return 2

    report = execute_plan(plan, out_dir=args.out_dir, python=args.python)
    _print_summary(report)
    return report["exit_code"]


if __name__ == "__main__":
    sys.exit(main())
