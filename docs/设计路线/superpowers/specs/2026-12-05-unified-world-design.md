# canonlint / classlint 统一世界设计

> 状态：草案。40 项方案问题已于对话中全部按推荐答案拍板；本文是书面审阅稿，审阅通过后才进入实施计划。
>
> 一句话：**一个 canonlint 产品入口，一次文件解析，一个全局 id 空间，CA 与 CL/PE 两种判定视图；统一运行时，但不同化两套协议。**

## 0. 基线与证据

### 0.1 调查基线

- 初始调查时，当前分支 HEAD 为 `9e66394`，`main` 为协议 1.32。
- 原 `2.0` 分支的 `c9f2b18` 已包含 1.4 事件优先方向、CA721 和 CA603。
- 书面定稿前，PR #81/#82 已把上述内容合入最新 `main`；最新调查锚点为 `5cb9b0c`，且 `c9f2b18` 是其祖先。
- 因此实施直接从最新 `main` 切集成分支，不再重复合入已消失的 `origin/2.0` 分支。若实施前 main 再前进，记录新锚点并重跑基线，不改变本文决策。

### 0.2 已验证的基线

- 调查时 `main@9e66394`：106 / 12 / 33 / 33 / 15 项检查全绿，classlint 31 个夹具世界全绿。
- `c9f2b18`：112 / 12 / 33 / 33 / 15 项检查全绿，classlint 31 个世界全绿，冻结 spine 5 项检查全绿。
- 最新 main 的实施基线必须在开工时重新实测；历史绿不代替新基线。

### 0.3 代码事实

- `store/parse.py` 已共享 RawEntry、frontmatter、id 和关系名归一化。
- `store/model.py` 已共享主要关系建边与形状检查。
- `store/policy.py` 已显式区分 CA 与 classlint 的 `depends_on` 注解口径。
- `judges/` 已是唯一判定后端，但 Registry 仍以 engine 隔离 CA 与 CL/PE Pack。
- `canonlint.py` 与 `classlint/classlint.py` 仍分别拥有目录发现、世界视图、执行日程、输出和部分写路径。
- `README.md` 所述“一个世界、两种判定器的合并管线还没做”是本文要消除的缺口。

## 1. 目标与完成含义

### 1.1 目标

1. 一个统一世界中的实体、事件、流量、时间线和个人关系共享同一 id 空间。
2. 每个文件只读取、解析一次；共享原始事实，按判定需求生成不同视图。
3. CA、CL、PE 和可选 econ 在同一 Registry 选择集里运行，但不重复报告同一结构根因。
4. canon 治理、classlint 宽松实体和 PE 全图语义都保留，不因统一而暗中改判。
5. 旧 CA 世界和旧 classlint 世界继续得到原有输出、JSON 和退出码。
6. 统一 export、HTTP、写后审计和 Web 使用同一份世界数据，不形成第二份账本。

### 1.2 完成定义

完成不是“能 import 两个引擎”，而是同时满足：

- 旧世界兼容测试全部通过；
- 统一世界能混合使用事件卡、流量卡、时间线、个人关系和 PE 规则；
- 统一导出与 HTTP 数据一致；
- 数据迁移能报告并处理真实沙丘、冰火语料的冲突；
- 合法统一写入成功，跨卡 PE 错误能触发原子回滚；
- 1000 条目规模有实测性能证据；
- 文档、协议版本、规则编号和 CI 保持可核对。

## 2. 已确认的范围与非目标

### 2.1 本期做

- 统一 RawEntry、id 索引、引用原料和判定调度；
- 统一 `canonlint check`、审计 JSON、导出和 HTTP 数据；
- 提供旧目录到统一目录的可审查迁移；
- 统一写入事务，并让 CLI 与 HTTP 共用；
- 在现有零依赖 Web 中透出 CL/PE 诊断和关系数据；
- 保留 `graph/view/fork` 的既有行为，后续从统一模型生成投影。

### 2.2 本期不做

