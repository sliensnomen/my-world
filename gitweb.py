"""网页的 Git 读/写服务：分支、状态、历史、diff、提交。

这里只做「作者每天要做的四件事」：看状态、看历史、提交、开/切分支。
不做 push、不碰 remote、不解决冲突；评审仍走 forge 的 PR。

安全边界：
- 不经过 shell，固定 argv，一律 `git -C <世界根>`；
- 分支名用 `git check-ref-format --branch` 再核一遍；
- 提交路径必须落在世界根内，拒绝 `..` 和以 `-` 开头的参数；
- 切分支前要求工作区干净，不自动 stash，避免把作者未提交的东西藏起来。
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path


class GitError(Exception):
    """可以原样回给前端的 Git 错误；status 是建议的 HTTP 状态码。"""

    def __init__(self, message: str, code: str = "git_error", status: int = 409):
        super().__init__(message)
        self.code = code
        self.status = status


def _env() -> dict:
    env = os.environ.copy()
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["LC_ALL"] = "C"
    return env


def _run(root: Path, args: list[str], *, timeout: int = 20) -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=_env(), check=False,
        )
    except FileNotFoundError as exc:
        raise GitError("没装 git，网页的版本管理用不了", "git_unavailable", 503) from exc
    except subprocess.TimeoutExpired as exc:
        raise GitError("git 执行超时", "git_timeout", 504) from exc
    except OSError as exc:
        raise GitError(f"git 执行失败：{exc}", "git_os_error", 500) from exc
    if proc.returncode != 0:
        msg = (proc.stderr or proc.stdout or f"git 退出 {proc.returncode}").strip()
        raise GitError(msg or "git 执行失败", "git_error", 409)
    return proc.stdout


def _try(root: Path, args: list[str]) -> str | None:
    try:
        return _run(root, args)
    except GitError:
        return None


def repo_root(root: Path) -> Path | None:
    """世界根自己就是 Git 工作区时才返回；世界只是父仓库的子目录时不算。"""
    try:
        top = _run(root, ["rev-parse", "--show-toplevel"]).strip()
    except GitError:
        return None
    if not top:
        return None
    try:
        return Path(top).resolve()
    except OSError:
        return None


def is_repo(root: Path) -> bool:
    top = repo_root(root)
    return top is not None and top == root.resolve()


def _branch(root: Path) -> str | None:
    out = _try(root, ["symbolic-ref", "--quiet", "--short", "HEAD"])
    return out.strip() if out else None


def _head(root: Path) -> str | None:
    out = _try(root, ["rev-parse", "--short", "HEAD"])
    return out.strip() if out else None


def _ahead_behind(root: Path) -> tuple[int, int]:
    out = _try(root, ["rev-list", "--left-right", "--count", "HEAD...@{upstream}"])
    if not out:
        return 0, 0
    parts = out.split()
    if len(parts) != 2:
        return 0, 0
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return 0, 0


def _parse_status(text: str) -> list[dict]:
    """解析 `git status --porcelain=v1 -z`。

    普通记录是 `XY path`；重命名/复制是 `XY old\\0new`，next 记录是新的路径。
    """
    out: list[dict] = []
    parts = text.split("\0")
    i = 0
    while i < len(parts):
        rec = parts[i]
        i += 1
        if not rec:
            continue
        if len(rec) < 3:
            continue
        xy, path = rec[:2], rec[3:]
        orig = None
        if xy[0] in "RC" or xy[1] in "RC":
            # porcelain v1 -z 是 `XY new\0old`：rec 里是新路径，下一段是旧路径。
            if i < len(parts):
                orig = parts[i]
                i += 1
        staged = xy[0] not in " ?!"
        unstaged = xy[1] not in " ?!"
        untracked = xy == "??"
        out.append({
            "path": path,
            "orig_path": orig,
            "status": xy,
            "staged": staged,
            "unstaged": unstaged,
            "untracked": untracked,
        })
    out.sort(key=lambda item: item["path"])
    return out


def status(root: Path) -> dict:
    if not is_repo(root):
        return {
            "repo": False, "branch": None, "head": None, "detached": False,
            "dirty": False, "dirty_count": 0, "changes": [],
            "ahead": 0, "behind": 0,
            "hint": "这个世界还不是 Git 仓库；先在终端 git init 并提交一次",
        }
    branch = _branch(root)
    head = _head(root)
    raw = _run(root, ["status", "--porcelain=v1", "-z", "--untracked-files=all"])
    changes = _parse_status(raw)
    ahead, behind = _ahead_behind(root)
    return {
        "repo": True,
        "branch": branch,
        "head": head,
        "detached": branch is None and head is not None,
        "dirty": bool(changes),
        "dirty_count": len(changes),
        "changes": changes,
        "ahead": ahead,
        "behind": behind,
    }


def log(root: Path, limit: int = 30) -> dict:
    if not is_repo(root):
        return {"repo": False, "commits": []}
    if status(root)["head"] is None:
        return {"repo": True, "commits": []}
    limit = max(1, min(int(limit), 200))
    fmt = "%H%x1f%h%x1f%an%x1f%aI%x1f%s%x1f%D"
    raw = _run(root, ["log", f"-n{limit}", "--date=iso-strict", f"--format={fmt}"])
    commits = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        parts = line.split("\x1f")
        if len(parts) < 6:
            continue
        commits.append({
            "hash": parts[0], "short": parts[1], "author": parts[2],
            "date": parts[3], "subject": parts[4], "refs": parts[5].strip(),
        })
    return {"repo": True, "commits": commits}


def branches(root: Path) -> dict:
    if not is_repo(root):
        return {"repo": False, "current": None, "branches": []}
    current = _branch(root)
    raw = _run(root, ["for-each-ref", "--format=%(refname:short)%09%(objectname:short)",
                      "refs/heads"])
    out = []
    for line in raw.splitlines():
        if not line.strip():
            continue
        name, _, short = line.partition("\t")
        out.append({"name": name, "head": short, "current": name == current})
    out.sort(key=lambda item: (not item["current"], item["name"]))
    return {"repo": True, "current": current, "branches": out}


def _validate_relpath(root: Path, path: object) -> str:
    if not isinstance(path, str) or not path or "\x00" in path:
        raise GitError("路径不合法", "bad_path", 400)
    if path.startswith("-") or path.startswith("/"):
        raise GitError(f"路径不合法：{path}", "bad_path", 400)
    pure = Path(path)
    if any(part in ("", ".", "..", ".git") for part in pure.parts):
        raise GitError(f"路径不合法：{path}", "bad_path", 400)
    try:
        target = (root / pure).resolve()
        root_resolved = root.resolve()
        target.relative_to(root_resolved)
    except (OSError, ValueError) as exc:
        raise GitError(f"路径跑出世界目录：{path}", "bad_path", 400) from exc
    return path


def _validate_branch(root: Path, name: object) -> str:
    if not isinstance(name, str) or not name:
        raise GitError("分支名不能为空", "bad_branch", 400)
    if len(name) > 100 or name.startswith("-") or "\\" in name or " " in name:
        raise GitError(f"分支名不合法：{name}", "bad_branch", 400)
    if ".." in name or "@{" in name or name.endswith("/") or name.endswith(".lock"):
        raise GitError(f"分支名不合法：{name}", "bad_branch", 400)
    try:
        _run(root, ["check-ref-format", "--branch", name])
    except GitError as exc:
        raise GitError(f"分支名不合法：{name}", "bad_branch", 400) from exc
    return name


def _require_repo(root: Path) -> None:
    if not is_repo(root):
        raise GitError("这个世界不是 Git 仓库；先在终端 git init 并提交一次",
                       "not_a_repo", 409)


def _require_clean(root: Path, why: str) -> None:
    st = status(root)
    if st["dirty"]:
        raise GitError(f"工作区有 {st['dirty_count']} 处未提交改动；先提交或丢弃，再{why}",
                       "working_tree_dirty", 409)


def diff(root: Path, commit: str | None = None, path: str | None = None) -> dict:
    _require_repo(root)
    args = []
    if commit:
        if not re.fullmatch(r"(?:HEAD|[0-9a-fA-F]{4,40})", commit):
            raise GitError("提交号不合法", "bad_commit", 400)
        try:
            _run(root, ["cat-file", "-e", f"{commit}^{{commit}}"])
        except GitError as exc:
            raise GitError(f"找不到提交 {commit}", "unknown_commit", 404) from exc
        args += ["show", "--no-color", "--no-ext-diff",
                 "--format=fuller", "--stat", "--patch", commit]
    else:
        if _head(root) is None:
            raise GitError("还没有提交，没有可比较的历史", "no_commits", 409)
        args += ["diff", "--no-color", "--no-ext-diff", "HEAD"]
    if path:
        rel = _validate_relpath(root, path)
        args += ["--", rel]
    raw = _run(root, args, timeout=30)
    truncated = len(raw) > 200_000
    if truncated:
        raw = raw[:200_000] + "\n…（diff 太长，已截断）\n"
    return {"repo": True, "commit": commit, "path": path, "diff": raw,
            "truncated": truncated}


def commit(root: Path, message: object, paths: object = None) -> dict:
    _require_repo(root)
    if not isinstance(message, str) or not message.strip():
        raise GitError("提交说明不能为空", "message_required", 400)
    if len(message) > 500:
        raise GitError("提交说明不能超过 500 字", "message_too_long", 400)
    selected: list[str] | None
    if paths is None:
        selected = None
    elif isinstance(paths, list) and paths:
        selected = [_validate_relpath(root, p) for p in paths]
    else:
        raise GitError("至少选择一个要提交的文件", "no_paths", 400)

    st = status(root)
    if not st["changes"]:
        raise GitError("没有可提交的改动", "nothing_to_commit", 409)

    if selected is None:
        _run(root, ["add", "-A"])
        _run(root, ["commit", "-m", message.strip()])
    else:
        _run(root, ["add", "-A", "--", *selected])
        _run(root, ["commit", "-m", message.strip(), "--", *selected])

    head = _run(root, ["rev-parse", "HEAD"]).strip()
    short = _run(root, ["rev-parse", "--short", "HEAD"]).strip()
    return {"ok": True, "commit": {"hash": head, "short": short,
                                   "subject": message.strip()},
            "status": status(root)}


def create_branch(root: Path, name: object, checkout: bool = True) -> dict:
    _require_repo(root)
    branch = _validate_branch(root, name)
    if not checkout:
        raise GitError("第一版只支持建分支并切过去", "unsupported", 400)
    _require_clean(root, "建分支")
    exists = _try(root, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"])
    if exists is not None:
        raise GitError(f"分支已存在：{branch}", "branch_exists", 409)
    _run(root, ["checkout", "-b", branch])
    return {"ok": True, "branch": branch, "status": status(root)}


def checkout(root: Path, name: object) -> dict:
    _require_repo(root)
    branch = _validate_branch(root, name)
    if status(root)["branch"] == branch:
        return {"ok": True, "branch": branch, "status": status(root)}
    _require_clean(root, "切分支")
    if _try(root, ["show-ref", "--verify", "--quiet", f"refs/heads/{branch}"]) is None:
        raise GitError(f"没有这个分支：{branch}", "branch_not_found", 404)
    _run(root, ["checkout", branch])
    return {"ok": True, "branch": branch, "status": status(root)}
