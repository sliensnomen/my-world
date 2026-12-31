"""PR09 计划配套检查点：同一时刻组合 PR08 世界/目标配套检查点与计划书快照；新代次恢复并核对前缀。"""
from __future__ import annotations

from dataclasses import dataclass

from simulation.history import Branch, HistoryManager
from simulation.motivation import (GoalTemplate, MethodInfo, MotivationBook, MotivationStrategy,
                                   SubjectProfile)
from simulation.motivation.checkpoint import (PairedCheckpoint, restore_ledgers_for_branch,
                                              save_paired_checkpoint, verify_paired_checkpoint)
from simulation.motivation.model import Responsibility
from simulation.opportunity import KnownMethod, Window

from .bindings import EffectBinding
from .errors import (PendingReconciliationError, PlanCheckpointError, PlanningCrossBranchError,
                     SessionFrozenError, TemplateCompileError)
from .model import PlanBook, PlanTemplate, canon, digest, freeze_strict, thaw
from .session import PlanSession, SessionConfig, _plan_checkpoint_origins
from .templates import TemplateRegistry

BUNDLE_FORMAT = "canonlint-pr09-plan-checkpoint-v1"


def _goal_templates_from_dict(gd: dict) -> GoalTemplate:
    d = dict(gd)
    d["trigger_beliefs"] = tuple(tuple(x) for x in d.get("trigger_beliefs", ()))
    d["reconsider_beliefs"] = tuple(tuple(x) for x in d.get("reconsider_beliefs", ()))
    d["method_ids"] = tuple(d.get("method_ids", ()))
    d["source_refs"] = tuple(d.get("source_refs", ()))
    return GoalTemplate(**d)


def _method_from_dict(md: dict) -> MethodInfo:
    d = dict(md)
    d["window"] = Window.from_dict(d["window"])
    d["params"] = tuple((x[0], x[1]) for x in d["params"])
    return MethodInfo(**d)


def _known_method_from_dict(kd: dict) -> KnownMethod:
    d = dict(kd)
    d["window"] = Window.from_dict(d["window"])
    d["params_template"] = tuple((x[0], x[1], tuple(x[2])) for x in d["params_template"])
    return KnownMethod(**d)


def _profile_from_dict(pd: dict) -> SubjectProfile:
    d = dict(pd)
    d["relations"] = tuple((x[0], x[1]) for x in d["relations"])
    d["responsibilities"] = tuple(Responsibility(**r) for r in d["responsibilities"])
    d["roles"] = tuple(d["roles"])
    d["social_positions"] = tuple(d["social_positions"])
    d["bottom_lines"] = tuple(d["bottom_lines"])
    d["priority_order"] = tuple(d["priority_order"])
    d["known_institutions"] = tuple(d["known_institutions"])
    d["known_object_ids"] = tuple(d["known_object_ids"])
    d["sources"] = tuple((x[0], x[1]) for x in d["sources"])
    return SubjectProfile(**d)


def config_semantic_digest(config: SessionConfig) -> str:
    """角色/档案/目标模板/方法/绑定/已学清单/预算容量/配置版本的语义摘要（不含后台实例 ID）。"""
    gt_map = {sid: [g.public_dict() for g in gts] for sid, gts in config.goal_templates_by_subject}
    return digest({
        "profiles": [p.to_dict() for p in config.profiles],
        "goal_templates": gt_map,
        "methods": [m.to_dict() for m in config.methods],
        "known_methods": [k.public_dict() for k in config.known_methods],
        "strategy": config.strategy.public_dict(),
        "bindings": [b.to_dict() for b in config.bindings],
        "repertoire": [list(r) for r in config.repertoire],
        "time_capacity": config.time_capacity,
        "review_budget": config.review_budget,
        "role_config_version": config.role_config_version,
    })


def serialize_config(config: SessionConfig) -> dict:
    return {
        "profiles": [p.to_dict() for p in config.profiles],
        "goal_templates_by_subject": [[sid, [g.public_dict() for g in gts]] for sid, gts in config.goal_templates_by_subject],
        "methods": [m.to_dict() for m in config.methods],
        "known_methods": [k.public_dict() for k in config.known_methods],
        "strategy": config.strategy.public_dict(),
        "bindings": [b.to_dict() for b in config.bindings],
        "repertoire": [list(r) for r in config.repertoire],
        "time_capacity": config.time_capacity,
        "review_budget": config.review_budget,
        "role_config_version": config.role_config_version,
    }


