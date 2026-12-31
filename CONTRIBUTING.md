# 参与贡献

这份文件有**两个读者**：人，和人的 AI 助手。目标只有一个——
任何人（或任何 AI）都能在 30 分钟内弄清「**改哪里、怎么证明没弄坏别的**」。

---

## 0. 给 AI 助手的一段话（可整段粘贴）

> 你在给 `my-world` 仓库（世界存储 + 确定性判定的工具集）改代码。先按顺序读这几份：
>
> 1. `README.md` —— 知道项目现在能做什么，以及从哪里进入
> 2. `world.schema.json` —— 条目格式的唯一契约（自定义字段一律 `x-` 前缀，不要另开 `extensions` 键）
> 3. `docs/使用参考/功能指南/README.md` —— 找到对应功能的操作步骤和维护边界
> 4. `store/README.md` —— 存储层边界、常见改动菜谱
> 5. `docs/README.md` —— 全部项目文档的分类、时效状态与更新触发
> 6. `docs/1.4-事件优先卡模型.md` —— 现行产品方向，部分交付；不要把计划当现状
> 7. 只有动 `spine/` 冻结区时才读 `CHARTER.md` 和 `spine/README.md`；它们是历史路线，不是当前方向
> 8. 你要改的那一层（见 §1 的表）
>
> **铁律（越线会被测试抓住）**
>
> - **存储不认识理论**：`store/` 里不许出现层级、`kind` 语义、承重墙、PE 规则等理论词汇。
>   判定只读存储暴露的接口（`Entry.meta` / `Entry.deps` / `Entry.relations`），不许自己去读文件。
> - **不许为了让改动通过而修改测试期望值**：`tests/snapshots/` 是逐字节回归网。如果你认为期望值本身错了，
>   在 PR 里单独说明，并把「改期望值」做成一个独立提交。
> - **自定义字段必须 `x-` 前缀；引用只认 id，不认文件路径。**
> - **不要改 CI 里的检查名**（`canonlint (3.12)` 等四个名字被分支保护依赖）。
> - **提交前必须跑完 §4 的六条核心命令和 spine 冻结区检查**，并把输出摘要写进 PR 描述。

---

## 1. 这个仓库是什么

| 层 | 代码在哪 | 改它需要懂什么 | 谁守着它 |
|---|---|---|---|
| **存储** | `store/`（parse / model / layout / write） | 只要懂文件格式 | `tests/test_store.py`（AST 检查，越线即红） |
| **格式契约** | `world.schema.json` | 只要懂 JSON Schema | `tests/test_schema.py` |
| **结构判定** | `judges/ca/`、`judges/econ_pack.py`（Registry 唯一后端）；`canonlint.py` 是引擎驱动（CLI/导出/写后审计） | 要懂规则语义与执行日程（`PROTOCOL.md` §6.3） | `tests/run_tests.py`（快照）+ 意图断言 + `tests/test_docs.py` |
| **政治经济学判定** | `judges/cl/`、`judges/pe/`（Registry 唯一后端，PE001–PE016）；`classlint/classlint.py` 是引擎驱动（扫描入口/World 模型/CLI） | 要读 `classlint/PROTOCOL.md` | `classlint/tests/run_tests.py`（31 个夹具）+ 意图断言 |
| **回归网** | `tests/`、`classlint/tests/` | —— | CI（四个检查） |
| **文档** | `README.md`、`CONTRIBUTING.md`、`PROTOCOL.md`、`docs/` | —— | `tests/test_docs.py`（数字必须与代码一致） |

一句话总结这个项目的赌注：同类工具（SillyTavern 的世界书、World Anvil）能**存**能**展示**，
但都不能**判定**。我们做的只有判定这一件事。

---

## 2. 30 分钟做完第一处改动

```bash
pip install pyyaml
git clone https://github.com/sliensnomen/my-world && cd my-world
git switch -c fix/your-topic

# ① 建立基线：七条核心命令和冻结区检查都该绿
python3 tests/run_tests.py
python3 tests/test_schema.py
python3 tests/test_store.py
python3 tests/test_serve.py
python3 tests/test_docs.py
python3 tests/test_unified.py
python3 tests/test_write_parity.py
python3 classlint/tests/run_tests.py
python3 spine/tests/run_tests.py
```

② 挑改动（菜谱见下）→ ③ 改 → ④ 重跑七条核心和冻结区检查 → ⑤ 提交 → ⑥ 开 PR（见 §5）。

