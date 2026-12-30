"""主体动力、归因与目标承诺（PR08）：确定性、只读预览与版本化目标账本。"""

from .errors import (AuthorizationError, CheckpointPairError, DuplicateDecisionError,
                     LedgerConflictError, MotivationError, MotivationLedgerError,
                     SubjectInputError)
from .model import (ATTRIB_MODALITIES, GOAL_STATES, GOAL_TYPES, SOURCE_TAGS,
                    AttributionHypothesis, CommitmentRecord, DriveGap, GoalEntry, GoalSpec,
                    GoalTemplate, MethodInfo, MotivationStrategy, Responsibility,
                    RevisionRecord, SubjectProfile)
from .ledger import GoalLedger, export_ledger, initial_ledger, load_ledger
from .input import SubjectMotivationInput, build_motivation_input
from .templates import evaluate_template, instantiate_from_templates
from .criteria import evaluate_subjective_goal, origin_groups_for_claims
from .objective import ObjectiveAssessment, compare_inquiry_answer, evaluate_objective_goal

__all__ = [
    "ATTRIB_MODALITIES", "GOAL_STATES", "GOAL_TYPES", "SOURCE_TAGS",
    "AttributionHypothesis", "AuthorizationError", "CheckpointPairError",
    "CommitmentRecord", "DriveGap", "DuplicateDecisionError", "GoalEntry", "GoalLedger",
    "GoalSpec", "GoalTemplate", "LedgerConflictError", "MethodInfo", "MotivationError",
    "MotivationLedgerError", "MotivationStrategy", "ObjectiveAssessment",
    "Responsibility", "RevisionRecord", "SubjectInputError", "SubjectMotivationInput",
    "SubjectProfile", "build_motivation_input", "compare_inquiry_answer",
    "evaluate_objective_goal", "evaluate_subjective_goal", "evaluate_template",
    "export_ledger", "initial_ledger", "instantiate_from_templates", "load_ledger",
    "origin_groups_for_claims",
]
