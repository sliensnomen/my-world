# simulation/history/ · 可能历史、分支运行与增量检查点（PR05）

**产品状态**：现行主线，部分交付（PR05 V1 历史运行基础设施）。
**一句话说明**：让同一个世界从某个精确历史节点分出多条可能历史，各自推进事件、时钟、主体认知和消息，并能冻结、恢复、导出与比较，而不把“暂停计算”误当成“逻辑上不可能”。

## 它能解决什么问题

同一个决策前检查点可以分出“粮食送往青河”“送往白石”“暂缓发车”三条历史。它们共享已经发生的过去，但资源结算、人物所知和后续消息互不影响。两条历史即使最后都把铜灯交给同一个人，也仍保留各自不同的中间事件、观察经历与责任来源。

本模块是模拟器管理层的 Python API。它不提供网页界面，不让世界内人物知道自己处于某条分支，也不自动选择“更好”的历史。

## 长期架构原则：世界内外因果一致性

世界内部与世界外的历史管理层遵守同一类约束：检查点不能凭空改变归属，部分规则不能无故获得完整验证资格，分支必须拥有真实历史来源，多步管理切换失败不能丢失原轨迹，恢复不能改变历史进度。历史管理器本身也是状态机；任何新增入口都复用同一组身份、谱系、规则、恢复和原子切换守卫。

## 使用入口与最小例子

前提：已有 PR02 的 `Runtime`（运行实例），或 PR04 的 `CognitionEngine`（认知引擎）。下面从现有运行实例复制出管理器独占的根历史，再做一次分叉、冻结和恢复：

```python
from simulation.execution import EventProposal
from simulation.execution.custody import CustodyTransferRule
from simulation.history import HistoryManager, HistorySnapshot

manager = HistoryManager(mode="research")
root = manager.create_root(runtime, history_id="root",
                           execution_rules=[CustodyTransferRule()])

child = manager.fork("root", history_id="alternative", reason="研究另一种交接")
child.advance_clock(6)
result = child.execute_event(EventProposal(
    event_id="event-in-child", event_type="custody_transfer", actor="deliverer",
    participants=(("receiver", "receiver"),), objects=("item",),
    at=6, location="place", origin="example"))

manager.freeze("alternative")
manager.resume("alternative")       # 新建活跃运行实例；冻结前的旧引用仍永久拒绝修改

snapshot = HistorySnapshot.capture(child, audit_records=manager.audit_records())
document = snapshot.document()      # 可 JSON 序列化的完整、自包含文档
restored = HistoryManager.from_snapshot(
    document, execution_rules=[CustodyTransferRule()])
```

`create_root` 会建立独立的 `ManagedRuntime`（受管理运行实例）和认知容器。外部继续修改原来的 `runtime`，不会绕进根历史。分叉、冻结、恢复、指定正式历史和作者锁定只写独立管理审计，不写 PR03 世界内事件，也不产生 PR04 人物观察。

文件持久化使用：

```python
from simulation.history import save_history_snapshot, load_history_snapshot

save_history_snapshot(snapshot, "out/history.json")  # 排他创建：目标已存在就拒绝
loaded = load_history_snapshot("out/history.json")
restored = HistoryManager.from_snapshot(
    loaded.document(), execution_rules=[CustodyTransferRule()])
```

## 正式支持的范围