统一世界的 manifest、迁移、CLI/HTTP 写路径与 coverage 见
[统一世界](docs/使用参考/统一世界.md)；新行为必须同时改测试和该文档。

### 菜谱 A：加一个字段

见 `store/README.md` 的「常见改动 · 加一个字段」。要点：**存储层加字段表 + 契约加属性 +
需要严格检查时才动规则**，三处都要动，`tests/test_schema.py` 会在两张表不一致时报红。

### 菜谱 B：加一个关系别名（把 `owns` 这类具名字段接上）

同样的位置：`store/model.py` 的 `LEGACY_RELATION_FIELDS` + `FIELD_TABLE` + `Entry.relations` 归一化。
注意**这一步是行为变更**（CA106 不再报这个词），要在 PR 里解释。
十一个具名关系字段今天**全部已接线**：都能读、都查悬空引用（CA401）。只有契约没定义、
又不带 `x-` 前缀的字段才报 CA106——所以这道菜谱现在只在契约新增关系名时才用得着。
剩下的唯一分歧是 `store/README.md` 末尾「已知漂移」里写的 `depends_on` 口径开关。

### 菜谱 C：改一条规则（加规则 / 改判定 / 改文案）

1. 默认实现改 `judges/ca/`、`judges/cl/`、`judges/pe/` 或 `judges/econ_pack.py` 中对应的 Rule
   （Registry 是唯一后端，没有第二份实现要同步）；
2. **同步 `PROTOCOL.md` §6.3 的规则表**（那是 48 条规则的清单，`tests/test_docs.py` 要求两边条数与编号一致）；
3. **加一个夹具**：在 `tests/world-*` 里造出会/不会触发它的条目，跑 `python3 tests/run_tests.py --update`
   更新快照，然后 **`git diff tests/snapshots/` 逐行看**——快照的 diff 就是这次行为变更的说明书；
4. 如果是新规则编号，记得在 `PROTOCOL.md` §6.1 的编号段里给它一个位置。

> `--update` 是给**有意的**行为变更用的。快照里出现你没解释的 diff，就是 bug。

### 菜谱 D：加一个判定 Pack

1. 先写会红的真实 Finding 正反例，不只断言 Pack 能导入；逐条核对
   `(rule, level, entry, message)` 的原始序列与出口排序。
2. 每条 Rule 填齐 `id / pack / scope / entry_domain / check / default_level / levels / order`。
   `entry_domain` 只能按真实遍历需求选择 `all_entries / all_parseable / index_parseable`；
   Pack 内 `order` 不替代引擎日程，执行交错仍由 canonlint/classlint 驱动拥有。
3. 在 `judges/registry.py` 登记内置模块并继续经统一 `select_packs` 加载；实验 Pack 必须显式选择，
   本期不加入口点发现或热重载。重复规则 id、重复 order、非法 scope/级别和当前选择集的
   `ca106_fields` 冲突都要在审计前失败；classlint Pack 不得占用 canonlint 的 CA106 字段命名空间。
4. 跑 §4 的六套核心和 spine 冻结区检查。新规则或判语文案属于协议变更，
   不得混进「等价迁移」提交；版本、规则表、快照和文档按实际变化单独说明。

---

## 3. 会被测试抓住的几条线

1. `store/` 里出现理论词汇 → `tests/test_store.py` 红；
2. 契约（`world.schema.json`）与代码字段表/词表不一致 → `tests/test_schema.py` 红；
3. 改了行为却没更新快照 → `tests/run_tests.py` 红（逐字节比对）；
4. 解析层遇到坏输入抛异常（而不是报 CA100/CL100）→ `tests/run_tests.py` 红（stderr 非空即失败）；
5. 文档里的数字（规则条数 / 层数 / 测试世界数量 / PE 编号）与代码不符 → `tests/test_docs.py` 红；
6. classlint 的期望值三元组变化 → `classlint/tests/run_tests.py` 红。
7. 谁（`canonlint.py` 或 `classlint/classlint.py`）自己 `compile` 正则、自己切 frontmatter、或自己抄一份契约词表 → `tests/test_store.py` 红。
   读卡代码只能有一份：`store/parse.py`。两个引擎各自**转发**，行为锁保证同一段字节读出来一模一样。

---

## 4. 验证命令（改完必须跑）

