"""One-click updates for an install that runs from a Git checkout.

The `updater` container only looks for signed releases and passes on what the owner asks for in the app. It never
downloads or installs anything by itself. The work runs in a separate one-shot container, because an update replaces
every container of the project, this one included.
"""

import json
import os
import secrets
import signal
import socket
import stat
import subprocess
import sys
import threading
import time
import tomllib
from contextlib import suppress
from pathlib import Path

from .launcher import latest, version, write

DATA = Path("/var/lib/updater")
STATUS = Path("/run/release/status/state.json")
INBOX = Path("/run/release/inbox")
TRANSACTION = DATA / "transaction"
STAGED = DATA / "staged"
BACKUP = DATA / "backup"
REPOSITORY = "https://github.com/volrixqt/volrix-trade.git"
SELF = "updater"
# Archives and certificates that no release rewrites. Copying them would only make the update slower.
NOT_COPIED = {"tick-data", "caddy-data", "caddy-config", "updater-data", "updater-status", "updater-inbox"}
BUSY = {"downloading", "verifying", "switching", "recovering"}
CHECK_EVERY = 6 * 3600
RETRY_AFTER = 15 * 60
HEARTBEAT = 15
ATTEMPTS = 3


class Refused(Exception):
    """Something the owner has to sort out. The message is shown in the app."""


def current_version():
    project = Path(__file__).resolve().parents[1] / "pyproject.toml"
    return "v" + tomllib.loads(project.read_text())["project"]["version"]


def read(path):
    try:
        return json.loads(path.read_bytes())
    except (OSError, ValueError):
        return None


def message(name, nonce):
    """Takes a message from the backend. It counts only if it answers the state the backend was shown."""
    path = INBOX / name
    try:
        handle = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError:
        with suppress(OSError):
            path.unlink()
        return None
    with os.fdopen(handle, "rb") as file:
        regular = stat.S_ISREG(os.fstat(handle).st_mode)
        blob = file.read(4097) if regular else b""
    with suppress(OSError):
        path.unlink()
    try:
        found = json.loads(blob) if len(blob) <= 4096 else None
        if isinstance(found, dict) and found["id"] == nonce and abs(time.time() - float(found["at"])) < 60:
            return found
    except (ValueError, TypeError, KeyError):
        pass
    return None


class State:
    """What the app shows. One process writes it at a time: the watcher, or the job while one runs."""

    def __init__(self):
        self.lock = threading.Lock()
        self.data = {"latest": None, "notes": "", "ready": False, "checked": None}
        self.data.update(read(STATUS) or {})

    def __getitem__(self, key):
        return self.data.get(key)

    def announce(self, phase, text="", **fields):
        with self.lock:
            self.data.update(fields, phase=phase, message=text, updated=time.time(), id=secrets.token_hex(16))
            write(STATUS, self.data)
        print(phase, text, flush=True)

    def beat(self):
        with self.lock:
            self.data["updated"] = time.time()
            write(STATUS, self.data)


def execute(args, timeout=1800, **options):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("COMPOSE_", "GIT_"))}
    result = subprocess.run(
        args,
        env={**env, "GIT_TERMINAL_PROMPT": "0"},
        timeout=timeout,
        capture_output=True,
        text=True,
        **options,
    )
    if result.returncode:
        print("$", *args[:6], "…\n", result.stderr[-4000:], file=sys.stderr, flush=True)
        raise subprocess.CalledProcessError(result.returncode, args[:3], result.stdout, result.stderr)
    return result.stdout.strip()


def docker(*args, **options):
    return execute(["docker", *args], **options)


def inspect(*names):
    return json.loads(docker("inspect", *names)) if names else []


def discover():
    """The Compose project this container belongs to, read from its own labels."""
    [me] = inspect(socket.gethostname())
    labels = me["Config"]["Labels"]
    prefix = "com.docker.compose.project"
    return {
        "name": labels[prefix],
        "root": labels[prefix + ".working_dir"],
        "files": labels[prefix + ".config_files"].split(","),
        "env_files": [f for f in labels.get(prefix + ".environment_file", "").split(",") if f],
        "container": me["Id"],
        "image": me["Image"],
    }


