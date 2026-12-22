fn main() {
    // 让 clean checkout 也能过 cargo check：运行时由 scripts/prepare_runtime.py 生成；
    // 这里只保证资源目录存在，避免 tauri-build 在打包资源 glob 上炸。
    if let Ok(dir) = std::env::var("CARGO_MANIFEST_DIR") {
        let runtime = std::path::Path::new(&dir).join("runtime");
        if !runtime.exists() {
            let _ = std::fs::create_dir_all(&runtime);
            let _ = std::fs::write(
                runtime.join("README.txt"),
                "此目录由 scripts/prepare_runtime.py 生成（便携 Python + 应用源码 + pyyaml）。\n",
            );
        }
    }
    tauri_build::build()
}
