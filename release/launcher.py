import argparse
import base64
import contextlib
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import webbrowser
import zipfile
import zipimport
from pathlib import Path

PORTABLE = not getattr(sys, "frozen", False) and isinstance(
    getattr(__spec__, "loader", None), zipimport.zipimporter
)
if PORTABLE:
    with zipfile.ZipFile(sys.argv[0]) as package:
        VERIFIER_IMAGE = package.read("verifier.image").decode()
        PUBLIC_KEY = package.read("release.pub").decode()

ROOT = Path.home() / ".volrix-trade"
URL = "https://github.com/volrixqt/volrix-trade/releases/latest/download/release.json"
PROJECT = "volrix-trade-managed"
MAX_SIZE = 512 * 1024
MODES = {"manual", "download"}
GENERATION = r"v[0-9]+\.[0-9]+\.[0-9]+-[0-9a-f]{10}"
IMAGES = "ghcr.io/volrixqt/volrix-trade-"
LOCAL_URL = "http://localhost:8080"
# Compose settings for a workspace that answers publicly. The file is there only while it does.
PUBLIC = "public.json"


def version(tag):
    if not isinstance(tag, str) or not re.fullmatch(
        r"v(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})\.(0|[1-9]\d{0,8})", tag
    ):
        raise ValueError("Invalid release version")
    return tuple(map(int, tag[1:].split(".")))


def verify(blob, public):
    if len(blob) > MAX_SIZE:
        raise ValueError("Oversized release")
    envelope = json.loads(blob)
    raw = base64.b64decode(envelope["payload"], validate=True)
    signature = bytes.fromhex(envelope["signature"])
    if len(signature) != 64:
        raise ValueError("Invalid release signature length")
    if PORTABLE:
        subprocess.run(
            [
                "docker", "run", "--rm", "-i", "--read-only", "--network", "none",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", VERIFIER_IMAGE,
                "python", "-c",
                "import sys; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey; "
                "Ed25519PublicKey.from_public_bytes(bytes.fromhex(sys.argv[1])).verify("
                "bytes.fromhex(sys.argv[2]), sys.stdin.buffer.read())",
                public, signature.hex(),
            ],
            input=raw,
            check=True,
            timeout=1200,
        )
    else:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

        Ed25519PublicKey.from_public_bytes(bytes.fromhex(public)).verify(signature, raw)
    data = json.loads(raw)
    version(data["version"])
    if data["format"] != 1 or data["compose"]["name"] != PROJECT:
        raise ValueError("A newer Volrix installer is required")
    for service in data["compose"]["services"].values():
        if "build" in service or not re.fullmatch(r"[a-z0-9./:_-]+@sha256:[0-9a-f]{64}", service["image"]):
            raise ValueError("Release contains an unpinned image")
    return data


def public_key():
    if PORTABLE:
        return PUBLIC_KEY
    return Path(__file__).with_name("release.pub").read_text().strip()


def latest():
    with urllib.request.urlopen(URL, timeout=30) as r:
        blob = r.read(MAX_SIZE + 1)
    return verify(blob, public_key())


def write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as file:
        json.dump(data, file)
        file.flush()
        os.fsync(file.fileno())
    temp = Path(file.name)
    if path.parent.name == "status":
        temp.chmod(0o644)
    temp.replace(path)


def read(path):
    return json.loads(path.read_bytes())


def message(name, nonce):
    path = ROOT / ("received-" + name)
    try:
        (ROOT / "inbox" / name).replace(path)
    except OSError:
        return None
    try:
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 4096 or path.is_symlink():
            return None
        with path.open("rb") as file:
            obj = json.loads(file.read(4097))
        if isinstance(obj, dict) and obj.get("id") == nonce and abs(time.time() - float(obj["at"])) < 60:
            return obj
    except (OSError, ValueError, TypeError, KeyError):
        return None
    finally:
        with contextlib.suppress(OSError):
            path.unlink()
    return None