class Project:
    def __init__(self, info):
        self.info = info
        self.name = info["name"]
        self.root = Path(info["root"])
        self.job = f"{self.name}-updater-job"

    def problem(self):
        if not self.info["root"].startswith("/"):
            return "Updates from the app need a Linux or macOS folder. Update with the installer instead."
        for file in (*self.info["files"], *self.info["env_files"]):
            if not Path(file).is_relative_to(self.root):
                return f"This install uses a Compose file outside {self.root}. Update with the installer instead."
        return ""

    def compose(self, *args, **options):
        files = [part for file in self.info["files"] for part in ("-f", file)]
        files += [part for file in self.info["env_files"] for part in ("--env-file", file)]
        return docker(
            "compose", "-p", self.name, "--project-directory", str(self.root), *files, "--profile", "*", *args,
            cwd=self.root, **options,
        )  # fmt: skip

    def config(self):
        return json.loads(self.compose("config", "--format", "json"))

    def containers(self):
        ids = docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={self.name}").split()
        found = {}
        for item in inspect(*ids):
            labels = item["Config"]["Labels"]
            service = labels.get("com.docker.compose.service")
            if service != SELF and labels.get("com.docker.compose.oneoff") != "True":
                found[service] = item
        return found

    def git(self, *args, **options):
        # As the owner of the folder, so that new files don't end up belonging to root.
        owner = self.root.stat()
        return execute(
            ["git", "-c", "safe.directory=*", "-c", "core.hooksPath=/dev/null", "-C", str(self.root), *args],
            user=owner.st_uid, group=owner.st_gid, extra_groups=[], **options,
        )  # fmt: skip

    def head(self):
        return self.git("rev-parse", "HEAD")

    def check_source(self):
        if not (self.root / ".git").is_dir():
            raise Refused("This install isn't a Git checkout. Update with the installer instead.")
        if self.git("status", "--porcelain", "--untracked-files=no"):
            raise Refused(f"Files in {self.root} were changed by hand. Undo or commit those changes first.")

    def fetch(self, tag, commit):
        shallow = self.git("rev-parse", "--is-shallow-repository") == "true"
        self.git(
            "fetch", "--quiet", "--no-tags", *(["--depth", "1"] if shallow else []), REPOSITORY,
            f"refs/tags/{tag}:refs/tags/{tag}",
        )  # fmt: skip
        if self.git("rev-parse", f"refs/tags/{tag}^{{commit}}") != commit:
            raise Refused(f"The source of {tag} doesn't match its signed release. Nothing was changed.")
        for name in self.git("tag", "--points-at", "HEAD").split():
            with suppress(ValueError):
                version(name)
                return
        try:
            self.git("merge-base", "--is-ancestor", "HEAD", commit)
        except subprocess.CalledProcessError:
            raise Refused(
                f"This checkout has commits that aren't in {tag}. Update it yourself with git to keep them."
            ) from None


def target(name, service):
    build = service.get("build")
    return None if not build else "frontend" if name == "frontend" else build.get("target")


def image_name(project, name, service):
    return service.get("image") or f"{project.name}-{name}"


def pull(project, release):
    """Every image is pinned by digest in the signed release."""
    active = project.containers()
    services = release["compose"]["services"]
    images = {s["image"] for name, s in services.items() if not s.get("profiles") or name in active}
    for image in sorted(images | {release["images"][SELF]}):
        docker("pull", "--quiet", image, timeout=3600)


def signed(state, wanted):
    release = latest()
    if release["version"] != wanted:
        raise Refused("A different release is out now. Check for updates again.")
    if version(release["version"]) <= version(current_version()):
        raise Refused("This release is already installed.")
    if SELF not in release.get("images", {}):
        raise Refused(f"{wanted} can't be installed from the app. Update with the installer instead.")
    return release


def download(project, state, wanted):
    project.check_source()
    release = signed(state, wanted)
    project.fetch(wanted, release["commit"])
    pull(project, release)
    write(STAGED, {"version": wanted, "commit": release["commit"], "images": release["images"]})
    state.announce("available", "Downloaded. Install it when you're ready.", ready=True)


def stop_copying(project):
    """A copy outlives a job that is killed, and must never write to a volume that is in use again."""
    with suppress(subprocess.CalledProcessError):
        docker("rm", "-f", f"{project.name}-updater-copy")


def run_on_volumes(project, mounts, script):
    stop_copying(project)
    args = [part for mount in mounts for part in ("-v", mount)]
    docker(
        "run", "--rm", "--name", f"{project.name}-updater-copy", "--network", "none", "--read-only", *args, project.info["image"], "sh", "-euc", script,
        timeout=4 * 3600,
    )  # fmt: skip


