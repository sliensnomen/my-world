"""PR10 唯一自主运行循环：预算、停机、续跑、席位轮转与对账锁处理。

只决定「何时给谁一次调用机会」；不拼接行动、不判断目标完成、不按案例/人物/物件分派。
"""
from __future__ import annotations

import time

from simulation.history import HistoryManager
from simulation.planning import PendingReconciliationError, PlanSession
from simulation.planning.model import digest

from . import agenda
from .bridge import LegacyBridge
from .errors import (
    SchedulingError, SchedulingInputError, SchedulingInternalError, SchedulingStateError,
)
from .model import ExternalInput, MergedWake, RunnerConfig, WakeReason, _check_time_value, _check_nonneg_int
from .report import build_run_report


def _runner_holder(manager) -> dict:
    h = getattr(manager, "_pr10_runner_holders", None)
    if h is None:
        h = {}
        manager._pr10_runner_holders = h
    return h


class WorldRunner:
    """单分支单进程有界自主运行器；创建与恢复均经公开入口完成。"""

    def __init__(self, *, manager, branch, session, config, bridge):
        self._manager = manager
        self._branch = branch
        self._session = session
        self.config = config
        self._bridge = bridge

        self._superseded = False
        self._diverged = False
        self._phase = "select_time"
        self._batch_time = None
        self._last_closed_time = None
        self._round_no = 0
        self._same_time_rounds = 0
        self._seat_cursor = 0
        self._round_participants: tuple = ()
        self._round_turn_pos = 0
        self._delivery_done_key = None
        self._delivery_blocked = False
        self._intake_last_key = None
        self._delivery_started_for_time = False
        self._in_reconcile = False
        self._reconcile_turn_subject = None
        self._reconcile_turn_reason_ids: tuple = ()
        self._same_time_limit_hit = False

        self._inputs: dict[str, ExternalInput] = {}
        self._consumed_inputs: dict[str, float | int] = {}
        self._wake_pool: list[WakeReason] = []
        self._issued_reasons: dict[str, str] = {}
        self._obs_cursors: dict[str, int] = {}
        self._observations_harvested_total = 0
        self._queue_peak = 0

        self._audit_log: list[dict] = []
        self._audit_seq = 0
        self._restored_from_cp_id = None
        self._bound_runtime_id = bridge.runtime_id()
        self._bound_clock = bridge.clock_now()
        self._bound_exec_prefix = bridge.execution_prefix_digest()

    # ---- 创建入口 -------------------------------------------------------------

    @classmethod
    def start(cls, manager, history_id, *, config: RunnerConfig, schedule=()) -> "WorldRunner":
        if not isinstance(manager, HistoryManager):
            raise SchedulingInputError(f"字段 manager_type start 的 manager 必须是 HistoryManager：{type(manager).__name__}")
        if not isinstance(config, RunnerConfig):
            raise SchedulingInputError(f"字段 config_type start 的 config 必须是 RunnerConfig：{type(config).__name__}")
        if config.session_config.review_budget is not None:
            raise SchedulingInputError(
                "字段 review_budget_unsupported runner 暂不支持内层半审议预算 review_budget"
                "（半审议尚无内部续审唤醒源，会把未完成审议折叠成普通回合改变正式历史），"
                "请保持 review_budget=None；待续审唤醒实现后开放")
        try:
            branch = manager.get(history_id)
        except Exception as e:
            raise SchedulingInputError(f"字段 branch_missing 分支不存在：{history_id}") from e

        items = _validate_input_sequence(schedule, error_prefix="schedule_invalid")
        # 先用当前时刻做时间合法性预检（不写任何状态）
        if branch.read_only or branch.lifecycle != "active":
            raise SchedulingStateError("字段 branch_not_active 非活动分支不能启动调度器")
        now0 = branch.runtime.clock().now
        if now0 is None:
            raise SchedulingStateError("字段 world_clock_unanchored 世界时钟未锚定，禁止 start")
        for it in items:
            if it.at < now0:
                raise SchedulingInputError(f"字段 schedule_past_time schedule 输入时间 {it.at} 早于当前时刻 {now0}")
        _check_conflicting_reschedules(items, ())

        holder_map = _runner_holder(manager)
        hid = str(branch.history_id)
        h = holder_map.setdefault(hid, {"runner": None, "counter": 0})
        if h["runner"] is not None and not h["runner"]._superseded:
            raise SchedulingStateError(f"字段 runner_unique_active 分支 {hid} 已有未取代的调度器，禁止两套 runner 同支")

        try:
            session = PlanSession.start(manager, hid, config=config.session_config)
        except SchedulingError:
            raise
        except Exception as e:
            raise SchedulingStateError(f"字段 runner_start_rejected 底层 PlanSession.start 拒绝：{e}") from e

        bridge = LegacyBridge(manager, branch, session)
        runner = cls(manager=manager, branch=branch, session=session, config=config, bridge=bridge)
        runner._register_inputs(items)
        runner._obs_cursors = {
            sid: bridge.observation_count_of(sid) for sid in config.decision_subjects
        }
        for sid in config.decision_subjects:
            runner._add_wake_reason(WakeReason(
                reason_id=f"winit-{sid}", kind="initial", subject_id=sid, at=now0,
                refs=(f"initial@{now0}",)))
        runner._audit("runner_start", history_id=hid, initial_decision_subjects=list(config.decision_subjects))
        h["counter"] += 1
        h["runner"] = runner
        return runner

    # ---- 只读公开视图 ---------------------------------------------------------

    @property
    def session(self) -> PlanSession:
        return self._session

    @property
    def branch(self):
        return self._branch

    @property
    def history_id(self) -> str:
        return str(self._branch.history_id)

    @property
    def metrics(self) -> dict:
        m = self._bridge.metrics_snapshot()
        m["_observations_harvested"] = self._observations_harvested_total
        m["queue_peak"] = self._queue_peak
        return m

    def save_runner_checkpoint(self):
        """在稳定边界保存 PR09 原配套包 + 调度前缀配套检查点（返回 RunnerCheckpointBundle）。"""
        from .checkpoint import save_runner_checkpoint as _save
        return _save(self)

    def _business_schedule_snapshot(self) -> dict:
        """业务日程前缀不可变快照：覆盖注册输入、消费位置、阶段/轮次、席位、未消费唤醒与观察游标。"""
        return {
            "registered_inputs": sorted([i.to_dict() for i in self._inputs.values()], key=lambda d: d["input_id"]),
            "consumed_log": [[iid, cclk] for iid, cclk in self._consumed_inputs.items()],
            "phase": self._phase,
            "batch_time": self._batch_time,
            "last_closed_time": self._last_closed_time,
            "round_no": self._round_no,
            "same_time_rounds": self._same_time_rounds,
            "round_participants": list(self._round_participants),
            "round_turn_pos": self._round_turn_pos,
            "seat_cursor": self._seat_cursor,
            "delivery_done_key": (list(self._delivery_done_key) if self._delivery_done_key is not None else None),
            "delivery_blocked": bool(self._delivery_blocked),
            "intake_last_key": (list(self._intake_last_key) if self._intake_last_key is not None else None),
            "delivery_started_for_time": bool(self._delivery_started_for_time),
            "wake_pool": [w.to_dict() for w in sorted(self._wake_pool, key=lambda x: x.reason_id)],
            "obs_cursors": {k: self._obs_cursors[k] for k in sorted(self._obs_cursors)},
        }

    def schedule_state_digest(self) -> str:
        """当前业务日程前缀内容摘要（新增输入会改变，幂等重复与计时/查询指标不改变）。"""
        return digest(self._business_schedule_snapshot())

    def audit_log(self) -> tuple:
        """只读研究者审计轨迹快照（纯查询，不修改任何状态）。"""
        import copy
        return tuple(copy.deepcopy(e) for e in self._audit_log)

    @property
    def has_pending_reconciliation(self) -> bool:
        return bool(self._in_reconcile or self._bridge.has_pending_reconciliation())

    @property
    def consumed_input_ids(self) -> tuple:
        return tuple(self._consumed_inputs.keys())

    # ---- 外部输入登记 ---------------------------------------------------------

    def enqueue(self, input) -> bool:
        self._assert_reference_current()
        self._bridge.check_branch_active()
        items = [input] if isinstance(input, (ExternalInput, dict)) else list(input)
        norm = _validate_input_sequence(items, error_prefix="enqueue_invalid")

        # 幂等先行：已在注册表且内容完全相同的请求返回 False，不重登记不重发，也不因后续批次状态被拒
        new_items = []
        for it in norm:
            prev = self._inputs.get(it.input_id)
            if prev is not None:
                if prev.to_dict() != it.to_dict():
                    raise SchedulingInputError(f"字段 input_id_conflict 同 input_id 异内容拒绝：{it.input_id}")
                continue
            new_items.append(it)
        if not new_items:
            return False

        now = self._bridge.clock_now()
        last_key = self._intake_last_key
        delivery_started = bool(self._delivery_started_for_time and self._batch_time is not None and self._phase != "select_time")
        in_reconcile = bool(self._in_reconcile or self._bridge.has_pending_reconciliation())

        # 全批预检通过后才写入：任何一条拒绝都不留下其他条目（含混合未来项批次）
        # 冲突核对覆盖全部已登记改期指令（含已消费执行且仍有效的同刻改期），绝不因计算预算走到消费前后而改变冲突结论
        _check_conflicting_reschedules(new_items, list(self._inputs.values()))
        for it in new_items:
            if it.at < now:
                raise SchedulingInputError(
                    f"字段 enqueue_past_time 输入时间 {it.at} 早于当前世界时刻 {now}（禁止向过去写入）")
            if self._last_closed_time is not None and it.at <= self._last_closed_time:
                raise SchedulingInputError(
                    f"字段 enqueue_closed_batch 输入时间 {it.at} 指向已封闭批次（最后封闭时刻 {self._last_closed_time}）")

            in_open_current_batch = (
                self._batch_time is not None and self._phase != "select_time" and it.at <= self._batch_time)
            if in_open_current_batch:
                if delivery_started or in_reconcile:
                    raise SchedulingInputError(
                        f"字段 enqueue_after_delivery 当前时刻 {it.at} 首次投递已开始或处于待对账阶段，"
                        "禁止向当前时刻追写外部输入（含部分投递失败与同刻后续轮次）")
                key_it = agenda.intake_sort_key(it)
                if last_key is not None and key_it < last_key:
                    raise SchedulingInputError(
                        f"字段 intake_order_after_executed 新输入排序键 {key_it} 须排在已执行接入键 {last_key} 之前，拒绝插队重排")

        added = self._register_inputs(new_items)
        return added > 0

    def _register_inputs(self, items) -> int:
        for it in items:
            prev = self._inputs.get(it.input_id)
            if prev is not None and prev.to_dict() != it.to_dict():
                raise SchedulingInputError(f"字段 input_id_conflict 同 input_id 异内容拒绝：{it.input_id}")
        added = 0
        for it in items:
            if it.input_id not in self._inputs:
                self._inputs[it.input_id] = it
                added += 1
        return added

    # ---- 主入口：run_until / step ---------------------------------------------

    def run_until(self, until, *, budget):
        _check_time_value(until, "until")
        _check_nonneg_int(budget, "budget")
        self._assert_reference_current()
        self._bridge.check_branch_active()
        now = self._bridge.clock_now()
        if until < now:
            raise SchedulingInputError(f"字段 until_backward until={until} 早于当前世界时刻 {now}")
        return self._run(until=until, budget=budget)

    def step(self):
        self._assert_reference_current()
        self._bridge.check_branch_active()
        return self._run(until=None, budget=1)

    def _assert_reference_current(self) -> None:
        if self._superseded:
            raise SchedulingStateError("字段 runner_stale_reference 调度器引用已被恢复/替代，旧游标拒绝继续写入")
        h = _runner_holder(self._manager).get(str(self._branch.history_id))
        if h is None or h["runner"] is not self or self._superseded:
            raise SchedulingStateError("字段 runner_holder_mismatch 当前 runner 不是管理器该分支登记的驱动")
        # 跨运行代次身份在所有公共可写入口无条件核对（优先于待核对豁免；绝不自动重新绑定新 runtime）
        self._bridge.assert_runtime_matches(self._bound_runtime_id)
        if self._diverged:
            raise SchedulingStateError("字段 runner_external_divergence 已检测到外部旁路偏离，旧游标被阻止继续执行")

    def _check_external_binding(self) -> None:
        # 待核对只豁免同代执行前缀/时钟检查，不豁免跨运行代次身份校验
        self._bridge.assert_runtime_matches(self._bound_runtime_id)
        if self._in_reconcile or self._bridge.has_pending_reconciliation():
            return
        cur_rt = self._bridge.runtime_id()
        cur_clock = self._bridge.clock_now()
        cur_exec = self._bridge.execution_prefix_digest()
        if cur_rt != self._bound_runtime_id or cur_clock != self._bound_clock or cur_exec != self._bound_exec_prefix:
            self._diverged = True
            raise SchedulingStateError(
                f"字段 runner_external_divergence 检测到旁路状态改变：runtime/时钟/执行前缀与记录不符 "
                f"（时钟记录 {self._bound_clock} 当前 {cur_clock}）")

    def _run(self, *, until, budget: int) -> object:
        if self._superseded:
            raise SchedulingStateError("字段 runner_stale_reference 调度器引用已失效")
        self._bridge.check_branch_active()
        if budget == 0:
            # 严格零变化：不动时钟、队列、游标、账本和审计前缀，但仍报告待核对锁
            now0 = self._bridge.clock_now()
            return build_run_report(
                stop_reason="budget_exhausted", now=now0, next_due=self._next_due_peek(),
                phase=self._phase, pending_count=len(self._bridge.pending_deliveries()),
                work_used=0, work_limit=0, call_metrics_delta={}, cum_metrics=self.metrics,
                audit_slice=(), branch=self._branch, session=self._session,
                decision_subjects=self.config.decision_subjects,
                committed_events_total=self._bridge.committed_event_count(),
                envelope_total=self._bridge.message_envelope_count(), wall_seconds=0.0)

        self._check_external_binding()
        t0_wall = time.perf_counter()
        m0 = self._bridge.metrics_snapshot()
        a0 = len(self._audit_log)
        work_used = 0
        budget_limit = budget

        def finish(reason: str):
            wall = time.perf_counter() - t0_wall
            m1 = self._bridge.metrics_snapshot()
            delta = {k: m1[k] - m0.get(k, 0) for k in m1}
            now = self._bridge.clock_now()
            return build_run_report(
                stop_reason=reason, now=now, next_due=self._next_due_peek(),
                phase=self._phase, pending_count=len(self._bridge.pending_deliveries()),
                work_used=work_used, work_limit=budget_limit, call_metrics_delta=delta,
                cum_metrics=self.metrics, audit_slice=self._audit_log[a0:],
                branch=self._branch, session=self._session,
                decision_subjects=self.config.decision_subjects,
                committed_events_total=self._bridge.committed_event_count(),
                envelope_total=self._bridge.message_envelope_count(), wall_seconds=wall)

        while True:
            # 对账优先于一切普通进度（PR09 对账协议）
            if self._in_reconcile or self._bridge.has_pending_reconciliation():
                if work_used >= budget:
                    return finish("budget_exhausted")
                work_used += 1
                try:
                    res = self._bridge.reconcile_session()
                except PendingReconciliationError as e:
                    self._audit("reconcile", result_summary={"error": type(e).__name__, "locked": True})
                    return finish("reconciliation_required")
                self._audit("reconcile", result_summary={
                    "reconciled": res.get("reconciled", 0), "invalidated": res.get("invalidated", 0),
                    "pending": res.get("pending", 0),
                })
                self._update_bound()
                if self._bridge.has_pending_reconciliation():
                    return finish("reconciliation_required")

                if self._in_reconcile:
                    self._in_reconcile = False
                    sid = self._reconcile_turn_subject
                    reason_ids = self._reconcile_turn_reason_ids
                    self._reconcile_turn_subject = None
                    self._reconcile_turn_reason_ids = ()
                    self._consume_reason_ids(sid, reason_ids)
                    if res.get("reconciled", 0) > 0:
                        # 已补记/重试成功：外部作用至多记一次，本回合到此结束，不重新发起同一提交
                        self._harvest_observations(self._batch_time if self._batch_time is not None else self._bridge.clock_now())
                    else:
                        # invalidated 释放：按现有可见依据安排重审（下一轮再审，不在本席死循环）
                        if res.get("invalidated", 0) > 0 and sid is not None:
                            t_ref = self._batch_time if self._batch_time is not None else self._bridge.clock_now()
                            self._add_wake_reason(WakeReason(
                                reason_id=f"wreinv-{self._audit_seq}-{sid}", kind="reconcile_invalidated",
                                subject_id=sid, at=t_ref, refs=(f"reconcile_invalidated@{t_ref}",)))
                        self._harvest_observations(self._batch_time if self._batch_time is not None else self._bridge.clock_now())
                    if self._phase == "round_turn" and self._round_participants:
                        self._round_turn_pos += 1
                    self._after_turn_post_step()
                else:
                    self._harvest_observations(self._batch_time if self._batch_time is not None else self._bridge.clock_now())
                continue

            if self._same_time_limit_hit:
                return finish("same_time_limit")

            # ① 选择时点
            if self._phase == "select_time":
                now = self._bridge.clock_now()
                choice = self._select_time_choice(until, now)
                if choice.reason == "work_at_current":
                    self._batch_time = now
                    self._round_no = 0
                    self._same_time_rounds = 0
                    self._round_participants = ()
                    self._round_turn_pos = 0
                    self._delivery_done_key = None
                    self._intake_last_key = None
                    self._delivery_started_for_time = False
                    self._phase = "intake"
                    continue
                if choice.reason in ("advance_to_due", "advance_to_until"):
                    if work_used >= budget:
                        return finish("budget_exhausted")
                    work_used += 1
                    self._bridge.advance_clock(choice.advance_to)
                    self._update_bound()
                    self._audit("advance_clock", to=choice.advance_to, clock_now=self._bridge.clock_now())
                    continue
                if choice.reason == "at_until_closed":
                    if self._last_closed_time is None or now > self._last_closed_time:
                        self._last_closed_time = now
                        self._audit("close_time", time=now)
                    return finish("horizon_reached")
                if choice.reason == "none_quiescent":
                    return finish("quiescent")
                raise SchedulingInternalError(f"未知 select_next_time 结果：{choice}")

            # ② 接入：先改期后外部消息与公开报时
            if self._phase == "intake":
                remaining = self._due_unconsumed_inputs(self._batch_time)
                if remaining:
                    if work_used >= budget:
                        return finish("budget_exhausted")
                    work_used += 1
                    inp = remaining[0]
                    self._apply_external_input(inp)
                    self._consumed_inputs[inp.input_id] = self._bridge.clock_now()
                    self._intake_last_key = agenda.intake_sort_key(inp)
                    extra_audit = {}
                    if inp.kind == "time_signal" and self._bridge.last_signal_sender_info is not None:
                        snd_used, src_kind = self._bridge.last_signal_sender_info
                        extra_audit = {
                            "message_sender": snd_used, "signal_sender_source": src_kind,
                            "sender_note": "公开报时通道路由来源标识，非角色主动发言",
                        }
                    self._audit("input", clock_now=self._bridge.clock_now(), input_id=inp.input_id,
                                input_kind=inp.kind, declared_at=inp.at, **extra_audit)
                    continue
                self._phase = "delivery"
                continue

            # ③ 投递 + ④ 唤醒（每轮一次批投递）
            if self._phase == "delivery":
                key = (self._batch_time, self._round_no)
                # 首次投递前重读：尚未发起本批投递时，新追加的到期输入先回 intake 按原顺序接入并计费
                if not self._delivery_started_for_time and self._due_unconsumed_inputs(self._batch_time):
                    self._phase = "intake"
                    continue
                if self._delivery_done_key != key:
                    if work_used >= budget:
                        return finish("budget_exhausted")
                    work_used += 1
                    self._delivery_started_for_time = True
                    batch = self._bridge.deliver_due_batch()
                    self._update_bound()
                    self._audit("deliver_due", clock_now=self._bridge.clock_now(), delivered_ids=list(batch.delivered_ids),
                                residual_due_ids=list(batch.residual_due_ids),
                                delivered_count=batch.delivered_count, batch_size=batch.batch_size)
                    if batch.residual_due_ids:
                        self._delivery_blocked = True
                        return finish("delivery_blocked")
                    self._delivery_done_key = key
                    self._delivery_blocked = False
                self._harvest_observations(self._batch_time)
                active_sids = [sid for sid in self.config.decision_subjects
                               if any(r.subject_id == sid and r.at == self._batch_time for r in self._wake_pool)]
                if active_sids:
                    if self._same_time_rounds >= self.config.max_same_time_rounds:
                        self._same_time_limit_hit = True
                        self._audit("same_time_limit", at=self._batch_time, rounds=self._same_time_rounds)
                        return finish("same_time_limit")
                    self._round_participants = agenda.participants_in_seat_order(
                        self.config.seats, self._seat_cursor, active_sids)
                    self._round_turn_pos = 0
                    self._phase = "round_turn"
                    self._bridge.note_queue_check()
                    continue
                self._close_batch_time()
                continue

            # ⑤ 单人回合
            if self._phase == "round_turn":
                if self._round_turn_pos >= len(self._round_participants):
                    self._after_turn_post_step()
                    continue
                if work_used >= budget:
                    return finish("budget_exhausted")
                work_used += 1
                self._run_one_turn(self._round_participants[self._round_turn_pos])
                if self._in_reconcile:
                    return finish("reconciliation_required")
                self._round_turn_pos += 1
                self._after_turn_post_step()
                continue

            raise SchedulingInternalError(f"未知调度阶段：{self._phase!r}")

    # ---- 内部纯状态与动作辅助（业务调用一律经 bridge） ------------------------

    def _select_time_choice(self, until, now):
        self._bridge.note_queue_check()
        pend = self._bridge.pending_deliveries()
        cand_times = [d.deliver_at for d in pend]
        cand_times.extend(i.at for i in self._inputs.values() if i.input_id not in self._consumed_inputs)
        has_current_work = any(r.at <= now for r in self._wake_pool)
        return agenda.select_next_time(
            candidate_times=cand_times, current_time=now, until=until, has_current_work=has_current_work)

    def _next_due_peek(self):
        pend = self._bridge.pending_deliveries()
        times = [d.deliver_at for d in pend]
        times.extend(i.at for i in self._inputs.values() if i.input_id not in self._consumed_inputs)
        now = self._bridge.clock_now()
        future = [t for t in times if t >= now]
        return min(future, default=None)

    def _due_unconsumed_inputs(self, batch_time):
        items = [i for i in self._inputs.values()
                 if i.input_id not in self._consumed_inputs and i.at <= batch_time]
        return agenda.order_intake_inputs(items)

    def _default_signal_sender(self, to_subjects) -> str:
        # 兼容默认来源按主体 ID 排序稳定选取，不受 profiles 注册顺序影响；仅作报时通道路由，非角色主动发言
        ordered_profiles = sorted(self.config.session_config.profiles, key=lambda p: p.subject_id)
        for p in ordered_profiles:
            if p.subject_id not in set(to_subjects):
                return p.subject_id
        return to_subjects[0]

    def _apply_external_input(self, inp: ExternalInput) -> None:
        if inp.kind == "reschedule":
            self._bridge.reschedule_delivery(inp.target, inp.new_due)
        elif inp.kind == "time_signal":
            sender = self._default_signal_sender(inp.to)
            self._bridge.send_external_input(
                inp, default_sender=sender, configured_sender=self.config.signal_sender)
        else:
            self._bridge.send_external_input(inp, default_sender=inp.sender if inp.sender is not None else "")
        self._update_bound()

    def _run_one_turn(self, sid: str) -> None:
        reasons = [r for r in self._wake_pool if r.subject_id == sid and r.at == self._batch_time]
        if reasons:
            merged = agenda.merge_subject_reasons(reasons)
            reason_ids = merged.reason_ids
            kinds, refs = merged.kinds, merged.refs
        else:
            merged = None
            reason_ids = ()
            kinds, refs = (), ()
        perceived_before = self._bridge.perceived_time_of(sid)
        # 回合内部失败交由对账协议处理
        sp = None
        out = None
        try:
            self._bridge.review_subject(sid)
            sp = self._bridge.preview_subject(sid)
            if sp.ticket is not None:
                out = self._bridge.commit_ticket(sp.ticket)
        except PendingReconciliationError:
            self._in_reconcile = True
            self._reconcile_turn_subject = sid
            self._reconcile_turn_reason_ids = tuple(reason_ids)
            self._audit("turn_reconcile_pending", subject_id=sid,
                        wake_basis={"kinds": list(kinds), "refs": list(refs)})
            return

        # 正常落定：消费本轮开始时就绪的该主体理由（回合中新生成的理由留到下轮）
        self._consume_reason_ids(sid, reason_ids)
        self._audit(
            "turn", subject_id=sid, clock_now=self._bridge.clock_now(), round_no=self._round_no, perceived_time=perceived_before,
            wake_basis={"kinds": list(kinds), "refs": list(refs)},
            selection_type=sp.step.selection_type if sp is not None else None,
            wait_reason=sp.step.wait_reason if sp is not None else None,
            end_reason=sp.step.end_reason if sp is not None else None,
            guard_status=sp.step.guard_status if sp is not None else None,
            had_ticket=(sp.ticket is not None if sp is not None else False),
            plan_id=(sp.step.plan_id if sp is not None else None),
            action_params=([list(kv) for kv in sp.step.action["params"]]
                           if (sp is not None and sp.step.action is not None) else None),
            commit_outcome=(out.outcome if out is not None else None),
            commit_executed=bool(out.executed) if out is not None else False,
            receipt_result=(out.receipt.result if (out is not None and out.receipt is not None) else None),
            receipt_kind=(out.receipt.effect_kind if (out is not None and out.receipt is not None) else None),
        )
        self._update_bound()

    def _after_turn_post_step(self) -> None:
        self._harvest_observations(self._batch_time if self._batch_time is not None else self._bridge.clock_now())
        if self._phase != "round_turn" or self._round_participants == ():
            return
        if self._round_turn_pos >= len(self._round_participants):
            first_p = self._round_participants[0]
            self._seat_cursor = agenda.next_cursor_after_round(self.config.seats, first_p)
            self._round_no += 1
            self._same_time_rounds += 1
            self._round_participants = ()
            self._round_turn_pos = 0

            now = self._bridge.clock_now()
            due_intake_left = bool(self._due_unconsumed_inputs(self._batch_time))
            due_delivery_left = any(d.deliver_at <= now for d in self._bridge.pending_deliveries())
            wake_left = any(r.at == self._batch_time for r in self._wake_pool)
            if due_intake_left:
                self._phase = "intake"
            elif due_delivery_left:
                self._phase = "delivery"
            elif wake_left:
                self._phase = "delivery"
                self._delivery_done_key = (self._batch_time, self._round_no)
            else:
                self._close_batch_time()

    def _close_batch_time(self) -> None:
        t = self._batch_time
        if t is not None and (self._last_closed_time is None or t > self._last_closed_time):
            self._last_closed_time = t
            self._audit("close_time", time=t)
        self._batch_time = None
        self._phase = "select_time"
        self._round_no = 0
        self._same_time_rounds = 0
        self._round_participants = ()
        self._round_turn_pos = 0
        self._delivery_done_key = None
        self._delivery_blocked = False
        self._intake_last_key = None
        self._delivery_started_for_time = False

    def _harvest_observations(self, at_time) -> int:
        new_total = 0
        for sid in self.config.decision_subjects:
            cur_count, _ = self._bridge.subject_observation_snapshot(sid)
            prev = self._obs_cursors.get(sid, 0)
            if cur_count < prev:
                raise SchedulingStateError(
                    f"字段 observation_regressed 主体 {sid} 观察数倒退（prev={prev}, cur={cur_count}）")
            if cur_count > prev:
                rows = self._bridge.observations_slice_summary(sid, prev)
                for (idx, obs_id, obs_type, learned_time, fact_time) in rows:
                    wr = WakeReason(
                        reason_id=f"wobs-{sid}-{idx}", kind="observation", subject_id=sid,
                        at=at_time, refs=(f"{obs_id}:{obs_type}@{learned_time}",))
                    if self._add_wake_reason(wr):
                        new_total += 1
                self._obs_cursors[sid] = cur_count
        self._observations_harvested_total += new_total
        return new_total

    def _add_wake_reason(self, wr: WakeReason) -> bool:
        d = digest(wr.to_dict())
        prev_d = self._issued_reasons.get(wr.reason_id)
        if prev_d is not None:
            if prev_d != d:
                raise SchedulingInputError(f"字段 wake_reason_conflict 同 reason_id 异内容：{wr.reason_id}")
            return False
        self._issued_reasons[wr.reason_id] = d
        self._wake_pool.append(wr)
        self._queue_peak = max(self._queue_peak, len(self._wake_pool))
        return True

    def _consume_reason_ids(self, subject_id: str, reason_ids) -> None:
        ids = set(reason_ids)
        if not ids:
            return
        self._wake_pool = [
            r for r in self._wake_pool if not (r.subject_id == subject_id and r.reason_id in ids)
        ]

    def _audit(self, kind: str, **fields) -> None:
        self._audit_seq += 1
        entry = {"seq": self._audit_seq, "kind": kind}
        entry.update(fields)
        self._audit_log.append(entry)

    def _update_bound(self) -> None:
        self._bound_runtime_id = self._bridge.runtime_id()
        self._bound_clock = self._bridge.clock_now()
        self._bound_exec_prefix = self._bridge.execution_prefix_digest()


