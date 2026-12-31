# Usage statistics (telemetry)

When you opt in, the app sends hourly counts of accounts by broker and API calls by category, duration and outcome. A random installation ID groups reports from the same installation. Volrix uses these counts to monitor broker response times and connection errors.

Usage statistics are **off by default**. Installs are counted separately; see [Install count](#install-count). Upgrades from automatic reporting require a fresh opt-in. Pending reports from the previous default are discarded. Enable reporting in **Settings → Usage statistics**. There is no
environment variable for it. **Settings → Usage statistics → See what's sent** shows the last report
exactly as it was sent. This page lists every field.

## What is sent

One JSON report per completed hour (UTC), `POST`ed to `https://api.volrix.ai/telemetry/live`.
This is the whole report; there are no other fields:

```json
{
  "schema": 1,
  "instance_id": "8f7c3d1e-2b9a-4c6e-9f1d-0a2b3c4d5e6f",
  "app_version": "0.1.0",
  "period_start": "2026-11-29T09:00:00Z",
  "period_minutes": 60,
  "brokers": [
    {
      "broker": "kite",
      "accounts": 2,
      "calls": [
        {
          "op": "place_order",
          "count": 14,
          "errors": {"timeout": 0, "unreachable": 0, "rate_limited": 0, "session_expired": 0, "rejected": 1, "other": 0},
          "latency_ms_buckets": [0, 1, 6, 5, 1, 1, 0, 0, 0, 0, 0]
        }
      ]
    }
  ]
}
```

Every field:

| Field | What it is |
|---|---|
| `schema` | The report format, `1` |
| `instance_id` | A random UUID (version 4) made by this app the first time usage statistics are on, kept in its settings. It only groups one app's hourly reports together. It is not derived from anything about you, and **Reset ID** in Settings replaces it with a new random one |
| `app_version` | The app's version as plain `x.y.z` (e.g. `0.1.0`), nothing else: no commit, branch or build details |
| `period_start` | The UTC hour the report covers, always on the hour |
| `period_minutes` | Always `60` |
| `brokers[].broker` | The broker's code in the app (`kite`, `fyers`, `angelone`, `paper`, …) |
| `brokers[].accounts` | How many accounts of that broker are saved in the app |
| `brokers[].calls[].op` | The kind of broker API call: `place_order`, `modify_order`, `cancel_order`, `order_book`, `positions`, `funds`, `quotes`, `history`, `login` or `other` |
| `brokers[].calls[].count` | How many such calls finished in the hour |
| `brokers[].calls[].errors` | How many of them failed, by category: `timeout` (no answer in time), `unreachable` (the connection or the static IP failed), `rate_limited` (the broker said slow down), `session_expired` (the broker refused the session), `rejected` (the broker answered with an error, e.g. an order rejected), `other` (among them an answer that couldn't be read, `UnreadableAnswer`). Only the category: never the broker's message |
| `brokers[].calls[].latency_ms_buckets` | How long the calls took, as counts in 11 buckets with upper bounds of 25, 50, 100, 200, 300, 500, 750, 1,000, 2,000, 5,000 ms and more. Measured from just before the request to the parsed answer. Timeouts and unreachable calls aren't in the buckets (they got no answer); the Paper broker's calls never are (it is simulated) |

A broker with no saved accounts and no calls in the hour is left out. An hour with nothing at all is
not sent. The Paper account the app always creates counts as an account, so an opted-in app normally
sends one report every hour.

To see exactly what your app sends, open **Settings → Usage statistics → See what's sent**: it
shows the last report as it was sent, or the one waiting to go if none was sent yet.

## What the report excludes

- Credentials, tokens, API keys and TOTP secrets; broker client or user IDs; account labels; your
  email or name.
- IP addresses of any kind (this server's, a static IP's or a proxy's), proxy addresses, hostnames,
  and whether an account uses a static IP.
- Instrument symbols; order IDs, quantities and prices; P&L, funds and margin.
- Strategies: their names, code, or how many run, live or paper.
- The text of any error message.
- Your operating system, CPU type, Python version or how the app is deployed.
- Market data stream connections, reconnects or downtime.
- Whether the MCP server or API tokens are used, and whether a volrix.ai account is connected, or
  anything about it.
- The commit or branch the app runs.

The report holds only the fields in the table above. The server rejects any report with other
fields.

## How often, and what happens when sending fails

- One report per completed hour, built a few minutes after the hour ends and sent from a
  background task in the backend with a 5-second timeout. Nothing is sent while you place an
  order or load a page.
- A report that can't be sent (no network, server error) is kept and tried again after 5 minutes,
  then 10, 20, up to once an hour. When the server asks to slow down, the app waits at least as
  long as it asks (up to 6 hours).
- Unsent reports are kept for 24 hours at most (at most 24 reports); older ones are dropped.
- A report the server refuses as invalid is dropped, not retried.
- Repeating a report is safe: the server keeps one report per `instance_id` and hour.
- The first report covers the first full hour after usage statistics are turned on.

## Where it goes

`https://api.volrix.ai/telemetry/live` (the backend's `VOLRIX_API_URL` plus `/telemetry/live`;
`TELEMETRY_URL` replaces the whole address). As with any HTTPS request, the receiving server can see the source IP address. The report itself contains no IP address field.

## Turning it off

- **Settings → Usage statistics**: switch off **Send anonymous usage statistics**. It takes effect
  at once: nothing more is sent (a report being sent at that moment is cancelled), the counts kept
  in memory and every unsent report are cleared, and the other services stop counting within a
  minute. Turning it back on starts fresh: the first report covers the next full hour.

## Install count

Separately from usage statistics, the app tells Volrix that this install exists, so we know how many
are in use. This is **on by default**. It `POST`s two fields to `https://api.volrix.ai/telemetry/install`:

```json
{"install_id": "5b0e6c1a-7d43-4f0b-9a55-1c2d3e4f5a6b", "app_version": "0.1.0"}
```

- `install_id` is a random UUID made for this purpose. It isn't derived from anything about you, and it
  is not the `instance_id` above, so the two can't be matched by ID.
- It is sent once a day, and once after an update. Nothing is sent before the owner's account is created.
- The server keeps the ID, the first and latest version, and when it first and last heard from the
  install. It can see the source IP address, as with any HTTPS request, but doesn't store it with the count.
- Turn it off with **Settings → Usage statistics → Count this install**. It is also off if you turned
  usage statistics off yourself and haven't switched the count on.

The MCP server can read the setting (`get_usage_statistics_settings`) but has no tool to change it.
