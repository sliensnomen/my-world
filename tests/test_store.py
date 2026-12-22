#!/usr/bin/env python3
"""存储层测试（store/）——把「存储与判定分开」这条边界变成机器可查的东西。

跑：python3 tests/test_store.py

这些检查的用途不是「证明代码能跑」（那是 tests/run_tests.py 的九套世界夹具），而是
**证明边界还在**：存储层不认识理论、规范形与旧写法归一化到同一组对象、形状错误一定
报得出来、写入路径产出的文件仍然是工具能读的文件。哪一条红了，说明那条边界被破坏。
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import canonlint  # noqa: E402
import store  # noqa: E402

TOOL = ROOT / "canonlint.py"
BODY = "正文" * 120  # clean_body 240 字，避开 CA104 噪声


# ---- 工具 ----------------------------------------------------------------

def run(args, cwd=None, env=None):
    p = subprocess.run([sys.executable, str(TOOL)] + [str(a) for a in args],
                       capture_output=True, text=True, cwd=str(cwd or ROOT), env=env)
    return p.returncode, p.stdout, p.stderr


def entry_text(entry_id: str, extra: str = "", legacy_empty: bool = True) -> str:
    """一张合法的最小卡片；extra 插在 frontmatter 里（用来放关系字段）。

    legacy_empty=False 时不写 `canon_refs: []` / `conflicts_with: []`——用来构造
    「只用规范形、完全不碰旧字段」的卡片（存储层测试不需要满足 CA101 的必填项）。
    """
    legacy = "canon_refs: []\nconflicts_with: []\n" if legacy_empty else ""
    return (f"---\nid: {entry_id}\ntitle: {entry_id}\ntype: location\n"
            f"author: t\ndate: 2026-01-01\nstatus: canon\nload_bearing: false\n"
            f"{legacy}{extra}ai_assisted: false\n---\n\n{BODY}\n")


def make_world(tmp: Path, entries: dict[str, str]) -> Path:
    root = tmp / "world"
    (root / "entries").mkdir(parents=True, exist_ok=True)
    for name, text in entries.items():
        (root / "entries" / f"{name}.md").write_text(text, encoding="utf-8")
    return root


def parsed(root: Path, name: str):
    return store.parse_entry(root / "entries" / f"{name}.md", root)


# ---- 1. 两种写法归一化到同一组内部对象 ------------------------------------

LEGACY_ALL = (
    "depends_on:\n  - id: b-node\n    kind: fiscal\n    critical: true\n"
    "conflicts_with:\n  - id: b-node\n    stance: official\n"
    "canon_refs:\n  - b-node\n"
)
CANONICAL_ALL = (
    "relations:\n"
    "  - type: depends_on\n    target: b-node\n    kind: fiscal\n    critical: true\n"
    "  - type: conflicts_with\n    target: b-node\n    stance: official\n"
    "  - type: canon_refs\n    target: b-node\n"
)


def check_canonical_equals_legacy():
    with tempfile.TemporaryDirectory() as td:
        root = make_world(Path(td), {"legacy": entry_text("a-node", LEGACY_ALL),
                                     "canonical": entry_text("a-node", CANONICAL_ALL,
                                                             legacy_empty=False)})
        legacy, canonical = parsed(root, "legacy"), parsed(root, "canonical")
        assert legacy.uses_legacy_relations and not legacy.uses_canonical_relations
        assert canonical.uses_canonical_relations and not canonical.uses_legacy_relations
        assert not legacy.relation_errors and not canonical.relation_errors
        assert legacy.relations == canonical.relations, (
            f"两种写法应归一化到同一组边\n legacy={legacy.relations}\n canonical={canonical.relations}")
        assert [(r.type, r.target) for r in legacy.relations] == [
            ("depends_on", "b-node"), ("conflicts_with", "b-node"), ("canon_refs", "b-node")]
        dep = legacy.relations[0]
        assert (dep.kind, dep.critical, dep.undeclared) == ("fiscal", True, ())
        assert canonical.relations[0].attrs.get("critical") is True


# ---- 2. 规范形的形状错误必须报出来（不能被静默丢掉）------------------------

SHAPE_CASES = (
    ("relations: notalist\n", None, "relations 必须是列表"),
    ("relations:\n  - just-a-string\n", None, "relations[0] 必须是对象"),
    ("relations:\n  - type: depends_on\n", None, "relations[0] 缺字段 `target`"),
    ("relations:\n  - type: depends_on\n    target: b-node\n    kind: 3\n", None,
     "relations[0].kind 必须是字符串"),
    ("relations:\n  - type: depends_on\n    target: BAD ID\n    kind: production\n"
     "    critical: true\n", None,
     "relations[0].target='BAD ID' 不符合 id 格式"),
    # §5.4：depends_on 的 kind / critical 是必填的。这一条以前只对旧写法生效，
    # 于是规范形省掉 kind 就能让 CA501 整条静默跳过（评审 F2）。
    ("relations:\n  - type: depends_on\n    target: b-node\n    critical: true\n", None,
     "relations[0] 是 depends_on 边，缺必填字段 `kind`"),
    ("relations:\n  - type: depends_on\n    target: b-node\n    kind: production\n", None,
     "relations[0] 是 depends_on 边，缺必填字段 `critical`"),
    ("relations:\n  - type: affects\n    target: b-node\n    nope: 1\n", None,
     "relations[0] 含未定义字段 `nope`"),
    # 旧具名字段的形状错误必须**照样报 CA107**：变异实验里把 store/model.py 里
    # 具名字段那三条的 CA107 改成 CA109，六套命令全绿——因为这里只覆盖了规范形那条路。
    ("depends_on:\n  - just-a-string\n", None, "depends_on[0] 必须是对象"),
    ("depends_on:\n  - kind: resource\n", None, "depends_on[0] 缺字段 `id`"),
)


def check_shape_errors_reach_the_report():
    for extra, _level, want in SHAPE_CASES:
        with tempfile.TemporaryDirectory() as td:
            root = make_world(Path(td), {"a-node": entry_text("a-node", extra)})
            rc, out, err = run([root])
            assert not err, f"stderr 不该有内容: {err!r}"
            assert want in out, f"应报 {want!r}\n实际输出:\n{out}"
            assert rc == 1, f"形状错误必须算 error（exit 1），实际 exit={rc}"


# ---- 3/4/5. 存储层如实记录，不替判定器下结论 -------------------------------

def check_unknown_relation_names_are_kept():
    with tempfile.TemporaryDirectory() as td:
        root = make_world(Path(td), {
            "a-node": entry_text(
                "a-node", "relations:\n  - type: legitimizes\n    target: b-node\n"),
            # 目标必须真实存在：生产关系（owns/controls/... 六个）的**悬空引用**从
            # v1.1 起会报 CA401——判定层看不见写坏的引用正是这次要修的毛病一类。
            "b-node": entry_text("b-node"),
        })
        e = parsed(root, "a-node")
        assert not e.relation_errors, e.relation_errors
        assert [r.type for r in e.relations] == ["legitimizes"], e.relations
        rc, out, _ = run([root])
        assert rc == 0 and "0 错误" in out, f"未知关系名今天不下判语:\n{out}"


def check_undeclared_annotations_are_visible():
    """「缺注解」按关系族分：depends_on 的 kind/critical 是**必填**（§5.4，缺 = CA107），
    其余族今天不要求注解——那种边「还没想好」是合法状态，能查得到、不算错误。
    """
    assert store.Relation("depends_on", "x", {}).undeclared == ("kind", "critical")
    assert store.Relation("depends_on", "x",
                          {"kind": "resource", "critical": True}).undeclared == ()
    for fam in ("canon_refs", "conflicts_with", "owns", "controls"):
        assert store.Relation(fam, "x", {}).undeclared == (), fam

    with tempfile.TemporaryDirectory() as td:
        root = make_world(Path(td), {
            # 不带注解的边：canon_refs 由契约规定不带注解，所以这条是合法的
            "a-node": entry_text(
                "a-node", "relations:\n  - type: canon_refs\n    target: b-node\n"),
            "b-node": entry_text("b-node"),
        })
        e = parsed(root, "a-node")
        assert not e.relation_errors, e.relation_errors
        assert [r.target for r in e.relations] == ["b-node"], e.relations
        assert e.undeclared_annotations == []      # 这一族不要求注解
        rc, out, _ = run([root])
        assert rc == 0 and "0 错误" in out, f"不带注解的 canon_refs 边不是错误:\n{out}"


def check_mixed_forms_are_recorded():
    with tempfile.TemporaryDirectory() as td:
        root = make_world(Path(td), {"a-node": entry_text(
            "a-node", LEGACY_ALL + "relations:\n  - type: depends_on\n    target: c-node\n"
                                    "    kind: resource\n    critical: true\n")})
        e = parsed(root, "a-node")
        assert e.mixed_relation_forms, "两种写法混用必须被记录"
        assert [r.target for r in e.relations] == ["b-node", "b-node", "b-node", "c-node"], \
            "旧字段在前、relations 在后"


# ---- 6/7. 与判定侧的常量不许漂移 ------------------------------------------

def check_field_table_matches_rules():
    # 契约 x-relation-source.aliases 的十一个具名字段全部接线（旧「六种待接线」漂移已关闭）
    assert set(store.FIELD_TABLE) == set(canonlint.REQUIRED_FIELDS) | {
        "layer", "superseded_by", store.RELATIONS_FIELD} \
        | set(store.LEGACY_RELATION_FIELDS) | set(store.EVENT_FIELDS), \
        "存储层的字段表与判定侧已知字段不一致——两张表必须同时改"
    assert canonlint.KNOWN_FIELDS == store.FIELD_TABLE, "CA106 的词表必须就是存储层的字段表"


def check_type_vocabulary_matches_layout():
    assert canonlint.VALID_TYPES == set(store.TYPE_DIRS), (
        f"严格档的 type 词表 {sorted(canonlint.VALID_TYPES)} "
        f"与存储布局 {sorted(store.TYPE_DIRS)} 不一致；要分开就先改这条测试")


# ---- 8. 关系名真值表：契约与工具不许有两种拼法 -----------------------------

def check_relation_alias_drift():
    """契约的十一个具名字段必须**全部**接线，而契约声明的每一种拼法都必须认。

    这条测试的前身只钉「还有哪六个没接线」，于是漏掉了真正的缺陷：契约
    `x-relation-source.aliases` 把 canon_refs 的 type 写作 `canon-ref`，而工具按规范名
    精确匹配——契约自己声明的写法对判定完全隐形（整族 CA4xx 静默失效），depends_on
    却因为两边恰好同拼法而正常体检。钉数量抓不到拼法漂移，所以这里逐条钉拼法与归属。
    """
    schema = json.loads((ROOT / "world.schema.json").read_text(encoding="utf-8"))
    src = schema["x-relation-source"]
    aliases = src["aliases"]
    canonical = src["canonical"]
    assert canonical == store.RELATIONS_FIELD, (
        f"契约的规范形叫 {canonical!r}，存储层叫 {store.RELATIONS_FIELD!r}")

    # (1) 十一个具名字段全部接线，一个不漏
    unconsumed = sorted(set(aliases) - set(store.LEGACY_RELATION_FIELDS))
    assert not unconsumed, (
        f"契约列了但工具没接线的关系字段：{unconsumed}——"
        f"未接线会让它们对判定隐形（CA106 未定义字段）")

    # (2) 规范名真值表：契约的 type 与工具认的规范名逐字相同，且变体互通
    names = schema["x-relation-vocabulary"]["names"]
    for field, spec in aliases.items():
        declared = spec["type"]
        assert declared in names, (
            f"契约字段 {field} 的 type={declared!r} 不在 x-relation-vocabulary.names 里")
        assert store.canonical_relation_name(declared) == declared, (
            f"契约字段 {field} 声明的 type={declared!r} 不是规范名"
            f"（工具会归一成 {store.canonical_relation_name(declared)!r}）")
        for variant in names[declared]["accept"]:
            assert store.canonical_relation_name(variant) == declared, (
                f"契约声明 {declared} 可以写作 {variant!r}，但工具归一成 "
                f"{store.canonical_relation_name(variant)!r}——判定会静默漏掉这一族")

    # (3) 存储层从契约读到的词表，就是契约里那张（修 bug 不许绕过契约另写一份）
    assert set(store.RELATION_VOCABULARY) == set(names), (
        "存储层的关系名词表与契约 x-relation-vocabulary 不是同一份")

    # (4) 每个关系名都必须有定义（means），且具名字段与词表一一对应。
    #     词表一度只有拼法没有定义：工具按名字建图、作者按直觉选词，双方对「这条边
    #     算不算承重」没有共识——depends_on 一个词同时装了「我靠它活着」与「我在说法
    #     上以它为依据」两种意思。加名字而不写定义，就是让下一个作者继续猜。
    for name, spec in names.items():
        assert str(spec.get("means") or "").strip(), (
            f"契约的关系名 {name} 没有 means（定义）——加名字必须同时说清它是什么意思")
    assert set(aliases) == set(names), (
        f"具名字段与关系名不是一一对应：字段多出 {sorted(set(aliases) - set(names))}，"
        f"词表多出 {sorted(set(names) - set(aliases))}")

    # (5) 每个关系名都必须是可写的字段。`properties` 是第三张清单（词表一张、具名字段一张、
    #     JSON Schema 的属性一张），而 `additionalProperties: false` 意味着漏一项就等于
    #     「契约允许你写这个关系，但校验器拒收」——上一轮加 exchanges_with 时正是漏在这里，
    #     因为没有夹具用它，所以没有任何测试发现。
    declared_props = set(schema["properties"])
    unwritable = sorted(set(names) - declared_props)
    assert not unwritable, (
        f"契约词表声明了但 properties 里没有的关系名：{unwritable}——"
        f"additionalProperties: false 会让用了它的世界校验失败")


def check_kind_vocabulary_has_one_truth():
    """`kind` 的类别表只能有一份：契约 x-strict-vocabulary.depends_on.kind ↔ 判定常量。

    物质依赖是本次评审里被反复问到的一句话（「物质依赖到底是什么」）。它在代码里表现为
    CA501/CA502/CA503/CA504 的门禁常量 `canonlint.KIND_INITIAL_SET`，在契约里表现为
    `x-strict-vocabulary.depends_on.kind`——两份不一致就会一边判一边不判，而且没人会发现。

    拆分 `depends_on` 之前，这里另有一张 `material-kinds`（kinds + normative）与词表互补，
    用来区分「物质依赖」和「名分依据」；现在名分是关系名，那张中介表已删除。同一条断言仍要
    守着：`kind` 的取值集合不许有两处真值。
    """
    schema = json.loads((ROOT / "world.schema.json").read_text(encoding="utf-8"))
    declared = set(schema["x-strict-vocabulary"]["depends_on.kind"])
    assert declared == set(canonlint.KIND_INITIAL_SET), (
        f"契约说 kind 可以是 {sorted(declared)}，CA501/502/503 用的却是 "
        f"{sorted(canonlint.KIND_INITIAL_SET)}")
    # 名分依据已经搬出 kind 词表——它现在是关系名，不许再作为类别出现。
    names = schema["x-relation-vocabulary"]["names"]
    assert "legitimacy" not in declared, "名分已拆成关系名，不该再留在 kind 词表里"
    assert "derives_legitimacy_from" in names, "名分依据必须作为关系名有定义"


# ---- 9. 存储层不认识理论 ---------------------------------------------------

FORBIDDEN = ("geo", "resource", "production", "economy", "fiscal", "military",
             "political", "ideology", "manpower", "legitimacy",
             "承重墙", "盲区", "政治经济学", "合法性闭环", "层级方向")
# 允许出现理论词的既有提示语：它们是**已经发出去的老输出**，改动等于改行为。
# 新增的理论措辞必须走判定层，不许住在 store/。
ALLOWED_SNIPPETS = (
    "承重墙条目？[y/N]",            # cmd_new 的交互提示
    "承重墙条目必须给 layer",       # cmd_new 的错误提示
    "--kind fiscal 连线",          # cmd_new 打印的连线示例
    # 契约声明的关系名。名字里带理论词是历史包袱（它从 `depends_on` 的某个 kind 值搬出来），
    # 但存储在**名字**上认识它，不解释它的含义——名字由 world.schema.json 定义，理论在判定层。
    "derives_legitimacy_from",
)
THEORY_NAMES = ("LAYERS", "LAYER_INDEX", "KIND_INITIAL_SET",
                "CA503_LAYERS", "CA505_TRIGGER_LAYERS", "LOAD_BEARING_KEYWORDS",
                "MIN_BODY_CHARS", "MIN_DUP_CHARS", "VALID_STATUS", "VALID_STANCE")


def check_store_keeps_theory_out():
    for path in sorted((ROOT / "store").glob("*.py")):
        src = path.read_text(encoding="utf-8")
        tree = ast.parse(src)
        # (a) 不许 import 判定侧（不许出现环）
        for node in ast.walk(tree):
            mods = []
            if isinstance(node, ast.Import):
                mods = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mods = [node.module or ""]
            for m in mods:
                assert m.split(".")[0] not in ("canonlint", "classlint", "econ"), \
                    f"{path.name} import 了判定侧模块 {m}"
        # (b) 不许出现理论常量名
        names = {n.id for n in ast.walk(tree) if isinstance(n, ast.Name)}
        names |= {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
        hit = sorted(names & set(THEORY_NAMES))
        assert not hit, f"{path.name} 里出现了理论常量 {hit}"
        # (c) 理论词只许出现在允许的既有提示语里（docstring 不算逻辑，跳过）
        docstrings = set()
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef)):
                first = node.body[0] if node.body else None
                if (isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant)
                        and isinstance(first.value.value, str)):
                    docstrings.add(id(first.value))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docstrings:
                seg = ast.get_source_segment(src, node) or ""
                for term in FORBIDDEN:
                    if term in seg and not any(s in seg for s in ALLOWED_SNIPPETS):
                        raise AssertionError(
                            f"{path.name} 的新字符串里出现理论词 {term!r}：{seg.strip()}\n"
                            "（存储层不许替判定器表达理论；老提示语见 ALLOWED_SNIPPETS）")


# ---- 10. 通过符号链接调用（~/.local/bin/canonlint 的真实形态）--------------

def check_symlink_invocation():
    with tempfile.TemporaryDirectory() as td:
        link = Path(td) / "canonlint"
        link.symlink_to(TOOL)
        p = subprocess.run([sys.executable, str(link), str(ROOT / "tests" / "world-clean")],
                           capture_output=True, text=True, cwd=td)
        assert p.returncode == 0, f"符号链接调用失败（import store 找不到？）\n{p.stderr}"
        assert "0 错误" in p.stdout, p.stdout
        assert not p.stderr, p.stderr


# ---- 11/12. 写入侧：钩子指向谁、产出的文件还能不能读 -----------------------

def check_init_hook_points_at_canonlint():
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        fakebin = tmp / "bin"
        fakebin.mkdir()
        fake = fakebin / "canonlint"
        fake.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        fake.chmod(0o755)
        world = tmp / "w"
        (world / ".git").mkdir(parents=True)  # 伪装成 git 仓库
        import os
        rc, out, err = run(["init", str(world)], env={**os.environ, "PATH": str(fakebin)})
        assert rc == 0, f"init 失败: {out} {err}"
        hook = world / ".git" / "hooks" / "pre-commit"
        assert hook.is_file(), "pre-commit 钩子没装上"
        text = hook.read_text(encoding="utf-8")
        assert str(fake) in text, f"钩子应指向 PATH 上的 canonlint（{fake}），实际：{text!r}"
        assert "write.py" not in text, \
            f"钩子指向了存储层自己（Path(__file__) 陷阱）：{text!r}"
        assert (world / "CONSTITUTION.md").is_file()
        assert (world / "entries" / "locations").is_dir()


def check_write_path_round_trip():
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        rc, out, err = run(["init", str(world)])
        assert rc == 0, f"{out} {err}"
        rc, out, err = run(["new", "location", "灰港", "--id", "grey-harbor",
                            "--root", str(world)])
        assert rc == 0, f"{out} {err}"
        card = world / "entries" / "locations" / "grey-harbor.md"
        assert card.is_file(), f"新建的卡不在约定的位置：{sorted(p.name for p in world.rglob('*.md'))}"
        rc, out, err = run(["new", "faction", "王都", "--id", "crown-capital",
                            "--root", str(world)])
        assert rc == 0, f"{out} {err}"
        rc, out, err = run(["link", "grey-harbor", "crown-capital", "--kind", "fiscal",
                            "--critical", "--root", str(world)])
        assert rc == 0, f"{out} {err}"
        text = card.read_text(encoding="utf-8")
        assert "  - id: crown-capital" in text and "kind: fiscal" in text \
            and "critical: true" in text, text
        rc, out, err = run([world, "--strict"])
        assert rc == 0, f"写入路径产出的世界在 --strict 下必须干净：\n{out}"
        # 承重墙（load_bearing）必须有 layer；词表由判定侧提供，存储层只照收
        rc, out, err = run(["new", "location", "无层", "--id", "no-layer",
                            "--load-bearing", "--root", str(world)])
        assert rc == 2 and "承重墙条目必须给 layer" in err, f"rc={rc} out={out!r} err={err!r}"


def check_canonical_edges_are_judged():
    """规范形 `relations` 和旧具名字段必须**判定等价**：关系到不到得了人，两种写法一样判。

    这是 Codex 评审第 3 条（统一视图 `Entry.relations` 当时还没接给判定器）的回归锁：
    以前写成 `relations:` 就一条都不报、退出码 0。
    """
    canonical = ("relations:\n"
                 "  - type: depends_on\n    target: missing-node\n"
                 "    kind: resource\n    critical: true\n"
                 "  - type: canon_refs\n    target: also-missing\n"
                 "  - type: conflicts_with\n    target: third-missing\n")
    legacy = ("depends_on:\n  - id: missing-node\n    kind: resource\n    critical: true\n"
              "canon_refs:\n  - also-missing\n"
              "conflicts_with:\n  - third-missing\n")

    def judged(text):
        """只看 CA4xx/CA5xx 那些真的在读边的规则。"""
        return sorted(l.strip() for l in text.splitlines()
                      if l.strip().startswith(("[CA4", "[CA5")))

    with tempfile.TemporaryDirectory() as td:
        new_root = make_world(Path(td) / "a", {"a-node": entry_text(
            "a-node", canonical, legacy_empty=False)})
        old_root = make_world(Path(td) / "b", {"a-node": entry_text(
            "a-node", legacy, legacy_empty=False)})
        rc_new, out_new, _ = run([new_root])
        rc_old, out_old, _ = run([old_root])
        assert judged(out_new), f"规范形写法一条都没判：\n{out_new}"
        assert rc_new == rc_old == 1, (rc_new, rc_old, out_new, out_old)
        assert judged(out_new) == judged(out_old), (
            "两种写法的判定结果不一样：\n规范形：\n" + "\n".join(judged(out_new))
            + "\n旧写法：\n" + "\n".join(judged(out_old)))


def check_load_bearing_declaration_forms_agree():
    """CA302 判的是「有没有**声明**依赖」，不是「有没有边」——两种写法必须同判。

    评审实测的旧行为：`depends_on: []`（旧写法，字段在）→ rc=0，而语义相同的
    `relations: []`（规范形空表）→ CA302 error。契约 §5.3 明写「可为空列表，但字段
    必须在」，所以规范形空表也是合格的声明；而「只写了别的边、对依赖什么都没说」
    两种写法都必须报。这张表就是 §5.3 的可执行版本。
    """
    def card(extra: str) -> str:
        return (f"---\nid: a-node\ntitle: a-node\ntype: location\nauthor: t\n"
                f"date: 2026-01-01\nstatus: canon\nload_bearing: true\nlayer: geo\n"
                f"canon_refs: []\nconflicts_with: []\n{extra}ai_assisted: false\n"
                f"---\n\n{BODY}\n")

    only_other_canonical = "relations:\n  - type: conflicts_with\n    target: a-node\n"
    cases = [
        ("什么都没写", "", True),
        ("旧写法 depends_on: []", "depends_on: []\n", False),
        ("规范形 relations: []", "relations: []\n", False),
        ("规范形只有 conflicts-with（对依赖没表态）", only_other_canonical, True),
        ("旧写法只有 conflicts_with:（对依赖没表态）",
         "conflicts_with:\n  - a-node\n", True),
        ("混用：规范形放别的边 + depends_on: [] 显式声明空",
         only_other_canonical + "depends_on: []\n", False),
        ("规范形里真的有 depends_on 边",
         "relations:\n  - type: depends_on\n    target: a-node\n"
         "    kind: resource\n    critical: true\n", False),
    ]
    for label, extra, want_error in cases:
        with tempfile.TemporaryDirectory() as td:
            root = make_world(Path(td), {"a-node": card(extra)})
            rc, out, err = run([root])
            got_error = "CA302" in out
            assert got_error == want_error, (
                f"{label}：期望 CA302 {'报' if want_error else '不报'}，实际 rc={rc}\n{out}")
            assert not err, f"{label} 把 traceback 写到了 stderr：{err!r}"


def check_relation_forms_are_indistinguishable():
    """同一句话写成规范形或旧写法，退出码与规则集合必须**逐条一致**。

    这是 CONTRIBUTING §7 铁律 6（判定一致性）的可执行版本，也是评审 B1 的回归锁：
    修复前 `relations:` 里的 canon-ref / conflicts-with 对判定层完全隐形（CA401/402/
    403 静默失效），而 `depends_on` 恰好两边同拼法而正常体检——同一份契约三个族两种
    下场。修复后每个族都必须给出**同一个**答案，拼法变体（连字符/下划线）也算同族。
    """
    def _defaults(extra: str) -> str:
        # 模板里的空字段不能与 extra 里同名字段并存：YAML 重复键是 last-wins，
        # 那样夹具自己就在写一张 CA112 的卡（重复键现在会被报出来）。
        written = set(re.findall(r"^([a-z_]+):", extra, re.M))
        lines = [f"{k}: []" for k in ("canon_refs", "conflicts_with") if k not in written]
        return "".join(line + "\n" for line in lines)

    def card(extra: str) -> str:
        return (f"---\nid: a-node\ntitle: a-node\ntype: faction\nauthor: t\n"
                f"date: 2026-01-01\nstatus: canon\nload_bearing: true\nlayer: political\n"
                f"{_defaults(extra)}{extra}ai_assisted: false\n"
                f"---\n\n{BODY}\n")

    def target(extra: str = "") -> str:
        return (f"---\nid: b-node\ntitle: b-node\ntype: faction\nauthor: t\n"
                f"date: 2026-01-01\nstatus: canon\nload_bearing: false\nlayer: ideology\n"
                f"{_defaults(extra)}{extra}ai_assisted: false\n"
                f"---\n\n{BODY}\n")

    def judge(left: str, right: str = ""):
        with tempfile.TemporaryDirectory() as td:
            root = make_world(Path(td), {"a-node": card(left), "b-node": target(right)})
            rc, out, err = run([root])
            assert not err, f"stderr：{err!r}"
            rules = sorted(l.split("]")[0] + "]" for l in out.splitlines()
                           if l.startswith("["))
            return rc, rules

    pairs = [
        # 依赖边：三个必填字段齐全时两种写法同判（CA501 层级方向该报就报）
        ("depends_on 齐全",
         "relations:\n  - type: depends_on\n    target: b-node\n"
         "    kind: production\n    critical: true\n",
         "depends_on:\n  - id: b-node\n    kind: production\n    critical: true\n"),
        # §5.4 的必填字段缺一个：两种写法都必须 CA107，而不是「规范形省了 kind
        # 就整族跳过 CA501」——那正是评审 F2 的绕过口
        ("depends_on 缺 kind（§5.4 必填）",
         "relations:\n  - type: depends_on\n    target: b-node\n    critical: true\n",
         "depends_on:\n  - id: b-node\n    critical: true\n"),
        ("depends_on 缺 critical（§5.4 必填）",
         "relations:\n  - type: depends_on\n    target: b-node\n    kind: production\n",
         "depends_on:\n  - id: b-node\n    kind: production\n"),
        # 引用边：悬空目标必须报 CA401
        ("canon_refs 悬空",
         "relations:\n  - type: canon_refs\n    target: ghost\n",
         "canon_refs:\n  - ghost\n"),
        ("conflicts_with 无回指",
         "relations:\n  - type: conflicts_with\n    target: b-node\n",
         "conflicts_with:\n  - b-node\n"),
        # 拼法变体：连字符写法也是同一族，必须同判
        ("contract 拼法变体 canon-ref",
         "relations:\n  - type: canon-ref\n    target: ghost\n",
         "relations:\n  - type: canon_refs\n    target: ghost\n"),
        ("contract 拼法变体 conflicts-with",
         "relations:\n  - type: conflicts-with\n    target: b-node\n",
         "relations:\n  - type: conflicts_with\n    target: b-node\n"),
        ("contract 拼法变体 depends-on",
         "relations:\n  - type: depends-on\n    target: b-node\n"
         "    kind: production\n    critical: true\n",
         "relations:\n  - type: depends_on\n    target: b-node\n"
         "    kind: production\n    critical: true\n"),
    ]
    for label, canonical, legacy in pairs:
        rc_c, rules_c = judge(canonical)
        rc_l, rules_l = judge(legacy)
        assert (rc_c, rules_c) == (rc_l, rules_l), (
            f"{label}：两种写法判定不同\n  规范形 rc={rc_c} {rules_c}\n"
            f"  旧写法 rc={rc_l} {rules_l}")

    # F17 的「双向出错」锁：连字符拼法既不许漏判，也不许**凭空造错**。
    # 修复前 `depends-on` → 漏掉 CA501，同时冒出 CA302 + CA503（谎称作者没声明依赖），
    # 而作者明明写了 kind: production / critical: true。
    rc_typo, rules_typo = judge("relations:\n  - type: depends-on\n    target: b-node\n"
                                "    kind: production\n    critical: true\n")
    assert rc_typo == 1 and "[CA501]" in rules_typo, (
        f"连字符拼法必须和 depends_on 同判（CA501 该报就报），实际 rc={rc_typo} {rules_typo}")
    for fabricated in ("[CA302]", "[CA503]"):
        assert fabricated not in rules_typo, (
            f"连字符拼法凭空造出了 {fabricated}（作者声明是完整的），实际 {rules_typo}")
    # 真正未知的关系名今天不下判语：不能因为不认识就报层级方向错
    _, rules_junk = judge("relations:\n  - type: florb\n    target: b-node\n")
    assert "[CA501]" not in rules_junk, (
        f"未知关系名不得触发图规则（今天不下判语），实际 {rules_junk}")


def check_superseded_by_null_is_not_a_successor():
    """`superseded_by: null` = 「没有承接者」，不能拿它把 CA405 关掉（评审 F4）。

    契约把 null 定义为「无承接者」的合法写法（CA101 文案），那正是降级处置不完整的
    情形：CA402（报在引用方）与 CA405（报在目标方）必须把 null 与字段缺当成同一件事。
    修复前填一个 null 就能让 CA405 消失，而 CA402 的文案还会把 Python 的 `None`
    印进给作者看的报告里。
    """
    def archived(extra: str) -> str:
        return (f"---\nid: b-node\ntitle: b-node\ntype: location\nauthor: t\n"
                f"date: 2026-01-01\nstatus: archived\nload_bearing: false\n"
                f"canon_refs: []\nconflicts_with: []\n{extra}ai_assisted: false\n"
                f"---\n\n{BODY}\n")

    def referrer() -> str:
        return entry_text("a-node", "canon_refs:\n  - b-node\n")

    for label, extra, want in [
        ("字段缺", "", "CA405"),
        ("显式 null", "superseded_by: null\n", "CA405"),
        # 承接者必须**真的在库里**：一个指向不存在条目的 superseded_by 不是承接者
        # （它自己已经撞上 CA401/CA405），不能拿它把 CA402 的迁移指引变成指向幽灵。
        ("真有承接者", "superseded_by: c-node\n", "CA402"),
        # 坏值不是承接者：判据是「承接者真的存在、且不是自己」，不是「字段非 null」。
        # 以前只有前三个用例，「`sb is not None` 就放行」这个变异照样全绿。
        ("坏值（数字）", "superseded_by: 42\n", "CA405"),
        ("指向不存在的条目", "superseded_by: ghost-node\n", "CA405"),
        ("指向自己", "superseded_by: b-node\n", "CA405"),
    ]:
        with tempfile.TemporaryDirectory() as td:
            world = {"a-node": referrer(), "b-node": archived(extra)}
            if "c-node" in extra:
                world["c-node"] = entry_text("c-node", "")
            root = make_world(Path(td), world)
            rc, out, err = run([root])
            assert not err, f"{label} 把 traceback 写到了 stderr：{err!r}"
            assert want in out, f"{label}：期望 {want}\n{out}"
            assert "None" not in out, f"{label}：报告里印出了 Python 的 None\n{out}"
            if want == "CA402":
                assert "CA405" not in out, f"{label}：有承接者时不该报 CA405\n{out}"


def check_write_path_refuses_to_clobber():
    """写入路径的三条静默覆盖必须变成响亮的拒绝。

    评审实测：`new` 撞同路径的他人文件会静默覆盖（rc=0 且打印「已建卡」）、
    `init` 无条件吃掉既有 `.git/hooks/pre-commit`（无备份）、`link` 只按
    `depends_on:` 具名字段去重（边写在规范形 `relations:` 里时会重复插入）。
    三条都不是"判定"问题，是**数据丢失**问题，所以钉在存储层测试里。
    """
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0

        # (1) new 撞路：文件里的 id 与请求的 id 不同，索引查不到，但路已被占
        squatted = world / "entries" / "locations" / "foo.md"
        squatted.parent.mkdir(parents=True, exist_ok=True)
        squatted.write_text("---\nid: bar\ntitle: 手写的\n---\n原内容\n", encoding="utf-8")
        rc, out, err = run(["new", "location", "新建", "--id", "foo", "--root", str(world)])
        assert rc == 1, f"撞路必须拒绝（rc=1），实际 rc={rc}\n{out}\n{err}"
        assert "已存在" in err, err
        assert "手写的" in squatted.read_text(encoding="utf-8"), "原有文件被吃掉了"

        # (2) init 撞钩子：覆盖前必须留备份
        world.joinpath(".git", "hooks").mkdir(parents=True, exist_ok=True)
        hook = world / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho SENTINEL\n", encoding="utf-8")
        assert store.cmd_init(world, exe="canonlint") == 0
        backup = world / ".git" / "hooks" / "pre-commit.bak"
        assert backup.exists() and "SENTINEL" in backup.read_text(encoding="utf-8"), \
            "覆盖既有 pre-commit 钩子却没留备份"

        # (3) link 按规范化后的边去重：边已经写在规范形 relations 里
        for eid, extra in (("a-node", "relations:\n  - type: depends_on\n"
                                       "    target: b-node\n    kind: fiscal\n"
                                       "    critical: true\n"),
                           ("b-node", "depends_on: []\n")):
            (world / "entries" / "factions").mkdir(parents=True, exist_ok=True)
            (world / "entries" / "factions" / f"{eid}.md").write_text(
                entry_text(eid, extra, legacy_empty=False), encoding="utf-8")
        rc, out, err = run(["link", "--kind", "fiscal", "--root", str(world), "a-node", "b-node"])
        assert rc == 0 and "边已存在" in out, f"rc={rc} out={out!r} err={err!r}"
        text = (world / "entries" / "factions" / "a-node.md").read_text(encoding="utf-8")
        assert text.count("kind: fiscal") == 1, f"同一条边被插了两次：\n{text}"


def check_write_path_preserves_the_file():
    """`link` 只许改「这一条边」——其它字节一律原样（评审 blocker 1.1 / high 2.2 / 3.1-3.3）。

    旧版是正则往 frontmatter 里插三行，于是：零缩进的块序列、`depends_on:` 写成 null、
    多行标量里出现 `depends_on:` 字样、重复键、CRLF、只读文件、符号链接、正文首行缩进，
    八种输入里有三种直接把卡写坏或把边写丢，**同时打印「已连线」**。
    """
    import os as _os
    import stat as _stat

    def card(extra: str = "depends_on: []\n", body: str = "\n    code block\nmore\n") -> str:
        return ("---\nid: a\ntitle: A\ntype: location\nauthor: t\ndate: 2026-01-01\n"
                "status: canon\nload_bearing: false\ncanon_refs: []\nconflicts_with: []\n"
                f"{extra}ai_assisted: false\n---\n{body}")

    def world(td: Path, text: str, *, raw: bytes | None = None) -> Path:
        root = td / "w"
        (root / "entries").mkdir(parents=True)
        target = root / "entries" / "a.md"
        if raw is not None:
            target.write_bytes(raw)
        else:
            target.write_text(text, encoding="utf-8")
        (root / "entries" / "b.md").write_text(card().replace("id: a", "id: b"),
                                               encoding="utf-8")
        return root

    # (1) 零缩进的块序列：插进去的必须是同一层级的合法 YAML
    with tempfile.TemporaryDirectory() as td:
        root = world(Path(td), card("depends_on:\n- id: c\n  kind: fiscal\n  critical: true\n"))
        rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert rc == 0, f"{out} {err}"
        text = (root / "entries/a.md").read_text(encoding="utf-8")
        got = store.parse_entry(root / "entries/a.md", root)
        assert not got.parse_error, f"零缩进序列被插坏了：{text}"
        assert sorted(r.target for r in got.edges_of("depends_on")) == ["b", "c"], text
        # 边真的进了图：悬空目标要能被审计看到，而不是藏在文本里。
        # （这里原来写的是 `assert any(...) or True`——恒真，一条什么都没锁的锁。
        #  评审把它点出来了：删掉被测的检查它照样绿。）
        rc, out, _ = run(["--json", str(root)])
        data = json.loads(out)
        # `--json` 给的是 findings，不是导出数据集；要验「边进没进图」，就看那条悬空
        # 目标有没有被 CA401 点名——边没进图时它一个字段都不会出现在输出里。
        assert any(f["rule"] == "CA401" and "c" in f["message"] for f in data["findings"]), \
            f"边只写进了文本、没进图：{[f['rule'] for f in data['findings']]}"

    # (2) CRLF 与正文首行缩进：一个字节都不许动
    with tempfile.TemporaryDirectory() as td:
        raw = card().replace("\n", "\r\n").encode("utf-8")
        root = world(Path(td), "", raw=raw)
        rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert rc == 0, f"{out} {err}"
        after = (root / "entries/a.md").read_bytes()
        assert b"\r\n" in after, "行尾被改成了 LF"
        assert after.count(b"\n") == after.count(b"\r\n"), "混进了裸 LF"
        assert b"    code block" in after, "正文首行的四空格缩进被吞掉了（markdown 代码块没了）"
        assert b"kind: fiscal" in after

    # (3) 重复键：拒绝写，不挑最后一个悄悄改坏
    with tempfile.TemporaryDirectory() as td:
        dup = card("depends_on: []\nz-x1: 1\ndepends_on: []\n")
        root = world(Path(td), dup)
        before = (root / "entries/a.md").read_text(encoding="utf-8")
        rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert rc == 2 and "重复字段" in err, f"rc={rc} err={err!r}"
        assert (root / "entries/a.md").read_text(encoding="utf-8") == before, "拒绝了但还是改了文件"

    # (4) 只读文件：拒绝改写，并保持只读
    with tempfile.TemporaryDirectory() as td:
        root = world(Path(td), card())
        target = root / "entries/a.md"
        _os.chmod(target, 0o444)
        try:
            rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
            assert rc == 2 and "只读" in err, f"rc={rc} err={err!r}"
            assert _stat.S_IMODE(target.stat().st_mode) == 0o444, "只读位被改掉了"
        finally:
            _os.chmod(target, 0o644)

    # (5) 符号链接：写穿到真文件，链接本身不能被换成普通文件
    with tempfile.TemporaryDirectory() as td:
        outside = Path(td) / "real.md"
        outside.write_text(card(), encoding="utf-8")
        root = world(Path(td), card())
        link = root / "entries" / "a.md"
        link.unlink()
        link.symlink_to(outside)
        rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert rc == 0, f"{out} {err}"
        assert link.is_symlink(), "符号链接被替换成了普通文件（世界外的那份成了孤儿）"
        assert "kind: fiscal" in outside.read_text(encoding="utf-8"), "边没写进真文件"

    # (6) 文件模式：0644 不能被一次 link 变成 0600
    with tempfile.TemporaryDirectory() as td:
        root = world(Path(td), card())
        target = root / "entries/a.md"
        _os.chmod(target, 0o644)
        run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert _stat.S_IMODE(target.stat().st_mode) == 0o644, "文件模式被 mkstemp 的 0600 顶掉了"

    # (7) 行内非空列表：文本手术做不了就整块重排，但必须说出来
    with tempfile.TemporaryDirectory() as td:
        root = world(Path(td), card("depends_on: []\n").replace("depends_on: []",
                                                                "depends_on: [ghost]"))
        rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert rc == 0, f"{out} {err}"
        assert "整块重排" in out, f"重排了却没说：{out!r}"
        got = store.parse_entry(root / "entries/a.md", root)
        # 已有的 `[ghost]` 是裸字符串：canonlint 口径下它本身就是 CA107（不建边），
        # 重排只负责**不丢数据**——所以断言看结构化字段，不看建出来的边。
        assert [d["id"] if isinstance(d, dict) else d
                for d in got.meta["depends_on"]] == ["ghost", "b"], \
            f"重排把已有的边弄丢了：{got.meta.get('depends_on')!r}"

    # (8) 只有规范形、完全没有 depends_on 字段：追加，不动别的写法
    with tempfile.TemporaryDirectory() as td:
        root = world(Path(td), card("").replace("depends_on: []\n", ""))
        rc, out, err = run(["link", "a", "b", "--kind", "fiscal", "--root", str(root)])
        assert rc == 0, f"{out} {err}"
        got = store.parse_entry(root / "entries/a.md", root)
        assert [r.target for r in got.edges_of("depends_on")] == ["b"]


def check_write_path_verifies_before_trusting_itself():
    """写完自检不是装饰：插入结果与预期不一致时，必须退回重排或拒绝，**不许**写盘。

    这条锁防的是「守卫存在但没有锁」——把 `_verify` 改成恒真，其它写入测试全绿，因为
    它们构造的都是正常插入。这里让最小插入路径故意插错一条边（把 target 换成别人），
    正确实现会发现自检不过、退回整块重排（结构一定对）；没有自检的实现会把错的边写下去。
    """
    import store.write as write_mod
    original = write_mod._insert_dep

    def saboteur(fm_text, dep, nl):
        wrong = dict(dep, id="b-node" if dep["id"] != "b-node" else "c-node")
        out = original(fm_text, wrong, nl)
        return out

    with tempfile.TemporaryDirectory() as td:
        root = make_world(Path(td), {"a-node": entry_text("a-node"),
                                     "b-node": entry_text("b-node"),
                                     "c-node": entry_text("c-node")})
        write_mod._insert_dep = saboteur
        try:
            rc, out, err = run(["link", "a-node", "b-node", "--kind", "fiscal",
                                "--root", str(root)])
        finally:
            write_mod._insert_dep = original
        assert rc == 0, f"自检不过应当退回重排而不是失败：rc={rc} {out} {err}"
        got = store.parse_entry(root / "entries/a-node.md", root)
        targets = [r.target for r in got.edges_of("depends_on")]
        assert targets == ["b-node"], f"插错的边被写下去了：{targets}（应当发现自检不过）"
    return


def check_world_transaction_is_reentrant_and_guarded():
    """#11：世界事务锁可重入；回滚/删除前校验文件仍是自己写下的内容。"""
    import store
    from store import write as store_write
    failures = 0
    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        root.mkdir()
        # 可重入：外层事务里再开一层不能自己锁死
        with store.world_transaction(root):
            with store.world_transaction(root):
                pass
        # 串行化：A 持有事务时，B 线程进不来
        released = threading.Event()
        entered = threading.Event()

        def holder():
            with store.world_transaction(root):
                entered.set()
                released.wait(timeout=2)

        def waiter():
            if not entered.wait(timeout=2):
                return
            with store.world_transaction(root):
                order.append("b")

        order: list[str] = []
        th1 = threading.Thread(target=holder)
        th2 = threading.Thread(target=waiter)
        th1.start(); th2.start()
        time.sleep(0.15)
        if order:
            failures += 1
            print("FAIL 事务锁没有串行化：B 在 A 释放前就进来了")
        released.set()
        th1.join(timeout=3); th2.join(timeout=3)
        if order != ["b"]:
            failures += 1
            print(f"FAIL 事务锁释放后 B 没进来：{order}")
        # 回滚守卫：内容被第三方改过 → 不覆盖
        path = root / "entries" / "a.md"
        path.parent.mkdir()
        path.write_text("v2", encoding="utf-8")
        if store_write.restore_if_unchanged(path, b"v2", b"v1"):
            if path.read_text(encoding="utf-8") != "v1":
                failures += 1
                print("FAIL restore_if_unchanged 没恢复旧字节")
        path.write_text("v3", encoding="utf-8")
        if store_write.restore_if_unchanged(path, b"v2", b"v1"):
            failures += 1
            print("FAIL 第三方改过的文件被 restore_if_unchanged 覆盖了")
        # 删除守卫
        path.write_text("v2", encoding="utf-8")
        if store_write.unlink_if_unchanged(path, b"v3"):
            failures += 1
            print("FAIL 内容不符时 unlink_if_unchanged 仍删了文件")
        if not store_write.unlink_if_unchanged(path, b"v2"):
            failures += 1
            print("FAIL 内容相符时 unlink_if_unchanged 没删")
    if not failures:
        print("PASS 世界事务锁可重入/串行化，回滚删除前校验内容（#11）")
    return failures


