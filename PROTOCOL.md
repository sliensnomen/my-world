# 世界观治理协议（World Governance Protocol）v1.0.1

**状态：现行（治理正文为 2026-09-23 快照；§6.3 规则表随实现更新） ｜ 日期：2026-09-23**
**本文件的读者：协议实现者与规则维护者。条款用词“必须/应当/可以”为规范性词汇，含义同 RFC 2119 的 MUST/SHOULD/MAY。**

> **先按目的选入口**
>
> - 想查报错或通读规则：看[判定规则总表](docs/使用参考/判定规则总表.md)。
> - 想修改判定或核对协议条款：读本文，§6.3 是核心 CA 的权威规则表。
> - 想查某项决定何时、为何改变：看[协议修订史](docs/设计路线/协议修订史.md)。
>
> **本文档不是最高权威。** 权威按此顺序：
>
> 1. `world.schema.json` —— 条目格式的唯一契约；
> 2. 代码 + 测试 —— 行为由 `tests/snapshots/` 与 `classlint/tests/` 钉死；
> 3. 本文档 —— 规则表（§6.3，**48 条**）与代码逐条互证，其余叙述是当时的意图；与代码不一致时以代码为准。
>
> 版本号只有一个来源：`canonlint.py` 的 `PROTOCOL_VERSION = "1.38"`（即 JSON 输出里的 `protocol_version`）。
> 契约版本只有一个来源：`world.schema.json` 的 `x-contract-version = "0.10"`（即 JSON 输出里的 `contract_version`）；修订史里提到的 `0.2` 等是当时值。
> 标题里的 v1.0.1 是这份文档当年的修订号，不再表示“已冻结”的承诺——**先有工具，才有协议**。
>
> 正文中保留的“修订记录第 N 条”交叉引用，统一指向[协议修订史](docs/设计路线/协议修订史.md)。附录 B 的裁决记录仍留在正文，因为现行条款直接引用它。

---

## 1. 范围与地位

本协议定义一套用于多人共创世界的**治理数据模型与确定性审计规则集**：

- 条目格式（`frontmatter`（卡头）规范）；
- Canon 状态机（条目的生命周期）；
- 引用、矛盾、流通标注与名分依据（`canon_refs` / `conflicts_with` / `depends_on` / `exchanges_with` / `derives_legitimacy_from`）；
- 审计规则注册表（CA 编号规则集）。

本协议**不规定**：存储后端（git、数据库、纯文件皆可）、编辑界面、发布形式、AI 实现细节、权限模型。

**定位声明（2026-10 修订）：先有工具，才有协议。** 本文档是工具行为的描述与当时的意图记录，规则以代码与测试为准。
协议真正的用处不在"它是产品"，而在**它是可被第二份实现照做的清单**——没有第二份实现之前，"冻结"只是一个人的承诺。
`world.schema.json` 取代了本文档作为格式权威的地位，因为它能被机器验证，所以不会撒谎。

---

## 2. 基本数据模型

### 2.1 条目（Entry）

条目是世界的最小治理单元。**一个条目 = 一个 UTF-8 Markdown 文件**，由 YAML frontmatter 头与正文组成：

```markdown
---
id: gray-harbor
title: 灰港
type: location
author: 署名
date: 2026-10-05
status: canon
load_bearing: false
canon_refs: []
conflicts_with: []
depends_on: []
superseded_by: null
ai_assisted: false
---

正文。200–500 字起步。
```

### 2.2 frontmatter 字段表

| 字段 | 必填 | 类型 | 约束 |
|---|---|---|---|
| `id` | **必须** | string | 全库唯一；小写字母/数字/连字符；**一旦发布永不更改、永不复用** |
| `title` | 必须 | string | 显示名，可含任意字符 |
| `type` | 必须 | enum | `location` / `faction` / `character` / `event` / `item`；`x-<命名空间>-<名称>`（如 `x-wgp-religion`）为实验类型：能存、不判错，CA102 记 info（协议 1.1 起，与 `kind` 的泄压阀同一套） |
| `author` | 必须 | string | 实名/笔名皆可；实名映射表属实现细节，不入协议 |
| `date` | 必须 | date | ISO 8601（YYYY-MM-DD），首次创建日期 |
| `status` | 必须 | enum | 见 §3 状态机 |
| `load_bearing` | 必须 | bool | `true` = 显式声明为承重墙条目，触发 §5 全部义务 |
| `canon_refs` | 条件必填 | id 列表 | 与规范形 `relations` 二选一（CA101，协议 1.30）；本条目语义依赖的已定档条目，可以为空列表 |
| `conflicts_with` | 条件必填 | 列表 | 与规范形 `relations` 二选一（CA101，协议 1.30）；元素为 id 或对象（§4.1），可以为空列表 |
| `exchanges_with` | 可选 | 列表 | 元素为 id 或对象（`{id, what?}`）；**流通**关系，不参与承重判定（§4.3） |
| `derives_legitimacy_from` | 可选 | 列表 | 元素为 id 或对象（`{id, critical?, note?}`）；**名分依据**（§4.5）。与旧写法 `B legitimizes A` 同义（方向相反），判定完全一致；不进承重图，只查存在性（CA401）与目标状态（CA404：canon 条目的名分依据目标必须是 canon） |
| `owns` | 可选 | 列表 | 元素为 id 或对象（`{id, note?}`）；**占有**（A 占有 B，区别于控制：管家控制、领主占有）。判定（PE001）归 classlint 那一层；本层只建边并查目标存在性（CA401） |
| `controls` | 可选 | 列表 | 元素为 id 或对象（`{id, note?}`）；**控制**（A 控制 B）。判定（PE001/PE002）归 classlint；本层只建边并查存在性（CA401） |
| `extracts` | 可选 | 列表 | 元素为 id 或对象（`{id, what?, note?}`）；**抽取**（地租、税、剩余劳动…）。判定（PE001/PE004/PE005）归 classlint；本层只建边并查存在性（CA401） |
| `coerces` | 可选 | 列表 | 元素为 id 或对象（`{id, note?}`）；**暴力/镇压**（A 对 B 施加暴力）。判定（PE001/PE002）归 classlint；本层只建边并查存在性（CA401） |
| `legitimizes` | 可选 | 列表 | 元素为 id 或对象（`{id, note?}`）；**正当化**（A 给 B 合法性）；与 `B derives_legitimacy_from A` 同义。判定（PE003/PE009）归 classlint；本层只建边并查存在性（CA401） |
| `owes` | 可选 | 列表 | 元素为 id 或对象（`{id, what?, note?}`）；**债务**（A 欠 B）。判定（PE009）归 classlint；本层只建边并查存在性（CA401） |
| `relations` | 可选 | 对象列表 | **规范形**（v1.1）：元素 `{type, target, kind?, critical?, stance?, what?, note?}`，`type` 逐字取 §4.4 的规范名；与上面各具名字段判定等价（§5.4）。元素同样查目标存在性（CA401），拼写近失记 CA110 |
| `depends_on` | 条件必填 | 对象列表 | 见 §5.3/§5.4；承重墙必须声明依赖，可用本字段或规范形 `relations` 表达 |
| `layer` | 条件必填 | enum | 见 §5.2；`load_bearing: true` 时必填 |
| `superseded_by` | 条件必填 | id 或 null | 见 §3.4；`archived` 必填，其他状态可省略或填 null |
| `ai_assisted` | 必须 | bool | 见 §7 AI 条款 |
| `when` | 可选 | string \| number | 故事内时间/纪年：自由文本或有限数字（协议 1.2/1.37）。数字只作时间轴刻度，先后仍看 `when_sort`；`bool`/`NaN`/`Infinity` 仍归 CA109 |
| `when_sort` | 可选 | number | 时序排序键，只用于比较先后；不给就不参与时序判定（fail-open） |
| `event_kind` | 可选 | enum | 十二值：`transfer`/`custody`/`move`/`create`/`destroy`/`grant`/`birth`/`death`/`join`/`leave`/`transform`/`modify`；`x-` 前缀实验值合法（CA102 info）。给了它才是「完整事件」，才进流水判定；**事件字段只许出现在 `type: event` 的卡上**（协议 1.8，否则 CA109） |
| `by` | 可选 | id 列表 | 事件腿：施动者 |
| `to` | 可选 | id 列表 | 事件腿：受方（转移的接手人、移动的目的地） |
| `object` | 可选 | id 列表 | 事件腿：客体（被转移/移动/造/毁的那个） |
| `from` | 可选 | id 列表 | 事件腿（协议 1.4/1.11/1.12）：移动的起点，或转让/授予的「谁交出的」；分别由 CA711、CA713 与轨迹链对账 |
| `custody_of` | 可选 | id 列表 | 保管断言（协议 1.4）：本卡保管这些客体；与 `owns` 平行，受 CA709/CA710 对账 |
| `member_of` | 可选 | id 列表 | 组织归属断言（协议 1.6）：本卡属于这些组织；多值合法，受 CA712 对账（流水里最后一个动作是 `leave` 即打架） |
| `result` | 可选 | id 列表 | 事件腿（协议 1.7）：`transform` 的产物（新身份）；多值 = 一生多。旧身份（`object`）的存在窗口止于这笔，新身份的窗口始于这笔；持有者与位置不自动继承 |

