# simulation/runtime/ · 独立世界运行时与快照系统（PR 02）

> 状态：新增子系统。PR 01（`simulation/` 只读适配层）已合并；本目录不改它的公开接口与语义。

**一句话**：让同一份世界状态能启动多个彼此独立、可以保存和恢复的模拟实例——不污染作者
原始世界，不丢失未决信息，快照创建后不可变。

## 它解决什么问题

PR 01 能读出一个世界的当前状态与证据。但「同一个世界拥有多个彼此独立、可以持续演化的
未来」需要三件事：运行实例之间互不影响、某个时点的完整状态能存下来、存下来的状态能原样
恢复。本目录就是这三件事的基础设施。

**本次不做**：LLM、主体决策、正式事件执行器、完整因果依赖图、历史分支搜索、张力调度、前端。

## 四个概念与三种身份

| 对象 | 定义 | 生命周期 | 身份 |
|---|---|---|---|
| 原始世界 | 作者创建的 CanonLint 世界资料 | 独立于模拟，只读 | —— |
| 初始世界状态 | PR 01 读取并生成的状态（`WorldState`） | 作为模拟起点 | **世界来源** = 初始状态的内容指纹 |
| 运行实例 Runtime | 一次独立运行中的模拟世界 | 可以受控变化 | **运行身份** `RuntimeId` |
| 快照 Snapshot | 某个逻辑时点的完整运行状态 | 创建后不可变 | **快照身份** `SnapshotId` + **逻辑内容指纹** |

三种身份机器可分：`RuntimeId` 与 `SnapshotId` 是各自的类型，不能互相赋值；逻辑内容指纹是
sha256 十六进制。**逻辑内容指纹不含运行身份、快照身份与创建时间**——所以「相同逻辑状态、
不同运行身份」的指纹相同；这些元数据进完整性哈希，所以两份文档的完整性不同。

## 模块与依赖关系

| 文件 | 责任 |
|---|---|
| `identity.py` | `RuntimeId` / `SnapshotId` / `content_fingerprint` |
| `clock.py` | `WorldClock`：单调不倒退、同刻允许、未知不转零 |
| `deltas.py` | `StateDelta` 与提交边界（`ALLOWED_ORIGINS` 来源注册表） |
| `serde.py` | PR 01 状态对象 ↔ 规范化 JSON 文本（严格校验，派生字段一律重算） |
| `snapshot.py` | `Snapshot`：载荷文本、完整性哈希、格式版本 |
| `runtime.py` | `InitialState` / `Runtime`：共享基础状态 + 独立覆盖层与时钟 |
| `store.py` | 显式路径持久化（拒绝世界目录、`.git`、覆盖已有文件） |
| `testsupport.py` | 受限的测试用状态变化（`origin="test-support"`，**不**从包入口导出） |

依赖方向单向：`identity` / `clock` 是叶子；`deltas` 依赖 `clock`（共用有限数字校验）；`serde`
只依赖 PR 01 的 `evidence` / `timeline` / `world`；`snapshot` 依赖 `serde` / `clock` /
`deltas` / `identity`；`runtime` 依赖以上全部；`store` 依赖 `snapshot`。
`simulation/` 既有模块**不 import** `simulation/runtime/`，`runtime` 也**不依赖** PR 01 的折叠
实现 `simulation.state`——两条都由测试里的 AST 锁钉住。

## 时间语义

- 自然语言纪年（`when`）与逻辑时间（`when_sort`）分离；世界时间独立于对话轮数。
- **初始世界时间不替作者选**：时钟初值 `None`（未锚定），另记 `known_horizon`（初始世界
  时间线上最大的 `when_sort`；没有可定序事件则为 `None`）。**未知时间绝不转成零。**
- 首次推进即锚定，且**不得早于 `known_horizon`**；之后不得倒退，**同刻允许相等**。
- 恢复旧快照可以回到历史时点，之后同样不得倒退。时钟的 `anchor` 记录「这个时间值当初是
  怎么锚定的」；「从快照恢复」由运行实例的来源（`RuntimeOrigin`）记录。
