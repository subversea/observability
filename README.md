# mycli

Shared CLI tool library and tool implementations.

## Structure

```
mycli/
├── pyproject.toml          # Package config (setuptools)
├── mycli/
│   ├── common/
│   │   ├── parser.py       # BaseParser — shared CLI flags
│   │   ├── config.py       # TOML config loading (per-tool files)
│   │   └── creds.py        # Profile-based credentials (env override, vault shim)
│   └── tools/
│       ├── opensearch_query.py
│       └── opentelemetry_query.py
└── tests/
    ├── test_parser.py
    └── test_config.py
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
