"""因果依赖与延迟实例化（PR06）。"""
from .errors import (AddressError, ConstraintError, DependencyCycleError, DependencyError,
                     DomainError, EvidenceConflictError, RuleDependencyError)
from .identity import AttributeAddress, VariableId, domain_for_address, variable_id
from .domains import Domain
from .constraints import (AllowedCombinations, CandidateRestriction, Equals, MutuallyExclusive,
                          NotEquals)
from .dependencies import (DependencyGraph, ObservationDependency, RuleDependency)
from .resolution import ConditionRecord, JointResolution, QueryResult, ValueState, VariableResolution
from .merge import EvidenceMerger, MergedEvidence
from .context import AnalysisContext, BaselineReport

__all__ = [
    "AnalysisContext", "BaselineReport", "EvidenceMerger", "MergedEvidence", "JointResolution", "QueryResult",
    "AddressError", "AllowedCombinations", "AttributeAddress", "CandidateRestriction",
    "ConstraintError", "DependencyCycleError", "DependencyError", "DependencyGraph",
    "Domain", "DomainError", "Equals", "EvidenceConflictError", "MutuallyExclusive",
    "NotEquals", "ObservationDependency", "RuleDependency", "RuleDependencyError",
    "ValueState", "VariableId", "VariableResolution", "ConditionRecord",
    "domain_for_address", "variable_id",
]