def check_status_transitions_are_guarded():
    """#51：§3.2 迁移在写路径有门——跳级/降格/未声明快速通道都拒绝且磁盘不变。"""
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        assert store.cmd_new(world, "location", "灰港", "grey-harbor",
                             layer_choices=()).code == 0
        path = world / "entries/locations/grey-harbor.md"
        before = path.read_bytes()

        def attempt(target: str):
            return store.set_fields(world, "grey-harbor", {"status": target})

        for target in ("canon", "archived"):
            out = attempt(target)
            assert out.code == 2, f"draft → {target} 应拒绝：{out.code} {out.message}"
            assert "不许跳级" in out.message and "trial" in out.message, out.message
            assert path.read_bytes() == before, f"draft → {target} 被拒后磁盘被改了"
        assert attempt("trial").code == 0
        assert attempt("canon").code == 0
        out = attempt("trial")
        assert out.code == 2 and "trial" in out.message and "archived" in out.message, out.message
        assert attempt("archived").code == 0
        out = attempt("canon")
        assert out.code == 2 and "CONSTITUTION.md" in out.message, out.message
        # 卡片自我授权不再算数；字段本身仍可写，但迁移门不认它。
        assert store.set_fields(world, "grey-harbor", {"x-fast-lane": True}).code == 0
        before_denied = path.read_bytes()
        assert attempt("canon").code == 2, "卡片自证 x-fast-lane 不该放行"
        assert path.read_bytes() == before_denied

        constitution = world / "CONSTITUTION.md"
        for text in ("## 治理程序\n- fast-lane: false\n",
                     "## 治理程序\n# - fast-lane: true\n",
                     "## 其他\n- fast-lane: true\n"):
            constitution.write_text(text, encoding="utf-8")
            assert attempt("canon").code == 2, f"非精确宪章声明不该放行：{text!r}"
        constitution.write_text("## 治理程序\n- fast-lane: true\n", encoding="utf-8")
        assert attempt("canon").code == 0


