"""保管权交接（CustodyTransfer）。

保管权、所有权与物理位置分别处理：本规则**只写 `custodian`**，不改 `holder`、不改
`location`、不动存在窗口。

位置条件的口径（写清不含糊）：交接地点 `location` 必须声明；交付者与物品的当前有效位置
若为已知则必须与交接地点一致，未知/未决则该必要前提为 Unknown（未决），冲突为 Both。
"""
from __future__ import annotations

from simulation import Status

from .conditions import ConditionResult
from .rules import (EffectSpec, EventRule, exists_condition, input_condition,
                    time_condition, value_condition, version_condition)


class CustodyTransferRule(EventRule):
    rule_id = "custody-transfer"
    version = 1
    event_type = "custody_transfer"
    read_axes = ("custodian", "location")
    write_axes = ("custodian",)
    input_spec = "actor=交付者；participants 含唯一 receiver；objects 恰 1 个物品；location=交接地点"
    conflict_spec = "custodian 单值；基础冲突→Both；同刻串行提交按账本顺序"

    def check_inputs(self, proposal):
        receiver = proposal.participant("receiver")
        roles_ok = (len(proposal.participants) == 1 and receiver is not None)
        actor_ok = isinstance(proposal.actor, str) and bool(proposal.actor)
        objs_ok = len(proposal.objects) == 1
        loc_ok = isinstance(proposal.location, str) and bool(proposal.location)
        return (
            version_condition(proposal, self.version),
            input_condition("input_deliverer", actor_ok, f"交付者 actor={proposal.actor!r}"),
            input_condition("input_receiver", roles_ok,
                            f"participants={list(proposal.participants)}，需唯一 receiver"),
            input_condition("input_object", objs_ok, f"objects={list(proposal.objects)}，需恰 1 个"),
            input_condition("input_location", loc_ok, f"交接地点 location={proposal.location!r}"),
        )

    def preconditions(self, proposal, world):
        actor = proposal.actor
        receiver = proposal.participant("receiver")
        item = proposal.objects[0] if proposal.objects else ""
        conditions = [
            time_condition(proposal, world),
            exists_condition("deliverer_exists", world, actor or ""),
            exists_condition("receiver_exists", world, receiver or ""),
            exists_condition("item_exists", world, item),
            value_condition("deliverer_is_custodian", world.effective("custodian", item),
                            actor, "铜灯/物品的有效保管人" if item else "有效保管人"),
        ]
        # 位置条件：交付者与物品（位置未知则未决不执行）
        conditions.append(value_condition("deliverer_at_location",
                                          world.effective("location", actor or ""),
                                          proposal.location, "交付者位置"))
        conditions.append(value_condition("item_at_location",
                                          world.effective("location", item),
                                          proposal.location, "物品位置"))
        conditions.append(ConditionResult(
            "distinct_parties",
            Status.TRUE if (actor and receiver and actor != receiver) else Status.FALSE,
            detail=f"交付者 {actor!r} 与接收者 {receiver!r} 需不同"))
        return tuple(conditions)

    def effects(self, proposal, world):
        item = proposal.objects[0]
        receiver = proposal.participant("receiver")
        return (EffectSpec("custodian", item, receiver),)
