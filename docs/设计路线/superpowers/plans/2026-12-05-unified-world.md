# Unified World Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在不改变两套协议与旧世界行为的前提下，交付一个可审计、可迁移、可写入、可展示的 canonlint/classlint 统一世界。

**Architecture:** 每个 Markdown 文件只解析为 RawEntry 一次，由统一索引共享 id；CA 与 CL/PE 分别构造判定视图，再由组合 Registry 和显式结构规则归属表调度。统一写事务放在应用编排层，store 继续只提供无理论的原子写原语。

**Tech Stack:** Python 3.12/3.14、PyYAML、标准库 dataclasses/argparse/http.server、原生 JavaScript、现有逐字节快照与普通 Python 测试脚本；不新增依赖。

**Spec:** `docs/设计路线/superpowers/specs/2026-12-05-unified-world-design.md`

> 状态：历史。17 项任务已全部执行并提交；保留红绿验证与验收记录。

## Global Constraints

- 统一产品名为 `canonlint`；不新增第三品牌命令，不恢复“事件唯一、实体卡消亡”的 2.0 路线。
- 统一世界必须由 `world.yaml` 显式声明 `model: unified`、`layout: entries`，并启用 `core-ca/core-cl/pe`；`econ` 只能显式追加。
- CA、classlint、契约和产品版本分别管理；既有 CA/CL/PE 规则编号不得重排或改名。
- `store/` 不得 import `judges/`；写事务的审计编排必须放应用层。
- 非治理卡继续宽松 `depends_on`，PE 必须读取宽松全图；治理卡的 `kind/critical` 继续必填。
- 旧 CA 与 classlint 世界的 stdout、stderr、JSON、Finding 顺序和退出码保持既有契约；任何有意协议改判单独提交并同步版本、修订史和快照。
- 统一 Finding 的结构根因只报一次；稳定排序键不得被当作世界内时序。
- 旧 CLI 至少保留一个完整发布周期；原有两套测试语料不得原地覆盖。
- 保留 `canonlint (3.12/3.14)` 与 `classlint (3.12/3.14)` 四个受保护检查名。
- 不引入新依赖、动态插件发现、热重载、LLM、前端框架或并行第二份账本。
- 执行前必须先使用 `superpowers:using-git-worktrees` 建立隔离工作区；所有提交使用中文一句话，测试不绿不提交。

## Review Focus

1. **坏卡导致全审计无输出**：`event_kind` 为 list/dict、唯一卡缺/坏 id 时，审计、ledger、export 都必须留下其他结果；由 Task 2 的矩阵测试钉住。
2. **同刻历史被 id 操纵**：transform 端点与 CA703 在换事件 id 后必须保持语义；由 Task 3 的置换测试钉住。
3. **混合卡片被重审或漏审**：治理卡、非治理卡、flow、moment、个人关系同时出现时，结构错误应恰好报一次且 PE 仍见全图；由 Task 6、7、8 的归属矩阵测试钉住。
4. **迁移静默选边或损坏源数据**：共有 id 未确认、字段冲突未裁决、输出目录非空时不得写入；由 Task 10、11 的冲突与文件系统测试钉住。
5. **写入产生跨卡错误或自我授权**：新增 PE error 必须原子回滚，frontmatter 中的 `x-fast-lane` 不得解锁状态迁移；由 Task 12、13、14 的真实 CLI/HTTP 测试钉住。
6. **接口缓存透出旧配置**：`world.yaml`、Pack 或 PE 开关变化后不得命中旧导出；由 Task 9 的缓存失效测试钉住。

## File Structure

| 文件 | 责任 |
|---|---|
| `unified/config.py` | `WorldConfig`、`Profile`、manifest 校验和 profile 识别 |
| `unified/model.py` | `WorldSources`、`WorldViews`、RawEntry 扫描、治理判定与双视图构造 |
| `unified/audit.py` | `UnifiedResult`、组合日程、退出码所需的完整审计结果 |
| `unified/cli.py` | `check/migrate/graph/view/fork` 的统一 CLI；旧 CLI 只作薄转发 |
| `unified/export.py` | Pack 元数据、class `facets`、统一导出与缓存配置指纹 |
| `unified/migrate.py` | 双源冲突计划、resolutions 校验、安全输出和迁移差分 |
| `unified/write.py` | 写前/写后审计差集、通用卡片写入、link/update、回滚 |
| `unified/projections.py` | 统一 graph/timeline 数据和 Git 反事实分支投影 |
| `store/governance.py` | 仓库宪章的窄解析与快速通道授权来源 |
| `judges/cl/model.py` | 从 classlint 驱动抽出的 `Entry` 与 `World`，供旧引擎和统一视图共用 |
| `judges/cl/mentions.py` | 别名注册与正文 mentions，供旧 JSON 与统一 facets 共用 |
| `judges/coverage.py` | `Skip` 收集、分桶和人读/JSON 覆盖报告，不 import 规则实现 |
| `ledger.py` | 单一 `Endpoint`/`endpoint_boundaries()` 事实源及存在窗口 |
| `judges/ca/ledger.py` | CA703 同刻分组、CA714 消费统一端点事实源 |
| `judges/registry.py` | `world` 组合选择域、Pack 输入字段并集与公开校验 |
| `judges/model.py` | Pack 的独立 `input_fields` 元数据 |
| `judges/ca/pack.py` | CA 分域日程和显式代理声明 |
| `judges/cl/pack.py` | CL 专属日程和专属引用检查 |
| `canonlint.py` | 旧 CA 行为、公开 `load_packs`、统一命令薄转发 |
| `classlint/classlint.py` | 旧 class 行为与兼容 re-export |
| `serve.py` | 统一/旧导出与写路由复用、配置感知缓存 |
| `web/index.html`、`wgp-client.js` | Pack 诊断、facets 和统一事件主视图 |
| `tests/test_unified.py` | 新增统一世界的独立回归入口，沿用现有 CHECKS 风格 |
| `tests/run_tests.py`、`classlint/tests/run_tests.py` | 旧规则缺陷的最小反例与既有兼容回归 |
| `tests/migrations/` | 沙丘、冰火 resolutions 与迁移差分基线 |
| `docs/使用参考/统一世界.md` | manifest、迁移、CLI/HTTP、写路径的用户合同 |

---

### Task 1: 记录规格并同步最新 main

**Files:**
- Modify: `docs/README.md`
- Create: `docs/设计路线/superpowers/specs/2026-12-05-unified-world-design.md`
- Create: `docs/设计路线/superpowers/plans/2026-12-05-unified-world.md`

**Interfaces:**
- Consumes: 已批准的规格、当前未提交的规格/计划文档、`origin/main`。
- Produces: 包含 1.4 和本设计的干净集成基线；后续任务只从该基线分叉。

- [ ] **Step 1: 验证 1.4 已在 main 中且规格无占位符**

Run:

```bash
git merge-base --is-ancestor c9f2b18 origin/main
python3 - <<'PY'
from pathlib import Path
for name in (
    'docs/设计路线/superpowers/specs/2026-12-05-unified-world-design.md',
    'docs/设计路线/superpowers/plans/2026-12-05-unified-world.md',
):
    text = Path(name).read_text(encoding='utf-8')
    bad = ('T'+'B'+'D', 'T'+'O'+'D'+'O')
    assert all(p not in text for p in bad), name
PY
```

Expected: 两条命令均成功，确认不再合入已消失的 `origin/2.0`。

- [ ] **Step 2: 合并 main 并只解决文档索引冲突**

Run:

```bash
git merge --no-ff origin/main
```

若 `docs/README.md` 冲突，以 main 的最新索引为底，保留本规格和本计划两行，分类均为 `设计路线`，状态均为 `草案`。不得用整文件覆盖抹掉 main 新增的功能底账。

- [ ] **Step 3: 重跑最新基线**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tests/run_tests.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_schema.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_store.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_serve.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_docs.py
PYTHONDONTWRITEBYTECODE=1 python3 classlint/tests/run_tests.py
PYTHONDONTWRITEBYTECODE=1 python3 spine/tests/run_tests.py
```

Expected: 七套全绿；若 main 已前进，记录新的提交号与实测项数，不沿用旧数字。

- [ ] **Step 4: 提交基线与两份设计材料**

```bash
git add docs/README.md docs/设计路线/superpowers/specs/2026-12-05-unified-world-design.md docs/设计路线/superpowers/plans/2026-12-05-unified-world.md
git commit -m "记录统一世界设计与实施计划并同步 1.4 基线"
```

### Task 2: 坏卡隔离与空索引日程修复

**Files:**
- Modify: `ledger.py:92-95`
- Modify: `judges/ca/pack.py:183-261`
- Modify: `judges/cl/pack.py:53-100`
- Modify: `tests/run_tests.py`
- Test: `tests/run_tests.py`

**Interfaces:**
- Consumes: `EventView.kind`、现有 `run_entry` 适配器、`verify_schedule`。
- Produces: `is_complete_event()` 对任意 YAML 值安全；单卡规则异常转成 CA100；空索引不错报 CA503 死规则。

- [ ] **Step 1: 写三个失败反例**

在 `tests/run_tests.py` 新增：

```python
def check_bad_event_kind_and_empty_index_are_isolated():
    problems = []
    for bad_id in ('[transfer]', '{transfer: true}'):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / 'entries').mkdir()
            (root / 'entries/ev.md').write_text(
                '---\nid: ev\ntitle: ev\ntype: event\nevent_kind: ' + bad_id + '\n---\n',
                encoding='utf-8')
            audit_rc, audit_out, audit_err = run_case([str(root)])
            if audit_rc != 1 or 'CA102' not in audit_out or 'Traceback' in audit_err:
                problems.append((bad_id, 'audit', audit_rc, audit_out, audit_err))
            ledger_rc, ledger_out, ledger_err = run_case(['ledger', str(root)])
            if ledger_rc != 0 or 'Traceback' in ledger_err:
                problems.append((bad_id, 'ledger', ledger_rc, ledger_out, ledger_err))
            export_rc, export_out, export_err = run_case(['export', str(root)])
            if export_rc != 0 or 'CA102' not in export_out or 'Traceback' in export_err:
                problems.append((bad_id, 'export', export_rc, export_out, export_err))
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / 'entries').mkdir()
        (root / 'entries/bad.md').write_text(
            '---\nid: 123\ntitle: bad\ntype: item\n---\n', encoding='utf-8')
        rc, out, err = run_case([str(root)])
        if rc != 1 or 'CA105' not in out or 'RegistryError' in err:
            problems.append(('empty-index', rc, out, err))
    return problems
