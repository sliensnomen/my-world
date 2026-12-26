# simulation/ · 世界状态只读适配层（R 01）

> **状态：新增子系统，第一版只读。** 本目录在 `tests/test_docs.py` 的文档发现范围之外，
> 登记与对账靠自律（与 `spine/` 同）。

**一句话**：把一个卡面世界读成「每个客体的当前状态，加上每个结论背后的证据」，给后面的
推演内核当只读数据接口。它不改世界文件、不下判语、不做推演。

## 它解决什么问题

推演内核要问「潮汐灯现在在谁手里」。`ledger.py` 的 `derive_state`（派生状态）能给一个答案，
但那是展示用结论：多值受方只取第一个，同刻两笔按 id 序取一笔。推演若拿它当事实，就会把
「未定序」当成「已确定」。

本模块读同一批卡片，但产出证据：候选全留、冲突不裁决、缺排序时间不算确定。**残缺输入与
矛盾输入同样不给确定结论**：结构残缺的事件、身份冲突的事件、自相矛盾的存在窗口，都只留证据，
结论挂起。

## 使用入口和一个最小例子

```python
from simulation import load_world_state

state = load_world_state("examples/grey-harbor")

holder = state.holder("tide-lamp")
holder.status                      # Status.TRUE
holder.resolution                  # "determined"
holder.value                       # 移交事件的受方
holder.candidates[0].support[0].card_id   # 事件卡 id

state.same_instant_peers("ev-tide-transfer")   # 同刻的其它事件（按需查）
state.to_dict()                    # 确定性 JSON，用来比较两次加载是否一致
state.to_json()                    # 同一份数据的 JSON 文本（不含根目录路径）
state.issues                       # 扫描期发现（如重复 id），原样保留
```

全程只读：不写文件，不在磁盘上建缓存。

## 正式支持的范围

| 想查什么 | 入口 | 给出什么 |
|---|---|---|
| 实体身份 | `state.entities` | 稳定 id、类型、来源（卡片相对路径 + 内容指纹 + 治理状态）；只被引用、没有卡的 id 记为「仅引用」 |
| 存在状态 | `state.existence(id)` | 开窗与关窗证据、存在区间，以及 `created` / `ended` 两个断言；端点事件结构残缺或身份冲突时进 `blocked`、不产生边界；开窗与关窗矛盾（先死后生、或同刻既开又关）时不给区间，`interval_conflict` 为 `true` |
| 持有关系 | `state.holder(id)` | 当前持有人候选与证据 |
| 保管关系 | `state.custodian(id)` | 当前保管人候选与证据；与持有互不影响 |
| 空间位置 | `state.location(id)` | 当前地点候选与证据 |
| 时间顺序 | `state.timeline`、`state.same_instant_peers(id)` | 每笔事件的原始 `when`（故事内时间）、`when_sort`（排序键）、排序依据；`instant_size` 是同刻可定序事件数（含自己），同刻成员按需查；结构残缺原因在 `structural_errors`，身份冲突在 `identity_conflict` |
| 不确定性 | 每个属性各自带 | `status` / `resolution` / `blocked_by` / `candidates` / `unordered` / `incomplete` / `identity_conflict` / `existence_conflict` / `existence_incomplete` / `existence_unordered` / `gaps` |
| 来源追踪 | 每条证据 | 卡片 id、相对路径、文件内容 sha256、卡片 `status`、字段、事件 id |
| 异常 | `state.anomalies` | 存在窗口外的事件、端点重复与顺序矛盾、事件 id 重复 |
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

属性层 `status` 是候选层的聚合，**只看属性自身的证据**：

| 属性 `status` | 什么时候 |
|---|---|
| `True` | 唯一候选有支持、无否定 |
| `Both` | 存在候选同时有支持与否定（**自身证据冲突**） |
| `False` | 没有候选有支持，但存在被否定的候选 |
| `Unknown` | 其余：无证据、多值候选 |

**前置条件不参与 `status`**：存在窗口的矛盾 / 残缺 / 未定序，以及不可用证据（未定序、
结构残缺、身份冲突），只阻塞结论（`resolution` / `blocked_by` / `value`），**不把自身证据
变成 `Both`**。所以两件事必须分开看：

- **自身证据冲突** → `resolution = conflict`，`status = Both`；
- **前置条件冲突**（如存在窗口自相矛盾）→ `resolution = existence-conflict`，`status` 照自身
  证据算，候选证据原样保留。

没有存在记录时维持开放未知：不阻塞，行为与首轮一致。第一版的三类属性上，被否定的候选总有
替代结论，所以属性层 `False` 基本不出现；`False` 主要落在候选层（被更晚流水覆盖的旧值）。

