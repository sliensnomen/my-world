# simulation/ · 世界状态只读适配层（R 01）

> **状态：新增子系统，第一版只读。** 本目录在 `tests/test_docs.py` 的文档发现范围之外，
> 登记与对账靠自律（与 `spine/` 同）。

**一句话**：把一个卡面世界读成「每个客体的当前状态，加上每个结论背后的证据」，给后面的
推演内核当只读数据接口。它不改世界文件、不下判语、不做推演。

## 它解决什么问题

推演内核要问「潮汐灯现在在谁手里」。`ledger.py` 的 `derive_state`（派生状态）能给一个答案，
但那是展示用结论：多值受方只取第一个，同刻两笔按 id 序取一笔。推演若拿它当事实，就会把
「未定序」当成「已确定」。

本模块读同一批卡片，但产出证据：候选全留、冲突不裁决、缺排序时间不算确定。

## 使用入口和一个最小例子

```python
from simulation import load_world_state

state = load_world_state("examples/grey-harbor")

holder = state.holder("tide-lamp")
holder.status                      # Status.TRUE
holder.resolution                  # "determined"
holder.value                       # 移交事件的受方
holder.candidates[0].support[0].card_id   # 事件卡 id

state.to_dict()                    # 确定性 JSON，用来比较两次加载是否一致
state.to_json()                    # 同一份数据的 JSON 文本（不含根目录路径）
state.issues                       # 扫描期发现（如重复 id），原样保留
```

全程只读：不写文件，不在磁盘上建缓存。

## 正式支持的范围

| 想查什么 | 入口 | 给出什么 |
|---|---|---|
| 实体身份 | `state.entities` | 稳定 id、类型、来源（卡片相对路径 + 内容指纹 + 治理状态）；只被引用、没有卡的 id 记为「仅引用」 |
| 存在状态 | `state.existence(id)` | 开窗与关窗证据、存在区间，以及 `created` / `ended` 两个断言；开窗与关窗矛盾（先死后生、或同刻既开又关）时不给区间，`interval_conflict` 为 `true` |
| 持有关系 | `state.holder(id)` | 当前持有人候选与证据 |
| 保管关系 | `state.custodian(id)` | 当前保管人候选与证据；与持有互不影响 |
| 空间位置 | `state.location(id)` | 当前地点候选与证据 |
| 时间顺序 | `state.timeline` | 每笔事件的原始 `when`（故事内时间）、`when_sort`（排序键）、排序依据、同刻分组 |
| 不确定性 | 每个属性各自带 | `status` / `resolution` / `unordered` / `gaps` |
| 来源追踪 | 每条证据 | 卡片 id、相对路径、文件内容 sha256、卡片 `status`、字段、事件 id |
| 异常 | `state.anomalies` | 存在窗口外的事件等：证据保留，但不进状态 |
| 读不出来的卡 | `state.unreadable` | 相对路径与解析错误 |

## 怎样理解结果

### 四值证据状态（`status`）

四值定义在**断言**上：候选层（「属性 = 该值」）与存在声明（`created` / `ended`）。

| 值 | 含义 |
|---|---|
| `True` | 有支持，无否定 |
| `False` | 无支持，有否定 |
| `Unknown` | 无支持，无否定 |
| `Both` | 同时有支持与否定 |

属性层 `status` 是候选层的聚合，方便一眼看结论：

| 属性 `status` | 什么时候 |
|---|---|
| `True` | 唯一候选有支持、无否定，且该属性没有未定序证据 |
| `Both` | 存在候选同时有支持与否定（冲突） |
| `False` | 没有候选有支持，但存在被否定的候选 |
| `Unknown` | 其余：无证据、多值候选、未定序 |

第一版的三类属性上，被否定的候选总有替代结论，所以属性层 `False` 基本不出现；`False`
主要落在候选层（被更晚流水覆盖的旧值）。

### 结论形态（`resolution`）

| 值 | 含义 | `value` |
|---|---|---|
| `determined` | 唯一结论 | 给出 |
| `conflict` | 冲突：候选互为否定 | `None` |
| `multi-candidate` | 多个候选，未定序（单个事件多值受方） | `None` |
| `unordered` | 存在缺 `when_sort` 的事件证据 | `None` |
| `assertion-only` | 只有作者断言，没有事件流水 | 给出（见下） |
| `no-evidence` | 没有任何相关证据 | `None` |

`assertion-only` 时的 `True` 只表示「有断言支持、无否定」，**不等于经过流水验证**：证据性质看
`evidence.kind` 与 `resolution`。

多个形态同时成立时按这个优先级取一个：`conflict` → `unordered` → `multi-candidate` →
`determined` → `assertion-only` → `no-evidence`。

### 四值之外单独保留的信息

- `candidates`：全部候选值，各带 `support`（仍然成立的支持）、`negation`（否定）、
  `superseded`（被更晚流水覆盖的更早证据）、`unorderable`（无法定序的证据）
- `unordered`：该属性上无法定序的事件证据
- `gaps`：按 `resolution` 派生的缺口说明（人读）

### 否定从哪里来

| 来源 | 例子 |
|---|---|
| 严格更晚的同属性流水确立别的值 | 更晚的移交否定了更早的持有人 |
| 同刻互斥候选 | 同刻**不同事件**受方不同 → 互为否定（同一事件内多值不算） |
| 断言与流水打架 | 卡上 `owns` 与流水最终受方不一致 → 双方都记 `Both` |
| 断言互搏 | 两张卡断言同一客体的不同持有者 → 互为否定 |
| 存在窗口关闭 | 销毁之后的事件不进状态，进 `anomalies` |

**「没提到」不是否定**：没有任何证据时是 `Unknown`。协议没有写法的否定，本层不补造。

