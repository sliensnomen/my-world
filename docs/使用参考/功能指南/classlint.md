# classlint：使用与维护

> 对应[功能底账](../功能底账/classlint.md)。canonlint 检查卡片结构和事件过程，classlint 检查谁供养谁、谁抽取谁、物流是否守恒、名分是否有外部支点。

## 使用教程

### 1. 先跑一个内置世界

所有命令都从 canonlint 仓库根目录执行：

```bash
python3 -m pip install pyyaml
python3 classlint/classlint.py check classlint/tests/clean
```

`check`（审计）读取 classlint 测试世界，结果是：

```text
5 个条目 | 5 个有效 id | 0 错误 | 0 警告
```

再看一个反例：

```bash
python3 classlint/classlint.py check classlint/tests/pe001-bad
```

它会指出领主抽取农民地租，却没有 `controls`（控制）、`coerces`（强制）或 `owns`（占有）关系作为基础，退出码为 1。这正是 classlint 与纯字段检查不同的地方。

### 2. 建自己的政治经济学世界

```bash
python3 classlint/classlint.py init ~/worlds/grey-harbor-econ
cp classlint/tests/pe001-ok/codex/*.md ~/worlds/grey-harbor-econ/codex/
python3 classlint/classlint.py check ~/worlds/grey-harbor-econ
```

`init`（初始化）建立 `codex/`（政治经济学条目目录）、`classlint.yaml`（配置文件）、实体别名表和其他世界目录。第二条复制三张最小示例卡，之后可以直接编辑它们。

注意：这里的 `codex/` 与 canonlint 的 `entries/`（条目目录）不是同一个目录，两个工具还没有合并工作流。`classlint/classlint.py` 也不能单独拷走，它依赖仓库中的 `store/`（共享存储层）和 `judges/`（规则层）。

示例中的 `codex/lord.md` 可以这样写：

```yaml
---
id: lord
title: 领主
type: character
controls: [peasants]
extracts:
  - id: peasants
    what: 地租
---
领主控制农民并抽取地租。
```

`controls`（控制）给出抽取基础，`extracts`（抽取）说明从谁那里取得什么。农民卡用 `depends_on`（依赖）指向耕地，耕地卡提供被引用的编号。classlint 的依赖注解口径与 canonlint 有一处差异，改卡前以[classlint 说明](../../../classlint/README.md)为准。

### 3. 读懂结果和退出码

```bash
python3 classlint/classlint.py check ~/worlds/grey-harbor-econ --json
python3 classlint/classlint.py check ~/worlds/grey-harbor-econ --impact lord
```

`--json`（机器可读输出）包含条目、发现、报告、关闭的规则和 `judgement_complete`（判定是否完整）。`--impact`（影响报告）只列出依赖下游，不改变发现或退出码。

| 退出码 | 意思 |
|---|---|
| `0` | 没有错误，且没有未获接受的规则关闭 |
| `1` | 条目存在错误 |
| `2` | 命令、环境、目录或配置错误 |
| `3` | 检查通过，但有 PE 规则被关闭，判定不完整 |

PE（政治经济学规则）可以在 `classlint.yaml` 中通过 `rules: off`（关闭规则）停用。确认这是有意关闭后，才能加 `--accept-disabled-rules`（接受被关闭的规则）让退出码回到 0。CL（结构规则）不可关闭。

### 4. 看关系图和时间线

```bash
python3 classlint/classlint.py graph ~/worlds/grey-harbor-econ --format dot > grey-harbor.dot
python3 classlint/classlint.py graph ~/worlds/grey-harbor-econ --format json > grey-harbor-graph.json
python3 classlint/classlint.py view ~/worlds/grey-harbor-econ --out ~/worlds/grey-harbor-econ/view.html
```

`graph`（关系图）输出 DOT（Graphviz 图形格式）或 JSON。`view`（生成视图）生成可离线打开的自包含 HTML（网页文件），包括关系图，以及 `moment`（时点事件）和 `shift`（结构变迁区间）组成的时间线。它是静态视图，不是编辑器，也不会留下持续运行的服务。