```

- [ ] **Step 2: 运行并确认失败模式**

Run: `python3 -c "from tests.run_tests import check_bad_event_kind_and_empty_index_are_isolated as c; assert not c(), c()"`.

Expected: list/dict 触发 TypeError；唯一坏 id 触发 CA503 日程 RegistryError。

- [ ] **Step 3: 实现类型守卫、单卡异常隔离和空索引条件**

`ledger.py`：

```python
def is_complete_event(v: EventView) -> bool:
    return isinstance(v.kind, str) and v.kind in EVENT_KINDS
```

`judges/ca/pack.py` 在 `run_entry` 中隔离单卡异常，不掩盖 Registry 元数据错误：

```python
try:
    return rule.check(entry, entry.rel, add, **kwargs)
except RegistryError:
    raise
except Exception as exc:
    run_entry('CA100', entry)
    emit('CA100', 'error', entry.rel,
         f'规则 {rule_id} 无法处理该条目：{type(exc).__name__}: {exc}')
    return None
```

`apply_core_ca` 的 `verify_schedule` 改用 `check_missing=bool(index)`；`unknown` 调度仍照常校验。`judges/cl/pack.py` 的条目规则使用同样的单卡隔离，但映射为 CL100，旧正常输出不变。

- [ ] **Step 4: 重跑反例与六套旧回归**

Run: 上述 focused 命令，再运行 `tests/run_tests.py`、`tests/test_schema.py`、`tests/test_store.py`、`tests/test_serve.py`、`tests/test_docs.py`、`classlint/tests/run_tests.py`。

Expected: 主审计和 export 有 CA102、ledger 不崩溃、唯一坏 id 有 CA105，其余六套全绿。

- [ ] **Step 5: 提交**

```bash
git add ledger.py judges/ca/pack.py judges/cl/pack.py tests/run_tests.py
git commit -m "隔离坏卡判定异常并修正空索引日程"
```

### Task 3: 统一端点事实源、同刻 CA703 与协议 1.35

**Files:**
- Modify: `ledger.py`
- Modify: `judges/ca/ledger.py:140-177,524-576`
- Modify: `canonlint.py:50`
- Modify: `PROTOCOL.md`
- Modify: `docs/设计路线/协议修订史.md`
- Modify: `docs/使用参考/给前端的说明.md`
- Test: `tests/run_tests.py`

**Interfaces:**
- Consumes: `ordered_events()` 的稳定事件视图。
- Produces: `Endpoint`、`endpoint_boundaries(index)`；CA714 与 `existence_windows()` 共用同一边界序列；CA703 同刻分组。

- [ ] **Step 1: 写 transform 与 id 置换失败测试**

新增 `check_endpoint_boundaries_and_ca703_are_order_independent()`，辅助函数也一并写入 `tests/run_tests.py`：

```python
import yaml


def put_probe_card(root, meta):
    base = {
        'title': meta['id'], 'author': 'probe', 'date': '2026-01-01',
        'status': 'draft', 'load_bearing': False, 'canon_refs': [],
        'conflicts_with': [], 'depends_on': [], 'superseded_by': None,
        'ai_assisted': False,
    }
    base.update(meta)
    directory = 'events' if base['type'] == 'event' else 'items'
    path = root / 'entries' / directory / f"{base['id']}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\n' + yaml.safe_dump(base, sort_keys=False) + '---\n正文。',
                    encoding='utf-8')


def make_endpoint_world_and_run(name):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for eid in ('a', 'b', 'c'):
            put_probe_card(root, {'id': eid, 'type': 'item'})
        events = {
            'second-transform': [
                {'id': 't1', 'type': 'event', 'event_kind': 'transform',
                 'object': ['a'], 'result': ['b'], 'when': '1', 'when_sort': 1},
                {'id': 't2', 'type': 'event', 'event_kind': 'transform',
                 'object': ['a'], 'result': ['c'], 'when': '2', 'when_sort': 2},
            ],
            'result-reborn': [
                {'id': 't1', 'type': 'event', 'event_kind': 'transform',
                 'object': ['a'], 'result': ['b'], 'when': '1', 'when_sort': 1},
                {'id': 'b1', 'type': 'event', 'event_kind': 'birth',
                 'object': ['b'], 'when': '2', 'when_sort': 2},
            ],
            'shared-result': [
                {'id': 't1', 'type': 'event', 'event_kind': 'transform',
                 'object': ['a'], 'result': ['b'], 'when': '1', 'when_sort': 1},
                {'id': 't2', 'type': 'event', 'event_kind': 'transform',
                 'object': ['c'], 'result': ['b'], 'when': '2', 'when_sort': 2},
            ],
            'self-transform': [
                {'id': 't1', 'type': 'event', 'event_kind': 'transform',
                 'object': ['a'], 'result': ['a'], 'when': '1', 'when_sort': 1},
            ],
        }[name]
        for meta in events:
            put_probe_card(root, meta)
        return run_case([str(root)])


def semantic_ca703(ids):
    import canonlint
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        for eid in ('gem', 'x', 'y', 'z'):
            put_probe_card(root, {'id': eid, 'type': 'item' if eid == 'gem' else 'character'})
        put_probe_card(root, {'id': 'h', 'type': 'character', 'status': 'canon',
                              'owns': ['gem']})
        put_probe_card(root, {'id': 'ev-create', 'type': 'event', 'event_kind': 'create',
                              'object': ['gem'], 'when': '1', 'when_sort': 1})
        first, second = ids
        put_probe_card(root, {
            'id': first, 'type': 'event', 'event_kind': 'transfer',
            'by': ['h'], 'from': ['x'], 'to': ['y'], 'object': ['gem'],
            'when': '2', 'when_sort': 2,
        })
        put_probe_card(root, {
            'id': second, 'type': 'event', 'event_kind': 'transfer',
            'by': ['h'], 'from': ['y'], 'to': ['z'], 'object': ['gem'],
            'when': '2', 'when_sort': 2,
        })
        _, _, findings, _ = canonlint.run(root, 0.85, [])
        return sorted((f.rule, f.level,
                       f.message.replace('aa', '<id>').replace('zz', '<id>'))
                      for f in findings if f.rule == 'CA703')


def check_endpoint_boundaries_and_ca703_are_order_independent():
    problems = []
    for name in ('second-transform', 'result-reborn', 'shared-result', 'self-transform'):
        rc, out, err = make_endpoint_world_and_run(name)
        if rc != 1 or 'CA714' not in out or 'Traceback' in err:
            problems.append((name, rc, out, err))
    first = semantic_ca703(('aa', 'bb'))
    second = semantic_ca703(('zz', 'bb'))
    if first != second:
        problems.append(('id-permutation', first, second))
    return problems
```

这四种 transform 分别覆盖二次转化、result 再生、result 撞车和自转化；同刻转账覆盖链式来源在改名后的判定不变性。

- [ ] **Step 2: 确认旧实现漏报且 id 改变结论**

Run focused 命令。Expected: transform 三类静默、自转化静默、CA703 随 id 改变警告对象或数量。

- [ ] **Step 3: 提取单一 Endpoint 序列并让两条规则消费**

`ledger.py` 新增：

```python
@dataclass(frozen=True)
class Endpoint:
    kind: str
    obj: str
    when_sort: float
    event_id: str
    event_rel: str


def endpoint_boundaries(index):
    out = []
    for entry, view in ordered_events(index):
        starts = view.kind in ('birth', 'create')
        ends = view.kind in ('death', 'destroy')
        if starts or ends:
            for obj in dict.fromkeys(view.legs.get('object', [])):
                out.append(Endpoint('start' if starts else 'end', obj,
                                    view.when_sort, entry.id, entry.rel))
        elif view.kind == 'transform':
            for obj in dict.fromkeys(view.legs.get('object', [])):
                out.append(Endpoint('end', obj, view.when_sort, entry.id, entry.rel))
            for obj in dict.fromkeys(view.legs.get('result', [])):
                out.append(Endpoint('start', obj, view.when_sort, entry.id, entry.rel))
    return out
```

`existence_windows()` 只折叠该序列；CA714 用同一序列查绝对重复端点、严格更早的终结、result 撞车和 object/result 交集。CA703 按 `(object, when_sort)` 分组：同批共享第一笔豁免和上一严格时刻持有证据，不拿同批另一笔的 `to` 当历史；创建时间必须严格更早才豁免。批次落点不一致时保留全部候选，不按 id 选一笔。

- [ ] **Step 4: 升协议、核对有意快照并重跑六套**

将 `PROTOCOL_VERSION` 改为 `1.35`，在 `PROTOCOL.md` 与协议修订史记录 CA714 transform 账本统一及 CA703 同刻规则，文档样例版本同步为 1.35。运行：

```bash
python3 tests/run_tests.py --update
git diff tests/snapshots
```

逐行只接受 CA714/CA703 有意变化；随后跑六套，focused 测试必须全绿。

- [ ] **Step 5: 提交**

```bash
git add ledger.py judges/ca/ledger.py canonlint.py PROTOCOL.md docs/设计路线/协议修订史.md docs/使用参考/给前端的说明.md tests/run_tests.py tests/snapshots
git commit -m "统一事件端点账本并消除同刻 id 序判定"
```

### Task 4: manifest 与三种 profile 识别

**Files:**
- Create: `unified/config.py`
- Create: `unified/__init__.py`
- Create: `tests/test_unified.py`

**Interfaces:**
- Consumes: 世界根路径、现有 `classlint.yaml`、`store.layout.ENTRY_DIRS`。
- Produces: `Profile`、`WorldConfig`、`ConfigError`、`load_world_config(root)`、`require_unified_config(root)`、`detect_profile(root)`、`disabled_rules(config, registered_pe_ids)`。

- [ ] **Step 1: 建立统一测试入口并写 manifest 失败测试**

`tests/test_unified.py` 使用普通 `CHECKS` + `main()`，文件头统一放入：

```python
import contextlib
import hashlib
import json
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

