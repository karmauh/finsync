# finsync

Personal expense tracker that syncs transactions from a bank account over PSD2, categorizes them with rules and an optional LLM, and exposes the data to Claude through a local MCP server and a dashboard.

> **Status:** early development (stage 3 — scheduled sync with launchd).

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

## Configuration

Copy `.env.example` to `.env` in the repository root. The `.env` file holds paths and flags only; secrets go to the Keychain:

```bash
uv run finsync secret set anthropic_api_key
uv run finsync secret status
```

The IBAN hash salt and the Enable Banking session are written to the Keychain automatically.

| Variable | Default | Purpose |
|---|---|---|
| `DEMO_MODE` | `true` | Use the demo provider instead of a real bank |
| `DATABASE_PATH` | `~/Library/Application Support/finsync/finsync.db` | SQLite database location |
| `EB_APP_ID` | — | Enable Banking application ID |
| `EB_PRIVATE_KEY_PATH` | — | Path to the RSA private key (`chmod 600`, outside the repo) |
| `EB_REDIRECT_URL` | `http://localhost:8765/callback` | OAuth redirect handled by `finsync connect` |
| `LLM_MODEL` | `claude-haiku-5-5` | Model used for optional LLM categorization |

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
