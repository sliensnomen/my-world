#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use socket2::{Domain, Protocol, Socket, Type};
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons};

#[derive(Debug, Serialize, Deserialize, Clone)]
struct RecentWorld {
    path: String,
    name: String,
    last_opened: u64,
}

#[derive(Default)]
struct DesktopState {
    child: Mutex<Option<Child>>,
    port: Mutex<Option<u16>>,
    world_label: Mutex<Option<String>>,
    seq: Mutex<u64>,
    /// 串行化「打开 / 停止世界」，防止并发调用交错留下孤儿 sidecar。
    opening: Mutex<()>,
}

struct RuntimePaths {
    python: PathBuf,
    serve: PathBuf,
    cli: PathBuf,
    workdir: PathBuf,
    pythonpath: Option<PathBuf>,
}

fn now_secs() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_secs())
        .unwrap_or(0)
}

fn apply_python_env(cmd: &mut Command, rt: &RuntimePaths) {
    if let Some(pp) = &rt.pythonpath {
        let sep = if cfg!(windows) { ";" } else { ":" };
        let joined = match std::env::var_os("PYTHONPATH") {
            Some(existing) if !existing.is_empty() => {
                format!("{}{}{}", pp.display(), sep, existing.to_string_lossy())
            }
            _ => pp.display().to_string(),
        };
        cmd.env("PYTHONPATH", joined);
    }
    cmd.env("PYTHONUTF8", "1");
    cmd.env("PYTHONDONTWRITEBYTECODE", "1");
}

fn resolve_runtime_with(resource_dir: Option<PathBuf>) -> Result<RuntimePaths, String> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(p) = std::env::var("CANONLINT_DESKTOP_RUNTIME") {
        candidates.push(PathBuf::from(p));
    }
    if let Some(rd) = resource_dir {
        candidates.push(rd.join("runtime"));
        candidates.push(rd.join("_up_").join("runtime"));
    }
    if let Ok(p) = std::env::var("CANONLINT_REPO") {
        candidates.push(PathBuf::from(p));
    }
    if let Ok(exe) = std::env::current_exe() {
        let mut cur = exe.parent().map(Path::to_path_buf);
        while let Some(dir) = cur {
            candidates.push(dir.clone());
            cur = dir.parent().map(Path::to_path_buf);
        }
    }
    for root in candidates {
        let bundled_serve = root.join("app").join("serve.py");
        if bundled_serve.is_file() {
            let py = if cfg!(windows) {
                let direct = root.join("python").join("python.exe");
                if direct.is_file() {
                    direct
                } else {
                    root.join("python").join("Scripts").join("python.exe")
                }
            } else {
                root.join("python").join("bin").join("python3")
            };
            let python = if py.is_file() {
                py
            } else {
                PathBuf::from(
                    std::env::var("CANONLINT_PYTHON").unwrap_or_else(|_| "python3".to_string()),
                )
            };
            let site = root.join("site-packages");
            let pythonpath = if site.is_dir() { Some(site) } else { None };
            return Ok(RuntimePaths {
                python,
                serve: bundled_serve,
                cli: root.join("app").join("canonlint.py"),
                workdir: root.join("app"),
                pythonpath,
            });
        }
        let dev_serve = root.join("serve.py");
        if dev_serve.is_file() && root.join("web").join("index.html").is_file() {
            let python = PathBuf::from(
                std::env::var("CANONLINT_PYTHON").unwrap_or_else(|_| "python3".to_string()),
            );
            return Ok(RuntimePaths {
                python,
                serve: dev_serve,
                cli: root.join("canonlint.py"),
                workdir: root,
                pythonpath: None,
            });
        }
    }
    Err("找不到 canonlint 运行时：打包版应带 runtime/；开发版请在仓库目录运行，或设 CANONLINT_REPO / CANONLINT_DESKTOP_RUNTIME。".to_string())
}

fn validate_world_path(path: &Path) -> Result<String, String> {
    if !path.is_dir() {
        return Err(format!("目录不存在：{}", path.display()));
    }
    let looks_like_world = path.join("world.yaml").is_file()
        || path.join("entries").is_dir()
        || path.join("canon").is_dir()
        || path.join("codex").is_dir();
    if !looks_like_world {
        return Err(
            "这个目录不像世界仓库：需要 world.yaml 或 entries/（canon/、codex/）目录。".to_string(),
        );
    }
    let name = path
        .file_name()
        .map(|s| s.to_string_lossy().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| path.display().to_string());
    Ok(name)
}