| 想做的事 | 入口 | 结果 |
|---|---|---|
| 建立根历史 | `HistoryManager.create_root` | 接管语义无歧义：复制可变运行材料，共享只读基础世界 |
| 从当前节点分叉 | `manager.fork(parent)` | 继承精确事件前缀、运行覆盖、认知、游标和消息稳定顺序 |
| 从旧节点分叉 | `manager.save_checkpoint` 后 `fork(..., at_checkpoint_id=...)` | 使用保存时的状态，不被父历史后来的推进影响 |
| 多代谱系 | `ancestors`、`children_of`、`common_ancestor` | 查询祖先、直接子历史与最近共同祖先 |
| 查询共同过去 | `common_prefix`、`divergence_checkpoint` | 按分叉检查点截取共同事件前缀，不读祖先后来状态 |
| 独立演化 | `Branch.execute_event`、`advance_clock`、`send_message` 等 | 事件、去重、时钟、信念、观察和投递在分支间隔离 |
| 冻结与恢复 | `freeze`、`resume`、`archive` | 保留世界时间、认知和未完成过程；恢复不自动推进或投递 |
| 指定正式轨迹 | `designate_committed`、`designate_candidate` | `single` / `multi` / `research` 三种管理策略 |
| 作者保护 | `set_author_lock` | 独立保护标记，冻结或恢复不会自动解除 |
| 外部逻辑评估 | `record_external_assessment` | 只登记有外部依据的结论，不自动推定历史可满足性 |
| 比较历史 | `compare` | 分别报告时间、客观状态、事件、信念、观察、消息、规则与来源 |
| 完整导出 | `HistorySnapshot.capture` | 单条历史无需父历史文件即可跨进程恢复 |

## 状态字段与证据语义

### 四个管理维度

| 字段 | 取值 | 实际含义 |
|---|---|---|
| `lifecycle`（生命周期） | `active` / `frozen` / `archived` | 活跃、冻结可恢复、归档保留恢复依据；后两者拒绝修改 |
| `designation`（指定身份） | `candidate` / `committed` | 候选或作者/运行器指定的正式轨迹；不表示逻辑上唯一为真 |
| `author_locked`（作者保护） | 布尔值 | 独立保护标记；不等于世界时间停止 |
| `assessment_state`（评估状态） | `unassessed` / `marked_possible` / `excluded_by_external_proof` | 未评估、外部标记可能、有外部证明引用时登记排除 |

系统不会把冻结、预算不足、恢复材料缺失、执行器异常或单次事件 `Rejected`（被拒绝）映射成逻辑不可能。`excluded_by_external_proof` 必须显式提供非空 `proof_ref`（证明引用）和排除理由，二者与状态一起写入 `assessment_record` 并随完整快照保存；V1 没有自动历史可满足性判定器。

### 历史身份与内容

- `HistoryId`（历史身份）是独立类型，使用随机 UUID；与 `RuntimeId`（运行实例身份）、`SnapshotId`（快照身份）、`CheckpointId`（检查点身份）、`EventId`（事件身份）不混用。
- `objective_state_fingerprint`（客观状态指纹）只比较基础来源与当前有效覆盖值，不包含产生该值的事件引用。
- `cognition_fingerprint`（认知内容指纹）比较主体完整视图、消息与必要待投递顺序；事件消费游标归入历史处理进度。
- `history_content_fingerprint`（历史内容指纹）另外绑定事件链、变化链、时钟、状态版本、认知内容和消费进度。
- 内容指纹只用于一致性与完整性检查，不能证明来源可信，也不能抵抗拥有完整重写能力的篡改者。

### 分叉点与检查点

`ForkPoint`（分叉点）同时绑定：父历史 ID、事件与运行变化前缀长度及摘要、状态版本、世界时钟、认知消费进度、待投递数量与稳定入队顺序摘要、检查点内容摘要，以及该历史内单调递增的 `checkpoint_position`（稳定检查点位置）。无新事件但时钟不同、或同刻但认知进度不同的检查点都按此稳定位置确定先后，不用随机检查点 ID 决定顺序。每条分支另存 `checkpoint_position_ceiling`（已分配位置上限），随完整快照持久化；恢复后新检查点从该上限继续，两个方向的导入顺序均验证位置关系。

内部 `Checkpoint`（检查点）持有共享不可变节点和冻结的认知记录元组。`Checkpoint.restore` 本身就会核对 `required_rule_versions`：原始规则不齐时抛 `RuleVersionError`，传入匹配原规则后才恢复完整运行材料；规则资格不依赖上层管理器各自检查。`manager.fork` 补齐规则后会同步生成持有完整规则的检查点对象，因此后续导出、冻结恢复和再导入不会再次触碰半规则检查点。`ManagedRuntime.from_runtime` 与 `clone_cognition` 会继承 `_read_only_for_history` 和原始规则需求，公开复制接口也不能洗掉只读资格。恢复时创建全部新的可变容器；父分支对象可以已冻结，仍能从该检查点恢复。

