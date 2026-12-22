# 写路径收口实施计划（#77 + #70）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 把「写完即审、红则回滚」下沉成 `store/write.py` 的唯一写入口 `commit_write`，让命令行（CLI）与网页（HTTP）四条写路径拿到同一份结果。

**Architecture:** `store/write.py` 新增 `WriteOutcome`（写入结果）与 `commit_write`（取基线 → 原子写 → 写后审计 → 红则回滚，全程在世界锁内）。审计是注入的回调（`canonlint.write_audit(...)` 工厂），存储层只读 findings 的四个属性，不认识判定层。三条写命令 `cmd_new` / `cmd_link` / `set_fields` 都经它写盘并返回 `WriteOutcome`；CLI 打印、HTTP 映射状态码，各用一张表。

**Tech Stack:** Python 3.12 / 3.14，标准库（`dataclasses`、`tempfile`、`os.replace`），仓库自带脚本式测试（不引 pytest），`serve.py` 的 `ThreadingHTTPServer`。

**Spec:** `docs/设计路线/superpowers/specs/2026-12-22-write-path-unify-design.md`

## Global Constraints

- 不改判定语义、不改协议号、不升 `PROTOCOL_VERSION`；`PROTOCOL.md` §6.3 规则表不动。
- 不动 `unified/write.py`；不加 `POST /api/link`；网页不加连线功能。
- `store/` 不认识理论：`tests/test_store.py` 的 `FORBIDDEN` 词表与 `THEORY_NAMES` 常量不许进 `store/`。
- 测试是脚本 + 检查项清单，不引 pytest；快照只在有意变更时 `--update`。
- 中文 commit message，一句话说清「锁上了什么 / 放行了什么」；一个任务一个 commit；每个 commit 之后全树必须是绿的。
- 变异手术前先提交或 `git stash`；还原用反向的精确编辑，**绝不**用 `git checkout <文件>`。
- `tests/test_docs.py` 钉的数字以实测修文档，不改测试迁就文档；新增或改变文档状态同步 `docs/README.md`。
- 收尾七套回归必须全绿：`tests/run_tests.py`、`tests/test_schema.py`、`tests/test_store.py`、`tests/test_serve.py`、`tests/test_docs.py`、`classlint/tests/run_tests.py`、`tests/test_unified.py`。

## Review Focus

规格没有逐条写、但写路径一定会遇到的情形。每条都要有测试钉住：

1. **写前基线审计自己抛异常**（世界里有读不出来的文件、判定器 import 失败）→ 拒绝写入，磁盘不留半个文件。→ Task 1 用例 5。
2. **审计窗口里第三方改过文件** → 不覆盖、不删除，报 `rollback_conflict`（退出码 3 / HTTP 409）。→ Task 1 用例 6。
3. **`audit=None` 的库调用方**（`tests/test_store.py` 直接调 `store.cmd_new`）→ 行为与今天一致：写盘成功、不审。→ Task 1 用例 1。
4. **世界本来就有 error 时写入** → 只拦新增，不整笔拒绝。→ Task 1 用例 3；Task 5 的「合法边 + 旧错并存」。
5. **两个写事务交错** → 红的那笔只回滚自己写的文件。→ Task 1 用例 7；`tests/test_serve.py` 的 `check_并发写不互删` 必须继续绿。
6. **旧的 `verify=` 调用方**（外部嵌入方）→ 语义不变，且与 `audit=` 同时给时明确报错。→ Task 2 用例。

---

### Task 1: 存储层的 `WriteOutcome` 与 `commit_write`

**Files:**
- Modify: `store/write.py`（顶部加 `from dataclasses import dataclass`；`_atomic_write` 拆成文本版与字节版；文件末尾新增 `WriteOutcome` / `_signature` / `_error_signatures` / `_AuditFailure` / `_create_file` / `commit_write`）
- Modify: `store/__init__.py`（`_LAZY` 与 `__all__` 加 `WriteOutcome`、`commit_write`）
- Test: `tests/test_store.py`（新增三个检查项，登记进 `CHECKS`）

**Interfaces:**
- Consumes: 现有 `_world_lock` / `_sweep_stale_tmp` / `restore_if_unchanged` / `unlink_if_unchanged`。
- Produces:
  - `store.write.WriteOutcome(kind: str, code: int, message: str, findings: tuple = (), notes: tuple = (), entry_id: str | None = None, path: Path | None = None, conflict_path: Path | None = None)`
  - `store.write.commit_write(root: Path, path: Path, data: bytes, *, created: bool, audit=None, entry_id: str | None = None) -> WriteOutcome`
  - `audit` 回调：`Callable[[Path], Iterable[finding]]`；finding 只需有 `rule` / `level` / `entry` / `message` 四个属性。
  - `kind` 取值：`ok` / `noop` / `audit_failed` / `invalid` / `exists` / `not_found` / `rollback_conflict`；对应 `code`：`0 / 0 / 1 / 2 / 1 / 1 / 3`。

- [ ] **Step 1: 写会红的测试**

在 `tests/test_store.py` 的「工具」段之后、检查项段末尾（`CHECKS` 之前）加入：

```python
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
            audit=lambda _r: [_red("CA999", "entries/b.md", "故意红")])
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
```

在 `CHECKS` 末尾（`("世界事务锁可重入/串行化，回滚删除前校验内容（#11）", ...)` 之后）加三行：

```python
    ("写盘唯一入口：写前基线 + 写后审计 + 红则回滚（#77）", check_commit_write_audits_and_rolls_back),
    ("审计窗口里第三方改过文件就不覆盖（#77）", check_commit_write_refuses_to_clobber_third_party),
    ("并发写事务只回滚自己写的文件（#77）", check_commit_write_rolls_back_only_its_own_file),
```

- [ ] **Step 2: 跑测试确认红**

Run: `python3 tests/test_store.py`
Expected: 三行 `FAIL … AttributeError: module 'store' has no attribute 'commit_write'`（或 `module 'store.write' has no attribute 'commit_write'`）。

- [ ] **Step 3: 实现**

`store/write.py` 顶部 import 段加一行：

```python
from dataclasses import dataclass
```

把 `_atomic_write`（现 51-83 行）拆成文本版与字节版，行为不变（只读检查、顺着符号链接、保留文件模式、清陈旧临时文件）：