def _rebuild_config_from_snapshot(snap: dict, registry: TemplateRegistry) -> SessionConfig:
    profiles = tuple(_profile_from_dict(p) for p in snap["profiles"])
    gt_bys = tuple((sid, tuple(_goal_templates_from_dict(g) for g in gts))
                   for sid, gts in snap["goal_templates_by_subject"])
    methods = tuple(_method_from_dict(m) for m in snap["methods"])
    kms = tuple(_known_method_from_dict(k) for k in snap["known_methods"])
    strategy = MotivationStrategy(**dict(snap["strategy"]))
    bindings = tuple(EffectBinding.from_dict(b) for b in snap["bindings"])
    repertoire = tuple((r[0], r[1], int(r[2]), r[3], r[4]) for r in snap["repertoire"])
    return SessionConfig(
        profiles=profiles, goal_templates_by_subject=gt_bys, methods=methods, known_methods=kms,
        strategy=strategy, plan_registry=registry, bindings=bindings, repertoire=repertoire,
        time_capacity=snap.get("time_capacity", 1), review_budget=snap.get("review_budget"),
        role_config_version=snap.get("role_config_version", 1),
    )


@dataclass(frozen=True)
class PlanCheckpointBundle:
    """PR09 计划配套包：绑定 PR08 世界/目标配套记录、计划书版本与内容、模板/角色配置版本与回执/执行前缀。"""

    plan_checkpoint_id: str
    format: str
    source_history_id: str
    world_checkpoint_id: str
    world_checkpoint_digest: str
    pair_dict: dict
    plan_book_dict: dict
    plan_book_digest: str
    goal_ledgers_digest: str
    template_registry_digest: str
    role_config_digest: str
    role_config_version: int
    config_snapshot: dict
    plan_templates: tuple
    command_prefix_digest: str
    receipt_prefix_digest: str
    execution_count: int
    execution_event_ids: tuple
    clock_now: object
    in_flight_requests: tuple
    lineage: tuple
    bundle_digest: str = ""

    def __post_init__(self):
        if self.format != BUNDLE_FORMAT:
            raise PlanCheckpointError(f"字段 bundle_format 不支持的计划配套包格式：{self.format!r}")
        object.__setattr__(self, "pair_dict", freeze_strict(dict(self.pair_dict), "pair_dict"))
        object.__setattr__(self, "plan_book_dict", freeze_strict(dict(self.plan_book_dict), "plan_book_dict"))
        object.__setattr__(self, "config_snapshot", freeze_strict(dict(self.config_snapshot), "config_snapshot"))
        object.__setattr__(self, "plan_templates", tuple(freeze_strict(dict(t), "plan_template") for t in self.plan_templates))
        object.__setattr__(self, "execution_event_ids", tuple(str(x) for x in self.execution_event_ids))
        object.__setattr__(self, "in_flight_requests", tuple((str(x[0]), str(x[1])) for x in self.in_flight_requests))
        object.__setattr__(self, "lineage", tuple((str(x[0]), x[1]) for x in self.lineage))
        expected = self.compute_digest()
        if self.bundle_digest and self.bundle_digest != expected:
            raise PlanCheckpointError("字段 bundle_tampered 计划配套包 bundle_digest 与内容不符（被篡改）")
        object.__setattr__(self, "bundle_digest", expected)

    def compute_digest(self) -> str:
        d = self.to_dict()
        d["bundle_digest"] = ""
        return digest(d)

    def paired_checkpoint(self) -> PairedCheckpoint:
        return PairedCheckpoint.from_dict(thaw(self.pair_dict))

    def plan_book(self) -> PlanBook:
        return PlanBook.from_dict(thaw(self.plan_book_dict))

    def to_dict(self) -> dict:
        return {
            "plan_checkpoint_id": self.plan_checkpoint_id, "format": self.format,
            "source_history_id": self.source_history_id, "world_checkpoint_id": self.world_checkpoint_id,
            "world_checkpoint_digest": self.world_checkpoint_digest, "pair_dict": thaw(self.pair_dict),
            "plan_book_dict": thaw(self.plan_book_dict), "plan_book_digest": self.plan_book_digest,
            "goal_ledgers_digest": self.goal_ledgers_digest,
            "template_registry_digest": self.template_registry_digest,
            "role_config_digest": self.role_config_digest, "role_config_version": self.role_config_version,
            "config_snapshot": thaw(self.config_snapshot),
            "plan_templates": [thaw(t) for t in self.plan_templates],
            "command_prefix_digest": self.command_prefix_digest,
            "receipt_prefix_digest": self.receipt_prefix_digest,
            "execution_count": self.execution_count,
            "execution_event_ids": list(self.execution_event_ids),
            "clock_now": self.clock_now,
            "in_flight_requests": [list(x) for x in self.in_flight_requests],
            "lineage": [list(x) for x in self.lineage],
            "bundle_digest": self.bundle_digest,
        }

    def to_json(self) -> str:
        return canon(self.to_dict())

    @classmethod
    def from_dict(cls, data) -> "PlanCheckpointBundle":
        if not isinstance(data, dict):
            raise PlanCheckpointError("PlanCheckpointBundle.from_dict 输入必须是对象")
        extra = set(data) - set(cls.__dataclass_fields__)
        if extra:
            raise PlanCheckpointError(f"PlanCheckpointBundle 未知字段：{sorted(extra)}")
        try:
            return cls(**{k: data[k] for k in cls.__dataclass_fields__ if k in data})
        except TypeError as e:
            raise PlanCheckpointError(f"PlanCheckpointBundle 缺字段：{e}") from e


