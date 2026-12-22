# 写路径收口设计：写完即审、红则回滚下沉到存储层

> 状态：现行。已实施（#77、#70）；后续新增写命令必须走 `commit_write`，改判红口径时同步本文。
>
> 一句话：**写盘只留一个入口，判红只用一种口径，命令行（CLI）与网页（HTTP）拿到同一份结果。**
>
> 对应 issue：#77（写路径下沉）、#70（`link` 裸写）。不改判定语义、不改协议号。

## 0. 这份设计要解决什么

作者在命令行里连一条自指的边：

```
canonlint link jia jia --kind resource
已连线: jia --resource--> jia
记得跑 canonlint 检查这条边是否合法（层级方向/环/状态）
```

命令以退出码 0 落盘。同一个改动从网页走 `POST /api/entry`，会被写后审计拦下、回滚、返回 422。**同一份数据、同一次改动，两条路径给出相反的结论**，而且命令行自己写出的边要靠它自己提示的那句「记得跑 canonlint」去补审。

四条写路径今天的能力（实测自当前代码）：

| 路径 | 写完即审 | 判红口径 | 红则回滚 | 回滚前查外部改动 |
|---|---|---|---|---|
| CLI `canonlint new` / `event` | 是 | 只看新卡自身的 error，无写前基线 | 是 | 否（直接 `unlink()`） |
| CLI `canonlint link` | **否** | — | 否 | — |
| HTTP `POST /api/entry`、`/api/event` | 是 | 写前基线 + 全世界新增 error | 是 | 是（`unlink_if_unchanged`） |
| HTTP `POST /api/status` | 是 | 写前基线 + 全世界新增 error | 是 | 是（`restore_if_unchanged`） |

统一世界（仓库根有 `world.yaml`）的 CLI 与 HTTP 都走 `unified/write.py`，本来就是写前写后对比，口径一致；本次不动它，另开 issue。

## 1. 统一口径：什么算「红」

取 HTTP 现在的做法，CLI 向它收紧：

1. **写前基线**：写盘前跑一遍全量审计，记下当时所有 `error`（错误级）发现的签名——规则号、级别、条目路径、消息四元组。
2. **写后审计**：写盘后再跑一遍全量审计。
3. **判红**：只拦**不在基线里的新增 error**，范围是整个世界，不只是本次动的那张卡。基线里原有的 error 不算本次写入的账。
4. **审计自己出错**（抛异常）也算红，findings 里写一条「写后自检失败：…」，同样回滚——自检失败不能静默放行。
5. findings 按（条目路径、规则号、消息）排序，保证 CLI 打印与 HTTP 返回的顺序一致。

这条口径顺带消解了 #70 里的纠结（源卡本来就有无关 error 时，连线该不该整笔回滚）：有基线就只拦新增，合法新边不会因为旧错被拒。

## 2. 唯一写入口：`store/write.py` 的 `commit_write`

新增一个函数，四步都在里面：

```python
def commit_write(root: Path, path: Path, data: bytes, *,
                 created: bool, audit=None, entry_id: str | None = None) -> WriteOutcome
```

1. 取基线（`audit` 为 `None` 时跳过）；
2. 原子写盘（新建卡也走原子写，不再用 `path.write_text`）；
3. 写后审计；
4. 红则回滚：新建的卡用 `unlink_if_unchanged` 删，改动过的卡用 `restore_if_unchanged` 还原。

三条写命令 `cmd_new`（建卡）、`cmd_link`（连线）、`set_fields`（改字段）**不再自己写盘**，全部经过它。

**审计怎么进来**：注入，不倒依赖。`audit` 是一个回调（收世界根，返回 findings 列表），由判定层 `canonlint.py` 提供工厂 `write_audit(packs=…, extra_known=…)`；CLI 与 HTTP 各自按自己的入口取规则包（CLI 固定 core-ca，HTTP 跟服务器启动参数），但用同一个工厂。`store/` 因此仍然不认识判定层，`tests/test_store.py` 的「存储层不认识理论」继续成立。`audit=None` 时不审，库调用方的旧行为不变。

## 3. 返回契约：`WriteOutcome`

三条写命令都返回同一个只读数据类，CLI 打印与 HTTP 映射共用这一份结果：

| 字段 | 含义 |
|---|---|
| `kind` | 情形：`ok`（成功）、`noop`（边已存在，没写盘）、`audit_failed`（审计不通过已回滚）、`invalid`（参数非法、写入失败、非法状态迁移）、`exists`（id 已存在）、`not_found`（条目不存在）、`rollback_conflict`（要回滚但文件已被外部改过，没覆盖） |
| `code` | CLI 退出码 |
| `message` | 一句人读的话（成功时就是原来那句「已建卡: …」「已连线: …」） |
| `findings` | 本次写入新增的 error，结构化四元组 |
| `notes` | 成功时的补充提示（整块重排、承重墙连线建议），一行一条 |
| `entry_id` | 条目 id（`cmd_new` 自动起名后才知道的 id 从这里取） |
| `path` | 写下的文件路径 |
| `conflict_path` | 回滚冲突时涉及的文件 |

契约变化与兼容：

- `set_fields` 从 `(退出码, 消息)` 改成 `WriteOutcome`；仓库内调用点（`serve.py`、`tests/test_store.py`、`tests/run_tests.py`）同步更新。
- `cmd_new` 保留 `verify=` 参数与旧语义（外部嵌入方可能依赖），新代码用 `audit=`；两者同时给直接判 `invalid`。`cmd_link` / `set_fields` 只加 `audit=`。
- `cmd_new` 的 `out=` 参数并入 `entry_id` / `path`，调用点同步更新。
- 交互提问（「承重墙条目？」之类）仍留在 `store`；成功消息与 findings 改由调用方打印——`tests/run_tests.py` 已钉住「回滚路径不打印『已建卡』」，这条继续成立。