**扩展字段：** 实现可以添加任何 `x-` 前缀的自定义字段；不带前缀的未定义字段**必须**被审计器拒绝（CA106），防止私有字段渗透进协议。

上表 32 个字段与 `world.schema.json` 的 `properties` 一一对应；其中 `relations` 是规范形，`canon_refs`/`conflicts_with`/`exchanges_with`/`derives_legitimacy_from`/`owns`/`controls`/`extracts`/`coerces`/`legitimizes`/`owes` 是兼容别名——两种写法进同一张边表再判定（§5.4）。`when`/`when_sort`/`event_kind` 与腿 `by`/`to`/`object`/`from`/`result` 是协议 1.2–1.7 的事件流水字段；
`custody_of`（1.4）与 `member_of`（1.6）是断言字段，不是事件腿。契约只约束形状，词表、必填腿、时序与账平是判定层的事（§6.3 CA7xx）。

### 2.3 引用语法

所有跨条目引用——包括各具名关系字段、规范形 `relations`、`superseded_by`、事件腿与 `custody_of`/`member_of` 断言——**必须**使用 `id`，**禁止**使用文件路径或标题。

理由：`id` 不可变，文件可以移动、重命名、换目录而不炸任何引用。文件路径是存储细节，不是身份。

实现应当提供 `id → 文件` 的索引构建；索引是缓存，不是数据。

**跨仓库引用（保留）：** 形如 `world:id`（含命名空间前缀）的引用为将来跨世界引用预留的语法。本版**不实现**。审计器遇到此类引用**必须**报 CA401（未支持的引用形式），**禁止**静默忽略或按本地 id 侥幸匹配。

---

## 3. Canon 状态机

### 3.1 状态定义

| 状态 | 定义 | 谁能动 | 进入条件 |
|---|---|---|---|
| `draft` | 提案档：未跑过、未审过 | 作者本人 | 创建即 draft |
| `trial` | 试水档：跑过/讨论过，未定论 | 作者 + 桌面现场 | 经一场桌或一次共创会 |
| `canon` | 已定档：主干强一致 | 仅升格评审 | 评审通过（理由必须引用宪章条款） |
| `archived` | 标灰封存（**非终态**） | 仅评审 | 降级裁决，或恢复程序的出发点 |

### 3.2 合法迁移

```
draft → trial → canon → archived
                  archived → trial    （默认恢复路径，重走升格）
                  archived → canon    （快速通道，须宪章声明，见 3.3）
```

- **升格** `draft → trial → canon`：不许跳级。
- **降级** `canon → archived`：唯一降级路径。不存在 `canon → trial`——"降回试水档"的意图通过 `archived` + 恢复程序实现。**降级不删稿。**
- **恢复**：一切恢复**必须**走评审。默认路径为 `archived → trial → canon`（与升格同标准，理由引用宪章条款）。

工具侧：`set_fields`（CLI 与 `POST /api/status` 共用）按本节状态机校验迁移——跳级、降级、仓库宪章未声明快速通道的 `archived → canon` 一律拒绝且**不写盘**；卡片 frontmatter 里的 `x-fast-lane` 不构成授权（协议 1.36）。时间与次数类程序约束不参与判定。

### 3.3 恢复快速通道与上诉期

仓库宪章**可以**声明：

- 允许 `archived → canon` 直接恢复（快速通道）：在仓库根 `CONSTITUTION.md` 的 `## 治理程序` 下逐字写一行 `- fast-lane: true`；
- 恢复/上诉的冷却期与次数上限。

宪章未声明时，一律走默认路径 `archived → trial → canon`，且不设冷却期与次数上限。**协议不硬规定程序参数，把它们留给各世界的宪章——治理密度是地方事务。**

降级裁决后设 72 小时上诉期（建议值，宪章可改）。上诉期是**程序性概念**，由宪章和协作流程执行，**不进入数据模型**——lint（审计）不感知时间。

### 3.4 降级的级联处置（消灭"stale 引用"）

降级一条 `canon` 条目会触发下游 `canon_refs` 的降级处置：有有效承接者时由 CA402 报在引用方，没有有效承接者时由 CA405 报在 archived 条目侧。为消除协议死锁，降级裁决**必须**附带处置方案：

1. 评审执行降级时，**必须**在 `archived` 条目上填写 `superseded_by`，指向承接其地位的条目（可以是新条目或既有条目）；确无承接者时填 `null` 并在裁决理由中说明。
2. 降级的同时，评审**必须**生成 CA504 影响报告，列出该条目的全部下游依赖者，作为待复核工单。
3. 工单关闭前，CA402/CA405 按上述分工照报 error，**协议不提供豁免**。违规必须在工单中实质性解决（改指向 `superseded_by` 目标、或修改正文消除依赖），不允许"标记 stale 后放着不管"。