import yaml
import canonlint
import store
from classlint import classlint
```

首项测试：

```python
def check_manifest_and_profiles():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / 'world.yaml').write_text(
            'model: unified\nlayout: entries\n'
            'packs: [core-ca, core-cl, pe]\nrules: {}\n', encoding='utf-8')
        cfg = load_world_config(root)
        assert cfg.model == 'unified' and cfg.layout == 'entries'
        assert cfg.packs == ('core-ca', 'core-cl', 'pe')
        assert cfg.aliases == Path('entities.yaml')
        assert detect_profile(root) == 'unified'
        (root / 'world.yaml').write_text('model: unified\nlayout: codex\n', encoding='utf-8')
        try:
            load_world_config(root)
        except ConfigError as exc:
            assert 'layout' in str(exc)
        else:
            raise AssertionError('非法 layout 被接受')
```

同时测试缺 manifest 的 CA、class 识别，以及同时存在 entries/codex 卡片时新入口报配置错误。

- [ ] **Step 2: 运行 focused 测试确认接口不存在**

Run: `PYTHONDONTWRITEBYTECODE=1 python3 tests/test_unified.py`.

Expected: ImportError `unified.config` 或 `load_world_config` 不存在。

- [ ] **Step 3: 实现严格 manifest 和 profile 识别**

```python
Profile = Literal['legacy-ca', 'legacy-class', 'unified']

@dataclass(frozen=True)
class WorldConfig:
    model: str
    layout: str
    packs: tuple[str, ...]
    name: str = ''
    rules: Mapping[str, object] = field(default_factory=dict)
    aliases: Path = Path('entities.yaml')

class ConfigError(ValueError):
    pass
```

`load_world_config` 使用 `yaml.safe_load`，要求映射、封闭键集合、`model=unified`、`layout=entries`、Pack 精确集合及 aliases 为根内相对路径。`require_unified_config` 在 manifest 缺失时抛 ConfigError，否则返回 WorldConfig。`detect_profile` 只在 unified manifest 存在时返回 unified；无 manifest 的 entries/codex 双源在新入口抛 ConfigError。`disabled_rules` 只接受已注册 PE id 和 off/False，其他 id 或值抛 ConfigError。

- [ ] **Step 4: 重跑 focused 与文档检查**

Run: `python3 tests/test_unified.py && python3 tests/test_docs.py`.

Expected: 新增测试和文档索引全绿；旧代码尚未调用新入口，无旧行为变化。

- [ ] **Step 5: 提交**

```bash
git add unified/config.py unified/__init__.py tests/test_unified.py
git commit -m "新增统一世界配置与运行模式识别"
```

### Task 5: 双视图与 class World 抽取

**Files:**
- Create: `unified/model.py`
- Create: `judges/cl/model.py`
- Create: `judges/cl/mentions.py`
- Modify: `classlint/classlint.py`
- Modify: `tests/test_unified.py`

**Interfaces:**
- Consumes: Task 4 的 `WorldConfig`、`store.parse.read_frontmatter`、`store.model.Entry`。
- Produces: `GOVERNANCE_FIELDS`、`is_governed(raw)`、`WorldSources`、`WorldViews`、`scan_sources(root)`、`build_views(sources)`、`load_entity_aliases(root, index, aliases_path=None)`；classlint 旧 `Entry/World/load_entity_aliases/body_mentions` 名字继续可导入。

- [ ] **Step 1: 写双视图与兼容失败测试**

```python
def check_dual_views_preserve_policy_and_class_graph():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        path = root / 'entries/a.md'
        path.parent.mkdir(parents=True)
        path.write_text(
            '---\nid: a\ntitle: A\ntype: faction\n'
            'depends_on: [b]\nkin: [b]\n---\n正文', encoding='utf-8')
        raw = read_frontmatter(path, root)
        assert not is_governed(raw)
        sources = scan_sources(root)
        views = build_views(sources)
        assert views.ca_entries[0].depends_on_requires_annotations is False
        assert views.class_world.find_edge('a', {'depends_on'}, 'b') is not None
        assert views.class_world.edges_of('kin')
        assert views.sources.raw_entries[0].meta is views.ca_entries[0].meta
```

再写一张含 `status` 的治理卡，断言其 CA 视图为严格注解，class 视图仍保留同一条宽松边。旧 `classlint.Entry/World` 从 `judges.cl.model` re-export 后，31 个旧世界不得变化。

- [ ] **Step 2: 运行 focused 与旧 class 测试，确认新接口缺失**

Run: `python3 tests/test_unified.py && python3 classlint/tests/run_tests.py`.

Expected: unified 接口失败；旧 class 在抽取前应作为基线通过。

- [ ] **Step 3: 实现扫描、治理判定和双视图**

```python
GOVERNANCE_FIELDS = frozenset({
    'author', 'date', 'status', 'load_bearing', 'layer',
    'superseded_by', 'ai_assisted',
})

def is_governed(raw):
    return any(key in raw.meta for key in GOVERNANCE_FIELDS)
```

`scan_sources` 用 `iter_entry_paths` + `read_frontmatter` 生成 RawEntry，按现有路径序建主索引并用 `ShapeIssue('CA114', ...)` 记录重复。`build_views` 对治理卡生成 `store.Entry`，非治理卡生成 `judges.cl.model.Entry`；CL/PE 全部生成 class Entry 和 `judges.cl.model.World`。

```python
@dataclass
class WorldSources:
    root: Path
    raw_entries: list[RawEntry]
    index: dict[str, RawEntry]
    issues: list[ShapeIssue]
    config: WorldConfig | None

@dataclass
class WorldViews:
    sources: WorldSources
    ca_entries: list[Entry]
    ca_index: dict[str, Entry]
    class_entries: list[Entry]
    class_index: dict[str, Entry]
    class_world: World

    @property
    def root(self):
        return self.sources.root

    @property
    def config(self):
        return self.sources.config
```

将 class `Entry/World` 移到 `judges/cl/model.py`，将别名函数移到 `judges/cl/mentions.py`。`load_entity_aliases` 的 `aliases_path=None` 默认仍取 `root/codex/entities.yaml`，统一世界显式传 `root / config.aliases`；`classlint/classlint.py` 仅 re-export 并继续旧调用。

- [ ] **Step 4: 重跑 focused 和 class 全量**

Run: `python3 tests/test_unified.py && python3 classlint/tests/run_tests.py && python3 tests/test_store.py`.

Expected: 双视图测试通过，31 个 class 世界及 store 边界全绿。

- [ ] **Step 5: 提交**

```bash
git add unified/model.py judges/cl/model.py judges/cl/mentions.py classlint/classlint.py tests/test_unified.py
git commit -m "抽取共享双视图与 class 世界模型"
```

### Task 6: 组合 Registry 与输入字段所有权

**Files:**
- Modify: `judges/model.py`
- Modify: `judges/registry.py`
- Modify: `judges/cl/pack.py`
- Modify: `canonlint.py:320-328`
- Modify: `serve.py:604-613,681-683`
- Modify: `tests/test_unified.py`
- Modify: `tests/run_tests.py`

**Interfaces:**
- Consumes: Task 5 的双视图、CL 字段常量和个人关系。
- Produces: `Pack.input_fields`、`Registry.input_fields`、`select_packs('world', ...)`、公开 `canonlint.load_packs`。

- [ ] **Step 1: 写组合加载和公开接口失败测试**

```python
import canonlint

def test_world_registry_loads_all_packs_and_input_fields():
    registry = select_packs('world', ['core-ca', 'core-cl', 'pe'])
    assert [p.name for p in registry.selected] == ['core-ca', 'core-cl', 'pe']
    assert 'demand' in registry.input_fields
    assert 'kin' in registry.input_fields
    assert all(not p.ca106_fields for p in registry.selected if p.name != 'econ')
    assert canonlint.load_packs is canonlint._load_packs
```

- [ ] **Step 2: 运行并确认 world 选择域和公开名失败**

Run focused 命令。Expected: `未知 Pack: world/core-ca`，且 `canonlint.load_packs` 不存在。

- [ ] **Step 3: 增加独立输入字段与 world 映射**

`judges/model.py`：

```python
@dataclass(frozen=True)
class Pack:
    name: str
    version: str
    engine: str
    ca106_fields: frozenset[str]
    rules: tuple[Rule, ...]
    input_fields: frozenset[str] = frozenset()
```

保持 `__post_init__` 同时冻结两个字段。`Registry.input_fields` 返回选择集并集；`_PACK_MODULES` 为 `world/core-ca`、`world/core-cl`、`world/pe`、`world/econ` 建立映射，Pack 自身 engine 不改。`core-cl.input_fields` 收集流量、时间线、需求、个人关系字段，`ca106_fields` 继续为空。`canonlint.load_packs = _load_packs`，serve 与测试改用公开名。

- [ ] **Step 4: 重跑 focused、Registry 矩阵和 serve 测试**

Run: `python3 tests/test_unified.py && python3 tests/run_tests.py && python3 tests/test_serve.py`.

Expected: world 加载成功，旧 canonlint/classlint 选择域、字段冲突和 HTTP 行为不变。

- [ ] **Step 5: 提交**

```bash
git add judges/model.py judges/registry.py judges/cl/pack.py canonlint.py serve.py tests/test_unified.py tests/run_tests.py
git commit -m "开放组合判定加载与统一输入字段表"
```

### Task 7: 统一结构日程与 `run_unified`

**Files:**
- Create: `unified/audit.py`
- Modify: `judges/ca/pack.py`
- Modify: `judges/cl/pack.py`
- Modify: `judges/cl/structure.py:273-299`
- Modify: `tests/test_unified.py`

**Interfaces:**
- Consumes: Task 5 的 `WorldViews`、Task 6 的组合 Registry、Task 4 的 PE 开关。
- Produces: `UnifiedResult`、`run_unified(root, dup_threshold=0.85, impact_ids=(), coverage=None)`；`apply_unified_cl()`；`check_cl105(..., include_relations=True)`。

- [ ] **Step 1: 写混合卡片归属矩阵失败测试**

在 `tests/test_unified.py` 加入可复用辅助函数：

```python
def put_card(root, name, meta, body='正文'):
    path = root / 'entries' / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('---\n' + yaml.safe_dump(meta, allow_unicode=True) + '---\n' + body,
                    encoding='utf-8')
    return path
```

新增测试，分别断言而不是只检查总数；以下两个辅助函数也供后续任务复用：

```python
def make_unified_root(rules=None):
    root = Path(tempfile.mkdtemp(prefix='unified-world-'))
    manifest = {
        'model': 'unified', 'layout': 'entries',
        'packs': ['core-ca', 'core-cl', 'pe'], 'rules': rules or {},
    }
    (root / 'world.yaml').write_text(yaml.safe_dump(manifest, sort_keys=False),
                                     encoding='utf-8')
    return root


