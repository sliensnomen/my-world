"""PR09 单分支单写者会话：独占持有当前目标书、计划书、版本、已应用意向上下文与待核对尝试。"""
from __future__ import annotations

from dataclasses import dataclass, replace
import threading
from types import MappingProxyType

from simulation import Status
from simulation.history import Branch, HistoryManager
from simulation.motivation import (MethodInfo, MotivationBook, MotivationStrategy, SubjectProfile,
                                   apply_decision, preview_decision)
from simulation.motivation.input import build_motivation_input
from simulation.motivation.binding import branch_instance_key, branch_world_state_digest
from simulation.motivation.ledger import GoalLedger, initial_ledger
from simulation.motivation.model import GoalTemplate
from simulation.motivation.util import thaw_json
from simulation.opportunity import KnownMethod, build_subject_input
from simulation.opportunity.model import Window

from .bindings import EffectBinding, build_effect, coerce_action_ref, param_token_name, validate_binding
from .errors import (PendingReconciliationError, PlanCheckpointError, PlanningCrossBranchError,
                     PlanningInputError, PlanningStaleError, SessionFrozenError, TemplateCompileError)
from .model import (PlanBook, PlanInstance, PlanTemplate, StepReceipt, canon, compute_plan_id,
                    digest, instantiate_plan_params, public_request_code_for, thaw,
                    resolve_template_param_source)
from .policy import choose_step, evaluate_template_candidate
from collections.abc import Mapping
from .subject import (public_goal_projection, public_intention_projection, project_subject)
from .templates import TemplateRegistry


@dataclass(frozen=True)
class SessionConfig:
    profiles: tuple
    goal_templates_by_subject: tuple
    methods: tuple
    known_methods: tuple
    strategy: MotivationStrategy
    plan_registry: TemplateRegistry
    bindings: tuple
    repertoire: tuple
    time_capacity: object = 1
    review_budget: int | None = None
    role_config_version: int = 1

    def __post_init__(self):
        if not isinstance(self.strategy, MotivationStrategy):
            raise PlanningInputError("SessionConfig.strategy 必须是 MotivationStrategy")
        if not isinstance(self.plan_registry, TemplateRegistry):
            raise PlanningInputError("SessionConfig.plan_registry 必须是 TemplateRegistry")
        profs = tuple(self.profiles)
        for p in profs:
            if not isinstance(p, SubjectProfile):
                raise PlanningInputError("SessionConfig.profiles 元素必须是 PR08 SubjectProfile")
        sids = [p.subject_id for p in profs]
        if not profs or len(set(sids)) != len(sids):
            raise PlanningInputError("SessionConfig.profiles 必须非空且主体唯一")
        object.__setattr__(self, "profiles", tuple(sorted(profs, key=lambda p: p.subject_id)))
        profile_set = set(sids)
        gt_map = {}
        for item in self.goal_templates_by_subject:
            sid, gts = item
            if sid not in profile_set or sid in gt_map:
                raise PlanningInputError(f"goal_templates_by_subject 主体未知或重复：{sid!r}")
            gts_t = tuple(gts)
            for gt in gts_t:
                if not isinstance(gt, GoalTemplate):
                    raise PlanningInputError("goal_templates_by_subject 目标模板必须是 PR08 GoalTemplate")
            gt_map[sid] = tuple(sorted(gts_t, key=lambda g: (g.template_id, g.version)))
        object.__setattr__(self, "goal_templates_by_subject",
                           tuple((sid, gt_map.get(sid, ())) for sid in sorted(profile_set)))

        ms = tuple(self.methods)
        for m in ms:
            if not isinstance(m, MethodInfo):
                raise PlanningInputError("SessionConfig.methods 元素必须是 PR08 MethodInfo")
        mids = [m.method_id for m in ms]
        if len(set(mids)) != len(mids):
            raise PlanningInputError("SessionConfig.methods 含重复 method_id")
        object.__setattr__(self, "methods", tuple(sorted(ms, key=lambda m: m.method_id)))

        kms = tuple(self.known_methods)
        km_by_label = {}
        for km in kms:
            if not isinstance(km, KnownMethod):
                raise PlanningInputError("SessionConfig.known_methods 元素必须是 PR07 KnownMethod")
            if km.label in km_by_label:
                raise PlanningInputError(f"KnownMethod.label 重复（约定 label=method_id 做显式对应）：{km.label!r}")
            km_by_label[km.label] = km
        for m in ms:
            km = km_by_label.get(m.method_id)
            if km is None:
                raise PlanningInputError(f"MethodInfo {m.method_id!r} 缺少 label 等于 method_id 的对应 KnownMethod")
            if (km.action_type != m.action_type or km.stage != m.stage or
                    km.window.to_dict() != m.window.to_dict()):
                raise PlanningInputError(f"KnownMethod({m.method_id}) 与 MethodInfo 的 action_type/stage/window 不一致")
            km_pd = {n: (kind, tuple(vs)) for n, kind, vs in km.params_template}
            mi_pd = dict(m.params)
            if set(km_pd) != set(mi_pd):
                raise PlanningInputError(f"KnownMethod({m.method_id}) 参数名与 MethodInfo.params 不一一对应")
            for k, v in mi_pd.items():
                kind, vs = km_pd[k]
                if kind != "literal" or vs != (v,):
                    raise PlanningInputError(f"KnownMethod({m.method_id}) 参数 {k} 须为 literal 且与 MethodInfo 值一致")
        object.__setattr__(self, "known_methods", tuple(sorted(kms, key=lambda k: (k.action_type, k.label))))

        bs = tuple(self.bindings)
        ats = [b.action_type for b in bs]
        if len(set(ats)) != len(ats):
            raise PlanningInputError("SessionConfig.bindings 含重复 action_type")
        object.__setattr__(self, "bindings", tuple(sorted(bs, key=lambda b: (b.action_type, b.kind))))

        rep_norm = []
        seen_rep = set()
        for entry in self.repertoire:
            if len(entry) != 5:
                raise PlanningInputError("repertoire 项必须是 (subject_id, template_id, version, source, source_ref)")
            sid, tid, ver, src, sref = entry
            if sid not in profile_set or not isinstance(src, str) or not src or not isinstance(sref, str) or not sref:
                raise PlanningInputError(f"repertoire 主体或来源非法：{entry!r}")
            self.plan_registry.get(tid, ver)
            rkey = (sid, tid, ver)
            if rkey in seen_rep:
                raise PlanningInputError(f"主体已学模板重复：{rkey}")
            seen_rep.add(rkey)
            rep_norm.append((sid, tid, ver, src, sref))
        object.__setattr__(self, "repertoire", tuple(sorted(rep_norm)))

        if self.time_capacity is not None and (isinstance(self.time_capacity, bool) or not isinstance(self.time_capacity, (int, float)) or self.time_capacity < 0):
            raise PlanningInputError("SessionConfig.time_capacity 必须是非负数字或 None")
        if self.review_budget is not None and (isinstance(self.review_budget, bool) or not isinstance(self.review_budget, int) or self.review_budget < 0):
            raise PlanningInputError("SessionConfig.review_budget 必须是非负整数或 None")
        if isinstance(self.role_config_version, bool) or not isinstance(self.role_config_version, int) or self.role_config_version < 1:
            raise PlanningInputError("SessionConfig.role_config_version 必须是正整数")

    def profile_for(self, subject_id: str) -> SubjectProfile:
        for p in self.profiles:
            if p.subject_id == subject_id:
                return p
        raise PlanningInputError(f"主体 {subject_id!r} 不在会话配置 profiles 中")

    def goal_templates_for(self, subject_id: str) -> tuple:
        for sid, gts in self.goal_templates_by_subject:
            if sid == subject_id:
                return gts
        return ()

    def method_ids_for(self, subject_id: str) -> tuple:
        out = set()
        for gt in self.goal_templates_for(subject_id):
            out.update(gt.method_ids)
        return tuple(sorted(out))

    def methods_for(self, subject_id: str) -> tuple:
        allowed = set(self.method_ids_for(subject_id))
        return tuple(m for m in self.methods if m.method_id in allowed)

    def known_methods_for(self, subject_id: str) -> tuple:
        allowed = set(self.method_ids_for(subject_id))
        return tuple(km for km in self.known_methods if km.label in allowed)

    def binding_for(self, action_type: str) -> EffectBinding:
        for b in self.bindings:
            if b.action_type == action_type:
                return b
        raise PlanningInputError(f"会话未配置 action_type={action_type!r} 的效果绑定")

    def repertoire_for(self, subject_id: str) -> tuple:
        return tuple(r for r in self.repertoire if r[0] == subject_id)


@dataclass(frozen=True)
class ReviewResult:
    preview: object
    record: object
    ledger_version: int
    changed: bool


@dataclass(frozen=True)
class _AppliedRecord:
    preview: object
    record: object
    subject_input: object
    methods: tuple
    known_methods: tuple
    ledger_version: int
    ledger_digest: str
    view_fingerprint: str
    review_seq: int
    consumed: bool = False


class _SessionToken:
    def __init__(self, generation: int):
        self.generation = generation
        self.session = None


class _BranchSessionHolder:
    def __init__(self):
        self.lock = threading.RLock()
        self.active_token: _SessionToken | None = None
        self.next_generation: int = 0


def _manager_holders(manager) -> dict:
    holders = getattr(manager, "_pr09_session_holders", None)
    if holders is None:
        holders = {}
        setattr(manager, "_pr09_session_holders", holders)
    return holders


def _holder_for(manager, history_id: str, *, create: bool = True) -> _BranchSessionHolder:
    holders = _manager_holders(manager)
    hid = str(history_id)
    if hid not in holders:
        if not create:
            raise PlanningInputError(f"分支 {hid} 没有会话持有者")
        holders[hid] = _BranchSessionHolder()
    return holders[hid]


def _plan_lineage_map(manager, *, create=False) -> dict:
    m = getattr(manager, "_pr09_plan_lineage", None)
    if m is None:
        if not create:
            return {}
        m = {}
        setattr(manager, "_pr09_plan_lineage", m)
    return m


def _plan_checkpoint_origins(manager, *, create=False) -> dict:
    m = getattr(manager, "_pr09_plan_checkpoint_origins", None)
    if m is None:
        if not create:
            return {}
        m = {}
        setattr(manager, "_pr09_plan_checkpoint_origins", m)
    return m


