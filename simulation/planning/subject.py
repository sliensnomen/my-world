"""主体侧计划输入与输出投影：白名单导出公开字段，拒绝未知字段、账本透传与后台字段。"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from simulation.cognition.view import SubjectView, _FORBIDDEN_JSON_KEYS
from simulation.opportunity.model import ActionRef
from simulation.opportunity.subject import SubjectDecisionInput

from .bindings import coerce_action_ref
from .errors import PlanningInputError
from .model import PlanTemplate, canon, digest, freeze_strict, thaw

_EXTRA_FORBIDDEN_KEYS = frozenset({
    "history_ref", "branch_id", "parent_history_id", "origin_id", "branch_runtime_id",
    "world_state_digest", "ledger_digest", "ledger_version", "world_checkpoint_id",
    "world_checkpoint_digest", "pair_digest", "execution_count", "budget", "review_budget",
    "step_budget", "pending_review_keys", "plan_book_version", "ticket", "step_ticket",
})
_FORBIDDEN_ALL = frozenset(_FORBIDDEN_JSON_KEYS) | _EXTRA_FORBIDDEN_KEYS

GOAL_PROJECTION_KEYS = (
    "goal_id", "state", "pursuing", "subjective_satisfied", "progress_status",
    "has_commitment", "deadline", "object_id", "axis", "expected_value", "method_ids", "pending_review",
    "template_id",
)
INTENTION_PUBLIC_KEYS = ("for_goal_id", "method_id", "action_type", "action_key", "action")
PLAN_PUBLIC_KEYS = (
    "plan_id", "template_id", "template_version", "goal_id", "node_id", "progress_version",
    "request_code", "used_attempts", "status", "end_reason", "supersedes", "params",
    "public_seq", "subject_progress", "template_source",
)
LEARNED_TEMPLATE_KEYS = ("template", "source", "source_ref")

SELECTION_TYPES = ("send", "attempt", "end", "progress", "wait", "conflict", "ambiguous", "undecided", "need_review")
PUBLIC_WAIT_REASONS = (
    "awaiting_signal", "guard_unknown", "all_false_no_else", "no_current_intention",
    "intention_mismatch", "window_closed_at_perceived_time", "template_params_unresolved",
    "template_tie", "no_learned_template", "entry_guard_unknown", "conflict_guard",
    "ambiguous_guards", "review_required", "plan_already_ended", "plan_superseded",
    "goal_not_adopted", "goal_pending_review", "role_not_eligible",
)


def assert_no_forbidden_keys(payload, label="subject_payload"):
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, MappingProxyType):
            node = dict(node.items())
        if isinstance(node, dict):
            for k, v in node.items():
                if k in _FORBIDDEN_ALL:
                    raise PlanningInputError(f"{label} 含禁止透传的后台/账本字段键 {k!r}")
                stack.append(v)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)


def _freeze_dict(d, label):
    if not isinstance(d, dict):
        raise PlanningInputError(f"{label} 必须是 dict，得到 {type(d).__name__}")
    return freeze_strict(d, label)


def public_goal_projection(entry, *, pending_review: bool = False) -> dict:
    """从 PR08 GoalEntry 白名单提取公开目标字段（绝不携带账本版本/摘要/后台分支绑定）。"""
    if not hasattr(entry, "goal") or not hasattr(entry, "state"):
        raise PlanningInputError("public_goal_projection 只接受 PR08 GoalEntry 对象")
    g = entry.goal
    return {
        "goal_id": g.goal_id, "state": entry.state, "pursuing": bool(entry.pursuing),
        "subjective_satisfied": entry.subjective_satisfied.value,
        "progress_status": entry.progress_status.value,
        "has_commitment": entry.commitment is not None,
        "deadline": entry.goal.deadline, "object_id": g.object_id, "axis": g.axis,
        "expected_value": g.expected_value, "method_ids": sorted(g.method_ids),
        "pending_review": bool(pending_review), "template_id": g.template_id,
    }


def public_intention_projection(ni) -> dict | None:
    """从 PR08 preview.next_step_intention 提取公开行动字段；调用方须先自行完成应用与 schedulable 核验。"""
    if ni is None:
        return None
    if not isinstance(ni, dict):
        raise PlanningInputError("next_step_intention 必须是字典")
    out = {}
    for k in INTENTION_PUBLIC_KEYS:
        if k not in ni:
            raise PlanningInputError(f"next_step_intention 缺少字段 {k!r}")
        out[k] = thaw(freeze_strict(ni[k], f"intention.{k}"))
    return out


def _check_goal_dict(g) -> dict:
    if not isinstance(g, dict):
        raise PlanningInputError("goals 元素必须是公开字典（禁止直接传 GoalEntry 或 GoalLedger）")
    extra = set(g) - set(GOAL_PROJECTION_KEYS)
    missing = set(GOAL_PROJECTION_KEYS) - set(g)
    if extra or missing:
        raise PlanningInputError(f"目标公开投影字段不完整或含未知字段：缺 {sorted(missing)}，多 {sorted(extra)}")
    if not isinstance(g["goal_id"], str) or not g["goal_id"] or not isinstance(g["state"], str):
        raise PlanningInputError("目标公开投影 goal_id/state 必须为非空字符串")
    for bf in ("pursuing", "has_commitment", "pending_review"):
        if not isinstance(g[bf], bool):
            raise PlanningInputError(f"目标公开投影 {bf} 必须是布尔值")
    return {k: thaw(g[k]) for k in GOAL_PROJECTION_KEYS}


def _check_action_dict(d, subject_id, label):
    ar = coerce_action_ref(d)
    if ar.actor != subject_id:
        raise PlanningInputError(f"{label} 行动 actor={ar.actor!r} 与主体 {subject_id!r} 不一致")
    return ar


@dataclass(frozen=True)
class SubjectPlanInput:
    """交给纯函数 choose_step 的主体侧输入：本人视图、同视图菜单、公开目标、已核验意向公开字段、本人计划进度与已学模板。"""

    subject_id: str
    view: MappingProxyType
    menu: MappingProxyType
    goals: tuple
    intention: dict | None = None
    plan: dict | None = None
    templates: tuple = ()
    roles: tuple = ()
    public_seq_hint: int = 1

    def __post_init__(self):
        if not isinstance(self.subject_id, str) or not self.subject_id:
            raise PlanningInputError("SubjectPlanInput.subject_id 必须非空")
        if isinstance(self.public_seq_hint, bool) or not isinstance(self.public_seq_hint, int) or self.public_seq_hint < 1:
            raise PlanningInputError("SubjectPlanInput.public_seq_hint 必须是 >= 1 的整数")
        roles = tuple(sorted(set(self.roles)))
        for r in roles:
            if not isinstance(r, str) or not r:
                raise PlanningInputError("SubjectPlanInput.roles 元素必须为非空字符串")
        object.__setattr__(self, "roles", roles)
        view_f = _freeze_dict(thaw(self.view), "view")
        menu_f = _freeze_dict(thaw(self.menu), "menu")
        if view_f.get("subject_id") != self.subject_id or menu_f.get("subject_id") != self.subject_id:
            raise PlanningInputError("SubjectPlanInput 的 view/menu 主体与 subject_id 不一致（拒绝错人视图或菜单）")
        if "experience" not in menu_f or canon(thaw(menu_f["experience"])) != canon(thaw(view_f)):
            raise PlanningInputError("menu 必须由同一 SubjectView 生成（menu.experience 与 view 不一致）")
        menu_items = menu_f.get("menu")
        if not isinstance(menu_items, tuple):
            raise PlanningInputError("menu.menu 必须是菜单项序列")
        for item in menu_items:
            if not isinstance(item, MappingProxyType) or "action" not in item:
                raise PlanningInputError("菜单项必须是含 action 的字典")
            ar = _check_action_dict(thaw(item["action"]), self.subject_id, "菜单项")
            if item["action"].get("key") != ar.key():
                raise PlanningInputError("菜单项 action.key 与内容重算不一致")
        object.__setattr__(self, "view", view_f)
        object.__setattr__(self, "menu", menu_f)

        goals = tuple(_freeze_dict(_check_goal_dict(thaw(g)), "goal") for g in self.goals)
        if len({g["goal_id"] for g in goals}) != len(goals):
            raise PlanningInputError("SubjectPlanInput.goals 含重复 goal_id")
        object.__setattr__(self, "goals", tuple(sorted(goals, key=lambda g: g["goal_id"])))

        if self.intention is not None:
            if not isinstance(self.intention, dict):
                raise PlanningInputError("intention 必须是公开字典或 None（禁止传 preview 对象）")
            im = set(self.intention)
            if im != set(INTENTION_PUBLIC_KEYS):
                raise PlanningInputError(f"intention 只允许公开字段 {list(INTENTION_PUBLIC_KEYS)}，实际 {sorted(im)}")
            ar = _check_action_dict(self.intention["action"], self.subject_id, "intention.action")
            if self.intention["action_key"] != ar.key() or self.intention["action_type"] != ar.action_type:
                raise PlanningInputError("intention 的 action_key/action_type 与 action 内容不一致")
            for f in ("for_goal_id", "method_id"):
                if not isinstance(self.intention[f], str) or not self.intention[f]:
                    raise PlanningInputError(f"intention.{f} 必须非空字符串")
            object.__setattr__(self, "intention", _freeze_dict(thaw(self.intention), "intention"))

        if self.plan is not None:
            if not isinstance(self.plan, dict):
                raise PlanningInputError("plan 必须是公开计划进度字典或 None")
            pm = set(self.plan)
            if pm != set(PLAN_PUBLIC_KEYS):
                raise PlanningInputError(f"plan 公开字段不完整或含未知键：缺 {sorted(set(PLAN_PUBLIC_KEYS) - pm)}，多 {sorted(pm - set(PLAN_PUBLIC_KEYS))}")
            p = {k: thaw(self.plan[k]) for k in PLAN_PUBLIC_KEYS}
            raw_params = p["params"]
            params_d = {}
            if isinstance(raw_params, dict):
                items_iter = tuple(raw_params.items())
            elif isinstance(raw_params, (list, tuple)):
                items_iter = tuple(tuple(x) for x in raw_params if isinstance(x, (list, tuple)) and len(x) == 2)
                if len(items_iter) != len(raw_params):
                    raise PlanningInputError("plan.params 项必须是 (参数名, 值)")
            else:
                raise PlanningInputError("plan.params 必须是字典或参数对序列")
            for k, v in items_iter:
                if not isinstance(k, str) or not k or k in params_d:
                    raise PlanningInputError(f"plan.params 参数名非法或重复：{k!r}")
                params_d[k] = freeze_strict(v, "plan.params")
            p["params"] = params_d
            object.__setattr__(self, "plan", freeze_strict(p, "plan"))

        tpls = []
        seen_tpl = set()
        for item in self.templates:
            if not isinstance(item, dict):
                raise PlanningInputError("templates 元素必须是含 template/source/source_ref 的字典")
            tm = set(item)
            if tm != set(LEARNED_TEMPLATE_KEYS):
                raise PlanningInputError(f"已学模板条目字段须为 {LEARNED_TEMPLATE_KEYS}，实际 {sorted(tm)}")
            t = PlanTemplate.from_dict(item["template"])
            key = (t.template_id, t.version)
            if key in seen_tpl:
                raise PlanningInputError(f"已学模板清单重复：{key}")
            seen_tpl.add(key)
            src, sref = item["source"], item["source_ref"]
            if not isinstance(src, str) or not src or not isinstance(sref, str) or not sref:
                raise PlanningInputError("已学模板 source/source_ref 必须非空（记录模板知识来源）")
            tpls.append(freeze_strict({"template": t.to_dict(), "source": src, "source_ref": sref}, "learned_template"))
        object.__setattr__(self, "templates", tuple(sorted(tpls, key=lambda x: (x["template"]["template_id"], x["template"]["version"]))))

        d = self.to_dict()
        assert_no_forbidden_keys(d)

    def subject_view(self) -> SubjectView:
        return SubjectView.from_dict(thaw(self.view))

    def learned_plan_templates(self) -> tuple:
        return tuple(PlanTemplate.from_dict(thaw(t["template"])) for t in self.templates)

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "view": thaw(self.view), "menu": thaw(self.menu),
            "goals": [thaw(g) for g in self.goals],
            "intention": thaw(self.intention) if self.intention is not None else None,
            "plan": thaw(self.plan) if self.plan is not None else None,
            "templates": [thaw(t) for t in self.templates], "roles": list(self.roles),
            "public_seq_hint": self.public_seq_hint,
        }

    def to_json(self) -> str:
        from simulation.runtime.serde import canonical_json
        return canonical_json(self.to_dict())

    def fingerprint(self) -> str:
        return digest(self.to_dict())

    @classmethod
    def from_dict(cls, data) -> "SubjectPlanInput":
        if not isinstance(data, dict):
            raise PlanningInputError("SubjectPlanInput.from_dict 输入必须是对象")
        expected = {"subject_id", "view", "menu", "goals", "intention", "plan", "templates", "roles"}
        got = set(data)
        if "public_seq_hint" in got and len(got - {"public_seq_hint"}) == len(expected):
            return cls(**data)
        extra = got - expected
        missing = expected - set(data)
        if extra or missing:
            raise PlanningInputError(f"SubjectPlanInput 拒绝未知字段或缺字段：未知 {sorted(extra)}，缺少 {sorted(missing)}")
        return cls(**data)


def project_subject(*, subject_id: str, view, menu, goals, intention=None, plan=None,
                    templates=(), roles=(), public_seq_hint=1) -> SubjectPlanInput:
    """白名单构造主体计划输入。拒绝直接传入 GoalLedger / GoalEntry / DecisionPreview / Branch 等后台对象。"""
    if not isinstance(view, SubjectView):
        raise PlanningInputError(f"project_subject 的 view 必须是 PR04 SubjectView，得到 {type(view).__name__}")
    if isinstance(menu, SubjectDecisionInput):
        menu_d = menu.to_dict()
    elif isinstance(menu, dict):
        menu_d = menu
    else:
        raise PlanningInputError("project_subject 的 menu 必须是 PR07 SubjectDecisionInput 或字典")
    vdict = view.to_dict()
    if menu_d.get("experience") != vdict:
        raise PlanningInputError("project_subject 的 menu 不是用当前 view 生成的同视图菜单")

    goal_dicts = []
    for g in goals or ():
        if isinstance(g, dict):
            goal_dicts.append(g)
        elif hasattr(g, "goal") and hasattr(g, "pursuing"):
            goal_dicts.append(public_goal_projection(g))
        else:
            raise PlanningInputError(f"project_subject 的 goals 不接受 {type(g).__name__}（禁止整本账本或陌生对象透传）")

    int_d = public_intention_projection(intention) if (intention is None or isinstance(intention, dict)) else None
    if intention is not None and int_d is None:
        raise PlanningInputError(f"project_subject 的 intention 不接受 {type(intention).__name__} 对象，只接受 next_step_intention 字典")

    plan_d = None
    if plan is not None:
        if hasattr(plan, "to_dict") and hasattr(plan, "owner_id"):
            plan_d = {
                "plan_id": plan.plan_id, "template_id": plan.template_id,
                "template_version": plan.template_version, "goal_id": plan.goal_id,
                "node_id": plan.node_id, "progress_version": plan.progress_version,
                "request_code": plan.request_code, "used_attempts": plan.used_attempts,
                "status": plan.status, "end_reason": plan.end_reason, "supersedes": plan.supersedes,
                "params": [[k, thaw(v)] for k, v in plan.params], "public_seq": plan.public_seq,
                "subject_progress": plan.subject_progress, "template_source": plan.template_source,
            }
        elif isinstance(plan, dict):
            plan_d = dict(plan)
        else:
            raise PlanningInputError("project_subject 的 plan 必须是 PlanInstance 或公开计划字典")

    tpl_entries = []
    for item in templates or ():
        if not isinstance(item, dict):
            raise PlanningInputError("templates 元素必须是 {template, source, source_ref} 字典（显式记录来源）")
        tpl = item.get("template")
        tpl_dict = tpl.to_dict() if isinstance(tpl, PlanTemplate) else tpl
        tpl_entries.append({"template": tpl_dict, "source": item.get("source"), "source_ref": item.get("source_ref")})

    return SubjectPlanInput(
        subject_id=subject_id, view=vdict, menu=menu_d, goals=goal_dicts,
        intention=int_d, plan=plan_d, templates=tpl_entries, roles=tuple(roles or ()),
        public_seq_hint=public_seq_hint,
    )


@dataclass(frozen=True)
class SubjectStep:
    """choose_step 的纯公开选择输出：只含公开节点、选择类型、本人可见依据、公开行动或等待原因。"""

    subject_id: str
    node_id: str | None
    base_node_id: str | None
    selection_type: str
    goal_id: str | None = None
    plan_id: str | None = None
    template_id: str | None = None
    template_version: int | None = None
    path: tuple = ()
    visible_basis: tuple = ()
    guard_status: str | None = None
    action: dict | None = None
    wait_reason: str | None = None
    end_reason: str | None = None
    request_code: str | None = None
    template_source: str | None = None

    def __post_init__(self):
        if not isinstance(self.subject_id, str) or not self.subject_id:
            raise PlanningInputError("SubjectStep.subject_id 必须非空")
        if self.selection_type not in SELECTION_TYPES:
            raise PlanningInputError(f"SubjectStep.selection_type 非法：{self.selection_type!r}（可选 {SELECTION_TYPES}）")
        if self.guard_status is not None and self.guard_status not in ("True", "False", "Unknown", "Both"):
            raise PlanningInputError(f"SubjectStep.guard_status 非法：{self.guard_status!r}")
        if self.wait_reason is not None and self.wait_reason not in PUBLIC_WAIT_REASONS:
            raise PlanningInputError(f"SubjectStep.wait_reason 不在公开原因白名单：{self.wait_reason!r}")
        if self.action is not None and self.selection_type not in ("send", "attempt"):
            raise PlanningInputError("非 send/attempt 选择不得携带可执行 action")
        if self.action is not None:
            ar = _check_action_dict(self.action, self.subject_id, "SubjectStep.action")
            object.__setattr__(self, "action", freeze_strict(ar.to_dict(), "SubjectStep.action"))
        object.__setattr__(self, "path", tuple(self.path))
        object.__setattr__(self, "visible_basis", tuple(freeze_strict(dict(b), "basis") for b in self.visible_basis))

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "node_id": self.node_id, "base_node_id": self.base_node_id,
            "selection_type": self.selection_type, "goal_id": self.goal_id, "plan_id": self.plan_id,
            "template_id": self.template_id, "template_version": self.template_version,
            "path": list(self.path), "visible_basis": [thaw(b) for b in self.visible_basis],
            "guard_status": self.guard_status, "action": thaw(self.action) if self.action is not None else None,
            "wait_reason": self.wait_reason, "end_reason": self.end_reason,
            "request_code": self.request_code, "template_source": self.template_source,
        }

    def to_json(self) -> str:
        from simulation.runtime.serde import canonical_json
        return canonical_json(self.to_dict())

    @classmethod
    def from_dict(cls, data) -> "SubjectStep":
        if not isinstance(data, dict):
            raise PlanningInputError("SubjectStep.from_dict 输入必须是对象")
        extra = set(data) - set(cls.__dataclass_fields__)
        if extra:
            raise PlanningInputError(f"SubjectStep 未知字段：{sorted(extra)}")
        try:
            return cls(**{k: (tuple(data[k]) if k in ("path", "visible_basis") and k in data else data[k])
                         for k in data})
        except TypeError as e:
            raise PlanningInputError(f"SubjectStep 缺字段：{e}") from e


__all__ = [
    "SubjectPlanInput", "project_subject", "SubjectStep",
    "public_goal_projection", "public_intention_projection",
    "SELECTION_TYPES", "PUBLIC_WAIT_REASONS", "assert_no_forbidden_keys",
]
