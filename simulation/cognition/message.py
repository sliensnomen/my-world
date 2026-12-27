"""信息传递、接收与延迟送达：消息信封与按接收者独立的投递记录。"""
from __future__ import annotations

import heapq
import json
from dataclasses import dataclass

from .belief import BeliefClaim, UPDATE_MODES, check_time

DELIVERY_STATUSES = ("pending", "delivered", "failed")


def make_delivery_id(message_id: str, receiver: str) -> str:
    """无歧义的结构化投递身份编码（规范 JSON 二元组，杜绝 `::` 分隔符碰撞）。"""
    if not isinstance(message_id, str) or not message_id or not isinstance(receiver, str) or not receiver:
        raise ValueError("message_id 与 receiver 必须是非空字符串")
    return json.dumps([message_id, receiver], ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class Message:
    """消息信封（后台记录）。

    `sender` 是后台记录的真实发送者；`claimed_sender` 与 `visible_origin` 是接收者可见的
    来源说法；`actual_origin` 是后台才可见的来源性质（如 `forged-document`、`rumor`）。
    消息内容可以完全由发送方/测试指定，允许错误、撒谎或偶然猜中真相。
    """

    message_id: str
    sender: str
    claimed_sender: str | None
    visible_origin: str
    actual_origin: str
    sent_time: float | int
    fact_time: float | int | None
    claims: tuple[BeliefClaim, ...]
    text: str | None = None
    observation_type: str = "directed_message"
    rule_id: str = "directed-message"
    rule_version: int = 1
    update_mode: str | None = None
    correction_scope: str | None = None

    def __post_init__(self) -> None:
        for name in ("message_id", "sender", "visible_origin", "actual_origin",
                     "observation_type", "rule_id"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"Message.{name} 必须是非空字符串")
        if self.claimed_sender is not None and (not isinstance(self.claimed_sender, str)
                                               or not self.claimed_sender):
            raise ValueError("Message.claimed_sender 必须是非空字符串或 None")
        if self.text is not None and not isinstance(self.text, str):
            raise ValueError("Message.text 必须是字符串或 None")
        check_time(self.sent_time, "Message.sent_time")
        if self.sent_time is None:
            raise ValueError("Message.sent_time 不能为 None")
        check_time(self.fact_time, "Message.fact_time")
        if self.update_mode is not None and self.update_mode not in UPDATE_MODES:
            raise ValueError(f"Message.update_mode 非法：{self.update_mode!r}")
        if self.correction_scope is not None and self.correction_scope not in ("value", "axis_subject"):
            raise ValueError(f"Message.correction_scope 非法：{self.correction_scope!r}")
        if isinstance(self.rule_version, bool) or not isinstance(self.rule_version, int) \
                or self.rule_version < 1:
            raise ValueError("Message.rule_version 必须是正整数")
        claims = tuple(self.claims)
        if any(not isinstance(c, BeliefClaim) for c in claims):
            raise ValueError("Message.claims 必须都是 BeliefClaim")
        object.__setattr__(self, "claims", claims)

    def to_dict(self) -> dict:
        return {
            "message_id": self.message_id, "sender": self.sender,
            "claimed_sender": self.claimed_sender, "visible_origin": self.visible_origin,
            "actual_origin": self.actual_origin, "sent_time": self.sent_time,
            "fact_time": self.fact_time, "claims": [c.to_dict() for c in self.claims],
            "text": self.text, "observation_type": self.observation_type,
            "rule_id": self.rule_id, "rule_version": self.rule_version,
            "update_mode": self.update_mode, "correction_scope": self.correction_scope,
        }

    @classmethod
    def from_dict(cls, data) -> "Message":
        if not isinstance(data, dict):
            raise ValueError("Message 必须是对象")
        keys = ("message_id", "sender", "claimed_sender", "visible_origin", "actual_origin",
                "sent_time", "fact_time", "claims", "text", "observation_type", "rule_id",
                "rule_version", "update_mode")
        for key in keys:
            if key not in data:
                raise ValueError(f"Message 缺字段 {key}")
        return cls(
            message_id=data["message_id"], sender=data["sender"],
            claimed_sender=data["claimed_sender"], visible_origin=data["visible_origin"],
            actual_origin=data["actual_origin"], sent_time=data["sent_time"],
            fact_time=data["fact_time"],
            claims=tuple(BeliefClaim.from_dict(c) for c in data["claims"]),
            text=data["text"], observation_type=data["observation_type"],
            rule_id=data["rule_id"], rule_version=data["rule_version"],
            update_mode=data["update_mode"], correction_scope=data.get("correction_scope"),
        )


@dataclass(frozen=True)
class Delivery:
    """一条面向特定接收者的投递任务（`delivery_id = message_id + "::" + receiver`）。"""

    delivery_id: str
    message_id: str
    receiver: str
    deliver_at: float | int
    status: str = "pending"
    delivered_at: float | int | None = None
    obs_seq: int | None = None

    def __post_init__(self) -> None:
        for name in ("delivery_id", "message_id", "receiver"):
            v = getattr(self, name)
            if not isinstance(v, str) or not v:
                raise ValueError(f"Delivery.{name} 必须是非空字符串")
        check_time(self.deliver_at, "Delivery.deliver_at")
        if self.deliver_at is None:
            raise ValueError("Delivery.deliver_at 不能为 None")
        if self.delivery_id != make_delivery_id(self.message_id, self.receiver):
            raise ValueError("delivery_id 与 (message_id, receiver) 的结构化编码不一致")
        if self.status not in DELIVERY_STATUSES:
            raise ValueError(f"未知投递状态：{self.status!r}")
        check_time(self.delivered_at, "Delivery.delivered_at")
        if self.status == "delivered":
            if self.delivered_at is None:
                raise ValueError("已投递记录必须有 delivered_at")
            if isinstance(self.obs_seq, bool) or not isinstance(self.obs_seq, int) or self.obs_seq < 1:
                raise ValueError("已投递记录必须有正整数 obs_seq")
        elif self.delivered_at is not None or self.obs_seq is not None:
            raise ValueError("未投递/失败投递不得有 delivered_at 或 obs_seq")

    def to_dict(self) -> dict:
        return {
            "delivery_id": self.delivery_id, "message_id": self.message_id,
            "receiver": self.receiver, "deliver_at": self.deliver_at,
            "status": self.status, "delivered_at": self.delivered_at, "obs_seq": self.obs_seq,
        }

    @classmethod
    def from_dict(cls, data) -> "Delivery":
        if not isinstance(data, dict):
            raise ValueError("Delivery 必须是对象")
        keys = ("delivery_id", "message_id", "receiver", "deliver_at", "status",
                "delivered_at", "obs_seq")
        for key in keys:
            if key not in data:
                raise ValueError(f"Delivery 缺字段 {key}")
        return cls(**{k: data[k] for k in keys})


class PendingQueue:
    """待投递最小堆：按 `(deliver_at, 持久化入队序号)` 排序，恢复后保持原入队顺序。

    peek 只窥视不移除；只有投递成功（ack）或明确失败/撤销（discard）才移出 `_pending_ids`。
    `enqueue_seq` 在创建投递时分配并随快照持久化，重排 `deliver_at` 不改变入队序号。
    """

    def __init__(self):
        self._heap: list[tuple] = []
        self._pending_ids: set[str] = set()
        self._seq_of: dict[str, int] = {}
        self._enqueue_counter = 0

    def push(self, delivery: Delivery, *, enqueue_seq: int | None = None) -> None:
        if delivery.status != "pending":
            raise ValueError("只能把 pending 投递放入待投递队列")
        if delivery.delivery_id in self._pending_ids:
            return
        if enqueue_seq is None:
            self._enqueue_counter += 1
            seq = self._enqueue_counter
        else:
            if isinstance(enqueue_seq, bool) or not isinstance(enqueue_seq, int) or enqueue_seq < 1:
                raise ValueError("enqueue_seq 必须是正整数")
            seq = enqueue_seq
            self._enqueue_counter = max(self._enqueue_counter, seq)
        self._seq_of[delivery.delivery_id] = seq
        self._pending_ids.add(delivery.delivery_id)
        heapq.heappush(self._heap, (delivery.deliver_at, seq, delivery.delivery_id))

    def enqueue_seq_map(self) -> dict[str, int]:
        """当前所有待投递项的持久化入队序号映射（供快照保存）。"""
        return {did: self._seq_of[did] for did in sorted(self._pending_ids)}

    def peek_due(self, now, skip=frozenset()):
        stashed = []
        found = None
        try:
            while self._heap:
                at, _seq, did = self._heap[0]
                if did not in self._pending_ids:
                    heapq.heappop(self._heap)
                    continue
                if at > now:
                    break
                if did in skip:
                    stashed.append(heapq.heappop(self._heap))
                    continue
                found = did
                break
        finally:
            for item in stashed:
                heapq.heappush(self._heap, item)
        return found

    def reschedule(self, delivery_id: str, new_deliver_at) -> None:
        if delivery_id not in self._pending_ids:
            raise ValueError("只能重排仍在待投递集合中的投递")
        seq_of = self._seq_of
        self._heap = [(new_deliver_at if did == delivery_id else at, seq_of[did], did)
                      for at, _seq, did in self._heap if did in self._pending_ids]
        heapq.heapify(self._heap)

    def ack(self, delivery_id: str) -> None:
        self._pending_ids.discard(delivery_id)
        self._seq_of.pop(delivery_id, None)

    def discard(self, delivery_id: str) -> None:
        self._pending_ids.discard(delivery_id)
        self._seq_of.pop(delivery_id, None)

    def pending_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._pending_ids))

    def __len__(self) -> int:
        return len(self._pending_ids)


__all__ = ["Message", "Delivery", "PendingQueue", "DELIVERY_STATUSES", "make_delivery_id"]
