"""可能历史模块的公开异常类型。"""


class HistoryError(Exception):
    """历史管理、恢复或校验失败的共同基类。"""


class IdentityError(HistoryError, ValueError):
    """身份为空、格式非法或身份类型混用。"""


class HistoryNotFoundError(HistoryError, KeyError):
    """请求的历史不存在。"""


class DuplicateHistoryError(HistoryError):
    """同一管理器中重复注册历史身份。"""


class BranchStateError(HistoryError):
    """当前生命周期或管理状态不允许该操作。"""


class BranchFrozenError(BranchStateError):
    """冻结或归档历史及其旧运行引用不可修改。"""


class CheckpointError(HistoryError):
    """检查点内容或依赖关系非法。"""


class MissingCheckpointError(CheckpointError):
    """恢复所需检查点不存在。"""


class CheckpointMismatchError(CheckpointError):
    """检查点内容、父前缀或分叉点绑定不符。"""


class CheckpointCycleError(CheckpointError):
    """增量检查点依赖成环。"""


class DuplicateCheckpointError(CheckpointError):
    """同一检查点身份被重复注册。"""


class CheckpointDepthError(CheckpointError):
    """增量依赖链超过声明的恢复深度上限。"""


class RuleVersionError(HistoryError):
    """恢复所需规则版本与当前提供版本不兼容。"""


class HistorySnapshotError(HistoryError):
    """完整历史快照格式、完整性或语义校验失败。"""
