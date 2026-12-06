"""仓库宪章的窄解析：只读治理程序里显式声明的快速通道授权。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

GOVERNANCE_HEADING = "## 治理程序"
FAST_LANE_LINE = "- fast-lane: true"


@dataclass(frozen=True)
class GovernancePolicy:
    allow_fast_lane: bool = False


def load_governance_policy(root: Path) -> GovernancePolicy:
    """只认 `## 治理程序` 下逐字一致的 `- fast-lane: true`。

    注释行、`false`、其它章节里的相似行都不放行——授权必须是仓库里可评审的一行文本，
    不能是卡片自己声明的属性。
    """
    path = Path(root) / "CONSTITUTION.md"
    if not path.is_file():
        return GovernancePolicy()
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return GovernancePolicy()
    allowed = False
    in_governance = False
    for line in text.splitlines():
        if line.startswith("## "):
            in_governance = line.strip() == GOVERNANCE_HEADING
        elif in_governance and line.strip() == FAST_LANE_LINE:
            allowed = True
    return GovernancePolicy(allow_fast_lane=allowed)
