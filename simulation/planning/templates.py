"""模板数据声明编译与注册表：纯静态校验，禁止任意表达式、回调、动态导入或执行字符串。"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from .bindings import EffectBinding, param_token_name
from .errors import PlanningInputError, TemplateCompileError
from .model import Guard, PlanTemplate, canon, digest


@dataclass(frozen=True)
class TemplateLimits:
    max_nodes: int = 32
    max_edges: int = 64

    def __post_init__(self):
        for f in ("max_nodes", "max_edges"):
            v = getattr(self, f)
            if isinstance(v, bool) or not isinstance(v, int) or v < 1:
                raise TemplateCompileError(f"TemplateLimits.{f} 必须是正整数：{v!r}")


def _guard_tokens(guard: Guard) -> set:
    out = set()
    for _, v in guard.params:
        tn = param_token_name(v)
        if tn is not None:
            out.add(tn)
    return out


def _node_successors_list(node) -> list:
    if node.kind == "choose":
        targets = [t for _, t in node.cases]
        if node.else_target is not None:
            targets.append(node.else_target)
        return targets
    if node.kind == "end":
        return []
    return [node.next]


def compile_template(template, *, methods=(), bindings=None, limits: TemplateLimits | None = None,
                     max_nodes: int | None = None, max_edges: int | None = None) -> PlanTemplate:
    """编译并做完整静态校验，返回规范化 PlanTemplate。任何结构/参数/适配违规抛 TemplateCompileError。"""
    try:
        t = template if isinstance(template, PlanTemplate) else PlanTemplate.from_dict(template)
    except PlanningInputError as e:
        raise TemplateCompileError(str(e)) from e

    try:
        lim = limits or TemplateLimits()
        mn = max_nodes if max_nodes is not None else lim.max_nodes
        me = max_edges if max_edges is not None else lim.max_edges
        lim = TemplateLimits(mn, me)
    except TemplateCompileError:
        raise
    except Exception as e:
        raise TemplateCompileError(f"模板规模配置非法：{e}") from e

    nodes = t.nodes
    if not nodes:
        raise TemplateCompileError("PlanTemplate.nodes 不能为空")
    if len(nodes) > lim.max_nodes:
        raise TemplateCompileError(f"模板节点数 {len(nodes)} 超过上限 {lim.max_nodes}")

    by_id = {n.node_id: n for n in nodes}
    if t.entry not in by_id:
        raise TemplateCompileError(f"唯一入口节点 {t.entry!r} 不存在于 nodes 中")

    edges = set()
    link_count = 0
    for n in nodes:
        if n.kind == "choose":
            if not n.cases:
                raise TemplateCompileError(f"choose 节点 {n.node_id} 必须声明非空 cases")
            if n.next is not None or n.wake_guards or n.timeout_at is not None or n.end_reason is not None:
                raise TemplateCompileError(f"choose 节点 {n.node_id} 携带了非 choose 专用字段（next/wake/timeout/end_reason）")
            link_count += len(n.cases) + (1 if n.else_target is not None else 0)
        elif n.kind in ("send", "attempt"):
            if not n.next:
                raise TemplateCompileError(f"{n.kind} 节点 {n.node_id} 缺少唯一无条件后继 next")
            if n.cases or n.else_target or n.wake_guards or n.timeout_at is not None or n.end_reason is not None:
                raise TemplateCompileError(f"{n.kind} 节点 {n.node_id} 只能含 next 与动作字段，不能夹带 cases/else/wake/end")
            link_count += 1
            for required_f in ("method_id", "action_type"):
                if not getattr(n, required_f):
                    raise TemplateCompileError(f"{n.kind} 节点 {n.node_id} 缺少 {required_f}")
        elif n.kind == "await":
            if not n.next:
                raise TemplateCompileError(f"await 节点 {n.node_id} 缺少后继 next（禁止靠自循环表达等待）")
            if n.cases or n.else_target or n.end_reason is not None:
                raise TemplateCompileError(f"await 节点 {n.node_id} 不得含 cases/else/end_reason")
            if not n.wake_guards and n.timeout_at is None and not n.allow_infinite:
                raise TemplateCompileError(
                    f"await 节点 {n.node_id} 必须声明唤醒信号与截止处理，或显式 allow_infinite=True")
            if isinstance(n.timeout_at, str):
                tn = param_token_name(n.timeout_at)
                if tn is None or tn not in t.param_keys:
                    raise TemplateCompileError(f"await {n.node_id} 的 timeout_at 参数记号未在 param_keys 声明：{n.timeout_at!r}")
            link_count += 1
        elif n.kind == "end":
            if n.next is not None or n.cases or n.else_target or n.wake_guards or n.timeout_at is not None or n.end_reason is None:
                raise TemplateCompileError(f"end 节点 {n.node_id} 必须是带非空 end_reason 且无后继的终点")

        for dst in _node_successors_list(n):
            if dst not in by_id:
                raise TemplateCompileError(f"节点 {n.node_id} 的后继 {dst!r} 不存在")
            edges.add((n.node_id, dst))

    if link_count > lim.max_edges or len(edges) > lim.max_edges:
        raise TemplateCompileError(f"模板边数 {len(edges)}/{link_count} 超过上限 {lim.max_edges}")

    # 后继形态约束：send/attempt 无条件后继须先到 await 或 end
    for n in nodes:
        if n.kind in ("send", "attempt"):
            target_kind = by_id[n.next].kind
            if target_kind not in ("await", "end"):
                raise TemplateCompileError(
                    f"{n.kind} 节点 {n.node_id} 的无条件后继须先到 await 或 end，实际为 {target_kind}（{n.next}）")

    # 可达性与孤儿检查
    seen = set()
    q = deque([t.entry])
    seen.add(t.entry)
    while q:
        cur = q.popleft()
        for dst in _node_successors_list(by_id[cur]):
            if dst not in seen:
                seen.add(dst)
                q.append(dst)
    orphans = sorted(set(by_id) - seen)
    if orphans:
        raise TemplateCompileError(f"模板含从入口不可达的孤儿节点：{orphans}")

    # 无环检查（Kahn 拓扑）
    indeg = {nid: 0 for nid in by_id}
    for u, v in edges:
        indeg[v] += 1
    topo_q = deque(sorted(nid for nid, d in indeg.items() if d == 0))
    topo_count = 0
    while topo_q:
        u = topo_q.popleft()
        topo_count += 1
        for v in sorted(dst for uu, dst in edges if uu == u):
            indeg[v] -= 1
            if indeg[v] == 0:
                topo_q.append(v)
    if topo_count != len(by_id):
        cyclic = sorted(nid for nid, d in indeg.items() if d > 0)
        raise TemplateCompileError(f"模板图含环（含 await 自循环），剩余环上节点：{cyclic}")

    # 所有路径终点均为 end（无死胡同非 end 节点，且每个节点都能到达 end）
    for n in nodes:
        if not _node_successors_list(n) and n.kind != "end":
            raise TemplateCompileError(f"节点 {n.node_id} 无后继但不是 end 终点，非等待路径无终点")
    rev = {nid: [] for nid in by_id}
    for u, v in edges:
        rev[v].append(u)
    can_reach_end = set(n.node_id for n in nodes if n.kind == "end")
    q = deque(sorted(can_reach_end))
    while q:
        cur = q.popleft()
        for prev in rev[cur]:
            if prev not in can_reach_end:
                can_reach_end.add(prev)
                q.append(prev)
    dead_nodes = sorted(set(by_id) - can_reach_end)
    if dead_nodes:
        raise TemplateCompileError(f"存在无法到达任何 end 终点的节点：{dead_nodes}")

    # 守卫与参数声明双向完整性
    all_guards = []
    if t.entry_guard is not None:
        all_guards.append(t.entry_guard)
    for n in nodes:
        all_guards.extend(g for g, _ in n.cases)
        all_guards.extend(n.wake_guards)
    for g in all_guards:
        for pname in _guard_tokens(g):
            if pname not in t.param_keys:
                raise TemplateCompileError(f"守卫 {g.guard_id} 引用了未在 param_keys 声明的参数 `{pname}`")

    # 动作类型与方法声明/效果适配核验
    methods_by_id = {}
    for m in methods or ():
        mid = getattr(m, "method_id", None)
        if mid is not None:
            methods_by_id[mid] = m
    binding_map = None
    if bindings is not None:
        binding_map = {}
        for b in bindings or ():
            if not isinstance(b, EffectBinding):
                raise TemplateCompileError(f"bindings 元素必须是 EffectBinding，得到 {type(b).__name__}")
            if b.action_type in binding_map:
                raise TemplateCompileError(f"同一 action_type 注册了多个不同绑定声明：{b.action_type!r}（拒绝歧义适配）")
            binding_map[b.action_type] = b

    for n in nodes:
        if n.kind not in ("send", "attempt"):
            continue
        if methods_by_id:
            mi = methods_by_id.get(n.method_id)
            if mi is None:
                raise TemplateCompileError(f"节点 {n.node_id} 的 method_id={n.method_id!r} 未在已知 MethodInfo 声明中")
            if mi.action_type != n.action_type:
                raise TemplateCompileError(
                    f"节点 {n.node_id} 的 action_type={n.action_type!r} 与 MethodInfo.action_type={mi.action_type!r} 不一致")
            if n.kind == "attempt" and getattr(mi.window, "duration", None) != 0:
                raise TemplateCompileError(
                    f"attempt 节点 {n.node_id} 的方法 {n.method_id} 的 Window.duration={mi.window.duration} 非 0；"
                    "本轮仅支持 Window.duration=0 的瞬时现场交接，不虚构非瞬时物理在途状态")
        if binding_map is not None:
            b = binding_map.get(n.action_type)
            if b is None:
                raise TemplateCompileError(f"节点 {n.node_id} 的 action_type={n.action_type!r} 没有声明效果适配绑定")
            expected_bkind = "message" if n.kind == "send" else "event"
            if b.kind != expected_bkind:
                raise TemplateCompileError(
                    f"{n.kind} 节点 {n.node_id} 需要 {expected_bkind} 绑定，实际绑定为 {b.kind}")

    return PlanTemplate.from_dict(t.to_dict())


class TemplateRegistry:
    """按 `(template_id, version)` 绑定规范化模板内容：同内容幂等，同号异内容拒绝；实例固定注册版本。"""

    def __init__(self, templates=(), *, methods=(), bindings=None, limits: TemplateLimits | None = None):
        self._items: dict[tuple[str, int], PlanTemplate] = {}
        self._methods = tuple(methods or ())
        self._bindings = bindings
        self._limits = limits
        for t in templates or ():
            self.register(t)

    def register(self, template, *, methods=None, bindings=None) -> PlanTemplate:
        compiled = compile_template(
            template,
            methods=self._methods if methods is None else methods,
            bindings=self._bindings if bindings is None else bindings,
            limits=self._limits,
        )
        key = (compiled.template_id, compiled.version)
        if key in self._items:
            old = self._items[key]
            if old.to_json() != compiled.to_json():
                raise TemplateCompileError(
                    f"同号异内容模板拒绝注册：{key[0]} v{key[1]} 已绑定摘要 {old.digest()[:12]}，"
                    f"新内容摘要 {compiled.digest()[:12]}")
            return old
        self._items[key] = compiled
        return compiled

    def get(self, template_id: str, version: int) -> PlanTemplate:
        key = (template_id, version)
        if key not in self._items:
            raise TemplateCompileError(f"模板未注册：{key[0]!r} v{key[1]}")
        return self._items[key]

    def all(self) -> tuple[PlanTemplate, ...]:
        return tuple(self._items[k] for k in sorted(self._items))

    def digest(self) -> str:
        return digest([[t.template_id, t.version, t.digest()] for t in self.all()])

    def __len__(self) -> int:
        return len(self._items)

    def __contains__(self, item) -> bool:
        if isinstance(item, tuple) and len(item) == 2:
            return item in self._items
        if isinstance(item, str):
            return any(k[0] == item for k in self._items)
        return False


__all__ = ["TemplateLimits", "TemplateRegistry", "compile_template"]
