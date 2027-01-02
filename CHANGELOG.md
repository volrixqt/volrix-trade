# Changelog

## [0.1.5](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.5) - 2027-01-03

### Updating

Update outside trading hours, because Volrix restarts. There is no database migration since v0.1.4.

- **From v0.1.2 or later:** there is nothing else to do.
- **From v0.1.1:** first read **Updating from v0.1.1** in the
  [v0.1.2 notes](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.2). Those steps still apply.
  **Strategies that use a fixed `qty` on MCX can send a different order size**: `qty=100` on GOLDM is now 10 lots, where it
  used to be 1.

### Fixed

- The one-command install now asks where Volrix Trade should answer: only on this computer, or publicly at your own
  domain with HTTPS. Before, it always used localhost without asking, and only a source install could serve a domain.
  To add a domain to an existing install, run the install command again outside trading hours, choose 1 and enter it.
  Updates keep it. For a setup without questions, use
  `curl -fsSL https://volrix.trade/install.sh | VOLRIX_DOMAIN=trade.example.com sh`.

## [0.1.4](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.4) - 2027-01-02

### Updating

Update outside trading hours. Volrix restarts, and there is a small database migration.

- **From v0.1.2 or v0.1.3:** there is nothing else to do.
- **From v0.1.1:** first read **Updating from v0.1.1** in the
  [v0.1.2 notes](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.2). Those steps still apply.
  **Strategies that use a fixed `qty` on MCX can send a different order size**: `qty=100` on GOLDM is now 10 lots, where it
  used to be 1.

### Added

- **BETA:** Set a max loss and a max target for the day on each account. When the account's strategy P&L reaches one,
  Volrix cancels its open entries, exits every strategy position there at market and lets no strategy enter there
  until the next day. Strategies keep running on their other accounts. You choose whether a position held since an
  earlier day counts only today's move or its whole P&L since entry. You can also move the stop or target for today
  only, for example to protect a profit. Find it on the account's page under Connections. Each exit is sent once: if
  one fails, you get an alert and close that position yourself. On Delta Exchange the amounts are in rupees or dollars,
  as you chose in Settings.

### Fixed

- Fewer history downloads fail on Angel One with "Too many requests". Volrix spreads its requests more evenly, counts the
  ones for open interest, and waits and retries when Angel One refuses one.
- A special session on a weekday, like Muhurat trading on Diwali, no longer counts as a full trading day. The day stays
  closed until you open it with its hours in the market calendar. An update tells you about it a week ahead.
- Changing NSE cash for a day in the market calendar now changes BSE cash too. On a holiday or weekend you opened, SENSEX
  and other BSE indices got no prices, because BSE cash stayed closed.
- The dashboard, the top bar, the strategy pages and the MTM chart can now show today's P&L as well as the P&L from
  entry. What they called "P&L today" counted a position held since an earlier day from entry, and left it out once it
  closed. They still open on that figure, now called **P&L from entry**, and it keeps a position that closed today.
  Click it, or use the switch in the chart, to see **P&L today**, which counts such a position from the previous close.
  An AI assistant also gets the P&L from entry and can ask for today's.

## [0.1.3](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.3) - 2026-12-31

### Updating

Update outside trading hours, because Volrix restarts.

- **From v0.1.2:** there is nothing else to do.
- **From v0.1.1:** first read **Updating from v0.1.1** in the
  [v0.1.2 notes](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.2). Those steps still apply.
  **Strategies that use a fixed `qty` on MCX can send a different order size**: `qty=100` on GOLDM is now 10 lots, where it
  used to be 1.

### Added

- Strategy code can count calendar days to expiry, weekends and holidays included, with
  `self.calculateCalendarDTE("weekly", 0)`. Legs have `leg.calendar_DTE` and `leg.entry_calendar_DTE`. `calculateDTE` and
  `leg.DTE` still count trading days, or calendar days on Delta.

### Fixed

- Strategy code that calls `self.stop_backtest()` now stops for the day, as `self.finish` does. It used to raise an error,
  and the strategy kept running.
- `self.trail_leg_sl("CE", 90)` moves a leg's stop, as `self.TrailLegSL` does. It used to raise an error.

## [0.1.2](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.2) - 2026-12-31

### Updating from v0.1.1

Update outside trading hours. Volrix restarts, and there is a database migration.

- **Check strategies that use a fixed `qty` on MCX first: their orders can change size.** One GOLDM lot is now `qty=10`, so
  `qty=100` sends 10 lots where it used to send 1. One GOLD lot is now `qty=100`, which used to send 100 lots. Strategies
  that use `lots` or `getLotSize` keep their size. The contracts are listed under **Fixed**.
- **One-command install:** v0.1.1 only updates when nothing is open. Stop your strategies, close open orders and positions,
  and sign in to every broker account, or delete the ones you don't use. Then select **Update now** in **Software updates**.
  Later updates only warn you about these.
