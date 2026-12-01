# TikTok Signup Assistant — Last Version

This file is the rebuild spec for the current project. If you have only this document, you can recreate the package, configs, and both browser paths.

Do not put SQL or proxy passwords in source, logs, or this file. Read them at runtime from the local secret files.

## What it does

Python 3.12 assistant that:

1. Asks three SQL-driven questions: **Country** (distinct `DimCustomer.Country`), **Company** (`DimCompany.CompanyName`), **Browser** (`DimBrowser.BrowserName`). No country, company, or browser names are hardcoded in the prompts.
2. Snapshots every eligible customer for that country and company (phone present; no `Successful` FactLogin today for that customer+company; either no FactLogin today or at least one `Fail`).
3. Asks `Process N eligible customers? [Y/n]`.
4. For each customer, prints the masked signup record, opens a **new** browser session, fills TikTok phone signup, clicks **Send code** once (unless `--dry-run`), fully closes the browser, then starts the next customer. After the batch, failed customers are retried up to **3** times (new session each time). `FactLogin` `SendCodeStatus` / `SendCodeTime` for a fail is written only after those retries.
5. Reports only what the site shows. Never claims an account was created unless TikTok confirms it.

**Firefox (primary path):** real installed Firefox on the reusable `artifacts/firefox-iproyal-profile` (origin Firefox untouched), through a local `127.0.0.1` proxy that injects IPRoyal auth from `proxy.txt` (no username/password dialog). Driven with `pywinauto` (real mouse/keyboard). Mozilla/Google update hosts do not use IPRoyal.

**Chrome / Edge / Opera:** Playwright, headed, `https://www.tiktok.com/signup/phone-or-email/phone`.

Name and gender stay on the SQL record. The current TikTok phone form does not ask for them.

## Environment

- Windows 10/11.
- Python 3.12, for example `C:\Users\gensrvadmin\AppData\Local\Programs\Python\Python312\python.exe`.
- PowerShell: use `;` not `&&`. Set `PYTHONUNBUFFERED=1` when watching output.
- ODBC Driver 17 or 18 for SQL Server (code also accepts the old `SQL Server` driver).
- Installed browsers:
  - Chrome: `C:\Program Files\Google\Chrome\Application\chrome.exe`
  - Edge: `C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe`
  - Opera: `%LOCALAPPDATA%\Programs\Opera\opera.exe` (also Opera GX or Program Files Opera)
  - Firefox: pinned on the taskbar. System Firefox is `C:\Program Files\Mozilla Firefox\firefox.exe`. Playwright is not used for Firefox.
- Firefox is launched with `-no-remote` and the reusable project profile `artifacts/firefox-iproyal-profile` pointing at `127.0.0.1`. Origin Firefox settings are not used. The profile is not deleted on close. IPRoyal auth is injected by `assistant/local_proxy.py` from `proxy.txt`. Mozilla/Google update hosts bypass the proxy.
- Python 3.12 packages:

```
playwright
pyodbc
pywinauto
pillow
```

Install with `python -m pip install -r requirements.txt`. Playwright browsers are only needed for Chrome/Edge/Opera.

## Repository layout

```
TikTok/
  assistant/
    __init__.py          # package docstring
    __main__.py          # from assistant.main import main; raise SystemExit(main())
    main.py              # CLI: country, company, browser, then every eligible customer
    database.py          # SQL Server lookup and FactLogin insert
    customer.py          # SignupDetails, country codes, confirm, SMS prompt
    browser.py           # Playwright launch, cookies, UnevenPacer (Chrome/Edge/Opera)
    steps.py             # Playwright signup steps
    desktop.py           # Firefox UIA workflow (reusable project profile + local proxy)
    local_proxy.py       # 127.0.0.1 CONNECT proxy; injects IPRoyal Basic auth
    captcha.py           # Detect CAPTCHA / rate limit; human pause only
    reporting.py         # Step logs, phone mask, screenshots, artifacts/
  requirements.txt
  sql_config.json        # server, database, table, fact_table — no password
  database login.md      # SQL username, password, encryption, trust certificate
  proxy.txt              # IPRoyal username and Tunisia password (local proxy auth)
  proxy_config.json      # IPRoyal host:port (local proxy upstream; Playwright unused)
  PROJECT.md             # this file
  STEPS.md               # editable waits between Firefox steps; change numbers, then ask to update code
  artifacts/status.log
  artifacts/screenshots/ # only on recorded failures
```