def _record_plan_branch_lineage(manager, branch, source_kind: str) -> None:
    lin = _plan_lineage_map(manager, create=True)
    bid = str(branch.history_id)
    prev = lin.get(bid) or {}
    ceiling = prev.get("ceiling_before_first_plan")
    if ceiling is None:
        ceiling = branch.checkpoint_position_ceiling
    lin[bid] = {
        "parent_history_id": (str(branch.parent_history_id) if branch.parent_history_id is not None else None),
        "fork_checkpoint_id": branch.fork_checkpoint_id,
        "recorded_by": source_kind,
        "ceiling_before_first_plan": ceiling,
    }


def _cp_carries_plan_prefix(manager, cp_id, lin: dict, cp_origins: dict, visited: frozenset) -> bool:
    if not cp_id:
        return False
    if cp_id in cp_origins:
        return True
    try:
        cp = manager.checkpoint(cp_id)
    except Exception:
        return False
    point = cp.fork_point
    src_hid = str(point.source_history_id)
    rec = lin.get(src_hid)
    if rec is not None and point.checkpoint_position > rec.get("ceiling_before_first_plan", 0):
        return True
    try:
        src_branch = manager.get(src_hid)
    except Exception:
        return False
    return _branch_inherits_plan_prefix(manager, src_branch, lin, cp_origins, visited)


def _branch_inherits_plan_prefix(manager, branch, lin: dict, cp_origins: dict, visited=frozenset()) -> bool:
    bid = str(branch.history_id)
    if bid in visited:
        return False
    next_visited = visited | {bid}
    for cp_id in (branch.fork_checkpoint_id, branch.recovery_checkpoint_id):
        if _cp_carries_plan_prefix(manager, cp_id, lin, cp_origins, next_visited):
            return True
    return False


def _branch_plan_prefix_reason(manager, branch) -> str | None:
    """按实际分叉检查点位置相对父支首次规划前水位的先后判断继承，不用祖先当前是否规划反推过去。"""
    cp_origins = _plan_checkpoint_origins(manager)
    lin = _plan_lineage_map(manager)
    bid = str(branch.history_id)
    if bid in lin:
        return f"branch_recorded:{bid}"
    for cp in (branch.fork_checkpoint_id, branch.recovery_checkpoint_id):
        if cp and cp in cp_origins:
            return f"checkpoint_plan_origin:{cp}"
    if _branch_inherits_plan_prefix(manager, branch, lin, cp_origins):
        return "inherited_plan_checkpoint_prefix"
    return None


def _resolved_pair(mi: MethodInfo, km: KnownMethod, params_map: dict):
    new_mi_params = []
    for k, v in mi.params:
        tn = param_token_name(v)
        if tn is not None:
            rv = params_map.get(tn)
            if rv is None:
                return None
            new_mi_params.append((k, rv))
        else:
            new_mi_params.append((k, v))
    new_km_pt = []
    for name, kind, vals in km.params_template:
        if kind != "literal":
            return None
        nvals = []
        for x in vals:
            tx = param_token_name(x)
            if tx is not None:
                rv = params_map.get(tx)
                if rv is None:
                    return None
                nvals.append(rv)
            else:
                nvals.append(x)
        new_km_pt.append((name, kind, tuple(nvals)))
    mi_r = replace(mi, params=tuple(new_mi_params))
    km_r = replace(km, params_template=tuple(new_km_pt))
    return mi_r, km_r


def _public_request_code(subject_id: str, public_seq: int) -> str:
    return f"{subject_id}-rq-{public_seq}"


def _next_public_seq(plan_book: PlanBook, subject_id: str) -> int:
    return 1 + max((i.public_seq for i in plan_book.instances if i.owner_id == subject_id), default=0)