/// 在固定区间里挑一个能绑的端口。探测时开 `SO_REUSEADDR`，
/// 否则刚停掉的世界留在 `TIME_WAIT` 的端口会被误判成占用，端口一漂移就是新 origin，
/// 主题、`localStorage`、标签页状态全丢。区间占满就报错，不悄悄退到随机端口。
fn pick_port() -> Result<u16, String> {
    for p in 17800u16..17820 {
        let addr: std::net::SocketAddr = format!("127.0.0.1:{p}")
            .parse()
            .map_err(|e| format!("端口地址非法：{e}"))?;
        let Ok(sock) = Socket::new(Domain::IPV4, Type::STREAM, Some(Protocol::TCP)) else {
            continue;
        };
        if sock.set_reuse_address(true).is_err() {
            continue;
        }
        if sock.bind(&addr.into()).is_ok() {
            return Ok(p);
        }
    }
    Err("17800–17819 都被占用：请先关掉占着这些端口的程序，再打开世界。".to_string())
}

/// 世界目录名：跨平台都安全的白名单 + Windows 保留设备名黑名单。
fn validate_world_name(name: &str) -> Result<(), String> {
    let n = name.trim();
    if n.is_empty() {
        return Err("世界名不能为空。".to_string());
    }
    if n.chars().any(|c| c.is_control()) {
        return Err("世界名不能含控制字符。".to_string());
    }
    if n.chars()
        .any(|c| matches!(c, '/' | '\\' | ':' | '*' | '?' | '"' | '<' | '>' | '|'))
    {
        return Err("世界名不能带路径分隔符或 <>:\"|?* 这些字符。".to_string());
    }
    if n.ends_with('.') || n.ends_with(' ') {
        return Err("世界名不能以点或空格结尾。".to_string());
    }
    let stem = n.split('.').next().unwrap_or(n).to_ascii_uppercase();
    const RESERVED: [&str; 22] = [
        "CON", "PRN", "AUX", "NUL", "COM1", "COM2", "COM3", "COM4", "COM5", "COM6", "COM7", "COM8",
        "COM9", "LPT1", "LPT2", "LPT3", "LPT4", "LPT5", "LPT6", "LPT7", "LPT8", "LPT9",
    ];
    if RESERVED.contains(&stem.as_str()) {
        return Err("这个名字是 Windows 保留的设备名，换一个。".to_string());
    }
    Ok(())
}

fn spawn_world_server(paths: &RuntimePaths, world: &Path) -> Result<(Child, u16, String), String> {
    let port = pick_port()?;
    let mut cmd = Command::new(&paths.python);
    cmd.arg(&paths.serve)
        .arg(world)
        .arg("--host")
        .arg("127.0.0.1")
        .arg("--port")
        .arg(port.to_string())
        .arg("--writable")
        .arg("--quiet");
    cmd.current_dir(&paths.workdir);
    apply_python_env(&mut cmd, paths);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = cmd
        .spawn()
        .map_err(|e| format!("启动本机服务失败（{}）：{e}", paths.python.display()))?;
    let stdout = child.stdout.take().ok_or("子进程没有 stdout")?;
    let stderr = child.stderr.take();
    if let Some(err) = stderr {
        std::thread::spawn(move || {
            let mut r = BufReader::new(err);
            loop {
                let mut line = String::new();
                match r.read_line(&mut line) {
                    Ok(0) => break,
                    Ok(_) => eprintln!("[serve] {}", line.trim_end()),
                    Err(_) => break,
                }
            }
        });
    }
    let mut reader = BufReader::new(stdout);
    let mut logs: Vec<String> = Vec::new();
    let mut url = String::new();
    loop {
        let mut line = String::new();
        match reader.read_line(&mut line) {
            Ok(0) => break,
            Ok(_) => {
                let l = line.trim().to_string();
                if let Some(idx) = l.find("http://127.0.0.1:") {
                    if let Some(end) = l[idx..].find("/api/world") {
                        url = l[idx..idx + end].to_string();
                        logs.push(l);
                        break;
                    }
                }
                logs.push(l);
                if logs.len() > 30 {
                    logs.remove(0);
                }
            }
            Err(_) => break,
        }
    }
    if url.is_empty() {
        let _ = child.kill();
        let _ = child.wait();
        return Err(format!("本机服务没有就绪：{}", logs.join(" | ")));
    }
    std::thread::spawn(move || {
        let mut sink = String::new();
        let _ = reader.read_to_string(&mut sink);
    });
    let actual: u16 = url
        .rsplit(':')
        .next()
        .and_then(|s| s.parse().ok())
        .unwrap_or(port);
    Ok((child, actual, url))
}

