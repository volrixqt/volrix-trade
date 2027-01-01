# Orders and execution

Before starting a strategy, check its enabled accounts, execution settings, lot sizes and schedule. One strategy can use multiple accounts. Each live account can produce real orders even when Paper is linked too.

## Index option levels

NSE and BSE index option stops and targets use the nearest premium tick. Half ticks round up.
Trailing stops retain fractional progress between ticks. Spot thresholds and fill prices keep their original precision.

## Monitoring

Compare the strategy's legs with the Orders page and the broker's positions. A request can produce several child orders. Check the filled quantity and remaining quantity on each account. A pending, partially filled or unknown outcome needs reconciliation before retrying.

Stopping a process or closing the browser does not confirm that an open order was cancelled or a position was closed. Verify the broker's current records. See the [action guide](../backend/guide/safety.md) and [monitoring guide](../backend/guide/monitoring.md).

## Max loss and target per account (BETA)

> **BETA:** this feature is new. Try it on the Paper account first, and keep an eye on the account when a limit is hit.

Each account can have a max loss and a max target for the day. When the account's strategy P&L reaches one, Volrix closes that account's strategy positions and keeps strategies from entering there until the next day. Your other accounts are not affected.

### Set the limits

Open **Connections**, choose the account and find **Max loss and target for the day**. Enter one amount or both and click **Save limits**. To remove a limit, clear its box and save. Volrix refuses a limit that the P&L has already passed.

Amounts are in rupees. For Delta Exchange they follow **Settings → General → Show Delta Exchange amounts in**, so you can use rupees or dollars. Volrix converts at Delta's fixed rate of ₹80 per dollar. If you change that setting later, a saved limit stays the same and is only shown in the other currency.

<img src="images/account-limits.webp" width="800" alt="The max loss and target card on an account's page, with both amounts and the choice between today's move only and from entry">

### Move the stop or target during the day

Under **Move for today only**, type the P&L at which the account should close, with a minus sign for a loss:

| You want to | Type in | Value |
| --- | --- | --- |
| Protect a profit of ₹5,000 | **Stop if P&L falls to** | `5000` |
| Stop at a smaller loss, ₹3,000 | **Stop if P&L falls to** | `-3000` |
| Get out at break-even | **Stop if P&L falls to** | `0` |
| Take profit at ₹25,000 | **Close if P&L rises to** | `25000` |
| Get out of a bad day once the loss is back to ₹2,000 | **Close if P&L rises to** | `-2000` |

<img src="images/account-limits-moved.webp" width="800" alt="The fields that move the limits for today, with the stop moved to a profit of ₹2,000">

A moved stop or target replaces the max loss or target for today only. The next day the normal limits apply again, because the day's P&L starts from zero. To undo it sooner, clear the box and save. It stays where you put it and doesn't follow the P&L by itself. The stop has to be below the target.

### What counts

The P&L counts every strategy on the account, open and booked, before charges. Orders you place by hand aren't counted or closed.

Positions opened today count from their entry. For **Positions from earlier days**, you choose:

| Setting | What counts | Example: down ₹8,000 by yesterday's close, down another ₹3,000 today |
| --- | --- | --- |
| **Today's move only** (default) | The move since the previous day's close | ₹3,000 loss |
| **From entry** | Everything since the position was opened | ₹11,000 loss |

With a max loss of ₹10,000, only **From entry** would close the account in this example. With **Today's move only**, a slow loss over several days may never reach the limit, so give a positional strategy its own stop.

To see the other figure, click the P&L at the top of the card. It switches between today's P&L and the P&L from entry, and says which one the limits don't use. This only changes what you see. The dashboard, the strategy pages and the MTM chart open on the P&L from entry. Click it on the dashboard or in the top bar, or use the switch in the chart, to see **P&L today** instead, which counts the same way as the limits' **Today's move only**. Over several days, the chart's **P&L by day** starts each day from the previous close. The prices and P&L of a single leg are always from its entry.

