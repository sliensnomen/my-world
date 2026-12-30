"""主体侧决策输入构造：只读 SubjectView 与公开已知方法/主观规则，菜单不带后台真相。"""
from __future__ import annotations

from dataclasses import dataclass
from itertools import product
from types import MappingProxyType

from simulation import Status
from simulation.cognition.view import SubjectView
from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json

from .errors import PerspectiveError
from .model import ActionRef, Window
from .perspectives import SubjectiveRule, subjective_perspective
from .records import thaw_json, _freeze_json

PARAM_KINDS = ("literal", "known_referents", "self")


@dataclass(frozen=True)
class KnownMethod:
    """主体已知的行动方式声明：参数取值来源显式声明，实体引用只从主体已知指称中取。"""

    action_type: str
    label: str
    window: Window
    stage: str = "current"
    params_template: tuple = ()
    methods_version: int = 1

    def __post_init__(self):
        if not isinstance(self.action_type, str) or not self.action_type or not isinstance(self.label, str) or not self.label:
            raise PerspectiveError("KnownMethod.action_type 与 label 必须非空")
        if not isinstance(self.window, Window) or not isinstance(self.stage, str) or not self.stage:
            raise PerspectiveError("KnownMethod.window 必须是 Window，stage 非空")
        cleaned = []
        for item in self.params_template:
            if len(item) != 3 or item[1] not in PARAM_KINDS:
                raise PerspectiveError(f"params_template 项必须是 (name, kind in {PARAM_KINDS}, values)：{item!r}")
            name, kind, values = item
            if kind == "literal" and (not isinstance(values, (tuple, list)) or not values):
                raise PerspectiveError(f"literal 参数 {name} 需要非空标量列表")
            cleaned.append((name, kind, tuple(values) if values is not None else ()))
        object.__setattr__(self, "params_template", tuple(cleaned))

    def public_dict(self) -> dict:
        return {"action_type": self.action_type, "label": self.label, "window": self.window.to_dict(),
                "stage": self.stage, "params_template": [[n, k, list(v)] for n, k, v in self.params_template],
                "methods_version": self.methods_version}


def _subject_known_refs(view: SubjectView) -> tuple:
    refs = set(view.known_referent_ids())
    refs.update(group.subject for group in view.beliefs)
    refs.add(view.subject_id)
    return tuple(sorted(refs))


@dataclass(frozen=True)
class SubjectMenuItem:
    action: ActionRef
    label: str
    subjective_status: Status
    subjective_detail: str
    subjective_source: str

    def to_dict(self) -> dict:
        return {"action": self.action.to_dict(), "label": self.label,
                "subjective_status": self.subjective_status.value,
                "subjective_detail": self.subjective_detail, "subjective_source": self.subjective_source}


@dataclass(frozen=True)
class SubjectDecisionInput:
    """交给后续决策器/LLM 的序列化输入；独立构造，不含后台原因、预算或研究报告字段。"""

    subject_id: str
    experience: MappingProxyType
    menu: tuple
    rule_fingerprint: str = ""

    def __post_init__(self):
        if not isinstance(self.experience, MappingProxyType):
            object.__setattr__(self, "experience", _freeze_json(dict(self.experience)))
        object.__setattr__(self, "menu", tuple(self.menu))

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "experience": thaw_json(self.experience),
            "menu": [item.to_dict() for item in self.menu], "rule_fingerprint": self.rule_fingerprint,
        }

    def to_json(self) -> str:
        return canonical_json(self.to_dict())

    def fingerprint(self) -> str:
        return content_fingerprint(self.to_json())


