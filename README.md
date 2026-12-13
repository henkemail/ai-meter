# AI Meter

A local quota meter for SuperGrok, Grok Bot, and Codex. It is a lightweight meter for Mac: it logs usage at a fixed interval and writes an HTML page with charts and tables. The page opens as a file. There is no web server. Nothing is sent to a third party beyond the quota calls already used to read your own quota (the same calls as [kDolphin/grok-usage](https://github.com/kDolphin/grok-usage)).

Starting point: [kDolphin/grok-usage](https://github.com/kDolphin/grok-usage) commit `4230e46cce7e56197da61c193c96fc7224cdf435`. SuperGrok and Grok Bot use the same login files and the same quota calls. Codex is read only from local logs. See [NOTICE.md](NOTICE.md).

Built with Grok Build. The user interface and the reports are in English.

![Quota bars at the top of the report](docs/screenshots/overview.png)

## What is measured

| Source | How |
| --- | --- |
| SuperGrok, total | `GET https://cli-chat-proxy.grok.com/v1/billing?format=credits` with a token from `~/.grok/auth.json`. The total is the field `creditUsagePercent`; if it is missing, the sum of every line item is used |
| Build, Imagine, App Builder, Chat, and other products | the same response, field `productUsage`, one row per product the API sends. New products show up without a code change; `labels.py` only supplies a nicer name, otherwise the name is derived from the key |
| Grok Bot, total | `POST https://api2.cursor.sh/aiserver.v1.DashboardService/GetSandUsageStatus` |
| Codex, 5 h and week | the latest `token_count` that has `rate_limits` in `~/.codex/sessions`. No auth file and no network call |

Grok Bot is not split per bot. grok-usage and the usage call return one combined percent, so the table shows the total.

## Requirements

- macOS
- Python 3.10 or newer (`python3`)
- `openssl` (ships with macOS; needed only when a Grok Bot token must be decrypted)
- The same login grok-usage already uses:
  - SuperGrok: run `grok` once so that `~/.grok/auth.json` exists
  - Grok Bot: either a login in the Grok Usage app (keychain `com.kdolphin.grok-usage.bot`) or a local Grok Bot (`~/Library/Application Support/Grok Bot/sand-secrets.json`)

Tokens and cookies are read only on this machine. No passwords, tokens, or cookies are stored in this code. They are read from the computer when the script runs, and they are never written to the log. If the SuperGrok token is about to expire, it is renewed against `auth.x.ai` and written back to `~/.grok/auth.json`, the same behavior as grok-usage.

Codex uses no token. `~/.codex/auth.json` is not read, and no call is made to Codex or ChatGPT. The logs in `~/.codex/sessions` are read backwards, one line at a time, and only `rate_limits` from `token_count` is kept. `wham/usage` is deliberately not wired up.

## Install

Clone the repo and stay in it. Do not fill in the paths in the plist template by hand. The install script does that.

```bash
git clone https://github.com/henkemail/ai-meter.git
cd ai-matare
bash scripts/install.sh
```

On macOS that script:

1. creates `~/Library/Logs/ai-matare/` and `~/Library/Application Support/ai-matare/`
2. fills in `launchd/se.idealis.ai-matare.plist.example`
3. saves the result as `~/Library/LaunchAgents/se.idealis.ai-matare.plist`
4. starts the job in your user session (`gui/$UID`, not as root)

The launchd label is `se.idealis.ai-matare`. The job runs `python3 matare.py samla` at load (`RunAtLoad`) and then every 900 seconds (`StartInterval` in the plist template). `matare.py` is a thin shim over `meter.py`, and `samla` is an alias for `collect`, so an already installed job keeps working without a plist change. Each run is a short call and exits immediately. The older script names `scripts/installera.sh`, `starta.sh`, `stoppa.sh`, and `avinstallera.sh` call the English scripts.

Open the report:

```bash
open "$HOME/Library/Application Support/ai-matare/rapport.html"
```

`AI_METER_HOME`, if set, overrides the data directory (see `ai_meter/db.py`). `AI_MATARE_HOME` is still honored when `AI_METER_HOME` is unset. If neither is set and `~/Library/Application Support/ai-matare/` already exists, that directory is kept, including `matare.sqlite` and `rapport.html`. A new install with no old directory uses `~/Library/Application Support/ai-meter/` (`meter.sqlite` and `report.html`). Nothing is copied or renamed.

## Start

If the job is already installed but stopped:

```bash
bash scripts/start.sh
```

One measurement without waiting for launchd:

```bash
python3 meter.py collect
python3 meter.py report
python3 meter.py latest
```

| Command | What it does |
| --- | --- |
| `collect` (`samla`) | Fetch quotas and append a row |
| `report` (`rapport`) | Rebuild the HTML from the database |
| `latest` (`senaste`) | Show the latest measurement |
| `codex-manual` (`codex-manuell`) | Save a Codex percent by hand |
| `demo` | Build a sample report; does not touch real quotas |

Codex when there is no fresh log line, as a manual fallback:

```bash
python3 meter.py codex-manual 19,5 week
python3 meter.py codex-manual 8
```

`5h` is the default when the window is omitted. `vecka` is still accepted as an alias for `week`. The percent must be from 0 to 100. A decimal comma is accepted. `python3 matare.py samla` and the other old subcommand names do the same work.

## Stop

The job stops. The database stays.

```bash
bash scripts/stop.sh
```

## Uninstall

Removes the plist and unloads the job. History is not deleted.

```bash
bash scripts/uninstall.sh
```

Delete the history yourself if you want to:

```bash
rm -rf "$HOME/Library/Application Support/ai-matare" "$HOME/Library/Logs/ai-matare"
```

## Files on your Mac

| File | Contents |
| --- | --- |
| `~/Library/Application Support/ai-matare/matare.sqlite` | the measurements |
| `~/Library/Application Support/ai-matare/rapport.html` | charts and tables |
| `~/Library/Logs/ai-matare/` | what launchd writes (`stdout.log`, `stderr.log`) |

The SQLite file, logs, `.env`, and generated HTML that contains measurements are gitignored and should not be committed.

## The report

- Charts: every measurement from the last 48 hours, and the last measurement per day for two months
- Tables: utilization per day, week, and month, one row per source
- Utilization is used percentage points divided by the standard quota available over the measured days. Quota used is that usage in quota units (used / 100)
- If the percent drops by more than one point, that counts as a reset, not as negative usage
- The sources are separate pools. Do not add SuperGrok, Grok Bot, and Codex together
- Codex shows data age, the time since the log timestamp. With no data the page says "Codex: no data yet"
- The SuperGrok card lists every line item from the latest response and their sum, including those at 0%. Line items missing from the latest response are no longer shown
- If a quota window has reset since the last measurement (for example Codex 5 h), or if the number could not be read, the page says "unknown" in muted grey and draws no bar. A measured 0% is different: the figure 0.0%, the label new quota, and no bar, in the chart and on the card. For an expired window it says "No measurement in the current window" and makes no forecast
- The page follows the system light or dark mode through `prefers-color-scheme` and CSS variables. Both modes are readable
- The bookmark-bar icon is an embedded SVG meter. No external file and no network call
- At the top: one bar per quota. The filled part is the current level, and a faint dashed part is the forecast at reset when one exists. A horizontal line sits at 100%. The forecast is green at or under the cap, red above. Above 130% it is clipped with an arrow and a label. Under the percents is the time left until reset, computed when the report is built: `1d 4h`, `5h 20m`, or `38m`. If the time is missing, or the window has expired, it shows –. The row is grey, and red if the forecast is over 100%. A sub-quota with no time of its own shows SuperGrok's. Every SuperGrok sub-quota from the latest response has its own bar, including at 0%, in the order SuperGrok, the sub-quotas, Grok Bot, Codex week, and Codex 5 h. A measured 0% has no bar, only the figure 0.0% and the label new quota. If there are many labels the text shrinks, and if needed the chart widens so they do not collide. Inline SVG, colors through the CSS variables
- A weekly forecast for quotas with a week window. The period starts at reset minus seven days with 0% used. The main forecast is the average rate (latest percent divided by the time since the period start) drawn out to the reset date. The slope of the last 48 hours is mentioned if it differs by more than 20%. Green at or under 100%, red above, and then the time the cap is reached. Without a reset date it says "not enough data". Codex 5 h is not included

### Screenshots

Quota cards with what is left and when each limit resets:

![Quota cards](docs/screenshots/cards.png)

Weekly forecast per quota, with the projected value at reset:

![Weekly forecast charts](docs/screenshots/forecast.png)

The last 48 hours and the last two months:

![History charts](docs/screenshots/history.png)

## Try it without real quotas

```bash
python3 meter.py demo
open .demo/report.html
```

`python3 meter.py demo` writes only under `.demo/` (by default `.demo/meter.sqlite` and `.demo/report.html`) and does not touch the real database. The sample data is labeled as such.

## Tests

The tests use `unittest`, not pytest.

```bash
python3 -m unittest discover -s tests
```

## Time limits

A collection run should never hang. Network calls time out at 12–20 s, the keychain (`security`) and `openssl` at 10 s, SQLite waits at most 15 s for a lock, and the whole `collect` run is aborted after 120 s. Network calls and the keychain run before the database is locked, so a slow source does not block the next run.

## Codex

`python3 meter.py collect` reads the latest quota in `~/.codex/sessions` and stores two sources when the log has both: `Codex 5 h` and `Codex week` (stored as `codex:vecka` so older rows stay in the same series). The figures are `used_percent`, `resets_at`, and the line's timestamp.

The Codex boxes are marked "Codex CLI only, may underestimate". The ChatGPT quota is shared with Hermes (GPT models), and that usage does not appear in the Codex logs. There is no approved automatic source for the whole account's usage: the only one is `wham/usage` with a token from `~/.codex/auth.json`, and both are forbidden here.

The unofficial call `chatgpt.com/backend-api/wham/usage` is deliberately not wired up. If a log line is missing, you can enter the percent by hand with `codex-manual`. That fallback has no reset time, so the weekly forecast then says "not enough data" until a log has supplied a reset date.