Recordings used to shape the last version (not required to run):

- `samplelogin.mht` — taskbar Firefox, proxy dialog, address bar era, Sign up, birthday, Send code.
- `scroll.mht` — month/day/year: open list, wheel on options, click the value (including day 23).

Run:

```
python -m assistant
python -m assistant --dry-run
```

`--dry-run` stops after the form is filled. It does not click Send code.

## Secret and config files

### `sql_config.json`

```json
{
  "server": "WIN-KCJ1P8TATPG",
  "database": "DW",
  "table": "dimcustomer",
  "fact_table": "FactLogin"
}
```

### `database login.md`

Parse line prefixes (case-insensitive):

- `username:` → SQL user (this project uses `SMS`)
- `password:` → SQL password (runtime only, never copy into Python)
- `encryption:` must be `mandatory`
- a line exactly `trust server certificate` must be present

Connection: `Encrypt=yes; TrustServerCertificate=yes`. Brace-wrap UID and PWD. Strip the password from any exception text.

### `proxy.txt` (local proxy auth)

```
username:

<iproyal-username>

Password:

<iproyal-password-ending-with-_country-tn>
```

Read the next non-empty line after `username` and after `password`. Used by `assistant/local_proxy.py` to send `Proxy-Authorization`. Do not log the password. Do not write it to `user.js`. If the Firefox dialog still appears, paste from this file and clear the clipboard.

### `proxy_config.json` (upstream host)

```json
{
  "server": "http://geo.iproyal.com:11200",
  "username": "<iproyal-username>",
  "password": "<iproyal-password-ending-with-_country-tn>"
}
```

Firefox uses `server` (host:port) as the upstream of the local proxy. Username/password for that hop still come from `proxy.txt`. Playwright: `USE_PROXY = False`.

## Shared data model

`SignupDetails` in `customer.py`:

- `customer_id` (from `dimcustomer.CustomerId`, kept if the operator replaces other fields)
- `full_name`, `gender` (stored, not typed on the form)
- `month_index` (1–12), `month_name`, `day`, `year`
- `country`, `calling_code`, `national_number`, `full_phone`

Calling codes (only countries in `dimcustomer`):

| Country   | Code |
|-----------|------|
| Algeria   | 213  |
| Egypt     | 20   |
| Ethiopia  | 251  |
| Tunisia   | 216  |

Phone mapping:

- Strip non-digits.
- If the number starts with the calling code, drop that prefix.
- Else if it starts with `0`, drop the `0`.
- Type **national digits only** into TikTok. Do not type `+216` into the phone box.
- Missing phone stops the run.

Birthday: SQL `Birthdate` as `YYYY-MM-DD` or a `datetime` (use `.date().isoformat()`, or the date part before a space).

Confirm screen:

```
Signup record:
  Name: ...
  Birthday: Month D, YYYY
  Country: ...
  Phone: +CCC***NN
Name and gender are kept with the record. The current phone form does not ask for them.
Use this signup information? [Y/n]:
```

Phone mask: `+` calling code + `***` + last two national digits (example `+216***50`).

`n` asks for replacement birthday, country, calling code, and national number.

`UserDeclined` stops the run before Send code.

## SQL lookup

`database.py`:

- Prompt `Country`, `Company`, and `Browser` from live SQL lists (distinct `DimCustomer.Country`, `DimCompany.CompanyName`, `DimBrowser.BrowserName`). Match answers case-insensitively. Do not hardcode those names.
- Snapshot eligible rows once (do not re-query after each insert):