- 不恢复“事件唯一、实体卡消亡”的 2.0 本体论；CHARTER 与 spine 只冻结留档。
- 不把 CL/PE 改写成 CA 规则，不创造第三套共享规则编号。
- 不强迫 class 卡进入 draft/trial/canon/archived 状态机。
- 不统一 CA 与 classlint 的事件/流量/时间线时间类型。
- 不把 `moment/shift` 自动投影为 CA 事件。
- 不自动合并 econ 与 classlint 的人口、需求、剩余数值模型。
- 不做 LLM 抽取、AI 裁决、优质前端重写、新前端框架或新运行时依赖。
- 不做动态插件发现、热重载或第三品牌命令。
- 不在本期废弃旧 CLI 文件或删除历史夹具。

## 3. 总体架构

```text
world.yaml（仅统一世界需要）
        │
        ▼
目录发现 → RawEntry：每个文件只读、只解析一次
        │
        ▼
统一 id 索引、重复 id 记录、坏卡记录、引用原料
        │
        ├── CA 视图：治理字段、严格 depends_on、事件流水
        │
        └── CL/PE 视图：宽松 depends_on、个人关系、流量、时间线、全图 World
        │
        ▼
组合 Registry + 分域执行日程 + 显式结构规则归属
        │
        ├── core-ca：治理、引用、承重链、事件流水、内容与报告
        ├── core-cl：class 专属结构与引用检查
        ├── pe：读取整个统一关系图
        └── econ：manifest 显式启用时运行
        │
        ▼
统一 Finding / Report / Export / HTTP / 写后审计 / Web
```

### 3.1 依赖方向

- `store/` 仍不得 import `judges/`，不得学习层级、承重墙或 PE 语义。
- 世界视图组合和统一写事务属于应用编排层，不下沉理论到 `store/`。
- 规则只读视图，不直接扫描或读取文件。
- Web 不自行重算派生状态或规则结果。

## 4. 世界形态与 manifest

### 4.1 三种运行 profile

| profile | 识别方式 | 行为 |
|---|---|---|
| `legacy-ca` | 无 `world.yaml`，按现有 `entries/` 等 CA 布局识别 | 当前 canonlint 行为不变 |
| `legacy-class` | 无 `world.yaml`，存在 `classlint.yaml` 与 `codex/` | 当前 classlint 行为不变 |
| `unified` | 显式存在并合法加载 `world.yaml` | 单目录、单 id 空间、组合规则 |

旧 `canonlint <root>` 始终按 legacy-ca 解释；旧 `classlint ...` 始终按 legacy-class 解释。

新 `canonlint check <root>` 支持三种 profile。若同一根同时出现可作为卡片来源的 `entries/` 与 `codex/`，却没有 unified manifest，新入口返回配置错误 2，并提示先迁移；旧入口为兼容仍可保持各自只读原目录的行为，不得把二者叠加。

### 4.2 `world.yaml` 最小形状

```yaml
model: unified
layout: entries
packs: [core-ca, core-cl, pe]
name: grey-harbor
rules: {}
aliases: entities.yaml
```

约束：

- `model` 必须为 `unified`；缺少 manifest 不会被猜成 unified。
- 第一版 `layout` 只接受 `entries`。
- 统一世界必须启用 `core-ca`、`core-cl`、`pe`；只允许额外加入 `econ`。需要单一旧语义时使用相应 legacy profile，不制造部分统一模型。
- `rules` 沿用 classlint 的 PE 开关语义；只允许已登记的 PE id 和 `off`/YAML 等价 False。CL/CA 不可被用户关闭。
- `aliases` 可选，默认世界根下 `entities.yaml`；旧世界的 `codex/entities.yaml` 由迁移器复制或经 resolution 处理。
- `name`、`rules`、`aliases` 可省略；缺省分别为空、无规则关闭、默认别名路径。
- 未知配置键、错误类型、未知 Pack、未知规则或非法开关均为配置错误，退出码 2。
- `econ.yaml` 继续承担 econ 参数；不搬入条目或 manifest。
- `CONSTITUTION.md` 继续承担治理程序；权限不进入卡片 frontmatter。

