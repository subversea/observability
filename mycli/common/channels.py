"""Agnostic notification channel registry.

Stores reusable channel definitions at ~/.config/mycli/channels.toml.
Any tool (alert-manager, grafana, etc.) can reference a channel by name
and profile to get the full configuration for sending a notification.

Example channels.toml:
    [default.pagerduty-ops]
    type = "webhook"
    url = "https://events.pagerduty.com/v2/enqueue"
    method = "POST"
    headers = {"Content-Type": "application/json"}
    body_template = "{\"routing_key\": \"{{ key }}\", \"event_action\": \"trigger\"}"

    [default.discord-alerts]
    type = "webhook"
    url = "https://discord.com/api/webhooks/..."

    [monitoring.email-ops]
    type = "email"
    smtp_host = "smtp.example.com"
    smtp_port = 587
    to = ["ops@example.com"]
    subject_template = "[{{ severity }}] {{ alert_name }}"

Resolution:
    1. Command-line --channel-file override
    2. ~/.config/mycli/channels.toml
    3. No channels available (tool falls back to its own behavior)
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

try:
    import tomllib
except ImportError:
    import tomli as tomllib  # type: ignore[import-not-found, no-redef]


def _channels_dir() -> Path:
    """Return the config directory, resolved at call time."""
    return Path(os.environ.get("MYCLI_CONFIG_DIR", str(Path.home() / ".config" / "mycli")))


def load_channels(channel_file: str | None = None, profile: str = "default") -> dict[str, Any]:
    """Load notification channels from the registry.

    Parameters
    ----------
    channel_file : str | None
        Override path to a channels TOML file.
    profile : str
        Profile name (section group in the TOML file).

    Returns
    -------
    dict[str, Any]
        Channel name → channel config mapping for the given profile.
    """
    if channel_file:
        path = Path(channel_file)
    else:
        path = _channels_dir() / "channels.toml"

    if not path.exists():
        return {}

    with open(path, "rb") as f:
        data = tomllib.load(f)

    return data.get(profile, {})


def save_channel(channel_file: str | None, profile: str, name: str, config: dict[str, Any]) -> None:
    """Add or update a channel in the registry file."""
    import tomli_w

    if channel_file:
        path = Path(channel_file)
    else:
        path = _channels_dir() / "channels.toml"

    path.parent.mkdir(parents=True, exist_ok=True)

    if not path.exists():
        data: dict[str, Any] = {}
    else:
        with open(path, "rb") as f:
            data = tomllib.load(f)

    profile_data = data.get(profile, {})
    profile_data[name] = config
    data[profile] = profile_data

    with open(path, "w") as f:
        f.write(tomli_w.dumps(data))