def docker(*args, timeout=1200, capture=False):
    env = {k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")}
    env["COMPOSE_DISABLE_ENV_FILE"] = "1"
    if getattr(sys, "frozen", False):
        env.pop("LD_LIBRARY_PATH", None)
        env.pop("DYLD_LIBRARY_PATH", None)
    return subprocess.run(
        ["docker", *args],
        check=True,
        timeout=timeout,
        env=env,
        cwd=ROOT,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE if capture else None,
        text=True,
    ).stdout


def compose(folder, *args, **kwargs):
    public = ROOT / PUBLIC
    files = ["-f", str(folder / "compose.json")]
    if public.exists():
        files += ["-f", str(public), "--profile", "public"]
    return docker("compose", "-p", PROJECT, *files, *args, **kwargs)


def prepare(data):
    folder = ROOT / (data["version"] + "-" + secrets.token_hex(5))
    (folder / "deploy").mkdir(parents=True)
    for name in ("nats.conf", "Caddyfile"):
        (folder / "deploy" / name).write_bytes(data["config"][name].encode())
    config = data["compose"]
    config["volumes"] = {name: {"name": f"{PROJECT}-{folder.name}-{name}"} for name in config["volumes"]}
    write(folder / "compose.json", config)
    write(folder / "release.json", data)
    compose(folder, "config", "--quiet")
    compose(folder, "pull")
    return folder


def generation(key):
    name = read(ROOT / key)
    if not re.fullmatch(GENERATION, name):
        raise ValueError("Invalid local installation record")
    return ROOT / name


def start(folder):
    compose(
        folder, "up", "-d", "--no-build", "--pull", "never", "--wait", "--wait-timeout", "360", timeout=450
    )


def assert_stopped(folder):
    if compose(folder, "ps", "--status", "running", "-q", capture=True).strip():
        raise RuntimeError("Workspace still running")


def storage(previous, target, copy=False):
    old = read(previous / "compose.json")
    new = read(target / "compose.json")
    common = old["volumes"].keys() & new["volumes"].keys()
    if not {"app-data", "encryption-key", "service-key", "redis-data", "nats-data"} <= common:
        raise ValueError("A manual data migration is required")
    args = ["run", "--rm", "--network", "none", "--user", "0", "--read-only"]
    existing = set(docker("volume", "ls", "-q", capture=True).splitlines())
    for key in sorted(common):
        source = old["volumes"][key]["name"]
        if source not in existing:
            if key in {"caddy-data", "caddy-config"}:
                continue
            raise RuntimeError(f"Missing volume for {key}. Update cancelled.")
        args.extend(["-v", f"{source}:/old/{key}:ro"])
        if copy:
            dest = new["volumes"][key]["name"]
            docker(
                "volume",
                "create",
                "--label",
                f"com.docker.compose.project={PROJECT}",
                "--label",
                f"com.docker.compose.volume={key}",
                dest,
                capture=True,
            )
            args.extend(["-v", f"{dest}:/new/{key}"])
    script = """
import os, subprocess
from pathlib import Path
paths = list(Path('/old').iterdir())
size = sum(int(subprocess.check_output(['du','-sB1',p]).split()[0]) for p in paths)
fs = os.statvfs(paths[0])
if fs.f_bavail * fs.f_frsize < size * 1.15 + 1073741824:
    raise SystemExit('Insufficient Docker storage for a complete copy')
if Path('/new').exists():
    for p in paths:
        dst = Path('/new') / p.name
        if any(dst.iterdir()):
            raise SystemExit('Refusing to overwrite a volume')
        subprocess.run(['cp','-a',str(p) + '/.',str(dst)],check=True)
"""
    docker(*args, old["services"]["backend"]["image"], "python", "-c", script, timeout=7200)


def transition(old, new, restore=False):
    write(ROOT / "transaction", {"from": old.name, "to": new.name})
    try:
        compose(old, "stop", "--timeout", "60", timeout=240)
        assert_stopped(old)
        if not restore:
            storage(old, new, copy=True)
        start(new)
    except Exception:
        compose(new, "stop", "--timeout", "60", timeout=240)
        assert_stopped(new)
        start(old)
        (ROOT / "transaction").unlink()
        raise
    write(ROOT / "previous", old.name)
    write(ROOT / "current", new.name)
    (ROOT / "transaction").unlink()


def images(folder):
    return {service["image"] for service in read(folder / "compose.json")["services"].values()}


def tidy(pending=None):
    """Keeps the running version and the one before it. Earlier data copies, failed ones and their images go."""
    if (ROOT / "transaction").exists():
        return
    try:
        kept = {generation("current")} | ({generation("previous")} if (ROOT / "previous").exists() else set())
        kept |= {pending} if pending else set()
        used = set().union(*map(images, kept)) | ({VERIFIER_IMAGE} if PORTABLE else set())
        volumes = {}
        for name in docker("volume", "ls", "-q", capture=True).split():
            if found := re.fullmatch(rf"{PROJECT}-({GENERATION})-.+", name):
                volumes.setdefault(found[1], []).append(name)
        folders = {
            path.name for path in ROOT.iterdir() if path.is_dir() and re.fullmatch(GENERATION, path.name)
        }
    except Exception as error:
        print("Cleaning up:", type(error).__name__, error, flush=True)
        return
    for name in sorted((folders | volumes.keys()) - {folder.name for folder in kept}):
        try:
            # Docker refuses to delete a volume that a container still uses.
            if volumes.get(name):
                docker("volume", "rm", *volumes[name], capture=True)
            if name in folders:
                for image in images(ROOT / name) - used:
                    if image.startswith(IMAGES):
                        with contextlib.suppress(subprocess.CalledProcessError):
                            docker("rmi", image, capture=True)
                shutil.rmtree(ROOT / name)
        except Exception as error:
            print("Cleaning up:", name, type(error).__name__, error, flush=True)


def announce(state, phase, note="", **fields):
    state.update(fields, phase=phase, message=note, updated=time.time(), id=secrets.token_hex(16))
    write(ROOT / "status/state.json", state)
    print(phase, note, flush=True)


def approve(state):
    # Workspaces up to v0.1.1 read this field before they answer.
    announce(state, "verifying", "Checking accounts, strategies and orders…", automatic=False)
    for _ in range(60):
        time.sleep(1)
        reply = message("approval", state["id"])
        if reply:
            if reply.get("error") == "" and abs(time.time() - reply["at"]) < 5:
                return True
            announce(state, "blocked", str(reply.get("error") or "Approval expired.")[:200])
            return False
    announce(state, "blocked", "Workspace unavailable. No update was applied.")
    return False


def update(state, current, pending):
    if not pending or version(pending.name.split("-")[0]) <= version(current.name.split("-")[0]):
        return current
    announce(state, "checking", "Checking release and available Docker storage…")
    if any((current / name).exists() for name in (".env", "service.env")):
        raise RuntimeError("Custom environment files require a manual upgrade")
    confirmed = latest()
    staged = read(pending / "release.json")
    if confirmed["version"] != staged["version"] or confirmed["commit"] != staged["commit"]:
        raise RuntimeError("This release changed. Check for updates again.")
    confirmed["compose"]["volumes"] = {
        name: {"name": f"{PROJECT}-{pending.name}-{name}"} for name in confirmed["compose"]["volumes"]
    }
    if (
        confirmed != staged
        or confirmed["compose"] != read(pending / "compose.json")
        or any(
            (pending / "deploy" / name).read_bytes() != text.encode()
            for name, text in confirmed["config"].items()
        )
    ):
        raise RuntimeError("Release verification failed")
    storage(current, pending)
    if not approve(state):
        return current
    announce(state, "switching", "Keeping the previous volumes and starting the new version…")
    transition(current, pending)
    announce(state, "idle", "Updated successfully. Reload the workspace.", latest=None, ready=False, notes="")
    return pending


def poll():
    current = generation("current")
    preferences = ROOT / "preferences"
    mode = read(preferences).get("mode") if preferences.exists() else None
    state = dict(mode=mode if mode in MODES else "download", latest=None, ready=False, notes="", checked=None)
    pending = None
    due = 0
    announce(state, "idle")
    while True:
        try:
            if (ROOT / "pause").exists():
                (ROOT / "pause").unlink()
                announce(state, "paused", "Updater paused. Reopen the installer to resume.")
                return
            request = message("request", state["id"]) or {}
            action = request.get("action")
            if action == "settings":
                mode = request["mode"]
                if mode in MODES:
                    write(preferences, {"mode": mode})
                    announce(state, "idle", "Update preferences saved.", mode=mode)
                    if mode != "manual":
                        due = 0
            elif action == "install" and pending and request.get("version") == state["latest"]:
                try:
                    current = update(state, current, pending)
                    if current == pending:
                        pending = None
                except Exception:
                    # Its data copy is no use any more. A new attempt starts from a fresh one.
                    pending = None
                    raise
                finally:
                    tidy(pending)
            elif action in ("check", "download") or (state["mode"] != "manual" and time.time() >= due):
                due = time.time() + 21600
                announce(state, "checking", "Checking signed releases…")
                data = latest()
                tag = data["version"]
                state["checked"] = int(time.time())
                if version(tag) > version(current.name.split("-")[0]):
                    if tag != state["latest"]:
                        pending = None
                    state.update(latest=tag, notes=data["notes"], ready=bool(pending))
                    if pending is None and (state["mode"] != "manual" or action == "download"):
                        announce(state, "downloading", "Downloading verified images…")
                        pending = prepare(data)
                    announce(state, "available", ready=bool(pending))
                else:
                    pending = None
                    announce(state, "idle", "You’re up to date.", latest=None, notes="", ready=False)
            elif time.time() - state["updated"] >= 15:
                state["updated"] = time.time()
                write(ROOT / "status/state.json", state)
        except Exception as error:
            print(type(error).__name__, str(error), flush=True)
            if (ROOT / "transaction").exists():
                announce(
                    state, "recovering", "Update interrupted. Run the installer with recover on the host."
                )
                return
            pending = None
            announce(
                state,
                "failed",
                "Could not complete the update check or installation. See ~/.volrix-trade/updater.log and check again.",
                ready=False,
            )
        time.sleep(2)


def lock():
    handle = (ROOT / "manager.lock").open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def install():
    if (ROOT / "current").exists():
        current = generation("current")
        running = compose(current, "ps", "--status", "running", "--services", capture=True).splitlines()
        if not running:
            start(current)
        elif not {"backend", "frontend"} <= set(running):
            raise RuntimeError("Partial workspace detected. Inspect Docker services before restarting.")
        return
    for name in ("volrix-live", "volrix-live-staging", PROJECT):
        label = f"label=com.docker.compose.project={name}"
        if (
            docker("ps", "-aq", "--filter", label, capture=True).strip()
            or docker("volume", "ls", "-q", "--filter", label, capture=True).strip()
        ):
            raise SystemExit("Existing workspace detected. Keep its original Compose directory and keys.")
    print("Downloading a signed release for this computer…", flush=True)
    folder = prepare(latest())
    write(ROOT / "current", folder.name)
    start(folder)


def ask(question):
    """The answer, or None without a terminal. Under `curl | sh`, standard input is the script itself."""
    if os.name == "nt":
        return input(question).strip() if sys.stdin and sys.stdin.isatty() else None
    try:
        with open("/dev/tty") as keyboard, open("/dev/tty", "w") as screen:
            print(question, end="", file=screen, flush=True)
            return keyboard.readline().strip()
    except OSError:
        return None


def public_ip():
    try:
        with urllib.request.urlopen("https://api.ipify.org", timeout=5) as r:
            return str(ipaddress.IPv4Address(r.read(64).decode().strip()))
    except (OSError, ValueError):
        return ""


def caddy_running():
    labels = (f"project={PROJECT}", "service=caddy")
    filters = [part for label in labels for part in ("--filter", "label=com.docker.compose." + label)]
    return bool(docker("ps", "-q", *filters, capture=True).strip())


def busy_ports():
    busy = []
    for port in (80, 443):
        with socket.socket() as probe:
            probe.settimeout(1)
            if probe.connect_ex(("127.0.0.1", port)) == 0:
                busy.append(str(port))
    return busy


def choose():
    """Where the workspace should answer, as (access, domain). None leaves it as it is."""
    access, domain = (os.environ.get(name, "").strip() for name in ("VOLRIX_ACCESS", "VOLRIX_DOMAIN"))
    if access not in ("", "local", "public"):
        raise SystemExit("Choose VOLRIX_ACCESS=local or VOLRIX_ACCESS=public.")
    if domain and access == "local":
        raise SystemExit("Unset VOLRIX_DOMAIN for local access.")
    serving = caddy_running()
    public = serving or (ROOT / PUBLIC).exists()
    if domain:
        access = "public"
    while not access:
        answer = ask(
            "\nWhere should Volrix Trade answer?\n"
            "  1) Publicly, at your own domain with HTTPS or at this server's address\n"
            f"  2) Only on this computer, at {LOCAL_URL}\n"
            f"Choose 1 or 2 [{'1, as it is now' if public else '2'}]: "
        )
        if not answer:
            return None
        access = {"1": "public", "2": "local"}.get(answer, "")
    if access == "local":
        return ("local", "") if public else None
    if not serving and (busy := busy_ports()):
        print(
            f"Another program on this computer already uses port {' and '.join(busy)}, so Volrix Trade can't "
            "answer publicly. Stop that program, then run the install command again.",
            file=sys.stderr,
        )
        return None
    if not domain:
        domain = ask(
            f"\nYour domain or subdomain, for HTTPS. First point its A record at {public_ip() or 'this server'}\n"
            "and open ports 80 and 443 in the server's firewall. Leave it empty to keep the domain you already\n"
            "linked, or to add one later in Settings > Domain.\n"
            "Domain (for example trade.example.com): "
        )
    return "public", domain or ""


def place(folder, *args):
    """Saves the address in the workspace. Returns its DOMAIN, and a SETUP_CODE while it has no owner."""
    output = compose(
        folder, "run", "--rm", "--no-deps", "-T", "backend",
        "python", "-m", "backend.services.domain.install", *args, capture=True,
    )  # fmt: skip
    return dict(line.split("=", 1) for line in output.splitlines() if "=" in line)


def restart(folder):
    """The backend reads its address when it starts."""
    compose(folder, "stop", "--timeout", "60", "backend", timeout=240)
    start(folder)


def make_local(folder):
    compose(folder, "--profile", "public", "rm", "-sf", "caddy")
    place(folder, "--local")
    (ROOT / PUBLIC).unlink(missing_ok=True)
    restart(folder)


def make_public(folder, domain):
    path = ROOT / PUBLIC
    before = read(path) if path.exists() else None
    compose(folder, "--profile", "public", "pull", "caddy")
    found = None
    while domain and found is None:
        try:
            found = place(folder, f"--domain={domain}")
        except subprocess.CalledProcessError as error:
            # It has printed what is wrong with the domain.
            if error.returncode != 2:
                raise
            domain = ask("Enter another domain, or leave it empty to add one later in Settings > Domain: ")
            if domain is None:
                raise SystemExit("Check VOLRIX_DOMAIN.") from None
    if found is None:
        found = place(folder, "--public")
    ip = public_ip()
    if ip or before is None:
        environment = {"PUBLIC_URL": f"http://{ip}"} if ip else {}
        write(path, {"services": {"backend": {"environment": environment}}})
    try:
        restart(folder)
    except Exception:
        if before is None:
            make_local(folder)
        else:
            write(path, before)
            start(folder)
        raise
    address = f"http://{ip or '<the public IP of this server>'}"
    if linked := found.get("DOMAIN"):
        print(f"\nVolrix Trade is ready at https://{linked} once its DNS points at this server.")
        print("The first visit can take a few seconds, while it gets the certificate.")
        address = f"https://{linked}"
    else:
        print(f"\nVolrix Trade is ready at {address}. Sign-ins there travel unencrypted.")
        print("For HTTPS, link your own domain in Settings > Domain.")
    if code := found.get("SETUP_CODE"):
        print(f"Create the owner account with this setup code: {code}")
    print(f"Broker redirect URL to register in each broker's API app: {address}/connect/<broker>")


def take_over():
    """Stops the running manager between two jobs, so that only one changes the workspace."""
    print("Pausing the update checks…", flush=True)
    pause = ROOT / "pause"
    write(pause, True)
    try:
        for _ in range(60):
            if handle := lock():
                return handle
            time.sleep(1)
    finally:
        pause.unlink(missing_ok=True)
    raise SystemExit("The manager is busy, probably with an update. Try again in a few minutes.")


def resume():
    if not (ROOT / "current").is_file() or (ROOT / "transaction").exists():
        return False
    current = generation("current")
    if (ROOT / "pause").exists():
        return False
    for _ in range(60):
        try:
            running = compose(
                current, "ps", "--status", "running", "--services", timeout=10, capture=True
            ).splitlines()
            if {"backend", "frontend"} <= set(running):
                return True
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError):
            pass
        time.sleep(5)
    return False