def required_ca_meta(**changes):
    meta = {
        'id': 'x', 'title': 'X', 'type': 'faction', 'author': 'probe',
        'date': '2026-01-01', 'status': 'draft', 'load_bearing': False,
        'canon_refs': [], 'conflicts_with': [], 'depends_on': [],
        'superseded_by': None, 'ai_assisted': False,
    }
    meta.update(changes)
    return meta


def test_unified_rule_ownership_matrix():
    root = make_unified_root()
    put_card(root, 'a.md', required_ca_meta(id='a', type='faction') | {
        'depends_on': ['b'], 'extracts': ['b'], 'unknown-field': True,
    })
    put_card(root, 'b.md', {'id': 'b', 'title': 'B', 'type': 'resource'})
    result = run_unified(root)
    rules = [f.rule for f in result.findings]
    assert rules.count('CA106') == 1 and 'CL103' not in rules
    assert 'CA107' in rules and 'CL104' not in rules
    assert 'PE001' in rules

    root = make_unified_root()
    put_card(root, 'a.md', {'id': 'a', 'title': 'A', 'type': 'faction',
                            'depends_on': ['b']})
    put_card(root, 'b.md', {'id': 'b', 'title': 'B', 'type': 'resource'})
    result = run_unified(root)
    assert not any(f.rule in {'CA107', 'CL104'} for f in result.findings)
    assert result.views.class_world.find_edge('a', {'depends_on'}, 'b') is not None
```

另加 flow.from、moment.source、kin 三个悬空用例，各自只允许一条 CL105，不允许 CA401 重报；再写显式 null，只允许 CA109。

- [ ] **Step 2: 运行并确认组合调度尚不存在**

Run focused 命令。Expected: `run_unified` 不存在；若先跑全量旧引擎则会出现 CA/CL 双报。

- [ ] **Step 3: 实现 CA 分域与 CL 专属日程**

`judges/ca/pack.py` 为 `apply_core_ca` 增加可选参数：

```python
def apply_core_ca(pack, all_entries, index, issues, known_fields, emit,
                  dup_threshold=0.85, governed=None, unified=False):
    governed = governed or (lambda entry: True)
```

默认路径行为不变。unified 时：

- CA100、CA105、CA106、CA112、CA110、CA111、CA114 在所有卡运行；
- CA101、CA102(fields)、CA107、CA108、CA109(booleans) 只在 `governed(entry)` 时运行；
- CA109(schema/null) 在所有卡运行；
- `run_schema_errors` 只在治理卡运行，非治理卡交 CL104；
- 其余 CA 按原条件运行，事件阶段不被治理开关吞掉；
- `verify_schedule` 用显式 `unified_conditional` 记录未适用规则。

`judges/cl/pack.py` 新增 `apply_unified_cl`：跳过由 CA 代理的 CL100/102/103/106/107/110；CL101/104 只跑非治理卡；CL108/109 全跑；CL105 只补专属引用。`check_cl105` 增加 `include_relations=True`，unified 传 False，此时普通关系不查，但仍查个人关系、flow.from/to、moment/shift 的 source/affects。

`unified/audit.py`：

```python
@dataclass
class UnifiedResult:
    views: WorldViews
    findings: list[Finding]
    reports: list[dict]
    disabled: set[str]
    packs: tuple[Pack, ...]


def run_unified(root, dup_threshold=0.85, impact_ids=(), coverage=None):
    config = require_unified_config(root)
    views = build_views(scan_sources(root))
    registry = select_packs('world', config.packs)
    findings = []
    emit = lambda rule, level, rel, message: findings.append(
        Finding(rule, level, rel, message))
    core_ca = next(p for p in registry.selected if p.name == 'core-ca')
    apply_core_ca(core_ca, views.ca_entries, views.ca_index,
                  views.sources.issues, registry.input_fields, emit,
                  dup_threshold=dup_threshold, governed=is_governed, unified=True)
    core_cl = next(p for p in registry.selected if p.name == 'core-cl')
    apply_unified_cl(core_cl, views, emit)
    disabled = disabled_rules(config, {
        rule.id for p in registry.selected if p.name == 'pe' for rule in p.rules})
    pe = next(p for p in registry.selected if p.name == 'pe')
    apply_pe(pe, views.class_world, disabled, emit)
    for pack in registry.selected:
        if pack.name not in {'core-ca', 'core-cl', 'pe'}:
            _apply_registry_pack(pack, views.ca_index, findings, Path(root))
    findings.sort(key=lambda f: (LEVEL_ORDER[f.level], f.rule, f.entry, f.message))
    reports = apply_core_ca_reports(core_ca, views.ca_index, list(impact_ids),
                                    entries=views.ca_entries) if impact_ids else []
    return UnifiedResult(views, findings, reports, disabled, registry.selected)
```

- [ ] **Step 4: 重跑归属矩阵和旧回归**

Run: `python3 tests/test_unified.py && python3 tests/run_tests.py && python3 classlint/tests/run_tests.py`.

Expected: 混合卡恰好一条结构 finding，PE 见宽松边，旧日程与旧快照不变。

- [ ] **Step 5: 提交**

```bash
git add unified/audit.py judges/ca/pack.py judges/cl/pack.py judges/cl/structure.py tests/test_unified.py
git commit -m "接入统一分域判定日程"
```

### Task 8: 统一 `canonlint check`、JSON 与退出码

**Files:**
- Create: `unified/cli.py`
- Modify: `canonlint.py`
- Modify: `tests/test_unified.py`

**Interfaces:**
- Consumes: `detect_profile`、`run_unified`、旧 `classlint.cmd_check`。
- Produces: `unified.cli.main(argv)`、`run_legacy_ca_check(root: Path, strict: bool, dup_threshold: float, as_json: bool, impact_ids: list[str], pack_names: list[str]) -> int`；旧 `canonlint.main()` 仅在 `check/migrate/graph/view/fork` 时薄转发。

- [ ] **Step 1: 写真实 CLI 失败测试**

```python
def run_cli(args):
    process = subprocess.run([sys.executable, 'canonlint.py', *args],
                             capture_output=True, text=True)
    return process.returncode, process.stdout, process.stderr


def test_check_json_and_exit_matrix():
    root = make_unified_root(rules={'PE003': 'off'})
    rc, out, err = run_cli(['check', str(root), '--json'])
    data = json.loads(out)
    assert rc == 3 and data['rules_disabled'] == ['PE003']
    assert data['judgement_complete'] is False
    assert data['protocol_version'] == canonlint.PROTOCOL_VERSION
    assert data['classlint_version'] == classlint.VERSION

    rc2, out2, _ = run_cli(['check', str(root), '--json', '--accept-disabled-rules'])
    assert rc2 == 0 and not err
    rc3, _, _ = run_cli(['check', str(root), '--strict', '--accept-disabled-rules'])
    assert rc3 == 1 if any(f['level'] == 'warning' for f in data['findings']) else 0
```

另测配置错误为 2、error 为 1、无错为 0；旧 `canonlint <world>` 与 `classlint check` 快照不得改变。

- [ ] **Step 2: 运行并确认 `check` 被旧解析器误当路径**

Run focused 命令。Expected: 旧 CLI 报“不是目录”或 unified.cli 不存在。

- [ ] **Step 3: 实现薄转发和统一输出**

`canonlint.py` 在任何旧命令解析前：

```python
if len(sys.argv) > 1 and sys.argv[1] in {'check', 'migrate', 'graph', 'view', 'fork'}:
    from unified.cli import main as unified_main
    return unified_main(sys.argv[1:])
```

`unified/cli.py` 使用独立 argparse。unified 调用 `run_unified`；legacy-class 调用现有 `classlint.cmd_check`；legacy-ca 调用从旧 main 提取的 `run_legacy_ca_check`，避免复制输出逻辑。统一 JSON 包含两协议版本、Pack 列表、findings、reports、rules_disabled、judgement_complete 和 entries 数量。

退出码严格按 2 → 1 → 3 → 0 优先级；`--strict` 不改 Finding。

- [ ] **Step 4: 重跑 CLI 矩阵与旧快照**

Run: `python3 tests/test_unified.py && python3 tests/run_tests.py && python3 classlint/tests/run_tests.py`.

Expected: 统一矩阵通过，旧 stdout/stderr/退出码不变。

- [ ] **Step 5: 提交**

```bash
git add unified/cli.py canonlint.py tests/test_unified.py
git commit -m "增加统一检查入口与退出码合同"
```

### Task 9: 统一 export、facets 与配置感知 HTTP 缓存

**Files:**
- Create: `unified/export.py`
- Modify: `canonlint.py`
- Modify: `serve.py:154-170,337-342,604-628`
- Modify: `wgp-client.js`
- Modify: `tests/test_unified.py`
- Modify: `tests/test_serve.py`

**Interfaces:**
- Consumes: `UnifiedResult.views/findings/reports/disabled/packs`、`canonlint.build_export`、class facets/mentions。
- Produces: `export_unified(root)`、`facets_for_entry(raw, class_entry, aliases)`、配置感知缓存键；旧 `export_world` 签名不变。

- [ ] **Step 1: 写导出与缓存失败测试**

```python
def make_unified_root_with_flow_and_aliases():
    root = make_unified_root()
    put_card(root, 'capital.md', {'id': 'capital', 'title': '王都', 'type': 'location'})
    put_card(root, 'flow-grain.md', {
        'id': 'flow-grain', 'title': '粮线', 'type': 'flow',
        'line': 'logistics', 'from': 'capital', 'to': 'capital',
        'what': 'grain', 'amount': 10, 'unit': '石',
    }, body='王都的粮线')
    (root / 'entities.yaml').write_text(
        'entities:\n  capital:\n    aliases: [王都]\n', encoding='utf-8')
    return root


@contextlib.contextmanager
def running_server(root, writable=False, **server_kwargs):
    import serve
    httpd = serve.make_server(root, '127.0.0.1', 0, writable=writable,
                              **server_kwargs)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        yield f'http://127.0.0.1:{httpd.server_address[1]}'
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()


def get_json(base, route):
    with urllib.request.urlopen(base + route) as response:
        return json.loads(response.read())


