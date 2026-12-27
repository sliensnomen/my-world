"""执行层异常体系：把「行动失败」与「模拟器内部错误」区分开的边界异常。"""


class ExecutionError(Exception):
    """执行层的调用或环境错误（不是世界内事件被拒绝）。"""


class ProposalError(ExecutionError):
    """事件提案结构非法（如自带状态差分或验证结果）。"""


class RuleError(ExecutionError):
    """事件规则未注册、重复注册或声明不合法。"""


class RuleExecutionFault(ExecutionError):
    """规则实现内部抛出的异常（属模拟器/规则侧错误，不写入世界历史）。"""