- 不得用实体 ID、事件 ID 或文件顺序虚构同刻事件的因果先后：快照原样保存时间线，同刻关系
  仍是共享时间组（`instant_size` + 按需 `same_instant_peers()`）。
- 本次不实现事件调度器，也不记录推进历史。

## 受控状态变化（V1：运行期覆盖层）

`StateDelta(subject, axis, value, origin, reason, at)` 存在实例的覆盖层里，另有 append-only
的变更历史。**它不进入 PR 01 的证据体系**：不产生 `Evidence`、不改 `support` / `negation`、
不改四值与形态。因此运行实例初始化与快照恢复都不会自动补全未知、不会自动选候选、不会消除
冲突、不会把作者断言升级为经过事件验证的事实、不会给未定序事件排序。

- 属性查询（`state()` / `attribute()`）仍是 PR 01 语义；运行期声明单独由 `override()` /
  `overrides()` / `changes()` 给出。
- 提交边界：`Runtime.commit(delta)` 校验 delta，并按 `ALLOWED_ORIGINS` 拒绝未登记的来源。
  V1 只登记 `test-support`——测试用变化因此不能成为绕过未来事件验证器的正式业务入口。
- 不实现任何行动语义（移动、交易、死亡、生产）。

## 快照格式、版本与完整性

内存中的 `Snapshot` 只持有字符串与不可变标量；`payload` 是**规范化 JSON 文本**（键排序、
紧凑分隔、非 ASCII 不转义、拒绝非有限数字）：

```json
{
  "base_state": "<PR 01 状态 to_dict() 的规范化 JSON 文本>",
  "changes": [ … ],
  "clock": {"anchor": "…", "known_horizon": null, "now": null},
  "overrides": [ … ],
  "source_fingerprint": "<sha256>"
}
```

持久化文档把 `payload` 展开成对象（可读），另加 `snapshot_id`、`created_at`、`origin`、
`content_fingerprint`、`integrity`、`format_version`。

- `content_fingerprint` = 对 `payload` 文本取 sha256，**不含**身份与创建时间。
- `integrity` = 对「去掉 `integrity` 键之后的整份文档」的规范化 JSON 取 sha256。
- 加载顺序：解析 JSON → 格式版本 → 必填字段与类型 → 完整性 → 内容指纹 → 语义一致性
  （含基础状态能否重建）。任何一步不过都明确拒绝并说明原因；**不静默降级、不重读最新世界
  资料代替旧快照、不使用 pickle 等任意对象反序列化**。
- 版本兼容策略：`format_version` 当前为 `1`，只增不减；新增可选字段向后兼容（重建时容忍
  多余键）；破坏性变更升版本号并由加载器明确拒绝，不做隐式迁移。

## 不可变性与隔离性

| 数据 | 谁持有 | 共享？ | 可变？ |
|---|---|---|---|
| PR 01 基础状态 | `InitialState` / 各 Runtime 引用 | 共享 | 否（运行时不写它） |
| 覆盖层与变更历史 | 每个 Runtime 各自 | 独立 | 是，仅经 `commit` |
| 世界时钟 | 每个 Runtime 各自 | 独立 | 是，仅经 `advance_clock` |
| 快照 `payload` | Snapshot | 共享（文本） | 否（字符串） |
| 快照物化出的状态 | 每次调用新建 | 独立 | 调用方自持，改不到快照 |

- **深层不可变靠「内容是字符串」保证**：`state()` / `overrides()` / `clock()` /
  `payload_dict()` / `document()` 每次调用都重新解析出新对象，不靠外层不可赋值。
- 实例之间允许共享不可变数据；任何实例的修改都不得影响其他实例、历史快照或作者原始资料。
- `runtime.state()` 返回**共享只读视图**（省一次复制）；需要私有副本用 `state_copy()`。
- 快照不引用世界目录：删掉世界目录、在新进程里恢复都成立。

## 持久化规则