def check_space(project, volumes):
    mounts = [f"{name}:/volumes/{key}:ro" for key, name in volumes.items()]
    script = """
need=$(du -sk /volumes | cut -f1)
free=$(df -Pk /volumes/app-data | awk 'NR == 2 { print $4 }')
[ "$free" -gt $((need + need / 7 + 2097152)) ] || exit 7
"""
    try:
        run_on_volumes(project, mounts, script)
    except subprocess.CalledProcessError as error:
        if error.returncode == 7:
            raise Refused("There isn't enough free disk space to back up your data first.") from None
        raise


def copy_volumes(project, pairs):
    for source, destination in pairs:
        run_on_volumes(
            project,
            [f"{source}:/from:ro", f"{destination}:/to"],
            "find /to -mindepth 1 -delete; cp -a /from/. /to/; sync",
        )


def approve(state):
    """The backend checks once more, and refuses if it finds something the owner wasn't warned about."""
    state.announce("verifying", "Checking accounts, strategies and orders…")
    for _ in range(60):
        time.sleep(1)
        reply = message("approval", state["id"])
        if reply:
            if reply.get("error"):
                raise Refused(str(reply["error"])[:200])
            if reply.get("error") == "" and abs(time.time() - reply["at"]) < 5:
                return
            break
    raise Refused("Volrix didn't answer the last check. Nothing was changed. Try again.")


def save(transaction, **fields):
    transaction.update(fields)
    write(TRANSACTION, transaction)


def previous_image(project, service):
    return f"{project.name}-previous-{service}"


def install(project, state, wanted):
    staged = read(STAGED) or {}
    project.check_source()
    release = signed(state, wanted)
    if any(release[key] != staged.get(key) for key in ("version", "commit", "images")):
        raise Refused("This release changed since you downloaded it. Download it again.")
    project.fetch(wanted, release["commit"])
    pull(project, release)
    try:
        project.git("read-tree", "--dry-run", "-m", "-u", "HEAD", release["commit"])
    except subprocess.CalledProcessError:
        raise Refused(
            f"Files in {project.root} are in the way of {wanted}. Move them elsewhere first."
        ) from None
    config = project.config()
    existing = set(docker("volume", "ls", "-q").split())
    volumes = {
        key: volume["name"]
        for key, volume in config["volumes"].items()
        if key not in NOT_COPIED and volume["name"] in existing
    }
    if "app-data" not in volumes:
        raise Refused("Volrix couldn't find its data volume. Nothing was changed.")
    check_space(project, volumes)
    approve(state)
    containers = project.containers()
    running = {name for name, item in containers.items() if item["State"]["Running"]}
    built = {
        name: item["Image"]
        for name, item in containers.items()
        if config["services"].get(name, {}).get("build")
    }
    images = {name: image_name(project, name, config["services"][name]) for name in built}
    suffix = f"before-{wanted}-{secrets.token_hex(3)}"
    transaction = {
        "version": wanted,
        "commit": release["commit"],
        "release": release["images"],
        "previous": project.head(),
        "branch": project.git("branch", "--show-current"),
        "services": sorted(running),
        "images": images,
        "volumes": {name: f"{name}-{suffix}" for name in volumes.values()},
        "attempts": 0,
    }
    save(transaction, step="backup")
    try:
        state.announce("switching", "Stopping Volrix and backing up your data…")
        for name, image in built.items():
            docker("tag", image, previous_image(project, name))
        project.compose("stop", "--timeout", "60", *sorted(running), timeout=600)
        if any(item["State"]["Running"] for item in project.containers().values()):
            raise RuntimeError("Some services are still running")
        for name in transaction["volumes"].values():
            docker("volume", "create", "--label", f"volrix.backup={wanted}", name)
        copy_volumes(project, transaction["volumes"].items())
        save(transaction, step="start")
        activate(project, state, transaction)
    except Exception as error:
        print(type(error).__name__, error, file=sys.stderr, flush=True)
        roll_back(project, state, transaction)
        return
    finish(project, state, transaction)


def activate(project, state, transaction):
    state.announce("switching", f"Starting {transaction['version']}…")
    project.git("checkout", "--quiet", "--detach", transaction["commit"])
    services = project.config()["services"]
    for name, service in services.items():
        # The updater keeps its own version until the new one is known to work.
        if name != SELF and (source := target(name, service)):
            docker("tag", transaction["release"][source], image_name(project, name, service))
    wanted = {name for name, service in services.items() if not service.get("profiles")}
    start(project, (wanted | set(transaction["services"])) & services.keys())