`DeltaCheckpoint`（增量检查点）与 `CheckpointStore`（检查点存储）提供通用 JSON 增量链：支持设置、删除与整包替换操作，检查父缺失、父内容错绑、循环、重复身份和超深依赖。`materialize`（物化）把展开结果写成无父依赖的新检查点，内容保持不变。

## 真正共享与仍需复制的数据

| 数据 | 分叉方式 |
|---|---|
| PR01 只读基础世界与 PR02 `InitialState` | 直接共享同一个不可变对象，不重新解析 |
| 已提交事件账本前缀 | `ChainSequence`（持久链）共享同一尾节点，读取记录对象不复制 |
| 运行变化前缀 | 同一持久链共享 |
| 当前覆盖层、事件去重索引 | `OverlayMap`（写时覆盖映射）共享不可变底表与更新链头；写入新增节点 |
| 规则与策略对象 | 冻结对象共享，注册表容器独立 |
| 主体观察、证据、修正、回执、消息记录 | 冻结记录对象共享 |
| 各主体的 list/dict/set、证据索引、局部指称索引 | 每个分支独立重建 |
| 历史位置基础索引 | `OverlayMap` 共享只读底表与前缀；事件同步只写本分支覆盖节点 |
| 持久链与覆盖映射查找缓存 | 每个分支私有、按需建立并随写入同步；不共享可变缓存 |
| 待投递堆、已消费事件集合、错误列表、视图缓存 | 每个分支独立；缓存可重建 |

因此，客观事件前缀分叉是 O(1) 引用共享；认知分叉会随已有主体记录与待投递数量线性复制容器。V1 不宣称整个分叉过程为常数复杂度。首次读取、首次写入、恢复与内存分别测量，不用后续首次访问隐藏分叉成本。

## 完整快照与恢复校验

`HistorySnapshot` 内嵌 PR04 `CognitionSnapshot`（认知组合快照），后者再内嵌 PR03 执行快照与 PR02 世界快照。恢复因而复用原有历史一致性、观察者资格、规则选择、更新模式、显式修正范围和稳定入队序号校验。

外层另外核对：历史与父身份、当前检查点完整内容摘要、分叉前缀属于当前历史、时钟约束、规则与策略、外部证明记录、管理审计序号及重复身份。文件加载和公开内存恢复调用同一 `restore_verified` 校验。完整性重算不能绕过这些语义检查。

恢复用途通过 `purpose` 区分：`run`（默认）要求执行、可见性、反馈规则和策略与原记录完全兼容；`read_only` 允许缺少部分规则，但仍检查已提供规则的版本和完整内容摘要，并把分支标为只读、`validation_scope` 标为 `partial-rules`（缺规则时）。只读分支不能通过 `resume` 转为可运行状态，也不能直接 `fork` 出可运行子历史；也不能从只读分支的 Runtime 或 CognitionEngine 直接 `create_root` 绕过。内部检查点同样保存原始规则需求；通过 `fork(..., at_checkpoint_id=..., visibility_rules=...)` 复用检查点时，缺规则会拒绝，传入匹配原规则后才重新验证并生成完整分支。只读分支再导出会保存原始规则需求（`required_rule_versions`）与当前验证范围；重新补齐规则并以 `purpose="run"` 重新验证后，才能升级为完整运行资格。外层规则声明、原始规则需求与内嵌认知快照声明必须完全一致。

认知前缀核验区分“过去的内容”和“后来发生的修正”：观察、修正与回执按前缀比较；证据允许后续合法修订记录把旧证据标记为 `retracted_by`，但会核对撤销确实存在于修正记录且目标序号一致，其他初始证据内容改变仍拒绝。消息与投递采用相同方向：允许后续的送达、改期或失败，不允许检查点里的消息凭空消失，也不允许凭空新增。子历史侧同样核验它确实继承分叉材料的基础世界、认知与投递状态。文件加载、字典文档和直接传入的 `HistorySnapshot` 对象都经过完整性与语义校验。

