"""主体动力、归因与目标承诺模块的类型化异常。"""


class MotivationError(Exception):
    """动力与目标模块基础异常。"""


class SubjectInputError(MotivationError):
    """主体侧输入校验失败：主体不一致、拼接旧菜单、伪造指称或试图传入后台对象。"""


class MotivationLedgerError(MotivationError):
    """目标账本导入、导出或内容完整性校验失败。"""


class LedgerConflictError(MotivationError):
    """账本版本过期、跨历史分支套用、视图/范围/策略绑定不符或旧提案被复用。"""


class DuplicateDecisionError(LedgerConflictError):
    """同一决定编号重复提交，拒绝重复生效。"""


class AuthorizationError(MotivationError):
    """组织目标提议、批准、拒绝或撤权校验失败。"""


class CheckpointPairError(MotivationError):
    """世界检查点与目标账本配套记录缺失、串支或内容摘要不符。"""