def write_world_rules(root, rules):
    config = yaml.safe_load((root / 'world.yaml').read_text(encoding='utf-8'))
    config['rules'] = rules
    (root / 'world.yaml').write_text(yaml.safe_dump(config, sort_keys=False),
                                     encoding='utf-8')


def test_unified_export_facets_and_cache_invalidation():
    root = make_unified_root_with_flow_and_aliases()
    first = export_unified(root)
    assert first['classlint_version'] == classlint.VERSION
    facet = first['facets']['entries/flow-grain.md']
    assert facet['meta']['line'] == 'logistics'
    assert facet['mentions'] == [{'entity': 'capital', 'alias': '王都', 'count': 1}]
    assert first['counts']['relations'] == len(first['relations'])
    with running_server(root) as base:
        served = get_json(base, '/api/world')
        assert served == first
        write_world_rules(root, {'PE003': 'off'})
        second = get_json(base, '/api/world')
    assert second['rules_disabled'] == ['PE003']
    assert second['judgement_complete'] is False
```

同时断言个人关系边只出现一次、旧 `/api/world` 快照不变。

- [ ] **Step 2: 运行并确认导出缺 class 数据且缓存未区分配置**

Run focused 命令。Expected: `export_unified` 不存在；现有导出无 facets，修改 rules 后仍可能命中旧结果。

- [ ] **Step 3: 实现统一导出和缓存键**

```python
CLASS_FACET_FIELDS = (
    'line', 'from', 'to', 'what', 'amount', 'unit', 'supply_radius',
    'radius_unit', 'delay', 'needs', 'trend', 'when', 'demand',
    'population', 'surplus', 'at', 'text', 'affects', 'begin', 'end',
    'change', 'before', 'after', 'source', 'note',
    'kin', 'allegiance', 'bond', 'affinity', 'history',
)

def facets_for_entry(raw, class_entry, aliases):
    meta = {key: raw.meta[key] for key in CLASS_FACET_FIELDS if key in raw.meta}
    return {'meta': meta, 'mentions': body_mentions(raw.body, aliases)}
```

`export_unified` 复用 `canonlint.build_export` 的核心形状，再添加 Pack、classlint_version、rules_disabled、judgement_complete、facets 和个人关系边；重算 relations/dangling/counts。`canonlint export` 与 serve 在 unified 时改走它。

serve 缓存键改为 `(world_signature, world.yaml 内容与 Pack/PE 配置的稳定指纹)`；不能只缓存进程启动时的 Pack 名而忽略 world.yaml 变化。

- [ ] **Step 4: 重跑导出/HTTP 与旧接口测试**

Run: `python3 tests/test_unified.py && python3 tests/test_serve.py`.

Expected: 统一 export 与 HTTP 深相等，配置修改立即失效，旧接口逐字段不变。

- [ ] **Step 5: 提交**

```bash
git add unified/export.py canonlint.py serve.py wgp-client.js tests/test_unified.py tests/test_serve.py
git commit -m "统一世界导出并识别配置缓存变化"
```

### Task 10: 迁移 dry-run、冲突模型与 resolutions 校验

**Files:**
- Create: `unified/migrate.py`
- Modify: `unified/cli.py`
- Modify: `tests/test_unified.py`

**Interfaces:**
- Consumes: 独立 CA 根、class 根、双视图和规范化关系边。
- Produces: `FieldConflict`、`MigrationPlan`、`build_migration_plan(canon_root, class_root)`、`load_resolutions(path)`、`validate_resolutions(plan, resolutions)`。

- [ ] **Step 1: 写 dry-run 与冲突模型失败测试**

```python
def make_ca_world(title, body, depends):
    root = Path(tempfile.mkdtemp(prefix='migration-ca-'))
    put_card(root, 'shared.md', required_ca_meta(
        id='shared', title=title, type='faction',
        depends_on=[depends] if isinstance(depends, str) else depends), body=body)
    return root


def make_class_world(title, body, depends):
    root = Path(tempfile.mkdtemp(prefix='migration-class-'))
    path = root / 'codex/shared.md'
    path.parent.mkdir(parents=True, exist_ok=True)
    meta = {'id': 'shared', 'title': title, 'type': 'faction',
            'depends_on': [depends] if isinstance(depends, str) else depends}
    path.write_text('---\n' + yaml.safe_dump(meta, allow_unicode=True) + '---\n' + body,
                    encoding='utf-8')
    (root / 'classlint.yaml').write_text('name: probe\nrules: {}\n', encoding='utf-8')
    return root


def tree_hash(root):
    payload = b''.join(p.read_bytes() for p in sorted(root.rglob('*')) if p.is_file())
    return hashlib.sha256(payload).hexdigest()


def test_migration_dry_run_reports_all_conflicts_without_writing():
    canon = make_ca_world(title='canon-title', body='canon-body', depends='bare-canon')
    classes = make_class_world(title='class-title', body='class-body', depends='bare-class')
    plan = build_migration_plan(canon, classes)
    assert {(c.entry_id, c.field) for c in plan.conflicts} >= {
        ('shared', 'title'), ('shared', 'body'), ('shared', 'depends_on'),
    }
    assert plan.required_actions == {'shared': 'merge'}
    assert not (canon.parent / 'out').exists()
    try:
        validate_resolutions(plan, {'entries': {}})
    except ConfigError as exc:
        assert 'action' in str(exc)
    else:
        raise AssertionError('缺少 action: merge 却通过校验')
```

测试还必须断言单方独有卡不要求 resolution、相同字段不要求选源。

- [ ] **Step 2: 运行并确认迁移接口不存在**

Run focused 命令。Expected: `unified.migrate` 不存在。

- [ ] **Step 3: 实现确定性的迁移计划**

```python
@dataclass(frozen=True)
class FieldConflict:
    entry_id: str
    field: str
    canon_value: object
    class_value: object

@dataclass(frozen=True)
class MigrationPlan:
    cards: dict[str, dict[str, RawEntry | None]]
    conflicts: tuple[FieldConflict, ...]
    required_actions: dict[str, str]
```

`build_migration_plan` 按 id 对齐，源内重复 id 先报错；单方卡直接入计划。共有 id 必须 `action: merge`。只在一方出现的字段并入；同值保留；不同值按字段名排序生成冲突。规范化边按 `(type, target, sorted(attrs))` 比较，同目标不同注解也报冲突。

`load_resolutions` 只接受 `entries.<id>.action=merge` 和字段级 `canon/class/union`；未知 id、未知字段、非法动作、缺失 action 均抛 ConfigError。

- [ ] **Step 4: 重跑 dry-run 并验证源树哈希不变**

Run focused 命令及：

```bash
python3 - <<'PY'
from pathlib import Path
import hashlib
for root in (Path('tests/world-arrakis'), Path('classlint/tests/world-arrakis')):
    digest = hashlib.sha256(b''.join(p.read_bytes() for p in sorted(root.rglob('*.md'))))
    print(root, digest.hexdigest())
PY
```

Expected: 测试通过且 dry-run 前后摘要一致。

- [ ] **Step 5: 提交**

```bash
git add unified/migrate.py unified/cli.py tests/test_unified.py
git commit -m "新增双源迁移冲突计划与裁决校验"
```

### Task 11: 安全迁移写入与真实语料差分

**Files:**
- Modify: `unified/migrate.py`
- Modify: `unified/cli.py`
- Create: `tests/migrations/arrakis.resolutions.yaml`
- Create: `tests/migrations/westeros.resolutions.yaml`
- Modify: `tests/test_unified.py`

**Interfaces:**
- Consumes: Task 10 的 plan/resolutions、Task 7 的 `run_unified`。
- Produces: `write_unified(plan, resolutions, output_root) -> MigrationResult`、`MigrationResult.remaining_findings`；真实沙丘/冰火 resolutions。

- [ ] **Step 1: 写输出安全与最小成功迁移测试**

```python
def test_migration_write_is_atomic_and_source_readonly():
    canon = make_ca_world('canon-title', 'canon-body', [])
    classes = make_class_world('class-title', 'class-body', [])
    output = canon.parent / 'out'
    output2 = canon.parent / 'out-occupied'
    plan = build_migration_plan(canon, classes)
    resolutions = {'entries': {'shared': {
        'action': 'merge',
        'fields': {'title': 'canon', 'body': 'canon', 'depends_on': 'union'},
    }}}
    before = tree_hash(canon) + tree_hash(classes)
    result = write_unified(plan, resolutions, output)
    assert tree_hash(canon) + tree_hash(classes) == before
    assert (output / 'world.yaml').is_file()
    assert not result.remaining_findings

    output2.mkdir()
    (output2 / 'occupied.txt').write_text('do not overwrite', encoding='utf-8')
    try:
        write_unified(plan, resolutions, output2)
    except ConfigError as exc:
        assert '非空' in str(exc)
    else:
        raise AssertionError('非空输出目录被接受')
```

另写缺 `action: merge`、缺字段 resolution 两种失败，均断言输出目录不存在；`union` 只允许关系字段，title/body 禁止。

- [ ] **Step 2: 运行并确认写出接口缺失**

Run focused 命令。Expected: `write_unified` 不存在。

- [ ] **Step 3: 实现 resolutions 应用、通用卡写出和迁移后审计**

`write_unified` 仅在全部冲突已解决且输出不存在/为空时创建目录。`CONSTITUTION.md` 从 canon 复制；aliases 从 class 的 `codex/entities.yaml` 复制为根 `entities.yaml`；econ 配置按源 Pack 保留。生成 manifest、通用类型卡片和正文，随后调用 `run_unified`：

```python
@dataclass
class MigrationResult:
    output: Path
    remaining_findings: list[Finding]
    report: dict
