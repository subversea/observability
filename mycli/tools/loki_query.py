"""Loki LogQL query tool — dump log lines from a Loki instance.

Usage
-----
    loki-query --query '{source="cli"}'
    loki-query --query '{realm=~".+"} | json' --since 48h --format table
    loki-query --query '{type="ups_event"}' --since 7d --limit 200 --format csv > ups.csv
    loki-query --query '{job="vector"}' --since 2026-11-25 --until 2026-11-26T12:00:00
    loki-query --query @query.logql --since 1h
    loki-query --query '{source="web-gui"}' --direction forward --limit 0

The --query value is a LogQL expression, inline or from a file ('@path') or
stdin ('-'). Any LogQL stages work (| json, |~ "regex", |= "text", offsets...).

Time formats for --since / --until:
    now              (until defaults to now; since defaults to config default_since)
    24h, 45m, 7d     relative: N units ago ('-24h' reads the same)
    now-24h          Grafana-style offsets
    ISO date / datetime (2026-11-25, 2026-11-26T12:00:00, optional offset/Z)
    epoch seconds / ms / ns (10 / 13 / 19 digits)

Config:  ~/.config/mycli/loki.toml        (endpoint, default_limit, default_since)
Creds:   ~/.config/mycli/loki-creds.toml  (optional — username/password or
         bearer_token if Loki sits behind an auth proxy; env
         MYCLI_LOKI_CRED_* overrides per key)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
import time
from datetime import datetime
from typing import Any

import requests

from mycli.common.config import load_config
from mycli.common.creds import load_creds
from mycli.common.parser import BaseParser

# Duration units: y = 365d, M = 30d, w = 7d (Loki/Grafana-style rough months).
_UNITS_S = {"y": 365 * 86400, "M": 30 * 86400, "w": 7 * 86400,
            "d": 86400, "h": 3600, "m": 60, "s": 1}
_REL_RE = re.compile(r"^(?P<sign>-?)(?P<num>\d+(?:\.\d+)?)(?P<unit>[yMwdhms])$")
_NOW_OFFSET_RE = re.compile(r"^now([+-])(?P<num>\d+(?:\.\d+)?)(?P<unit>[yMwdhms])$",
                            re.IGNORECASE)


def _duration_ns(num: float, unit: str) -> int:
    return int(num * _UNITS_S[unit] * 1e9)


def to_ns(value: str) -> int:
    """Parse a since/until spec into nanoseconds since epoch.

    Accepts 'now', relative durations (24h = 24h ago), Grafana-style
    'now-24h' offsets, ISO dates/datetimes, and epoch s/ms/ns.
    """
    v = value.strip()
    now_ns = int(time.time() * 1e9)
    if v.lower() == "now":
        return now_ns

    m = _NOW_OFFSET_RE.match(v)
    if m:
        delta = _duration_ns(float(m.group("num")), m.group("unit"))
        return now_ns + (delta if m.group(1) == "+" else -delta)

    m = _REL_RE.match(v)
    if m:
        # '24h' and '-24h' both read as '24 hours ago'.
        return now_ns - _duration_ns(float(m.group("num")), m.group("unit"))

    if v.isdigit():
        iv = int(v)
        if iv >= 10**18:  # nanoseconds
            return iv
        if iv >= 10**11:  # milliseconds
            return iv * 10**6
        return iv * 10**9  # seconds

    try:
        dt = datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"unparseable time {value!r}: use now, 24h, now-24h, "
            "ISO date/datetime, or epoch s/ms/ns"
        )
    if dt.tzinfo is None:
        dt = dt.astimezone()  # naive = local time
    return int(dt.timestamp() * 1e9)


def fmt_time(ns: str | int) -> str:
    """Loki timestamp (ns string) -> local 'YYYY-MM-DD HH:MM:SS'."""
    return time.strftime("%Y-%m-%d %H:%M:%S",
                         time.localtime(int(ns) / 1e9))


def labels_str(stream: dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in stream.items())


class LokiQuery(BaseParser):
    TOOL_NAME = "loki"
    DESCRIPTION = "Query Loki with LogQL (dump log lines)"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--query",
            required=True,
            help=(
                "LogQL expression. '@path' loads from a file; '-' reads "
                "stdin. Stages like '| json' pass through."
            ),
        )
        parser.add_argument(
            "--host",
            default=None,
            help="Override endpoint from config.",
        )
        parser.add_argument(
            "--since",
            default=None,
            help=(
                "Range start: 'now', relative duration (24h = 24h ago), "
                "'now-24h', ISO date/datetime, or epoch s/ms/ns. "
                "Default: config default_since, then 1h."
            ),
        )
        parser.add_argument(
            "--until",
            default=None,
            help="Range end (inclusive); same formats as --since (default: now).",
        )
        parser.add_argument(
            "--direction",
            choices=("backward", "forward"),
            default="backward",
            help="Return newest-first (default) or oldest-first.",
        )
        parser.add_argument(
            "--table-width",
            type=int,
            default=200,
            help="Truncate log lines to this width in --format table (default: %(default)s).",
        )

    # ------------------------------------------------------------------ #
    # Query input (@file, stdin)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _read_query(args: argparse.Namespace) -> str:
        q = args.query
        if q.startswith("@"):
            try:
                return open(q[1:], encoding="utf-8").read().strip()
            except OSError as exc:
                print(f"ERROR: cannot read query file: {exc}", file=sys.stderr)
                raise SystemExit(1)
        if q == "-":
            return sys.stdin.read().strip()
        return q

    # ------------------------------------------------------------------ #
    # HTTP
    # ------------------------------------------------------------------ #

    def _request_kwargs(self, creds: dict[str, Any], timeout: float) -> dict[str, Any]:
        kwargs: dict[str, Any] = {"timeout": timeout}
        username, password = creds.get("username"), creds.get("password")
        token = creds.get("bearer_token") or creds.get("api_key") \
            or creds.get("token")
        if username and password:
            kwargs["auth"] = (username, password)
        elif token:
            kwargs["headers"] = {"Authorization": f"Bearer {token}"}
        return kwargs

    def _query_range(
        self, base: str, query: str, start_ns: int, end_ns: int,
        limit: int, direction: str, kwargs: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Run one query_range request; return [{'stream':..., 'line':...}, ...]."""
        params: dict[str, Any] = {
            "query": query,
            "start": str(start_ns),
            "end": str(end_ns),
            "direction": direction,
        }
        if limit > 0:
            params["limit"] = str(limit)
        resp = requests.get(f"{base}/loki/api/v1/query_range",
                            params=params, **kwargs)
        if resp.status_code >= 400:
            print(f"ERROR: HTTP {resp.status_code} from {resp.url}", file=sys.stderr)
            print(resp.text[:4000], file=sys.stderr)
            resp.raise_for_status()
        data = resp.json()
        lines: list[dict[str, Any]] = []
        for stream in data.get("data", {}).get("result", []):
            stream_labels = stream.get("stream", {})
            for ts, line in stream.get("values", []):
                lines.append({"time": fmt_time(ts), "labels": labels_str(stream_labels),
                              "line": line})
        return lines

    # ------------------------------------------------------------------ #
    # Output rendering (mirrors opensearch-query)
    # ------------------------------------------------------------------ #

    def _emit(
        self, fmt: str, rows: list[dict[str, Any]], raw: dict[str, Any],
        table_width: int,
    ) -> None:
        if fmt == "json":
            print(json.dumps(raw, indent=2))
            return
        columns = ["time", "labels", "line"]
        if fmt == "csv":
            buf = io.StringIO()
            writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
            sys.stdout.write(buf.getvalue())
            return
        # table
        display = [
            {
                "time": r["time"],
                "labels": r["labels"],
                "line": r["line"][:table_width] + ("…" if len(r["line"]) > table_width else ""),
            }
            for r in rows
        ]
        table = [columns] + [[r[c] for c in columns] for r in display]
        widths = [max(len(row[i]) for row in table) for i in range(len(columns))]
        for n, row in enumerate(table):
            print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
            if n == 0:
                print("  ".join("-" * w for w in widths))

    # ------------------------------------------------------------------ #
    # Main
    # ------------------------------------------------------------------ #

    def run(self, args: argparse.Namespace) -> int:
        config = load_config(self.TOOL_NAME, override_path=args.config)
        creds = load_creds(self.TOOL_NAME, profile=args.profile)

        host = args.host or creds.get("endpoint") or config.get("endpoint")
        if not host:
            print("ERROR: No endpoint configured. Set endpoint in loki.toml "
                  "or --host.", file=sys.stderr)
            return 1
        base = host.rstrip("/")

        limit = self.resolve_limit(args, config, env_per_tool="LOKI_LIMIT")
        try:
            since_ns = to_ns(args.since or config.get("default_since") or "1h")
            until_ns = to_ns(args.until or "now")
        except ValueError as exc:
            print(f"ERROR: {exc}", file=sys.stderr)
            return 1
        if since_ns > until_ns:
            print("ERROR: --since is after --until.", file=sys.stderr)
            return 1

        try:
            query = self._read_query(args)
        except SystemExit:
            return 1
        if not query:
            print("ERROR: empty query.", file=sys.stderr)
            return 1

        if args.verbose:
            print(f"[debug] Tool: {self.TOOL_NAME}", file=sys.stderr)
            print(f"[debug] Host: {base}", file=sys.stderr)
            print(f"[debug] Query: {query}", file=sys.stderr)
            print(f"[debug] Range: {fmt_time(since_ns)} -> {fmt_time(until_ns)} "
                  f"({args.direction}, limit {limit or 'unlimited'})", file=sys.stderr)

        if args.dry_run:
            print("[DRY-RUN] Would run query_range; nothing sent.", file=sys.stderr)
            return 0

        try:
            kwargs = self._request_kwargs(creds, timeout=args.timeout)
            lines = self._query_range(
                base, query, since_ns, until_ns, limit, args.direction, kwargs,
            )
            if limit > 0 and len(lines) > limit:
                lines = lines[:limit]
            raw = {
                "query": query,
                "host": base,
                "range": {"start": fmt_time(since_ns), "end": fmt_time(until_ns)},
                "direction": args.direction,
                "count": len(lines),
                "lines": lines,
            }
            self._emit(args.format, lines, raw, args.table_width)
            return 0
        except requests.RequestException as exc:
            print(f"ERROR: request failed: {exc}", file=sys.stderr)
            return 1


def main(argv: list[str] | None = None) -> int:
    return LokiQuery().main(argv)


if __name__ == "__main__":
    sys.exit(main())
