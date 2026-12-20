#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use serde::{Deserialize, Serialize};
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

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

fn pick_port() -> u16 {
    for p in 17800u16..17820 {
        if std::net::TcpListener::bind(("127.0.0.1", p)).is_ok() {
            return p;
        }
    }
    0
}

fn spawn_world_server(paths: &RuntimePaths, world: &Path) -> Result<(Child, u16, String), String> {
    let port = pick_port();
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
fn open_world(
    app: tauri::AppHandle,
    state: tauri::State<'_, DesktopState>,
    path: String,
) -> Result<serde_json::Value, String> {
    let world_path = PathBuf::from(&path);
    let name = validate_world_path(&world_path)?;
    stop_child(&state);
    if let Ok(mut label) = state.world_label.lock() {
        *label = None;
    }
    for (label, win) in app.webview_windows() {
        if label == "world" || label.starts_with("world-") {
            let _ = win.close();
        }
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
    let url_str = format!("http://127.0.0.1:{port}/web/index.html");
    let url: tauri::Url = url_str.parse().map_err(|e| format!("本地地址非法：{e}"))?;
    let n = {
        let mut seq = state.seq.lock().map_err(|_| "状态锁坏了".to_string())?;
        *seq += 1;
        *seq
    };
    let label = format!("world-{n}");
    let build = WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(url))
        .title(format!("canonlint · {name}"))
        .inner_size(1320.0, 880.0)
        .min_inner_size(900.0, 600.0)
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
    stop_child(&state);
    if let Ok(mut label) = state.world_label.lock() {
        *label = None;
    }
    for (label, win) in app.webview_windows() {
        if label == "world" || label.starts_with("world-") {
            let _ = win.close();
        }
    }
    Ok(())
}

#[tauri::command]
fn create_world(app: tauri::AppHandle, parent: String, name: String) -> Result<String, String> {
    let name = name.trim();
    if name.is_empty() || name == "." || name == ".." || name.contains('/') || name.contains('\\') {
        return Err("世界名不能为空，也不能带路径分隔符。".to_string());
    }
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
    cmd.arg(&rt.cli).arg("init").arg(&target);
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
    Ok(target.to_string_lossy().to_string())
}

fn http_get(port: u16, path: &str) -> Result<String, String> {
    let mut stream =
        TcpStream::connect(("127.0.0.1", port)).map_err(|e| format!("连不上 {port}：{e}"))?;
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
            let health = http_get(port, "/api/health");
            let ok = match &health {
                Ok(body) => {
                    body.contains("protocol_version")
                        && body.replace(' ', "").contains("\"writable\":true")
                }
                Err(_) => false,
            };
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
            if let tauri::WindowEvent::Destroyed = event {
                let label = window.label().to_string();
                let state = window.state::<DesktopState>();
                if label == "library" {
                    stop_child(&state);
                } else if label.starts_with("world-") {
                    let is_current = state
                        .world_label
                        .lock()
                        .map(|g| g.as_deref() == Some(label.as_str()))
                        .unwrap_or(false);
                    if is_current {
                        stop_child(&state);
                        if let Ok(mut cur) = state.world_label.lock() {
                            *cur = None;
                        }
                    }
                }
            }
        })
        .run(tauri::generate_context!())
        .expect("canonlint desktop 启动失败");
}
