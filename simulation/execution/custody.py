"""保管权交接（CustodyTransfer）：已经完成的**现场实物交接**。

保管权、所有权与物理位置分别处理：本规则**只写 `custodian`**，不改 `holder`、不改
`location`、不动存在窗口。远程委托、法定保管权变更、代理交付属于另外的事件规则，不通过
放宽现场交接的前置条件实现。
"""
from __future__ import annotations

from simulation import Status

from .conditions import ConditionResult
from .rules import (EffectSpec, EventRule, exists_condition, input_condition,
                    value_condition, version_condition)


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
        loc = proposal.location or ""
        place_entity = world.state().entities.get(loc) if loc else None
        if place_entity is None:
            type_status, type_detail = Status.UNKNOWN, f"交接地点 `{loc}` 无实体卡，地点类型未确认"
        elif place_entity.type == "location":
            type_status, type_detail = Status.TRUE, f"交接地点 `{loc}` 是 location"
        else:
            type_status, type_detail = Status.FALSE, f"交接地点 `{loc}` 是 {place_entity.type}，不是 location"

        conditions = [
            exists_condition("deliverer_exists", world, actor or ""),
            exists_condition("receiver_exists", world, receiver or ""),
            exists_condition("item_exists", world, item),
            exists_condition("location_exists", world, loc),
            ConditionResult("location_is_place", type_status, detail=type_detail,
                            origin_refs=(f"entity:{loc}",)),
            value_condition("deliverer_is_custodian", world.effective("custodian", item),
                            actor, "物品的有效保管人"),
            value_condition("deliverer_at_location",
                            world.effective("location", actor or ""),
                            proposal.location, "交付者位置"),
            value_condition("receiver_at_location",
                            world.effective("location", receiver or ""),
                            proposal.location, "接收者位置"),
            value_condition("item_at_location",
                            world.effective("location", item),
                            proposal.location, "物品位置"),
            ConditionResult(
                "distinct_parties",
                Status.TRUE if (actor and receiver and actor != receiver) else Status.FALSE,
                detail=f"交付者 {actor!r} 与接收者 {receiver!r} 需不同"),
        ]
        return tuple(conditions)

    def effects(self, proposal, world):
        item = proposal.objects[0]
        receiver = proposal.participant("receiver")
        return (EffectSpec("custodian", item, receiver),)