fn stop_child(state: &DesktopState) {
    if let Ok(mut guard) = state.child.lock() {
        if let Some(mut child) = guard.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
    if let Ok(mut p) = state.port.lock() {
        *p = None;
    }
}

fn recents_file(app: &tauri::AppHandle) -> Result<PathBuf, String> {
    let dir = app
        .path()
        .app_config_dir()
        .map_err(|e| format!("找不到配置目录：{e}"))?;
    fs::create_dir_all(&dir).map_err(|e| format!("建配置目录失败：{e}"))?;
    Ok(dir.join("worlds.json"))
}

fn load_recents(app: &tauri::AppHandle) -> Vec<RecentWorld> {
    let Ok(file) = recents_file(app) else {
        return Vec::new();
    };
    let Ok(text) = fs::read_to_string(&file) else {
        return Vec::new();
    };
    serde_json::from_str::<Vec<RecentWorld>>(&text).unwrap_or_default()
}

fn save_recents(app: &tauri::AppHandle, list: &[RecentWorld]) -> Result<(), String> {
    let file = recents_file(app)?;
    let text = serde_json::to_string_pretty(list).map_err(|e| format!("序列化失败：{e}"))?;
    fs::write(&file, text).map_err(|e| format!("写配置失败：{e}"))
}

#[tauri::command]
fn recent_worlds(app: tauri::AppHandle) -> Vec<RecentWorld> {
    load_recents(&app)
}

#[tauri::command]
fn remove_recent(app: tauri::AppHandle, path: String) -> Vec<RecentWorld> {
    let mut list = load_recents(&app);
    list.retain(|w| w.path != path);
    let _ = save_recents(&app, &list);
    list
}

#[tauri::command]
fn validate_world(path: String) -> Result<String, String> {
    validate_world_path(Path::new(&path))
}

#[tauri::command]
async fn open_world(
    app: tauri::AppHandle,
    state: tauri::State<'_, DesktopState>,
    path: String,
) -> Result<serde_json::Value, String> {
    let _opening = state.opening.lock().map_err(|_| "状态锁坏了".to_string())?;
    let world_path = PathBuf::from(&path);
    let name = validate_world_path(&world_path)?;
    if let Some(label) = state
        .world_label
        .lock()
        .map_err(|_| "窗口状态不可用")?
        .as_ref()
    {
        if let Some(win) = app.get_webview_window(label) {
            let _ = win.set_focus();
        }
        return Err("请先保存并关闭当前世界，再打开其他世界。".into());
    }
    let resource_dir = app.path().resource_dir().ok();
    let rt = resolve_runtime_with(resource_dir)?;
    let (child, port, _api_url) = spawn_world_server(&rt, &world_path)?;
    {
        let mut guard = state.child.lock().map_err(|_| "状态锁坏了".to_string())?;
        *guard = Some(child);
    }
    if let Ok(mut p) = state.port.lock() {
        *p = Some(port);
    }
    let unified = match check_health(port) {
        Ok(value) => value,
        Err(e) => {
            stop_child(&state);
            return Err(e);
        }
    };
    let page = if unified {
        "author/index.html"
    } else {
        "index.html"
    };
    let url_str = format!("http://127.0.0.1:{port}/web/{page}");
    let url: tauri::Url = url_str.parse().map_err(|e| format!("本地地址非法：{e}"))?;
    let n = {
        let mut seq = state.seq.lock().map_err(|_| "状态锁坏了".to_string())?;
        *seq += 1;
        *seq
    };
    let label = format!("world-{n}");
    let build = WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(url))
        .title(format!("My World · {name}"))
        .inner_size(1320.0, 880.0)
        .min_inner_size(420.0, 480.0)
        .build();
    if let Err(e) = build {
        stop_child(&state);
        return Err(format!("打开世界窗口失败：{e}"));
    }
    if let Ok(mut cur) = state.world_label.lock() {
        *cur = Some(label);
    }
    let mut list = load_recents(&app);
    list.retain(|w| w.path != path);
    list.insert(
        0,
        RecentWorld {
            path: path.clone(),
            name: name.clone(),
            last_opened: now_secs(),
        },
    );
    list.truncate(12);
    let _ = save_recents(&app, &list);
    Ok(serde_json::json!({"port": port, "url": url_str, "name": name}))
}

#[tauri::command]
fn stop_world(app: tauri::AppHandle, state: tauri::State<'_, DesktopState>) -> Result<(), String> {
    let _opening = state.opening.lock().map_err(|_| "状态锁坏了".to_string())?;
    for (label, win) in app.webview_windows() {
        if label == "world" || label.starts_with("world-") {
            let _ = win.close();
        }
    }
    Ok(())
}

