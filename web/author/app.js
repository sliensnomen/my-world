import { api } from "./api.js";
import { drafts, dirty, load, create, save, uid } from "./session.js";
import { audit, feedback } from "./panels.js";
export const $ = (s) => document.querySelector(s);
export function el(tag, text, cls) {
  const n = document.createElement(tag);
  if (text != null) n.textContent = text;
  if (cls) n.className = cls;
  return n;
}
export function btn(label, fn, cls) {
  const b = el("button", label, cls);
  b.onclick = fn;
  return b;
}
let timer;
export function notice(e) {
  clearTimeout(timer);
  const n = $("#toast");
  ($("dialog").open ? $("dialog") : document.body).append(n);
  n.hidden = false;
  n.textContent = e.message || e;
  timer = setTimeout(() => (n.hidden = true), 7500);
  n.onclick = () => (n.hidden = true);
}
export const close = () => $("dialog").close();
export function modal(title, ...nodes) {
  $("dialog h2").textContent = title;
  $("#content").replaceChildren(...nodes);
  if (!$("dialog").open) $("dialog").showModal();
}
let health,
  entries = [],
  active = 0,
  last,
  request = 0;
const views = [];
const types = { character: "人物", background: "世界背景" };
const welcome = $("#welcome");
const narrow = () => matchMedia("(max-width: 960px)").matches;
function list() {
  const all = new Map(entries.map((e) => [e.id, e]));
  drafts.forEach((d, id) => all.set(id, d));
  return [...all.values()];
}
export function label(d, counts) {
  if (!d) return "未知来源";
  const title = d.title || "未命名";
  return (
    counts
      ? counts.get(d.title) > 1
      : list().some((x) => x.title === d.title && x.id !== d.id)
  )
    ? title + " · " + d.id.slice(-6)
    : title;
}
export const title = (id) => label(list().find((d) => d.id === id)) || id;
function add(type) {
  open(create(type).id);
}
function tree() {
  const host = $("#tree");
  host.replaceChildren();
  const all = list(),
    counts = new Map();
  for (const d of all) counts.set(d.title, (counts.get(d.title) || 0) + 1);
  for (const [type, name] of Object.entries(types)) {
    const row = el("div", null, "line");
    row.append(el("strong", name));
    if (health.writable) {
      const plus = btn("+", () => add(type));
      plus.title = "新建" + name;
      plus.setAttribute("aria-label", plus.title);
      row.append(plus);
    }
    host.append(row);
    const items = all.filter((e) => e.type === type);
    if (!items.length) host.append(el("p", "尚未写入", "muted"));
    for (const d of items) {
      const b = btn(
        (drafts.has(d.id) && dirty(d) ? "•  " : "") + label(d, counts),
        () => open(d.id),
        views[active]?.d === d ? "chosen" : "",
      );
      b.title = d.id;
      host.append(b);
    }
  }
}
function discard() {
  const d = views[active]?.d;
  if (!d || d.busy || !confirm("舍弃当前卡片的本地修改？磁盘文件不会改变。"))
    return;
  drafts.delete(d.id);
  if (d.base) {
    const idx = entries.findIndex((e) => e.id === d.id);
    if (idx >= 0) entries[idx] = d.base;
    else entries.push(d.base);
  }
  last = null;
  close();
  home();
}
function home() {
  ++request;
  views.length = 0;
  active = 0;
  $("main").replaceChildren(welcome);
  const actions = $("#start");
  actions.replaceChildren();
  const resume = last || list()[0];
  if (resume)
    actions.append(
      btn(
        (health.writable ? "继续写作 · " : "阅读 · ") + label(resume),
        () => open(resume.id),
        "primary",
      ),
    );
  if (health.writable)
    for (const type of Object.keys(types))
      actions.append(
        btn(
          "新建" + types[type],
          () => add(type),
          !resume && type === "character" ? "primary" : "",
        ),
      );
  else actions.append(el("p", "只读世界"));
  tree();
  if (narrow()) document.body.classList.remove("directory");
}
function refresh() {
  tree();
  for (const v of views) {
    const { d, state, submit } = v;
    state.textContent = !health.writable
      ? "只读"
      : d.busy
        ? "正在保存…"
        : d.current
          ? "版本待核对"
          : d.uncertain
            ? "写入结果未知"
            : dirty(d)
              ? "未保存"
              : "已保存";
    submit.textContent = d.current
      ? "对照版本"
      : d.uncertain
        ? "核对磁盘"
        : "保存";
    submit.disabled = d.busy || (!dirty(d) && !d.current && !d.uncertain);
  }
}
function resolve(d) {
  const grid = el("div", null, "compare");
  for (const [heading, item] of [
    ["本地草稿", d],
    ["磁盘版本", d.current],
  ]) {
    const col = el("div");
    const text = el("pre", item.body);
    col.append(el("strong", heading), el("h3", item.title), text);
    for (const claim of item.claims)
      col.append(
        el(
          "small",
          title(claim?.subject_id) + " · " + claim?.at + " · " + claim?.value,
        ),
        el("blockquote", claim?.quote),
      );
    grid.append(col);
  }
  modal(
    "版本有变化",
    grid,
    el("p", "磁盘尚未覆盖。可复制需要的文字，或重载并舍弃本地草稿。"),
    btn("复制本地稿", async () => {
      try {
        await navigator.clipboard.writeText(
          [d.title, d.body, JSON.stringify(d.claims)].join("\n"),
        );
        notice("已复制");
      } catch {
        notice("请手动选取并复制");
      }
    }),
    btn("重载磁盘版本", () => {
      if (!confirm("舍弃这张卡的本地稿？")) return;
      Object.assign(d, d.current, {
        base: d.current,
        current: null,
        uncertain: false,
      });
      close();
      render();
      refresh();
    }),
    btn("保留草稿", close, "primary"),
  );
}
async function commit(d) {
  if (d.current) return resolve(d);
  try {
    await save(d, refresh);
    if (d.current && views[active]?.d === d) resolve(d);
    if (!$("aside").hidden) audit();
  } catch (e) {
    notice(e);
  }
}
function choose() {
  const nodes = list().map((d) =>
    btn(
      types[d.type] + "　" + label(d),
      () => {
        close();
        open(d.id, 1);
      },
      "item",
    ),
  );
  modal("并排参照", ...nodes);
}
function annotate(v, old) {
  const { d, body } = v;
  const selection = body.value.slice(body.selectionStart, body.selectionEnd);
  const quote = selection || old?.quote;
  if (!quote?.trim()) return notice("请先在正文里选取一句原文。");
  const select = el("select");
  select.setAttribute("aria-label", "人物");
  for (const p of list().filter(
    (e) => e.type === "character" && (!drafts.has(e.id) || e.base),
  )) {
    select.add(new Option(label(p), p.id));
  }
  if (!select.length) return notice("请先保存一位人物。");
  if (old || d.type === "character") select.value = old?.subject_id || d.id;
  else if (select.length > 1) {
    select.prepend(new Option("请选择人物", ""));
    select.value = "";
  }
  const at = el("input"),
    place = el("input");
  at.placeholder = "时间，如冬至夜";
  place.placeholder = "地点，如北港";
  at.value = old?.at || "";
  place.value = old?.value || "";
  const actions = [
    btn(
      "加入草稿",
      () => {
        if (!select.value || !at.value.trim() || !place.value.trim())
          return notice("请选择人物并填写时间和地点。");
        const claim = {
          id: old?.id || uid(),
          subject_id: select.value,
          slot: "location",
          at: at.value,
          value: place.value,
          quote,
        };
        d.claims = old
          ? d.claims.map((c) => (c === old ? claim : c))
          : [...d.claims, claim];
        close();
        refresh();
        marks(d);
      },
      "primary",
    ),
  ];
  if (old)
    actions.push(
      btn("删除标注", () => {
        d.claims = d.claims.filter((c) => c !== old);
        close();
        refresh();
        marks(d);
      }),
    );
  modal("标注地点", el("blockquote", quote), select, at, place, ...actions);
}
function marks(d) {
  for (const v of views.filter((v) => v.d === d)) {
    v.notes.replaceChildren();
    for (const c of d.claims) {
      if (!c || typeof c.quote !== "string") {
        v.notes.append(el("span", "标注格式异常，请检查原文件"));
        continue;
      }
      const b = btn(c.at + " · " + c.value, () => annotate(v, c));
      b.title = c.quote;
      b.disabled = !health.writable;
      v.notes.append(b);
    }
  }
}
function editor(v, index) {
  const d = v.d;
  const pane = (v.pane = el("article"));
  function focus() {
    if (active === index) return;
    active = index;
    last = d;
    refresh();
  }
  pane.onfocusin = focus;
  pane.onpointerdown = focus;
  const bar = el("div", null, "bar");
  v.state = el("span", null, "muted");
  v.state.role = "status";
  v.submit = btn("保存", () => commit(d), "save");
  bar.append(el("strong", types[d.type]), el("span", null, "space"), v.state);
  if (health.writable) bar.append(v.submit);
  if (index === 0) bar.append(btn("分屏", choose));
  else
    bar.append(
      btn("关闭分屏", () => {
        ++request;
        views.pop();
        active = 0;
        render();
        refresh();
      }),
    );
  const title = (v.title = el("input")),
    body = (v.body = el("textarea"));
  title.placeholder = d.type === "character" ? "人物称呼" : "背景标题";
  body.placeholder = "从一句话开始写…";
  for (const [key, n] of Object.entries({ title, body })) {
    n.value = d[key];
    n.readOnly = !health.writable;
    n.setAttribute("aria-label", key === "body" ? "正文" : title.placeholder);
    n.oninput = () => {
      const wasDirty = dirty(d);
      d[key] = n.value;
      for (const w of views) if (w !== v && w.d === d) w[key].value = n.value;
      if (key === "title" || wasDirty !== dirty(d)) refresh();
    };
  }
  v.notes = el("div", null, "notes");
  const foot = el("footer");
  if (health.writable) foot.append(btn("＋ 标注地点", () => annotate(v)));
  foot.append(v.notes);
  pane.append(bar, title, body, foot);
  return pane;
}
function render() {
  const main = $("main");
  for (const v of views)
    if (v.body)
      v.pos = [v.body.selectionStart, v.body.selectionEnd, v.body.scrollTop];
  main.replaceChildren(...views.map(editor));
  for (const v of views) {
    if (v.pos) {
      v.body.setSelectionRange(...v.pos.slice(0, 2));
      v.body.scrollTop = v.pos[2];
    }
    marks(v.d);
  }
}
export async function open(id, index = active, source) {
  if (!list().some((e) => e.id === id))
    return notice("此条目不在人物或背景目录中，请从旧版工具查看。");
  const seq = ++request;
  try {
    const d = await load(id);
    if (seq !== request) return;
    const prev = views[index];
    if (prev)
      prev.d.pos = [
        prev.body.selectionStart,
        prev.body.selectionEnd,
        prev.body.scrollTop,
      ];
    last = d;
    active = index;
    views[index] = { d, pos: d.pos };
    render();
    refresh();
    if (narrow()) {
      document.body.classList.remove("directory");
      $("aside").hidden = true;
    }
    const { body, title } = views[index];
    if (!d.base && !d.title) title.focus();
    else body.focus();
    if (source) {
      const q = source.quote;
      if (
        !q ||
        !source.line ||
        !d.body.includes(q) ||
        d.body.indexOf(q) !== d.body.lastIndexOf(q)
      )
        return notice("引文缺失或不唯一，请重新选择原文并编辑标注。");
      const start = d.body.indexOf(q);
      body.setSelectionRange(start, start + q.length);
      const mirror = el("textarea");
      mirror.style.cssText =
        "position:absolute;visibility:hidden;height:0;width:" +
        body.offsetWidth +
        "px";
      mirror.value = d.body.slice(0, start);
      body.after(mirror);
      body.scrollTop = mirror.scrollHeight - body.clientHeight / 2;
      mirror.remove();
    }
  } catch (e) {
    notice(e);
  }
}
async function boot() {
  health = await api("health");
  if (!health.unified) return location.replace("../index.html");
  if (!health.session) throw Error("请先更新本机服务以保护跨世界写入。");
  $("#name").textContent = $("h1").textContent =
    health.display_name || health.world;
  document.title = $("h1").textContent + " · My World";
  const world = await api("world");
  entries = world.entries.filter(
    (e) => e.id && Object.hasOwn(types, e.type) && !e.parse_error,
  );
  for (const e of world.entries.filter((e) => e.parse_error))
    $("#tree").after(el("p", "无法读取 · " + e.path));
  if (!narrow()) document.body.classList.add("directory");
  matchMedia("(max-width: 960px)").onchange = (e) =>
    document.body.classList.toggle("directory", !e.matches);
  $("#toggle").onclick = () => document.body.classList.toggle("directory");
  $("#home").onclick = $("#cover").onclick = home;
  $("#close").onclick = close;
  $("#theme").onclick = () => document.body.classList.toggle("dark");
  $("#more").onclick = () => {
    const d = views[active]?.d;
    const actions = [btn("预览与导出反馈", feedback)];
    if (d && !d.busy && dirty(d)) actions.push(btn("舍弃当前草稿", discard));
    modal("工作台", ...actions, el("p", "联网建议已关闭。"));
  };
  $("#audit").onclick = audit;
  $("#closeAudit").onclick = () => ($("aside").hidden = true);
  window.addEventListener("keydown", (e) => {
    if (
      (e.metaKey || e.ctrlKey) &&
      e.key.toLowerCase() === "s" &&
      !e.isComposing
    ) {
      e.preventDefault();
      if (health.writable && views[active] && !$("dialog").open)
        commit(views[active].d);
    }
  });
  home();
}
boot().catch((e) => {
  $("h1").textContent = "无法打开世界";
  $("#start").textContent = e.message;
});
