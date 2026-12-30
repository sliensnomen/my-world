"""世界检查点与主体目标账本的显式配套记录：不修改 PR05 快照格式，也不默认空承诺可恢复。"""
from __future__ import annotations

from dataclasses import dataclass, replace

from simulation.history import Branch

from .errors import CheckpointPairError, MotivationLedgerError
from .ledger import GoalLedger, export_ledger, load_ledger
from .binding import branch_instance_key, branch_world_state_digest, checkpoint_world_state_digest
from .util import digest, freeze_json, thaw_json

PAIR_FORMAT = "canonlint-pr08-paired-checkpoint-v1"
LINK_FORMAT = "canonlint-pr08-world-ledger-link-v1"


@dataclass(frozen=True)
class PairedCheckpoint:
    """把真实 PR05 世界检查点的标识与摘要和一组主体目标账本导出配对。"""

    world_checkpoint_id: str
    world_checkpoint_digest: str
    source_history_ref: str
    ledger_exports: tuple
    world_state_digest: str = ""
    pair_digest: str = ""

    def __post_init__(self):
        object.__setattr__(self, "ledger_exports", freeze_json(tuple(
            sorted(((str(s), freeze_json(thaw_json(exp))) for s, exp in self.ledger_exports), key=lambda x: x[0]))))
        expected = self.compute_digest()
        if self.pair_digest and self.pair_digest != expected:
            raise CheckpointPairError("配套检查点摘要 pair_digest 不符，记录被篡改")
        object.__setattr__(self, "pair_digest", expected)

    def _core(self):
        return {
            "world_checkpoint_id": self.world_checkpoint_id,
            "world_checkpoint_digest": self.world_checkpoint_digest,
            "source_history_ref": self.source_history_ref,
            "ledger_exports": thaw_json(self.ledger_exports),
            "world_state_digest": self.world_state_digest,
        }

    def compute_digest(self) -> str:
        return digest({"format": PAIR_FORMAT, **self._core()})

    def to_dict(self) -> dict:
        return {"format": PAIR_FORMAT, **self._core(), "pair_digest": self.pair_digest}

    @classmethod
    def from_dict(cls, d: dict) -> "PairedCheckpoint":
        if not isinstance(d, dict) or d.get("format") != PAIR_FORMAT:
            raise CheckpointPairError("配套检查点导出格式不符")
        return cls(
            world_checkpoint_id=d["world_checkpoint_id"], world_checkpoint_digest=d["world_checkpoint_digest"],
            source_history_ref=d["source_history_ref"],
            ledger_exports=tuple((x[0], x[1]) for x in d["ledger_exports"]),
            world_state_digest=d.get("world_state_digest", ""), pair_digest=d.get("pair_digest", ""),
        )


@dataclass(frozen=True)
class RecordedWorldLink:
    """在特定世界状态当时记录的「世界检查点 ↔ 具体账本摘要」关联凭据。"""

    world_checkpoint_id: str
    world_checkpoint_digest: str
    world_state_digest: str
    branch_history_ref: str
    branch_instance_key: str
    ledger_digest: str
    ledger_version: int
    clock_now: float | int | None
    link_digest: str = ""

    def __post_init__(self):
        expected = self.compute_digest()
        if self.link_digest and self.link_digest != expected:
            raise CheckpointPairError("RecordedWorldLink 关联凭据摘要 link_digest 不符，凭据被篡改")
        object.__setattr__(self, "link_digest", expected)

    def _core(self) -> dict:
        return {
            "format": LINK_FORMAT, "world_checkpoint_id": self.world_checkpoint_id,
            "world_checkpoint_digest": self.world_checkpoint_digest, "world_state_digest": self.world_state_digest,
            "branch_history_ref": self.branch_history_ref, "branch_instance_key": self.branch_instance_key,
            "ledger_digest": self.ledger_digest, "ledger_version": self.ledger_version, "clock_now": self.clock_now,
        }

    def compute_digest(self) -> str:
        return digest(self._core())

    def to_dict(self) -> dict:
        return {**self._core(), "link_digest": self.link_digest}

    @classmethod
    def from_dict(cls, d: dict) -> "RecordedWorldLink":
        if not isinstance(d, dict) or d.get("format") != LINK_FORMAT:
            raise CheckpointPairError("RecordedWorldLink 导出格式不符")
        try:
            return cls(
                world_checkpoint_id=d["world_checkpoint_id"], world_checkpoint_digest=d["world_checkpoint_digest"],
                world_state_digest=d["world_state_digest"], branch_history_ref=d["branch_history_ref"],
                branch_instance_key=d["branch_instance_key"], ledger_digest=d["ledger_digest"],
                ledger_version=d["ledger_version"], clock_now=d.get("clock_now"), link_digest=d.get("link_digest", ""))
        except KeyError as e:
            raise CheckpointPairError(f"RecordedWorldLink 缺字段：{e}") from e


