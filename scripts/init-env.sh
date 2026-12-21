#!/bin/sh
set -eu
cd "$(dirname "$0")/.."

new_key() { openssl rand -base64 32 | tr '+/' '-_'; }

create() {
  file=$1 url=$2
  if [ -e "$file" ]; then
    echo "$file already exists; leaving it unchanged."
    return
  fi
  sed -e "s|^VOLRIX_ENCRYPTION_KEY=.*|VOLRIX_ENCRYPTION_KEY=$(new_key)|" \
      -e "s|^PUBLIC_URL=.*|PUBLIC_URL=$url|" example.env > "$file"
  chmod 600 "$file"
  echo "Created $file."
}

create_service() {
  file=$1
  if [ -e "$file" ]; then
    echo "$file already exists; leaving it unchanged."
    return
  fi
  printf 'VOLRIX_SERVICE_KEY=%s\n' "$(new_key)" > "$file"
  chmod 600 "$file"
  echo "Created $file."
}

create .env http://localhost:8080
create_service service.env
if [ "${1:-}" != --production ]; then
  create staging.env http://localhost:8081
  create_service staging-service.env
fi