- **Source install or server:** back up first, then follow
  [these steps](https://github.com/volrixqt/volrix-trade/blob/main/docs/security.md#updating-a-source-install-from-v011).
  They run the new installer directly, because the one in v0.1.1 can build everything on your machine, which is slow.
- Volrix now counts installs once a day with a random ID and the app version. Turn it off in **Settings → Usage statistics**.

### Added

- Zerodha Kite accounts can log in with **kite-cli**: your Kite user ID, password and verification code, through the
  same API as Zerodha's kite-cli. It needs no Kite Connect app. Log in with a code each day, or save your password and
  TOTP key for automatic login. Existing accounts keep using their Kite Connect app.
- You can add the same Zerodha Kite user ID again with a different API key, for example one app for market data and
  another for orders. The position check and Reconcile treat such accounts as one, and the margin total counts them once.
- **New strategy** lists the saved strategies of all your linked Volrix accounts together, or one account at a time. You can
  filter by folder, search by folder name, and load past the first 50.
- A static IP proxy can log in with an **access token**, sent as a `Proxy-Authorization: Bearer` header, instead of a
  user ID and password. It works with HTTP and HTTPS proxies.
- **Kotak Neo** accounts can place MCX orders. Update the instrument lists once after upgrading to turn them on.
- Brokers show their own logos instead of initials.
- On source installs, **Software updates** in the sidebar shows when a new release is out, with its notes and the command to
  update. It used to only link to the releases on GitHub. The app now checks GitHub for this every six hours while it is open.
- **One-click updates for source installs and servers.** Turn them on in the installer to download and install a release from
  **Software updates**. Nothing is downloaded or installed until you ask. It warns you about running strategies, open orders
  and positions, and signed-out accounts, and you can update anyway. It backs up your data first, and goes back to the
  previous version if the new one doesn't start. It runs in a small container that restarts with the machine and has full
  control of Docker, so it is off unless you turn it on.
- One-command installs keep one backup of your data, from the version before the current one. They used to keep a full copy
  from every update, along with its app images, and slowly filled the disk. On an existing install, `pause` the manager
  and run the newest installer once to get this. When an update fails, its copy and images are deleted right away.
- Updating a source install frees disk space: it deletes the images of earlier releases, and Docker build cache that nothing
  has used for a week.
- You can edit a broker's details right where its login failed, while adding it or during setup, instead of finishing first
  and opening the account.

### Changed

- Updates are installed only when you ask. The option to install them automatically on paper-only workspaces is gone, and
  workspaces that had it on now download the release and wait for you.
- The broker account page and the forms to add or edit a broker are shorter. Help is behind the ⓘ next to each field, and the
  static IP is a dropdown.
- Volrix counts installs once a day with a random ID and the app version. Turn it off in **Settings → Usage
  statistics → Count this install** ([details](docs/telemetry.md#install-count)).
- Releases no longer include separate macOS apps. The install command on macOS uses `volrix-manager.pyz`, as before. If you
  installed with one of the apps, keep it: it still downloads and installs updates.

### Fixed

- Installing or updating from source on a release downloads the published images again. With newer versions of Docker Compose the
  installer built everything on your machine instead, which took 10 to 25 minutes and filled the disk with build cache.
- Strategy, paper and reconcile P&L was wrong on MCX contracts quoted in a different unit from their lot, for example 100 times
  too small on GOLD and 10 times too big on GOLDM. ZINC, ALUMINIUM, LEAD, GOLDTEN, GOLDGUINEA, SILVER100, KAPAS, COTTONOIL,
  SUNOIL and the metal minis were affected too. Saved trades are corrected; the minute-by-minute P&L curve of past days isn't.
- A strategy that sized GOLD by quantity, as in a backtest (`qty=100`), sent 100 lots instead of 1. On these contracts
  `getLotSize` and `qty` now match the backtester. Check strategies with a fixed `qty` on them before you update, as
  explained at the top.
- **What each leg sends** on a strategy could show a wrong size when the code changes an input or gives `placeOrder` both
  `qty` and `lots`. It now follows sizes through variables, helper functions and `self.getLotSize`, and says when a size
  will be refused. This changes only the preview, not what is sent.
- Changing an MCX contract's lot size in Settings now also changes the quantity sent to Kotak Neo.
- **New strategy** opens empty after you create a strategy. It used to still show the one you had just created, until you
  refreshed the page.
- On **New strategy**, a failed load of your Volrix account can be retried, and a slow import no longer replaces what you
  typed after switching to another source.
- The search box, account list and link box on **New strategy** match the rest of the app and fit on a phone.
- Opening the underlying or ticker symbol picker puts the cursor in its search box, so you can type right away.
- Changing the login details of an account clears its last failed login, so it no longer shows an error you have fixed.
- A failed Kotak Neo login shows Kotak's own reason, for example that TOTP isn't registered. It used to say only that the
  login service had a problem.
- Checking a static IP works for a proxy that only has an IPv6 address, or that only connects to brokers.
- Changing or cancelling a Kite after-market order no longer logs an unknown order status.
- If the order engine restarts while an order is being placed, it looks for the order at the broker for 30 seconds before
  deciding it wasn't sent. An order cut off by a restart is shown and never retried automatically, even with retries on.
- A manual order placed while the engine is down is marked rejected with the reason. It used to stay pending forever.
- Sending the same manual order again after a lost connection no longer places it twice.
- Order tracking resumes after an account has been logged out for hours. It used to stop after about 8 hours.
- A cancel now goes out when an unconfirmed order appears at the broker after the first 15 seconds.
- An order whose placement fails unexpectedly is looked up at the broker instead of staying pending unseen.
- A manual order from an earlier day that is gone from the broker's order book is closed. For a strategy's order you get
  an alert to check the position.

## [0.1.1](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.1) - 2026-12-23

### Changed

- The dashboard counts strategies waiting for their market or done for the day as **Waiting** instead of
  **Running**. The account cards, the line above them, the account search and the top bar all show the split.
- The kill switch, **Pause entries** and the dialogs that turn an account's orders on or off count both as active.
- The README leads with the install commands and adds screenshots and an architecture diagram.

There are no database migrations or changed defaults. Volrix restarts during the update, so update outside
trading hours.

## [0.1.0](https://github.com/volrixqt/volrix-trade/releases/tag/v0.1.0) - 2026-12-21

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
