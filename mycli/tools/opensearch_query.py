"""OpenSearch query tool.

Usage
-----
    opensearch-query --index mylogs --query '{"match_all":{}}'
    opensearch-query --index mylogs --query '{"term":{"status":"error"}}' --limit 50 --format table
    opensearch-query --index mylogs --query 'status:error AND host:web1' --scroll
    opensearch-query --index nginx-* --query 'status:500' --since -1h --until now --count-only
    opensearch-query --index nginx-* --query '*' --pit --limit 0 --threads 4 --format csv > day.csv
    opensearch-query --index nginx-* --query @complex-dsl.json --limit 50
    opensearch-query --index nginx-* --query '*' --no-hits --aggs 'status:terms:20,@timestamp:date_hist:1h'
    opensearch-query --index nginx-* --query '*' --fields 'timestamp,status,request' --sort=-timestamp --limit 50 --format table
    opensearch-query --index mylogs --query '...' --profile monitoring

The --query value is interpreted in three ways:

1. Full search body  — a JSON object containing keys like "query",
   "aggregations", "sort", "size" is sent to _search verbatim.
2. Query clause      — a JSON object without those keys (e.g.
   '{"match_all":{}}', '{"term":{"status":"error"}}') is wrapped as
   {"query": <clause>}.
3. Plain text        — anything that isn't JSON becomes a query_string
   search ("status:error AND foo").

The query text itself may come inline, from a file ('--query @file.json'
or '--query-file PATH', no shell escaping needed), or from stdin
('--query -').

Config:  ~/.config/mycli/opensearch.toml        (endpoint, verify_certs,
         timestamp_field, default_limit, default_threads)
Creds:   ~/.config/mycli/opensearch-creds.toml  ([default] username/password
         or api_key; env MYCLI_OPENSEARCH_CRED_* overrides per key)
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import requests

from mycli.common.config import load_config
from mycli.common.creds import load_creds
from mycli.common.parser import BaseParser

# Keys that mark a JSON object as a full _search request body.
BODY_KEYS = {
    "query", "aggregations", "aggs", "sort", "size", "from", "_source",
    "stored_fields", "script_fields", "post_filter", "highlight", "collapse",
    "search_after", "track_total_hits", "timeout", "min_score",
}

# Relative date-math shorthand: 45m, -2h, 7d ... (OpenSearch units).
_REL_DATE_RE = re.compile(r"^-?\d+(?:\.\d+)?[yMwdhHms]+$")


class OpenSearchQuery(BaseParser):
    TOOL_NAME = "opensearch"
    DESCRIPTION = "Query an OpenSearch cluster"

    def add_arguments(self, parser: argparse.ArgumentParser) -> None:
        parser.add_argument(
            "--index",
            required=True,
            help="Index or index pattern to query.",
        )
        qgroup = parser.add_mutually_exclusive_group(required=True)
        qgroup.add_argument(
            "--query",
            help=(
                "OpenSearch query DSL (JSON string) or text to search. "
                "'@path' loads from a file; '-' reads stdin."
            ),
        )
        qgroup.add_argument(
            "--query-file",
            metavar="PATH",
            help="Load the query/DSL from a file (avoids shell escaping).",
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
            help="Scroll/PIT context keepalive (default: %(default)s).",
        )
        parser.add_argument(
            "--pit",
            action="store_true",
            help=(
                "Deep paging via point-in-time + search_after (preferred over "
                "--scroll for large exports; supports --threads slicing)."
            ),
        )
        parser.add_argument(
            "--since",
            default=None,
            help=(
                "Time-window start: ISO date, 'now-1h', or relative shorthand "
                "(-1h or 1h both mean 1 hour ago). Adds a range filter."
            ),
        )
        parser.add_argument(
            "--until",
            default=None,
            help="Time-window end (inclusive); same formats as --since.",
        )
        parser.add_argument(
            "--time-field",
            default=None,
            help=(
                "Field for --since/--until (default: 'timestamp'; override "
                "with timestamp_field in opensearch.toml)."
            ),
        )
        parser.add_argument(
            "--count-only",
            action="store_true",
            help="Return only the match count (uses _count).",
        )
        parser.add_argument(
            "--fields",
            default=None,
            help=(
                "Comma-separated _source fields to return (projection; "
                "big payload win on wide documents, e.g. 'timestamp,status')."
            ),
        )
        parser.add_argument(
            "--aggs",
            default=None,
            help=(
                "Aggregations: JSON object, '@file', or shorthand list of "
                "'field:terms[:size]' / 'field:date_hist[:interval]' "
                "(comma-separated, optional 'name=' prefix)."
            ),
        )
        parser.add_argument(
            "--sort",
            metavar="SPEC",
            help=(
                "Sort spec: 'field:desc,other:asc' or '-field,+field'. "
                "Start the value with '-'? use --sort=-field (the '=' form) "
                "so argparse doesn't read it as another flag. "
                "PIT paging appends a '_shard_doc' tiebreaker automatically."
            ),
        )
        parser.add_argument(
            "--no-hits",
            action="store_true",
            help=(
                "size 0: run the query/aggregations without fetching any "
                "_source documents."
            ),
        )

    # ------------------------------------------------------------------ #
    # Query interpretation
    # ------------------------------------------------------------------ #

    def _build_body(
        self, raw_query: str, args: argparse.Namespace, limit: int,
        config: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Turn --query into a _search request body."""
        try:
            parsed = json.loads(raw_query)
        except json.JSONDecodeError:
            parsed = None

        if isinstance(parsed, dict):
            if BODY_KEYS & parsed.keys():
                body = dict(parsed)  # full search body
            else:
                body = {"query": parsed}  # single query clause
        elif parsed is None:
            body = {"query": {"query_string": {"query": raw_query}}}
        else:
            print("ERROR: --query JSON must be an object.", file=sys.stderr)
            raise SystemExit(1)

        self._apply_time_range(body, args, config)
        self._apply_projection(body, args)
        self._apply_sort(body, args)
        self._apply_aggs(body, args)
        if getattr(args, "no_hits", False):
            body["size"] = 0  # beats the resolved limit; aggs/count triage

        # Resolved limit wins only when the body doesn't set size itself.
        # ES caps a single request at 1000 hits; unlimited relies on --scroll.
        body.setdefault("size", min(limit, 1000) if limit > 0 else 1000)
        return body

    # ------------------------------------------------------------------ #
    # Time window (--since / --until)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _resolve_date(value: str) -> str:
        """Normalize a --since/--until value to OpenSearch date math."""
        v = value.strip()
        if v.lower().startswith("now"):
            return v  # already date math: now, now-15m, now-1h/h...
        if _REL_DATE_RE.match(v):
            # "-1h" and "1h" both read as "1 hour ago" -> now-1h
            return f"now{v}" if v.startswith("-") else f"now-{v}"
        return v  # ISO date, ISO datetime, or epoch millis passed through

    def _apply_time_range(
        self, body: dict[str, Any], args: argparse.Namespace,
        config: dict[str, Any] | None,
    ) -> None:
        """Wrap body['query'] with a bool filter for --since/--until."""
        if not (args.since or args.until):
            return
        field = (
            args.time_field
            or (config or {}).get("timestamp_field")
            or "timestamp"
        )
        rng: dict[str, str] = {}
        if args.since:
            rng["gte"] = self._resolve_date(args.since)
        if args.until:
            rng["lte"] = self._resolve_date(args.until)
        clause = {"range": {field: rng}}
        existing = body.get("query")
        if existing is None:
            body["query"] = {"bool": {"filter": [clause]}}
        else:
            body["query"] = {"bool": {"must": [existing], "filter": [clause]}}

    # ------------------------------------------------------------------ #
    # Query input sources (@file, --query-file, stdin)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _read_query(args: argparse.Namespace) -> str:
        """Resolve --query / --query-file / '-' stdin into raw text."""
        path: str | None = None
        if args.query_file:
            path = args.query_file
        elif args.query.startswith("@"):
            path = args.query[1:]
        if path is not None:
            try:
                return open(path, encoding="utf-8").read()
            except OSError as exc:
                print(f"ERROR: cannot read query file: {exc}", file=sys.stderr)
                raise SystemExit(1)
        if args.query == "-":
            return sys.stdin.read()
        return args.query

    # ------------------------------------------------------------------ #
    # Projection (--fields), sort (--sort), aggregations (--aggs)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _apply_projection(body: dict[str, Any], args: argparse.Namespace) -> None:
        if not args.fields:
            return
        fields = [f.strip() for f in args.fields.split(",") if f.strip()]
        if fields:
            body["_source"] = {"includes": fields}

    @staticmethod
    def _parse_sort(spec: str) -> list[dict[str, str]]:
        """'a:desc,b,+c,-d' -> [{'a':'desc'}, {'b':'asc'}, ...]."""
        out: list[dict[str, str]] = []
        for token in spec.split(","):
            token = token.strip()
            if not token:
                continue
            field, order = token, "asc"
            if token.startswith("-"):
                field, order = token[1:], "desc"
            elif token.startswith("+"):
                field = token[1:]
            elif ":" in token:
                field, _, order = token.partition(":")
                order = order.strip().lower()
                if order not in ("asc", "desc"):
                    print(
                        f"ERROR: bad sort order in {token!r}; use asc or desc.",
                        file=sys.stderr,
                    )
                    raise SystemExit(1)
            out.append({field.strip(): order})
        if not out:
            print("ERROR: --sort given but nothing to parse.", file=sys.stderr)
            raise SystemExit(1)
        return out

    @classmethod
    def _apply_sort(cls, body: dict[str, Any], args: argparse.Namespace) -> None:
        if not args.sort:
            return
        if "sort" in body:
            print(
                "[warn] --sort overrides 'sort' set in the query body.",
                file=sys.stderr,
            )
        body["sort"] = cls._parse_sort(args.sort)

    @staticmethod
    def _parse_aggs(spec: str) -> dict[str, Any]:
        """JSON object, '@file', or 'field:terms[:N],field:date_hist[:ivl]'."""
        text = spec
        if spec.startswith("@"):
            try:
                text = open(spec[1:], encoding="utf-8").read()
            except OSError as exc:
                print(f"ERROR: cannot read --aggs file: {exc}", file=sys.stderr)
                raise SystemExit(1)
        if text.strip().startswith("{"):
            try:
                parsed = json.loads(text)
            except json.JSONDecodeError as exc:
                print(f"ERROR: --aggs JSON invalid: {exc}", file=sys.stderr)
                raise SystemExit(1)
            if not isinstance(parsed, dict):
                print("ERROR: --aggs JSON must be an object.", file=sys.stderr)
                raise SystemExit(1)
            return parsed
        aggs: dict[str, Any] = {}
        for token in spec.split(","):
            token = token.strip()
            if not token:
                continue
            name, _, token = token.partition("=") if "=" in token.split(":")[0] else ("", "", token)
            name = name.strip()
            parts = [p.strip() for p in token.split(":")]
            if len(parts) < 2 or len(parts) > 3:
                print(
                    f"ERROR: bad --aggs token {token!r}; use "
                    "field:terms[:size] or field:date_hist[:interval].",
                    file=sys.stderr,
                )
                raise SystemExit(1)
            field, kind = parts[0], parts[1].lower()
            arg = parts[2] if len(parts) == 3 else None
            if kind == "terms":
                defn: dict[str, Any] = {
                    "terms": {"field": field, "size": int(arg or 10)}
                }
            elif kind in ("date_hist", "date_histogram"):
                defn = {
                    "date_histogram": {
                        "field": field,
                        "fixed_interval": arg or "1h",
                    }
                }
            else:
                print(
                    f"ERROR: unknown --aggs kind {kind!r}; "
                    "use 'terms' or 'date_hist'.",
                    file=sys.stderr,
                )
                raise SystemExit(1)
            key = name or field
            if key in aggs:
                key = f"{key}_{kind}"
            aggs[key] = defn
        if not aggs:
            print("ERROR: --aggs given but nothing to parse.", file=sys.stderr)
            raise SystemExit(1)
        return aggs

    @classmethod
    def _apply_aggs(cls, body: dict[str, Any], args: argparse.Namespace) -> None:
        if not args.aggs:
            return
        new = cls._parse_aggs(args.aggs)
        existing = body.pop("aggs", None) or body.pop("aggregations", None)
        if existing:
            print(
                "[warn] --aggs merges into 'aggregations' from the query body.",
                file=sys.stderr,
            )
            body["aggregations"] = {**existing, **new}
        else:
            body["aggregations"] = new

    @staticmethod
    def _pit_sort(body: dict[str, Any]) -> list[dict[str, Any]]:
        """Sort array for PIT/search_after paging, with '_shard_doc'
        appended as the tie-breaker so no hits are skipped or repeated
        when the user sort has duplicates (the classic search_after quirk).
        """
        raw = body.get("sort") or []
        norm: list[dict[str, Any]] = [
            {s: "asc"} if isinstance(s, str) else s
            for s in raw
            if isinstance(s, (str, dict))
        ]
        if not norm:
            norm = [{"_shard_doc": "asc"}]
        elif not any("_shard_doc" in s for s in norm if isinstance(s, dict)):
            norm = norm + [{"_shard_doc": "asc"}]
        return norm

    # ------------------------------------------------------------------ #
    # HTTP helpers
    # ------------------------------------------------------------------ #

    def _request_kwargs(
        self, creds: dict[str, Any], config: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        # CA bundle path (str) overrides boolean verify_certs
        ca_cert = creds.get("ca_cert") or config.get("ca_cert")
        verify: bool | str = ca_cert if ca_cert else bool(config.get("verify_certs", False))

        if verify is False:
            import urllib3
            urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)

        kwargs: dict[str, Any] = {"verify": verify, "timeout": timeout}

        # Client certificate auth (mTLS)
        client_cert = creds.get("client_cert")
        client_key = creds.get("client_key")
        if client_cert and client_key:
            kwargs["cert"] = (client_cert, client_key)
        elif client_cert:  # combined PEM containing cert + private key
            kwargs["cert"] = client_cert

        # Basic / API Key / Bearer auth (can coexist with mTLS if proxy requires both)
        username = creds.get("username")
        password = creds.get("password")
        api_key = creds.get("api_key")
        bearer_token = creds.get("bearer_token") or creds.get("token")
        if username and password:
            kwargs["auth"] = (username, password)
        elif api_key:
            kwargs["headers"] = {"Authorization": f"ApiKey {api_key}"}
        elif bearer_token:
            kwargs["headers"] = {"Authorization": f"Bearer {bearer_token}"}

        return kwargs

    def _do_search(
        self, url: str, body: dict[str, Any], kwargs: dict[str, Any]
    ) -> dict[str, Any]:
        resp = requests.post(url, json=body, **kwargs)
        if resp.status_code >= 400:
            print(f"ERROR: HTTP {resp.status_code} from {url}", file=sys.stderr)
            print(resp.text[:4000], file=sys.stderr)
            resp.raise_for_status()
        return resp.json()

    def _scroll_search(
        self, base: str, body: dict[str, Any], kwargs: dict[str, Any],
        limit: int, scroll_time: str, verbose: bool, index: str,
        slice_id: int | None = None, slice_max: int | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Collect hits via scroll until `limit` reached or exhausted.

        limit <= 0 means unlimited: scroll until the index is exhausted.
        slice_id/slice_max enable sliced scroll (one context per slice,
        used for --threads parallelism).

        Returns (hits, aggregations-or-None). Aggregations from a sliced
        run cover only that slice — the caller must not merge them.
        """
        if slice_max:
            body = body | {"slice": {"id": slice_id, "max": slice_max}}
        first = self._do_search(
            f"{base}/{index}/_search",
            body,
            kwargs | {"params": {"scroll": scroll_time}},
        )
        scroll_id = first.get("_scroll_id")
        aggs = first.get("aggregations")
        hits = list(first.get("hits", {}).get("hits", []))
        try:
            while (limit <= 0 or len(hits) < limit) and scroll_id:
                batch = self._do_search(
                    f"{base}/_search/scroll",
                    {"scroll_id": scroll_id, "scroll": scroll_time},
                    kwargs,
                )
                scroll_id = batch.get("_scroll_id", scroll_id)
                page = batch.get("hits", {}).get("hits", [])
                if not page:
                    break
                hits.extend(page)
                if verbose:
                    print(f"[debug] scrolled: {len(hits)} hits so far", file=sys.stderr)
        finally:
            if scroll_id:
                try:
                    requests.delete(
                        f"{base}/_search/scroll",
                        json={"scroll_id": [scroll_id]},
                        **kwargs,
                    )
                except requests.RequestException:
                    pass  # context expires on its own
        return (hits if limit <= 0 else hits[:limit]), aggs

    def _pit_search(
        self, base: str, body: dict[str, Any], kwargs: dict[str, Any],
        limit: int, keep_alive: str, verbose: bool, index: str,
        slice_id: int | None = None, slice_max: int | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Collect hits via point-in-time + search_after (stateless paging).

        Preferred over scroll for large exports: no scroll contexts held on
        the coordinators, and search_after requests are independent so they
        slice cleanly for --threads.
        """
        resp = requests.post(
            f"{base}/{index}/_search/point_in_time",
            params={"keep_alive": keep_alive},
            json={},
            **kwargs,
        )
        if resp.status_code >= 400:
            print(
                f"ERROR: HTTP {resp.status_code} creating PIT: "
                f"{resp.text[:2000]}",
                file=sys.stderr,
            )
            resp.raise_for_status()
        pit_id = resp.json()["pit_id"]

        # 'from'/'size' are invalid in PIT searches; we page with our own batch size.
        search_body = {
            k: v for k, v in body.items() if k not in ("from", "size")
        }
        sort = self._pit_sort(search_body)
        if slice_max:
            search_body["slice"] = {"id": slice_id, "max": slice_max}
        batch = min(limit, 1000) if limit > 0 else 1000

        hits: list[dict[str, Any]] = []
        aggs: dict[str, Any] | None = None
        search_after: list[Any] | None = None
        try:
            while limit <= 0 or len(hits) < limit:
                req = search_body | {
                    "size": batch,
                    "pit": {"id": pit_id, "keep_alive": keep_alive},
                    "sort": sort,
                }
                if search_after is not None:
                    req["search_after"] = search_after
                data = self._do_search(f"{base}/_search", req, kwargs)
                if aggs is None:
                    aggs = data.get("aggregations")
                page = data.get("hits", {}).get("hits", [])
                if not page:
                    break
                hits.extend(page)
                search_after = page[-1].get("sort")
                pit_id = data.get("pit_id", pit_id)  # PIT ids can rotate
                if search_after is None:
                    break
                if verbose:
                    print(
                        f"[debug] search_after: {len(hits)} hits so far",
                        file=sys.stderr,
                    )
        finally:
            try:
                requests.delete(
                    f"{base}/_search/point_in_time",
                    json={"pit_id": [pit_id]},
                    **kwargs,
                )
            except requests.RequestException:
                pass  # PIT expires on its own via keep_alive
        return (hits if limit <= 0 else hits[:limit]), aggs

    @staticmethod
    def _parallel_collect(n: int, worker) -> list[dict[str, Any]]:
        """Run worker(i) for i in range(n) on a thread pool; merge hits."""
        with ThreadPoolExecutor(max_workers=n) as pool:
            futures = [pool.submit(worker, i) for i in range(n)]
            out: list[dict[str, Any]] = []
            for fut in futures:
                out.extend(fut.result())
        return out

    # ------------------------------------------------------------------ #
    # Output rendering
    # ------------------------------------------------------------------ #

    @staticmethod
    def _flatten(hit: dict[str, Any]) -> dict[str, Any]:
        row = {"_index": hit.get("_index"), "_id": hit.get("_id")}
        src = hit.get("_source") or {}
        for k, v in src.items():
            row[k] = v if not isinstance(v, (dict, list)) else json.dumps(v)
        return row

    def _emit(self, fmt: str, columns: list[str], rows: list[dict[str, Any]], raw: Any) -> None:
        if fmt == "json":
            print(json.dumps(raw, indent=2))
            return
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
        text = buf.getvalue()
        if fmt == "csv":
            sys.stdout.write(text)
            return
        # table: fixed-width columns
        table = [columns] + [[str(r.get(c, "")) for c in columns] for r in rows]
        widths = [max(len(row[i]) for row in table) for i in range(len(columns))]
        for n, row in enumerate(table):
            print("  ".join(cell.ljust(widths[i]) for i, cell in enumerate(row)).rstrip())
            if n == 0:
                print("  ".join("-" * w for w in widths))

    # ------------------------------------------------------------------ #
    # Main
    # ------------------------------------------------------------------ #

    def run(self, args: argparse.Namespace) -> int:
        # Load config + creds
        config = load_config(self.TOOL_NAME, override_path=args.config)
        creds = load_creds(self.TOOL_NAME, profile=args.profile)

        # Resolve endpoint
        host = args.host or creds.get("endpoint") or config.get("endpoint")
        if not host:
            print("ERROR: No endpoint configured. Set endpoint in config or --host.", file=sys.stderr)
            return 1

        kwargs = self._request_kwargs(creds, config=config, timeout=args.timeout)

        base = host.rstrip("/")
        limit = self.resolve_limit(args, config, env_per_tool="OPENSEARCH_LIMIT")
        threads = self.resolve_threads(args, config, env_per_tool="OPENSEARCH_THREADS")

        # --count-only shortcut
        if args.count_only:
            try:
                body = self._build_body(self._read_query(args), args, limit, config)
                count_body = {"query": body.get("query", {"match_all": {}})}
                resp = requests.post(
                    f"{base}/{args.index}/_count", json=count_body, **kwargs
                )
                if resp.status_code >= 400:
                    print(f"ERROR: HTTP {resp.status_code}: {resp.text[:2000]}", file=sys.stderr)
                    return 1
                print(json.dumps(resp.json(), indent=2))
                return 0
            except requests.RequestException as exc:
                print(f"ERROR: request failed: {exc}", file=sys.stderr)
                return 1

        try:
            body = self._build_body(self._read_query(args), args, limit, config)
        except SystemExit:
            return 1

        if args.verbose:
            print(f"[debug] Tool: {self.TOOL_NAME}", file=sys.stderr)
            print(f"[debug] Host: {base}", file=sys.stderr)
            print(f"[debug] Index: {args.index}", file=sys.stderr)
            print(f"[debug] Profile: {args.profile or 'default'}", file=sys.stderr)
            print(f"[debug] Body: {json.dumps(body)}", file=sys.stderr)

        if args.dry_run:
            print("[DRY-RUN] Skipped actual request.", file=sys.stderr)
            return 0

        try:
            aggs = None
            if args.no_hits:
                # Aggs/count triage: one size-0 request; nothing to page.
                data = self._do_search(
                    f"{base}/{args.index}/_search", body | {"size": 0}, kwargs
                )
                aggs = data.get("aggregations")
                hits = []
                tot = data.get("hits", {}).get("total", {})
                total = tot.get("value", tot) if isinstance(tot, dict) else tot
            elif args.pit or args.scroll:
                method = self._pit_search if args.pit else self._scroll_search
                if threads > 1:
                    # Slices are independent contexts/requests run in
                    # parallel. Each takes a fair share of a bounded limit.
                    per = -(-limit // threads) if limit > 0 else 0
                    hits = self._parallel_collect(threads, lambda i: method(
                        base, body, kwargs, per, args.scroll_time,
                        args.verbose, args.index, i, threads,
                    )[0])  # drop slice-local aggs: each covers one slice only
                    if "aggregations" in body:
                        # Slice-local aggregations are partial; fetch global
                        # ones with one extra size-0 request instead.
                        aggs = self._do_search(
                            f"{base}/{args.index}/_search",
                            body | {"size": 0}, kwargs,
                        ).get("aggregations")
                    if limit > 0:
                        hits = hits[:limit]
                    if args.verbose:
                        print(
                            f"[debug] {threads} slices merged: "
                            f"{len(hits)} hits",
                            file=sys.stderr,
                        )
                else:
                    hits, aggs = method(
                        base, body, kwargs, limit, args.scroll_time,
                        args.verbose, args.index,
                    )
                total = len(hits)
            else:
                data = self._do_search(f"{base}/{args.index}/_search", body, kwargs)
                aggs = data.get("aggregations")
                hits = data.get("hits", {}).get("hits", []) or []
                tot = data.get("hits", {}).get("total", {})
                total = tot.get("value", tot) if isinstance(tot, dict) else tot
                if limit <= 0:
                    print(
                        "[warn] unlimited limit without --scroll/--pit: "
                        "OpenSearch returns at most 1000 hits per request; "
                        "add --pit (preferred) or --scroll for a full export.",
                        file=sys.stderr,
                    )

            rows = [self._flatten(h) for h in hits]
            columns: list[str] = []
            for r in rows:
                for k in r:
                    if k not in columns:
                        columns.append(k)

            if args.verbose or args.scroll:
                print(f"[debug] total matches: {total}, returned: {len(rows)}", file=sys.stderr)

            if args.format == "json":
                out: dict[str, Any] = {"total": total, "hits": hits}
                if aggs:
                    out["aggregations"] = aggs
                self._emit("json", columns, rows, out)
            else:
                self._emit(args.format, columns, rows, None)
                if aggs and not rows:
                    # --no-hits triage in csv/table: buckets as JSON.
                    print(json.dumps(aggs, indent=2))
            return 0

        except requests.RequestException as exc:
            print(f"ERROR: request failed: {exc}", file=sys.stderr)
            return 1


def main(argv: list[str] | None = None) -> int:
    return OpenSearchQuery().main(argv)


if __name__ == "__main__":
    sys.exit(main())