#[tauri::command]
async fn create_world(
    app: tauri::AppHandle,
    parent: String,
    name: String,
    example: Option<bool>,
) -> Result<String, String> {
    validate_world_name(&name)?;
    let name = name.trim();
    let parent_path = PathBuf::from(&parent);
    if !parent_path.is_dir() {
        return Err(format!("父目录不存在：{parent}"));
    }
    let target = parent_path.join(name);
    if target.exists() {
        return Err(format!("目标目录已存在：{}", target.display()));
    }
    let rt = resolve_runtime_with(app.path().resource_dir().ok())?;
    let mut cmd = Command::new(&rt.python);
    cmd.arg(&rt.cli)
        .args(["init", "--unified", "--name", name])
        .arg(&target);
    cmd.current_dir(&rt.workdir);
    apply_python_env(&mut cmd, &rt);
    cmd.stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    #[cfg(target_os = "windows")]
    {
        use std::os::windows::process::CommandExt;
        cmd.creation_flags(0x0800_0000);
    }
    let out = cmd
        .output()
        .map_err(|e| format!("调用 canonlint init 失败：{e}"))?;
    if !out.status.success() {
        return Err(format!(
            "canonlint init 失败：{}\n{}",
            String::from_utf8_lossy(&out.stdout),
            String::from_utf8_lossy(&out.stderr)
        ));
    }
    if example.unwrap_or(false) {
        copy_example(&target)?;
    }
    Ok(target.to_string_lossy().to_string())
}

fn copy_example(root: &Path) -> Result<(), String> {
    for (kind, file, body) in [
        ("character", "deng.md", include_str!("../example/deng.md")),
        ("character", "tides.md", include_str!("../example/tides.md")),
    ] {
        let dir = root.join("entries").join(kind);
        fs::create_dir_all(&dir).map_err(|e| e.to_string())?;
        fs::File::create_new(dir.join(file))
            .and_then(|mut f| f.write_all(body.as_bytes()))
            .map_err(|e| format!("示例复制未完成，已保留新目录：{e}"))?;
    }
    Ok(())
}

fn check_health(port: u16) -> Result<bool, String> {
    let response = http_get(port, "/api/health")?;
    let (_, body) = response.split_once("\r\n\r\n").ok_or("服务响应不完整")?;
    let health: serde_json::Value = serde_json::from_str(body).map_err(|e| e.to_string())?;
    if health["ok"] != true || health["writable"] != true {
        return Err("世界服务未就绪或不可写".into());
    }
    health["unified"]
        .as_bool()
        .ok_or_else(|| "无法识别世界格式".into())
}

fn http_get(port: u16, path: &str) -> Result<String, String> {
    let mut stream =
        TcpStream::connect(("127.0.0.1", port)).map_err(|e| format!("连不上 {port}：{e}"))?;
    stream
        .set_read_timeout(Some(std::time::Duration::from_secs(30)))
        .map_err(|e| e.to_string())?;
    write!(
        stream,
        "GET {path} HTTP/1.0\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
    )
    .map_err(|e| format!("发请求失败：{e}"))?;
    let mut resp = String::new();
    stream
        .read_to_string(&mut resp)
        .map_err(|e| format!("读响应失败：{e}"))?;
    let status = resp.lines().next().unwrap_or("");
    if !status.contains(" 200 ") {
        return Err(format!("HTTP 状态不对：{status}"));
    }
    Ok(resp)
}

