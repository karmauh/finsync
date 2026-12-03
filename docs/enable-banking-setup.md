# Enable Banking setup

finsync reads transactions from Bank Millennium (Poland) through [Enable Banking](https://enablebanking.com), a PSD2 aggregator. Access is read-only. This guide connects your own account in restricted mode, which needs no commercial contract.

## 1. Register an application

1. Sign in to the Enable Banking control panel.
2. Create a new application for the production environment in restricted mode. Restricted mode only works with accounts you link yourself in the panel.
3. Add a redirect URL. Redirect URLs cannot be changed after registration, so choose one of these:
   - `http://localhost:8765/callback` lets `finsync connect` receive the redirect automatically.
   - `https://localhost/` works only with `finsync connect --manual` (see step 4). Use it if the panel does not accept the first URL.
4. Let the panel generate the RSA key pair and download the private key (`.pem`). The application ID is shown in the panel; the downloaded file is usually named after it.
5. Link your Bank Millennium account to the application in the panel.

## 2. Store the private key outside the repository

```bash
mkdir -p ~/.config/finsync
chmod 700 ~/.config/finsync
mv ~/Downloads/<application-id>.pem ~/.config/finsync/enable-banking.pem
chmod 600 ~/.config/finsync/enable-banking.pem
```

Never commit the key. `.gitignore` excludes `*.pem` and gitleaks scans every commit, but keep the key out of the repository and out of synced folders such as iCloud Drive.

## 3. Configure finsync

Copy `.env.example` to `.env` in the repository root and set:

```dotenv
DEMO_MODE=false
EB_APP_ID=<application-id>
EB_PRIVATE_KEY_PATH=~/.config/finsync/enable-banking.pem
EB_REDIRECT_URL=http://localhost:8765/callback
```

`EB_REDIRECT_URL` must match the redirect URL registered in the panel exactly, including the trailing slash. If you registered `https://localhost/`, set `EB_REDIRECT_URL=https://localhost/`.

Check the result with `uv run finsync config`. It reports whether the application ID is set but never prints it.

## 4. Connect the account

```bash
cd backend
uv run finsync init-db
uv run finsync connect
```

`connect` opens the bank login page in your browser and waits up to five minutes for the redirect on `EB_REDIRECT_URL`. After you approve access, it checks the `state` parameter, creates a session, stores the session and the account list in the macOS Keychain, records the consent in the database and runs the first sync.

If the redirect URL has no port (for example `https://localhost/`) or the browser cannot reach the local server, use the manual variant. It prints the authorization URL and asks you to paste the full URL the bank redirected you to. After you approve access, the browser shows a connection error for `https://localhost/?code=...&state=...`; this is expected, so copy the whole address from the address bar:

```bash
uv run finsync connect --manual
```

Running `connect` again later renews the consent. Accounts are matched by a salted IBAN hash, so no duplicate accounts or transactions are created; the previous consent is marked as revoked.

## 5. Daily use

```bash
uv run finsync sync
uv run finsync consent-status
```

- Millennium returns about 90 days of transaction history, even though finsync asks for 183 days on the first sync.
- Each account may be accessed at most four times per day (Europe/Warsaw). One sync of an account, with all transaction pages and the balance, counts as one access. When the limit is reached, `sync` skips the account with a clear message. A sync that never reached the bank does not count.
- The balance is fetched at most once per day.
- Every API call is logged in the `api_calls` table with its endpoint and HTTP status.
- `consent-status` shows how many days the consent stays valid and warns seven days before it expires. An expired consent makes the command exit with status 1. Renew it with `finsync connect`.

## Troubleshooting

| Message | What to do |
|---|---|
| `Enable Banking is not configured...` | Set `EB_APP_ID` and `EB_PRIVATE_KEY_PATH` in `.env`. |
| `Private key not found at ...` | Check the path and the file permissions. |
| `No bank session found...` | Run `finsync connect`. |
| `Stored bank session is invalid...` | Run `finsync connect` again. |
| `Redirect URI not allowed` | Set `EB_REDIRECT_URL` to exactly the redirect URL registered in the panel. |
| `Redirect URL must include a host and a port...` | Use `finsync connect --manual`. |
| `Authorization response state does not match the request.` | Start `finsync connect` again and use only the newest login link. |
| `No authorization response received within 300 seconds.` | Finish the bank login faster or use `finsync connect --manual`. |
| `Daily limit of 4 bank accesses reached...` | Try again the next day. |