设计理由：stale 标记是债务的合法化，与本协议"降级不删稿但也不留暗账"的立场冲突。允许的唯一缓冲是工单本身，不是数据里的豁免位。

---

## 4. 矛盾标注（矛盾合法化）

**核心条款：** 矛盾不是错误，是数据。裁决不是选一边，而是标注矛盾、两条分支都保留（"Everything is canon, but not everything is true"）。

### 4.1 标注形式

`conflicts_with` 的元素可以是：

```yaml
conflicts_with:
  - other-entry-id                     # 简式：纯 id，对称义务生效
  - id: official-record                # 带 stance 的对象式
    stance: heretic                    # 本条目自认的叙事地位
```

对象式只允许 `id` 与 `stance` 两个键（外加 `x-` 前缀扩展）：多写一个键 = CA107。
`stance` 的**取值**不在存储层判——写成列表也照旧建边，由 CA102 报「取值非法」
（形状坏掉时不吞边，是存储层的既定分工）。

`stance` 三值，**描述本条目自认的世界内叙事地位**：

| stance | 含义 |
|---|---|
| `official` | 本条目代表主流/官方叙事 |
| `heretic` | 本条目为异端/边缘/被压制叙事 |
| `unknown` | 地位未定（默认） |

### 4.2 规则

1. 矛盾不阻塞任何状态迁移：`canon` 条目之间允许存在 `conflicts_with` 边。
2. 矛盾条目在世界内解释为不可靠叙述（地区差异/阵营宣传/纪年错位）。**翻译优先**：能世界内解释的不许动刀。
3. **对称义务的放宽：** 双方均用简式标注时，互指为义务，缺失回指报 CA403 warning；**本关系的任何一端使用对象式（带 `stance`）时，视为有意的不对称，CA403 不报**——异端叙事本就常常没有官方的回指。"本关系的一端"仅指这对矛盾双方指向对方的这两条边，与各自对其他条目的标注形式无关。
4. 强弱语义（谁先被相信）由呈现层依据 `stance` 渲染，协议只保证标注存在。
5. `conflicts_with` 的目标状态**不设约束**：可以指向任何状态的条目——提案挑战已定档、已定档与待定档互相矛盾，都是常态，不是违规。

### 4.3 流通标注（`exchanges_with`，v1.1 新增）

`exchanges_with` 表示**两条目互相提供东西**——分工、互市、贸易、朝贡往来。它的形状与
`conflicts_with` 同构（id 或 `{id, what?}`），但它说的是**流通**，不是**承重**：

- 交换不进入承重判定的任何一张图：CA501（层级方向）、CA502（物质族成环）、CA503（承重墙
  须有物质来源）都不看它，CA504 的影响闭包也不走它。
- 因此「A 与 B 互相交换」在模型里**合法**，不会被判成永动机。要表达「A 与 B 互相供养、
  谁断了谁都塌」，仍然写两条 `depends_on`——那**应当**报 CA502 的物质族成环，因为那个环里
  确实没有外部底座。
- 目标存在性照查（CA401）；目标状态不设约束（与 `conflicts_with` 同口径，交换对象降级
  不构成违规）。

这条关系是补上一个真实缺口：**以前没有表达「交换」的合法写法**，于是互相交换的两个条目
只能写成两条 `depends_on`，被判成永动机；作者要么改模型、要么关规则。判词是「这个环里没有
外部底座」，而交换本来就不声称有底座——关系名错了，不是世界错了。

### 4.4 关系名与定义（唯一真值表在契约）

关系名、可接受的拼法变体、以及**每一条关系的定义（`means`）**都写在
`world.schema.json` 的 `x-relation-vocabulary` 里，两个引擎读同一份。本文档不再复述定义，
以免出现第二份会过期的说法。

**「物质依赖」的定义**（契约 `x-strict-vocabulary.depends_on.kind`，词表只有一份）：`depends_on`
的 `kind` 落在 `resource` / `production` / `economy` / `fiscal` / `manpower` 五值时，依赖的是
**要被人生产出来、会耗尽、能断供**的东西，受 §5 三条规则约束；`x-` 实验值是**规范依赖**
（依赖的是说法/名分，不是物资），三条规则豁免——豁免不等于无意义，只是这三条判不了它。

v1.1 起，名分依据**不再借用 `depends_on` 的 `kind`**（§4.5）：它有了自己的关系名，
所以「算不算承重」由**关系名**决定，`kind` 只回答「靠哪一类物资」。这条拆分消灭了旧写法里
一个真实的合法绕过口——`kind` 曾经既是类别标签又是承重门禁，拼错或省略就能悄悄关掉整族判定。

### 4.5 名分依据（`derives_legitimacy_from`，v1.1 新增）

`A derives_legitimacy_from B` 表示「A 的说法以 B 为依据」——王权来自神授、产权来自惯例、
命令来自授权。它与旧写法 `B legitimizes A` 是**同一句话**，方向相反：两个引擎都把前者
翻译成后者再进图（classlint 的 `legitimizes` 图），因此：

- **判定完全一致**：同一个闭环、同一个外部锚点、同一条报在哪一侧，两种写法逐条相同。
  `tests/world-*` 与 `classlint/tests/legit-canonical-*` 夹具守着这条。
- **不进任何承重图**：CA501 / CA502 / CA503 / CA504 都不看它。名分来源断了是叙事问题，
  不是供应链断裂。
- **查存在性与状态门禁**：目标条目必须存在（CA401）；`canon` 条目的名分依据目标必须是 `canon`（CA404，协议 1.31），否则报 error。它不套用 `conflicts_with`/`exchanges_with` 的「归档即失效」口径——不报 CA402，也不报 CA405。
- **它不冒充生产关系**：classlint 的 PE001 / PE004 / PE005（抽取/供给）不看它；PE003
  （合法性闭环）看它，这正是它存在的意义。

**旧写法兼容**：`depends_on` + `kind: legitimacy` 仍然被接受，存储层按契约
`x-relation-vocabulary.deprecations` 把它归一成这个关系名，**判定结果与迁移后逐条相同**；
同时记一条 CA111 warning 提示作者改写。废弃不静默，也不让旧数据变成错误。

---

## 5. 政治经济学链条（承重墙的结构化约束）

### 5.1 动机

设定的多数矛盾不是文本互斥，而是**供应链断裂**（贫穷农业国养十万常备军）。本协议将政治经济学的层叠模型编码为可机器检查的推导链，使此类矛盾从语义问题降格为图论问题。

### 5.2 层级字典（协议常量，八层，刻意最小）

```
geo → resource → production → economy → fiscal → military → political → ideology
```

