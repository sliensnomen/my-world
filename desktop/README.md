# canonlint 桌面壳（Tauri 2）

把 `serve.py` 作为本机 sidecar 起起来，第一屏是世界库（最近世界、建卡、新建世界），
世界在新窗口里打开。详细方向与打包取舍见
[docs/设计路线/应用化与界面规划.md](../docs/设计路线/应用化与界面规划.md)。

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
# 产物：target/release/bundle/deb/canonlint_0.1.0_amd64.deb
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
- 世界库只做最近世界、打开目录与新建（调 `canonlint init`）；一次只开一个世界，切换会先停旧 sidecar。
- 没有 GUI 的机器上只能跑 `--self-test-world` 与 `cargo test`，世界窗口需要桌面会话。
- **关世界窗口不会弹「未保存」确认**：壳直接关窗并停服务，编辑器里没保存的内容会丢。
  正确做法要跨源（`http://127.0.0.1`）向网页要一次确认，需要给远程 origin 加能力并在真实窗口上验证；目前请先保存再关窗或切世界。
- CSP 仍是 `null`：两份网页都用内联脚本与样式，收紧 CSP 需要在有显示会话的机器上验证不会把页面打坏。
- 桌面壳没有进 CI（runner 需要 webkit2gtk 等系统依赖）；改动后按上面的本地验证命令跑。
- `prepare_runtime.py` 默认取 python-build-standalone 的 latest；正式打包请用 `--pbs-tag` 固定发行、
  `--sha256` 校验下载资产（不给 `--sha256` 时脚本会打印实际哈希，但不做校验）。

My World 新建调用 `init --unified --name 名称 目标目录`，同名目录拒绝覆盖，旧库不会自动迁移。
