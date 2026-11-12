"""OpenTelemetry trace query tool.

Usage
-----
    otrace --trace-id abc123def456
    otrace --service myapp --time-range 1h --format table
    otrace --trace-id ... --profile prod
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from mycli.common.parser import BaseParser
from mycli.common.config import load_config
from mycli.common.creds import load_creds


class OpenTelemetryQuery(BaseParser):
    TOOL_NAME = "opentelemetry"
    DESCRIPTION = "Query OpenTelemetry traces"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--trace-id",
            default=None,
            help="Trace ID to look up (hex string).",
        )
        parser.add_argument(
            "--service",
            default=None,
            help="Service name to filter traces by.",
        )
        parser.add_argument(
            "--time-range",
            default="1h",
            help="Time range for trace search (e.g. 1h, 24h, 7d). Default: 1h.",
        )
        parser.add_argument(
            "--host",
            default=None,
            help="Override endpoint from config.",
        )
        parser.add_argument(
            "--span-limit",
            type=int,
            default=None,
            help="Max spans to return per trace.",
        )

    def run(self, args: argparse.Namespace) -> int:
        config = load_config(self.TOOL_NAME, override_path=args.config)
        creds = load_creds(self.TOOL_NAME, profile=args.profile)

        host = args.host or creds.get("endpoint") or config.get("endpoint")
        if not host:
            print("ERROR: No endpoint configured. Set endpoint in config or --host.", file=sys.stderr)
            return 1

        token = creds.get("token") or creds.get("api_key")

        print(f"[DEBUG] Tool: {self.TOOL_NAME}")
        print(f"[DEBUG] Host: {host}")
        print(f"[DEBUG] Profile: {args.profile}")
        print(f"[DEBUG] Trace ID: {args.trace_id}")
        print(f"[DEBUG] Service: {args.service}")
        print(f"[DEBUG] Time Range: {args.time_range}")

        if args.dry_run:
            print("[DRY-RUN] Skipped actual request.", file=sys.stderr)
            return 0

        # TODO: actual HTTP request
        # headers = {"Authorization": f"Bearer {token}"}
        # resp = requests.get(f"{host}/api/traces?...")

        return 0


def main(argv: list[str] | None = None) -> int:
    return OpenTelemetryQuery().main(argv)


if __name__ == "__main__":
    sys.exit(main())