统一世界中，`codex/` 不再作为第二卡片来源。存在待迁入的 codex 卡片时，新统一入口拒绝忽略它们，并提示迁移。

## 5. 视图与判定政策

### 5.1 原始事实共享

`RawEntry` 继续承载：路径、相对路径、原始 meta、正文、parse_error、重复键和可恢复的 id 信息。

统一索引满足：

- 同一 id 只能有一个主条目；
- 重复 id 全部保留为可报告事实，不能靠后写覆盖；
- 被遮蔽条目的出边仍可供规则检查；
- 无 id、坏 id 和解析失败条目不得令整次审计无输出；
- 输出稳定键不得被解释为世界内时序。

### 5.2 两种视图

CA 视图保留：

- 治理字段和状态；
- 严格 `depends_on`；
- 当前事件流水、派生状态与存在窗口；
- CA 的引用、内容、链和报告语义。

CL/PE 视图保留：

- 宽松 `depends_on`；
- 五种个人关系；
- 流量、需求、剩余和人口；
- moment/shift 时间线；
- `derives_legitimacy_from` 到 `legitimizes` 的反向物化；
- 被遮蔽条目的边和全图查询。

PE 必须读取宽松全图。不得因为 CA 严格视图拒绝一张卡或一条缺注解边，就让 PE 对同一关系失明。

### 5.3 治理卡的识别

统一世界中，治理义务由明确的治理字段触发，而不是由“所有卡都属于 CA”推定。

治理触发字段集合固定为：

```text
author / date / status / load_bearing / layer / superseded_by / ai_assisted
```

规则：

- 出现其中任一字段，该卡即承担 CA 治理必填义务；缺字段由 CA101 指出。
- `canon_refs` / `conflicts_with` 单独用于建图时，不触发治理义务。
- 普通未治理卡只承担共享结构与 CL/PE 义务。
- `flow/moment/shift` 由 CL 专属规则管理；PE 仍读取它们及全图。
- `type:event` 的事件字段由 CA 事件规则管理；是否需要治理字段仍按上述触发集合决定。
- CA 的严格类型词表只约束治理卡及既有 CA 事件语义，不把 class 的开放类型全局收紧。
- 上述集合属于统一协议的一部分；新增、删除触发字段必须作为协议变更审查，不得由实现者临时猜测。

### 5.4 `depends_on` 双口径

- 治理卡：`kind` 与 `critical` 必填，沿用 CA107/CA109。
- 非治理卡：沿用 classlint 宽松形式，允许简式和缺注解。
- PE 的边查询使用非治理卡也能保留的宽松视图。
- CA703 的持有证据仍只认 canon 卡；普通 class 卡上的 `owns` 不因合并自动升级成 CA 正史证据。改变此语义须另立协议变更。

## 6. Registry 与规则归属

### 6.1 组合加载

Registry 增加 `world` 组合选择域，允许：

```python
select_packs("world", ["core-ca", "core-cl", "pe"])
```

- Pack 自身 engine 保留原所有者，用于元数据、输出分组和兼容。
- 旧 `canonlint` / `classlint` 选择域行为不变。
- 重复规则 id、非法级别、未知 Pack 和字段所有权冲突仍在执行前失败。
- 不加入口点发现或热重载。

Pack 增加独立的输入字段元数据，供统一字段白名单组合。不得复用 `ca106_fields` 承接 class 字段；后者仍是 CA106 的私有边界。

### 6.2 结构根因只报一次

统一模式的归属表如下：

| 语义 | 统一模式的发言者 |
|---|---|
| 文件解析失败 | CA100；不叠加 CL100 |
| 最小 `id/title/type` | 治理卡由 CA101；非治理卡由 CL101 |
| id 语法与重复 | CA105 + CA114；不叠加 CL102 |
| 未知字段 | CA106 消费 Pack 合成字段表；不叠加 CL103 |
| 关系形状 | 治理卡 CA107/CA109；非治理卡 CL104 |
| 拼写近失 | CA110；不叠加 CL107 |
| 旧关系迁移 | CA111；不叠加 CL106 |
| 显式 null | CA109；不叠加 CL110 |
| 普通关系悬空 | CA401 |
| 流量、时间线、个人关系专属悬空 | CL105 只补这些专属输入，不重复普通关系 |
| 流量和需求形状 | CL108 |
| 时间线形状 | CL109 |
| 政治经济学 | PE001–PE016 读取全图 |

