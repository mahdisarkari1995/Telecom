# Step waits (Firefox)

Edit the numbers in this file, then ask: **update the code from STEPS.md**.

- **Pause** = sleep after a click, before the next action (milliseconds, random between low and high).
- **Timeout** = max time to wait for a window, page, or button to appear (seconds).
- Do not set control lookups under **1.5 s**. Firefox UIA scans miss Month / Day / Phone if the lookup is shorter.
- Do not put passwords in this file.

---

## 1. Open Firefox on the TikTok signup form first

Start a local `127.0.0.1` proxy that injects IPRoyal auth from `proxy.txt`. Launch a **normal** Firefox window with `-no-remote -profile artifacts/firefox-iproyal-profile` already on `https://www.tiktok.com/signup/phone-or-email/phone`. Reuse that profile (do not delete it on close) so Firefox settings packs are not downloaded again. Mozilla/Google update hosts bypass the proxy. Do **not** type the TikTok URL in the address bar. As soon as the window is open, put Firefox in **fullscreen**. If Welcome Continue is already visible, click it. Firefox will not ask for a proxy username or password.

| Wait | Value | Next step |
|------|-------|-----------|
| Wait for the Firefox window | `12` s | Signup URL, or Continue |
| Pause if Firefox did not open | `150-280` ms | Wait again, or click the taskbar Firefox button |
| Wait for the window (second try) | `8` s | Fail if still closed |
| Fullscreen | maximize, then `F11` | Fill the monitor. Do not send F11 again if it is already fullscreen. |
| Welcome to Firefox Continue | no wait | Click Continue only if it is already visible. If it is not shown, go on. |
| Proxy dialog with local proxy | skip | Do not walk the Firefox tree. Local proxy already has auth. |
| After Firefox is open | ComboBox Month/Day/Year | Fill birthday as soon as those three lists exist |

## 2. Proxy Authentication Required (fallback only)

The local proxy should hide this dialog. If Firefox still asks, paste from `proxy.txt`. If it does not ask, skip this.

| Wait | Value | Next step |
|------|-------|-----------|
| Wait for the dialog after the signup URL | `8` s | If none, wait for TikTok |
| Pause before username paste | `80-160` ms | Paste username from `proxy.txt` |
| Pause before password paste | `80-160` ms | Paste password from `proxy.txt` |
| Pause before Sign in | `80-160` ms | Tick Remember password if shown, then Sign in |
| Wait for the dialog to close | `6` s | Wait for TikTok |

Paste gaps inside the field: `50-90` ms after click, `30-60` ms after Select All, `40-80` ms after copy, `50-90` ms after Ctrl+V.

## 3. Signup URL

Firefox is launched already on `https://www.tiktok.com/signup/phone-or-email/phone`. Do not type or paste this URL in the address bar.

## 4. Wait for TikTok signup to open

Ready = Month, Day, and Year ComboBoxes are visible. Do not wait for the window title or address bar.

| Wait | Value | Next step |
|------|-------|-----------|
| Wait for Month / Day / Year ComboBoxes | `6` s | Fill birthday. Do not sit after the lists are visible. |

Timeout page = title “The connection has timed out” / `about:neterror`. That is **not** success. If the combos never appear, retry (section 5).

## 5. If TikTok timed out: write the signup URL again (up to 3 times)

| Wait | Value | Next step |
|------|-------|-----------|
| Wait for proxy dialog on retry | skip if local proxy | Wait for ComboBoxes |
| Wait for Month / Day / Year on each retry | `30` s | Next retry, or fail after 3 |

## 6. Cookies

| Wait | Value | Next step |
|------|-------|-----------|
| Cookies button lookup | one Button scan | Click Allow all if shown (once; no full-page fallback) |
| Pause after cookies | `80-160` ms | Use phone or email |

## 7. Sign up (not used when the signup URL is opened directly)

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before Sign up | `250-400` ms | Click Sign up |
| Sign up lookup | `8` s | Click Sign up |
| Pause after Sign up | `400-700` ms | Use phone or email (modal must open) |

## 8. Phone form (signup URL already shows it)

Do **not** click “Use phone or email”. The address is `https://www.tiktok.com/signup/phone-or-email/phone`, so Month, Day, and Year are already on the page.

