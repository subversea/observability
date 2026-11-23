"""Tests for the shared parser module."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Ensure mycli is importable (package is not installed)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mycli.common.parser import BaseParser, create_base_parser


class TestCreateBaseParser:
    def test_returns_parser(self):
        parser = create_base_parser(description="test tool")
        assert isinstance(parser, argparse.ArgumentParser)

    def test_has_shared_flags(self):
        parser = create_base_parser()
        options = parser.format_help()
        for flag in ("--format", "--verbose", "--dry-run", "--force",
                      "--limit", "--threads", "--timeout", "--profile"):
            assert flag in options, f"Missing shared flag: {flag}"

    def test_default_values(self):
        parser = create_base_parser()
        args = parser.parse_args([])
        assert args.format == "json"
        assert args.verbose is False
        assert args.dry_run is False
        assert args.force is False
        assert args.limit is None      # resolved later: env/config/default 10
        assert args.threads is None   # resolved later: env/config/default 1
        assert args.timeout == 30.0

    def test_format_choices(self):
        parser = create_base_parser()
        args = parser.parse_args(["--format", "csv"])
        assert args.format == "csv"

    def test_invalid_format(self):
        parser = create_base_parser()
        try:
            parser.parse_args(["--format", "xml"])
            assert False, "Should have raised SystemExit"
        except SystemExit:
            pass


class TestBaseParserSubclass:
    def test_custom_arguments(self):
        class MyTool(BaseParser):
            TOOL_NAME = "mytool"
            DESCRIPTION = "A test tool"

            def add_arguments(self, parser):
                parser.add_argument("--query", required=True)

        tool = MyTool()
        args = tool.parse(["--query", "hello"])
        assert args.query == "hello"

    def test_run_raises_not_implemented(self):
        class MyTool(BaseParser):
            TOOL_NAME = "mytool"
            DESCRIPTION = ""

            def add_arguments(self, parser):
                pass

        tool = MyTool()
        try:
            tool.run(argparse.Namespace())
            assert False, "Should raise NotImplementedError"
        except NotImplementedError:
            pass

    def test_main_returns_int(self):
        class MyTool(BaseParser):
            TOOL_NAME = "mytool"
            DESCRIPTION = ""

            def add_arguments(self, parser):
                pass

            def run(self, args):
                return 42

        tool = MyTool()
        result = tool.main([])
        assert result == 42

    def test_argv_override(self):
        class MyTool(BaseParser):
            TOOL_NAME = "mytool"
            DESCRIPTION = ""

            def add_arguments(self, parser):
                parser.add_argument("--foo")

            def run(self, args):
                return args.foo or "none"

        tool = MyTool()
        result = tool.main(["--foo", "bar"])
        assert result == "bar"


class TestBaseParserWithAllSharedFlags:
    """Ensure all shared flags parse correctly together."""

    def test_all_flags_together(self):
        parser = create_base_parser()
        args = parser.parse_args([
            "--format", "table",
            "--links", "raw",
            "--verbose",
            "--dry-run",
            "--force",
            "--limit", "100",
            "--threads", "4",
            "--timeout", "60.5",
            "--profile", "staging",
        ])
        assert args.format == "table"
        assert args.links == "raw"
        assert args.verbose is True
        assert args.dry_run is True
        assert args.force is True
        assert args.limit == 100
        assert args.threads == 4
        assert args.timeout == 60.5
        assert args.profile == "staging"
