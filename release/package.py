import base64
import hashlib
import json
import os
import re
import zipfile
from pathlib import Path

import yaml
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey


def shorten(notes, limit=3000):
    """The app shows this much. It ends after a whole entry and says where the rest is."""
    if len(notes) <= limit:
        return notes
    rest = "\n\nThe full list is on the release page on GitHub."
    return notes[: limit - len(rest)].rpartition("\n- ")[0].rstrip() + rest


def build(tag, commit, images, notes):
    if not re.fullmatch(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", tag):
        raise ValueError("Use a stable vMAJOR.MINOR.PATCH tag")
    compose = yaml.safe_load(Path("compose.yaml").read_text())
    compose["name"] = "volrix-trade-managed"
    # Managed installs are updated by the manager on the host, which mounts its own folders in the same place.
    for name in ("updater-data", "updater-status", "updater-inbox"):
        del compose["volumes"][name]
    del compose["services"]["updater"], compose["networks"]["updater"]
    mounts = compose["services"]["backend"]["volumes"]
    mounts[:] = [mount for mount in mounts if not str(mount).startswith("updater-")]
    for name, service in compose["services"].items():
        if build := service.pop("build", None):
            target = "frontend" if name == "frontend" else build["target"]
            service["image"] = images[target]
        if not re.fullmatch(r"[a-z0-9./:_-]+@sha256:[a-f0-9]{64}", service["image"]):
            raise ValueError(f"Unpinned image for {name}")
    backend = compose["services"]["backend"]
    backend["environment"].update(VOLRIX_MANAGED_VERSION=tag, GIT_COMMIT=commit)
    backend["volumes"].extend(["../status:/run/release/status:ro", "../inbox:/run/release/inbox"])
    return {
        "format": 1,
        "version": tag,
        "commit": commit,
        "notes": shorten(notes.strip()),
        "images": images,
        "compose": compose,
        "config": {name: Path("deploy", name).read_text() for name in ("nats.conf", "Caddyfile")},
    }


def sign(payload, key):
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    return json.dumps({"payload": base64.b64encode(blob).decode(), "signature": key.sign(blob).hex()})


def portable(destination, public, verifier):
    if not re.fullmatch(r"[0-9a-f]{64}", public):
        raise ValueError("Invalid installer verification key")
    if not re.fullmatch(r"[a-z0-9./:_-]+@sha256:[0-9a-f]{64}", verifier):
        raise ValueError("Unpinned verifier image")
    with zipfile.ZipFile(destination, "w") as package:
        package.writestr("__main__.py", Path(__file__).with_name("launcher.py").read_bytes())
        package.writestr("release.pub", public)
        package.writestr("verifier.image", verifier)


if __name__ == "__main__":
    path = Path("artifacts")
    images = {p.stem: p.read_text().strip() for p in path.glob("*.image")}
    data = build(os.environ["GITHUB_REF_NAME"], os.environ["GITHUB_SHA"], images, os.environ["RELEASE_NOTES"])
    portable(path / "volrix-manager.pyz", os.environ["RELEASE_PUBLIC_KEY"], images["runtime"])
    data["installers"] = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in path.glob("volrix-*")}
    expected = {
        "volrix-manager.pyz",
        "volrix-windows-x64.exe",
        "volrix-macos-arm64",
        "volrix-macos-x64",
        "volrix-linux-arm64",
        "volrix-linux-x64",
    }
    if set(data["installers"]) != expected or any(not (path / name).stat().st_size for name in expected):
        raise SystemExit("Missing installer artifacts")
    signing = Ed25519PrivateKey.from_private_bytes(bytes.fromhex(os.environ["RELEASE_SIGNING_KEY"]))
    if signing.public_key().public_bytes_raw().hex() != os.environ["RELEASE_PUBLIC_KEY"]:
        raise SystemExit("The release signing key does not match the installer")
    (path / "release.json").write_text(sign(data, signing))
