"""行动机会与有限视野验证（PR07）：通用只读机会查询、四视角隔离与有限前缀比较。"""

from .errors import (ComparisonError, OpportunityError, PerspectiveError, ScopeError,
                     StaleOpportunityError)
from .model import ActionRef, Window
from .scope import AnalysisScope
from .records import ConditionItem, OpportunityRecord
from .engine import BudgetLedger, OpportunityContext, OpportunityEngine

__all__ = [
    "ActionRef", "AnalysisScope", "BudgetLedger", "ComparisonError", "ConditionItem",
    "OpportunityContext", "OpportunityEngine", "OpportunityError", "OpportunityRecord",
    "PerspectiveError", "ScopeError", "StaleOpportunityError", "Window",
]
