"""PR10 配套检查点：绑定 PR09 原配套包、调度前缀、消费记录与恢复前语义核验。

先完成全部格式/摘要/内层配置/世界检查点/时钟/消费一致性语义校验与管理器登记校验，
再调用 PR09 restore_plan_session 与 PR05 分支状态做任何业务安装；绝不新建空计划冒充恢复。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, replace

from simulation.history import Branch, HistoryManager
from simulation.planning import PlanCheckpointBundle, restore_plan_session
from simulation.planning.checkpoint import config_semantic_digest, save_plan_checkpoint
from simulation.planning.model import digest

from . import agenda
from .errors import SchedulingCheckpointError, SchedulingInputError, SchedulingStateError
from .model import ExternalInput, RunnerConfig, WakeReason, _check_time_value

BUNDLE_FORMAT = "PR10-runner-checkpoint-v1"
SCHEDULER_VERSION = "PR10-bounded-run-v1"


def _runner_bundle_registry(manager, *, create=False) -> dict:
    r = getattr(manager, "_pr10_runner_bundles", None)
    if r is None:
        if not create:
            return {}
        r = {}
        manager._pr10_runner_bundles = r
    return r


def _runner_holder(manager) -> dict:
    from .runner import _runner_holder as _rh
    return _rh(manager)


@dataclass(frozen=True)
class RunnerCheckpointBundle:
    bundle_format: str
    scheduler_version: str
    runner_checkpoint_id: str
    bundle_digest: str
    plan_bundle: object
    plan_bundle_id: str
    world_checkpoint_id: str
    world_checkpoint_digest: str
    plan_book_digest: str
    plan_receipt_count: int
    source_history_id: str
    branch_runtime_id: str
    clock_now: float | int
    execution_count: int
    message_envelope_count: int
    config_digest: str
    runner_pure_config: dict
    runner_config_inner_digest: str
    registered_inputs: tuple
    remaining_input_ids: tuple
    consumed_input_ids: tuple
    input_consumption_log: tuple
    seat_cursor: int
    last_closed_time: object
    obs_cursors: dict
    pending_wake_reasons: tuple
    schedule_snapshot: dict
    schedule_state_digest: str
    audit_seq: int
    audit_prefix_digest: str

    def __post_init__(self):
        object.__setattr__(self, "runner_pure_config", copy.deepcopy(dict(self.runner_pure_config)))
        object.__setattr__(self, "obs_cursors", dict(self.obs_cursors))
        object.__setattr__(self, "registered_inputs", tuple(copy.deepcopy(dict(x)) for x in self.registered_inputs))
        object.__setattr__(self, "pending_wake_reasons",
                          tuple(copy.deepcopy(dict(x)) for x in self.pending_wake_reasons))
        object.__setattr__(self, "input_consumption_log", tuple(tuple(x) for x in self.input_consumption_log))
        object.__setattr__(self, "schedule_snapshot", copy.deepcopy(dict(self.schedule_snapshot)))

    def _digest_payload(self) -> dict:
        d = self.to_dict()
        d.pop("bundle_digest", None)
        d.pop("runner_checkpoint_id", None)
        return d

    def compute_digest(self) -> str:
        return digest(self._digest_payload())

    def compute_id(self) -> str:
        return f"rkpt-{digest(['pr10-runner-cp-id', self.compute_digest(), self.world_checkpoint_id])[:24]}"

    def to_dict(self) -> dict:
        return {
            "bundle_format": self.bundle_format, "scheduler_version": self.scheduler_version,
            "runner_checkpoint_id": self.runner_checkpoint_id, "bundle_digest": self.bundle_digest,
            "plan_bundle_id": self.plan_bundle_id, "world_checkpoint_id": self.world_checkpoint_id,
            "world_checkpoint_digest": self.world_checkpoint_digest, "plan_book_digest": self.plan_book_digest,
            "plan_bundle_content_digest": (self.plan_bundle.compute_digest()
                                          if isinstance(self.plan_bundle, PlanCheckpointBundle) else None),
            "plan_receipt_count": self.plan_receipt_count,
            "source_history_id": self.source_history_id, "branch_runtime_id": self.branch_runtime_id,
            "clock_now": self.clock_now, "execution_count": self.execution_count,
            "message_envelope_count": self.message_envelope_count,
            "config_digest": self.config_digest,
            "runner_pure_config": copy.deepcopy(dict(self.runner_pure_config)),
            "runner_config_inner_digest": self.runner_config_inner_digest,
            "registered_inputs": [copy.deepcopy(dict(x)) for x in self.registered_inputs],
            "remaining_input_ids": list(self.remaining_input_ids),
            "consumed_input_ids": list(self.consumed_input_ids),
            "input_consumption_log": [list(x) for x in self.input_consumption_log],
            "seat_cursor": self.seat_cursor, "last_closed_time": self.last_closed_time,
            "obs_cursors": dict(self.obs_cursors),
            "pending_wake_reasons": [copy.deepcopy(dict(x)) for x in self.pending_wake_reasons],
            "schedule_snapshot": copy.deepcopy(self.schedule_snapshot),
            "schedule_state_digest": self.schedule_state_digest,
            "audit_seq": self.audit_seq, "audit_prefix_digest": self.audit_prefix_digest,
        }

    def recomputed_with_changes(self, **changes) -> "RunnerCheckpointBundle":
        """测试伪造入口：只改指定字段并重算【外层】 bundle_digest 与 runner_checkpoint_id。

        不重算内部 runner_config_inner_digest 等语义字段，用于验证恢复方独立语义校验不被外层重签绕过。
        """
        return replace(self, **changes)._reseal_outer()

    def _reseal_outer(self) -> "RunnerCheckpointBundle":
        tmp = replace(self, bundle_digest="", runner_checkpoint_id="")
        bd = tmp.compute_digest()
        rcid = f"rkpt-{digest(['pr10-runner-cp-id', bd, tmp.world_checkpoint_id])[:24]}"
        return replace(tmp, bundle_digest=bd, runner_checkpoint_id=rcid)


def save_runner_checkpoint(runner) -> RunnerCheckpointBundle:
    from .runner import WorldRunner
    if not isinstance(runner, WorldRunner):
        raise SchedulingInputError("save_runner_checkpoint 只接受 WorldRunner")
    runner._assert_reference_current()
    runner._bridge.check_branch_active()
    runner._check_external_binding()

    if runner.session.has_pending_reconciliation or runner._in_reconcile:
        raise SchedulingStateError("字段 checkpoint_pending_reconciliation 存在待核对命令，非稳定边界拒绝保存配套检查点")
    if (runner._phase != "select_time" or runner._batch_time is not None or runner._round_participants
            or runner._wake_pool or runner._delivery_blocked or runner._same_time_limit_hit):
        raise SchedulingStateError("字段 checkpoint_not_stable 调度器尚在半轮/时点批次内，禁止导出半轮状态")

    now = runner._bridge.clock_now()
    pend = runner._bridge.pending_deliveries()
    if any(d.deliver_at <= now for d in pend) or runner._due_unconsumed_inputs(now):
        raise SchedulingStateError("字段 checkpoint_due_work_remaining 当前时刻仍有未处理到期工作，非稳定边界")

    # 调 PR09 原配套保存入口：生成已在本管理器登记的原 PlanCheckpointBundle
    try:
        p_bundle = save_plan_checkpoint(runner.session, reason="PR10 runner 配套检查点")
    except Exception as e:
        raise SchedulingStateError(f"字段 plan_bundle_save_failed PR09 配套检查点保存失败：{e}") from e

    cfg_sem_digest = config_semantic_digest(runner.session.config)
    runner_cfg_digest = runner.config.semantic_digest(cfg_sem_digest)
    pure_cfg = runner.config.pure_dict()
    runner_inner = digest(pure_cfg)

    consumed_ids = tuple(runner._consumed_inputs.keys())
    consumed_clocks = tuple(runner._consumed_inputs.values())
    consumption_log = tuple((cid, cclk) for cid, cclk in zip(consumed_ids, consumed_clocks))
    remaining_ids = tuple(iid for iid in runner._inputs if iid not in runner._consumed_inputs)

    base_kwargs = dict(
        bundle_format=BUNDLE_FORMAT, scheduler_version=SCHEDULER_VERSION,
        runner_checkpoint_id="", bundle_digest="",
        plan_bundle=p_bundle, plan_bundle_id=p_bundle.plan_checkpoint_id,
        world_checkpoint_id=p_bundle.world_checkpoint_id,
        world_checkpoint_digest=p_bundle.world_checkpoint_digest,
        plan_book_digest=p_bundle.plan_book_digest,
        plan_receipt_count=len(runner.session.plan_book.receipts),
        source_history_id=str(runner._branch.history_id),
        branch_runtime_id=runner._bridge.runtime_id(),
        clock_now=now, execution_count=runner._bridge.committed_event_count(),
        message_envelope_count=runner._bridge.message_envelope_count(),
        config_digest=runner_cfg_digest, runner_pure_config=pure_cfg, runner_config_inner_digest=runner_inner,
        registered_inputs=tuple(i.to_dict() for i in runner._inputs.values()),
        remaining_input_ids=remaining_ids, consumed_input_ids=consumed_ids,
        input_consumption_log=consumption_log,
        seat_cursor=runner._seat_cursor, last_closed_time=runner._last_closed_time,
        obs_cursors=dict(runner._obs_cursors),
        pending_wake_reasons=tuple(w.to_dict() for w in runner._wake_pool),
        schedule_snapshot=runner._business_schedule_snapshot(),
        schedule_state_digest=runner.schedule_state_digest(),
        audit_seq=runner._audit_seq,
        audit_prefix_digest=digest([[e["seq"], e["kind"]] for e in runner._audit_log]),
    )
    sealed = RunnerCheckpointBundle(**base_kwargs)._reseal_outer()
    reg = _runner_bundle_registry(runner._manager, create=True)
    reg[sealed.runner_checkpoint_id] = sealed
    return sealed


def _verify_semantics_before_write(manager, branch, bundle) -> None:
    """全部校验均在 PR09 restore_plan_session / 任何分支业务写入之前执行；错误消息带明确语义字段标签。"""
    if not isinstance(manager, HistoryManager) or not isinstance(branch, Branch):
        raise SchedulingCheckpointError("字段 checkpoint_manager_mismatch restore_runner 参数类型错误")
    if not isinstance(bundle, RunnerCheckpointBundle):
        raise SchedulingCheckpointError("字段 bundle_format bundle 必须是 RunnerCheckpointBundle")
    try:
        reg_branch = manager.get(branch.history_id)
    except Exception as e:
        raise SchedulingCheckpointError("字段 checkpoint_manager_mismatch 目标分支不在该管理器中") from e
    if reg_branch is not branch:
        raise SchedulingCheckpointError("字段 checkpoint_manager_mismatch 传入 branch 不是管理器登记实例")
    if bundle.bundle_format != BUNDLE_FORMAT or bundle.scheduler_version != SCHEDULER_VERSION:
        raise SchedulingCheckpointError(f"字段 bundle_format 格式或调度版本不支持：{bundle.bundle_format} / {bundle.scheduler_version}")

    if bundle.compute_digest() != bundle.bundle_digest:
        raise SchedulingCheckpointError("字段 bundle_digest 外层 bundle_digest 与内容不符（格式/摘要篡改）")

    # 内部配置语义：不受外层重签影响的内层摘要与结构合法性
    pure = bundle.runner_pure_config
    if not isinstance(pure, dict) or digest(pure) != bundle.runner_config_inner_digest:
        raise SchedulingCheckpointError("字段 runner_config_digest 内层调度配置摘要与 runner_pure_config 不符（篡改配置）")
    seats = pure.get("seats")
    dec = pure.get("decision_subjects")
    mst = pure.get("max_same_time_rounds")
    if (not isinstance(seats, list) or not seats or len(set(seats)) != len(seats)
            or not isinstance(dec, list) or not dec or not set(dec).issubset(set(seats))
            or isinstance(mst, bool) or not isinstance(mst, int) or mst < 1):
        raise SchedulingCheckpointError("字段 runner_config_digest 调度纯配置字段不合法（席位/决策者/同刻上限）")

    # PR09 计划包与世界检查点配套关系
    pb = bundle.plan_bundle
    if not isinstance(pb, PlanCheckpointBundle):
        raise SchedulingCheckpointError("字段 plan_pair_binding 内嵌 plan_bundle 不是 PR09 PlanCheckpointBundle")
    if (pb.plan_checkpoint_id != bundle.plan_bundle_id or
            pb.world_checkpoint_id != bundle.world_checkpoint_id or
            pb.world_checkpoint_digest != bundle.world_checkpoint_digest or
            pb.plan_book_digest != bundle.plan_book_digest):
        raise SchedulingCheckpointError("字段 plan_pair_binding 计划配套包与世界检查点/计划书摘要字段不配套")
    pb_receipts = tuple(pb.plan_book_dict.get("receipts", ()))
    if len(pb_receipts) != bundle.plan_receipt_count:
        raise SchedulingCheckpointError("字段 plan_pair_binding 计划包回执数与登记 plan_receipt_count 不符")

    try:
        wcp = manager.checkpoint(bundle.world_checkpoint_id)
    except Exception as e:
        raise SchedulingCheckpointError(
            f"字段 checkpoint_world_digest 世界检查点 {bundle.world_checkpoint_id} 不在本管理器中") from e
    if wcp.fork_point.checkpoint_content_digest != bundle.world_checkpoint_digest:
        raise SchedulingCheckpointError("字段 checkpoint_world_digest 世界检查点内容摘要与登记不符")

    if wcp.fork_point.clock_now != bundle.clock_now:
        raise SchedulingCheckpointError(
            f"字段 checkpoint_clock_binding 检查点世界时刻 {wcp.fork_point.clock_now} 与包声明时刻 {bundle.clock_now} 不符")

    # 分支谱系与当前时点绑定（只支持同支精确状态或 PR05 从该检查点精确分叉的子支）
    same_branch = str(branch.history_id) == bundle.source_history_id
    forked_from_cp = (branch.fork_checkpoint_id == bundle.world_checkpoint_id or
                      branch.recovery_checkpoint_id == bundle.world_checkpoint_id)
    if not (same_branch or forked_from_cp):
        raise SchedulingCheckpointError(
            f"字段 checkpoint_branch_mismatch 目标分支 {branch.history_id} 既非来源分支也非从该检查点分叉的分支")
    if branch.runtime.clock().now != bundle.clock_now:
        raise SchedulingCheckpointError(
            f"字段 branch_clock_mismatch 目标分支时钟 {branch.runtime.clock().now} 与检查点时刻 {bundle.clock_now} 不一致")
    if branch.lifecycle != "active" or branch.read_only:
        raise SchedulingCheckpointError("字段 branch_not_active 目标分支非活跃可写，拒绝恢复接管")

    # 消费一致性与队列剩余项
    reg_inputs = []
    reg_ids = []
    for d in bundle.registered_inputs:
        try:
            item = ExternalInput.from_dict(d)
        except SchedulingInputError as e:
            raise SchedulingCheckpointError(f"字段 registered_inputs 输入格式非法：{e}") from e
        reg_inputs.append(item)
        reg_ids.append(item.input_id)
    if len(reg_ids) != len(set(reg_ids)):
        raise SchedulingCheckpointError("字段 consumed_input_ids 登记输入中存在重复 input_id")

    cids = tuple(bundle.consumed_input_ids)
    if len(cids) != len(set(cids)):
        raise SchedulingCheckpointError("字段 consumed_input_ids 消费输入 ID 存在重复（重复消费记录）")
    if not set(cids).issubset(set(reg_ids)):
        raise SchedulingCheckpointError("字段 consumed_input_ids 消费清单包含从未登记的输入 ID")
    log = tuple(bundle.input_consumption_log)
    if len(log) != len(cids) or tuple(x[0] for x in log) != cids:
        raise SchedulingCheckpointError("字段 consumed_input_ids 消费顺序日志与 consumed_input_ids 不一致")
    in_at = {i.input_id: i.at for i in reg_inputs}
    for cid, cclk in log:
        if isinstance(cclk, bool) or not isinstance(cclk, (int, float)) or cclk < in_at[cid] or cclk > bundle.clock_now:
            raise SchedulingCheckpointError("字段 consumed_input_ids 消费时刻不在输入声明时刻与检查点时刻之间")
    cset = set(cids)
    expected_remaining = tuple(iid for iid in reg_ids if iid not in cset)
    if tuple(bundle.remaining_input_ids) != expected_remaining:
        raise SchedulingCheckpointError("字段 consumed_input_ids 剩余输入 ID 清单与消费清单不一致")

    if tuple(sorted(bundle.obs_cursors)) != tuple(sorted(dec)):
        raise SchedulingCheckpointError("字段 obs_cursor_prefix 可见观察游标主体集合与决策者集合不一致")
    for sid in dec:
        cnt = bundle.obs_cursors[sid]
        if isinstance(cnt, bool) or not isinstance(cnt, int) or cnt < 0:
            raise SchedulingCheckpointError("字段 obs_cursor_prefix 可见观察游标计数非法")
        cur_obs = len(branch.cognition.view_for(sid).observations)
        if cur_obs != cnt:
            raise SchedulingCheckpointError(
                f"字段 obs_cursor_prefix 分支主体 {sid} 当前观察数 {cur_obs} 与检查点游标 {cnt} 不符（错前缀）")
    if not isinstance(bundle.schedule_snapshot, dict) or digest(bundle.schedule_snapshot) != bundle.schedule_state_digest:
        raise SchedulingCheckpointError("字段 schedule_state_digest 内层业务日程前缀摘要与快照内容不符")
    try:
        agenda.rotate_seats(tuple(seats), bundle.seat_cursor)
    except SchedulingInputError as e:
        raise SchedulingCheckpointError(f"字段 seat_cursor 席位游标非法：{e}") from e

    # 期望会话配置摘要与计划包角色配置摘要配套
    expected_cfg_digest = digest({"runner_config": pure, "session_config_digest": pb.role_config_digest})
    if expected_cfg_digest != bundle.config_digest:
        raise SchedulingCheckpointError("字段 runner_config_digest 调度配置摘要与计划包角色配置摘要组合不符")

    # 管理器登记核验：拒绝格式自洽但从未经 save_runner_checkpoint 登记的伪造包
    reg_bundles = _runner_bundle_registry(manager, create=False)
    registered = reg_bundles.get(bundle.runner_checkpoint_id)
    if registered is None:
        raise SchedulingCheckpointError("字段 runner_bundle_unregistered 调度配套包未在本管理器登记（拒绝伪造/跨管理器包）")
    if registered.compute_digest() != bundle.compute_digest() or registered.to_dict() != bundle.to_dict():
        raise SchedulingCheckpointError("字段 runner_bundle_unregistered 同 ID 已登记包内容与传入包不一致")

    # R1 业务日程前缀核验：目标分支当前仍有未取代的驱动时，其业务日程前缀必须与包一致
    # 仅针对目标分支自己的当前驱动；新分叉子支没有驱动，因此不会拿父支事后修订禁止从旧包开新子支。
    h = _runner_holder(manager).get(str(branch.history_id))
    cur_r = h.get("runner") if h is not None else None
    if cur_r is not None and not cur_r._superseded:
        cur_digest = cur_r.schedule_state_digest()
        if cur_digest != bundle.schedule_state_digest:
            raise SchedulingCheckpointError(
                f"字段 schedule_prefix_diverged 目标分支业务日程前缀在保存后已变化（旧包摘要 {bundle.schedule_state_digest[:12]}，"
                f"当前 {cur_digest[:12]}；新增输入、消费推进或阶段/席位/唤醒/观察游标变化均拒绝覆盖），"
                "如需追溯改写请走显式分叉")

    # R2 同代重复接管守卫：只有当前登记驱动仍绑定在目标分支现行有效运行实例上才构成同代重复装入；
    # 冻结/归档再 resume 已换 runtime 代次，旧驱动绑定的 runtime_id 与当前不同，不属于同代重复接管。
    cur_rt = str(branch.runtime.runtime_id)
    if (cur_r is not None and not cur_r._superseded and branch.lifecycle == "active" and not branch.read_only
            and getattr(cur_r, "_bound_runtime_id", None) == cur_rt
            and getattr(cur_r, "_restored_from_cp_id", None) == bundle.runner_checkpoint_id):
        raise SchedulingCheckpointError("字段 runner_duplicate_restore 目标分支当前有效运行代次已由同一配套包恢复并活跃，拒绝同代重复接管")


def restore_runner(manager, branch, bundle: RunnerCheckpointBundle):
    """核验全部通过后接管分支：PR09 配套恢复装新会话代次，旧会话与旧 runner 引用全部失效。"""
    from .bridge import LegacyBridge
    from .runner import WorldRunner

    cfg_snap = getattr(getattr(bundle, "plan_bundle", None), "config_snapshot", None)
    rb = cfg_snap.get("review_budget") if hasattr(cfg_snap, "get") else None
    if rb is not None:
        raise SchedulingInputError(
            "字段 review_budget_unsupported 恢复包含非 None review_budget：runner 暂不支持内层半审议预算，"
            "请在 review_budget=None 下运行与保存，待续审唤醒实现后开放")

    _verify_semantics_before_write(manager, branch, bundle)

    try:
        new_session = restore_plan_session(manager, branch, bundle.plan_bundle)
    except Exception as e:
        raise SchedulingCheckpointError(f"字段 plan_restore_failed PR09 restore_plan_session 拒绝接管：{e}") from e

    if config_semantic_digest(new_session.config) != bundle.plan_bundle.role_config_digest:
        raise SchedulingCheckpointError("字段 runner_config_digest 恢复后 PR09 配置摘要与包角色配置摘要不一致")

    pure = bundle.runner_pure_config
    rcfg = RunnerConfig(
        session_config=new_session.config, seats=tuple(pure["seats"]),
        decision_subjects=tuple(pure["decision_subjects"]),
        max_same_time_rounds=pure["max_same_time_rounds"], signal_sender=pure["signal_sender"],
    )
    bridge = LegacyBridge(manager, branch, new_session)
    new_runner = WorldRunner(manager=manager, branch=branch, session=new_session, config=rcfg, bridge=bridge)
    new_runner._inputs = {}
    for d in bundle.registered_inputs:
        it = ExternalInput.from_dict(d)
        new_runner._inputs[it.input_id] = it
    new_runner._consumed_inputs = {}
    for cid, cclk in bundle.input_consumption_log:
        new_runner._consumed_inputs[cid] = cclk
    new_runner._wake_pool = []
    for wd in bundle.pending_wake_reasons:
        kwargs = dict(wd)
        kwargs["refs"] = tuple(kwargs["refs"])
        new_runner._wake_pool.append(WakeReason(**kwargs))
    new_runner._seat_cursor = bundle.seat_cursor
    new_runner._last_closed_time = bundle.last_closed_time
    new_runner._obs_cursors = dict(bundle.obs_cursors)
    new_runner._audit_seq = bundle.audit_seq
    new_runner._audit_log = []
    new_runner._restored_from_cp_id = bundle.runner_checkpoint_id
    new_runner._audit("runner_restore", source_runner_checkpoint_id=bundle.runner_checkpoint_id,
                      source_history_id=bundle.source_history_id)
    new_runner._update_bound()

    holder_map = _runner_holder(manager)
    hid = str(branch.history_id)
    h = holder_map.setdefault(hid, {"runner": None, "counter": 0})
    if h["runner"] is not None and h["runner"] is not new_runner:
        h["runner"]._superseded = True
    h["counter"] += 1
    h["runner"] = new_runner
    return new_runner


__all__ = ["RunnerCheckpointBundle", "save_runner_checkpoint", "restore_runner"]
