# Lakehouse SDK and CLI

`lakehouse-sdk` is the Python client and the `lakehouse` command line for Lakehouse Studio. The full guide is in
[docs/sdk-cli.md](../docs/sdk-cli.md).

```bash
uv tool install ./sdk            # or: pipx install ./sdk
lakehouse login                  # saves a profile in ~/.config/lakehouse/config.toml
lakehouse doctor
lakehouse query 'select 1 as one' --format json
lakehouse docintel process invoice.pdf --project Invoices   # Document Intelligence: parse, extract, classify, decide
lakehouse rbac explain --principal ada --permission sql.execute   # why a person can or cannot do something
lakehouse access-requests list --status pending   # account admins: review requests from the public request form
lakehouse diagnostics issue LH-12 --fixer   # the markdown report for an error, ready for a developer or an AI assistant
lakehouse ai-governance test-prompt --template Regulated "Card 4111 1111 1111 1111"   # what the AI policy decides, no model is called
```

```python
from lakehouse_sdk import Client

with Client.from_config() as lh:   # LAKEHOUSE_URL, LAKEHOUSE_TOKEN, LAKEHOUSE_ENV, or the saved profile
    print(lh.query("select 1 as one").to_dicts())
```

Layout:

| Path | What it is |
| --- | --- |
| `lakehouse_sdk/` | The hand-written `Client`, typed errors and the config file code. `lakehouse_sdk/access_requests.py` is `Client.access_requests` (list, get, approve, decline requests from the public request form). `lakehouse_sdk/diagnostics.py` is `Client.diagnostics` (issues, traces, activity and per-person timelines). `lakehouse_sdk/docintel.py` is `Client.docintel` (Document Intelligence), `lakehouse_sdk/rbac.py` is `Client.rbac` (roles, assignments, reviews, config as code) and `lakehouse_sdk/ai_governance.py` is `Client.ai_governance` (AI policy templates, prompt tests, AI activity, encryption of AI content) |
| `lakehouse_sdk/_generated/lakehouse_api/` | A typed client for every route, generated from the server's OpenAPI document (`Client.api`). Never edit it |
| `lakehouse_cli/` | The Typer command line. `lakehouse_cli/docintel.py` is `lakehouse docintel ...`, `lakehouse_cli/rbac.py` is `lakehouse rbac ...`, `lakehouse_cli/access_requests.py` is `lakehouse access-requests ...`, `lakehouse_cli/diagnostics.py` is `lakehouse diagnostics ...`, `lakehouse_cli/ai_governance.py` is `lakehouse ai-governance ...` |
| `scripts/generate.sh` | Regenerates the generated client |
| `tests/` | Tests. `test_docintel.py`, `test_rbac.py`, `test_access_requests.py`, `test_ai_governance.py`, `test_diagnostics.py` and `test_unit.py` need no server; the rest start isolated servers. From the repo root: `uv run --no-project --with-editable ./sdk --with pytest pytest sdk/tests` |
