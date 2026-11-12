"""OpenSearch query tool.

Usage
-----
    opensearch-query --index mylogs --query '{"match_all":{}}'
    opensearch-query --index mylogs --query '{"term":{"status":"error"}}' --limit 50 --format table
    opensearch-query --index mylogs --query '...' --profile monitoring
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from mycli.common.parser import BaseParser
from mycli.common.config import load_config
from mycli.common.creds import load_creds


class OpenSearchQuery(BaseParser):
    TOOL_NAME = "opensearch"
    DESCRIPTION = "Query an OpenSearch cluster"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--index",
            required=True,
            help="Index or index pattern to query.",
        )
        parser.add_argument(
            "--query",
            required=True,
            help="OpenSearch query DSL (JSON string) or text to search.",
        )
        parser.add_argument(
            "--host",
            default=None,
            help="Override endpoint from config.",
        )
        parser.add_argument(
            "--scroll",
            action="store_true",
            help="Use scroll API for deep pagination.",
        )
        parser.add_argument(
            "--scroll-time",
            type=str,
            default="2m",
            help="Scroll context keepalive (default: 2m).",
        )

    def run(self, args: argparse.Namespace) -> int:
        # Load config + creds
        config = load_config(self.TOOL_NAME, override_path=args.config)
        creds = load_creds(self.TOOL_NAME, profile=args.profile)

        # Resolve endpoint
        host = args.host or creds.get("endpoint") or config.get("endpoint")
        if not host:
            print("ERROR: No endpoint configured. Set endpoint in config or --host.", file=sys.stderr)
            return 1

        username = creds.get("username")
        password = creds.get("password")
        api_key = creds.get("api_key")

        # Build request
        payload: dict[str, Any]
        try:
            payload = json.loads(args.query)
        except json.JSONDecodeError:
            # Treat as text search
            payload = {"query": {"match_all": {}}}
            if args.verbose:
                print(f"[dry-run] Would use text match query for: {args.query}", file=sys.stderr)

        print(f"[DEBUG] Tool: {self.TOOL_NAME}")
        print(f"[DEBUG] Host: {host}")
        print(f"[DEBUG] Index: {args.index}")
        print(f"[DEBUG] Profile: {args.profile}")
        print(f"[DEBUG] Query: {json.dumps(payload, indent=2)}")

        if args.dry_run:
            print("[DRY-RUN] Skipped actual request.", file=sys.stderr)
            return 0

        # TODO: actual HTTP request
        # import requests
        # resp = requests.post(f"{host}/{args.index}/_search", json=payload, ...)

        return 0


def main(argv: list[str] | None = None) -> int:
    return OpenSearchQuery().main(argv)


if __name__ == "__main__":
    sys.exit(main())
