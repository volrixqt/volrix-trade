# Security and operations

Volrix Trade is a single-owner application. Give administrative access only to people you trust with the connected accounts. Run it on a host you control and keep its operating system, Docker and application dependencies up to date.

## First setup

For a fresh local installation, follow the [quick start](../README.md#install). On a remote host you can use an SSH tunnel with `ssh -L 8080:localhost:8080 user@server`. Enable two-factor sign-in and review active sessions.

### Managed installations

The [download page](https://volrix.trade/install/) lists installers from stable GitHub releases. Use a dedicated machine with a local Linux Docker engine. Keep the manager and the hidden `~/.volrix-trade` directory. The manager verifies an Ed25519 signature over the release metadata and uses digest-pinned images. It has host Docker access. The application containers do not receive the Docker socket.

The [shell](https://volrix.trade/install.sh) and [PowerShell](https://volrix.trade/install.ps1) commands execute a script from volrix.trade. Read the script first and run it as the user who operates Docker. On macOS and Windows, install Docker Desktop first. On Linux, if Docker is missing, the script installs it as root, with Docker's script from get.docker.com or, on systems based on Ubuntu, the `docker.io` package. It also adds you to the `docker` group, which has full control of the machine. On macOS and Linux, missing copies of Compose and Python are downloaded at a fixed version and checked against a SHA-256 checksum. It then checks the manager download against a SHA-256 checksum from the approved release before starting it. Windows saves `~/.volrix-trade/bin/volrix-windows-x64.exe`. On macOS and Linux, the manager is a Python archive run with `python3 -I "$HOME/.volrix-trade/bin/volrix-manager.pyz"`. It uses a temporary, network-disabled container from the pinned release image to verify signatures. Keep that image available for future checks.

A fresh managed workspace uses the `volrix-trade-managed` project and Docker-generated keys. The installer asks whether the app answers only on localhost (the default) or publicly through Caddy on ports 80 and 443, and for your domain. `VOLRIX_ACCESS` and `VOLRIX_DOMAIN` answer in advance, and without a terminal a new workspace stays on localhost. Run the install command again to change this: it restarts the backend, so do it outside trading hours. Updates keep your choice. The manager refuses to adopt an existing source installation. Keep custom deployments on their original update path. Run the installer again after reboot to resume background checks. On a server use `--headless`.

To resume update checks automatically, configure your operating system to run the saved installer with the single argument `resume` at user sign-in, after Docker starts. This optional command waits for the existing backend and frontend, then starts the manager without opening the browser. It never installs a new workspace, starts stopped services or recovers an interrupted update. Use the same user and Docker context as the original installation. Remove the login entry to opt out.

**Software updates** checks for a stable release every six hours and downloads it by default. Choose manual mode for on-demand checks only. It never installs a release until you select **Update now**. Keep the manager running. Normal source pushes never restart a workspace.

Before approving an update, stop active and scheduled strategies, resolve outstanding orders and reconciliation issues, sign in to each account and check positions independently with brokers. Avoid any trading or changes during maintenance. No software check can prevent activity originating outside the application.

The manager stops the services, copies the Docker volumes and runs the new version against the copies. Allow space for a complete second set of volumes. If startup fails it attempts to restart the previous version against the original volumes. The volumes of the version before stay on the same disk, so you can go back one version. Anything older is deleted after an update, and so are its app images. Managers from v0.1.1 or earlier keep every copy. To replace one, stop it with `pause`, wait for it to exit, then run the newest installer. Keep independent backups of all volumes and the manager directory.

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

On a source installation, **Software updates** in the sidebar compares your version with the newest GitHub release and shows the command to update. It never updates by itself. Without one-click updates, the backend asks `api.github.com` at most every six hours while the app is open in a browser, or when you select **Check now**. The request carries no account or workspace data. Run the command in the folder you installed from. Servers set up with `deploy/cloud-init.sh` use `/opt/volrix-trade`, as root.

### Updating a source install from v0.1.1

Run the newer installer directly this once. The one in v0.1.1 can build every image on your machine instead of downloading it, which takes 10 to 25 minutes and a lot of disk space. Work in the folder you installed from, outside trading hours, with strategies stopped and no open orders or positions.

1. Stop Volrix and back up your data and keys. The backup holds your broker logins, so keep it private. `volrix-live` is the default project name; `docker compose ls -a` shows yours.

   ```bash
   docker compose stop
   mkdir -m 700 ../volrix-backup
   cp .env service.env ../volrix-backup/
   for volume in app-data encryption-key service-key; do
     docker run --rm -v "volrix-live_$volume:/from:ro" alpine tar cf - -C /from . > "../volrix-backup/$volume.tar"
   done
   ```

2. Update. Add `VOLRIX_ACCESS=public` before `./scripts/install.sh` if the app is reachable publicly. The installer offers to turn on one-click updates.

   ```bash
   git fetch --tags origin
   git checkout "$(git tag --list 'v*' --sort=-v:refname | head -n 1)"
   ./scripts/install.sh
   ```

3. Check your accounts and strategies in the app before you trade.

If you use your own reverse proxy, run `docker compose up -d --build` instead of the installer, which would reset your address.

### One-click updates for a source install

Turn them on by running the installer with `VOLRIX_UPDATER=on`, from the folder you installed from. Add your usual `VOLRIX_ACCESS`, for example `VOLRIX_ACCESS=public VOLRIX_UPDATER=on ./scripts/install.sh`. Use `VOLRIX_UPDATER=off` to remove them again.

This adds an `updater` container. It mounts the Docker socket, which gives it **full control of the machine**. It publishes no ports, and sits on its own network away from the other containers. The backend, which faces the browser, never gets the socket. It can only leave a request to check, download or install the newest release.

- **You decide when.** The updater looks for a release every six hours. It downloads and installs only when you select it in **Software updates**.
- **You are warned first.** Before it restarts, Volrix lists running strategies, open legs and positions, pending orders, and accounts it couldn't check, such as signed-out ones. You can update anyway. While it restarts, nothing watches stop-losses or exits. If something new turns up after you confirm, the update stops and asks again.
- **Only signed releases.** It verifies the Ed25519 signature with the key in `release/release.pub`. The source must match the signed commit, and images are pulled by the signed digest.
- **Your data is copied first.** Volrix stops, and its data volumes are copied to `<project>_<volume>-before-<version>-<id>`. Tick archives and Caddy certificates are not copied. If the new version can't start, the updater restores the copy and the previous version. The copy from the last successful update stays on the same disk until the next one, so keep your own backups too.
- **Old files are cleaned up.** After a successful update, the images of earlier releases are deleted, and so is Docker build cache that nothing on the machine has used for a week.
- **Interrupted updates recover.** After a crash or reboot, the updater finishes the update or restores the previous version.

It needs a Git checkout without edited files or commits of your own, with all Compose files inside that folder, and Docker at `/var/run/docker.sock`. Check a failed update with `docker logs <project>-updater-job`.

### Manual steps

The default Compose project names remain `volrix-live` for production and `volrix-live-staging` for staging. Check `docker compose ls` and preserve any project name override. A different directory on the same Docker host can reuse the same containers and volumes. Use an isolated Docker host for a separate deployment.

1. Choose a maintenance window with no active trading. Account for continuously traded instruments. Check open orders and positions directly with brokers.
2. Back up data, configuration and keys. Record the current release and Compose project name. Check the release notes for migration and compatibility requirements.
3. Update all services together from the same release. Run `docker compose up -d --build` and allow migrations to finish. Keep existing volumes and environment files. Avoid running different service versions together.
4. Inspect `docker compose ps -a`. The one-time keys service should exit successfully. Check the System and Updates pages, account connectivity, streaming, history and strategy status before resuming.
5. If startup fails, retain the volumes and review local logs. A database migration may require restoring a matching backup to return to an earlier version.

## Reporting a problem

Use GitHub’s private reporting option when available or email [hello@volrix.ai](mailto:hello@volrix.ai) to arrange a private report. Keep credentials, account identifiers, strategy code and logs out of public issues.