每层有确定的**链条序号**（geo=0 … ideology=7）。字典的扩展走协议变更程序（§9），实现**不得**私增层级。

### 5.3 承重墙条目的义务

承重墙身份由 `load_bearing: true` **显式声明**，声明即承担全部义务：

| 义务 | 缺失后果 |
|---|---|
| 填 `layer` | CA302 **error** |
| **声明**依赖（见下表） | CA302 **error** |

CA302 判的是「有没有声明」，不是「有没有边」——所以下面这些写法**判定结果必须相同**。
「对依赖什么都没说」与「声明了没有依赖」是两件事：

| 写法 | 声明了吗 | CA302 |
|---|---|---|
| 什么都没写 | 否 | **error** |
| `depends_on: []`（字段在） | 是（空） | — |
| `relations: []`（规范形整表为空） | 是（空） | — |
| `relations:` 里只有别的边（如一条 `conflicts-with`） | 否 | **error** |
| 只写 `conflicts_with:`、没碰依赖 | 否 | **error** |
| `relations:` 放别的边 + `depends_on: []`（混用） | 是（空） | — |
| `relations:` 里有一条 `depends_on` 边 | 是 | — |

规范形是一张混装的关系表，没有单独的「空 `depends_on`」条目，所以「空依赖 + 别的边」
只有混用写法能表达：`relations:` 放别的边、`depends_on: []` 显式声明空。混用是**契约支持**
的写法（`world.schema.json` 的 `x-relation-source.written-form`），不是将就。

仅命中附录 A 关键词但未声明 `load_bearing` 的条目，CA301 发出 **warning**（提示作者考虑声明）。"必须"只落在显式声明上，审计器不替作者做决定。

### 5.4 `depends_on` 对象 schema（kind 五值定集，v1.1）

每个元素**必须**包含以下三个必填字段，可以另加 `note` 与 `x-` 扩展字段。**这条对两种写法同样成立**：旧具名字段 `depends_on:` 的元素按 `id`/`kind`/`critical`，规范形 `relations:` 里的 `depends_on` 项按 `target`/`kind`/`critical`——缺一个就报 CA107，两条路径都不跳过，否则「规范形省掉 `kind`」就能合法地关掉 CA501/CA502/CA503（见 §9 v1.1 修订记录第 2 条）。`note` 仅供人读，不参与判定。

| 字段 | 类型 | 约束 |
|---|---|---|
| `id` | id 引用 | 必填 |
| `kind` | string | 必填。**五值初始集**：`resource` / `production` / `economy` / `fiscal` / `manpower`（哪一类物资）；集外仅允许 `x-` 前缀实验值（如 `x-faith`），作为协议的长期泄压阀，CA108 info 级收集证据。v1.1 起 `legitimacy` **不再是 kind 值**——名分依据是关系名（§4.5） |
| `critical` | bool | 必填；`true` = 断供即崩塌 |

缺必填字段、含未定义的非 `x-` 字段 = CA107 error；`kind` 在初始集外且无 `x-` 前缀 = CA108 error，有 `x-` 前缀 = CA108 info 级提示（计入案例收集）。

**kind 分族（v0.5 起的物质族；v1.1 收窄为单族）：** 初始集的物质族是 `resource` / `production` / `economy` / `fiscal` / `manpower`——自下而上流动，受 CA501 层级方向约束与 CA502 环检测。

v0.5–v1.0 期间 `legitimacy` 也占一个 kind、自成一族（规范族：自上而下流动，豁免 CA501、不参与 CA502）。**v1.1 已把名分依据拆成独立关系名 `derives_legitimacy_from`**（§4.4/§4.5），`kind` 里**不再有** `legitimacy`：旧写法 `depends_on` + `kind: legitimacy` 仍接受，存储层归一成新关系名并记 CA111 提示改写。`x-` 实验 kind 仍是规范流——豁免 CA501、不参与 CA502。

`depends_on` 只表达**供养关系**（断供即崩），**不得**用来表达"主题相关"（那用 `canon_refs` 或正文叙述）。

**两种写法，判定等价（v1.1）：** 关系可以写成旧具名字段（`depends_on:` / `conflicts_with:` / `canon_refs:` / `exchanges_with:` + classlint 的关系字段），也可以写成规范形 `relations:`（形状见 `world.schema.json` 的 `x-relation-source`）。审计器把两种写法归一化到同一张边表（`Entry.relations`）之后再判定——**同一条边，写在哪，报的都一样**，§5.4 的 `kind`/`critical` 必填对两条路径同样成立。

剩下的唯一差异在**未知 `type` 值**上：规范形里未知的 `type` 原样保留、不下判语（自由档允许用户自定义关系名，见 §4.4），但**与任一规范名编辑距离 ≤1**（去掉连字符/下划线后算）的值会记一条 CA110 warning（拼写近失守卫），并把这条边**按规范名建进图**——`depends-onn` 这类手滑既不能静默漏判，也不能凭空造出别的结论（v1.1 修订记录第 5、19 条）。另一方面，自定义关系名（`mentor-of`）的**悬空目标**两个引擎都查（CA401 / CL105）：这一处以前只有 classlint 查，属于未登记的差异，v1.1 修订记录第 19 条收起。

### 5.5 链条合法性

**先看适用对象（工具行为，照此实现才逐条一致）：** 下面第一条（CA501）与第三条（CA503）**只检查
`load_bearing: true` 的条目**；第二条（CA502）在**全部条目**的物质族子图上跑；第四条（CA505）是仓库级。
也就是说：**没声明承重墙的条目不会被链条规则打扰**——声明承重墙才是承担义务的方式（§5.3）。

- **物质族** `depends_on` 目标的 `layer` 链条序号**必须 ≤** 本条目 `layer` 的链条序号；**同层依赖允许**。违反 = CA501 error。规范族边不做方向检查。**仅对承重墙条目检查。**
- **物质族**依赖子图**必须**无环（A 养 B、B 养 A = 永动机）。违反 = CA502 error。规范族互锁（如"魔戒↔支配者"）合法。**对全部条目检查**（环不分承重墙）。
- `layer` 为 economy/fiscal/military/political（序号 3–6）的承重墙条目，若 `depends_on` 中没有任何**物质族** `critical: true` 依赖，CA503 发出 warning（空中楼阁提示）。ideology 层豁免——规范节点不吃物质饭。
- **仓库级检查 CA505（warning）：** 全库存在 military/political 层承重墙条目，但没有任何 `layer: fiscal` 的条目（不要求是承重墙）时，提示财政维度可能缺失（刚铎型盲区：帝国养兵而全库无账）。
- 目标状态约束见 CA404（§6.3）。

### 5.6 变更影响报告

审计器**必须**（兼容治理级，见 §8）提供：给定条目变更或降级时，输出其 `depends_on` 反向传递闭包（全部下游依赖者）作为待复核队列。这使"改 A 炸 B"从事故变为工单。

