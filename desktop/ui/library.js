const $ = (s) => document.querySelector(s);
const native = window.__TAURI__;
const invoke = (cmd, args) => native.core.invoke(cmd, args);
const pick = (title) =>
  native.dialog.open({ title, directory: true, multiple: false });
let recent = [],
  pending = false,
  example = false,
  parentDir;
function message(msg) {
  $("#message").textContent = String(msg);
}
async function task(fn) {
  if (pending) return;
  pending = true;
  try {
    await fn();
  } catch (e) {
    message(e);
  } finally {
    pending = false;
  }
}
function show(list) {
  recent = list;
  const first = list[0];
  $("h1").textContent = first?.name || "雾海纪事";
  $("#eyebrow").textContent = first
    ? "上次打开　 /　 CONTINUE"
    : "独立示例　 /　 PROLOGUE";
  $("#subtitle").textContent =
    first?.path || "一盏灯，一封信。冬至夜，沈灯究竟在哪里？";
  $("#continue").textContent = first ? "继续创作　→" : "创建示例副本　→";
  $("#example").hidden = !first;
  const gallery = $("#gallery");
  gallery.replaceChildren();
  if (!first) {
    const empty = document.createElement("p");
    empty.textContent =
      "还没有最近打开的世界。新建世界，或打开已有的世界目录。";
    gallery.append(empty);
  }
  list.forEach((w, i) => {
    const entry = document.createElement("article"),
      cover = document.createElement("button"),
      date = document.createElement("small"),
      heading = document.createElement("h3"),
      path = document.createElement("p"),
      remove = document.createElement("button");
    date.textContent =
      String(i + 1).padStart(2, "0") +
      "　/　" +
      new Date(w.last_opened * 1000).toLocaleDateString();
    path.textContent = path.title = w.path;
    heading.textContent = w.name || w.path;
    cover.className = "cover";
    cover.append(date, heading);
    cover.onclick = () => task(() => openWorld(w.path));
    remove.textContent = "从最近移除";
    remove.onclick = () =>
      task(async () => show(await invoke("remove_recent", { path: w.path })));
    entry.append(cover, path, remove);
    gallery.append(entry);
  });
}
async function openWorld(path) {
  if (!path) return;
  message("正在打开世界…");
  const w = await invoke("open_world", { path });
  message("已在新窗口打开「" + w.name + "」");
  $("#stop").hidden = false;
  show(await invoke("recent_worlds"));
}
function create(sample) {
  example = sample;
  parentDir = null;
  $("dialog h2").textContent = sample ? "创建独立示例" : "新建世界";
  $("#world").value = sample ? "雾海纪事" : "";
  $("#error").textContent = "";
  $("#parent").textContent = "将在所选目录下新建独立文件夹。";
  $("dialog").showModal();
}
$("#theme").onclick = () => document.body.classList.toggle("dark");
if (native) {
  $("#open").onclick = () =>
    task(async () => openWorld(await pick("打开世界目录")));
  $("#continue").onclick = () =>
    recent.length ? task(() => openWorld(recent[0].path)) : create(true);
  $("#example").onclick = () => create(true);
  $("#new").onclick = () => create(false);
  $("#cancel").onclick = () => $("dialog").close();
  $("#pick").onclick = async () => {
    try {
      const dir = await pick("选择存放目录");
      if (dir) {
        parentDir = dir;
        $("#parent").textContent = dir;
      }
    } catch (e) {
      $("#error").textContent = e;
    }
  };
  $("form").onsubmit = (e) => {
    e.preventDefault();
    task(async () => {
      if (!parentDir) {
        $("#error").textContent = "请先选择存放目录。";
        return;
      }
      let path;
      try {
        path = await invoke("create_world", {
          parent: parentDir,
          name: $("#world").value.trim(),
          example,
        });
      } catch (e) {
        $("#error").textContent = e;
        return;
      }
      $("dialog").close();
      await openWorld(path);
    });
  };
  $("#stop").onclick = () =>
    task(async () => {
      await invoke("stop_world");
      message("如有未保存内容，请在世界窗口确认。");
    });
  task(async () => show(await invoke("recent_worlds")));
} else {
  message("请在 My World 桌面应用中打开世界库。");
  for (const b of document.querySelectorAll("button:not(#theme)"))
    b.disabled = true;
}