def _check_branch_in_manager(manager, branch) -> None:
    if not isinstance(branch, Branch):
        raise CheckpointPairError("目标分支必须是真实 PR05 Branch 实例")
    try:
        registered = manager.get(branch.history_id)
    except Exception as e:
        raise CheckpointPairError(f"分支 {branch.history_id} 不在目标管理器中：{e}") from e
    if registered is not branch:
        raise CheckpointPairError(f"分支对象与目标管理器中登记的 {branch.history_id} 不是同一分支实例（拒绝同名异源或仿冒分支）")


def _check_ledger_time_not_after(ledger: GoalLedger, clock_now) -> None:
    if clock_now is None:
        return
    for label, val in (("last_review_perceived_time", ledger.last_review_perceived_time),
                       ("last_applied_clock_now", ledger.last_applied_clock_now)):
        if val is not None and val > clock_now:
            raise CheckpointPairError(
                f"账本 {label}={val} 晚于检查点/当前世界时钟 {clock_now}，属于未来账本，拒绝配到较早世界前缀")


def _ledger_exports_of(ledgers) -> tuple:
    ordered = sorted(ledgers, key=lambda x: x.subject_id)
    return tuple((l.subject_id, export_ledger(l)) for l in ordered)


def save_paired_checkpoint(manager, branch, ledgers, *, reason="PR08 配套检查点") -> PairedCheckpoint:
    """调用真实 `HistoryManager.save_checkpoint` 并把当前主体账本与它同时配对。"""
    _check_branch_in_manager(manager, branch)
    ledgers = tuple(ledgers)
    for l in ledgers:
        if not isinstance(l, GoalLedger):
            raise CheckpointPairError("配套检查点的 ledgers 必须都是 GoalLedger")
        if l.history_ref != str(branch.history_id):
            raise CheckpointPairError(f"账本 {l.subject_id} 绑定的分支 {l.history_ref} 与检查点分支不一致")
        if l.branch_runtime_id and l.branch_runtime_id != str(branch.runtime.runtime_id):
            raise CheckpointPairError(
                f"账本 {l.subject_id} 由其他分支实例产生（含手工重绑定/同名异源），不能保存为本分支配套检查点")
        _check_ledger_time_not_after(l, branch.runtime.clock().now)
    subjects = [l.subject_id for l in ledgers]
    if len(set(subjects)) != len(subjects):
        raise CheckpointPairError("同一主体重复出现在配套账本列表中")
    cp = manager.save_checkpoint(branch.history_id, reason=reason)
    return PairedCheckpoint(
        world_checkpoint_id=str(cp.checkpoint_id),
        world_checkpoint_digest=cp.fork_point.checkpoint_content_digest,
        source_history_ref=str(branch.history_id),
        ledger_exports=_ledger_exports_of(ledgers),
        world_state_digest=checkpoint_world_state_digest(cp),
    )


