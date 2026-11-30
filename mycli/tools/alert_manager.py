"""OpenSearch Alert Manager — CLI tool for managing monitors, triggers, and alerts.

Usage
-----
    # List all monitors
    alert-manager list

    # Get a specific monitor
    alert-manager get --id <monitor-id>

    # Deploy a monitor from a YAML manifest (create-only by default)
    alert-manager deploy --file alerts/pve_high_cpu.yaml

    # Deploy with force (update if exists, skip confirmation)
    alert-manager deploy --file alerts/pve_high_cpu.yaml --force

    # Dry-run: validate and print payload
    alert-manager deploy --file alerts/pve_high_cpu.yaml --dry-run

    # Delete a monitor
    alert-manager delete --id <monitor-id> --force

    # Clear fired alert instances
    alert-manager delete-alerts --id <monitor-id> --force

Configuration
-------------
    # ~/.config/mycli/alert-manager.toml
    endpoint = "https://opensearch.example.com:9200"
    verify_certs = false
    default_index = "pve-logs-*"
    force_mode = "create"   # "create" (default, safe) or "update" (skip confirmations)

    # ~/.config/mycli/alert-manager--creds.toml
    [default]
    username = "admin"
    password = "secret"

    # ~/.config/mycli/channels.toml
    [default.pagerduty-ops]
    type = "webhook"
    url = "https://events.pagerduty.com/v2/enqueue"
    method = "POST"
    body_template = "{\"routing_key\": \"{{ key }}\", \"event_action\": \"trigger\"}"

Manifests (YAML)
----------------
Each manifest file defines one monitor with one or more triggers.
Queries are embedded as raw literal block scalars for linter compatibility.

    name: "pve-high-cpu-alert"
    description: "Alert when CPU usage exceeds threshold"
    enabled: true
    severity: "critical"
    index: "pve-logs-*"
    schedule:
      interval: 5
      unit: "minutes"

    triggers:
      - name: "high-cpu"
        severity: "critical"
        threshold: 90
        operator: "greater_than"
        query: |
          {
            "size": 0,
            "query": {
              "bool": {
                "filter": [
                  {
                    "range": {
                      "cpu_usage_pct": {
                        "gte": 90
                      }
                    }
                  }
                ]
              }
            }
          }
        notifications:
          channels:
            - "pagerduty-ops"
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests
import yaml

from mycli.common.parser import BaseParser
from mycli.common.config import load_config
from mycli.common.creds import load_creds
from mycli.common.channels import load_channels


ALERT_MANAGER_TOOL_NAME = "alert-manager"
_BACKUP_DIR = Path.home() / ".config" / "mycli" / "backup"


class AlertManager(BaseParser):
    TOOL_NAME = ALERT_MANAGER_TOOL_NAME
    DESCRIPTION = (
        "Manage OpenSearch monitors, triggers, and alerts via CLI. "
        "Supports CRUD operations with YAML manifest definitions."
    )

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        subparsers = parser.add_subparsers(dest="command", help="Command to execute")

        # --- deploy ---
        deploy_parser = subparsers.add_parser(
            "deploy",
            help="Create or update a monitor from a YAML manifest",
        )
        deploy_parser.add_argument(
            "--file", "-f",
            required=True,
            help="Path to alert definition YAML file.",
        )
        deploy_parser.add_argument(
            "--channel-file",
            default=None,
            help="Path to notification channels TOML file (overrides ~/.config/mycli/channels.toml).",
        )

        # --- list ---
        list_parser = subparsers.add_parser(
            "list",
            help="List all monitors",
        )
        list_parser.add_argument(
            "--search", "-s",
            default=None,
            help="Optional substring to filter monitor names.",
        )

        # --- get ---
        get_parser = subparsers.add_parser(
            "get",
            help="Get a monitor by ID",
        )
        get_parser.add_argument(
            "--id",
            required=True,
            help="Monitor ID.",
        )

        # --- delete ---
        delete_parser = subparsers.add_parser(
            "delete",
            help="Delete a monitor by ID",
        )
        delete_parser.add_argument(
            "--id",
            required=True,
            help="Monitor ID.",
        )

        # --- delete-alerts ---
        alerts_parser = subparsers.add_parser(
            "delete-alerts",
            help="Clear fired alert instances for a monitor",
        )
        alerts_parser.add_argument(
            "--id",
            required=True,
            help="Monitor ID.",
        )

    def run(self, args: argparse.Namespace) -> int:
        config = load_config(ALERT_MANAGER_TOOL_NAME, override_path=args.config)
        creds = load_creds(ALERT_MANAGER_TOOL_NAME, profile=args.profile)
        channels = load_channels(
            channel_file=getattr(args, "channel_file", None),
            profile=args.profile or "default",
        )

        endpoint = config.get("endpoint") or creds.get("endpoint")
        if not endpoint:
            print("ERROR: No endpoint configured.", file=sys.stderr)
            print("  Set 'endpoint' in alert-manager.toml or add 'endpoint' to the profile in alert-manager--creds.toml", file=sys.stderr)
            return 1

        verify = config.get("verify_certs", False)

        auth = None
        username = creds.get("username")
        password = creds.get("password")
        if username and password:
            auth = (username, password)

        command = getattr(args, "command", None)
        if command == "deploy":
            return self._cmd_deploy(args, endpoint, auth, verify, channels, config)
        elif command == "list":
            return self._cmd_list(args, endpoint, auth, verify)
        elif command == "get":
            return self._cmd_get(args, endpoint, auth, verify)
        elif command == "delete":
            return self._cmd_delete(args, endpoint, auth, verify, config)
        elif command == "delete-alerts":
            return self._cmd_delete_alerts(args, endpoint, auth, verify, config)
        else:
            self.parser.print_help()
            return 0

    # ------------------------------------------------------------------ #
    #  Deploy                                                              #
    # ------------------------------------------------------------------ #
    def _cmd_deploy(
        self,
        args: argparse.Namespace,
        endpoint: str,
        auth: tuple[str, str] | None,
        verify: bool,
        channels: dict[str, Any],
        config: dict[str, Any],
    ) -> int:
        # Load and validate manifest
        try:
            with open(args.file, "r") as f:
                manifest = yaml.safe_load(f)
        except FileNotFoundError:
            print(f"ERROR: Manifest file not found: {args.file}", file=sys.stderr)
            return 1
        except yaml.YAMLError as e:
            print(f"ERROR: Invalid YAML in {args.file}: {e}", file=sys.stderr)
            return 1

        # Validate required fields
        self._validate_manifest(manifest)

        # Convert manifest to OpenSearch payload
        os_payload = self._build_monitor_payload(manifest, channels)

        if args.dry_run:
            print(json.dumps(os_payload, indent=2))
            return 0

        # Check if monitor already exists (by name)
        existing_id = self._find_monitor_by_name(endpoint, auth, verify, manifest["name"])

        if existing_id:
            force_mode = config.get("force_mode", "create")
            if force_mode == "update" or args.force:
                # Backup current state before overwriting
                self._backup_monitor(existing_id, endpoint, auth, verify)

                # PUT to update
                url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/{existing_id}"
                resp = requests.put(url, json=os_payload, auth=auth, verify=verify)
                resp.raise_for_status()
                print(f"Updated monitor: {manifest['name']} (ID: {existing_id})")
                return 0
            else:
                # Create-only mode: conflict
                print(
                    f"ERROR: Monitor '{manifest['name']}' already exists (ID: {existing_id}). "
                    f"Use --force or set force_mode='update' in config to overwrite.",
                    file=sys.stderr,
                )
                return 1
        else:
            # POST to create
            url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors"
            resp = requests.post(url, json=os_payload, auth=auth, verify=verify)
            resp.raise_for_status()
            created = resp.json()
            monitor_id = created.get("monitorID", created.get("id", "unknown"))
            print(f"Created monitor: {manifest['name']} (ID: {monitor_id})")
            return 0

    # ------------------------------------------------------------------ #
    #  List                                                                #
    # ------------------------------------------------------------------ #
    def _cmd_list(
        self,
        args: argparse.Namespace,
        endpoint: str,
        auth: tuple[str, str] | None,
        verify: bool,
    ) -> int:
        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/_search"
        resp = requests.post(url, json={"query": {"match_all": {}}}, auth=auth, verify=verify)
        resp.raise_for_status()
        data = resp.json()

        monitors = []
        for hit in data.get("hits", {}).get("hits", []):
            m = hit.get("_source", {})
            monitors.append({
                "id": hit.get("_id", ""),
                "name": m.get("name", ""),
                "type": m.get("type", ""),
                "enabled": m.get("enabled", False),
                "schedule": m.get("schedule", {}),
                "last_update_time": m.get("last_update_time", ""),
            })

        # Filter by search term
        search = getattr(args, "search", None)
        if search:
            monitors = [m for m in monitors if search.lower() in m["name"].lower()]

        # Sort by name
        monitors.sort(key=lambda x: x["name"])

        if args.format == "json":
            print(json.dumps(monitors, indent=2))
        else:
            self._print_monitor_table(monitors)

        return 0

    # ------------------------------------------------------------------ #
    #  Get                                                                 #
    # ------------------------------------------------------------------ #
    def _cmd_get(
        self,
        args: argparse.Namespace,
        endpoint: str,
        auth: tuple[str, str] | None,
        verify: bool,
    ) -> int:
        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/{args.id}"
        resp = requests.get(url, auth=auth, verify=verify)
        if resp.status_code == 404:
            print(f"ERROR: Monitor not found: {args.id}", file=sys.stderr)
            return 1
        resp.raise_for_status()
        data = resp.json()
        print(json.dumps(data, indent=2))
        return 0

    # ------------------------------------------------------------------ #
    #  Delete                                                              #
    # ------------------------------------------------------------------ #
    def _cmd_delete(
        self,
        args: argparse.Namespace,
        endpoint: str,
        auth: tuple[str, str] | None,
        verify: bool,
        config: dict[str, Any],
    ) -> int:
        # Verify it exists first
        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/{args.id}"
        resp = requests.get(url, auth=auth, verify=verify)
        if resp.status_code == 404:
            print(f"ERROR: Monitor not found: {args.id}", file=sys.stderr)
            return 1
        resp.raise_for_status()

        monitor = resp.json().get("_source", {})
        name = monitor.get("name", args.id)

        force_mode = config.get("force_mode", "create")
        if not args.force and force_mode == "create":
            confirm = input(f"Delete monitor '{name}' (ID: {args.id})? [y/N]: ")
            if confirm.lower() not in ("y", "yes"):
                print("Aborted.", file=sys.stderr)
                return 130  # SIGINT-style exit

        resp = requests.delete(url, auth=auth, verify=verify)
        resp.raise_for_status()
        print(f"Deleted monitor: {name} (ID: {args.id})")
        return 0

    # ------------------------------------------------------------------ #
    #  Delete Alerts                                                       #
    # ------------------------------------------------------------------ #
    def _cmd_delete_alerts(
        self,
        args: argparse.Namespace,
        endpoint: str,
        auth: tuple[str, str] | None,
        verify: bool,
        config: dict[str, Any],
    ) -> int:
        # Verify monitor exists
        monitor_url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/{args.id}"
        resp = requests.get(monitor_url, auth=auth, verify=verify)
        if resp.status_code == 404:
            print(f"ERROR: Monitor not found: {args.id}", file=sys.stderr)
            return 1
        resp.raise_for_status()

        name = resp.json().get("_source", {}).get("name", args.id)

        force_mode = config.get("force_mode", "create")
        if not args.force and force_mode == "create":
            confirm = input(f"Clear all alert instances for monitor '{name}'? [y/N]: ")
            if confirm.lower() not in ("y", "yes"):
                print("Aborted.", file=sys.stderr)
                return 130

        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/{args.id}/delete_alerts"
        resp = requests.post(url, json={}, auth=auth, verify=verify)
        resp.raise_for_status()
        print(f"Cleared alerts for monitor: {name} (ID: {args.id})")
        return 0

    # ------------------------------------------------------------------ #
    #  Helpers                                                             #
    # ------------------------------------------------------------------ #
    @staticmethod
    def _validate_manifest(manifest: dict[str, Any]) -> None:
        """Raise ValueError on missing required fields."""
        required = ["name", "schedule"]
        for field in required:
            if field not in manifest:
                raise ValueError(f"Manifest missing required field: '{field}'")

        if "triggers" not in manifest or not manifest["triggers"]:
            raise ValueError("Manifest must contain at least one trigger in 'triggers' list")

        for i, trigger in enumerate(manifest["triggers"]):
            for tf in ["name", "severity", "threshold", "operator", "query"]:
                if tf not in trigger:
                    raise ValueError(f"Trigger #{i+1} missing required field: '{tf}'")

    def _build_monitor_payload(
        self,
        manifest: dict[str, Any],
        channels: dict[str, Any],
    ) -> dict[str, Any]:
        """Convert a YAML manifest into an OpenSearch Alerting API payload."""
        schedule = manifest["schedule"]
        index = manifest.get("index")

        triggers = []
        # A monitor runs one search input shared by all triggers; the loop
        # below leaves this holding the last trigger's parsed query.
        query_payload: Any = None
        for i, trigger in enumerate(manifest["triggers"]):
            # Parse embedded query string if needed
            raw_query = trigger["query"]
            if isinstance(raw_query, str):
                query_payload = json.loads(raw_query)
            else:
                query_payload = raw_query

            # Build action config from channel references
            actions = self._resolve_actions(trigger, channels)

            triggers.append({
                "name": trigger["name"],
                "severity": trigger.get("severity", "1"),
                "condition": {
                    "script": {
                        "source": (
                            f"ctx.results[0].hits.total.value {trigger['operator']} {trigger['threshold']}"
                        ),
                        "lang": "painless",
                    }
                },
                "actions": actions,
                "transitions": self._build_transitions(trigger),
            })

        payload = {
            "type": "monitor",
            "name": manifest["name"],
            "enabled": manifest.get("enabled", True),
            "schedule": {
                "period": {
                    "interval": schedule["interval"],
                    "unit": schedule.get("unit", "minutes").upper(),
                }
            },
            "indices": [index] if index else [],
            # OpenSearch monitors run a single search input shared by all
            # triggers (each trigger's condition reads ctx.results[0]).
            "inputs": [
                {
                    "search": {
                        "indices": [index] if index else [],
                        "query": query_payload or {},
                    }
                }
            ],
            "triggers": triggers,
        }

        # Only include description if present
        if manifest.get("description"):
            payload["description"] = manifest["description"]

        return payload

    def _resolve_actions(
        self,
        trigger: dict[str, Any],
        channels: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Resolve channel names to OpenSearch action configurations."""
        actions = []
        notif = trigger.get("notifications", {})
        channel_names = notif.get("channels", [])

        if not channel_names:
            return actions

        for ch_name in channel_names:
            ch_cfg = channels.get(ch_name)
            if ch_cfg:
                actions.append(self._channel_to_action(ch_cfg))
            else:
                print(
                    f"WARNING: Channel '{ch_name}' not found in registry. "
                    f"Skipping this notification.",
                    file=sys.stderr,
                )

        return actions

    @staticmethod
    def _channel_to_action(cfg: dict[str, Any]) -> dict[str, Any]:
        """Convert a generic channel config to an OpenSearch action config."""
        ch_type = cfg.get("type", "webhook")

        if ch_type == "webhook":
            return {
                "id": f"webhook-{uuid.uuid4().hex[:8]}",
                "webhook": {
                    "destination": cfg.get("url", ""),
                    "http_auth": {},
                    "headers": cfg.get("headers", {}),
                    "message_template": {
                        "body": cfg.get("body_template", ""),
                    },
                    "http_method": cfg.get("method", "POST"),
                }
            }
        elif ch_type == "email":
            return {
                "id": f"email-{uuid.uuid4().hex[:8]}",
                "email": {
                    "message_template": {
                        "subject": cfg.get("subject_template", "Alert: {{alert_name}}"),
                        "email_body": "{{alert_details_list}}",
                    },
                    "recipients": [
                        {"email_address": addr} for addr in cfg.get("to", [])
                    ],
                }
            }
        else:
            print(
                f"WARNING: Unknown channel type '{ch_type}'. "
                f"Skipping this notification.",
                file=sys.stderr,
            )
            return {}

    @staticmethod
    def _build_transitions(trigger: dict[str, Any]) -> dict[str, Any]:
        """Build error/action notification flags."""
        return {
            "error_notification": {
                "enabled": True,
                # These would be resolved from channels too if configured
            }
        }

    def _find_monitor_by_name(
        self,
        endpoint: str,
        auth: tuple[str, str] | None,
        verify: bool,
        name: str,
    ) -> str | None:
        """Search for a monitor by name, return ID or None."""
        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/_search"
        resp = requests.post(
            url,
            json={"query": {"match": {"name": name}}},
            auth=auth,
            verify=verify,
        )
        resp.raise_for_status()
        hits = resp.json().get("hits", {}).get("hits", [])
        if hits:
            return hits[0].get("_id")
        return None

    def _backup_monitor(self, monitor_id: str, endpoint: str, auth, verify: bool) -> str:
        """Backup a monitor's current state to disk before overwriting."""
        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors/{monitor_id}"
        resp = requests.get(url, auth=auth, verify=verify)
        resp.raise_for_status()
        data = resp.json()

        backup_dir = _BACKUP_DIR
        backup_dir.mkdir(parents=True, exist_ok=True)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        safe_name = data.get("_source", {}).get("name", monitor_id).replace("/", "_")
        backup_path = backup_dir / f"{safe_name}_{timestamp}.json"

        with open(backup_path, "w") as f:
            json.dump(data, f, indent=2)

        print(f"[backup] Saved current state to {backup_path}", file=sys.stderr)
        return str(backup_path)

    @staticmethod
    def _print_monitor_table(monitors: list[dict[str, Any]]) -> None:
        """Print monitors in table format."""
        if not monitors:
            print("No monitors found.")
            return

        # Column headers
        header = f"{'ID':<40} {'Name':<40} {'Enabled':<8} {'Schedule'}"
        print(header)
        print("-" * len(header))

        for m in monitors:
            sched = m.get("schedule", {})
            period = sched.get("period", {})
            interval = period.get("interval", "?")
            unit = period.get("unit", "?")
            schedule_str = f"{interval}{unit[:1]}" if interval != "?" else "?"
            enabled_str = "yes" if m.get("enabled") else "no"
            name = m.get("name", "")[:38]
            mid = m.get("id", "")[:38]
            print(f"{mid:<40} {name:<40} {enabled_str:<8} {schedule_str}")


def main(argv: list[str] | None = None) -> int:
    return AlertManager().main(argv)


if __name__ == "__main__":
    sys.exit(main())
