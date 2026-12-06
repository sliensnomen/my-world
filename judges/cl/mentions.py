"""classlint 正文别名注册与确定性 mentions 报告。"""
from __future__ import annotations

from pathlib import Path

import yaml

from store import ID_RE

from .model import ConfigError, Entry


def load_entity_aliases(root: Path, index: dict[str, Entry],
                        aliases_path: Path | None = None) -> dict[str, str]:
    path = aliases_path if aliases_path is not None else root / "codex" / "entities.yaml"
    if not path.is_file():
        return {}
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"{path} 解析失败: {exc}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path} 顶层必须是映射")
    entities = data.get("entities", {})
    if entities is None:
        entities = {}
    if not isinstance(entities, dict):
        raise ConfigError(f"{path} 的 entities 必须是映射")
    aliases: dict[str, str] = {}
    for stable_id, record in entities.items():
        if not isinstance(stable_id, str) or not ID_RE.match(stable_id):
            raise ConfigError(f"{path} 的稳定 id 非法: {stable_id!r}")
        if stable_id not in index:
            raise ConfigError(f"{path} 的稳定 id `{stable_id}` 没有对应条目卡")
        if not isinstance(record, dict):
            raise ConfigError(f"{path} 的 `{stable_id}` 记录必须是映射")
        raw = record.get("aliases", [])
        if not isinstance(raw, list):
            raise ConfigError(f"{path} 的 `{stable_id}.aliases` 必须是列表")
        for alias in raw:
            if not isinstance(alias, str) or not alias.strip():
                raise ConfigError(f"{path} 的 `{stable_id}.aliases` 含空或非字符串别名: {alias!r}")
            if alias in aliases:
                raise ConfigError(f"{path} 的别名 `{alias}` 重复注册")
            aliases[alias] = stable_id
    return aliases


def body_mentions(body: str, aliases: dict[str, str]) -> list[dict]:
    if not aliases or not body:
        return []

    def ascii_word(char: str) -> bool:
        return char.isascii() and (char.isalnum() or char == "_")

    def boundary(char: str) -> bool:
        return ascii_word(char) or char == "-"

    ordered_aliases = sorted(aliases, key=lambda value: (-len(value), value))
    counts: dict[tuple[str, str], int] = {}
    first: dict[tuple[str, str], int] = {}
    position = 0
    while position < len(body):
        for alias in ordered_aliases:
            if not body.startswith(alias, position):
                continue
            end = position + len(alias)
            if ascii_word(alias[0]) and position > 0 and boundary(body[position - 1]):
                continue
            if ascii_word(alias[-1]) and end < len(body) and boundary(body[end]):
                continue
            key = (aliases[alias], alias)
            counts[key] = counts.get(key, 0) + 1
            first.setdefault(key, position)
            position = end
            break
        else:
            position += 1
    ordered = sorted(counts, key=lambda key: (first[key], key[0], key[1]))
    return [{"entity": entity, "alias": alias, "count": counts[(entity, alias)]}
            for entity, alias in ordered]
