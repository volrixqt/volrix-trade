import shutil
import subprocess
from pathlib import Path

import pytest


def command(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o755)


@pytest.fixture
def source(tmp_path):
    root = tmp_path / "source archive"
    root.mkdir()
    (root / "compose.yaml").touch()
    (root / "scripts").mkdir()
    for name in ("install.sh", "init-env.sh"):
        shutil.copy(Path("scripts") / name, root / "scripts")
    shutil.copy("example.env", root)
    return root


def install(root, *, external=False, **env):
    commands = root.parent / "commands"
    commands.mkdir()
    log = root.parent / "calls"
    log.touch()
    command(commands / "openssl", "echo synthetic")
    command(commands / "curl", "echo 192.0.2.1")
    command(commands / "ss", "exit 0")
    command(
        commands / "git",
        """
echo "git $*" >> "$LOG"
case "$1" in
  clone) cp -R "$SRC" "$3"; mkdir "$3/.git" ;;
  rev-parse) echo abc123 ;;
  tag) if [ "$2" = --points-at ]; then printf '%s\n' ${TAG:-}; else printf '%s\n' ${TAGS:-}; fi ;;
esac""",
    )
    command(
        commands / "docker",
        """
echo "$*" >> "$LOG"
case "$*" in
  "pull --quiet "*) exit "${PULL_RESULT:-0}" ;;
  "image inspect "*) echo "${LABEL:-abc123}" ;;
  "compose --profile updater config --images "*) printf '%s\n' "redis:8@sha256:abc" local-other "local-$6" ;;
  *"install --domain invalid") exit 2 ;;
  *"install --domain valid.example") echo DOMAIN=valid.example; echo SETUP_CODE=SYNTHETIC ;;
  *"install --public") exit "${PUBLIC_RESULT:-0}" ;;
esac""",
    )
    result = subprocess.run(
        ["sh", str(root / "scripts/install.sh")],
        cwd=root.parent if external else root,
        env={"PATH": f"{commands}:/usr/bin:/bin", "LOG": str(log), "SRC": str(root), **env},
        capture_output=True,
        text=True,
        timeout=10,
        start_new_session=True,
    )
    return result, log.read_text()


@pytest.mark.parametrize("external", [True, False])
def test_archive_in_place(source, external):
    options = {"VOLRIX_DIR": str(source)} if external else {}
    result, calls = install(source, external=external, VOLRIX_ACCESS="local", **options)
    assert result.returncode == 0, result.stderr
    assert "git " not in calls and "install --local" in calls and "compose up -d" in calls
    assert "COMPOSE_PROFILES" not in (source / ".env").read_text()


def test_archive_ref_stops_before_changes(source):
    result, calls = install(source, VOLRIX_REF="v1")
    assert result.returncode and "VOLRIX_REF" in result.stderr
    assert not calls and not (source / ".env").exists()


@pytest.mark.parametrize("fresh", [True, False])
def test_git_ref(source, fresh):
    if not fresh:
        (source / ".git").touch()
    result, calls = install(source, external=fresh, VOLRIX_ACCESS="local", VOLRIX_REF="v1")
    assert result.returncode == 0, result.stderr
    assert ("git clone" in calls) == fresh
    assert "git checkout --quiet --detach v1" in calls
    assert "install --local" in calls


def test_domain_failure_preserves_access(source):
    original = "PUBLIC_URL=http://localhost:8080\n"
    (source / ".env").write_text(original)
    result, calls = install(source, VOLRIX_DOMAIN="invalid")
    assert result.returncode and "VOLRIX_DOMAIN" in result.stderr
    assert "install --domain invalid" in calls and "install --public" not in calls
    assert "compose up" not in calls and "compose restart" not in calls
    assert (source / ".env").read_text() == original


def test_domain_success(source):
    result, calls = install(source, VOLRIX_DOMAIN="valid.example")
    assert result.returncode == 0, result.stderr
    assert "https://valid.example" in result.stdout and "SYNTHETIC" in result.stdout
    assert "install --public" not in calls and "compose up -d" in calls
    assert "COMPOSE_PROFILES=public" in (source / ".env").read_text()


