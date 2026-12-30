"""世界检查点与主体目标账本的显式配套记录：不修改 PR05 快照格式，也不默认空承诺可恢复。"""
from __future__ import annotations

from dataclasses import dataclass

from .errors import CheckpointPairError, MotivationLedgerError
from .ledger import GoalLedger, export_ledger, load_ledger
from .apply import rebind_ledger_for_branch
from .util import digest, freeze_json, thaw_json

PAIR_FORMAT = "canonlint-pr08-paired-checkpoint-v1"


@dataclass(frozen=True)
class PairedCheckpoint:
    """把真实 PR05 世界检查点的标识与摘要和一组主体目标账本导出配对。"""

    world_checkpoint_id: str
    world_checkpoint_digest: str
    source_history_ref: str
    ledger_exports: tuple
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
            pair_digest=d.get("pair_digest", ""),
        )


def save_paired_checkpoint(manager, branch, ledgers, *, reason="PR08 配套检查点") -> PairedCheckpoint:
    """调用真实 `HistoryManager.save_checkpoint` 并把当前主体账本与它配对。"""
    ledgers = tuple(ledgers)
    for l in ledgers:
        if not isinstance(l, GoalLedger):
            raise CheckpointPairError("配套检查点的 ledgers 必须都是 GoalLedger")
        if l.history_ref != str(branch.history_id):
            raise CheckpointPairError(f"账本 {l.subject_id} 绑定的分支 {l.history_ref} 与检查点分支不一致")
    subjects = [l.subject_id for l in ledgers]
    if len(set(subjects)) != len(subjects):
        raise CheckpointPairError("同一主体重复出现在配套账本列表中")
    cp = manager.save_checkpoint(branch.history_id, reason=reason)
    return PairedCheckpoint(
        world_checkpoint_id=str(cp.checkpoint_id),
        world_checkpoint_digest=cp.fork_point.checkpoint_content_digest,
        source_history_ref=str(branch.history_id),
        ledger_exports=tuple((l.subject_id, export_ledger(l)) for l in sorted(ledgers, key=lambda x: x.subject_id)),
    )


def pair_existing_checkpoint(checkpoint, branch, ledgers) -> PairedCheckpoint:
    for l in ledgers:
        if l.history_ref != str(branch.history_id):
            raise CheckpointPairError("账本分支与检查点来源分支不一致")
    return PairedCheckpoint(
        world_checkpoint_id=str(checkpoint.checkpoint_id),
        world_checkpoint_digest=checkpoint.fork_point.checkpoint_content_digest,
        source_history_ref=str(branch.history_id),
        ledger_exports=tuple((l.subject_id, export_ledger(l)) for l in sorted(ledgers, key=lambda x: x.subject_id)),
    )


def verify_paired_checkpoint(manager, pair: PairedCheckpoint) -> dict:
    """核验世界检查点仍在管理器中且摘要与来源一致、配套记录摘要完整，返回 `{subject_id: GoalLedger}`。"""
    # 通过 from_dict 触发 pair_digest 完整性重算
    checked_pair = PairedCheckpoint.from_dict(pair.to_dict())
    try:
        cp = manager.checkpoint(checked_pair.world_checkpoint_id)
    except Exception as e:
        raise CheckpointPairError(f"世界检查点不存在或不可访问：{e}") from e
    if (str(cp.checkpoint_id) != checked_pair.world_checkpoint_id or
            cp.fork_point.checkpoint_content_digest != checked_pair.world_checkpoint_digest):
        raise CheckpointPairError("世界检查点内容摘要与配套记录不符")
    if cp.fork_point.source_history_id != checked_pair.source_history_ref:
        raise CheckpointPairError("世界检查点来源分支与配套记录不符")
    out = {}
    for sid, exp in checked_pair.ledger_exports:
        try:
            led = load_ledger(thaw_json(exp))
        except MotivationLedgerError as e:
            raise CheckpointPairError(f"配套账本导出损坏：{e}") from e
        if led.subject_id != sid:
            raise CheckpointPairError("配套账本主体与索引主体不符")
        out[sid] = led
    return out


def restore_ledgers_for_branch(manager, pair: PairedCheckpoint, branch, *, subjects=None) -> dict:
    """把配套检查点的账本绑定到指定分支（原支同前缀或从该检查点直接分出的子支）。

    请求的主体在配套记录中缺失时抛 `CheckpointPairError`，绝不默认人物没有承诺。
    """
    base = verify_paired_checkpoint(manager, pair)
    branch_id = str(branch.history_id)
    same_branch = branch_id == pair.source_history_ref
    forked_at_pair = branch.recovery_checkpoint_id == pair.world_checkpoint_id
    if not (same_branch or forked_at_pair):
        raise CheckpointPairError(
            f"分支 {branch_id} 的前缀检查点 ({branch.recovery_checkpoint_id}) 与该配套检查点 ({pair.world_checkpoint_id}) 不符，拒绝跨前缀恢复")
    wanted = tuple(subjects) if subjects is not None else tuple(sorted(base))
    missing = [s for s in wanted if s not in base]
    if missing:
        raise CheckpointPairError(f"配套记录缺少主体 {missing} 的目标账本：目标历史不可恢复，不能默认没有承诺")
    return {s: rebind_ledger_for_branch(base[s], branch) for s in wanted}
