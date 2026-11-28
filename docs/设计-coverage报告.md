# 设计 · coverage 报告（全绿的可信度）

| | |
|---|---|
| 状态 | 草案 |
| 分类 | 设计路线 |
| 关联 | 未关闭 issue #38 / #68 / #73 / #74 / #64；设计评审问题 F |
| 目标读者 | 判定层实现者 |

---

## 1. 问题

工具的输出是 `N 错误 | M 警告 | exit 0`。当 N = M = 0 时，读者无法区分两件事：

1. 这个世界的结构没问题
2. 这个世界刚好踩在工具的盲区上

这不是假设。仓库里已经三次以不同形式撞上同一个问题：

| 事件 | 形态 |
|---|---|
| issue #38 | 67 个反常识世界在 `--strict` 下全部通过——**假绿**，靠人肉造世界才发现 |
| issue #73 / #74 | 一张坏卡让审计 / ledger / export 三入口**全崩**——不是假绿，是无输出 |
| issue #68 | `x-fast-lane` 让数据自证授权，绕开 §6.2 审计中立性——**结构性的假绿** |

目前所有「跳过」都是静默的 `return`。要回答「这个 0 覆盖了什么」，必须让跳过**可数**。

## 2. 已知的静默通道清单

以下为当前实现中「因为数据不足或设计豁免而没有判」的位置。设计必须覆盖全部，否则报告本身不可信。

| # | 通道 | 位置 | 影响规则 |
|---|---|---|---|
| 1 | 缺 `when_sort` 的流水不进判定 | `ledger.ordered_events` | CA701 / 703 / 705 / 708 / 711 / 712 / 713 |
| 2 | CA703 可被任意 `owns` 断言关掉 | `judges/ca/ledger.py:32-46` | CA703（连同 CA704 一起哑火） |
| 3 | 同刻未定序家族 | CA704/709 多值受方、CA712 同刻 join+leave、CA705 同刻生死、CA711/713 同刻不排序 | 同上 |
| 4 | 目标无 `layer` → CA501 无锚点可比 | CA501 | CA501 / CA505 |
| 5 | 未进白名单的目录（隐身目录） | `store/layout.py` 的 `collect` | 全部（整卡不扫） |
| 6 | 规则包未启用 | `--pack econ` 未给、classlint `rules: off` | CA601 / CA602、被关的 PE |
| 7 | 未声明 `population` / `demand` / `surplus` | PE006 / PE010 / PE011 / PE012 | 定量条款不判 |
| 8 | 悬空目标导致规则主动让位 | 「对不存在的东西论证它没有基础」等 | PE001 等 |

## 3. 非目标

- **不进退出码。** 与 CA504 / `graph` 同口径：report 级输出永不改退出码。
- **不改任何判定。** 同一份数据加不加 `--coverage`，findings 与退出码逐字节相同。
- **不给「覆盖率百分比」。** 一个百分比会被当成质量分数，而它只是「跳过了多少」，不度量「判得对不对」。这是本设计最重要的一条自我限制。

## 4. 接口

### 4.1 命令行

```bash
canonlint <世界根> --coverage            # 审计照跑，末尾附覆盖报告
canonlint <世界根> --coverage --json     # 机器可读，与 --json 合并成一个对象
canonlint coverage <世界根>              # 只出覆盖报告，不跑完整判定（快）
```

`classlint check <世界根> --coverage` 同构，统计 PE/CL 一侧。

### 4.2 人读输出（草案）

```
== 覆盖报告（不进退出码）==
条目 42 | 已判规则 47/47 | 判定 312 次

跳过 27 次，按原因：
  缺 when_sort，不进流水              9   影响 CA701/703/705/708/711/712/713
  目标无 layer，CA501 无锚点可比       6   影响 CA501/CA505
  未声明 population / demand          5   影响 PE006/PE010/PE012
  owns 断言消音                       3   影响 CA703（连带 CA704）
  同刻多值受方，归属未定序             2   影响 CA704/CA709
  不在扫描范围内                       2   entries/ 白名单外，整卡未读

未启用：
  econ 扩展包（CA601/CA602）          未开 --pack econ

判定未覆盖的条目（整卡未读）：
  drafts/old-ch1.md
  notes/世界设定草稿.md
```

### 4.3 JSON 形状

```json
{
  "protocol_version": "1.33",
  "coverage": {
    "entries_read": 42,
    "rules_run": 47,
    "evaluations": 312,
    "skips": [
      {"rule": "CA701", "entry": "city-a", "reason": "missing_when_sort",
       "detail": "事件卡未给 when_sort，不参与事件时序判定"}
    ],
    "skip_counts": {"missing_when_sort": 9, "missing_layer": 6},
    "not_enabled": [{"pack": "econ", "rules": ["CA601", "CA602"]}],
    "unscanned_files": ["drafts/old-ch1.md"]
  }
}
```