```sql
SELECT c.CustomerId, c.FirstName, c.Lastname, c.FullName, c.Gender,
       c.Birthdate, c.Country, c.PhoneNumber
FROM dimcustomer c
WHERE c.Country = ?
  AND c.PhoneNumber IS NOT NULL
  AND LTRIM(RTRIM(CAST(c.PhoneNumber AS nvarchar(255)))) <> N''
  AND NOT EXISTS (
        SELECT 1 FROM FactLogin f
        WHERE f.CustomerId = c.CustomerId AND f.CompanyId = ?
          AND f.RundDate = CAST(GETDATE() AS date)
          AND f.SendCodeStatus = N'Successful')
  AND (
        NOT EXISTS (
            SELECT 1 FROM FactLogin f
            WHERE f.CustomerId = c.CustomerId AND f.CompanyId = ?
              AND f.RundDate = CAST(GETDATE() AS date))
        OR EXISTS (
            SELECT 1 FROM FactLogin f
            WHERE f.CustomerId = c.CustomerId AND f.CompanyId = ?
              AND f.RundDate = CAST(GETDATE() AS date)
              AND f.SendCodeStatus = N'Fail')
      )
ORDER BY c.CustomerId;
```

- Parameterized. Validate table names as `[A-Za-z_][A-Za-z0-9_]*`.
- Map each row through `details_from_record`. Skip a row that cannot be mapped; if none remain, stop before any browser work.
- After each **live** success, when that browser is closed, `insert_fact_login(...)` writes `Successful`.
- After the batch, each **Fail** is retried up to 3 times. Only then write `Fail`:
  - If a `FactLogin` row already exists today for that customer+company, `UPDATE SendCodeStatus = N'Fail', SendCodeTime = GETDATE()`.
  - Else `INSERT` with `SendCodeStatus = N'Fail'` and `SendCodeTime = GETDATE()`.

```sql
INSERT INTO FactLogin
  (CustomerId, CompanyId, BrowerId, RundDate, SendCodeStatus, SendCodeTime)
VALUES
  (?, ?, ?, CAST(GETDATE() AS date), ?, GETDATE());

UPDATE FactLogin
SET SendCodeStatus = N'Fail', SendCodeTime = GETDATE(), BrowerId = ?
WHERE CustomerId = ? AND CompanyId = ? AND RundDate = CAST(GETDATE() AS date);
```

  - `CompanyId` from `DimCompany` where `CompanyName` is the operator’s chosen company.
  - `BrowerId` from `DimBrowser` where `BrowserName` matches the chosen browser (`Firefox` / `Google Chrome` / `Edge` / `Opera`).
  - `SendCodeStatus` is `Successful` if Send code was accepted on any attempt, else `Fail` after retries.
  - Use the existing column names `BrowerId` and `RundDate` (as created in DW).
  - Do not insert on `--dry-run`. Do not store the 6-digit SMS.
  - If the insert fails, log the masked SQL error. Do not pretend the row was written.

A null or empty phone is never eligible. A customer with `Successful` today for the selected company is never eligible, even if they also have `Fail`.

## Reporting and safety

`reporting.py`:

- Print `[Step N] ...` and `[Status] ...` and append `artifacts/status.log`.
- Mask phones and 6-digit codes in errors.
- Screenshot on failure only (`artifacts/screenshots/step-N-....png`). Desktop path captures the Firefox window; Playwright path uses `page.screenshot`.

Hard rules for every rebuild:

- Headed browser only.
- One **Send code** click. Do not retry SMS.
- CAPTCHA: pause and let the person at the machine solve it. No solver, no slider bot, no third-party service.
- Rate limit text (`too many`, `try again later`, `temporarily blocked`) stops the run.
- Do not log SMS codes or passwords.
- Do not fabricate success. Confirm only phrases like `account created`, `you're all set`, `welcome to tiktok`. Follow-up screens (password, username, interests) are “verification succeeded” not account created.
- Do not restore OS mouse movement for Playwright.
- Do not click Send code a second time to look human.

## CLI routing (`main.py`)