```

未解决冲突不得提前创建输出。`remaining_findings` 只收 error 级 Finding；warning 进入 `report` 但不使命令失败。迁移后 error 必须使命令返回 1，不能把“文件已生成”说成“审计全绿”。

- [ ] **Step 4: 生成真实 resolutions 并做五类差分**

用下列确定规则生成文件：所有共有 id 都 `action: merge`；title/body 选 canon；冲突的 depends_on 选 union；其余字段只在有冲突时选 canon。

```bash
python3 - <<'PY'
from pathlib import Path
import sys, yaml
sys.path.insert(0, '.')
import store
from classlint import classlint as cl
from judges.cl.structure import scan
for short, ca_root, cl_root in (
    ('arrakis', Path('tests/world-arrakis'), Path('classlint/tests/world-arrakis')),
    ('westeros', Path('tests/world-westeros'), Path('classlint/tests/world-westeros')),
):
    _, ca, _ = store.collect(ca_root)
    _, cl_index = scan(cl_root, cl.parse_entry, cl.ENTRY_ROOT, cl.SKIP_DIRS)
    entries = {eid: {'action': 'merge'} for eid in sorted(set(ca) & set(cl_index))}
    for eid in entries:
        entries[eid]['fields'] = {'title': 'canon', 'body': 'canon', 'depends_on': 'union'}
    target = Path('tests/migrations') / f'{short}.resolutions.yaml'
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(yaml.safe_dump({'entries': entries}, sort_keys=False), encoding='utf-8')
PY
```

运行两套迁移并比较：id 集合、规范化关系集合、CA/CL/PE Finding、统一导出、退出码。原有两套卡哈希不得改变；所有 class 专属字段与事件卡不得丢失。若合并裸依赖给治理卡带来 CA107，必须作为 `remaining_findings` 明示并人工处置，不得静默改成合法。

- [ ] **Step 5: 提交**

```bash
git add unified/migrate.py unified/cli.py tests/test_unified.py tests/migrations
git commit -m "实现可回滚迁移写入与真实语料对账"
```

### Task 12: 通用卡片写入与跨卡审计回滚

**Files:**
- Create: `unified/write.py`
- Modify: `unified/cli.py`
- Modify: `canonlint.py`
- Modify: `tests/test_unified.py`
- Modify: `tests/test_store.py`

**Interfaces:**
- Consumes: `store.world_transaction/unlink_if_unchanged/restore_if_unchanged`、Task 7 的统一审计。
- Produces: `WriteResult`、`create_entry()`、`link_entry()`、`update_entry()`；统一 new/event/link 与后续 HTTP 共用。

- [ ] **Step 1: 写跨卡 PE 错误和回滚失败测试**

```python
def test_cross_card_pe_error_rolls_back_new_flow():
    root = make_unified_root()
    put_card(root, 'a.md', required_ca_meta(id='a', type='faction') | {'coerces': ['b']})
    put_card(root, 'b.md', {'id': 'b', 'title': 'B', 'type': 'faction'})
    result = create_entry(root, 'flow', 'tax flow', 'flow-tax', fields={
        'line': 'logistics', 'from': 'b', 'to': 'a',
        'what': 'grain', 'amount': 10, 'unit': '石',
    })
    assert result.code == 1
    assert any(f.rule == 'PE008' for f in result.findings)
    assert not (root / 'entries/flow/flow-tax.md').exists()
    assert not any(f.rule == 'PE008' for f in run_unified(root).findings)
```

再写合法 flow 成功、link 自指回滚、非空目录保护、第三方内容改变时不覆盖。`tests/test_store.py` 继续断言 store 不 import judges。

- [ ] **Step 2: 运行并确认通用 flow 无法写入且 link 仍裸写**

Run focused 命令。Expected: 现有 `store.cmd_new` 拒绝未知 type=flow；统一写入接口不存在。

- [ ] **Step 3: 实现统一写事务**

```python
@dataclass
class WriteResult:
    code: int
    entry_id: str | None
    findings: list[Finding]
    error: str | None = None
```

`create_entry` 支持任意合法 `^[a-z0-9-]+$` 类型，而非仅限 CA 五类。CA 五类 `character/event/faction/item/location` 默认生成现行完整治理字段；其他类型默认只生成 `id/title/type`，调用方 fields 可覆盖默认值，因而 flow/moment/shift 不会被强行治理化。写入使用 `yaml.safe_dump`、固定相对路径和禁止覆盖；在 `world_transaction` 内完成后跑全量统一审计，只保留新增 error。失败用 `unlink_if_unchanged` 删除本事务新卡。

`link_entry` 保存源卡旧字节，复用 store 的结构插入后跑统一审计，失败用 `restore_if_unchanged`。`update_entry` 对标量复用 `set_fields`；事件腿更新必须 `confirm_legs=True`，否则返回 `legs_confirmation_required`。所有接口只返回结果，不让 store 依赖 judges。

- [ ] **Step 4: 重跑写入矩阵、store 边界和统一回归**

Run: `python3 tests/test_unified.py && python3 tests/test_store.py`.

Expected: PE008 使新 flow 回滚，合法写入成功，link 不再裸写，store AST 边界通过。

- [ ] **Step 5: 提交**

```bash
git add unified/write.py unified/cli.py canonlint.py tests/test_unified.py tests/test_store.py
git commit -m "统一写事务并拦截跨卡判定失败"
```

### Task 13: 真实 HTTP 写入、编辑入口与 PE 不完整门禁

**Files:**
- Modify: `serve.py:261-484,656-674`
- Modify: `unified/write.py`
- Modify: `unified/cli.py`
- Modify: `tests/test_serve.py`
- Modify: `tests/test_unified.py`

**Interfaces:**
- Consumes: Task 12 的 `WriteResult/create_entry/link_entry/update_entry`、统一审计差集。
- Produces: 统一世界的 `/api/entry`、`/api/event`、`/api/status`、`POST /api/entry/<id>`；`judgement_incomplete` 写入门禁。

- [ ] **Step 1: 写真实 HTTP 失败矩阵**

使用 `make_server` 和真实请求，覆盖：

```python
def post_json(base, route, payload):
    request = urllib.request.Request(
        base + route, data=json.dumps(payload).encode('utf-8'),
        headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request) as response:
            return response.status, response.read().decode('utf-8')
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode('utf-8')


def read_event(root, entry_id):
    return store.collect(root)[1][entry_id].meta


def test_unified_http_writes_and_leg_confirmation():
    root = make_unified_root()
    with running_server(root, writable=True) as base:
        status, body = post_json(base, '/api/entry', {
            'type': 'location', 'title': '新港', 'id': 'new-port',
        })
        assert status == 201 and json.loads(body)['id'] == 'new-port'
        created = create_entry(root, 'event', 'ev', 'ev-1', fields={
            'event_kind': 'modify', 'object': ['new-port'],
            'when': '1', 'when_sort': 1,
        })
        assert created.code == 0

        status, body = post_json(base, '/api/entry/ev-1', {
            'updates': {'object': ['ghost']},
        })
        assert status == 409 and json.loads(body)['code'] == 'legs_confirmation_required'
        assert read_event(root, 'ev-1')['object'] != ['ghost']

        status, body = post_json(base, '/api/entry/ev-1', {
            'updates': {'object': ['ghost']}, 'confirm_legs': True,
        })
        assert status == 422
        assert read_event(root, 'ev-1')['object'] != ['ghost']
```

另测 PE003=off 时所有写路由均为 409 `judgement_incomplete`；显式 `--accept-disabled-rules` 后才能写。合法 flow、status 升格和标题更新必须成功，422 后磁盘与写前一致。

- [ ] **Step 2: 运行并确认 unified 世界仍走旧 store/CA 写路径**

Run focused HTTP 测试。Expected: 通用类型被旧 `store.cmd_new` 拒绝，`/api/entry/<id>` 尚不存在，PE 不完整没有写入门。

- [ ] **Step 3: 让 HTTP 复用统一写事务**

`serve.py` 的 `_audit` 按 profile 选择 `run_unified` 或旧 `canonlint.run`，继续复用 `_error_signatures`。统一 `/api/entry` 与 `/api/event` 调 `create_entry`，`/api/status` 调 `update_entry`；旧路径保持原实现。

新增 `POST /api/entry/<id>`：

```python
updates = data.get('updates', {})
result = update_entry(root, entry_id, updates,
                      confirm_legs=data.get('confirm_legs') is True)
return write_http_result(result)
```

统一映射：成功 200/201、参数错误 400、id/内容冲突 409、写后新增 error 422。PE 不完整在获取写锁前即拒绝，不产生磁盘变化。`write_http_result` 不复制第二套回滚逻辑：

```python
def write_http_result(result):
    if result.error == 'legs_confirmation_required':
        return 409, {'code': result.error, 'error': '改事件腿需要 confirm_legs=true'}
    if result.error:
        return 409, {'code': 'write_conflict', 'error': result.error}
    if result.findings:
        return 422, {
            'error': '审计不通过，已回滚',
            'findings': [
                {'rule': f.rule, 'level': f.level,
                 'entry': f.entry, 'message': f.message}
                for f in result.findings
            ],
        }
    if result.code != 0:
        return 400, {'code': 'invalid_write', 'error': '参数非法'}
    return 201, {'ok': True, 'id': result.entry_id}
```

在 `main()` 增加 `--accept-disabled-rules`，仅它显式存在时才允许 PE 不完整世界写入；`make_server` 同步增加 `accept_disabled_rules=False` 参数并保存为 `httpd.wgp_accept_disabled_rules`，供测试工厂和 main 共用。默认不写 `allow_disabled` 配置也不得靠环境变量暗中放行。

- [ ] **Step 4: 重跑真实 HTTP 与旧接口全量**

Run: `python3 tests/test_unified.py && python3 tests/test_serve.py`.

Expected: 新增矩阵通过，旧可写路由、token、跨源、回滚和日志行为不变。

- [ ] **Step 5: 提交**

```bash
git add serve.py unified/write.py unified/cli.py tests/test_serve.py tests/test_unified.py
git commit -m "统一接口写入并拦截不完整判定"
```

### Task 14: 快速通道授权移出卡片并升协议 1.36

**Files:**
- Create: `store/governance.py`
- Modify: `store/write.py:623-650`
- Modify: `canonlint.py:50`
- Modify: `PROTOCOL.md`
- Modify: `docs/设计路线/协议修订史.md`
- Modify: `docs/使用参考/给前端的说明.md`
- Modify: `tests/test_store.py`
- Modify: `tests/test_serve.py`

**Interfaces:**
- Consumes: 仓库根 `CONSTITUTION.md`。
- Produces: `GovernancePolicy`、`load_governance_policy(root)`；`_status_transition_error` 只信仓库宪章。

- [ ] **Step 1: 写自我授权与宪章授权的失败测试**

```python
def test_fast_lane_requires_constitution_not_frontmatter():
    root = Path(tempfile.mkdtemp(prefix='fast-lane-'))
    assert store.cmd_init(root, exe='canonlint') == 0
    assert store.cmd_new(root, 'location', '旧卡', 'old-card', layer_choices=()) == 0
    for status in ('trial', 'canon', 'archived'):
        rc, _ = store.set_fields(root, 'old-card', {'status': status})
        assert rc == 0
    path = root / 'entries/locations/old-card.md'
    before = path.read_bytes()
    rc, msg = store.set_fields(root, 'old-card', {
        'status': 'canon', 'x-fast-lane': True,
    })
    assert rc == 2 and path.read_bytes() == before

    (root / 'CONSTITUTION.md').write_text(
        '## 治理程序\n- fast-lane: true\n', encoding='utf-8')
    rc, msg = store.set_fields(root, 'old-card', {'status': 'canon'})
    assert rc == 0