每条分支还维护 `checkpoint_origins`（检查点来源链）：逐项记录位置、前序位置、前序内容摘要和当前内容摘要，链必须连续并与 `checkpoint_position_ceiling` 一致，且当前检查点位置等于上限。父历史连接子检查点时，必须在本地父来源链中找到同位置且内容摘要完全一致的记录，同时规则需求一致。因此“同 HistoryId、同位置、同基础世界”但消息或后续处理状态不同的两条历史不会互相认领；它们仍可各自作为独立材料保留。文件与内存入口、`restore_verified` 直接调用都会重新验证对象完整性。

父历史不在文档中时，该历史仍可独立恢复并保留不可变分叉检查点；`parent_present` 返回 `False`。之后导入真正的父历史时会核验基础来源、事件前缀、变化前缀和时钟，匹配才连接谱系。同名异源父历史不会出现在 `ancestors`、`children_of` 或 `common_prefix` 中；循环谱系在注册前拒绝。冻结快照恢复后仍冻结，必须显式 `resume`。快照恢复是完整的管理事务：检查点冲突、身份、谱系和审计先在临时副本验证，最后统一提交。恢复失败时，原正式历史、分支集合、检查点注册和审计均不变，冻结分支及恢复材料保持原状。

管理字段 `lifecycle`、`designation`、`author_locked`、`assessment_state`，以及 `history_id`、`parent_history_id`、`fork_checkpoint`、`recovery_checkpoint_id`、`recovery_checkpoint_digest` 均只读，修改必须走管理器并写审计。恢复时还会核对恢复检查点的来源历史与冻结时摘要。`single` 模式下创建、分叉和恢复均不能暗中产生第二条正式历史；`switch=True` 或 `designate_committed` 才表示显式切换。事件历史等价比较规范化正式记录内容（排除 RuntimeId），不是只比较事件 ID。

### 普通分叉的增量谱系核验

在活跃父历史上 `fork` 建立普通子分支时，分叉前段已经对新检查点执行过一次完整的 `_checkpoint_matches_parent`
核验（来源身份、检查点归属位置与摘要、规则需求、基础世界指纹、事件与变更前缀摘要、时钟上限、认知前缀和消息投递演化）。
增量重连 `_relink_after_fork` 复用这次实质核验结论，不再在插入分支表后又调 `_relink_all` 把新关系和全部旧兄弟再算一遍：

- 新子分支的连接标志来自本次已通过的完整核验；旧兄弟若此前已连接、父历史仍在且父名不是本次新增身份，保持连接结论，不重算内容前缀。
- 旧分支中尚未连接（`_lineage_connected` 为 False）或父名恰好等于本次新增历史身份的，单独再调 `_parent_link_valid` 复核，
  保证晚到父名、检查点上限补齐等场景与全量重连一致；父名仍不在分支表里的直接记为未连接（只做轻量父名判断）。
- 普通分叉仍保留 `_validate_no_lineage_cycle` 的无环检查、身份唯一、规则与策略版本、指定检查点内容、写入与正式身份语义；
  只扫描父名与连接标志，不引入持久化谱系缓存。
- **非活跃（冻结/归档）父历史分叉、创建根历史、快照恢复/跨进程导入**仍走原 `_relink_all()` 全量路径。
- `parent_present()` 查询时的实时 `_parent_link_valid` 复核**保持不变**：缓存的 `_lineage_connected` 只是上次连接状态，
  不会被当成永久正确的证明。管理器状态、账本、快照和管理审计格式均未改变。

同机实测（Python 3.14.10，原规模 H71 100×100 未改断言；计时关闭探针，计数单独开启探针）：

