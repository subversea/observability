"""TOML-based config loading for mycli tools.

Each tool gets its own config file under ~/.config/mycli/<tool_name>.toml.
A shared defaults file (~/.config/mycli/default.toml) can hold tool-agnostic
settings that act as a fallback when a tool-specific file is absent.

Supports overriding config file path via --config or MYCLI_CONFIG env var.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:
    # Python < 3.11
    import tomli as tomllib  # type: ignore[import-not-found, no-redef]


def _config_dir() -> Path:
    """Return the config directory, resolved at call time."""
    return Path(os.environ.get("MYCLI_CONFIG_DIR", str(Path.home() / ".config" / "mycli")))


def _global_config_path() -> Path | None:
    """Return global config override path, resolved at call time."""
    env_path = os.environ.get("MYCLI_CONFIG")
    return Path(env_path) if env_path else None


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with open(path, "rb") as f:
        return tomllib.load(f)  # type: ignore[no-any-return]


def load_config(tool_name: str, override_path: str | None = None) -> dict[str, Any]:
    """Load and merge config for *tool_name*.

    Resolution order (later overrides earlier):
    1. Global env override (MYCLI_CONFIG)
    2. Command-line --config override
    3. Tool-specific file: ~/.config/mycli/<tool_name>.toml
    4. Shared defaults: ~/.config/mycli/default.toml

    Returns a flat dict of all resolved settings.
    """
    if override_path:
        return _read_toml(Path(override_path))

    result: dict[str, Any] = {}

    # Layer 4: shared defaults
    result.update(_read_toml(_config_dir() / "default.toml"))

    # Layer 3: tool-specific
    tool_path = _config_dir() / f"{tool_name}.toml"
    result.update(_read_toml(tool_path))

    # Layer 1: global env override (highest priority)
    gp = _global_config_path()
    if gp and gp.exists():
        result.update(_read_toml(gp))

    return result


def save_config(tool_name: str, data: dict[str, Any]) -> None:
    """Write *data* to the tool-specific config file."""
    import tomli_w

    _config_dir().mkdir(parents=True, exist_ok=True)
    path = _config_dir() / f"{tool_name}.toml"
    with open(path, "w") as f:
        f.write(tomli_w.dumps(data))