其余 CA 规则沿用现有适用条件。尤其：

- CA501/CA503 仍由 `load_bearing` 等既有条件约束；
- CA502 仍检查全库规定的依赖子图；
- CA504 仍是报告，不进入退出码；
- CA104/CA301 仍只针对其状态范围内的条目；
- CA704/709/712 等继续处理断言与流水，不受 PE 开关级联影响。

### 6.3 日程对账

- 每个 Pack 仍须核对“登记规则”和“实际调度”。
- 由另一规则代理、当前卡片域不适用或条件不满足，必须分别以显式元数据/日程声明表达，不能靠静默 skip 消除日程错误。
- PE 的用户关闭继续是显式 conditional；CA/CL 不可被用户用 `rules: off` 关闭。
- 真正的双报关系另按 issue #78 的 suppression 元数据处理；不把 suppression 当作运行域选择的替代品。

## 7. 输出、CLI 与退出码

### 7.1 CLI

新增显式统一入口：

```bash
canonlint check <world> [--json] [--strict] [--impact ID...]
```

- 有 unified manifest 时运行完整统一规则集。
- 无 manifest 时可作为 legacy-ca 或 legacy-class 的显式 check 入口。
- 旧 `canonlint <root>`、旧 `classlint check <root>` 及其参数保持兼容。
- `canonlint export` 与 serve 遇到统一世界时使用同一统一模型；旧世界导出不变。

### 7.2 审计 JSON

统一审计输出保留既有 Finding 四元组：`rule/level/entry/message`，并增加：

- `protocol_version`：CA 协议版本；
- `classlint_version`：CL/PE 协议版本；
- `packs`：实际启用的 Pack、版本与原 engine；
- `rules_disabled`；
- `judgement_complete`：只表示没有显式关闭 PE，不冒充语义覆盖率；
- `reports`。

审计 JSON 中 `entries` 仍为条目数；完整 export/HTTP 中 `entries` 仍为条目对象列表，两种旧含义不得混用。

统一 Finding 最终确定序为：级别序、rule、entry、message；这与旧模式的兼容输出分开，旧模式排序不变。

### 7.3 导出与 HTTP

旧 `/api/world` 字段和含义不变，统一世界采用向后兼容增量：

- 增加 `classlint_version`、Pack 清单和组合契约状态；
- 增加 class 专属 `facets`，承载流量、需求、剩余、人口、时间线和个人关系；
- 个人关系边进入统一关系数据；
- `ledger` 继续来自唯一派生实现；
- 不让前端自行解析 frontmatter 或重算 PE。

只有在无法做到增量兼容时才另开 `/api/v2/world`；本期默认不新增该平行接口。

### 7.4 退出码

统一命令按以下优先级：

1. 配置、环境、用法错误：`2`；
2. 存在 error，或 `--strict` 下存在 warning：`1`；
3. 无上述失败，但有 PE 被关闭且未显式接受：`3`；
4. 否则：`0`。

`--strict` 只改变退出码，不改变 Finding。报告和未来的 coverage 不直接进入退出码。

## 8. 数据迁移

### 8.1 原则

提供 `canonlint migrate unify`，输入独立 CA 根、class 根和输出根：

- 默认 dry-run，既不写源世界，也不写输出世界；
- 只有显式 `--write` 且给出 `--output` 时才生成新世界；
- 源世界永不被修改；
- 输出必须写入新世界目录，不原地覆盖；
- 输出目录非空时拒绝写入；
- 有未解决冲突时不创建或改写输出目录，只产生冲突报告；
- 迁移前后都比较 id、关系、CA/CL/PE Finding、导出和退出码。

### 8.2 字段与关系合并

