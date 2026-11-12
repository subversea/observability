"""Tests for config loading."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mycli.common.config import load_config


def test_load_config_nonexistent(tmp_path, monkeypatch):
    """Load config when no files exist returns empty dict."""
    monkeypatch.setenv("MYCLI_CONFIG_DIR", str(tmp_path))
    # Clear any global config override
    import mycli.common.config as config_mod
    config_mod.GLOBAL_CONFIG_PATH = None

    result = load_config("nonexistent")
    assert result == {}


def test_load_config_defaults_file(tmp_path, monkeypatch):
    """Shared defaults file is loaded when tool-specific absent."""
    monkeypatch.setenv("MYCLI_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MYCLI_CONFIG", raising=False)
    # Reimport to pick up the monkeypatched env var
    import importlib
    import mycli.common.config as config_mod
    importlib.reload(config_mod)

    defaults = tmp_path / "default.toml"
    defaults.write_text('threads = 2\nformat = "csv"\n')

    result = config_mod.load_config("mytool")
    assert result == {"threads": 2, "format": "csv"}


def test_load_config_tool_overrides_defaults(tmp_path, monkeypatch):
    """Tool-specific file overrides shared defaults."""
    monkeypatch.setenv("MYCLI_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("MYCLI_CONFIG", raising=False)
    import importlib
    import mycli.common.config as config_mod
    importlib.reload(config_mod)

    defaults = tmp_path / "default.toml"
    defaults.write_text('threads = 2\nformat = "csv"\n')

    tool_conf = tmp_path / "mytool.toml"
    tool_conf.write_text('threads = 8\n')

    result = config_mod.load_config("mytool")
    assert result == {"threads": 8, "format": "csv"}


def test_load_config_override_path_wins(tmp_path, monkeypatch):
    """Explicit --config path overrides everything."""
    monkeypatch.setenv("MYCLI_CONFIG_DIR", str(tmp_path))
    import mycli.common.config as config_mod
    config_mod.GLOBAL_CONFIG_PATH = None

    override = tmp_path / "override.toml"
    override.write_text('threads = 16\nformat = "json"\n')

    result = load_config("mytool", override_path=str(override))
    assert result == {"threads": 16, "format": "json"}