- 必须显式给出路径；写进世界目录（任一祖先目录 `store.looks_like_world()` 为真）或 `.git`
  一律拒绝；目标已存在时拒绝覆盖（快照不可变）；目标是目录时拒绝。
- 文本为 UTF-8、键排序、缩进 2 的 JSON，末尾带换行。

## 成本与实测

| 操作 | 时间 | 空间 |
|---|---|---|
| `create_runtime(InitialState)` | O(1) | 覆盖层大小 |
| `commit` / `advance_clock` | O(1) | 每条 delta |
| `runtime.snapshot()` | O(状态规模)（文档化 + 完整性哈希） | 载荷文本 + 文档 |
| `snapshot.state()` / `create_runtime_from_snapshot` | O(状态规模) | 一份物化状态 |
| `save_snapshot` / `load_snapshot` | O(状态规模) | 文档 + 物化 |

`simulation/tests/bench_runtime.py` 的实测（本机单次测量，Python 3.14；时间秒、内存为
`tracemalloc` 峰值 MB）：

| 世界规模 | 读入并缓存载荷 | 创建 1000 个实例 | 创建 1 个快照 | 快照文件 | 加载 | 从快照恢复 |
|---|---|---|---|---|---|---|
| 500 客体（1501 卡） | 3.5s / 9.4MB | 0.011s / 0.6MB（0.011 ms/个） | 0.009s / 3.8MB | 1.2MB | 0.20s | 0.20s / 5.6MB |
| 2000 客体（6001 卡） | 13.6s / 37.1MB | 0.011s / 0.6MB（0.011 ms/个） | 0.036s / 15.3MB | 4.7MB | 0.90s | 0.84s / 23.7MB |
| 6000 客体（18001 卡） | 49.1s / 111.4MB | 0.012s / 0.6MB（0.012 ms/个） | 0.106s / 46.1MB | 14.2MB | 2.76s | 2.91s / 71.6MB |

读法：**创建实例与状态规模无关**（共享基础状态，只建自己的覆盖层与时钟）；创建快照、加载与
恢复随状态规模线性增长。这些数字只描述这台机器上的这一次测量，不设硬门槛。

## 现在明确做不到的事

- **V1 的状态变化不改属性结论**：覆盖层是显式的运行期声明，属性查询仍是 PR 01 语义。PR 03
  决定如何把执行器产出的变更翻译成带证据的属性变更。
- **结构共享／写时复制未实现**：快照创建与恢复是 O(状态规模)。接口已留（`base_state` 以文本
  嵌入，可替换为内容寻址的共享块）。
- **加载与恢复各自解析一遍基础状态**：`from_document` 会预先校验基础状态能否重建，
  `create_runtime_from_snapshot` 再解析一次——约两倍解析成本，属技术债。
- **世界时钟不记录推进历史**。
- **时钟首次锚定不得早于 `known_horizon`**：若将来要支持「假设历史起点」，需要显式参数。
- 断言字段（`owns` / `custody_of`）目标的 id 格式未在属性层校验（沿用 PR 01）。

## 测试与守卫

`simulation/tests/run_runtime_tests.py`（37 项）：身份与时钟、状态往返、快照格式与拒绝、
R01–R18、提交边界、三把锁（依赖方向 / 只读 / 无硬编码）。六处故障注入自证（隔离、不可变、
证据保留、完整性、时钟单调、覆盖层持久化）逐条写坏→见红→还原，实际结果写在 PR 描述里。
`simulation/tests/bench_runtime.py` 是规模实验，不进 CI。

## PR 03 预留接口

- 提交边界：`StateDelta` + `Runtime.commit(delta)`；`deltas.ALLOWED_ORIGINS` 是来源注册表
  （V1 只有 `test-support`），PR 03 登记执行器来源。
- 来源关系：`SnapshotOrigin` 记录 `runtime_id` 与 `parent_snapshot_id`；`RuntimeOrigin` 记录
  运行实例从哪个快照来——为 PR 05 的分支管理留位置。
- 覆盖层到证据的翻译（是否把运行期声明升级为带证据的属性变更）由 PR 03 决定，本 PR 不预判。