```bash
python3 tests/run_tests.py            # 19 个世界夹具 + 120 项检查，逐字节比对快照（11 个 tests/world-* 目录、19 种跑法）
python3 tests/test_schema.py          # 契约 ↔ 代码常量
python3 tests/test_store.py           # 存储层边界与写入路径
python3 tests/test_serve.py           # 接口（serve.py）与解析器（wgp-client.js），含后端 fail-fast
python3 tests/test_docs.py            # 文档里的数字 ↔ 代码
python3 tests/test_unified.py         # 统一世界：manifest、迁移、写事务、HTTP、graph、coverage、端到端
python3 tests/test_write_parity.py    # 写路径对照：CLI 与 HTTP 的 findings、退出码与落盘字节一致
python3 tools/tests/run_check_tests.py # 分级测试入口与原生筛选守卫（精确编号、零匹配、清单与退出码）
python3 simulation/tests/run_tests.py # 世界状态只读适配层：四值与折叠规则 + S01–S20 + 三把锁
python3 simulation/tests/run_runtime_tests.py # 世界运行时与快照：R01–R18 + 不可变／隔离／完整性守卫
python3 simulation/tests/run_execution_tests.py # 受控事件执行：E01–E59 + 四值与原子提交守卫
python3 simulation/tests/run_cognition_tests.py # 主体观察与认知隔离：C01–C78 + 成对隐藏世界
python3 simulation/tests/run_history_tests.py # 可能历史与检查点：H01–H114（部分编号跳过）+ 五实验 + 增量差分
python3 simulation/tests/run_dependency_tests.py # 因果依赖与延迟实例化：有限域、证据合并与等价实验
python3 simulation/tests/run_opportunity_tests.py # 行动机会与有限视野：四视角、条件机会、独立参照实验与变异
python3 simulation/tests/run_motivation_tests.py # 主体动力与目标承诺：目标模板、承诺修订、分支隔离与变异
python3 simulation/tests/run_planning_tests.py # 有限条件计划与多主体协作：条件选路、单步提交、对账恢复与实验对照
python3 simulation/tests/run_scheduling_tests.py # 有界自主运行与事件调度：自主推进、预算切片、异常对账与配套恢复
python3 spine/tests/run_tests.py      # （spine 冻结区）事件脊柱：契约自检 + 依赖方向锁 + 迁移对账
python3 classlint/tests/run_tests.py  # 31 个 classlint 夹具
```

以上命令直接走 Registry（唯一判定后端）。改判定加载或执行日程时，六条核心命令就是
回归网本身；快照逐字节钉死输出，意图断言钉死守卫生效。spine 冻结区上第七条同样必须绿
（CI 对七个脚本一视同仁）。

两个 Python 版本都要过（CI 跑 3.12 与 3.14；本机可用
`~/.pyenv/versions/3.12.10/bin/python3` 交叉验证）。


### 分级测试入口（本地快速反馈）

日常开发按改动半径选等级；所有原生脚本仍可单独直接运行，默认都是完整回归。

| 等级 | 命令 | 内容与边界 |
| --- | --- | --- |
| L0 定向 | `python3 tools/check.py case history H71` | 按完整编号精确选一项；指定 H71 就跑 100×100 原规模，不会把 H7 当子串误跑 H70–H79。也支持 `dependency`、`opportunity`、`motivation`、`planning` 与 `scheduling` 套件（如 `python3 tools/check.py case motivation G01` 或 `case planning P01`） |
| L1 模块 | `python3 tools/check.py module history` 或 `module opportunity` 或 `module motivation` 或 `module planning` 或 `module scheduling` | 历史套件加执行、认知；opportunity 模块覆盖机会、依赖、认知与执行四套；motivation 模块覆盖动力、机会、认知与历史四套；planning 模块覆盖规划、动力、机会、认知、执行与历史六套；scheduling 模块覆盖调度、规划、动力、认知、执行与历史六套 |
| L2 快速 | `python3 tools/check.py fast` | PR01–PR10 十套仿真回归，完整运行原规模 H71，不用小样本替代 |
| L3 完整 | `python3 tools/check.py full` | 当前解释器运行与 CI 完全一致的 20 个脚本（canonlint job 19 个 + classlint job 1 个）；跨版本矩阵仍由 CI 负责 |
| L4 专项 | `python3 simulation/tests/bench_relink.py --help` 及既有 `bench_*.py` | 长历史、规模与耗时矩阵，独立专项执行，不进日常回归 |