### 5.7 边界声明

链条证明**结构完整性**，不证明**数值自洽**（关税收入是否真养得起舰队）。数值/合理性验算属 AI 审计层（CA9xx）与人工裁决，不在确定性规则范围内。

---

## 6. 审计规则注册表

### 6.1 编号段

| 段 | 类别 | 性质 |
|---|---|---|
| CA1xx | 结构（frontmatter/解析/schema） | 确定性 |
| CA2xx | 内容（查重/篇幅） | 确定性 |
| CA3xx | 承重墙触发 | 确定性 |
| CA4xx | 引用与状态机 | 确定性 |
| CA5xx | 政治经济学链条 | 确定性 |
| CA6xx | econ 扩展包（数值系统） | 确定性 |
| CA7xx | 事件流水 | 确定性 |
| CA9xx | AI 语义审计 | **建议性，永不进退出码** |

### 6.2 审计中立性条款

**权限信息不进入数据模型。** 条目的 frontmatter（含 `x-` 扩展字段）**不得**携带权限、角色、治理身份等信息；实现**不得**让任何 frontmatter 字段改变确定性规则的判定结果。同一仓库快照喂给任何兼容实现，确定性判定必须逐条一致——作者是创始人还是路人，不影响 lint 的嘴。

权限模型（谁能动 `canon/main/`、评审组构成）属 forge/CI 层与各世界宪章，见附录 B 第 2 条裁决。

### 6.3 确定性规则定义