def check_new_writes_yaml_not_string_splicing():
    """`new` 把标题拼进 YAML 时必须转义：`#`、`:`、`[]` 都不能让卡变坏（评审 blocker 1.2）。"""
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        for eid, title in (("t-hash", "灰港 # 北门"), ("t-colon", "名字: 有冒号"),
                           ("t-flow", "a [b] {c}"), ("t-quote", "他说\"走\"")):
            rc, out, err = run(["new", "location", title, "--id", eid, "--root", str(world)])
            assert rc == 0, f"{title!r}: {out} {err}"
            got = store.parse_entry(world / "entries/locations" / f"{eid}.md", world)
            assert not got.parse_error, f"{title!r} 产出了一张坏卡：{got.parse_error}"
            assert got.meta["title"] == title, f"{title!r} 被静默截断成 {got.meta['title']!r}"


def check_broken_yaml_is_a_finding_not_a_traceback():
    """坏 YAML 必须变成一条发现，而不是 traceback（评审 high 2.1 / blocker：重复键）。

    深嵌套让 PyYAML 递归爆栈（`RecursionError` 不是 `YAMLError`），一张卡就能把整场审计
    打成 traceback。重复键则是**反向**的静默：PyYAML last-wins 且不报，写在前面的那一族
    边等于没写，所有规则都看不见。
    """
    with tempfile.TemporaryDirectory() as td:
        deep = "---\nid: deep\ntitle: D\ntype: location\nfigures: " + "[" * 500 + "]" * 500 + \
               "\n---\n\n正文\n"
        world = Path(td) / "w"
        (world / "entries").mkdir(parents=True)
        (world / "entries/deep.md").write_text(deep, encoding="utf-8")
        rc, out, err = run(["--json", str(world)])
        assert "Traceback" not in err, f"深嵌套把审计打成 traceback：\n{err}"
        assert rc == 1, f"坏卡应当让审计失败（rc=1），实际 rc={rc}"
        assert "CA100" in out and "嵌套过深" in out, out
        # new / link 也要能给出一句话的结论，而不是崩掉（它们都要先扫全库）
        assert store.cmd_new(world, "location", "新卡", "new-card", None,
                             layer_choices=canonlint.LAYERS).code in (0, 1, 2)

    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        (world / "entries").mkdir(parents=True)
        (world / "entries/dup.md").write_text(
            entry_text("dup") .replace("canon_refs: []\n",
                                       "canon_refs: []\ndepends_on: []\nz-x: 1\n"
                                       "depends_on:\n  - id: nope\n    kind: fiscal\n"
                                       "    critical: true\n"), encoding="utf-8")
        rc, out, err = run(["--json", str(world)])
        assert "CA112" in out, f"重复键没被报出来：{out}"
        assert rc == 1, f"重复键是 error，应当 rc=1，实际 {rc}"