@pytest.mark.parametrize("code", ["0", "1"])
def test_explicit_public(source, code):
    result, calls = install(source, VOLRIX_ACCESS="public", PUBLIC_RESULT=code)
    assert result.returncode == int(code), result.stderr
    assert calls.count("install --public") == 1
    assert ("compose up -d" in calls) == (code == "0")
    assert ("PUBLIC_URL=http://192.0.2.1" in (source / ".env").read_text()) == (code == "0")


def test_local_default(source):
    result, calls = install(source)
    assert result.returncode == 0, result.stderr
    assert "install --local" in calls and "install --public" not in calls
    assert "COMPOSE_PROFILES=public" not in (source / ".env").read_text()


@pytest.mark.parametrize(
    "options",
    [{"VOLRIX_ACCESS": "local", "VOLRIX_DOMAIN": "valid.example"}, {"VOLRIX_ACCESS": "invalid"}, {}],
)
def test_keep_existing_public_unless_explicit(source, options):
    original = "COMPOSE_PROFILES=public\n"
    (source / ".env").write_text(original)
    result, calls = install(source, **options)
    assert result.returncode != 0
    assert "compose build" not in calls and "compose up" not in calls
    assert (source / ".env").read_text() == original


def released(source):
    (source / ".git").touch()
    return {"VOLRIX_ACCESS": "local", "TAG": "v1.2.3"}


def test_release_downloads_images(source):
    result, calls = install(source, **released(source))
    assert result.returncode == 0, result.stderr
    for target in ("runtime", "greeks", "strategy", "frontend"):
        assert f"pull --quiet ghcr.io/volrixqt/volrix-trade-{target}:v1.2.3" in calls
    assert "tag ghcr.io/volrixqt/volrix-trade-runtime:v1.2.3 local-keys" in calls
    assert "tag ghcr.io/volrixqt/volrix-trade-greeks:v1.2.3 local-history" in calls
    assert "tag ghcr.io/volrixqt/volrix-trade-frontend:v1.2.3 local-frontend" in calls
    assert calls.count("\ntag ") == 10
    assert "compose build" not in calls and "compose up -d" in calls


def test_updater(source):
    (source / "deploy").mkdir()
    (source / "deploy/updater.Dockerfile").touch()
    (source / ".git").mkdir()
    options = {"VOLRIX_ACCESS": "local", "TAG": "v1.2.3", "VOLRIX_UPDATER": "on"}
    result, calls = install(source, **options)
    assert result.returncode == 0, result.stderr
    assert "tag ghcr.io/volrixqt/volrix-trade-updater:v1.2.3 local-" in calls
    assert "COMPOSE_PROFILES=updater" in (source / ".env").read_text()
    assert "rm -sf updater" not in calls


@pytest.mark.parametrize("choice, kept", [("", True), ("off", False)])
def test_updater_choice_is_kept(source, choice, kept):
    (source / "deploy").mkdir()
    (source / "deploy/updater.Dockerfile").touch()
    (source / ".git").mkdir()
    (source / ".env").write_text("COMPOSE_PROFILES=public,updater\n")
    result, calls = install(source, VOLRIX_ACCESS="public", VOLRIX_UPDATER=choice)
    assert result.returncode == 0, result.stderr
    assert ("COMPOSE_PROFILES=public,updater" in (source / ".env").read_text()) == kept
    assert ("rm -sf updater" in calls) != kept


@pytest.mark.parametrize("env", [{"PULL_RESULT": "1"}, {"LABEL": "other"}, {"VOLRIX_BUILD": "1"}, {"TAG": "v1.2.3-rc1"}])
def test_release_falls_back_to_building(source, env):
    result, calls = install(source, **{**released(source), **env})
    assert result.returncode == 0, result.stderr
    assert "compose build" in calls and "\ntag " not in calls


def test_latest_release(source):
    (source / ".git").touch()
    result, calls = install(source, VOLRIX_ACCESS="local", VOLRIX_REF="latest", TAGS="v2.0.0-rc1 v1.10.0 v1.9.0")
    assert result.returncode == 0, result.stderr
    assert "git checkout --quiet --detach v1.10.0" in calls


def test_latest_without_release(source):
    (source / ".git").touch()
    result, calls = install(source, VOLRIX_ACCESS="local", VOLRIX_REF="latest")
    assert result.returncode and "No release" in result.stderr
    assert "--detach" not in calls and "compose build" not in calls and "compose up" not in calls