## 4. 退出码与 HTTP 状态码

| 情形 | CLI 退出码 | HTTP 状态码 |
|---|---|---|
| 成功（新建卡） | 0 | 201 |
| 成功（改字段、连线） | 0 | 200 |
| 审计不通过、已回滚 | 1 | 422 |
| 参数非法、写入失败、非法状态迁移 | 2 | 400 |
| id 已存在 | 1 | 409 |
| 条目不存在 | 1 | 404 |
| 边已存在（不写盘、不审） | 0 | — |
| 回滚冲突（文件被外部改过） | 3 | 409 |

退出码 3 只在写子命令里表示回滚冲突。统一世界的 `canonlint check` 已经用 3 表示另一件事（有规则被 `rules: off` 关闭且没加 `--accept-disabled-rules`）；两者是不同子命令，不冲突，但读退出码的脚本要按子命令区分。

`link` 的 HTTP 对照本次没有（legacy 世界没有连线端点），它的验收靠「同一个 `audit` 回调、同一份 `WriteOutcome`」保证，将来加端点自然同口径。

## 5. 锁与回滚

基线、写入、审计、回滚放在**同一个世界锁事务**里（现有 `_world_lock` 同线程可重入，`cmd_link` / `set_fields` 内部的锁不会自锁）。这样「基线与写入之间」「写入与回滚之间」都没有别人的写入插进来。

`restore_if_unchanged` / `unlink_if_unchanged` 保留作防御：拿不到文件锁的平台（`_open_world_lock` 退化）上仍可能有外部改动，撞上就不覆盖，报 `rollback_conflict`。

代价与取舍：审计期间持有世界锁，并发写入要排队。审计是纯读，不会死锁。

## 6. 两侧接线

**CLI（`canonlint.py`）**

- `new` / `event` / `link` 都传 `audit=write_audit(packs=…)`，不再传 `verify`；
- 删掉 `link` 结尾那句「记得跑 canonlint 检查这条边是否合法（层级方向/环/状态）」——写了就审了；
- `--help` 的 epilog 不再说「人类工作流子命令（不走审计路径）」，改成只读/导出子命令不走审计；
- `_post_write_problems`（只看新卡自身的旧口径）退休。

**HTTP（`serve.py`）**

- `_post_card` / `_post_status` 不再自己取基线、自己审、自己回滚，改成把 `audit` 传进 `store`，拿到 `WriteOutcome` 后按第 4 节的表映射状态码；
- `_error_signatures`（写前基线）与 `_audit` 的调用点相应减少；
- `_post_card` 不再需要把 `cmd_new` 的 stdout 重定向到内存。

**测试同步**：`tests/test_store.py` 的 `ALLOWED_SNIPPETS` 里「层级方向/环/状态」这条要删（那句提示没了）。

## 7. 测试与验收

新增 `tests/test_write_parity.py`：同一个世界、同一次改动，分别从 CLI 入口和 HTTP 处理器走一遍，断言三件事相同——findings 的四元组序列、退出码与状态码按第 4 节的表对应、落盘字节一致。两边规则包固定为 core-ca。

覆盖矩阵：

| 改动 | 用例 |
|---|---|
| 建卡 | 合法卡；新卡自身带 error（写后红） |
| 记流水 | 合法事件卡 |
| 连线 | 自指；双卡成环；层级倒挂；合法边；重复边（不写盘、不审） |
| 改字段 | 合法状态迁移；非法状态迁移 |

新锁要做变异验证：先提交或 `git stash`，把回滚关掉确认测试变红，再用反向的精确编辑还原（不用 `git checkout <文件>` 还原）。

收尾跑七套回归：`tests/run_tests.py`、`tests/test_schema.py`、`tests/test_store.py`、`tests/test_serve.py`、`tests/test_docs.py`、`classlint/tests/run_tests.py`、`tests/test_unified.py`。

## 8. 不改什么

- 不改判定语义、不改协议号、不升 `PROTOCOL_VERSION`；
- 不动 `unified/write.py`（另开 issue 评估是否也走 `commit_write`）；
- 不加 `POST /api/link`，网页不加连线功能；
- `store/` 仍不认识理论：审计是注入的回调。

## 9. 实施顺序

本节已按序执行完毕（六个任务，逐任务红绿测试与提交）。

1. `store/write.py`：`WriteOutcome` 与 `commit_write`，先写会红的测试；
2. 三条写命令改走 `commit_write` 并返回 `WriteOutcome`，同步仓库内调用点；
3. `canonlint.py`：`write_audit` 工厂、三个子命令接线、提示语与 `--help`；
4. `serve.py`：两个写处理器改成映射 `WriteOutcome`；
5. `tests/test_write_parity.py` 与 `tests/test_store.py` 的提示语白名单；
6. 文档：`store/README.md`（写入纪律与公开契约）、`docs/使用参考/第一次读.md`（引用了那句提示的教程输出）、`README.md`（命令说明）、本文状态改「现行」。

## 10. 风险与待确认

- **审计成本**：每次写入跑两遍全量审计。HTTP 已经是这样，CLI 加上后大世界上的 `new` / `link` 会变慢；本次不优化。
- **契约变更**：`set_fields` 的返回值变了，仓库外若有嵌入方需要跟着改。
- **锁窗口变长**：审计在锁内，并发写入排队；单作者使用不受影响。
- **统一世界未并入**：统一世界与 legacy 的判红实现仍是两套（口径相同、代码不同），后续单独收。
