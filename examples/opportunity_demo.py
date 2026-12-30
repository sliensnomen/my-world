#!/usr/bin/env python3
"""PR07 最小可运行示例：真实 PR05 分支 + PR03 交接规则 + PR06 变量 + PR07 机会查询与主体菜单。

直接运行：python3 examples/opportunity_demo.py
纯只读分析：不推进正式时钟、不提交正式事件、不改变原始基础世界。
"""
from __future__ import annotations

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from simulation import Attribute, Candidate, Entity, Evidence, EvidenceKind, Ordering, WorldState  # noqa: E402
from simulation.runtime import create_runtime  # noqa: E402
from simulation.execution import EventProposal  # noqa: E402
from simulation.execution.custody import CustodyTransferRule  # noqa: E402
from simulation.execution.effective import EffectiveWorld  # noqa: E402
from simulation.cognition import BeliefClaim  # noqa: E402
from simulation.history import HistoryManager  # noqa: E402
from simulation.dependency import AttributeAddress, Domain, RuleDependency  # noqa: E402
from simulation.opportunity import (  # noqa: E402
    ActionRef, AnalysisScope, KnownMethod, OpportunityContext, OpportunityEngine, Window,
    build_subject_input,
)


def main() -> int:
    ev = Evidence(kind=EvidenceKind.EVENT, card_id="ev-base", rel="ev-base.md", digest="d",
                  card_status="canon", source_field="object", event_kind="custody",
                  when=1, when_sort=1, ordering=Ordering.WHEN_SORT)
    entities = {"li": Entity("li", "character", "li", "card"),
                "wang": Entity("wang", "character", "wang", "card"),
                "lamp": Entity("lamp", "item", "lamp", "card"),
                "dock": Entity("dock", "location", "dock", "card")}
    attributes = {
        ("location", "li"): Attribute("location", "li", (Candidate("dock", support=(ev,)),)),
        ("location", "wang"): Attribute("location", "wang", (Candidate("dock", support=(ev,)),)),
        ("location", "lamp"): Attribute("location", "lamp", (Candidate("dock", support=(ev,)),)),
    }
    world = WorldState(root=Path("<demo>"), entities=entities, timeline=(), attributes=attributes,
                       existences={}, anomalies=(), unreadable=(), issues=())
    runtime = create_runtime(world)
    runtime.advance_clock(5)

    manager = HistoryManager(mode="research")
    manager.create_root(runtime, history_id="demo-root", execution_rules=[CustodyTransferRule()])
    branch = manager.fork("demo-root", history_id="demo-branch")

    rule = CustodyTransferRule()
    dep = RuleDependency.from_event_rule(rule, complete=True)
    cust_addr = AttributeAddress("lamp", "custodian")
    ctx = OpportunityContext("demo-branch", runtime=branch.runtime, rule_dependencies=[dep])
    ctx.add_variable(cust_addr, Domain.enumeration(("li", "zhang")))

    scope = AnalysisScope(
        history_ref="demo-branch", subjects=("li", "wang"), responders=("wang",),
        declared_actions=("custody_transfer",), horizon=5, observation_channels=("direct",),
        rule_versions=(("custody-transfer", 1),), repertoire_version="demo-1",
        allowed_external=(), concerns=("custodian",))
    engine = OpportunityEngine(scope=scope, ctx=ctx, event_rules=(rule,))
    window = Window(start=5, end=5, duration=0, deadline_basis="departure")
    action = ActionRef("li", "custody_transfer", (("receiver", "wang"), ("item", "lamp")), "current", window)
    proposal = EventProposal(event_id="demo-candidate", event_type="custody_transfer", actor="li",
        participants=(("receiver", "wang"),), objects=("lamp",), at=5, location="dock", origin="decider")
    record = engine.query_action(action, rule, proposal, dependency=dep)

    # 主体侧菜单只从该角色当前 SubjectView 与公开已知方法构造，不含候选保管人等后台细节
    methods = (KnownMethod("custody_transfer", "申请交接铜灯", window,
                           params_template=(("receiver", "known_referents", ("wang",)),)),)
    # 让角色视图含 receiver 已知指称（仅本人可见信息）
    branch.grant_initial("li", [BeliefClaim("location", "wang", "dock", fact_time=5)], at_time=5)
    view = branch.cognition.view_for("li")
    menu_input = build_subject_input(view, methods)

    out = {
        "premise_verdict": record.premise_verdict,
        "quantifier": record.quantifier,
        "completion": record.completion,
        "controller": record.controller,
        "window_open": record.window_open,
        "pr06_expanded_variables": record.metrics.get("expanded_variables"),
        "subject_menu_actions": [m["action"]["action_type"] for m in menu_input.to_dict()["menu"]],
        "subject_menu_json": json.loads(menu_input.to_json()),
        "branch_custodian_after_query": EffectiveWorld(branch.runtime).effective("custodian", "lamp").value,
        "branch_events_after_query": len(branch.runtime.execution_records()),
        "scope_fingerprint": scope.fingerprint(),
    }
    print(json.dumps(out, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
