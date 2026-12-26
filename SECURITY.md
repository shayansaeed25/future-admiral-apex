# Security

## Threat model
The terminal holds exchange keys and can place (demo) orders, so it is treated as a privileged local service.
Attackers considered: (1) any website you visit while the terminal runs (CSRF / DNS rebinding), (2) anyone who
learns your tunnel URL, (3) hostile content in RSS/LLM output rendered in the UI, (4) mistakes that leak secrets.

## Controls (all covered by automated tests in `tests/test_security.py`, `tests/test_web.py`, `tools/ui_smoke.mjs`)
| Risk | Control |
|---|---|
| CSRF / cross-site POST | Same-origin check on `Origin`; every POST must be `application/json` (forces a CORS preflight) |
| DNS rebinding / public tunnel URL | Without a token only loopback `Host` names are accepted; with a token every `/api` call needs it |
| Token guessing | 24+ char random token, constant-time compare, 8 failures / 60 s lockout per client |
| `.env` injection (v5.0 bug) | Keys allow-listed, strict per-key formats, control chars/quotes rejected, atomic write, mode 0600, comments preserved |
| Webhook exfiltration | `DISCORD_WEBHOOK_URL` must match `https://discord.com/api/webhooks/<id>/<token>` |
| Secret leakage | UI only receives "set / last 4 chars"; errors and logs pass through a redactor; audit log never stores values |
| XSS | Strict CSP (`script-src 'self'`), no inline handlers, every dynamic value escaped, `javascript:` links neutralised |
| Path traversal | Static server serves only whitelisted extensions inside `ui/`, resolved-path containment check |
| Spreadsheet injection | CSV cells beginning `= + - @` are prefixed with `'` |
| Discord abuse | `allowed_mentions: none`, 4 s cooldown between posts |
| Resource abuse | 64 KB body cap, 30 s socket timeout, per-key single-flight cache, validated symbols/timeframes |
| GitHub token in a public page | Fine-grained, single-repo, Actions-only token; classic tokens refused; `sessionStorage` by default; strict meta CSP (`script-src 'self'`); the page can only call `workflow_dispatch`, never write repository files |
| Public dashboards | `_headers` (CSP, noindex), `robots.txt`, no env data in the snapshot, optional `[cloud] publish_journal = false` |

## Deployment rules
1. **Never** expose the terminal without a token. The server refuses to bind to non-loopback addresses without one.
2. Use **demo** Binance keys only. Never grant withdrawal permission to any key you paste anywhere.
3. A Cloudflare Pages site is **public by default**. If the signal journal is sensitive, set
   `[cloud] publish_journal = false` or protect the site with Cloudflare Access (free for up to 50 users).
4. Rotate the token (`python -m unified token`, update `.env`) if you ever shared it by accident.
5. Back up `state/`. The audit log lives at `state/audit.log`.

## Reporting
Open a private issue with reproduction steps. Do not include real keys.

## Repository visibility (important)
`state/signals.json`, `state/leaderboard.json` and `docs/data/snapshot.json` are committed by the scan workflow. In a **public** repository they
are public regardless of `publish_journal`. Keep the repository private (and accept that GitHub Pages then needs a paid plan) or
host the dashboard elsewhere (Cloudflare Pages + Access). Never commit `.env`; never zip it to share the project.

## Auto Paper Desk
The desk places **no real orders** and has no exchange keys: it reads public candles and writes `state/desk.json`. Its API actions (`/api/desk/tick`, `/api/desk/control`) are
mutating routes: token-protected, blocked in read-only mode, audited, and disabled for the demo desk. Reset requires an explicit `confirm`. The cloud workflow only runs when you add the variable
`DESK_ENABLED=true` and commits `state/desk*.json` and `docs/data/desk.json`; in a public repository those files (like the rest of `state/`) are public.
