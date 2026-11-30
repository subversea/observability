"""Unit tests for opensearch-query: query parsing, time window, resolvers.

All offline — no cluster needed. Live-cluster tests live in test_live_cluster.py.
"""

import pytest

from mycli.common.parser import BaseParser
from mycli.tools.opensearch_query import OpenSearchQuery


@pytest.fixture
def tool():
    return OpenSearchQuery()


def args_for(tool, extra=()):
    return tool.parse(["--index", "logs", "--query", "*", *extra])


# ---------------------------------------------------------------- ----
# --query body building
# ---------------------------------------------------------------- ----

def test_text_query_becomes_query_string(tool):
    body = tool._build_body("status:500 AND host:web*", args_for(tool), 10)
    assert body["query"] == {"query_string": {"query": "status:500 AND host:web*"}}


def test_clause_json_wrapped_in_query(tool):
    body = tool._build_body('{"match_all": {}}', args_for(tool), 10)
    assert body["query"] == {"match_all": {}}


def test_full_body_passthrough(tool):
    raw = (
        '{"query": {"match_all": {}}, "size": 5, "aggs": '
        '{"s": {"terms": {"field": "status"}}}, "sort": [{"x": "asc"}]}'
    )
    body = tool._build_body(raw, args_for(tool), 10)
    assert body["size"] == 5            # body's own size wins
    assert "aggs" in body and "sort" in body


def test_limit_applied_when_body_has_no_size(tool):
    body = tool._build_body("*", args_for(tool), 25)
    assert body["size"] == 25


def test_unlimited_limit_caps_request_at_1000(tool):
    body = tool._build_body("*", args_for(tool), 0)
    assert body["size"] == 1000


def test_invalid_json_scalar_query_errors(tool):
    with pytest.raises(SystemExit):
        tool._build_body("42", args_for(tool), 10)


# ---------------------------------------------------------------- ----
# --since / --until
# ---------------------------------------------------------------- ----

@pytest.mark.parametrize("raw,expected", [
    ("-1h", "now-1h"),
    ("1h", "now-1h"),
    ("45m", "now-45m"),
    ("7d", "now-7d"),
    ("-2.5h", "now-2.5h"),
    ("now-15m", "now-15m"),
    ("now-1h/h", "now-1h/h"),
    ("now", "now"),
    ("2026-11-01", "2026-11-01"),
    ("2026-11-17T08:00:00", "2026-11-17T08:00:00"),
    ("1763000000000", "1763000000000"),
])
def test_resolve_date(raw, expected):
    assert OpenSearchQuery._resolve_date(raw) == expected


def test_since_wraps_existing_query(tool):
    args = args_for(tool, ["--since", "-1h"])
    body = tool._build_body("status:500", args, 10)
    assert body["query"]["bool"]["must"] == [
        {"query_string": {"query": "status:500"}}]
    assert body["query"]["bool"]["filter"] == [
        {"range": {"timestamp": {"gte": "now-1h"}}}]


def test_until_only(tool):
    args = args_for(tool, ["--until", "2026-11-01"])
    body = tool._build_body("*", args, 10)
    rng = body["query"]["bool"]["filter"][0]["range"]["timestamp"]
    assert rng == {"lte": "2026-11-01"}


def test_since_and_until_range(tool):
    args = args_for(tool, ["--since", "1h", "--until", "now"])
    body = tool._build_body("*", args, 10)
    rng = body["query"]["bool"]["filter"][0]["range"]["timestamp"]
    assert rng == {"gte": "now-1h", "lte": "now"}


def test_time_field_flag_overrides(tool):
    args = args_for(tool, ["--since", "-1h", "--time-field", "@timestamp"])
    body = tool._build_body("*", args, 10)
    assert "@timestamp" in body["query"]["bool"]["filter"][0]["range"]


def test_time_field_from_config(tool):
    args = args_for(tool, ["--since", "-1h"])
    body = tool._build_body("*", args, 10, config={"timestamp_field": "ts"})
    assert "ts" in body["query"]["bool"]["filter"][0]["range"]


