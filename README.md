# CanonLint / ClassLint 世界审计器

把「这个世界设定合不合理」变成一份能被工具自动检查的档案。机器做它擅长的事（全库对账、抓重复、抓自相矛盾），人做机器替不了的事（定调、拍板、写故事）。

## 当前状态（先看这里）

- **协议基线：1.4（事件优先）+ 契约 0.10 + 规范形关系 + 双报声明消费**。`PROTOCOL.md` 是唯一契约真值，`world.schema.json` 与它同步。
- **路线收口：只走 1.4 事件优先**。`CHARTER.md` 已拍板 2.0 骨架路线停止推进，仓库里的 `spine/` 仅作历史存档，新工作不要往那里加代码。
- **统一世界已落地**：`canonlint` 与 `classlint` 共用单入口和存储层；世界有 `world.yaml` 时是统一世界，否则按 class 或旧协议识别。
- **判定层**：规则全部进 `judges/` 注册表；CLI 与 HTTP 写请求共用 `store/write.py` 的写事务与写后审计回滚。

## 一分钟跑起来

要求 Python 3.12+ 与 `pyyaml`（`python3 -m pip install pyyaml`）。无需安装，仓库根直接跑：

```bash
# 审计一个世界目录
python3 canonlint.py <世界目录>

# 严格模式（warning 也算不过）与只看 summary
python3 canonlint.py <世界目录> --strict

# 新建统一世界或传统世界
python3 canonlint.py <世界目录> init
python3 canonlint.py <世界目录> new character 沈灯

# 起本地网页工作台（默认只读；--writable 才开放写请求）
python3 serve.py <世界目录> --port 17800
python3 serve.py <世界目录> --writable --port 17800

# 桌面壳（Tauri 2，需要 Rust 与平台 WebView 依赖，见 desktop/README.md）
cd desktop && cargo run
```

Windows 用户用 `python` 代替 `python3`；没有 `pyyaml` 时会明确报错提示安装。本地服务绑定在 `127.0.0.1` 回环端口（17800–17819），跨源写请求一律拒绝。

## 仓库地图

| 路径 | 职责 |
|---|---|
| `canonlint.py` | CLI 入口与规则装配（核心 CA 与事件流水） |
| `store/` | 唯一存储与写事务层（`write.py` 原子写、回滚、世界锁；`parse.py` frontmatter 解析） |
| `judges/` | 判定器注册表与规则包（CA、CL、PE 规则实现） |
| `unified/` | 统一世界配置、模型、写接口、审计与导出 |
| `classlint/` | class 世界规则、CLI 与静态视图生成 |
| `simulation/` | 世界推演内核（只读适配、运行时快照、受控执行、认知隔离、分支历史、因果依赖、行动机会、动力目标、条件计划、有界调度） |
| `spine/` | **冻结存档**（2.0 骨架试验，勿扩展） |
| `serve.py` / `web/` / `desktop/` | 本地 HTTP 接口、网页工作台、Tauri 桌面壳 |
| `judges/`、`tests/`、`simulation/tests/` | 回归测试网 |

## 文档入口

全部正式文档在 `docs/README.md` 登记索引（守卫测试 `tests/test_docs.py` 强制「有文档必登记、失效必标历史」）。常用三份：

- [PROTOCOL.md](PROTOCOL.md)：数据契约、frontmatter 字段、关系词表、状态机与全部 CA 规则表。
- [CHARTER.md](CHARTER.md)：路线拍板与当前边界。
- [docs/使用参考/接口说明.md](docs/使用参考/接口说明.md)：本地 HTTP 接口、写门禁与错误码。

## 提交前自检

- canonlint 核心有 48 条 CA 规则；`PROTOCOL.md` 的规则表（§6.3，48 条）与代码逐条互证。
- classlint 有 11 条 CL、16 条 PE 规则，政治经济学规则编号为 PE001–PE016。
- 统一世界（`world.yaml`）把 CA、CL、PE 放进同一份日程；旧 profile 行为不变。入口与写门禁见[统一世界](docs/使用参考/统一世界.md)。
- 核心 `tests/` 共七套（120 + 12 + 41 + 40 + 15 + 31 + 9 项检查）；classlint 另有回归测试（31 个夹具世界）。提交前必须全部通过，不能为了迁就文档而改测试。

- 统一世界作者试写接口（P0，部分交付）：显式 `init --unified` 新建统一世界，提供全文读写、版本冲突保护与离线作者标注审计；入口、状态码与边界见[接口说明](docs/使用参考/接口说明.md)的「作者试写接口」一节。桌面建库接线、前端编辑页、模型建议与实机安装包不在此内核接口范围内。
改代码、生成测试世界、升级协议号和提交要求见[贡献指南](CONTRIBUTING.md)。协作流程见[协作流程](docs/使用参考/协作流程.md)。