def _validate_input_sequence(items, *, error_prefix: str) -> tuple:
    out = []
    by_id = {}
    for raw in items:
        it = raw if isinstance(raw, ExternalInput) else (
            ExternalInput.from_dict(raw) if isinstance(raw, dict) else None)
        if it is None:
            raise SchedulingInputError(f"字段 {error_prefix} 只接受 ExternalInput 或其字典，得到 {type(raw).__name__}")
        prev = by_id.get(it.input_id)
        if prev is not None and prev.to_dict() != it.to_dict():
            raise SchedulingInputError(f"字段 input_id_conflict 同 input_id 异内容：{it.input_id}")
        by_id[it.input_id] = it
        out.append(it)
    # 同批次内部重复 ID 幂等合并为一份
    dedup = {}
    for it in out:
        dedup[it.input_id] = it
    return tuple(dedup.values())


def _check_conflicting_reschedules(new_items, existing_inputs) -> None:
    all_rs = [x for x in tuple(existing_inputs) + tuple(new_items) if x.kind == "reschedule"]
    by_key = {}
    for r in all_rs:
        k = (r.target, r.at)
        prev_due = by_key.get(k)
        if prev_due is not None and prev_due != r.new_due:
            raise SchedulingInputError(
                f"字段 reschedule_conflict 投递 {r.target} 在时点 {r.at} 的冲突改期：{prev_due} vs {r.new_due}")
        by_key[k] = r.new_due


__all__ = ["WorldRunner"]