def run():
    parser = argparse.ArgumentParser(description="Volrix Trade local installer and update manager")
    parser.add_argument(
        "command",
        nargs="?",
        choices=["install", "watch", "resume", "recover", "restore", "pause"],
        default="install",
    )
    parser.add_argument("--headless", action="store_true")
    parser.add_argument(
        "--verify-release", type=Path, metavar="FILE", help="Verify a release offline and exit"
    )
    args = parser.parse_args()
    if args.verify_release:
        with args.verify_release.open("rb") as file:
            release = verify(file.read(MAX_SIZE + 1), public_key())
        print("Verified Volrix Trade", release["version"], release["commit"])
        return
    if args.command == "resume":
        if not resume():
            print("No running managed workspace found. Open the installer to resume updates.")
            return
        args.headless = True
    if not shutil.which("docker"):
        raise SystemExit("Install Docker with Compose first. See https://volrix.trade/install/")
    ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    for name, mode in (("inbox", 0o733), ("status", 0o755)):
        path = ROOT / name
        path.mkdir(exist_ok=True)
        path.chmod(mode)
    choice = None
    if args.command == "install" and not (ROOT / "transaction").exists():
        choice = choose()
    handle = lock()
    if args.command == "pause":
        if handle is not None:
            handle.close()
            return
        write(ROOT / "pause", True)
        print("The manager will pause after its current operation. Trading services are unchanged.")
        return
    if handle is None:
        if args.command == "resume":
            return
        if args.command != "install":
            raise SystemExit("Another manager is active. Stop the manager first.")
        if choice is None:
            print(f"The Volrix manager is running. Open {LOCAL_URL}")
            if not args.headless:
                webbrowser.open(LOCAL_URL)
            return
        handle = take_over()
    problem = None
    with handle:
        if docker("info", "--format", "{{.OSType}}", capture=True).strip() != "linux":
            raise SystemExit("Switch Docker to Linux containers.")
        compose_version = docker("compose", "version", "--short", capture=True).strip().lstrip("v")
        engine_version = docker("version", "--format", "{{.Server.Version}}", capture=True).strip()
        if int(engine_version.split(".")[0]) < 26 or tuple(map(int, compose_version.split(".")[:2])) < (
            2,
            24,
        ):
            raise SystemExit("Update Docker Engine to 26+ and Compose to 2.24+ before installing.")
        transaction = ROOT / "transaction"
        if transaction.exists():
            if args.command != "recover":
                raise SystemExit("An update was interrupted. Check broker activity before running recover.")
            data = read(transaction)
            original, target = ROOT / data["from"], ROOT / data["to"]
            if (
                input("Verify accounts are flat and inactive. Type RECOVER to restart the saved workspace: ")
                != "RECOVER"
            ):
                return
            compose(target, "stop", "--timeout", "60", timeout=240)
            assert_stopped(target)
            start(original)
            write(ROOT / "current", original.name)
            transaction.unlink()
        elif args.command == "recover":
            raise SystemExit("No interrupted update.")
        elif args.command == "restore":
            old, saved = generation("current"), generation("previous")
            if (
                input("Revert ALL workspace data to the previous snapshot? Type RESTORE to confirm: ")
                != "RESTORE"
            ):
                return
            state = {"mode": "manual"}
            if not approve(state):
                return
            announce(state, "switching")
            transition(old, saved, restore=True)
            write(ROOT / "preferences", {"mode": "manual"})
        elif args.command == "watch":
            poll()
            return
        elif args.command == "install":
            install()
            try:
                if choice and choice[0] == "public":
                    make_public(generation("current"), choice[1])
                elif choice:
                    make_local(generation("current"))
            except (Exception, SystemExit) as error:
                problem = error
    argv = [sys.executable]
    if PORTABLE:
        argv.extend(["-I", str(Path(sys.argv[0]).resolve())])
    elif not getattr(sys, "frozen", False):
        argv.append(str(Path(__file__).resolve()))
    with (ROOT / "updater.log").open("a") as log:
        subprocess.Popen(
            [*argv, "watch"],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=os.name != "nt",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            env={**os.environ, "PYINSTALLER_RESET_ENVIRONMENT": "1"},
        )
    if problem:
        raise SystemExit(
            f"Volrix Trade is running at {LOCAL_URL}, but its public address could not be changed: {problem} "
            "Run the install command again to retry."
        )
    print(f"On this computer, Volrix Trade is ready at {LOCAL_URL}.")
    print("Run the install command again to change where it answers, or after a reboot to resume updates.")
    if args.headless and not (ROOT / PUBLIC).exists():
        print("From another computer, connect first with: ssh -L 8080:localhost:8080 <user>@<this server>")
    if not args.headless:
        webbrowser.open(LOCAL_URL)


if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        sys.exit(130)
    except (Exception, SystemExit) as exc:
        if isinstance(exc, SystemExit) and exc.code in (0, None):
            raise
        print(f"Volrix Trade could not finish: {type(exc).__name__} {exc}", file=sys.stderr)
        if os.name == "nt" and sys.stdin.isatty() and "resume" not in sys.argv[1:]:
            input("Press Enter to exit.")
        sys.exit(1)
