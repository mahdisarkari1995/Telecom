# Step waits (Firefox)

Edit the numbers in this file, then ask: **update the code from STEPS.md**.

- **Pause** = sleep after a click, before the next action (milliseconds, random between low and high).
- **Timeout** = max time to wait for a window, page, or button to appear (seconds).
- Do not set control lookups under **1.5 s**. Firefox UIA scans miss Month / Day / Phone if the lookup is shorter.
- Do not put passwords in this file.

---

## 1. Open Firefox from the taskbar

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before clicking the taskbar button | `80-160` ms | Click Firefox |
| Wait for the Firefox window | `12` s | Proxy dialog, or click the button again |
| Pause if Firefox did not open | `150-280` ms | Click Firefox again |
| Wait for the window (second try) | `8` s | Fail if still closed |

## 2. Proxy Authentication Required (if shown)

| Wait | Value | Next step |
|------|-------|-----------|
| Wait for the dialog after Firefox opens | `4` s | If none, go to the TikTok bookmark |
| Pause before username paste | `80-160` ms | Paste username from `proxy.txt` |
| Pause before password paste | `80-160` ms | Paste password from `proxy.txt` |
| Pause before Sign in | `80-160` ms | Click Sign in |
| Wait for the dialog to close | `6` s | TikTok bookmark |
| Wait for the dialog after the bookmark click | `3` s | Wait for TikTok |

Paste gaps inside the field: `50-90` ms after click, `30-60` ms after Select All, `40-80` ms after copy, `50-90` ms after Ctrl+V.

## 3. TikTok bookmark

| Wait | Value | Next step |
|------|-------|-----------|
| Pause after focusing Firefox | `120-220` ms | Click the TikTok bookmark (center of the icon) |
| Pause if the toolbar is hidden (`Ctrl+Shift+B`) | `180-300` ms | Search the toolbar again |
| Pause after the bookmark click | `150-280` ms | Wait for TikTok to load |

Do not type `tiktok.com` in the address bar.

## 4. Wait for TikTok to open

| Wait | Value | Next step |
|------|-------|-----------|
| Wait for a real TikTok title (not the timeout error page) | `40` s | Log in, or retry |
| Pause after TikTok is actually open | `150-280` ms | Report “TikTok opened” |

Timeout page = “The connection has timed out” / `about:neterror`. That is **not** success.

## 5. If TikTok timed out: Back, then bookmark (up to 3 times)

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before Back | `80-160` ms | Click the Back arrow |
| Pause after Back | `150-280` ms | Click the TikTok bookmark again |
| Wait for proxy dialog on retry | `3` s | Wait for TikTok |
| Wait for TikTok on each retry | `30` s | Next retry, or fail after 3 |

## 6. TikTok homepage → Log in

| Wait | Value | Next step |
|------|-------|-----------|
| Pause after “TikTok is open” | `1000-1600` ms | Cookies / Log in (page must render) |
| Cookies button lookup | `0.4` s | Click Allow all if shown |
| Pause after cookies | `80-160` ms | Look for Log in |
| Wait for Log in / Sign up to be visible | `18` s | Click Log in |
| Log in button lookup | `8` s | Click Log in |
| Pause after Log in | `400-700` ms | Sign up (dialog must open) |

## 7. Sign up

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before Sign up | `250-400` ms | Click Sign up |
| Sign up lookup | `2` s | Click Sign up |
| Pause after Sign up | `500-800` ms | Use phone or email (modal must open) |

## 8. Use phone or email → phone form

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before “Use phone or email” | `400-700` ms | Click that link if the form is not already open |
| “Use phone or email” lookup | `10` s | Click it |
| Pause after that click | `500-800` ms | Wait for Month + Phone number |
| Month / Phone lookups (each poll) | `1.5` s | Must stay ≥ 1.5 s |
| Wait for the phone form to be ready | `20` s | Fill birthday |

## 9. Birthday — Month, then Day, then Year

Same pattern for each list. Wheel on a **visible** option inside the ~400px dropdown. Never click the taskbar. Day uses the same viewport rule as year.

| Wait | Value | Next step |
|------|-------|-----------|
| Combo lookup | `4` s | Click Month / Day / Year |
| Pause before opening the list | `50-90` ms | Click the combo |
| Pause after opening the list | `80-140` ms | Hover a visible option, then wheel |
| Wait for the open list | `1.5` s | Scroll |
| **Month** max scroll time | `10` s | Click the month, then Day |
| **Day** max scroll time | `16` s | Click the day, then Year |
| **Year** max scroll time | `18` s | Click the year, then country / phone |
| Pause between wheel ticks | `18-35` ms | Keep scrolling |
| Pause after clicking the value | `60-110` ms | Close list, next combo |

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

## 12. Send code (live run only, once)

| Wait | Value | Next step |
|------|-------|-----------|
| Pause after focusing Firefox | `80-150` ms | Find Send code |
| Send code lookup (first try) | `2.5` s | Click, or try Resend |
| Pause before clicking Send code | `350-550` ms | Click Send code **once** |
| Pause after the click | `150-250` ms | Wait for TikTok’s response |
| Wait for sent / CAPTCHA / blocked text | `8` s | Close browser, or CAPTCHA pause |

Do not click Send code a second time.

## 13. CAPTCHA (human only)

| Wait | Value | Next step |
|------|-------|-----------|
| Operator completes the challenge in Firefox | `180` s | Press Enter, or wait until it is gone |

No solver. No slider bot.

## 14. Close browser and FactLogin

| Wait | Value | Next step |
|------|-------|-----------|
| Pause before close | `60-120` ms | Close Firefox |
| Wait for Firefox to close | `5` s | Insert FactLogin |

Then insert `DW.dbo.FactLogin`:

- `SendCodeStatus` = `Successful` if Send code was accepted, else `Fail`
- `SendCodeTime` = SQL `GETDATE()` (hour/minute/second)
- Skip this insert on `--dry-run`

---

## How to change timing

1. Change only the numbers in the **Value** column (keep `ms` or `s`).
2. Save this file.
3. Ask to **update the code from STEPS.md**.
4. Do not lower Month / Phone / Sign up lookups below `1.5` s.
5. Do not lower the first TikTok wait below `30` s if the proxy is still slow (a short wait logs a false timeout, then Back + bookmark).