```python
def _atomic_write(path: Path, text: str) -> None:
    """同目录临时文件 + `os.replace`：写到一半被杀不会留下半个条目。

    三件以前会静默做错的事：**写穿符号链接**（`os.replace(tmp, link)` 会把链接换成
    普通文件，世界外的目标留在旧内容，两份分叉）、**保留文件模式**（mkstemp 建的是
    0600，一次 link 把 0644/0755 全改掉）、**只读文件要说出来**（Unix 允许「目录可写」
    时替换只读文件，无声把一个 0444 的卡换掉）。
    """
    _atomic_write_bytes(path, text.encode("utf-8"))


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    target = path.resolve()  # 顺着符号链接写真正的文件，别替换链接本身
    try:
        st = target.stat()
    except OSError as e:
        raise OSError(f"{path}: 无法读取文件状态（{e}）") from e
    if not (st.st_mode & (stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH)):
        raise OSError(f"{path}: 文件是只读的，拒绝改写（先去掉只读位再跑）")
    _sweep_stale_tmp(target.parent)
    try:
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), prefix=_TMP_PREFIX,
                                   suffix=_TMP_SUFFIX)
    except OSError as e:
        raise OSError(f"{target.parent}: 无法在此目录建临时文件（{e}）") from e
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, stat.S_IMODE(st.st_mode))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
```

在文件末尾（`unlink_if_unchanged` 之后）追加：

```python
# ---- 写盘的唯一入口：写 → 审 → 红则回滚（#77） ---------------------------


@dataclass(frozen=True)
class WriteOutcome:
    """一次写入的结果。CLI 打印与 HTTP 映射共用这一份，两边不再各写一套。

    `kind` 是情形，`code` 是 CLI 退出码：
    ok 0 / noop 0 / audit_failed 1 / exists 1 / not_found 1 / invalid 2 / rollback_conflict 3。
    """
    kind: str
    code: int
    message: str
    findings: tuple = ()          # ((rule, level, entry, message), ...) 本次新增的 error
    notes: tuple = ()             # 成功时的补充提示，一行一条
    entry_id: str | None = None
    path: Path | None = None
    conflict_path: Path | None = None


_FINDING_FIELDS = ("rule", "level", "entry", "message")


def _signature(finding) -> tuple:
    return tuple(getattr(finding, name, "") for name in _FINDING_FIELDS)


def _error_signatures(findings) -> frozenset:
    return frozenset(_signature(f) for f in findings
                     if getattr(f, "level", "") == "error")


class _AuditFailure:
    """审计自己抛异常时顶上的那条发现：四个属性够 `_signature` 读。"""

    def __init__(self, entry: str, message: str) -> None:
        self.rule = "audit"
        self.level = "error"
        self.entry = entry
        self.message = message


def _create_file(path: Path, data: bytes) -> None:
    """新建文件：同目录临时文件 + `os.replace`，权限交给 umask（与 `write_text` 一致）。

    不走 `_atomic_write_bytes`：那张函数要先 `stat` 目标（存在才保模式），新卡还没有目标。
    """
    parent = path.parent
    _sweep_stale_tmp(parent)
    tmp = None
    for _ in range(100):
        cand = parent / (f"{_TMP_PREFIX}{os.getpid()}-{threading.get_ident()}-"
                         f"{time.monotonic_ns()}{_TMP_SUFFIX}")
        try:
            fd = os.open(cand, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except FileExistsError:
            continue
        tmp = cand
        break
    if tmp is None:
        raise OSError(f"{parent}: 无法在此目录建临时文件")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def commit_write(root: Path, path: Path, data: bytes, *, created: bool,
                 audit=None, entry_id: str | None = None) -> WriteOutcome:
    """写盘的唯一入口：取基线 → 原子写 → 写后审计 → 红则回滚。

    `audit` 是注入的判定回调：收世界根，返回 findings。本层只读 rule/level/entry/message
    四个属性，不认识判定层的类型。`audit=None` 时不审，库调用方的旧行为不变。

    整个事务在世界锁里：基线、写入、审计、回滚之间没有别人的写入插进来。回滚前仍用
    `unlink_if_unchanged` / `restore_if_unchanged` 确认文件仍是本事务写下的——拿不到
    文件锁的平台上仍有外部改动，撞上就不覆盖，报 `rollback_conflict`。
    """
    with _world_lock(root):
        baseline: frozenset = frozenset()
        if audit is not None:
            try:
                baseline = _error_signatures(audit(root))
            except Exception as e:  # noqa: BLE001 —— 基线取不到就不能写
                return WriteOutcome("audit_failed", 1,
                                    f"写前基线审计失败：{e}，拒绝写入",
                                    entry_id=entry_id, path=path)
        old: bytes | None = None
        if not created:
            try:
                old = path.read_bytes()
            except OSError as err:
                return WriteOutcome("invalid", 2, f"读取失败：{err}",
                                    entry_id=entry_id, path=path)
        try:
            if created:
                _create_file(path, data)
            else:
                _atomic_write_bytes(path, data)
        except OSError as err:
            return WriteOutcome("invalid", 2, f"写入失败：{err}",
                                entry_id=entry_id, path=path)
        try:
            written = path.read_bytes()
        except OSError as err:
            return WriteOutcome("invalid", 2, f"写入后读不回：{err}",
                                entry_id=entry_id, path=path)
        if audit is None:
            return WriteOutcome("ok", 0, "已写入", entry_id=entry_id, path=path)
        try:
            findings = list(audit(root))
        except Exception as e:  # noqa: BLE001 —— 自检失败也必须回滚，不能静默放行
            rel = (path.relative_to(root).as_posix()
                   if path.is_relative_to(root) else str(path))
            findings = [_AuditFailure(rel, f"写后自检失败：{e}")]
        new_errors = tuple(sorted(_error_signatures(findings) - baseline))
        if not new_errors:
            return WriteOutcome("ok", 0, "已写入", entry_id=entry_id, path=path)
        if created:
            if not unlink_if_unchanged(path, written):
                return WriteOutcome(
                    "rollback_conflict", 3,
                    "审计不通过，但文件已被外部修改——未删除第三方更新",
                    findings=new_errors, entry_id=entry_id, path=path,
                    conflict_path=path)
        elif not restore_if_unchanged(path, written, old):
            return WriteOutcome(
                "rollback_conflict", 3,
                "审计不通过，但文件已被外部修改——未覆盖第三方更新",
                findings=new_errors, entry_id=entry_id, path=path,
                conflict_path=path)
        return WriteOutcome("audit_failed", 1, "写后审计不通过，已回滚",
                            findings=new_errors, entry_id=entry_id, path=path)
```

`store/__init__.py`：`_LAZY` 的「写入」段加两行，`__all__` 加两个名字：

```python
    "WriteOutcome": "write", "commit_write": "write",
```