| 编号 | 级别 | 定义 |
|---|---|---|
| CA100 | error | 文件无法解析（无 frontmatter / YAML 错误 / 非映射） |
| CA101 | error | 必填字段（§2.2）：`canon_refs`/`conflicts_with` 与规范形 `relations` 二选一——写了 `relations` 的卡不必再抄两个空数组（协议 1.30）；其余必填按 §2.2，含条件必填 |
| CA102 | error | 枚举字段非法（`type`/`status`/`layer`/`stance`/`event_kind`）；`type` 或 `event_kind` 是 `x-` 实验值时降为 info（协议 1.1 / 1.2） |
| CA103 | error | `date` 非法。只收**日期**：YAML 原生日期对象（`date: 2026-10-15` 没加引号时会被 YAML 解成 `datetime.date`）与契约要求的 ISO 字符串（`"2026-10-15"`）；带时间的 `datetime`（`2026-01-01T08:00:00`）是「时间点」，不收（协议 1.17，issue #46）。字符串必须**逐字符**匹配 `^\d{4}-\d{2}-\d{2}$`——`"20261015"`（ISO 基本格式）与 `"2026-W42-6"`（周历）曾被 `date.fromisoformat` 静默收下，与本条文案和契约 pattern 都矛盾；形状对了还要验真日（`"2026-02-30"` 报错）。工具自己写出的卡是字符串形态 |
| CA104 | warning | `trial`/`canon` 条目正文少于 200 字（计数算法见 §6.6） |
| CA105 | error | `id` 语法非法：含小写字母/数字/连字符以外的字符，或不是字符串 |
| CA106 | error | 存在不带 `x-` 前缀的未定义字段 |
| CA107 | error | `depends_on` 对象违反 §5.4 schema（缺必填字段/含未定义的非 `x-` 字段）；规范形 `relations` 的注解键按**这条关系**校验（契约 `names[*].attrs`：`owns` 只收 `note`、`exchanges_with` 收 `what/note` 等），多写非 `x-` 键报本条（协议 1.18，issue #40 F1） |
| CA108 | error/info | `depends_on[].kind` 在初始集外：无 `x-` 前缀 = error；有 `x-` 前缀 = info（案例收集） |
| CA109 | error | 字段类型/格式非法：`canon_refs` 非列表或元素非字符串、`load_bearing`/`ai_assisted`/`critical` 非 bool、id 引用不符合 `^[a-z0-9-]+$` 格式（`world:id` 形式除外，归 CA401）等；`when` 既不是字符串也不是有限数字（`bool`/`NaN`/`Infinity` 不算数字，协议 1.37）；关系字段写成显式 `null`（`depends_on: null` 等——null 不等于「没写」，协议 1.17）；事件字段（`event_kind` / `when` / `when_sort` / 五条腿）出现在非 `type: event` 的卡上（协议 1.8；`when`/`when_sort` 自 1.18 起一并拦）也归本条 |
| CA110 | warning | 关系名拼写近失：规范形 `relations[].type` 与某个规范关系名的编辑距离 ≤1（如 `depends-onn`、`depend_on`、`extractss`）。距离在**去掉连字符/下划线之后**计算——不这么做，量的是分隔符风格而不是「打错没有」，协议自己举的例子 `depends-onn` 就会落在阈值之外、整条边静默。工具**真的把这条边按规范名建进图**（CA401/CA501/CA504 照判），本条只提示疑似拼写错误；距离 ≥2 的名字原样保留、不提示（自由档，见 §5.4） |
| CA111 | warning | 旧写法迁移提示：某个关系名拆分前用「旧关系名 + 某个注解值」表达（见契约 `x-relation-vocabulary.deprecations`）。工具**已按新关系名判定**（结论与迁移后逐条相同），本条只提示作者改写，例如把 `depends_on` 里 `kind: legitimacy` 的那一条改写成关系名 `derives_legitimacy_from`。字段名按契约登记的每一种拼法都认（`depends_on` / `depends-on` / `dependson`，协议 1.17，issue #45）。这是唯一允许的迁移提示；迁移完成后本条不再触发 |
| CA112 | error | YAML frontmatter 里有**重复键**。PyYAML 是 last-wins（后者覆盖）且一声不响：`depends_on` 写两遍时，写在前面的那一条边在解析结果里彻底消失，而所有规则都看不见它——「写了两遍」与「只写一遍」在工具眼里完全一样。本条规定必须报出来；写入命令（`link`）遇到重复键直接拒绝改写 |
| CA114 | error | `id` 重复（两张卡撞同一个 id）。按路径序首个入索引：别人引用这个 id 时指的是前者，**被遮蔽那一份自己的出边照旧检查**（它没进索引不等于没写错） |
| CA201 | warning | 两条目正文相似度 ≥ 阈值（默认 0.85；预处理与最短长度见 §6.6）。**降级承接对豁免**：`superseded_by` 声明的两方相似是要求的，不是疑似重复；**豁免只认声明方 `status: archived`**——canon 等其它状态写 `superseded_by` 不免查重（协议 1.13）；**精确重复不设 100 字下限**：≥40 字的两张卡正文完全一样照报 |
| CA301 | warning | 命中附录 A 关键词但 `load_bearing` 非 `true`（提示考虑声明）。**只对已定档条目（trial/canon）发出**：draft 还没到做决定的时候，而 `--strict` 会把 warning 当失败 |
| CA302 | error | `load_bearing: true` 但缺 `layer`，或既没有 `depends_on` 字段也没有规范形 `relations` 字段（显式空列表仍算已声明） |
| CA401 | error | 引用指向不存在的 `id`（坏 YAML 的卡若原文还能认出 `id:`，不报本条——由那张卡的 CA100 负责，协议 1.18，issue #40 F3）；或引用为 `world:id` 形式（本版未支持，**禁止静默忽略**）。**覆盖契约列过的每一种关系**：`canon_refs`/`conflicts_with`/`depends_on`/`exchanges_with`/`derives_legitimacy_from`/`superseded_by`，以及语义归 classlint 那一层管的生产关系 `owns`/`controls`/`extracts`/`coerces`/`legitimizes`/`owes`，和协议 1.2/1.4/1.7 的事件腿 `by`/`to`/`object`/`from`/`result` 与保管断言 `custody_of`、归属断言 `member_of`。规则归属不改变一件事：指向不存在的 id 是结构问题，判定层不许看不见它。**自由档的自定义关系名同样查**（`relations: [{type: mentor-of, target: ghost}]` 报 CA401，与 classlint 的 CL105 一致） |
| CA402 | error | `canon_refs` 目标状态为 `draft`/`trial`；或目标为 `archived` 且已填**有效**的 `superseded_by`（提示迁移至承接条目）。目标为 `archived` 且没有有效承接者（未填、`null`、坏值、指向不存在、指向自己）时**不报本条**，由 CA405 在 archived 条目侧单独报告，避免双报；迁移指引里印出的承接条目一定是真存在的那一个 |
| CA403 | warning | `conflicts_with` 双方均简式且缺回指（对象式标注豁免，见 §4.2） |
| CA404 | error | `canon` 条目的 `depends_on` 或名分依据（`derives_legitimacy_from`，含拆分前的 `depends_on + kind: legitimacy`）目标状态非 `canon`（链条依赖与名分依据只能建立在已定档上） |
| CA405 | error | `archived` 条目仍被 `canon_refs` 引用，且**没有有效承接者**：`superseded_by` 未填、为 `null`、不是 id 字符串、指向不存在的条目、或指向自己（前两者见 v1.0.1 澄清）——降级处置不完整。判据是「承接者真的存在」，不是「字段非空」：一个坏值曾经能把这条 error 静默消音 |
| CA501 | error | **物质族** `depends_on` 目标的链条序号 > 本条目的链条序号（规范族边豁免）；目标没有 `layer` 时报「没有可比较的 layer」——物质族承重依赖的锚点必须有 layer（issue #38，协议 1.15） |
| CA502 | error | **物质族或 x- 实验类别**的依赖子图存在环（x- 是泄压阀，但成环不是） |
| CA503 | warning | economy/fiscal/military/political 层承重墙条目无任何**物质族** `critical: true` 依赖（ideology 层豁免）；只统计「目标存在且有 layer」的依赖——无 layer 目标归 CA501，不再拿 `kind` 冒充层级（协议 1.15） |
| CA505 | warning | 仓库级：存在 military/political 层承重墙条目，但全库没有任何 `layer: fiscal` 的条目（财政维度缺失提示；条目不须为承重墙） |
| CA504 | report | 变更/降级影响报告：输出变更条目的下游传递闭包（**不含主体自身**——`--impact x` 问的是「谁依赖 x」，环由 CA502 单独报） |
| CA701 | warning | 时序倒流：事件 A 的 `depends_on` 里有事件 B，两边都有 `when_sort` 且 B > A（要求 B ≤ A，相等合法）。任一边缺 `when_sort` 即豁免；非 `type: event` 的卡不参与。**`when_sort` 相等即同刻，同刻没有先后**——流水里的 id 序只是输出稳定键，不是时序（协议 1.8） |
| CA702 | error | 账不平：完整事件的必填腿缺失或为空（`transfer`/`custody`/`grant` 要 `by`+`to`+`object`，`move` 要 `object`+`to`，`create`/`destroy`/`birth`/`death`/`modify` 要 `object`，`join` 要 `by`+`to`，`leave` 要 `by`+`from`，`transform` 要 `object`+`result`）。腿形状写坏归 CA109，不双报 |
| CA703 | warning | 无源之财 + 交出者不是持有人：`transfer`/`grant` 的客体在它之前没有任何持有证据——只认 **canon** 卡上的 `owns` 断言（draft/archived 是草稿/旧稿）与更早流水；本世界内 `create`/`birth` 过的客体，**只有第一笔**转手允许来源不在断言里（造物者不可知），之后的每一笔 `from` 都必须命中该客体的当前持有证据（协议 1.16，issue #42）。**同刻多笔** `transfer`/`grant` 按 `(object, when_sort)` 分批次：同批共享第一笔豁免和上一严格时刻持有证据，不拿同批另一笔的 `to` 当历史；批次落点不一致时保留全部候选，不按 id 选一笔（协议 1.35）。事件自身缺 `when_sort` 即豁免 |
| CA704 | error/warning | 结论与流水打架：手写 `owns` 断言与流水推出的最终持有者不一致（只对有 `transfer`/`grant` 流水的客体比对；无流水的客体断言即全部历史）。**多值受方 = 归属未定序**：最终那笔的 `to` 多于一个 id 时，派生状态的报告取第一个，CA704 对列表里任一受方的断言都放行；更早一笔的受方已被转手，不放行。**同刻多笔转让**（协议 1.8/1.10）：同一客体在最大 `when_sort` 上有多笔转让且受方集合不同 → **warning**「归属未定序」，不许按 id 序挑一笔当最终持有者；该 warning **与有没有 `owns` 断言无关，每客体只报一条**（协议 1.10）；受方集合一致则按一致集合对账，仍是 error |
| CA705 | warning | 死人做活事：事件的 `by` 里有人在**严格更早**（`when_sort` 较小）的事件里已 `death`；同刻不算。**`death` 事件自身也查**（协议 1.8）：死者不能再当任何事件的施动者，包括另一笔 `death` |
| CA706 | warning | 半截事件：`when` 与 `event_kind` 只给了一个。两个都给才是完整事件，都不给就是普通史料卡（协议 1.1 的世界在 1.2 下不红） |
| CA707 | warning | `owns` 断言互搏：同一客体被多张卡断言持有。派生状态按 id 序取第一个只是「报告需要一个确定答案」，不是裁决；请统一到一张卡上断言，或改用流水表达流转。与有无流水无关 |
| CA708 | warning | 不存在的东西在动弹：客体的事件落在它自己的存在窗口外——`create`/`birth` 开窗、`death`/`destroy` 关窗、`transform` 关旧窗开新窗（取最早的边界；缺 `when_sort` 的边界不产生窗口）。`modify` 是普通客体事件，不是端点；同一 id 的变化不关闭或打开窗口。非端点事件查 `object`/`by`/`from`/`to` 四腿，端点事件只查 `by`；端点事件自身豁免；`by` 腿的死后施动者归 CA705，本条不双报（协议 1.16，issue #44） |
| CA709 | error/warning | 结论与流水打架（保管版）：手写 `custody_of` 断言与 custody 流水推出的最终保管人不一致。custody 不改变持有者、只改保管；多值受方与 CA704 同口径（最终那笔 `to` 列表里任一受方放行）。同刻多笔 custody 且受方集合不同 → warning「未定序」（协议 1.8/1.10，与 CA704 对称：**与有没有断言无关，每客体一条**）。**未定序时断言仍须落在全部候选保管人的交集里，否则照报 error（1.14）** |
| CA710 | warning | `custody_of` 断言互搏：同一客体被多张卡断言保管（CA707 的保管版） |
| CA711 | warning | 轨迹断裂：`move` 的 `from` 对不上链上当前位置（上一笔 `move` 的 `to`）。只查存在窗口内的 `move`（窗外归 CA708，不双报）；上一笔 `to` 多值则位置「未定」，跳过校验直到单值 `to` 重新锚定；`from` 多值时当前位置在列表里即放行；缺 `from`/`when_sort` 不查。**同刻多笔 `move`**（协议 1.8）之间没有先后：同刻先合并位置（目的地一致才确定，不一致即「未定」），只有**严格更晚**的 `move` 才与它比对 |
| CA712 | error | 结论与流水打架（成员版）：手写 `member_of` 断言，但该人流水里对那个组织的最后一个动作是 `leave`——要么补一笔 `join`，要么撤断言。组织没有流水时断言即全部历史，不判。`member_of` 多值合法（一个人可以在多个组织），所以只有对账、没有互搏规则。**同刻 join 与 leave 并存**时最后动作未定序 → fail-open，不报（协议 1.8）。**类型门禁**：主体须 `character`/`faction`，目标须 `faction`（目标悬空交 CA401）（协议 1.15） |
| CA713 | warning | 转让起点断裂：`transfer`/`grant` 的 `from` 对不上链上上一笔的受方（上一笔 `to`）。口径同 CA711：上一笔 `to` 多值则起点「未定」，跳过校验直到单值 `to` 重新锚定；`from` 多值时落点在列表里即放行；缺 `from`/`when_sort` 不查；同刻转让不排序、不互为「上一笔」 |
| CA715 | warning | canon 条目通过 `canon_refs`/`depends_on`/`derives_legitimacy_from` 之外的关系（`owns`、`conflicts_with`、`exchanges_with` 等）引用了非 canon 目标——要么把目标升格，要么把这条关系写成 x-。名分依据目标的状态由 CA404 单独判，本条不重复 |
| CA719 | error | 成员链断了：`leave` 之前没有 `join`，卡上也没有 `member_of` 断言——退会必须有入会（同刻 join/leave 不排序，fail-open） |
| CA720 | error | 自己转给自己：`transfer` 的 `from` 与 `to` 是同一实体——转让必须换持有者（同刻不排序；`grant` 不在此列） |
| CA721 | warning | 实体卡未被任何事件引用（1.4 事件优先）：引用口径只数事件五腿（`by`/`to`/`object`/`from`/`result`）与事件卡 `canon_refs`（规范形同判），实体间关系与正文 mention 不计。archived 实体卡豁免；事件卡自身不查；没有 `type: event` 卡的世界整体沉默；draft 照报 |
| CA718 | error | 承接链不成立：承接者未定档（draft/archived）、类型与原条目不同、或 `superseded_by` 互相承接成环——降级处置没有终点 |
| CA717 | error | 事件腿指向的实体类型与事件语义不符（`by` 只收 character/faction；`join` 的 to 只收 faction；`move` 的 to/from 只收 location；`birth` 的 object 只收 character；`destroy` 的 object 只收 item/location 等）——不是所有 id 都能当所有腿 |
| CA716 | warning | `when` 是数字且与 `when_sort` 方向相反：同一客体的两个事件，`when_sort` 更小（严格）的那笔 when 更大——故事时间与排序号对不上。数字 `when` 自 1.37 起是合法刻度；纪年与先后可以同时存在，先后仍以 `when_sort` 为准。**同刻（`when_sort` 相等）不比较**——同刻没有先后（协议 1.8），判语不声称事件谁排在谁前面（协议 1.38） |
| CA714 | error | 端点事件不唯一或顺序矛盾：同一客体出现两次 `birth`/`create`、两次 `death`/`destroy`，或先死后生；`transform` 的 result 早已出生/终结，或客体在销毁后又被 transform，或同一笔 `transform` 的 `object` 与 `result` 有交集（自转化）。存在窗口统一从 `endpoint_boundaries()` 折叠；同刻端点事件不额外按 id 排序（协议 1.35） |
| CA109（元数据） | error | `title` / `author` 必须是非空字符串；关系边指向自己（自指）也报 CA109 |

