"""统一世界的只读投影：关系图、时间线与 Git 反事实分支。"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from judges.cl.structure import _is_finite_number

from unified.config import MANIFEST_NAME
from unified.model import WorldViews

MOMENT_FIELDS = ("at", "text", "affects", "source")
SHIFT_FIELDS = ("begin", "end", "change", "before", "after", "source")


def graph_data(views: WorldViews) -> dict:
    world = views.class_world
    return {
        "nodes": [
            {"id": entry.id, "title": entry.meta.get("title") or entry.id,
             "type": entry.meta.get("type")}
            for entry in world.index.values()
        ],
        "edges": [
            {"src": src, "rel": edge.rel, "dst": edge.target,
             "attrs": edge.attrs}
            for src, edge, _relation in world.edges
            if edge.target in world.index
        ],
    }


def timeline_data(views: WorldViews) -> dict:
    world = views.class_world
    moments, shifts = [], []
    for entry in world.index.values():
        type_ = entry.meta.get("type")
        if type_ == "moment" and _is_finite_number(entry.meta.get("at")):
            moments.append({
                "id": entry.id,
                **{field: entry.meta.get(field) for field in MOMENT_FIELDS},
            })
        elif (type_ == "shift"
              and _is_finite_number(entry.meta.get("begin"))
              and _is_finite_number(entry.meta.get("end"))):
            shifts.append({
                "id": entry.id,
                **{field: entry.meta.get(field) for field in SHIFT_FIELDS},
            })
    moments.sort(key=lambda item: (item["at"], item["id"]))
    shifts.sort(key=lambda item: (item["begin"], item["id"]))
    return {"moments": moments, "shifts": shifts}


def fork_world(root: Path, name: str) -> int:
    root = Path(root)
    if not (root / MANIFEST_NAME).is_file():
        print(f"error: {root} 不是统一世界仓库（缺 {MANIFEST_NAME}）", file=sys.stderr)
        return 2
    if not (root / ".git").is_dir():
        print(f"error: {root} 不是 Git 仓库——反事实推演依赖 Git 分支", file=sys.stderr)
        return 2
    head = subprocess.run(["git", "rev-parse", "--verify", "--quiet", "HEAD"],
                          cwd=root, capture_output=True)
    if head.returncode != 0:
        print("error: 世界仓库还没有任何提交（HEAD 为空）——先 git add . && git commit，"
              "再开反事实分支", file=sys.stderr)
        return 2
    exists = subprocess.run(
        ["git", "rev-parse", "--verify", "--quiet", f"refs/heads/{name}"],
        cwd=root, capture_output=True)
    if exists.returncode == 0:
        print(f"error: 分支 {name} 已存在", file=sys.stderr)
        return 1
    branch = subprocess.run(["git", "branch", "--", name], cwd=root,
                            capture_output=True, text=True)
    if branch.returncode != 0:
        print(f"error: git branch 失败：{branch.stderr.strip()}", file=sys.stderr)
        return 2
    print(f"已从当前世界开出反事实分支：{name}")
    print("下一步：在该分支里改设定；时间线里用一条 shift 记下分歧点。")
    return 0