```python
    "CONSTITUTION_SKELETON", "cmd_init", "cmd_link", "cmd_new", "restore_bytes",
    "set_fields", "slugify", "WriteOutcome", "commit_write",
```

- [ ] **Step 4: 跑测试确认绿**

Run: `python3 tests/test_store.py`
Expected: 末行 `N 项检查 | 全部通过`（N 比改动前多 3）。
Run: `python3 tests/test_serve.py`
Expected: 全部通过（本步是纯新增，HTTP 行为不应变化）。

- [ ] **Step 5: 提交**

```bash
git add store/write.py store/__init__.py tests/test_store.py
git commit -m "存储层新增唯一写入口 commit_write：写前基线、写后审计、红则回滚（#77）"
```

---

### Task 2: `cmd_new` 走 `commit_write`，CLI 建卡与 HTTP 建卡接线

**Files:**
- Modify: `store/write.py`（`cmd_new`，现 309-428 行）
- Modify: `canonlint.py`（新增 `write_audit` 与 `_print_outcome`；`main()` 的 `new` / `event` 分支，现 662-693 行）
- Modify: `serve.py`（`_post_card` 现 526-593 行；新增 `_write_outcome`；`contextlib` / `io` 若再无引用就删 import）
- Test: `tests/test_store.py`（调用点同步 + 旧 `verify` 兼容用例）、`tests/run_tests.py`（现 3878-3882 行的 `out=` 调用点）

**Interfaces:**
- Consumes: Task 1 的 `commit_write` / `WriteOutcome`。
- Produces:
  - `store.cmd_new(root, type_, title, entry_id, author=None, load_bearing=False, layer=None, *, layer_choices, fields=None, body=None, interactive=None, verify=None, audit=None) -> WriteOutcome`（`out=` 参数取消，id 与路径从 `entry_id` / `path` 取）
  - `canonlint.write_audit(packs=None, extra_known=frozenset(), dup_threshold: float = 0.85) -> Callable[[Path], list[Finding]]`
  - `canonlint._print_outcome(outcome) -> int`
  - `serve` 的 `_write_outcome(action: str, outcome, ok_code: int)`

- [ ] **Step 1: 写会红的测试**

`tests/test_store.py` 新增一个检查项（放在 Task 1 那三项之后）：

```python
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
```

登记进 `CHECKS`：

```python
    ("cmd_new 返回 WriteOutcome，旧 verify 口径不变（#77）", check_cmd_new_keeps_verify_and_rejects_both_audits),
```

- [ ] **Step 2: 跑测试确认红**

Run: `python3 tests/test_store.py`
Expected: 新项 `FAIL`（`cmd_new` 仍返回 int，没有 `.kind`）。

- [ ] **Step 3: 实现 `cmd_new`**

`store/write.py` 的 `cmd_new`：签名去掉 `out`，加 `audit=None`；所有 `print(...)` + `return 2/1` 改成返回 `WriteOutcome`（交互提问 `ask(...)` 留在原处）；写盘段整体替换。

签名与早退（逐条对应原来的提示语，文字不变）：

```python
def cmd_new(root: Path, type_: str | None, title: str | None,
            entry_id: str | None, author: str | None = None,
            load_bearing: bool = False, layer: str | None = None,
            *, layer_choices: Sequence[str], fields: dict | None = None,
            body: str | None = None,
            interactive: bool | None = None,
            verify: "Callable[[Path], list[str]] | None" = None,
            audit=None) -> WriteOutcome:
```

```python
    if verify is not None and audit is not None:
        return WriteOutcome("invalid", 2, "verify 与 audit 不能同时给")
    if type_ not in TYPE_DIRS:
        return WriteOutcome("invalid", 2,
                            f"type={type_!r} 非法（非交互环境请传位置参数："
                            f"canonlint new <type> <title>）")
    if not title:
        return WriteOutcome("invalid", 2,
                            "缺少标题（非交互环境请传：canonlint new <type> <title>）")
    if not entry_id or not ID_RE.match(entry_id):
        return WriteOutcome("invalid", 2,
                            f"id={entry_id!r} 非法或缺失（中文标题请用 --id 指定）")
    if entry_id in index:
        return WriteOutcome("exists", 1,
                            f"id `{entry_id}` 已存在（{index[entry_id].rel}）",
                            entry_id=entry_id)
    if load_bearing and layer not in layer_choices:
        return WriteOutcome("invalid", 2,
                            f"承重墙条目必须给 layer（{list(layer_choices)}）")
    unknown = sorted(set(fields) - (set(EVENT_FIELDS) | {"owns"})) if fields else []
    if unknown:
        return WriteOutcome("invalid", 2,
                            f"不认识的字段 {unknown}（事件/断言字段只有 "
                            f"{sorted(set(EVENT_FIELDS) | {'owns'})}）")
    if os.path.lexists(path):
        if path.is_symlink() and not path.exists():
            return WriteOutcome("exists", 1,
                                f"{path.relative_to(root)} 是一个**悬空的符号链接**，"
                                f"顺着它写会把卡建到世界外面去；请先删掉这个链接",
                                entry_id=entry_id, path=path)
        return WriteOutcome("exists", 1,
                            f"{path.relative_to(root)} 已存在，拒绝覆盖"
                            f"（若那是同一条目请换 id，或先确认它该不该留）",
                            entry_id=entry_id, path=path)
```

写盘段（替换原来的 `try: path.write_text(...)` 到函数结尾）：

```python
    text_body = body.strip() if isinstance(body, str) and body.strip() else "（正文 200 字起步）"
    outcome = commit_write(root, path, f"---\n{fm}---\n\n{text_body}\n".encode("utf-8"),
                           created=True, audit=audit, entry_id=entry_id)
    if outcome.kind != "ok":
        return outcome
    if verify is not None:  # 兼容旧口径：只看新卡自身，不取基线
        problems = verify(path)
        if problems:
            rel = path.relative_to(root).as_posix()
            findings = tuple(("verify", "error", rel, line) for line in problems)
            if not unlink_if_unchanged(path, path.read_bytes()):
                return WriteOutcome("rollback_conflict", 3,
                                    "写后自检不通过，但文件已被外部修改——未删除第三方更新",
                                    findings=findings, entry_id=entry_id, path=path,
                                    conflict_path=path)
            return WriteOutcome("audit_failed", 1, "写后审计不通过，已回滚",
                                findings=findings, entry_id=entry_id, path=path)
    notes = ((f"提示: 用 canonlint link {entry_id} <它靠谁养> --kind fiscal 连线",)
             if load_bearing else ())
    return WriteOutcome("ok", 0, f"已建卡: {path.relative_to(root)}（draft）",
                        notes=notes, entry_id=entry_id, path=path)
```

