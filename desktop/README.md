# My World 桌面应用（Tauri 2）

把 `serve.py` 作为本机 sidecar 起起来，第一屏是世界库（最近世界、建卡、新建世界），
世界在新窗口里打开。详细方向与打包取舍见
[docs/设计路线/应用化与界面规划.md](../docs/设计路线/应用化与界面规划.md)。

## 写下第一个人物

在世界库新建世界或创建「雾海纪事」独立副本。选存放目录，输入一个尚不存在的文件夹名。示例包含沈灯与江潮的两份证词。打开「设定检查」，点北港或王都回到原文。修改引文后，重新选取文字并点底部已有的标注来更新它。

人物只需称呼。用 Ctrl / ⌘ + S 保存，等到显示「已保存」。分屏可在旁边打开背景。只有保存过的人物可以作为地点标注主体。同名人物靠标识后缀区分。遇到版本变化，先复制本地稿，再重载并手动整理。断线时保持窗口打开，恢复后先核对磁盘。服务已换库时需要先复制草稿再重新打开。

仅运行网页时，在仓库根目录使用装有 PyYAML 的 Python。路径必须尚不存在。

```bash
python3 canonlint.py init --unified --name 雾海纪事 "./雾海 试写"
python3 serve.py "./雾海 试写" --host 127.0.0.1 --port 8000 --writable
```