def check_both_engines_share_one_parser():
    """两个引擎的读卡代码**只有一份**：`store/parse.py`。

    这条锁防的是「再抄一份」。报告里修过的那类缺陷就长在这个缝里：读契约词表的逻辑
    原先在 store 与 classlint 各有一份实现，拼法归一化只要有一份漏了，同一条边在两个
    引擎里就成了两个名字。所以结构、行为两头都锁：

      * 结构：classlint 不再自己定义 id 语法 / frontmatter 切分 / 词表归一化；
      * 行为：同一段字节喂给两个引擎的 parse_entry，读出来必须一模一样。
    """
    import importlib.util  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(
        "classlint_engine_for_merge_check", ROOT / "classlint" / "classlint.py")
    engine = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = engine  # dataclass 需要能在 sys.modules 里找到自己
    spec.loader.exec_module(engine)

    tree = ast.parse((ROOT / "classlint" / "classlint.py").read_text(encoding="utf-8"))

    def from_shared(node) -> bool:
        return (isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name)
                and node.value.id == "shared")

    offenders: list[str] = [f"{n.func.value.id}.compile(...)"
                            for n in ast.walk(tree)
                            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                            and n.func.attr == "compile"
                            and isinstance(n.func.value, ast.Name)]
    # 这些名字只许从 shared 转发，不许在 classlint 里现做一份
    shared_names = {"ID_RE", "FRONTMATTER_RE", "SCHEMA_PATH", "SCHEMA_NAME",
                    "RELATION_VOCABULARY", "ALL_RELATION_NAMES", "CONTRACT_ATTESTED",
                    "RELATION_CANONICAL", "CANONICAL_RELATION_ITEMS"}

    # 逐**名字节点**判，不逐语句形态判。上一版只认 `Assign` / `AnnAssign` 两种语句，
    # 于是下面九种写法全都能再抄一份词表而锁不响（评审 2.4 逐个列出来的）：
    # 三元组解包、海象、for 目标、AugAssign、改名函数、getattr(re,'compile')、
    # 星号解包、with-as、以及「叫 _my_variants 的另一个函数」。
    # 判法：收集**所有** `ast.Name`；每个禁用名的出现都必须恰好是那一处转发
    # （`X = shared.X` 的赋值目标），其余一律算违规——解包/海象/for/with/星号的目标
    # 在 AST 里也是 Name，绕不过去。改名函数由下面的行为锁负责（结构锁不管命名）。
    allowed_targets: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for t in targets:
                if (isinstance(t, ast.Name) and t.id in shared_names
                        and from_shared(node.value)):
                    allowed_targets.add(id(t))
    for node in ast.walk(tree):
        # 只看**绑定**（Store/Del）：读取 `set(ALL_RELATION_NAMES)` 是正当用法，它读到的
        # 就是那一处转发出来的对象；能被篡改的只有重新绑定。
        if (isinstance(node, ast.Name) and node.id in shared_names
                and not isinstance(node.ctx, ast.Load)
                and id(node) not in allowed_targets):
            offenders.append(f"{node.id}（第 {getattr(node, 'lineno', '?')} 行）")
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                and node.name in shared_names:
            offenders.append(f"def {node.name}")
        if isinstance(node, (ast.Global, ast.Nonlocal)):
            offenders += [n for n in node.names if n in shared_names]

    # `getattr(x, "compile")` 是绕开 `re.compile` 的正规路子；`import re` 本身就不许再有。
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id == "getattr":
            if len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) \
                    and node.args[1].value == "compile":
                offenders.append("getattr(..., 'compile')")

    # 导入白名单：读卡需要的模块 store/parse.py 已经提供了，classlint 不该再拉解析器
    # 依赖（`re` / `yaml` 尤其——它们正是「再抄一份」的原料）。多进来一个就得解释。
    allowed_imports = {"__future__", "argparse", "json", "subprocess", "sys", "tempfile",
                       "unicodedata", "dataclasses", "functools", "pathlib", "yaml", "store",
                       "judges"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] not in allowed_imports:
                    offenders.append(f"import {alias.name}")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module.split(".")[0] not in allowed_imports:
                offenders.append(f"from {node.module} import ...")
    assert not offenders, (
        "classlint 又抄了一份读卡实现（应改成从 store/parse.py 转发）：" + "、".join(sorted(set(offenders))))

    # 两边拿到的是同一个模块对象，不是「长得一样的两个」
    assert engine.shared is store.parse, "classlint 用的不是 store/parse.py"
    assert engine.ID_RE is store.ID_RE, "两边的 id 语法不是同一个"

    # 行为锁：同一段字节，两个引擎读出来必须一模一样
    samples = {
        "正常.md": "---\nid: a\nx: 1\n---\n正文\n",
        "带BOM.md": "\ufeff---\nid: b\n---\n正文\n",
        "没头.md": "只有正文\n",
        "坏YAML.md": "---\nid: [没闭合\n---\n正文\n",
        "不是映射.md": "---\n- 1\n- 2\n---\n正文\n",
    }
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for name, text in samples.items():
            path = tmp / name
            path.write_text(text, encoding="utf-8")
            theirs = store.parse_entry(path, tmp)
            ours = engine.parse_entry(path, tmp)
            pair = ((theirs.rel, theirs.meta, theirs.body, theirs.parse_error),
                    (ours.rel, ours.meta, ours.body, ours.parse_error))
            assert pair[0] == pair[1], f"{name}：两个引擎读出不同的条目\n  store={pair[0]}\n  classlint={pair[1]}"

    # 行为锁：**全集**，不是抽样。样本集不写死，而是从契约与拼法生成器现推：
    # 每个规范名 + 它的每一种登记拼法 + 每种机械变体（大小写/下划线/连字符/去分隔符/
    # 丢一个字母/多一个字母/换成别的分隔符）+ 契约认证的全部 accept 项 + 认不出来的
    # 自定义名与 x- 名。少一个样本就等于给「另一份实现」留一个没被比对的角落。
    variants: set[str] = set(store.RELATION_VOCABULARY)
    for name in store.RELATION_VOCABULARY:
        variants.add(name)
        variants |= set(store.parse.shape_variants(name))
    variants |= set(store.parse.ALL_RELATION_NAMES)
    variants |= {"Owes", "OWES", "depends-on", "depends_on", "dependsOn",
                 "canon-ref", "canonrefs", "canon_ref", "deriveslegitimacyfrom",
                 "derives-legitimacy-from", "derives_legitimacy_from",
                 "extract", "extractss", "extract_", "control", "controlls",
                 "depends-onn", "depend_on", "controlss", "canon_ref", "extractss",
                 "legitimacy_from", "legitimacyfrom", "legitimate_from",
                 "zzz-not-a-relation", "x-mine", "owns2", "onws", "wons", ""}
    for name in store.RELATION_VOCABULARY:
        for drop in range(len(name)):
            variants.add(name[:drop] + name[drop + 1:])
    for v in sorted(variants):
        assert engine.canonical_rel(v) == store.canonical_relation_name(v), (
            f"拼法 {v!r} 在两个引擎里归一成了不同的名字："
            f"{engine.canonical_rel(v)!r} vs {store.canonical_relation_name(v)!r}")

    # 行为锁：每一���拼法建出来的边，两个引擎也必须逐字相同（归一化对了但建边分叉时，
    # 上面那条比的是名字、比不到边——评审 2.4 里那个「另抄一份把 legitimacy_from 悄悄
    # 归一成 derives_legitimacy_from」的变体正是从这条缝钻过去的）。
    def edge_view(meta, cls):
        raw = store.model.RawEntry(Path("s.md"), "s.md", meta, "", None)
        return [(e.type, e.target, tuple(sorted(e.attrs.items())))
                for e in raw.as_entry(cls).relations]

    for v in sorted(variants):
        item = {"type": v, "target": "a-node"}
        # depends_on 是契约登记的那一处口径差（canonlint 要求注解给全、classlint 不要求）。
        # 这里要锁的是**归一化与建边是否分叉**，不是口径差本身，所以把注解给全，
        # 让两边都建这条边；口径差由下面那条图锁单独管。
        if store.parse.judged_relation_name(v) == "depends_on":
            item |= {"kind": "fiscal", "critical": True}
        meta = {"relations": [item]}
        edges_c = edge_view(meta, store.model.Entry)
        edges_l = edge_view(meta, engine.Entry)
        assert edges_c == edges_l, (
            f"拼法 {v!r} 两边建出的边不同：canonlint={edges_c} classlint={edges_l}")


