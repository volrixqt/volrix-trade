# Security and operations

Volrix Trade is a single-owner application. Give administrative access only to people you trust with the connected accounts. Run it on a host you control and keep its operating system, Docker and application dependencies up to date.

## First setup

For a fresh local installation, follow the [quick start](../README.md#start-locally). On a remote host you can use an SSH tunnel with `ssh -L 8080:localhost:8080 user@server`. Enable two-factor sign-in and review active sessions.

### Managed installations

The [download page](https://volrix.trade/install/) lists installers from stable GitHub releases. Use a dedicated machine with a local Linux Docker engine. Keep the manager and the hidden `~/.volrix-trade` directory. The manager verifies an Ed25519 signature over the release metadata and uses digest-pinned images. It has host Docker access. The application containers do not receive the Docker socket.

The [shell](https://volrix.trade/install.sh) and [PowerShell](https://volrix.trade/install.ps1) commands execute a script from volrix.trade. Read the script first and run it as the user who operates Docker. It checks the manager download against a SHA-256 checksum from the approved release before starting it. Windows saves `~/.volrix-trade/bin/volrix-windows-x64.exe`. On macOS and Linux, the manager is a Python archive run with `python3 -I "$HOME/.volrix-trade/bin/volrix-manager.pyz"`. It uses a temporary, network-disabled container from the pinned release image to verify signatures. Keep that image available for future checks.

A fresh managed workspace uses the `volrix-trade-managed` project and Docker-generated keys. The app listens on localhost. The manager refuses to adopt an existing source installation. Keep custom deployments on their original update path. Run the installer again after reboot to resume background checks. On a server use `--headless`.

To resume update checks automatically, configure your operating system to run the saved installer with the single argument `resume` at user sign-in, after Docker starts. This optional command waits for the existing backend and frontend, then starts the manager without opening the browser. It never installs a new workspace, starts stopped services or recovers an interrupted update. Use the same user and Docker context as the original installation. Remove the login entry to opt out.

**Software updates** checks for a stable release every six hours and downloads it by default. Choose manual mode for on-demand checks only. Automatic installation is optional and limited to idle Paper workspaces without any live broker accounts. It can begin during the first 15 minutes of the chosen UTC hour. Keep the manager running. Normal source pushes never restart a workspace.

Before approving an update, stop active and scheduled strategies, resolve outstanding orders and reconciliation issues, sign in to each account and check positions independently with brokers. Avoid any trading or changes during maintenance. No software check can prevent activity originating outside the application.

The manager stops the services, copies the Docker volumes and runs the new version against the copies. Allow space for a complete second set of volumes. If startup fails it attempts to restart the previous version against the original volumes. Previous volumes remain on the same disk and can accumulate. Keep independent backups of all volumes and the manager directory. Never remove old volumes without verifying the current installation and recovery copy.

If the manager reports an interrupted switch, check your broker accounts and run the saved manager with `recover` on the host. For a deliberate rollback, use `pause` to stop the manager, wait for it to exit, then invoke `restore`. This switches **all workspace data** to the earlier snapshot and can lose track of later trades. Confirm that both snapshots are safe to run and reconcile broker records before resuming. Review `~/.volrix-trade/updater.log` locally if an operation fails.

### Optional source installer

Run `scripts/install.sh` in the source directory or set `VOLRIX_DIR` to its full path. The installer needs Docker Compose and OpenSSL. An extracted archive works in place. Git is required to clone missing source or select a revision with `VOLRIX_REF`. Leave that variable unset for archives.

- For local access, unset `VOLRIX_DOMAIN` and set `VOLRIX_ACCESS=local`. This removes the public profile and unlinks a previously configured domain.
- Fresh installations default to localhost, including unattended installs. Choose option 1, set `VOLRIX_ACCESS=public` or supply `VOLRIX_DOMAIN` to make access public. Combining a domain with local mode stops the installer. For a current public deployment select a mode explicitly. Point the domain at the server and make ports 80 and 443 available. If another application occupies either port, the installer can switch to local access. Check the address it prints.
- If domain setup fails without a terminal, the installer exits before starting the stack. Check the error and retry. An interactive session lets you enter another domain or leave it blank to keep an existing link or continue without a domain. A failed install does not stop an existing deployment.
- A public install without an owner prints a one-time setup code. Keep it private. The server IP still accepts unencrypted HTTP even with a domain linked. Use HTTPS for remote sign-in. Update broker redirect URLs after changing the address.

## Strategy code and connected tools

Review the source and settings of any imported strategy. Code checks and container restrictions reduce access, but strategies share a container and resources. Treat each strategy as trusted code. A failure or excessive resource use can affect other strategies.

Start with only the Paper account linked. Confirm that the correct accounts, quantities, schedule and limits are selected before enabling live trading. The application can resume strategies after a restart. Check broker records independently when connectivity is interrupted.

Protect API keys, approved assistant connections and Telegram access as carefully as the owner account. Review chat permissions separately for each account. Only connect trusted clients to `/api/mcp`. The server reports the running app version separately from the negotiated MCP protocol version. Revoking access stops future calls. Check for completed or pending work before retrying a request whose outcome is unclear.

## Where the keys come from

A fresh installation creates missing keys through the Compose `keys` service. If you set keys in environment files, those values take precedence over the volume copies. Keep existing keys when moving or upgrading a workspace.

| Purpose | Optional environment file | Volume when generated automatically |
|---|---|---|
| Encryption of stored credentials | `.env` with `VOLRIX_ENCRYPTION_KEY` | `encryption-key` |
| Communication between trusted services | `service.env` with `VOLRIX_SERVICE_KEY` | `service-key` |

Keep the same key source across upgrades. The installer creates missing environment files with new keys. If the current installation uses volume-generated keys, back up and preserve those keys before switching to file-based configuration.

The development stack uses `staging.env` and `staging-service.env`. Keep its data and credentials separate. The strategy container receives neither key.

Back up the persistent volumes and the effective encryption key. Without that key the application cannot read stored broker credentials. Keep backups encrypted and test recovery in isolation. Never share environment files, setup codes, databases, session exports, tick archives or raw request logs. The command `docker compose down -v` deletes persistent volumes.

## Upgrading an existing install

These steps apply to source installations. Managed installations use the sidebar as described above.

The default Compose project names remain `volrix-live` for production and `volrix-live-staging` for staging. Check `docker compose ls` and preserve any project name override. A different directory on the same Docker host can reuse the same containers and volumes. Use an isolated Docker host for a separate deployment.

1. Choose a maintenance window with no active trading. Account for continuously traded instruments. Check open orders and positions directly with brokers.
2. Back up data, configuration and keys. Record the current release and Compose project name. Check the release notes for migration and compatibility requirements.
3. Update all services together from the same release. Run `docker compose up -d --build` and allow migrations to finish. Keep existing volumes and environment files. Avoid running different service versions together.
4. Inspect `docker compose ps -a`. The one-time keys service should exit successfully. Check the System and Updates pages, account connectivity, streaming, history and strategy status before resuming.
5. If startup fails, retain the volumes and review local logs. A database migration may require restoring a matching backup to return to an earlier version.

## Reporting a problem

Use GitHub’s private reporting option when available or email [hello@volrix.ai](mailto:hello@volrix.ai) to arrange a private report. Keep credentials, account identifiers, strategy code and logs out of public issues.
