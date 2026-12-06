# Task 3 报告：统一端点账本、同刻 CA703/CA714 与协议 1.35

## 1. RED 证据

在 `tests/run_tests.py` 中加入 `check_endpoint_boundaries_and_ca703_are_order_independent()` 后，旧实现产生以下失败：

```python
[('second-transform', 0, '\n5 个条目 | 0 错误 | 0 警告\n', ''),
 ('result-reborn', 1,
  '[CA717] error   entries/events/b1.md: 腿类型不匹配：`birth` 的 object `b` 是 item，该位置只收 character...\n'
  '[CA721] warning entries/items/c.md: 实体卡未被任何事件引用...\n\n5 个条目 | 1 错误 | 1 警告\n', ''),
 ('shared-result', 0, '\n5 个条目 | 0 错误 | 0 警告\n', ''),
 ('self-transform', 0,
  '[CA721] warning entries/items/b.md: 实体卡未被任何事件引用...\n'
  '[CA721] warning entries/items/c.md: 实体卡未被任何事件引用...\n\n4 个条目 | 0 错误 | 2 警告\n', ''),
 ('id-permutation', [],
  [('CA703', 'warning',
    "交出者不是持有人：本笔 transfer 声称从 `x` 交出 `gem`，但该笔之前 `gem` 的持有证据是 ['z']...")])]
```

说明：

- `second-transform`（a→b 后又 a→c）：旧实现未把 object `a` 的两次 transform 终结识别为 CA714。
- `result-reborn`（a→b 后又 birth b）：旧实现只报 CA717/CA721，未报 CA714「result 已存在/重复开始」。
- `shared-result`（a→b 与 c→b）：旧实现未报 CA714「result 撞车」。
- `self-transform`（a→a）：旧实现未报 CA714「object/result 交集」。
- `id-permutation`：同刻两笔 transfer（aa:x→y, bb:y→z）按 id 序处理时，旧实现把同批另一笔的 `to` 当历史，导致改名后警告对象与数量不同（aa/bb 顺序无警告，zz/bb 顺序报出一条 CA703）。

## 2. 实现

### 2.1 `ledger.py`：统一端点事实源

新增：

```python
@dataclass(frozen=True)
class Endpoint:
    kind: str
    obj: str
    when_sort: float
    event_id: str
    event_rel: str


def endpoint_boundaries(index):
    ...
```

`endpoint_boundaries()` 遍历 `ordered_events()`，把 birth/create 产出 `start`、death/destroy 产出 `end`、transform 对 object 产出 `end`、对 result 产出 `start`。同一事件内用 `dict.fromkeys()` 去重；序列仍按 `(when_sort, id)` 排序，同刻事件不额外排序。

`existence_windows()` 改为只折叠 `endpoint_boundaries()` 返回的序列：

```python
def existence_windows(index):
    windows = {}
    for ep in endpoint_boundaries(index):
        w = windows.setdefault(ep.obj, [None, None])
        if ep.kind == "start":
            w[0] = ep.when_sort if w[0] is None else min(w[0], ep.when_sort)
        else:
            w[1] = ep.when_sort if w[1] is None else min(w[1], ep.when_sort)
    return {k: (w[0], w[1]) for k, w in windows.items()}
```

语义保持：同一端点多次出现仍取最早，缺 `when_sort` 的事件不进 `ordered_events()`，自然不产生边界。

### 2.2 `judges/ca/ledger.py`：CA714 消费统一端点序列

`check_ca714()` 现在：

1. 先调用 `event_ledger.endpoint_boundaries(index)` 得到统一端点序列。
2. 按 `event_id` 分组遍历端点。
3. 对 transform 事件：
   - 检查 object 与 result 交集（自转化）。
   - 对 object 端点：若已有同客体的 `end` 端点严格早于本次 when_sort，报「已销毁的客体又被 transform」。
   - 对 result 端点：若已有同客体的 `start`/`end` 端点早于或等于本次 when_sort，报「result 早已存在」/「result 已经终结」。
   - 交集中的 id 跳过个体端点检查，避免同一笔事件重复报错。
4. 对 birth/create/death/destroy 事件：沿用原有「重复端点」「先死后生」判定，但信息来源改为同一 Endpoint 序列。

### 2.3 `judges/ca/ledger.py`：CA703 同刻分组

`check_ca703()` 现在：

1. 先收集 canon `owns` 断言与 `birth`/`create` 创建的客体集合（与旧实现一致）。
2. 把所有 `transfer`/`grant` 事件按 `(object, when_sort)` 分批次。
3. 对每个批次：
   - `first_handover = obj in created and obj not in handed_over`：创建时间严格更早且此前无转手批次才豁免。
   - `current = holder_sets.get(obj, set())`：只含 canon owns 断言或更早批次的落点，不包含同批其他事件的 `to`。
   - 非豁免时逐笔检查 `from` 是否命中 `current`。
   - 批次落点不一致时保留全部候选受方的并集作为新的 `holder_sets[obj]`，不按 id 选一笔。

### 2.4 协议与文档升级到 1.35

