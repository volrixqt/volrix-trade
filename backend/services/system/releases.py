"""Looks up the newest published release, for installs that run from source and have no local updater."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import time
import tomllib
from pathlib import Path
from typing import Any

import httpx

from ...config.settings import settings

log = logging.getLogger("volrix.releases")

URL = "https://api.github.com/repos/volrixqt/volrix-trade/releases/latest"
TIMEOUT = httpx.Timeout(15, connect=8)
CHECK_EVERY = 6 * 3600.0
RETRY_AFTER = 15 * 60.0
NOTES_LIMIT = 3000
LOCAL_URL = "http://localhost:8080"


def parse(tag: Any) -> tuple[int, ...]:
    if not isinstance(tag, str) or not re.fullmatch(r"v\d{1,9}\.\d{1,9}\.\d{1,9}", tag, re.ASCII):
        raise ValueError("Invalid release version")
    return tuple(map(int, tag[1:].split(".")))


def source_version() -> str:
    project = Path(__file__).resolve().parents[3] / "pyproject.toml"
    return "v" + tomllib.loads(project.read_text())["project"]["version"]


CURRENT = source_version()


def update_command(tag: str) -> str:
    if "public" in os.environ.get("COMPOSE_PROFILES", "").split(","):
        return f"VOLRIX_ACCESS=public VOLRIX_REF={tag} ./scripts/install.sh"
    if settings.public_url == LOCAL_URL:
        return f"VOLRIX_REF={tag} ./scripts/install.sh"
    # The installer would reset the PUBLIC_URL of an install behind its owner's own reverse proxy.
    return f"git fetch --tags origin && git checkout {tag} && docker compose up -d --build"


class Releases:
    def __init__(self, transport: httpx.AsyncBaseTransport | None = None):
        self.transport = transport
        self.latest: str | None = None
        self.notes = ""
        self.checked: int | None = None
        self.failed = False
        self.due = 0.0
        self.task: asyncio.Task[None] | None = None

    @property
    def checking(self) -> bool:
        return self.task is not None and not self.task.done()

    def check(self) -> None:
        if not self.checking:
            self.task = asyncio.create_task(self._check(), name="release-check")

    async def _check(self) -> None:
        self.due = time.monotonic() + RETRY_AFTER
        try:
            async with httpx.AsyncClient(timeout=TIMEOUT, transport=self.transport) as http:
                reply = await http.get(URL, headers={"Accept": "application/vnd.github+json"})
            reply.raise_for_status()
            release = reply.json()
            tag = release["tag_name"]
            newer = parse(tag) > parse(CURRENT)
            notes = str(release.get("body") or "").strip()[:NOTES_LIMIT]
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            log.info("Couldn't check for a new release: %s", type(exc).__name__)
            self.failed = True
            return
        self.latest = tag if newer else None
        self.notes = notes if newer else ""
        self.checked = int(time.time())
        self.failed = False
        self.due = time.monotonic() + CHECK_EVERY

    def read(self) -> dict[str, Any]:
        if time.monotonic() >= self.due:
            self.check()
        if self.checking:
            phase, message = "checking", "Checking for a new release…"
        elif self.failed:
            phase, message = "failed", "Couldn't reach GitHub to check. Trying again in 15 minutes."
        elif self.latest:
            phase, message = "available", "A new release is available."
        else:
            phase, message = "idle", "You’re up to date."
        return {
            "managed": False,
            "online": True,
            "ready": False,
            "current": CURRENT,
            "latest": self.latest,
            "notes": self.notes,
            "checked": self.checked,
            "phase": phase,
            "message": message,
            "command": update_command(self.latest) if self.latest else None,
        }


releases = Releases()