fn self_test(world_arg: Option<String>) -> i32 {
    let rt = match resolve_runtime_with(None) {
        Ok(rt) => rt,
        Err(e) => {
            eprintln!("self-test: {e}");
            return 1;
        }
    };
    let world = match world_arg {
        Some(arg) => {
            let p = PathBuf::from(&arg);
            if p.is_absolute() || p.exists() {
                p
            } else {
                rt.workdir.join(&arg)
            }
        }
        None => rt.workdir.join("tests").join("world-arrakis"),
    };
    let name = match validate_world_path(&world) {
        Ok(n) => n,
        Err(e) => {
            eprintln!("self-test: {e}");
            return 1;
        }
    };
    match spawn_world_server(&rt, &world) {
        Ok((mut child, port, api_url)) => {
            let health = check_health(port).and_then(|unified| {
                let path = if unified {
                    "/web/author/index.html"
                } else {
                    "/web/index.html"
                };
                http_get(port, path).map(|_| unified)
            });
            let ok = health.is_ok();
            eprintln!(
                "self-test: world={name} api={api_url} health_ok={ok} detail={:?}",
                health.err()
            );
            let _ = child.kill();
            let _ = child.wait();
            if ok {
                0
            } else {
                1
            }
        }
        Err(e) => {
            eprintln!("self-test: {e}");
            1
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn world_name_rejects_unsafe_names() {
        for bad in [
            "", "   ", ".", "..", "a/b", "a\\b", "a:b", "con", "NUL.txt", "lpt1", "尾.", "a\u{0}b",
        ] {
            assert!(validate_world_name(bad).is_err(), "应拒绝：{bad:?}");
        }
    }

    #[test]
    fn world_name_accepts_normal_names() {
        for ok in ["grey-harbor", "灰港", "world_2", "My World", "  灰港  "] {
            assert!(validate_world_name(ok).is_ok(), "应接受：{ok:?}");
        }
    }

    #[test]
    fn world_path_must_look_like_world() {
        let dir = std::env::temp_dir().join(format!(
            "canonlint-desktop-test-{}-{}",
            std::process::id(),
            now_secs()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        assert!(validate_world_path(&dir).is_err(), "空目录不该被当成世界");
        fs::create_dir(dir.join("entries")).unwrap();
        let name = validate_world_path(&dir).unwrap();
        assert_eq!(name, dir.file_name().unwrap().to_string_lossy());
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn example_does_not_overwrite_edits() {
        let root =
            std::env::temp_dir().join(format!("雾海 示例-{}-{}", std::process::id(), now_secs()));
        fs::create_dir(&root).unwrap();
        copy_example(&root).unwrap();
        let file = root.join("entries/character/deng.md");
        fs::write(&file, "修订").unwrap();
        assert!(copy_example(&root).is_err());
        assert_eq!(fs::read_to_string(file).unwrap(), "修订");
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn pick_port_stays_in_range() {
        if let Ok(p) = pick_port() {
            assert!((17800..17820).contains(&p), "端口越界：{p}");
        }
    }
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if let Some(pos) = args.iter().position(|a| a == "--self-test-world") {
        let world = args.get(pos + 1).cloned();
        std::process::exit(self_test(world));
    }

    tauri::Builder::default()
        .plugin(tauri_plugin_dialog::init())
        .manage(DesktopState::default())
        .invoke_handler(tauri::generate_handler![
            recent_worlds,
            remove_recent,
            validate_world,
            open_world,
            stop_world,
            create_world
        ])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                if window.label().starts_with("world-") {
                    api.prevent_close();
                    let win = window.clone();
                    window
                        .dialog()
                        .message(
                            "关闭会舍弃尚未保存的修改。需要保存时，请返回工作台按 Ctrl / ⌘ + S。",
                        )
                        .title("关闭世界？")
                        .buttons(MessageDialogButtons::OkCancelCustom(
                            "舍弃并关闭".into(),
                            "返回工作台".into(),
                        ))
                        .show(move |discard| {
                            if discard {
                                let _ = win.destroy();
                            }
                        });
                } else if window.label() == "library"
                    && window
                        .app_handle()
                        .webview_windows()
                        .keys()
                        .any(|k| k.starts_with("world-"))
                {
                    api.prevent_close();
                    window
                        .dialog()
                        .message("请先保存并关闭世界窗口。")
                        .title("My World")
                        .show(|_| {});
                }
            }
            if let tauri::WindowEvent::Destroyed = event {
                let label = window.label().to_string();
                let app = window.app_handle();
                let state = window.state::<DesktopState>();
                let is_world = |l: &str| l == "world" || l.starts_with("world-");
                if label == "library" {
                    // 库窗口关了：把还开着的世界窗口一起关掉，再停 sidecar，
                    // 否则会留下一个服务已死、页面报错的僵尸窗口。
                    for (l, win) in app.webview_windows() {
                        if is_world(&l) {
                            let _ = win.close();
                        }
                    }
                    stop_child(&state);
                    if let Ok(mut cur) = state.world_label.lock() {
                        *cur = None;
                    }
                } else if is_world(&label) {
                    let is_current = state
                        .world_label
                        .lock()
                        .map(|g| g.as_deref() == Some(label.as_str()))
                        .unwrap_or(false);
                    let others = app
                        .webview_windows()
                        .keys()
                        .any(|l| l != &label && is_world(l));
                    if is_current && !others {
                        stop_child(&state);
                        if let Ok(mut cur) = state.world_label.lock() {
                            *cur = None;
                        }
                    }
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("My World 启动失败");
}
