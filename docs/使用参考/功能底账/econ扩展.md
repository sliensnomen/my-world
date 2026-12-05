# econ 数值扩展

**状态：现行可选扩展，协议仍为草案**

**一句话：**在普通审计之上增加三条数值检查，验证数字形状、军队供养比例和粮食缺口。

## 它能解决什么问题

普通结构审计知道一张卡字段合法，却不知道「人口为零却有军队」「粮食供给不足以养活人口」这类数值问题。econ（数值扩展）让作者显式填入少量数字，再按已实现规则报告异常。

它默认关闭，只有写明 `--pack econ`（启用数值扩展）才会运行。

## 使用入口和一个最小例子

```bash
python3 canonlint.py ~/worlds/grey-harbor --pack econ
python3 canonlint.py export ~/worlds/grey-harbor --pack econ --out world.json
python3 serve.py ~/worlds/grey-harbor --pack econ
```

第一条运行审计，第二条导出包含扩展发现的世界数据，第三条让接口与网页使用同一个扩展包。

## 正式支持的范围

| 规则 | 现在检查什么 |
|---|---|
| CA601（数值形状） | `figures`（数值表）必须是映射；每项要有 `value`（数值）与非空 `unit`（单位）；数值必须有限且不能为负。 |
| CA602（参数表边界） | 对 `military_size`（常备军规模）、`garrison`（驻军规模）与 `population`（人口）的比例做上限检查；越过启发式边界且没有 `justification`（偏差理由）时警告。 |
| CA603（食物缺口） | 世界根存在 `econ.yaml`（数值扩展配置）时，按 `food_per_person_day`（每人每日口粮）计算需求，对照 `grain_supply`（粮食供给）与 `grain_import`（粮食进口）；不足且没有理由时警告。 |

食物检查只报告，不把推导值写回卡片。

## 怎样理解结果

- CA601 的 `error`（错误）说明数字本身或字段形状不合法。
- CA602 与 CA603 的 `warning`（警告）表示超过已实现的启发式边界，不证明这个虚构世界必然不可能。
- `justification`（偏差理由）允许作者解释异常；它是显式放行，不是工具静默忽略。
- 没有相关数字时，相应比较通常跳过；「没有报警」不等于已经证明供养链完整。

## 现在明确做不到的事

- 默认不启用；没有 `--pack econ`（启用数值扩展），这三条规则不会运行。
- 只有三条检查，**不是完整经济模拟器**，不模拟价格、市场、生产函数或长期经济演化。
- `unit`（单位）目前是非空自由文本；工具不会自动做单位换算或量纲证明。
- 缺少人口、供给或参数时会跳过相应比较，不会替作者猜数字。
- 食物链只算人口、口粮比例、供给和进口，不覆盖全部农业、贸易与储备过程。
- econ 的协议文档仍是草案，不能把这些启发式边界说成普适现实规律。

## 维护地图

| 要改什么 | 主要代码 | 现有测试证据 |
|---|---|---|
| 三条数值检查与参数表 | `econ.py` | `tests/run_tests.py`、`tests/make_econ_food.py` |
| 扩展包注册与命令加载 | `judges/econ_pack.py`、`judges/registry.py`、`canonlint.py` | `tests/run_tests.py`、`tests/test_serve.py` |
| 数值字段与契约 | `world.schema.json`、`PROTOCOL-ECON.md` | `tests/test_schema.py`、`tests/test_docs.py` |

食物链夹具由 `tests/make_econ_food.py`（食物链夹具生成器）维护。改判 CA601–CA603 仍属于协议变更。

## 文档入口

- 完整使用与维护：[econ 数值扩展指南](../功能指南/econ扩展.md)。
- 字段、参数和公式：[econ 协议草案](../../../PROTOCOL-ECON.md)。
- 普通审计与退出码：[结构审计与影响分析](结构审计与影响分析.md)。
- 前端数据：[数据出口与网页](数据出口与网页.md)。