def verify_plan_receipts_against_branch(receipts, branch, *, exec_records=None) -> dict:
    """保存与恢复共用的回执前缀/引用检查：区分尝试 ID、业务结果与正式提交记录引用。

    - 仅 `Committed` 回执必须对应执行前缀中同 event_id、同提案内容摘要、同 sequence 的正式记录；
    - `Rejected`/`Unresolved`/`Conflict` 回执保留尝试回执与结果，不要求存在正式记录，且其提案 event_id 不得出现在已提交账本中；
    - `message` 回执对应 PR04 消息信封存在；纯进度回执不带外部引用。
    """
    if not isinstance(branch, Branch):
        raise PlanCheckpointError("字段 fork_plan_prefix 回执核对目标必须是 PR05 Branch")
    recs = tuple(branch.runtime.execution_records()) if exec_records is None else tuple(exec_records)
    exec_by_id = {r.event_id.value: r for r in recs}
    all_exec_lookup_ids = {r.event_id.value for r in branch.runtime.execution_records()}
    msg_ids = {m.message_id for m in branch.cognition.messages()}

    r_list = tuple(receipts)
    cids = [r.command_id for r in r_list]
    if len(set(cids)) != len(cids):
        raise PlanCheckpointError("字段 plan_checkpoint_receipt_prefix 回执中含重复 command_id")
    ev_ids = [r.event_id for r in r_list if r.effect_kind == "event"]
    if len(set(ev_ids)) != len(ev_ids):
        raise PlanCheckpointError("字段 fork_plan_prefix 事件回执含重复提案 event_id")
    m_ids = [r.message_id for r in r_list if r.effect_kind == "message"]
    if len(set(m_ids)) != len(m_ids):
        raise PlanCheckpointError("字段 fork_plan_prefix 消息回执含重复 message_id")

    committed_count = 0
    noncommit_count = 0
    msg_count = 0
    for r in r_list:
        if r.effect_kind == "progress":
            continue
        if r.effect_kind == "message":
            if r.message_id not in msg_ids:
                raise PlanCheckpointError(f"字段 fork_plan_prefix 回执消息 {r.message_id} 不在检查点消息前缀中")
            msg_count += 1
            continue

        # event 尝试回执
        if r.result == "Committed":
            if r.committed_event_id != r.event_id or r.external_sequence is None:
                raise PlanCheckpointError(f"字段 receipt_commit_ref Committed 回执缺少正式记录引用：{r.event_id}")
            rec = exec_by_id.get(r.event_id)
            if rec is None or branch.runtime.execution_lookup(r.event_id) is None:
                raise PlanCheckpointError(
                    f"字段 receipt_commit_missing Committed 回执缺少对应正式提交记录或不在前缀内：event={r.event_id}")
            if rec.sequence != r.external_sequence:
                raise PlanCheckpointError(
                    f"字段 receipt_commit_sequence 正式记录序号不符：回执 {r.external_sequence} 实际 {rec.sequence}")
            recomputed_eff_digest = digest({"kind": "event", "proposal": rec.proposal.to_dict()})
            if not r.effect_digest or r.effect_digest != recomputed_eff_digest:
                raise PlanCheckpointError(
                    f"字段 receipt_commit_content Committed 正式记录提案内容与回执 effect_digest 不符：{r.event_id}")
            committed_count += 1
        else:
            if r.result not in ("Rejected", "Unresolved", "Conflict"):
                raise PlanCheckpointError(f"字段 fork_plan_prefix 未知非提交回执结果 {r.result!r}")
            if r.committed_event_id is not None or r.external_sequence is not None:
                raise PlanCheckpointError(f"字段 receipt_noncommit_ref 非 Committed 回执冒领了正式提交引用：{r.event_id}")
            if r.event_id in exec_by_id or r.event_id in all_exec_lookup_ids or branch.runtime.execution_lookup(r.event_id) is not None:
                raise PlanCheckpointError(
                    f"字段 receipt_noncommit_ref 非 Committed 尝试提案 event_id 却出现在已提交账本（冒领提交）：{r.event_id}")
            noncommit_count += 1

    return {"checked": len(r_list), "committed_verified": committed_count,
            "noncommit_attempts_preserved": noncommit_count, "messages_verified": msg_count}


