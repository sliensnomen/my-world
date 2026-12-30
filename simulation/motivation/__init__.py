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
from .attribution import CauseSpec, build_attributions, supported_inquiry_proposals_from_attributions
from .engine import FEEDBACK_KINDS, DecisionPreview, FeedbackEvent, preview_decision
from .feedback import DEFAULT_FEEDBACK_MAPPING, FeedbackRule
from .proposal import (ProposalBatch, run_proposer, scripted_sample_proposer,
                       validate_external_proposals)
from .apply import AppliedDecision, ApplyOutcome, apply_decision, rebind_ledger_for_branch, replay_decisions
from .checkpoint import (PairedCheckpoint, RecordedWorldLink, capture_world_ledger_link,
                         pair_existing_checkpoint, restore_ledgers_for_branch,
                         save_paired_checkpoint, verify_paired_checkpoint)
from .org import (ORG_ADAPTER_BOUNDARY, ORG_DECIDE_PERMISSION, AuthorizationTable, OrgGoalProposal,
                  collective_group_commitment, decide_org_proposal, propose_org_goal, validate_org_decision)
from .book import MotivationBook, woken_subjects_by_view_change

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
    "origin_groups_for_claims", "CauseSpec", "build_attributions", "supported_inquiry_proposals_from_attributions",
    "FEEDBACK_KINDS", "DecisionPreview", "FeedbackEvent", "preview_decision", "FeedbackRule", "DEFAULT_FEEDBACK_MAPPING", "ProposalBatch",
    "run_proposer", "scripted_sample_proposer", "validate_external_proposals",
    "AppliedDecision", "ApplyOutcome", "apply_decision", "rebind_ledger_for_branch", "replay_decisions",
    "PairedCheckpoint", "pair_existing_checkpoint", "restore_ledgers_for_branch", "save_paired_checkpoint",
    "RecordedWorldLink", "capture_world_ledger_link",
    "verify_paired_checkpoint", "ORG_ADAPTER_BOUNDARY", "ORG_DECIDE_PERMISSION", "AuthorizationTable",
    "OrgGoalProposal", "collective_group_commitment", "decide_org_proposal", "propose_org_goal", "validate_org_decision",
    "MotivationBook", "woken_subjects_by_view_change",
]