### 结论形态（`resolution`）

| 值 | 含义 | `value` |
|---|---|---|
| `conflict` | 候选同时有支持与否定 | `None` |
| `existence-conflict` | 客体的存在窗口自相矛盾；依赖它的属性事件证据保留，但不作定论 | `None` |
| `existence-incomplete` | 客体的端点事件结构残缺或身份冲突；依赖它的结论不作定论 | `None` |
| `existence-unordered` | 客体的端点事件未定序，可能改变事件合法性；保守阻塞 | `None` |
| `unordered` | 该属性有缺 `when_sort` 的事件 | `None` |
| `incomplete-evidence` | 该属性有结构残缺的事件 | `None` |
| `identity-conflict` | 该属性有 id 重复的事件 | `None` |
| `multi-candidate` | 多个候选，未定序（单个事件多值受方） | `None` |
| `determined` | 唯一结论 | 给出 |
| `assertion-only` | 只有作者断言，没有事件流水 | 给出（见下） |
| `no-evidence` | 没有任何支持证据 | `None` |

多个形态同时成立时按这个优先级取一个：`conflict` → `existence-conflict` →
`existence-incomplete` → `existence-unordered` → `unordered` → `incomplete-evidence` →
`identity-conflict` → `multi-candidate` → `determined` → `assertion-only` → `no-evidence`。
优先级**只负责主要原因的展示**；`blocked_by` 完整保留所有阻塞原因，不只优先级最高的那个。

`assertion-only` 时的 `True` 只表示「有断言支持、无否定」，**不等于经过流水验证**：证据性质看
`evidence.kind` 与 `resolution`。

### 四值之外单独保留的信息

- `candidates`：全部候选值，各带 `support`（仍然成立的支持）、`negation`（否定）、
  `superseded`（被更晚流水覆盖的更早证据）、`unorderable`（无法定序的证据）、
  `incomplete`（结构残缺事件的受方）、`identity_conflict`（id 重复事件的受方）
- 属性级：`unordered` / `incomplete` / `identity_conflict` 三类不可用证据，以及
  `existence_conflict` / `existence_incomplete` / `existence_unordered` 三个来自存在窗口的标记
- `gaps`：按形态派生的缺口说明（人读）

### 否定从哪里来（逐条判相容）

候选 v 的否定 = **与 v 不相容、且不在 v 支持里**的证据。

| 来源 | 例子 |
|---|---|
| 严格更晚的同属性流水确立别的值 | 更晚的移交否定了更早的持有人 |
| 同刻**不同事件**互斥候选 | 同刻两笔移交受方不同 → 互为否定（同一事件内多值不算） |
| 断言与流水打架 | 断言值不在当前组受方里 → 那些事件否定该断言候选，该断言否定其它候选 |
| 断言互搏 | 断言值 ≠ 候选值 → 互为否定 |
| 存在窗口关闭 | 销毁之后的事件不进状态，进 `anomalies` |

**同一份证据不得同时出现在同一候选的支持与否定里**——实现按证据身份守卫，S15 直接核验
证据列表。「没提到」不是否定：没有任何证据时是 `Unknown`。协议没有写法的否定，本层不补造。

### 什么事件不参与状态计算

| 情况 | 判据 | 处理 |
|---|---|---|
| 缺 `when_sort` 或写坏 | `ordering = unorderable` | 留证据，不折叠 |
| `event_kind` 不在词表内（含 `x-` 实验值） | `ordering = unorderable` | 同上 |
| 结构残缺：必填腿缺 / 空 / 写坏；折叠腿（`object` / `to` / `result`）写坏；这些腿里的 id 不符合 `store.ID_RE` | `structural_errors` 非空 | 留证据与原因，不折叠，**不覆盖更早的有效证据** |
| 事件 id 重复（**全库**统计：实体卡与事件卡撞同一个 id 也算） | `identity_conflict` | 两条都留，都不折叠，另记 `duplicate-identity` 异常 |

- 必填腿定义复用 `ledger.REQUIRED_LEGS`。
- **`when` 与非必填腿的形状错不阻断折叠**：`when` 只是展示刻度（协议 1.37：先后只看
  `when_sort`），非必填腿（如 `transfer` 的 `from`）不参与折叠——它们留在时间线的
  `shape_errors` 里供追踪。`when_sort` 写坏由 `Ordering.UNORDERABLE` 表达，不混进结构残缺。
- 归类不可用事件时，客体与受方取**原始字段**里认得出的 id（`raw_leg`：标量取它本身，列表取
  其中的字符串元素）——形状坏掉的腿在解析后的 `legs` 里是空的，按 `legs` 归类会让残缺事件
  整笔蒸发。完全提不出客体 id 的残缺事件记 `unattributable-event` 全局异常。