约定：

- L0 的 case 编号不存在、有歧义或未知套件/选项均非零退出，并打印实际命中用例。
  原生历史与依赖脚本的环境筛选（HISTORY_FILTER / DEPENDENCY_FILTER 子串、HISTORY_CASE_ID / DEPENDENCY_CASE_ID 精确编号）
  在零匹配、同时设置两种筛选或重复编号时也非零退出；在 CI 环境（GITHUB_ACTIONS=true）里带筛选变量直接失败。
- L1/L2/L3 调度器在子进程前清除全部筛选变量和跳过开关（包括 CANONLINT_ALLOW_SKIP），所以不会继承 L0 的残留环境。
  L3 还检查 pyyaml、node 与必需脚本文件存在，缺依赖明确报错，不拿「跳过」冒充完整通过。
- 每次运行把模式、提交、Python 版本、计划与实际执行脚本清单、通过/失败行数、每脚本耗时与退出码、替代/跳过项和退出码
  写进临时目录的 report.json 和各脚本原始输出日志（用 `--out-dir` 可指定目录；每次新建子目录，不覆盖首轮失败输出）。
  报告若宣称完整回归，必须与 mode=full、完整脚本清单、无替代/跳过和全部脚本 rc=0 自洽。
- L3 的脚本清单与工作流、调度器和 `tests/test_docs.py` 三方核对；磁盘上的仿真入口（排除 bench_*）必须与 L2 和 CI 一致。

**测试真实性保证（第二轮审计加固）**

- **实际用例核对**：对满足「CHECKS 为字面 (名称, 函数) 表，且源码只有一处 print(f"PASS {name}")」的 **14 个脚本**
  （10 套仿真、test_docs.py、test_unified.py、test_write_parity.py、分级守卫测试脚本），L1/L2/L3 会解析子进程输出，
  要求实际 PASS+FAIL 用例多重集与磁盘上 CHECKS 清单完全相等，且汇总项数等于实际行数。零项通过报「suite_zero_pass」，
  漏跑或只跑子集（如只跑 H70、漏 H71、漏 H108）报「suite_partial_cases」并列出缺失编号。
- **非 CHECKS 直接打印形态的 6 个脚本边界**：tests/run_tests.py、tests/test_schema.py、tests/test_store.py
  （内部另有一处固定 PASS 打印）、tests/test_serve.py、spine/tests/run_tests.py、classlint/tests/run_tests.py 不做逐用例多重集比对；
  它们的核对边界是子进程 rc=0、输出非空、含成功汇总、无 FAIL 行、汇总项数非 0、无 SKIP 行。调度器不能防止有人直接篡改原生测试代码去伪造 PASS 输出。
- **失败/汇总矛盾与跳过登记**：FAIL 行与「全部通过」或 rc=0 并存报「suite_summary_contradiction」；汇总失败数非 0 同样拒绝。
  回归模式出现 SKIP 行报「suite_skipped」并由调度器汇总进报告 skipped 字段；报告内脚本记录有 skipped_cases 而顶层 skipped 漏登时，
  报告自证报「report_unregistered_skip」；完整报告只要 replaced 或 skipped 非空就不通过。
- **H71 覆盖声明必须有真实执行依据**：h71_covered=True 且 h71_scale="full-100x100" 仅在历史套件子进程实际输出精确编号 H71 的 PASS 行、
  无 H71 FAIL 行、且完整预期用例集合匹配时成立。否则 L2 与 L3 报「h71_coverage_unverified」，完整报告另由「report_h71_missing」拦截，
  绝不先写死覆盖标签。
- **防断言关闭（PYTHONOPTIMIZE / -O）**：所有子进程环境都清除 PYTHONOPTIMIZE；调度器 main、execute_plan 及原生历史/依赖测试脚本、
  守卫测试脚本自身都在入口检查 sys.flags.optimize，非 0 直接非零退出（专用字段「assertions_disabled_main」「assertions_disabled_plan」
  或原生「assertions_disabled」）。边界：未加守卫的其他原生脚本若绕过本入口直接手敲 python -O 运行，不在调度器拦截范围内；
  经本入口执行时解释器命令不带 -O 且环境无 PYTHONOPTIMIZE。
