"""PR10 唯一旧层适配入口：时钟、投递、可见观察差分、规划会话、提交与对账。

只调用 Branch / CognitionEngine / Runtime / PlanSession 的公开接口，不私改底层容器，不复制规则判断。
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from simulation.cognition import BeliefClaim
from simulation.planning import PendingReconciliationError
from simulation.planning.model import digest

from .errors import SchedulingInputError, SchedulingStateError


@dataclass(frozen=True)
class DeliveryBatchResult:
    delivered_count: int
    delivered_ids: tuple
    residual_due_ids: tuple
    new_errors: tuple
    pending_count: int
    batch_size: int
    seconds: float


class LegacyBridge:
    """单分支旧层适配器（内部由唯一 WorldRunner 调用，记录真实调用计数与绑定游标）。"""

    def __init__(self, manager, branch, session):
        self.manager = manager
        self.branch = branch
        self.session = session
        self.metrics = {
            "advance_clock_calls": 0,
            "deliver_due_calls": 0,
            "deliver_due_seconds": 0.0,
            "delivery_batch_items_max": 0,
            "delivery_items_scanned": 0,
            "reschedule_calls": 0,
            "external_sends": 0,
            "observation_scans": 0,
            "view_reads": 0,
            "reviews": 0,
            "previews": 0,
            "commits": 0,
            "reconciles": 0,
            "queue_checks": 0,
        }
        self.last_signal_sender_info = None

    def metrics_snapshot(self) -> dict:
        return dict(self.metrics)

    def note_queue_check(self, n: int = 1) -> None:
        self.metrics["queue_checks"] += n

    def clock_now(self):
        return self.branch.runtime.clock().now

    def check_branch_active(self) -> None:
        if self.branch.read_only or self.branch.lifecycle != "active":
            raise SchedulingStateError(
                f"字段 branch_not_active 分支当前不可写 lifecycle={self.branch.lifecycle} read_only={self.branch.read_only}")
        now = self.branch.runtime.clock().now
        if now is None:
            raise SchedulingStateError("字段 world_clock_unanchored 世界时钟未锚定")

    def runtime_id(self) -> str:
        return str(self.branch.runtime.runtime_id)

    def execution_prefix_digest(self) -> str:
        return digest([[r.event_id.value, r.proposal_digest] for r in self.branch.runtime.execution_records()])

    def binding_snapshot(self) -> tuple:
        return (self.runtime_id(), self.clock_now(), self.execution_prefix_digest())

    def assert_runtime_matches(self, bound_runtime_id: str) -> None:
        cur = self.runtime_id()
        if cur != bound_runtime_id:
            raise SchedulingStateError(
                f"字段 runner_stale_runtime 分支运行实例已更换（记录 {bound_runtime_id}，当前 {cur}），旧驱动拒绝写入")

    def pending_deliveries(self) -> tuple:
        ds = tuple(self.branch.cognition.deliveries(status="pending"))
        self.metrics["delivery_items_scanned"] += len(ds)
        return ds

    def next_pending_delivery_time(self):
        ds = self.pending_deliveries()
        return min((d.deliver_at for d in ds), default=None)

    def advance_clock(self, to) -> None:
        now = self.clock_now()
        if to < now:
            raise SchedulingInputError(f"字段 clock_backward 时钟不能倒退：{now} -> {to}")
        self.branch.advance_clock(to)
        self.metrics["advance_clock_calls"] += 1

    def deliver_due_batch(self) -> DeliveryBatchResult:
        before_pend = {d.delivery_id for d in self.pending_deliveries()}
        err_before = len(self.branch.cognition.delivery_errors())
        now = self.clock_now()
        t0 = time.perf_counter()
        ret = self.branch.deliver_due()
        dt = time.perf_counter() - t0
        all_ds = tuple(self.branch.cognition.deliveries())
        self.metrics["delivery_items_scanned"] += len(all_ds)
        after_pend = {d.delivery_id for d in all_ds if d.status == "pending"}
        delivered_ids = tuple(sorted(
            d.delivery_id for d in all_ds if d.delivery_id in before_pend and d.status == "delivered"))
        residual_due = tuple(sorted(
            d.delivery_id for d in all_ds if d.status == "pending" and d.deliver_at <= now))
        errs = tuple(self.branch.cognition.delivery_errors()[err_before:])
        self.metrics["deliver_due_calls"] += 1
        self.metrics["deliver_due_seconds"] += dt
        batch_size = len(delivered_ids) + len(residual_due)
        self.metrics["delivery_batch_items_max"] = max(self.metrics["delivery_batch_items_max"], batch_size)
        return DeliveryBatchResult(
            delivered_count=int(ret), delivered_ids=delivered_ids, residual_due_ids=residual_due,
            new_errors=errs, pending_count=len(after_pend),
            batch_size=batch_size, seconds=dt,
        )

    def reschedule_delivery(self, delivery_id: str, new_due) -> None:
        now = self.clock_now()
        if new_due < now:
            raise SchedulingInputError(
                f"字段 reschedule_past_due 改期新时间 {new_due} 早于当前时刻 {now}")
        matches = [d for d in self.branch.cognition.deliveries() if d.delivery_id == delivery_id]
        self.metrics["delivery_items_scanned"] += len(matches)
        if not matches:
            raise SchedulingInputError(f"字段 reschedule_missing_delivery 投递记录不存在：{delivery_id}")
        if matches[0].status != "pending":
            raise SchedulingInputError(
                f"字段 reschedule_not_pending 投递 {delivery_id} 状态为 {matches[0].status}，只能改期尚未投递项")
        self.branch.cognition.reschedule_delivery(delivery_id, new_due)
        self.metrics["reschedule_calls"] += 1

    def send_external_input(self, inp, *, default_sender, configured_sender=None) -> str:
        now = self.clock_now()
        if inp.kind == "time_signal":
            message_id = f"tsig-{digest(['pr10-tsig', inp.input_id])[:24]}"
            # 优先级：单条显式 sender > 配置 signal_sender > 兼容默认来源；严格用 is not None，禁止真假回退吞掉空串
            if inp.sender is not None:
                if not isinstance(inp.sender, str) or not inp.sender:
                    raise SchedulingInputError("字段 time_signal_sender_empty 单条报时显式 sender 不能为空字符串")
                sender = inp.sender
                src_kind = "explicit_input"
            elif configured_sender is not None:
                if not isinstance(configured_sender, str) or not configured_sender:
                    raise SchedulingInputError("字段 signal_sender_config_empty 配置 signal_sender 不能为空字符串")
                sender = configured_sender
                src_kind = "config_signal_sender"
            else:
                sender = default_sender
                src_kind = "default_fallback"
            self.last_signal_sender_info = (sender, src_kind)
            claims = (BeliefClaim("public_time_signal", "public_clock", str(inp.at), False, inp.at),)
            deliver_at = inp.at
            update_mode = "accept"
            text = None
            fact_time = inp.at
            obs_type = "directed_message"
            vis_origin = "公开报时"
        else:
            message_id = f"extm-{digest(['pr10-ext-msg', inp.input_id])[:24]}"
            sender = inp.sender
            self.last_signal_sender_info = (sender, "external_message_sender")
            claims = tuple(BeliefClaim(c[0], c[1], c[2], c[3], c[4]) for c in inp.claims)
            deliver_at = inp.deliver_at
            update_mode = inp.update_mode
            text = inp.text
            fts = {c[4] for c in inp.claims if c[4] is not None}
            fact_time = next(iter(fts)) if len(fts) == 1 else now
            obs_type = "directed_message"
            vis_origin = None

        # R5：既有同 ID 信封若无本调度输入已成功写入依据，一律拒绝冒认为已发送（不覆写外部、不标 consumed）。
        # 运行内只有完成 branch.send_message 后调用方才随即标 consumed，因此正常未冲突路径不会走到既有分支。
        existing = {m.message_id for m in self.branch.cognition.messages()}
        if message_id in existing:
            raise SchedulingStateError(
                f"字段 external_message_id_collision 消息 ID {message_id} 已存在外部信封且无本次调度输入写入凭据，"
                "拒绝冒认为已发送或覆盖外部信封（输入保持未消费）")

        self.branch.send_message(
            message_id=message_id, sender=sender,
            receiver=(inp.receiver if inp.kind == "message" else tuple(inp.to)),
            claims=claims, deliver_at=deliver_at, sent_time=now, update_mode=update_mode,
            text=text, fact_time=fact_time, observation_type=obs_type, visible_origin=vis_origin,
        )
        self.metrics["external_sends"] += 1
        return message_id

    def subject_observation_snapshot(self, subject_id: str) -> tuple:
        v = self.branch.cognition.view_for(subject_id)
        self.metrics["view_reads"] += 1
        self.metrics["observation_scans"] += 1
        return (len(v.observations), v.perceived_time)

    def observations_slice_summary(self, subject_id: str, start_count: int) -> tuple:
        v = self.branch.cognition.view_for(subject_id)
        self.metrics["view_reads"] += 1
        out = []
        for idx in range(start_count, len(v.observations)):
            o = v.observations[idx]
            out.append((idx, o.obs_id, o.observation_type, o.learned_time, o.fact_time))
        return tuple(out)

    def perceived_time_of(self, subject_id: str):
        v = self.branch.cognition.view_for(subject_id)
        self.metrics["view_reads"] += 1
        return v.perceived_time

    def view_fingerprint_of(self, subject_id: str) -> str:
        v = self.branch.cognition.view_for(subject_id)
        self.metrics["view_reads"] += 1
        return v.fingerprint()

    def review_subject(self, subject_id: str):
        try:
            out = self.session.review(subject_id)
        except PendingReconciliationError:
            raise
        self.metrics["reviews"] += 1
        return out

    def preview_subject(self, subject_id: str):
        out = self.session.preview_step(subject_id)
        self.metrics["previews"] += 1
        return out

    def commit_ticket(self, ticket):
        self.metrics["commits"] += 1
        return self.session.commit_step(ticket, step_budget=1)

    def reconcile_session(self) -> dict:
        self.metrics["reconciles"] += 1
        return self.session.reconcile()

    def has_pending_reconciliation(self) -> bool:
        return bool(self.session.has_pending_reconciliation)

    def committed_event_count(self) -> int:
        return int(self.branch.runtime.execution_count())

    def message_envelope_count(self) -> int:
        return len(self.branch.cognition.messages())

    def observation_count_of(self, subject_id: str) -> int:
        return int(len(self.branch.cognition.view_for(subject_id).observations))


__all__ = ["LegacyBridge", "DeliveryBatchResult"]
