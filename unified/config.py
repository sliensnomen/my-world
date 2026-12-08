"""统一世界配置：manifest 解析、profile 识别、规则开关验证。

本模块是新入口（unified）的配置层；旧 CLI / registry / 协议版本不依赖它，
因此这里对 manifest 的严格校验不会改动旧行为。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, Mapping

import yaml

from store.layout import looks_like_world

Profile = Literal["legacy-ca", "legacy-class", "unified"]

REQUIRED_PACKS = ("core-ca", "core-cl", "pe")
ALLOWED_PACKS = set(REQUIRED_PACKS) | {"econ"}
ALLOWED_KEYS = frozenset({"model", "layout", "packs", "name", "rules", "aliases"})
MANIFEST_NAME = "world.yaml"


@dataclass(frozen=True)
class WorldConfig:
    model: str
    layout: str
    packs: tuple[str, ...]
    name: str = ""
    rules: Mapping[str, object] = field(default_factory=dict)
    aliases: Path = Path("entities.yaml")


class ConfigError(ValueError):
    pass


def load_world_config(root: Path) -> WorldConfig:
    """读取并严格校验 world.yaml，返回 WorldConfig。"""
    path = root / MANIFEST_NAME
    if not path.is_file():
        raise ConfigError(f"找不到 manifest: {path.relative_to(root)}")

    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"无法解析 {MANIFEST_NAME}: {exc}") from exc

    if not isinstance(raw, dict):
        raise ConfigError(f"{MANIFEST_NAME} 必须是一个 YAML 映射（mapping）")

    extra = set(raw.keys()) - ALLOWED_KEYS
    if extra:
        raise ConfigError(f"{MANIFEST_NAME} 包含未知键: {sorted(extra)}")

    model = raw.get("model")
    if model != "unified":
        raise ConfigError(f"model 必须是 'unified'，当前为 {model!r}")

    layout = raw.get("layout")
    if layout != "entries":
        raise ConfigError(f"layout 必须是 'entries'，当前为 {layout!r}")

    packs_raw = raw.get("packs", [])
    if not isinstance(packs_raw, list):
        raise ConfigError(f"packs 必须是列表，当前为 {type(packs_raw).__name__}")
    if len(packs_raw) != len(set(packs_raw)):
        raise ConfigError(f"packs 包含重复项: {packs_raw!r}")
    unknown = set(packs_raw) - ALLOWED_PACKS
    if unknown:
        raise ConfigError(
            f"packs 包含未知包: {sorted(unknown)}（只允许 {sorted(ALLOWED_PACKS)}）"
        )
    missing = set(REQUIRED_PACKS) - set(packs_raw)
    if missing:
        raise ConfigError(f"packs 缺少必需包: {sorted(missing)}")
    packs = tuple(str(p) for p in packs_raw)

    name = raw.get("name", "")
    if not isinstance(name, str):
        raise ConfigError(f"name 必须是字符串，当前为 {type(name).__name__}")

    rules = raw.get("rules", {})
    if not isinstance(rules, dict):
        raise ConfigError(f"rules 必须是映射，当前为 {type(rules).__name__}")

    aliases = _parse_aliases(root, raw.get("aliases", "entities.yaml"))

    return WorldConfig(
        model=model,
        layout=layout,
        packs=packs,
        name=name,
        rules=rules,
        aliases=aliases,
    )


def _parse_aliases(root: Path, value: object) -> Path:
    if not isinstance(value, str):
        raise ConfigError(f"aliases 必须是字符串路径，当前为 {type(value).__name__}")
    aliases = Path(value)
    if aliases.is_absolute():
        raise ConfigError(f"aliases 必须是根内相对路径，当前为 {value!r}")
    try:
        resolved = (root / aliases).resolve()
        resolved.relative_to(root.resolve())
    except ValueError as exc:
        raise ConfigError(f"aliases 必须位于世界根内，当前为 {value!r}") from exc
    return aliases


def require_unified_config(root: Path) -> WorldConfig:
    """如果 world.yaml 不存在则抛 ConfigError，否则返回 WorldConfig。"""
    if not (root / MANIFEST_NAME).is_file():
        raise ConfigError(f"缺少统一配置 manifest: {MANIFEST_NAME}")
    return load_world_config(root)


def detect_profile(root: Path) -> Profile:
    """识别世界属于哪种 profile。

    - 存在合法 world.yaml → unified
    - 无 manifest 且仅含 entries/canon/sandbox/archive 或根级卡片 → legacy-ca
    - 无 manifest 且仅含 codex/ → legacy-class
    - 无 manifest 但 entries/codex 双源并存 → ConfigError
    - 其他情况 → ConfigError（保守识别，不误判）
    """
    if (root / MANIFEST_NAME).is_file():
        cfg = load_world_config(root)
        return "unified"

    has_ca = looks_like_world(root)
    has_class = (root / "codex").is_dir() and (root / "classlint.yaml").is_file()

    if has_ca and has_class:
        raise ConfigError(
            "entries/codex 双源并存且缺少 world.yaml，无法判断使用哪种 profile"
        )
    if has_ca:
        return "legacy-ca"
    if has_class:
        return "legacy-class"

    # 单独出现 codex/ 但缺少 classlint.yaml，不足以判定为 legacy-class
    if (root / "codex").is_dir() and not (root / "classlint.yaml").is_file():
        raise ConfigError("codex/ 存在但缺少 classlint.yaml，无法判定为 legacy-class")

    raise ConfigError(f"无法识别 {root} 的 profile：缺少 manifest 且布局不明")


def disabled_rules(config: WorldConfig, registered_pe_ids: set[str]) -> set[str]:
    """返回被关闭的 PE 规则集合，并校验规则 id 与取值合法。

    只接受已注册 PE id 与精确 'off' / False；其他 id 或其他值一律抛 ConfigError。
    """
    out: set[str] = set()
    for rule_id, value in config.rules.items():
        if rule_id not in registered_pe_ids:
            raise ConfigError(f"未注册的规则 id: {rule_id}")
        if value is False or value == "off":
            out.add(rule_id)
        else:
            raise ConfigError(f"规则 {rule_id} 的非法值: {value!r}（只接受精确 'off' 或 False）")
    return out