1. Load distinct countries, companies, and browsers from SQL (one connection).
2. Prompt `Country` → `Company` → `Browser` (browser names from `DimBrowser`, mapped to `chrome` / `firefox` / `opera` / `edge`).
3. Snapshot all eligible customers for that country and company. Confirm `Process N eligible customers? [Y/n]`.
4. For each customer in `CustomerId` order:
   - Print the masked signup record (no extra Y/n).
   - If `firefox` → `run_desktop_workflow`, then fully close Firefox.
   - Else `launch_browser` → `run_workflow` → `session.close()`.
   - On success, insert `FactLogin` `Successful` (skip dry-run).
   - On fail, do not write FactLogin yet. Continue the rest of the batch.
5. After the first pass, retry each failed customer up to 3 times (new headed session, one Send code per session). If still fail, update `SendCodeStatus = Fail` and `SendCodeTime = GETDATE()` (or insert that Fail row if none exists today).
6. Exit `1` if any customer status starts with `Workflow stopped`.

`__main__.py` only calls `main()`.

---

## Firefox desktop path (last version)

Module: `assistant/desktop.py`. Library: `pywinauto` UIA backend + `click`/`scroll`/`move` from `pywinauto.mouse`. Pillow for window screenshots.

Do **not** launch Playwright Firefox. Start a local `127.0.0.1` proxy, then `firefox.exe -no-remote -profile artifacts/firefox-iproyal-profile` already on the signup URL (normal window, not private). Keep that profile after close. As soon as the window is open, maximize it and send `F11` so Firefox is fullscreen. Click **Continue** if it is already visible. Do not type the TikTok URL. Origin/taskbar Firefox is a fallback only. The local proxy hides the proxy password.

### Sequence

```
Country → Company → Browser → eligible list confirm
→ start local 127.0.0.1 proxy (auth from proxy.txt)
→ launch Firefox (normal window) already at https://www.tiktok.com/signup/phone-or-email/phone
→ maximize and F11 fullscreen
→ if Welcome Continue is already visible: click it
→ Allow all cookies if shown
→ skip Log in, Sign up, and Use phone or email
→ scroll/select SQL month, day, year (see scroll.mht)
→ if country button already shows +calling_code, leave it; else search and select
→ click Phone number, type national digits
→ if not dry-run: pause ~0.35–0.55s, click Send code once, wait 10s for the countdown (slow proxy)
→ if captcha: wait for operator (Enter or challenge gone, 180s)
→ close Firefox, stop the local proxy, keep the project profile (live run, success or fail)
→ next customer; after the batch, retry fails 3 times
→ insert FactLogin Successful, or update SendCodeStatus/SendCodeTime for a final Fail

Logged steps:

1. Local proxy started; Firefox opened at signup URL
2. Required fields completed (birthday, country code, phone)
3. Sending the verification code; wait 10 seconds for the countdown
4. Verification code requested successfully
5. Browser closed (once)
6. FactLogin recorded as Successful
```

### Taskbar and windows

- Local proxy: `assistant/local_proxy.py`. Firefox `user.js` has HTTP/SSL proxy `127.0.0.1:<port>` only — no username or password. Mozilla/Google update hosts are in `no_proxies_on`. Upstream is `geo.iproyal.com:11200` from `proxy_config.json`. The profile folder is `artifacts/firefox-iproyal-profile`.
- Trays: `Shell_TrayWnd`, `Shell_SecondaryTrayWnd`.
- Firefox main: `class_name=MozillaWindowClass`, title not `Authentication Required`.
- Proxy dialog: `MozillaDialogClass` or `auto_id=commonDialogWindow` or title `Authentication Required`. It is often a **child** of Firefox, not a top-level window.
- Username field: `loginTextbox` or name `User name`, else first Edit.
- Password field: `password1Textbox` or name `Password`.
- Sign in: button `Sign in` / `OK` / `Log in`, else Enter.
- Paste with tkinter clipboard (`clipboard_append` + Ctrl+V). Do **not** use raw `GlobalLock` ctypes (64-bit access violation). If paste fails, `set_edit_text` then type.
- Clicks: compute the control rectangle; refuse width/height &lt; 8 or a midpoint in the top-left 8×8 pixels (that sent the mouse to the corner). Use `pywinauto.mouse.click(coords=(x,y))`. If no valid point, `invoke()` / UIA `click()`, never `click_input` on a 0,0 box.

