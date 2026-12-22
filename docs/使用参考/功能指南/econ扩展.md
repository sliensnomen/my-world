# econ 数值扩展：使用与维护

> 对应[功能底账](../功能底账/econ扩展.md)。econ 只增加三条数值检查，不是经济模拟器；它的协议仍是草案。

## 使用教程

### 1. 显式启用扩展

```bash
python3 canonlint.py ~/worlds/grey-harbor --pack econ
```

`--pack econ`（启用数值扩展）让 CA601–CA603 参与审计，并允许卡片使用 `figures`（数值表）字段。不加这个开关，扩展不会运行，`figures` 也会被普通字段检查当成未定义字段。

导出和本机接口要单独带同一个开关：

```bash
python3 canonlint.py export ~/worlds/grey-harbor --pack econ --out world.json
python3 serve.py ~/worlds/grey-harbor --port 8000 --pack econ
```

### 2. 给卡片填数字

在卡片 frontmatter（卡头字段）中加入：

```yaml
figures:
  population: {value: 50000, unit: persons}
  garrison: {value: 400, unit: personnel}
  military_size: {value: 500, unit: personnel}
```

每项都必须有 `value`（数值）和 `unit`（单位）。数值必须是有限的非负数字；负数、布尔值、无穷大和不是数字的写法会触发 CA601。单位是非空自由文本，例如 `persons`（人数）或 `kg_grain/day`（每日粮食千克数），工具不会自动换算单位。

上例对应五万人口、四百驻军和五百常备军，不会越过现行比例边界。完整卡片的其他必填字段仍按普通契约填写。

### 3. 理解供养比例警告

把数字改成：

```yaml
figures:
  population: {value: 10000, unit: persons}
  military_size: {value: 1000, unit: personnel}
```

一万人口对应一千常备军，比例为 10%，超过当前 2% 的启发式上界，因此 CA602 会给出 `warning`（警告）。这不是数学上证明世界不可能，而是提醒作者：这里的供养结构需要解释。

如果设定确实有理由，把 `justification`（偏差理由）写在越界的那一项里：

```yaml
figures:
  population: {value: 10000, unit: persons}
  military_size:
    value: 1000
    unit: personnel
    justification: "雇佣军由海外贸易收入供养，不依赖本地农业剩余"
```

有理由后 CA602 不再报警。这是作者显式解释偏差，不是工具把异常悄悄忽略。

### 4. 检查食物缺口

先在世界根目录新建 `econ.yaml`（数值扩展配置）：

```yaml
params:
  food_per_person_day:
    value: 0.6
    unit: kg_grain/person/day
```

再在相关卡片的 `figures`（数值表）中填写人口、供给和可选进口：

```yaml
figures:
  population: {value: 1000, unit: persons}
  grain_supply: {value: 500, unit: kg_grain/day}
  grain_import: {value: 50, unit: kg_grain/day}
```

CA603 按下面的公式计算：

```text
需求 = population × food_per_person_day
可用 = grain_supply + grain_import
缺口 = 需求 - 可用
```

这个例子的需求是 600，可用是 550，因此会警告缺 50。不写 `grain_import`（粮食进口）时按 0 参与计算；人口或 `grain_supply`（粮食供给）缺失时跳过比较，不替作者猜数字。没有 `econ.yaml` 时，CA603 整体不运行。

`population`、`grain_supply` 或 `grain_import` 中任意一项带有非空 `justification`（偏差理由），都可以解释并放行食物缺口。推导结果只出现在报告里，不会写回卡片。

可以直接运行仓库里的食物示例：

```bash
python3 canonlint.py tests/world-econ-food --pack econ
```

它会报告两条食物缺口警告，汇总为 `6 个条目 | 0 错误 | 2 警告`。加 `--strict`（严格模式）后，警告会让退出码变为 1。

### 5. 三条规则分别负责什么

| 规则 | 检查内容 | 常见处理 |
|---|---|---|
| CA601 | 数值表形状、有限非负数字、非空单位 | 修字段或数字 |
| CA602 | 常备军／人口、驻军／人口的启发式上界 | 调整设定，或给越界项写理由 |
| CA603 | 食物配置形状，以及人口、口粮、供给和进口的缺口 | 修配置、补供给／进口，或写明理由 |

配置坏和食物不够不是同一级别：`econ.yaml` 解析失败、缺参数或参数形状错误会给 CA603 `error`（错误）；正常配置下算出缺口是 `warning`（警告）。

### 6. 不要过度解读结果

- 没有数字时，相应比较通常跳过；“没有报警”不等于供养链完整。
- 单位只要求非空，工具不会证明 `kg`（千克）和 `ton`（吨）能否直接相加。填数时必须统一口径。
- 比例上界是用于发现明显结构裂缝的启发式，不是普适历史规律。
- 这三条规则不模拟价格、市场、生产函数、库存变化或长期经济演化。

## 维护指南

### 改动入口

| 要改什么 | 主要位置 | 证据放在哪里 |
|---|---|---|
| CA601／CA602 数值形状和参数表 | `econ.py` 的 `check_entry`（逐条检查） | `tests/run_tests.py` 的数值正反例 |
| CA603 食物配置和缺口 | `econ.py` 的 `check_world`（世界检查） | `tests/make_econ_food.py`、食物链意图断言 |
| 扩展注册、字段注入和级别 | `judges/econ_pack.py`、`judges/registry.py` | 注册面、重复选择和遮蔽条目检查 |
| CLI、导出和接口加载 | `canonlint.py`、`serve.py` | `tests/run_tests.py`、`tests/test_serve.py` |
| 字段契约和规则说明 | `world.schema.json`、`PROTOCOL-ECON.md` | `tests/test_schema.py`、`tests/test_docs.py` |

### 必须保住的边界

1. **默认关闭。** 核心审计不能未经作者选择就产生 econ 发现；启用后，`figures` 才进入合法字段集。
2. **缺数据不伪造问题。** 比较所需的数字缺失时按规则跳过；坏的 `grain_import` 交给 CA601，不能再被 CA603 当成 0 算出假缺口。
3. **配置错误与设定偏差分开。** 配置文件无法信任时报错误；正常配置下的供养越界和食物缺口按警告处理。
4. **理由必须显式。** `justification` 是作者留下的设定资产，不是隐藏警告的全局开关。它必须是**非空字符串**：写成 `true`、数字、列表、映射或空白串会报 CA601（协议 2.0 / econ v0.4），而且这样的理由不认作原因——既不能压掉越界告警，也不会再叠一条越界。
5. **推导不写回。** 食物需求和缺口只进报告，不能自动修改作者卡片。
6. **CLI、导出、接口同源。** 三条路径必须使用同一个扩展加载入口和字段口径。

### 改参数或规则

食物链测试世界由 `tests/make_econ_food.py`（食物链夹具生成器）维护，先改生成器再重新生成。改判 CA601–CA603、调参数上界或改变理由放行方式都属于协议变更，要同步 `PROTOCOL_VERSION`（核心协议版本）、`PROTOCOL-ECON.md`、规则表、快照与相关文档。草案身份不能因为实现已经存在就被删掉。

### 验证

```bash
python3 tests/run_tests.py
python3 tests/test_schema.py
python3 tests/test_serve.py
python3 tests/test_docs.py
```

完整字段、参数和公式见[econ 协议草案](../../../PROTOCOL-ECON.md)；提交前的完整回归要求见[贡献指南](../../../CONTRIBUTING.md)。
