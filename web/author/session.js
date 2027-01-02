import { api, read } from "./api.js";
export const drafts = new Map();
export const uid = () => "mw-" + crypto.randomUUID();
const fields = ["title", "body", "claims"];
const changes = (d) =>
  fields.filter((k) =>
    k === "claims"
      ? JSON.stringify(d[k]) !== JSON.stringify(d.base?.[k])
      : d[k] !== d.base?.[k],
  );
export const dirty = (d) => !d.base || changes(d).length > 0;
const loading = new Map();
export async function load(id) {
  if (drafts.has(id)) return drafts.get(id);
  if (!loading.has(id))
    loading.set(
      id,
      read(id)
        .then((base) => {
          const d = { ...base, base };
          drafts.set(id, d);
          return d;
        })
        .finally(() => loading.delete(id)),
    );
  return loading.get(id);
}
export function create(type) {
  const d = { id: uid(), type, title: "", body: "", claims: [] };
  drafts.set(d.id, d);
  return d;
}
export async function save(d, refresh) {
  if ((!dirty(d) && !d.uncertain) || d.busy || d.current) return;
  if (!d.title.trim()) throw Error("请填写称呼或标题，草稿尚未保存。");
  if (!d.base && d.type === "background" && !d.body.trim())
    throw Error("新建背景需要正文。");
  d.busy = true;
  refresh();
  try {
    if (d.uncertain) {
      try {
        d.current = await read(d.id);
      } catch (e) {
        if (e.status !== 404 || d.base) throw e;
      }
      d.uncertain = false;
      if (!d.current) throw Error("磁盘未找到新卡，请确认后再次保存。");
      return;
    }
    const data = d.base
      ? { expected_revision: d.base.revision }
      : { id: d.id, type: d.type };
    for (const k of changes(d)) data[k] = d[k];
    try {
      d.base = await api(
        "author/cards" + (d.base ? "/" + encodeURIComponent(d.id) : ""),
        data,
      );
    } catch (e) {
      if (e.code === "world_changed") throw e;
      else if (e.code === "revision_conflict" && e.current)
        d.current = e.current;
      else if (!e.status || e.status >= 500 || e.status === 409) {
        d.uncertain = true;
        throw Error(e.message + "。草稿已留在窗口，请先核对磁盘。");
      } else
        throw Error(
          [e.message, ...(e.findings || []).map((f) => f.message)].join("\n"),
        );
    }
  } finally {
    d.busy = false;
    refresh();
  }
}
window.addEventListener("beforeunload", (e) => {
  if ([...drafts.values()].some((d) => dirty(d) || d.busy || d.uncertain)) {
    e.preventDefault();
    e.returnValue = "";
  }
});