def capture_world_ledger_link(manager, branch, ledger: GoalLedger, *, reason="PR08 关联凭据") -> RecordedWorldLink:
    """在当时世界状态下保存一个真实世界检查点并记录它与该账本的绑定凭据，供事后配对核验。"""
    _check_branch_in_manager(manager, branch)
    if not isinstance(ledger, GoalLedger) or ledger.history_ref != str(branch.history_id):
        raise CheckpointPairError("关联凭据的账本必须是绑定当前分支的 GoalLedger")
    if ledger.branch_runtime_id and ledger.branch_runtime_id != str(branch.runtime.runtime_id):
        raise CheckpointPairError("关联凭据账本由其他分支实例产生（或手工重绑定），拒绝捕获本支关联凭据")
    _check_ledger_time_not_after(ledger, branch.runtime.clock().now)
    cp = manager.save_checkpoint(branch.history_id, reason=reason)
    return RecordedWorldLink(
        world_checkpoint_id=str(cp.checkpoint_id), world_checkpoint_digest=cp.fork_point.checkpoint_content_digest,
        world_state_digest=checkpoint_world_state_digest(cp), branch_history_ref=str(branch.history_id),
        branch_instance_key=branch_instance_key(branch), ledger_digest=ledger.content_digest(),
        ledger_version=ledger.ledger_version, clock_now=cp.fork_point.clock_now)


def pair_existing_checkpoint(checkpoint, branch, ledgers, *, link_records=()) -> PairedCheckpoint:
    """事后配对既有检查点：必须持有当时记录的 `RecordedWorldLink` 凭据；无凭据或不匹配一律拒绝。"""
    links = tuple(link_records or ())
    if not links:
        raise CheckpointPairError("事后配对缺少当时记录的关联凭据（RecordedWorldLink）；仅凭同一分支名、时钟或各自内容完整不能证明同时成立")
    if not all(isinstance(lr, RecordedWorldLink) for lr in links):
        raise CheckpointPairError("link_records 只接受 RecordedWorldLink 实例，拒绝未核验的字典或伪造结构")
    if not isinstance(branch, Branch):
        raise CheckpointPairError("pair_existing_checkpoint 的 branch 必须是真实 PR05 Branch")
    ledgers = tuple(ledgers)
    if not ledgers or not all(isinstance(l, GoalLedger) for l in ledgers):
        raise CheckpointPairError("pair_existing_checkpoint 的 ledgers 必须是非空 GoalLedger 序列")
    try:
        checkpoint.validate()
    except Exception as e:
        raise CheckpointPairError(f"世界检查点内容自校验失败：{e}") from e
    cp_id = str(checkpoint.checkpoint_id)
    cp_digest = checkpoint.fork_point.checkpoint_content_digest
    ws_digest = checkpoint_world_state_digest(checkpoint)
    if checkpoint.fork_point.source_history_id != str(branch.history_id):
        raise CheckpointPairError("检查点来源分支与配对目标分支不一致")

    matched_links = set()
    for l in ledgers:
        if l.history_ref != str(branch.history_id):
            raise CheckpointPairError(f"账本 {l.subject_id} 的 history_ref 与配对分支不一致")
        if l.branch_runtime_id and l.branch_runtime_id != str(branch.runtime.runtime_id):
            raise CheckpointPairError(f"账本 {l.subject_id} 的生产分支实例与目标分支运行时不一致，拒绝事后配对")
        candidates = [lr for lr in links if lr.ledger_digest == l.content_digest()]
        if len(candidates) != 1:
            raise CheckpointPairError(f"账本 {l.subject_id} 缺少唯一匹配的当时关联凭据")
        lr = candidates[0]
        if (lr.link_digest != lr.compute_digest() or lr.world_checkpoint_id != cp_id or
                lr.world_checkpoint_digest != cp_digest or lr.world_state_digest != ws_digest or
                lr.branch_history_ref != str(branch.history_id) or lr.branch_instance_key != branch_instance_key(branch) or
                lr.ledger_version != l.ledger_version):
            raise CheckpointPairError(f"关联凭据与检查点 {cp_id}、分支实例或账本内容/版本不绑定，拒绝事后配对")
        _check_ledger_time_not_after(l, checkpoint.fork_point.clock_now)
        matched_links.add(lr.link_digest)
    return PairedCheckpoint(
        world_checkpoint_id=cp_id, world_checkpoint_digest=cp_digest,
        source_history_ref=str(branch.history_id), ledger_exports=_ledger_exports_of(ledgers),
        world_state_digest=ws_digest)


