"""组织目标提议、授权批准/拒绝与权限核验（V1 简化流程；显式标为 `scenario-adapter`）。

个人提议不等于组织决定；统计群体（如全体职员标签）没有自动统一意志；秘密撤权只改变制度权限表，
不提前改写下属 `SubjectView` 信念。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from simulation.cognition.view import SubjectView

from .errors import AuthorizationError, MotivationError
from .model import GoalSpec
from .util import digest, freeze_json, thaw_json

ORG_DECIDE_PERMISSION = "decide_org_goal"
ORG_ADAPTER_BOUNDARY = "scenario-adapter"


@dataclass(frozen=True)
class AuthorizationTable:
    """不可变授权表（显式场景适配器）：(组织, 权限, 主体) 授权三元组与版本。"""

    version: int
    grants: tuple = ()
    boundary: str = ORG_ADAPTER_BOUNDARY

    def __post_init__(self):
        if self.boundary != ORG_ADAPTER_BOUNDARY:
            raise MotivationError(f"组织权限表边界标记必须保持 {ORG_ADAPTER_BOUNDARY}")
        cleaned = set()
        for item in self.grants:
            if len(item) != 3 or not all(isinstance(x, str) and x for x in item):
                raise MotivationError(f"授权项必须是 (组织, 权限, 主体) 非空字符串三元组：{item!r}")
            cleaned.add(tuple(item))
        object.__setattr__(self, "grants", tuple(sorted(cleaned)))

    def has_permission(self, organization_id: str, permission: str, subject_id: str) -> bool:
        return (organization_id, permission, subject_id) in self.grants

    def with_grant(self, organization_id: str, permission: str, subject_id: str) -> "AuthorizationTable":
        return AuthorizationTable(self.version + 1, tuple(self.grants) + ((organization_id, permission, subject_id),))

    def without_grant(self, organization_id: str, permission: str, subject_id: str) -> "AuthorizationTable":
        return AuthorizationTable(
            self.version + 1,
            tuple(g for g in self.grants if g != (organization_id, permission, subject_id)))

    def to_dict(self) -> dict:
        return {"version": self.version, "grants": [list(g) for g in self.grants], "boundary": self.boundary}


@dataclass(frozen=True)
class OrgGoalProposal:
    """个人向组织提出的目标提议；`status='proposed'` 只是提议，不是组织决定。"""

    proposal_id: str
    organization_id: str
    proposer_id: str
    goal: GoalSpec
    statement: str
    source_ref: str
    status: str = "proposed"  # proposed / approved / rejected / unauthorized
    decided_by: str | None = None
    org_goal_adopted: bool = False
    authorization_source_version: int | None = None
    decision_basis: str | None = None

    def __post_init__(self):
        if self.status not in ("proposed", "approved", "rejected", "unauthorized"):
            raise MotivationError(f"非法组织提议状态：{self.status!r}")
        if self.status == "proposed" and self.org_goal_adopted:
            raise MotivationError("status=proposed 的个人提议不得直接标成组织目标已采纳")

    @property
    def is_authorized_org_decision(self) -> bool:
        """是否为有权主体作出的正式组织决定（批准或明确拒绝均是有权决定；未授权尝试不算）。"""
        return self.status in ("approved", "rejected")

    def to_dict(self) -> dict:
        return {
            "proposal_id": self.proposal_id, "organization_id": self.organization_id,
            "proposer_id": self.proposer_id, "goal": self.goal.to_dict(), "statement": self.statement,
            "source_ref": self.source_ref, "status": self.status, "decided_by": self.decided_by,
            "org_goal_adopted": self.org_goal_adopted, "is_authorized_org_decision": self.is_authorized_org_decision,
            "authorization_source_version": self.authorization_source_version,
            "decision_basis": self.decision_basis, "boundary": ORG_ADAPTER_BOUNDARY,
        }


def _goal_from_dict(d: dict) -> GoalSpec:
    return GoalSpec(
        subject_id=d["subject_id"], goal_type=d["goal_type"], object_id=d["object_id"],
        axis=d["axis"], expected_value=d["expected_value"], deadline=d["deadline"],
        window_start=d["window_start"], window_end=d["window_end"], source_tags=tuple(d["source_tags"]),
        sources=tuple(d["sources"]), template_id=d["template_id"], template_version=d["template_version"],
        wording=d["wording"], priority_tag=d["priority_tag"], method_ids=tuple(d["method_ids"]),
        remedy_of_goal_id=d.get("remedy_of_goal_id"),
    )


def org_proposal_from_dict(d: dict) -> OrgGoalProposal:
    return OrgGoalProposal(
        proposal_id=d["proposal_id"], organization_id=d["organization_id"], proposer_id=d["proposer_id"],
        goal=_goal_from_dict(d["goal"]), statement=d["statement"], source_ref=d["source_ref"],
        status=d["status"], decided_by=d.get("decided_by"), org_goal_adopted=d.get("org_goal_adopted", False),
        authorization_source_version=d.get("authorization_source_version"), decision_basis=d.get("decision_basis"),
    )


def propose_org_goal(proposer_view, *, organization_id: str, goal: GoalSpec,
                     statement: str = "", source_ref: str = "", label: str = "p1") -> OrgGoalProposal:
    if not isinstance(proposer_view, SubjectView):
        raise AuthorizationError("propose_org_goal 的 proposer_view 必须是提议者本人的 SubjectView")
    if not isinstance(goal, GoalSpec) or not organization_id or not source_ref:
        raise AuthorizationError("组织提议需要有效 GoalSpec、非空 organization_id 与可追溯 source_ref")
    proposer = proposer_view.subject_id
    pid = digest(["org-proposal", organization_id, proposer, goal.goal_id, label])
    return OrgGoalProposal(
        proposal_id=pid, organization_id=organization_id, proposer_id=proposer, goal=goal,
        statement=statement or f"{proposer} 提议 {goal.axis}={goal.expected_value}", source_ref=source_ref,
        status="proposed", org_goal_adopted=False)


def decide_org_proposal(proposal: OrgGoalProposal, *, decision: str, decider_view_or_id,
                        authorization_table: AuthorizationTable) -> OrgGoalProposal:
    """有权批准者批准或拒绝；无权限/已失去权限返回 `status='unauthorized'` 记录且不使组织目标成立。

    - decision='approve' 且有权 → status='approved' 且 `org_goal_adopted=True`（正式成立组织目标）。
    - decision='reject' 且有权 → status='rejected' 且 `org_goal_adopted=False`（拒绝决定成立，提议目标不成为组织目标）。
    - 无权限（含秘密撤权后权限表中已撤销、或个人提议者自批）→ status='unauthorized'，三字段全不生效。
    """
    if not isinstance(proposal, OrgGoalProposal) or not isinstance(authorization_table, AuthorizationTable):
        raise AuthorizationError("decide_org_proposal 参数类型不符")
    if decision not in ("approve", "reject"):
        raise AuthorizationError("decision 只能是 approve 或 reject")
    decider_id = decider_view_or_id.subject_id if isinstance(decider_view_or_id, SubjectView) else str(decider_view_or_id)
    if not decider_id:
        raise AuthorizationError("审批者主体标识不得为空")

    granted = authorization_table.has_permission(
        proposal.organization_id, ORG_DECIDE_PERMISSION, decider_id)
    if not granted:
        return replace(proposal, status="unauthorized", decided_by=decider_id, org_goal_adopted=False,
                       authorization_source_version=authorization_table.version,
                       decision_basis="permission_missing_or_revoked")

    if decision == "approve":
        return replace(proposal, status="approved", decided_by=decider_id, org_goal_adopted=True,
                       authorization_source_version=authorization_table.version,
                       decision_basis="authorized_approve")
    return replace(proposal, status="rejected", decided_by=decider_id, org_goal_adopted=False,
                   authorization_source_version=authorization_table.version,
                   decision_basis="authorized_reject")


def collective_group_commitment(group_label: str, decision_record: OrgGoalProposal | None) -> tuple:
    """群体层面只有在存在正式授权的组织批准记录时才承认组织承诺；无授权决定时返回空元组。"""
    if decision_record is None or not (
            isinstance(decision_record, OrgGoalProposal) and decision_record.status == "approved"
            and decision_record.org_goal_adopted and decision_record.is_authorized_org_decision):
        return ()
    return ((group_label, decision_record.proposal_id, decision_record.decided_by),)


def validate_org_decision(record, authorization_table: AuthorizationTable) -> str | None:
    """核验组织批准决定是否确有授权来源且字段自洽；合法返回 None，否则返回具体原因码。"""
    if not isinstance(record, OrgGoalProposal):
        return "not_org_record"
    if record.org_goal_adopted:
        if record.status != "approved":
            return "adopted_without_approved_status"
        if not record.decided_by or not authorization_table.has_permission(
                record.organization_id, ORG_DECIDE_PERMISSION, record.decided_by):
            return "approver_not_authorized_in_table"
        if record.authorization_source_version != authorization_table.version:
            return "authorization_version_mismatch"
        return None
    if record.status == "approved":
        return "approved_status_without_adoption_flag"
    return None