- 结构残缺与未定序并存时，**结构残缺优先**（进 `incomplete`）。

## 折叠规则（实现必须照做）

1. 读卡走 `store`（`collect` / `parse_entry`）；事件原料用 `ledger.event_view` 的腿解析与
   `ledger` 的词表常量。**不调用** `derive_state`、`state_certainty`、`final_acts_by_object`。
2. 只有 `type: event` 且 `event_kind` 在词表内的事件卡参与折叠；`x-` 实验事件的腿表未知，
   只保留为未定序证据。
3. 有 `when_sort` 的事件按 `when_sort` 分组；同刻没有先后，id 只作输出稳定键，不当时序。
   **同刻关系用共享时间组表示**：事件上只存 `instant_size`，成员用 `same_instant_peers()` 按需查。
4. 缺 `when_sort`（或写坏）的事件不参与折叠，进 `unordered`；该属性因此不能是 `determined`。
   结构残缺与未定序并存时，**结构残缺优先**（进 `incomplete`）。
5. 结构残缺或身份冲突的事件不参与折叠：进 `incomplete` / `identity_conflict`，不作支持、
   不作否定、不覆盖更早的有效证据；该属性因此不能是 `determined`。归类时客体与受方取原始
   字段里认得出的 id（`raw_leg`）；提不出客体 id 的记 `unattributable-event` 异常。
6. 三个属性各自独立折叠：持有看 `transfer` / `grant` 的 `to`，保管看 `custody` 的 `to`，
   位置看 `move` 的 `to`。同刻不同属性的事件互不冲突。
7. 存在窗口：`birth` / `create` 开窗，`death` / `destroy` 关窗，`transform` 关旧开新；
   缺排序键的端点不产生边界但保留为未定序证据；结构残缺或身份冲突的端点不产生边界、进
   `blocked`；同一端点多次取最早。
8. 依赖存在窗口的两种阻塞——都只影响 `resolution` / `value`，**不改动属性自身的证据，也不把
   `status` 变成 `Both`**：
   - 开窗与关窗矛盾（关窗更早，或同刻既开又关）→ 不给区间（`interval_conflict`），依赖它的
     属性事件不作定论（`existence-conflict`）——冲突不许被当成「没有边界」而释放限制；
   - 端点事件**未定序** → 它可能发生在属性事件之前或之后，合法性无法判断，**保守阻塞**
     （`existence-unordered`）；V1 不做完整历史分支搜索。
9. 事件落在**明确**的存在窗口外 → 进 `anomalies`，既不作支持也不作否定。
10. 当前支持只算 `when_sort` 最大的那一组事件的受方（同刻多笔全算）；更早的组被覆盖，
    证据仍留在 `superseded` 里但不再算支持（候选因此可能是 `False`）。
11. 单个事件 `to` 多值：候选全留，不互为否定；属性 `multi-candidate`、`Unknown`。
12. 断言：流水存在时按相容性对账——断言值不在某笔当前事件的受方里，那笔事件就否定该断言
    候选，该断言也否定其它候选（协议 CA704「未定序时取交集」的口径由相容性自然覆盖：断言值
    必须落在**每一笔**当前事件的受方里）；没有流水时作支持，`assertion-only`。断言来自任何
    治理状态的卡片，证据上带卡片 `status`，采不采信由下游决定。
13. 否定逐条判相容，且在**全部支持证据落位之后**计算；同一份证据不得同时出现在同一候选的
    支持与否定里。**只给拥有自身有效证据（当前组支持、`superseded` 或断言）的候选注入否定**
    ——只出现在不可用桶里的候选保留候选位，不被更早的有效流水否定。
14. `blocked_by` 列出**全部**阻塞原因（含 `conflict` 与 `multi-candidate`），顺序与
    `resolution` 优先级一致；`resolution` 只取第一个作主要原因展示。

## 验收场景

### 首轮（S01–S10）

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

### 二次审计追加（S11–S17）