class PlanSession:
    """单分支单写者会话；对外只读暴露当前目标书/计划书快照，所有变更只能经规定方法。"""

    def __init__(self, *, manager: HistoryManager, branch: Branch, config: SessionConfig,
                 goal_book: MotivationBook, plan_book: PlanBook, generation: int,
                 token: _SessionToken, initial_command_receipts: tuple = ()):
        self._manager = manager
        self._branch = branch
        self._history_id = str(branch.history_id)
        self.config = config
        self._goal_book = goal_book
        self._plan_book = plan_book
        self._generation = generation
        self._token = token
        self._closed = False
        self._close_reason = None
        self._applied: dict = {}
        self._review_seq = 0
        self._pending_commands: dict = {}
        self._completed_commands: dict = {}
        for r in initial_command_receipts:
            self._completed_commands[r.command_id] = (r.request_digest, r)
        self._stats = {
            "reviews": 0, "preview_calls": 0, "choose_calls": 0, "route_checks": 0, "commit_calls": 0,
            "progress_commits": 0, "message_sends": 0, "event_attempts": 0,
            "duplicates_replayed": 0, "waits": 0, "reconciliations": 0, "step_budget_zero": 0,
            "window_missed": 0, "restores": 0,
        }
        self._stats_lock = threading.Lock()

    @classmethod
    def start(cls, manager, history_id, *, config: SessionConfig,
              initial_ledgers=None, initial_book: MotivationBook | None = None) -> "PlanSession":
        if not isinstance(manager, HistoryManager):
            raise PlanningCrossBranchError("PlanSession.start 的 manager 必须是真实 PR05 HistoryManager")
        if not isinstance(config, SessionConfig):
            raise PlanningInputError("PlanSession.start 的 config 必须是 SessionConfig")
        if initial_ledgers is not None and initial_book is not None:
            raise PlanningInputError("initial_ledgers 与 initial_book 不能同时传入")
        bid = str(history_id)
        try:
            branch = manager.get(bid)
        except Exception as e:
            raise PlanningInputError(f"分支 {bid} 不存在于该管理器：{e}") from e
        holder = _holder_for(manager, bid)
        with holder.lock:
            if branch.lifecycle != "active" or branch.read_only:
                raise SessionFrozenError(f"分支 {bid} 当前生命周期={branch.lifecycle} read_only={branch.read_only}，不能启动写会话")
            if holder.active_token is not None and holder.active_token.session is not None and not holder.active_token.session._closed:
                raise SessionFrozenError(f"字段 session_unique_active 同一管理器同一分支只能有一个有效写会话：{bid}")
            plan_lineage_reason = _branch_plan_prefix_reason(manager, branch)
            if plan_lineage_reason is not None:
                raise PlanCheckpointError(
                    f"字段 plan_start_inherited_prefix 分支携带已有规划历史或检查点来源（{plan_lineage_reason}），"
                    "普通 PlanSession.start 不得用空计划覆盖继承前缀；请用 restore_plan_session 配套恢复")

            ledgers = {}
            stats = {}
            if initial_book is not None:
                if not isinstance(initial_book, MotivationBook) or initial_book.history_ref != str(branch.history_id):
                    raise PlanningCrossBranchError("initial_book 必须是绑定当前分支 history_id 的 MotivationBook")
                stats = thaw_json(initial_book.stats)
                for p in config.profiles:
                    l = initial_book.ledger_for(p.subject_id)
                    if l is None:
                        raise PlanningInputError(f"initial_book 缺少主体 {p.subject_id} 的账本")
                    ledgers[p.subject_id] = l
            else:
                for p in config.profiles:
                    if initial_ledgers is not None and p.subject_id in initial_ledgers:
                        l = initial_ledgers[p.subject_id]
                        if not isinstance(l, GoalLedger) or l.subject_id != p.subject_id or l.history_ref != str(branch.history_id):
                            raise PlanningCrossBranchError(f"initial_ledgers[{p.subject_id}] 主体或 history_ref 与分支不符")
                        ledgers[p.subject_id] = l
                    else:
                        ledgers[p.subject_id] = initial_ledger(p.subject_id, str(branch.history_id))

            goal_book = MotivationBook(str(branch.history_id), ledgers, stats)
            plan_book = PlanBook(book_version=0, instances=(), receipts=())
            holder.next_generation += 1
            token = _SessionToken(holder.next_generation)
            sess = cls(manager=manager, branch=branch, config=config, goal_book=goal_book,
                       plan_book=plan_book, generation=token.generation, token=token)
            token.session = sess
            holder.active_token = token
            _record_plan_branch_lineage(manager, branch, "start")
            return sess

    # ---- 只读属性与内部一致性守卫 -----------------------------------------

    @property
    def goal_book(self) -> MotivationBook:
        return self._goal_book

    @property
    def plan_book(self) -> PlanBook:
        return self._plan_book

    @property
    def generation(self) -> int:
        return self._generation

    @property
    def history_id(self) -> str:
        return self._history_id

    @property
    def metrics(self) -> dict:
        return dict(self._stats)

    @property
    def has_pending_reconciliation(self) -> bool:
        return bool(self._pending_commands)

    def _holder(self) -> _BranchSessionHolder:
        return _holder_for(self._manager, self._history_id, create=False)

    def _assert_session_current(self) -> None:
        if self._closed:
            raise SessionFrozenError(f"会话已失效（{self._close_reason or 'closed'}）：代次 {self._generation}")
        holder = self._holder()
        if holder.active_token is not self._token or holder.active_token.session is not self:
            raise SessionFrozenError("会话不再是该分支当前登记的写会话（可能已被新会话替代）")
        try:
            reg_branch = self._manager.get(self._history_id)
        except Exception as e:
            raise PlanningCrossBranchError(f"管理器中找不到会话分支 {self._history_id}：{e}") from e
        if reg_branch is not self._branch:
            raise PlanningCrossBranchError("会话持有的分支对象与管理器当前登记对象不是同一实例")

    def _assert_branch_active(self) -> None:
        if self._branch.lifecycle != "active" or self._branch.read_only:
            raise SessionFrozenError(
                f"分支 {self._history_id} 当前生命周期={self._branch.lifecycle} read_only={self._branch.read_only}，拒绝写操作")

    def _invalidate_for_restore(self, reason: str) -> None:
        self._closed = True
        self._close_reason = reason
        self._token.session = None

    # ---- 方法参数与菜单解析（每轮只从会话固定/版本化配置 + 本人可见进度解析） ----

    def _param_context(self, subject_id: str, view) -> dict:
        active = [i for i in self._plan_book.instances if i.owner_id == subject_id and i.status in ("active", "pending_review")]
        params_map = {}
        public_seq = _next_public_seq(self._plan_book, subject_id)
        req_code = _public_request_code(subject_id, public_seq)
        if active:
            active = sorted(active, key=lambda i: i.plan_id)
            p0 = active[0]
            for k, v in p0.params:
                params_map[k] = thaw(v)
            if p0.request_code is not None:
                params_map.setdefault("request_code", p0.request_code)
            return params_map

        for sid, tid, ver, src, sref in self.config.repertoire_for(subject_id):
            t = self.config.plan_registry.get(tid, ver)
            for pname, psrc in t.param_sources:
                ok, val = resolve_template_param_source(psrc, view=view, owner_id=subject_id, request_code=req_code)
                if ok and val is not None:
                    params_map.setdefault(pname, val)
        params_map.setdefault("request_code", req_code)
        return params_map

    def _resolved_methods_and_menu(self, subject_id: str, view):
        params_map = self._param_context(subject_id, view)
        mi_map = {m.method_id: m for m in self.config.methods_for(subject_id)}
        methods_r = []
        kms_r = []
        for km in self.config.known_methods_for(subject_id):
            mi = mi_map.get(km.label)
            if mi is None:
                continue
            rp = _resolved_pair(mi, km, params_map)
            if rp is not None:
                methods_r.append(rp[0])
                kms_r.append(rp[1])
        methods_r = tuple(sorted(methods_r, key=lambda m: m.method_id))
        kms_r = tuple(sorted(kms_r, key=lambda m: m.label))
        menu = build_subject_input(view, kms_r, ())
        return methods_r, kms_r, menu

    # ---- PR08 审议与应用（只更新会话内目标书，绝不写世界） ----------------------

    def review(self, subject_id, **kwargs) -> ReviewResult:
        forbidden_caller = {"preview", "subject_input", "ledger", "goal_book", "decision_preview"}
        bad_keys = forbidden_caller & set(kwargs)
        if bad_keys:
            raise PlanningInputError(f"review 不接受调用者提供预览/输入/账本对象：{sorted(bad_keys)}（只能由会话内部构造并经 apply_for 校验）")
        allowed_kw = {"review_budget", "feedback", "time_capacity", "trigger_kind", "feedback_mapping"}
        unknown_kw = set(kwargs) - allowed_kw - forbidden_caller
        if unknown_kw:
            raise PlanningInputError(f"review 未知参数：{sorted(unknown_kw)}")

        self._assert_session_current()
        self._assert_branch_active()
        if subject_id not in {p.subject_id for p in self.config.profiles}:
            raise PlanningInputError(f"review 主体 {subject_id!r} 不在会话配置中")

        rb = kwargs.get("review_budget", None)
        if rb is None:
            rb = self.config.review_budget
        if rb is not None and (isinstance(rb, bool) or not isinstance(rb, int) or rb < 0):
            raise PlanningInputError(f"review_budget 必须是非负整数或 None，得到 {rb!r}")
        tc = kwargs.get("time_capacity", self.config.time_capacity)
        if tc is not None and (isinstance(tc, bool) or not isinstance(tc, (int, float)) or tc < 0):
            raise PlanningInputError(f"time_capacity 必须是非负数字或 None，得到 {tc!r}")
        feedback = tuple(kwargs.get("feedback", ()) or ())
        trigger_kind = kwargs.get("trigger_kind", "review")
        feedback_mapping = kwargs.get("feedback_mapping")

        branch = self._branch
        view = branch.cognition.view_for(subject_id)
        profile = self.config.profile_for(subject_id)
        gts = self.config.goal_templates_for(subject_id)
        methods_r, kms_r, menu = self._resolved_methods_and_menu(subject_id, view)
        ledger = self._goal_book.ledger_for(subject_id)
        if ledger is None:
            raise PlanningInputError(f"会话目标书缺少主体 {subject_id} 的账本")

        subj_in = build_motivation_input(
            view, menu, profile, ledger, known_methods=kms_r, subjective_rules=())
        pv_kw = dict(strategy=self.config.strategy, templates=gts, methods=methods_r,
                     feedback=feedback, review_budget=rb, time_capacity=tc, trigger_kind=trigger_kind)
        if feedback_mapping is not None:
            pv_kw["feedback_mapping"] = feedback_mapping
        pv = preview_decision(subj_in, **pv_kw)
        book_res = self._goal_book.apply_for(
            branch, subj_in, pv, profile=profile, strategy=self.config.strategy,
            templates=gts, methods=methods_r,
            phase=("initial" if ledger.ledger_version == 0 else "event"))

        self._goal_book = book_res.book
        self._review_seq += 1
        new_ledger = book_res.outcome.ledger
        self._applied[subject_id] = _AppliedRecord(
            preview=pv, record=book_res.outcome.record, subject_input=subj_in,
            methods=methods_r, known_methods=kms_r,
            ledger_version=new_ledger.ledger_version, ledger_digest=new_ledger.content_digest(),
            view_fingerprint=view.fingerprint(), review_seq=self._review_seq, consumed=False,
        )
        self._stats["reviews"] += 1
        return ReviewResult(preview=pv, record=book_res.outcome.record,
                            ledger_version=new_ledger.ledger_version,
                            changed=book_res.outcome.record.changed)

    # ---- 已应用意向公开投影（硬约束 4.3 #1 的纯数据检查） ------------------------

    def _verified_intention_dict(self, subject_id: str, *, target_goal_id=None) -> dict | None:
        ar = self._applied.get(subject_id)
        if ar is None or ar.consumed or ar.preview.completion != "complete":
            return None
        ledger = self._goal_book.ledger_for(subject_id)
        if ledger is None or ledger.ledger_version != ar.ledger_version or ledger.content_digest() != ar.ledger_digest:
            return None
        if ar.record.ledger_digest_after != ledger.content_digest():
            return None
        try:
            if ar.record.compute_digest() != ar.record.record_digest:
                return None
        except Exception:
            return None
        view = self._branch.cognition.view_for(subject_id)
        if view.fingerprint() != ar.view_fingerprint or ar.preview.view_fingerprint != view.fingerprint():
            return None

        ni = thaw_json(ar.preview.next_step_intention) if ar.preview.next_step_intention is not None else None
        if not isinstance(ni, dict) or ni.get("schedulable_now") is not True or ni.get("executed") is not False:
            return None
        gid = ni.get("for_goal_id")
        if target_goal_id is not None and gid != target_goal_id:
            return None
        if gid in ledger.pending_review_keys:
            return None
        entry = next((e for e in ledger.entries if e.goal_id == gid), None)
        if entry is None or entry.state != "adopted" or not entry.pursuing or entry.commitment is None:
            return None
        try:
            ar_act = coerce_action_ref(ni.get("action"))
        except Exception:
            return None
        if ar_act.key() != ni.get("action_key") or ar_act.actor != subject_id:
            return None
        methods_now, _, _ = self._resolved_methods_and_menu(subject_id, view)
        mi_now = next((m for m in methods_now if m.method_id == ni.get("method_id")), None)
        if mi_now is None or ar_act.action_type != mi_now.action_type:
            return None
        if (canon(ar_act.params_dict()) != canon(dict(mi_now.params)) or
                canon(ar_act.window.to_dict()) != canon(mi_now.window.to_dict())):
            return None
        return public_intention_projection(ni)

    def current_public_intention(self, subject_id: str) -> dict | None:
        """后台只读查询：当前已应用、完整、目标已采纳且无待审的有效公开意向（无则 None）。"""
        self._assert_session_current()
        return self._verified_intention_dict(subject_id)

    # ---- 纯预览束构造与 preview_step（不写世界、不发号落账、不动游标） -----------

    def _execution_prefix_digest(self) -> str:
        return digest([[r.event_id.value, r.proposal_digest] for r in self._branch.runtime.execution_records()])

    def _register_pending(self, cmd: "_PendingCommand") -> None:
        view = self._branch.cognition.view_for(cmd.subject_id)
        _, _, menu_now = self._resolved_methods_and_menu(cmd.subject_id, view)
        bound_cmd = replace(
            cmd, execution_prefix_digest=self._execution_prefix_digest(),
            view_fingerprint=view.fingerprint(), menu_fingerprint=menu_now.fingerprint(),
        )
        self._pending_commands[bound_cmd.command_id] = bound_cmd
        return bound_cmd

    def _rule_version_for(self, event_type: str) -> int:
        for r in self._branch.execution_rules:
            if getattr(r, "event_type", None) == event_type:
                return int(r.version)
        return 1

    def _project_subject_and_meta(self, subject_id: str, *, goal_id=None, plan_id=None):
        branch = self._branch
        view = branch.cognition.view_for(subject_id)
        ledger = self._goal_book.ledger_for(subject_id)
        if ledger is None:
            raise PlanningInputError(f"会话目标书缺少主体 {subject_id} 的账本")
        profile = self.config.profile_for(subject_id)

        inst = None
        if plan_id is not None:
            inst = self._plan_book.instance(plan_id)
            if inst is None:
                raise PlanningInputError(f"plan_id={plan_id!r} 不在当前计划书中（跨支或未知计划）")
            if inst.owner_id != subject_id:
                raise PlanningInputError(f"plan_id={plan_id!r} 属于主体 {inst.owner_id}，不属于 {subject_id}")
            if goal_id is not None and inst.goal_id != goal_id:
                raise PlanningInputError("plan_id 与 goal_id 参数指向不同计划")
            goal_id = inst.goal_id
        elif goal_id is not None:
            inst = self._plan_book.active_for_goal(subject_id, goal_id)
        else:
            acts = [i for i in self._plan_book.instances if i.owner_id == subject_id and i.status in ("active", "pending_review")]
            if len(acts) > 1:
                raise PlanningInputError(f"主体 {subject_id} 有多份活跃计划，preview_step 须显式指定 goal_id 或 plan_id")
            inst = acts[0] if acts else None

        target_goal_id = goal_id or (inst.goal_id if inst is not None else None)
        inten = self._verified_intention_dict(subject_id, target_goal_id=target_goal_id)
        if target_goal_id is None and inten is not None:
            target_goal_id = inten["for_goal_id"]
        if target_goal_id is None:
            adopted_ids = [e.goal_id for e in ledger.entries if e.state == "adopted" and e.pursuing]
            if len(adopted_ids) == 1:
                target_goal_id = adopted_ids[0]

        goals_proj = [public_goal_projection(e, pending_review=(e.goal_id in ledger.pending_review_keys))
                      for e in ledger.entries]
        tpl_entries = [{"template": self.config.plan_registry.get(tid, ver).to_dict(),
                        "source": src, "source_ref": sref}
                       for _, tid, ver, src, sref in self.config.repertoire_for(subject_id)]
        _, _, menu = self._resolved_methods_and_menu(subject_id, view)
        pub_seq = _next_public_seq(self._plan_book, subject_id)
        subj_in = project_subject(
            subject_id=subject_id, view=view, menu=menu, goals=goals_proj,
            intention=inten, plan=inst, templates=tpl_entries, roles=profile.roles,
            public_seq_hint=pub_seq,
        )
        return subj_in, {"stored_inst": inst, "view": view, "ledger": ledger, "menu": menu, "public_seq": pub_seq}

    def _compute_preview_bundle(self, subject_id: str, *, goal_id=None, plan_id=None):
        """纯函数式构造 `(step, ticket_or_None)`：不修改目标书/计划书/已应用记录/世界/统计。"""
        subj_in, meta = self._project_subject_and_meta(subject_id, goal_id=goal_id, plan_id=plan_id)
        step = choose_step(subj_in)

        stored = meta["stored_inst"]
        inst_eff = stored if stored is not None and subj_in.plan is not None else None
        is_new = inst_eff is None
        if inst_eff is None and step.template_id is not None and step.goal_id is not None:
            tpl = self.config.plan_registry.get(step.template_id, step.template_version)
            learned = any(tid == tpl.template_id and ver == tpl.version
                          for _, tid, ver, _, _ in self.config.repertoire_for(subject_id))
            if learned:
                req_code = step.request_code or public_request_code_for(subject_id, meta["public_seq"])
                params_d, _, _ = instantiate_plan_params(tpl, view=meta["view"], owner_id=subject_id,
                                                         request_code=req_code)
                pid = compute_plan_id(subject_id, step.goal_id, tpl.template_id, tpl.version, meta["public_seq"])
                if step.plan_id == pid:
                    inst_eff = PlanInstance(
                        plan_id=pid, owner_id=subject_id, goal_id=step.goal_id,
                        template_id=tpl.template_id, template_version=tpl.version,
                        template_digest=tpl.digest(), params=tuple(params_d.items()),
                        node_id=(step.base_node_id or tpl.entry), progress_version=1,
                        request_code=req_code, used_attempts=0, end_reason=None, status="active",
                        supersedes=None, step_seq=0, public_seq=meta["public_seq"],
                        template_source=step.template_source or "initial-knowledge",
                    )
                    is_new = True

        ticket = None
        effect = None
        committable = step.selection_type in ("send", "attempt", "end", "progress", "conflict")
        if committable and inst_eff is not None:
            tpl_for_plan = self.config.plan_registry.get(inst_eff.template_id, inst_eff.template_version)
            unres = [k for k in tpl_for_plan.param_keys if k not in inst_eff.params_dict()]
            if not unres:
                branch = self._branch
                logical_step = inst_eff.step_seq + 1
                command_id = f"pcmd-{digest(['pr09-cmd', branch_instance_key(branch), inst_eff.plan_id, step.node_id, logical_step])[:32]}"
                clock_now = branch.runtime.clock().now
                method_digest = ""
                method_id_val = ""
                effect = None
                if step.selection_type in ("send", "attempt"):
                    node = tpl_for_plan.node(step.node_id)
                    methods_now = self._resolved_methods_and_menu(subject_id, meta["view"])[0]
                    mi = next((m for m in methods_now if m.method_id == node.method_id), None)
                    if mi is None:
                        raise PlanningInputError(f"已应用审议的方法列表中找不到节点方法 {node.method_id!r}")
                    binding = self.config.binding_for(node.action_type)
                    ar = validate_binding(step.action, subject_id=subject_id, binding=binding,
                                          expected_params=mi.params, expected_window=mi.window)
                    rule_version = self._rule_version_for(node.action_type) if node.kind == "attempt" else 1
                    effect = build_effect(ar, binding=binding, command_id=command_id, clock_now=clock_now,
                                          expected_params=mi.params, expected_window=mi.window,
                                          rule_version=rule_version)
                    effect_digest = effect.digest()
                    method_digest = digest(mi.to_dict())
                    method_id_val = node.method_id
                else:
                    effect_digest = digest({"kind": "progress", "selection_type": step.selection_type,
                                            "node_id": step.node_id, "end_reason": step.end_reason,
                                            "guard_status": step.guard_status})
                goal_entry = next((e for e in meta["ledger"].entries if e.goal_id == inst_eff.goal_id), None)
                seed_dict = inst_eff.to_dict()
                ticket = StepTicket(
                    ticket_id="",
                    command_id=command_id, subject_id=subject_id, plan_id=inst_eff.plan_id,
                    node_id=step.node_id, base_node_id=inst_eff.node_id,
                    session_generation=self._generation, history_id=self._history_id,
                    branch_runtime_id=str(branch.runtime.runtime_id),
                    branch_instance_key=branch_instance_key(branch),
                    logical_step=logical_step, plan_version=inst_eff.progress_version,
                    plan_book_version=self._plan_book.book_version,
                    goal_version=(goal_entry.entry_version if goal_entry else 0),
                    ledger_version=meta["ledger"].ledger_version,
                    ledger_digest=meta["ledger"].content_digest(),
                    view_fingerprint=meta["view"].fingerprint(),
                    menu_fingerprint=meta["menu"].fingerprint(),
                    method_id=method_id_val, method_digest=method_digest,
                    template_id=inst_eff.template_id, template_version=inst_eff.template_version,
                    template_digest=tpl_for_plan.digest(),
                    clock_now=clock_now, runtime_state_version=branch.runtime.state_version,
                    execution_count=branch.runtime.execution_count(),
                    execution_prefix_digest=self._execution_prefix_digest(),
                    effect_digest=effect_digest, step_json=step.to_json(),
                    inst_seed=seed_dict, ticket_digest="",
                )
        return step, ticket, effect, inst_eff

    def preview_step(self, subject_id: str, *, goal_id=None, plan_id=None) -> "StepPreview":
        """从当前已应用决定和已知模板做纯预览；允许跨过无副作用判断节点，最多停在一个写入节点。"""
        self._assert_session_current()
        self._assert_branch_active()
        step, ticket, _, _ = self._compute_preview_bundle(subject_id, goal_id=goal_id, plan_id=plan_id)
        self._stats["preview_calls"] += 1
        self._stats["choose_calls"] += 1
        if step.selection_type in ("wait", "need_review"):
            self._stats["waits"] += 1
        return StepPreview(step=step, ticket=ticket)

    # ---- 单步正式提交与故障对账（唯一写入入口，单写区串行） ---------------------

    def _check_ticket_integrity(self, ticket) -> None:
        if not isinstance(ticket, StepTicket):
            raise PlanningInputError(f"commit_step 只接受 StepTicket，得到 {type(ticket).__name__}")
        if ticket.compute_digest() != ticket.ticket_digest:
            raise PlanningInputError("字段 ticket_tampered StepTicket 摘要与内容不符")
        expected_tid = f"ptk-{digest(['pr09-ticket', ticket.command_id, ticket.step_json])[:32]}"
        if ticket.ticket_id != expected_tid:
            raise PlanningInputError("字段 ticket_tampered StepTicket ticket_id 与内容不符")

    def _assert_ticket_fresh(self, ticket: StepTicket, inst_base: PlanInstance) -> None:
        branch = self._branch
        ledger_now = self._goal_book.ledger_for(ticket.subject_id)
        inst_now = self._plan_book.instance(ticket.plan_id)

        def stale(msg):
            return PlanningStaleError(f"字段 stale_ticket {msg}（ticket={ticket.ticket_id[:12]}）")

        if inst_now is None:
            if ticket.plan_version != 1 or ticket.plan_book_version != self._plan_book.book_version:
                raise stale("新计划落账前计划书版本已变化")
            if self._plan_book.active_for_goal(ticket.subject_id, inst_base.goal_id) is not None:
                raise stale("同一目标已出现其他活跃计划")
        else:
            if inst_now.status not in ("active", "pending_review"):
                raise stale(f"计划实例状态已变为 {inst_now.status}")
            if (inst_now.node_id != ticket.base_node_id or inst_now.progress_version != ticket.plan_version or
                    inst_now.step_seq + 1 != ticket.logical_step or inst_now.owner_id != ticket.subject_id):
                raise stale("计划游标、进度版本或逻辑步号已变化")
            if ticket.plan_book_version != self._plan_book.book_version:
                raise stale("计划书整体版本已前进")

        if ledger_now is None or ledger_now.ledger_version != ticket.ledger_version or \
                ledger_now.content_digest() != ticket.ledger_digest:
            raise stale("目标账本版本或内容摘要已变化（需重新 review）")
        entry = next((e for e in ledger_now.entries if e.goal_id == inst_base.goal_id), None)
        cur_gv = entry.entry_version if entry is not None else 0
        if cur_gv != ticket.goal_version:
            raise stale("目标条目版本已变化")
        view_now = branch.cognition.view_for(ticket.subject_id)
        if view_now.fingerprint() != ticket.view_fingerprint:
            raise stale("本人 SubjectView 指纹已变化")
        _, _, menu_now = self._resolved_methods_and_menu(ticket.subject_id, view_now)
        if menu_now.fingerprint() != ticket.menu_fingerprint:
            raise stale("本人 PR07 菜单摘要已变化")
        if branch.runtime.clock().now != ticket.clock_now:
            raise stale("世界时钟已变化")
        if branch.runtime.state_version != ticket.runtime_state_version or \
                branch.runtime.execution_count() != ticket.execution_count or \
                self._execution_prefix_digest() != ticket.execution_prefix_digest:
            raise stale("世界运行时版本或正式执行前缀已变化")
        if branch_instance_key(branch) != ticket.branch_instance_key or ticket.branch_runtime_id != str(branch.runtime.runtime_id):
            raise PlanningCrossBranchError("字段 cross_branch_ticket 票据分支运行实例与当前分支不符")
        try:
            tpl_now = self.config.plan_registry.get(ticket.template_id, ticket.template_version)
        except Exception as e:
            raise stale(f"模板版本不可用：{e}") from e
        if tpl_now.digest() != ticket.template_digest:
            raise stale("模板规范化内容摘要已变化")

    def _assert_applied_intention_backend(self, subject_id: str, inst_base: PlanInstance, step: object) -> None:
        ar = self._applied.get(subject_id)
        ledger = self._goal_book.ledger_for(subject_id)
        bad = False
        if ar is None or ar.consumed or ar.preview.completion != "complete":
            bad = True
        if not bad and (ar.ledger_version != ledger.ledger_version or ar.record.ledger_digest_after != ledger.content_digest()):
            bad = True
        ni = thaw_json(ar.preview.next_step_intention) if (not bad and ar.preview.next_step_intention is not None) else None
        entry = next((e for e in ledger.entries if e.goal_id == (ni or {}).get("for_goal_id")), None)
        if (not ni or ni.get("schedulable_now") is not True or ni.get("executed") is not False or
                ni.get("for_goal_id") != inst_base.goal_id or ni.get("for_goal_id") in ledger.pending_review_keys or
                entry is None or entry.state != "adopted" or not entry.pursuing or entry.commitment is None):
            bad = True
        if bad or ni.get("action_key") != (step.action or {}).get("key"):
            raise PlanningInputError("字段 applied_intention_only 缺少真实已应用完整且未消耗的可执行意向（deferred/零预算/旧承诺/待重审不可用）")

    def _make_step_receipt(self, cmd: "_PendingCommand", base_inst: PlanInstance, new_inst: PlanInstance,
                          result_status: str, external_sequence=None) -> StepReceipt:
        return StepReceipt(
            command_id=cmd.command_id, request_digest=cmd.request_digest,
            subject_id=cmd.subject_id, plan_id=cmd.plan_id, node_id=cmd.step.node_id,
            action=cmd.step.action, decision=cmd.step.to_dict(),
            effect_kind=cmd.effect_kind, message_id=cmd.message_id, event_id=cmd.event_id,
            plan_version_before=base_inst.progress_version,
            plan_version_after=new_inst.progress_version,
            result=result_status, clock_now=cmd.clock_now,
            external_sequence=(external_sequence if result_status == "Committed" else None),
            replayed=False, attempt_id=(cmd.command_id if cmd.effect_kind == "event" else None),
            committed_event_id=(cmd.event_id if (cmd.effect_kind == "event" and result_status == "Committed") else None),
            effect_digest=cmd.effect_digest,
        )

    def _settled_next_instance(self, inst_base: PlanInstance, cmd: "_PendingCommand", result_status: str) -> PlanInstance:
        tpl = self.config.plan_registry.get(inst_base.template_id, inst_base.template_version)
        used_attempts = inst_base.used_attempts + (1 if cmd.effect_kind == "event" else 0)
        if cmd.effect_kind == "progress":
            if cmd.step.selection_type == "conflict":
                new_node_id = inst_base.node_id
                new_status = "pending_review"
                new_end = None
                subj_prog = cmd.step.wait_reason or "conflict_guard"
            else:
                new_node_id = cmd.step.node_id
                t_node = tpl.node(new_node_id)
                new_status = "ended" if t_node is not None and t_node.kind == "end" else "active"
                new_end = cmd.step.end_reason if new_status == "ended" else None
                subj_prog = "route_ended" if new_status == "ended" else None
        else:
            node = tpl.node(cmd.step.node_id)
            target_id = node.next
            t_node = tpl.node(target_id)
            if t_node is not None and t_node.kind == "end":
                new_node_id = target_id
                new_status = "ended"
                new_end = t_node.end_reason
            else:
                new_node_id = target_id
                new_status = "active"
                new_end = None
            subj_prog = "message_sent_awaiting_delivery" if cmd.effect_kind == "message" else "attempt_pending_feedback"
        return replace(
            inst_base, node_id=new_node_id, progress_version=inst_base.progress_version + 1,
            used_attempts=used_attempts, end_reason=new_end, status=new_status,
            step_seq=inst_base.step_seq + 1, subject_progress=subj_prog,
        )

    def _finalize_command(self, cmd: "_PendingCommand", *, result_status: str, external_sequence=None) -> StepCommitResult:
        if cmd.command_id in self._completed_commands:
            _, old_r = self._completed_commands[cmd.command_id]
            return StepCommitResult(outcome="replayed", executed=False, replayed=True, no_change=True,
                                    receipt=replace(old_r, replayed=True),
                                    plan_version_before=old_r.plan_version_before,
                                    plan_version_after=old_r.plan_version_after)
        cur_inst = self._plan_book.instance(cmd.plan_id)
        base_inst = cur_inst if cur_inst is not None else cmd.inst_before
        new_inst = self._settled_next_instance(base_inst, cmd, result_status)
        if cur_inst is not None and cmd.effect_kind == "progress":
            probe_new = replace(new_inst, progress_version=base_inst.progress_version, step_seq=base_inst.step_seq)
            if probe_new.to_dict() == base_inst.to_dict():
                self._pending_commands.pop(cmd.command_id, None)
                return StepCommitResult(
                    outcome="no_change", executed=False, replayed=False, no_change=True, receipt=None,
                    plan_version_before=base_inst.progress_version,
                    plan_version_after=base_inst.progress_version,
                )
        new_receipt = self._make_step_receipt(cmd, base_inst, new_inst, result_status, external_sequence)
        instances = [i for i in self._plan_book.instances if i.plan_id != new_inst.plan_id] + [new_inst]
        new_book = PlanBook(book_version=self._plan_book.book_version + 1, instances=tuple(instances),
                            receipts=tuple(self._plan_book.receipts) + (new_receipt,))

        # 一次计划书替换同步落定回执、游标及版本
        self._plan_book = new_book
        self._completed_commands[cmd.command_id] = (cmd.request_digest, new_receipt)
        self._pending_commands.pop(cmd.command_id, None)

        ar = self._applied.get(cmd.subject_id)
        if cmd.effect_kind in ("message", "event") and ar is not None and ar.review_seq == cmd.applied_review_seq:
            self._applied[cmd.subject_id] = replace(ar, consumed=True)

        if cmd.effect_kind == "message":
            self._stats["message_sends"] += 1
        elif cmd.effect_kind == "event":
            self._stats["event_attempts"] += 1
        else:
            self._stats["progress_commits"] += 1

        executed_now = cmd.effect_kind in ("message", "event")
        return StepCommitResult(
            outcome=("executed" if executed_now else "progress_committed"), executed=executed_now,
            replayed=False, no_change=False, receipt=new_receipt,
            plan_version_before=base_inst.progress_version, plan_version_after=new_inst.progress_version,
        )

    def commit_step(self, ticket, *, step_budget: int = 1, **extra_kwargs) -> StepCommitResult:
        """唯一正式写入入口：单写区内先验会话与票据，再重算选路，最后执行一项外部作用或纯进度。"""
        if extra_kwargs:
            raise PlanningInputError(f"字段 commit_no_caller commit_step 不接受调用者指定演员/收件人/提案/选择：{sorted(extra_kwargs)}")
        if isinstance(step_budget, bool) or not isinstance(step_budget, int) or step_budget < 0:
            raise PlanningInputError("step_budget 必须是非负整数")
        self._check_ticket_integrity(ticket)
        self._assert_session_current()
        self._assert_branch_active()

        holder = self._holder()
        with holder.lock:
            self._assert_session_current()
            self._assert_branch_active()
            if ticket.history_id != self._history_id or ticket.branch_runtime_id != str(self._branch.runtime.runtime_id):
                raise PlanningCrossBranchError("字段 cross_branch_ticket 票据历史或运行实例不属于当前会话分支")
            if ticket.session_generation != self._generation:
                raise SessionFrozenError("字段 session_generation 票据会话代次已过期（旧会话凭据）")

            self._stats["commit_calls"] += 1

            # 先核对锁：未决尝试未完成前禁止任何新外部写入与同票重复触发
            if self._pending_commands:
                raise PendingReconciliationError("字段 pending_reconciliation 存在待核对尝试，封锁新写操作，须先 reconcile")

            # 命令索引去重：已完成且内容相同只返原回执并标 replayed；同号异内容立刻拒绝
            if ticket.command_id in self._completed_commands:
                stored_digest, stored_receipt = self._completed_commands[ticket.command_id]
                if stored_digest != ticket.ticket_digest:
                    raise PlanningInputError(f"字段 command_conflict 同号异内容命令拒绝：{ticket.command_id}")
                self._stats["duplicates_replayed"] += 1
                return StepCommitResult(
                    outcome="replayed", executed=False, replayed=True, no_change=True,
                    receipt=replace(stored_receipt, replayed=True),
                    plan_version_before=stored_receipt.plan_version_before,
                    plan_version_after=stored_receipt.plan_version_after,
                )

            inst_seed = PlanInstance.from_dict(ticket.inst_seed)
            inst_now = self._plan_book.instance(ticket.plan_id)
            inst_base_for_version = inst_now if inst_now is not None else inst_seed
            self._assert_ticket_fresh(ticket, inst_base_for_version)

            if step_budget == 0:
                self._stats["step_budget_zero"] += 1
                return StepCommitResult(
                    outcome="step_budget_zero", executed=False, replayed=False, no_change=True, receipt=None,
                    plan_version_before=inst_base_for_version.progress_version,
                    plan_version_after=inst_base_for_version.progress_version,
                )

            # 重新选路与完整规范化对比（同一纯函数 choose_step 与同一预览束构造函数）
            self._stats["route_checks"] += 1
            step_re, ticket_re, eff_re, inst_eff_re = self._compute_preview_bundle(
                ticket.subject_id, goal_id=inst_base_for_version.goal_id, plan_id=None)
            if step_re.to_json() != ticket.step_json:
                raise PlanningStaleError("字段 stale_ticket 重建选择结果与凭据 step 不一致，请重新 preview_step")
            if ticket_re is None or inst_eff_re is None or ticket_re.to_dict() != ticket.to_dict():
                raise PlanningStaleError("字段 stale_ticket 重建完整预览凭据与提交票不一致（版本/菜单/效果摘要已变）")

            if step_re.selection_type in ("send", "attempt"):
                self._assert_applied_intention_backend(ticket.subject_id, inst_base_for_version, step_re)
                win = Window.from_dict(step_re.action["window"])
                if not win.allows_start(self._branch.runtime.clock().now):
                    self._stats["window_missed"] += 1
                    return StepCommitResult(
                        outcome="window_missed", executed=False, replayed=False, no_change=True, receipt=None,
                        plan_version_before=inst_base_for_version.progress_version,
                        plan_version_after=inst_base_for_version.progress_version,
                    )

            if step_re.selection_type in ("end", "progress", "conflict"):
                ar_now = self._applied.get(ticket.subject_id)
                cmd = _PendingCommand(
                    command_id=ticket.command_id, request_digest=ticket.ticket_digest,
                    effect_digest=ticket.effect_digest, effect_kind="progress",
                    subject_id=ticket.subject_id, plan_id=ticket.plan_id,
                    plan_version_before=inst_base_for_version.progress_version,
                    inst_before=inst_base_for_version, step=step_re,
                    message_id=None, event_id=None, message_kwargs=None, proposal=None,
                    clock_now=ticket.clock_now, state_version_before=self._branch.runtime.state_version,
                    exec_count_before=self._branch.runtime.execution_count(),
                    applied_review_seq=(ar_now.review_seq if ar_now else None),
                    status="prepared", result_status=None, result_sequence=None,
                )
                cmd = self._register_pending(cmd)
                return self._finalize_command(cmd, result_status=("conflict_marked" if step_re.selection_type == "conflict" else "route_progress"))

            binding = self.config.binding_for(step_re.action["action_type"])
            node_method_id = ticket.method_id
            view_now = self._branch.cognition.view_for(ticket.subject_id)
            methods_now, _, _ = self._resolved_methods_and_menu(ticket.subject_id, view_now)
            mi_cur = next((m for m in methods_now if m.method_id == node_method_id), None)
            if mi_cur is None:
                raise PlanningInputError(f"字段 plan_action_effect_consistency 当前计划参数下找不到方法 {node_method_id!r}")
            ar_checked = validate_binding(step_re.action, subject_id=ticket.subject_id, binding=binding,
                                          expected_params=mi_cur.params, expected_window=mi_cur.window)
            plan_params_now = inst_base_for_version.params_dict()
            act_params_now = ar_checked.params_dict()
            if ("request_code" in binding.param_keys and "request_code" in plan_params_now and
                    canon(act_params_now["request_code"]) != canon(plan_params_now["request_code"])):
                raise PlanningInputError("字段 plan_action_effect_consistency 行动 request_code 与当前计划参数不一致")
            clock_now = self._branch.runtime.clock().now
            eff_fresh = build_effect(ar_checked, binding=binding, command_id=ticket.command_id, clock_now=clock_now,
                                     expected_params=mi_cur.params, expected_window=mi_cur.window,
                                     rule_version=(self._rule_version_for(step_re.action["action_type"])
                                                   if step_re.selection_type == "attempt" else 1))
            if eff_re is None or eff_re.digest() != ticket.effect_digest or eff_fresh.digest() != eff_re.digest():
                raise PlanningStaleError("字段 stale_ticket 重建效果摘要与凭据不一致")

            ar_now = self._applied[ticket.subject_id]
            if eff_re.kind == "message":
                p = eff_re.to_send_kwargs()
                mid = p["message_id"]
                existing_msgs = {m.message_id for m in self._branch.cognition.messages()}
                if mid in existing_msgs:
                    raise PlanningInputError(f"字段 external_id_occupied message_id {mid} 已被占用，拒绝覆盖")
                cmd = _PendingCommand(
                    command_id=ticket.command_id, request_digest=ticket.ticket_digest,
                    effect_digest=ticket.effect_digest, effect_kind="message",
                    subject_id=ticket.subject_id, plan_id=ticket.plan_id,
                    plan_version_before=inst_base_for_version.progress_version,
                    inst_before=inst_base_for_version, step=step_re,
                    message_id=mid, event_id=None, message_kwargs=p, proposal=None,
                    clock_now=clock_now, state_version_before=self._branch.runtime.state_version,
                    exec_count_before=self._branch.runtime.execution_count(),
                    applied_review_seq=ar_now.review_seq, status="prepared",
                    result_status=None, result_sequence=None,
                )
                # 先登记不可变 prepared 记录，再进行一次发信作用
                cmd = self._register_pending(cmd)
                try:
                    self._branch.send_message(**p)
                except Exception as exc:
                    self._pending_commands[cmd.command_id] = replace(cmd, status="unconfirmed")
                    raise PendingReconciliationError(
                        f"字段 pending_reconciliation 消息命令 {cmd.command_id} 发送结果未确认，须 reconcile：{type(exc).__name__}") from exc
                self._pending_commands[cmd.command_id] = replace(cmd, status="result_returned", result_status="Enqueued")
                return self._finalize_command(cmd, result_status="Enqueued")

            proposal = eff_re.proposal
            eid = proposal.event_id.value
            if self._branch.runtime.execution_lookup(eid) is not None:
                raise PlanningInputError(f"字段 external_id_occupied event_id {eid} 已被非本会话外部记录占用")
            cmd = _PendingCommand(
                command_id=ticket.command_id, request_digest=ticket.ticket_digest,
                effect_digest=ticket.effect_digest, effect_kind="event",
                subject_id=ticket.subject_id, plan_id=ticket.plan_id,
                plan_version_before=inst_base_for_version.progress_version,
                inst_before=inst_base_for_version, step=step_re,
                message_id=None, event_id=eid, message_kwargs=None, proposal=proposal,
                clock_now=clock_now, state_version_before=self._branch.runtime.state_version,
                exec_count_before=self._branch.runtime.execution_count(),
                applied_review_seq=ar_now.review_seq, status="prepared",
                result_status=None, result_sequence=None,
            )
            cmd = self._register_pending(cmd)
            try:
                res = self._branch.execute_event(proposal, sync_cognition=False)
            except Exception as exc:
                self._pending_commands[cmd.command_id] = replace(cmd, status="unconfirmed")
                raise PendingReconciliationError(
                    f"字段 pending_reconciliation 事件命令 {cmd.command_id} 执行结果未确认，须 reconcile：{type(exc).__name__}") from exc

            if res.status == "Duplicate":
                # 首次提交前已检查未占用，若仍遇 Duplicate 说明有外部并发写入；不属于本会话已登记尝试，拒绝并保留核对
                self._pending_commands[cmd.command_id] = replace(cmd, status="unconfirmed", result_status=res.status)
                raise PlanningInputError("字段 duplicate_unowned PR03 返回非本会话登记的 Duplicate，拒绝算作成功")

            if res.status == "Error":
                # 工程故障不是世界内业务结果：进入后台待核对流程，未确认前禁止再发起同一作用
                self._pending_commands[cmd.command_id] = replace(cmd, status="unconfirmed", result_status="Error")
                raise PendingReconciliationError(
                    f"字段 pending_reconciliation PR03 返回 Error（工程故障不写成世界内原因），须先 reconcile：{cmd.event_id}")

            cmd_after = replace(cmd, status=("written_unsynced" if res.status == "Committed" else "result_returned"),
                                result_status=res.status, result_sequence=(res.record.sequence if res.record else None))
            self._pending_commands[cmd.command_id] = cmd_after
            if res.status == "Committed":
                try:
                    self._branch.sync_cognition()
                except Exception as exc:
                    raise PendingReconciliationError(
                        f"字段 pending_reconciliation 事件已写入世界但同步观察未完成，须 reconcile：{type(exc).__name__}") from exc
            return self._finalize_command(cmd_after, result_status=res.status,
                                          external_sequence=(res.record.sequence if res.record else None))

    def _message_envelope_matches(self, found, deliver_recs, kw) -> tuple[bool, str]:
        """核对已存在信封与全部投递条件：收发者、完整收件人、主张、文本、时刻、送达时间、模式与规则版本。"""
        if found is None:
            return False, "信封不存在"
        if found.sender != kw["sender"]:
            return False, f"发送者不符：期望 {kw['sender']} 实际 {found.sender}"
        if found.claimed_sender != kw.get("claimed_sender"):
            return False, f"可见声称来源不符：期望 {kw.get('claimed_sender')} 实际 {found.claimed_sender}"
        if tuple(found.claims) != tuple(kw.get("claims", ())):
            return False, "消息结构化主张不一致"
        if found.text != kw.get("text"):
            return False, "消息文本不一致"
        if found.sent_time != kw["sent_time"]:
            return False, f"发送时刻不符：期望 {kw['sent_time']} 实际 {found.sent_time}"
        if found.fact_time != kw.get("fact_time"):
            return False, f"事实时刻不符：期望 {kw.get('fact_time')} 实际 {found.fact_time}"
        eff_upd = kw.get("update_mode")
        if found.update_mode != eff_upd:
            return False, f"信念更新模式不符：期望 {eff_upd} 实际 {found.update_mode}"
        if found.rule_id != kw.get("rule_id", "directed-message") or found.rule_version != kw.get("rule_version", 1):
            return False, "消息可见性规则 ID/版本与登记不符"

        raw_r = kw["receiver"]
        exp_receivers = (raw_r,) if isinstance(raw_r, str) else tuple(raw_r)
        if len(deliver_recs) != len(set(exp_receivers)) or {d.receiver for d in deliver_recs} != set(exp_receivers):
            return False, "完整收件人集合或投递记录数与登记不一致"
        for d in deliver_recs:
            exp_da = (kw["deliver_at"][d.receiver] if isinstance(kw["deliver_at"], Mapping) else kw["deliver_at"])
            if d.deliver_at != exp_da:
                return False, f"预计送达时间 deliver_at 不符：收件人 {d.receiver} 期望 {exp_da} 实际 {d.deliver_at}"
        return True, "ok"

    def _verify_retry_still_valid(self, cmd: "_PendingCommand") -> tuple[str, str]:
        """未发生作用时的重试资格统一复核：返回 ('retry'|'invalidated'|'unconfirmed', 原因)。"""
        self._assert_session_current()
        self._assert_branch_active()
        branch = self._branch
        clock_changed = branch.runtime.clock().now != cmd.clock_now
        prefix_changed = (branch.runtime.state_version != cmd.state_version_before or
                          branch.runtime.execution_count() != cmd.exec_count_before or
                          self._execution_prefix_digest() != cmd.execution_prefix_digest)
        if clock_changed or prefix_changed:
            try:
                win_old = Window.from_dict(cmd.step.action["window"])
            except Exception as e:
                return "unconfirmed", f"原命令行动窗口无法解析，无法确认外部作用安全时点：{type(e).__name__}"
            now_clock = branch.runtime.clock().now
            if not win_old.allows_start(now_clock):
                return "invalidated", (f"外部作用确认未发生且原行动窗口已关闭（当前时钟 {now_clock}，"
                                       f"原窗口 {win_old.to_dict()}），旧命令失效退回重新审议")
            return "invalidated", (f"外部作用确认未发生，但世界时钟或正式执行前缀已变化（登记时钟 {cmd.clock_now}，"
                                   f"当前 {now_clock}），退回按当前时点重新审议生成新效果")

        if cmd.effect_kind not in ("message", "event"):
            return "retry", ""

        # 已应用当轮依据、主体视图、窗口与完整配置仍有效才允许重试
        inten_now = self._verified_intention_dict(cmd.subject_id, target_goal_id=cmd.inst_before.goal_id)
        if inten_now is None:
            return "invalidated", "原已应用当轮意向已失效（本人视图/目标账本/承诺/待审状态变化），退回待重审"
        if inten_now.get("action_key") != (cmd.step.action or {}).get("key") or canon(inten_now["action"]) != canon(cmd.step.action):
            return "invalidated", "当前可执行意向动作与原命令动作不一致，禁止沿用旧决定"

        view_now = branch.cognition.view_for(cmd.subject_id)
        _, _, menu_now = self._resolved_methods_and_menu(cmd.subject_id, view_now)
        if menu_now.fingerprint() != cmd.menu_fingerprint:
            return "invalidated", "本人 PR07 菜单或方法绑定已变化，旧命令绑定不再当前"

        step_now, ticket_now, eff_now, _ = self._compute_preview_bundle(
            cmd.subject_id, goal_id=cmd.inst_before.goal_id, plan_id=None)
        if step_now.to_json() != cmd.step.to_json():
            return "invalidated", "当前纯选路结果与原命令步骤不一致，须重新 preview/review"
        if eff_now is None or eff_now.digest() != cmd.effect_digest or ticket_now is None:
            return "invalidated", "按当前配置重建的效果与原登记效果摘要不同"
        win = Window.from_dict(step_now.action["window"])
        if not win.allows_start(view_now.perceived_time) or not win.allows_start(branch.runtime.clock().now):
            return "invalidated", "当前窗口已不允许在感知时刻或真实时钟启动"
        return "retry", ""

    def reconcile(self) -> dict:
        """对账未决尝试：已发生且完全相符只补同步/内部落账；未发生按统一资格同 ID 重试或失效释放；无法判定保留待核对。"""
        self._assert_session_current()
        self._assert_branch_active()
        holder = self._holder()
        with holder.lock:
            if not self._pending_commands:
                return {"reconciled": 0, "invalidated": 0, "pending": 0, "changed": False, "results": []}
            results = []
            resolved_count = 0
            invalidated_count = 0
            branch = self._branch

            for cid in sorted(list(self._pending_commands.keys())):
                if cid not in self._pending_commands:
                    continue
                cmd = self._pending_commands[cid]

                if cmd.effect_kind == "message":
                    found = next((m for m in branch.cognition.messages() if m.message_id == cmd.message_id), None)
                    if found is not None:
                        deliver_recs = [d for d in branch.cognition.deliveries() if d.message_id == cmd.message_id]
                        ok_env, why_env = self._message_envelope_matches(found, deliver_recs, cmd.message_kwargs)
                        if not ok_env:
                            raise PendingReconciliationError(
                                f"字段 pending_reconciliation_message_mismatch 消息 {cmd.message_id} 已存在但与原登记条件冲突（{why_env}），保留待核对且不改写外部信封")
                        # 已发生且完全相符：只补内部记录（即使此后视图已变也不重发）
                        res = self._finalize_command(cmd, result_status="Enqueued")
                        resolved_count += 1
                        results.append({"command_id": cid, "result": res.receipt.result, "kind": "message_enqueued_confirmed"})
                        continue

                    verdict, why = self._verify_retry_still_valid(cmd)
                    if verdict == "retry":
                        try:
                            branch.send_message(**cmd.message_kwargs)
                        except Exception as exc:
                            self._pending_commands[cid] = replace(cmd, status="unconfirmed")
                            raise PendingReconciliationError(
                                f"字段 pending_reconciliation 原命令同 ID 重试仍异常：{type(exc).__name__}: {exc}") from exc
                        res = self._finalize_command(cmd, result_status="Enqueued")
                        resolved_count += 1
                        results.append({"command_id": cid, "result": res.receipt.result, "kind": "message_retried_same_id"})
                        continue
                    if verdict == "invalidated":
                        self._pending_commands.pop(cid, None)
                        invalidated_count += 1
                        results.append({"command_id": cid, "kind": "message_invalidated_released", "reason": why})
                        continue
                    raise PendingReconciliationError(
                        f"字段 pending_reconciliation 消息 {cmd.message_id} 未找到且无法确认可安全重试（{why}），保留待核对")

                # event 分支
                rec = branch.runtime.execution_lookup(cmd.event_id)
                if rec is not None:
                    if rec.proposal_digest != cmd.proposal.digest() or rec.proposal.to_dict() != cmd.proposal.to_dict():
                        raise PendingReconciliationError(
                            f"字段 pending_reconciliation 事件 {cmd.event_id} 已存在但提案内容不同，禁止换 ID 重做")
                    if cmd.event_id not in branch.cognition.consumed_event_ids:
                        try:
                            branch.sync_cognition()
                        except Exception as exc:
                            raise PendingReconciliationError(
                                f"字段 pending_reconciliation 已提交事件同步失败：{type(exc).__name__}") from exc
                    # 已发生且完全相符：即使此后视图变化也只补同步与一次内部记录
                    res = self._finalize_command(cmd, result_status="Committed", external_sequence=rec.sequence)
                    resolved_count += 1
                    results.append({"command_id": cid, "result": res.receipt.result, "kind": "event_synced"})
                    continue

                if cmd.result_status in ("Rejected", "Unresolved", "Conflict"):
                    # 已明确收到非提交业务结果且世界未写：只补内部回执与进度落账，不重试
                    res = self._finalize_command(cmd, result_status=cmd.result_status, external_sequence=None)
                    resolved_count += 1
                    results.append({"command_id": cid, "result": res.receipt.result, "kind": "event_known_noncommit"})
                    continue

                verdict, why = self._verify_retry_still_valid(cmd)
                if verdict == "invalidated":
                    self._pending_commands.pop(cid, None)
                    invalidated_count += 1
                    results.append({"command_id": cid, "kind": "event_invalidated_released", "reason": why})
                    continue
                if verdict == "retry":
                    try:
                        res_exec = branch.execute_event(cmd.proposal, sync_cognition=False)
                    except Exception as exc:
                        self._pending_commands[cid] = replace(cmd, status="unconfirmed")
                        raise PendingReconciliationError(
                            f"字段 pending_reconciliation 原事件同 ID 受控重试仍异常：{type(exc).__name__}") from exc
                    if res_exec.status == "Committed":
                        try:
                            branch.sync_cognition()
                        except Exception as exc:
                            self._pending_commands[cid] = replace(
                                cmd, status="written_unsynced", result_status="Committed",
                                result_sequence=(res_exec.record.sequence if res_exec.record else None))
                            raise PendingReconciliationError(
                                f"字段 pending_reconciliation 重试已提交但同步未完成：{type(exc).__name__}") from exc
                        res = self._finalize_command(cmd, result_status="Committed",
                                                     external_sequence=(res_exec.record.sequence if res_exec.record else None))
                        resolved_count += 1
                        results.append({"command_id": cid, "result": "Committed", "kind": "event_retried_same_id"})
                        continue
                    if res_exec.status in ("Rejected", "Unresolved", "Conflict"):
                        res = self._finalize_command(cmd, result_status=res_exec.status, external_sequence=None)
                        resolved_count += 1
                        results.append({"command_id": cid, "result": res.receipt.result, "kind": "event_retry_noncommit"})
                        continue
                raise PendingReconciliationError(
                    f"字段 pending_reconciliation 事件 {cmd.event_id} 无法确认可安全重试（{why}，状态 {cmd.result_status}），保留待核对不换 ID 重发")

            self._stats["reconciliations"] += resolved_count
            return {"reconciled": resolved_count, "invalidated": invalidated_count,
                    "pending": len(self._pending_commands), "changed": resolved_count > 0, "results": results}

    def goal_entry(self, subject_id: str, goal_id: str):
        """完成事实只从当前有效 PR08 账本读取（不在 PR09 计划里维护第二套完成状态）。"""
        ledger = self._goal_book.ledger_for(subject_id)
        if ledger is None:
            return None
        return next((e for e in ledger.entries if e.goal_id == goal_id), None)

    def build_subject_plan_input(self, subject_id: str, *, goal_id=None, plan_id=None):
        """只读导出当前时刻的 SubjectPlanInput（供主体侧检查、差分与对照；不暴露后台字段）。"""
        self._assert_session_current()
        subj_in, _ = self._project_subject_and_meta(subject_id, goal_id=goal_id, plan_id=plan_id)
        return subj_in

    def save_plan_checkpoint(self, *, reason="PR09 配套检查点"):
        """便捷入口：等价于调用 checkpoint.save_plan_checkpoint(self)。"""
        from .checkpoint import save_plan_checkpoint as _save
        return _save(self, reason=reason)

    def start_alternative_plan(self, subject_id: str, *, goal_id: str, template_id=None, template_version=None,
                               reason: str = "alternative_route", public_seq=None) -> PlanInstance:
        """换方案另立实例并保留 supersedes 链：与普通新方案共用候选资格校验，未通过时零状态/计数/回执改变。"""
        if not isinstance(reason, str) or not reason:
            raise PlanningInputError("start_alternative_plan 的 reason（选择依据说明）必须是非空字符串")
        if not isinstance(goal_id, str) or not goal_id:
            raise PlanningInputError("goal_id 必须是非空字符串")
        self._assert_session_current()
        self._assert_branch_active()
        holder = self._holder()
        with holder.lock:
            if self._pending_commands:
                raise PendingReconciliationError("字段 pending_reconciliation 待核对期间禁止切换方案")

            ledger = self._goal_book.ledger_for(subject_id)
            goal_entry = next((e for e in (ledger.entries if ledger is not None else ()) if e.goal_id == goal_id), None)
            if goal_entry is None:
                raise PlanningInputError(f"字段 alternative_goal_missing 目标 {goal_id} 不在主体 {subject_id} 的真实账本中，拒绝创建计划")
            if goal_entry.goal.subject_id != subject_id:
                raise PlanningInputError("目标主体与调用 subject_id 不符")

            old_inst = self._plan_book.active_for_goal(subject_id, goal_id)
            tid = template_id or (old_inst.template_id if old_inst is not None else None)
            tver = template_version or (old_inst.template_version if old_inst is not None else None)
            if tid is None or tver is None:
                raise PlanningInputError("无既有计划替代时必须显式给出 template_id 与 template_version")

            try:
                tpl = self.config.plan_registry.get(tid, tver)
            except Exception as e:
                raise PlanningInputError(f"字段 alternative_template_unknown 模板未注册：{e}") from e

            learned = [r for r in self.config.repertoire_for(subject_id) if r[1] == tid and r[2] == tver]
            if not learned:
                raise PlanningInputError("字段 repertoire_boundary 替代方案模板不在本人已学清单中")
            src_name, src_ref = learned[0][3], learned[0][4]

            max_hist_seq = max((i.public_seq for i in self._plan_book.instances if i.owner_id == subject_id), default=0)
            seq_next = _next_public_seq(self._plan_book, subject_id)
            public_seq_val = seq_next if public_seq is None else public_seq
            if isinstance(public_seq_val, bool) or not isinstance(public_seq_val, int) or public_seq_val < seq_next or public_seq_val <= max_hist_seq:
                raise PlanningInputError(
                    f"字段 public_seq_monotonic 公开请求序号必须严格大于历史已用序号（历史最大 {max_hist_seq}），不得复用历史请求号")

            req_code = public_request_code_for(subject_id, public_seq_val)
            old_pid_ref = old_inst.plan_id if old_inst is not None else None
            new_pid = compute_plan_id(subject_id, goal_id, tpl.template_id, tpl.version, public_seq_val, old_pid_ref)
            goal_proj = public_goal_projection(goal_entry, pending_review=(goal_id in ledger.pending_review_keys))
            view = self._branch.cognition.view_for(subject_id)
            inten = self._verified_intention_dict(subject_id, target_goal_id=goal_id)

            elig = evaluate_template_candidate(
                tpl, subject_id=subject_id, goal=goal_proj, goals=[goal_proj],
                roles=self.config.profile_for(subject_id).roles,
                learned_source=src_name, learned_source_ref=src_ref, view=view, intention=inten,
                public_seq=public_seq_val, request_code=req_code, plan_id_override=new_pid,
                require_actionable_intention=True,
            )
            if not elig.ok:
                raise PlanningInputError(
                    f"字段 alternative_not_eligible 替代方案资格校验未通过：{elig.code}（entry_guard_status={elig.entry_guard_status}），"
                    "旧实例、计数、计划书与回执保持不变")

            params_d = elig.params_dict()
            new_inst = PlanInstance(
                plan_id=new_pid, owner_id=subject_id, goal_id=goal_id, template_id=tpl.template_id,
                template_version=tpl.version, template_digest=tpl.digest(), params=tuple(params_d.items()),
                node_id=tpl.entry, progress_version=1, request_code=params_d.get("request_code", req_code),
                used_attempts=0, end_reason=None, status="active", supersedes=old_pid_ref, step_seq=0,
                public_seq=public_seq_val, template_source=src_name, subject_progress=None,
            )
            if old_inst is not None:
                old_sup = replace(old_inst, status="superseded", end_reason="superseded_by_alternative_plan")
                instances = [i for i in self._plan_book.instances if i.plan_id != old_inst.plan_id] + [old_sup, new_inst]
            else:
                instances = list(self._plan_book.instances) + [new_inst]
            base_pv = old_inst.progress_version if old_inst is not None else 1
            new_plan_book = PlanBook(
                book_version=self._plan_book.book_version + 1,
                instances=tuple(instances),
                receipts=tuple(self._plan_book.receipts) + (StepReceipt(
                    command_id=f"pcmd-{digest(['pr09-plan-replace', self._plan_book.book_version, new_pid])[:32]}",
                    request_digest=digest({"reason": reason, "old": (old_inst.to_dict() if old_inst else None), "new": new_inst.to_dict()}),
                    subject_id=subject_id, plan_id=(old_inst.plan_id if old_inst else new_inst.plan_id),
                    node_id=(old_inst.node_id if old_inst else new_inst.node_id),
                    action=None, decision={"selection_type": "progress", "reason": reason, "eligibility": elig.code},
                    effect_kind="progress", message_id=None, event_id=None,
                    plan_version_before=base_pv, plan_version_after=base_pv,
                    result=("plan_superseded" if old_inst else "plan_template_instantiated"),
                    clock_now=self._branch.runtime.clock().now, effect_digest=digest(["alt-progress", new_pid, reason]),
                ),),
            )
            self._plan_book = new_plan_book
            self._stats["progress_commits"] += 1
            return new_inst

    @classmethod
    def _install_restored(cls, manager, branch, config: SessionConfig, goal_book: MotivationBook,
                          plan_book: PlanBook, source_plan_cp_id: str) -> "PlanSession":
        """仅供 checkpoint.restore_plan_session 在全部核验通过后调用：安装新代次写会话并使旧会话与旧票失效。"""
        from .errors import PlanCheckpointError
        holder = _holder_for(manager, str(branch.history_id))
        with holder.lock:
            if branch.lifecycle != "active" or branch.read_only:
                raise SessionFrozenError(f"分支 {branch.history_id} 非活跃可写状态，不能安装恢复会话")

            def biz_ledgers(gb):
                out = {}
                for sid, l in gb.ledgers.items():
                    out[sid] = (l.ledger_version, [e.to_dict() for e in l.entries], list(l.pending_review_keys))
                return out

            old_tok = holder.active_token
            old_sess = old_tok.session if old_tok is not None else None
            if old_sess is not None and not old_sess._closed:
                plan_same = canon(old_sess._plan_book.to_dict()) == canon(plan_book.to_dict())
                ledgers_same = biz_ledgers(old_sess._goal_book) == biz_ledgers(goal_book)
                if not (plan_same and ledgers_same):
                    raise PlanCheckpointError(
                        "字段 plan_checkpoint_stale_overwrite 目标分支已有状态不一致的活跃会话，"
                        "拒绝用旧计划包原地覆盖（回到过去请走指定检查点子支）")
                old_sess._invalidate_for_restore(f"restored_from_plan_checkpoint:{source_plan_cp_id}")
                old_tok.session = None

            holder.next_generation += 1
            tok = _SessionToken(holder.next_generation)
            sess = cls(manager=manager, branch=branch, config=config, goal_book=goal_book,
                       plan_book=plan_book, generation=tok.generation, token=tok,
                       initial_command_receipts=tuple(plan_book.receipts))
            tok.session = sess
            holder.active_token = tok
            sess._restored_from_plan_checkpoint_id = source_plan_cp_id
            _record_plan_branch_lineage(manager, branch, "restore")
            if old_sess is not None:
                for k in sess._stats:
                    sess._stats[k] = int(old_sess._stats.get(k, 0))
            sess._stats["restores"] = int(sess._stats.get("restores", 0)) + 1
            # 恢复后不补造旧意向：_applied 保持空字典，必须重新 review
            return sess


