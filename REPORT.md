# Final report

Date: 2026-11-12. Starting point: kDolphin/grok-usage commit
`4230e46cce7e56197da61c193c96fc7224cdf435`.

## What was added

- Codex is wired into `collect` and into the report. The sources are 5 h and week. With no log the page says "Codex: no data yet". `codex-manual` is the fallback (`codex-manuell` is an alias).
- The report follows light and dark mode through `prefers-color-scheme` and CSS variables.
- The favicon is an embedded SVG meter (a data URI), with no external file.
- The weekly forecast is the average rate from 0% seven days before reset. The 48-hour slope is mentioned when it differs by more than 20%. At the top is a bar chart of the current percent and the forecast at reset.

## What works

- `python3 meter.py collect` (and `python3 matare.py samla`) reads the same SuperGrok login as grok-usage
  (`~/.grok/auth.json`, the `key` field) and renews it against `https://auth.x.ai/oauth2/token`
  when the token is expired or gets a 401. The updated token is written back
  to `auth.json`.
- The SuperGrok figure is fetched with
  `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits`
  and the same client headers as grok-usage (`xai-grok-cli/0.2.111`).
  The plan tier is optional enrichment via `/v1/user?include=subscription`.
- If the response contains `productUsage`, one row is stored per product (Build, Chat, and so on).
- Grok Bot is read as in grok-usage: first the keychain
  `com.kdolphin.grok-usage.bot`, otherwise
  `~/Library/Application Support/Grok Bot/sand-secrets.json`
  decrypted with the same Electron v10 method (PBKDF2-SHA1, AES-128-CBC via openssl).
  The percent comes from
  `POST https://api2.cursor.sh/aiserver.v1.DashboardService/GetSandUsageStatus`.
- Every successful or failed measurement becomes a row in local SQLite:
  time, source, percent used, time until reset.
- Codex is read from `~/.codex/sessions` during `collect`. Only `rate_limits` on
  `token_count` lines is used. What is stored is used percent, reset time,
  and the log timestamp, for `codex:5h` and `codex:vecka`. The report shows
  data age. `~/.codex/auth.json` is not read, `wham/usage` is not called,
  the whole log is not loaded into memory, and message text is not printed.
  `python3 meter.py codex-manual <percent> [week|5h]` saves a figure
  by hand when the log is missing. `vecka` is still accepted as an alias for `week`,
  and a decimal comma is accepted in the percent.
- `report.html` (or `rapport.html` in an existing `ai-matare` data directory) is a standalone file with no network calls. It shows
  a chart for the last 48 hours, a chart per day, and tables for
  utilization per day, week, and month.

## Compatibility

The launchd label stays `se.idealis.ai-matare`. A reinstall still starts `matare.py samla`.
`AI_METER_HOME` overrides the data directory; `AI_MATARE_HOME` is the older name and still works.
If `~/Library/Application Support/ai-matare` already exists, that directory (and `matare.sqlite` / `rapport.html`) is kept.