def build_subject_input(view: SubjectView, known_methods, subjective_rules=()) -> SubjectDecisionInput:
    """只从 SubjectView、公开已知方法声明与主观规则构造主体侧菜单；主观未知或客观会败都不删已知尝试。"""
    if not isinstance(view, SubjectView):
        raise PerspectiveError("build_subject_input 只接受 PR04 SubjectView，禁止传入 Runtime/Branch/研究报告")
    known_refs = _subject_known_refs(view)
    known_set = set(known_refs)
    items = []
    methods_sorted = sorted(known_methods, key=lambda m: (m.action_type, m.label, m.methods_version))
    for method in methods_sorted:
        if not isinstance(method, KnownMethod):
            raise PerspectiveError("known_methods 元素必须是 KnownMethod")
        option_lists = []
        for name, kind, values in method.params_template:
            if kind == "self":
                opts = (view.subject_id,)
            elif kind == "known_referents":
                opts = tuple(v for v in (values if values else known_refs) if v in known_set)
                opts = tuple(sorted(set(opts)))
            else:
                opts = tuple(values)
            option_lists.append((name, opts))
        names = [name for name, _ in option_lists]
        combos = product(*(opts for _, opts in option_lists)) if option_lists else iter(((),))
        for combo in combos:
            action = ActionRef(view.subject_id, method.action_type, tuple(zip(names, combo)),
                               method.stage, method.window)
            sp = subjective_perspective(view, action, subjective_rules)
            items.append(SubjectMenuItem(action, method.label, sp.status, sp.detail_code, sp.source))
    items.sort(key=lambda item: (item.action.action_type, canonical_json(item.action.params_dict()), item.label))
    visible_methods_meta = []
    for method in methods_sorted:
        visible_lists = []
        for name, kind, values in method.params_template:
            if kind == "self":
                opts = (view.subject_id,)
            elif kind == "known_referents":
                opts = tuple(sorted({v for v in (values if values else known_refs) if v in known_set}))
            else:
                opts = tuple(values)
            visible_lists.append((name, kind, opts))
        d = method.public_dict()
        d["params_template"] = [[n, k, list(vs)] for n, k, vs in visible_lists]
        visible_methods_meta.append(d)
    public_meta = {"methods": visible_methods_meta,
                   "rules": [r.public_dict() for r in sorted(subjective_rules, key=lambda r: (r.rule_id, r.version))]}
    return SubjectDecisionInput(view.subject_id, view.to_dict(), tuple(items),
                                content_fingerprint(canonical_json(public_meta)))


def _item_canon(item: SubjectMenuItem) -> str:
    return canonical_json(item.to_dict())


def _item_action_key(item: SubjectMenuItem) -> str:
    return canonical_json({"action": item.action.key(), "subjective": item.subjective_status.value})


@dataclass(frozen=True)
class SubjectInputComparison:
    experience_equal: bool
    menu_set_equal: bool
    menu_order_equal: bool
    subjective_equal: bool
    changed_fields: tuple
    input_equal: bool = True

    @property
    def identical(self) -> bool:
        """完整可见输入（含 experience、菜单项及顺序、主观判断与 rule_fingerprint 序列化）是否完全一致。"""
        return self.input_equal


def _subjective_map(menu) -> dict:
    return {i.action.key(): (i.subjective_status.value, i.subjective_detail, i.subjective_source) for i in menu}


def compare_subject_inputs(left: SubjectDecisionInput, right: SubjectDecisionInput) -> SubjectInputComparison:
    exp_eq = left.experience == right.experience
    left_keys = [i.action.key() for i in left.menu]
    right_keys = [i.action.key() for i in right.menu]
    set_eq = sorted(left_keys) == sorted(right_keys)
    ord_eq = left_keys == right_keys
    subj_eq = _subjective_map(left.menu) == _subjective_map(right.menu)
    input_eq = left.to_json() == right.to_json()
    changed = []
    if not exp_eq:
        changed.append("experience")
    if not set_eq:
        changed.append("menu_set")
    elif not ord_eq:
        changed.append("menu_order")
    if set_eq and not subj_eq:
        changed.append("subjective")
    if left.rule_fingerprint != right.rule_fingerprint and "rule_fingerprint" not in changed:
        changed.append("rule_fingerprint")
    return SubjectInputComparison(exp_eq, set_eq, ord_eq, subj_eq, tuple(changed), input_eq)


def experience_field_diff(left_input: SubjectDecisionInput, right_input: SubjectDecisionInput) -> tuple:
    keys = set(left_input.experience) | set(right_input.experience)
    return tuple(sorted(k for k in keys if left_input.experience.get(k) != right_input.experience.get(k)))


@dataclass(frozen=True)
class BeliefBehaviorComparison:
    belief_changed: bool
    belief_fields: tuple
    behavior_changed: bool
    menu_set_changed: bool


def compare_beliefs_and_behavior(left_view: SubjectView, right_view: SubjectView,
                                 left_input: SubjectDecisionInput, right_input: SubjectDecisionInput) -> BeliefBehaviorComparison:
    belief_fields = []
    if left_view.beliefs != right_view.beliefs:
        belief_fields.append("beliefs")
    for field in experience_field_diff(left_input, right_input):
        if field not in belief_fields and field in ("observations", "messages", "revisions"):
            belief_fields.append(field)
    cmp = compare_subject_inputs(left_input, right_input)
    menu_set_changed = not cmp.menu_set_equal
    return BeliefBehaviorComparison(bool(belief_fields), tuple(belief_fields), menu_set_changed, menu_set_changed)


def select_first(input_or_menu):
    menu = input_or_menu.menu if isinstance(input_or_menu, SubjectDecisionInput) else tuple(input_or_menu)
    return menu[0] if menu else None


def select_by_label(input_or_menu, label: str):
    menu = input_or_menu.menu if isinstance(input_or_menu, SubjectDecisionInput) else tuple(input_or_menu)
    return next((item for item in menu if item.label == label), None)