想直接看时间线示例，可以运行：

```bash
python3 classlint/classlint.py view classlint/tests/timeline-clean --out /tmp/classlint-timeline.html
```

### 5. 注册正文别名

在 `codex/entities.yaml`（实体别名表）中写：

```yaml
entities:
  gray-harbor:
    aliases: [灰港, 灰港城, harbor]
```

再运行 `check --json`，各条目的 `mentions`（正文别名命中）会报告别名和出现次数。它只统计正文，不自动建卡、改卡或改变审计结论；代码块中的文字会被排除，英文和数字别名按词边界匹配。

### 6. 开一条反事实分支

先确保世界已经是 Git 仓库，并且至少提交过一次当前状态：

```bash
python3 classlint/classlint.py fork ~/worlds/grey-harbor-econ alt-history
git -C ~/worlds/grey-harbor-econ switch alt-history
```

`fork`（创建反事实分支）只创建 Git 分支，不会切换分支，也不会自动生成另一段历史。切过去以后，作者仍需修改卡片；分歧点可以在世界内补一条 `shift`（结构变迁）记录，让时间线也能看见岔路。

### 7. 查规则，不靠文件名猜

CL100–CL110 检查解析、字段、编号、关系、流量和时间线形状。PE001–PE016 检查抽取、供养、名分、债务、物流、人口、个人关系与信息时延。完整语义查[classlint 协议](../../../classlint/PROTOCOL.md)，不要把规则编号或规划中的 YAML 自定义规则当成已经开放的用户配置。

## 维护指南

### 改动入口

| 要改什么 | 主要位置 | 证据放在哪里 |
|---|---|---|
| 命令、配置、世界模型、图、视图和分支 | `classlint/classlint.py` | `classlint/tests/run_tests.py` 的命令级检查 |
| CL 结构规则 | `judges/cl/` | 对应正反例夹具与注册面检查 |
| PE 政治经济学规则 | `judges/pe/` | 各 PE 编号的正反例、真实作品 dogfood（自用验证） |
| 共享读卡和字段政策 | `store/parse.py`、`store/model.py`、`store/policy.py` | `tests/test_store.py` 与 classlint 回归 |
| 别名注册与 `mentions` 报告 | `classlint/classlint.py` | 最长匹配、词边界、代码块排除和坏注册表检查 |

### 必须保住的边界

- classlint 与 canonlint 共用读卡代码，但判定规则和目标不同；不要为了“统一”把 PE 语义塞进 `store/`。
- 两个工具对 `depends_on`（依赖）注解的严格程度有真实差异，政策应显式放在 `store/policy.py`，不能再复制两份建边代码。
- CL 规则不可通过 `rules: off` 关闭；PE 被关闭时必须让“判定不完整”可见。
- `graph`、`mentions` 和 `--impact` 是只读输出，不改变判定或退出码。
- `view` 是自包含静态文件，不依赖外部 CDN；`fork` 只操作 Git 分支，不冒充自动推演器。

### 改规则和夹具

先写会红的反例，再改实现。新增或改判 CL／PE 规则属于协议变更，要同步 `classlint/classlint.py` 的 `VERSION`（工具版本）、`classlint/PROTOCOL.md` 规则表、相关说明与测试期望。

`classlint/tests/` 下的世界既包含小而明确的正反例，也包含魔戒、冰火、沙丘等作品片段。真实作品可以帮助发现建模问题，但不能拿“全部无警告”证明一个虚构世界在政治经济学上正确。

### 验证

```bash
python3 classlint/tests/run_tests.py
python3 tests/test_store.py
python3 tests/test_docs.py
```

共享存储或规则注册方式发生变化时，还要按[贡献指南](../../../CONTRIBUTING.md)跑完核心回归，不能只跑 classlint 自己那套。