def check_vocab_defined_once():
    """CA 词表与阈值只有一份定义：`judges/ca/vocab.py`。

    评审 docs/评审过程/代码评审报告-架构.md §4.2：这些协议常量原先在 canonlint.py（legacy）
    与 judges/ca/*（registry）各抄一份字面量，双跑只在夹具恰好踩到时才抓得住漂移。
    现在两边都从 vocab 转发，这里把「只许 Load、不许再绑定」钉死。名字集合从
    vocab.py 现推，以后往 vocab 里加常量会自动纳入这把锁，不用手动同步清单。
    """
    vocab_tree = ast.parse((ROOT / "judges" / "ca" / "vocab.py").read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in vocab_tree.body:
        if isinstance(node, ast.Assign):
            names.update(t.id for t in node.targets if isinstance(t, ast.Name))
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            names.add(node.target.id)
    assert names, "judges/ca/vocab.py 里没扫到任何词表常量"

    offenders: list[str] = []
    files = [ROOT / "canonlint.py", *sorted((ROOT / "judges" / "ca").glob("*.py"))]
    for path in files:
        if path.name == "vocab.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if (isinstance(node, ast.Name) and node.id in names
                    and not isinstance(node.ctx, ast.Load)):
                offenders.append(f"{path.name}: {node.id}（第 {node.lineno} 行重新绑定）")
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) \
                    and node.name in names:
                offenders.append(f"{path.name}: def {node.name}")
            if isinstance(node, (ast.Global, ast.Nonlocal)):
                offenders += [n for n in node.names if n in names]
    assert not offenders, (
        "词表常量在 judges/ca/vocab.py 之外被重新绑定（应改为从 vocab 转发）："
        + "、".join(sorted(set(offenders))))

    # 行为锁：canonlint 转发到的必须就是 vocab 里那个对象，不是「长得一样的两个」
    import canonlint  # noqa: PLC0415
    from judges.ca import vocab  # noqa: PLC0415
    for name in sorted(names):
        assert getattr(canonlint, name) is getattr(vocab, name), \
            f"canonlint.{name} 不是 judges/ca/vocab.py 里的同一个对象"


