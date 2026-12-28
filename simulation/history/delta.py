"""通用增量检查点依赖链：展开、完整性绑定、深度限制与物化。"""
from __future__ import annotations

import copy
import json
from dataclasses import dataclass

from simulation.runtime.identity import content_fingerprint
from simulation.runtime.serde import canonical_json

from .errors import (CheckpointCycleError, CheckpointDepthError, CheckpointError,
                     CheckpointMismatchError, DuplicateCheckpointError,
                     MissingCheckpointError)
from .identity import CheckpointId, as_checkpoint_id, new_checkpoint_id


@dataclass(frozen=True)
class DeltaCheckpoint:
    checkpoint_id: CheckpointId
    parent_checkpoint_id: str | None
    parent_digest: str | None
    operations_text: str
    digest: str

    @classmethod
    def create(cls, checkpoint_id, *, parent=None, parent_id=None, parent_digest=None,
               operations=()) -> "DeltaCheckpoint":
        identity = as_checkpoint_id(checkpoint_id)
        if parent is not None:
            parent_id = str(parent.checkpoint_id)
            parent_digest = parent.digest
        if (parent_id is None) != (parent_digest is None):
            raise CheckpointMismatchError("父检查点 ID 与父内容摘要必须同时提供")
        if parent_id is not None:
            CheckpointId(parent_id)
        operations_text = canonical_json(list(operations))
        body = {"parent_checkpoint_id": parent_id, "parent_digest": parent_digest,
                "operations": json.loads(operations_text)}
        return cls(identity, parent_id, parent_digest, operations_text,
                   content_fingerprint(canonical_json(body)))

    @property
    def operations(self):
        return json.loads(self.operations_text)

    def document(self) -> dict:
        return {"checkpoint_id": str(self.checkpoint_id),
                "parent_checkpoint_id": self.parent_checkpoint_id,
                "parent_digest": self.parent_digest, "operations": self.operations,
                "digest": self.digest}

    @classmethod
    def from_document(cls, document) -> "DeltaCheckpoint":
        result = cls.create(document["checkpoint_id"], parent_id=document["parent_checkpoint_id"],
                            parent_digest=document["parent_digest"],
                            operations=document["operations"])
        if result.digest != document["digest"]:
            raise CheckpointMismatchError("增量检查点内容摘要不符")
        return result


def _apply(document, operation):
    if not isinstance(operation, dict) or operation.get("op") not in ("set", "delete", "replace"):
        raise CheckpointError(f"未知增量操作：{operation!r}")
    path = operation.get("path")
    if not isinstance(path, list) or any(not isinstance(key, str) or not key for key in path):
        raise CheckpointError("增量操作 path 必须是非空字符串数组")
    if operation["op"] == "replace":
        if path:
            raise CheckpointError("replace 只支持空 path")
        return copy.deepcopy(operation.get("value"))
    if not path:
        raise CheckpointError("set/delete 的 path 不能为空")
    if not isinstance(document, dict):
        raise CheckpointError("set/delete 的父载荷必须是对象")
    result = copy.deepcopy(document)
    cursor = result
    for key in path[:-1]:
        value = cursor.get(key)
        if value is None:
            value = {}
            cursor[key] = value
        if not isinstance(value, dict):
            raise CheckpointError("增量路径穿过非对象值")
        cursor = value
    if operation["op"] == "set":
        cursor[path[-1]] = copy.deepcopy(operation.get("value"))
    else:
        cursor.pop(path[-1], None)
    return result


class CheckpointStore:
    def __init__(self, *, max_depth=64):
        if isinstance(max_depth, bool) or not isinstance(max_depth, int) or max_depth < 1:
            raise CheckpointDepthError("max_depth 必须是正整数")
        self.max_depth = max_depth
        self._items: dict[str, DeltaCheckpoint] = {}

    def register(self, checkpoint: DeltaCheckpoint) -> DeltaCheckpoint:
        if not isinstance(checkpoint, DeltaCheckpoint):
            raise CheckpointError("CheckpointStore 只接受 DeltaCheckpoint")
        key = str(checkpoint.checkpoint_id)
        if key in self._items:
            raise DuplicateCheckpointError(f"检查点身份重复：{key}")
        expected = DeltaCheckpoint.from_document(checkpoint.document())
        self._items[key] = expected
        return expected

    def _chain(self, checkpoint_id) -> list[DeltaCheckpoint]:
        key = str(as_checkpoint_id(checkpoint_id))
        chain = []
        seen = set()
        while True:
            if key in seen:
                raise CheckpointCycleError(f"检查点依赖成环：{key}")
            seen.add(key)
            if len(chain) > self.max_depth:
                raise CheckpointDepthError(f"检查点依赖深度超过 {self.max_depth}")
            try:
                item = self._items[key]
            except KeyError as e:
                raise MissingCheckpointError(f"检查点不存在：{key}") from e
            chain.append(item)
            if item.parent_checkpoint_id is None:
                break
            key = item.parent_checkpoint_id
        if len(chain) - 1 > self.max_depth:
            raise CheckpointDepthError(f"检查点依赖深度超过 {self.max_depth}")
        chain.reverse()
        for parent, child in zip(chain, chain[1:]):
            if child.parent_digest != parent.digest:
                raise CheckpointMismatchError(
                    f"检查点 {child.checkpoint_id} 绑定的父内容摘要与 {parent.checkpoint_id} 不符")
        return chain

    def resolve(self, checkpoint_id):
        chain = self._chain(checkpoint_id)
        document = {}
        try:
            for item in chain:
                for operation in item.operations:
                    document = _apply(document, operation)
        except CheckpointError:
            raise
        except Exception as e:
            raise CheckpointError(f"检查点展开失败：{e}") from e
        return document

    def materialize(self, source_checkpoint_id, *, checkpoint_id=None) -> DeltaCheckpoint:
        payload = self.resolve(source_checkpoint_id)
        return DeltaCheckpoint.create(
            new_checkpoint_id() if checkpoint_id is None else checkpoint_id,
            operations=({"op": "replace", "path": [], "value": payload},))
