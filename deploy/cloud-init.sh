#!/bin/bash
# <UDF name="VOLRIXDOMAIN" label="Volrix hostname or private for SSH" default="private" />
set -euo pipefail

domain=${1:-${VOLRIXDOMAIN:-private}}
memory=${2:-4g}
test ! -e /opt/volrix-trade
install -m 600 /dev/null /root/volrix-install.log
exec >>/root/volrix-install.log 2>&1
export DEBIAN_FRONTEND=noninteractive
apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 -o DPkg::Lock::Timeout=120 install -y ca-certificates curl git openssl
install -m 0755 -d /etc/apt/keyrings
curl -fsSL --retry 5 https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
chmod a+r /etc/apt/keyrings/docker.asc
echo 'deb [arch=amd64 signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu noble stable' > /etc/apt/sources.list.d/docker.list
apt-get -o Acquire::Retries=5 update
apt-get -o Acquire::Retries=5 -o DPkg::Lock::Timeout=120 install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
systemctl enable --now docker

tag=v0.1.1
git clone --depth 1 --branch "$tag" https://github.com/volrixqt/volrix-trade.git /opt/volrix-trade
cd /opt/volrix-trade
test "$(git rev-parse HEAD)" = "$(git rev-parse "refs/tags/$tag^{commit}")"
./scripts/init-env.sh --production
printf '\nSTRATEGY_MEMORY_LIMIT=%s\n' "$memory" >> .env
if [ "$domain" = private ]; then
  VOLRIX_ACCESS=local ./scripts/install.sh
else
  VOLRIX_DOMAIN="$domain" ./scripts/install.sh
  grep -qx COMPOSE_PROFILES=public .env
fi
curl -fsS --retry 40 --retry-connrefused --retry-delay 3 --max-time 10 http://127.0.0.1:8080/api/health