def test_time_range_on_body_without_query(tool):
    args = args_for(tool, ["--since", "-1h"])
    body = tool._build_body('{"size": 5}', args, 10)
    assert body["query"] == {
        "bool": {"filter": [{"range": {"timestamp": {"gte": "now-1h"}}}]}}


def test_no_time_flags_leaves_query_unwrapped(tool):
    body = tool._build_body("status:500", args_for(tool), 10)
    assert "bool" not in body["query"]


# ---------------------------------------------------------------- ----
# limit / threads resolution
# ---------------------------------------------------------------- ----

def _ns(limit=None, threads=None):
    import argparse
    return argparse.Namespace(limit=limit, threads=threads)


def test_limit_default_is_10():
    assert BaseParser.resolve_limit(_ns()) == 10


def test_limit_flag_wins(monkeypatch):
    monkeypatch.setenv("MYCLI_LIMIT", "99")
    monkeypatch.setenv("OPENSEARCH_LIMIT", "77")
    assert BaseParser.resolve_limit(_ns(limit=5)) == 5


def test_per_tool_env_beats_global_env(monkeypatch):
    monkeypatch.setenv("MYCLI_LIMIT", "99")
    monkeypatch.setenv("OPENSEARCH_LIMIT", "77")
    assert BaseParser.resolve_limit(
        _ns(), env_per_tool="OPENSEARCH_LIMIT") == 77


def test_global_env_used_when_no_per_tool(monkeypatch):
    monkeypatch.delenv("OPENSEARCH_LIMIT", raising=False)
    monkeypatch.setenv("MYCLI_LIMIT", "99")
    assert BaseParser.resolve_limit(
        _ns(), env_per_tool="OPENSEARCH_LIMIT") == 99


def test_config_fallback():
    assert BaseParser.resolve_limit(_ns(), {"default_limit": 37}) == 37


def test_env_beats_config(monkeypatch):
    monkeypatch.setenv("MYCLI_LIMIT", "5")
    assert BaseParser.resolve_limit(_ns(), {"default_limit": 37}) == 5


def test_unlimited_sentinel_passes_through(monkeypatch):
    monkeypatch.setenv("MYCLI_LIMIT", "-1")
    assert BaseParser.resolve_limit(_ns()) == -1


def test_threads_default_1():
    assert BaseParser.resolve_threads(_ns()) == 1


def test_threads_per_tool_env_beats_global(monkeypatch):
    monkeypatch.setenv("MYCLI_THREADS", "2")
    monkeypatch.setenv("OPENSEARCH_THREADS", "8")
    assert BaseParser.resolve_threads(
        _ns(), env_per_tool="OPENSEARCH_THREADS") == 8


def test_threads_flag_wins(monkeypatch):
    monkeypatch.setenv("OPENSEARCH_THREADS", "8")
    assert BaseParser.resolve_threads(
        _ns(threads=3), env_per_tool="OPENSEARCH_THREADS") == 3


def test_threads_clamped_to_at_least_1():
    assert BaseParser.resolve_threads(_ns(threads=-5)) == 1


# ---------------------------------------------------------------- ----
# Triage features: --fields, --aggs, --sort, --no-hits, query files
# ---------------------------------------------------------------- ----

def test_fields_projection(tool):
    args = args_for(tool, ["--fields", "timestamp,status"])
    body = tool._build_body("*", args, 10)
    assert body["_source"] == {"includes": ["timestamp", "status"]}


def test_aggs_shorthand(tool):
    args = args_for(tool, ["--aggs", "status:terms:5,ts:date_hist:30m"])
    body = tool._build_body("*", args, 10)
    assert body["aggregations"] == {
        "status": {"terms": {"field": "status", "size": 5}},
        "ts": {"date_histogram": {"field": "ts", "fixed_interval": "30m"}},
    }


def test_aggs_json_passthrough(tool):
    args = args_for(tool, ["--aggs", '{"x": {"cardinality": {"field": "u"}}}'])
    body = tool._build_body("*", args, 10)
    assert body["aggregations"] == {"x": {"cardinality": {"field": "u"}}}


def test_aggs_named_prefix(tool):
    args = args_for(tool, ["--aggs", "codes=status:terms:3"])
    body = tool._build_body("*", args, 10)
    assert "codes" in body["aggregations"]


