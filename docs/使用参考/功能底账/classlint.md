# classlint 政治经济学工具

**状态：现行独立工具**

**一句话：**审计虚构世界里的生产关系、物资流动和个人关系，并提供关系图、时间线视图与 Git 反事实分支。

## 它能解决什么问题

canonlint 能检查卡片结构和依赖，classlint 则追问另一层问题：谁供养谁、谁抽取谁的剩余、镇压是否落在自己的供养者身上、物流是否守恒、债务是否有收回通道。

它读取 `codex/`（政治经济学条目目录）里的 Markdown 卡片，不是 canonlint 的 `entries/`（条目目录）。

## 使用入口和一个最小例子

以下命令都要**从本仓库根目录**运行：

```bash
python3 classlint/classlint.py init ~/worlds/grey-harbor-econ
# 在 ~/worlds/grey-harbor-econ/codex/ 下写条目
python3 classlint/classlint.py check ~/worlds/grey-harbor-econ
python3 classlint/classlint.py check ~/worlds/grey-harbor-econ --json
python3 classlint/classlint.py graph ~/worlds/grey-harbor-econ --format dot
python3 classlint/classlint.py view ~/worlds/grey-harbor-econ
python3 classlint/classlint.py fork ~/worlds/grey-harbor-econ alt-history
```

- `init`（初始化）建立 `codex/`（条目目录）、配置文件、实体别名表和其他世界目录；没有 Git 仓库时会尝试初始化。
- `check`（审计）运行 CL（classlint 结构规则）与 PE（政治经济学规则）。
- `--json`（机器可读输出）同时给出条目、发现、报告、关闭的规则和判定是否完整。
- `graph`（关系图）输出 `dot`（Graphviz 图形格式）或 `json`（结构化数据）。
- `view`（生成视图）写出可离线打开的 HTML（网页文件），默认放在世界根的 `view.html`（视图文件）。
- `fork`（创建反事实分支）从当前提交创建 Git 分支，例子里叫 `alt-history`（另一条历史）。

## 正式支持的范围

- CL100–CL110（结构规则）不可关闭，检查解析、字段、编号、关系、流量和时间线形状等问题。
- PE001–PE016（政治经济学规则）覆盖抽取、供养、名分、债务、物流、人口、个人关系与信息时延等检查。
- `--impact`（影响报告）列出依赖下游，只读，不改变发现与退出码。
- `mentions`（正文别名命中报告）根据 `codex/entities.yaml`（实体别名表）统计正文中的别名；它不改变判定。
- `view`（生成视图）展示关系图，以及 `moment`（时点事件）和 `shift`（结构变迁区间）组成的时间线。
- `fork`（创建反事实分支）要求世界已经是 Git 仓库并且至少有一个提交。

## 怎样理解结果

| 退出码 | 意思 |
|---|---|
| `0` | 没有错误，且没有未获接受的规则关闭。 |
| `1` | 条目存在错误。 |
| `2` | 用法、环境、目录或配置错误。 |
| `3` | 判定通过，但有 PE 规则被关闭，因此这次通过并不完整。 |

PE 规则可以在 `classlint.yaml`（classlint 配置）里通过 `rules: off`（关闭规则）停用。确认这是有意为之，才使用 `--accept-disabled-rules`（接受被关闭的规则）让退出码回到 0。

## 现在明确做不到的事

- **不能与 canonlint 共用一个已经合并的工作流。** 两个工具读取不同目录，统一管线尚未落地。
- `classlint/classlint.py` 不能单独拷走使用；它依赖仓库里的 `store/`（共享存储层）与 `judges/`（规则层）。
- `fork`（创建反事实分支）只创建 Git 分支，**不会切换分支，也不会自动推演或生成新历史**；作者仍需进入分支修改设定。
- `view`（生成视图）是静态网页，不是编辑器，也不会启动持续运行的服务。
- `rules/`（预留规则目录）存在，不代表 YAML（声明式配置）自定义规则已经实现。
- `mentions`（正文别名命中）只是只读报告，不会自动建卡、改卡或修正审计结论。

## 维护地图

| 要改什么 | 主要代码 | 现有测试证据 |
|---|---|---|
| 命令、世界模型、配置、关系图、视图与分支 | `classlint/classlint.py` | `classlint/tests/run_tests.py` |
| CL 结构规则 | `judges/cl/` | `classlint/tests/` 的正反例夹具 |
| PE 政治经济学规则 | `judges/pe/` | `classlint/tests/` 的政治经济学夹具 |
| 共享读卡与字段政策 | `store/parse.py`、`store/model.py`、`store/policy.py` | `tests/test_store.py`、`classlint/tests/run_tests.py` |

新增或改判 CL／PE 规则同样属于协议变更；规则表、版本、测试和文档必须一起同步。

## 文档入口

- 完整使用与维护：[classlint 指南](../功能指南/classlint.md)。
- 完整用法与规则概览：[classlint 说明](../../../classlint/README.md)。
- 规则语义：[classlint 协议](../../../classlint/PROTOCOL.md)。
- 阶段方向：[classlint 路线](../../../classlint/ROADMAP.md)。