## 折叠规则（实现必须照做）

1. 读卡走 `store`（`collect` / `parse_entry`）；事件原料用 `ledger.event_view` 的腿解析与
   `ledger` 的词表常量。**不调用** `derive_state`、`state_certainty`、`final_acts_by_object`。
2. 只有 `type: event` 且 `event_kind` 在词表内的事件卡参与折叠；`x-` 实验事件的腿表未知，
   只保留为未定序证据。
3. 有 `when_sort` 的事件按 `when_sort` 分组；同刻没有先后，id 只作输出稳定键，不当时序。
4. 缺 `when_sort` 的事件不参与折叠，进 `unordered`；该属性因此不能是 `determined`。
5. 三个属性各自独立折叠：持有看 `transfer` / `grant` 的 `to`，保管看 `custody` 的 `to`，
   位置看 `move` 的 `to`。同刻不同属性的事件互不冲突。
6. 存在窗口：`birth` / `create` 开窗，`death` / `destroy` 关窗，`transform` 关旧开新；
   缺排序键的端点不产生边界，但保留为未定序证据；同一端点多次取最早。
7. 事件落在窗口外 → 进 `anomalies`，既不作支持也不作否定。
8. 当前支持 = 该属性上 `when_sort` 最大的那一组事件的受方（同刻多笔全算）；更早的组被覆盖，
   证据仍留在候选里但不再算支持（候选因此可能是 `False`）。同刻组内，不同事件之间互为否定，
   同一事件内多值不互为否定。
9. 单个事件 `to` 多值：候选全留，不互为否定；属性 `multi-candidate`、`Unknown`。
10. 断言：流水存在时按协议口径对账（最终受方；未定序时取交集），不一致则断言候选与流水
    候选都记 `Both`；没有流水时作支持，`assertion-only`。
11. 断言来自任何治理状态的卡片（`draft` / `trial` / `canon` / `archived` 一律收），证据上带
    卡片 `status`，采不采信由下游决定。

## 十个验收场景的预期

| 编号 | 场景 | 预期 |
|---|---|---|
| S01 | 正常灰港 | `holder(tide-lamp)` 为 `determined`，值来自移交事件的受方；位置来自移动事件 |
| S02 | 移交事件缺少排序时间 | `resolution=unordered`，`value=None`，`status=Unknown`，未定序证据保留 |
| S03 | 同一事件多个受方 | 两个候选都保留，`multi-candidate`，`Unknown`，不取第一个 |
| S04 | 同刻两次冲突移交 | 候选互为否定，`Both`，`conflict`，不按 id 裁决 |
| S05 | 同刻不冲突的移动与移交 | 持有与位置各自 `determined` |
| S06 | 销毁后再次移动 | 窗外移动进 `anomalies`；位置保持窗内最后一笔；`ended` 为 `True` |
| S07 | 只有作者断言 | `assertion-only`；证据带卡片路径、指纹与 `status` |
| S08 | 持有者与保管者不同 | 两个属性各自 `determined`，值不同 |
| S09 | 重复加载 | 同一目录两次加载、换目录加载，`to_dict()` 逐字节相同 |
| S10 | 完成整个读取 | 世界目录的字节与文件清单前后一致 |

## 查询的边界行为

- 查询一个世界里不存在的 id（既没有卡片、也没被任何事件或断言引用）→ 抛 `KeyError`。
- 传入一个不像世界仓库的目录 → 抛 `ValueError`。
- `to_dict()` / `to_json()` 不含根目录路径：同一份世界换目录加载，结果逐字节相同。

## 现在明确做不到的事

- **不读 git**：版本口径 = 文件内容 sha256 + 卡片 `status` / `superseded_by`。
- **不读统一世界的政治经济学卡**（`codex/`）与 `world.yaml` 里的 CL / PE 字段。
- **不做成员关系**：`join` / `leave` / `member_of` 不在本版。
- **不推 `transform` 之后的持有与位置**：协议规定不继承，本层也不推。
- **不下判语**：不改协议、不改审计行为、不重开 `spine/`。
- **不接 LLM、不做推演、不做前端**。
- 解析失败的卡片只记入 `unreadable`，不参与状态。

## 文件清单

| 文件 | 是什么 |
|---|---|
| `__init__.py` | 对外入口：`load_world_state` 与公开类型 |
| `evidence.py` | 证据与四值：`Status`、`EvidenceKind`、`Evidence`、候选与断言 |
| `timeline.py` | 事件卡 → 时间线：原始时间、排序依据、同刻分组、未定序 |
| `state.py` | 窗口感知的证据折叠：三个属性、存在声明、异常 |
| `world.py` | `WorldState`、查询入口、`to_dict()` |
| `README.md` | 本文件：架构、状态字段与证据语义 |
| `tests/run_tests.py` | S01–S10 与守卫断言（不引 pytest） |

## 维护地图

| 要改什么 | 主要代码 | 测试证据 |
|---|---|---|
| 证据与四值 | `simulation/evidence.py` | 四值与证据字段检查 |
| 时间线与排序依据 | `simulation/timeline.py` | S02、S09、同刻分组检查 |
| 属性折叠与存在窗口 | `simulation/state.py` | S01–S08 |
| 查询入口与序列化 | `simulation/world.py` | S09、S10 |
| 依赖方向与只读 | 全部 | AST 锁：不得 import `judges/`、`canonlint`、`classlint`、`spine`；不得有写文件调用；不得出现灰港的人物、物品 id 与事件数量 |

## 文档入口

本文件同时是模块架构说明与状态字段、证据语义说明。使用教程与维护指南尚不存在；PR 描述里
给出十个场景的实际结果与仓库原有回归结果。
