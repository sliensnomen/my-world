"""主体侧输入构造与隔离：只收 PR04 `SubjectView`、同源 PR07 菜单、主体档案与既有目标。"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType

from simulation.cognition.view import SubjectView, _FORBIDDEN_JSON_KEYS
from simulation.opportunity import ActionRef, SubjectDecisionInput, build_subject_input

from .errors import SubjectInputError
from .ledger import GoalLedger
from .model import SubjectProfile
from .util import canon, digest, freeze_json, thaw_json


@dataclass(frozen=True)
class SubjectMotivationInput:
    """交给 `preview_decision` 与候选提议器的纯主体侧输入；不含分支 ID、后台事件编号或客观核验结论。

    用于 apply 绑定的指纹（`ledger_digest`）保存在字段与 `binding_dict()` 中，不进入交给提议器的 `to_dict()`。
    """

    subject_id: str
    perceived_time: float | int | None
    view_local_version: int
    view_fingerprint: str
    view_payload: MappingProxyType
    menu_payload: MappingProxyType
    profile: SubjectProfile
    prior_goals: tuple
    ledger_version: int
    ledger_digest: str
    review_progress: tuple = ()
    review_context_digest: str = ""
    review_cache: tuple = ()

    def __post_init__(self):
        object.__setattr__(self, "view_payload", freeze_json(dict(self.view_payload)))
        object.__setattr__(self, "menu_payload", freeze_json(dict(self.menu_payload)))
        object.__setattr__(self, "prior_goals", freeze_json(tuple(self.prior_goals)))
        object.__setattr__(self, "review_progress", tuple(sorted((str(k), str(v)) for k, v in self.review_progress)))
        object.__setattr__(self, "review_cache", tuple(sorted(
            (freeze_json(dict(item)) for item in self.review_cache), key=lambda d: d["goal_id"])))
        # R16 菜单每个 ActionRef 的 key 必须与内容字段重算一致，拒绝把申请内容配成核验名册的键
        for item in thaw_json(self.menu_payload).get("menu", ()):
            act_d = item.get("action") if isinstance(item, dict) else None
            if not isinstance(act_d, dict):
                raise SubjectInputError("PR07 菜单项缺少 action 字典")
            try:
                ar = ActionRef.from_dict(act_d)
            except Exception as e:
                raise SubjectInputError(f"菜单项 action 不是合法 PR07 ActionRef：{e}") from e
            if ar.actor != self.subject_id or ar.key() != act_d.get("key") or canon(ar.to_dict()) != canon(act_d):
                raise SubjectInputError(
                    f"菜单项行动身份与内容不一致：key={act_d.get('key')!r}，按内容重算 key={ar.key()!r}，"
                    f"action_type={ar.action_type!r}，拒绝身份错配")

    def subject_view(self) -> SubjectView:
        return SubjectView.from_dict(thaw_json(self.view_payload))

    def to_dict(self) -> dict:
        return {
            "subject_id": self.subject_id, "perceived_time": self.perceived_time,
            "view_local_version": self.view_local_version, "view_fingerprint": self.view_fingerprint,
            "view": thaw_json(self.view_payload), "menu": thaw_json(self.menu_payload),
            "profile": self.profile.to_dict(), "prior_goals": thaw_json(self.prior_goals),
            "ledger_version": self.ledger_version,
            "review_progress": [[k, v] for k, v in self.review_progress],
            "review_context_digest": self.review_context_digest,
            "review_cache": thaw_json(self.review_cache),
        }

    @classmethod
    def from_dict(cls, d: dict) -> "SubjectMotivationInput":
        from .model import SubjectProfile, Responsibility
        pd = d["profile"]
        prof = SubjectProfile(
            subject_id=pd["subject_id"], roles=tuple(pd["roles"]), social_positions=tuple(pd["social_positions"]),
            relations=tuple((r[0], r[1]) for r in pd["relations"]),
            responsibilities=tuple(Responsibility(r["tag"], r["label"], r["object_id"], r["deadline"], r["source_tag"], r["source_ref"])
                                   for r in pd["responsibilities"]),
            bottom_lines=tuple(pd["bottom_lines"]), risk_preference=pd["risk_preference"],
            priority_order=tuple(pd["priority_order"]), known_institutions=tuple(pd["known_institutions"]),
            known_object_ids=tuple(pd["known_object_ids"]), sources=tuple((s[0], s[1]) for s in pd["sources"]),
            version=pd["version"],
        )
        obj = cls(
            subject_id=d["subject_id"], perceived_time=d["perceived_time"],
            view_local_version=d["view_local_version"], view_fingerprint=d["view_fingerprint"],
            view_payload=d["view"], menu_payload=d["menu"], profile=prof,
            prior_goals=tuple(d["prior_goals"]), ledger_version=d["ledger_version"], ledger_digest=d.get("ledger_digest", ""),
            review_progress=tuple(tuple(x) for x in d.get("review_progress", ())),
            review_context_digest=d.get("review_context_digest", ""),
            review_cache=tuple(d.get("review_cache", ())),
        )
        _assert_clean_subject_payload(obj.to_dict())
        return obj

    def binding_dict(self) -> dict:
        """后台提交绑定凭据字典（含 `ledger_digest`），只用于预览/应用绑定，不交给提议器或外部策略回调。"""
        return {**self.to_dict(), "ledger_digest": self.ledger_digest}

    def input_digest(self) -> str:
        return digest(self.binding_dict())


def build_motivation_input(view: SubjectView, pr07_menu: SubjectDecisionInput,
                           profile: SubjectProfile, ledger: GoalLedger, *,
                           known_methods=(), subjective_rules=()) -> SubjectMotivationInput:
    """构造主体侧输入并做严格隔离核验。

    - `view` 必须是 PR04 `SubjectView`（拒绝传入 `Runtime`/`Branch`/后台有效世界对象）。
    - `pr07_menu` 必须与「用当前 `view` 和声明的 `known_methods`/`subjective_rules` 重新调 PR07
      `build_subject_input` 构造出的菜单」逐字节 JSON 相等：同时杜绝传错人、拼接旧菜单、改菜单项或塞入未知指称。
    - `profile`、`ledger` 及账本内目标的主体必须与 `view.subject_id` 完全一致。
    - 输出 `to_dict()` 不含后台分支 ID 或 PR04 禁带的后台字段键。
    """
    if not isinstance(view, SubjectView):
        raise SubjectInputError(f"build_motivation_input 只接受 PR04 SubjectView，拒绝 {type(view).__name__}")
    if not isinstance(pr07_menu, SubjectDecisionInput):
        raise SubjectInputError("pr07_menu 必须是 PR07 build_subject_input 产出的 SubjectDecisionInput")
    if not isinstance(profile, SubjectProfile) or not isinstance(ledger, GoalLedger):
        raise SubjectInputError("profile 必须是 SubjectProfile 且 ledger 必须是 GoalLedger")
    if profile.subject_id != view.subject_id:
        raise SubjectInputError(f"主体档案 subject_id={profile.subject_id!r} 与视图 {view.subject_id!r} 不一致")
    if ledger.subject_id != view.subject_id:
        raise SubjectInputError(f"目标账本主体 {ledger.subject_id!r} 与视图 {view.subject_id!r} 不一致")
    if pr07_menu.subject_id != view.subject_id:
        raise SubjectInputError(f"PR07 菜单主体 {pr07_menu.subject_id!r} 与视图 {view.subject_id!r} 不一致")
    for e in ledger.entries:
        if e.goal.subject_id != view.subject_id:
            raise SubjectInputError(f"账本含其他主体 {e.goal.subject_id!r} 的目标")

    rebuilt = build_subject_input(view, known_methods, subjective_rules)
    if rebuilt.to_json() != pr07_menu.to_json():
        raise SubjectInputError(
            "PR07 菜单与当前 SubjectView 及声明的 known_methods/subjective_rules 不一致："
            "拒绝拼接旧菜单、拼接他角色菜单或向菜单伪造不可见指称")

    prior_goals = tuple(e.to_dict() for e in ledger.entries)
    inp = SubjectMotivationInput(
        subject_id=view.subject_id, perceived_time=view.perceived_time,
        view_local_version=view.local_version, view_fingerprint=view.fingerprint(),
        view_payload=view.to_dict(), menu_payload=pr07_menu.to_dict(), profile=profile,
        prior_goals=prior_goals, ledger_version=ledger.ledger_version, ledger_digest=ledger.content_digest(),
        review_progress=tuple(ledger.review_progress), review_context_digest=ledger.review_context_digest,
        review_cache=ledger.review_cache,
    )
    _assert_clean_subject_payload(inp.to_dict())
    return inp


def _assert_clean_subject_payload(payload: dict) -> None:
    bad_keys = set(_FORBIDDEN_JSON_KEYS) | {"history_ref", "branch_id", "parent_history_id", "origin_id"}
    stack = [payload]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for k, v in node.items():
                if k in bad_keys:
                    raise SubjectInputError(f"主体侧输入不允许携带后台键 {k!r}")
                stack.append(v)
        elif isinstance(node, (list, tuple)):
            stack.extend(node)