| 编号 | 场景 | 预期 |
|---|---|---|
| S11 | 先销毁、后创造、再移动 | 存在冲突不释放移动限制：`existence-conflict` / `status=True`（自身证据）/ `value=None`，移动证据保留 |
| S12 | 同刻创造与销毁，随后移交 | 后续移交不能无条件确定：`existence-conflict` |
| S13 | 移交缺少执行者 | 保留残缺记录与原因，`incomplete-evidence` / `Unknown`，不产生确定持有人 |
| S13b | 有效移交之后跟一笔残缺移交 | 更早的有效证据不被覆盖；属性仍不作定论 |
| S14 | 接收方列表部分损坏 | 不得只取剩余合法值形成确定结论：`incomplete-evidence` |
| S15 | 同刻冲突移交叠加持有断言 | **逐条核验**支持与否定证据来源；同一份证据不得同时出现在两边 |
| S16 | 相同事件 id 出现两次 | 两条都留、都标 `identity_conflict`、都不进状态；另记 `duplicate-identity` 异常 |
| S17 | 大量事件同时发生 | 事件上不存同伴清单，序列化规模线性增长（同刻成员按需查） |

### 三次裁决追加（S18–S20）

| 编号 | 场景 | 预期 |
|---|---|---|
| S18 | 未定序销毁影响移动 | `existence-unordered` / `value=None`，候选证据保留，自身证据不被污染 |
| S19 | 存在冲突不污染属性自身证据 | `existence-conflict`，但 `status` 照自身证据算（不是 `Both`），支持与否定列表原样 |
| S20 | 多种阻塞原因同时存在 | `blocked_by` 完整列出全部原因；逐项解除后依次减少，最终 `determined` |

### 四次审计追加（例行检查）

| 问题 | 场景 | 预期 |
|---|---|---|
| P1-1 | `object` 写成标量（漏方括号） | 残缺事件不蒸发：进 `incomplete` / `Existence.blocked`，属性不作定论；提不出客体 id 的记 `unattributable-event` |
| P2-2 | 冲突与多候选 | `blocked_by` 含 `conflict` 与 `multi-candidate`，顺序与优先级一致 |
| P2-3 | 只在不可用桶里的候选 | 保留候选位，不被更早的有效流水否定（候选 `status` 不是 `False`） |
| P2-4 | `when_sort` 写坏 | 属性层进 `unordered` 桶，不是 `incomplete` |
| P2-5 | `when` 形状错、非必填腿形状错 | 不阻断 `when_sort` 有效的折叠；原因留在时间线 `shape_errors` |
| P3 | 腿里的 id 格式不合法、跨卡片类型撞 id | 前者进 `incomplete` 不折成定论；后者算 `identity_conflict` |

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
- **未定序端点是保守阻塞，不做历史分支搜索**：只要客体有未定序端点，依赖它的属性就不作
  定论（`existence-unordered`），即使那笔端点事件其实不可能改变合法性。
- **同刻大规模互斥候选时，否定证据列表本身仍可能平方增长**：本版只保证时间线的同刻关系
  存储是线性的（S17）。已记录为后续性能优化事项。
- **断言字段（`owns` / `custody_of`）目标的 id 格式未在属性层校验**：本版只校验必填腿与折叠腿。
- **重复的非事件 id 不自动阻塞**：`store.collect` 只收第一张进索引，第二张的断言被索引规则
  自然排除，只出现在 `state.issues` 里。

## 文件清单

| 文件 | 是什么 |
|---|---|
| `__init__.py` | 对外入口：`load_world_state` 与公开类型 |
| `evidence.py` | 证据与四值：`Status`、`EvidenceKind`、`Evidence`、候选、属性、存在声明、异常 |
| `timeline.py` | 卡片指纹、事件卡 → 时间线：原始时间、排序依据、共享时间组、未定序、结构残缺、身份冲突 |
| `state.py` | 窗口感知的证据折叠：三个属性、存在声明、异常 |
| `world.py` | `WorldState`、查询入口、`to_dict()` / `to_json()` |
| `README.md` | 本文件：架构、状态字段与证据语义 |
| `tests/run_tests.py` | 65 项检查：四值与证据、折叠规则、S01–S20、四次审计例行检查、三把锁（不引 pytest） |

## 维护地图

| 要改什么 | 主要代码 | 测试证据 |
|---|---|---|
| 证据与四值 | `simulation/evidence.py` | 四值与证据字段检查、属性聚合 |
| 时间线、排序依据与同刻组 | `simulation/timeline.py` | S02、S09、S17、同刻分组、结构残缺判定 |
| 属性折叠与存在窗口 | `simulation/state.py` | S01–S08、S11–S16、S18–S20、折叠规则各条 |
| 查询入口与序列化 | `simulation/world.py` | S09、S10、边界行为 |
| 依赖方向与只读 | 全部 | 三把锁：不得 import `judges/`、`canonlint`、`classlint`、`spine`；不得有写文件调用；不得出现灰港的人物、物品 id 与事件数量 |

## 文档入口

本文件同时是模块架构说明与状态字段、证据语义说明。使用教程与维护指南尚不存在；PR 描述里
给出验收场景的实际结果与仓库原有回归结果。
