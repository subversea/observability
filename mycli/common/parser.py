"""Base argument parser shared by all mycli tools.

Subclass BaseParser or call create_base_parser() + tool-specific
add_arguments() to build each tool's argparse.ArgumentParser.
"""

from __future__ import annotations

import argparse
import sys
from typing import Any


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
        action="store_true",
        help="Show version and exit.",
    )

    # Pagination / concurrency
    parser.add_argument(
        "--limit",
        type=int,
        default=10,
        help="Maximum number of results to return (default: %(default)s).",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=1,
        help="Number of concurrent threads (default: %(default)s).",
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
        return self.parser.parse_args(args)

    def run(self, args: argparse.Namespace) -> int:
        """Override in a subclass with the tool's main logic."""
        raise NotImplementedError

    def main(self, argv: list[str] | None = None) -> int:
        args = self.parse(argv)
        return self.run(args)