`path = root / "entries" / TYPE_DIRS[type_] / f"{entry_id}.md"` 与 `path.parent.mkdir(parents=True, exist_ok=True)` 保持原位不动。上面这些早退按**原来的先后顺序**放回原处：`verify`/`audit` 同给 → 类型 → 标题 → `collect` 后 id 校验与重名 → 承重墙 → 字段白名单 → `lexists`（悬空链接 / 已存在）→ 写盘。`ask(...)` 的交互提问留在原处不动。

- [ ] **Step 4: 同步 `tests/test_store.py` 与 `tests/run_tests.py` 的调用点**

`tests/test_store.py`：

- `check_status_transitions_are_guarded`：`assert store.cmd_new(world, "location", "灰港", "grey-harbor", layer_choices=()) == 0` → `assert store.cmd_new(world, "location", "灰港", "grey-harbor", layer_choices=()).code == 0`；`attempt` 改成 `def attempt(target: str): return store.set_fields(world, "grey-harbor", {"status": target})`（Task 4 才改 `set_fields` 返回值，本步不动它）。
- `check_broken_yaml_is_a_finding_not_a_traceback`：`assert store.cmd_new(world, "location", "新卡", "new-card", None, layer_choices=canonlint.LAYERS) in (0, 1, 2)` → `.code in (0, 1, 2)`。
- `check_cmd_new_interactive_false_never_asks`：去掉 `out: dict = {}` 与 `out=out`，`rc = store.cmd_new(...)` → `outcome = store.cmd_new(...)`，`assert rc == 0` → `assert outcome.code == 0`。

`tests/run_tests.py`（现 3878-3882 行）：

```python
            outcome = store.cmd_new(world, "location", "灰港新港", None,
                                    author="t", fields={}, layer_choices=canonlint.LAYERS,
                                    interactive=False)
            if outcome.code != 0:
                problems.append(f"中文标题 + 无 id 应自动起名，实际 rc={outcome.code}")
                break
            ids.append(outcome.entry_id)
```

- [ ] **Step 5: 实现 CLI 侧**

`canonlint.py` 在 `_post_write_problems` 之后新增两个函数（`_post_write_problems` 本步先留着，Task 3 删）：

```python
def write_audit(packs=None, extra_known=frozenset(), dup_threshold: float = 0.85):
    """写后审计回调工厂（#77）：收世界根，返回 findings 列表。

    store 的 commit_write 只读 rule/level/entry/message 四个属性，不认识 Finding。
    packs / extra_known 由调用方按自己的入口给：CLI 固定 core-ca，HTTP 跟服务器参数。
    """
    def audit(root: Path):
        _all, _idx, findings, _reports = run(root, dup_threshold, [],
                                             extra_known=extra_known,
                                             packs=() if packs is None else packs)
        return findings
    return audit


def _print_outcome(outcome) -> int:
    """store 的 WriteOutcome → 终端输出与退出码（与 HTTP 同一张表）。"""
    for rule, level, entry, message in outcome.findings:
        print(f"{rule} {level} {entry}: {message}", file=sys.stderr)
    if outcome.code == 0:
        print(outcome.message)
        for note in outcome.notes:
            print(note)
    else:
        print(f"error: {outcome.message}", file=sys.stderr)
    return outcome.code
```

`main()` 的 `new` 分支：

```python
            packs, _ = _load_packs([])
            outcome = store.cmd_new(
                a.root, a.type, a.title, a.id,
                author=a.author, load_bearing=a.load_bearing,
                layer=a.layer, layer_choices=LAYERS, fields=fields,
                audit=write_audit(packs=packs))
            return _print_outcome(outcome)
```

`event` 分支同样改成 `outcome = store.cmd_new(a.root, "event", title, a.id, author=a.author, layer_choices=LAYERS, fields=fields, audit=write_audit(packs=packs))` + `return _print_outcome(outcome)`（统一世界仍走 `unified.write.create_entry`，不动）。

- [ ] **Step 6: 实现 HTTP 侧**

`serve.py` 新增映射函数（放在 `_post_card` 之前）：

```python
    def _write_outcome(self, action: str, outcome, ok_code: int):
        """store 的 WriteOutcome → HTTP 响应（与 CLI 退出码同一张表）。"""
        if outcome.kind == "ok":
            return self._finish(action, ok_code, {"ok": True, "id": outcome.entry_id})
        if outcome.kind == "audit_failed":
            return self._finish(action, 422, {
                "error": outcome.message,
                "findings": [{"rule": r, "level": l, "entry": e, "message": m}
                             for r, l, e, m in outcome.findings]})
        if outcome.kind == "rollback_conflict":
            return self._finish(action, 409, {
                "error": outcome.message,
                "hint": f"请手工检查 {outcome.conflict_path}"})
        if outcome.kind == "exists":
            return self._finish(action, 409, {"error": outcome.message})
        if outcome.kind == "not_found":
            return self._finish(action, 404, {"error": outcome.message})
        return self._finish(action, 400, {"error": outcome.message})
```

`_post_card` 保留请求体校验（`id` / `author` / `body` / `type` / `title` / `event_kind`），把 `baseline = self._error_signatures()` 之后到函数结尾整段替换成：

```python
        outcome = canonlint.store.cmd_new(
            root, type_, title, entry_id,
            author=author, fields=fields, body=card_body,
            layer_choices=canonlint.LAYERS,
            # 一次 HTTP 请求没有「问用户」这回事：stdin 可能是终端，但这里必须不问，
            # 否则服务器终端挂着 `承重墙条目？[y/N]:`，浏览器那头超时。
            interactive=False,
            audit=canonlint.write_audit(
                packs=getattr(self.server, "wgp_packs", ()),
                extra_known=self.server.wgp_extra_known))
        return self._write_outcome(action, outcome, ok_code=201)
```

删掉 `with contextlib.redirect_stdout(io.StringIO()):`（store 不再打印）。先 `grep -n "contextlib\|io\." serve.py` 确认再无引用，再删这两行 import。

- [ ] **Step 7: 跑测试确认绿**

Run: `python3 tests/test_store.py` → 全部通过。
Run: `python3 tests/test_serve.py` → 全部通过（含 `check_并发写不互删`）。
Run: `python3 tests/run_tests.py` → 全部通过（含 `check_cli_write_runs_post_audit`：缺腿事件 rc≠0、stderr 有「已回滚」与 CA702、stdout 无「已建卡」、磁盘无文件）。