**`reason` 是封闭词表**，不许自由文本。初版八个值：

`missing_when_sort` · `missing_layer` · `missing_quantitative` · `assertion_exemption` · `same_moment_unordered` · `dangling_target` · `out_of_scan_scope` · `pack_disabled`

新增 reason 值 = 协议变更，须同步本文件与 `PROTOCOL.md`。

## 5. 实现落点

### 5.1 数据结构（`judges/model.py`）

```python
@dataclass(frozen=True)
class Skip:
    rule: str        # 哪条规则没判
    entry: str       # 哪张卡；world 级规则用 ""
    reason: str      # 上表封闭词表之一
    detail: str      # 人话，进 stderr 与 --json
```

`Rule.check` 的签名不变。各规则在现有 `return` 的早退处，改为 `skip(...)` 记一条再 return。**判定结果一个字节都不变**。

### 5.2 汇总（`judges/registry.py`）

`Registry` 已持有 `selected` packs 与调度对账（`verify_schedule`），是天然的汇总点：

```python
def coverage_report(registry, skips, unscanned, disabled) -> dict
```

与 `verify_schedule` 共用「登记 vs 调度」的事实，但**不参与**它的 raise 路径——自检失败是开发期错误，覆盖报告是运行期统计，两者不能混。

### 5.3 新增模块 `judges/coverage.py`

只做三件事：收集 `Skip`、按 `reason` 分桶、渲染人读文本。不 import 任何规则实现，避免与 `judges/ca` 形成反向依赖。

### 5.4 引擎（`canonlint.py` / `classlint/classlint.py`）

- 新增 `--coverage` 开关与 `coverage` 子命令
- 与 `--json` 合并：`--json --coverage` 输出一个对象，`coverage` 是顶层键
- `--impact` / `ledger` / `export` **不**附覆盖报告（它们是单一出口，口径已由各自报告承担）

## 6. 验收

| # | 验收项 | 方式 |
|---|---|---|
| 1 | 加 `--coverage` 不改判定 | 同一世界，`--json` 输出与退出码逐字节相同（快照对比） |
| 2 | 八个 reason 各有一个能触发的夹具 | 每个 reason 一个最小世界 |
| 3 | **`tests/world-clean` 与 `tests/world-ledger` 的跳过数为 0** | 全绿基准若靠豁免才绿，它就不是基准。这是本设计最强的一条断言 |
| 4 | 整卡未读必须被列出 | `entries/` 白名单外的 md 出现在 `unscanned_files`（对应 issue §3.1 隐身目录） |
| 5 | 未启用包必须被列出 | 不给 `--pack econ` 时 `not_enabled` 含 CA601/CA602；classlint 关 PE 时同 |
| 6 | 崩溃不再吞掉统计 | 坏卡夹具（#73/#74）下 `skips` 仍可输出，`unscanned_files` 记该卡 |

第 3 条建议做成 CI 门禁：`world-clean` 的 `skips == []`，否则红。它把「干净基准」从「判定全过」升级为「判定全过且没靠任何豁免」。

## 7. 分阶段

| 阶段 | 交付 | 是否改判 |
|---|---|---|
| P1 | `Skip` 结构 + 三类 reason（`missing_when_sort` / `assertion_exemption` / `same_moment_unordered`）+ 人读输出 | 否 |
| P2 | 补齐八类 reason、`--json` 合并、每类夹具 | 否 |
| P3 | `world-clean` 零跳过进 CI；classlint 同构 | 否（但新增一条门禁） |
| P4 | 把「未启用包」与 `rules: off` 统一到同一份报告（classlint 退出码 3 已有事实来源） | 否 |

## 8. 风险

| 风险 | 处置 |
|---|---|
| 被当成质量分数用 | 不输出百分比、不输出「覆盖率」这个词，只输出「跳过 N 次，因为 X」 |
| 计数随实现细节漂移 | 不进退出码；只进快照，且只在有意变更时更新 |
| 每个早退点都要改，范围大 | P1 只做三类，其余按 reason 逐个补；每次补都要有夹具 |
| 与 `verify_schedule` 混淆 | 二者物理分离：自检在 registry，统计在 coverage.py |

## 9. 与其它设计项的关系

```
崩溃兜底（issue #73/#74、批次 A）
      │  per-entry 隔离是「继续统计」的前提
      ▼
coverage 报告  ──►  world-clean 零跳过门禁
      │
      │  回答「这个 0 覆盖了什么」
      ▼
协议版本收口（问题 G）──► reason 封闭词表进协议
```
