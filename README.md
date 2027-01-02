<p align="center">
  <img src="frontend/public/brand/volrix-symbol-grey.svg" width="80" alt="Volrix Trade">
</p>

<h1 align="center">Volrix Trade</h1>

<p align="center">
  <strong>Run your own algo trading desk for Indian markets and Delta Exchange India.</strong><br>
  Write a strategy in Python, test it on paper with live prices, then trade it on your broker accounts.<br>
  Everything runs on your own computer or server.<br>
  Want to backtest a strategy first? Try it on <a href="https://volrix.ai"><strong>volrix.ai</strong></a>.
</p>

<p align="center">
  <a href="#install">Install</a> ·
  <a href="#what-you-can-do">Features</a> ·
  <a href="#supported-brokers">Brokers</a> ·
  <a href="#your-first-paper-trade">First paper trade</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#documentation">Docs</a>
</p>

<p align="center">
  <img src="docs/images/dashboard.webp" alt="The Volrix Trade dashboard with accounts, running strategies and today's P&L">
</p>

## Install

**One command.** On macOS and Windows, install [Docker Desktop](https://docs.docker.com/get-docker/) first. On Linux, it sets up Docker for you:

```sh
# macOS / Linux
curl -fsSL https://volrix.trade/install.sh | sh
```

```powershell
# Windows (PowerShell)
irm https://volrix.trade/install.ps1 | iex
```

This installs the latest signed release and turns on one-click updates inside the app. You can [read the scripts first](https://volrix.trade/install/).

**Or from source**, with [Docker](https://docs.docker.com/get-docker/) (Engine 26+ with Compose 2.24+), Git and OpenSSL already installed:

```sh
git clone https://github.com/volrixqt/volrix-trade.git
cd volrix-trade
VOLRIX_REF=latest ./scripts/install.sh
```

Either way, the installer asks whether the app should answer only on this machine (the default) or publicly, at your own domain with HTTPS. Then open the address it prints and create your account. Without a terminal it can't ask, so set the domain in the command: `curl -fsSL https://volrix.trade/install.sh | VOLRIX_DOMAIN=trade.example.com sh`. Run the installer again any time to change this; see [more install options](#more-install-options).

## What you can do

- **Paper trade with live prices.** Every strategy can run on the built-in Paper account first, so you see real fills and P&L without risking money.
- **Write strategies in Python.** Multi-leg options, strike selection by moneyness, premium or delta, stops, targets, trailing stops and re-entries. Start from the [examples](backend/guide/examples.md).
- **Trade on several accounts at once.** Run one strategy on Paper and any number of broker accounts side by side, each with its own lot size. Volrix checks your broker positions against its own.
- **See live data and history.** Live ticks, 1-minute candles, stored history and option Greeks for NSE, BSE, MCX and Delta Exchange.
- **Know your real P&L.** Net of brokerage and charges, with drawdown, win rate and other stats per strategy and per account.
- **Stay in control.** A kill switch, automatic morning broker logins, Telegram alerts and two-factor sign-in.
- **Use it from AI assistants.** A built-in MCP server lets Claude, ChatGPT and other assistants read your desk and, with your confirmation, act on it.

<table>
  <tr>
    <td><img src="docs/images/strategy.webp" alt="A running strategy with its open legs, stops and targets"></td>
    <td><img src="docs/images/new-strategy.webp" alt="Creating a new strategy from pasted Python code"></td>
  </tr>
  <tr>
    <td align="center">Follow each strategy leg by leg</td>
    <td align="center">Paste your code and pick where it trades</td>
  </tr>
  <tr>
    <td><img src="docs/images/streaming.webp" alt="Live market data streaming from Angel One and Delta Exchange"></td>
    <td><img src="docs/images/mcp.webp" alt="The API and MCP page for connecting AI assistants"></td>
  </tr>
  <tr>
    <td align="center">Stream live prices from your brokers</td>
    <td align="center">Connect AI assistants over MCP</td>
  </tr>
</table>

## Supported brokers

**Zerodha** · **Angel One** · **FYERS** · **Upstox** · **5paisa** · **Kotak Neo** · **Nubra** · **Arrow** · **Pocketful** · **Delta Exchange India** · and a built-in **Paper** account

Markets: NSE (stocks and F&O), BSE (F&O), MCX (commodity F&O), and BTC and ETH options and perpetuals on Delta Exchange India. You can use one broker for market data and others for orders. Logins, data limits and what each broker supports are in the [broker guide](docs/brokers.md).

## Your first paper trade

1. **Connections → Brokers:** connect a broker for market data. For BTC or ETH, Delta Exchange's public feed needs no login.
2. **Connections → Streaming:** turn on the markets your strategy needs and check that prices are arriving.
3. **Strategies → New strategy:** paste an [example](backend/guide/examples.md), choose the market and timeframe, and keep only the **Paper** account selected.
4. **Start** it, then watch the fills under **Orders** and the results under **Performance**.

> [!WARNING]
> A strategy with a broker account selected places **real orders**. Check for the **Paper** badge before you start.

## How it works

Volrix Trade runs as a set of Docker containers on your machine. Your broker keys stay there, encrypted, and your strategy code runs in a sandbox that can't see them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/architecture-dark.svg">
  <img src="docs/images/architecture-light.svg" alt="Volrix Trade architecture: clients reach the Next.js frontend, optionally through Caddy. The FastAPI backend and the stream, history, engine, legs and scheduler services talk over NATS JetStream and Redis. stream, history and engine connect to broker APIs. Strategy code runs on an internal sandbox network and reaches only api.volrix.ai through the egress proxy.">
</picture>

## Run it on a server

A small server is enough to start: **2 vCPUs, 8 GB RAM, 128 GB SSD and a static IPv4 address** (most Indian brokers require a registered static IP for orders).

- **AWS Lightsail, Linode or DigitalOcean:** paste [`deploy/cloud-init.sh`](deploy/cloud-init.sh) into the launch script field of an Ubuntu 24.04 server. On AWS you can also use [`deploy/lightsail.yaml`](deploy/lightsail.yaml).
- **Azure:** [![Deploy to Azure](https://img.shields.io/badge/Deploy-Azure-0078D4)](https://portal.azure.com/#create/Microsoft.Template/uri/https%3A%2F%2Fraw.githubusercontent.com%2Fvolrixqt%2Fvolrix-trade%2Fv0.1.1%2Fdeploy%2Fazuredeploy.json)

The [hosting guide](docs/hosting.md) covers sizing, firewalls, HTTPS and manual setup.

## Updates and backups

- **One-command install:** use **Software updates** in the sidebar. It backs up your data before each update and can roll back.
- **Source install:** **Software updates** tells you when a release is out and gives you the command to run. Back up first, then rerun the installer on the newest release: `VOLRIX_REF=latest ./scripts/install.sh`. Add `VOLRIX_ACCESS=public` if the app is reachable publicly. Or turn on [one-click updates](docs/security.md#one-click-updates-for-a-source-install) once and update from the app. On v0.1.1 or earlier, follow [these steps](docs/security.md#updating-a-source-install-from-v011) instead.

Back up the Docker volumes (`app-data` holds your database) and your keys (`.env` and `service.env`). See [keys and backups](docs/security.md#where-the-keys-come-from).

> [!CAUTION]
> `docker compose down -v` deletes all your data and any keys stored in Docker volumes.

## More install options

<details>
<summary>Choose how to reach the app</summary>

| You want | Choose in the installer | Then open |
| --- | --- | --- |
| Only this computer | `2` (default), or `VOLRIX_ACCESS=local` | [localhost:8080](http://localhost:8080) |
| A server, privately | `2` on the server | `ssh -N -L 8080:localhost:8080 user@server`, then [localhost:8080](http://localhost:8080) |
| A server with your domain and HTTPS | `1` and your domain, or `VOLRIX_DOMAIN=trade.example.com` | `https://trade.example.com` (point DNS at the server and open ports 80 and 443 first) |
| A server by IP only | `1` with no domain, or `VOLRIX_ACCESS=public` | `http://<server-ip>` (unencrypted; add a domain later in **Settings → Domain**) |
| Your own reverse proxy | `2`, then proxy HTTPS to `127.0.0.1:8080` | Set `PUBLIC_URL`, `ALLOWED_ORIGINS` and `TRUSTED_PROXY_HOPS` in `.env` |

On a public install, the terminal prints a **one-time setup code** for creating your account. After changing the address, update the redirect URL in each broker's API settings to `<your-url>/connect/<broker>`.

</details>

<details>
<summary>Installer settings</summary>

| Variable | Effect |
| --- | --- |
| `VOLRIX_ACCESS` | `local` (this machine only) or `public` (Caddy on ports 80 and 443). |
| `VOLRIX_DOMAIN` | Link a domain and serve it over HTTPS. |

The one-command install reads these two. The rest are for a source install.

| Variable | Effect |
| --- | --- |
| `VOLRIX_REF` | Install a release (`v1.2.3`), the newest release (`latest`) or a commit. Needs a Git checkout. |
| `VOLRIX_UPDATER` | `on` or `off`: [one-click updates](docs/security.md#one-click-updates-for-a-source-install) from the app. Off unless you turn it on. |
| `VOLRIX_BUILD` | `1` builds the images on your machine instead of downloading them. |
| `VOLRIX_IMAGES` | Image name prefix for releases (default `ghcr.io/volrixqt/volrix-trade`). |
| `VOLRIX_DIR` | Install folder (default: the current checkout, otherwise `volrix-trade`). |
| `VOLRIX_REPO` | Git URL to clone (default `https://github.com/volrixqt/volrix-trade.git`). |

On a release, the installer downloads ready-made images in a few minutes. Any other checkout, such as `main`, builds them on your machine, which takes 10 to 25 minutes.

</details>

<details>
<summary>Docker Compose only</summary>

From the folder with `compose.yaml`:

```sh
docker compose up -d --build
```

This serves `http://127.0.0.1:8080` and creates any missing keys in Docker volumes. To keep the keys in `.env` and `service.env` instead, run `./scripts/init-env.sh --production` before the first start.

</details>

<details>
<summary>Troubleshooting and tests</summary>

```sh
docker compose ps -a
docker compose logs --tail=100 backend frontend
curl -fsS http://127.0.0.1:8080/api/health   # expect {"status":"ok"}
```

- The `keys` container exits with status `0`; that's expected.
- HTTPS not working: check the DNS record, ports 80 and 443, **Settings → Domain** and `docker compose logs caddy`.
- A Paper strategy with no fills: check market hours, that prices are streaming, and the strategy's entry rules.

Run the offline test suite:

```sh
docker build --target checks -f deploy/python.Dockerfile -t volrix-trade-checks .
docker run --rm --network none -e DATA_DIR=/tmp/workspace -e NUMBA_CACHE_DIR=/tmp/numba volrix-trade-checks python -m pytest -q -p no:cacheprovider
```

</details>

## Documentation

- [Writing strategies](backend/guide/strategy_code.md) and [examples](backend/guide/examples.md)
- [Brokers](docs/brokers.md) · [Markets and accounts](backend/guide/accounts_and_markets.md) · [Orders and the Paper account](docs/execution.md)
- [Monitoring and P&L](backend/guide/monitoring.md) · [Safety and the pre-live checklist](backend/guide/safety.md)
- [Hosting](docs/hosting.md) · [Security, keys and updates](docs/security.md) · [Usage statistics](docs/telemetry.md) · [Changelog](CHANGELOG.md)

## Privacy, security and feedback

- **Privacy:** each install is counted once a day with a random ID and its version; you can turn this off in **Settings**. Usage statistics are **off** unless you turn them on there. Even then, only counts and timings of broker calls are sent; never credentials, symbols, orders or code ([details](docs/telemetry.md)).
- **Security issues:** report them privately through GitHub's security advisories or to [hello@volrix.ai](mailto:hello@volrix.ai).
- **Bugs and ideas:** open a GitHub issue. Remove credentials, account IDs and logs first.

## License

[Apache License 2.0](LICENSE). The bundled [py_lets_be_rational](core/greeks/vendor/py_lets_be_rational/LICENSE) and [py_vollib_vectorized](core/greeks/vendor/py_vollib_vectorized/LICENSE) libraries keep their MIT licenses.

Broker names and logos are trademarks of their owners. They are shown only to identify each broker and are not covered by this license.