- `canonlint.py`：`PROTOCOL_VERSION = "1.35"`。
- `PROTOCOL.md`：
  - 顶部版本引用改为 1.35。
  - §6.5 JSON schema 样例 `protocol_version` 改为 `"1.35"`。
  - CA703 规则描述追加同刻批次处理口径；CA714 规则描述追加 object/result 交集与同刻端点不排序。
- `docs/设计路线/协议修订史.md`：新增 v1.35 修订记录第 58/59 条，覆盖 `endpoint_boundaries` 与 CA703 同刻分组。
- `docs/使用参考/给前端的说明.md`：样例 JSON 的 `protocol_version` 改为 `"1.35"`（两处）。
- `docs/使用参考/术语表.md`、`docs/使用参考/判定规则总表.md`、`docs/README.md`：当前版本/日期同步。
- `tests/make_econ_food.py`、`tests/run_tests.py` 注释中的协议版本同步为 1.35。
- `README.md`、`CONTRIBUTING.md`：因新增一条回归检查，测试项数从 114 改为 115。

## 3. 快照审查

执行：

```bash
python3 tests/run_tests.py --update
git diff tests/snapshots
```

结果：`tests/snapshots/` 没有任何内容变更（`git diff tests/snapshots` 为空）。

原因：现有夹具世界没有触发新 CA714/CA703 语义的场景：

- 全库唯一的 transform 是 `world-westeros/ev-ice-reforged`（ice-sword → oathkeeper + widows-wail），属正常一次 transform，无重复/撞车/自转化。
- 全库所有 `transfer`/`grant` 事件的 `(object, when_sort)` 组合均唯一，没有同刻批次需要合并。

因此快照仅被 `--update` 重新写入（时间戳更新），内容不变。新增的语义覆盖完全由 `check_endpoint_boundaries_and_ca703_are_order_independent()` 这个意图断言守卫。

## 4. 测试命令与结果

```bash
# 1. 主夹具 + 意图断言
python3 tests/run_tests.py
# 115 项检查 | 全部通过

# 2. classlint 回归
python3 classlint/tests/run_tests.py
# 31 个夹具世界 | 全部通过

# 3. spine 契约与迁移
python3 spine/tests/run_tests.py
# 5 项检查 | 全部通过

# 4. 存储层
python3 tests/test_store.py
# 33 项检查 | 全部通过

# 5. HTTP 服务层
python3 tests/test_serve.py
# 33 项检查 | 33 通过 | 全部通过

# 6. 文档一致性
python3 tests/test_docs.py
# 15 项检查 | 全部通过

# 7. schema 契约
python3 tests/test_schema.py
# 12 项检查 | 全部通过
```

## 5. 提交

提交命令：

```bash
git add ledger.py judges/ca/ledger.py canonlint.py PROTOCOL.md \
    docs/设计路线/协议修订史.md docs/使用参考/给前端的说明.md \
    docs/使用参考/术语表.md docs/使用参考/判定规则总表.md \
    docs/README.md README.md CONTRIBUTING.md \
    tests/run_tests.py tests/make_econ_food.py \
    .superpowers/sdd/2026-12-05-unified-world/task-3-report.md
git commit -m "统一事件端点账本并消除同刻 id 序判定"
```

提交哈希：以最终 `git log` / 本次交付消息为准。

## 6. 最终 git status

```
 M CONTRIBUTING.md
 M PROTOCOL.md
 M README.md
 M canonlint.py
 M docs/README.md
 M docs/使用参考/判定规则总表.md
 M docs/使用参考/术语表.md
 M docs/使用参考/给前端的说明.md
 M docs/设计路线/协议修订史.md
 M judges/ca/ledger.py
 M ledger.py
 M tests/make_econ_food.py
 M tests/run_tests.py
?? .superpowers/sdd/2026-12-05-unified-world/task-3-report.md
```

（提交后上述改动全部进入一次 commit，状态转为干净。）

## 7. 顾虑

1. **CA703 同刻批次豁免口径**：当前实现把整批 `(object, when_sort)` 共享一次 `first_handover` 豁免。若作者本意是「同刻多笔中只有第一笔可豁免」，由于同刻没有定义「第一笔」，按整批豁免是唯一能消除 id 序影响的处理；但这也意味着一次 create 后的首个同刻批里，所有 act 的 `from` 都不被查。这与「创建必须严格更早才豁免」一致，也在探测中得到了稳定结果。
2. **无源之财的发射次数**：当前对同批多个 act 仍逐 act 检查 `obj not in created and obj not in holder_sets`。由于同批内 `holder_sets` 在批次结束后才更新，若第一笔无源，同批其他 act 也会报「无源之财」。现有夹具没有这种场景；若后续认为应每批次只报一次，可改为批次级去重。
3. **快照零变更**：虽然 `--update` 后快照内容未变，但这恰恰说明现有 dogfood 世界没有触发新语义；新增探测测试已把四种 transform 边界与 id 置换差异钉死。
4. **CA714 自转化的额外报错**：自转化 `a→a` 现在只报一条「object 与 result 交集」error。实现中对交集中的 id 跳过了个体端点检查，避免在同一笔事件上叠加「result 早已存在」「result 已经终结」等噪音。