### TikTok bookmark

Do not type `tiktok.com` in the last version.

1. Find a visible control named like `TikTok` on `PersonalToolbar`, `PlacesToolbarItems`, `PlacesToolbar`, or `nav-bar`, in the top ~180px of the Firefox window.
2. If missing, `Ctrl+Shift+B` to show the bookmarks toolbar and search again.
3. If still missing, click `bookmarks-menu-button` or a `Bookmarks` control, then the TikTok item.
4. Fail if not found. Do not click a hidden accessibility node at (0,0).
5. Click the middle of the icon, not the corner (corner opens Edit bookmark).
6. Wait up to ~40s. A real TikTok title counts as open. The Firefox error “The connection has timed out” / “The server at www.tiktok.com is taking too long to respond” / `about:neterror` does **not**.
7. On timeout (or if TikTok never opens), retry **3 times**: click the Back arrow (`back-button` / name `Back`, else Alt+Left), then click the same TikTok bookmark again. Fill Authentication Required if it reappears. Do not use the New Tab shortcut tile for this retry.

### Login and form (UIA names)

| Step | Control |
|------|---------|
| Cookies | `Allow all` / `Accept all` |
| Log in | button/link `Log in` |
| Sign up | `Sign up` (prefer Hyperlink; fallback `data-e2e` is Playwright-only) |
| Phone form | `Use phone or email` |
| Month | combo `Month. Double-tap for more options` |
| Day | combo `Day. Double-tap for more options` |
| Year | combo `Year. Double-tap for more options` |
| Phone | edit `Phone number` |
| Send code | `Send code` / `Resend` |
| SMS | `6-digit code` / `verification code` |
| Submit | `Next` |

### Birthday scrolling (`scroll.mht`)

TikTok lists are Gecko options, not a hidden header field.

- List containers: `Month-options-list-container`, `Day-options-list-container`, `Year-options-list-container` (400px tall under the combo).
- Options: `Month-options-item-{0-11}`, `Day-options-item-{day-1}` (day 23 is `Day-options-item-22`), `Year-options-item-*` with `Name` equal to the year.
- LocalizedControlType `option` (UIA 50007).
- Person: click combo (or the visible month text), move the mouse **onto a visible option**, wheel down/up on that list, then left-click the target.

Rebuild `select_combo_value(window, combo_regex, value, kind)`:

1. Click the combo.
2. Wait for `{Kind}-options-list-container` that is actually open (height ≥ 40px).
3. Treat the visible dropdown as ~400px under the combo, **clamped above the Windows taskbar**. Do this for **day and year** the same way. Gecko’s full Day/Year stack is taller than the screen; using that rectangle dropped the pointer onto the taskbar.
4. Move the pointer onto a **visible** option (including day and year). Wheel and click only inside that viewport, in the upper part of the list, never on the taskbar.
5. December is `Month-options-item-11`. Scroll until it is in the open list; click the visible part of the last row, not a point below the list. Do not treat off-screen UIA nodes as selected.
6. Loop: year ~45s, day ~16s, month ~10s. If the target is already among the visible rows, click it; do not keep scrolling. If only a thin slice is on screen, wheel it into the middle first, then click. Else wheel toward the value (down for later months / older years / later days such as 23). After a matching click, if the list is still open, click the same row again; do not wheel away. Do not treat a closed list as success unless that matching row was clicked.
7. Do not `invoke()` an off-screen option and treat that as success. Do not click or wheel on the taskbar.
8. After month/day/year, confirm the closed combos show the SQL values. Then find `Send code` as a Button (exact name, then Resend, then contains).
9. If the value never becomes clickable, fail: `The birthday value {value} was not found.`

Use the **SQL** birthday, not the sample September 23 1997 from `scroll.mht`. That recording is the interaction style only.

