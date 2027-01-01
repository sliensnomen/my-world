"""规则实现身份判定与可哈希签名的公共纯函数（供 PR06 与 PR07 共用，零内部依赖）。"""

from __future__ import annotations


def fn_obj(func):
    return getattr(func, "__func__", func)


def same_rule_impl(a, b) -> bool:
    """同一类、同 ID/版本/事件类型且前置/输入/效果函数及读写轴一致。

    同一规则类的新实例判为同一实现；不同类或覆盖方法的子类判为不同实现。
    """
    return (a.rule_id == b.rule_id and a.version == b.version and a.event_type == b.event_type
            and type(a) is type(b)
            and fn_obj(a.preconditions) is fn_obj(b.preconditions)
            and fn_obj(a.check_inputs) is fn_obj(b.check_inputs)
            and fn_obj(a.effects) is fn_obj(b.effects)
            and tuple(a.read_axes) == tuple(b.read_axes)
            and tuple(a.write_axes) == tuple(b.write_axes))


def rule_impl_signature(rule) -> tuple:
    """与 same_rule_impl 逐字段对应的可哈希缓存键（签名相等当且仅当 same_rule_impl 为真）。"""
    return (rule.rule_id, rule.version, rule.event_type, type(rule),
            fn_obj(rule.preconditions), fn_obj(rule.check_inputs), fn_obj(rule.effects),
            tuple(rule.read_axes), tuple(rule.write_axes))