def _manager_bundles(manager, *, create=False) -> dict:
    reg = getattr(manager, "_pr09_plan_bundles", None)
    if reg is None:
        if not create:
            return {}
        reg = {}
        setattr(manager, "_pr09_plan_bundles", reg)
    return reg


def save_plan_checkpoint(session, *, reason: str = "PR09 配套检查点") -> PlanCheckpointBundle:
    """在无待核对动作、会话活跃时，同一次采集世界检查点、目标账本配套记录与计划书快照。"""
    if not isinstance(session, PlanSession):
        raise PlanCheckpointError(f"save_plan_checkpoint 只接受 PlanSession，得到 {type(session).__name__}")
    manager = session._manager
    branch = session._branch
    holder = session._holder()
    with holder.lock:
        session._assert_session_current()
        session._assert_branch_active()
        if session.has_pending_reconciliation:
            raise PendingReconciliationError("字段 pending_reconciliation 存在待核对尝试，禁止保存配套检查点")

        plan_book = session.plan_book
        ledgers = tuple(l for _, l in sorted(session.goal_book.ledgers.items()))
        if any(l.history_ref != session.history_id for l in ledgers):
            raise PlanCheckpointError("会话目标书中含绑定其他分支的账本，拒绝保存配套")

        verify_plan_receipts_against_branch(plan_book.receipts, branch)
        pair = save_paired_checkpoint(manager, branch, ledgers, reason=reason)
        rt = branch.runtime
        exec_records = tuple(rt.execution_records())
        exec_ids = tuple(r.event_id.value for r in exec_records)
        req_pairs = tuple((i.plan_id, i.request_code) for i in plan_book.instances
                          if i.request_code is not None and i.status in ("active", "pending_review"))
        lineage = tuple((i.plan_id, i.supersedes) for i in plan_book.instances)

        bundle = PlanCheckpointBundle(
            plan_checkpoint_id="", format=BUNDLE_FORMAT,
            source_history_id=str(branch.history_id),
            world_checkpoint_id=pair.world_checkpoint_id,
            world_checkpoint_digest=pair.world_checkpoint_digest,
            pair_dict=pair.to_dict(), plan_book_dict=plan_book.to_dict(),
            plan_book_digest=plan_book.digest(),
            goal_ledgers_digest=digest({l.subject_id: l.content_digest() for l in ledgers}),
            template_registry_digest=session.config.plan_registry.digest(),
            role_config_digest=config_semantic_digest(session.config),
            role_config_version=session.config.role_config_version,
            config_snapshot=serialize_config(session.config),
            plan_templates=tuple(t.to_dict() for t in session.config.plan_registry.all()),
            command_prefix_digest=digest([r.command_id for r in plan_book.receipts]),
            receipt_prefix_digest=digest([r.to_dict() for r in plan_book.receipts]),
            execution_count=len(exec_ids), execution_event_ids=exec_ids,
            clock_now=branch.runtime.clock().now,
            in_flight_requests=tuple(sorted(req_pairs)), lineage=lineage,
        )
        # plan_checkpoint_id 按具体内容与世界检查点身份生成，不只用世界摘要
        pcp_id = f"pkpt-{digest(['pr09-plan-cp-id', bundle.compute_digest(), pair.world_checkpoint_id])[:24]}"
        object.__setattr__(bundle, "plan_checkpoint_id", pcp_id)
        object.__setattr__(bundle, "bundle_digest", bundle.compute_digest())
        reg = _manager_bundles(manager, create=True)
        reg[bundle.plan_checkpoint_id] = bundle
        _plan_checkpoint_origins(manager, create=True)[pair.world_checkpoint_id] = str(branch.history_id)
        return bundle


