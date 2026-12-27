"""已知时间上界：初始世界时间线上最大的 `when_sort`。

**约定（后续事件系统必须遵守）**：这个上界只表示**已加载的有序历史**的最大时间——作者预设的
未来事件、尚未执行的计划与候选历史都不得参与计算。没有可定序事件时返回 `None`（未知不转成零）。
"""
from __future__ import annotations

from simulation.evidence import Ordering
from simulation.world import WorldState


def known_horizon(state: WorldState):
    times = [entry.when_sort for entry in state.timeline
             if entry.ordering is Ordering.WHEN_SORT and entry.when_sort is not None]
    return max(times) if times else None