- [ ] **Step 8: 提交**

```bash
git add store/write.py canonlint.py serve.py tests/test_store.py tests/run_tests.py
git commit -m "建卡统一走 commit_write：CLI 与 HTTP 共用 WriteOutcome（#77）"
```

---

### Task 3: `cmd_link` 走 `commit_write`，删掉「记得跑 canonlint」

**Files:**
- Modify: `store/write.py`（`cmd_link`，现 537-623 行）
- Modify: `canonlint.py`（`main()` 的 `link` 分支现 694-701 行；`--help` epilog 现 756-765 行；删 `_post_write_problems`）
- Test: `tests/test_store.py`（`ALLOWED_SNIPPETS` 现 303 行；新增 link 回滚检查项）

**Interfaces:**
- Consumes: Task 1 的 `commit_write` / `WriteOutcome`；Task 2 的 `write_audit` / `_print_outcome`。
- Produces: `store.cmd_link(root, src, dst, kind, critical, *, kind_choices, audit=None) -> WriteOutcome`（`kind` 取值：`ok` / `noop` / `not_found` / `invalid` / `audit_failed` / `rollback_conflict`）。

- [ ] **Step 1: 写会红的测试**

`tests/test_store.py` 新增：

```python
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
```

登记进 `CHECKS`：

```python
    ("link 写完即审、红则回滚（#70）", check_cmd_link_rolls_back_when_audit_goes_red),
```

- [ ] **Step 2: 跑测试确认红**

Run: `python3 tests/test_store.py`
Expected: 新项 `FAIL`（`cmd_link` 不接受 `audit=`，或返回 int 没有 `.kind`）。

- [ ] **Step 3: 实现 `cmd_link`**

签名加 `audit=None`、返回 `WriteOutcome`；早退逐条改成返回（文字不变）：

```python
    for eid in (src, dst):
        err = find(eid)
        if err:
            return WriteOutcome("not_found", 1, err)
    if kind not in kind_choices and not kind.startswith("x-"):
        return WriteOutcome("invalid", 2,
                            f"kind={kind!r} 须在 {sorted(kind_choices)} 内或带 x- 前缀")
```

锁内三处早退：

```python
        if m is None:
            return WriteOutcome("invalid", 2,
                                "该条目没有可解析的 frontmatter，无法连线，请手动编辑")
        if before.duplicate_keys:
            return WriteOutcome("invalid", 2,
                                f"这张卡的 frontmatter 有重复字段 "
                                f"{sorted(set(before.duplicate_keys))}：YAML 只保留最后一个，"
                                f"先修掉重复再连线（否则边可能写进被覆盖的那一个）")
        if any(r.target == dst and r.attrs.get("kind") == kind
               for r in entry.edges_of("depends_on")):
            return WriteOutcome("noop", 0, f"边已存在: {src} --{kind}--> {dst}，不重复添加")
```

自检失败那处改成 `return WriteOutcome("invalid", 2, "写入自检失败（重排后的内容与预期不一致），拒绝写入磁盘；请手动编辑这条边")`。

写盘段（替换 `try: _atomic_write(e.path, bom + candidate) except OSError ...`）：

```python
        outcome = commit_write(root, e.path, (bom + candidate).encode("utf-8"),
                               created=False, audit=audit, entry_id=src)
        if outcome.kind != "ok":
            return outcome
    notes = (("注意: 这张卡的 frontmatter 形态不支持原地插入，已整块重排"
              "（注释与键序可能变化）",) if how == "整块重排" else ())
    return WriteOutcome("ok", 0,
                        f"已连线: {src} --{kind}{'(critical)' if critical else ''}--> {dst}",
                        notes=notes, entry_id=src, path=e.path)
```

删掉结尾那句 `print("记得跑 canonlint 检查这条边是否合法（层级方向/环/状态）")`。

- [ ] **Step 4: 同步 `tests/test_store.py` 的提示语白名单**

`ALLOWED_SNIPPETS` 里删掉这一行（提示语没了，词也不该再被放行）：

```python
    "层级方向/环/状态",             # cmd_link 打印的收尾提示
```

- [ ] **Step 5: 实现 CLI 侧**

`canonlint.py` 的 `link` 分支：

```python
            packs, _ = _load_packs([])
            outcome = store.cmd_link(a.root, a.src, a.dst, a.kind, a.critical,
                                     kind_choices=KIND_INITIAL_SET,
                                     audit=write_audit(packs=packs))
            return _print_outcome(outcome)
```

删掉 `_post_write_problems`（Task 2 之后已无调用点；先 `grep -n "_post_write_problems" canonlint.py serve.py tests/*.py` 确认）。

`--help` epilog 改成（首行说清写完即审，只读/导出单列）：

```python
        epilog=(
            "人类工作流子命令（写完即审、红则回滚）：\n"
            "  canonlint init [目录]                          新建世界仓库\n"
            "                                                 （entries/ + 模板 + pre-commit 钩子）\n"
            "  canonlint new <type> <标题> [--id ID]          新建一个草稿条目\n"
            "  canonlint link <源id> <目标id> --kind K        添加一条依赖边\n"
            "  canonlint event <kind> --by X --to Y ...         一行记一笔流水（事件卡，等价 new event）\n"
            "只读与导出子命令（不判定、不写盘）：\n"
            "  canonlint export [目录] [--out 文件]           导出数据集（前端/其他出口用）\n"
            "  canonlint ledger [目录]                          事件流水：派生状态与没算平的（只读报告）\n"
            "审计：\n"
            "  canonlint <仓库根> --strict                    审计（error 与 warning 都拦）\n"
        ),
```

- [ ] **Step 6: 跑测试确认绿**

Run: `python3 tests/test_store.py` → 全部通过（含 `check_write_path_round_trip`、`check_write_path_preserves_the_file` 的八种输入、`check_write_path_verifies_before_trusting_itself`）。
Run: `python3 tests/run_tests.py` → 全部通过。
Run: `python3 tests/test_serve.py` → 全部通过。

- [ ] **Step 7: 提交**

```bash
git add store/write.py canonlint.py tests/test_store.py
git commit -m "link 接上写后审计并回滚，删掉「记得跑 canonlint」与失实的帮助文本（#70）"
```

---

### Task 4: `set_fields` 走 `commit_write`，HTTP 治理接线

**Files:**
- Modify: `store/write.py`（`set_fields`，现 661-712 行）
- Modify: `serve.py`（`_post_status` 现 477-524 行；删 `_audit` 与 `_error_signatures`）
- Test: `tests/test_store.py`（`set_fields` 调用点：现 898、1377-1399 行）