| 指标 | 基线（c048d93） | 增量核验后 |
| --- | ---: | ---: |
| 原规模 H71 中位耗时（3 样本） | 129.83s（样本 138.53/121.06/129.83） | 2.99s（样本 2.99/2.91/3.10），降约 97.7% |
| n=1 / 8 / 32 / 100 累计父子内容核验 | 2 / 44 / 560 / 5150 | 1 / 8 / 32 / 100（均 ≤ 2n） |
| 上述各组旧兄弟重复核验 | 0 / 28 / 496 / 4950 | 全部 0 |
| n=1 / 8 / 32 / 100 分叉段耗时（无探针） | 0.060s / 1.39s / 17.34s / 157.85s | 0.023s / 0.20s / 0.90s / 2.58s |

本机 L2（PR01–PR06 六套，含完整 H71）三次直接子进程样本中位数约 38.72s（基线单遍 137.34s），
**未达 15s 参考目标**：分解显示 PR05 内 H108 新规模计数测试约 7s、其余五套合计约 15.3s、完整 H71 本身约 3s，
因此即便缩小 H71 也无法把本机 L2 压到 15s。按「正确性、覆盖与重复核验计数是合并条件，耗时为目标」的约定，
L2 保留完整原规模 H71，不用 H71-small 替代；完整耗时分解与 CI 对照见 PR 正文。

测试入口真实性（第二轮审计）：原生历史脚本 `main()` 在 `sys.flags.optimize != 0`（`python -O` 或环境 `PYTHONOPTIMIZE` 非 0）时立即以 `字段 assertions_disabled` 拒绝运行，避免断言被剥离后整套假绿。`tools/check.py` 对历史套件的完整回归核对实际 PASS 用例集合与 120 项 `CHECKS` 多重集相等（含精确编号 H71 的 PASS 依据），不以子集或零项输出冒充完整覆盖。

差分与计数证据（测试侧探针包装 `_checkpoint_matches_parent`，不写入任何持久化结构）见 H108–H114：
T01 核验 1/8/32/100 同父子分支累计父子内容核验 ≤ 2n 且旧兄弟重核为 0（旧路径实测 n=8 旧兄弟重核 28 次、累计 44 次）；
H109–H114 在每一步先读增量侧快照，再在独立参照管理器上强制全量重连比对分支、检查点、连接、共同过去、消息、审计与回滚，
并含跨进程快照恢复后的对照。

## 实验与测试证据

```bash
python3 simulation/tests/run_history_tests.py
python3 simulation/tests/bench_history.py  # 性能对照，不进 CI，不设脆弱毫秒门槛
```

测试共 120 项，覆盖原有 112 项（H01–H107 区间及五个实验）、H108–H114（增量计数、全量参照差分、跨进程对照）和全仓审计止血用例 H115（拒绝孤儿/账本值不符 executor 覆盖收编，正对照含直接建根与 ExecutionSnapshot 恢复）；H106–H107 覆盖补齐规则后导出/恢复/再导入与复制接口的规则资格继承。H103–H105 覆盖检查点直接恢复规则门禁、检查点来源链、位置交叉核验与直接恢复完整性。H88–H96 覆盖规则资格、稳定位置、跨世界检查点、循环与原子切换，H97–H102 覆盖信念修正前缀、检查点规则需求、位置上限持久化、消息与双向继承、原子恢复和对象完整性（交换对称、同 ID 内容差异、谱系重连与异源/循环、规则用途与完整摘要、单历史全入口、证明持久化、回滚容器、索引比较、增量同步与性能逐组合落盘）：

- **实验 A**：青河/白石/暂缓/继续调查四条历史；粮食和唯一运输机会独立结算，T3 后发车被拒绝，调查消息不跨历史泄露。
- **实验 B**：按时送达、显式改期、明确失败三条历史客观物品状态相同，主体认知与投递状态不同。
- **实验 C**：直接交接与两段交接达到相同终局，历史 ID、事件链和中间观察者记忆仍不同；不声称未来行为等价。
- **实验 D**：三代分叉后父历史继续运行，共同过去不变；冻结祖先不影响后代，任意一代恢复不覆盖其他历史。
- **实验 E**：同刻逆序后台 ID、多次显式修正、改期、异常后重试与未投递消息，在连续、冻结恢复、完整快照恢复和分叉四条路径上的完整认知结果一致。