def start(project, services):
    names = sorted(set(services) - {SELF})
    project.compose("up", "-d", "--no-build", "--wait", "--wait-timeout", "600", *names, timeout=1200)


def roll_back(project, state, transaction):
    state.announce("recovering", "The update didn't work. Restoring the previous version…")
    stop_copying(project)
    started = transaction["step"] != "backup"
    ids = [item["Id"] for item in project.containers().values()]
    if ids:
        docker("update", "--restart", "no", *ids)
        docker("stop", "-t", "60", *ids, timeout=600)
    if transaction["step"] in ("start", "restoring"):
        save(transaction, step="restoring")
        copy_volumes(project, [(backup, name) for name, backup in transaction["volumes"].items()])
        save(transaction, step="restored")
    branch, previous = transaction["branch"], transaction["previous"]
    if branch and project.git("rev-parse", f"refs/heads/{branch}") == previous:
        project.git("checkout", "--quiet", branch)
    else:
        project.git("checkout", "--quiet", "--detach", previous)
    for name, image in transaction["images"].items():
        with suppress(subprocess.CalledProcessError):
            docker("tag", previous_image(project, name), image)
    # Recreated, because the stopped containers were just told not to restart.
    names = sorted(set(transaction["services"]) - {SELF})
    project.compose(
        "up", "-d", "--no-build", "--force-recreate", "--wait", "--wait-timeout", "600", *names, timeout=1200
    )
    TRANSACTION.unlink()
    remove_volumes(transaction["volumes"].values())
    remove_previous_images(project, transaction)
    state.announce(
        "failed",
        f"{transaction['version']} couldn't start, so your previous version and data were restored."
        if started
        else f"The update stopped before {transaction['version']} started. Your previous version is running again.",
    )


def remove_volumes(names):
    for name in names:
        with suppress(subprocess.CalledProcessError):
            docker("volume", "rm", name)


def remove_previous_images(project, transaction):
    for name in transaction["images"]:
        with suppress(subprocess.CalledProcessError):
            docker("rmi", previous_image(project, name))


def remove_old_releases(release):
    """Frees the images of earlier releases. Docker keeps any that a container still uses."""
    repositories = {image.split("@")[0] for image in release.values()}
    listing = docker("image", "ls", "--digests", "--format", "{{.Repository}} {{.Tag}} {{.Digest}}")
    for repository, tag, digest in (line.split() for line in listing.splitlines()):
        if repository in repositories and f"{repository}@{digest}" not in release.values():
            name = f"{repository}@{digest}" if tag == "<none>" else f"{repository}:{tag}"
            with suppress(subprocess.CalledProcessError):
                docker("rmi", name)


def finish(project, state, transaction):
    older = read(BACKUP) or {}
    write(BACKUP, {"version": transaction["version"], "volumes": transaction["volumes"]})
    TRANSACTION.unlink()
    STAGED.unlink(missing_ok=True)
    state.announce(
        "idle",
        f"Updated to {transaction['version']}. Reload to use it.",
        latest=None,
        notes="",
        ready=False,
    )
    # The update is done. Nothing below may report it as failed.
    try:
        remove_volumes(older.get("volumes", {}).values())
        remove_previous_images(project, transaction)
        own = image_name(project, SELF, project.config()["services"][SELF])
        docker("tag", transaction["release"][SELF], own)
        project.compose("up", "-d", "--no-build", "--no-deps", SELF, timeout=300)
        remove_old_releases(transaction["release"])
        # Left by earlier builds on this machine. Only what nothing has used for a week, as other projects share it.
        docker("builder", "prune", "-af", "--filter", "until=168h")
    except Exception as error:
        print("Cleaning up:", type(error).__name__, error, file=sys.stderr, flush=True)


def recover(project, state, _wanted=None):
    transaction = read(TRANSACTION)
    stop_copying(project)
    save(transaction, attempts=transaction["attempts"] + 1)
    state.announce("recovering", "The update was interrupted. Finishing it…")
    if transaction["step"] == "start":
        # The new version may already have run and traded, so its data is replaced only if it can't start.
        try:
            activate(project, state, transaction)
        except Exception as error:
            print(type(error).__name__, error, file=sys.stderr, flush=True)
        else:
            finish(project, state, transaction)
            return
    roll_back(project, state, transaction)