**Interfaces:**
- Consumes: Task 1 的 `commit_write` / `WriteOutcome`；Task 2 的 `write_audit` 与 `serve` 的 `_write_outcome`。
- Produces: `store.set_fields(root, entry_id, updates, *, audit=None) -> WriteOutcome`。

- [ ] **Step 1: 同步并写会红的测试**

先改 `tests/test_store.py` 现有调用点（否则改完返回值就全红）：

- `check_status_transitions_are_guarded`：`attempt` 保持返回 `WriteOutcome`，把 `rc, msg = attempt(target)` 改成 `out = attempt(target)`、`rc` → `out.code`、`msg` → `out.message`；`attempt("trial")[0] == 0` 改成 `attempt("trial").code == 0`；`store.set_fields(world, "grey-harbor", {"x-fast-lane": True})[0] == 0` 改成 `.code == 0`。
- `check_set_fields_does_line_level_updates`：`rc, msg = store.set_fields(...)` 改成 `out = store.set_fields(...)` + `out.code` / `out.message`；`rc, _ = store.set_fields(...)` 改成 `out = store.set_fields(...)` + `out.code`。

新增检查项：

```python
def check_set_fields_rolls_back_when_audit_goes_red():
    """#77：改字段写完即审——审计红则旧字节回来，findings 结构化。"""
    with tempfile.TemporaryDirectory() as td:
        world = Path(td) / "w"
        assert store.cmd_init(world, exe="canonlint") == 0
        assert store.cmd_new(world, "location", "灰港", "grey-harbor",
                             layer_choices=()).code == 0
        path = world / "entries/locations/grey-harbor.md"
        before = path.read_bytes()

        out = store.set_fields(world, "grey-harbor", {"status": "trial"},
                               audit=lambda _r: [canonlint.Finding(
                                   "CA999", "error",
                                   "entries/locations/grey-harbor.md", "红")])
        assert out.kind == "audit_failed" and out.code == 1, out
        assert path.read_bytes() == before, "红了的字段改动留在了磁盘上"

        out = store.set_fields(world, "grey-harbor", {"status": "trial"},
                               audit=lambda _r: [])
        assert out.kind == "ok" and out.code == 0, out
        assert store.parse_entry(path, world).meta["status"] == "trial"
```

登记进 `CHECKS`：

```python
    ("set_fields 写完即审、红则回滚（#77）", check_set_fields_rolls_back_when_audit_goes_red),
```

- [ ] **Step 2: 跑测试确认红**

Run: `python3 tests/test_store.py`
Expected: 新项 `FAIL`（`set_fields` 不接受 `audit=`）。

- [ ] **Step 3: 实现 `set_fields`**

签名与早退：

```python
def set_fields(root: Path, entry_id: str, updates: dict, *, audit=None) -> WriteOutcome:
```

```python
    for key, value in updates.items():
        if not re.fullmatch(r"[a-z0-9_-]+", str(key)):
            return WriteOutcome("invalid", 2,
                                f"字段名 {key!r} 非法（字段名可带下划线，id 词法不管这个）")
        if value is not None and not isinstance(value, (str, bool, int, float)):
            return WriteOutcome("invalid", 2,
                                f"字段 {key!r} 的值只支持标量（str/bool/数字/null）")
    if entry_id not in index:
        for x in all_entries:
            if x.parse_error and x.path.stem == entry_id:
                return WriteOutcome("not_found", 1,
                                    f"条目 `{entry_id}` 存在但解析失败：{x.parse_error}")
        return WriteOutcome("not_found", 1, f"条目 `{entry_id}` 不存在")
```

锁内三处早退改成 `invalid`（`code=2`，文字不变）：无 frontmatter、重复键、非法状态迁移。写盘段：

```python
        outcome = commit_write(root, e.path, (bom + candidate).encode("utf-8"),
                               created=False, audit=audit, entry_id=entry_id)
        if outcome.kind != "ok":
            return outcome
    return WriteOutcome("ok", 0, f"已更新 {entry_id}：{updates}",
                        entry_id=entry_id, path=e.path)
```

- [ ] **Step 4: 实现 HTTP 侧**

`_post_status` 保留请求体校验（`id` / `status` / `superseded_by` / 至少一个字段），把 `baseline = self._error_signatures()` 之后到函数结尾整段替换成：

```python
        outcome = canonlint.store.set_fields(
            root, entry_id, updates,
            audit=canonlint.write_audit(
                packs=getattr(self.server, "wgp_packs", ()),
                extra_known=self.server.wgp_extra_known))
        return self._write_outcome(action, outcome, ok_code=200)
```

删掉 `_error_signatures` 与 `_audit`（先 `grep -n "_audit()\|_error_signatures" serve.py` 确认再无调用点）。

- [ ] **Step 5: 跑测试确认绿**

Run: `python3 tests/test_store.py` → 全部通过。
Run: `python3 tests/test_serve.py` → 全部通过。
Run: `python3 tests/run_tests.py` → 全部通过。

- [ ] **Step 6: 提交**

```bash
git add store/write.py serve.py tests/test_store.py
git commit -m "改字段统一走 commit_write：HTTP 治理与 CLI 共用 WriteOutcome（#77）"
```

---

### Task 5: CLI 与 HTTP 的写后审计对照测试

**Files:**
- Create: `tests/test_write_parity.py`

**Interfaces:**
- Consumes: Task 1-4 的 `commit_write` / `WriteOutcome` / `write_audit` / `_print_outcome` / `serve._write_outcome`。
- Produces: 一个可独立运行的新测试脚本（`python3 tests/test_write_parity.py`）。

- [ ] **Step 1: 写测试文件**