| Wait | Value | Next step |
|------|-------|-----------|
| Month / Day / Year check | one ComboBox scan | Fill immediately when all three are visible. Do not wait extra after TikTok is open. |
| Wait for the phone form only if combos are not visible yet | `6` s | Fill birthday at once |

## 9. Birthday — Month, then Day, then Year

Same pattern for each list. Wheel on a **visible** option inside the ~400px dropdown. Never click the taskbar. Day uses the same viewport rule as year.

If the target month, day, or year is already in the open list, click that row. Do not keep scrolling past it. After the click, if the list is still open, click the same row again. Do not treat a closed list as success unless that matching row was clicked. A thin slice at the edge of the list is not a click — scroll it into the middle first.

| Wait | Value | Next step |
|------|-------|-----------|
| Combo lookup | `4` s | Click Month / Day / Year |
| Pause before opening the list | `50-90` ms | Click the combo |
| Pause after opening the list | `80-140` ms | Hover a visible option, then wheel |
| Wait for the open list | `1.5` s | Scroll |
| **Month** max scroll time | `10` s | Click the month, then Day |
| **Day** max scroll time | `16` s | Click the day, then Year |
| **Year** max scroll time | `45` s | Click the year, then country / phone |
| Pause between wheel ticks | `18-35` ms | Keep scrolling |
| Pause after clicking the value | `100-180` ms | List closed, next combo |

Day 23 is `Day-options-item-22`. December is `Month-options-item-11`.

## 10. Country (only if the calling code is not already shown)

| Wait | Value | Next step |
|------|-------|-----------|
| Country button lookup | `5` s | Click it |
| Pause before / after opening the list | `100-180` ms | Search box |
| Pause after search click | `50-90` ms | Type country prefix |
| Type each letter | `30-60` ms | Wait for the option |
| Pause after typing | `150-250` ms | Click the country |
| Pause after selecting the country | `100-180` ms | Phone number |

## 11. Phone number

| Wait | Value | Next step |
|------|-------|-----------|
| Phone field lookup | `3` s | Click Phone number |
| Pause before click | `80-140` ms | Click the field |
| Pause after click | `50-90` ms | Type national digits only |
| Type each digit | `20-40` ms | Next digit |
| Pause after the number | `80-140` ms | Send code (or stop if `--dry-run`) |

`--dry-run` stops here. No Send code. No FactLogin row.

## 12. Send code (live run only, once) — Step 3 then Step 4

| Wait | Value | Next step |
|------|-------|-----------|
| Pause after focusing Firefox | `80-150` ms | Find Send code |
| Send code lookup (first try) | `2.5` s | Click, or try Resend |
| Pause before clicking Send code | `350-550` ms | Click Send code **once** |
| Wait after the click | `10` s | Slow proxy: countdown 59, 58, 57 may appear late |
| Wait for sent / CAPTCHA / blocked / `Ns` countdown | `8` s | Step 4 success, then close |

Do not click Send code a second time.

Logged steps:

1. Local proxy, Firefox opened at signup URL
2. Required fields completed (birthday, country, phone)
3. Sending the verification code, then wait 10 seconds for the countdown
4. Verification code requested successfully
5. Browser closed (once)
6. FactLogin recorded

## 13. CAPTCHA (human only)

| Wait | Value | Next step |
|------|-------|-----------|
| Operator completes the challenge in Firefox | `180` s | Press Enter, or wait until it is gone |

No solver. No slider bot.

## 14. Close browser and FactLogin

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before close | `60-120` ms | Close Firefox |
| Wait for Firefox to close | `5` s | Next customer, or FactLogin |

After the full batch, retry each failed customer up to **3** times (new Firefox session each time). Then write `DW.dbo.FactLogin`:

- `SendCodeStatus` = `Successful` if Send code was accepted on any attempt
- `SendCodeStatus` = `Fail` only after those retries still fail
- `SendCodeTime` = SQL `GETDATE()` (hour/minute/second); for a final Fail, update today’s row if it already exists
- Skip this write on `--dry-run`

---

## How to change timing

1. Change only the numbers in the **Value** column (keep `ms` or `s`).
2. Save this file.
3. Ask to **update the code from STEPS.md**.
4. Do not lower Month / Phone / Sign up lookups below `1.5` s.
5. After the signup URL, as soon as TikTok signup is open, fill birthday. Do not add a pause after the page is visible.