```

另测非精确行 `- fast-lane: false`、注释行和卡片既有 `x-fast-lane: true` 均不得放行。

- [ ] **Step 2: 运行并确认同一笔 frontmatter 仍可自证**

Run focused 命令。Expected: 旧实现接受 `updates['x-fast-lane'] is True`，与审计中立性冲突。

- [ ] **Step 3: 实现窄宪章解析并删除卡片授权**

`store/governance.py`：

```python
@dataclass(frozen=True)
class GovernancePolicy:
    allow_fast_lane: bool = False


def load_governance_policy(root):
    path = root / 'CONSTITUTION.md'
    if not path.is_file():
        return GovernancePolicy()
    allowed = False
    in_governance = False
    for line in path.read_text(encoding='utf-8').splitlines():
        if line.startswith('## '):
            in_governance = line.strip() == '## 治理程序'
        elif in_governance and line.strip() == '- fast-lane: true':
            allowed = True
    return GovernancePolicy(allow_fast_lane=allowed)
```

将 `_status_transition_error(meta, updates)` 改为 `_status_transition_error(root, meta, updates)`，并同步 `set_fields` 的唯一调用点；它只读取 `load_governance_policy(root).allow_fast_lane`，完全删除 `meta/updates['x-fast-lane']` 分支。CLI 与 HTTP 继续共用 `set_fields`。

- [ ] **Step 4: 升协议、重跑写入矩阵与六套**

将 `PROTOCOL_VERSION` 改为 `1.36`，修订史写明授权来源从卡片改为仓库宪章，文档样例同步。运行 focused、`test_store`、`test_serve` 和其余六套。

Expected: 卡片自证始终失败，只有精确宪章声明放行；无 traceback。

- [ ] **Step 5: 提交**

```bash
git add store/governance.py store/write.py canonlint.py PROTOCOL.md docs/设计路线/协议修订史.md docs/使用参考/给前端的说明.md tests/test_store.py tests/test_serve.py
git commit -m "把快速通道授权收回仓库宪章"
```

### Task 15: 统一 graph/view/fork 与 Web facets

**Files:**
- Create: `unified/projections.py`
- Modify: `unified/cli.py`
- Modify: `canonlint.py`
- Modify: `web/index.html`
- Modify: `wgp-client.js`
- Modify: `tests/test_unified.py`
- Modify: `tests/test_client_js.js`

**Interfaces:**
- Consumes: Task 5 的 class World、Task 9 的统一导出。
- Produces: `graph_data(views)`、`timeline_data(views)`、`fork_world(root, name)`；Web 的 Pack 诊断与 facets 展示。

- [ ] **Step 1: 写统一投影和前端失败测试**

```python
def make_unified_root_with_all_card_kinds():
    root = make_unified_root()
    put_card(root, 'a.md', {'id': 'a', 'title': 'A', 'type': 'faction',
                            'kin': ['b'], 'derives_legitimacy_from': ['b']})
    put_card(root, 'b.md', {'id': 'b', 'title': 'B', 'type': 'faction'})
    put_card(root, 'moment-open.md', {
        'id': 'moment-open', 'title': '开埠', 'type': 'moment',
        'at': 1, 'text': '开埠', 'affects': ['a'],
    })
    put_card(root, 'shift-rent.md', {
        'id': 'shift-rent', 'title': '变迁', 'type': 'shift',
        'begin': 2, 'end': 3, 'change': '变化', 'before': '前', 'after': '后',
    })
    subprocess.run(['git', 'init'], cwd=root, check=True, capture_output=True)
    subprocess.run(['git', 'add', '.'], cwd=root, check=True)
    subprocess.run(['git', '-c', 'user.name=probe', '-c', 'user.email=probe@example.com',
                    'commit', '-m', 'fixture'], cwd=root, check=True,
                   capture_output=True)
    return root


def git_branch_exists(root, name):
    return subprocess.run(['git', 'rev-parse', '--verify', '--quiet',
                           f'refs/heads/{name}'], cwd=root).returncode == 0


def test_unified_graph_timeline_fork_and_client_facets():
    views = build_views(scan_sources(make_unified_root_with_all_card_kinds()))
    graph = graph_data(views)
    assert any(e['rel'] == 'kin' for e in graph['edges'])
    assert any(e['rel'] == 'legitimizes' for e in graph['edges'])
    timeline = timeline_data(views)
    assert [m['id'] for m in timeline['moments']] == ['moment-open']
    assert [s['id'] for s in timeline['shifts']] == ['shift-rent']

    rc = fork_world(views.root, 'alt-history')
    assert rc == 0
    assert git_branch_exists(views.root, 'alt-history')
```

`tests/test_client_js.js` 增加 `world.facets` 读取、flow 字段渲染和 Pack 过滤；原有 neighbors/mindmap 行为不变。

- [ ] **Step 2: 运行并确认统一入口和 facets 尚不存在**

Run focused 命令。Expected: `graph_data` 不存在，客户端拿不到 `data.facets`。

- [ ] **Step 3: 实现统一投影与现有 Web 增量**

`unified/projections.py` 直接读 class World，不重跑规则：

```python
def graph_data(views):
    return {
        'nodes': [
            {'id': e.id, 'title': e.meta.get('title') or e.id,
             'type': e.meta.get('type')}
            for e in views.class_world.index.values()
        ],
        'edges': [
            {'src': src, 'rel': edge.rel, 'dst': edge.target, 'attrs': edge.attrs}
            for src, edge, _ in views.class_world.edges
            if edge.target in views.class_world.index
        ],
    }
```

`timeline_data` 复用 class 的 moment/shift 读取和确定序。`fork_world` 复用 class `cmd_fork` 的 Git 安全检查，但只要求统一 manifest，不要求 classlint.yaml。`unified.cli` 增加 graph/view/fork，旧 class 命令不变。

`wgp-client.js` 增加 `facets: data.facets || {}`；`web/index.html` 保持事件主视图，新增 Pack 过滤和 facets 面板，所有文本继续用 `textContent`/既有 `esc`，不引入框架。

- [ ] **Step 4: 重跑投影、JS 与真实 Git 分支测试**

Run:

```bash
python3 tests/test_unified.py
python3 - <<'PY'
import json
from pathlib import Path
from tests.test_unified import make_unified_root_with_all_card_kinds
from unified.export import export_unified
root = make_unified_root_with_all_card_kinds()
Path('/tmp/unified-world.json').write_text(
    json.dumps(export_unified(root), ensure_ascii=False), encoding='utf-8')
Path('/tmp/unified-bad.json').write_text('{"entries": [], "relations": []}', encoding='utf-8')
PY
node tests/test_client_js.js /tmp/unified-world.json /tmp/unified-bad.json
python3 classlint/tests/run_tests.py
rm -f /tmp/unified-world.json /tmp/unified-bad.json
```

Expected: 统一投影正确，旧 class 31 世界不变，新 fork 只在临时世界创建分支。

- [ ] **Step 5: 提交**

```bash
git add unified/projections.py unified/cli.py canonlint.py web/index.html wgp-client.js tests/test_unified.py tests/test_client_js.js
git commit -m "接入统一图形时间线与网页分面"
```

### Task 16: 三类 coverage 跳过报告且不改变判定

**Files:**
- Create: `judges/coverage.py`
- Modify: `canonlint.py`
- Modify: `classlint/classlint.py`
- Modify: `unified/audit.py`
- Modify: `unified/cli.py`
- Modify: `tests/run_tests.py`
- Modify: `tests/test_unified.py`
- Modify: `classlint/tests/run_tests.py`

**Interfaces:**
- Consumes: 完整事件、canon owns 断言、同刻动作组、Pack/PE 选择集。
- Produces: `Skip`、`analyze_coverage(views, packs, disabled)`、`render_coverage(report)`；`--coverage` 与 `canonlint coverage`。

- [ ] **Step 1: 写三类 reason、零判定差和干净基准测试**

```python
def make_coverage_world():
    root = make_unified_root()
    put_card(root, 'item.md', required_ca_meta(id='item', type='item'))
    put_card(root, 'owner.md', required_ca_meta(
        id='owner', title='Owner', type='character', status='canon', owns=['item']))
    put_card(root, 'other.md', required_ca_meta(id='other', type='character'))
    put_card(root, 'ev-unsorted.md', {
        'id': 'ev-unsorted', 'title': 'unsorted', 'type': 'event',
        'event_kind': 'modify', 'object': ['item'], 'when': '元年',
    })
    put_card(root, 'ev-owned.md', {
        'id': 'ev-owned', 'title': 'owned', 'type': 'event',
        'event_kind': 'transfer', 'by': ['owner'], 'from': ['owner'],
        'to': ['other'], 'object': ['item'], 'when': '1', 'when_sort': 1,
    })
    put_card(root, 'ev-a.md', {
        'id': 'ev-a', 'title': 'a', 'type': 'event',
        'event_kind': 'transfer', 'by': ['owner'], 'from': ['other'],
        'to': ['owner'], 'object': ['item'], 'when': '2', 'when_sort': 2,
    })
    put_card(root, 'ev-b.md', {
        'id': 'ev-b', 'title': 'b', 'type': 'event',
        'event_kind': 'transfer', 'by': ['owner'], 'from': ['other'],
        'to': ['other'], 'object': ['item'], 'when': '2', 'when_sort': 2,
    })
    return root


def without_coverage(text):
    data = json.loads(text)
    data.pop('coverage', None)
    return data


