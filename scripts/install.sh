#!/bin/sh
set -eu

repo=${VOLRIX_REPO:-https://github.com/volrixqt/volrix-trade.git}
registry=${VOLRIX_IMAGES:-ghcr.io/volrixqt/volrix-trade}

has_source() {
  [ -f "$1/compose.yaml" ] && [ -f "$1/scripts/install.sh" ] && [ -f "$1/scripts/init-env.sh" ]
}

if [ -z "${VOLRIX_DIR:-}" ] && has_source .; then
  dir=.
else
  dir=${VOLRIX_DIR:-volrix-trade}
fi
ref=${VOLRIX_REF:-}
access=${VOLRIX_ACCESS:-}
domain=${VOLRIX_DOMAIN:-}
updater=${VOLRIX_UPDATER:-}
local_url=http://localhost:8080

if has_source "$dir" && [ ! -e "$dir/.git" ]; then
  if [ -n "$ref" ]; then
    echo "VOLRIX_REF requires a Git checkout. Unset it to install this source archive." >&2
    exit 1
  fi
  tools="docker openssl"
else
  tools="git docker openssl"
fi

for cmd in $tools; do
  if ! command -v "$cmd" >/dev/null 2>&1; then
    echo "Volrix Trade needs $cmd. Install it and run this again." >&2
    exit 1
  fi
done

if ! docker compose version >/dev/null 2>&1; then
  echo "Volrix Trade needs Docker Compose v2 (docker compose). Install it and run this again." >&2
  exit 1
fi

interactive() { (exec 3</dev/tty 4>/dev/tty) 2>/dev/null; }

ask() {
  answer=""
  if interactive; then
    printf '%s' "$1" > /dev/tty
    read -r answer < /dev/tty || answer=""
  fi
  printf '%s' "$answer"
}

valid_ip() {
  case "$1" in
    *[!0-9.:a-fA-F]*|"") return 1 ;;
  esac
  if printf '%s' "$1" | grep -Eq '^([0-9]{1,3}\.){3}[0-9]{1,3}$'; then
    old_ifs=$IFS
    IFS=.
    set -- $1
    IFS=$old_ifs
    for octet in "$@"; do
      [ "$octet" -le 255 ] 2>/dev/null || return 1
    done
    return 0
  fi
  printf '%s' "$1" | grep -Eq '^[0-9a-fA-F:]+$' && case "$1" in *:*) return 0 ;; esac
  return 1
}