12 项指定变异分别覆盖父子可变数据、兄弟信念、去重集合、未投递消息、恢复重排、状态合并、冻结修改、旧引用、父前缀、缺失检查点、规则版本和冻结误标逻辑排除。每项都以目标语义字段上的失败作为命中证据，而非仅凭加载或完整性错误。

## 性能测量口径

`simulation/tests/bench_history.py` 使用三组实现：

- A：完整认知快照恢复式分叉；
- B：本模块实际持久链与写时覆盖映射；
- C：只共享基础世界、复制全部动态容器的中间对照。

世界规模为 500 / 2000 / 6000 客体，分支数为 10 / 100 / 1000，另测 100 / 1000 / 10000 条共同事件。每组含 10 个主体、每主体 5 条信念和 100 条待投递消息。计时用 `perf_counter`，重复 3 次报告中位数与最小–最大值；内存用独立一轮 `tracemalloc`，避免计时与跟踪开销混在同一数字里。另报告完整快照字节数、内部检查点新增分配、末条分支边际内存、深链和共享对象身份。

性能脚本每个组合完成后立即原子写出部分 JSON，不再把结果憋到全矩阵结束；同时分别记录冷启动分叉与后续暖分叉。`ChainSequence` 的事件读取和 PR04 `sync` 按消费游标增量遍历，PR02 事务通过可覆盖钩子恢复持久化旧版本引用，不在每次事件提交前 `dict()` 全量索引。

1000 / 5000 / 10000 条共同历史构建（含世界初始化、PR03 执行校验与默认认知同步）在本机实测约 1.44s / 6.28s / 12.41s，修复前的立方级备份路径已消除。完整复制 A 组仍按资源预算限流；未测组合明确标为未测，不写推算值。

## 现在明确做不到的事

- 不支持从任意未保存的时间点逆向重建整个世界。
- 不做自动历史合并、未来行为等价证明、价值评分或最佳结局搜索。
- 不实现完整 ATMS（假设维护系统）、自动溯因或任意反事实正确性证明。
- 不自动验证候选历史内部的工作假设；`committed` 只是正式运行轨迹的指定身份。
- 完整快照只导出单条历史；多条历史的统一打包、去重导出尚未交付。
- 内部检查点绑定当前进程中的共享对象；跨进程必须使用外部完整快照。
- 认知容器分叉仍为线性复制，尚无细粒度持久化认知索引。
- V1 是单进程、单线程 API，不承诺线程安全，不支持多机并行。
- 未提供 LLM 自主分叉、目标生成、资源调度、经济插件或前端编辑器。

## 维护地图

| 要改什么 | 主要代码 | 测试证据 |
|---|---|---|
| 身份与异常 | `identity.py`、`errors.py` | H01–H05、H10 |
| 结构共享与冻结旧引用 | `runtime_adapter.py` | H11–H29、H30–H34、H71、变异 1–5/8 |
| 分叉点与内部检查点 | `checkpoint.py` | H06–H09、H42、H68 |
| 生命周期与管理策略 | `branch.py`、`manager.py` | H30–H41、H56、H73、H75、变异 6–12 |
| 谱系与共同过去 | `lineage.py` | H62–H65、实验 D |
| 指纹与差异比较 | `comparison.py` | H56–H61、H66–H67、实验 C |
| 增量依赖与物化 | `delta.py` | H43–H48 |
| 完整快照与公开恢复 | `snapshot.py` | H49–H55、实验 E |
| 性能与共享对照 | `../tests/bench_history.py` | 真实测量输出；不设 CI 时间门槛 |

前序模块语义文档见 `simulation/README.md`、`simulation/runtime/README.md`、`simulation/execution/README.md` 与 `simulation/cognition/README.md`。

## 对 PR04 的兼容适配

为避免每个分叉都重扫基础属性表，`CognitionEngine` 新增私有可选参数 `_known_hist_state`：缺省时维持原有初始化行为；PR05 分叉用空表完成构造，再安装检查点绑定的写时覆盖索引。公开认知语义、默认构造与快照格式均未改变，PR04 原 83 项回归在两个 Python 版本上均通过。