def test_coverage_three_reasons_and_no_judgement_change():
    root = make_coverage_world()
    plain_rc, plain_out, plain_err = run_cli(['check', str(root), '--json'])
    coverage_rc, coverage_out, coverage_err = run_cli(['check', str(root), '--json', '--coverage'])
    assert plain_rc == coverage_rc and plain_err == coverage_err
    assert without_coverage(coverage_out) == json.loads(plain_out)
    report = json.loads(coverage_out)['coverage']
    assert report['skip_counts'] == {
        'missing_when_sort': 7,
        'assertion_exemption': 1,
        'same_moment_unordered': 1,
    }
    assert all(item['reason'] in {
        'missing_when_sort', 'assertion_exemption', 'same_moment_unordered',
    } for item in report['skips'])
```

对 `tests/world-clean` 与 `tests/world-ledger` 断言 `skips == []`；`canonlint coverage` 只输出覆盖报告且用毒丸证明没有调用 Finding emit。classlint 的 `check --coverage` 同样不改变旧输出。

- [ ] **Step 2: 运行并确认跳过目前不可见**

Run focused 命令。Expected: 现有输出没有 coverage；独立 coverage 命令不存在。

- [ ] **Step 3: 实现独立分析器和可选输出**

`judges/coverage.py`：

```python
@dataclass(frozen=True)
class Skip:
    rule: str
    entry: str
    reason: str
    detail: str

REASONS = frozenset({
    'missing_when_sort', 'assertion_exemption', 'same_moment_unordered',
})
```

`analyze_coverage` 只读视图，不执行 Finding 规则：

- 对完整事件但缺 `when_sort` 的卡，为 CA701/703/705/708/711/712/713 各记一条 `missing_when_sort`；
- 对有 canon owns 证据而跳过“无源之财”分支的 transfer/grant，记 `assertion_exemption`；
- 对同刻多笔且结果集合不同的动作、同刻 join/leave，记 `same_moment_unordered`。

报告含 entries_read、rules_selected、skips、skip_counts、not_enabled。将 `coverage` 加入 Task 8 的统一转发集合和 `unified.cli` 解析器。`canonlint coverage` 使用独立分析器，不跑完整判定；`--coverage` 在完整审计上附同一报告，顶层新增 `coverage`，不加 flag 时输出逐字节不变。报告永不改变退出码。

- [ ] **Step 4: 重跑覆盖矩阵和六套旧回归**

Run focused、`tests/run_tests.py`、`classlint/tests/run_tests.py`、`tests/test_unified.py`.

Expected: 三类 reason 正确，干净基准零跳过，毒丸证明独立 coverage 没跑 Finding 日程。

- [ ] **Step 5: 提交**

```bash
git add judges/coverage.py canonlint.py classlint/classlint.py unified/audit.py unified/cli.py tests/run_tests.py tests/test_unified.py classlint/tests/run_tests.py
git commit -m "让三类判定跳过可见且不改判"
```

### Task 17: 文档、性能、端到端验收与交付

**Files:**
- Create: `docs/使用参考/统一世界.md`
- Modify: `docs/README.md`
- Modify: `README.md`
- Modify: `CONTRIBUTING.md`
- Modify: `docs/使用参考/接口说明.md`
- Modify: `docs/使用参考/规模预算.md`
- Modify: `.github/workflows/canonlint.yml`
- Modify: `tests/bench_scale.py`
- Modify: `tests/test_docs.py`
- Modify: `docs/设计路线/superpowers/specs/2026-12-05-unified-world-design.md`

**Interfaces:**
- Consumes: 前 16 项任务的实际接口和测试结果。
- Produces: 用户文档、CI 全覆盖、性能记录、规格转现行和可交付分支。

- [ ] **Step 1: 写文档/CI 对账和混合世界端到端验收**

新增 `docs/使用参考/统一世界.md`，给出实际命令：

```bash
canonlint check <world> --strict --coverage
canonlint export <world> --out world.json
canonlint migrate unify <canon-root> <class-root> --output <new-root> --resolutions <file> --write
serve.py <world> --writable --accept-disabled-rules
```

`tests/test_docs.py` 继续要求所有测试脚本都在 CI 中。新增端到端测试用同一混合世界依次执行：check → export → HTTP `/api/world` → Web/JS facets → 合法写入 → 非法跨卡 PE 写入回滚。断言最终 HTTP 与 export 深相等，且回滚后源卡字节不变：

```python
def make_acceptance_world():
    root = make_unified_root()
    put_card(root, 'item.md', required_ca_meta(id='item', type='item'))
    for number in range(20):
        put_card(root, f'ev-{number:02}.md', {
            'id': f'ev-{number:02}', 'title': f'事件 {number}', 'type': 'event',
            'event_kind': 'modify', 'object': ['item'],
            'when': str(number), 'when_sort': number,
        })
    put_card(root, 'bad-ca.md', required_ca_meta(
        id='bad-ca', type='faction') | {'unknown-field': True})
    put_card(root, 'a.md', required_ca_meta(id='a', type='faction') | {'coerces': ['b']})
    put_card(root, 'b.md', {'id': 'b', 'title': 'B', 'type': 'faction'})
    put_card(root, 'flow-bad.md', {
        'id': 'flow-bad', 'title': '坏流量', 'type': 'flow',
        'line': 'logistics', 'from': 'b', 'to': 'a',
        'what': 'grain', 'amount': 0, 'unit': '石',
    })
    put_card(root, 'moment-bad.md', {
        'id': 'moment-bad', 'title': '坏时刻', 'type': 'moment',
        'at': 'bad', 'text': '坏时刻', 'affects': ['a'],
    })
    return root


def test_unified_end_to_end_acceptance():
    root = make_acceptance_world()
    rc, out, err = run_cli(['check', str(root), '--json'])
    findings = json.loads(out)['findings']
    assert rc == 1 and {'CA106', 'CL108', 'CL109'} <= {f['rule'] for f in findings}
    data = export_unified(root)
    assert {e['id'] for e in data['entries'] if e['type'] == 'event'} == {
        f'ev-{number:02}' for number in range(20)
    }

    with running_server(root, writable=True) as base:
        assert get_json(base, '/api/world') == data
        with urllib.request.urlopen(base + '/web/index.html') as response:
            assert response.status == 200 and '世界仓库' in response.read().decode('utf-8')
        status, _ = post_json(base, '/api/entry', {
            'type': 'location', 'title': '新港', 'id': 'new-port',
        })
        assert status == 201
        status, body = post_json(base, '/api/entry', {
            'type': 'flow', 'title': '税线', 'id': 'flow-tax',
            'line': 'logistics', 'from': 'b', 'to': 'a',
            'what': 'grain', 'amount': 10, 'unit': '石',
        })
        assert status == 422 and 'PE008' in body
        assert not (root / 'entries/flow/flow-tax.md').exists()
        assert get_json(base, '/api/world') == export_unified(root)
```

- [ ] **Step 2: 运行端到端测试并确认全部真实调用通过**

Run: `python3 tests/test_unified.py && python3 tests/test_serve.py`.

Expected: 混合世界至少 20 张事件卡、3 类诊断全部可定位；合法写入成功，非法写入回滚，Web 使用同一 JSON。

- [ ] **Step 3: 实测性能并同步实际文档数字**

给 `tests/bench_scale.py` 增加 `--unified`，复用同一合成世界分别跑旧 CA 和统一 export：

```bash
python3 tests/bench_scale.py --entries 1000 --body 2000 --unified
```

计算 `unified_cold_ms / ca_cold_ms`，要求 `<= 1.25`，并将基线毫秒、统一毫秒、比值、机器信息写入 `docs/使用参考/规模预算.md`。超过时先 profiling 并优化，再重跑；不得把失败改写成通过。

用 AST/执行器实际输出的检查项数更新 README、CONTRIBUTING 和文档索引；规格转 `现行`，计划转 `历史`。所有新文档按最新 main 的分类登记。

- [ ] **Step 4: 跑完整交付矩阵并检查工作区**

Run:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 tests/run_tests.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_schema.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_store.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_serve.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_docs.py
PYTHONDONTWRITEBYTECODE=1 python3 tests/test_unified.py
PYTHONDONTWRITEBYTECODE=1 python3 classlint/tests/run_tests.py
PYTHONDONTWRITEBYTECODE=1 python3 spine/tests/run_tests.py
~/.pyenv/versions/3.12.10/bin/python3 tests/run_tests.py
~/.pyenv/versions/3.12.10/bin/python3 tests/test_unified.py
~/.pyenv/versions/3.12.10/bin/python3 classlint/tests/run_tests.py
git diff --check
git status --short
```

Expected: 可用版本全部通过，diff 无空白错误，最终无测试生成物。若本机 3.12 不存在，必须明确记录“本地未验证，需 CI 3.12 通过”，不得宣称全矩阵已本地通过。

- [ ] **Step 5: 提交交付文档**

```bash
git add docs README.md CONTRIBUTING.md .github/workflows/canonlint.yml tests/bench_scale.py tests/test_docs.py tests/test_unified.py tests/test_serve.py
git commit -m "收口统一世界文档性能与端到端验收"
```

---

## Self-Review

### Spec coverage

- 最新 main、旧兼容、双视图、组合 Registry、结构归属、CLI/JSON/退出码：Tasks 1–9。
- 双源 dry-run、resolutions、真实语料迁移和源树安全：Tasks 10–11。
- 通用写入、HTTP、编辑确认、权限外部化：Tasks 12–14。
- graph/view/fork、Web facets、coverage：Tasks 15–16。
- 用户文档、性能、CI、混合世界端到端验收：Task 17。
- #65/#66/#67 的独立协议文本/数值小口和 #78 的 suppression 元数据按规格 §11.4 单独评审、单独提交，不阻塞统一世界交付；它们不是本计划的隐含步骤。

### Placeholder and interface check

- 所有任务均给出确切文件、接口、测试输入、预期失败、实现内容、验证命令和提交单元。
- `WorldConfig → WorldSources → WorldViews → UnifiedResult → export/write` 的类型顺序一致。
- `create_entry/link_entry/update_entry` 是 CLI 与 HTTP 的唯一统一写接口；store 不出现 judges 依赖。
- `Endpoint` 是 CA714 与存在窗口的唯一端点事实源；coverage 只读视图，不另造判定。

### Review Focus check

- 坏卡、同刻、混合卡片、迁移冲突、跨卡回滚、自我授权和缓存失效均有对应的真实反例。
- 测试不能只断言命令返回 0；每个核心场景同时检查 finding、退出码/HTTP 状态和磁盘结果。
- 最后必须运行项目原有全部套件与新增统一套件，不可用 import/compile 代替端到端调用。