def restore_plan_session(manager, branch, bundle: PlanCheckpointBundle, *, config=None) -> PlanSession:
    """按配套核验恢复到当前分支：验证 PR08 pair、计划/目标/执行/消息前缀后生成新会话代次，旧会话与旧票作废。"""
    if not isinstance(manager, HistoryManager):
        raise PlanningCrossBranchError("restore_plan_session 的 manager 必须是 HistoryManager")
    if not isinstance(branch, Branch):
        raise PlanCheckpointError("字段 checkpoint_manager_mismatch 目标 branch 必须是 PR05 Branch")
    try:
        reg_branch = manager.get(branch.history_id)
    except Exception as e:
        raise PlanCheckpointError(f"字段 checkpoint_manager_mismatch 分支不在该管理器：{e}") from e
    if reg_branch is not branch:
        raise PlanCheckpointError("字段 checkpoint_manager_mismatch 传入分支不是管理器当前登记的分支实例")
    if not isinstance(bundle, PlanCheckpointBundle):
        raise PlanCheckpointError(f"bundle 必须是 PlanCheckpointBundle，得到 {type(bundle).__name__}")
    if bundle.compute_digest() != bundle.bundle_digest:
        raise PlanCheckpointError("字段 bundle_tampered bundle_digest 与内容不符")
    if branch.lifecycle != "active" or branch.read_only:
        raise SessionFrozenError(f"目标分支 {branch.history_id} 当前非活跃可写状态，恢复前请先 resume")

    # 按具体计划检查点 ID 查管理器内登记；同名不同管理器或未登记伪造包直接拒绝
    reg = _manager_bundles(manager, create=False)
    registered = reg.get(bundle.plan_checkpoint_id)
    if registered is None:
        raise PlanCheckpointError("字段 checkpoint_manager_mismatch 计划检查点 ID 未在本管理器登记（拒绝异管理器或事后伪造包）")
    if registered.bundle_digest != bundle.bundle_digest or canon(registered.to_dict()) != canon(bundle.to_dict()):
        raise PlanCheckpointError("字段 plan_checkpoint_id_mismatch 同一计划检查点 ID 对应内容被替换")

    try:
        pair = bundle.paired_checkpoint()
        plan_book = bundle.plan_book()
    except Exception as e:
        raise PlanCheckpointError(f"字段 plan_checkpoint_bundle 内嵌 pair/plan_book 损坏：{e}") from e

    if (bundle.world_checkpoint_id != pair.world_checkpoint_id or
            bundle.world_checkpoint_digest != pair.world_checkpoint_digest or
            bundle.plan_book_digest != plan_book.digest()):
        raise PlanCheckpointError("字段 bundle_binding 计划包绑定的世界检查点或计划书摘要字段不一致")
    if bundle.receipt_prefix_digest != digest([r.to_dict() for r in plan_book.receipts]) or \
            bundle.command_prefix_digest != digest([r.command_id for r in plan_book.receipts]):
        raise PlanCheckpointError("字段 plan_checkpoint_receipt_prefix 回执前缀摘要与计划书不符")

    # 模板库与角色配置版本核验
    try:
        snap = thaw(bundle.config_snapshot)
        bindings_t = tuple(EffectBinding.from_dict(b) for b in snap["bindings"])
        methods_t = tuple(_method_from_dict(m) for m in snap["methods"])
        registry = TemplateRegistry(methods=methods_t, bindings=bindings_t)
        for tdict in thaw(bundle.plan_templates):
            registry.register(PlanTemplate.from_dict(tdict))
        if registry.digest() != bundle.template_registry_digest:
            raise PlanCheckpointError("字段 plan_checkpoint_template_version 模板库内容/版本摘要与检查点登记不符")
        rebuilt_config = _rebuild_config_from_snapshot(snap, registry)
        if config_semantic_digest(rebuilt_config) != bundle.role_config_digest:
            raise PlanCheckpointError("字段 plan_checkpoint_config_digest 角色/方法/策略配置摘要与检查点不符")
    except PlanCheckpointError:
        raise
    except (TemplateCompileError, ValueError, KeyError, TypeError) as e:
        raise PlanCheckpointError(f"字段 plan_checkpoint_config 模板或角色配置恢复核验失败：{e}") from e

    if config is not None:
        if not isinstance(config, SessionConfig) or config_semantic_digest(config) != bundle.role_config_digest or \
                config.plan_registry.digest() != bundle.template_registry_digest:
            raise PlanCheckpointError("字段 plan_checkpoint_config_mismatch 调用者给定配置/模板版本与检查点不符")

    # PR08 世界/目标配套核验（含旧 PR05 快照缺目标配套材料时明确报错，绝不默认空账本恢复）
    expected_sids = tuple(sorted(p.subject_id for p in rebuilt_config.profiles))
    try:
        base_ledgers = verify_paired_checkpoint(manager, pair)
        restored_ledgers = restore_ledgers_for_branch(manager, pair, branch, subjects=expected_sids)
    except Exception as e:
        raise PlanCheckpointError(f"字段 plan_checkpoint_pair 世界目标配套或前缀核验失败：{e}") from e

    base_led_digest = digest({sid: base_ledgers[sid].content_digest() for sid in sorted(base_ledgers)})
    if base_led_digest != bundle.goal_ledgers_digest:
        raise PlanCheckpointError("字段 plan_checkpoint_goal_digest 目标集合摘要与配套包声明不符")

    # 执行前缀、消息前缀、回执与计划实例逐条核对
    runtime_records = tuple(branch.runtime.execution_records())
    exec_ids_now = [r.event_id.value for r in runtime_records]
    if len(exec_ids_now) < bundle.execution_count or \
            exec_ids_now[:bundle.execution_count] != list(bundle.execution_event_ids):
        raise PlanCheckpointError("字段 fork_plan_prefix 分支正式执行前缀不包含检查点登记前缀")
    verify_plan_receipts_against_branch(plan_book.receipts, branch,
                                        exec_records=runtime_records[:bundle.execution_count])

    plan_ids = {i.plan_id for i in plan_book.instances}
    for inst in plan_book.instances:
        if inst.owner_id not in restored_ledgers:
            raise PlanCheckpointError(f"字段 plan_checkpoint_goal_binding 计划所属主体 {inst.owner_id} 账本缺失")
        ledger = restored_ledgers[inst.owner_id]
        if inst.goal_id not in {e.goal_id for e in ledger.entries}:
            raise PlanCheckpointError(f"字段 plan_checkpoint_goal_binding 计划目标 {inst.goal_id} 不在主体恢复账本中（可能交换了账本）")
        try:
            tpl_i = registry.get(inst.template_id, inst.template_version)
        except Exception as e:
            raise PlanCheckpointError(f"字段 plan_checkpoint_template_version 实例固定模板版本未注册：{e}") from e
        if tpl_i.digest() != inst.template_digest:
            raise PlanCheckpointError(f"字段 plan_checkpoint_template_version 实例模板摘要与注册模板不符（plan={inst.plan_id}）")
        if inst.supersedes is not None and inst.supersedes not in plan_ids:
            raise PlanCheckpointError(f"字段 plan_checkpoint_lineage supersedes 指向不存在的旧计划 {inst.supersedes}")

    # supersedes 链无环检查
    parent_of = {i.plan_id: i.supersedes for i in plan_book.instances}
    for start_pid in plan_ids:
        slow, fast = start_pid, start_pid
        while True:
            slow = parent_of.get(slow)
            fast = parent_of.get(fast)
            fast = parent_of.get(fast) if fast is not None else None
            if slow is None or fast is None:
                break
            if slow == fast:
                raise PlanCheckpointError("字段 plan_checkpoint_lineage supersedes 链存在循环")

    goal_book = MotivationBook(str(branch.history_id), restored_ledgers, {})
    return PlanSession._install_restored(manager, branch, rebuilt_config, goal_book, plan_book,
                                         bundle.plan_checkpoint_id)


__all__ = ["PlanCheckpointBundle", "save_plan_checkpoint", "restore_plan_session", "config_semantic_digest", "verify_plan_receipts_against_branch"]