**无传递违规原则：** CA402/CA404/CA405 只判**直接边**的违规。A 引用 B、B 违规并不使 A 连带违规；"连带影响"是 CA504 报告的职责，不是 error 的传染。

**「不双报」原则与它的边界（v1.5 澄清，不改语义）：** 同一句话只报一次——腿形状写坏归 CA109，不叠 CA702；重复 id 归 CA114，不叠 CA105；窗口外的 `move` 归 CA708，不叠 CA711。但**不同的矛盾可以叠加在同一张卡上**：「断言 vs 流水」（CA704/CA709）说这张卡和账对不上，「断言 vs 断言」（CA707/CA710）说两张卡互相打架——修一处不消灭另一处，所以两条都报，这不是双报。**双报声明按主体消费（协议 1.37）**：CA402 与 CA405 以同一个 archived 目标为 `subject`，CA705 与 CA708 以「事件 id + 腿」为 `subject`；同一主体上只留压制方，不同条目、不同腿不互相压制。声明只删重复，不新增或改判。

**三张依赖图（同一份 frontmatter，三条规则读的子图各不相同，必须分别记）：**

- **CA501 / CA503**（承重链条规则）：只读该条目**自身**的 `depends_on` 边。CA501 按 `kind` 判层级方向（落物资五类才判）；CA503 数物资类里 `critical: true` 的有几条。两者都以 `load_bearing: true` 为门禁。名分依据（`derives_legitimacy_from`）不在这张图里。
- **CA502**（物质族成环）：读全库 `depends_on` 边的**物质族子图**（目标条目必须存在）。只看 `kind` 是否落在物质族；不看 `load_bearing`，也不看层。
- **CA504**（影响闭包）：读全库 `depends_on` 边的**全图**并做传递闭包。都不看：任何 `depends_on` 边都算下游，连 `kind` 缺失的也算。

所以"环"（CA502）与"影响闭包"（CA504）在**同一份数据上可以给出不同的下游集合**，这不是 bug 而是分工：CA502 只关心物质生产能否自我循环，CA504 关心改名/降级会波及谁。承重墙声明（`load_bearing: true`）是 CA501/CA503 的门禁，对 CA502/CA504 不产生影响。**这三张图是契约的一部分**，兼容实现必须按同一张表建图，否则一致性要求（上一段）无法满足。