```python
#!/usr/bin/env python3
"""写路径对照（#77）：同一份数据、同一次改动，CLI 与 HTTP 的写后审计结果必须相同。

跑：python3 tests/test_write_parity.py

比三样：findings（规则号/级别/条目/消息）、退出码与 HTTP 状态码按同一张表对应、
落盘字节。legacy 世界没有连线端点，连线与改字段这两类用「同一 audit 回调的库调用」
当对照面——它们与 CLI 走的是同一个 commit_write。
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import canonlint  # noqa: E402
import serve  # noqa: E402
import store  # noqa: E402

BODY = "正文" * 120
FINDING_RE = re.compile(r"^(\S+) (error|warning|info) (\S+): (.*)$")
# 情形 → (CLI 退出码, HTTP 状态码)
STATUS = {"ok_new": (0, 201), "ok": (0, 200), "audit_failed": (1, 422),
          "invalid": (2, 400)}


def card(entry_id: str, *, layer: str | None = None,
         load_bearing: bool = False, status: str = "canon") -> str:
    meta = [f"id: {entry_id}", f"title: {entry_id}", "type: item", "author: t",
            "date: 2026-01-01", f"status: {status}",
            f"load_bearing: {'true' if load_bearing else 'false'}"]
    if layer:
        meta.append(f"layer: {layer}")
    meta += ["canon_refs: []", "conflicts_with: []", "depends_on: []",
             "superseded_by: null", "ai_assisted: false"]
    return "---\n" + "\n".join(meta) + f"\n---\n\n{BODY}\n"


def make_world(td: Path, name: str, entries: dict[str, str]) -> Path:
    root = td / name
    (root / "entries" / "items").mkdir(parents=True)
    for eid, text in entries.items():
        (root / "entries" / "items" / f"{eid}.md").write_text(text, encoding="utf-8")
    return root


def empty_world(td: Path, name: str) -> Path:
    root = td / name
    (root / "entries").mkdir(parents=True)
    return root


def cli(argv: list[str]) -> tuple[int, str, str]:
    """在进程内跑 CLI 的真实接线（canonlint.main），返回 (退出码, stdout, stderr)。"""
    out, err = io.StringIO(), io.StringIO()
    old = sys.argv
    sys.argv = ["canonlint", *argv]
    try:
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = canonlint.main()
    finally:
        sys.argv = old
    return rc, out.getvalue(), err.getvalue()


def cli_findings(stderr: str) -> list[tuple]:
    return [m.groups() for line in stderr.splitlines()
            if (m := FINDING_RE.match(line))]


def post(base: str, path: str, payload: dict) -> tuple[int, bytes]:
    req = urllib.request.Request(
        base + path, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as res:
            return res.status, res.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def http_findings(body: bytes) -> list[tuple]:
    data = json.loads(body or b"{}")
    return [(f["rule"], f["level"], f["entry"], f["message"])
            for f in data.get("findings", [])]


def tree_bytes(world: Path) -> dict[str, bytes]:
    return {p.relative_to(world).as_posix(): p.read_bytes()
            for p in sorted((world / "entries").rglob("*")) if p.is_file()}


def serve_world(world: Path):
    httpd = serve.make_server(world, "127.0.0.1", 0, quiet=True, writable=True)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}"


def assert_parity(case: str, expect: str, cli_world: Path, cli_rc: int,
                  cli_err: str, other_world: Path, other_code: int,
                  other_findings: list[tuple]) -> None:
    want_rc, want_http = STATUS[expect]
    assert cli_rc == want_rc, f"{case}: CLI 退出码 {cli_rc}，应为 {want_rc}\n{cli_err}"
    assert other_code == want_http, f"{case}: 对照面状态 {other_code}，应为 {want_http}"
    assert cli_findings(cli_err) == other_findings, (
        f"{case}: findings 不一致\nCLI: {cli_findings(cli_err)}\n"
        f"对照: {other_findings}")
    assert tree_bytes(cli_world) == tree_bytes(other_world), (
        f"{case}: 落盘字节不一致\nCLI: {sorted(tree_bytes(cli_world))}\n"
        f"对照: {sorted(tree_bytes(other_world))}")


def check_建卡_合法():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a, b = empty_world(td, "cli"), empty_world(td, "http")
        rc, _out, err = cli(["new", "location", "灰港", "--id", "grey-harbor",
                             "--root", str(a)])
        httpd, base = serve_world(b)
        try:
            code, body = post(base, "/api/entry",
                              {"type": "location", "title": "灰港",
                               "id": "grey-harbor"})
        finally:
            httpd.shutdown()
            httpd.server_close()
        assert_parity("建卡合法", "ok_new", a, rc, err, b, code, http_findings(body))


def check_建卡_写后红():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a, b = empty_world(td, "cli"), empty_world(td, "http")
        rc, _out, err = cli(["event", "transfer", "--by", "jia", "--root", str(a)])
        httpd, base = serve_world(b)
        try:
            code, body = post(base, "/api/event",
                              {"event_kind": "transfer", "by": ["jia"]})
        finally:
            httpd.shutdown()
            httpd.server_close()
        assert_parity("缺腿事件", "audit_failed", a, rc, err, b, code,
                      http_findings(body))
        assert any(f[0] == "CA702" for f in cli_findings(err)), err


def _link_parity(case: str, expect: str, entries: dict[str, str],
                 src: str, dst: str, kind: str = "resource") -> None:
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        a = make_world(td, "cli", entries)
        b = make_world(td, "lib", entries)
        rc, _out, err = cli(["link", src, dst, "--kind", kind, "--root", str(a)])
        out = store.cmd_link(b, src, dst, kind, False,
                             kind_choices=canonlint.KIND_INITIAL_SET,
                             audit=canonlint.write_audit())
        assert_parity(case, expect, a, rc, err, b, out.code, list(out.findings))


def check_连线_自指():
    _link_parity("自指", "audit_failed", {"jia": card("jia")}, "jia", "jia")


def check_连线_双卡成环():
    _link_parity("双卡成环", "audit_failed",
                 {"jia": card("jia"), "yi": card("yi")}, "jia", "yi")


def check_连线_层级倒挂():
    # CA501：源卡承重且层级序号低于目标卡时报错（geo 序号 0 < fiscal 序号 4）
    _link_parity("层级倒挂", "audit_failed",
                 {"jia": card("jia", layer="geo", load_bearing=True),
                  "yi": card("yi", layer="fiscal", load_bearing=True)},
                 "jia", "yi")


def check_连线_合法边():
    _link_parity("合法边", "ok", {"jia": card("jia"), "yi": card("yi")},
                 "jia", "yi")


def check_连线_旧错不误伤():
    """世界里本来就有 error 时，合法边照样写——只拦新增。"""
    broken = card("broken").replace("canon_refs: []", "canon_refs:\n  - nobody")
    _link_parity("旧错并存", "ok",
                 {"jia": card("jia"), "yi": card("yi"), "broken": broken},
                 "jia", "yi")


def check_改字段_合法迁移():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        entries = {"jia": card("jia", status="draft")}
        a, b = make_world(td, "http", entries), make_world(td, "lib", entries)
        httpd, base = serve_world(a)
        try:
            code, body = post(base, "/api/status", {"id": "jia", "status": "trial"})
        finally:
            httpd.shutdown()
            httpd.server_close()
        out = store.set_fields(b, "jia", {"status": "trial"},
                               audit=canonlint.write_audit())
        assert_parity("draft→trial", "ok", a, out.code, "", b, code,
                      http_findings(body))


def check_改字段_非法迁移():
    with tempfile.TemporaryDirectory() as td:
        td = Path(td)
        entries = {"jia": card("jia", status="draft")}
        a, b = make_world(td, "http", entries), make_world(td, "lib", entries)
        httpd, base = serve_world(a)
        try:
            code, body = post(base, "/api/status", {"id": "jia", "status": "canon"})
        finally:
            httpd.shutdown()
            httpd.server_close()
        out = store.set_fields(b, "jia", {"status": "canon"},
                               audit=canonlint.write_audit())
        assert_parity("draft→canon 跳级", "invalid", a, out.code, "", b, code,
                      http_findings(body))


CHECKS = [
    ("建卡：合法卡 CLI 与 HTTP 同结果", check_建卡_合法),
    ("建卡：写后红的卡 CLI 与 HTTP 同结果", check_建卡_写后红),
    ("连线：自指回滚且两边一致", check_连线_自指),
    ("连线：双卡成环回滚且两边一致", check_连线_双卡成环),
    ("连线：层级倒挂回滚且两边一致", check_连线_层级倒挂),
    ("连线：合法边两边一致", check_连线_合法边),
    ("连线：世界有旧错时合法边照样写", check_连线_旧错不误伤),
    ("改字段：合法迁移两边一致", check_改字段_合法迁移),
    ("改字段：非法迁移两边一致", check_改字段_非法迁移),
]


def main() -> int:
    failed = 0
    for name, fn in CHECKS:
        try:
            fn()
        except AssertionError as e:
            print(f"FAIL {name}: {e}")
            failed += 1
        except Exception as e:  # noqa: BLE001 —— 任何异常都是失败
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
```