def check_both_engines_build_the_same_graph():
    """同一份 frontmatter，两个引擎必须建出**同一张边图**、报出**同一批形状问题**。

    这是 CONTRIBUTING §7「同一份数据同一份判定」的机器版本：读卡合并之后，剩下的分歧只
    允许有一处，而且必须是契约 `x-stricter-than-contract` 第一条自己登记的那处——
    `depends_on` 的项 canonlint 要求对象式且 `kind`/`critical` 给全（CA107），classlint
    的协议 §2.2 把二者降为可选。例外**只许长这样**：多出来的报错必须是 `depends_on[i]`
    的「必须是对象」或「缺字段 kind/critical」，多出来的边必须正好是那几个目标。

    以前这条缝两边各有一份建边代码（约 90 行），于是契约声明合法的 `stance`/`what` 在
    classlint 里变成硬错误、整条边消失，`depends_on + kind: legitimacy` 的搬家只在一边
    执行。这份表就是这么攒出来的：每一种拼法、每一种坏形状都两边跑一遍。
    """
    import importlib.util  # noqa: PLC0415
    from collections import Counter  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location(
        "classlint_engine_for_graph_check", ROOT / "classlint" / "classlint.py")
    engine = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = engine
    spec.loader.exec_module(engine)

    def build(meta, cls):
        raw = store.model.RawEntry(Path("synthetic.md"), "synthetic.md", meta, BODY, None)
        entry = raw.as_entry(cls)
        # 取值可能是 list（例如坏掉的 stance）：repr 之后才能进 Counter
        edges = [(e.type, e.target, tuple(sorted((k, repr(v)) for k, v in e.attrs.items())))
                 for e in entry.relations]
        return edges, Counter(e.msg for e in entry.relation_shape_errors)

    # 契约登记的那处口径差：允许 canonlint 多报的，只有这些词
    # 措辞在两种写法里不同（具名字段「缺字段 kind」/ 规范形「缺必填字段 kind（§5.4）」），
    # 所以只钉「说的是 depends_on + 这两件事之一」。
    DECLARED = ("必须是对象", "`kind`", "`critical`")

    def annotation_free_targets(meta):
        """这份 frontmatter 里「canonlint 建不出边、classlint 建得出」的 depends_on 目标。"""
        raw = meta.get("depends_on")
        out = set()
        if isinstance(raw, list):
            for item in raw:
                if isinstance(item, str):
                    out.add(item)
                elif isinstance(item, dict) and isinstance(item.get("id"), str) \
                        and not {"kind", "critical"} <= set(item):
                    out.add(item["id"])
        for item in meta.get("relations") or []:
            if (isinstance(item, dict)
                    and store.canonical_relation_name(str(item.get("type") or "")) == "depends_on"
                    and isinstance(item.get("target"), str)
                    and not {"kind", "critical"} <= set(item)):
                out.add(item["target"])
        return out

    shapes = {
        "契约声明的注解（stance/what/note）":
            {"conflicts_with": [{"id": "a-node", "stance": "heretic"}],
             "exchanges_with": [{"id": "a-node", "what": "谷物"}],
             "extracts": [{"id": "a-node", "what": "利息"}]},
        "三种老字段的简式字符串": {"canon_refs": ["a-node"],
                                  "conflicts_with": ["a-node"],
                                  "depends_on": [{"id": "a-node", "kind": "fiscal",
                                                  "critical": True}]},
        "契约自己声明的每一种拼法":
            {"canon-ref": ["a-node"], "conflicts-with": ["a-node"],
             "exchanges-with": [{"id": "a-node", "what": "谷物"}]},
        "规范形的每一种关系":
            {"relations": [{"type": "canon_refs", "target": "a-node"},
                           {"type": "conflicts_with", "target": "a-node",
                            "stance": "official"},
                           {"type": "exchanges_with", "target": "a-node", "what": "谷物"},
                           {"type": "depends_on", "target": "a-node", "kind": "fiscal",
                            "critical": True, "note": "注解"}]},
        "两处口径差：缺 kind、裸字符串":
            {"depends_on": [{"id": "a-node", "critical": True}, "b-node"]},
        "口径差在规范形里":
            {"relations": [{"type": "depends_on", "target": "a-node"}]},
        "口径差 + 另一条边（边集差只许是那一条）":
            {"depends_on": [{"id": "a-node", "critical": False}],
             "owes": ["b-node"]},
        "旧写法的搬家（kind: legitimacy）":
            {"depends_on": [{"id": "a-node", "kind": "legitimacy", "critical": True}]},
        "搬家的规范形写法":
            {"relations": [{"type": "depends_on", "target": "a-node",
                            "kind": "legitimacy", "critical": True}]},
        "坏 id 的对象式": {"owns": [{"id": "Bad Id"}]},
        "未声明的注解（具名字段与规范形）":
            {"controls": [{"id": "a-node", "zzz": 1}],
             "relations": [{"type": "coerces", "target": "a-node", "zzz": 1}]},
        "取值坏掉（stance 写成列表）":
            {"conflicts_with": [{"id": "a-node", "stance": ["official"]}]},
        "未知关系名原样保留":
            {"relations": [{"type": "zzz-not-a-relation", "target": "a-node"}]},
        "缺 type / 缺 target":
            {"relations": [{"target": "a-node"}, {"type": "owes"}]},
        "重复边":
            {"relations": [{"type": "owes", "target": "a-node"},
                           {"type": "owes", "target": "a-node"}]},
        "坏容器": {"depends_on": "a-node", "canon_refs": {"a": 1}},
        "x- 泄压阀两边都放行":
            {"controls": [{"id": "a-node", "x-note": "扩展"}],
             "relations": [{"type": "coerces", "target": "a-node", "x-note": "扩展"}]},
    }

    for label, raw_meta in shapes.items():
        meta = {k: v for k, v in raw_meta.items() if v is not None}
        edges_c, msgs_c = build(meta, store.model.Entry)
        edges_l, msgs_l = build(meta, engine.Entry)

        extra_msgs = msgs_c - msgs_l
        missing_msgs = msgs_l - msgs_c
        assert not missing_msgs, (
            f"{label}：classlint 报了 canonlint 不报的形状问题——"
            f"这不在契约登记的口径差里：{dict(missing_msgs)}")
        for msg, count in extra_msgs.items():
            assert "depends_on" in msg and any(d in msg for d in DECLARED), (
                f"{label}：canonlint 多报了一条不在契约登记口径差里的问题（{count} 条）：{msg!r}")

        allowed = annotation_free_targets(meta)
        if not allowed:
            assert edges_c == edges_l, (
                f"{label}：这份 frontmatter 不涉及 depends_on 口径差，两个引擎的边图必须"
                f"逐条（含顺序）相同\n  canonlint={edges_c}\n  classlint={edges_l}")
            continue
        only_c = Counter(edges_c) - Counter(edges_l)
        only_l = Counter(edges_l) - Counter(edges_c)
        assert not only_c, f"{label}：canonlint 建了 classlint 建不出的边：{dict(only_c)}"
        for (type_, target, _attrs), count in only_l.items():
            assert type_ == "depends_on" and target in allowed, (
                f"{label}：classlint 多建了不在口径差里的边（{count} 条）："
                f"{type_} → {target}（口径差目标：{sorted(allowed)}）")


def check_new_writes_event_cards():
    """事件卡与断言字段进写入路径（人机交互 Phase 0）：`canonlint event` 一行记账。

    社员不写 YAML：`canonlint event transfer --by a --to b --object c --when ...`
    就该产出一张合法事件卡；`new` 也要能带 owns/custody_of/member_of 断言。
    引用的 id 存在时，审计必须全绿。
    """
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        for eid in ("anna", "bob", "sword-x"):
            rc, out, err = run(["new", "item" if eid == "sword-x" else "character",
                                eid, "--id", eid, "--root", str(world)])
            assert rc == 0, f"{eid}: {out} {err}"
        rc, out, err = run(["new", "faction", "守夜人", "--id", "night-watch",
                            "--root", str(world)])
        assert rc == 0, f"night-watch: {out} {err}"
        # 断言字段：new --owns/--member-of/--custody-of（steward 是流水推出的最终持有者，对账一致）
        rc, out, err = run(["new", "character", "管家", "--id", "steward",
                            "--owns", "sword-x", "--member-of", "night-watch",
                            "--custody-of", "sword-x", "--root", str(world)])
        assert rc == 0, f"new --owns 失败：{out} {err}"
        got = store.parse_entry(world / "entries/characters/steward.md", world)
        assert got.meta["owns"] == ["sword-x"]
        assert got.meta["member_of"] == ["night-watch"]
        assert got.meta["custody_of"] == ["sword-x"]
        # 造物事件：本世界内 create 过的客体，第一笔转手不要求来源在断言里（协议 1.15）
        rc, out, err = run(["event", "create", "铸剑", "--id", "ev-0",
                            "--object", "sword-x",
                            "--when", "元年", "--when-sort", "0", "--root", str(world)])
        assert rc == 0, f"event create 失败：{out} {err}"
        rc, out, err = run(["event", "transfer", "剑易手", "--id", "ev-1",
                            "--by", "anna", "bob", "--to", "steward", "--object", "sword-x",
                            "--when", "元年", "--when-sort", "1", "--root", str(world)])
        assert rc == 0, f"event 命令失败：{out} {err}"
        # 1.4 事件优先（CA721）：建的实体卡都要编进事件——bob 已在 ev-1 的 by 里，
        # night-watch 由一笔 join 入账（steward 的 member_of 断言与流水对账一致）
        rc, out, err = run(["event", "join", "管家入职", "--id", "ev-join",
                            "--by", "steward", "--to", "night-watch",
                            "--when", "二年", "--when-sort", "2", "--root", str(world)])
        assert rc == 0, f"event join 失败：{out} {err}"
        got = store.parse_entry(world / "entries/events/ev-1.md", world)
        assert not got.parse_error, got.parse_error
        assert got.meta["type"] == "event" and got.meta["event_kind"] == "transfer"
        assert got.meta["when"] == "元年" and got.meta["when_sort"] == 1
        assert got.meta["by"] == ["anna", "bob"] and got.meta["to"] == ["steward"]
        assert got.meta["object"] == ["sword-x"]
        # 审计全绿（事件腿与断言指向的卡都存在，断言与流水一致）
        rc, out, err = run(["--strict", str(world)])
        assert rc == 0, f"写入路径产出的世界应当 --strict 全绿：\n{out}"
        # 坏 kind 是用法错误，不是崩
        rc, out, err = run(["event", "explode", "--id", "ev-2", "--root", str(world)])
        assert rc == 2, f"坏 event_kind 应当 exit 2，实际 {rc}：{out} {err}"


def check_set_fields_does_line_level_updates():
    """set_fields（人机交互 Phase 3）：行级最小改动 + 写完自检 + 拒绝写坏。

    升格/降级按钮的存储底座：改 status/superseded_by 只动那一行；
    重复键的卡拒绝改（YAML last-wins，改了等于没改）；非标量值拒绝。
    """
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        rc, out, err = run(["new", "location", "灰港", "--id", "grey-harbor",
                            "--root", str(world)])
        assert rc == 0, f"{out} {err}"
        path = world / "entries/locations/grey-harbor.md"
        before = path.read_text(encoding="utf-8")
        out = store.set_fields(world, "grey-harbor", {"status": "trial"})
        assert out.code == 0, out.message
        got = store.parse_entry(path, world)
        assert got.meta["status"] == "trial"
        # 最小改动：除了 status 那一行，一个字节不动
        after = path.read_text(encoding="utf-8")
        assert after.replace("status: trial", "status: draft") == before
        # superseded_by 原来就有（null）→ 整行替换；写坏值也要过自检
        out = store.set_fields(world, "grey-harbor",
                               {"superseded_by": "new-harbor"})
        assert out.code == 0, out.message
        assert store.parse_entry(path, world).meta["superseded_by"] == "new-harbor"
        # 不存在的条目 / 非标量值 / 坏字段名
        out = store.set_fields(world, "no-such", {"status": "trial"})
        assert out.code == 1
        out = store.set_fields(world, "grey-harbor", {"status": ["canon"]})
        assert out.code == 2
        out = store.set_fields(world, "grey-harbor", {"Bad Key": "x"})
        assert out.code == 2
        # 重复键的卡拒绝改（改了等于没改，CA112 的先修掉）
        path.write_text(before.replace("status: draft", "status: draft\nstatus: canon"),
                        encoding="utf-8")
        out = store.set_fields(world, "grey-harbor", {"status": "trial"})
        assert out.code == 2 and "重复" in out.message, out.message



