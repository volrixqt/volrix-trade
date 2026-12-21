<p align="center">
  <img src="frontend/public/brand/volrix-symbol-grey.svg" width="88" alt="Volrix Trade">
</p>

<h1 align="center">Volrix Trade</h1>

<p align="center">
  <strong>Self-hosted live algorithmic trading for Indian markets and Delta Exchange India.</strong><br>
  Stream live ticks, compute option Greeks, test on paper, and run Python strategies across multiple broker accounts from one workspace.
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> ·
  <a href="#supported-brokers">Brokers</a> ·
  <a href="#architecture">Architecture</a> ·
  <a href="#your-first-paper-run">First paper run</a> ·
  <a href="#server-setup">Server setup</a> ·
  <a href="#documentation">Docs</a> ·
  <a href="docs/security.md">Security</a>
</p>

Volrix Trade is a single-owner, self-hosted trading platform built with FastAPI, Next.js, NATS, and Redis. Run Python strategies across **NSE** (cash and F&O), **BSE** (F&O), **MCX** (commodities F&O), and **Delta Exchange India** (BTC and ETH options and perpetuals). Start any strategy on the built-in **Paper account** using live market data, then run paper and live broker accounts side by side to compare fills, reconcile positions, and review net P&L per account.

## Key features

- **Live market data, history & Greeks:** Stream ticks from supported brokers, build 1-minute candles, archive ticks, download and backfill historical 1-minute and daily candles into DuckDB, and compute live and historical option Greeks plus ATM straddle series.
- **Sandboxed Python strategies:** Paste a Python `Strategy` class or import saved strategies from Volrix. Supports multi-leg entries, strike selection (moneyness, premium, delta), stops, targets, trailing stops, re-entries, custom trading-day/DTE schedules, and `MultiStrategy` across multiple symbols.
- **Multi-account execution & reconciliation:** Route one strategy across Paper and multiple live broker accounts with per-account lot multipliers, automatic freeze-quantity slicing, broker rate-limit pacing, optional hedge-first ordering, and live broker order/position reconciliation.
- **Independent leg protection:** A dedicated leg manager monitors open stops, targets, and trailing stops even while a strategy stops or restarts.
- **Performance & charges:** Track gross and net P&L, drawdowns, Sharpe/Sortino/Calmar ratios, realized fill slippage against signal prices, and Indian statutory/brokerage or Delta fee breakdowns.
- **Operations & integrations:** Scheduled automatic broker logins, per-account static IP / SOCKS proxy routing, workspace kill switch, TOTP two-factor sign-in, Telegram alerts and commands, scoped REST API tokens, and an MCP server (`/api/mcp`).

## Supported brokers

Volrix Trade ships ten live broker adapters and a built-in **Paper** broker in [`brokers/`](brokers/). You can use one account for market data and different accounts for execution.