- [ ] **Step 2: 跑测试确认绿（并核对夹具世界本身是干净的）**

Run: `python3 tests/test_write_parity.py`
Expected: 末行 `9 项检查 | 全部通过`。
如果「合法边」「合法迁移」红在 `audit_failed`，先确认夹具卡自身没有 error：`python3 canonlint.py <临时世界> --json` 看 findings；修夹具字段（例如缺必填项、body 长度），**不要**放宽断言。

「层级倒挂」的方向按判定器实现写：源卡承重且层级序号低于目标卡时报 CA501（`judges/ca/chain.py` 的 `check_ca501`），`resource` 在物质族词表 `KIND_INITIAL_SET` 里（`judges/ca/vocab.py`），所以 `geo`（序号 0）依赖 `fiscal`（序号 4）会红。

- [ ] **Step 3: 变异验证（每把新锁都要真的看到红）**

本步之前工作区必须已提交（Task 4 的 commit）。逐处变异、跑 `python3 tests/test_write_parity.py` 与 `python3 tests/test_store.py`、确认变红、再用**反向的精确编辑**还原（不要用 `git checkout <文件>`）：

1. `store/write.py` 的 `commit_write`：把 `if not new_errors:` 改成 `if True:`（不再判红）→ 期望 `test_write_parity` 的「写后红」「自指」「成环」「倒挂」变红。
2. `commit_write`：把 `baseline = _error_signatures(audit(root))` 改成 `baseline = frozenset()`（不取基线）→ 期望「旧错不误伤」变红。
3. `commit_write`：把 `if not unlink_if_unchanged(path, written):` 改成 `if False:`（删前不校验）→ 期望 `test_store` 的「审计窗口里第三方改过文件」变红。

每处还原后再跑一次确认回到全绿。

- [ ] **Step 4: 提交**

```bash
git add tests/test_write_parity.py
git commit -m "新增写路径对照测试：CLI 与 HTTP 的 findings、退出码与落盘字节一致（#77）"
```

---

### Task 6: 文档同步与全量验收

**Files:**
- Modify: `store/README.md`（公开接口段与现 117-118 行对 `cmd_link` 提示语的描述）
- Modify: `docs/使用参考/第一次读.md`（现 84 行附近的 `link` 输出块）
- Modify: `README.md`（命令说明里若提到「不走审计路径」或那句提示）
- Modify: `docs/设计路线/superpowers/specs/2026-12-22-write-path-unify-design.md`（状态「草案」→「现行」）
- Modify: `docs/README.md`（规格那一行的状态与摘要）

**Interfaces:**
- Consumes: Task 1-5 的实际行为与实测数字。
- Produces: 与代码一致的现行文档。

- [ ] **Step 1: 按实测改文档**

- `store/README.md`：公开接口里加 `commit_write` / `WriteOutcome`，把 `set_fields` 的返回值从 `(退出码, 消息)` 改成 `WriteOutcome`；删掉 117-118 行对「`cmd_link` 结尾那句『记得跑 canonlint 检查这条边是否合法』」的描述，改成「写完即审、红则回滚由 `commit_write` 统一负责」。
- `docs/使用参考/第一次读.md`：84 行附近的输出块删掉「记得跑 canonlint 检查这条边是否合法（层级方向/环/状态）」这一行；如需说明，补一句「写完即审，这条边若不合法会被回滚」。
- `README.md`：先 `grep -n "不走审计\|记得跑 canonlint" README.md`，有就按实测改。
- 规格文件：首行状态改「现行」，并把第 9 节「实施顺序」标为已执行。
- `docs/README.md`：规格那一行状态改「现行」，摘要与「权威与更新触发」按实测同步。

- [ ] **Step 2: 跑文档对账**

Run: `python3 tests/test_docs.py`
Expected: 15 项（或实测项数）全部通过；数字不符时以实测修文档，不改测试。

- [ ] **Step 3: 跑七套回归**

```bash
python3 tests/run_tests.py
python3 tests/test_schema.py
python3 tests/test_store.py
python3 tests/test_serve.py
python3 tests/test_docs.py
python3 classlint/tests/run_tests.py
python3 tests/test_unified.py
python3 tests/test_write_parity.py
```

Expected: 全部通过（末行「全部通过」）。有红先修红，不带着红提交。

- [ ] **Step 4: 提交**

```bash
git add store/README.md docs/使用参考/第一次读.md README.md docs/设计路线/superpowers/specs/2026-12-22-write-path-unify-design.md docs/README.md
git commit -m "文档同步：写路径统一为单一入口与统一判红口径（#77、#70）"
```

- [ ] **Step 5: 收尾**

`git status` 确认工作区干净；把 `tests/test_write_parity.py` 加进 CI（`.github/workflows/` 里与其它测试脚本并列，先看现有写法再照抄一行）；在 issue #77 / #70 下留实施结论（不推送、不合并，等作者发话）。