- **测试解释器版本如实记录**：报告用真实子进程探测 --python 指定的解释器，记录 test_python（同时写入 python 字段）与真实路径，
  并用 scheduler_python 单独记录调度器版本。探测失败报「python_probe_failed」、报告 python 为 None，拒绝执行测试，不拿调度器版本顶替。
  边界：版本值以目标解释器子进程自报的 sys.version 为准。


---

## 5. CI 会跑什么

`.github/workflows/canonlint.yml`：`pull_request` 与 `push: main` 触发，两个 job × 两个 Python 版本。
分支保护依赖的四个检查名保持不变：

| 检查名（分支保护依赖） | 跑什么 |
|---|---|
| `canonlint (3.12)` / `canonlint (3.14)` | `tests/run_tests.py` → `tests/test_schema.py` → `tests/test_store.py` → `tests/test_serve.py` → `tests/test_docs.py` → `tests/test_unified.py` → `tests/test_write_parity.py` → `tools/tests/run_check_tests.py`（分级入口与筛选守卫） → `simulation/tests/run_tests.py`（世界状态只读适配层） → `simulation/tests/run_runtime_tests.py`（世界运行时与快照） → `simulation/tests/run_execution_tests.py`（受控事件执行） → `simulation/tests/run_cognition_tests.py`（主体观察与认知隔离） → `simulation/tests/run_history_tests.py`（可能历史与检查点） → `simulation/tests/run_dependency_tests.py`（因果依赖与延迟实例化） → `simulation/tests/run_opportunity_tests.py`（行动机会与有限视野） → `simulation/tests/run_motivation_tests.py`（主体动力与目标承诺） → `simulation/tests/run_planning_tests.py`（复合计划与多主体协作） → `simulation/tests/run_scheduling_tests.py`（有界自主运行与事件调度） → `spine/tests/run_tests.py`（spine 冻结区） |
| `classlint (3.12)` / `classlint (3.14)` | `classlint/tests/run_tests.py` |

**CI 不审计这个仓库本身**（为什么：本仓库没有 `entries/` 之类的入口目录，`canonlint . --strict`
会退化成扫描全仓库、把测试夹具当成世界——744 个假错误。审计对象是「世界数据」，不是「工具源码」）。

## 6. PR 流程

- **main 受保护**：只能走 PR；四个检查必须绿；分支必须先同步到最新 main。
- **合并方式**：`Merge`（不用 squash/rebase——保留每个提交作为可整体回滚的单元）。
- **CODEOWNERS** 目前只有仓库所有者 `@sliensnomen`。**「Require review from Code Owners」是刻意关着的**：
  GitHub 不允许自己 approve 自己的 PR，开了等于把自己的 PR 锁死。等有第二位 code owner 再开。
- 细节（状态机 ↔ git 操作的映射、世界数据仓库该保护什么）见 [docs/使用参考/协作流程.md](docs/使用参考/协作流程.md)。

## 7. 硬规矩

1. **引用只认 id**，不认文件路径（理由：文件能改名，id 不能）。
2. **自定义字段一律 `x-` 前缀**；不带前缀的未知字段会被 CA106 拒绝。
3. **AI 产出永不进 canon 状态**：用 AI 写了条目或正文，`ai_assisted: true` 必须标，且永久保留。
4. **AI 判定永不进退出码**：机器判定必须可复现；AI 只递建议条子（`report` 级别不进退出码）。
5. **判定一致性**：同一份数据，任何实现跑出来的确定性判定必须逐条一致。不一致时要么是实现有 bug，
   要么是契约有歧义——两者都得修，不许绕。
6. **不要删既有文件**：要改就就地改，要废弃就写清楚「已废弃，见 X」。git log 是唯一的历史。
7. **世界内外因果一致性同时成立**：世界内物品不能凭空出现、人物不能无故获得知识；历史管理侧同样要求检查点归属可验证、部分规则不自动获得完整验证资格、分支来源真实、状态切换失败不留半完成状态、恢复不改变历史进度。历史管理器本身也是状态机，所有新增入口复用同一组守卫。

## 8. 提 issue 时

说清楚：跑了什么命令、期望什么、实际什么、用的哪个测试世界（`tests/world-*` 里挑一个最接近的）。
有 `--json` 输出就贴上。误报/漏报是目前最有价值的贡献。

## 授权

代码 MIT，协议文本 CC BY 4.0。提交即表示你同意你的贡献按此授权发布。