def work(action, wanted):
    """The one-shot container."""
    project, state = Project(json.loads(os.environ["VOLRIX_UPDATE_PROJECT"])), State()

    def beat():
        while True:
            time.sleep(HEARTBEAT)
            state.beat()

    threading.Thread(target=beat, daemon=True).start()
    try:
        {"download": download, "install": install, "recover": recover}[action](project, state, wanted)
    except Refused as refusal:
        state.announce("failed", str(refusal))
    except Exception as error:
        print(type(error).__name__, error, file=sys.stderr, flush=True)
        if TRANSACTION.exists():
            state.announce("recovering", "The update was interrupted. Trying to recover…")
            sys.exit(1)
        state.announce(
            "failed", f"The {action} didn't work. Nothing was changed. See: docker logs {project.job}"
        )


class Watcher:
    def __init__(self, project, state):
        self.project = project
        self.state = state
        self.due = 0.0
        self.working = False

    def running(self):
        ids = docker("ps", "-q", "--filter", f"name=^{self.project.job}$")
        return bool(ids)

    def launch(self, action, wanted=""):
        job, info = self.project.job, self.project.info
        with suppress(subprocess.CalledProcessError):
            docker("rm", "-f", job)
        docker(
            "run", "-d", "--name", job, "--volumes-from", info["container"], "-v", f"{info['root']}:{info['root']}",
            "-e", "VOLRIX_UPDATE_PROJECT=" + json.dumps(info), "--security-opt", "no-new-privileges", info["image"],
            "python3", "-m", "release.updater", action, wanted,
        )  # fmt: skip
        self.working = True

    def check(self):
        state = self.state
        self.due = time.monotonic() + RETRY_AFTER
        state.announce("checking", "Checking for a new release…")
        try:
            release = latest()
            tag = release["version"]
            newer = version(tag) > version(current_version())
        except Exception as error:
            print(type(error).__name__, error, flush=True)
            state.announce("failed", "Couldn't check for a new release. Volrix tries again in 15 minutes.")
            return
        self.due = time.monotonic() + CHECK_EVERY
        staged = read(STAGED) or {}
        ready = newer and all(staged.get(key) == release.get(key) for key in ("version", "commit", "images"))
        state.announce(
            "available" if newer else "idle",
            ("Downloaded. Install it when you're ready." if ready else "") if newer else "You’re up to date.",
            latest=tag if newer else None,
            notes=release["notes"] if newer else "",
            ready=ready,
            checked=int(time.time()),
        )

    def settle(self):
        """After a job ends, or when this container starts."""
        self.working = False
        self.state = State()
        transaction = read(TRANSACTION)
        if transaction:
            if transaction["attempts"] < ATTEMPTS:
                self.launch("recover")
            else:
                self.state.announce(
                    "stuck",
                    "The update stopped halfway and Volrix couldn't recover by itself. Check your broker accounts, "
                    f"then select Check now to try again. Details: docker logs {self.project.job}",
                )
        elif self.state["phase"] in BUSY:
            self.state.announce("failed", "The update stopped before anything was changed. Try again.")

    def act(self, action, wanted):
        state = self.state
        if TRANSACTION.exists():
            self.launch("recover")
        elif action == "check":
            self.check()
        elif action in ("download", "install") and wanted and wanted == state["latest"]:
            if action == "install" and not state["ready"]:
                return
            if problem := self.project.problem():
                state.announce("failed", problem)
                return
            state.announce(
                "downloading", "Downloading the release…" if action == "download" else "Preparing the update…"
            )
            self.launch(action, wanted)

    def step(self):
        if self.working:
            if not self.running():
                self.settle()
            return
        if request := message("request", self.state["id"]):
            self.act(request.get("action"), request.get("version"))
        elif self.state["phase"] != "stuck" and time.monotonic() >= self.due:
            self.check()
        elif time.time() - self.state["updated"] >= HEARTBEAT:
            self.state.beat()


def watch():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    INBOX.chmod(0o733)
    STATUS.parent.chmod(0o755)
    watcher = Watcher(Project(discover()), State())
    watcher.working = watcher.running()
    if not watcher.working:
        watcher.settle()
    while True:
        try:
            watcher.step()
        except Exception as error:
            print(type(error).__name__, error, file=sys.stderr, flush=True)
            time.sleep(HEARTBEAT)
        time.sleep(2)


if __name__ == "__main__":
    if len(sys.argv) > 1:
        work(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "")
    else:
        watch()
