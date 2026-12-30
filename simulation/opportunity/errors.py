"""行动机会与有限视野模块的类型化异常。"""


class OpportunityError(Exception):
    """行动机会模块基础异常。"""


class ScopeError(OpportunityError):
    """分析范围声明非法或自相矛盾。"""


class ActionBindingError(OpportunityError):
    """动作标识与实际传入提案/规则/参与者/客体身份不自洽（不耗费事件验证预算）。"""


class RuleConflictError(OpportunityError):
    """同一规则身份（rule_id/version/event_type）被传入不同实现的规则对象，拒绝覆盖权威实现。"""


class PerspectiveError(OpportunityError):
    """视角输入或视角规则非法（如把后台视图传给主体侧构造器）。"""


class StaleOpportunityError(OpportunityError):
    """结果绑定的历史、时钟、运行时、上下文、视图或范围已变化，拒绝复用。"""


class ComparisonError(OpportunityError):
    """比较输入或条件记录覆盖核对无法执行。"""