You can change this setting during the day. It applies as soon as you save, to the whole day's P&L and not just to what happens next. Nothing is closed or restarted by the change itself: if the new figure is already past a limit, Volrix refuses to save it. A stop or target you moved for today stays, and is compared with the new figure. If a limit already stopped the account, it stays stopped until you resume it.

If Volrix can't find a previous close, it counts from the first price it had for that contract today. The account's page tells you when it does this.

### When a limit is hit

Volrix acts when the P&L stays past the limit for a second. A price seen only once isn't enough: a second price or the bid and ask have to agree with it. If neither comes, it counts after 10 seconds. It then:

1. Blocks new entries on the account, before it sends any exit. A strategy that tries to enter at the same moment is refused.
2. Cancels entries that haven't filled, and exits any that fill before the cancel arrives.
3. Exits every strategy position on the account at market, including positional trades. Sold legs are bought back first, and bought legs on the same underlying are sold once those are closed. If a position's market is closed, it exits when the market opens.

Strategies keep running and trade as usual on their other accounts. The dashboard marks the account and explains what happened under **Problems**.

<img src="images/account-limits-dashboard.webp" alt="The dashboard after Account A hit its max loss: it has no open legs, while the same strategies still hold positions on Accounts B and C">

Exits fill at market, so the final P&L can be worse or better than the limit.

### If an exit fails

Volrix sends each exit **once**. It doesn't try again, because a second order could close the position twice. If an exit fails, for example because the broker rejected it, you get a critical alert and the account's page names the position. The position is then still open, and its stop-loss, target and strategy no longer exit it, so act right away:

1. Check the position at the broker.
2. If it is still open, exit it from **Positions** or at the broker.
3. If you closed it at the broker, mark it flat under **Positions**.

If a sold leg can't be closed, Volrix keeps the bought legs on the same underlying, so the sold leg isn't left without its hedge. They exit once the sold leg is closed or marked flat. You get an alert for these too.

### Trade again after a limit

The account opens again by itself the next day. To trade on it again the same day:

1. Open the account under **Connections**.
2. Raise the limit that was hit, or clear it, and click **Save limits**. To change it for today only, move it instead.
3. Click **Resume today**.

<img src="images/account-limits-hit.webp" width="800" alt="The same card after the max loss was hit, with the reason and the Resume today button">

You can't resume while the P&L is still past the limit, the exits aren't finished, or a position whose exit failed is still open. After you resume:

- The day's P&L carries on from where it was. It doesn't start again from zero.
- A position still waiting for its closed market to open is kept. Its own stop-loss, target and strategy look after it again.
- Closed positions don't come back. Strategies take their next entry signal as usual.
- A strategy that enters once a day won't enter again by itself. To put a closed leg back on, use **Re-enter now…** in its menu. This re-enters on every account the leg uses.

Restarting a strategy or Volrix doesn't open the account again.

### Limits of this feature

The limits need the leg handler and live prices. They don't replace the broker's own risk controls. AI assistants can read and set them too; see the [action guide](../backend/guide/safety.md).

## 8. Paper broker

The Paper account simulates fills from the prices available to the application. It needs a working market-data source. Simulated results can differ from actual fills and liquidity. Use only Paper when checking a workflow that must remain local.

## Static IPs

If a broker requires a registered IP, configure the appropriate connection in the application and confirm the reported exit address. Verify the broker-specific requirements before using live accounts.

A static IP proxy can ask for no login, a user ID and password, or an access token. Volrix sends the token as `Proxy-Authorization: Bearer <token>`, which works with HTTP and HTTPS proxies but not SOCKS5. For a proxy listed as `https://proxy.example.com:8443`, choose the type **HTTPS**, the host `proxy.example.com` and the port `8443`.

The check shows the IPv4 address when the proxy has both. If your provider gave you an IPv6 address, make sure the check shows that one, and that your broker's API accepts IPv6.

Some providers only let a proxy connect to certain broker addresses. Every call of an account goes through its static IP, including automatic login, so ask the provider to allow the broker's login address too. For Zerodha Kite these are `api.kite.trade`, `kite.zerodha.com` for automatic login and `api-mobile.kite.trade` for kite-cli.
