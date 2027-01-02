import { api } from "./api.js";
import { $, btn, el, modal, open, title } from "./app.js";
let auditRequest;
export async function audit() {
  auditRequest?.abort();
  auditRequest = new AbortController();
  $("aside").hidden = false;
  const host = $("#report");
  host.replaceChildren(el("p", "正在核对已保存版本…"));
  try {
    const r = await api("author/audit", null, auditRequest.signal);
    host.replaceChildren(
      el("p", "仅检查已保存版本 · 未标注散文不判真伪", "muted"),
      btn("重新检查", audit),
    );
    if (!r.claim_conflicts.length) host.append(el("h3", "未发现地点标注冲突"));
    for (const c of r.claim_conflicts) {
      host.append(
        el("h3", c.title),
        el("strong", title(c.subject_id) + "　·　" + c.at),
      );
      for (const side of c.claims) {
        const b = btn(
          side.value,
          () => open(side.card_id, undefined, side),
          "source",
        );
        b.append(
          el("blockquote", side.quote),
          el("small", title(side.card_id) + "　↗"),
        );
        host.append(b);
      }
    }
    for (const issue of r.claim_issues)
      host.append(
        btn(
          title(issue.card_id) + " · " + issue.message,
          () => open(issue.card_id),
          "item",
        ),
      );
    const rules = el("details");
    rules.append(el("summary", "规则提示 · " + r.rule_findings.length));
    for (const f of r.rule_findings) {
      const text = f.rule + " · " + f.message + "　" + f.path;
      rules.append(
        f.card_id ? btn(text, () => open(f.card_id), "item") : el("p", text),
      );
    }
    const scope = el("details");
    scope.append(
      el("summary", "检查范围"),
      el(
        "p",
        "地点标注 " +
          r.coverage.claims_valid +
          " / " +
          r.coverage.claims_total +
          " 有效",
      ),
      el("p", "停用规则 · " + (r.rules_disabled.join("、") || "无")),
      ...r.unchecked.map((s) => el("p", s)),
    );
    host.append(rules, scope);
  } catch (e) {
    if (e.name !== "AbortError") host.textContent = e.message;
  }
}
export function feedback() {
  const preview = el("pre"),
    link = el("a", "下载反馈 JSON", "primary");
  link.download = "my-world-feedback.json";
  const questions = [
    "完成了写作、保存与重开吗？",
    "检查提示有帮助吗？",
    "体验的人物建议符合预期吗？",
  ];
  const controls = questions.map((q, i) => {
    const label = el("label", q),
      input = el("select");
    const values =
      i === 2
        ? ["未体验", "符合", "部分符合", "不符合"]
        : ["未体验", "是", "否"];
    for (const v of values) input.add(new Option(v));
    input.onchange = update;
    label.append(input);
    return label;
  });
  function update() {
    const [done, useful, fit] = controls.map((n) => n.lastChild.selectedIndex);
    const flags = [null, true, false];
    preview.textContent = JSON.stringify(
      {
        app_version: "0.1.0",
        platform: navigator.platform.slice(0, 40),
        protocol: "",
        model: "",
        result_state: "",
        human_fit: [null, "fits", "partial", "not_fit"][fit],
        experienced: !!fit,
        steps_completed: flags[done],
        problem_useful: flags[useful],
      },
      null,
      2,
    );
    link.href =
      "data:application/json;charset=utf-8," +
      encodeURIComponent(preview.textContent);
  }
  update();
  modal(
    "反馈预览",
    el("p", "只导出以下内容，文件留在本机。"),
    ...controls,
    preview,
    link,
  );
}