**判定一致性要求：** 同一仓库快照、同一规则集版本，任何兼容实现的确定性规则判定**必须**逐条一致。判定出现分歧 = 某实现有 bug 或协议有歧义，两者都必须修。

### 6.4 退出码约定

- `0`：无 error（warning/info/report 不影响）；
- `1`：存在 error；
- `--strict` 模式下 warning 也使退出码为 1（pre-commit 等场景使用）；
- `2`：用法/环境错误（参数越界、扩展包缺失、**指错目录**、**写入被拒绝**——`new`/`link` 遇到重复键、只读文件、写完自检不一致时宁可拒绝也不写坏；`link` 的拒绝不改动磁盘上的任何一个字节——给一个既没有 `entries/`、根目录里也没有一篇带 frontmatter 的条目卡的地方，会被直说「不像一个世界仓库」，而不是把每篇文档都当成坏条目报几百条假错误）；
- **CA504 与 CA9xx 永不参与退出码。**

### 6.5 机器可读输出（JSON）

兼容审计级实现**必须**支持 JSON 输出，schema 如下（此 schema 封版，扩展走 `x-` 字段）：

```json
{
  "protocol_version": "1.38",
  "entries": 12,
  "findings": [
    {"rule": "CA402", "level": "error", "entry": "gray-harbor-fleet",
     "message": "canon_refs 目标 'old-tax-law' 状态为 archived"}
  ],
  "reports": [
    {"rule": "CA504", "subject": "old-tax-law",
     "downstream": ["gray-harbor-fleet", "harbor-guard-payroll"]}
  ]
}
```

`reports` 数组仅兼容治理级必须输出；`downstream` 为 `depends_on` 反向传递闭包的 `id` 列表，按链条序号降序排列（越靠后的越先复核）。

`findings[]`（判定结果列表）的 `entry` 通常是被判条目的 id 或路径；仓库级 finding（如 CA505）使用伪值 `"(仓库级)"`。

### 6.6 中文文本预处理（CA104/CA201 的计数与比较算法）

为避免中文与 Markdown 造成的误报，计数与相似度比较前**必须**执行同一预处理：

1. 剥除 frontmatter；
2. 剥除 fenced code block（``` 包围段）与 HTML 注释；
3. 剥除全部空白字符与 Unicode 标点（`P*` 类别）。

**正文长度** = 预处理后剩余字符数（每个 CJK 字符计 1）。
**相似度** = 预处理后文本的 `difflib.SequenceMatcher.ratio()`；参与比较的两条文本均须 ≥ 100 字符，否则该对跳过 CA201（短文本相似度无意义）。例外是**精确重复**：两张卡正文完全一样且各 ≥40 字时照报（协议 1.26）。

### 6.7 AI 规则段（CA9xx）

实现可以自由发明 CA9xx 规则（语义冲突检测、数值验算、文风检查），但输出**只能**是建议，**禁止**影响退出码，**禁止**作为升格/降级的唯一依据。理由：模型版本漂移不得污染可复现的协议判定。

---

## 7. AI 条款

1. **AI 产出**（未经自然人实质性重写的生成内容）**永不**进入 `canon` 状态。
2. 任何在创作过程中使用过 AI 的条目，`ai_assisted` 必须标 `true`，该标注**永久保留**，不因后续人工修改而移除。
3. AI 辅助 + 自然人实质性重写并署名负责的条目，**可以**升格 `canon`——签字人即内容责任人，AI 不留责任位。
4. 世界主权在人：升格、降级、恢复、矛盾裁决的最终签字权必须是自然人。

---

## 8. 实现一致性分级

| 级 | 要求 |
|---|---|
| **兼容读取** | 能解析全部字段；**不丢失任何字段，包括 `x-` 扩展字段**（读取-写回往返无损） |
| **兼容审计** | 通过 §6.3 全部确定性规则（CA504 除外），判定与参考实现逐条一致；支持 §6.5 JSON 输出（可不含 `reports`） |
| **兼容治理** | 额外实现状态机迁移控制与 CA504 影响报告（含 JSON `reports` 输出） |

只有"兼容审计"级以上的实现可以在宣传中使用本协议名称与规则编号。

---

## 9. 协议版本化与变更程序

1. 协议自身遵循语义化版本：规则的新增/放宽升 minor，规则的收紧/字段语义变更升 major。
2. 仓库在 `CONSTITUTION.md` 或 frontmatter 中声明所遵循的协议版本；major 版本不同的实现不得混用判定结果。
3. 变更提案必须附：**动机、对现有仓库的迁移成本、参考实现中的对应 diff**。没有实现背书的协议变更是空谈。
4. **扩展包机制：** 数值系统（WGP-econ）、地理坐标（WGP-geo）等作为独立扩展包维护，独立版本号；仓库声明启用哪些包，lint 只跑启用包的规则。core 保持最小。
5. **实验值泄压阀（协议 1.1 起）：** `type` 与 `depends_on.kind` 一样，允许 `x-<命名空间>-<名称>` 形式的实验值——**能存、不判错**，`type` 记 CA102 info、`kind` 记 CA108 info。词表要扩，先攒真实案例，再按第 1 条升版本。

---

## 附录 A · 承重墙关键词清单（初始集）

经济、货币、税收、贸易、铸币、政治、政权、法律、继承、选帝、军队、征兵、战争赔款。

（此清单升 minor 版本维护；各仓库可以**追加**本地关键词，不得删减协议集。）

## 附录 B · 裁决记录与进行中的事项

**已裁决（v0.3 落槌）：**
1. ~~kind 六值封版~~ → **不封版**，六值为初始集，`x-` 前缀实验值合法（CA108 info 计入案例收集）。（v1.1 起初始集收窄为五值，`legitimacy` 改由关系名 `derives_legitimacy_from` 表达，见 §5.4。）
2. ~~条目级权限~~ → 不入协议；落地为审计中立性条款（§6.2）。
3. ~~conflicts_with 方向性~~ → 默认对称 + 可选 `stance`（§4），CA403 放宽。
4. ~~跨仓库引用~~ → 语法 `world:id` 保留，本版不实现，遇到必报 CA401（§2.3）。
5. ~~恢复冷却期/次数上限~~ → 交宪章声明；默认路径 `archived → trial → canon`（§3.3）。

**已封版（v1.0 落槌）：**
- **kind 六值封版**：三个测试世界（魔戒/冰火/沙丘）案例收集完成。物质五值零例外；实验值 `x-will-binding`、`x-magic-logistics`、`x-faith-engineering` 各出现一次，证据不足以升格，留档观察。`x-` 通道永久开放。（v1.1 起 `legitimacy` 已拆成关系名 `derives_legitimacy_from`，`kind` 现为五值，见 §5.4。）
