"""PR09 规划数据模型：全部为冻结值对象，嵌套列表/字典深冻结，禁止外部引用修改与全局单例。"""
from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
import math

from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json

from .errors import PlanningInputError

GUARD_KINDS = ("belief_is", "belief_status", "message_match", "time_compare", "goal_field")
NODE_KINDS = ("choose", "send", "attempt", "await", "end")
PLAN_STATUSES = ("active", "pending_review", "ended", "superseded")
GOAL_PUBLIC_FIELDS = ("state", "progress_status", "subjective_satisfied", "pursuing", "has_commitment", "pending_review")

_GUARD_SPEC = {
    "belief_is": (("axis", "subject", "value"), ("fact_time",)),
    "belief_status": (("axis", "subject", "value", "status"), ("fact_time",)),
    "message_match": (("axis", "value"), ("subject", "negate", "claimed_sender", "min_sent_time",
                                          "extra_claims", "min_claim_fact_time", "max_claim_fact_time")),
    "time_compare": (("op", "threshold"), ()),
    "goal_field": (("field", "value"), ("goal_id",)),
}


def freeze_strict(value, label: str = "value"):
    """深冻结 JSON 数据；拒绝外部可变对象引用、集合、回调、NaN/Inf 与非字符串键。"""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise PlanningInputError(f"{label} 不允许 NaN/Inf：{value!r}")
        return value
    if isinstance(value, MappingProxyType):
        return MappingProxyType({k: freeze_strict(v, label) for k, v in value.items()})
    if isinstance(value, dict):
        for k in value:
            if not isinstance(k, str):
                raise PlanningInputError(f"{label} 的键必须是字符串：{k!r}")
        return MappingProxyType({k: freeze_strict(v, f"{label}.{k}") for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(freeze_strict(v, label) for v in value)
    raise PlanningInputError(f"{label} 含非 JSON 可序列化对象（可能是账本/预览/回调透传）：{type(value).__name__}")


def thaw(value):
    if isinstance(value, MappingProxyType) or isinstance(value, dict):
        return {k: thaw(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [thaw(v) for v in value]
    return value


def canon(value) -> str:
    return canonical_json(thaw(value))


def digest(value) -> str:
    return content_fingerprint(canon(value))


def _nonempty(value, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise PlanningInputError(f"{label} 必须是非空字符串，得到 {value!r}")
    return value


def _int_min(value, label: str, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise PlanningInputError(f"{label} 必须是 >= {minimum} 的整数，得到 {value!r}")
    return value


def _num_or_none(value, label: str):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or (isinstance(value, float) and not math.isfinite(value)):
        raise PlanningInputError(f"{label} 必须是有限数字或 None，得到 {value!r}")
    return value


def _norm_pairs(params, label: str) -> tuple:
    raw = params.items() if isinstance(params, dict) else tuple(params)
    out = []
    seen = set()
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2 or not isinstance(item[0], str) or not item[0]:
            raise PlanningInputError(f"{label} 参数项必须是 (非空字符串键, 值)：{item!r}")
        k, v = item
        if k in seen:
            raise PlanningInputError(f"{label} 参数名重复：{k!r}")
        seen.add(k)
        out.append((k, freeze_strict(v, f"{label}.{k}")))
    return tuple(sorted(out, key=lambda kv: kv[0]))


def check_exact_keys(keys, required, optional=(), label="params"):
    ks = set(keys)
    req = set(required)
    opt = set(optional)
    missing = sorted(req - ks)
    extra = sorted(ks - req - opt)
    if missing or extra:
        raise PlanningInputError(f"{label} 参数键不完整或含未知参数：缺少 {missing}，未知 {extra}")





def validate_guard_params(kind: str, params_dict: dict) -> None:
    if kind not in GUARD_KINDS:
        raise PlanningInputError(f"未知守卫类型：{kind!r}（可选 {GUARD_KINDS}）")
    req, opt = _GUARD_SPEC[kind]
    check_exact_keys(params_dict.keys(), req, opt, label=f"guard[{kind}]")
    if kind in ("belief_is", "belief_status"):
        _nonempty(params_dict["axis"], "guard.axis")
        if not isinstance(params_dict["subject"], str) or not params_dict["subject"]:
            raise PlanningInputError("guard.subject 必须是非空字符串或 $self/$param: 记号")
        if not isinstance(params_dict["value"], str) or not params_dict["value"]:
            raise PlanningInputError("guard.value 必须是非空字符串或记号")
        if kind == "belief_status" and params_dict["status"] not in ("True", "False", "Unknown", "Both"):
            raise PlanningInputError(f"belief_status 期望状态非法：{params_dict.get('status')!r}")
        if "fact_time" in params_dict:
            ft = params_dict["fact_time"]
            if not (ft is None or (isinstance(ft, (int, float)) and not isinstance(ft, bool))):
                raise PlanningInputError("guard.fact_time 必须是有限数字或 None")
    elif kind == "message_match":
        _nonempty(params_dict["axis"], "guard.axis")
        if not isinstance(params_dict["value"], (str, int, float)) or isinstance(params_dict["value"], bool):
            raise PlanningInputError("message_match.value 必须是标量字符串或数字/记号")
        if "subject" in params_dict and params_dict["subject"] is not None and not isinstance(params_dict["subject"], str):
            raise PlanningInputError("message_match.subject 必须是字符串或 None")
        if "negate" in params_dict and not isinstance(params_dict["negate"], bool):
            raise PlanningInputError("message_match.negate 必须是布尔值")
        if "claimed_sender" in params_dict and params_dict["claimed_sender"] is not None and not isinstance(params_dict["claimed_sender"], str):
            raise PlanningInputError("message_match.claimed_sender 必须是字符串或 None")
        if "min_sent_time" in params_dict and params_dict["min_sent_time"] is not None:
            mst = params_dict["min_sent_time"]
            if not ((isinstance(mst, (int, float)) and not isinstance(mst, bool)) or (isinstance(mst, str) and mst.startswith("$param:"))):
                raise PlanningInputError("message_match.min_sent_time 必须是数字或 $param: 记号")
        for tf_key in ("min_claim_fact_time", "max_claim_fact_time"):
            if tf_key in params_dict and params_dict[tf_key] is not None:
                tv = params_dict[tf_key]
                if not ((isinstance(tv, (int, float)) and not isinstance(tv, bool)) or
                        (isinstance(tv, str) and ((tv.startswith("$param:") and len(tv) > 7) or tv == "$perceived_time"))):
                    raise PlanningInputError(f"message_match.{tf_key} 必须是数字、$param: 或 $perceived_time 记号")
        if "extra_claims" in params_dict:
            ec = params_dict["extra_claims"]
            if not isinstance(ec, (tuple, list)):
                raise PlanningInputError("message_match.extra_claims 必须是四元组序列")
            for item in ec:
                if not isinstance(item, (tuple, list)) or len(item) != 4:
                    raise PlanningInputError(f"extra_claims 项必须是 (axis, subject, value, negate)：{item!r}")
                ax, sb, vl, ng = item
                if not isinstance(ax, str) or not ax or (sb is not None and not isinstance(sb, str)):
                    raise PlanningInputError(f"extra_claims axis/subject 形状非法：{item!r}")
                if not isinstance(vl, (str, int, float)) or isinstance(vl, bool):
                    raise PlanningInputError(f"extra_claims value 必须是标量或记号：{item!r}")
                if not isinstance(ng, bool):
                    raise PlanningInputError(f"extra_claims negate 必须是布尔值：{item!r}")
    elif kind == "time_compare":
        if params_dict["op"] not in (">=", "<=", ">", "<", "=="):
            raise PlanningInputError(f"time_compare.op 非法：{params_dict['op']!r}")
        th = params_dict["threshold"]
        if not ((isinstance(th, (int, float)) and not isinstance(th, bool)) or (isinstance(th, str) and th.startswith("$param:"))):
            raise PlanningInputError(f"time_compare.threshold 必须是数字或 $param: 记号：{th!r}")
    elif kind == "goal_field":
        if params_dict["field"] not in GOAL_PUBLIC_FIELDS:
            raise PlanningInputError(f"goal_field.field 不在公开白名单：{params_dict['field']!r}")
        if not isinstance(params_dict["value"], (str, bool)) or isinstance(params_dict["value"], float):
            raise PlanningInputError("goal_field.value 必须是字符串或布尔值")


@dataclass(frozen=True)
class Guard:
    """声明式四值谓词：只含白名单类型与参数，不含表达式、回调或闭包。"""

    guard_id: str
    kind: str
    params: tuple = ()

    def __post_init__(self):
        _nonempty(self.guard_id, "Guard.guard_id")
        object.__setattr__(self, "params", _norm_pairs(self.params, "Guard.params"))
        validate_guard_params(self.kind, self.params_dict())

    def param(self, name, default=None):
        for k, v in self.params:
            if k == name:
                return v
        return default

    def params_dict(self) -> dict:
        return {k: v for k, v in self.params}

    def to_dict(self) -> dict:
        return {"guard_id": self.guard_id, "kind": self.kind,
                "params": [[k, thaw(v)] for k, v in self.params]}

    @classmethod
    def from_dict(cls, data) -> "Guard":
        if not isinstance(data, dict):
            raise PlanningInputError("Guard.from_dict 输入必须是对象")
        extra = set(data) - {"guard_id", "kind", "params"}
        if extra or "guard_id" not in data or "kind" not in data or "params" not in data:
            raise PlanningInputError(f"Guard 字段不完整或含未知字段：{sorted(extra)}")
        raw = data["params"]
        pairs = [(p[0], p[1]) for p in raw] if isinstance(raw, (list, tuple)) and (not raw or isinstance(raw[0], (list, tuple))) else tuple((k, v) for k, v in (raw.items() if isinstance(raw, dict) else ()))
        return cls(data["guard_id"], data["kind"], tuple(pairs))


def _norm_cases(cases) -> tuple:
    out = []
    seen_g = set()
    for item in cases:
        if isinstance(item, dict):
            g = Guard.from_dict(item["guard"])
            target = item["target"]
        else:
            if not isinstance(item, (list, tuple)) or len(item) != 2:
                raise PlanningInputError(f"choose cases 项必须是 (Guard, target)：{item!r}")
            g = item[0] if isinstance(item[0], Guard) else Guard.from_dict(item[0])
            target = item[1]
        if not isinstance(g, Guard):
            raise PlanningInputError("choose case 的 guard 必须是 Guard")
        _nonempty(target, "case.target")
        if g.guard_id in seen_g:
            raise PlanningInputError(f"同一 choose 节点内 guard_id 重复：{g.guard_id!r}")
        seen_g.add(g.guard_id)
        out.append((g, target))
    return tuple(sorted(out, key=lambda x: (x[0].guard_id, x[1])))


@dataclass(frozen=True)
class Node:
    """计划图节点（choose/send/attempt/await/end）。send/attempt/await 只有一个无条件后继 next。"""

    node_id: str
    kind: str
    next: str | None = None
    cases: tuple = ()
    else_target: str | None = None
    exclusive_group: str | None = None
    method_id: str | None = None
    action_type: str | None = None
    wake_guards: tuple = ()
    timeout_at: object = None
    allow_infinite: bool = False
    end_reason: str | None = None

    def __post_init__(self):
        _nonempty(self.node_id, "Node.node_id")
        if self.kind not in NODE_KINDS:
            raise PlanningInputError(f"未知节点类型 {self.kind!r}，可选 {NODE_KINDS}")
        if self.next is not None:
            _nonempty(self.next, "Node.next")
        if self.else_target is not None:
            _nonempty(self.else_target, "Node.else_target")
        if self.exclusive_group is not None:
            _nonempty(self.exclusive_group, "Node.exclusive_group")
        object.__setattr__(self, "cases", _norm_cases(self.cases))
        wg = []
        seen_wg = set()
        for w in self.wake_guards:
            wg_obj = w if isinstance(w, Guard) else Guard.from_dict(w)
            if wg_obj.guard_id in seen_wg:
                raise PlanningInputError(f"同一 await 节点内 wake guard_id 重复：{wg_obj.guard_id!r}")
            seen_wg.add(wg_obj.guard_id)
            wg.append(wg_obj)
        object.__setattr__(self, "wake_guards", tuple(sorted(wg, key=lambda g: g.guard_id)))
        if not isinstance(self.allow_infinite, bool):
            raise PlanningInputError("Node.allow_infinite 必须是布尔值")
        if self.timeout_at is not None and not isinstance(self.timeout_at, str):
            _num_or_none(self.timeout_at, "Node.timeout_at")
        if isinstance(self.timeout_at, str):
            if not self.timeout_at.startswith("$param:") or len(self.timeout_at) <= len("$param:"):
                raise PlanningInputError(f"Node.timeout_at 字符串仅允许 $param: 记号：{self.timeout_at!r}")
        for fld in ("method_id", "action_type", "end_reason"):
            val = getattr(self, fld)
            if val is not None:
                _nonempty(val, f"Node.{fld}")

    def to_dict(self) -> dict:
        return {
            "node_id": self.node_id, "kind": self.kind, "next": self.next,
            "cases": [{"guard": g.to_dict(), "target": t} for g, t in self.cases],
            "else_target": self.else_target, "exclusive_group": self.exclusive_group,
            "method_id": self.method_id, "action_type": self.action_type,
            "wake_guards": [g.to_dict() for g in self.wake_guards],
            "timeout_at": self.timeout_at, "allow_infinite": self.allow_infinite,
            "end_reason": self.end_reason,
        }

    @classmethod
    def from_dict(cls, data) -> "Node":
        if not isinstance(data, dict):
            raise PlanningInputError("Node.from_dict 输入必须是对象")
        allowed = {"node_id", "kind", "next", "cases", "else_target", "exclusive_group",
                   "method_id", "action_type", "wake_guards", "timeout_at", "allow_infinite", "end_reason"}
        extra = set(data) - allowed
        if extra or "node_id" not in data or "kind" not in data:
            raise PlanningInputError(f"Node 字段非法或缺失：未知 {sorted(extra)}")
        return cls(
            node_id=data["node_id"], kind=data["kind"], next=data.get("next"),
            cases=tuple((Guard.from_dict(c["guard"]), c["target"]) for c in data.get("cases", ())),
            else_target=data.get("else_target"), exclusive_group=data.get("exclusive_group"),
            method_id=data.get("method_id"), action_type=data.get("action_type"),
            wake_guards=tuple(Guard.from_dict(g) for g in data.get("wake_guards", ())),
            timeout_at=data.get("timeout_at"), allow_infinite=data.get("allow_infinite", False),
            end_reason=data.get("end_reason"),
        )


def _validate_param_sources(param_keys, param_sources) -> tuple:
    keys = tuple(_nonempty(k, "param_keys 项") for k in param_keys)
    if len(set(keys)) != len(keys):
        raise PlanningInputError("PlanTemplate.param_keys 不得重复")
    norm = []
    seen = set()
    for item in param_sources:
        if not isinstance(item, (list, tuple)) or len(item) != 2 or not isinstance(item[0], str):
            raise PlanningInputError(f"param_sources 项必须是 (参数名, 来源说明)：{item!r}")
        name, src = item[0], item[1]
        if name in seen:
            raise PlanningInputError(f"param_sources 参数名重复：{name!r}")
        seen.add(name)
        if not isinstance(src, (list, tuple)) or not src:
            raise PlanningInputError(f"param_sources[{name}] 来源必须是非空元组")
        src_t = tuple(freeze_strict(x, f"param_sources.{name}") for x in src)
        kind = src_t[0]
        if kind == "const" and len(src_t) == 2:
            pass
        elif kind == "public_request_code" and len(src_t) == 1:
            pass
        elif kind == "perceived_time" and len(src_t) == 1:
            pass
        elif kind == "message_claim_value" and len(src_t) in (4, 5):
            if not isinstance(src_t[1], str) or not src_t[1] or not isinstance(src_t[3], str) or not src_t[3]:
                raise PlanningInputError(f"message_claim_value 的轴名必须非空：{src_t!r}")
            if len(src_t) == 5 and src_t[4] is not None and not isinstance(src_t[4], str):
                raise PlanningInputError(f"message_claim_value 可选 match_subject 必须是字符串或 None：{src_t!r}")
        else:
            raise PlanningInputError(f"未知模板参数来源声明：{src!r}")
        norm.append((name, src_t))
    src_names = {n for n, _ in norm}
    if set(keys) != src_names:
        raise PlanningInputError(
            f"PlanTemplate.param_keys 与 param_sources 不一一对应：缺 {sorted(set(keys) - src_names)}，多 {sorted(src_names - set(keys))}")
    return keys, tuple(sorted(norm, key=lambda x: x[0]))


@dataclass(frozen=True)
class PlanTemplate:
    """有限条件计划模板：声明入口、节点、参数绑定与公开优先序；不含场景常量或回调。"""

    template_id: str
    version: int
    owner_role: str
    goal_template_id: str
    entry: str
    nodes: tuple
    param_keys: tuple = ()
    param_sources: tuple = ()
    priority: int | None = None
    entry_guard: Guard | None = None

    def __post_init__(self):
        for name in ("template_id", "owner_role", "goal_template_id", "entry"):
            _nonempty(getattr(self, name), f"PlanTemplate.{name}")
        _int_min(self.version, "PlanTemplate.version", 1)
        ns = []
        seen = set()
        for n in self.nodes:
            node = n if isinstance(n, Node) else Node.from_dict(n)
            if node.node_id in seen:
                raise PlanningInputError(f"PlanTemplate.nodes 节点 ID 重复：{node.node_id!r}")
            seen.add(node.node_id)
            ns.append(node)
        object.__setattr__(self, "nodes", tuple(sorted(ns, key=lambda n: n.node_id)))
        pk, ps = _validate_param_sources(self.param_keys, self.param_sources)
        object.__setattr__(self, "param_keys", tuple(sorted(pk)))
        object.__setattr__(self, "param_sources", ps)
        if self.priority is not None:
            if isinstance(self.priority, bool) or not isinstance(self.priority, int):
                raise PlanningInputError("PlanTemplate.priority 必须是整数或 None")
        eg = self.entry_guard
        if eg is not None and not isinstance(eg, Guard):
            eg = Guard.from_dict(eg)
            object.__setattr__(self, "entry_guard", eg)

    def node(self, node_id: str) -> Node | None:
        for n in self.nodes:
            if n.node_id == node_id:
                return n
        return None

    def param_source_map(self) -> dict:
        return {k: v for k, v in self.param_sources}

    def to_dict(self) -> dict:
        return {
            "template_id": self.template_id, "version": self.version,
            "owner_role": self.owner_role, "goal_template_id": self.goal_template_id,
            "entry": self.entry, "nodes": [n.to_dict() for n in self.nodes],
            "param_keys": list(self.param_keys), "param_sources": [[k, list(s)] for k, s in self.param_sources],
            "priority": self.priority, "entry_guard": self.entry_guard.to_dict() if self.entry_guard else None,
        }

    def digest(self) -> str:
        return digest(self.to_dict())

    def to_json(self) -> str:
        return canon(self.to_dict())

    @classmethod
    def from_dict(cls, data) -> "PlanTemplate":
        if not isinstance(data, dict):
            raise PlanningInputError("PlanTemplate.from_dict 输入必须是对象")
        allowed = {"template_id", "version", "owner_role", "goal_template_id", "entry", "nodes",
                   "param_keys", "param_sources", "priority", "entry_guard"}
        extra = set(data) - allowed
        if extra:
            raise PlanningInputError(f"PlanTemplate 未知字段：{sorted(extra)}")
        try:
            return cls(
                template_id=data["template_id"], version=data["version"], owner_role=data["owner_role"],
                goal_template_id=data["goal_template_id"], entry=data["entry"],
                nodes=tuple(Node.from_dict(n) for n in data["nodes"]),
                param_keys=tuple(data.get("param_keys", ())),
                param_sources=tuple((p[0], tuple(p[1])) for p in data.get("param_sources", ())),
                priority=data.get("priority"),
                entry_guard=Guard.from_dict(data["entry_guard"]) if data.get("entry_guard") is not None else None,
            )
        except KeyError as e:
            raise PlanningInputError(f"PlanTemplate 缺少必需字段：{e}") from e


def resolve_template_param_source(src, *, view, owner_id: str, request_code: str):
    """解析单个参数来源：纯函数，只看本人视图。返回 `(resolved_ok, value_or_None)`，歧义视为未解析。"""
    kind = src[0]
    if kind == "const":
        return True, thaw(src[1])
    if kind == "public_request_code":
        return True, request_code
    if kind == "perceived_time":
        return True, view.perceived_time
    if kind == "message_claim_value":
        _, match_axis, match_val, extract_axis = src[:4]
        match_subj = src[4] if len(src) == 5 else None
        found_values = set()
        for m in view.messages:
            claims = dict(m.content).get("claims", ()) or ()
            matched = any(c[0] == match_axis and c[2] == match_val and not bool(c[3])
                          and (match_subj is None or c[1] == match_subj) for c in claims if len(c) >= 4)
            if not matched:
                continue
            vals = {c[2] for c in claims if c[0] == extract_axis and not bool(c[3])}
            found_values.update(vals)
        if len(found_values) != 1:
            return False, None
        return True, next(iter(found_values))
    raise PlanningInputError(f"未知模板参数来源类型：{kind!r}")


def public_request_code_for(subject_id: str, public_seq: int) -> str:
    """公开请求关联码：只含发件人本地可见 ID 与发件人自己的公开序号，不含历史/世界/审计摘要。"""
    return f"{subject_id}-rq-{public_seq}"


def compute_plan_id(owner_id: str, goal_id: str, template_id: str, template_version: int,
                    public_seq: int, supersedes: str | None = None) -> str:
    """确定性的计划实例 ID（由公开主体/目标/模板与本地序号决定，跨预览稳定可复现）。"""
    return f"pl-{digest(['pr09-plan-id', owner_id, goal_id, template_id, template_version, public_seq, supersedes or ''])[:24]}"


def instantiate_plan_params(template: PlanTemplate, *, view, owner_id: str,
                            request_code: str) -> tuple[dict, tuple, bool]:
    """按声明 param_sources 解析冻结实参，返回 `(params_dict, unresolved_keys, ambiguous_flag)`。"""
    out = {}
    unresolved = []
    for pname, src in template.param_sources:
        ok, val = resolve_template_param_source(src, view=view, owner_id=owner_id, request_code=request_code)
        if ok and val is not None:
            out[pname] = thaw(freeze_strict(val, f"plan_params.{pname}"))
        else:
            unresolved.append(pname)
    missing = sorted(set(template.param_keys) - set(out))
    for k in missing:
        if k not in unresolved:
            unresolved.append(k)
    return out, tuple(sorted(unresolved)), False


@dataclass(frozen=True)
class PlanInstance:
    """单份计划实例：记录走到哪一步及公开请求码；不保存目标完成事实。"""

    plan_id: str
    owner_id: str
    goal_id: str
    template_id: str
    template_version: int
    template_digest: str
    params: tuple = ()
    node_id: str = ""
    progress_version: int = 1
    request_code: str | None = None
    used_attempts: int = 0
    end_reason: str | None = None
    status: str = "active"
    supersedes: str | None = None
    step_seq: int = 0
    public_seq: int = 1
    template_source: str = "initial-knowledge"
    subject_progress: str | None = None

    def __post_init__(self):
        for name in ("plan_id", "owner_id", "goal_id", "template_id", "template_digest", "node_id", "template_source"):
            _nonempty(getattr(self, name), f"PlanInstance.{name}")
        _int_min(self.template_version, "PlanInstance.template_version", 1)
        _int_min(self.progress_version, "PlanInstance.progress_version", 1)
        _int_min(self.used_attempts, "PlanInstance.used_attempts", 0)
        _int_min(self.step_seq, "PlanInstance.step_seq", 0)
        _int_min(self.public_seq, "PlanInstance.public_seq", 1)
        if self.status not in PLAN_STATUSES:
            raise PlanningInputError(f"PlanInstance.status 非法：{self.status!r}，可选 {PLAN_STATUSES}")
        if self.end_reason is not None:
            _nonempty(self.end_reason, "PlanInstance.end_reason")
        if self.status == "ended" and not self.end_reason:
            raise PlanningInputError("PlanInstance.status=ended 必须有 end_reason")
        if self.supersedes is not None:
            _nonempty(self.supersedes, "PlanInstance.supersedes")
        if self.request_code is not None:
            _nonempty(self.request_code, "PlanInstance.request_code")
        object.__setattr__(self, "params", _norm_pairs(self.params, "PlanInstance.params"))

    def param(self, name, default=None):
        for k, v in self.params:
            if k == name:
                return v
        return default

    def params_dict(self) -> dict:
        return {k: thaw(v) for k, v in self.params}

    def to_dict(self) -> dict:
        return {
            "plan_id": self.plan_id, "owner_id": self.owner_id, "goal_id": self.goal_id,
            "template_id": self.template_id, "template_version": self.template_version,
            "template_digest": self.template_digest, "params": [[k, thaw(v)] for k, v in self.params],
            "node_id": self.node_id, "progress_version": self.progress_version,
            "request_code": self.request_code, "used_attempts": self.used_attempts,
            "end_reason": self.end_reason, "status": self.status, "supersedes": self.supersedes,
            "step_seq": self.step_seq, "public_seq": self.public_seq,
            "template_source": self.template_source, "subject_progress": self.subject_progress,
        }

    @classmethod
    def from_dict(cls, data) -> "PlanInstance":
        if not isinstance(data, dict):
            raise PlanningInputError("PlanInstance.from_dict 输入必须是对象")
        allowed = set(cls.__dataclass_fields__)
        extra = set(data) - allowed
        if extra:
            raise PlanningInputError(f"PlanInstance 未知字段：{sorted(extra)}")
        try:
            return cls(**{k: (tuple((p[0], p[1]) for p in data[k]) if k == "params" and k in data else data[k])
                         for k in allowed if k in data})
        except TypeError as e:
            raise PlanningInputError(f"PlanInstance 缺字段：{e}") from e


@dataclass(frozen=True)
class StepReceipt:
    """后台步骤回执：外部记录引用、当时决定、前后计划版本与处理结果；仅供后台，不回填主体输入。"""

    command_id: str
    request_digest: str
    subject_id: str
    plan_id: str
    node_id: str
    action: dict | None
    decision: dict
    effect_kind: str
    message_id: str | None
    event_id: str | None
    plan_version_before: int
    plan_version_after: int
    result: str
    clock_now: float | int | None
    external_sequence: int | None = None
    replayed: bool = False
    attempt_id: str | None = None
    committed_event_id: str | None = None
    effect_digest: str = ""

    def __post_init__(self):
        for name in ("command_id", "request_digest", "subject_id", "plan_id", "node_id", "result"):
            _nonempty(getattr(self, name), f"StepReceipt.{name}")
        if self.effect_kind not in ("message", "event", "progress"):
            raise PlanningInputError(f"StepReceipt.effect_kind 非法：{self.effect_kind!r}")
        if self.effect_kind == "message":
            _nonempty(self.message_id, "message 回执 message_id")
            if self.event_id is not None or self.attempt_id is not None:
                raise PlanningInputError("消息回执不得混填 event_id/attempt_id")
            if self.committed_event_id is not None:
                raise PlanningInputError("消息回执不得携带 committed_event_id")
        elif self.effect_kind == "event":
            _nonempty(self.event_id, "event 回执 event_id（提案目标事件 ID）")
            if self.message_id is not None:
                raise PlanningInputError("事件回执不得混填 message_id")
            if self.attempt_id is None:
                object.__setattr__(self, "attempt_id", self.command_id)
            _nonempty(self.attempt_id, "StepReceipt.attempt_id（尝试内部标识）")
            _nonempty(self.effect_digest, "StepReceipt.effect_digest（尝试提案规范化效果摘要）")
            if self.result not in ("Committed", "Rejected", "Unresolved", "Conflict"):
                raise PlanningInputError(f"事件落定回执 result 必须是已确认的四种业务结果之一（Error 应留在待核对），得到 {self.result!r}")
            if self.result == "Committed":
                if self.committed_event_id is None:
                    object.__setattr__(self, "committed_event_id", self.event_id)
                if self.committed_event_id != self.event_id:
                    raise PlanningInputError("字段 receipt_commit_ref Committed 的 committed_event_id 必须等于本次提案 event_id")
                _int_min(self.external_sequence, "Committed external_sequence（正式记录序号）", 0)
            else:
                # 非 Committed 只保留尝试回执，绝不冒领正式提交记录或序号
                if self.committed_event_id is not None or self.external_sequence is not None:
                    raise PlanningInputError("字段 receipt_noncommit_ref 非 Committed 回执不得携带正式提交记录 ID 或序号")
        else:
            if (self.message_id is not None or self.event_id is not None or
                    self.attempt_id is not None or self.committed_event_id is not None):
                raise PlanningInputError("纯进度回执不得携带外部消息/事件 ID 或尝试/提交引用")
        if not isinstance(self.replayed, bool):
            raise PlanningInputError("StepReceipt.replayed 必须是布尔值")
        _int_min(self.plan_version_before, "plan_version_before", 1)
        _int_min(self.plan_version_after, "plan_version_after", 1)
        object.__setattr__(self, "action", freeze_strict(self.action, "StepReceipt.action") if self.action is not None else None)
        object.__setattr__(self, "decision", freeze_strict(self.decision, "StepReceipt.decision"))

    def to_dict(self) -> dict:
        return {
            "command_id": self.command_id, "request_digest": self.request_digest,
            "subject_id": self.subject_id, "plan_id": self.plan_id, "node_id": self.node_id,
            "action": thaw(self.action), "decision": thaw(self.decision),
            "effect_kind": self.effect_kind, "message_id": self.message_id, "event_id": self.event_id,
            "plan_version_before": self.plan_version_before, "plan_version_after": self.plan_version_after,
            "result": self.result, "clock_now": self.clock_now,
            "external_sequence": self.external_sequence, "replayed": self.replayed,
            "attempt_id": self.attempt_id, "committed_event_id": self.committed_event_id,
            "effect_digest": self.effect_digest,
        }

    @classmethod
    def from_dict(cls, data) -> "StepReceipt":
        if not isinstance(data, dict):
            raise PlanningInputError("StepReceipt.from_dict 输入必须是对象")
        allowed = set(cls.__dataclass_fields__)
        extra = set(data) - allowed
        if extra:
            raise PlanningInputError(f"StepReceipt 未知字段：{sorted(extra)}")
        try:
            return cls(**{k: data[k] for k in allowed if k in data})
        except TypeError as e:
            raise PlanningInputError(f"StepReceipt 缺字段：{e}") from e


@dataclass(frozen=True)
class PlanBook:
    """一份不可变计划书快照：实例集合、已落定回执与版本；同一主体同一目标最多一份活跃计划。"""

    book_version: int = 0
    instances: tuple = ()
    receipts: tuple = ()

    def __post_init__(self):
        _int_min(self.book_version, "PlanBook.book_version", 0)
        insts = tuple(i if isinstance(i, PlanInstance) else PlanInstance.from_dict(i) for i in self.instances)
        insts = tuple(sorted(insts, key=lambda i: i.plan_id))
        pids = [i.plan_id for i in insts]
        if len(set(pids)) != len(pids):
            raise PlanningInputError("PlanBook.instances 含重复 plan_id")
        active_keys = [(i.owner_id, i.goal_id) for i in insts if i.status in ("active", "pending_review")]
        if len(set(active_keys)) != len(active_keys):
            raise PlanningInputError("PlanBook 违反同一主体同一目标只允许一份活跃计划的约束")
        rcpts = tuple(r if isinstance(r, StepReceipt) else StepReceipt.from_dict(r) for r in self.receipts)
        r_cids = [r.command_id for r in rcpts]
        if len(set(r_cids)) != len(r_cids):
            raise PlanningInputError("PlanBook.receipts 含重复 command_id（同一命令只能有一张落定回执）")
        object.__setattr__(self, "instances", insts)
        object.__setattr__(self, "receipts", rcpts)

    def instance(self, plan_id: str) -> PlanInstance | None:
        for i in self.instances:
            if i.plan_id == plan_id:
                return i
        return None

    def active_for_goal(self, owner_id: str, goal_id: str) -> PlanInstance | None:
        found = [i for i in self.instances if i.owner_id == owner_id and i.goal_id == goal_id and i.status in ("active", "pending_review")]
        return found[0] if found else None

    def replace_instance(self, new_inst: PlanInstance) -> "PlanBook":
        out = [i for i in self.instances if i.plan_id != new_inst.plan_id] + [new_inst]
        return PlanBook(book_version=self.book_version + 1, instances=tuple(out), receipts=self.receipts)

    def append_receipt(self, receipt: StepReceipt, new_instances) -> "PlanBook":
        return PlanBook(book_version=self.book_version + 1, instances=tuple(new_instances),
                        receipts=tuple(self.receipts) + (receipt,))

    def to_dict(self) -> dict:
        return {
            "book_version": self.book_version,
            "instances": [i.to_dict() for i in self.instances],
            "receipts": [r.to_dict() for r in self.receipts],
        }

    def digest(self) -> str:
        return digest(self.to_dict())

    @classmethod
    def from_dict(cls, data) -> "PlanBook":
        if not isinstance(data, dict) or set(data) != {"book_version", "instances", "receipts"}:
            raise PlanningInputError("PlanBook 导出字段不完整或含未知字段")
        return cls(book_version=data["book_version"],
                   instances=tuple(PlanInstance.from_dict(x) for x in data["instances"]),
                   receipts=tuple(StepReceipt.from_dict(x) for x in data["receipts"]))


__all__ = [
    "GUARD_KINDS", "NODE_KINDS", "PLAN_STATUSES", "GOAL_PUBLIC_FIELDS",
    "Guard", "Node", "PlanTemplate", "PlanInstance", "PlanBook", "StepReceipt",
    "freeze_strict", "thaw", "canon", "digest", "check_exact_keys",
    "resolve_template_param_source", "validate_guard_params",
]
