"""快照持久化：显式路径、拒绝写进世界目录与 `.git`、排他创建不覆盖。

持久化必须落在**显式指定的模拟存储位置**：不污染作者的原始卡片、世界目录与 Git 历史。
快照不可变，所以用**排他创建**（`open(..., "x")`）落盘——两个实例同时写同一路径只有一个
成功，后来者拿不到覆盖的机会；写入中途失败时删掉半截文件，不留下会被误认为完整快照的
残留。读写只用 JSON 文本，不使用任何任意对象反序列化机制。
"""
from __future__ import annotations

import json
from pathlib import Path

import store

from .serde import SnapshotError
from .snapshot import Snapshot, SnapshotFormatError


class SnapshotIOError(SnapshotError):
    """快照读写被拒绝或失败。"""


def _refuse_reason(target: Path) -> str | None:
    """目标路径（按解析后的真实路径）落在世界目录或 `.git` 里就拒绝。"""
    for ancestor in (target.parent, *target.parent.parents):
        if ancestor.name == ".git":
            return f"不得把快照写进 Git 目录：{ancestor}"
        try:
            if store.looks_like_world(ancestor):
                return f"不得把快照写进世界目录：{ancestor}"
        except OSError:
            continue
    return None


def save_snapshot(snapshot: Snapshot, path) -> Path:
    """把快照写到显式路径；拒绝世界目录、`.git`、已存在的目标与目录。"""
    target = Path(path)
    resolved = target.resolve()
    if resolved.is_dir():
        raise SnapshotIOError(f"目标是目录，不能写快照：{target}")
    reason = _refuse_reason(resolved)
    if reason:
        raise SnapshotIOError(reason)
    text = json.dumps(snapshot.document(), ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    created = False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "x", encoding="utf-8") as handle:
            created = True
            handle.write(text)
    except FileExistsError as e:
        raise SnapshotIOError(f"目标已存在，快照不可覆盖：{target}") from e
    except OSError as e:
        # 只清理**本次调用创建**的文件：没创建过就不许删别人的
        if created:
            try:
                target.unlink()
            except OSError:
                pass
        raise SnapshotIOError(f"写快照失败：{e}") from e
    return target


def load_snapshot(path) -> Snapshot:
    """从显式路径读快照；坏文件、未知版本、缺字段、完整性不符都明确拒绝。"""
    target = Path(path)
    try:
        text = target.read_text(encoding="utf-8")
    except OSError as e:
        raise SnapshotIOError(f"读快照失败：{e}") from e
    try:
        document = json.loads(text)
    except json.JSONDecodeError as e:
        raise SnapshotFormatError(f"快照文件不是合法 JSON：{e}") from e
    return Snapshot.from_document(document)
