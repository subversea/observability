"""Credential management for mycli tools.

Loads profile-based credentials from:
    ~/.config/mycli/<tool_name>-creds.toml

Structure:
    [default]
    endpoint = "https://example.com"
    username = "admin"
    password = "secret"

    [monitoring]
    endpoint = "https://monitoring.example.com"
    api_key = "..."

Env-var override: MYCLI_<TOOL>_CRED_PROFILE
  e.g. OPENSEARCH_CRED_PROFILE=monitoring

Secrets-manager shim: call _load_from_vault(profile) if enabled.
  Hook point — implement VaultBackend and set VAULT_BACKEND=1 in env.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[import-not-found, no-redef]


CRED_DIR = Path(os.environ.get("MYCLI_CONFIG_DIR", str(Path.home() / ".config" / "mycli")))


def _read_toml(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    with open(path, "rb") as f:
        return tomllib.load(f)  # type: ignore[no-any-return]


def _load_from_vault(profile: str) -> dict[str, Any] | None:
    """Hook for a future secrets manager / vault backend.

    Return a dict of credential keys or None if no backend configured.
    """
    backend = os.environ.get("VAULT_BACKEND")
    if not backend:
        return None
    # TODO: implement VaultBackend interface
    raise NotImplementedError(f"vault backend '{backend}' not yet implemented")


def load_creds(tool_name: str, profile: str | None = None) -> dict[str, Any]:
    """Load credentials for *tool_name* and *profile*.

    Resolution order (later overrides earlier):
    1. Secrets vault (if VAULT_BACKEND is set)
    2. Tool-specific creds file: ~/.config/mycli/<tool_name>-creds.toml
    3. Environment variables: MYCLI_<TOOL>_CRED_<KEY>
       e.g. MYCLI_OPENSEARCH_CRED_USERNAME

    Parameters
    ----------
    tool_name : str
        Lowercase, hyphenated tool identifier (e.g. "opensearch").
    profile : str | None
        Profile name. Defaults to the value of MYCLI_<TOOL>_CRED_PROFILE
        env var, falling back to "default".

    Returns
    -------
    dict[str, Any]
        Credential key-value pairs.
    """
    if profile is None:
        env_profile = os.environ.get(f"MYCLI_{tool_name.upper()}_CRED_PROFILE")
        profile = env_profile or "default"

    # Layer 1: vault
    vault_creds = _load_from_vault(profile)
    if vault_creds is not None:
        return vault_creds

    # Layer 2: creds file
    cred_path = CRED_DIR / f"{tool_name}-creds.toml"
    file_data = _read_toml(cred_path)
    file_creds = file_data.get(profile, {})

    # Layer 3: env var override (key-by-key, highest priority)
    env_prefix = f"MYCLI_{tool_name.upper()}_CRED_"
    env_creds: dict[str, Any] = {}
    for key, value in file_creds.items():
        env_key = f"{env_prefix}{key.upper()}"
        env_val = os.environ.get(env_key)
        if env_val is not None:
            env_creds[key] = env_val

    # Merge: file creds ← env overrides (env wins)
    merged: dict[str, Any] = {}
    merged.update(file_creds)
    merged.update(env_creds)

    return merged


def ensure_creds_file(tool_name: str, profile: str = "default") -> Path:
    """Ensure the creds file exists; create it with a default profile if absent."""
    cred_path = CRED_DIR / f"{tool_name}-creds.toml"
    if not cred_path.exists():
        import tomli_w  # type: ignore[import-not-found]
        CRED_DIR.mkdir(parents=True, exist_ok=True)
        tomli_w.dump({profile: {}}, open(cred_path, "w"))
    return cred_path
