"""Tests for the alert manager tool."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest
import yaml

from mycli.common.channels import load_channels, save_channel
from mycli.tools.alert_manager import AlertManager


# ---------------------------------------------------------------------------
# Channel registry tests
# ---------------------------------------------------------------------------


class TestChannelRegistry:
    def test_load_nonexistent_returns_empty(self, tmp_path: Path):
        """Loading a non-existent channels file returns empty dict."""
        result = load_channels(channel_file=str(tmp_path / "nope.toml"))
        assert result == {}

    def test_load_channels_from_file(self, tmp_path: Path):
        """Channels are loaded with correct profile and names."""
        ch_file = tmp_path / "channels.toml"
        ch_file.write_text(
            '[default.pagerduty-ops]\ntype = "webhook"\nurl = "https://pd.example.com"\n'
        )
        result = load_channels(channel_file=str(ch_file), profile="default")
        assert "pagerduty-ops" in result
        assert result["pagerduty-ops"]["type"] == "webhook"
        assert result["pagerduty-ops"]["url"] == "https://pd.example.com"

    def test_load_missing_profile_returns_empty(self, tmp_path: Path):
        """Missing profile returns empty dict (not crash)."""
        ch_file = tmp_path / "channels.toml"
        ch_file.write_text('[other.profile]\ntype = "webhook"\n')
        result = load_channels(channel_file=str(ch_file), profile="default")
        assert result == {}

    def test_save_channel(self, tmp_path: Path):
        """Saving a channel creates/updates the file."""
        ch_file = str(tmp_path / "channels.toml")
        save_channel(ch_file, "default", "test-channel", {"type": "webhook", "url": "http://x"})
        result = load_channels(channel_file=ch_file, profile="default")
        assert "test-channel" in result
        assert result["test-channel"]["url"] == "http://x"


# ---------------------------------------------------------------------------
# Parser tests
# ---------------------------------------------------------------------------


class TestParser:
    def test_create_parser(self):
        """Parser is created with subcommands."""
        mgr = AlertManager()
        assert mgr.TOOL_NAME == "alert-manager"
        assert mgr.DESCRIPTION != ""
        assert mgr.parser is not None

    def test_parse_subcommands(self):
        """Each subcommand is parsed correctly."""
        mgr = AlertManager()
        args = mgr.parse(["deploy", "--file", "test.yaml"])
        assert args.command == "deploy"
        assert args.file == "test.yaml"

        args = mgr.parse(["list"])
        assert args.command == "list"

        args = mgr.parse(["get", "--id", "abc123"])
        assert args.command == "get"
        assert args.id == "abc123"

        # Shared flags come BEFORE the subcommand
        args = mgr.parse(["--force", "delete", "--id", "abc123"])
        assert args.command == "delete"
        assert args.id == "abc123"
        assert args.force is True

        args = mgr.parse(["--force", "delete-alerts", "--id", "abc123"])
        assert args.command == "delete-alerts"
        assert args.force is True

    def test_shared_flags_available(self):
        """Shared flags from BaseParser are available on all subcommands."""
        mgr = AlertManager()
        args = mgr.parse(["--dry-run", "--verbose", "--force", "deploy", "--file", "test.yaml"])
        assert args.dry_run is True
        assert args.verbose is True
        assert args.force is True


# ---------------------------------------------------------------------------
# Manifest validation tests
# ---------------------------------------------------------------------------


class TestManifestValidation:
    def test_validate_minimal_manifest(self):
        """Minimal valid manifest passes validation."""
        manifest = {
            "name": "test-alert",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size":0}',
                }
            ],
        }
        AlertManager._validate_manifest(manifest)  # should not raise

    def test_validate_missing_name(self):
        """Missing 'name' raises ValueError."""
        manifest = {
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size":0}',
                }
            ],
        }
        with pytest.raises(ValueError, match="'name'"):
            AlertManager._validate_manifest(manifest)

    def test_validate_missing_schedule(self):
        """Missing 'schedule' raises ValueError."""
        manifest = {
            "name": "test-alert",
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size":0}',
                }
            ],
        }
        with pytest.raises(ValueError, match="'schedule'"):
            AlertManager._validate_manifest(manifest)

    def test_validate_no_triggers(self):
        """Empty triggers list raises ValueError."""
        manifest = {
            "name": "test-alert",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [],
        }
        with pytest.raises(ValueError, match="triggers"):
            AlertManager._validate_manifest(manifest)

    def test_validate_missing_trigger_field(self):
        """Missing field in trigger raises ValueError."""
        manifest = {
            "name": "test-alert",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [{"name": "t1", "severity": "1"}],
        }
        with pytest.raises(ValueError, match="threshold"):
            AlertManager._validate_manifest(manifest)


# ---------------------------------------------------------------------------
# Payload building tests
# ---------------------------------------------------------------------------


class TestPayloadBuilding:
    def test_build_monitor_payload(self):
        """Payload is built correctly from a manifest."""
        mgr = AlertManager()
        manifest = {
            "name": "test-alert",
            "description": "Test desc",
            "enabled": True,
            "index": "logs-*",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size": 0, "query": {"match_all": {}}}',
                    "notifications": {"channels": []},
                }
            ],
        }
        payload = mgr._build_monitor_payload(manifest, {})

        assert payload["type"] == "monitor"
        assert payload["name"] == "test-alert"
        assert payload["enabled"] is True
        assert payload["indices"] == ["logs-*"]
        # The search input must carry the index and the parsed trigger query
        assert payload["inputs"] == [
            {
                "search": {
                    "indices": ["logs-*"],
                    "query": {"size": 0, "query": {"match_all": {}}},
                }
            }
        ]
        assert payload["schedule"]["period"]["interval"] == 5
        assert payload["schedule"]["period"]["unit"] == "MINUTES"
        assert payload["description"] == "Test desc"
        assert len(payload["triggers"]) == 1
        assert payload["triggers"][0]["name"] == "t1"
        assert payload["triggers"][0]["severity"] == "1"
        assert "ctx.results[0].hits.total.value greater_than 10" in payload["triggers"][0]["condition"]["script"]["source"]

    def test_build_payload_no_description(self):
        """Missing description is omitted from payload."""
        mgr = AlertManager()
        manifest = {
            "name": "test-alert",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size": 0}',
                    "notifications": {"channels": []},
                }
            ],
        }
        payload = mgr._build_monitor_payload(manifest, {})
        assert "description" not in payload

    def test_build_payload_no_index(self):
        """Missing index is omitted from payload."""
        mgr = AlertManager()
        manifest = {
            "name": "test-alert",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size": 0}',
                    "notifications": {"channels": []},
                }
            ],
        }
        payload = mgr._build_monitor_payload(manifest, {})
        assert payload["indices"] == []
        assert payload["inputs"][0]["search"]["indices"] == []

    def test_build_payload_multi_trigger_input(self):
        """With multiple triggers, the search input uses the last trigger's query."""
        mgr = AlertManager()
        manifest = {
            "name": "test-alert",
            "index": "logs-*",
            "schedule": {"interval": 5, "unit": "minutes"},
            "triggers": [
                {
                    "name": "t1",
                    "severity": "1",
                    "threshold": 10,
                    "operator": "greater_than",
                    "query": '{"size": 0, "query": {"match": {"cpu": 90}}}',
                    "notifications": {"channels": []},
                },
                {
                    "name": "t2",
                    "severity": "2",
                    "threshold": 70,
                    "operator": "greater_than",
                    "query": '{"size": 0, "query": {"match": {"cpu": 70}}}',
                    "notifications": {"channels": []},
                },
            ],
        }
        payload = mgr._build_monitor_payload(manifest, {})
        assert len(payload["triggers"]) == 2
        assert payload["inputs"][0]["search"]["query"] == {
            "size": 0,
            "query": {"match": {"cpu": 70}},
        }
