"""行动身份绑定与唯一效果构造：ActionRef 双向完整核验，生成确定消息或 PR03 EventProposal。"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from simulation.cognition.belief import BeliefClaim, UPDATE_MODES
from simulation.execution.proposal import EventProposal
from simulation.opportunity.model import ActionRef, Window

from .errors import PlanningInputError
from .model import canon, check_exact_keys, digest

_TOKEN_PREFIX = "$param:"


def param_token_name(value):
    if isinstance(value, str) and value.startswith(_TOKEN_PREFIX) and len(value) > len(_TOKEN_PREFIX):
        return value[len(_TOKEN_PREFIX):]
    return None


def resolve_param_value(spec, params: dict, *, actor: str):
    """解析字面量、`$self` 或 `$param:name`；找不到参数时返回 None（由调用方判错）。"""
    if spec == "$self":
        return actor
    tname = param_token_name(spec)
    if tname is not None:
        return params.get(tname)
    return spec


@dataclass(frozen=True)
class EffectBinding:
    """一种行动类型的声明式效果适配（消息或现场 custody_transfer 交接）。"""

    action_type: str
    kind: str
    param_keys: tuple
    receiver_param: str = "receiver"
    item_param: str | None = None
    location_param: str | None = None
    claims: tuple = ()
    update_mode: str = "accept"
    deliver_offset: object = 1
    text_param: str | None = None
    fact_time_param: str | None = None

    def __post_init__(self):
        if not isinstance(self.action_type, str) or not self.action_type:
            raise PlanningInputError("EffectBinding.action_type 必须非空")
        if self.kind not in ("message", "event"):
            raise PlanningInputError(f"EffectBinding.kind 必须是 message 或 event：{self.kind!r}")
        pk = tuple(self.param_keys)
        if not all(isinstance(k, str) and k for k in pk) or len(set(pk)) != len(pk):
            raise PlanningInputError("EffectBinding.param_keys 必须是非空且不重复的字符串元组")
        object.__setattr__(self, "param_keys", tuple(sorted(pk)))
        pk_set = set(self.param_keys)
        if not isinstance(self.receiver_param, str) or self.receiver_param not in pk_set:
            raise PlanningInputError("EffectBinding.receiver_param 必须在 param_keys 中")
        if self.text_param is not None and self.text_param not in pk_set:
            raise PlanningInputError("EffectBinding.text_param 必须在 param_keys 中")
        if self.fact_time_param is not None and self.fact_time_param not in pk_set:
            raise PlanningInputError("EffectBinding.fact_time_param 必须在 param_keys 中")

        if self.kind == "event":
            if self.action_type != "custody_transfer":
                raise PlanningInputError(
                    f"V1 不支持的事件执行语义 `{self.action_type}`：PR09 仅适配现场 custody_transfer，"
                    "其余事件语义在绑定/模板注册时拒绝")
            for fld in ("item_param", "location_param"):
                v = getattr(self, fld)
                if not isinstance(v, str) or v not in pk_set:
                    raise PlanningInputError(f"event 绑定 {fld} 必须在 param_keys 中")
            mapped = {self.receiver_param, self.item_param, self.location_param}
            if pk_set != mapped or self.claims:
                raise PlanningInputError(
                    "custody_transfer 绑定的 param_keys 必须与 receiver/item/location 参数精确一一对应，不允许多余未映射参数")
        else:
            if self.update_mode not in UPDATE_MODES:
                raise PlanningInputError(f"消息 update_mode 非法：{self.update_mode!r}")
            if not self.claims:
                raise PlanningInputError("消息绑定必须声明非空结构化 claims，禁止纯文本或空调料消息")
            used = {self.receiver_param}
            if self.text_param is not None:
                used.add(self.text_param)
            if self.fact_time_param is not None:
                used.add(self.fact_time_param)
            if "deliver_at" in pk_set:
                used.add("deliver_at")
            if isinstance(self.deliver_offset, bool) or not isinstance(self.deliver_offset, (int, float)):
                raise PlanningInputError("EffectBinding.deliver_offset 必须是有限数字")
            norm_claims = []
            seen_axes = set()
            for item in self.claims:
                if not isinstance(item, (list, tuple)) or len(item) != 4:
                    raise PlanningInputError(f"绑定 claims 项必须是 (axis, subj_spec, val_spec, negate)：{item!r}")
                axis, subj_s, val_s, neg = item
                if not isinstance(axis, str) or not axis or not isinstance(neg, bool):
                    raise PlanningInputError(f"绑定 claim axis 非空字符串、negate 布尔：{item!r}")
                for spec_v in (subj_s, val_s):
                    if not isinstance(spec_v, (str, int, float)) or isinstance(spec_v, bool):
                        raise PlanningInputError(f"绑定 claim 参数来源必须是字面标量或 $param: 记号：{spec_v!r}")
                    tn = param_token_name(spec_v)
                    if tn is not None:
                        if tn not in pk_set:
                            raise PlanningInputError(f"绑定 claim 引用了未声明参数 `{tn}`")
                        used.add(tn)
                norm_claims.append((axis, subj_s, val_s, neg))
            unused = sorted(pk_set - used)
            if unused:
                raise PlanningInputError(f"消息绑定的以下 param_keys 未映射到消息任何字段（拒绝多余参数）：{unused}")
            object.__setattr__(self, "claims", tuple(sorted(norm_claims, key=lambda c: (c[0], canon(c[1]), canon(c[2]), c[3]))))
            object.__setattr__(self, "claims", tuple(tuple(c) for c in self.claims))
        object.__setattr__(self, "param_keys", tuple(sorted(pk)))

    def to_dict(self) -> dict:
        return {
            "action_type": self.action_type, "kind": self.kind, "param_keys": list(self.param_keys),
            "receiver_param": self.receiver_param, "item_param": self.item_param,
            "location_param": self.location_param, "claims": [list(c) for c in self.claims],
            "update_mode": self.update_mode, "deliver_offset": self.deliver_offset,
            "text_param": self.text_param, "fact_time_param": self.fact_time_param,
        }

    @classmethod
    def from_dict(cls, data) -> "EffectBinding":
        if not isinstance(data, dict):
            raise PlanningInputError("EffectBinding.from_dict 输入必须是对象")
        extra = set(data) - set(cls.__dataclass_fields__)
        if extra:
            raise PlanningInputError(f"EffectBinding 未知字段：{sorted(extra)}")
        kwargs = dict(data)
        kwargs["param_keys"] = tuple(kwargs.get("param_keys", ()))
        kwargs["claims"] = tuple(tuple(c) for c in kwargs.get("claims", ()))
        return cls(**kwargs)


@dataclass(frozen=True)
class CompiledEffect:
    """build_effect 的纯函数产物：不含 Branch/Runtime，由 session 决定是否及如何执行。"""

    kind: str
    message_payload: dict | None
    proposal: EventProposal | None

    def __post_init__(self):
        if self.kind not in ("message", "event"):
            raise PlanningInputError(f"CompiledEffect.kind 非法：{self.kind!r}")
        if self.kind == "message":
            if not isinstance(self.message_payload, dict) or self.proposal is not None:
                raise PlanningInputError("message 效果必须提供 message_payload 且不含 proposal")
            object.__setattr__(self, "message_payload", dict(self.message_payload))
        else:
            if not isinstance(self.proposal, EventProposal) or self.message_payload is not None:
                raise PlanningInputError("event 效果必须提供 EventProposal 且不含 message_payload")

    def to_send_kwargs(self) -> dict:
        return dict(self.message_payload)

    def to_dict(self) -> dict:
        if self.kind == "message":
            p = self.message_payload
            return {
                "kind": "message", "message_id": p["message_id"], "sender": p["sender"],
                "receiver": p["receiver"] if isinstance(p["receiver"], str) else list(p["receiver"]),
                "claims": [c.to_dict() for c in p["claims"]], "deliver_at": p["deliver_at"],
                "sent_time": p["sent_time"], "claimed_sender": p["claimed_sender"],
                "update_mode": p["update_mode"], "text": p["text"], "fact_time": p["fact_time"],
            }
        return {"kind": "event", "proposal": self.proposal.to_dict()}

    def digest(self) -> str:
        return digest(self.to_dict())


def coerce_action_ref(action) -> ActionRef:
    """从 ActionRef 或含 key 字典复原 ActionRef，核对重算 key 与完整规范化字段（拒绝同 key 换内容）。"""
    if isinstance(action, ActionRef):
        ar = action
        raw = action.to_dict()
    elif isinstance(action, Mapping):
        raw = dict(action)
        if "key" not in raw:
            raise PlanningInputError("行动字典缺少 key 字段")
        try:
            ar = ActionRef.from_dict(raw)
        except Exception as e:
            raise PlanningInputError(f"行动字典不是合法 ActionRef：{e}") from e
        if ar.key() != raw["key"]:
            raise PlanningInputError(f"行动 key 与按内容重算不符：声明 key={raw['key']!r}，重算 key={ar.key()!r}")
    else:
        raise PlanningInputError(f"行动必须是 ActionRef 或字典，得到 {type(action).__name__}")
    rebuilt = ActionRef.from_dict(ar.to_dict())
    if canon(rebuilt.to_dict()) != canon(raw):
        raise PlanningInputError("ActionRef 完整规范化内容（含 stage/window/params 规范化）与输入不一致")
    return rebuilt


def _resolve_claim_values(binding: EffectBinding, params: dict, actor: str):
    out = []
    for axis, subj_s, val_s, neg in binding.claims:
        subj_v = resolve_param_value(subj_s, params, actor=actor)
        val_v = resolve_param_value(val_s, params, actor=actor)
        if not isinstance(subj_v, str) or not subj_v or not isinstance(val_v, str) or not val_v:
            raise PlanningInputError(
                f"绑定消息 claim `{axis}` 的 subject/value 必须解析为非空字符串（subject={subj_v!r}, value={val_v!r}）")
        out.append((axis, subj_v, val_v, neg))
    return tuple(out)


def validate_binding(action, *, subject_id: str, binding: EffectBinding,
                     expected_params=None, expected_window=None) -> ActionRef:
    """唯一绑定校验：主体、action_type、参数双向完整性、窗口、ActionRef key 与内容一致性。"""
    if not isinstance(subject_id, str) or not subject_id:
        raise PlanningInputError("validate_binding 的 subject_id 必须非空")
    if not isinstance(binding, EffectBinding):
        raise PlanningInputError("validate_binding 的 binding 必须是 EffectBinding")
    ar = coerce_action_ref(action)
    if ar.actor != subject_id:
        raise PlanningInputError(f"行动 actor={ar.actor!r} 与主体 {subject_id!r} 不一致（禁止同人不同 ActorRef）")
    if ar.action_type != binding.action_type:
        raise PlanningInputError(f"行动类型 {ar.action_type!r} 与绑定声明 {binding.action_type!r} 不一致")
    params = ar.params_dict()
    missing = sorted(set(binding.param_keys) - set(params))
    extra = sorted(set(params) - set(binding.param_keys))
    if missing or extra:
        raise PlanningInputError(f"行动参数与绑定双向覆盖失败：缺少 {missing}，多出 {extra}")
    if expected_params is not None:
        exp_d = dict(expected_params.items()) if isinstance(expected_params, dict) else dict(expected_params)
        exp_missing = sorted(k for k in exp_d if k not in params or canon(params[k]) != canon(exp_d[k]))
        exp_extra = sorted(set(exp_d) - set(params))
        if exp_missing or exp_extra:
            raise PlanningInputError(
                f"行动参数与已核验方法参数不一致：不符 {[(k, params.get(k), exp_d.get(k)) for k in exp_missing]}")
    if expected_window is not None:
        win = expected_window if isinstance(expected_window, Window) else Window.from_dict(expected_window)
        if canon(ar.window.to_dict()) != canon(win.to_dict()):
            raise PlanningInputError("行动 window 与方法声明窗口不一致（禁止改窗口重算）")
    receiver = params.get(binding.receiver_param)
    if not isinstance(receiver, str) or not receiver:
        raise PlanningInputError(f"参数 `{binding.receiver_param}` 必须是非空接收者 ID，得到 {receiver!r}")
    if "deliver_at" in params:
        dv = params["deliver_at"]
        if isinstance(dv, bool) or not isinstance(dv, (int, float)):
            raise PlanningInputError(f"deliver_at 必须是有限数字，得到 {dv!r}")
    if binding.text_param is not None and params.get(binding.text_param) is not None and not isinstance(params.get(binding.text_param), str):
        raise PlanningInputError("消息 text 参数必须是字符串或 None")
    if binding.kind == "event":
        for pname in (binding.item_param, binding.location_param):
            v = params.get(pname)
            if not isinstance(v, str) or not v:
                raise PlanningInputError(f"交接参数 {pname} 必须是非空字符串：{v!r}")
    else:
        _resolve_claim_values(binding, params, ar.actor)
    return ar


def build_effect(action, *, binding: EffectBinding, command_id: str, clock_now,
                 expected_params=None, expected_window=None, rule_version: int = 1) -> CompiledEffect:
    """由已核验 ActionRef 生成确定的消息 kwargs 或 EventProposal；不读 Branch/Runtime，不收外部提案。"""
    if not isinstance(command_id, str) or not command_id:
        raise PlanningInputError("build_effect 的 command_id 必须非空")
    if isinstance(clock_now, bool) or not isinstance(clock_now, (int, float)):
        raise PlanningInputError("build_effect 的 clock_now 必须是有限数字（世界时钟须已锚定）")
    actor_guess = action.actor if isinstance(action, ActionRef) else (action.get("actor") if isinstance(action, Mapping) else None)
    ar = validate_binding(action, subject_id=actor_guess, binding=binding,
                          expected_params=expected_params, expected_window=expected_window)
    params = ar.params_dict()
    if binding.kind == "message":
        message_id = f"pm-{digest(['pr09-message-id', command_id])[:32]}"
        subj_val_ft = clock_now
        if binding.fact_time_param is not None:
            subj_val_ft = params[binding.fact_time_param]
        claims = tuple(BeliefClaim(axis, s, v, neg, subj_val_ft)
                       for axis, s, v, neg in _resolve_claim_values(binding, params, ar.actor))
        deliver_at = params["deliver_at"] if "deliver_at" in params else clock_now + binding.deliver_offset
        if deliver_at < clock_now:
            raise PlanningInputError(f"消息 deliver_at={deliver_at} 早于当前时钟 {clock_now}")
        payload = {
            "message_id": message_id, "sender": ar.actor, "receiver": params[binding.receiver_param],
            "claims": claims, "deliver_at": deliver_at, "sent_time": clock_now,
            "claimed_sender": ar.actor, "update_mode": binding.update_mode,
            "text": params.get(binding.text_param) if binding.text_param is not None else None,
            "fact_time": clock_now if binding.fact_time_param is None else subj_val_ft,
        }
        return CompiledEffect(kind="message", message_payload=payload, proposal=None)

    receiver = params[binding.receiver_param]
    item = params[binding.item_param]
    location = params[binding.location_param]
    event_id = f"pev-{digest(['pr09-event-id', command_id])[:32]}"
    try:
        proposal = EventProposal(
            event_id=event_id, event_type=binding.action_type, actor=ar.actor,
            participants=(("receiver", receiver),), objects=(item,), at=clock_now,
            location=location, params=(), origin="decider", parents=(), rule_version=rule_version,
        )
    except Exception as e:
        raise PlanningInputError(f"构造 custody_transfer 提案失败：{e}") from e
    return CompiledEffect(kind="event", message_payload=None, proposal=proposal)


__all__ = ["EffectBinding", "CompiledEffect", "validate_binding", "build_effect",
           "coerce_action_ref", "param_token_name", "resolve_param_value"]
