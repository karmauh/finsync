# finsync

Personal expense tracker that syncs transactions from a bank account over PSD2, categorizes them with rules and an optional LLM, and exposes the data to Claude through a local MCP server and a dashboard.

> **Status:** early development (stage 6 — dashboard artifact).

## Highlights

- **Provider abstraction** — all bank access goes through a `BankProvider` interface; a deterministic demo provider lets you run everything without a bank account.
- **Local-first** — data stays in a local SQLite database outside the repository; secrets live in the macOS Keychain.
- **Privacy by design** — anything sent to a language model passes through a single anonymization layer; raw API responses never leave the database.
- **Money as integers** — amounts are stored as signed integers in minor units plus a currency code.

## Requirements

- macOS (Keychain and launchd integration)
- Python 3.15 and [uv](https://docs.astral.sh/uv/)
- [gitleaks](https://github.com/gitleaks/gitleaks) for the pre-commit secret scan

## Quick start (demo mode)

```bash
cd backend
uv sync
uv run finsync config
uv run finsync init-db
uv run finsync sync
uv run finsync stats
```

In demo mode `sync` loads about six months of generated transactions for a PLN and a EUR account. Running it again adds no duplicates. After every successful sync a copy of the database is written to the `backups` directory next to it; the newest 14 copies are kept. `uv run finsync backup` writes a copy on demand.

## Connecting a real bank account

finsync connects to Bank Millennium through Enable Banking with read-only access. Set `DEMO_MODE=false`, `EB_APP_ID` and `EB_PRIVATE_KEY_PATH` in `.env`, then:

```bash
uv run finsync connect          # authorize in the browser, store the session, run the first sync
uv run finsync sync             # fetch new transactions (at most 4 bank accesses per account per day)
uv run finsync consent-status   # days left until the consent must be renewed
```

See [docs/enable-banking-setup.md](docs/enable-banking-setup.md) for the full setup, including the manual `--manual` variant.

## Scheduled sync

A launchd agent runs `finsync sync --scheduled` every day at 09:00 and 22:00. If the Mac is asleep at that time, launchd runs the job after it wakes up. Two scheduled runs leave two of the four daily bank accesses for manual `sync` and `connect`.

```bash
uv run finsync schedule install     # write ~/Library/LaunchAgents/com.karmauh.finsync.sync.plist and load it
uv run finsync schedule status      # check that the agent is installed and loaded
uv run finsync schedule uninstall   # unload the agent and remove the plist
```

A scheduled run waits up to 60 seconds for the network, logs to `~/Library/Logs/finsync/finsync.log` (five files of 1 MB at most) and shows a macOS notification when the sync fails or the bank consent expires within seven days. Run `schedule install` again after moving the project or recreating the virtual environment, because the plist stores the path to `.venv/bin/finsync`.

## Categorization

Every `sync` applies the active rules to all transactions; `finsync categorize` does the same. With `--llm` it then asks Claude about the transactions that are still uncategorized. The request goes through the [Claude Code](https://claude.com/claude-code) CLI (`claude -p`), so it uses your Claude subscription and needs no API key; Claude Code must be installed and logged in.

```bash
uv run finsync categorize                        # apply rules
uv run finsync categorize --llm                  # apply rules, then ask Claude about the rest
uv run finsync coverage                          # share of transactions per category source
uv run finsync rules list --status proposed      # rules suggested by the LLM
uv run finsync rules approve 91                  # activate a proposed rule and apply it
uv run finsync rules reject 12                   # turn off a proposed or active rule
uv run finsync rules add "zabka" -c Jedzenie     # manual rule on the description
uv run finsync rules add "pge\s+obr" -c Rachunki --field counterparty --regex --priority 5
```

- About 90 starter rules for common Polish merchants are loaded from `seed_rules.yaml` when the database is created; a rejected starter rule never comes back.
- `contains` rules ignore case and Polish diacritics; `regex` rules are case-insensitive. Manual rules win over learned ones, then higher priority, then the newer rule.
- Category sources rank `manual` > `rule_manual` > `rule_learned` > `llm`; a lower source never overwrites a higher one. A new, approved or rejected rule is applied to earlier transactions, except manually categorized ones.
- Claude runs without tools, MCP servers or a saved session, and receives only the description, counterparty and amount of uncategorized transactions, in batches of 50, after IBANs, account numbers and card numbers are masked. Its answers get the `llm` source and may propose rules (`learned`, `proposed`) on the counterparty or, without one, on the description. Proposed rules do nothing until approved.
- Transfers between your own accounts are marked as internal when the counterparty account matches one of the synced accounts.

## Using finsync from Claude (MCP)

`finsync mcp` starts a local [MCP](https://modelcontextprotocol.io) server over stdio, so you can ask Claude about your spending, fix categories and review proposed rules in a conversation. The server reads the local database only; it never calls the bank.

Register it in Claude Desktop by adding a server named `finsync` to `~/Library/Application Support/Claude/claude_desktop_config.json` and restarting the app. Use absolute paths: the full path to `uv` (`which uv`) and to the `backend` directory of your clone.

```json
{
  "mcpServers": {
    "finsync": {
      "command": "/Users/you/.local/bin/uv",
      "args": ["--directory", "/path/to/finsync/backend", "run", "finsync", "mcp"]
    }
  }
}
```

In Claude Code, register it once for your user:

```bash
claude mcp add --scope user finsync -- uv --directory /path/to/finsync/backend run finsync mcp
```

| Tool | What it does |
| --- | --- |
| `get_summary(month)` | Income, expenses and net result of a month without transfers between own accounts, with top categories |
| `get_spending_by_category(date_from, date_to)` | Spending per category in a date range |
| `compare_months(month_a, month_b)` | Spending per category in two months and the change |
| `get_transactions(date_from, date_to, category?, query?, limit)` | Transactions, newest first, filtered by category id and text |
| `get_uncategorized(limit)` | Transactions without a category |
| `set_category(transaction_id, category, create_rule)` | Manual category, optionally with a rule for similar transactions |
| `list_categories()` | Category ids and names |
| `list_proposed_rules()` / `review_rule(rule_id, approve)` | Review rules proposed by the LLM |
| `get_budget_status(month)` | PLN spending against `monthly_budget_minor` of each category |
| `get_sync_status()` | Last sync, consent validity and bank accesses used today |

- Months use `YYYY-MM`, dates `YYYY-MM-DD` (Europe/Warsaw); categories are referenced by id; `limit` is 50 by default and at most 500.
- Amounts are strings with two decimal places and a currency code, for example `"455.50 PLN"`; totals are kept apart per currency.
- Descriptions, counterparties, rule patterns and sync errors pass through the anonymization layer before they leave the server; raw API responses are never returned.

## Dashboard

`dashboard/` holds a dashboard published as a Claude artifact. In the Claude app with the
`finsync` MCP server connected it reads live data through the server's tools, can set categories
and review proposed rules, and answers questions in a side chat. Anywhere else it shows
`dashboard/demo-data.json`, generated from the demo bank:

```bash
cd backend
uv run finsync dashboard-demo --output ../dashboard/demo-data.json
```

Preview it locally with `python3 -m http.server --directory dashboard`. On a Mac, "Install as app"
in the artifact's menu turns it into a desktop app that shows the number of uncategorized
transactions in the menu bar and notifies you when bank consent has seven days or less left.
The layout lives in `dashboard/template/` and is meant to be reused by future dashboards.

## Configuration

Copy `.env.example` to `.env` in the repository root. The `.env` file holds paths and flags only; secrets go to the Keychain. The IBAN hash salt and the Enable Banking session are written there automatically; `uv run finsync secret status` shows what is stored.

| Variable | Default | Purpose |
|---|---|---|
| `DEMO_MODE` | `true` | Use the demo provider instead of a real bank |
| `DATABASE_PATH` | `~/Library/Application Support/finsync/finsync.db` | SQLite database location |
| `EB_APP_ID` | — | Enable Banking application ID |
| `EB_PRIVATE_KEY_PATH` | — | Path to the RSA private key (`chmod 600`, outside the repo) |
| `EB_REDIRECT_URL` | `http://localhost:8765/callback` | OAuth redirect handled by `finsync connect` |
| `LLM_MODEL` | `claude-haiku-5-5` | Model passed to Claude Code by `categorize --llm` |

## Development

```bash
cd backend
uv sync
uv run pre-commit install
uv run ruff check . && uv run ruff format --check .
uv run mypy
uv run pytest
uv run mutmut run && uv run mutmut results
```

Tests run in random order (pytest-randomly) and are checked with mutation testing (mutmut). Pre-commit runs gitleaks, ruff and mypy on every commit. CI runs the same checks on GitHub Actions.

## Security

- No real financial data, API responses or secrets are committed; gitleaks guards every commit and CI run.
- Bank access is read-only; payment initiation is out of scope.
- The MCP server runs locally over stdio and is never exposed to the network.

## License

[MIT](LICENSE)
