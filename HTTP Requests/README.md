# HTTP traffic capture and replay lab

This folder is a **new** system. It does **not** change the existing Firefox TikTok assistant.

It captures Chrome HTTP/HTTPS traffic with mitmproxy, decodes it, finds request order and reused values, and replays **authorized** requests against a **local mock server**. It does not forge TikTok signatures or log in to TikTok over unofficial APIs.

## Install

```
python -m pip install -r "HTTP Requests/traffic_replay_system/requirements.txt"
```

Install mitmproxy (already listed in requirements.txt):

```
python -m pip install -r "HTTP Requests/traffic_replay_system/requirements.txt"
```

Decode / analyze / mock replay also work offline with the sample fixture (no mitmproxy needed).

## Fetch TikTok over HTTP (no browser)

From the `HTTP Requests` folder:

```
python -m traffic_replay_system fetch
```

This starts mitmproxy, sends one HTTPS GET to `https://www.tiktok.com/` through it, prints the status and a short body preview, and writes captured flows to `traffic_replay_system/data/raw_flows/capture.json`. It does **not** open Chrome or Firefox and does **not** perform login or Send code.

This is a public homepage request only. It is not unofficial TikTok login/signup.

## Eligible customers (same policy as the Firefox project)

From the `HTTP Requests` folder:

```
python -m traffic_replay_system eligible
```

That asks **Country** then **Company** from SQL (same lists as the previous project). It does not ask for a browser and does not Send code.

It then counts `DimCustomer` people who are justified to Send code today:

1. Phone number is present
2. No Successful `FactLogin` today for that company (first attempt today, or Fail today without Successful)

This path prints `[Path] HTTP_LAB`. It is **count-only**. It does not open a browser, does not ask `Start this customer?`, and does not Send code.

```
python -m traffic_replay_system batch
```

is the same count-only report. For headed signup use the original assistant from the `TikTok` folder:

```
python -m assistant
```

That path prints `[Path] BROWSER_ASSISTANT` and launches a browser after `Y`.

`python -m assistant` from the TikTok folder now does **HTTP then UI**: public GET `/`, `/login`, `/signup` first, then a headed browser so you can click Send code. It does not POST unofficial Send code requests.

## Procedure guide (`samplelogin.mht`)

`samplelogin.mht` is the **step list only** (proxy → TikTok homepage → Log in → Sign up → Use phone or email → birthday → phone → Send code). It is not a browser script.

From the `HTTP Requests` folder:

```
python -m traffic_replay_system guide
```

That first runs the same Country/Company eligibility count, then fetches the public documents from the recording (`/`, `/login`, `/signup`) through mitmproxy. Month/Day/Year, phone typing, and Send code stay UI-only. The Firefox assistant still owns those clicks.

## Decode, analyze, replay (offline sample)

From the `HTTP Requests` folder:

```
python -m traffic_replay_system run --mode mock
python -m unittest traffic_replay_system.tests.test_pipeline
```

Reports go to `traffic_replay_system/data/reports/` with cookies and tokens redacted.

## Live replay

`--mode live --base-url <authorized-host>` resends captured requests as-is to a host you already control. Headers such as `X-Gorgon` are **dropped**, not invented. Those requests are recorded as `dynamic/protected field — not replayed`.
