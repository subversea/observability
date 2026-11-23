# Technical Specification: `opensearch-alert-manager` (`mycli` Sub-tool)

## 1. Overview
`opensearch-alert-manager` is a custom CLI tool built on top of the `mycli` base framework. Its purpose is to programmatically manage OpenSearch monitors and triggers via GitOps principles, using a clean hybrid configuration format (YAML for human-facing metadata/thresholds and raw JSON via block scalars for native OpenSearch query payloads). This eliminates the need to interact with the cumbersome OpenSearch Dashboards alerting UI and drastically reduces token overhead for LLM-driven infrastructure automation.

---

## 2. Configuration & Directory Structure

### 2.1 Config File Path
* Tool Configuration: `~/.config/mycli/alert-manager.toml`
* Credentials File: `~/.config/mycli/alert-manager--creds.toml`
* Environment Overrides: `MYCLI_ALERT_MANAGER_CRED_USERNAME`, `MYCLI_ALERT_MANAGER_CRED_PASSWORD`, etc.

### 2.2 Base Configuration Schema (`alert-manager.toml`)
```toml
endpoint = "https://opensearch.portland.lan:9200"
verify_certs = false
default_index = "pve-logs-*"
```

---

## 3. Alert Definition File Format (YAML)

Alerts are defined as declarative YAML manifests. The query payload is embedded as a raw literal block scalar (`|`) to ensure linters (`yamllint`) ignore interior JSON syntax while preserving zero-friction copy-pasting from OpenSearch Dev Tools.

### Example Manifest: `alerts/pve_high_cpu.yaml`
```yaml
name: "pve-high-cpu-alert"
severity: "warning"
index: "pve-logs-*"
schedule:
  interval: 5
  unit: "minutes"

trigger:
  threshold: 90
  operator: "greater_than"
  # Literal block scalar keeps linters happy and preserves raw JSON
  query: |
    {
      "size": 0,
      "query": {
        "bool": {
          "filter": [
            {
              "range": {
                "cpu_usage_pct": {
                  "gte": 90
                }
              }
            }
          ]
        }
      }
    }

notifications:
  channels:
    - "pagerduty-ops"
    - "discord-alerts"
```

---

## 4. Python Implementation Sketch (`mycli/tools/alert_manager.py`)

```python
import json
import yaml
import requests
from mycli.common.parser import BaseParser
from mycli.common.config import load_config
from mycli.common.creds import load_creds

class AlertManagerTool(BaseParser):
    TOOL_NAME = "alert-manager"
    DESCRIPTION = "Programmatically deploy and manage OpenSearch monitors and alerts"

    def add_arguments(self, parser):
        parser.add_argument("--file", "-f", required=True, help="Path to alert definition YAML file")
        parser.add_argument("--dry-run", action="store_true", help="Validate and print payload without hitting OpenSearch")

    def run(self, args):
        config = load_config(self.TOOL_NAME, override_path=args.config)
        creds = load_creds(self.TOOL_NAME, profile=args.profile)

        endpoint = config.get("endpoint", "http://localhost:9200")
        verify = config.get("verify_certs", True)

        # Parse YAML manifest
        with open(args.file, "r") as f:
            manifest = yaml.safe_load(f)

        # Safely parse embedded JSON query string
        raw_query = manifest["trigger"]["query"]
        if isinstance(raw_query, str):
            query_payload = json.loads(raw_query)
        else:
            query_payload = raw_query  # Fallback if parsed as dict directly

        # Construct OpenSearch Alerting API payload
        os_payload = {
            "name": manifest["name"],
            "type": "monitor",
            "schedule": {
                "period": {
                    "interval": manifest["schedule"]["interval"],
                    "unit": manifest["schedule"]["unit"].upper()
                }
            },
            "inputs": [{
                "search": {
                    "indices": [manifest.get("index", config.get("default_index"))],
                    "query": query_payload
                }
            }],
            "triggers": [{
                "name": f"{manifest['name']}-trigger",
                "severity": manifest["severity"],
                "condition": {
                    "script": {
                        "source": f"ctx.results[0].hits.total.value > {manifest['trigger']['threshold']}",
                        "lang": "painless"
                    }
                },
                "actions": [] # Mapped from notification channels
            }]
        }

        if args.dry_run or args.verbose:
            print(json.dumps(os_payload, indent=2))
            if args.dry_run:
                return 0

        # Push to OpenSearch Alerting API
        auth = (creds.get("username"), creds.get("password")) if creds else None
        url = f"{endpoint.rstrip('/')}/_plugins/_alerting/monitors"
        
        response = requests.post(url, json=os_payload, auth=auth, verify=verify)
        response.raise_for_status()
        
        print(f"Successfully deployed alert: {manifest['name']}")
        return 0
```

---

## 5. Integration with `pyproject.toml`
```toml
[project.scripts]
alert-manager-cli = "mycli.tools.alert_manager:main"
```