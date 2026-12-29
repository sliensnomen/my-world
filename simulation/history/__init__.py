"""可能历史、独立分支、结构共享检查点与完整历史快照。"""
from .audit import AuditLog, AuditRecord
from .errors import (
    BranchFrozenError, BranchStateError, CheckpointCycleError, CheckpointDepthError,
    CheckpointError, CheckpointMismatchError, DuplicateCheckpointError,
    DuplicateHistoryError, HistoryError, HistoryNotFoundError, HistorySnapshotError,
    IdentityError, MissingCheckpointError, RuleVersionError,
)
from .identity import (
    AuditId, CheckpointId, HistoryId, as_checkpoint_id, as_history_id,
    new_checkpoint_id, new_history_id,
)
from .branch import Branch
from .checkpoint import Checkpoint, CognitionMaterial, ForkPoint, MindMaterial
from .comparison import HistoryDiff
from .delta import DeltaCheckpoint, CheckpointStore
from .manager import HistoryManager
from .snapshot import HistorySnapshot, load_history_snapshot, save_history_snapshot
from .runtime_adapter import (
    ChainSequence, ManagedCognitionEngine, ManagedRuntime, OverlayMap, clone_cognition,
)

__all__ = [
    "AuditId", "AuditLog", "AuditRecord", "Branch", "BranchFrozenError", "BranchStateError", "ChainSequence", "Checkpoint",
    "CognitionMaterial", "ForkPoint", "MindMaterial",
    "CheckpointCycleError", "CheckpointDepthError", "CheckpointError", "CheckpointId",
    "CheckpointMismatchError", "CheckpointStore", "DeltaCheckpoint", "DuplicateCheckpointError", "DuplicateHistoryError",
    "HistoryDiff", "HistoryError", "HistoryId", "HistoryManager", "HistoryNotFoundError", "HistorySnapshot", "HistorySnapshotError",
    "IdentityError", "ManagedCognitionEngine", "ManagedRuntime",
    "MissingCheckpointError", "OverlayMap", "RuleVersionError", "as_checkpoint_id",
    "as_history_id", "clone_cognition", "load_history_snapshot", "new_checkpoint_id", "new_history_id",
    "save_history_snapshot",
]