| Broker | Markets / segments | Login | Live feed (stream limit) | Historical candles | Notable limits |
| --- | --- | --- | --- | --- | --- |
| **Zerodha Kite** | NSE EQ, NSE F&O, BSE F&O, MCX F&O | Browser or auto | Recommended (3 × 3,000, OI) | 1m (60 d/req, OI), Daily | Orders 10/s, 400/min, 5,000/day; broker requires registered static IP |
| **Angel One** | NSE EQ, NSE F&O, BSE F&O, MCX F&O | Browser or auto | Recommended (3 × 1,000, OI) | 1m (30 d/req, OI), Daily | No IOC on MCX; MTF unverified; order book 1/s; static IP required |
| **FYERS** | NSE EQ, NSE F&O, BSE F&O, MCX F&O | Browser or auto | Recommended (1 × 5,000 Prime; no live OI) | 1m (97 d/req, 364 d depth, OI), Daily | Standard plan capped at 100 symbols; live OI ignored; no AMO |
| **Upstox** | NSE EQ, NSE F&O, BSE F&O *(no MCX orders)* | Browser or auto | Recommended (2 × 1,000, OI) | 1m (30 d/req, OI), Daily | Live feed ~1 s sampled; MCX orders blocked (unverified unit); MTF unverified; static IP required |
| **5paisa** | NSE EQ, NSE F&O, BSE F&O, MCX F&O | Browser or auto | Backup (1 × 1,000 provisional, OI unverified) | 1m (120 d/req, no OI), Daily | No IOC; MTF unverified; live OI takes a second subscription per contract |
| **Kotak Neo** | NSE EQ, NSE F&O, BSE F&O *(no MCX orders)* | API (TOTP) | Backup (2 × 3,000, OI) | 1m (30 d/req, no OI) | No daily history; no MCX orders; no IOC on MCX; MTF unverified; static IP required |
| **Nubra** | NSE EQ, NSE F&O, BSE F&O *(no MCX orders)* | API (TOTP) | Backup (2 × 2,000, MCX OI unverified) | 1m (30 d/req, 90 d depth, OI), Daily | No MTF; no MCX orders; AMO requires `LIMIT` + `DAY`; quote batch size 1 |
| **Arrow** | NSE EQ, NSE F&O, BSE F&O *(no MCX orders)* | Browser or auto | Backup (2 × 1,000, OI) | 1m (60 d/req, OI), Daily | No MTF; no AMO; no MCX orders; whole-second stream timestamps |
| **Pocketful** | NSE EQ, NSE F&O, BSE F&O *(no MCX orders)* | Browser or auto | Backup (2 × 1,000, OI) | 1m (60 d/req, no OI) | No daily history; no MCX orders; no MCX REST quotes; MTF unverified; quote batch size 1 |
| **Delta Exchange India** | `DELTA_FO` (BTC & ETH options and perpetuals) | API key & secret | Recommended, public (2 × 1,500 measured, OI) | 1m (7 d/req, OI, public) | `CARRYFORWARD` only; no AMO; no daily history; public feed/history need no login |
| **Paper** | NSE EQ, NSE F&O, BSE F&O, MCX F&O, `DELTA_FO` | Always logged in | None (fills from live stream) | — | Simulated fills from live prices; requires a broker feed for market data |

See the [broker compatibility matrix](docs/brokers.md) for live order check notes, feed caveats, and market details.

## Quick start

**Requirements:** **Docker Engine 26+** (Linux containers) and **Docker Compose 2.24+**. Docker builds or runs all Python and Node.js services, so local Node.js and Python runtimes are not needed for source installs.

