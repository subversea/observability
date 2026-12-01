"""Base argument parser shared by all mycli tools.

Subclass BaseParser or call create_base_parser() + tool-specific
add_arguments() to build each tool's argparse.ArgumentParser.
"""

from __future__ import annotations

import argparse
import os
import sys
from typing import Any

from mycli.common.version import get_version


FORMAT_CHOICES = ("json", "table", "csv")
LINK_CHOICES = ("osc8", "raw", "none")


def create_base_parser(description: str = "") -> argparse.ArgumentParser:
    """Return a parser pre-configured with shared flags.

    Parameters
    ----------
    description : str
        Top-level tool description shown in --help.
    """
    parser = argparse.ArgumentParser(
        description=description,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )

    # Output
    parser.add_argument(
        "--format",
        choices=FORMAT_CHOICES,
        default="json",
        help="Output format (default: %(default)s).",
    )
    parser.add_argument(
        "--links",
        choices=LINK_CHOICES,
        default="osc8",
        help="Link encoding for URLs in output (default: %(default)s).",
    )

    # Behaviour
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable verbose / debug output.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Run in dry-run mode (print actions without applying).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Skip interactive confirmation prompts.",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s (mycli) {get_version()}",
        help="Show version and exit.",
    )

    # Pagination / concurrency
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help=(
            "Maximum number of results. Resolution order: --limit flag, "
            "$MYCLI_LIMIT env var, tool config default_limit, then 10. "
            "0 or negative means unlimited (pair with --scroll)."
        ),
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=None,
        help=(
            "Number of concurrent threads. Resolution order: --threads flag, "
            "$MYCLI_THREADS (or $OPENSEARCH_THREADS) env var, tool config "
            "default_threads, then 1."
        ),
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Request timeout in seconds (default: %(default)s).",
    )

    # Config / credentials
    parser.add_argument(
        "--config",
        type=str,
        default=None,
        help="Path to a tool-specific TOML config file (overrides ~/.config/mycli/<tool>.toml).",
    )
    parser.add_argument(
        "--profile",
        type=str,
        default=None,
        help="Credential / endpoint profile name (default: 'default').",
    )

    return parser


class BaseParser:
    """Object-oriented wrapper around create_base_parser for subclassing.

    Example
    -------
    class MyTool(BaseParser):
        TOOL_NAME = "mytool"
        DESCRIPTION = "Do something useful"

        def add_arguments(self, parser: argparse.ArgumentParser) -> None:
            parser.add_argument("--query", required=True, help="Search query")

        def run(self, args: argparse.Namespace) -> int:
            print(f"Query: {args.query}")
            return 0
    """

    TOOL_NAME: str = ""
    DESCRIPTION: str = ""

    def __init__(self) -> None:
        self.parser = create_base_parser(description=self.DESCRIPTION)
        self.add_arguments(self.parser)

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        """Override in a subclass to add tool-specific arguments."""
        pass

    def parse(self, args: list[str] | None = None) -> argparse.Namespace:
        raw = sys.argv[1:] if args is None else list(args)
        norm: list[str] = []
        i = 0
        while i < len(raw):
            tok = raw[i]
            if tok in ("--since", "--until", "--sort") and i + 1 < len(raw) and raw[i + 1].startswith("-"):
                norm.append(f"{tok}={raw[i + 1]}")
                i += 2
            else:
                norm.append(tok)
                i += 1
        return self.parser.parse_args(norm)

    def run(self, args: argparse.Namespace) -> int:
        """Override in a subclass with the tool's main logic."""
        raise NotImplementedError

    def main(self, argv: list[str] | None = None) -> int:
        args = self.parse(argv)
        return self.run(args)

    @staticmethod
    def _resolve_int(
        flag_value: int | None,
        env_per_tool: str | None,
        env_global: str,
        config: dict | None,
        config_key: str,
        default: int,
    ) -> int:
        """Resolution: flag > $TOOL_SPECIFIC_ENV > $MYCLI_ENV > config > default.

        A per-tool env var (e.g. OPENSEARCH_LIMIT) overrides the shared
        MYCLI_* env var so a single tool can be tuned without disturbing
        the others, even while they ship bundled.
        """
        if flag_value is not None:
            return flag_value
        if env_per_tool:
            env = os.environ.get(env_per_tool, "").strip()
            if env:
                return int(env)
        env = os.environ.get(env_global, "").strip()
        if env:
            return int(env)
        if config and config.get(config_key) is not None:
            return int(config[config_key])
        return default

    @classmethod
    def resolve_limit(
        cls, args: argparse.Namespace, config: dict | None = None,
        env_per_tool: str | None = None,
    ) -> int:
        """Resolve result limit: flag > $OPENSEARCH_LIMIT > $MYCLI_LIMIT >
        config default_limit > 10. Values <= 0 mean "unlimited"."""
        return cls._resolve_int(
            args.limit, env_per_tool, "MYCLI_LIMIT", config,
            "default_limit", 10,
        )

    @classmethod
    def resolve_threads(
        cls, args: argparse.Namespace, config: dict | None = None,
        env_per_tool: str | None = None,
    ) -> int:
        """Resolve thread count: flag > $..._THREADS > $MYCLI_THREADS >
        config default_threads > 1. Clamped to >= 1."""
        n = cls._resolve_int(
            getattr(args, "threads", None), env_per_tool, "MYCLI_THREADS",
            config, "default_threads", 1,
        )
        return max(1, n)