- 只在一方存在的字段：并入；
- 双方同值字段：保留一次；
- 完全相同的边：去重；
- 互补关系边：可求并集；
- 同关系、同目标但注解不同：冲突，不得静默选边；
- 标题、正文、同值冲突字段和 `depends_on` 差异：进入冲突报告；
- 同 id 不自动证明两张卡是同一实体；必须经冲突审查和 resolution。

### 8.3 Resolutions

resolutions 文件先按共有 id 写 `action: merge`，显式确认两条来源记录确为同一实体；再按冲突字段指定 `canon` 或 `class` 来源。关系可选择 `union`，但仅当冲突边已逐项解决时才合法。

- 单方独有卡直接保留，不需要 resolution。
- 双方同值字段不需要选源；只有该字段确实不同才需要 `canon`/`class` 选择。
- 标题和正文如有差异必须明确选源，不自动拼接。
- 任一共有的 id 缺 `action: merge`，或任一冲突缺字段 resolution，均不得写入输出目录。
- resolution 文件本身纳入 diff 和评审。
- 用户若需要新写标题或正文，可在生成后编辑，再经统一审计验证；迁移器不隐式创作内容。

### 8.4 真实语料处置

调查已证实：

- 沙丘 22 个共有 id 的标题和正文均有差异，另有 3 个 `depends_on` 差异；
- 冰火 16 个共有 id 的标题和正文均有差异，另有 3 个 `depends_on` 差异。

因此真实迁移必须有 resolutions 和人工复核，不能把 dry-run 零冲突当作预期。

原有两套语料永久保留。迁移结果生成新的统一夹具，不原地覆盖历史证据。

## 9. 错误处理与统一写事务

### 9.1 读路径

- 单卡读取、解析或判定异常必须隔离为可见错误，其余卡继续判定。
- issue #73/#74/#76 所列场景在审计、ledger、export 三入口都必须有输出。
- 环境/配置错误与“世界内容有 error”继续区分：前者 2，后者 1。
- 不得把异常变成静默 skip；后续 coverage 应能计数。

### 9.2 写路径

统一应用层写事务固定为：

```text
写前基线审计
→ store 原子写
→ 全量统一审计
→ 只比较本次新增 error
→ 失败时恢复原字节或删除本事务新卡
→ 提交结果与 findings
```

- CLI 和 HTTP 共用同一编排器。
- store 提供锁、原子写、内容未变检查和恢复原语，不 import judges。
- 回滚前确认文件仍是本事务写下的内容；第三方变更返回冲突，不覆盖。
- 写入审计必须跑全部启用 Pack；不能只审新卡而漏掉跨卡 PE 影响。
- 基线已有错误不阻塞无关合法写入，沿用现行差集纪律。
- PE 被关闭时，HTTP 默认拒绝写入并报告 `judgement_incomplete`；只有服务端显式接受不完整判定才放行。
- 参数错误 400、id/内容冲突 409、写后新增 error 422；CLI 使用既有非零退出码体系。
- 状态写路由扩展到统一世界前，必须移除 `x-fast-lane` 自我授权。快速通道授权只能来自仓库宪章或操作员配置。

## 10. Web 与兼容命令

- 保持零依赖、零构建和本地优先。
- 事件时间线仍是统一世界的作者主路径。
- CL/PE 先进入现有诊断、关系和流量展示，不启动新前端框架。
- `graph/view/fork` 保留旧世界行为；统一版本从同一模型生成，不另造图数据。
- 旧 CLI 至少保留一个完整发布周期，是否废弃由用户另行签核。
- 本规格不要求恢复 classlint 单文件拷走能力；它继续依赖仓库共享 store。

## 11. 先行缺陷与实施边界

### 11.1 统一读模型之前

- #73/#74/#76：坏卡导致全管线崩溃，先建立 per-entry 隔离。
- #64：CA714 与 existence_windows 双账，先统一端点事实来源。
- #69：CA703 同刻 id 序影响判定，先保证 id 置换不变性。

### 11.2 统一写路径之前

- #77：统一写事务与 CLI/HTTP 对称性。
- #70：link 裸写必须并入同一事务。

