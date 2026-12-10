# 灰港（示例世界）

一个只够跑通「写卡 → 审计 → 网页版本管理」的小世界：一条港口、一个修灯人、一枚潮汐灯，外加四笔按时间排好的事件。

## 先看它长什么样

在仓库根目录运行：

```bash
python3 serve.py examples/grey-harbor --writable
```

打开：

```text
http://127.0.0.1:8000/web/index.html#git
```

「版本」页里已经有一处**未提交改动**，可以直接勾选、写提交说明、点「提交选中」；提交后顶部会从「1 处未提交」变成「干净」，历史里多一条记录。想试分支，就在干净状态下输入 `feat/chapter-2`，点「建分支并切过去」。

## 里面有什么

| 文件 | 是什么 |
|---|---|
| `entries/locations/grey-harbor.md` | 灰港，靠潮汐灯指路的港口 |
| `entries/characters/lin-wan.md` | 林晚，修灯人 |
| `entries/factions/tide-office.md` | 港务局，管航道和灯 |
| `entries/items/tide-lamp.md` | 第七盏潮汐灯 |
| `entries/events/ev-tide-*.md` | 铸灯 → 交给林晚 → 运到航道 → 换灯芯，四笔事件 |

## Git 初始化

工作区里的这份已经是一个小 Git 仓库，初始提交是「灰港示例：初始世界」，并且留了一处未提交改动给你试提交。它没有 remote，也不会 push；所有操作都只发生在本地。

如果你是从仓库 clone 下来的，`examples/grey-harbor` 不会带 `.git`（嵌套仓库不入父仓库），先按下面重建：

如果重建一份：

```bash
cd examples/grey-harbor
git init
git add -A
git commit -m "灰港示例：初始世界"
```

## 审计

```bash
python3 canonlint.py examples/grey-harbor
```

当前是 8 个条目、0 错误、0 警告；它故意做得很小，方便你改坏一张卡再看诊断。
