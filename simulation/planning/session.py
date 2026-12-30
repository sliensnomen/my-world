"""PR09 单分支单写者会话：独占持有当前目标书、计划书、版本、已应用意向上下文与待核对尝试。"""
from __future__ import annotations

from dataclasses import dataclass, replace
import threading
from types import MappingProxyType

from simulation.history import Branch, HistoryManager
from simulation.motivation import (MethodInfo, MotivationBook, MotivationStrategy, SubjectProfile,
                                   apply_decision, preview_decision)
from simulation.motivation.input import build_motivation_input
from simulation.motivation.binding import branch_instance_key, branch_world_state_digest
from simulation.motivation.ledger import GoalLedger, initial_ledger
from simulation.motivation.model import GoalTemplate
from simulation.motivation.util import thaw_json
from simulation.opportunity import KnownMethod, build_subject_input

from .bindings import EffectBinding, build_effect, coerce_action_ref, param_token_name, validate_binding
from .errors import (PendingReconciliationError, PlanningCrossBranchError, PlanningInputError,
                     PlanningStaleError, SessionFrozenError, TemplateCompileError)
from .model import (PlanBook, PlanInstance, PlanTemplate, StepReceipt, canon, digest, thaw,
                    resolve_template_param_source)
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
        object.__setattr__(self, "bindings", bs)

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
            self._completed_commands[r.command_id] = (None, r)
        self._stats = {
            "reviews": 0, "preview_calls": 0, "choose_calls": 0, "commit_calls": 0,
            "progress_commits": 0, "message_sends": 0, "event_attempts": 0,
            "duplicates_replayed": 0, "waits": 0, "reconciliations": 0, "step_budget_zero": 0,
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
        return public_intention_projection(ni)

    def current_public_intention(self, subject_id: str) -> dict | None:
        """后台只读查询：当前已应用、完整、目标已采纳且无待审的有效公开意向（无则 None）。"""
        self._assert_session_current()
        return self._verified_intention_dict(subject_id)


__all__ = ["SessionConfig", "ReviewResult", "PlanSession"]