### 11.3 状态写入之前

- #68：权限离开 frontmatter。

### 11.4 可独立分批，不阻塞只读骨架

- #65/#66/#67：协议小口集中收口；
- #78：双报关系元数据；
- #79：coverage 报告，在异常隔离后实现；
- #80：公开 Pack 加载名，作为低风险清理随骨架完成。

PR #75 的 coverage 与优先级文档是草案输入，不因引用而视为已批准；本文只吸收与上述已拍板范围一致的部分。

## 12. 测试与验收

### 12.1 不变量

- 所有既有测试继续通过，旧快照只在有意协议变化时单独更新。
- 旧 CA 与 class 世界的 stdout、stderr、JSON、Finding 顺序和退出码逐字节/逐字段保持既有契约。
- 同一 RawEntry 的两种视图共享原始事实，但不强迫政策相同。
- 同一结构根因在统一输出中只报一次。
- id 或文件重命名不得改变不依赖路径展示的历史判定。
- 加不加 export、coverage 或 Web 不改变审计结果。

### 12.2 必增场景

1. 纯 legacy-ca 与纯 legacy-class 对照。
2. 统一世界中治理卡、非治理卡、事件卡、flow、moment、shift、个人关系共存。
3. 结构规则归属矩阵逐项验证，无双报、无漏报。
4. 非治理卡简式 `depends_on` 被 PE 看见；治理卡缺注解由 CA 报错。
5. class 的开放类型不被 CA 严格类型检查误杀。
6. 普通关系与 class 专属引用各自恰好报一次。
7. PE 关闭、strict、error、配置错误的退出码矩阵。
8. 坏 id、坏 event_kind、坏 YAML 下审计/ledger/export 仍有输出。
9. 同刻事件换 id 后语义判定不变。
10. 统一 export 与 `/api/world` 深相等，Web 使用同一数据。
11. 迁移 dry-run、冲突、resolution、输出目录安全和双源只读。
12. 合法统一写入成功；跨卡 PE error 触发 422/非零退出且磁盘恢复。

### 12.3 真实与混合验收

- 沙丘和冰火分别以经评审的 resolutions 迁移，完成五类差分。
- 新混合世界至少含 20 张事件卡和 3 类可定位诊断，不依赖 LLM。
- 在统一世界上跑通 check → export → HTTP → Web → 写入 → 审计/回滚全链路。

### 12.4 性能与 CI

- 沿用 1000 条目、平均正文 2000 字的规模场景。
- 统一冷审计目标为同机当前 CA 基线的 1.25 倍以内，同时记录绝对秒数；若超过，先测量和优化，不静默放宽。
- 热接口继续复用目录指纹缓存，缓存键必须包含 manifest 与实际 Pack 配置。
- 保留 `canonlint (3.12/3.14)` 与 `classlint (3.12/3.14)` 四个受保护检查名。
- 统一回归可加入现有 job 或新增非替代性检查，不得替换掉旧回归。

## 13. 实施分段与回退

实施计划应按下列可独立评审、独立回退的阶段展开：

1. 最新 main 基线与表征测试；
2. 共享读地基缺陷和统一视图；
3. 组合 Registry、统一日程与只读 check；
4. 统一 export/HTTP、迁移器和统一夹具；
5. 统一写事务；
6. Web、文档、性能与发布。

每阶段先写能证明缺口的红测试，再实现；协议语义变化与等价重构分提交。不得用一个巨型 PR 混合所有阶段，也不得用 reset/强推掩盖问题。

## 14. 文档与版本纪律

- CA 协议、classlint 协议、核心/扩展契约和产品发行版号分别管理。
- 规则编号继续是协议，不因统一重编号。
- 新文档登记到 docs 总索引，并按最新 main 的分类目录存放。
- 新字段、运行域、manifest、退出码和输出形状必须有可执行对账。
- 历史评审和 2.0 文档不改写成现行结论。
- 本规格经书面审阅通过后，再编写逐步实施计划；规格通过不自动授权重构代码。