Choose a [managed install](#managed-install) for Ed25519-signed releases and in-app updates, [start locally](#start-locally) from source with `scripts/install.sh`, or [deploy to a VPS](#server-setup). Use a dedicated Docker host and [back up existing workspaces](#updates-and-backups) before switching installation methods.

### Managed install

Check [volrix.trade/install](https://volrix.trade/install/) to review the scripts and downloads first. On macOS or Linux you also need **Python 3.9+** and **curl**.

```sh
# macOS / Linux
curl -fsSL https://volrix.trade/install.sh | sh
```

```powershell
# Windows x64 (PowerShell)
irm https://volrix.trade/install.ps1 | iex
```

The manager verifies signed release metadata against digest-pinned images, starts [localhost:8080](http://localhost:8080), and enables **Software updates** in the sidebar. Rerun it after a reboot or configure automatic `resume` ([managed installation guide](docs/security.md#managed-installations)).

### Start locally

Requires **Git**, **OpenSSL**, **Docker Engine 26+**, and **Docker Compose 2.24+**. (Git is optional if you downloaded a source archive instead of cloning.)

```sh
git clone https://github.com/volrixqt/volrix-trade.git
cd volrix-trade
./scripts/install.sh
```

The [installer](scripts/install.sh) generates encryption and service keys in `.env` and `service.env`, asks how you want to reach the app, gets the images, and starts the Compose stack. **Press Enter or `2` for local access** (`http://localhost:8080`).

When the checkout is a published release, the installer downloads that release's prebuilt images, which takes a few minutes. Any other checkout, such as `main`, builds the images on your machine, which can take 10 to 25 minutes. To install the newest release:

```sh
VOLRIX_REF=latest ./scripts/install.sh
```

For unattended runs without prompts:

```sh
# Localhost only (default for fresh unattended installs)
VOLRIX_ACCESS=local ./scripts/install.sh

# Public HTTPS through built-in Caddy (point DNS A record and open TCP 80/443 first)
VOLRIX_DOMAIN=trade.example.com ./scripts/install.sh
```

Open [localhost:8080](http://localhost:8080) (or your HTTPS domain) and create the owner account. On a public install, enter the **one-time setup code** printed in the terminal. Verify the stack from the host with:

```sh
curl -fsS http://127.0.0.1:8080/api/health
```

Expect `{"status":"ok"}`.

<details>
<summary>Compose-only setup (without scripts/install.sh)</summary>

From the folder containing `compose.yaml`, run:

```sh
docker compose up -d --build
```

This starts locally on `http://127.0.0.1:8080`, and the one-shot `keys` service generates missing keys in Docker volumes. To use file-based keys in `.env` and `service.env` instead, run `./scripts/init-env.sh --production` **before the first start**. See [key storage and backup](docs/security.md#where-the-keys-come-from).

</details>

### Reaching the app: local vs public access

| Mode | How to configure | How to open Volrix Trade |
| --- | --- | --- |
| **Localhost** | Choose `2` or `VOLRIX_ACCESS=local` | [localhost:8080](http://localhost:8080) on the same machine |
| **Remote via SSH tunnel** | Choose `2` or `VOLRIX_ACCESS=local` on the server | Run `ssh -N -L 8080:localhost:8080 user@server` locally, then open [localhost:8080](http://localhost:8080) |
| **Public HTTPS (built-in Caddy)** | Choose `1` + domain, or `VOLRIX_DOMAIN=trade.example.com` | `https://trade.example.com` (Caddy obtains a Let's Encrypt certificate on first visit; requires TCP 80 and 443) |
| **Public IP only** | Choose `1` and leave domain blank, or `VOLRIX_ACCESS=public` | `http://<server-ip>` on port 80 (unencrypted — use SSH or link a domain in **Settings → Domain** for sign-in) |
| **Existing reverse proxy** | Choose `2` (`VOLRIX_ACCESS=local`), create owner locally | Proxy HTTPS to `http://127.0.0.1:8080` and set `PUBLIC_URL`, `ALLOWED_ORIGINS`, and `TRUSTED_PROXY_HOPS` in `.env` |

Notes on `scripts/install.sh` behaviour:
- Port `8080` always stays bound to `127.0.0.1`; public mode adds the `caddy` container on ports `80` and `443`.
- If port `80` or `443` is already in use by another process, the installer falls back to local access.
- Switching an existing public install to `VOLRIX_ACCESS=local` unlinks the domain and removes the `caddy` container. Rerunning on an existing public install requires setting `VOLRIX_ACCESS` explicitly.
- After changing your URL, update each broker's redirect URL (`<your-url>/connect/<broker>`). Web MCP assistants require a reachable HTTPS URL (`https://<your-domain>/api/mcp`).

<details>
<summary>Environment variables supported by scripts/install.sh</summary>

| Variable | Effect |
| --- | --- |
| `VOLRIX_ACCESS` | `local` for localhost only, or `public` for Caddy (`domain` aliases to `public`). |
| `VOLRIX_DOMAIN` | Link a domain and enable public access. Cannot be combined with `VOLRIX_ACCESS=local`. |
| `VOLRIX_REF` | Check out a release tag (`v1.2.3`), the newest release (`latest`) or a commit in a clean Git checkout. Cannot be used with a non-Git source archive. |
| `VOLRIX_BUILD` | Set to `1` to build the images on this machine even when the checkout is a published release. |
| `VOLRIX_IMAGES` | Image name prefix for published releases (default `ghcr.io/volrixqt/volrix-trade`). |
| `VOLRIX_DIR` | Source directory. Defaults to `.` when run inside a checkout/archive, otherwise `volrix-trade`. |
| `VOLRIX_REPO` | Git URL used when cloning a missing checkout (default `https://github.com/volrixqt/volrix-trade.git`). |

</details>

## Your first paper run

Paper trading simulates fills at **live prices**. The Paper account needs no credentials, but a strategy still needs a live market data stream.

1. In **Brokers**, connect a broker account with data for your market (or use Delta Exchange's public feed for BTC/ETH). Register the redirect URL shown by Volrix in the broker's API console if required.
2. In **Data streaming**, subscribe to the instruments your strategy needs (for the [first NIFTY example](backend/guide/examples.md), NIFTY and its nearest weekly options) and confirm ticks are arriving.
3. Open **Strategies → New strategy → Paste code**, paste the example class, set `NIFTY`, `NSE_FO`, 1-minute timeframe, and intraday mode, keep only **Paper account** enabled, and select **Create strategy**.
4. Confirm the **Paper** badge before starting. Watch **Orders** for simulated fills and **Performance** for closed trades.

> [!WARNING]
> **Live** and **Live + Paper** send real broker orders. For simulation only, verify that the strategy shows **Paper**. Connecting a broker for market data and enabling it on a strategy are separate steps.

## Architecture

Volrix Trade runs as isolated Docker Compose services communicating over authenticated **NATS JetStream** and **Redis**:

```text
Browser / API / MCP ──► [caddy (optional)] ──► frontend (Next.js :3000 ← 127.0.0.1:8080)
                                                    │
                                                    ▼
                                               backend (FastAPI :8000, SQLite, Telegram, MCP)
                                                    │
                    ┌───────────────────────────────┼───────────────────────────────┐
                    ▼                               ▼                               ▼
           nats (JetStream) ◄──────────────────► redis                         scheduler
          ┌────┬────┴────┬──────────┐         (ticks, bars,                 (auto-login &
          ▼    ▼         ▼          ▼          sessions)                     calendar jobs)
      stream  history   legs      engine
    (live WS, (DuckDB, (stops,   (broker order
     candles,  backfill, targets,  routing, pacing,
     Greeks)   Greeks)   trails)   reconciliation)
                  │
                  ▼  (internal-only `sandbox` network; outbound via `egress` proxy only)
              strategy (sandboxed Python runner; no encryption or service keys)
```

A one-shot `keys` container generates missing encryption, service, NATS, and Redis credentials before the other services start. Strategy code runs inside the `strategy` container on an internal Docker network without access to broker credentials or signing keys.

## Server setup

For a small workspace, start with **2 vCPUs, 8 GB RAM, 128 GB SSD, and a static IPv4 address**. See the [VPS hosting guide](docs/hosting.md) for sizing, firewall rules, and manual setup.

### Deploy to the cloud

**AWS Lightsail, Akamai Linode, and DigitalOcean** can install Volrix Trade on first boot using [`deploy/cloud-init.sh`](deploy/cloud-init.sh) on Ubuntu 24.04 LTS (x86-64). Copy the raw script into the provider's launch script / User Data field (private SSH access by default; set `VOLRIXDOMAIN` for HTTPS). AWS users can also launch [`deploy/lightsail.yaml`](deploy/lightsail.yaml) via CloudFormation for a static IP and locked-down firewall.

**Azure** provides a template deployment with a static IPv4 address and DNS name for HTTPS ([Azure setup guide](docs/hosting.md#deploy-on-azure)):

[![Launch Azure](https://img.shields.io/badge/Launch-Azure-0078D4?style=for-the-badge)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2Fvolrixqt%2Fvolrix-trade%2Fv0.1.0%2Fdeploy%2Fazuredeploy.json)

These templates pull the `v0.1.0` tag. See [docs/hosting.md](docs/hosting.md) for provider CLI examples, firewall setup, and first sign-in.

## Updates and backups

- **Managed installations:** Use **Software updates** in the sidebar. The manager snapshots Docker volumes before switching and supports rollback (`restore`). See [managed installations](docs/security.md#managed-installations).
- **Source installations:** Choose a maintenance window with no active trading, back up your Docker volumes (`app-data` holds the SQLite database) and keys (`.env` and `service.env`, or the `encryption-key` / `service-key` volumes), then update from a clean checkout:

```sh
git fetch --tags
git checkout --detach RELEASE_TAG && docker compose up -d --build
docker compose ps
```

> [!CAUTION]
> **`docker compose down -v` permanently deletes all Docker volumes**, including your workspace database and any volume-stored encryption keys. Keep encrypted off-host backups of both data and keys.

## Troubleshooting and offline tests

Check container status and logs from your installation directory:

```sh
docker compose ps -a
docker compose logs --tail=100 backend frontend
```

Common checks:
- The `keys` container exiting with status `0` is expected. `frontend` waits for `backend` to report healthy.
- If HTTPS fails, verify DNS A records, inbound TCP 80/443, **Settings → Domain**, and `docker compose logs --tail=100 caddy`.
- If a Paper strategy has no fills, verify market hours, live stream ticks, and the strategy's entry conditions ([Paper broker](docs/execution.md#8-paper-broker)).

Run the synthetic offline test suite without network access:

```sh
docker build --target checks -f deploy/python.Dockerfile -t volrix-trade-checks .
docker run --rm --network none -e DATA_DIR=/tmp/workspace -e NUMBA_CACHE_DIR=/tmp/numba volrix-trade-checks python -m pytest -q -p no:cacheprovider
```

## Documentation

| Document | Covers |
| --- | --- |
| [docs/brokers.md](docs/brokers.md) | Broker login methods, market data limits, MCX support, and live check notes |
| [docs/execution.md](docs/execution.md) | Index option tick rounding, order monitoring, Paper broker, and static IPs |
| [docs/hosting.md](docs/hosting.md) | VPS sizing, cloud templates (Lightsail, Linode, DigitalOcean, Azure), and manual setup |
| [docs/security.md](docs/security.md) | Threat model, managed updates, key storage/backups, and upgrading |
| [docs/telemetry.md](docs/telemetry.md) | Optional usage statistics (off by default) and exact JSON schema |
| [backend/guide/strategy_code.md](backend/guide/strategy_code.md) | Writing strategies: callbacks, legs, strike selection, exits, and Delta Exchange |
| [backend/guide/examples.md](backend/guide/examples.md) | Complete NIFTY, BTC, and ETH strategy examples |
| [backend/guide/accounts_and_markets.md](backend/guide/accounts_and_markets.md) | Segments, trading hours, account rules, and lot multipliers |
| [backend/guide/monitoring.md](backend/guide/monitoring.md) | Dashboard, logs, reconciliation, and P&L tools |
| [backend/guide/safety.md](backend/guide/safety.md) | Destructive actions, kill switch, and pre-live checklist |
| [CHANGELOG.md](CHANGELOG.md) | Release notes |

## Security, privacy, and feedback

- **Privacy:** Usage statistics are **off by default**. Opting in under **Settings → Usage statistics** sends hourly aggregate broker call counts and latency buckets only — never credentials, symbols, orders, or strategy code ([details](docs/telemetry.md)).
- **Security reports:** Report vulnerabilities privately via GitHub's security advisory flow or email [hello@volrix.ai](mailto:hello@volrix.ai) ([docs/security.md](docs/security.md#reporting-a-problem)).
- **Issues & feature requests:** Use GitHub **Issues** ([bug report](.github/ISSUE_TEMPLATE/bug_report.yml), [feature request](.github/ISSUE_TEMPLATE/feature_request.yml)). Strip credentials, account IDs, setup codes, strategy code, and logs before posting.

## License

Volrix Trade is licensed under the [Apache License, Version 2.0](LICENSE). The vendored [py_lets_be_rational](core/greeks/vendor/py_lets_be_rational/LICENSE) and [py_vollib_vectorized](core/greeks/vendor/py_vollib_vectorized/LICENSE) libraries retain their MIT licenses.
