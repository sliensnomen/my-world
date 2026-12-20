# canonlint 桌面壳（Tauri 2）

把 `serve.py` 作为本机 sidecar 起起来，第一屏是世界库（最近世界、建卡、新建世界），
世界在新窗口里打开。详细方向与打包取舍见
[docs/设计路线/应用化与界面规划.md](../docs/设计路线/应用化与界面规划.md)。

## 目录

- `src/main.rs`：壳逻辑——世界校验、便携/开发运行时解析、起停 sidecar（`--host 127.0.0.1 --port 17800... --writable --quiet`）、最近世界（app config 的 `worlds.json`）、`--self-test-world` 无界面烟测。
- `ui/index.html`：世界库界面（无构建链，`window.__TAURI__` + dialog 插件）。
- `capabilities/default.json`：只放行核心权限与 dialog。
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

## 已知边界

- 没做自动更新/签名/公证；Windows/macOS 运行时资产需要在对应平台运行 `prepare_runtime.py` 后再打包。
- 世界库只做最近世界、打开目录与新建（调 `canonlint init`）；一次只开一个世界，切换会先停旧 sidecar。
- 没有 GUI 的机器上只能跑 `--self-test-world` 与 `cargo test`，世界窗口需要桌面会话。
