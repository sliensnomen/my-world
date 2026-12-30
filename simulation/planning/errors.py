"""PR09 统一异常类别：区分输入错误、过期、跨支、模板不合法、待核对、只读冻结与预算耗尽。"""
from __future__ import annotations


class PlanningError(Exception):
    """PR09 规划模块所有业务异常的基类。"""


class PlanningInputError(PlanningError, ValueError):
    """输入错误：未知字段、后台字段混入、参数错配、未应用/延期意向、伪造或篡改凭据等。"""


class TemplateCompileError(PlanningError, ValueError):
    """模板不合法：环、孤儿、缺后继、漏参、未知守卫/适配、超限、同号异内容注册等。"""


class PlanningStaleError(PlanningError):
    """凭据或计划状态已过期：版本、视图、菜单、时钟、执行前缀或选择结果变化。"""


class PlanningCrossBranchError(PlanningError):
    """跨支或跨管理器凭据/会话/检查点：分支历史身份、实例、运行实例或管理器归属不符。"""


class PendingReconciliationError(PlanningError):
    """存在已 prepared 但未确认结果的尝试：封锁新外部写入与保存，必须先 reconcile 对账。"""


class SessionFrozenError(PlanningError):
    """只读冻结或失效会话：旧会话代次、已被新会话替代、分支冻结/归档/只读或会话已关闭。"""


class StepBudgetExhaustedError(PlanningError):
    """步骤预算耗尽（保留类别；commit_step 在 step_budget=0 时默认返回不执行结果而不抛错）。"""


class PlanCheckpointError(PlanningError):
    """计划配套检查点缺失、前缀不一致、篡改或与恢复目标分支不匹配。"""