### Timing (fast pace)

The live wait list is **[STEPS.md](STEPS.md)**. Edit that file, then ask to update the code from it. Values below match STEPS.md at the time of the last rebuild.

- Proxy dialog wait: ~4s if it does not appear.
- TikTok title wait: ~40s (proxy is slow). Do not treat a still-loading page as a timeout at ~22s. Retries wait ~30s.
- After TikTok title is ready: ~80–100 ms, then cookies once, then Log in (full-page fallback kept). CAPTCHA guard runs after Log in. Do not pre-scan login/signup/phone form.
- After Log in / Sign up / Use phone or email: ~0.4–0.7s, then wait up to ~20s for the phone form. Month probe uses no full-page fallback; Log in still does.
- Birthday lists: year ~45s max (enough to reach years such as 1980), day ~16s, month ~10s. Larger wheel steps when the target is far.
- Phone keys: ~20–40ms.
- Before Send code: ~0.35–0.55s. After the click: wait **10 s** before reading success/fail (slow proxy can hide 59, 58, 57).
- CAPTCHA wait stays 180s (human). Do not go back to 400–3200ms field gaps.

### Desktop CAPTCHA / rate limit

Scan visible control text for the same CAPTCHA and rate-limit regexes as `captcha.py`. If CAPTCHA: print that the person must complete it in Firefox and press Enter. Do not touch the challenge.

Desktop failures use `record_desktop_failure` (title + window screenshot). Do not close the user’s Firefox.

---

## Playwright path (Chrome / Edge / Opera)

Modules: `browser.py`, `steps.py`. Firefox does not use this path.

Launch: `headless=False`, locale `en-US`, viewport 1280×900, default timeout 15s.

- Chrome: `channel="chrome"`
- Edge: `channel="msedge"`
- Opera: `executable_path` of `opera.exe`
- `USE_PROXY` is False; Chromium gets `--no-proxy-server`.

## Exceptions and stop messages

- `UserDeclined` — operator or missing data. Status: `Workflow stopped. No account creation was confirmed.`
- `StepFailure(step, message)` / `DesktopFailure` — recorded failure, same stop status.
- Unexpected errors: mask secrets, record failure step 0.

Success statuses:

- Dry-run: `Field check finished. Verification code was not requested. No account creation was confirmed.`
- Site confirmed: `Account creation was confirmed by the website.`
- Code accepted but follow-up only: `No account creation was confirmed.`

## Rebuild checklist

1. Create the `assistant` package and files listed above.
2. Add `requirements.txt` and install packages.
3. Add `sql_config.json` and `database login.md` (real password only in that md file).
4. Add `proxy.txt` (and optional `proxy_config.json`).
5. Implement SQL lookup + confirm before any browser work.
6. Implement Firefox desktop path exactly as in **Firefox desktop path**.
7. Implement Playwright path for Chrome, Edge, and Opera only.
8. Keep CAPTCHA human-only, one Send code, masked logs.
9. After a live success, insert `FactLogin` `Successful`. After the batch, retry fails 3 times, then update `SendCodeStatus` and `SendCodeTime` for customers that still fail. Skip dry-run.
10. Keep `proxy.txt` (IPRoyal auth). Firefox uses `artifacts/firefox-iproyal-profile` and the local proxy; do not put passwords in `user.js`. Do not send Mozilla/Google updates through IPRoyal.
11. Run `python -m assistant`, choose a country, company, and browser from the SQL lists. Confirm the eligible batch. Firefox uses the taskbar path.

## What not to rebuild

- Seznam / Google / TinyURL start pages (removed).
- Typing `tiktok.com` in the address bar (replaced by the bookmark).
- Opening Notepad to copy `proxy.txt` (Python reads the file).
- OS-wide mouse.py / Grokbot / Playwright Firefox launch for the Firefox path.
- Hardcoded birthday April 22 1996 or September 23 1997 — always use the SQL row.
- Second Send code click.
- CAPTCHA solvers.
- Passwords in Python source.
