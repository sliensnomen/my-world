"""行动机会与有限视野验证（PR07）：通用只读机会查询、四视角隔离与有限前缀比较。"""

from .errors import (ActionBindingError, ComparisonError, RuleConflictError, OpportunityError, PerspectiveError, ScopeError,
                     StaleOpportunityError)
from .model import ActionRef, ProposalBinding, Window
from .scope import AnalysisScope
from .records import ConditionItem, OpportunityRecord
from .engine import BudgetLedger, OpportunityContext, OpportunityEngine
from .compare import (Counterexample, CoverageCheck, LayeredComparison, PrefixBudget, UniformPolicyCheck,
                      check_uniform_policy_consistency, compare_opportunity_fields, compare_records,
                      expand_prefix_tree, verify_condition_coverage)
from .perspectives import (ConsiderationRecord, PerspectiveBundle, PerspectiveResult, SubjectiveRule,
                           considered_perspective, four_perspectives, objective_perspective,
                           perspective_integrity_error, perspective_is_current, social_perspective,
                           subjective_perspective)
from .subject import (KnownMethod, SubjectDecisionInput, SubjectMenuItem, build_subject_input,
                      compare_beliefs_and_behavior, compare_subject_inputs, experience_field_diff,
                      select_by_label, select_first)

__all__ = [
    "ActionBindingError", "ActionRef", "AnalysisScope", "BudgetLedger", "ComparisonError", "ConditionItem",
    "ConsiderationRecord", "KnownMethod", "OpportunityContext", "OpportunityEngine", "OpportunityError",
    "OpportunityRecord", "PerspectiveBundle", "PerspectiveError", "PerspectiveResult", "PrefixBudget",
    "ProposalBinding", "RuleConflictError", "ScopeError",
    "StaleOpportunityError", "SubjectDecisionInput", "SubjectMenuItem", "SubjectiveRule", "Window",
    "build_subject_input", "compare_beliefs_and_behavior", "compare_subject_inputs",
    "considered_perspective", "experience_field_diff", "four_perspectives", "objective_perspective",
    "perspective_integrity_error", "perspective_is_current", "select_by_label", "select_first",
    "social_perspective", "subjective_perspective", "Counterexample", "CoverageCheck", "LayeredComparison",
    "UniformPolicyCheck", "check_uniform_policy_consistency", "compare_opportunity_fields", "compare_records",
    "expand_prefix_tree", "verify_condition_coverage",
]
