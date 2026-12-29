"""因果依赖与延迟实例化的异常类型。"""


class DependencyError(Exception):
    """依赖模块共同异常基类。"""


class AddressError(DependencyError, ValueError):
    """属性地址或变量身份非法。"""


class DomainError(DependencyError, ValueError):
    """值域声明非法。"""


class ConstraintError(DependencyError, ValueError):
    """约束声明或求值非法。"""


class EvidenceConflictError(DependencyError):
    """假设或候选试图覆盖 PR01 硬证据、明确否定或 Both。"""


class DependencyCycleError(DependencyError):
    """同一时刻的依赖定义存在无法求解的循环。"""


class RuleDependencyError(DependencyError):
    """规则依赖声明缺失、版本冲突或无法保守处理。"""