def verify_paired_checkpoint(manager, pair: PairedCheckpoint) -> dict:
    """核验世界检查点仍在管理器中且摘要与来源一致、配套记录与内嵌账本绑定一致，返回 `{subject_id: GoalLedger}`。"""
    checked_pair = PairedCheckpoint.from_dict(pair.to_dict())
    try:
        cp = manager.checkpoint(checked_pair.world_checkpoint_id)
        cp.validate()
    except Exception as e:
        raise CheckpointPairError(f"世界检查点不存在或自校验失败：{e}") from e
    if (str(cp.checkpoint_id) != checked_pair.world_checkpoint_id or
            cp.fork_point.checkpoint_content_digest != checked_pair.world_checkpoint_digest):
        raise CheckpointPairError("世界检查点内容摘要与配套记录不符")
    if cp.fork_point.source_history_id != checked_pair.source_history_ref:
        raise CheckpointPairError("世界检查点来源分支与配套记录不符")
    cp_ws = checkpoint_world_state_digest(cp)
    if not checked_pair.world_state_digest or checked_pair.world_state_digest != cp_ws:
        raise CheckpointPairError("配套记录声明的世界前缀摘要与世界检查点实际世界状态不符")
    out = {}
    for sid, exp in checked_pair.ledger_exports:
        try:
            led = load_ledger(thaw_json(exp))
        except MotivationLedgerError as e:
            raise CheckpointPairError(f"配套账本导出损坏：{e}") from e
        if led.subject_id != sid or led.history_ref != checked_pair.source_history_ref:
            raise CheckpointPairError("配套账本主体或绑定分支 history_ref 与配套记录不符")
        _check_ledger_time_not_after(led, cp.fork_point.clock_now)
        out[sid] = led
    return out


def restore_ledgers_for_branch(manager, pair: PairedCheckpoint, branch, *, subjects=None) -> dict:
    """把配套检查点账本恢复到同一分支当前前缀未变或直接从该检查点分叉出的子支。

    父支已前进或同刻消息/认知前缀已变时拒绝把旧账本作为当前最新账本恢复（历史账本仍可用 `verify_paired_checkpoint` 读取）；
    请求主体在配套记录中缺失时抛 `CheckpointPairError`，绝不默认人物没有承诺。
    """
    _check_branch_in_manager(manager, branch)
    base = verify_paired_checkpoint(manager, pair)
    branch_id = str(branch.history_id)
    cp = manager.checkpoint(pair.world_checkpoint_id)
    target_ws = checkpoint_world_state_digest(cp)
    at_pair_world = branch_world_state_digest(branch) == target_ws
    same_branch = branch_id == pair.source_history_ref
    forked_at_pair = (branch.recovery_checkpoint_id == pair.world_checkpoint_id and
                      branch.parent_history_id == pair.source_history_ref)
    if not (at_pair_world and (same_branch or forked_at_pair)):
        raise CheckpointPairError(
            f"目标分支 {branch_id} 当前实际世界前缀与配套检查点 {pair.world_checkpoint_id} 不一致或跨前缀，拒绝恢复为当前账本")
    wanted = tuple(subjects) if subjects is not None else tuple(sorted(base))
    missing = [s for s in wanted if s not in base]
    if missing:
        raise CheckpointPairError(f"配套记录缺少主体 {missing} 的目标账本：目标历史不可恢复，不能默认没有承诺")
    # 无论是子支分叉恢复，还是同支冻结/归档 resume（PR05 会换新运行时实例）或直接恢复：
    # 经完整配套核验的恢复都绑定到目标分支当前运行时实例，并显式保留恢复来源字段。
    out = {}
    for s in wanted:
        led = base[s]
        out[s] = replace(led, history_ref=branch_id,
                         parent_ledger_digest=(led.parent_ledger_digest if same_branch else led.content_digest()),
                         branch_runtime_id=str(branch.runtime.runtime_id),
                         restored_from_checkpoint_id=pair.world_checkpoint_id,
                         restored_pair_digest=pair.pair_digest, restored_world_state_digest=target_ws)
    return out
