#!/usr/bin/env python3
"""tools/check.py 分级测试入口与原生筛选守卫测试（不引 pytest）。"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import yaml  # noqa: E402

spec = importlib.util.spec_from_file_location("check_tiers", ROOT / "tools" / "check.py")
tc = importlib.util.module_from_spec(spec)
sys.modules["check_tiers"] = tc
spec.loader.exec_module(tc)


def _base_child_env(**overrides):
    env = dict(os.environ)
    for key in tc.STRIP_ENV_FOR_REGRESSION + ("GITHUB_ACTIONS",):
        env.pop(key, None)
    env.update(overrides)
    return env


def _run_native(script, extra_env):
    env = _base_child_env(**extra_env)
    proc = subprocess.run([sys.executable, script], cwd=str(ROOT), env=env,
                          capture_output=True, text=True, timeout=60)
    return proc.returncode, proc.stdout, proc.stderr



def _expected_names_local(script):
    import ast
    tree = ast.parse((ROOT / script).read_text(encoding="utf-8"))
    for node in tree.body:
        if (isinstance(node, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == "CHECKS" for t in node.targets)
                and isinstance(node.value, (ast.List, ast.Tuple))):
            return [elt.elts[0].value for elt in node.value.elts
                    if isinstance(elt, ast.Tuple) and elt.elts
                    and isinstance(elt.elts[0], ast.Constant) and isinstance(elt.elts[0].value, str)]
    return None


def _full_pass_stdout(script):
    names = _expected_names_local(script)
    if names:
        return "\n".join(f"PASS {n}" for n in names) + f"\n\n{len(names)} 项检查 | 全部通过\n"
    return "1 项检查 | 全部通过\n"


def _fake_interpreter_runner(cmd, **kwargs):
    return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")


def _make_fake_repo(tmp: Path) -> Path:
    root = tmp / "repo"
    for script in tc.FULL_SCRIPTS:
        path = root / script
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("# stub\n", encoding="utf-8")
    canon_scripts = [s for s in tc.FULL_SCRIPTS if s != "classlint/tests/run_tests.py"]
    class_scripts = ["classlint/tests/run_tests.py"]
    (root / ".github/workflows").mkdir(parents=True, exist_ok=True)
    workflow = {"jobs": {
        "canonlint": {"steps": [{"run": f"python3 {s}"} for s in canon_scripts]},
        "classlint": {"steps": [{"run": f"python3 {s}"} for s in class_scripts]},
    }}
    (root / ".github/workflows/canonlint.yml").write_text(yaml.safe_dump(workflow), encoding="utf-8")
    lines = [
        "# Contributing stub", "",
        "| `canonlint (3.12)` / `canonlint (3.14)` | " + " → ".join(f"`{s}`" for s in canon_scripts) + " |",
        "| `classlint (3.12)` / `classlint (3.14)` | " + " → ".join(f"`{s}`" for s in class_scripts) + " |",
        "", "## 4. 验证命令", "", "```bash",
        *[f"python3 {s}" for s in tc.FULL_SCRIPTS],
        "```", "",
    ]
    (root / "CONTRIBUTING.md").write_text("\n".join(lines), encoding="utf-8")
    return root


def check_t09_exact_case_unit():
    names = ["H7 alpha", "H70 beta", "H71 gamma", "H07 zero", "实验 A 示例"]
    assert tc.match_exact_cases(names, "H7") == ["H7 alpha"], "字段 t09_exact_h7 H7 误命中 H70"
    assert tc.match_exact_cases(names, "H70") == ["H70 beta"]
    assert tc.match_exact_cases(names, "H71") == ["H71 gamma"]
    assert tc.match_exact_cases(names, "H9") == [], "字段 t09_exact_zero 不存在编号未返回空集"
    assert tc.case_id_of("实验 A 示例") == "实验 A"

    for bad_call in (
            lambda: tc.build_plan("case", suite="unknown", case_id="H71"),
            lambda: tc.build_plan("module", suite="unknown"),
            lambda: tc.build_plan("case", suite="history", case_id=""),
            lambda: tc.build_plan("fast", suite="history")):
        try:
            bad_call()
        except tc.PlanError:
            pass
        else:
            raise AssertionError("字段 t09_bad_plan 未知套件或不支持参数未抛 PlanError")
    with contextlib.redirect_stderr(io.StringIO()):
        unknown_rc = tc.main(["case", "unknown", "H71"])
        try:
            tc.main(["fast", "--unsupported-option"])
        except SystemExit as e:
            option_code = e.code
        else:
            option_code = 0
    assert unknown_rc != 0, "字段 t09_cli_unknown_suite 未知套件退出码非零失败"
    assert option_code != 0, "字段 t09_cli_bad_option 不支持选项未非零退出"


def check_t09_case_guards_fake_runner():
    for label, stdout, rc, expected_field in (
            ("zero", "0 项检查 | 全部通过\n", 0, "case_zero_match"),
            ("wrong-id", "PASS H70 十项\n\n1 项检查 | 全部通过\n", 0, "case_id_mismatch"),
            ("extra-case", "PASS H71 目标\nPASS H70 邻近\n2 项检查 | 全部通过\n", 0, "case_scope_leak"),
            ("subprocess-fail", "FAIL H71 目标: boom\n\n1 项检查 | 1 项失败\n", 1, "subprocess_failed")):
        rec = tc.evaluate_suite_result("simulation/tests/run_history_tests.py", rc=rc,
                                       stdout=stdout, stderr="", seconds=0.01,
                                       mode="case", case_id="H71")
        fields = {p["field"] for p in rec["problems"]}
        assert expected_field in fields, f"字段 t09_fake_case_{label} 未命中 {expected_field}：{rec['problems']}"

    def fake_runner_ok(cmd, **kwargs):
        script = cmd[1]
        return SimpleNamespace(returncode=0, stderr="",
                               stdout="PASS H71 百事件百分支结构共享不变量\n\n1 项检查 | 全部通过\n")
    with tempfile.TemporaryDirectory() as tmp:
        # 残留 HISTORY_FILTER=H70 与 HISTORY_CASE_ID 环境不得影响定向 H71
        report = tc.execute_plan(tc.build_plan("case", "history", "H71"), out_dir=tmp,
                                 runner=fake_runner_ok,
                                 base_env={"HISTORY_FILTER": "H70", "HISTORY_CASE_ID": "H70"})
        assert report["exit_code"] == 0 and report["case_names"] == ["H71 百事件百分支结构共享不变量"], \
            f"字段 t09_case_env_clean 定向环境残留未被清除：{report}"


def check_t09_native_filter_guards():
    rc, out, _ = _run_native("simulation/tests/run_history_tests.py", {"HISTORY_FILTER": "NO-SUCH-XYZ"})
    assert rc != 0 and "零匹配" in out and "全部通过" not in out, \
        f"字段 t09_native_zero_filter 原生子串零匹配仍报全绿：rc={rc} out={out}"

    rc, out, _ = _run_native("simulation/tests/run_history_tests.py", {"HISTORY_CASE_ID": "H7"})
    assert rc != 0 and "零匹配" in out, "字段 t09_native_exact_h7 原生精确 H7 未零匹配失败"

    rc, out, _ = _run_native("simulation/tests/run_history_tests.py",
                             {"HISTORY_FILTER": "H71", "HISTORY_CASE_ID": "H71"})
    assert rc != 0 and "不能同时设置" in out, "字段 t09_native_ambiguous_env 两个筛选变量同时设置未拒绝"

    dup_code = (
        "import os, sys\n"
        "sys.path.insert(0, 'simulation/tests')\n"
        "import run_history_tests as h\n"
        "h.CHECKS.append(('H71 重复编号测试副本', h.check_h108))\n"
        "os.environ['HISTORY_CASE_ID'] = 'H71'\n"
        "sys.exit(h.main())\n"
    )
    proc = subprocess.run([sys.executable, "-c", dup_code], cwd=str(ROOT), env=_base_child_env(),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode != 0 and "命中多项" in proc.stdout, \
        f"字段 t09_native_duplicate_id 重复编号未判歧义失败：rc={proc.returncode} out={proc.stdout}"

    rc, out, _ = _run_native("simulation/tests/run_history_tests.py",
                             {"GITHUB_ACTIONS": "true", "HISTORY_FILTER": "H71"})
    assert rc != 0 and "CI" in out and "筛选" in out and "PASS H71" not in out, \
        f"字段 t09_ci_filter_forbidden CI 环境 HISTORY_FILTER 未拒绝：rc={rc} out={out}"

    rc, out, _ = _run_native("simulation/tests/run_dependency_tests.py",
                             {"GITHUB_ACTIONS": "true", "DEPENDENCY_CASE_ID": "D26"})
    assert rc != 0 and "ci_filter_forbidden" in out and "PASS D26" not in out, \
        "字段 t09_ci_dependency_filter CI 环境 DEPENDENCY_CASE_ID 未拒绝"

    rc, out, _ = _run_native("simulation/tests/run_dependency_tests.py", {"DEPENDENCY_FILTER": "NO-SUCH-XYZ"})
    assert rc != 0 and "零匹配" in out, "字段 t09_dep_zero_filter 依赖套件原生零匹配未失败"


def check_t09_real_case_subprocess():
    with tempfile.TemporaryDirectory() as tmp:
        # 模拟在 GITHUB_ACTIONS=true 的父环境下显式调用 L0 case：应运行目标单项而非被禁筛选误拦
        report = tc.execute_plan(tc.build_plan("case", "history", "H70"), out_dir=tmp,
                                 base_env=dict(os.environ, GITHUB_ACTIONS="true", HISTORY_FILTER="H71"))
        assert report["exit_code"] == 0, f"字段 t09_real_h70 case H70 应成功退出：{report['problems']}"
        assert report["executed_scripts"] == ["simulation/tests/run_history_tests.py"] and \
            len(report["case_names"]) == 1 and report["case_names"][0].startswith("H70 "), \
            f"字段 t09_real_h70_scope H70 实际执行范围错误：{report['case_names']}"

        rc_bad = tc.main(["case", "history", "H7", "--out-dir", tmp])
        assert rc_bad != 0, "字段 t09_real_h7_zero case H7 应非零退出（不能跑 H70–H79）"
        reports = sorted(Path(tmp).glob("run-*/report.json"))
        bad_report = json.loads(reports[-1].read_text(encoding="utf-8"))
        assert bad_report["case_names"] == [] and bad_report["exit_code"] != 0 and \
            "case_zero_match" in json.dumps(bad_report["problems"], ensure_ascii=False), \
            f"字段 t09_real_h7_no_h70 H7 不得命中 H70：{bad_report}"


def check_t10_manifest_synthetic_repo():
    with tempfile.TemporaryDirectory() as tmp:
        root = _make_fake_repo(Path(tmp))
        ok_errors = tc.validate_manifest(root)
        assert ok_errors == [], f"字段 fixture 合成清单本应收尾一致：{ok_errors}"

        omitted_full = [s for s in tc.FULL_SCRIPTS if s != "tests/test_store.py"]
        errs = tc.validate_manifest(root, full_scripts=omitted_full)
        assert any("manifest_full_vs_ci" in e and "tests/test_store.py" in e for e in errs), \
            f"字段 t10_missing_suite L3 故意漏一套未被清单守卫指出：{errs}"

        omitted_fast = [s for s in tc.FAST_SCRIPTS if s != "simulation/tests/run_history_tests.py"]
        errs = tc.validate_manifest(root, fast_scripts=omitted_fast)
        assert any("manifest_fast_vs_disk_sim" in e and "run_history_tests.py" in e for e in errs), \
            f"字段 t10_missing_sim_fast L2 故意漏仿真套件未指出：{errs}"

        # 从 CI 工作流里删掉一条仿真脚本：磁盘入口仍在，三方核对必须报错
        wf_path = root / ".github/workflows/canonlint.yml"
        wf = yaml.safe_load(wf_path.read_text(encoding="utf-8"))
        wf["jobs"]["canonlint"]["steps"] = [
            step for step in wf["jobs"]["canonlint"]["steps"]
            if "simulation/tests/run_cognition_tests.py" not in step["run"]]
        wf_path.write_text(yaml.safe_dump(wf), encoding="utf-8")
        errs = tc.validate_manifest(root)
        assert errs and any("simulation/tests/run_cognition_tests.py" in e for e in errs), \
            f"字段 t10_disk_ci_crosscheck CI 漏跑仿真入口未报具体脚本：{errs}"

        # CONTRIBUTING 本地命令块漏一条脚本
        root2 = _make_fake_repo(Path(tmp) / "second")
        text = (root2 / "CONTRIBUTING.md").read_text(encoding="utf-8").replace(
            "python3 tests/test_schema.py\n", "")
        (root2 / "CONTRIBUTING.md").write_text(text, encoding="utf-8")
        errs = tc.validate_manifest(root2)
        assert any("manifest_local_block_vs_full" in e and "tests/test_schema.py" in e for e in errs), \
            f"字段 t10_local_block_guard 本地命令块漏脚本未报错：{errs}"


def _synthetic_full_report():
    with tempfile.TemporaryDirectory() as tmp:
        return tc.execute_plan(tc.build_plan("full"), out_dir=tmp, runner=_fake_interpreter_runner,
                               manifest_errors=[])


def check_t10_report_and_subprocess_guards():
    assert tc.full_report_errors(_synthetic_full_report()) == []

    fast_like = _synthetic_full_report()
    fast_like["mode"] = "fast"
    fast_like["coverage"] = "fast-sim-suites"
    errs = tc.full_report_errors(fast_like)
    assert any("report_mode_not_full" in e for e in errs), f"字段 t10_fast_in_full 快速报告混入完整模式未抓住：{errs}"

    missing_one = _synthetic_full_report()
    missing_one["executed_scripts"].remove("tests/test_serve.py")
    errs = tc.full_report_errors(missing_one)
    assert any("report_missing_suites" in e and "tests/test_serve.py" in e for e in errs), \
        f"字段 t10_report_missing 漏一套未报具体脚本：{errs}"

    replaced = _synthetic_full_report()
    replaced["replaced"] = ["H71-small"]
    errs = tc.full_report_errors(replaced)
    assert any("report_substitution_or_skip" in e for e in errs), "字段 t10_report_replaced 替代项混入完整报告未抓住"

    # 子进程失败通过真实调度路径传播为非零退出，首轮原始输出保留且不被后续运行覆盖
    calls = []
    seen_envs = []
    fail_first = {"flag": True}

    def fake_runner(cmd, **kwargs):
        calls.append(cmd[1])
        seen_envs.append(dict(kwargs["env"]))
        if fail_first["flag"] and cmd[1] == "simulation/tests/run_cognition_tests.py":
            fail_first["flag"] = False
            return SimpleNamespace(returncode=1, stdout="FAIL X: original-failure-marker\n", stderr="trace")
        return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")

    with tempfile.TemporaryDirectory() as tmp:
        r1 = tc.execute_plan(tc.build_plan("full"), out_dir=tmp, runner=fake_runner, manifest_errors=[],
                             base_env={"HISTORY_FILTER": "H71", "CANONLINT_ALLOW_SKIP": "1"})
        assert r1["exit_code"] == 1 and full_failed_by_field(r1, "subprocess_failed"), \
            f"字段 t10_subprocess_rc 子进程失败未传至总退出码：{r1['problems']}"
        assert any("report_failed_script" in e for e in tc.full_report_errors(r1)), \
            "字段 t10_subprocess_report_guard full_report_errors 未指出失败脚本"
        assert all("HISTORY_FILTER" not in env and "CANONLINT_ALLOW_SKIP" not in env for env in seen_envs), \
            "字段 t10_full_env_clean 完整回归子进程继承了外部筛选或跳过环境"
        first_fail_log = next(Path(r1["run_dir"]).glob("*run_cognition_tests.py.log")).read_text(encoding="utf-8")
        assert "original-failure-marker" in first_fail_log

        r2 = tc.execute_plan(tc.build_plan("full"), out_dir=tmp, runner=fake_runner, manifest_errors=[])
        assert r2["exit_code"] == 0 and tc.full_report_errors(r2) == [], \
            f"字段 fixture 第二次干净运行应全绿：{r2['problems']}"
        assert Path(r1["run_dir"]) != Path(r2["run_dir"])
        still = next(Path(r1["run_dir"]).glob("*run_cognition_tests.py.log")).read_text(encoding="utf-8")
        assert still == first_fail_log, "字段 t10_first_output_preserved 第二次运行覆盖了首轮失败原始日志"


def full_failed_by_field(report, field):
    return any(field in item for item in report["problems"])


def check_t10_l3_l2_env_and_script_lists():
    seen_envs = []

    def fake_runner(cmd, **kwargs):
        seen_envs.append(dict(kwargs["env"]))
        return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")

    dirty_env = {"HISTORY_FILTER": "H71", "DEPENDENCY_FILTER": "D26", "HISTORY_CASE_ID": "H70",
                 "DEPENDENCY_CASE_ID": "D20", "CANONLINT_ALLOW_SKIP": "1", "H71_SMALL": "1",
                 "HISTORY_QUICK": "1"}
    with tempfile.TemporaryDirectory() as tmp:
        seen_envs.clear()
        full_rep = tc.execute_plan(tc.build_plan("full"), out_dir=tmp, runner=fake_runner,
                                   manifest_errors=[], base_env=dirty_env)
        assert full_rep["exit_code"] == 0 and full_rep["executed_scripts"] == list(tc.FULL_SCRIPTS), \
            f"字段 t10_l3_script_list L3 脚本清单不符：{full_rep}"
        for env in seen_envs:
            assert not any(k in env for k in tc.STRIP_ENV_FOR_REGRESSION), \
                f"字段 t10_l3_env_clean L3 子进程继承了筛选或跳过变量：{env.keys()}"

        seen_envs.clear()
        fast_rep = tc.execute_plan(tc.build_plan("fast"), out_dir=tmp, runner=fake_runner,
                                   manifest_errors=[], base_env=dirty_env)
        assert fast_rep["exit_code"] == 0 and fast_rep["executed_scripts"] == list(tc.FAST_SCRIPTS) and \
            fast_rep["h71_scale"] == "full-100x100" and fast_rep["coverage"] != "full-regression", \
            f"字段 t10_l2_scale L2 未按完整 H71 规模与快速覆盖标记执行：{fast_rep}"


def _fields_of(record):
    return {p["field"] for p in record["problems"]}


def _all_names_for(script):
    names = _expected_names_local(script)
    assert names, f"字段 fixture {script} 未能提取字面 CHECKS 清单"
    return names


def _pass_lines_for(names):
    return "\n".join(f"PASS {n}" for n in names)


def _find_second_interpreter():
    import glob
    import shutil
    candidates = [
        sys.executable, shutil.which("python3"), "/usr/bin/python3",
        os.path.expanduser("~/.pyenv/versions/3.12.10/bin/python3"),
        os.path.expanduser("~/.pyenv/versions/3.14.10/bin/python3"),
        *sorted(glob.glob("/opt/hostedtoolcache/Python/*/x64/bin/python3")),
        *sorted(glob.glob(os.path.expanduser("~/.pyenv/versions/*/bin/python3"))),
    ]
    seen = set()
    for cand in candidates:
        if not cand or cand in seen:
            continue
        seen.add(cand)
        if not Path(cand).exists():
            continue
        env = dict(os.environ)
        env.pop("PYTHONOPTIMIZE", None)
        proc = subprocess.run([cand, "-c", "import sys; print(sys.version.split()[0])"],
                              capture_output=True, text=True, timeout=15, env=env)
        lines = [l.strip() for l in proc.stdout.splitlines() if l.strip()]
        if proc.returncode == 0 and lines and lines[-1] != sys.version.split()[0]:
            return cand, {"version": lines[-1], "executable": cand}
    raise AssertionError("字段 p3_no_second_interpreter 未找到与调度器版本不同的可用 Python 解释器")


HIST_SCRIPT = "simulation/tests/run_history_tests.py"


def _p1_names():
    return _all_names_for(HIST_SCRIPT)


def _p1_positive():
    names = _p1_names()
    full_out = _pass_lines_for(names) + f"\n\n{len(names)} 项检查 | 全部通过\n"
    ok_rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout=full_out, stderr="", seconds=0.1, mode="full")
    assert ok_rec["problems"] == [] and ok_rec.get("expected_cases_matched") is True and ok_rec.get("h71_passed") is True, \
        f"字段 p1_positive_complete_cases 完整输出应通过：{ok_rec['problems']}"


def _p1_zero_pass_case():
    zero = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout="0 项检查 | 全部通过\n", stderr="", seconds=0.1, mode="full")
    zf = _fields_of(zero)
    assert "suite_zero_pass" in zf and "suite_partial_cases" in zf, \
        f"字段 p1_zero_pass 零项通过未被精确识别：{zero['problems']}"


def _p1_only_h70_case():
    names = _p1_names()
    h70_names = [n for n in names if tc.case_id_of(n) == "H70"]
    out = _pass_lines_for(h70_names) + f"\n\n{len(h70_names)} 项检查 | 全部通过\n"
    rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout=out, stderr="", seconds=0.1, mode="full")
    txt = json.dumps(rec["problems"], ensure_ascii=False)
    assert "suite_partial_cases" in _fields_of(rec) and "H71" in txt and "H108" in txt, \
        f"字段 p1_only_h70 仅执行 H70 未被指出缺失 H71/H108：{rec['problems']}"


def _p1_missing_h71_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H71"]
    out = _pass_lines_for(rest) + f"\n\n{len(rest)} 项检查 | 全部通过\n"
    rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout=out, stderr="", seconds=0.1, mode="full")
    assert "suite_partial_cases" in _fields_of(rec) and "H71" in json.dumps(rec["problems"], ensure_ascii=False) and \
        rec["h71_passed"] is False, f"字段 p1_missing_h71 缺失 H71 未被识别：{rec['problems']}"


def _p1_missing_h108_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H108"]
    out = _pass_lines_for(rest) + f"\n\n{len(rest)} 项检查 | 全部通过\n"
    rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout=out, stderr="", seconds=0.1, mode="full")
    assert "suite_partial_cases" in _fields_of(rec) and "H108" in json.dumps(rec["problems"], ensure_ascii=False) and \
        rec["h71_passed"] is True, f"字段 p1_missing_h108 缺 H108 未被识别：{rec['problems']}"


def _p1_fail_mix_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H71"]
    out = ("FAIL H71 百事件百分支结构共享不变量: simulated\n" + _pass_lines_for(rest)
           + f"\n\n{len(names)} 项检查 | 全部通过\n")
    rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout=out, stderr="", seconds=0.1, mode="full")
    assert "suite_summary_contradiction" in _fields_of(rec) and rec["h71_passed"] is False, \
        f"字段 p1_fail_and_allpass 失败行与全部通过并存未被判矛盾：{rec['problems']}"


def _p1_unregistered_skip_report_case():
    report = _synthetic_full_report()
    report["scripts"][0]["skipped_cases"] = ["SKIP H72 演示未登记跳过"]
    report["skipped"] = []
    errs = tc.full_report_errors(report)
    assert any("report_unregistered_skip" in e and "H72" in e for e in errs), \
        f"字段 p1_unregistered_skip_report 未登记跳过未被报告守卫指出：{errs}"


def _p1_skip_line_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H71"]
    out = _pass_lines_for(rest) + "\nSKIP H72 跳过演示\n" + f"{len(names)} 项检查 | 全部通过\n"
    rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=0, stdout=out, stderr="", seconds=0.1, mode="full")
    assert "suite_skipped" in _fields_of(rec) and rec["skipped_cases"], \
        f"字段 p1_skip_line_detected SKIP 行未触发跳过守卫：{rec['problems']}"


def _p1_skip_scheduler_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H71"]
    out = _pass_lines_for(rest) + "\nSKIP H72 跳过演示\n" + f"{len(names)} 项检查 | 全部通过\n"

    def fake_skip_runner(cmd, **kwargs):
        if cmd[1] == HIST_SCRIPT:
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")
    with tempfile.TemporaryDirectory() as tmp:
        rep = tc.execute_plan(tc.build_plan("full"), out_dir=tmp, runner=fake_skip_runner, manifest_errors=[])
        assert rep["exit_code"] != 0 and rep["skipped"] and \
            "suite_skipped" in json.dumps(rep["problems"], ensure_ascii=False), \
            f"字段 p1_skip_scheduler_block 含跳过的完整报告仍退出 0：{rep['problems']}"


def _p1_h71_scheduler_evidence_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H71"]
    out = _pass_lines_for(rest) + f"\n\n{len(rest)} 项检查 | 全部通过\n"

    def fake_no_h71(cmd, **kwargs):
        if cmd[1] == HIST_SCRIPT:
            return SimpleNamespace(returncode=0, stdout=out, stderr="")
        return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")
    with tempfile.TemporaryDirectory() as tmp:
        rep = tc.execute_plan(tc.build_plan("fast"), out_dir=tmp, runner=fake_no_h71, manifest_errors=[])
        assert rep["exit_code"] != 0 and rep.get("h71_covered") is False and rep.get("h71_scale") != "full-100x100" and \
            "h71_coverage_unverified" in json.dumps(rep["problems"], ensure_ascii=False), \
            f"字段 p1_h71_no_fake_claim 缺 H71 时 L2 仍宣称完整 H71 覆盖：{rep['h71_scale']}"


def _p1_h71_report_guard_case():
    spoofed = _synthetic_full_report()
    spoofed["h71_covered"] = False
    spoofed["h71_scale"] = "full-100x100"
    for entry in spoofed["scripts"]:
        if entry["script"] == HIST_SCRIPT:
            entry["passed_case_names"] = [n for n in entry["passed_case_names"] if tc.case_id_of(n) != "H71"]
            entry["expected_cases_matched"] = False
    errs = tc.full_report_errors(spoofed)
    assert any("report_h71_missing" in e for e in errs), \
        f"字段 p1_h71_report_guard 伪造 h71_scale 未触发 report_h71_missing：{errs}"


def _p1_original_7_kept_case():
    for old_fn in (
            check_t09_exact_case_unit, check_t09_case_guards_fake_runner,
            check_t09_native_filter_guards, check_t09_real_case_subprocess,
            check_t10_manifest_synthetic_repo, check_t10_report_and_subprocess_guards,
            check_t10_l3_l2_env_and_script_lists):
        assert old_fn in [fn for _, fn in CHECKS], f"字段 p1_original_7_kept 原七项守卫被移除：{old_fn.__name__}"



def _p1_embedded_summary_in_fail_message_case():
    names = _p1_names()
    rest = [n for n in names if tc.case_id_of(n) != "H71"]
    embedded = "FAIL H71 探针: dict={'stdout_tail': '1 项检查 | 全部通过\\n'}\n"
    total = len(names)
    out = embedded + _pass_lines_for(rest) + f"\n\n{total} 项检查 | 1 项失败\n"
    rec = tc.evaluate_suite_result(HIST_SCRIPT, rc=1, stdout=out, stderr="", seconds=0.1, mode="full")
    assert rec["summary_total"] == total and rec["summary_failed"] == 1, \
        f"字段 p1_summary_line_anchored 汇总解析误吃内嵌字符串：{rec['summary_total']}/{rec['summary_failed']}"
    assert "suite_summary_contradiction" not in _fields_of(rec) and "suite_summary_count_mismatch" not in _fields_of(rec), \
        f"字段 p1_embedded_no_false_contradiction 内嵌文本造成假矛盾：{rec['problems']}"
    assert _fields_of(rec) & {"subprocess_failed", "suite_fail_lines"}, \
        f"字段 p1_embedded_real_fail_still_caught 真实失败未被拦截：{rec['problems']}"


def check_p1_case_level_coverage_and_h71_evidence():
    _p1_embedded_summary_in_fail_message_case()
    for fn in (_p1_positive, _p1_zero_pass_case, _p1_only_h70_case, _p1_missing_h71_case,
               _p1_missing_h108_case, _p1_fail_mix_case, _p1_unregistered_skip_report_case,
               _p1_skip_line_case, _p1_skip_scheduler_case, _p1_h71_scheduler_evidence_case,
               _p1_h71_report_guard_case, _p1_original_7_kept_case):
        fn()


def _p2_native_guard_case():
    for script in ("simulation/tests/run_history_tests.py", "simulation/tests/run_dependency_tests.py"):
        proc = subprocess.run([sys.executable, "-O", script], cwd=str(ROOT), env=_base_child_env(),
                              capture_output=True, text=True, timeout=30)
        assert proc.returncode != 0 and "字段 assertions_disabled" in proc.stdout and "PASS " not in proc.stdout, \
            f"字段 p2_native_optimize_guard {script} 在 -O 下未被拒绝：rc={proc.returncode} out={proc.stdout[-300:]}"


def _p2_must_fail_cases():
    probe_code = (
        "import os, sys\n"
        "sys.path.insert(0, 'simulation/tests')\n"
        "import run_history_tests as h\n"
        "def must_fail():\n"
        "    assert False, 'mandatory-fail-probe'\n"
        "h.CHECKS[:] = [('H999 必败断言探针', must_fail)]\n"
        "os.environ['HISTORY_CASE_ID'] = 'H999'\n"
        "sys.exit(h.main())\n"
    )
    normal = subprocess.run([sys.executable, "-c", probe_code], cwd=str(ROOT), env=_base_child_env(),
                            capture_output=True, text=True, timeout=30)
    assert normal.returncode != 0 and "FAIL H999" in normal.stdout and "mandatory-fail-probe" in normal.stdout, \
        f"字段 p2_must_fail_normal 必败断言在正常模式未触发 AssertionError：{normal.stdout}"
    opt = subprocess.run([sys.executable, "-O", "-c", probe_code], cwd=str(ROOT), env=_base_child_env(),
                         capture_output=True, text=True, timeout=30)
    assert opt.returncode != 0 and "字段 assertions_disabled" in opt.stdout and "PASS H999" not in opt.stdout, \
        f"字段 p2_must_fail_under_O 必败断言在 -O 下绕过或字段不对：rc={opt.returncode} out={opt.stdout}"


def _p2_guard_self_case():
    # 隔离 CHECKS 为单个轻量项：守卫缺失时 -O 会在 0.1s 内打印假 PASS 并退出 0，绝不递归启动子进程
    code = (
        "import importlib.util, sys\n"
        "spec = importlib.util.spec_from_file_location('guard_self_probe', 'tools/tests/run_check_tests.py')\n"
        "mod = importlib.util.module_from_spec(spec); sys.modules['guard_self_probe'] = mod\n"
        "spec.loader.exec_module(mod)\n"
        "mod.CHECKS[:] = [('dummy 空断言检查', lambda: None)]\n"
        "sys.exit(mod.main())\n"
    )
    self_opt = subprocess.run([sys.executable, "-O", "-B", "-c", code], cwd=str(ROOT),
                              env=_base_child_env(), capture_output=True, text=True, timeout=20)
    assert self_opt.returncode != 0 and "字段 assertions_disabled_guard_self" in self_opt.stdout and \
        "PASS dummy" not in self_opt.stdout, \
        f"字段 p2_guard_script_O 守卫测试自身在 -O 下未拒绝：rc={self_opt.returncode} out={self_opt.stdout}"


def _p2_scheduler_main_case():
    for env in (_base_child_env(), dict(_base_child_env(), PYTHONOPTIMIZE="2")):
        args = ([sys.executable, "-O", "tools/check.py", "case", "history", "H70"]
                if "PYTHONOPTIMIZE" not in env else [sys.executable, "tools/check.py", "case", "history", "H70"])
        proc = subprocess.run(args, cwd=str(ROOT), env=env, capture_output=True, text=True, timeout=30)
        assert proc.returncode != 0 and "assertions_disabled_main" in (proc.stdout + proc.stderr), \
            f"字段 p2_scheduler_O tools/check.py 在 -O 或 PYTHONOPTIMIZE 下未拒绝 main 层：rc={proc.returncode} out={proc.stdout[-200:]}"


def _p2_scheduler_plan_case():
    code = (
        "import sys; sys.path.insert(0, '.');\n"
        "import tools.check as c\n"
        "import tempfile\n"
        "r = c.execute_plan(c.build_plan('case', 'history', 'H70'), out_dir=tempfile.mkdtemp(), manifest_errors=[])\n"
        "print('FIELDS', r['problems'])\n"
        "sys.exit(0 if r['exit_code'] != 0 and 'assertions_disabled_plan' in str(r['problems']) else 3)\n"
    )
    proc = subprocess.run([sys.executable, "-O", "-B", "-c", code], cwd=str(ROOT), env=_base_child_env(),
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0 and "assertions_disabled_plan" in proc.stdout, \
        f"字段 p2_scheduler_plan_O execute_plan 未在 -O 下报 assertions_disabled_plan：{proc.stdout}"



def _p2_target_interpreter_opt_probe_case():
    calls = []
    def track_runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")
    with tempfile.TemporaryDirectory() as tmp:
        wrapper = Path(tmp) / "py-force-o"
        wrapper.write_text(f'#!/bin/sh\nexec "{sys.executable}" -O "$@"\n', encoding="utf-8")
        wrapper.chmod(0o755)
        rep = tc.execute_plan(tc.build_plan("case", "history", "H70"), out_dir=tmp,
                              python=str(wrapper), runner=track_runner, manifest_errors=[])
        assert rep["exit_code"] != 0 and rep.get("test_python_optimize") == 1 and \
            "assertions_disabled" in json.dumps(rep["problems"], ensure_ascii=False), \
            f"字段 p2_target_interpreter_opt 包装器强制 -O 未被探测拦截：{rep['problems']}"
        assert calls == [], f"字段 p2_target_interpreter_opt_no_run 探测到 optimize=1 后仍跑了测试：{calls}"


def _p2_child_env_strip_case():
    cleaned_env = tc.clean_child_env("case", base_env={"PYTHONOPTIMIZE": "2", "PATH": os.environ["PATH"]})
    child_probe = subprocess.run([sys.executable, "-c", "import sys, os; print('OPT', sys.flags.optimize, os.environ.get('PYTHONOPTIMIZE'))"],
                                 env=cleaned_env, capture_output=True, text=True, timeout=15)
    assert child_probe.stdout.strip() == "OPT 0 None", \
        f"字段 p2_child_env_strip 清洗后子进程仍受 PYTHONOPTIMIZE 影响：{child_probe.stdout}"


def _p2_execute_plan_strip_case():
    with tempfile.TemporaryDirectory() as tmp:
        rep = tc.execute_plan(tc.build_plan("case", "history", "H70"), out_dir=tmp,
                              base_env=dict(os.environ, PYTHONOPTIMIZE="2"))
        assert rep["exit_code"] == 0, f"字段 p2_execute_plan_strip 调度器未清洗子进程 PYTHONOPTIMIZE：{rep['problems']}"


def _p2_report_optimize_case():
    rep = _synthetic_full_report()
    rep["test_python_optimize"] = 1
    assert any("report_assertions_disabled" in e for e in tc.full_report_errors(rep)), \
        "字段 p2_report_optimize_guard 报告带 test_python_optimize=1 未被拒绝"


def check_p2_assertion_optimize_guards():
    # 前提实证：本机 -O 确实会把「assert False」变成通过，非 -O 会失败
    stripped = subprocess.run([sys.executable, "-O", "-c", "assert False; print('ASSERT_STRIPPED')"],
                              cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert stripped.returncode == 0 and stripped.stdout.strip() == "ASSERT_STRIPPED", \
        "字段 p2_optimize_premise 本机 -O 未关闭 assert False，前提不成立"
    kept = subprocess.run([sys.executable, "-c", "assert False; print('SHOULD_NOT_PRINT')"],
                          cwd=str(ROOT), capture_output=True, text=True, timeout=15)
    assert kept.returncode != 0 and "AssertionError" in kept.stderr and "SHOULD_NOT_PRINT" not in kept.stdout, \
        "字段 p2_assert_premise 非优化模式 assert False 未抛 AssertionError"
    for fn in (_p2_native_guard_case, _p2_must_fail_cases, _p2_guard_self_case,
               _p2_scheduler_main_case, _p2_scheduler_plan_case, _p2_target_interpreter_opt_probe_case,
               _p2_child_env_strip_case, _p2_execute_plan_strip_case, _p2_report_optimize_case):
        fn()


def check_p3_actual_test_interpreter_version():
    target_py, target_info = _find_second_interpreter()
    sched_ver = sys.version.split()[0]

    with tempfile.TemporaryDirectory() as tmp:
        rep = tc.execute_plan(tc.build_plan("case", "history", "H70"), out_dir=tmp, python=target_py)
        assert rep["exit_code"] == 0, f"字段 p3_cross_case_run_ok case H70 跨版本执行应成功：{rep['problems']}"
        assert rep.get("python") == target_info["version"] and rep.get("test_python") == target_info["version"], \
            f"字段 p3_execute_plan_version_fields report['python'] 未记录测试解释器版本：python={rep.get('python')} 期望={target_info['version']}"
        reported_exe = rep.get("test_python_executable")
        reported_ver_probe = subprocess.run(
            [reported_exe, "-c", "import sys; print(sys.version.split()[0])"],
            capture_output=True, text=True, timeout=15) if reported_exe else None
        assert rep.get("scheduler_python") == sched_ver and reported_ver_probe is not None and \
            reported_ver_probe.stdout.strip() == target_info["version"], \
            f"字段 p3_scheduler_version_field 调度器与测试解释器字段或路径不实：{rep}"

    with tempfile.TemporaryDirectory() as tmp:
        proc = subprocess.run(
            [sys.executable, "tools/check.py", "case", "history", "H70", "--python", target_py, "--out-dir", tmp],
            cwd=str(ROOT), env=_base_child_env(), capture_output=True, text=True, timeout=60)
        assert proc.returncode == 0, f"字段 p3_cli_exit_zero P3 CLI 应成功：{proc.stdout[-500:]} {proc.stderr[-300:]}"
        assert f"测试解释器 Python: {target_info['version']}" in proc.stdout and \
            f"调度器 Python: {sched_ver}" in proc.stdout, \
            f"字段 p3_cli_summary_versions CLI 摘要未分别打印测试/调度器版本：{proc.stdout}"
        saved = json.loads(next(Path(tmp).glob("run-*/report.json")).read_text(encoding="utf-8"))
        assert saved["python"] == target_info["version"] and saved["test_python"] == target_info["version"] and \
            saved["scheduler_python"] == sched_ver, f"字段 p3_cli_saved_report report.json 版本字段错误：{saved}"

    _p3_probe_failed_case()


def _p3_probe_failed_case():
    calls = []
    def never_runner(cmd, **kwargs):
        calls.append(cmd)
        return SimpleNamespace(returncode=0, stdout=_full_pass_stdout(cmd[1]), stderr="")
    with tempfile.TemporaryDirectory() as tmp:
        bad = tc.execute_plan(tc.build_plan("case", "history", "H70"), out_dir=tmp,
                              python="/nonexistent/python-for-p3-test", runner=never_runner)
        assert bad["exit_code"] != 0 and "python_probe_failed" in json.dumps(bad["problems"], ensure_ascii=False), \
            f"字段 p3_probe_failed_field 无效 --python 未报 python_probe_failed：{bad['problems']}"
        assert bad.get("python") in (None, "unknown") and bad.get("python") != sys.version.split()[0], \
            f"字段 p3_probe_failed_no_fake_version 探测失败后拿调度器版本冒充：{bad.get('python')}"
        assert calls == [], f"字段 p3_probe_failed_no_run 探测失败后仍执行测试：{calls}"


CHECKS = [
    ("T09 精确编号匹配与非法参数拒绝", check_t09_exact_case_unit),
    ("T09 定向调度防串号与防环境残留", check_t09_case_guards_fake_runner),
    ("T09 原生脚本零匹配歧义与 CI 禁筛选守卫", check_t09_native_filter_guards),
    ("T09 真实子进程 case H70 成功与 H7 零匹配", check_t09_real_case_subprocess),
    ("T10 清单三方核对与故意漏套报错", check_t10_manifest_synthetic_repo),
    ("T10 快速混入完整与子进程失败及首轮日志保留", check_t10_report_and_subprocess_guards),
    ("T10 L3 L2 环境清洗与完整 H71 标记", check_t10_l3_l2_env_and_script_lists),
    ("P1 完整回归实际用例核对与 H71 真实覆盖证据", check_p1_case_level_coverage_and_h71_evidence),
    ("P2 断言优化环境拒绝与真实必败断言守卫", check_p2_assertion_optimize_guards),
    ("P3 测试解释器实际版本与调度器版本区分", check_p3_actual_test_interpreter_version),
]


def main() -> int:
    if sys.flags.optimize != 0:
        print(f"字段 assertions_disabled_guard_self 守卫测试自身运行在断言关闭模式（sys.flags.optimize={sys.flags.optimize}）")
        return 1
    failed = 0
    for name, fn in CHECKS:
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
    total = len(CHECKS)
    print(f"\n{total} 项检查 | {failed} 项失败" if failed else f"\n{total} 项检查 | 全部通过")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
