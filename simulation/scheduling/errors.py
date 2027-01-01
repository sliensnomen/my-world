"""simulation/scheduling 异常类别（只承载调度层错误，不改写底层旧层异常语义）。"""


class SchedulingError(Exception):
    """PR10 调度层基础异常。"""


class SchedulingInputError(SchedulingError):
    """非法配置、外部输入、时间、预算、重复 ID 异内容或封闭批次追写。"""


class SchedulingStateError(SchedulingError):
    """分支未锚定/非活跃、重复接管、旧驱动引用失效、旁路状态偏离或半轮导出。"""


class SchedulingCheckpointError(SchedulingStateError):
    """调度配套检查点格式、摘要、谱系、消费前缀或配置语义校验失败。"""


class SchedulingInternalError(SchedulingError):
    """调度内部不变量被破坏（带上下文显式暴露，不当作世界内行动失败）。"""


__all__ = [
    "SchedulingError", "SchedulingInputError", "SchedulingStateError",
    "SchedulingCheckpointError", "SchedulingInternalError",
]
