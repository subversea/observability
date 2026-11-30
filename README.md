# mycli

Shared CLI tool library and tool implementations. One `BaseParser` gives every
tool the same flags, profile-based config/credentials, and output formats;
each tool is a small module with a console entry point.

<!--
  After pushing to GitHub, replace the "Testing" note below with a live badge:

  [![CI](https://github.com/<owner>/mycli/actions/workflows/ci.yml/badge.svg)](https://github.com/<owner>/mycli/actions/workflows/ci.yml)
-->

## Tools

| Tool | Entry point | What it does |
|---|---|---|
| OpenSearch query | `opensearch-query` | Search OpenSearch with full-DSL, query-string, or file/stdin input; scroll/PIT pagination, aggregations, field projection |
| Loki query | `loki-query` | Dump log lines from Loki with LogQL (inline, `@file`, or stdin) and flexible time-range parsing |
| Alert manager | `alert-manager` | Manage OpenSearch Alerting monitors from YAML manifests: deploy, list, get, delete, clear alert instances |

All tools support `--format json|table|csv`, `--verbose`, `--dry-run`, and
profile-based config.

```bash
opensearch-query --index nginx-* --query 'status:500' --limit 50 --format table
loki-query --query '{source="cli"}' --since 48h --limit 200
alert-manager deploy --file examples/pve_high_cpu.yaml --dry-run
```

## Installation

```bash
git clone <this-repo> mycli && cd mycli
./install.sh
```

`install.sh` creates a private venv under `/usr/local/share/mycli`, pip-installs
this checkout into it, and drops self-contained shims into `/usr/local/bin`.
Nothing to activate — the tools just work, and each reports its installed
stamp via `--version` (e.g. `opensearch-query (mycli) 0.1.0+g<commit>`).

Useful options:

```bash
./install.sh --tools opensearch-query,loki-query  # install a subset
./install.sh --prefix ~/opt/mycli                 # user-local install (no sudo)
./install.sh --check                              # exit 2 on drift (Ansible hook)
./install.sh --dry-run                            # show what would happen
```

For development, a plain editable install works too: `pip install -e .[dev]`.

## Config files

Tool config: `~/.config/mycli/<tool_name>.toml`

```toml
endpoint = "https://example.com"
threads = 4
```

Credentials: `~/.config/mycli/<tool_name>-creds.toml`

```toml
[default]
username = "admin"
password = "secret"

[staging]
username = "staging-admin"
password = "..."
```

Env-var overrides: `MYCLI_<TOOL>_CRED_<KEY>` (e.g. `MYCLI_OPENSEARCH_CRED_USERNAME`).

**Never commit `*-creds.toml` files** — they contain secrets and live outside
the repo by design.

## Shared flags

All tools get these via `BaseParser`:

| Flag | Default | Description |
|---|---|---|
| `--format` | `json` | Output format: json, table, csv |
| `--links` | `osc8` | URL encoding: osc8, raw, none |
| `--verbose` | | Debug output |
| `--dry-run` | | Print actions without executing |
| `--force` | | Skip confirmation prompts |
| `--limit` | `10` | Max results |
| `--threads` | `1` | Concurrency |
| `--timeout` | `30` | Request timeout (seconds) |
| `--profile` | `default` | Creds/profile name |
| `--config` | | Override config file path |

## Testing

```bash
pytest            # unit tests; live-cluster tests are excluded by default
pytest -m live    # live tests — require a reachable OpenSearch cluster
                  # (MYCLI_LIVE_ENDPOINT, MYCLI_LIVE_INDEX, creds file)
```

CI runs the same unit suite on every push/PR (`.github/workflows/ci.yml`).

## Structure

```
mycli/
├── pyproject.toml                     # Package config (setuptools)
├── install.sh                         # venv + shim installer
├── mycli/
│   ├── common/
│   │   ├── parser.py                  # BaseParser — shared CLI flags
│   │   ├── config.py                  # TOML config loading (per-tool files)
│   │   ├── creds.py                   # Profile-based credentials (env override)
│   │   ├── channels.py                # Notification channel registry (TOML)
│   │   └── version.py                 # --version stamping
│   └── tools/
│       ├── opensearch_query.py        # opensearch-query
│       ├── loki_query.py              # loki-query
│       └── alert_manager.py           # alert-manager
├── examples/
│   └── pve_high_cpu.yaml              # Sample alert manifest
├── tests/
│   ├── test_parser.py
│   ├── test_config.py
│   ├── test_creds.py
│   ├── test_opensearch_query.py
│   ├── test_alert_manager.py
│   └── test_live_cluster.py           # @pytest.mark.live — hits a real cluster
└── opensearch_alert_manager_specification.md
```

## Adding a new tool

1. Create `mycli/tools/<tool_name>.py`
2. Subclass `BaseParser`:

```python
from mycli.common.parser import BaseParser
from mycli.common.config import load_config
from mycli.common.creds import load_creds

class MyTool(BaseParser):
    TOOL_NAME = "mytool"
    DESCRIPTION = "What this tool does"

    def add_arguments(self, parser):
        parser.add_argument("--my-flag", help="Tool-specific option")

    def run(self, args):
        config = load_config(self.TOOL_NAME, override_path=args.config)
        creds = load_creds(self.TOOL_NAME, profile=args.profile)
        # ... do the work ...
        return 0
```

3. Add entry point in `pyproject.toml`:

```toml
[project.scripts]
mytool-cli = "mycli.tools.my_tool:main"
```

4. Add tests in `tests/`.
