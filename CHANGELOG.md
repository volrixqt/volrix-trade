# Changelog

## Unreleased (v0.1.0)

First public release.

### Defaults and execution

- Fresh source installations listen on localhost unless you select public access.
- Usage statistics require an explicit opt-in, including after an upgrade from automatic reporting.
- Waiting legs appear on the dashboard and cancellations show their reason.
- NSE and BSE minute candles wait for late trades and exclude unchanged-volume quotes for traded instruments.
- Index option stops and targets round to the nearest premium tick.

### Added

- Self-hosted workspace for one owner with multiple broker accounts, optional two-factor sign-in,
  static IP routing and scheduled logins.
- [Ten broker integrations](docs/brokers.md) and a Paper account for simulated fills from live prices.
- Python strategies with scheduled runs, multi-leg entries, stops, targets and trailing exits.
- Live ticks, minute candles, historical data, option Greeks and an at-the-money straddle chart.
- Order tracking, reconciliation and separate paper and live performance reports with charges.
- Dashboard alerts, Telegram, API access and MCP integrations.
- Docker Compose installation with local access or a public domain through Caddy.
- Direct installation from the Lightsail, Akamai Linode and DigitalOcean consoles using a startup script.
- AWS CloudFormation template for Lightsail with a static IP. Linode users can save the installer as a StackScript.
- Azure VM deployment template with a static IPv4 address and automatic installation.
- Signed managed installations with update controls, confirmation before restarts and rollback support.
- Password visibility toggles and a dismissible GitHub star invitation after onboarding.