public_ip() {
  raw=""
  if command -v curl >/dev/null 2>&1; then
    raw=$(curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || true)
  elif command -v wget >/dev/null 2>&1; then
    raw=$(wget -qO- -T 5 https://api.ipify.org 2>/dev/null || true)
  fi
  raw=$(printf '%s' "$raw" | tr -d ' \t\r\n')
  if valid_ip "$raw"; then
    printf '%s' "$raw"
  fi
}

port_busy() {
  if command -v ss >/dev/null 2>&1; then
    ss -Hltn "sport = :$1" 2>/dev/null | grep -q .
  elif command -v lsof >/dev/null 2>&1; then
    lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1
  else
    return 1
  fi
}

set_env() {
  case "$2" in
    *"
"*) return 1 ;;
  esac
  (
    umask 077
    if grep -q "^$1=" .env; then
      if [ -n "$2" ]; then
        awk -v key="$1" -v val="$2" '
          index($0, key "=") == 1 { print key "=" val; next }
          { print }
        ' .env > .env.new
      else
        grep -v "^$1=" .env > .env.new || true
      fi
    elif [ -n "$2" ]; then
      cat .env > .env.new
      printf '%s=%s\n' "$1" "$2" >> .env.new
    else
      exit 0
    fi
    cat .env.new > .env
    rm -f .env.new
  )
}

release_images() {
  [ -z "${VOLRIX_BUILD:-}" ] && [ -e .git ] || return 1
  [ -z "$(git status --porcelain --untracked-files=no 2>/dev/null)" ] || return 1
  commit=$(git rev-parse HEAD 2>/dev/null) || return 1
  tag=$(git tag --points-at HEAD 2>/dev/null | grep -E '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' | head -n 1)
  [ -n "$tag" ] || return 1
  echo "Downloading the published images for $tag instead of building them."
  targets="runtime greeks strategy frontend"
  pairs="keys:runtime backend:runtime scheduler:runtime engine:runtime legs:runtime egress:runtime
    stream:greeks history:greeks strategy:strategy frontend:frontend"
  if [ "$updater" = on ]; then
    targets="$targets updater"
    pairs="$pairs updater:updater"
  fi
  for target in $targets; do
    image=$registry-$target:$tag
    if ! docker pull --quiet "$image" > /dev/null 2>&1 ||
      [ "$(docker image inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$image" 2>/dev/null)" != "$commit" ]; then
      echo "Couldn't download images of $tag that match this checkout, so building them here instead." >&2
      return 1
    fi
  done
  for pair in $pairs; do
    service=${pair%%:*}
    # Newer Compose versions also list the images of everything the service depends on.
    name=$(docker compose --profile updater config --images "$service" | grep -E -- "-$service(:[^:/]*)?\$" | head -n 1)
    if [ -z "$name" ]; then
      echo "Couldn't tell which image $service uses, so building the images here instead." >&2
      return 1
    fi
    docker tag "$registry-${pair#*:}:$tag" "$name" || return 1
  done
  released=$tag
}

# Frees the images of earlier releases, and build cache that nothing has used for a week. Docker keeps what is in use.
clean_up() {
  if [ -n "$released" ]; then
    for target in $targets; do
      docker image ls --format '{{.Repository}}:{{.Tag}}' "$registry-$target" 2>/dev/null | while read -r old; do
        [ "$old" = "$registry-$target:$released" ] || docker rmi "$old" > /dev/null 2>&1 || true
      done
    done
  fi
  docker builder prune -af --filter until=168h > /dev/null 2>&1 || true
}

place() {
  docker compose run --rm --no-deps -T backend sh -c \
    'alembic -c backend/alembic.ini upgrade head 1>&2 && exec python -m backend.services.domain.install "$@"' install "$@"
}

if has_source "$dir" || [ -e "$dir/.git" ]; then
  echo "Using the existing source in $dir."
else
  git clone "$repo" "$dir"
fi

cd "$dir"
if [ -n "$ref" ]; then
  if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    echo "This checkout has changes that aren't committed; leaving it on its current version instead of $ref." >&2
  else
    git fetch --quiet --tags origin || echo "Couldn't reach the repository; using what this checkout already has." >&2
    if [ "$ref" = latest ]; then
      ref=$(git tag --list 'v*' --sort=-v:refname | grep -E '^v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$' | head -n 1)
      if [ -z "$ref" ]; then
        echo "No release of Volrix Trade is published yet. Unset VOLRIX_REF to install the latest source." >&2
        exit 1
      fi
    fi
    if ! git checkout --quiet --detach "$ref"; then
      echo "There is no version $ref in $repo. Check VOLRIX_REF and run this again." >&2
      exit 1
    fi
    echo "Using version $ref ($(git rev-parse --short HEAD))."
  fi
fi
scripts/init-env.sh --production

case "$access" in
  domain) access=public ;;
  public|local|"") ;;
  *) echo "Choose VOLRIX_ACCESS=local or VOLRIX_ACCESS=public." >&2; exit 1 ;;
esac
if [ -n "$domain" ]; then
  if [ "$access" = local ]; then
    echo "Unset VOLRIX_DOMAIN for local access." >&2
    exit 1
  fi
  access=public
fi

if [ -z "$access" ]; then
  if interactive; then
    cat > /dev/tty <<'EOF2'

Where should Volrix Trade answer?
  1) Publicly, at this server's address and optionally at your HTTPS domain
  2) Only on this machine, at http://localhost:8080 (default)
EOF2
    case $(ask "Choose 1 or 2 [2]: ") in
      1) access=public ;;
      2) access=local ;;
      "") ;;
      *) echo "Choose 1 or 2." >&2; exit 1 ;;
    esac
  fi
  if [ -z "$access" ]; then
    if grep -Eq '^COMPOSE_PROFILES=.*public' .env || [ -n "$(docker compose ps -q --status running caddy 2>/dev/null || true)" ]; then
      echo "Existing public installation. Set VOLRIX_ACCESS explicitly to keep or change access." >&2
      exit 1
    fi
    access=local
  fi
fi

if [ "$access" = public ] && [ -z "$(docker compose ps -q --status running caddy 2>/dev/null || true)" ]; then
  busy=""
  for port in 80 443; do
    if port_busy "$port"; then
      busy="$busy $port"
    fi
  done
  if [ -n "$busy" ]; then
    echo "Another program on this server already uses port(s)$busy, so Volrix Trade can't answer publicly." >&2
    echo "Keeping it on this machine only. Stop that program and run scripts/install.sh again to open it." >&2
    access=local
    domain=""
  fi