def check_cmd_new_interactive_false_never_asks():
    """HTTP 写入路径（interactive=False）绝不能读 stdin：服务器可能是终端起的。

    锁的是 B1：`_ask` 在 TTY 上会 `input()`，serve 的请求线程一旦走到那里就挂在
    「承重墙条目？[y/N]:」，浏览器超时。这里把 `_ask` 换成一碰就炸的哨兵。
    """
    from store import write as write_mod
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        old = write_mod._ask

        def boom(*_a, **_k):
            raise AssertionError("interactive=False 的写路径读了 stdin")

        write_mod._ask = boom
        fake_stdin = type("FakeTTY", (), {"isatty": lambda self: True})()
        real_stdin = sys.stdin
        try:
            sys.stdin = fake_stdin  # 模拟「服务器从终端启动」：isatty() 为真
            outcome = store.cmd_new(world, "location", "灰港新港", None,
                                    author=None, fields={},
                                    layer_choices=canonlint.LAYERS,
                                    interactive=False)
        finally:
            sys.stdin = real_stdin
            write_mod._ask = old
        assert outcome.code == 0, f"interactive=False 建卡失败 rc={outcome.code}"
        assert outcome.entry_id == "location-1", f"自动起名不对：{outcome.entry_id}"
        assert Path(outcome.path).is_file(), "建卡成功却没文件"


def _standalone_copy(tmp: Path) -> Path:
    """拷一份「只拷了 store/ 与 judges/」的独立运行环境（不含世界契约）。

    /tmp 在 CI 与本地都是干净的临时目录；每处调用都在**同一次** bash/进程里完成，
    不依赖跨进程可见的临时文件。
    """
    root = tmp / "standalone"
    root.mkdir()
    for pkg in ("store", "judges"):
        shutil.copytree(ROOT / pkg, root / pkg)
    for name in ("canonlint.py", "ledger.py"):
        shutil.copy2(ROOT / name, root / name)
    shutil.copytree(ROOT / "tests" / "world-arrakis", root / "world")
    return root


def _env_without_compat() -> dict:
    return {k: v for k, v in os.environ.items() if k != "WGP_COMPAT_VOCAB"}


def _run_standalone(root: Path, *args: str, compat: bool = False):
    env = _env_without_compat()
    if compat:
        env["WGP_COMPAT_VOCAB"] = "1"
    return subprocess.run([sys.executable, "canonlint.py", *args], cwd=str(root),
                          capture_output=True, text=True, env=env)


def check_contract_reading_is_strict_in_repo():
    """仓库里的契约是「存在且合格」：来源、版本、指纹都对，词表不是内置兜底。"""
    status = store.contract_status()
    raw = (ROOT / "world.schema.json").read_bytes()
    assert status["source"] == "contract", f"契约来源不对：{status}"
    assert status["degraded"] is False, f"仓库内不应进入兼容模式：{status}"
    assert status["path"] == str(ROOT / "world.schema.json"), f"契约路径不对：{status}"
    assert status["version"] == canonlint.CONTRACT_VERSION,         f"契约版本 {status['version']} 与代码 CONTRACT_VERSION={canonlint.CONTRACT_VERSION} 不一致"
    assert status["fingerprint"] == hashlib.sha256(raw).hexdigest()[:16],         f"契约指纹不对：{status['fingerprint']}"
    want = json.loads(raw)["x-relation-vocabulary"]["names"]
    assert len(store.RELATION_VOCABULARY) == len(want),         f"词表条数 {len(store.RELATION_VOCABULARY)} 与契约 {len(want)} 不一致"


def check_contract_failures_are_loud():
    """契约缺失/损坏/缺键/类型错：分别明确非零退出；兼容模式必须显式且带标记。

    以前这四种情况都退回内置词表、输出一份看似正常的审计——这条锁钉住 #12。
    """
    with tempfile.TemporaryDirectory() as tmp:
        root = _standalone_copy(Path(tmp))
        schema = root / "world.schema.json"

        # 1) 契约不在、没开兼容模式：拒绝运行，并告诉用户开关在哪
        p = _run_standalone(root, "world")
        assert p.returncode == 2, f"契约缺失应以退出码 2 失败，实际 {p.returncode}: {p.stderr}"
        assert "契约缺失" in p.stderr and "WGP_COMPAT_VOCAB" in p.stderr, p.stderr
        assert "Traceback" not in p.stderr, f"失败应是诊断，不是 traceback：{p.stderr}"

        # 2) 契约不在、显式兼容模式：能跑，但 CLI 与导出都带可见标记
        p = _run_standalone(root, "world", compat=True)
        assert p.returncode == 0, f"兼容模式应正常审计，实际 {p.returncode}: {p.stderr}"
        assert "兼容模式" in p.stderr and "source=builtin" in p.stderr, p.stderr
        assert "不是完整契约审计" in p.stderr, p.stderr
        p = _run_standalone(root, "export", "world", "--out", "out.json", compat=True)
        assert p.returncode == 0, p.stderr
        data = json.loads((root / "out.json").read_text(encoding="utf-8"))
        assert data.get("contract", {}).get("degraded") is True,             f"兼容模式的导出必须自证降级：{data.get('contract')}"
        assert data["contract"].get("source") == "builtin", data["contract"]

        # 3) 契约在但 JSON 损坏：即使开了兼容模式也不放行（损坏是错误，不是运行环境）
        schema.write_text("{bad", encoding="utf-8")
        for compat in (False, True):
            p = _run_standalone(root, "world", compat=compat)
            assert p.returncode == 2, f"损坏契约应以退出码 2 失败（compat={compat}）"
            assert "JSON 损坏" in p.stderr, p.stderr

        # 4) 契约在但缺必需键
        schema.write_text("{}", encoding="utf-8")
        p = _run_standalone(root, "world")
        assert p.returncode == 2 and "x-contract-version" in p.stderr, p.stderr

        # 5) 契约在但类型不对
        good = json.loads((ROOT / "world.schema.json").read_text(encoding="utf-8"))
        good["x-relation-vocabulary"]["names"]["owns"]["accept"] = "nope"
        schema.write_text(json.dumps(good), encoding="utf-8")
        p = _run_standalone(root, "world")
        assert p.returncode == 2 and "accept" in p.stderr, p.stderr


def check_compat_mode_headers_are_visible():
    """HTTP 侧也要能看出降级：正常模式不加头，兼容模式加来源/版本/指纹。"""
    import serve  # noqa: PLC0415 —— 只在需要时加载 HTTP 层

    assert serve.contract_headers() == {}, "正常模式不该有兼容模式响应头"
    h = serve.contract_headers({"source": "builtin", "degraded": True,
                                "version": None, "fingerprint": None})
    assert h.get("X-WGP-Compat") == "builtin", h
    assert h.get("X-WGP-Contract-Source") == "builtin", h
    h = serve.contract_headers({"source": "builtin", "degraded": True,
                                "version": "0.8", "fingerprint": "deadbeef"})
    assert h.get("X-WGP-Contract-Version") == "0.8", h
    assert h.get("X-WGP-Contract-Fingerprint") == "deadbeef", h


def check_judgment_policies_are_explicit():
    """#14：引擎口径是显式常量（store/policy.py），默认行为逐字节不变。"""
    from store.policy import CANONLINT_POLICY, CLASSLINT_POLICY, JudgmentPolicy
    from judges.ca.content import declares_dependencies

    assert isinstance(CANONLINT_POLICY, JudgmentPolicy)
    assert isinstance(CLASSLINT_POLICY, JudgmentPolicy)
    assert CANONLINT_POLICY.engine == "canonlint"
    assert CLASSLINT_POLICY.engine == "classlint"
    assert CANONLINT_POLICY.depends_on_requires_annotations is True
    assert CLASSLINT_POLICY.depends_on_requires_annotations is False
    assert CANONLINT_POLICY.rename_near_miss_edges is True
    assert CLASSLINT_POLICY.rename_near_miss_edges is True
    # 存储层默认值 = canonlint 口径（类属性与原行为一致）。
    assert (store.Entry.depends_on_requires_annotations
            == CANONLINT_POLICY.depends_on_requires_annotations)
    assert store.Entry.rename_near_miss_edges == CANONLINT_POLICY.rename_near_miss_edges

    with tempfile.TemporaryDirectory() as tmp:
        root = make_world(Path(tmp), {
            "plain": entry_text("plain", "load_bearing: true\n"),
            "empty-depends": entry_text("empty-depends", "load_bearing: true\ndepends_on: []\n"),
            "other-edge": entry_text(
                "other-edge",
                "load_bearing: true\nrelations:\n"
                "  - type: conflicts_with\n    target: plain\n    stance: official\n"),
            "dep-edge": entry_text(
                "dep-edge",
                "load_bearing: true\nrelations:\n"
                "  - type: depends_on\n    target: plain\n    kind: fiscal\n    critical: true\n"),
            "near-miss": entry_text(
                "near-miss",
                "load_bearing: true\nrelations:\n"
                "  - type: depend_on\n    target: plain\n"
                "    kind: fiscal\n    critical: true\n"),
        })
        assert declares_dependencies(parsed(root, "plain")) is False
        assert declares_dependencies(parsed(root, "empty-depends")) is True
        assert declares_dependencies(parsed(root, "other-edge")) is False
        assert declares_dependencies(parsed(root, "dep-edge")) is True
        # 近失换名建边是显式开关且默认开：`depend_on` 真的变成 depends_on 边。
        assert [r.target for r in parsed(root, "near-miss").edges_of("depends_on")] == ["plain"]


# ---- 10. 写盘唯一入口：写 → 审 → 红则回滚（#77） ------------------------


def _red(rule: str, entry: str, message: str):
    return canonlint.Finding(rule, "error", entry, message)


def check_commit_write_audits_and_rolls_back():
    """#77：写盘只留一个入口——写前基线、原子写、写后审计、红则回滚。"""
    from store import write as store_write

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        (root / "entries").mkdir(parents=True)
        good = entry_text("a").encode("utf-8")

        # 1) audit=None：只写不审（库调用方的旧行为）
        a = root / "entries" / "a.md"
        out = store_write.commit_write(root, a, good, created=True)
        assert out.kind == "ok" and out.code == 0, out
        assert a.read_bytes() == good, "audit=None 时应当原样落盘"

        # 2) 新建卡写后新增 error → 删掉，findings 是结构化四元组
        b = root / "entries" / "b.md"
        out = store_write.commit_write(
            root, b, entry_text("b").encode("utf-8"), created=True,
            audit=lambda _r: ([_red("CA999", "entries/b.md", "故意红")]
                              if b.exists() else []))
        assert out.kind == "audit_failed" and out.code == 1, out
        assert out.findings == (("CA999", "error", "entries/b.md", "故意红"),), out
        assert not b.exists(), "红了的卡没删掉"

        # 3) 基线里的旧 error 不算本次的账
        c = root / "entries" / "c.md"
        out = store_write.commit_write(
            root, c, entry_text("c").encode("utf-8"), created=True,
            audit=lambda _r: [_red("CA001", "entries/a.md", "旧错")])
        assert out.kind == "ok" and c.exists(), out

        # 4) 改动的卡红 → 旧字节一个不差地回来（audit 第一次是基线，第二次才是写后）
        calls = {"n": 0}

        def audit_after_write(_r):
            calls["n"] += 1
            return [] if calls["n"] == 1 else [_red("CA999", "entries/a.md", "红")]

        out = store_write.commit_write(
            root, a, entry_text("a", extra="x-z: 1\n").encode("utf-8"),
            created=False, audit=audit_after_write)
        assert out.kind == "audit_failed" and out.code == 1, out
        assert a.read_bytes() == good, "回滚后不是旧字节"

        # 5) 审计自己抛异常 → 拒绝写入，不静默放行
        d = root / "entries" / "d.md"

        def boom(_r):
            raise RuntimeError("判定器炸了")

        out = store_write.commit_write(root, d, entry_text("d").encode("utf-8"),
                                       created=True, audit=boom)
        assert out.kind == "audit_failed" and out.code == 1, out
        assert not d.exists(), "审计抛异常还把卡留在磁盘"

        # 5b) 写后审计抛异常（基线取到了，写完才炸）→ 同样回滚，findings 记一条 audit
        e = root / "entries" / "e.md"
        calls2 = {"n": 0}

        def boom_after_write(_r):
            calls2["n"] += 1
            if calls2["n"] == 1:
                return []
            raise RuntimeError("写后才炸")

        out = store_write.commit_write(root, e, entry_text("e").encode("utf-8"),
                                       created=True, audit=boom_after_write)
        assert out.kind == "audit_failed" and out.code == 1, out
        assert out.findings and out.findings[0][0] == "audit", out
        assert not e.exists(), "写后审计抛异常还把卡留在磁盘"