访问 [作者工作台](http://127.0.0.1:8000/web/author/index.html)。左下角「旧版工具」保留原来的九个视图和关系图入口。只读运行时省略 `--writable`。右上「•••」能预览和下载反馈，不自动上传。模型建议保持关闭。

## 目录

- `src/main.rs`：壳逻辑——世界校验、便携/开发运行时解析、起停 sidecar（`--host 127.0.0.1 --port 17800... --writable --quiet`）、最近世界（app config 的 `worlds.json`）、`--self-test-world` 无界面烟测。
- `ui/index.html`：世界库界面（无构建链，`window.__TAURI__` + dialog 插件）。
- `capabilities/default.json`：世界库窗口——核心权限 + dialog。
- `capabilities/world.json`：世界窗口——只有核心权限，没有原生对话框。
- `scripts/prepare_runtime.py`：生成 `runtime/`（python-build-standalone 便携 CPython 3.12 + `app/` 源码 + `site-packages` 里的 pyyaml）。
- `icons/`：占位图标。

## 开发运行

```bash
cd desktop
cargo run
```

开发时壳会在可执行文件向上几层找仓库根的 `serve.py`；如果 `python3` 缺 `pyyaml`，指定：

```bash
CANONLINT_PYTHON=/usr/bin/python3 cargo run
```

本地验证（改动壳之后跑）：

```bash
cargo fmt -- --check
cargo clippy -- -D warnings
cargo test
```

无界面自检（起 sidecar → GET `/api/health` → 杀进程）：

```bash
CANONLINT_PYTHON=/usr/bin/python3 cargo run -- --self-test-world tests/world-arrakis
```

## 打包

```bash
# 1) 生成便携运行时（Linux 示例；跨平台脚本按本机平台选资产）
/usr/bin/python3 scripts/prepare_runtime.py

# 2) 用 Tauri CLI 打包（也可直接 cargo build --release）
npx @tauri-apps/cli@2.13.1 build --bundles deb
# 产物：target/release/bundle/deb/
```

壳会优先用 `CANONLINT_DESKTOP_RUNTIME`，其次资源目录的 `runtime/`，最后才退回仓库目录的开发运行时。
`desktop/runtime/`、`desktop/target/`、`desktop/.cache/` 是生成物，不入库。本机 2026-12-18 实测：
`desktop/runtime` 约 75 MB（磁盘），`.deb` 约 48 MiB，release 二进制约 12 MB；无显示会话下用
`--self-test-world` 验证了开发运行时与打包运行时各一次。

## 端口

世界服务固定用 `127.0.0.1:17800–17819` 里第一个能绑的端口（探测时开 `SO_REUSEADDR`，
所以刚停掉的世界不会因为 `TIME_WAIT` 把端口挤走）。端口一漂移就是新 origin，主题和标签状态会丢，
所以区间占满时直接报错，不退到随机端口。

## 已知边界

- 没做自动更新/签名/公证；Windows/macOS 运行时资产需要在对应平台运行 `prepare_runtime.py` 后再打包。
- 一次打开一个世界。请先保存并关闭当前世界，再切换。最近列表仍使用旧应用标识与配置。
- 没有 GUI 的机器上只能跑 `--self-test-world` 与 `cargo test`，世界窗口需要桌面会话。
- 世界窗口每次关闭都询问是否舍弃并关闭。取消可返回保存。未保存稿只在内存里，无法抵抗崩溃、强退或断电。
- CSP 仍是 `null`：两份网页都用内联脚本与样式，收紧 CSP 需要在有显示会话的机器上验证不会把页面打坏。
- 桌面壳没有进 CI（runner 需要 webkit2gtk 等系统依赖）；改动后按上面的本地验证命令跑。
- `prepare_runtime.py` 默认取 python-build-standalone 的 latest；正式打包请用 `--pbs-tag` 固定发行、
  `--sha256` 校验下载资产（不给 `--sha256` 时脚本会打印实际哈希，但不做校验）。

My World 新建调用 `init --unified --name 名称 目标目录`，同名目录拒绝覆盖，旧库不会自动迁移。

## Windows 和 macOS 候选构建

在各自原生机器上使用 Python 3.12 或更高版本、Node.js、Rust 和 Tauri 2 系统依赖。Windows x64 使用 MSVC、WebView2 与 NSIS，macOS 使用 Xcode 工具链，按原生 arm64 或 x86_64 分开构建。先从 python-build-standalone 发行清单核对 CPython 3.12 对应架构的 install_only_stripped 资产摘要。以下脚本在 desktop 目录运行，参数替换为已核实的标签和摘要。

```bash
python3 scripts/candidate.py --pbs-tag TAG --sha256 SHA256
```

脚本调用原运行时准备流程，检查随包文件和临时世界，运行 Rust 测试与桌面自检，使用 Tauri CLI 生成 Windows 的 `target/release/bundle/nsis/*.exe` 或 macOS 的 `target/release/bundle/dmg/*.dmg`，输出版本、架构和摘要并写入旁边的 `.sha256`。不自动发布。打包机不要配置组织者模型凭据。当前资源清单未包含推演模块。应用标识仍为 `dev.canonlint.desktop`。

**发布前尚需在两个平台分别完成**：记录实际包名、架构、签名和公证状态。在没有开发环境的干净账户中断网安装，冷启动，创建中文空格目录，保存后完全退出，检查服务退出，离线重开并逐字核对。测试冲突、原生取消关窗和反馈文件实际下载。再核对升级可读最近列表、卸载保留世界。系统拦截时记录原因，不关闭保护。未通过前只演示独立副本。

## 本次验收记录

基线为 #103 的 `96c58b4`（包含 #102 的 `17b63f1`），集成 #104 的 `3386a33`。任务书和共识来自 #105 的 `8b65a4e`。四个 PR 开工时均未合并。原分支没有改动。详见[本地命令输出摘要](evidence/linux-x64.txt)。

以下命令在仓库根执行，浏览器脚本会新建临时目录并更新截图。可用 `CHROMIUM` 指定浏览器路径。

```bash
python3 tools/check.py full
npm install --prefix /tmp/mw-tools playwright-core@1.66.1
NODE_PATH=/tmp/mw-tools/node_modules node tools/browser/author.cjs
cd desktop
cargo fmt -- --check
cargo test --locked
cargo clippy --locked -- -D warnings
cargo build --locked
python3 scripts/candidate.py --verify-only runtime
```

最后一步需要先准备运行时。此次使用 Linux x86_64 的便携 Python 3.12.16 和本机缓存，未验证下载来源摘要。Rust 调试构建通过。记录中的 SHA-256 只对应调试可执行文件。Windows 和 macOS 未构建，无可发放的签名安装包。完整回归在契约提交后的集成工作树执行，20 个脚本全部通过，无跳过，后续页面与文档调整又分别回跑了 HTTP、浏览器和文档检查。

| 用例 | 实际观察与边界 |
|---|---|
| F01 / F06 | 人物空正文重启后可读，长文含缩进、末尾空格和 emoji 回读相等。OC03 新增 BOM、CRLF、标题、标注、正文分区字节对照与本地选段测试。 |
| F02 / F03 | 两个真实浏览器页面先后保存，第二页看到两版，重载后与第一页一致。拦住真实服务响应再输入并切卡，返回原卡仍是未保存的新稿。 |
| F04 | 重启服务，第二库复用原端口和卡片 ID，旧窗口写入被拒，磁盘仍是原文。 |
| F05 | 两份来源标注同一人物、冬至夜、北港和王都，得到一对，点击返回选区。换人、换时、重复及缺失引文由统一世界回归覆盖。 |
| F07 | 只读禁编辑，损坏卡显示路径，旧库回旧页且未创建清单。Chromium 断开服务后保存失败，取消关闭保稿，恢复连接后先读磁盘。 |
| F08 / F09 | 浏览器无建议请求。建议去重和无效引文只测本地测试服务。反馈默认未体验，下载文件逐字段对照内核白名单。独立示例保留 AI 辅助标记，使用两位人物的证词，规则错误和标注问题均为零。 |
| F10 | Linux Chromium 159.0.8154.112，1400×880 分屏、390×780 深色和 125% / 150% 等效视口。合成输入法组合事件没有提交。仍需真实中文输入法与系统缩放。 |

Linux 原生世界库使用独立配置启动。另在测试副本中用临时脚本调用真实建库、开窗、关闭命令并输入未保存文字，取消原生对话框后内容保留，原文件没有试写文字。该测试不覆盖手动目录选择、正常退出后进程回收或目标系统安装。

[世界库](../.shots/studio-library.png) · [最近世界](../.shots/studio-recent.png) · [首页](../.shots/studio-home.png) · [分屏](../.shots/studio-split.png) · [地点检查](../.shots/studio-audit.png) · [版本冲突](../.shots/studio-conflict.png) · [重载](../.shots/studio-recovered.png) · [暗色窄窗](../.shots/studio-dark.png) · [原生确认](../.shots/studio-close.png) · [取消后保稿](../.shots/studio-retained.png)