fi

case "$updater" in
  on|off|"") ;;
  *) echo "Choose VOLRIX_UPDATER=on or VOLRIX_UPDATER=off." >&2; exit 1 ;;
esac
if [ "$updater" != off ] && { [ ! -d .git ] || [ ! -f deploy/updater.Dockerfile ]; }; then
  if [ "$updater" = on ]; then
    echo "One-click updates need a Git checkout of a version that has them. Leaving them off." >&2
  fi
  updater=off
fi
if [ -z "$updater" ]; then
  updater=off
  if grep -Eq '^COMPOSE_PROFILES=.*updater' .env; then
    updater=on
  elif interactive; then
    cat > /dev/tty <<'EOF2'

Turn on one-click updates? You could then update from Software updates in the app. Nothing is installed until you ask.
This adds a small container that controls Docker, which means full control of this machine.
EOF2
    case $(ask "Turn on one-click updates? [y/N]: ") in
      y|Y|yes|Yes|YES) updater=on ;;
    esac
  fi
fi
extra=""
if [ "$updater" = on ]; then
  extra=updater
fi

ip=""
if [ "$access" = public ]; then
  ip=$(public_ip)
  if [ -z "$domain" ] && interactive; then
    cat > /dev/tty <<EOF2

Optional: your own domain or subdomain, for HTTPS. Point its A record at ${ip:-the public IP of this server}
and open ports 80 and 443 in the server's firewall first. Leave it empty to keep the one already
linked, or to add one later in Settings -> Domain.
EOF2
    domain=$(ask "Domain or subdomain (for example trade.example.com): ")
  fi
  if [ -z "$ip" ]; then
    echo "Couldn't detect this server's public IP; PUBLIC_URL in .env is left as it is." >&2
  fi
else
  set_env PUBLIC_URL "$local_url"
fi

released=""
running=$(docker compose ps -q --status running backend 2>/dev/null || true)
release_images || docker compose ${extra:+--profile "$extra"} build

code=""
if [ "$access" = public ]; then
  while [ -n "$domain" ]; do
    if result=$(place --domain "$domain"); then
      break
    fi
    if ! interactive; then
      echo "Domain setup failed. Check the error above and VOLRIX_DOMAIN, then rerun the installer." >&2
      exit 1
    fi
    domain=$(ask "Enter another domain, or leave it empty to add one later in Settings -> Domain: ")
  done
  if [ -z "$domain" ]; then
    result=$(place --public)
  fi
  domain=$(printf '%s\n' "$result" | sed -n 's/^DOMAIN=//p')
  code=$(printf '%s\n' "$result" | sed -n 's/^SETUP_CODE=//p')
  if [ -n "$ip" ]; then
    set_env PUBLIC_URL "http://$ip"
  fi
  set_env COMPOSE_PROFILES "public${extra:+,$extra}"
else
  place --local > /dev/null
  set_env COMPOSE_PROFILES "$extra"
  docker compose rm -sf caddy > /dev/null 2>&1 || true
fi

if [ "$updater" = off ] && [ -f deploy/updater.Dockerfile ]; then
  docker compose rm -sf updater > /dev/null 2>&1 || true
fi

docker compose up -d
if [ -n "$running" ]; then
  docker compose restart backend
fi
clean_up

echo
if [ "$access" = public ]; then
  address=${ip:-"<this server's public IP>"}
  echo "Volrix Trade is starting at http://$address (and $local_url on this machine)."
  if [ -n "$domain" ]; then
    echo "It also answers at https://$domain once its DNS points here; Caddy gets the certificate on the first visit."
    redirect=https://$domain
  else
    echo "Link your own domain for HTTPS any time in Settings -> Domain. Until then, sign-ins at"
    echo "http://$address travel unencrypted."
    redirect=http://$address
  fi
  if [ -n "$code" ]; then
    echo "Open it and create the owner account with this setup code: $code"
  fi
  echo "Broker redirect URL to register in each broker's API app: $redirect/connect/<broker>"
else
  echo "Volrix Trade is starting. Open $local_url and create the owner account."
  echo "On a remote server, reach it with: ssh -L 8080:localhost:8080 <server>"
  echo "Broker redirect URL to register in each broker's API app: $local_url/connect/<broker>"
fi
echo "Run scripts/install.sh again any time to change this."