def check_commit_write_refuses_to_clobber_third_party():
    """#77：审计窗口里第三方改过文件 → 不覆盖，报 rollback_conflict（退出码 3）。"""
    from store import write as store_write

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        (root / "entries").mkdir(parents=True)
        a = root / "entries" / "a.md"
        a.write_bytes(entry_text("a").encode("utf-8"))
        calls = {"n": 0}

        def audit_tamper(_r):
            calls["n"] += 1
            if calls["n"] == 1:
                return []
            a.write_bytes(b"third-party")  # 审计窗口里有人改了
            return [_red("CA999", "entries/a.md", "红")]

        out = store_write.commit_write(
            root, a, entry_text("a", extra="x-z: 1\n").encode("utf-8"),
            created=False, audit=audit_tamper)
        assert out.kind == "rollback_conflict" and out.code == 3, out
        assert out.conflict_path == a, out
        assert a.read_bytes() == b"third-party", "覆盖了第三方的更新"


def check_commit_write_refuses_to_delete_third_party():
    """#77：新建的卡在审计窗口里被第三方改过 → 不删，报 rollback_conflict。"""
    from store import write as store_write

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        (root / "entries").mkdir(parents=True)
        b = root / "entries" / "b.md"
        calls = {"n": 0}

        def audit_tamper(_r):
            calls["n"] += 1
            if calls["n"] == 1:
                return []
            b.write_bytes(b"third-party")  # 审计窗口里有人改了这张新卡
            return [_red("CA999", "entries/b.md", "红")]

        out = store_write.commit_write(
            root, b, entry_text("b").encode("utf-8"),
            created=True, audit=audit_tamper)
        assert out.kind == "rollback_conflict" and out.code == 3, out
        assert out.conflict_path == b, out
        assert b.read_bytes() == b"third-party", "把第三方改过的新卡删掉了"


def check_commit_write_rolls_back_only_its_own_file():
    """#77：两个写事务交错，红的那笔只删自己写的文件。"""
    from store import write as store_write

    with tempfile.TemporaryDirectory() as td:
        root = Path(td) / "w"
        (root / "entries").mkdir(parents=True)
        good_path = root / "entries" / "good.md"
        bad_path = root / "entries" / "bad.md"

        def audit(_r):
            return ([_red("CA999", "entries/bad.md", "红")]
                    if bad_path.exists() else [])

        results = {}

        def write(name: str, path: Path):
            results[name] = store_write.commit_write(
                root, path, entry_text(name).encode("utf-8"),
                created=True, audit=audit)

        t1 = threading.Thread(target=write, args=("good", good_path))
        t2 = threading.Thread(target=write, args=("bad", bad_path))
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        assert results["good"].kind == "ok", results["good"]
        assert results["bad"].kind == "audit_failed", results["bad"]
        assert good_path.exists(), "好的那笔被误删"
        assert not bad_path.exists(), "红的那笔没删"


def check_cmd_new_keeps_verify_and_rejects_both_audits():
    """#77：cmd_new 返回 WriteOutcome；旧 verify= 语义不变；verify 与 audit 同时给就拒绝。"""
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0

        # verify 与 audit 同时给 → invalid，不写盘
        out = store.cmd_new(world, "location", "灰港", "both",
                            layer_choices=(), verify=lambda _p: [],
                            audit=lambda _r: [])
        assert out.kind == "invalid" and out.code == 2, out
        assert not (world / "entries/locations/both.md").exists()

        # 旧 verify 口径：非空即回滚，findings 的 rule 记成 verify
        out = store.cmd_new(world, "location", "灰港", "legacy",
                            layer_choices=(),
                            verify=lambda _p: ["CA104 error x.md: 正文太短"])
        assert out.kind == "audit_failed" and out.code == 1, out
        assert out.findings == (("verify", "error", "entries/locations/legacy.md",
                                 "CA104 error x.md: 正文太短"),), out
        assert not (world / "entries/locations/legacy.md").exists()

        # 不给任何审计 → 与今天一样写盘成功
        out = store.cmd_new(world, "location", "灰港", "plain", layer_choices=())
        assert out.kind == "ok" and out.code == 0, out
        assert out.entry_id == "plain"
        assert out.path == world / "entries/locations/plain.md"
        assert out.path.exists()


def check_cmd_link_rolls_back_when_audit_goes_red():
    """#70：link 写完即审——自指边红则回滚，磁盘一个字节不动。"""
    with tempfile.TemporaryDirectory() as td:
        world = make_world(Path(td), {"jia": entry_text("jia")})
        path = world / "entries" / "jia.md"
        before = path.read_bytes()

        out = store.cmd_link(world, "jia", "jia", "resource", False,
                             kind_choices=("resource",),
                             audit=canonlint.write_audit())
        assert out.kind == "audit_failed" and out.code == 1, out
        assert any(f[0] == "CA109" for f in out.findings), out.findings
        assert path.read_bytes() == before, "红了的边留在了磁盘上"

        # 合法边：写盘成功，审计不拦
        world2 = make_world(Path(td) / "b", {"jia": entry_text("jia"),
                                             "yi": entry_text("yi")})
        out = store.cmd_link(world2, "jia", "yi", "resource", False,
                             kind_choices=("resource",),
                             audit=canonlint.write_audit())
        assert out.kind == "ok" and out.code == 0, out
        # 重复边：不写盘、不审
        again = store.cmd_link(world2, "jia", "yi", "resource", False,
                               kind_choices=("resource",),
                               audit=canonlint.write_audit())
        assert again.kind == "noop" and again.code == 0, again


def check_set_fields_rolls_back_when_audit_goes_red():
    """#77：改字段写完即审——审计红则旧字节回来，findings 结构化。"""
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        assert store.cmd_new(world, "location", "灰港", "grey-harbor",
                             layer_choices=()).code == 0
        path = world / "entries/locations/grey-harbor.md"
        before = path.read_bytes()

        def audit(_r):
            # 真实判定器只看世界当前状态：字段改成 trial 之后这条 error 才存在
            return ([canonlint.Finding("CA999", "error",
                                        "entries/locations/grey-harbor.md", "红")]
                    if "status: trial" in path.read_text(encoding="utf-8") else [])

        out = store.set_fields(world, "grey-harbor", {"status": "trial"},
                               audit=audit)
        assert out.kind == "audit_failed" and out.code == 1, out
        assert path.read_bytes() == before, "红了的字段改动留在了磁盘上"

        out = store.set_fields(world, "grey-harbor", {"status": "trial"},
                               audit=lambda _r: [])
        assert out.kind == "ok" and out.code == 0, out
        assert store.parse_entry(path, world).meta["status"] == "trial"


def check_write_outcome_unpacks_as_code_and_message():
    """#77：旧调用方（unified/write.py 与外部嵌入方）按 (退出码, 消息) 解包仍然成立。"""
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        assert store.cmd_new(world, "location", "灰港", "grey-harbor",
                             layer_choices=()).code == 0
        code, message = store.set_fields(world, "grey-harbor", {"status": "trial"})
        assert code == 0 and "已更新" in message, (code, message)
        code, message = store.set_fields(world, "no-such", {"status": "trial"})
        assert code == 1 and "不存在" in message, (code, message)


CHECKS = (
    ("规范形与旧写法等价（三种关系）", check_canonical_equals_legacy),
    ("规范形的形状错误会出现在报告里", check_shape_errors_reach_the_report),
    ("未知关系名原样保留、不下判语", check_unknown_relation_names_are_kept),
    ("规范形的边与旧写法判定等价", check_canonical_edges_are_judged),
    ("缺注解的边可查、且不算错误", check_undeclared_annotations_are_visible),
    ("两种写法混用被记录（旧字段在前）", check_mixed_forms_are_recorded),
    ("字段表与判定侧常量一致", check_field_table_matches_rules),
    ("type 词表与存储布局一致", check_type_vocabulary_matches_layout),
    ("关系别名漂移被钉住（十一个都接线 + 拼法/定义与契约逐字一致）", check_relation_alias_drift),
    ("kind 的类别表只有一份真值（契约 ↔ CA501/502/503）", check_kind_vocabulary_has_one_truth),
    ("存储层不认识理论（不 import 判定侧）", check_store_keeps_theory_out),
    ("通过符号链接调用也能 import store", check_symlink_invocation),
    ("init 装的钩子指向 canonlint（不是 store）", check_init_hook_points_at_canonlint),
    ("写入路径往返：init→new→link→--strict", check_write_path_round_trip),
    ("写入路径不静默覆盖（new 撞路 / init 钩子 / link 去重）", check_write_path_refuses_to_clobber),
    ("承重墙义务：两种写法的「声明」同判", check_load_bearing_declaration_forms_agree),
    ("关系写法不可区分（规范形/旧写法/拼法变体同判）", check_relation_forms_are_indistinguishable),
    ("superseded_by: null 不是承接者（CA405 不能被关掉）", check_superseded_by_null_is_not_a_successor),
    ("两个引擎共用同一份读卡代码（store/parse.py）", check_both_engines_share_one_parser),
    ("CA 词表与阈值只有一份定义（canonlint 与 judges/ca 都从 judges/ca/vocab.py 转发）",
     check_vocab_defined_once),
    ("写入路径只改这一条边（CRLF/缩进/符号链接/只读/模式八种输入）", check_write_path_preserves_the_file),
    ("写入自检不过就退回重排（插错的边不许写盘）", check_write_path_verifies_before_trusting_itself),
    ("new 写的是 YAML 不是字符串拼接（标题里的 # 与冒号）", check_new_writes_yaml_not_string_splicing),
    ("坏 YAML 是发现不是 traceback（深嵌套 / 重复键）", check_broken_yaml_is_a_finding_not_a_traceback),
    ("new/event 写出事件卡与断言字段（写入路径 Phase 0）", check_new_writes_event_cards),
    ("set_fields 行级改字段 + 写完自检 + 拒绝写坏（Phase 3）", check_set_fields_does_line_level_updates),
    ("interactive=False 的写路径不读 stdin", check_cmd_new_interactive_false_never_asks),
    ("契约读取严格且带版本/指纹", check_contract_reading_is_strict_in_repo),
    ("契约缺失/损坏明确失败；兼容模式显式且带标记", check_contract_failures_are_loud),
    ("兼容模式的 HTTP 响应头可见", check_compat_mode_headers_are_visible),
    ("判定口径显式声明：引擎策略在 store/policy.py，默认行为不变（#14）",
     check_judgment_policies_are_explicit),
    ("§3.2 状态迁移在写路径有门（#51）", check_status_transitions_are_guarded),
    ("世界事务锁可重入/串行化，回滚删除前校验内容（#11）", check_world_transaction_is_reentrant_and_guarded),
    ("写盘唯一入口：写前基线 + 写后审计 + 红则回滚（#77）", check_commit_write_audits_and_rolls_back),
    ("审计窗口里第三方改过文件就不覆盖（#77）", check_commit_write_refuses_to_clobber_third_party),
    ("审计窗口里第三方改过的新卡就不删（#77）", check_commit_write_refuses_to_delete_third_party),
    ("并发写事务只回滚自己写的文件（#77）", check_commit_write_rolls_back_only_its_own_file),
    ("cmd_new 返回 WriteOutcome，旧 verify 口径不变（#77）", check_cmd_new_keeps_verify_and_rejects_both_audits),
    ("link 写完即审、红则回滚（#70）", check_cmd_link_rolls_back_when_audit_goes_red),
    ("set_fields 写完即审、红则回滚（#77）", check_set_fields_rolls_back_when_audit_goes_red),
    ("WriteOutcome 仍可按 (退出码, 消息) 解包（#77）", check_write_outcome_unpacks_as_code_and_message),
)


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001 —— 任何异常都是失败，不能逃逸成 traceback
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
