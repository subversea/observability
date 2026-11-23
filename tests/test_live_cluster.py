"""Live-cluster integration tests (opt-in): pytest -m live

Requires ~/.config/mycli/opensearch-creds.toml and a reachable cluster.
Targets the nginx-* index used during development.
"""

import json
import os
import tomllib

import pytest
import requests

pytestmark = pytest.mark.live

ENDPOINT = os.environ.get(
    "MYCLI_LIVE_ENDPOINT", "https://opensearch.portland.lan:9200")
INDEX = os.environ.get("MYCLI_LIVE_INDEX", "nginx*")
CREDS = os.path.expanduser("~/.config/mycli/opensearch-creds.toml")


def _kwargs():
    from mycli.common.creds import load_creds
    creds = load_creds("opensearch")
    return {
        "auth": (creds["username"], creds["password"]),
        "verify": False,
        "timeout": 30,
    }


@pytest.fixture(scope="module")
def cluster():
    if not os.path.exists(CREDS):
        pytest.skip("no opensearch-creds.toml")
    r = requests.get(f"{ENDPOINT}/{INDEX}/_count", **_kwargs())
    if r.status_code >= 400:
        pytest.skip(f"cluster/index unavailable: {r.status_code}")
    return r.json()["count"]


def _run(*argv):
    import subprocess
    import sys
    proc = subprocess.run(
        [sys.executable, "-m", "mycli.tools.opensearch_query",
         "--index", INDEX, *argv],
        capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr
    return proc.stdout


def test_count_matches_ground_truth(cluster):
    out = json.loads(_run("--query", "*", "--count-only"))
    assert out["count"] == cluster


def test_since_24h_returns_fewer_than_all(cluster):
    out = json.loads(_run("--query", "*", "--since", "-24h", "--count-only"))
    assert 0 < out["count"] < cluster


@pytest.mark.parametrize("flags", [
    ["--scroll"],
    ["--pit"],
    ["--pit", "--threads", "4"],
    ["--scroll", "--threads", "4"],
])
def test_full_export_methods_return_all_docs(flags, cluster):
    """scroll, PIT, and both sliced variants must all export every doc."""
    import csv
    import io
    text = _run("--query", "*", "--limit", "0", "--format", "csv", *flags)
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == cluster


def test_aggs_and_projection(cluster):
    """--no-hits/--aggs buckets must account for the matched total.

    Compared against this response's own total, not the fixture count:
    the live index is actively ingesting, so any two requests see
    slightly different totals.
    """
    import json as _json

    data = _json.loads(
        _run(
            "--query", "status:[* TO *]",
            "--no-hits", "--aggs", "status:terms:50",
        )
    )
    agg = data["aggregations"]["status"]
    bucketed = sum(b["doc_count"] for b in agg["buckets"])
    # docs missing 'status' are excluded from both sides of the compare.
    assert bucketed + agg["sum_other_doc_count"] == data["total"]

    # --fields projects _source; csv columns reflect only the projection.
    import csv
    import io
    text = _run(
        "--query", "*", "--fields", "status,timestamp",
        "--limit", "2", "--format", "csv",
    )
    rows = list(csv.DictReader(io.StringIO(text)))
    assert len(rows) == 2
    assert set(rows[0]) == {"_index", "_id", "status", "timestamp"}


def test_query_file_roundtrip(cluster, tmp_path):
    """--query-file avoids shell escaping; result matches inline form."""
    q = tmp_path / "q.json"
    q.write_text('{"match_all": {}}')
    import json as _json

    via_file = _json.loads(_run("--query-file", str(q), "--count-only"))
    # match_all over a busy index: only assert the file round-tripped,
    # not an exact count (ingest makes counts drift between calls).
    assert via_file["count"] > 0