@dataclass(frozen=True)
class _PendingCommand:
    command_id: str
    request_digest: str
    effect_digest: str
    effect_kind: str
    subject_id: str
    plan_id: str
    plan_version_before: int
    inst_before: PlanInstance
    step: object
    message_id: str | None
    event_id: str | None
    message_kwargs: dict | None
    proposal: object | None
    clock_now: object
    state_version_before: int
    exec_count_before: int
    applied_review_seq: int | None
    status: str
    result_status: str | None
    result_sequence: int | None
    execution_prefix_digest: str = ""
    view_fingerprint: str = ""
    menu_fingerprint: str = ""


@dataclass(frozen=True)
class StepCommitResult:
    outcome: str
    executed: bool
    replayed: bool
    no_change: bool
    receipt: StepReceipt | None
    plan_version_before: int | None
    plan_version_after: int | None

    def to_dict(self) -> dict:
        return {
            "outcome": self.outcome, "executed": self.executed, "replayed": self.replayed,
            "no_change": self.no_change, "receipt": self.receipt.to_dict() if self.receipt else None,
            "plan_version_before": self.plan_version_before, "plan_version_after": self.plan_version_after,
        }


@dataclass(frozen=True)
class StepTicket:
    """后台提交凭据（绝不回填 SubjectPlanInput 或 SubjectStep）：绑定会话代次、版本、视图、前缀与效果摘要。"""

    ticket_id: str
    command_id: str
    subject_id: str
    plan_id: str
    node_id: str
    base_node_id: str
    session_generation: int
    history_id: str
    branch_runtime_id: str
    branch_instance_key: str
    logical_step: int
    plan_version: int
    plan_book_version: int
    goal_version: int
    ledger_version: int
    ledger_digest: str
    view_fingerprint: str
    menu_fingerprint: str
    method_id: str
    method_digest: str
    template_id: str
    template_version: int
    template_digest: str
    clock_now: object
    runtime_state_version: int
    execution_count: int
    execution_prefix_digest: str
    effect_digest: str
    step_json: str
    inst_seed: dict
    ticket_digest: str = ""

    def __post_init__(self):
        object.__setattr__(self, "inst_seed", dict(self.inst_seed))
        if not self.ticket_id:
            object.__setattr__(self, "ticket_id", f"ptk-{digest(['pr09-ticket', self.command_id, self.step_json])[:32]}")
        expected = self.compute_digest()
        if self.ticket_digest and self.ticket_digest != expected:
            raise PlanningInputError("StepTicket 的 ticket_digest 与内容不符（凭据被篡改）")
        object.__setattr__(self, "ticket_digest", expected)

    def compute_digest(self) -> str:
        d = self.to_dict()
        d["ticket_digest"] = ""
        return digest(d)

    def subject_step(self):
        import json
        from .subject import SubjectStep
        return SubjectStep.from_dict(json.loads(self.step_json))

    def to_dict(self) -> dict:
        return {
            "ticket_id": self.ticket_id, "command_id": self.command_id, "subject_id": self.subject_id,
            "plan_id": self.plan_id, "node_id": self.node_id, "base_node_id": self.base_node_id,
            "session_generation": self.session_generation, "history_id": self.history_id,
            "branch_runtime_id": self.branch_runtime_id, "branch_instance_key": self.branch_instance_key,
            "logical_step": self.logical_step, "plan_version": self.plan_version,
            "plan_book_version": self.plan_book_version, "goal_version": self.goal_version,
            "ledger_version": self.ledger_version, "ledger_digest": self.ledger_digest,
            "view_fingerprint": self.view_fingerprint, "menu_fingerprint": self.menu_fingerprint,
            "method_id": self.method_id, "method_digest": self.method_digest,
            "template_id": self.template_id, "template_version": self.template_version,
            "template_digest": self.template_digest, "clock_now": self.clock_now,
            "runtime_state_version": self.runtime_state_version, "execution_count": self.execution_count,
            "execution_prefix_digest": self.execution_prefix_digest, "effect_digest": self.effect_digest,
            "step_json": self.step_json, "inst_seed": thaw(dict(self.inst_seed)),
            "ticket_digest": self.ticket_digest,
        }

    @classmethod
    def from_dict(cls, data) -> "StepTicket":
        if not isinstance(data, dict):
            raise PlanningInputError("StepTicket.from_dict 输入必须是对象")
        allowed = set(cls.__dataclass_fields__)
        extra = set(data) - allowed
        if extra:
            raise PlanningInputError(f"StepTicket 未知字段：{sorted(extra)}")
        try:
            return cls(**{k: data[k] for k in allowed if k in data})
        except TypeError as e:
            raise PlanningInputError(f"StepTicket 缺字段：{e}") from e


@dataclass(frozen=True)
class StepPreview:
    """一次纯预览的返回：主体侧 SubjectStep 与后台 StepTicket 分开存放。"""

    step: object
    ticket: StepTicket | None

    def to_dict(self) -> dict:
        return {"step": self.step.to_dict(),
                "ticket": self.ticket.to_dict() if self.ticket is not None else None}

    def to_json(self) -> str:
        from simulation.runtime.serde import canonical_json
        return canonical_json(self.to_dict())


__all__ = ["SessionConfig", "ReviewResult", "PlanSession", "StepTicket", "StepPreview", "StepCommitResult"]