def test_aggs_bad_kind_exits(tool):
    args = args_for(tool, ["--aggs", "status:histogram"])
    with pytest.raises(SystemExit):
        tool._build_body("*", args, 10)


def test_aggs_merges_with_full_body_aggs(tool):
    raw = '{"query": {"match_all": {}}, "aggs": {"a": {"terms": {"field": "x"}}}}'
    args = args_for(tool, ["--aggs", "b:terms"])
    body = tool._build_body(raw, args, 10)
    assert set(body["aggregations"]) == {"a", "b"}
    assert "aggs" not in body  # normalized away


def test_sort_specs(tool):
    # '=' form required when the spec starts with '-' (argparse otherwise
    # reads '-timestamp' as another flag).
    args = args_for(tool, ["--sort=-timestamp,status:asc,+host"])
    body = tool._build_body("*", args, 10)
    assert body["sort"] == [
        {"timestamp": "desc"},
        {"status": "asc"},
        {"host": "asc"},
    ]


def test_sort_bad_order_exits(tool):
    args = args_for(tool, ["--sort", "timestamp:sideways"])
    with pytest.raises(SystemExit):
        tool._build_body("*", args, 10)


def test_sort_overrides_body_sort_with_flag(tool):
    raw = '{"query": {"match_all": {}}, "sort": [{"x": "asc"}]}'
    args = args_for(tool, ["--sort=-y"])
    body = tool._build_body(raw, args, 10)
    assert body["sort"] == [{"y": "desc"}]


def test_no_hits_forces_size_zero(tool):
    args = args_for(tool, ["--no-hits", "--limit", "50"])
    body = tool._build_body("*", args, 50)
    assert body["size"] == 0


def test_query_file_input(tool, tmp_path):
    q = tmp_path / "q.json"
    q.write_text('{"term": {"status": "error"}}')
    args = tool.parse(["--index", "logs", "--query-file", str(q)])
    body = tool._build_body(tool._read_query(args), args, 10)
    assert body["query"] == {"term": {"status": "error"}}


def test_query_at_file(tool, tmp_path):
    q = tmp_path / "q.txt"
    q.write_text("status:500")
    args = tool.parse(["--index", "logs", "--query", f"@{q}"])
    assert tool._read_query(args) == "status:500"


def test_query_stdin(tool, monkeypatch):
    import io
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO("host:web1"))
    args = tool.parse(["--index", "logs", "--query", "-"])
    assert tool._read_query(args) == "host:web1"


def test_query_or_query_file_required(tool):
    with pytest.raises(SystemExit):
        tool.parse(["--index", "logs"])


def test_query_and_query_file_are_exclusive(tool, tmp_path):
    with pytest.raises(SystemExit):
        tool.parse(
            ["--index", "logs", "--query", "*", "--query-file", str(tmp_path)]
        )


def test_pit_sort_tiebreaker(tool):
    # No user sort -> tie-breaker alone.
    assert tool._pit_sort({}) == [{"_shard_doc": "asc"}]
    # User sort gets '_shard_doc' appended (the search_after quirk fix).
    assert tool._pit_sort({"sort": [{"timestamp": "desc"}]}) == [
        {"timestamp": "desc"},
        {"_shard_doc": "asc"},
    ]
    # Already tie-broken -> untouched.
    body = {"sort": [{"timestamp": "desc"}, {"_shard_doc": "asc"}]}
    assert tool._pit_sort(body) == [{"timestamp": "desc"}, {"_shard_doc": "asc"}]

def test_request_kwargs_mtls_and_ca_bundle(tool):
    creds = {
        "client_cert": "/tmp/client.crt",
        "client_key": "/tmp/client.key",
        "ca_cert": "/tmp/ca.pem",
        "bearer_token": "tok-123",
    }
    kw = tool._request_kwargs(creds, config={}, timeout=15.0)
    assert kw["cert"] == ("/tmp/client.crt", "/tmp/client.key")
    assert kw["verify"] == "/tmp/ca.pem"
    assert kw["headers"] == {"Authorization": "Bearer tok-123"}
    assert kw["timeout"] == 15.0
